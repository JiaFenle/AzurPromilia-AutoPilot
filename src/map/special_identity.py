"""复用已通过同帧双标识复检的目标。所有距离均以游戏米计。"""
import math

from src.image.minimap_special_icon import minimap_icon_geometry, minimap_icon_edge_clamped

REPEAT_SECONDS = 75.
MIN_SITE_MARGIN_M = 5.
# 北京时间 04:00 刷新，相当于 UTC 加 4 小时后按日分组。
DAY_OFFSET = 4 * 3600
MAX_OFFSET_M = 12.
PAIR_SECONDS = 1.2


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def point(value):
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(map(number, value))


def same_patrol(row, run_id, route_id, map_id, stamp):
    then = row.get('first_seen')
    return (run_id and route_id and row.get('run_id') == run_id and row.get('route_id') == route_id
            and row.get('map_id') == map_id and number(then) and number(stamp)
            and (then + DAY_OFFSET) // 86400 == (stamp + DAY_OFFSET) // 86400)


def confirmed_minimap(row):
    return (row.get('source') == 'minimap' and not row.get('suspected')
            and row.get('classification') == 'special_kibo'
            and (row.get('first_review') or {}).get('status') == 'confirmed')


def range_agrees(row, target, units):
    origin, distance = row.get('player_pose'), row.get('ocr_distance_m')
    if not (point(origin) and point(target) and number(distance) and 1 <= distance <= 200):
        return False
    horizontal = math.dist(origin, target) / units
    # 浮标是斜距，不能拿它直接生成世界坐标。
    return -5 <= distance - horizontal <= 16


def proof_agrees(row, target, units, frame_size):
    review = row.get('first_review') or {}
    proof = review.get('proof') or {}
    pose, mark = review.get('position'), proof.get('minimap')
    frame_size = proof.get('frame_size') or frame_size
    if (not point(mark) or not point(pose) or not point(proof.get('world'))
            or not point(frame_size) or min(frame_size) <= 0 or not point(target)):
        return False
    (cx, cy), radius = minimap_icon_geometry(*frame_size)
    offset = mark[0]-cx, mark[1]-cy
    dx, dy = target[0]-pose[0], target[1]-pose[1]
    expected = math.hypot(dx, dy) / units
    if not 3 <= expected <= 195 or math.hypot(*offset) < 2:
        return False
    delta = math.degrees(math.atan2(offset[0], -offset[1]) - math.atan2(dx, dy))
    if abs((delta + 180) % 360 - 180) > 10:
        return False
    if minimap_icon_edge_clamped(offset, scale=frame_size[1]/1080.):
        return expected >= 32
    # 仅把非贴边图标用于距离校验。新芽山谷的半径与弗利斯不同。
    radius_m = 50.4 if row.get('map_id') == 'sprout_valley' else 60.
    return radius > 0 and abs(expected - math.hypot(*offset) * radius_m / radius) <= 9


def linked_buoy(row, anchor, target, units):
    """旧记录在视图层归组，保留各自的原始帧和坐标状态。"""
    review = row.get('first_review') or {}
    counts = (row.get('world_3d_range_probe') or {}).get('icon_counts') or {}
    stamp = row.get('first_seen')
    return (row.get('source') == 'world_marker_fallback' and review.get('status') == 'confirmed'
            and row.get('classification') == 'special_kibo' and not row.get('co_frame_buoy_ids')
            and counts.get('special') == 1 and confirmed_minimap(anchor)
            and same_patrol(anchor, row.get('run_id'), row.get('route_id'), row.get('map_id'), stamp)
            and abs(stamp-anchor['first_seen']) <= REPEAT_SECONDS
            and range_agrees(row, target, units)
            and proof_agrees(row, target, units, row.get('frame_size') or anchor.get('frame_size')))


def recent(row, run_id, route_id, map_id, stamp):
    last = row.get('last_seen')
    return (confirmed_minimap(row) and same_patrol(row, run_id, route_id, map_id, stamp)
            and number(last) and 0 <= stamp - last <= REPEAT_SECONDS)


def unique_site(candidates, units, search_radius):
    if not candidates or candidates[0].get('distance_units', math.inf) > MAX_OFFSET_M * units:
        return None
    first = candidates[0]
    # 候选目录截断在误差半径处时，不能据此断言外面没有相邻刷新点。
    if search_radius < first['distance_units'] + MIN_SITE_MARGIN_M * units:
        return None
    for other in candidates[1:]:
        if (other['position'] != first['position']
                and other['distance_units'] - first['distance_units'] < MIN_SITE_MARGIN_M * units):
            return None
    return first['position']


def corroborated_anchor(row, units):
    """仅接受已双标确认、原始像素可重投影、另有多帧证据的近心锚点。"""
    if not confirmed_minimap(row) or not number(units) or units <= 0:
        return None
    from src.map.tracker import ICON_COORDINATE_POLICY_VERSION, project_minimap_icon
    anchor = row.get('coordinate_anchor')
    if not isinstance(anchor, dict) or anchor.get('coordinate_policy_version') != ICON_COORDINATE_POLICY_VERSION:
        return None
    pos = anchor.get('position')
    scale = anchor.get('scale_assumption')
    icon = anchor.get('icon')
    if (not point(pos) or not isinstance(icon, dict) or not isinstance(scale, dict)
            or not point(icon.get('pixel_offset')) or not point(anchor.get('player_pose'))
            or not number(anchor.get('player_pose_uncertainty_units'))
            or anchor.get('coordinate_eligible') is not True or anchor.get('player_pose_verified') is not True
            or anchor.get('edge_clamped') is not False or icon.get('edge_clamped') is not False
            or scale.get('north_up') is not True
            or not all(number(scale.get(k)) and scale[k] > 0 for k in ('radius_m', 'effective_radius_px'))):
        return None
    fix = project_minimap_icon(icon['pixel_offset'], pixel_radius=scale['effective_radius_px'],
        radius_m=scale['radius_m'], units_per_meter=units, pose=anchor['player_pose'],
        pose_error=anchor['player_pose_uncertainty_units'], pose_verified=True)
    if (not fix.coordinate_eligible or not number(anchor.get('trusted_radius_m'))
            or fix.apparent_distance_m > anchor['trusted_radius_m'] or not number(anchor.get('timestamp'))):
        return None
    # 融合位置可能继续漂移，先查原始锚点同一时刻的样本，不能混用另一帧的坐标。
    samples = {s['t']: s['position'] for s in row.get('interior_samples') or ()
               if isinstance(s, dict) and number(s.get('t')) and point(s.get('position'))
               and (s['t'] + DAY_OFFSET) // 86400 == (anchor['timestamp'] + DAY_OFFSET) // 86400}
    observed = samples.get(anchor['timestamp'], anchor.get('sample_position'))
    evidence = row.get('bearing_fix')
    bearing = evidence.get('fix') if isinstance(evidence, dict) else None
    for candidate in (observed, pos):
        if not point(candidate) or math.dist(candidate, fix.position) > MAX_OFFSET_M * units:
            continue
        if (sum(math.dist(p, candidate) <= 2 * units for p in samples.values()) >= 2
                or (isinstance(bearing, dict) and bearing.get('status') == 'fixed'
                    and point(bearing.get('position')) and math.dist(bearing['position'], candidate) <= 8 * units)):
            return candidate
    return None


def site_position(row, units):
    """近心实测互证优先于方位线、斜距推断的目录位置。"""
    supported = corroborated_anchor(row, units)
    if supported:
        return supported
    position = row.get('position')
    if row.get('fixed_site_id') and point(position):
        return position
    anchor = row.get('coordinate_anchor') or {}
    if (anchor.get('coordinate_eligible') and anchor.get('player_pose_verified')
            and not anchor.get('edge_clamped') and point(anchor.get('position'))):
        return anchor['position']


def repeat_at_site(records, site, units, run_id, route_id, map_id, stamp):
    if not site:
        return None
    hits = []
    for row in records:
        if not recent(row, run_id, route_id, map_id, stamp):
            continue
        pos = site_position(row, units)
        if pos and math.dist(site, pos) <= 2 * units:
            hits.append(row)
    return hits[0] if len(hits) == 1 else None


def possible_parent(row, records, candidates, units):
    """仅在一个已双标确认的目标能解释这次浮标时，短暂等候小地图。"""
    counts = (row.get('world_3d_range_probe') or {}).get('icon_counts') or {}
    if (row.get('source') != 'world_marker_fallback' or not row.get('buoy_pose_fresh')
            or counts.get('special') != 1 or row.get('co_frame_buoy_ids')):
        return None
    hits = []
    for parent in records:
        if not recent(parent, row.get('run_id'), row.get('route_id'), row.get('map_id'), row.get('first_seen')):
            continue
        known = site_position(parent, units)
        targets = [known] if known else (target for _, target in candidates)
        for target in targets:
            if (range_agrees(row, target, units)
                    and proof_agrees(parent, target, units, parent.get('frame_size'))):
                hits.append((parent, target))
                if len(hits) > 1:
                    return None
    return hits[0] if hits else None
