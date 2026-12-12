"""一次性新芽偷蛋执行器。只消费冻结计划；输入始终属于现有 task._flight。

本模块顶层不加载设备/窗口。FakeAdapter 可离线执行同一状态机，生产 adapter
则复用 TP、截图、SIFT、AA 和独立动作账本；不使用普通采集的预期物品补记逻辑。
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, is_dataclass, replace
import math
import re
import time
from uuid import uuid4


class EggExecutionError(RuntimeError):
    def __init__(self, code, detail='', *, fatal=False):
        super().__init__(detail or code)
        self.code, self.fatal = code, fatal


class EggCancelled(EggExecutionError):
    pass


class EggSkipped(EggExecutionError):
    pass


_RECOVERABLE = frozenset({'tp_unverified', 'continuation_unverified', 'heading_unknown',
    'departure_unverified', 'alignment_unverified', 'mount_unverified', 'takeoff_unverified',
    'flight_incomplete', 'altitude_unknown', 'altitude_ceiling', 'climb_budget',
    'fallback_missing', 'egg_not_collected', 'input_unknown'})


def _recoverable(exc):
    if isinstance(exc, (EggCancelled, EggSkipped, KeyboardInterrupt, SystemExit)):
        return False
    if isinstance(exc, EggExecutionError):
        return (not exc.fatal) and (exc.code in _RECOVERABLE or exc.code not in ('invalid_plan', 'world_unavailable'))
    # Any unexpected NavigationError / RuntimeError / TimeoutError during a single egg leg
    # should retry once from teleport and then skip to the next egg rather than aborting the whole run.
    return isinstance(exc, Exception)


@dataclass(frozen=True)
class Observation:
    stamp: float
    frame_id: object
    position: tuple[float, float] | None
    error: float
    position_valid: bool
    airborne: bool | None
    mount_state: str | None
    active_egg: str = ''
    loot: tuple[tuple[str, int], ...] = ()


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise EggExecutionError('invalid_plan', f'{name} 必须是有限数值', fatal=True)
    return float(value)


def _xy(value):
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        raise EggExecutionError('invalid_plan', '缺少二维坐标', fatal=True)
    return tuple(_number(v, '坐标') for v in value[:2])


def _egg_text(text):
    return bool(re.search(r'蛋|\beggs?\b', str(text), re.I))


def _reward_popup_text(text):
    return bool(re.search(r'蛋|\beggs?\b|获得|恭喜|拾取|已获得|获取|点击空白', str(text), re.I))


def crop_center_square(frame, size=500):
    if frame is None or getattr(frame, 'ndim', 0) < 2:
        return None
    h, w = frame.shape[:2]
    side = max(1, min(int(size), h, w))
    x0 = max(0, (w - side) // 2)
    y0 = max(0, (h - side) // 2)
    return frame[y0:y0 + side, x0:x0 + side]


def crop_egg_reward_card(frame):
    """裁切获得奇波蛋弹窗的核心区域（仅含中央蛋体 + 底部蛋名称，去除上方多余空白）。"""
    if frame is None or getattr(frame, 'ndim', 0) < 2:
        return None
    h, w = frame.shape[:2]
    if h < 16 or w < 16:
        return frame
    x0 = max(0, int(round(w * 0.40)))
    x1 = min(w, int(round(w * 0.60)))
    y0 = max(0, int(round(h * 0.38)))
    y1 = min(h, int(round(h * 0.73)))
    if x1 <= x0 or y1 <= y0:
        return crop_center_square(frame, size=500)
    return frame[y0:y1, x0:x1]


def _receipt(value, *, key=None, after=None):
    """True 的 API 回执之外，必须有本次实际 down/up 时刻。"""
    raw = asdict(value) if is_dataclass(value) else value
    if not isinstance(raw, Mapping) or raw.get('release_confirmed') is not True:
        raise EggExecutionError('input_unknown', '按键释放回执缺失', fatal=True)
    pressed, released, held = (raw.get(k) for k in ('pressed_at', 'released_at', 'held_seconds'))
    if (any(type(v) not in (int, float) or not math.isfinite(v) for v in (pressed, released, held))
            or released < pressed or held <= 0 or (after is not None and pressed < after)
            or (key is not None and str(raw.get('key', '')).lower() != str(key).lower())
            or raw.get('reason') not in ('completed', 'deadline_expired')):
        raise EggExecutionError('input_unknown', '无法确认本次实际按键及释放时长', fatal=True)
    return dict(raw)


def credible(obs, now, units, *, target=None, radius_m=2., max_error_m=2.):
    if (not obs.position_valid or not isinstance(obs.position, (list, tuple)) or len(obs.position) != 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                   for v in obs.position)
            or obs.frame_id is None
            or not 0 <= now - obs.stamp <= 1.5
            or not math.isfinite(obs.error) or not 0 <= obs.error <= max_error_m * units):
        return False
    return target is None or (math.dist(obs.position, _xy(target['position'])) <= radius_m * units
                              and math.dist(obs.position, _xy(target['position'])) + obs.error <= (radius_m + 1.0) * units)


def _observation_data(obs):
    row = asdict(obs)
    row['error'] = float(obs.error) if math.isfinite(obs.error) else None
    row['position'] = ([float(v) for v in obs.position] if obs.position is not None
                       and all(math.isfinite(v) for v in obs.position) else None)
    return row


def stationary(samples, units):
    return (len(samples) >= 3 and len({o.frame_id for o in samples}) == len(samples)
            and samples[-1].stamp - samples[0].stamp >= .5
            and max(math.dist(a.position, b.position) for a in samples for b in samples) <= .6 * units)


def active_egg_from_boxes(boxes, key, *, keycap_y=None):
    """只接受按键帽所在行；没有 y/x 身份的纯字符串不推断激活首行。"""
    rows = []
    for box in boxes or ():
        get = box.get if isinstance(box, Mapping) else lambda k, d=None: getattr(box, k, d)
        text = str(get('text', None) or get('name', '') or '').strip()
        conf = get('confidence', get('score', 0.))
        y, x = get('y'), get('x')
        if (type(conf) not in (float, int) or not math.isfinite(conf) or conf < .50
                or type(y) not in (float, int) or not math.isfinite(y)):
            continue
        rows.append((text, float(y) + float(get('height', 0.) or 0.) / 2, x))
    markers = [] if keycap_y is None else [float(keycap_y)]
    normalized = str(key).strip().casefold()
    merged_pat = re.compile(rf'^[\[\(【（]?{re.escape(normalized)}[\]\)】）\s:：]+', re.I)
    for text, y, x in rows:
        token = text.strip(' []【】()（）').casefold()
        if token == normalized and type(x) in (float, int) and 0 <= x <= 85:
            markers.append(y)
        elif merged_pat.match(text) and _egg_text(text) and type(x) in (float, int) and 0 <= x <= 120:
            markers.append(y)
    hits = [text for text, y, _ in rows if _egg_text(text) and any(abs(y - mark) <= 30 for mark in markers)]
    if not hits and keycap_y is not None:
        # F 键帽模板已明确命中时，容忍 OCR 将「奇波蛋」单字误识（如「奇波…」或「拾取」）
        hits = [
            text for text, y, _ in rows
            if abs(y - float(keycap_y)) <= 30 and re.search(r'奇波|蛋|拾取|偷取', text)
        ]
    return hits[0] if len(hits) == 1 else (hits[0] if hits and keycap_y is not None else '')


def strict_collect(adapter, target, run, check):
    """落地后先直接检查交互；未出提示再原地校准朝向并做极小范围近身/四向微转，最多三次交互。"""
    interactions = 0
    adjusts = 0
    max_adjusts = 10
    while interactions < 3 and adjusts <= max_adjusts:
        check()
        run.set_phase('gathering', target['target_id'],
                      detail=f'第 {interactions + 1}/3 次确认步行、停稳及当前激活蛋交互')
        ready = adapter.gather_ready(target)
        if (ready is not None and credible(ready, adapter.now(), adapter.units, target=target, radius_m=4.0)
                and ready.mount_state == 'on_foot' and ready.airborne is False and ready.active_egg):
            check()
            # 交互前同一新鲜画面基线；重复出现的旧提示不能归属于本次输入。
            baseline = Counter(dict(ready.loot))
            accepted, hold = adapter.interact()
            interactions += 1
            if accepted is not True:
                if interactions < 3:
                    adapter.wait(0.25)
                    continue
                raise EggExecutionError('input_unknown', 'interact_hold_unconfirmed', fatal=False)
            receipt = _receipt(hold, key=adapter.interact_key)
            check()
            after = adapter.now()
            seen = {ready.frame_id}
            center_check = getattr(adapter, 'check_center_reward', None)
            deadline = after + 4.5
            while adapter.now() < deadline:
                check()
                adapter.wait(.25)
                if callable(center_check):
                    hit = center_check(target, after=after, ready_obs=ready)
                    if hit:
                        dismiss = getattr(adapter, 'dismiss_reward', None)
                        if callable(dismiss):
                            dismiss()
                        return dict(
                            items=hit.get('items') or [dict(item=ready.active_egg or '奇波蛋', count=1)],
                            frame_id=str(hit.get('frame_id', ready.frame_id)),
                            captured_at=float(hit.get('captured_at', adapter.now())),
                            baseline=list(ready.loot),
                            hold_receipt=receipt,
                            position=list(ready.position),
                            position_error=ready.error,
                            active_egg=ready.active_egg,
                            evidence_image=hit.get('evidence_image'),
                            center_ocr_texts=hit.get('center_ocr_texts', []),
                            evidence_source='center_500x500',
                        )
                try:
                    obs = adapter.observe()
                except EggExecutionError as exc:
                    if callable(center_check) and exc.code == 'world_unavailable':
                        continue
                    raise
                if (obs.frame_id in seen or obs.stamp <= max(ready.stamp, after)
                        or not credible(obs, adapter.now(), adapter.units, target=target)
                        or obs.mount_state != 'on_foot' or obs.airborne is not False):
                    continue
                seen.add(obs.frame_id)
                fresh = [(name, count - baseline[name]) for name, count in obs.loot
                         if _egg_text(name) and count > baseline[name]]
                if fresh:
                    dismiss = getattr(adapter, 'dismiss_reward', None)
                    if callable(dismiss):
                        dismiss()
                    return dict(items=[dict(item=n, count=c) for n, c in fresh],
                                frame_id=str(obs.frame_id), captured_at=obs.stamp,
                                baseline=list(ready.loot), hold_receipt=receipt,
                                position=list(obs.position), position_error=obs.error,
                                active_egg=ready.active_egg)
            if interactions >= 3:
                break
        if adjusts < max_adjusts:
            check()
            if not adapter.micro_adjust(target, adjusts):
                break
            adjusts += 1
        else:
            break
    raise EggExecutionError('egg_not_collected', '有限交互/微调后未出现新的蛋收获证据')


def run_egg_thief(task, run, *, adapter=None):
    """在 SpecialKiboScanTask 共用 reset 后运行；不启动线程或第二个 TaskRunner。"""
    task._egg_thief_run = run
    current = None
    original_check = getattr(task, '_egg_thief_check', None)
    status, reason = 'failed', '执行尚未完成'
    result_count = failures = 0
    cycle_end = None

    def check(*, skip=True):
        if (task._egg_thief_run is not run or run.cancel_event.is_set()
                or not getattr(task, 'enabled', True)
                or getattr(getattr(task, 'executor', None), 'paused', False)
                or getattr(getattr(task, 'executor', None), 'exit_event', run.cancel_event).is_set()):
            raise EggCancelled('cancelled', '偷蛋已取消或任务已停止')
        if cycle_end is not None and time.time() >= cycle_end:
            raise EggCancelled('cycle_expired', '日周期已经刷新，请重新预览今日目标')
        if (skip and not getattr(task, '_egg_thief_input_guard', False)
                and current is not None and run.should_skip(current['target_id'])):
            raise EggSkipped('skipped', '用户跳过当前目标')

    task._egg_thief_check = check
    try:
        adapter = adapter if adapter is not None else PatrolEggAdapter(task, run, check)
        check()
        run.set_phase('preparing', detail='准备本次偷蛋执行通道')
        plan = run.plan
        cycle_end = _number(plan['cycle_start'], '日周期') + 86400
        check()
        targets = tuple(plan['targets'])
        legs = {leg['target_id']: leg for leg in plan['legs']}
        if not targets or len({t['target_id'] for t in targets}) != len(targets):
            raise EggExecutionError('invalid_plan', '目标为空或身份重复', fatal=True)
        adapter.prepare(plan)
        from src.map.patrol_recovery import POLICY_LABELS, policy_for, policy_steps
        policy = policy_for(getattr(task, 'config', None) or {})
        steps = policy_steps(policy)
        flight_retry_budget = max(1, sum(1 for step in steps if step in ('rejoin', 'retry')))
        stop_on_flight_failure = False
        log_info = getattr(task, 'log_info', None)
        for current in targets:
            dropped = False
            try:
                run.set_phase('planning', current['target_id'], uuid4().hex, detail='准备当前目标的有限执行尝试')
                check()
                leg = legs.get(current['target_id'])
                if leg is None:
                    raise EggExecutionError('invalid_plan', '目标缺少执行航段', fatal=True)
                fallback_leg = leg.get('fallback_leg') or (leg if leg.get('mode') == 'teleport' else None)
                # 续飞只有上一处经落地/拾取校准且当前位置仍可信才准入。
                if leg['mode'] == 'continue' and not adapter.can_continue(leg):
                    leg = fallback_leg
                    if not leg:
                        raise EggExecutionError('fallback_missing', '不能确认续飞起点且无备用传送')
                for leg_attempt in range(flight_retry_budget + 1):
                    check()
                    try:
                        run.set_phase('teleporting' if leg['mode'] == 'teleport' else 'climbing',
                                      current['target_id'], detail='确认出发位置及地空状态')
                        actual_tp = adapter.start_leg(current, leg)
                        run.set_phase('climbing', current['target_id'], detail='起飞并按实际回执原地抬升')
                        adapter.takeoff(departure=actual_tp)
                        adapter.climb_to(_number(leg['cruise_z'], 'cruise_z'))
                        check()
                        run.set_phase('flying', current['target_id'], detail='沿本次高空直线航段飞行')
                        adapter.fly(current, leg)
                        check()
                        run.set_phase('aligning', current['target_id'], detail='新鲜定位确认约 2 米落点并停稳')
                        adapter.align(current)
                        check()
                        break
                    except (EggCancelled, EggSkipped):
                        raise
                    except Exception as exc:
                        check(skip=False)
                        adapter.release()
                        if (leg_attempt >= flight_retry_budget or not fallback_leg
                                or not _recoverable(exc) or not adapter.safe_to_teleport()):
                            raise
                        if callable(log_info):
                            log_info(
                                f'偷蛋飞行阶段失败({getattr(exc, "code", type(exc).__name__)}: {exc})，'
                                f'按安全与诊断策略「{POLICY_LABELS.get(policy, policy.value)}」'
                                f'第 {leg_attempt + 1}/{flight_retry_budget} 次从传送点重试'
                            )
                        leg = fallback_leg
                        adapter.invalidate_anchor()
                run.set_phase('dropping', current['target_id'], detail='退出骑乘，等待步行落稳与蛋交互')
                adapter.dismount(current)
                dropped = True
                evidence = strict_collect(adapter, current, run, check)
                check()
                adapter.calibrate_nest(current, evidence)
                run.record_result(current, 'success', 'new_egg_loot', evidence=evidence)
                result_count += 1
            except EggSkipped as exc:
                adapter.release()
                adapter.invalidate_anchor()
                run.record_result(current, 'skipped', exc.code, str(exc))
                result_count += 1
            except EggCancelled:
                raise
            except Exception as exc:
                check(skip=False)
                adapter.release()
                if run.should_skip(current['target_id']) and _recoverable(exc):
                    adapter.invalidate_anchor()
                    run.record_result(current, 'skipped', 'skipped', '用户跳过当前目标')
                    result_count += 1
                    continue
                failures += 1
                result_count += 1
                run.record_result(current, 'failed', getattr(exc, 'code', 'execution_error'), str(exc))
                if not _recoverable(exc):
                    adapter.invalidate_anchor()
                    raise
                if dropped:
                    # 抛下后在蛋巢找蛋交互阶段失败（可能此处本就无蛋）：
                    # 保留当前蛋巢的 (x, y, z) 作为续飞起飞参考，直接前往下一个蛋点（支持蛋到蛋与 TP 到蛋）。
                    calibrate_dropped = getattr(adapter, 'calibrate_dropped_nest', None)
                    if callable(calibrate_dropped):
                        try:
                            calibrate_dropped(current)
                        except Exception:
                            adapter.invalidate_anchor()
                    else:
                        adapter.invalidate_anchor()
                    if callable(log_info):
                        log_info(
                            f'偷蛋落地交互阶段失败({getattr(exc, "code", type(exc).__name__)})，'
                            '疑似此处无蛋，保留当前蛋巢参考坐标直接前往下一目标'
                        )
                    continue
                adapter.invalidate_anchor()
                if stop_on_flight_failure:
                    if callable(log_info):
                        log_info(
                            f'偷蛋飞行阶段失败({getattr(exc, "code", type(exc).__name__)})，'
                            f'按安全与诊断策略「{POLICY_LABELS.get(policy, policy.value)}」停止任务'
                        )
                    raise
                # 按安全与诊断策略跳过当前目标，短暂稳定后继续下一个蛋点
                if not adapter.safe_to_teleport():
                    adapter.wait(1.5)
        status, reason = 'completed', f'处理 {result_count} 个目标，其中 {failures} 个失败'
    except EggCancelled as exc:
        status, reason = 'cancelled', str(exc)
    except Exception as exc:
        # 设备异常可能遮盖 guard 抛出的取消；最终仍以所属 run 的取消为准。
        status = 'cancelled' if run.cancel_event.is_set() else 'failed'
        reason = f'{getattr(exc, "code", type(exc).__name__)}: {exc}'
    finally:
        current = None
        try:
            if adapter is not None:
                adapter.close()
            else:
                task._cleanup()
        except Exception as exc:
            status, reason = 'failed', f'cleanup_unconfirmed: {exc}'
        finally:
            task._egg_thief_check = original_check
            finalize = getattr(adapter, 'finalize_report', None)
            if callable(finalize):
                try:
                    finalize(status, reason)
                except Exception as exc:
                    task.log_info(f'偷蛋最终报告保存失败：{exc}')
            run.finish(status, reason=reason)
    return run.snapshot()


class PatrolEggAdapter:
    """现有巡航设备的薄适配层；所有持键由 FlightController 发出和收尾。"""
    def __init__(self, task, run, check):
        self.task, self.run, self.check = task, run, check
        self.original_config = task.config
        self.units = 3.2768
        self.last = self.origin = self.height = self.anchor = None
        self.error = None
        self.previous_stamp = 0.
        self.localizer = None
        self.controller = None
        self.route = None
        self._active_leg = None
        self.interact_key = None
        self.interact_template = None
        self.prepared = False

    @staticmethod
    def now():
        return time.perf_counter()

    def wait(self, seconds):
        deadline = self.now() + seconds
        while self.now() < deadline:
            self.check()
            self.task.sleep(min(.1, deadline - self.now()))

    def prepare(self, plan):
        from src.autopilot import (SCHEME_AA, SCHEME_CONFIG_KEY, TWO_STAGE_CONFIG_KEY,
                                   RECOVERY_CONFIG_KEY, HUD_CONFIG_KEY)
        from src.autopilot.terrain_altitude import TerrainAltitudeLoop
        from src.interaction.key_config import resolve_game_key
        from src.interaction.background_runtime import install_background
        from src.map.daily_patrol import map_identity, load_patrol_points, DailyPatrolStore
        from src.map.bigmap_registrar import BigMapRegistrar
        from src.map.terrain import resolve_map_units_per_meter, resolve_map_minimap_radius_m
        from src.perception.selection import MODE_KEY, EXISTING
        from src.tasks.gathering import GatherStore, load_interact_f_template
        task = self.task
        self.plan = plan
        from src.map.egg_thief_plan import SUPPORTED_MAPS
        mid = str(plan.get('map_id') or '')
        if mid not in SUPPORTED_MAPS:
            raise EggExecutionError('invalid_plan', f'不支持的地图: {mid}', fatal=True)
        map_label = {'sprout_valley': '新芽山谷', 'felis': '弗利斯城邦'}.get(mid, mid)
        cfg = dict(self.original_config)
        cfg.update({key: value for key, value in (plan.get('config') or {}).items()
                    if not key.startswith('__egg_thief_')})
        # 仅更换本次内存对象，任何保存接口均不调用；用户映射键原样保留。
        cfg.update({'地图': map_label, '运行模式': '全地图巡航', SCHEME_CONFIG_KEY: SCHEME_AA,
                    '校准策略': '大地图+小地图', TWO_STAGE_CONFIG_KEY: False, RECOVERY_CONFIG_KEY: False,
                    HUD_CONFIG_KEY: False, '快速扫描刷新': False, '直线冲刺加速（实验）': False,
                    '镜头灵敏度在线标定': True, MODE_KEY: EXISTING})
        task.config = cfg
        task._patrol_control_settings = task._patrol_control_config()
        # AA 固定镜头也需要保留镜头数值先验，供其公共估计器构造。
        self.camera_settings = dict(task._patrol_control_settings)
        self.camera_settings.update(pixels_per_degree=float(cfg.get('镜头转向灵敏度(像素/度)', 15.)),
                                    max_pixels=2000, invert=bool(cfg.get('镜头转向反向', False)))
        task._patrol_validate_scheme()
        self.world = task._registry.get(cfg['地图'])
        if self.world is None or map_identity(self.world) != mid:
            raise EggExecutionError('map_unavailable', f'{map_label}地图素材不可用', fatal=True)
        task._discoveries = None
        if hasattr(task, '_patrol_store'):
            del task._patrol_store
        task._patrol_catalog = load_patrol_points(self.world)
        task._patrol_map_id = mid
        task._patrol_landmark_names = None
        self.units = task._patrol_units = resolve_map_units_per_meter(mid, task.storage_root)
        task._patrol_minimap_radius_m = resolve_map_minimap_radius_m(
            mid, self.units, raw_radius_m=self.world.minimap.radius_m)
        task._patrol_resolution_required = True
        task._patrol_resolution_checked = False
        task._patrol_mask_snapshot = cfg.get('小地图图标遮挡掩膜', False)
        task._patrol_interrupted = False
        task._patrol_full_map_fallback = False
        task._patrol_recorded_path = False
        task._patrol_run_pulses = task._patrol_segment_id = 0
        task._patrol_run_pulse_cap, task._patrol_route_pulse_cap = 24000, 4000
        task._patrol_started = self.now()
        task._patrol_deadline = self.now() + min(14400., max(600., len(plan['targets']) * 240.))
        task._wasd_session = uuid4().hex
        task._wasd_context = task._wasd_context_now()
        task._cruise_deadline = None
        task._special_motion = task._special_pose = None
        task._special_pose_verified = False
        task._special_pose_error = 45 * self.units
        task._first_out = task.storage_root / 'checkpoints' / 'egg_thief' / uuid4().hex
        task._first_out.mkdir(parents=True, exist_ok=False)
        # 公共报告链需要覆盖账本：放在本次诊断目录，绝不触碰用户巡航日进度。
        task._patrol_store = DailyPatrolStore(task._first_out / 'coverage.json', radius_units=.01)
        task._first_report = dict(status='setup', finalized=False, map_id=mid,
            observations=[], pulses=[], trajectory=[], planned_routes=[], planned_route=[],
            special_discoveries=[], skipped=[], routes_completed=[], skipped_routes=[],
            route_cursor=0, current_target=None, limits={}, egg_thief_run_id=self.run.run_id)
        task.validate_detection_assets()
        install_background(task)
        task._patrol_preflight_resolution()
        task._patrol_ensure_world_screen()
        self.check()
        base = task._patrol_load_base_image(self.world)
        if base is None:
            raise EggExecutionError('map_unavailable', '新芽地图底图缺失', fatal=True)
        self.base = base
        task._bigmap_registrar = BigMapRegistrar(base)
        task._patrol_ensure_clean_start()
        self.height = TerrainAltitudeLoop(task.storage_root, mid, boosts_enabled=True)
        # 没有 mesh/terrain 时仍保留显式 TP/nest 锚点与实测按键积分；不得用 XY 猜真高。
        self.height.enabled = True
        from src.map.fixed_sites import load_fixed_sites
        self.catalog = load_fixed_sites(task.storage_root, mid)
        if self.catalog.get('fingerprint') != plan.get('catalog_revision'):
            raise EggExecutionError('catalog_changed', '蛋巢目录已变化，请重新预览', fatal=True)
        self.gather_config = GatherStore(task.storage_root).load_config()
        self.interact_key = resolve_game_key(cfg, '按键_交互')
        self.interact_template = (load_interact_f_template(task.storage_root / 'assets')
                                  if self.interact_key.lower() == 'f' else None)
        self.prepared = True

    def release(self):
        if self.task._flight.release_all() is not True:
            raise EggExecutionError('release_unconfirmed', '输入释放未确认', fatal=True)

    def _input_ready(self):
        flight = self.task._flight
        if (getattr(flight, 'interruption_reason', None)
                or getattr(self.task, '_patrol_action_unknown', ())
                or getattr(flight, '_cancel', self.run.cancel_event).is_set()):
            raise EggExecutionError('input_unknown', '输入已取消或存在未知动作；禁止重发', fatal=True)
        self.check()

    def close(self):
        try:
            try:
                self.release()
            finally:
                self.task._cleanup()
        finally:
            self.task.config = self.original_config

    def finalize_report(self, status, reason):
        from datetime import datetime, timezone
        task = self.task
        report = getattr(task, '_first_report', None)
        if not isinstance(report, dict) or report.get('egg_thief_run_id') != self.run.run_id:
            return
        aa = getattr(task, '_aa_report_runner', None)
        if aa is not None and not aa.finish_reports():
            raise RuntimeError('偷蛋航段报告仍在写入')
        released = not reason.startswith('cleanup_unconfirmed:')
        report.update(finalized=released, finished_at=datetime.now(timezone.utc).isoformat(),
                      egg_thief_status=status, egg_thief_reason=reason)
        task._patrol_checkpoint('complete' if status == 'completed' else status, force=True)

    def invalidate_anchor(self):
        self.anchor = None
        if self.height is not None:
            self.height.est_z = None

    def _build_localizer(self, route):
        from src.autopilot.localizer import CorridorImage, SiftCorridorLocalizer
        from src.autopilot.precision_arrival import PrecisionLocalizer
        matcher = self.task._patrol_build_minimap_matcher(self.world, route, timeline_only=True)
        if matcher is None:
            raise EggExecutionError('localization_unavailable', '小地图走廊不可用', fatal=True)
        corridor = CorridorImage.from_matcher(matcher, self.base)
        icon_mask = bool(self.task.config.get('小地图图标遮挡掩膜', False))
        sift_loc = SiftCorridorLocalizer(corridor, icon_mask_enabled=icon_mask)
        self.localizer = PrecisionLocalizer(corridor, fallback_localizer=sift_loc, icon_mask_enabled=icon_mask)

    @staticmethod
    def _corridor_m(leg):
        return min(6., float((leg.get('coverage') or {}).get('corridor_m') or 6.))

    def _accept_tp_departure(self, origin, error, leg, started):
        from src.map.wasd_navigation import Measurement
        # 复用本次 TP 已完成的实测或巡航 TP 观察缓存；大地图仿射残差通常 8-12 单位，
        # 因此分别校验落点距离与不确定度，避免把正常传送误杀为 tp_unverified。
        is_cached = isinstance(origin, Measurement) and origin.source == 'tp_cache'
        time_ok = (isinstance(origin, Measurement)
                   and (origin.captured_at <= self.now() if is_cached else started <= origin.captured_at <= self.now()))
        valid = (isinstance(origin, Measurement) and origin.context == self.task._wasd_context
                 and origin.source in ('bigmap_player_marker', 'minimap_tp_arrival', 'tp_cache') and origin.verified
                 and time_ok
                 and isinstance(error, (int, float)) and not isinstance(error, bool)
                 and math.isfinite(error) and error >= 0)
        distance = (math.dist(origin.position.as_tuple(), _xy(leg['departure']['position']))
                    if isinstance(origin, Measurement) else None)
        max_dist = max(25.0, self._corridor_m(leg)) * self.units
        max_err = 20.0 * self.units
        accepted = valid and distance <= max_dist and error <= max_err
        self.task._first_report.setdefault('egg_departures', []).append(dict(
            kind='teleport', accepted=bool(accepted), observed_after=started,
            measurement=asdict(origin) if isinstance(origin, Measurement) else None,
            uncertainty_world=error, distance_world=distance, corridor_m=self._corridor_m(leg)))
        if not accepted:
            raise EggExecutionError('tp_unverified', '本次传送实测未确认，或落点偏离计划出发走廊')

    def _publish_plan(self):
        task = self.task
        task.info_set('当前航线', str(task._patrol_active_route_id))
        task._first_report['current_route'] = dict(route_id=task._patrol_active_route_id,
            name=task._patrol_active_route_name)
        task._first_report['units_per_meter'] = self.units
        planned = task._first_report.setdefault('planned_routes', [])
        leg = dict(route_id=task._patrol_active_route_id, name=task._patrol_active_route_name,
                   waypoints=[dict(point) for point in self.route])
        index = next((i for i, row in enumerate(planned) if row['route_id'] == leg['route_id']), None)
        if index is None:
            planned.append(leg)
        else:
            planned[index] = leg
        task._patrol_live_plan = dict(run_id=task._first_out.name, map_id=task._patrol_map_id,
            route_id=str(task._patrol_active_route_id), name=task._patrol_active_route_name,
            waypoints=tuple(dict(x=point['x'], y=point['y']) for point in self.route),
            coverage_radius_units=None)

    def start_leg(self, target, leg):
        from src.map.patrol_routes import DepartureRef, RouteWaypoint, PatrolRoute, plan_authored_departure
        from src.map.wasd_navigation import CruiseTestController
        task = self.task
        self.check()
        self.release()
        self._input_ready()
        task._clear_patrol_live_plan()
        task._patrol_live_pulses = []
        task._first_report['current_target'] = None
        task._patrol_active_route_id = f'egg-{target["target_id"]}'
        task._patrol_active_route_name = str(target.get('label', target['target_id']))
        task._patrol_altitude_done = set()
        task._patrol_action_done, task._patrol_action_unknown = set(), set()
        destination = _xy(target['position'])
        if math.dist(_xy(leg['to']), destination) > .01 or abs(float(leg['to'][2]) - float(target['z'])) > .01:
            raise EggExecutionError('invalid_plan', '航段终点与目标身份不一致', fatal=True)
        source = _xy(leg['from'])
        self._active_leg = leg
        leg_wps = list(leg.get('waypoints') or [])
        self.route = [dict(point_id='departure', x=source[0], y=source[1])]
        for idx, wp in enumerate(leg_wps, start=1):
            self.route.append(dict(point_id=f'corridor-wp-{idx}', x=float(wp[0]), y=float(wp[1])))
        self.route.append(dict(point_id=target['target_id'], x=destination[0], y=destination[1], must_reach=True))
        self._publish_plan()
        self._build_localizer(self.route)
        actual_tp = leg['mode'] == 'teleport'
        ceiling = (leg.get('clearance') or {}).get('ceiling_z')
        if ceiling is not None:
            self.height.ceiling_z = min(self.height.ceiling_z, _number(ceiling, '高度上限'))
        if _number(leg['cruise_z'], '巡航高度') > self.height.ceiling_z:
            raise EggExecutionError('altitude_ceiling', '所需巡航高度超过冻结计划的硬上限')
        if actual_tp:
            dep = leg['departure']
            ref = DepartureRef(**dict(dep['departure_ref']))
            authored = PatrolRoute(task._patrol_active_route_id, task._patrol_active_route_name,
                (RouteWaypoint('departure', ref.x, ref.y, departure_ref=ref),
                 RouteWaypoint(target['target_id'], *destination, must_reach=True)))
            _, tp = plan_authored_departure(authored, self.world, self.units)
            started = self.now()
            self.origin, self.error = task._patrol_teleport(tp, self.origin, self.error)
            self._accept_tp_departure(self.origin, self.error, leg, started)
            self.prior = self.origin.position.as_tuple()
            self.height.est_z = _number(dep['z'], 'TP高度')
            self.anchor = None
        else:
            fresh = self.observe()
            if not credible(fresh, self.now(), self.units) or self.anchor is None:
                raise EggExecutionError('continuation_unverified', '续飞锚点不可用')
        task._patrol_last_fix = self.origin, self.error
        start_panel = task._patrol_start_speed(task._first_report)
        self.controller = CruiseTestController(units=self.units, speed_input=start_panel,
            pulse_seconds=.2, speed_gain=task._speed_gain(task._first_report), boundary=self.world.boundary,
            holes=self.world.holes)
        prior_fn = getattr(task, '_camera_speed_prior', None)
        if callable(prior_fn):
            try:
                patrol_speed = float(prior_fn(start_panel))
                if math.isfinite(patrol_speed) and patrol_speed > 0:
                    self.controller.speed = patrol_speed
            except Exception:
                pass
        heading = task._patrol_arrival_heading if actual_tp else getattr(self, 'camera_heading', None)
        if type(heading) not in (float, int) or not math.isfinite(heading):
            raise EggExecutionError('heading_unknown', '缺少已知镜头朝向')
        self.controller.heading = heading
        task._patrol_controller = self.controller
        task._patrol_current_speed = self.controller.speed
        task._patrol_minimap_reset_localization_state(self.origin, self.error)
        return actual_tp

    def takeoff(self, *, departure):
        from src.autopilot.terrain_altitude import TAKEOFF_BASE_AGL, vertical_delta_m
        task = self.task
        self.check()
        if not departure:
            # Follow user's normal patrol takeoff preference (default: continuous jump
            # Space + Space + hold 0.5s Space) directly without hardcoding T mount first.
            task._patrol_mount_policy = 'mounted'
        before_count = len(task._first_report.get('takeoff_attempts', ()))
        try:
            task._patrol_takeoff(departure=departure)
        except (EggCancelled, EggSkipped, EggExecutionError):
            raise
        except Exception as exc:
            raise EggExecutionError('takeoff_unverified', str(exc), fatal=False) from exc
        rows = task._first_report.get('takeoff_attempts', ())
        if len(rows) != before_count + 1 or rows[-1].get('after_airborne') is not True:
            raise EggExecutionError('takeoff_unverified', '起飞未确认')
        row = rows[-1]
        if row['before_airborne'] is False:
            idx = row.get('input_receipt_index')
            rec = task._first_report['takeoff_input'][idx]
            if rec.get('accepted') is not True:
                raise EggExecutionError('input_unknown', '起飞回执未知', fatal=False)
            _receipt(rec.get('hold'), key=task._flight.takeoff_key)
            self.height.est_z += TAKEOFF_BASE_AGL
        if row.get('airborne_compensation_seconds'):
            receipt = _receipt(task._flight.hold_snapshot(), key=task._flight.ascend_key)
            self.height.est_z += vertical_delta_m(receipt['held_seconds'], 'stop')
        self.check()
        self.anchor = None

    def climb_to(self, cruise_z):
        from src.autopilot.terrain_altitude import vertical_seconds_for_delta, vertical_delta_m
        from src.tasks.route_action_execution import execute
        from src.map.wasd_navigation import Point
        if self.height.est_z is None:
            raise EggExecutionError('altitude_unknown', '没有有效高度锚点')
        if cruise_z > self.height.ceiling_z:
            raise EggExecutionError('altitude_ceiling', f'计划高度 {cruise_z:g} 超过上限 {self.height.ceiling_z:g}')
        timing = (self._active_leg or {}).get('time') or {}
        if timing.get('climb_mode') == 'smooth':
            # 边飞边调模式：仅在起飞点紧贴陡坡/建筑时原地小幅预抬 pop_climb_seconds，其余交由飞行中平滑爬升。
            pop_s = float(timing.get('pop_climb_seconds') or 0.0)
            if pop_s <= 0.1:
                return
            target_z = min(cruise_z, self.height.est_z + vertical_delta_m(pop_s, 'stop'))
        else:
            target_z = cruise_z
        for index in range(24):
            self.check()
            remaining = target_z - self.height.est_z
            if remaining <= .5:
                return
            seconds = min(3., vertical_seconds_for_delta(remaining, 'stop'))
            action_id = f'egg-climb-{uuid4().hex}'
            entry = dict(point_id='egg-climb', actions=[dict(id=action_id, kind='ascend',
                         seconds=seconds, mode='stop')], _actions_version=1)
            before = time.monotonic()
            execute(self.task, entry, index + 1, Point(*self.prior), brake=False)
            receipt = _receipt(self.task._flight.hold_snapshot(), key=self.task._flight.ascend_key, after=before)
            # 不取请求时长，也不调用会 clamp 的地表重置。
            self.height.est_z += vertical_delta_m(receipt['held_seconds'], 'stop')
            if self.height.est_z > self.height.ceiling_z:
                raise EggExecutionError('altitude_ceiling', '实际按键估高已超过高度上限')
        raise EggExecutionError('climb_budget', '原地抬升次数上限仍未达高')

    def _measurement(self, obs):
        from src.map.wasd_navigation import Measurement, Point
        # 原生 SIFT 不冒充 verified 大地图。prepared_departure 显式接管此观测。
        return Measurement(Point(*obs.position), obs.stamp, str(obs.frame_id), self.task._wasd_context,
                           False, source='minimap_sift')

    def _departure_fix(self, leg):
        corridor = self._corridor_m(leg)
        obs = None
        for attempt in range(4):
            obs = self.observe(interactions=False)
            if (credible(obs, self.now(), self.units, max_error_m=corridor)
                    and obs.airborne is True
                    and math.dist(obs.position, _xy(leg['from'])) + obs.error <= corridor * self.units):
                break
            if attempt < 3:
                self.wait(.2)
        else:
            self.task._first_report['egg_departure_rejected'] = _observation_data(obs)
            raise EggExecutionError('departure_unverified',
                '爬升后尚未取得计划走廊内的新鲜飞行定位；已保留观测回执')
        self.origin, self.error = self._measurement(obs), obs.error
        self.route[0].update(x=obs.position[0], y=obs.position[1])
        self._publish_plan()
        return self.origin, self.error

    def fly(self, target, leg):
        from src.autopilot.terrain_altitude import vertical_seconds_for_delta
        from src.map.patrol_motion import MotionLearning
        task = self.task
        learning = MotionLearning(speed=self.controller.speed, context=task._wasd_context, session_id=task._wasd_session)
        cruise_z = _number(leg['cruise_z'], '巡航高度')
        timing = leg.get('time') or {}
        use_smooth = timing.get('climb_mode') == 'smooth'
        deferred_s = None
        if use_smooth and self.height is not None and self.height.est_z is not None:
            remaining = cruise_z - self.height.est_z
            if remaining > 0.5:
                deferred_s = vertical_seconds_for_delta(remaining, 'smooth')
        exec_opts = dict(
            prepared_departure=True,
            arrival_radius_m=10.0,
            allow_in_place_recovery=False,
            terrain_altitude=self.height,
            prepared_departure_observer=lambda: self._departure_fix(leg),
            control_settings=self.camera_settings,
        )
        if use_smooth:
            # 边飞边调模式：由现有巡航 AA 运行器起步后平滑爬升，同时保留 3D 地形+mesh 防触底抬升。
            exec_opts['deferred_climb_seconds'] = deferred_s
        else:
            exec_opts['fixed_altitude_z'] = cruise_z
        waypoints = list(leg.get('waypoints') or [])
        same_alt_corridor = (
            bool(waypoints)
            and abs(float(waypoints[0][2]) - float(cruise_z)) <= 1.0
        )
        from src.map.wasd_navigation import NavigationError

        def _follow_segment(seg_route, seg_origin, seg_err, seg_opts, *, allow_near_handoff: bool):
            try:
                res = task._patrol_follow_route(
                    self.controller, learning, seg_route, seg_origin, seg_err,
                    start_counter=task._patrol_run_pulses, execution_options=seg_opts,
                )
            except NavigationError as exc:
                self.release()
                self.camera_heading = self.controller.heading
                if allow_near_handoff:
                    try:
                        near_obs = self.observe(interactions=False)
                        if near_obs.airborne is True and near_obs.position is not None:
                            near_m = math.dist(near_obs.position, _xy(target['position'])) / max(self.units, 1e-6)
                            if near_m <= 18.0:
                                log_info = getattr(task, 'log_info', None)
                                if callable(log_info):
                                    log_info(f'偷蛋航段末段轻微偏航/过冲（距蛋 {near_m:.1f}m），直接转入空中精确 WASD 回拉校准')
                                return
                    except Exception:
                        pass
                raise EggExecutionError('flight_incomplete', str(exc)) from exc
            self.release()
            self.camera_heading = self.controller.heading
            if res.get('status') != 'complete':
                if allow_near_handoff:
                    try:
                        near_obs = self.observe(interactions=False)
                        if near_obs.airborne is True and near_obs.position is not None:
                            near_m = math.dist(near_obs.position, _xy(target['position'])) / max(self.units, 1e-6)
                            if near_m <= 18.0:
                                log_info = getattr(task, 'log_info', None)
                                if callable(log_info):
                                    log_info(f'偷蛋航段未完全闭环（距蛋 {near_m:.1f}m），直接转入空中精确 WASD 回拉校准')
                                return
                    except Exception:
                        pass
                raise EggExecutionError('flight_incomplete', str(res.get('status')))

        start_xy = None
        if self.origin is not None and getattr(self.origin, 'position', None) is not None:
            pos = self.origin.position
            start_xy = pos.as_tuple() if hasattr(pos, 'as_tuple') else (float(pos[0]), float(pos[1]))
        elif self.prior is not None:
            start_xy = (float(self.prior[0]), float(self.prior[1]))
        if start_xy is not None and not (waypoints and not same_alt_corridor) and len(self.route) <= 2:
            from src.autopilot.guidance import GuidanceConfig, stop_distance
            brake_m = stop_distance(GuidanceConfig(units=self.units), float(self.controller.speed), brake=True) / max(self.units, 1e-6)
            direct_wasd_m = min(24.0, max(16.0, brake_m + 3.0))
            dist_to_egg_m = math.dist(start_xy, _xy(target['position'])) / max(self.units, 1e-6)
            if dist_to_egg_m <= direct_wasd_m:
                if use_smooth and self.height is not None and self.height.est_z is not None and (cruise_z - self.height.est_z) > 0.5:
                    self._adjust_altitude_to(cruise_z)
                log_info = getattr(task, 'log_info', None)
                if callable(log_info):
                    log_info(f'近距目标（距起点 {dist_to_egg_m:.1f}m <= {direct_wasd_m:.1f}m），原地抬升后跳过巡航，直接由八向精对立即接管')
                self._input_ready()
                if self.controller is not None and self.controller.heading is not None:
                    self._pre_align_camera_heading = float(self.controller.heading) % 360.0
                elif getattr(self, 'camera_heading', None) is not None:
                    self._pre_align_camera_heading = float(self.camera_heading) % 360.0
                else:
                    self._pre_align_camera_heading = self._read_ground_arrow_heading()
                self.prior = start_xy
                return
        if waypoints and not same_alt_corridor:
            # Covered egg with mid-air altitude drop: fly high-altitude straight to outer open-sky anchor (waypoints[0]),
            # descend to entry_z, then glide through any interior doorway waypoints to egg.
            anchor = waypoints[0]
            anchor_xy = [float(anchor[0]), float(anchor[1])]
            entry_z = float(anchor[2])
            route_to_anchor = [dict(self.route[0]), dict(self.route[-1], x=anchor_xy[0], y=anchor_xy[1])]
            _follow_segment(route_to_anchor, self.origin, self.error, exec_opts, allow_near_handoff=False)
            self.prior = anchor_xy
            self._adjust_altitude_to(entry_z)
            # Interior corridor segment(s): horizontal glide under overhang through doorway waypoints to egg
            obs_mid = self.observe(interactions=False)
            cur_xy = list(obs_mid.position) if (obs_mid and obs_mid.position is not None) else anchor_xy
            cur_err = float(obs_mid.error) if obs_mid else self.error
            seg2_route = [dict(self.route[0], x=cur_xy[0], y=cur_xy[1])]
            for idx, wp in enumerate(waypoints[1:], start=1):
                seg2_route.append(dict(self.route[-1], point_id=f'corridor-wp-{idx}', x=float(wp[0]), y=float(wp[1])))
            seg2_route.append(dict(self.route[-1], x=float(target['position'][0]), y=float(target['position'][1])))
            seg2_opts = dict(
                prepared_departure=True,
                arrival_radius_m=5.0,
                allow_in_place_recovery=False,
                terrain_altitude=self.height,
                fixed_altitude_z=entry_z,
                control_settings=self.camera_settings,
            )
            _follow_segment(
                seg2_route,
                self._measurement(obs_mid) if obs_mid and obs_mid.position else self.origin,
                cur_err,
                seg2_opts,
                allow_near_handoff=True,
            )
        else:
            # 单段直飞或同高度折线走廊：直接交由同一 AARunner 连续弧线过弯（与 001 巡航一致），避免拐点刹停冷启动大角过冲
            _follow_segment(self.route, self.origin, self.error, exec_opts, allow_near_handoff=True)
        self._input_ready()
        if self.controller is not None and self.controller.heading is not None:
            self._pre_align_camera_heading = float(self.controller.heading) % 360.0
        elif getattr(self, 'camera_heading', None) is not None:
            self._pre_align_camera_heading = float(self.camera_heading) % 360.0
        else:
            self._pre_align_camera_heading = self._read_ground_arrow_heading()
        last_fix = getattr(self.task, '_patrol_last_fix', None)
        if (isinstance(last_fix, (tuple, list)) and len(last_fix) >= 1
                and isinstance(last_fix[0], (tuple, list)) and len(last_fix[0]) >= 2
                and math.dist(last_fix[0][:2], _xy(target['position'])) <= 25.0 * self.units):
            self.prior = (float(last_fix[0][0]), float(last_fix[0][1]))
        else:
            self.prior = _xy(target['position'])

    def _adjust_altitude_to(self, target_z):
        from src.autopilot.terrain_altitude import vertical_seconds_for_delta, vertical_delta_m
        from src.tasks.route_action_execution import execute
        from src.map.wasd_navigation import Point
        if self.height is None or self.height.est_z is None:
            return
        for index in range(24):
            self.check()
            delta = float(target_z) - float(self.height.est_z)
            if abs(delta) <= 1.0:
                return
            kind = 'ascend' if delta > 0 else 'descend'
            seconds = min(3.0, abs(vertical_seconds_for_delta(delta, 'stop')))
            if seconds < 0.06:
                return
            action_id = f'egg-alt-{uuid4().hex}'
            entry = dict(point_id='egg-alt', actions=[dict(id=action_id, kind=kind,
                         seconds=seconds, mode='stop')], _actions_version=1)
            before = time.monotonic()
            execute(self.task, entry, index + 1, Point(*self.prior), brake=False)
            key = self.task._flight.ascend_key if kind == 'ascend' else self.task._flight.descend_key
            receipt = _receipt(self.task._flight.hold_snapshot(), key=key, after=before)
            sign = 1.0 if kind == 'ascend' else -1.0
            self.height.est_z += sign * abs(vertical_delta_m(receipt['held_seconds'], 'stop'))

    def observe(self, *, interactions=True):
        from src.image.flight_pixel_detector import detect_flight_pixels
        from src.tasks.gathering import crop_roi, _match_interact_f_keycap, parse_loot_lines, _extract_ocr_texts
        self.check()
        self.task._patrol_budget()
        frame = self.task.next_frame()
        stamp = self.task._first_capture(frame, self.previous_stamp)
        self.previous_stamp = stamp
        if self.task._diagnostic_screen(frame) != 'world':
            raise EggExecutionError('world_unavailable', '没有新鲜世界画面')
        meta = self.task.metadata_for_frame(frame)
        if meta is None or meta.timestamp != stamp:
            raise EggExecutionError('capture_unknown', '截图身份缺失')
        fix = self.localizer.locate(frame, stamp, prior=self.prior, search_radius=30 * self.units, precision=True)
        pixel = detect_flight_pixels(frame).status
        state, active, loot = None, '', []
        if interactions:
            state = self.task._patrol_mount_prompt_state(frame)
            patch = crop_roi(frame, self.gather_config['interact_roi'])
            rows = self.task._ocr_boxes(patch) if patch is not None else []
            cap_ok, _, cap_y = (_match_interact_f_keycap(patch, template=self.interact_template)
                               if self.interact_key.lower() == 'f' else (False, 0, None))
            active = active_egg_from_boxes(rows, self.interact_key, keycap_y=cap_y if cap_ok else None)
            loot_patch = crop_roi(frame, self.gather_config['loot_roi'])
            loot_lines = _extract_ocr_texts(self.task._ocr_boxes(loot_patch)) if loot_patch is not None else []
            loot = parse_loot_lines(loot_lines)
            for text in loot_lines:
                if _egg_text(text) and re.match(r'^(?:获得|拾取|已获得|获取)[:：\s]+', text) and not parse_loot_lines([text]):
                    name = re.sub(r'^(?:获得|拾取|已获得|获取)[:：\s]+', '', text).strip()
                    loot.append(dict(item=name, count=1))
        counts = Counter()
        for row in loot:
            counts[row['item']] += row['count']
        self.last = Observation(stamp, meta.sequence, tuple(fix.position) if fix.position is not None else None,
            float(fix.sigma), bool(fix.accepted and fix.captured_at == stamp),
            True if pixel == 'airborne' else False if pixel == 'ground' else None,
            state, active, tuple(counts.items()))
        report = getattr(self.task, '_first_report', None)
        if isinstance(report, dict):
            observations = report.setdefault('egg_observations', [])
            observations.append(dict(**_observation_data(self.last), age_seconds=self.now() - stamp,
                                     purpose='interaction' if interactions else 'navigation',
                                     localization=fix.to_dict()))
            del observations[:-64]
        if self.last.position_valid and self.last.position is not None:
            try:
                from src.map.wasd_navigation import Point
                pos = self.last.position
                err = float(self.last.error)
                self.task._special_pose = pos
                self.task._special_pose_error = err
                self.task._special_pose_verified = True
                self.task._patrol_last_fix = (pos, err)
                if hasattr(self.task, 'info_set'):
                    self.task.info_set('当前坐标', f'{pos[0]:.1f}, {pos[1]:.1f}')
                if hasattr(self.task, '_patrol_trace'):
                    self.task._patrol_trace(
                        Point(*pos), err, 'minimap',
                        label='egg_align' if not interactions else 'egg_interact',
                        captured_at=stamp,
                    )
            except Exception:
                pass
        if credible(self.last, self.now(), self.units, max_error_m=2. if interactions else 6.):
            self.prior = self.last.position
        return self.last

    def _settle(self, target, *, ground=False, require_egg=False, seconds=4., radius_m=None):
        self.release()
        samples = []
        no_egg_ground_frames = 0
        eff_radius = float(radius_m) if radius_m is not None else (6.0 if ground else 2.0)
        deadline = self.now() + seconds
        while self.now() < deadline:
            if samples or no_egg_ground_frames:
                self.wait(.12)
            obs = self.observe(interactions=ground or require_egg)
            state_ok = (obs.airborne is False and obs.mount_state == 'on_foot') if ground else obs.airborne is True
            # 落地已看到激活蛋交互提示时，放宽表坐标偏移容差至 6.0m 并立即放行拾取，避免多等停稳帧错过提示
            if require_egg and state_ok and obs.active_egg and credible(obs, self.now(), self.units, target=target, radius_m=6.0):
                return obs
            if (not credible(obs, self.now(), self.units, target=target, radius_m=eff_radius) or not state_ok
                    or require_egg and not obs.active_egg):
                samples.clear()
                if require_egg and obs.airborne is False and obs.mount_state == 'on_foot' and not obs.active_egg:
                    no_egg_ground_frames += 1
                    # 连续 3 帧（~0.45s）稳态步行仍无交互提示再切微调，防止按键刚松开、提示尚未弹出就误判
                    if no_egg_ground_frames >= 3:
                        return None
                    continue
                self.wait(.12)
                continue
            no_egg_ground_frames = 0
            samples.append(obs)
            samples = samples[-3:]
            if stationary(samples, self.units):
                baseline = Counter()
                for sample in samples:
                    baseline |= Counter(dict(sample.loot))
                return replace(obs, loot=tuple(baseline.items()))
        return None

    def _small_step(self, target, obs, *, ground=False, gain=1.0, jump=False):
        from src.autopilot.precision_arrival import execute_wasd_micro_step, plan_wasd_micro_step
        from src.map.wasd_navigation import Point
        self._input_ready()
        if self.controller is None or not credible(obs, self.now(), self.units):
            return None
        speed = (max(5.5, float(self.task.config.get('地面速度(单位)', 550.)) / 100.) * self.units
                 if ground else self.controller.speed)
        step_axes = (self.controller.movement_axes if hasattr(self.controller, 'movement_axes')
                     else self.controller.axes)
        plan = plan_wasd_micro_step(
            obs.position,
            _xy(target['position']),
            axes=step_axes,
            speed=speed,
            units=self.units,
            ground=ground,
            pos_error=min(obs.error, 1.0 * self.units),
            stop_radius_m=0.25 if ground else 0.22,
            max_distance_m=6.0 if ground else 26.0,
            gain=gain,
            safe_leg=None if ground else (lambda a, b: self.controller.safe_leg(Point(*a), Point(*b))),
            clearance=None if ground else (lambda p: self.controller.clearance(Point(*p))),
        )
        if plan is None:
            return None
        if jump and plan.duration > 0.18:
            from dataclasses import replace as _dc_replace
            plan = _dc_replace(plan, duration=0.18, max_wall_seconds=max(plan.max_wall_seconds, 0.75))
        before = time.monotonic()
        try:
            raw = execute_wasd_micro_step(
                self.task._flight, plan, screen_guard=self.task._patrol_world_guard, jump=jump)
        except (RuntimeError, ValueError) as exc:
            raise EggExecutionError('input_unknown', str(exc), fatal=False) from exc
        _receipt(dict(raw, key=plan.key.lower(), reason='completed'), key=plan.key.lower(), after=before)
        self.wait(.48 if jump else (.24 if plan.distance_m <= 1.5 else .32 if plan.distance_m <= 5.0 else .40))
        return plan

    def align(self, target):
        # 复用精确到达闭环自适应 WASD 微调：方案 D 4 通道 Huber 直接法定位小地图圆心，永不回退转镜头。
        # 先单帧测距，只有进入 1.3m 内或已无需继续微调时才做 3 帧停稳确认，避免每步空等 1.6s。
        from src.autopilot.precision_arrival import adapt_micro_step_gain
        if self.controller is not None and getattr(self, 'camera_heading', None) is not None:
            self.controller.heading = float(self.camera_heading)
        self._aligned_obs = None
        from src.autopilot.ground_interact import compute_pre_drop_hover_target
        target_xy = _xy(target['position'])
        hover_heading = (self.controller.heading if self.controller is not None else getattr(self, 'camera_heading', None))
        hover_xy = compute_pre_drop_hover_target(target_xy, hover_heading, units=self.units, lead_m=0.50)
        hover_target = dict(target, position=hover_xy)
        gain = 1.0
        last_dist_m = None

        def _run_wasd_align(max_steps: int) -> bool:
            nonlocal gain, last_dist_m
            last_pos = None
            last_plan = None
            stall_steps = 0
            best_dist = float('inf')
            for _ in range(max_steps):
                obs = self.observe(interactions=False)
                if obs.airborne is not True or obs.position is None:
                    break
                dist_m = math.dist(obs.position, target_xy) / max(self.units, 1e-6)
                hover_dist_m = math.dist(obs.position, hover_xy) / max(self.units, 1e-6)
                last_dist_m = hover_dist_m
                if hover_dist_m <= 0.45:
                    settled = self._settle(target, seconds=1.2)
                    if settled is not None:
                        self._aligned_obs = settled
                        return True
                if hover_dist_m + 0.15 < best_dist:
                    best_dist = hover_dist_m
                    stall_steps = 0
                else:
                    stall_steps += 1
                    if stall_steps >= 4 and dist_m > 2.0:
                        break
                if last_pos is not None and last_plan is not None:
                    gain = adapt_micro_step_gain(
                        gain,
                        last_plan.expected_m,
                        obs.position[0] - last_pos[0],
                        obs.position[1] - last_pos[1],
                        last_plan.axis_xy,
                        self.units,
                    )
                plan = self._small_step(hover_target, obs, gain=gain)
                if plan is None:
                    break
                last_pos = obs.position
                last_plan = plan
            return False

        if _run_wasd_align(20):
            return
        # 若因过冲/转弯半径不足未能落入 2.0m，沿安全来向走廊后撤 ~8m 重新迂回对准一次
        if last_dist_m is not None and last_dist_m > 2.0 and self.route and len(self.route) >= 2:
            prev_wp = self.route[-2]
            vx = float(prev_wp['x']) - float(target_xy[0])
            vy = float(prev_wp['y']) - float(target_xy[1])
            vlen = math.hypot(vx, vy)
            if vlen > 2.0 * self.units:
                pull_u = min(8.0 * self.units, vlen * 0.6)
                pull_xy = [target_xy[0] + (vx / vlen) * pull_u, target_xy[1] + (vy / vlen) * pull_u]
                pull_target = dict(target, position=pull_xy)
                log_info = getattr(self.task, 'log_info', None)
                if callable(log_info):
                    log_info(f'空中精调未收敛（距蛋 {last_dist_m:.1f}m），沿来向安全走廊后撤重对准')
                for _ in range(4):
                    pobs = self.observe(interactions=False)
                    if pobs.airborne is not True or pobs.position is None:
                        break
                    if math.dist(pobs.position, target_xy) / max(self.units, 1e-6) >= 6.0:
                        break
                    if self._small_step(pull_target, pobs, gain=1.0) is None:
                        break
                gain = 1.0
                if _run_wasd_align(10):
                    return
        settled = self._settle(target, seconds=2.0, radius_m=2.0)
        if settled is not None:
            self._aligned_obs = settled
            return
        # 若空中精调与来向迂回后仍停在 4.5m 内，允许直接下坐骑改由地面八向 WASD 走近蛋巢
        if last_dist_m is not None and last_dist_m <= 4.5:
            fallback_settled = self._settle(target, seconds=2.0, radius_m=4.5)
            if fallback_settled is not None:
                log_info = getattr(self.task, 'log_info', None)
                if callable(log_info):
                    log_info(f'空中精调停在距蛋 {last_dist_m:.2f}m（<=4.5m），直接下坐骑改用地面八向 WASD 走近蛋巢')
                self._aligned_obs = fallback_settled
                return
        if last_dist_m is not None and last_dist_m > 2.0:
            raise EggExecutionError('alignment_unverified', f'精调与来向迂回后仍距目标 {last_dist_m:.2f}m（>4.5m），拒绝降落')
        raise EggExecutionError('alignment_unverified', '约 2 米内的新鲜定位/停稳证据不足，不下骑乘')

    def dismount(self, target):
        self.check()
        cached = getattr(self, '_aligned_obs', None)
        if (cached is not None and cached.airborne is True
                and credible(cached, self.now(), self.units, target=target, radius_m=4.5)):
            obs = cached
        else:
            obs = self._settle(target, seconds=2.0, radius_m=4.5)
        self._aligned_obs = None
        if obs is None:
            raise EggExecutionError('alignment_unverified', '下骑乘前落点证据已失效')
        drop = max(0., (self.height.est_z or float(target['z'])) - float(target['z']))
        initial_wait = min(20., max(4., math.sqrt(2 * drop / 9.8) + 3.))
        for retry in range(3):
            self.release()
            before = time.monotonic()
            accepted = self.task._flight.dismount(screen_guard=self.task._patrol_world_guard)
            if accepted is not True:
                raise EggExecutionError('input_unknown', '退出骑乘按键未确认', fatal=False)
            _receipt(self.task._flight.hold_snapshot(), key=self.task._flight.dismount_key, after=before)
            self.check()
            self.task._patrol_mount_policy = 'dismounted'
            # 等待弹道落地并主动确认已真正退出骑乘且双脚着地，避免吞键导致浮空误判无蛋
            self.wait(initial_wait if retry == 0 else min(8.0, initial_wait))
            land_deadline = self.now() + 2.5
            while self.now() < land_deadline:
                landed = self.observe(interactions=True)
                if landed.airborne is False and landed.mount_state == 'on_foot':
                    self._ground_heading_locked = False
                    self._ground_stall_count = 0
                    if self.controller is not None:
                        from src.autopilot.ground_interact import estimate_post_dismount_camera_heading
                        air_hdg = getattr(self, '_pre_align_camera_heading', self.camera_heading)
                        arrow_hdg = self._read_ground_arrow_heading()
                        est = estimate_post_dismount_camera_heading(air_hdg, arrow_hdg)
                        if est is not None:
                            self.controller.heading = est
                            self.camera_heading = est
                    return
                self.wait(0.25)
            log_info = getattr(self.task, 'log_info', None)
            if callable(log_info) and retry < 2:
                log_info(f'退出骑乘落地未确认（airborne={landed.airborne}, mount={landed.mount_state}），第 {retry + 2}/3 次重试下坐骑')
        raise EggExecutionError('mount_unverified', '多次退出骑乘后仍未确认落地步行')

    def gather_ready(self, target):
        return self._settle(target, ground=True, require_egg=True)

    def interact(self):
        self.check()
        ok = False
        before = time.monotonic()
        for retry in range(2):
            self.release()
            self.wait(0.08 if retry == 0 else 0.18)
            self.check()
            before = time.monotonic()
            ok = self.task._flight.hold(self.interact_key, .8, screen_guard=self.task._patrol_world_guard)
            if ok is True:
                break
        if ok is not True:
            return False, None
        receipt = _receipt(self.task._flight.hold_snapshot(), key=self.interact_key, after=before)
        self.check()
        return ok, receipt

    def check_center_reward(self, target, *, after, ready_obs=None):
        # 按下 F 后直接截取画面中心 500x500 区域做 OCR 识别，并保存成功偷取证据图。
        from pathlib import Path
        import cv2
        from src.tasks.gathering import _extract_ocr_texts
        self.check()
        self.task._patrol_budget()
        frame = self.task.next_frame()
        stamp = self.task._first_capture(frame, self.previous_stamp)
        self.previous_stamp = stamp
        if stamp <= after:
            return None
        center = crop_egg_reward_card(frame)
        if center is None:
            return None
        rows = self.task._ocr_boxes(center)
        texts = [t.strip() for t in _extract_ocr_texts(rows) if str(t).strip()]
        egg_hits = [t for t in texts if _egg_text(t)]
        popup_hits = [t for t in texts if _reward_popup_text(t)]
        if not popup_hits:
            return None
        meta = self.task.metadata_for_frame(frame)
        evidence_path = None
        out_dir = getattr(self.task, '_first_out', None)
        if out_dir is not None:
            try:
                out_dir = Path(out_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                safe_tid = re.sub(r'[^0-9A-Za-z._-]+', '_', str(target.get('target_id', 'egg')))[:48]
                fname = f'egg_evidence_{safe_tid}_{int(time.time() * 1000)}.jpg'
                fpath = out_dir / fname
                ok_enc, buf = cv2.imencode('.jpg', center, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                if ok_enc:
                    fpath.write_bytes(buf.tobytes())
                    evidence_path = str(fpath)
            except Exception:
                evidence_path = None
        items = [dict(item=t, count=1) for t in egg_hits] if egg_hits else [
            dict(item=(getattr(ready_obs, 'active_egg', None) or '奇波蛋'), count=1)
        ]
        report = getattr(self.task, '_first_report', None)
        if isinstance(report, dict):
            report.setdefault('egg_evidence_images', []).append(dict(
                target_id=target.get('target_id'),
                captured_at=stamp,
                path=evidence_path,
                ocr_texts=texts,
                items=items,
            ))
        return dict(
            items=items,
            frame_id=str(meta.sequence if meta is not None else int(stamp * 1000)),
            captured_at=stamp,
            center_ocr_texts=texts,
            evidence_image=evidence_path,
        )

    def dismiss_reward(self):
        """拾取蛋完成后等待 3 秒，按一次 Esc 退出获得蛋的展示页面。"""
        self.check()
        self.release()
        self.wait(3.0)
        self.check()
        self.task._flight.hold('esc', 0.05)
        self.wait(0.3)

    def _read_ground_arrow_heading(self):
        """落地后蛋图标消失、小地图箭头无遮挡，读取当前角色正面朝向（世界角度制）。"""
        try:
            from pathlib import Path
            from src.autopilot.arrow import ArrowReader
            frame = self.task.next_frame()
            reader = getattr(self, '_ground_arrow_reader', None)
            if reader is None:
                asset_dir = getattr(self.task, 'storage_root', None)
                ad = Path(asset_dir) / 'assets' / 'map' if asset_dir else None
                reader = ArrowReader(asset_dir=ad) if (ad and ad.is_dir()) else ArrowReader()
                self._ground_arrow_reader = reader
            arr = reader.read_frame(frame)
            if arr.accepted and arr.heading is not None and math.isfinite(arr.heading):
                return float(arr.heading) % 360.0
        except Exception:
            pass
        return None

    def micro_adjust(self, target, attempt):
        # 落地微调（不再盲按 W 破坏站位，镜头朝向已在落地时由「空中最后可靠镜头 + 落地小地图箭头」解析算出，误差 <=22.5°）：
        # 1) 距蛋 > 1.0m：按解析镜头朝向直接短步向蛋靠近（单步 <=0.65~1.15m），首步实测位移后锁定精确地面镜头（地面 WASD 不再转镜头），
        #    若某步距离反增则无条件按实测位移纠偏；
        # 2) 距蛋 <= 1.0m：原地/极小范围 0.06s 短按旋转（先结合无遮挡小地图箭头朝蛋转向，再 W→D→S→A 顺时针微转绕蛋），每按一次立刻重检交互。
        from src.autopilot.ground_interact import (
            estimate_post_dismount_camera_heading,
            pick_ground_recovery_key,
        )
        from src.autopilot.precision_arrival import (
            _KEY_HEADING_OFFSET_DEG,
            _wrap_angle_diff_deg,
            execute_ground_turn_tap,
            infer_camera_heading_from_step,
        )
        obs = self._settle(target, ground=True, seconds=0.8)
        if obs is None:
            obs = self.observe(interactions=True)
            if obs.airborne is not False or obs.position is None:
                return False
        if obs.active_egg:
            return True
        self._input_ready()
        target_xy = _xy(target['position'])
        arrow_heading = self._read_ground_arrow_heading()
        # 兜底：若落地瞬间未读到箭头，则在首次微调前用空中最后可靠镜头 + 地面箭头解析刷新镜头朝向
        if attempt == 0 and not getattr(self, '_ground_heading_locked', False) and self.controller is not None:
            air_hdg = getattr(self, '_pre_align_camera_heading', self.camera_heading)
            est = estimate_post_dismount_camera_heading(air_hdg, arrow_heading)
            if est is not None:
                self.controller.heading = est
                self.camera_heading = est
        dist_m = math.dist(obs.position, target_xy) / max(self.units, 1e-6)
        log_info = getattr(self.task, 'log_info', None)

        def _recalibrate_ground_camera(step_key, before_xy, after_xy, before_d, after_d):
            if self.controller is None:
                return
            key_u = str(step_key or '').upper()
            moved_away = after_d > before_d + 0.15
            dx = float(after_xy[0]) - float(before_xy[0])
            dy = float(after_xy[1]) - float(before_xy[1])
            disp_m = math.hypot(dx, dy) / max(self.units, 1e-6)
            axis_mismatch = False
            if disp_m >= 0.20 and key_u in _KEY_HEADING_OFFSET_DEG and self.controller.heading is not None:
                actual_deg = math.degrees(math.atan2(dy, dx)) % 360.0
                expected_deg = (float(self.controller.heading) - _KEY_HEADING_OFFSET_DEG[key_u]) % 360.0
                axis_mismatch = abs(_wrap_angle_diff_deg(actual_deg, expected_deg)) > 20.0
            if disp_m >= 0.20 and (moved_away or axis_mismatch or not getattr(self, '_ground_heading_locked', False)):
                prev_hdg = None if (moved_away or axis_mismatch) else self.controller.heading
                inferred = infer_camera_heading_from_step(
                    key_u,
                    dx,
                    dy,
                    units=self.units,
                    prev_heading=prev_hdg,
                    min_displacement_m=0.20,
                )
                if inferred is not None:
                    self.controller.heading = inferred
                    self.camera_heading = inferred
                    self._ground_heading_locked = True
                    return
            # 若受地形阻挡/短点按位移不足，用按键后小地图角色正面箭头反推真实镜头朝向
            if key_u in _KEY_HEADING_OFFSET_DEG:
                arrow_after = self._read_ground_arrow_heading()
                if arrow_after is not None:
                    arrow_cam = (float(arrow_after) + _KEY_HEADING_OFFSET_DEG[key_u]) % 360.0
                    cur_hdg = self.controller.heading
                    if (cur_hdg is None
                            or not getattr(self, '_ground_heading_locked', False)
                            or abs(_wrap_angle_diff_deg(arrow_cam, float(cur_hdg))) > 25.0):
                        self.controller.heading = arrow_cam
                        self.camera_heading = arrow_cam
                        self._ground_heading_locked = True

        if dist_m > 0.35:
            before_pos = obs.position
            stall_cnt = int(getattr(self, '_ground_stall_count', 0))
            use_jump = (stall_cnt >= 1) and (0.45 <= dist_m <= 2.5)
            try:
                plan = self._small_step(target, obs, ground=True, jump=use_jump)
            except EggExecutionError:
                self.check()
                plan = None
            if plan is not None:
                if callable(log_info):
                    hdg_val = getattr(self.controller, 'heading', None)
                    hdg_s = f'{hdg_val:.1f}' if isinstance(hdg_val, (int, float)) else 'None'
                    arr_s = f'{arrow_heading:.1f}' if isinstance(arrow_heading, (int, float)) else 'None'
                    log_info(f'地面微调[{attempt}]: dist={dist_m:.2f}m, cam={hdg_s}, arrow={arr_s}, key={plan.key.lower()}, hop={use_jump}')
                after_obs = self.observe(interactions=True)
                if after_obs is not None and after_obs.active_egg:
                    return True
                if after_obs is not None and after_obs.position is not None:
                    after_dist_m = math.dist(after_obs.position, target_xy) / max(self.units, 1e-6)
                    disp_m = math.hypot(after_obs.position[0] - before_pos[0], after_obs.position[1] - before_pos[1]) / max(self.units, 1e-6)
                    if use_jump:
                        self._ground_stall_count = 0
                    elif disp_m < 0.15 or after_dist_m >= dist_m - 0.08:
                        self._ground_stall_count = stall_cnt + 1
                    else:
                        self._ground_stall_count = 0
                    _recalibrate_ground_camera(plan.key, before_pos, after_obs.position, dist_m, after_dist_m)
                return True
        turn_axes = (
            self.controller.movement_axes
            if self.controller is not None and hasattr(self.controller, 'movement_axes')
            else (self.controller.axes if self.controller is not None else None)
        )
        facing_key = pick_ground_recovery_key(
            attempt,
            obs.position,
            target_xy,
            turn_axes,
            arrow_heading=arrow_heading,
            force_directional=(dist_m > 1.0),
        )
        before = time.monotonic()
        before_pos = obs.position
        hop_turn = (attempt >= 3) and (attempt % 3 == 0) and (dist_m > 0.25)
        if callable(log_info):
            hdg_val = getattr(self.controller, 'heading', None)
            hdg_s = f'{hdg_val:.1f}' if isinstance(hdg_val, (int, float)) else 'None'
            arr_s = f'{arrow_heading:.1f}' if isinstance(arrow_heading, (int, float)) else 'None'
            log_info(f'地面微调[{attempt}]: dist={dist_m:.2f}m, cam={hdg_s}, arrow={arr_s}, key={facing_key}, hop={hop_turn}')
        try:
            raw = execute_ground_turn_tap(
                self.task._flight, attempt, key=facing_key,
                duration=0.14 if hop_turn else 0.055,
                max_wall_seconds=0.75 if hop_turn else 0.45,
                screen_guard=self.task._patrol_world_guard,
                jump=hop_turn,
            )
            key_l = str(raw.get('key', facing_key or '')).lower()
            _receipt(dict(raw, key=key_l, reason='completed'), key=key_l, after=before)
        except RuntimeError:
            self.check()
        self.wait(.42 if hop_turn else .22)
        after_obs = self.observe(interactions=True)
        if after_obs is not None and after_obs.active_egg:
            return True
        if after_obs is not None and after_obs.position is not None and before_pos is not None:
            after_dist_m = math.dist(after_obs.position, target_xy) / max(self.units, 1e-6)
            _recalibrate_ground_camera(facing_key, before_pos, after_obs.position, dist_m, after_dist_m)
        return True

    def can_continue(self, leg):
        if self.anchor is None or self.height.est_z is None:
            return False
        obs = self.observe()
        empty_nest = bool(self.anchor.get('empty_nest'))
        radius_m = 8. if empty_nest else 2.
        max_error_m = 6. if empty_nest else 2.
        z_tol = 2.0 if empty_nest else .5
        return (credible(obs, self.now(), self.units, max_error_m=max_error_m) and obs.mount_state == 'on_foot'
                and obs.airborne is False and math.dist(obs.position, _xy(leg['from'])) <= radius_m * self.units
                and abs(float(leg['from'][2]) - self.anchor['z']) <= z_tol)

    def safe_to_teleport(self):
        if not self.prepared:
            return False
        try:
            self._input_ready()
            self.release()
            self.observe(interactions=False)
            return True
        except EggExecutionError as exc:
            if exc.code == 'world_unavailable':
                return False
            return True
        except Exception:
            return False

    def calibrate_nest(self, target, evidence):
        obs = self.gather_ready(target)
        # 拾取后交互行可能消失：新的拾取证据 + 同位置稳定步行共同确认落点。
        if obs is None:
            obs = self._settle(target, ground=True)
        sites = {t['site_id'] for t in self.catalog.get('eggs', ())
                 if math.dist(_xy(t['position']), _xy(target['position'])) <= 3 * self.units}
        if (obs is None or sites != {target['site_id']} or not evidence.get('items')):
            self.invalidate_anchor()
            return
        z = _number(target['z'], '巢穴高度')
        self.height.est_z = z
        self.height.end_vertical()
        self.anchor = dict(site_id=target['site_id'], z=z, position=obs.position, stamp=obs.stamp)
        self.height._record(dict(event='egg_confirmed_nest', **self.anchor))
        self.origin, self.error = self._measurement(obs), obs.error

    def calibrate_dropped_nest(self, target):
        """抛下后在蛋巢找蛋交互失败（如此处无蛋）时，只要坐标基本在蛋巢附近即以当前蛋巢 (x, y, z) 校准续飞初始锚点。"""
        obs = self._settle(target, ground=True)
        if obs is None:
            candidate = self.observe()
            if (credible(candidate, self.now(), self.units, max_error_m=6.)
                    and candidate.mount_state == 'on_foot' and candidate.airborne is False
                    and math.dist(candidate.position, _xy(target['position'])) <= 8 * self.units):
                obs = candidate
        if obs is None:
            self.invalidate_anchor()
            return
        z = _number(target['z'], '巢穴高度')
        self.height.est_z = z
        self.height.end_vertical()
        self.anchor = dict(site_id=target['site_id'], z=z, position=obs.position, stamp=obs.stamp, empty_nest=True)
        self.height._record(dict(event='egg_dropped_nest_fallback', **self.anchor))
        self.origin, self.error = self._measurement(obs), obs.error
