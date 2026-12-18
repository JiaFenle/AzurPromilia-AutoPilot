"""独立到点动作的唯一账本；未知已派发动作与已完成动作均不重发。"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
import time

from src.map.wasd_navigation import NavigationError


def execute(task, entry, index, position, *, brake=True):
    actions = entry.get('actions', ())
    done = getattr(task, '_patrol_action_done', None)
    if done is None:
        task._patrol_action_done = done = set()
    unknown = getattr(task, '_patrol_action_unknown', None)
    if unknown is None:
        task._patrol_action_unknown = unknown = set()
    suppressed = getattr(task, '_patrol_retry_action_suppress', ())
    for action in actions:
        identity = action['id']
        if identity in done or identity in unknown or identity in suppressed:
            continue
        task._patrol_budget()
        row = dict(route_id=task._patrol_active_route_id, waypoint_id=entry['point_id'],
                   waypoint_index=index, action_id=identity, action_version=1, kind=action['kind'],
                   seconds=action.get('seconds'), requested_mode=action.get('mode', 'stop'),
                   trigger=entry.get('_action_trigger', 'after_arrival_before_next_leg'),
                   timestamp=time.time(), status='started')
        task._first_report.setdefault('route_actions', []).append(row)
        # 先记未知再交设备；异常或回执丢失不能授予恢复时再次派发的权限。
        unknown.add(identity)
        try:
            if task._flight.release_all() is not True:
                raise NavigationError('独立动作前松键未确认')
            kind = action['kind']
            if kind == 'takeoff':
                try:
                    task._patrol_takeoff(departure=(index == 0))
                except TypeError:
                    task._patrol_takeoff()
            elif kind == 'land':
                task._patrol_ensure_grounded(f'action_{identity}', landing_seconds=action['seconds'])
            elif kind == 'dismount':
                task._patrol_dismount_action(f'action_{identity}')
            elif kind == 'mount':
                task._patrol_mount_action(f'action_{identity}')
            else:
                if (kind == 'ascend' and index == 0
                        and not getattr(task, '_patrol_farm_route', False)
                        and not any(a['kind'] == 'takeoff' for a in actions)):
                    # 出发动作只写了上升、没写起飞时（TP 落地仍在地面），先补一次起飞；
                    # 已在空中则 _patrol_takeoff 自身会跳过按键，不重复起飞。
                    flight_state = getattr(task, '_patrol_flight_state', None)
                    if callable(flight_state) and not flight_state(f'action_{identity}_before_takeoff'):
                        task._patrol_takeoff(departure=True)
                        row['implicit_takeoff'] = True
                signed = action['seconds'] * (1 if kind == 'ascend' else -1)
                legacy = {k: v for k, v in entry.items() if k not in ('actions', '_actions_version')}
                legacy.update(altitude_seconds=signed, altitude_mode=action.get('mode', 'stop'))
                # 旧实现按航点去重。独立列表在这一点可以有多个有序升降。
                was_done = index in task._patrol_altitude_done
                task._patrol_altitude_done.discard(index)
                try:
                    task._patrol_waypoint_altitude(legacy, index, position, brake=brake)
                finally:
                    if was_done:
                        task._patrol_altitude_done.add(index)
            row['status'] = 'completed'
            unknown.discard(identity)
            done.add(identity)
        except Exception as exc:
            row.update(status='dispatched_or_unknown', reason=str(exc))
            raise
        finally:
            receipt = getattr(task._flight, 'hold_snapshot', lambda: None)()
            if is_dataclass(receipt):
                row['hold_receipt'] = asdict(receipt)
            task._flight.release_all()
    if all(a['id'] in done or a['id'] in suppressed for a in actions):
        task._patrol_altitude_done.add(index)
