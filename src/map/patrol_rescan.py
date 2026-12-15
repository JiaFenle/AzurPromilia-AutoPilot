"""从已经飞过的巡航路线中截取补扫航段。原路线和首次判定均保留。"""
from copy import deepcopy
import math

from src.map.daily_patrol import segment_allowed
from src.image.minimap_special_icon import minimap_icon_geometry
from viewer.data import kibo_cycle_start
from viewer.minimap_fusion import _hits, _pairs, _point, _angle


def confirmed_near(records, target, units):
    for r in records:
        if (r.get('first_review', {}).get('status') != 'confirmed'
                or kibo_cycle_start(r.get('last_seen')) != target['cycle']):
            continue
        xy = target['position']
        anchor = (r.get('coordinate_anchor') or {}).get('position') or r.get('position')
        if _point(anchor):
            if math.dist(anchor, xy) <= 8*units:
                return True
            continue
        pose = r.get('player_pose')
        angle = (r.get('icon') or {}).get('bearing_deg')
        if not _point(pose) or not isinstance(angle, (int, float)):
            continue
        if (r.get('route_id') in (None, target['source_route'], target['id'])
                and (target['start']-6 <= r['first_seen'] <= target['end']+6
                     or r.get('route_id') == target['id'])
                and math.dist(pose, xy) <= 180*units and _angle(pose, xy, angle) < 7):
            return True
    return False


def _prefix(route, stop, world, units, rid):
    """Prefer the observed leg. Never connect a remote TP straight across unknown terrain."""
    points = [(w['x'], w['y']) for w in route]
    closest = []
    for i, (a,b) in enumerate(zip(points, points[1:])):
        dx, dy = b[0]-a[0], b[1]-a[1]
        t = ((stop[0]-a[0])*dx+(stop[1]-a[1])*dy)/max(1e-9, dx*dx+dy*dy)
        q = (a[0]+dx*min(1,max(0,t)), a[1]+dy*min(1,max(0,t)))
        closest.append((math.dist(stop, q), i))
    if not closest:
        return []
    distance, index = min(closest)
    if distance > 25*units or not segment_allowed(points[index], stop, world):
        return []
    prefix = deepcopy(route[:index+1])
    if (route[index+1].get('ground_arrival') or any(
            w.get('ground_arrival') or w.get('gather') or w.get('farm') or
            any(a.get('kind') not in ('takeoff','ascend','descend') for a in w.get('actions', ()))
            for w in prefix)):
        return []
    if len(prefix) > 1 and math.dist(points[index], stop) <= 2*units:
        prefix[-1]['must_reach'] = True
        return prefix
    final = dict(point_id=rid+'-stop', name='补扫观测位', kind='waypoint', x=stop[0], y=stop[1],
                 must_reach=True, ground_arrival=False, altitude_seconds=0., landing_seconds=0.)
    if prefix[0].get('_actions_version') == 1:
        final.update(_actions_version=1, actions=[])
    return prefix+[final]


def plan_rescans(frames, store, routes, world, run, now):
    """Two independent, current-cycle, high-confidence views with a common geometric solution."""
    out = []
    units = store.units
    hits = _hits(frames, store.map_id, run, kibo_cycle_start(now), units, store.radius_m, 'special')
    for (source, day), batch in hits.items():
        if source not in routes:
            continue
        route, tp = routes[source]
        for a,b,xy in _pairs(batch,units):
            if min(a.score,b.score) < .97:
                continue
            if any(math.dist(xy, plan['rescan']['position']) <= 8*units and
                   not any(h.row['frame_id'] in plan['rescan']['centers'] and
                           math.dist(plan['rescan']['centers'][h.row['frame_id']],h.center) > 10
                           for h in (a,b)) for plan in out):
                continue
            rid = f'rescan-{len(out)+1:03d}'
            target = dict(id=rid, status='queued', source_route=source, position=xy, cycle=day,
                          start=min(a.stamp,b.stamp), end=max(a.stamp,b.stamp),
                          images=[a.row['image'],b.row['image']], confidence=[a.score,b.score],
                          centers={h.row['frame_id']: list(h.center) for h in (a,b)})
            if confirmed_near(store.records, target, units):
                continue
            for hit in (a,b):
                if hit.anchor is None:
                    continue
                prefix = _prefix(route, hit.pose, world, units, rid)
                if prefix:
                    target['viewpoint'] = list(hit.pose)
                    out.append(dict(route_id=rid, name=f'补扫 {len(out)+1} · {source}',
                                    teleport=deepcopy(tp), route=prefix, rescan=target))
                    break
    return out


def target_row(target, pose, store):
    """A projected center is a search hint only. No sighting exists until both icons are seen."""
    if not _point(pose) or math.dist(pose, target['viewpoint']) > 20*store.units:
        return None
    dx, dy = (target['position'][i]-pose[i] for i in (0,1))
    if not 2 <= math.hypot(dx,dy)/store.units <= store.radius_m+15:
        return None
    (cx,cy), radius = minimap_icon_geometry(1920,1080)
    ratio = radius/(store.radius_m*store.units)
    ox, oy = dx*ratio, -dy*ratio
    return dict(id=target['id'], rescan_target=target, first_review=dict(trigger='rescan'),
                icon=dict(center=[cx+ox,cy+oy], pixel_offset=[ox,oy]))
