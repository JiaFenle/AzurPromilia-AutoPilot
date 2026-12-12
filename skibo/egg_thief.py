"""Egg candidates, bounded plan claims and isolated daily/run result storage.

This module never imports the engine, starts tasks, or sends game input. Reads do
not create files. Only a claimed run and its actual results write the sidecar.
"""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
from urllib.parse import quote
from uuid import uuid4

from src.map.egg_thief_plan import (EggThiefPlanError, SUPPORTED_MAPS, build_egg_thief_plan,
    config_snapshot, digest, field, finite, map_id_of, map_revision, xy)
from src.map.egg_vanish import find_vanished_match, load_vanished_eggs
from src.map.fixed_sites import associate_egg_site, load_fixed_sites, score_catalog_sites_joint
from src.map.site_binding import SiteBinder, qualified_site_binding
from src.map.terrain import resolve_map_units_per_meter
from viewer.data import kibo_cycle_start

PLAN_TTL_SECONDS = 300.0
MAX_CACHED_PLANS = 8
MAX_TARGETS = 128
MAX_DAILY_BYTES = 4 * 1024 * 1024
MAX_DAILY_ITEMS = 4096
RUN_PHASES = frozenset(('preparing', 'planning', 'teleporting', 'climbing', 'flying',
                        'aligning', 'dropping', 'gathering'))
FINAL_STATUSES = frozenset(('completed', 'cancelled', 'failed'))
RESULT_STATUSES = frozenset(('success', 'failed', 'skipped'))
_LOCKS_LOCK = threading.Lock()
_ROOT_STATES = {}


class EggThiefError(EggThiefPlanError):
    pass


def _now(value=None):
    value = time.time() if value is None else value
    if not finite(value) or value < 0:
        raise EggThiefError('invalid_timestamp')
    return float(value)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _target_id(mid, cycle, site_id):
    return f'{mid}:{int(cycle)}:{quote(site_id, safe="")}'


def _source_refs(row):
    refs = []
    for source in (row, _mapping(row.get('raw_record'))):
        if isinstance(source.get('ref'), str):
            refs.append(source['ref'])
        refs.extend(v for v in source.get('source_refs', []) if isinstance(v, str))
    if not refs:
        refs = [f'{row.get("run_id", "unknown")}:egg:{row.get("record_index", row.get("id", "unknown"))}']
    return sorted(set(refs))


def _ambiguous(row):
    raw = _mapping(row.get('raw_record'))
    for value in (row, raw, _mapping(raw.get('fixed_site_binding')),
                  _mapping(raw.get('fixed_site_association')), _mapping(row.get('fixed_site_binding'))):
        if (value.get('region_merged') or value.get('status') == 'region_merged'
                or value.get('position_source') == 'region_merged_evidence'):
            return 'region_merged'
        for key in ('region_site_count', 'total_candidates'):
            if finite(value.get(key)) and value[key] > 1:
                return 'multiple_sites'
        if len(value.get('region_site_ids') or []) > 1:
            return 'multiple_sites'
    return None


def _trusted_xy(row):
    if row.get('position_allowed') is not True:
        return None
    provenance = _mapping(row.get('position_provenance'))
    source = row.get('position_source')
    if source in ('fixed_site_catalog', 'joint_2d_3d_catalog', 'region_merged_evidence'):
        return None
    measured = provenance.get('measurement') is True or source in (
        'coordinate_anchor', 'legacy_near_center_estimate', 'triangulated_position',
        'minimap_near_center', 'user_confirmed_sidecar')
    if not measured and _mapping(row.get('position_gate')).get('eligible') is not True:
        return None
    return xy(row.get('position'))


def _site_for_row(row, catalog, sites, units, stamp, *, binder_cache=None):
    problem = _ambiguous(row)
    if problem:
        return None, problem
    if catalog.get('status') != 'ok':
        return None, 'catalog_unavailable'
    raw = _mapping(row.get('raw_record'))
    binding = qualified_site_binding(raw, units)
    if binding:
        site = sites.get(binding.get('site_id'))
        if (site and binding.get('label') == 'egg' and binding.get('map_id') == catalog.get('map_id')
                and xy(binding.get('position')) == xy(site.get('position'))):
            saved_binding = _mapping(binding.get('binding'))
            policy = _mapping(saved_binding.get('range_policy'))
            try:
                radius_m = saved_binding.get('radius_m', 60.)
                max_range_m = policy.get('max_range_m')
                discover_m = policy.get('discover_m')
                cache_key = (radius_m, max_range_m, discover_m)
                binder = binder_cache.get(cache_key) if isinstance(binder_cache, dict) else None
                if binder is None:
                    binder = SiteBinder(catalog, map_id=catalog['map_id'], units_per_meter=units,
                        radius_m=radius_m, max_range_m=max_range_m, discover_m=discover_m)
                    if isinstance(binder_cache, dict):
                        binder_cache[cache_key] = binder
                else:
                    binder.reset()
                replayed = {}
                for source in saved_binding.get('source_evidence', []):
                    replayed = binder.observe('egg', center=source['center'], frame_size=source['frame_size'],
                        frame_id=source['frame_id'], captured_at=source['captured_at'],
                        observation_time=source['observation_time'], context=source['context'],
                        pose_evidence=source['pose'], now=source['now'], track_id='egg-thief-replay',
                        range_evidence=policy.get('range_evidence'))
                if (replayed.get('status') == 'catalog_associated' and replayed.get('total_candidates') == 1
                        and replayed.get('site_id') == site['site_id']
                        and xy(replayed.get('position')) == xy(site['position'])):
                    return site, 'qualified_site_binding'
            except (ValueError, TypeError, KeyError):
                pass
    # capture_timestamp is perf_counter, whereas last_seen/now are epoch seconds.
    capture = raw.get('capture_timestamp')
    last = raw.get('last_seen')
    if (finite(capture) and finite(last) and 0 <= stamp - last <= 2.0
            and 0 <= time.perf_counter() - capture <= 2.0):
        association = associate_egg_site(raw, catalog, units_per_meter=units, source_fresh=True)
        if (association.get('status') == 'associated' and association.get('total_candidates') == 1
                and not association.get('region_merged') and association.get('site_id') in sites):
            return sites[association['site_id']], 'unique_catalog_association'
    old = _mapping(raw.get('fixed_site_binding'))
    if (old.get('status') == 'associated' and old.get('total_candidates') == 1
            and raw.get('source', 'minimap') in ('minimap', 'world_marker_fallback')
            and not raw.get('source_projection')):
        cycle = kibo_cycle_start(stamp)
        upper_t = max(float(last), float(stamp)) if finite(last) else float(stamp)
        last_in_cycle = finite(last) and kibo_cycle_start(float(last)) == cycle
        def current_epoch_evidence(value):
            return (isinstance(value, dict) and finite(value.get('t')) and value['t'] <= upper_t
                    and kibo_cycle_start(value['t']) == cycle)
        bt_items = [v for v in raw.get('bearing_track', []) if current_epoch_evidence(v)]
        bt_caps = [float(v['capture_timestamp']) for v in bt_items if finite(v.get('capture_timestamp'))]
        def current_w3d_evidence(value):
            if not (isinstance(value, dict) and finite(value.get('t'))):
                return False
            tv = float(value['t'])
            if tv >= 1_000_000_000.0:
                return tv <= upper_t and kibo_cycle_start(tv) == cycle
            # world_3d_history/world_3d_range 在真实运行中记录 perf_counter 单调时钟
            if not last_in_cycle or tv <= 0.0:
                return False
            if bt_caps:
                return any(abs(tv - cap) <= 120.0 for cap in bt_caps)
            return True
        replay = dict(bearing_track=bt_items,
                      world_3d_history=[v for v in raw.get('world_3d_history', []) if current_w3d_evidence(v)])
        if current_w3d_evidence(raw.get('world_3d_range')):
            replay['world_3d_range'] = raw['world_3d_range']
        sites_3d = [dict(s, position=[*s['position'], s['source_world'][1]]) for s in sites.values()
                    if xy(s.get('position')) is not None and isinstance(s.get('source_world'), (list, tuple))
                    and len(s['source_world']) == 3 and finite(s['source_world'][1])]
        joint = score_catalog_sites_joint(replay, sites_3d, units_per_meter=units, allow_region_merge=False)
        if (joint.get('status') == 'associated' and joint.get('total_candidates') == 1
                and not joint.get('region_merged') and joint.get('site_id') == old.get('site_id')
                and joint.get('site_id') in sites):
            return sites[joint['site_id']], 'replayed_unique_joint_evidence'
    position = _trusted_xy(row)
    if position is None:
        return None, 'no_unique_site_binding'
    # Independent, trusted XY may recover a binding, but a best-scoring site alone cannot.
    import math
    hits = [s for s in sites.values() if xy(s.get('position')) is not None
            and math.dist(position, s['position']) / units <= 12.0]
    if len(hits) != 1:
        return None, 'multiple_sites' if hits else 'no_catalog_site_near_trusted_position'
    return hits[0], 'unique_trusted_position_match'


def _check_result_path(path):
    # Inspect ancestors first, including dangling links and Windows junctions.
    for part in reversed((path, *path.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise EggThiefError('unsafe_result_path')


def _atomic_json(path, value, *, max_bytes=None):
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(',', ':')) + '\n').encode('utf-8')
    if max_bytes is not None and len(raw) > max_bytes:
        raise EggThiefError('results_too_large')
    _check_result_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.egg-thief-', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class EggThiefService:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self._output = self.root / 'special_kibo_outputs/egg_thief'
        with _LOCKS_LOCK:
            self._shared = _ROOT_STATES.setdefault(str(self.root).casefold(),
                                                  dict(lock=threading.RLock(), run=None))
        self._lock = self._shared['lock']
        self._plans = OrderedDict()
        self._catalog_cache = {}

    def _load_fixed_sites_cached(self, mid):
        from src.map.fixed_sites import _catalog_path
        try:
            st = _catalog_path(self.root, mid).stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._catalog_cache.pop(mid, None)
            return load_fixed_sites(self.root, mid)
        cached = self._catalog_cache.get(mid)
        if cached is not None and cached[0] == sig:
            return cached[1]
        catalog = load_fixed_sites(self.root, mid)
        self._catalog_cache[mid] = (sig, catalog)
        return catalog

    def _daily_path(self, mid, cycle):
        if mid not in SUPPORTED_MAPS:
            raise EggThiefError('unsupported_map', str(mid))
        return self._output / mid / f'{int(cycle)}.json'

    def _read_daily(self, mid, cycle):
        path = self._daily_path(mid, cycle)
        _check_result_path(path)
        try:
            info = path.stat()
        except FileNotFoundError:
            return dict(schema=1, map_id=mid, cycle_start=cycle, revision=0, items=[])
        except OSError as exc:
            raise EggThiefError('results_corrupt', str(path)) from exc
        if info.st_nlink > 1:
            raise EggThiefError('unsafe_result_path')
        try:
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_DAILY_BYTES:
                raise ValueError('invalid result file size or type')
            with path.open('rb') as handle:
                opened = os.fstat(handle.fileno())
                _check_result_path(path)
                if (not os.path.samestat(info, opened) or opened.st_nlink > 1
                        or not stat.S_ISREG(opened.st_mode)):
                    raise ValueError('result file changed during read')
                raw = handle.read(MAX_DAILY_BYTES + 1)
            if len(raw) > MAX_DAILY_BYTES:
                raise ValueError('result file exceeds read limit')
            data = json.loads(raw.decode('utf-8'))
            if (not isinstance(data, dict) or type(data.get('schema')) is not int or data['schema'] != 1
                    or data.get('map_id') != mid or not finite(data.get('cycle_start'))
                    or data['cycle_start'] != cycle or not isinstance(data.get('items'), list)
                    or len(data['items']) > MAX_DAILY_ITEMS
                    or type(data.get('revision')) is not int or data['revision'] < 0):
                raise ValueError('invalid result schema')
            keys = set()
            for item in data['items']:
                if (not isinstance(item, dict) or not isinstance(item.get('site_id'), str)
                        or not item['site_id'] or len(item['site_id']) > 160
                        or item.get('target_id') != _target_id(mid, cycle, item['site_id'])
                        or item.get('status') not in RESULT_STATUSES or item['target_id'] in keys):
                    raise ValueError('invalid result item')
                keys.add(item['target_id'])
            return data
        except EggThiefError:
            raise
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            raise EggThiefError('results_corrupt', str(path)) from exc

    def results(self, map_id, now=None):
        cycle = kibo_cycle_start(_now(now))
        with self._lock:
            data = self._read_daily(map_id, cycle)
            return deepcopy({key: data[key] for key in ('map_id', 'cycle_start', 'revision', 'items')})

    def _evidence_url(self, map_id, evidence):
        if not isinstance(evidence, dict):
            return None
        raw_path = evidence.get('evidence_image')
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None
        try:
            p = Path(raw_path).resolve()
            base = (self.root / 'checkpoints' / 'egg_thief').resolve()
            rel = p.relative_to(base)
            parts = rel.parts
            if len(parts) == 2 and p.is_file():
                return f'/api/maps/{quote(str(map_id), safe="")}/egg-thief/evidence/{quote(parts[0], safe="")}/{quote(parts[1], safe="")}'
        except (OSError, ValueError):
            pass
        return None

    def resolve_evidence_path(self, run_dir, filename):
        if (not isinstance(run_dir, str) or not isinstance(filename, str)
                or not run_dir or not filename
                or any(sep in run_dir or sep in filename for sep in ('/', '\\', '..'))):
            return None
        if not filename.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
            return None
        base = (self.root / 'checkpoints' / 'egg_thief').resolve()
        candidate = (base / run_dir / filename).resolve()
        try:
            candidate.relative_to(base)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def history(self, map_id, now=None):
        cycle = kibo_cycle_start(_now(now))
        with self._lock:
            out_dir = self._output / map_id
            items = []
            if out_dir.is_dir():
                for path in sorted(out_dir.glob('*.json'), reverse=True):
                    stem = path.stem
                    if not stem.isdigit():
                        continue
                    file_cycle = int(stem)
                    try:
                        data = self._read_daily(map_id, file_cycle)
                    except EggThiefError:
                        continue
                    for row in data.get('items', []):
                        if row.get('status') != 'success':
                            continue
                        ev = row.get('evidence') if isinstance(row.get('evidence'), dict) else {}
                        ev_items = ev.get('items') if isinstance(ev.get('items'), list) else []
                        egg_name = next((str(x.get('item')).strip() for x in ev_items if isinstance(x, dict) and x.get('item')), '')
                        items.append(dict(
                            target_id=row['target_id'],
                            site_id=row['site_id'],
                            position=deepcopy(row.get('position')),
                            cycle_start=file_cycle,
                            expired=bool(file_cycle != cycle),
                            status='success',
                            label=egg_name or '奇波蛋巢穴',
                            egg_name=egg_name or None,
                            updated_at=row.get('updated_at'),
                            evidence_url=self._evidence_url(map_id, ev),
                        ))
            items.sort(key=lambda r: float(r.get('updated_at') or 0.0), reverse=True)
            return dict(
                map_id=map_id,
                cycle_start=cycle,
                total_count=len(items),
                items=items,
            )

    def _candidates(self, world, eggs_snapshot, *, include_suspected=False, now=None):
        stamp = _now(now)
        mid = map_id_of(world)
        cycle = kibo_cycle_start(stamp)
        if not isinstance(eggs_snapshot, dict) or eggs_snapshot.get('map_id', mid) != mid:
            raise EggThiefError('snapshot_map_mismatch')
        records = eggs_snapshot.get('records')
        if not isinstance(records, (list, tuple)):
            raise EggThiefError('snapshot_records_required')
        catalog = self._load_fixed_sites_cached(mid)
        sites = {s['site_id']: s for s in catalog.get('eggs', ()) if isinstance(s, dict)}
        units = resolve_map_units_per_meter(mid, self.root)
        saved = self._read_daily(mid, cycle)
        results = {r['target_id']: r for r in saved['items']}
        vanished = load_vanished_eggs(self.root, mid)
        aliases = {mid, field(world, 'name', mid)}
        grouped, unresolved, excluded_count = {}, [], 0
        binder_cache = {}
        for row in records:
            if not isinstance(row, dict):
                continue
            raw = _mapping(row.get('raw_record'))
            # Do not inherit first_seen or persistent group clocks across a daily refresh.
            last = raw.get('last_seen')
            if not finite(last) or last > stamp or kibo_cycle_start(last) != cycle:
                continue
            if row.get('map_id', mid) not in aliases or raw.get('map_id', mid) not in aliases:
                continue
            if any(row.get(k) or raw.get(k) for k in ('dismissed', 'classification_excluded', 'vanished')):
                excluded_count += 1
                continue
            if row.get('classification', raw.get('classification')) in ('puzzle', 'background', 'special'):
                excluded_count += 1
                continue
            confirmed = row.get('discovery_state') in ('located', 'unlocated', 'confirmed')
            if row.get('suspected') is True or raw.get('suspected') is True:
                confirmed = False
            if not confirmed and not include_suspected:
                continue
            site, reason = _site_for_row(row, catalog, sites, units, stamp, binder_cache=binder_cache)
            refs = _source_refs(row)
            if site is None:
                unresolved.append(dict(target_id=f'{mid}:{int(cycle)}:unbound:{digest(refs)[:24]}',
                    site_id=None, label='未唯一绑定的奇波蛋', position=xy(row.get('position')), z=None,
                    source_refs=refs, confirmed=confirmed, eligible=False, reason=reason, result=None,
                    last_seen=last))
                continue
            position = xy(site.get('position'))
            if position and find_vanished_match(vanished, *position, last, units_per_meter=units):
                excluded_count += 1
                continue
            sid = site['site_id']
            identity = _target_id(mid, cycle, sid)
            source_world = site.get('source_world')
            z = source_world[1] if isinstance(source_world, (list, tuple)) and len(source_world) == 3 else None
            valid = position is not None and finite(z)
            item = grouped.get(identity)
            if item is None:
                item = grouped[identity] = dict(target_id=identity, site_id=sid,
                    label=site.get('name') or sid, position=position, z=float(z) if finite(z) else None,
                    source_refs=[], confirmed=False, eligible=valid,
                    reason=reason if valid else 'catalog_position_or_altitude_missing',
                    result=deepcopy(results.get(identity)), last_seen=last)
            item['source_refs'] = sorted(set(item['source_refs'] + refs))
            item['confirmed'] = item['confirmed'] or confirmed
            item['last_seen'] = max(item['last_seen'], last)
        items = sorted([*grouped.values(), *unresolved], key=lambda v: v['target_id'])
        for item in items:
            if _mapping(item.get('result')).get('status') == 'success':
                item.update(eligible=False, reason='already_successful')
        revision = digest(dict(map_id=mid, cycle_start=cycle, catalog=catalog.get('fingerprint'),
            include_suspected=bool(include_suspected),
            items=[{k: v for k, v in item.items() if k != 'result'} for item in items]))
        return dict(map_id=mid, cycle_start=cycle, revision=revision, items=items,
            catalog_revision=catalog.get('fingerprint'), results_revision=saved['revision'],
            include_suspected=bool(include_suspected), excluded_count=excluded_count)

    def candidates(self, world, eggs_snapshot, *, include_suspected=False, now=None):
        with self._lock:
            return self._candidates(world, eggs_snapshot, include_suspected=include_suspected, now=now)

    def _prune(self, now):
        for identity in [key for key, value in self._plans.items() if value['expires_at'] <= now]:
            self._plans.pop(identity, None)
        while len(self._plans) > MAX_CACHED_PLANS:
            self._plans.popitem(last=False)

    def preview(self, world, eggs_snapshot, target_ids, *, include_suspected=False, config=None, now=None):
        stamp = _now(now)
        settings = config_snapshot(config)
        if (not isinstance(target_ids, (list, tuple)) or not target_ids or len(target_ids) > MAX_TARGETS
                or any(not isinstance(v, str) or not v for v in target_ids)):
            raise EggThiefError('invalid_target_ids')
        if len(set(target_ids)) != len(target_ids):
            raise EggThiefError('duplicate_target_ids')
        with self._lock:
            self._prune(stamp)
            candidates = self._candidates(world, eggs_snapshot, include_suspected=include_suspected, now=stamp)
            available = {item['target_id']: item for item in candidates['items']}
            if any(identity not in available for identity in target_ids):
                raise EggThiefError('unknown_or_stale_target')
            chosen = [deepcopy(available[identity]) for identity in target_ids]
            blocked = [dict(target_id=t['target_id'], site_id=t['site_id'], reason=t['reason'])
                       for t in chosen if not t['eligible']]
            map_rev = map_revision(self.root, world)
            planned = build_egg_thief_plan(self.root, world, [t for t in chosen if t['eligible']], config=settings)
            planned['blocked'].extend(blocked)
            planned['summary'].update(selected_count=len(chosen), blocked_count=len(planned['blocked']))
            plan = dict(plan_id=uuid4().hex, map_id=candidates['map_id'], cycle_start=candidates['cycle_start'],
                revision=candidates['revision'], created_at=stamp,
                expires_at=min(stamp + PLAN_TTL_SECONDS, candidates['cycle_start'] + 86400),
                config=settings, config_revision=digest(settings), catalog_revision=candidates['catalog_revision'],
                map_revision=map_rev, include_suspected=bool(include_suspected), **planned)
            # Reject a geometry/resource update that raced CPU planning.
            if map_revision(self.root, world) != map_rev:
                raise EggThiefError('map_changed_during_planning')
            self._plans[plan['plan_id']] = deepcopy(plan)
            self._prune(stamp)
            return deepcopy(plan)

    def claim(self, plan_id, world, eggs_snapshot, *, config=None, now=None):
        stamp = _now(now)
        with self._lock:
            active = self._shared['run']
            if active is not None and active._status not in FINAL_STATUSES:
                raise EggThiefError('run_active')
            self._prune(stamp)
            if not isinstance(plan_id, str) or plan_id not in self._plans:
                raise EggThiefError('plan_missing_or_expired')
            plan = self._plans[plan_id]
            if kibo_cycle_start(stamp) != plan['cycle_start'] or stamp < plan['created_at']:
                raise EggThiefError('plan_cycle_changed')
            if map_id_of(world) != plan['map_id'] or map_revision(self.root, world) != plan['map_revision']:
                raise EggThiefError('plan_map_changed')
            if digest(config_snapshot(config)) != plan['config_revision']:
                raise EggThiefError('plan_config_changed')
            current = self._candidates(world, eggs_snapshot, include_suspected=plan['include_suspected'], now=stamp)
            if current['catalog_revision'] != plan['catalog_revision']:
                raise EggThiefError('plan_catalog_changed')
            if current['revision'] != plan['revision']:
                raise EggThiefError('plan_targets_changed')
            available = {t['target_id']: t for t in current['items']}
            if not plan['targets'] or not plan['legs']:
                raise EggThiefError('plan_has_no_executable_targets')
            if any(not available.get(t['target_id'], {}).get('eligible') for t in plan['targets']):
                raise EggThiefError('plan_targets_changed')
            run = EggThiefRun(self, plan, stamp, current['results_revision'])
            run._save_manifest()
            self._shared['run'] = run
            self._plans.pop(plan_id)
            return run

    def status(self):
        with self._lock:
            run = self._shared['run']
            return run.snapshot() if run else dict(run_id=None, map_id=None, cycle_start=None,
                status='idle', phase='idle', current_target_id=None, attempt_id=None, completed=0,
                total=0, success_count=0, failed_count=0, skipped_count=0, results_revision=0, reason='')

    def skip(self, run_id, target_id, attempt_id):
        with self._lock:
            run = self._shared['run']
            if (run is None or run.run_id != run_id or run._status in FINAL_STATUSES
                    or run.cancel_event.is_set() or run._current_target_id != target_id
                    or not attempt_id or run._attempt_id != attempt_id or target_id in run._results):
                raise EggThiefError('stale_skip_identity')
            run._skip = (target_id, attempt_id)
            run._sync_skip_state()
            return run.snapshot()


class EggThiefRun:
    def __init__(self, service, plan, created_at, results_revision):
        self._service = service
        self._lock = service._lock
        self._plan = deepcopy(plan)
        self.run_id = uuid4().hex
        self.cancel_event = threading.Event()
        self._created_at = created_at
        self._updated_at = created_at
        self._status = self._phase = 'preparing'
        self._current_target_id = self._attempt_id = None
        self._skip = None
        self._results = {}
        self._targets = {t['target_id']: t for t in self._plan['targets']}
        self._results_revision = results_revision
        self._reason = self._detail = ''
        self._sync_skip_state()

    def _sync_skip_state(self):
        # 原子元组快照供飞控高频热路径无锁读取，避免被前端轮询 candidates/results/history 持锁阻塞 ~850ms。
        self._skip_state = (
            self._current_target_id,
            self._attempt_id,
            self._skip,
            self._status,
            frozenset(self._results),
        )

    @property
    def plan(self):
        # Consumers may adapt executor config without mutating the claimed contract.
        return deepcopy(self._plan)

    def _save_manifest(self):
        path = self._service._output / 'runs' / f'{self.run_id}.json'
        _atomic_json(path, dict(schema=1, plan=self._plan, state=self.snapshot(),
                               results=list(self._results.values())))

    def set_phase(self, phase, target_id=None, attempt_id=None, detail=''):
        if phase not in RUN_PHASES:
            raise EggThiefError('invalid_phase', str(phase))
        with self._lock:
            if self._status in FINAL_STATUSES:
                raise EggThiefError('run_finished')
            if target_id is not None:
                if target_id not in self._targets or target_id in self._results:
                    raise EggThiefError('invalid_current_target')
                if (self._current_target_id is not None and self._current_target_id != target_id
                        and self._current_target_id not in self._results):
                    raise EggThiefError('previous_target_unfinished')
                if attempt_id is not None and (not isinstance(attempt_id, str) or not 0 < len(attempt_id) <= 128):
                    raise EggThiefError('invalid_attempt_id')
                if target_id != self._current_target_id:
                    self._attempt_id = attempt_id or uuid4().hex
                    self._skip = None
                elif attempt_id is not None and attempt_id != self._attempt_id:
                    raise EggThiefError('attempt_identity_changed')
                self._current_target_id = target_id
            elif attempt_id is not None:
                raise EggThiefError('attempt_requires_target')
            self._phase = phase
            self._detail = str(detail)
            self._status = 'cancelling' if self.cancel_event.is_set() else ('preparing' if phase == 'preparing' else 'running')
            self._updated_at = time.time()
            self._sync_skip_state()
            self._save_manifest()
            return self.snapshot()

    def should_skip(self, target_id):
        cur, att, skip, status, done = self._skip_state
        return (target_id == cur and skip == (target_id, att)
                and target_id not in done and status not in FINAL_STATUSES)

    def record_result(self, target, status, reason_code, detail='', evidence=None):
        if status not in RESULT_STATUSES:
            raise EggThiefError('invalid_result_status')
        identity = target.get('target_id') if isinstance(target, dict) else target
        with self._lock:
            canonical = self._targets.get(identity)
            if (self._status in FINAL_STATUSES or canonical is None or identity != self._current_target_id
                    or self._attempt_id is None):
                raise EggThiefError('stale_result_identity')
            if isinstance(target, dict) and any(target.get(k) != canonical[k] for k in ('site_id', 'position', 'z')):
                raise EggThiefError('result_target_changed')
            if identity in self._results:
                old = self._results[identity]
                if old['status'] == status and old['reason_code'] == reason_code:
                    return deepcopy(old)
                raise EggThiefError('attempt_already_recorded')
            stamp = _now()
            if kibo_cycle_start(stamp) != self._plan['cycle_start']:
                raise EggThiefError('result_cycle_changed')
            if evidence is not None:
                digest(evidence)
            daily = self._service._read_daily(self._plan['map_id'], self._plan['cycle_start'])
            prior = next((r for r in daily['items'] if r['target_id'] == identity), {})
            item = dict(target_id=identity, site_id=canonical['site_id'], position=deepcopy(canonical['position']),
                source_refs=sorted(set(canonical['source_refs'] + prior.get('source_refs', []))),
                status=status, reason_code=str(reason_code), detail=str(detail), attempt_id=self._attempt_id,
                run_id=self.run_id, updated_at=stamp)
            if evidence is not None:
                item['evidence'] = deepcopy(evidence)
            daily['items'] = [r for r in daily['items'] if r['target_id'] != identity] + [item]
            daily['items'].sort(key=lambda r: r['target_id'])
            if len(daily['items']) > MAX_DAILY_ITEMS:
                raise EggThiefError('results_too_large')
            daily['revision'] += 1
            _atomic_json(self._service._daily_path(self._plan['map_id'], self._plan['cycle_start']), daily,
                         max_bytes=MAX_DAILY_BYTES)
            self._results[identity] = item
            self._results_revision = daily['revision']
            self._updated_at = item['updated_at']
            self._skip = None
            self._sync_skip_state()
            self._save_manifest()
            return deepcopy(item)

    def finish(self, status, reason=''):
        if status not in FINAL_STATUSES:
            raise EggThiefError('invalid_finish_status')
        with self._lock:
            if self._status in FINAL_STATUSES:
                return self.snapshot()
            if self.cancel_event.is_set() and status == 'completed':
                status = 'cancelled'
            elif status == 'completed' and len(self._results) != len(self._targets):
                status, reason = 'failed', 'incomplete_run'
            self._status = self._phase = status
            self._reason = str(reason)
            self._updated_at = time.time()
            self._skip = None
            self._sync_skip_state()
            self._save_manifest()
            return self.snapshot()

    def cancel(self):
        # A writer may hold the shared lock while fsync/replace is stalled. The
        # executor must see cancellation before we wait for that lock or snapshot.
        if self._status not in FINAL_STATUSES:
            self.cancel_event.set()
        with self._lock:
            if self._status not in FINAL_STATUSES:
                self._status = 'cancelling'
                self._updated_at = time.time()
                self._sync_skip_state()
            # Persist on the normal phase/finish path, never on the stop caller.
            return self.snapshot()

    def snapshot(self):
        with self._lock:
            return dict(run_id=self.run_id, map_id=self._plan['map_id'], cycle_start=self._plan['cycle_start'],
                status=self._status, phase=self._phase, current_target_id=self._current_target_id,
                attempt_id=self._attempt_id, completed=len(self._results), total=len(self._targets),
                success_count=sum(r['status'] == 'success' for r in self._results.values()),
                failed_count=sum(r['status'] == 'failed' for r in self._results.values()),
                skipped_count=sum(r['status'] == 'skipped' for r in self._results.values()),
                results_revision=self._results_revision, reason=self._reason, detail=self._detail,
                created_at=self._created_at, updated_at=self._updated_at,
                cancel_requested=self.cancel_event.is_set(), skip_requested=self._skip is not None)
