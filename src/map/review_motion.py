"""首检和补扫共用的刹停验证及临时转镜。只在巡航线程、导航已暂停时执行。"""
from contextlib import contextmanager
import math
import time

from src.autopilot.actuator import Actuator
from src.autopilot.geometry import angle_diff, bearing, minimap_px_per_unit
from src.autopilot.odometry import MinimapOdometry
from src.map.first_sighting_review import _check_active, cancel_auto_move
from src.map.wasd_navigation import NavigationError


class RestVerificationTimeout(NavigationError):
    """复检或升降前未采集到连续停稳证据。"""


def _position(nav, frame, stamp, units):
    if nav is None:
        return None
    prior, radius = nav._fix_prior(stamp)
    fix = nav._fix_job(frame, stamp, prior, radius)
    if (fix.accepted and fix.position is not None and fix.captured_at == stamp
            and fix.backend != 'sift_scale_guarded' and 0 < fix.sigma <= 3*units
            and math.dist(prior, fix.position) <= radius):
        return tuple(map(float, fix.position))
    return None


def wait_for_rest(task, nav=None, *, clock=time, hover_brake=None):
    """Require two stable intervals. A missing correlation is never a zero displacement."""
    units = task._patrol_units
    scale = minimap_px_per_unit(units, task._patrol_minimap_radius_m)
    started = previous = clock.perf_counter()
    samples = []
    for attempt in range(3):
        odo = MinimapOdometry(scale, key_age=(.30, .90), target_age=.42, min_interval=.28)
        start = clock.perf_counter()
        stable = moving = 0
        last_pose = None
        while clock.perf_counter()-start < 2.4:
            _check_active(task, '升降恢复' if hover_brake else '首次疑似复检')
            frame = task.next_frame()
            stamp = task.timestamp_for_frame(frame)
            if not isinstance(stamp, (int, float)) or not stamp > max(previous, start):
                clock.sleep(.05)
                continue
            previous = task._first_capture(frame, previous)
            if task._diagnostic_screen(frame, force=True) != 'world':
                stable = 0
                clock.sleep(.1)
                continue
            reading = odo.update(frame, stamp)
            if reading is not None:
                pose = _position(nav, frame, stamp, units)
                drift = math.dist(pose, last_pose)/units if pose and last_pose else None
                last_pose = pose
                shift = math.hypot(*reading.shift_px) if reading.accepted else None
                still = ((shift is not None and shift <= .7 and (drift is None or drift <= 1.2))
                         or (shift is None and drift is not None and drift <= .65))
                stable = stable+1 if still else 0
                moving = moving+1 if ((shift is not None and shift > 1.3)
                                      or (drift is not None and drift > 2.)) else 0
                samples.append(dict(stamp=stamp, shift_px=shift, drift_m=drift, position=pose, attempt=attempt+1))
                if stable >= 2:
                    return dict(seconds=round(clock.perf_counter()-started, 3), brake_retries=attempt,
                                samples=samples, position=pose or samples[-2]['position'])
                if attempt < 2 and moving >= 2:
                    break
            clock.sleep(.10)
        if attempt < 2 and moving >= 2:
            task.log_info('小地图仍在移动，再次解除自动前进')
            if hover_brake:
                hover_brake()
            else:
                cancel_auto_move(task, clock=clock)
            # 补刹后给坐骑滑行减速留出短暂缓冲，避免惯性尾段立刻触发下一轮 moving>=2。
            clock.sleep(.35)
        else:
            break
    raise RestVerificationTimeout('无法从小地图确认已停稳，保留待复检记录')


def _direction(record):
    icon = record.get('icon') or {}
    offset = icon.get('pixel_offset') or icon.get('offset_px')
    if offset and len(offset) == 2 and math.hypot(*offset) >= 4:
        return bearing(offset[0], -offset[1])
    angle = icon.get('bearing_deg')
    return (90.-angle) % 360 if isinstance(angle, (float, int)) and math.isfinite(angle) else None


def review_groups(records):
    """相邻目标共用一次取景，视野外的目标单独转镜。只有屏幕坐标的先用原视角。"""
    groups = []
    for rec in records:
        angle = _direction(rec)
        for direction, group in groups:
            if angle == direction or (angle is not None and direction is not None
                                      and abs(angle_diff(angle, direction)) <= 25.):
                group.append(rec)
                break
        else:
            groups.append((angle, [rec]))
    return sorted(groups, key=lambda pair: pair[0] is not None)


@contextmanager
def face_target(task, nav, direction, *, clock=time):
    settings = getattr(task, '_patrol_control_settings', None) or {}
    state = nav.est.state(clock.perf_counter()) if nav is not None else None
    yaw = state.camera_yaw if state else getattr(getattr(task, '_patrol_controller', None), 'heading', None)
    ppd = state.pixels_per_degree if state else settings.get('pixels_per_degree')
    if (direction is None or getattr(task, '_background_requested', False)
            or (nav is not None and (nav.act.wasd_mode or getattr(nav, '_wasd_mode', False)))
            or (nav is None and '镜头 + W' not in str(settings.get('mode','')))
            or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (yaw, ppd))
            or not 1 <= ppd <= 100):
        yield dict(mode='original', target_deg=direction)
        return
    # The normal cached guard has expired while halted. Recheck a fresh flight frame per step.
    act = Actuator(task, task._flight, task._patrol_cruise_guard, clock=clock,
                   invert=nav.act.invert if nav is not None else bool(settings.get('invert')))
    step = max(5, min(500, int(settings.get('max_pixels', 360))))
    todo = round(-angle_diff(direction, yaw)*ppd)
    applied = []
    def turn(px):
        _check_active(task)
        if not act.yaw(px):
            raise NavigationError('复检转镜未获有效飞行画面或鼠标输入失败')
        if nav is not None:
            nav.est.on_mouse(px, clock.perf_counter())
        clock.sleep(.04)
    try:
        while todo:
            px = max(-step, min(step, todo))
            turn(px)
            applied.append(px)
            todo -= px
        if applied:
            clock.sleep(.24)
        yield dict(mode='aim', target_deg=round(direction, 2), prior_deg=round(yaw, 2),
                   pixels=sum(applied), pixels_per_degree=ppd)
    finally:
        if applied and not task._patrol_interrupted and task.enabled and not task.executor.exit_event.is_set():
            for px in reversed(applied):
                turn(-px)
            clock.sleep(.15)
