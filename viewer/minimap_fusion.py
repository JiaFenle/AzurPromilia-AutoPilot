"""只读融合巡航小地图复检。原始观测、人工标记和每帧检测结果各自独立。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math
import re

from viewer.cache import indexed_json_files
from viewer.trial_discoveries import _read, _safe, image_descriptor


def replay_run(viewer, mid, run):
    """只重算已结束巡航的派生结果；清单、原图和实时观测保持不变。"""
    from src.image.actual_special_kibo import ActualSpecialKiboDetector
    from src.map.patrol_minimap_review import PatrolMinimapReview

    if mid not in viewer.maps or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', run):
        raise ValueError('无效的地图或巡航编号')
    folder = viewer.root/'checkpoints/short_full_patrol'/run
    directory = folder/'minimap_review'
    report = _read(viewer.root, viewer.json_cache, folder/'summary.json')
    doc = _read(viewer.root, viewer.json_cache, directory/'results.json')
    manifest = _safe(viewer.root, directory/'frames.jsonl')
    if (report.get('finalized') is not True or report.get('map_id') != mid
            or report.get('run_id') not in (None, run) or doc.get('map_id') != mid
            or not isinstance(doc.get('frames'), list) or not doc['frames']
            or doc.get('saved') != len(doc['frames']) or manifest.stat().st_size > 32*1024*1024):
        raise ValueError('请选择同一地图上已结束且有留图的巡航')
    review = PatrolMinimapReview(folder, mid, doc['units_per_meter'], doc['interval_m'])
    detector = ActualSpecialKiboDetector(viewer.root/'assets/map/special_kibo_core8_source.png', offline=True)
    result = review.finish(detector, previous=doc)
    # 冷历史目录的签名通常保留 15 秒。手动复检后立即刷新两个类别及 HTTP 缓存。
    with viewer._resp_cache_lock:
        viewer._stat_sig_cache = {}
        viewer._resp_cache.clear()
    return result


@dataclass(frozen=True)
class Hit:
    row: dict
    index: int
    stamp: float
    cycle: int
    pose: tuple
    bearing: float
    anchor: tuple | None
    center: tuple
    score: float


def _number(value):
    return type(value) in (int, float) and abs(value) < 1e12


def _point(p):
    return isinstance(p, (list, tuple)) and len(p) == 2 and all(map(_number, p))


def _angle(pose, target, bearing):
    direction = math.degrees(math.atan2(target[0]-pose[0], target[1]-pose[1]))
    return abs((direction - bearing + 180) % 360 - 180)


def _hits(frames, mid, run, cycle, units, radius, kind):
    from viewer.data import kibo_cycle_start
    from src.image.minimap_special_icon import minimap_icon_geometry
    from src.map.special_kibo_sightings import _minimap_evidence

    by_route = defaultdict(list)
    for index, f in enumerate(frames):
        if not isinstance(f, dict) or not f.get(kind) or f.get('error') or f.get('map_id') != mid:
            continue
        pose, err, stamp = f.get('position'), f.get('pose_error_units'), f.get('captured_at')
        route, fid = f.get('route_id'), f.get('frame_id')
        if (not _point(pose) or f.get('pose_verified') is not True or not _number(err)
                or not 0 <= err <= 5*units or not _number(stamp)
                or not isinstance(route, str) or not route or not isinstance(fid, str)
                or not fid.startswith(run+':') or not re.fullmatch(r'minimap_\d{6}\.png', str(f.get('image')))
                or not isinstance(f[kind], list) or len(f[kind]) > 24):
            continue
        day = kibo_cycle_start(stamp)
        if cycle is not None and cycle != day:
            continue
        size, crop = f.get('frame_size'), f.get('crop_xywh')
        if (not _point(size) or not isinstance(crop, list) or len(crop) != 4
                or not all(type(v) is int and 0 <= v <= 8192 for v in [*size, *crop])):
            continue
        w, h = size
        x, y, cw, ch = crop
        if not w or not h or x+cw > w or y+ch > h:
            continue
        (cx, cy), _ = minimap_icon_geometry(w, h)
        for icon in f[kind]:
            if not isinstance(icon, dict) or not _point(icon.get('center')):
                continue
            score = icon.get('confidence') if kind == 'special' else 1.
            if not _number(score) or not .90 <= score <= 1:
                continue
            ix, iy = icon['center']
            if not (0 <= ix < cw and 0 <= iy < ch):
                continue
            center = (x+ix, y+iy)
            offset = (center[0]-cx, center[1]-cy)
            if not 5 <= math.hypot(*offset)*1080/h <= 78:
                continue
            projection, info = _minimap_evidence(center, offset, width=w, height=h, radius_m=radius,
                units=units, pose=pose, pose_error=err, pose_verified=True)
            by_route[(route, day)].append(Hit(f, index, stamp, day, tuple(pose),
                info['icon']['bearing_deg'], projection.position, center, score))
    return by_route


def _intersection(a, b, units):
    """近心帧提供距离约束；贴边帧只有方向。拒绝反向、近平行和远离锚点的交会。"""
    if a.anchor is None or not 5 <= math.dist(a.pose, b.pose)/units <= 200:
        return None
    if b.anchor is not None and math.dist(a.anchor, b.anchor) > 8*units:
        return None
    if _angle(b.pose, a.anchor, b.bearing) > 8:
        return None
    alpha, beta = math.radians(a.bearing), math.radians(b.bearing)
    det = math.sin(alpha-beta)
    if abs(det) < .30:
        if b.anchor is None:
            return None
        return tuple((x+y)/2 for x,y in zip(a.anchor, b.anchor))
    distance = ((b.pose[0]-a.pose[0])*math.cos(beta) - (b.pose[1]-a.pose[1])*math.sin(beta))/det
    xy = (a.pose[0]+distance*math.sin(alpha), a.pose[1]+distance*math.cos(alpha))
    if not 0 < distance <= 50*units or math.dist(xy, a.anchor) > 8*units:
        return None
    if not 0 < math.dist(xy, b.pose) <= 195*units or _angle(b.pose, xy, b.bearing) > 1:
        return None
    if b.anchor is not None and math.dist(xy, b.anchor) > 8*units:
        return None
    return xy


def _pairs(hits, units):
    # 同一帧中存在两个可解释同一落点的图标时，不拿其中一个猜测身份。
    hits.sort(key=lambda f: f.stamp)
    pairs = []
    for i, first in enumerate(hits):
        for j in range(i+1, len(hits)):
            second = hits[j]
            if second.stamp-first.stamp > 25:
                break
            if (second.stamp-first.stamp < .35 or first.row['frame_id'] == second.row['frame_id']
                    or first.row['image'] == second.row['image']):
                continue
            a,b = (first,second) if first.anchor is not None else (second,first)
            pos = _intersection(a,b,units)
            if pos is not None:
                pairs.append((a, b, pos))
    by_hit = defaultdict(list)
    for a, b, pos in pairs:
        by_hit[id(a)].append((b.index, pos))
        by_hit[id(b)].append((a.index, pos))
    for a, b, pos in pairs:
        if all(sum(idx == other.index for idx, _ in by_hit[id(hit)]) == 1 and
               all(math.dist(p, pos) <= 8*units for _, p in by_hit[id(hit)])
               for hit, other in ((a, b), (b, a))):
            yield a, b, [round(n, 2) for n in pos]


def _matches(view, route, a, b, pos, units):
    raw = view['raw_record']
    if view['cycle_start'] != a.cycle or view['spans_refresh'] or raw.get('route_id') not in (None, route):
        return False
    start, end = view.get('first_seen'), view.get('last_seen')
    if not (_number(start) and _number(end) and min(a.stamp,b.stamp)-6 <= end
            and max(a.stamp,b.stamp)+6 >= start):
        return False
    if _point(view.get('position')):
        return math.dist(view['position'], pos) <= 10*units
    pose, angle = raw.get('player_pose'), view.get('bearing_deg')
    if _point(pose) and _number(angle):
        return math.dist(pose, pos) <= 195*units and _angle(pose, pos, angle) <= 10
    return any(_point(c.get('position')) and math.dist(c['position'],pos) <= 8*units
               for c in view.get('candidates', ()))


def _blocked(view):
    return (view.get('dismissed') or view.get('excluded_from_special') or view.get('classification_excluded')
            or view.get('boss_suspect') or view.get('coordinate_correction') or view.get('minimap_review')
            or view.get('classification_provenance', {}).get('kind') == 'sidecar'
            or view.get('discovery_state') == 'pending')

def _apply(viewer, mid, run, kind, views, route, a, b, pos, units, path, allow_recovery):
    from viewer.data import sighting_view

    def distinct_icon(view):
        for prev in view.get('minimap_review', {}).get('frames', ()):
            for hit in (a, b):
                if (prev['frame_id'] == hit.row['frame_id'] and
                        math.dist(prev['center'], hit.center) > 6*hit.row['frame_size'][1]/1080):
                    return True
        return False

    peers = [v for v in views if not distinct_icon(v)]
    matching = [v for v in peers if _matches(v, route, a, b, pos, units)]
    if len(matching) > 1:
        return
    if matching:
        view = matching[0]
        if _blocked(view) or (view['position'] is not None and view.get('suspected') is not True):
            return
        action = 'confirmed' if view.get('suspected') else 'located'
    else:
        # 只补录强分类的特殊奇波。蛋模板单独命中不足以创建可执行的蛋巢。
        if (kind != 'special' or not allow_recovery or min(a.score,b.score) < .97
                or any(v['cycle_start'] == a.cycle and (
                    (_point(v.get('position')) and math.dist(v['position'], pos) <= 12*units)
                    or (_number(v.get('first_seen')) and _number(v.get('last_seen')) and
                        v['first_seen'] <= max(a.stamp,b.stamp)+6 and v['last_seen'] >= min(a.stamp,b.stamp)-6))
                    for v in peers)):
            return
        action = 'recovered'
    pictures = [image_descriptor(viewer.root, mid, run, 'minimap', h.index, h.row) for h in (a,b)]
    if not all(p['status'] == 'available' for p in pictures):
        return
    if action == 'recovered':
        ident = f"review_{a.index+1:06d}_{round(a.center[0])}_{round(a.center[1])}"
        raw = dict(id=ident, run_id=run, map_id=mid, route_id=route, source='minimap_review',
                   first_seen=min(a.stamp,b.stamp), last_seen=max(a.stamp,b.stamp), observations=2,
                   classification='special', suspected=False, strict_special_witnesses=[a.row['frame_id'],b.row['frame_id']])
        view = sighting_view(raw, run, a.index, mid, units)
        view.update(excluded_from_special=False, dismissed=False,
                    source_provenance=dict(file=str(path), json_pointer=f'/frames/{a.index}',record_id=ident))
        views.append(view)
    proof = dict(action=action, run_id=run, position=pos, original=view.get('evidence_image'),
                 original_kind=view.get('evidence_image_kind'),
                 frames=[dict(frame_id=h.row['frame_id'], image=h.row['image'], captured_at=h.stamp,
                              center=list(h.center), pose=list(h.pose), bearing_deg=round(h.bearing,2), descriptor=pic)
                         for h,pic in zip((a,b),pictures)])
    if view['position'] is None:
        view.update(position=pos, position_allowed=True, bearing_only=False, discovery_state='located',
                    coordinate_status='minimap_review', position_source='minimap_review',
                    projection_reason=None, position_timestamp=a.stamp, uncertainty_units=8*units,
                    position_gate=dict(eligible=True, method='minimap_review'),
                    position_provenance=dict(source_field='minimap_review', player_pose_verified=True,
                                             icon=dict(center=list(a.center)), **proof))
        if kind == 'eggs':
            view['world_estimate'] = pos
    view.update(suspected=False, suspected_reason=None, minimap_review=proof,
                classification='special' if kind=='special' else 'egg',
                evidence_image=pictures[0], evidence_image_kind='minimap')


def fuse_reviews(viewer, mid, records, *, cycle=None, live_run=None, eggs=False):
    """返回当前范围内可复检的记录，按 run 分区，永不把新证据写进原文件。"""
    from viewer.data import kibo_cycle_start

    base = viewer.root/'checkpoints/short_full_patrol'
    by_run = defaultdict(list)
    for v in records:
        by_run[v['run_id']].append(v)
    runs = []
    kind = 'eggs' if eggs else 'special'
    for path, _ in indexed_json_files(base, '*/minimap_review/results.json'):
        folder = path.parent.parent
        run = folder.name
        if run == live_run:
            continue
        try:
            doc = _read(viewer.root, viewer.json_cache, path)
            frames = doc.get('frames')
            units = doc.get('units_per_meter')
            if (doc.get('map_id') != mid or not isinstance(frames,list) or not frames
                    or not _number(units) or not .01 <= units <= 1000):
                continue
            times = [r['captured_at'] for r in frames if isinstance(r,dict) and _number(r.get('captured_at'))
                     and (cycle is None or kibo_cycle_start(r['captured_at']) == cycle)]
            if not times:
                continue
            source = _read(viewer.root, viewer.json_cache, folder/'special_icons/sightings.json')
            if source.get('map_id') != mid or not isinstance(source.get('sightings'), list):
                continue
            radius = source.get('minimap_radius_m',60)
            if not _number(radius) or not 10 <= radius <= 150 or source.get('units_per_meter',units) != units:
                continue
            views = by_run[run]
            count = len(views)
            # Distance samples contain no world marker. They can refine an approved target's
            # location, but cannot create a new special in a dual-confirmation patrol.
            allow = (not source.get('require_first_review')
                     and not viewer.coordinate_corrections(run,mid).get('kinds',{}).get('sightings'))
            hits = _hits(frames,mid,run,cycle,units,radius,kind)
            for (route, _), batch in hits.items():
                for a,b,pos in _pairs(batch,units):
                    _apply(viewer,mid,run,kind,views,route,a,b,pos,units,path,allow)
            records.extend(views[count:])
            runs.append(dict(run_id=run, last_seen=max(times), saved=len(frames),
                             reviewed=doc.get('reviewed'), interval_m=doc.get('interval_m'),
                             merged=sum(bool(v.get('minimap_review')) for v in views)))
        except (OSError, ValueError, TypeError, OverflowError):
            # 一个损坏或被移除的复检文件不能影响实时记录与其他巡航。
            continue
    return sorted(runs, key=lambda run: run['last_seen'], reverse=True)
