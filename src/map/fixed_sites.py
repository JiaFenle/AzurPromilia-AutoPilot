"""固定来源点表的只读加载与保守关联；目录缺项不否定真实发现。

调用方在启动时调用一次 ``load_fixed_sites``，把返回的快照交给 journal。
两个关联 helper 只消费该快照，不读盘、不联网，不改变导航的每米单位。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_SITES = 4096
MAX_CANDIDATES = 16
MAX_MAP_COORDINATE = 32768.0
PROJECTION_TOLERANCE = .11
PROJECTION = {
    'id': 'ap-map-8k-pixel-center-v1', 'width': 8192, 'height': 8192,
    'formula': 'x=pixel_x-4096;y=4096-pixel_y',
}
COVERAGE = 'source_snapshot_not_exhaustive'
BOSS_KINDS = frozenset(('boss_world', 'boss_elite', 'boss_minor'))
PUZZLE_KINDS = frozenset(('exploration_challenge', 'kibo_puzzle'))
SITE_KINDS = BOSS_KINDS | PUZZLE_KINDS | {'egg', 'habitat'}
_MAP_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z')
_SHA256 = re.compile(r'[a-fA-F0-9]{64}\Z')
_RESERVED = {'CON', 'PRN', 'AUX', 'NUL'} | {
    f'{name}{number}' for name in ('COM', 'LPT') for number in range(1, 10)
}


class _Invalid(ValueError):
    """仅在模块内部传递固定短原因，不将路径或原始异常暴露给调用方。"""


def _require(condition, reason):
    if not condition:
        raise _Invalid(reason)


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _vector(value, length, *, bound=None):
    if not isinstance(value, (list, tuple)) or len(value) != length:
        return None
    if not all(_finite(v) and (bound is None or abs(v) <= bound) for v in value):
        return None
    return tuple(float(v) for v in value)


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip())
            and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value))


def _map_id(value):
    return isinstance(value, str) and bool(_MAP_ID.fullmatch(value)) and value.upper() not in _RESERVED


def _empty(status, reason, map_id):
    return dict(status=status, reason=reason, map_id=map_id if _map_id(map_id) else None,
                sites=(), eggs=(), bosses=(), habitats=(), puzzles=(), fingerprint=None)


def _catalog_path(data_root, map_id):
    _require(_map_id(map_id), 'invalid_map_id')
    root = Path(data_root)
    _require('..' not in root.parts, 'unsafe_path')
    # UNC/设备路径会访问远端或特殊设备，不属于本地数据根。
    _require(not str(root).startswith(('\\\\', '//')), 'unsafe_path')
    _require(not any(':' in part for part in root.parts if part != root.anchor), 'unsafe_path')
    return Path(os.path.abspath(root)) / 'assets' / 'map' / 'fixed_sites' / f'{map_id}.json'


def _path_state(path):
    """自根逐级 lstat，拒绝所有祖先链接、Windows junction/reparse 和特殊文件。"""
    states = []
    components = (*reversed(path.parents), path)
    for component in components:
        info = component.lstat()
        _require(not stat.S_ISLNK(info.st_mode)
                 and not (getattr(info, 'st_file_attributes', 0) & 0x400), 'unsafe_path')
        _require(stat.S_ISREG(info.st_mode) if component == path else stat.S_ISDIR(info.st_mode),
                 'not_regular_file' if component == path else 'unsafe_path')
        states.append(info)
    return states


def _identity(info):
    # Windows lstat/fstat 的 ctime 语义曾不一致；这里只比较文件身份。
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)


def _same_file(before, after):
    return (_identity(before) == _identity(after) and before.st_size == after.st_size
            and before.st_mtime_ns == after.st_mtime_ns)


def _read_snapshot(path, before):
    _require(before[-1].st_size <= MAX_FILE_BYTES, 'file_too_large')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    flags |= getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        opened = os.fstat(stream.fileno())
        _require(stat.S_ISREG(opened.st_mode)
                 and not (getattr(opened, 'st_file_attributes', 0) & 0x400), 'unsafe_path')
        _require(_same_file(before[-1], opened), 'file_changed')
        current = _path_state(path)
        _require([_identity(info) for info in before] == [_identity(info) for info in current]
                 and _same_file(current[-1], opened), 'file_changed')
        raw = stream.read(MAX_FILE_BYTES + 1)  # 唯一一次内容读取；不信任预读 stat 大小。
        _require(len(raw) <= MAX_FILE_BYTES, 'file_too_large')
        _require(len(raw) == opened.st_size and _same_file(opened, os.fstat(stream.fileno())),
                 'file_changed')
        after = _path_state(path)
        _require([_identity(info) for info in before] == [_identity(info) for info in after]
                 and _same_file(opened, after[-1]), 'file_changed')
    return raw


def _object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, 'duplicate_json_key')
        result[key] = value
    return result


def _nonfinite_constant(_value):
    raise _Invalid('nonfinite_json')


def _finite_json(value, depth=0):
    _require(depth <= 16, 'json_too_deep')
    if isinstance(value, dict):
        for child in value.values():
            _finite_json(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _finite_json(child, depth + 1)
    elif type(value) is float:
        _require(math.isfinite(value), 'nonfinite_json')
    elif type(value) is int:
        _require(abs(value) <= 2**53 - 1, 'integer_out_of_range')


def _validate(document, map_id):
    _require(isinstance(document, dict), 'invalid_schema')
    _require(type(document.get('schema')) is int and document['schema'] == 1, 'invalid_schema')
    _require(document.get('map_id') == map_id, 'map_id_mismatch')
    source = document.get('source')
    _require(isinstance(source, dict), 'invalid_source')
    _require(_text(source.get('url'), 2048), 'invalid_source_url')
    url = urlsplit(source['url'])
    _require(url.scheme in ('http', 'https') and bool(url.hostname)
             and url.username is None and url.password is None, 'invalid_source_url')
    _require(isinstance(source.get('sha256'), str) and bool(_SHA256.fullmatch(source['sha256'])),
             'invalid_source_sha256')
    _require(source.get('version') == '0.3.0' and _text(source.get('acquired_at'), 128), 'invalid_source')
    projection = document.get('projection')
    _require(isinstance(projection, dict) and all(projection.get(k) == v for k, v in PROJECTION.items())
             and type(projection.get('width')) is int and type(projection.get('height')) is int,
             'invalid_projection')
    _require(document.get('coverage') == COVERAGE, 'invalid_coverage')
    entries = document.get('sites')
    _require(isinstance(entries, list) and len(entries) <= MAX_SITES, 'invalid_sites_count')
    sites, source_ids, site_ids = [], set(), set()
    for entry in entries:
        _require(isinstance(entry, dict), 'invalid_site')
        site_id, source_id, kind = entry.get('site_id'), entry.get('source_id'), entry.get('kind')
        _require(_text(site_id, 160), 'invalid_site_id')
        _require(type(source_id) is int and source_id >= 0, 'invalid_source_id')
        _require(source_id not in source_ids and site_id not in site_ids, 'duplicate_site_id')
        _require(isinstance(kind, str) and kind in SITE_KINDS, 'invalid_site_kind')
        _require(_text(entry.get('name'), 512), 'invalid_site_name')
        position = _vector(entry.get('position'), 2, bound=MAX_MAP_COORDINATE)
        pixel = _vector(entry.get('source_pixel'), 2, bound=MAX_MAP_COORDINATE)
        world = _vector(entry.get('source_world'), 3)
        _require(position is not None and pixel is not None and world is not None, 'invalid_coordinates')
        _require(abs(position[0] - (pixel[0] - 4096)) <= PROJECTION_TOLERANCE + 1e-9
                 and abs(position[1] - (4096 - pixel[1])) <= PROJECTION_TOLERANCE + 1e-9,
                 'projection_mismatch')
        _require('icon' in entry and (entry['icon'] is None or _text(entry['icon'], 512)), 'invalid_icon')
        category = entry.get('category')
        _require(isinstance(category, list) and len(category) == 2
                 and all(_text(v, 128) or (type(v) is int and v >= 0) for v in category), 'invalid_category')
        sites.append(dict(site_id=site_id, source_id=source_id, kind=kind, name=entry['name'],
                          position=list(position), source_pixel=list(pixel), source_world=list(world),
                          icon=entry['icon'], category=list(category)))
        source_ids.add(source_id)
        site_ids.add(site_id)
    return dict(status='ok', reason='loaded', map_id=map_id, schema=1,
                source={key: source[key] for key in ('url', 'sha256', 'version', 'acquired_at')},
                projection=dict(PROJECTION), coverage=COVERAGE, sites=tuple(sites),
                eggs=tuple(s for s in sites if s['kind'] == 'egg'),
                bosses=tuple(s for s in sites if s['kind'] in BOSS_KINDS),
                habitats=tuple(s for s in sites if s['kind'] == 'habitat'),
                puzzles=tuple(s for s in sites if s['kind'] in PUZZLE_KINDS))


def load_fixed_sites(data_root, map_id) -> dict:
    """读取固定路径的 schema 1 快照；缺失/无效均返回空分类和短原因，不写盘。

    ``fingerprint`` 是本次实际读取的完整 JSON 字节的 SHA256；与来源下载物的
    ``source.sha256`` 分开。成功后由调用方持有快照，禁止在逐帧路径重复调用。
    """
    try:
        path = _catalog_path(data_root, map_id)
        try:
            before = _path_state(path)
        except FileNotFoundError:
            return _empty('missing', 'not_found', map_id)
        raw = _read_snapshot(path, before)
        document = json.loads(raw.decode('utf-8'), object_pairs_hook=_object,
                              parse_constant=_nonfinite_constant)
        _finite_json(document)
        result = _validate(document, map_id)
        result['fingerprint'] = hashlib.sha256(raw).hexdigest()
        return result
    except _Invalid as exc:
        return _empty('invalid', str(exc), map_id)
    except (UnicodeError, ValueError, RecursionError):
        return _empty('invalid', 'invalid_json_or_path', map_id)
    except (OSError, TypeError, OverflowError):
        return _empty('invalid', 'unreadable_catalog', map_id)


def _entries(catalog, group, kinds):
    if not isinstance(catalog, dict) or catalog.get('status') != 'ok':
        return ()
    rows = catalog.get(group)
    if not isinstance(rows, (list, tuple)) or len(rows) > MAX_SITES:
        return ()
    return (row for row in rows if isinstance(row, dict) and isinstance(row.get('kind'), str)
            and row['kind'] in kinds and _text(row.get('site_id'), 160)
            and _vector(row.get('position'), 2, bound=MAX_MAP_COORDINATE) is not None)


def merge_boss_sites(existing, catalog) -> list:
    """保留旧 Boss 所有字段；1 地图单位内仅补目录身份，新增来源 Boss 按旧 kind 映射。"""
    merged = deepcopy(list(existing or ()))
    for site in _entries(catalog, 'bosses', BOSS_KINDS):
        matches = []
        for old in merged:
            point = _vector((old.get('x'), old.get('y')), 2) if isinstance(old, dict) else None
            if point is not None and math.dist(point, site['position']) <= 1.0 + 1e-9:
                matches.append(old)
        if matches:
            for old in matches:
                old.setdefault('catalog_site_id', site['site_id'])
                old.setdefault('catalog_kind', site['kind'])
        else:
            merged.append(dict(name=site.get('name', ''), x=site['position'][0], y=site['position'][1],
                               kind='minor' if site['kind'] == 'boss_minor' else 'teleport',
                               catalog_site_id=site['site_id'], catalog_kind=site['kind']))
    return merged


def _record_projection(record, units):
    """仅复验记录自己的原帧几何与位姿，不借用旧锚/历史帧/当前玩家位置。"""
    _require(record.get('player_pose_verified') is True, 'pose_unverified')
    pose = _vector(record.get('player_pose'), 2)
    error = record.get('player_pose_uncertainty_units')
    _require(pose is not None, 'pose_unavailable')
    _require(_finite(error) and 0 <= error / units <= 10., 'pose_uncertain')
    icon, scale = record.get('icon'), record.get('scale_assumption')
    _require(isinstance(icon, dict) and isinstance(scale, dict), 'missing_icon_geometry')
    offset, center = _vector(icon.get('pixel_offset'), 2), _vector(icon.get('center'), 2)
    size = record.get('frame_size')
    _require(offset is not None and center is not None and isinstance(size, (list, tuple))
             and len(size) == 2 and all(type(v) is int and 0 < v <= 16384 for v in size),
             'invalid_icon_geometry')
    _require(scale.get('north_up') is True, 'unsupported_orientation')
    radius, radius_m = scale.get('effective_radius_px'), scale.get('radius_m')
    _require(_finite(radius) and radius > 0 and _finite(radius_m) and radius_m > 0,
             'invalid_icon_scale')
    _require(type(icon.get('edge_clamped')) is bool and type(record.get('edge_clamped')) is bool,
             'invalid_edge_flag')
    # 延迟导入，单纯加载点表不导入图像/配准模块，更不会加载识别模型。
    from src.image.minimap_special_icon import minimap_icon_edge_clamped, minimap_icon_geometry
    from src.map.tracker import project_minimap_icon
    map_center, expected_radius = minimap_icon_geometry(*size)
    _require(abs(radius - expected_radius) <= 1e-6
             and math.dist(offset, (center[0] - map_center[0], center[1] - map_center[1])) <= .11,
             'icon_geometry_mismatch')
    edge = (record['edge_clamped'] or icon['edge_clamped']
            or minimap_icon_edge_clamped(offset, scale=size[1] / 1080.))
    projection = project_minimap_icon(offset, pixel_radius=radius, radius_m=radius_m,
        units_per_meter=units, pose=pose, pose_error=error, pose_verified=True, edge_clamped=edge)
    _require(projection.pose_usable and projection.apparent_distance_m is not None,
             'invalid_projection')
    return projection, offset


def _candidate(site):
    return dict(site_id=site['site_id'], source_id=site.get('source_id'),
                name=site.get('name', ''), kind=site['kind'])


def score_catalog_sites_joint(record, sites, *, units_per_meter, ground_z_fn=None,
                              current_pose=None, current_bearing_deg=None,
                              error_m=3.0, merge_radius_m=38.0,
                              allow_region_merge=True) -> dict:
    """多帧 2D 方位射线 + 多帧 3D 浮标球面距离联合打分器（奇波蛋与特殊奇波共用）。

    - 2D 射线：汇总 `bearing_track`（兼容 `pose` 与 `player_pose`）及当前帧方位，计算命中率、平均角误差与视差张角。
    - 3D 球面距：汇总 `world_3d_history`、`world_3d_range`、`ocr_distance_m`，在真实 `(x, y, z)` 空间计算球面距离残差。
    - 区域合并：当多个高分竞争点彼此物理距离 `<= merge_radius_m` 时，直接输出 `status='region_merged'`
      与加权质心，接入既有「奇波蛋区域 / 特殊奇波区域」渲染链路，消除相邻点抢权重导致的双图标叠加。
    """
    units = float(units_per_meter)
    row = record if isinstance(record, dict) else {}
    site_list = [
        s for s in (sites or ())
        if isinstance(s, dict) and isinstance(s.get('position'), (list, tuple))
        and len(s['position']) >= 2 and _vector(s['position'][:2], 2) is not None
    ]
    if not site_list or not (_finite(units) and units > 0):
        return dict(status='unmatched', reason='no_sites', candidates=[], total_candidates=0, evidence={})
    from src.map.bearing_catalog import egg_range_limit
    limit = egg_range_limit(row, units)
    if limit is not None:
        site_list = [site for site in site_list if not limit.excludes(site['position'])]
        if not site_list:
            return dict(status='unmatched', reason='egg_range_conflict', candidates=[], total_candidates=0,
                        evidence=dict(horizontal_limit_m=limit.max_units / units))

    from src.map.special_identity import corroborated_anchor
    anchor = corroborated_anchor(row, units)
    if anchor:
        # 不能用远处同方位刷新点覆盖已由多帧证实的小地图实测值。
        site_list = [s for s in site_list if math.dist(s['position'][:2], anchor) <= 2 * units]
        if not site_list:
            return dict(status='unmatched', reason='conflicts_with_minimap_anchor',
                        candidates=[], total_candidates=0, evidence=dict(anchor=list(anchor)))

    # 1) 收集多帧 2D 方位观测：(px, py, bearing_deg_north_cw)
    rays_2d = []
    for entry in (row.get('bearing_track') or ()):
        if not isinstance(entry, dict):
            continue
        ep = _vector(entry.get('pose'), 2) or _vector(entry.get('player_pose'), 2)
        eb = entry.get('bearing_deg')
        if ep is not None and _finite(eb):
            rays_2d.append((float(ep[0]), float(ep[1]), float(eb) % 360.0))
    if current_pose is not None and current_bearing_deg is not None and _finite(current_bearing_deg):
        cp = _vector(current_pose, 2)
        if cp is not None:
            cb = float(current_bearing_deg) % 360.0
            if not rays_2d or math.hypot(cp[0] - rays_2d[-1][0], cp[1] - rays_2d[-1][1]) > 0.5 * units or abs((cb - rays_2d[-1][2] + 180.0) % 360.0 - 180.0) > 1.0:
                rays_2d.append((float(cp[0]), float(cp[1]), cb))

    # 2) 收集多帧 3D 浮标球面距离观测：(px, py, pz_or_None, d_3d_m, d_horiz_m_or_None)
    obs_3d = []
    seen_3d_keys = set()
    slant_limits = []

    def _add_3d(h):
        if not isinstance(h, dict):
            return
        hp = _vector(h.get('player_pose'), 2) or _vector(h.get('pose'), 2)
        d3 = h.get('d_3d_m')
        dh = h.get('d_horiz_m')
        if hp is None or not (_finite(d3) and 1.0 <= float(d3) <= 220.0):
            return
        pz = float(h['player_z']) if _finite(h.get('player_z')) else None
        dh_f = float(dh) if (_finite(dh) and 1.0 <= float(dh) <= 220.0) else None
        key = (round(hp[0], 1), round(hp[1], 1), round(float(d3), 1))
        if key in seen_3d_keys:
            return
        seen_3d_keys.add(key)
        if h.get('height_verified') is False or pz is None:
            # 高度未知的斜距只是水平距离的上限，不贡献正向命中。
            slant_limits.append((hp, float(d3)))
            return
        obs_3d.append((float(hp[0]), float(hp[1]), pz, float(d3), dh_f))

    for h in (row.get('world_3d_history') or ()):
        _add_3d(h)
    if isinstance(row.get('world_3d_range'), dict):
        _add_3d(row['world_3d_range'])
    if not obs_3d and _finite(row.get('ocr_distance_m')) and 1.0 <= float(row['ocr_distance_m']) <= 220.0:
        pp = _vector(current_pose, 2) or _vector(row.get('player_pose'), 2)
        if pp is not None:
            slant_limits.append((pp, float(row['ocr_distance_m'])))

    n_2d = len(rays_2d)
    n_3d = len(obs_3d)
    if n_2d == 0 and n_3d == 0:
        return dict(status='unlocated', reason='no_observations', candidates=[], total_candidates=0, evidence={})

    baseline_m = 0.0
    if n_2d >= 2:
        pts_2d = [(r[0], r[1]) for r in rays_2d]
        baseline_m = max(math.hypot(a[0] - b[0], a[1] - b[1]) for a in pts_2d for b in pts_2d) / units
    elif n_3d >= 2:
        pts_3d = [(o[0], o[1]) for o in obs_3d]
        baseline_m = max(math.hypot(a[0] - b[0], a[1] - b[1]) for a in pts_3d for b in pts_3d) / units

    # 3) 对每个目录候选点做 2D + 3D 联合打分
    scored = []
    for site in site_list:
        pos = site['position']
        sx, sy = float(pos[0]), float(pos[1])
        sz = float(pos[2]) if len(pos) >= 3 and _finite(pos[2]) else None
        if sz is None and callable(ground_z_fn):
            try:
                gz = ground_z_fn((sx, sy))
                if _finite(gz):
                    sz = float(gz)
            except Exception:
                sz = None

        if slant_limits and all(math.dist((sx, sy), p) / units > d + 18. for p, d in slant_limits):
            continue
        hits_2d = 0
        err_2d_sum = 0.0
        angs_2d = []
        if n_2d > 0:
            for px, py, brg in rays_2d:
                rm = math.hypot(sx - px, sy - py) / units
                if rm < 1.0 or rm > 215.0:
                    err_2d_sum += 90.0
                    continue
                true_brg = math.degrees(math.atan2(sx - px, sy - py)) % 360.0
                diff = abs((true_brg - brg + 180.0) % 360.0 - 180.0)
                g_deg = max(8.0, min(20.0, math.degrees(math.atan2(12.0 + error_m, max(rm, 1.0)))))
                if diff <= g_deg:
                    hits_2d += 1
                    angs_2d.append(true_brg)
                err_2d_sum += min(diff, 90.0)
            mean_err_2d = err_2d_sum / n_2d
            hit_ratio_2d = hits_2d / n_2d
            if len(angs_2d) >= 2:
                angs_2d.sort()
                gaps = [(angs_2d[(j + 1) % len(angs_2d)] - angs_2d[j]) % 360.0 for j in range(len(angs_2d))]
                spread_deg = 360.0 - max(gaps)
            else:
                spread_deg = 0.0
        else:
            mean_err_2d = 0.0
            hit_ratio_2d = 0.0
            spread_deg = 0.0

        hits_3d = 0
        err_3d_sum = 0.0
        if n_3d > 0:
            for px, py, pz, d3, dh in obs_3d:
                d_horiz = math.hypot(sx - px, sy - py) / units
                if pz is not None and sz is not None:
                    pred_d3 = math.hypot(d_horiz, sz - pz)
                    res_m = abs(pred_d3 - d3)
                elif dh is not None:
                    res_m = abs(d_horiz - dh)
                else:
                    res_m = abs(d_horiz - d3)
                if res_m <= 18.0:
                    hits_3d += 1
                err_3d_sum += min(res_m, 60.0)
            mean_err_3d = err_3d_sum / n_3d
            hit_ratio_3d = hits_3d / n_3d
        else:
            mean_err_3d = 0.0
            hit_ratio_3d = 0.0

        # 基本门限：有 2D 观测时不允许背向点仅凭距离混入；无任何命中跳过
        if hits_2d == 0 and hits_3d == 0:
            continue
        if n_2d > 0 and hits_2d == 0 and mean_err_2d > 22.0:
            continue
        if n_3d > 0 and hits_3d == 0 and mean_err_3d > 26.0:
            continue

        w2 = min(n_2d, 12) * 1.0 if n_2d > 0 else 0.0
        w3 = min(n_3d, 12) * 1.6 if n_3d > 0 else 0.0
        cost_2d = (mean_err_2d / 8.0) ** 2 if n_2d > 0 else 0.0
        cost_3d = (mean_err_3d / 8.0) ** 2 if n_3d > 0 else 0.0
        joint_cost = (w2 * cost_2d + w3 * cost_3d) / max(w2 + w3, 1e-6)
        joint_score = (hits_2d * (1.0 + min(spread_deg, 90.0) / 45.0) + hits_3d * 2.5) / (1.0 + joint_cost)
        scored.append(dict(
            site=site, sx=sx, sy=sy, sz=sz,
            hits_2d=hits_2d, hit_ratio_2d=hit_ratio_2d, mean_err_2d=mean_err_2d, spread_deg=spread_deg,
            hits_3d=hits_3d, hit_ratio_3d=hit_ratio_3d, mean_err_3d=mean_err_3d,
            joint_cost=joint_cost, joint_score=joint_score,
        ))

    if not scored:
        return dict(status='unmatched', reason='no_catalog_candidate', candidates=[], total_candidates=0,
                    evidence=dict(n_2d=n_2d, n_3d=n_3d, baseline_m=round(baseline_m, 1)))

    scored.sort(key=lambda s: (-s['joint_score'], s['joint_cost'], str(s['site'].get('site_id') or '')))
    top = scored[0]
    ev = dict(
        n_2d=n_2d, n_3d=n_3d, baseline_m=round(baseline_m, 1),
        top_hits_2d=top['hits_2d'], top_hits_3d=top['hits_3d'],
        top_err_2d_deg=round(top['mean_err_2d'], 2),
        top_err_3d_m=round(top['mean_err_3d'], 2),
        top_spread_deg=round(top['spread_deg'], 1),
        top_score=round(top['joint_score'], 2),
    )
    cands = [dict(
        site_id=s['site'].get('site_id'),
        source_id=s['site'].get('source_id'),
        name=s['site'].get('name', ''),
        kind=s['site'].get('kind', ''),
        position=[round(s['sx'], 1), round(s['sy'], 1)],
        hits_2d=s['hits_2d'], hits_3d=s['hits_3d'],
        mean_err_2d_deg=round(s['mean_err_2d'], 2),
        mean_err_3d_m=round(s['mean_err_3d'], 2),
        joint_score=round(s['joint_score'], 2),
    ) for s in scored[:MAX_CANDIDATES]]

    dual_ok = (top['hits_2d'] >= 1 and top['hits_3d'] >= 1
               and top['mean_err_2d'] <= 15.0 and top['mean_err_3d'] <= 15.0)
    ray2d_ok = (top['hits_2d'] >= 3 and top['hit_ratio_2d'] >= 0.65
                and top['mean_err_2d'] <= 11.0 and (top['spread_deg'] >= 12.0 or baseline_m >= 12.0))
    sphere3d_ok = (top['hits_3d'] >= 2 and top['hit_ratio_3d'] >= 0.70
                   and top['mean_err_3d'] <= 10.0 and (n_2d == 0 or top['mean_err_2d'] <= 18.0))
    top_valid = dual_ok or ray2d_ok or sphere3d_ok

    if not top_valid:
        return dict(status='bearing_candidates' if len(scored) == 1 else 'ambiguous',
                    reason='insufficient_joint_evidence',
                    candidates=cands, total_candidates=len(scored), evidence=ev)

    competitors = [s for s in scored[1:]
                   if s['joint_score'] >= 0.62 * top['joint_score']
                   or s['joint_cost'] <= top['joint_cost'] + 0.65]
    if not competitors:
        reason = ('joint_2d_3d_confirmed' if dual_ok
                  else 'multiframe_2d_ray' if ray2d_ok
                  else 'multiframe_3d_sphere')
        return dict(
            status='associated', reason=reason,
            site_id=top['site'].get('site_id'),
            catalog_position=[round(top['sx'], 1), round(top['sy'], 1)],
            candidates=cands, total_candidates=1, evidence=ev,
        )

    close_comp = [s for s in competitors
                  if math.hypot(s['sx'] - top['sx'], s['sy'] - top['sy']) / units <= merge_radius_m]
    far_comp = [s for s in competitors
                if math.hypot(s['sx'] - top['sx'], s['sy'] - top['sy']) / units > merge_radius_m]
    if close_comp and not far_comp:
        if not allow_region_merge:
            reason = ('joint_2d_3d_confirmed' if dual_ok
                      else 'multiframe_2d_ray' if ray2d_ok
                      else 'multiframe_3d_sphere')
            return dict(
                status='associated', reason=reason,
                site_id=top['site'].get('site_id'),
                catalog_position=[round(top['sx'], 1), round(top['sy'], 1)],
                candidates=cands, total_candidates=1, evidence=ev,
            )
        cluster = [top] + close_comp
        w_sum = sum(max(0.1, s['joint_score']) for s in cluster)
        cx = sum(s['sx'] * max(0.1, s['joint_score']) for s in cluster) / w_sum
        cy = sum(s['sy'] * max(0.1, s['joint_score']) for s in cluster) / w_sum
        return dict(
            status='region_merged', reason='joint_region_merged',
            region_merged=True,
            region_site_count=len(cluster),
            region_site_ids=[s['site'].get('site_id') for s in cluster if s['site'].get('site_id')],
            site_id=top['site'].get('site_id'),
            catalog_position=[round(cx, 1), round(cy, 1)],
            candidates=cands, total_candidates=len(cluster), evidence=ev,
        )

    return dict(status='ambiguous', reason='multiple_distant_candidates',
                candidates=cands, total_candidates=len(scored), evidence=ev)


def associate_egg_site(record, catalog, *, units_per_meter, source_fresh=False, ground_z_fn=None) -> dict:
    """返回目录关联推测，不修改 record，不生成测量、人工确认或 coordinate_anchor。

    ``source_fresh`` 默认 False；只能由调用方核验这条记录的原 capture_timestamp
    后显式设置 True。要求完整同帧 icon/scale/frame_size/pose/map_id 元数据，近中心
    还须 world_estimate 及其不确定度与重新计算的投影一致。匹配门限为
    min(10m + 位姿误差, 投影不确定度)。贴边/外圈只有方向候选，无位置输出。
    """
    row = record if isinstance(record, dict) else {}
    cat = catalog if isinstance(catalog, dict) else {}
    evidence = dict(source=row.get('source'), capture_timestamp=(row.get('capture_timestamp')
                    if _finite(row.get('capture_timestamp')) else None), map_id=row.get('map_id'),
                    catalog_fingerprint=cat.get('fingerprint'), coverage=cat.get('coverage'))
    result = dict(status='unlocated', reason='invalid_record', kind='catalog_association',
                  source=row.get('source'), measurement=False, human_confirmed=False,
                  candidates=[], total_candidates=0, evidence=evidence)
    try:
        _require(isinstance(record, dict), 'invalid_record')
        _require(row.get('source') == 'minimap', 'source_not_minimap')
        _require(not row.get('world_confirmed') and row.get('world_marker_seen_at') is None
                 and row.get('coordinate_status') != 'screen_marker_only'
                 and row.get('projection_reason') != 'world_marker_no_range', 'mixed_sources')
        _require(_finite(row.get('capture_timestamp')), 'invalid_capture_timestamp')
        _require(source_fresh is True, 'source_not_fresh')
        _require(cat.get('status') == 'ok', 'catalog_unavailable')
        _require(_map_id(row.get('map_id')) and row['map_id'] == cat.get('map_id'), 'map_id_mismatch')
        _require(isinstance(cat.get('fingerprint'), str) and bool(_SHA256.fullmatch(cat['fingerprint'])),
                 'invalid_catalog_fingerprint')
        _require(_finite(units_per_meter) and units_per_meter > 0, 'invalid_units')
        units = float(units_per_meter)
        projection, offset = _record_projection(row, units)
        error_m = projection.pose_error / units
        evidence.update(source_fresh=True, catalog_source=deepcopy(cat.get('source')),
                        player_pose=list(projection.player_pose), player_pose_verified=True,
                        player_pose_uncertainty_units=projection.pose_error, units_per_meter=units,
                        pixel_offset=list(offset), scale_assumption=deepcopy(row['scale_assumption']),
                        frame_size=list(row['frame_size']), edge_clamped=projection.edge_clamped,
                        apparent_distance_m=projection.apparent_distance_m)
        hits = []
        if projection.position is not None:
            estimate = _vector(row.get('world_estimate'), 2)
            uncertainty = row.get('world_estimate_uncertainty_units')
            _require(estimate is not None and _finite(uncertainty) and uncertainty >= 0,
                     'missing_world_estimate')
            _require(math.dist(estimate, projection.position) <= .11
                     and abs(uncertainty - projection.uncertainty_units) <= .11,
                     'world_estimate_mismatch')
            gate_m = min(10. + error_m, uncertainty / units)
            _require(math.isfinite(gate_m), 'invalid_uncertainty')
            evidence.update(mode='near_center', association_gate_m=gate_m,
                            projection_uncertainty_units=projection.uncertainty_units)
            for site in _entries(cat, 'eggs', {'egg'}):
                distance_m = math.dist(estimate, site['position']) / units
                if distance_m <= gate_m:
                    hits.append((distance_m, site))
            hits.sort(key=lambda hit: (hit[0], hit[1]['site_id']))
            result['candidates'] = [dict(_candidate(site), distance_m=distance)
                                    for distance, site in hits[:MAX_CANDIDATES]]
            if len(hits) == 1:
                result.update(status='associated', reason='unique_near_center', site_id=hits[0][1]['site_id'],
                              catalog_position=list(hits[0][1]['position']))
        else:
            _require(math.hypot(*offset) > 0, 'invalid_bearing')
            bearing = math.degrees(math.atan2(offset[0], -offset[1])) % 360.
            # 若已有 3D 浮标实测距离或 2D+3D 投影坐标，直接收窄纵深区间并用距离消歧
            w3 = row.get('world_3d_range') if isinstance(row.get('world_3d_range'), dict) else None
            w3_target = _vector(w3.get('target_xy'), 2) if w3 else None
            w3_dh = w3.get('d_horiz_m') if w3 else None
            ocr_dm = row.get('ocr_distance_m')
            d_est = (float(w3_dh) if _finite(w3_dh) and 15. <= float(w3_dh) <= 210.
                     else float(ocr_dm) if _finite(ocr_dm) and 15. <= float(ocr_dm) <= 210. else None)
            tri = row.get('triangulated_position') if isinstance(row.get('triangulated_position'), dict) else None
            tri_pos = _vector(tri.get('position'), 2) if (tri and tri.get('status') == 'fixed') else None
            r_lo = max(25., d_est - 28.) if d_est is not None else 40.
            r_hi = min(210., d_est + 28.) if d_est is not None else 195.
            evidence.update(mode='bearing', bearing_deg=bearing, range_prior_m=[r_lo, r_hi],
                            ocr_distance_m=d_est, has_world_3d_target=w3_target is not None,
                            has_triangulated=tri_pos is not None)
            from src.map.bearing_catalog import egg_range_limit
            limit = egg_range_limit(row, units)
            for site in _entries(cat, 'eggs', {'egg'}):
                if limit is not None and limit.excludes(site['position']):
                    continue
                dx, dy = (site['position'][i] - projection.player_pose[i] for i in (0, 1))
                range_m = math.hypot(dx, dy) / units
                if not r_lo <= range_m <= r_hi:
                    continue
                difference = abs((math.degrees(math.atan2(dx, dy)) - bearing + 180.) % 360. - 180.)
                gate = max(6., math.degrees(math.atan2(10. + error_m, range_m)))
                if difference <= gate:
                    aux_dist = None
                    if w3_target is not None:
                        aux_dist = math.dist(w3_target, site['position']) / units
                    elif tri_pos is not None:
                        aux_dist = math.dist(tri_pos, site['position']) / units
                    elif d_est is not None:
                        aux_dist = abs(range_m - d_est)
                    hits.append((difference, site, gate, aux_dist))
            hits.sort(key=lambda hit: (hit[3] if hit[3] is not None else 9999.0, hit[0], hit[1]['site_id']))
            # 优先使用多帧 2D 方位 + 多帧 3D 浮标球面距联合打分器（奇波蛋不做区域合并，直接选最优单点）
            joint = score_catalog_sites_joint(
                row, [h[1] for h in hits] if hits else list(_entries(cat, 'eggs', {'egg'})),
                units_per_meter=units, ground_z_fn=ground_z_fn,
                current_pose=projection.player_pose, current_bearing_deg=bearing,
                error_m=error_m,
                allow_region_merge=False,
            )
            j_status = joint.get('status') if isinstance(joint, dict) else None
            if j_status in ('associated', 'region_merged') and joint.get('catalog_position'):
                result.update(
                    status=j_status,
                    reason=joint.get('reason') or ('joint_region_merged' if j_status == 'region_merged' else 'joint_2d_3d_confirmed'),
                    site_id=joint.get('site_id'),
                    catalog_position=list(joint['catalog_position']),
                    candidates=joint.get('candidates') or [],
                    total_candidates=int(joint.get('total_candidates') or 1),
                )
                evidence['joint'] = joint.get('evidence') or {}
                if j_status == 'region_merged':
                    result['region_merged'] = True
                    result['region_site_count'] = int(joint.get('region_site_count') or 2)
                    if joint.get('region_site_ids'):
                        result['region_site_ids'] = list(joint['region_site_ids'])
                return result
            result['candidates'] = [dict(_candidate(site), bearing_error_deg=difference, gate_deg=gate,
                                         **({'aux_distance_m': round(aux_d, 1)} if aux_d is not None else {}))
                                    for difference, site, gate, aux_d in hits[:MAX_CANDIDATES]]
            if len(hits) == 1:
                if d_est is not None or w3_target is not None or tri_pos is not None:
                    result.update(status='associated', reason='bearing_3d_or_tri_unique',
                                  site_id=hits[0][1]['site_id'],
                                  catalog_position=list(hits[0][1]['position']))
                else:
                    result.update(status='bearing_candidates', reason='bearing_only')
            elif len(hits) > 1 and (w3_target is not None or tri_pos is not None or d_est is not None):
                best_d = hits[0][3]
                second_d = hits[1][3]
                if best_d is not None and best_d <= 26.0 and (second_d is None or best_d <= 0.6 * second_d):
                    result.update(status='associated', reason='bearing_3d_disambiguated',
                                  site_id=hits[0][1]['site_id'],
                                  catalog_position=list(hits[0][1]['position']))
                    hits = [hits[0]]
        result['total_candidates'] = len(hits)
        if not hits:
            result.update(status='unmatched', reason='no_catalog_candidate')
        elif len(hits) > 1:
            result.update(status='ambiguous', reason='multiple_catalog_candidates')
    except _Invalid as exc:
        result['reason'] = str(exc)
    except (ValueError, TypeError, OverflowError, KeyError):
        result['reason'] = 'invalid_record'
    return result
