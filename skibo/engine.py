"""自研原生引擎运行时：进程内启动 SpecialKiboScanTask 并桥接到 UI。

架构设计：
- 纯自研独立自动化运行时，进程内运行，状态直接由 ``task.info`` 获取。
- 桌面服务通过信号接收引擎快照，绝不直接跨线程修改内部状态。

线程模型：
- boot / start 等阻塞操作（设备发现、OCR 加载）放进专用工作线程执行；
  工作线程入口先 CoInitialize，避免 WGC 截图初始化踩 COM 未初始化。
- 控制操作异步派发，保证主线程界面 60FPS 流畅不卡顿。
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import logging
import os
import sys
import threading
import time
import traceback
from pathlib import Path

from skibo.signals import Signal

logger = logging.getLogger(__name__)


def finish_egg_run(run, status, reason=''):
    """结果落盘故障不得遮蔽启动错误，或截断输入/截图资源的释放。"""
    try:
        run.finish(status, reason)
    except Exception:
        logger.exception('egg thief finalization failed: %s', getattr(run, 'run_id', None))


def _project_patrol(task, state, plan, *, stopping=False):
    """只读投影已冻结的执行计划，不读航线库或把实测/估计坐标当计划。"""
    if (not (state['running'] or state['paused']) or state['recording_active'] or stopping
            or getattr(task, '_patrol_interrupted', False)
            or not isinstance(plan, dict)):
        return None
    exit_event = getattr(task, 'exit_event', None)
    report = getattr(task, '_first_report', None)
    output = getattr(task, '_first_out', None)
    if (exit_event is not None and exit_event.is_set() or not isinstance(report, dict)
            or report.get('finalized') is True or output is None):
        return None
    run_id, map_id, route_id = (plan.get(key) for key in ('run_id', 'map_id', 'route_id'))
    # 自动短程规划仅有一条执行路径；保留原有空ID，不写入航线库或变更控制身份。
    route_source = report.get('route_source')
    bounded = isinstance(route_source, dict) and route_source.get('kind') == 'bounded_daily'
    if (not all(isinstance(item, str) and item for item in (run_id, map_id))
            or not isinstance(route_id, str) or (not route_id and not bounded)
            or run_id != Path(output).name or map_id != report.get('map_id')
            or map_id != getattr(task, '_patrol_map_id', None)
            or route_id != str(getattr(task, '_patrol_active_route_id', None))
            or route_id != state['info'].get('当前航线')):
        return None
    from skibo.live_trajectory import finite
    rows = plan.get('waypoints')
    if not isinstance(rows, (list, tuple)) or not rows:
        return None
    waypoints = []
    for row in rows:
        if not isinstance(row, dict) or not all(finite(row.get(key)) for key in ('x', 'y')):
            return None  # 不丢弃坏点后跨缺口连线。
        point = dict(x=row['x'], y=row['y'])
        for flag in ('ground_arrival', 'recording_gap_before'):
            if row.get(flag) is True:
                point[flag] = True
        waypoints.append(point)
    radius = plan.get('coverage_radius_units')
    if not finite(radius) or radius <= 0:
        radius = None
    name = plan.get('name')
    current_route = report.get('current_route')
    target = report.get('current_target') if isinstance(current_route, dict) and current_route.get('route_id') == route_id else None
    target = {key: target[key] for key in ('x', 'y')} if isinstance(target, dict) and all(
        finite(target.get(key)) for key in ('x', 'y')) else None
    if (getattr(task, '_patrol_live_plan', None) is not plan or getattr(task, '_first_report', None) is not report
            or getattr(task, '_first_out', None) != output or (exit_event is not None and exit_event.is_set())):
        return None
    raw_pulses = getattr(task, '_patrol_live_pulses', None)
    scan_pulses = []
    if isinstance(raw_pulses, list):
        for p in raw_pulses:
            if not isinstance(p, dict) or not all(finite(p.get(k)) for k in ('x', 'y', 'radius_units')):
                continue
            pulse_rid = p.get('route_id')
            if isinstance(pulse_rid, str) and pulse_rid and pulse_rid != route_id:
                continue
            scan_pulses.append(dict(x=p['x'], y=p['y'], radius_units=p['radius_units']))
    return {'active_plan': dict(run_id=run_id, map_id=map_id, route_id=route_id,
                                name=name if isinstance(name, str) and name else route_id or '自动短程规划',
                                waypoints=waypoints, coverage_radius_units=radius,
                                scan_pulses=scan_pulses), 'current_target': target}


def _project_paused_overview(task, state, plan, *, stopping=False):
    """暂停态投影本轮全量切人脉冲与全部计划航线；运行态返回 None 以保持零额外开销。"""
    if (not state.get('paused') or state.get('recording_active') or stopping
            or getattr(task, '_patrol_interrupted', False)):
        return None
    exit_event = getattr(task, 'exit_event', None)
    report = getattr(task, '_first_report', None)
    output = getattr(task, '_first_out', None)
    if (exit_event is not None and exit_event.is_set() or not isinstance(report, dict)
            or report.get('finalized') is True or output is None):
        return None
    run_id = Path(output).name
    map_id = report.get('map_id')
    if not isinstance(run_id, str) or not run_id or not isinstance(map_id, str) or not map_id:
        return None
    from skibo.live_trajectory import finite
    radius = plan.get('coverage_radius_units') if isinstance(plan, dict) else None
    if not finite(radius) or radius <= 0:
        radius = None
        try:
            units = getattr(task, '_patrol_units', None)
            eff_fn = getattr(task, '_effective_scan_radius_m', None)
            if finite(units) and units > 0 and callable(eff_fn):
                cand = float(eff_fn()) * float(units)
                if finite(cand) and cand > 0:
                    radius = cand
        except Exception:
            radius = None
    raw_pulses = getattr(task, '_patrol_live_pulses', None)
    scan_pulses = []
    if isinstance(raw_pulses, list):
        for p in raw_pulses:
            if not isinstance(p, dict) or not all(finite(p.get(k)) for k in ('x', 'y', 'radius_units')):
                continue
            scan_pulses.append(dict(x=p['x'], y=p['y'], radius_units=p['radius_units']))
    raw_routes = report.get('planned_routes')
    planned_routes = []
    if isinstance(raw_routes, list):
        for idx, r in enumerate(raw_routes):
            if not isinstance(r, dict):
                continue
            wps = []
            valid_route = True
            for row in (r.get('waypoints') or []):
                if not isinstance(row, dict) or not all(finite(row.get(k)) for k in ('x', 'y')):
                    valid_route = False
                    break
                pt = dict(x=row['x'], y=row['y'])
                for flag in ('ground_arrival', 'recording_gap_before'):
                    if row.get(flag) is True:
                        pt[flag] = True
                if isinstance(row.get('actions'), list) and row['actions']:
                    pt['actions'] = [dict(kind=a.get('kind')) for a in row['actions'] if isinstance(a, dict) and a.get('kind')]
                wps.append(pt)
            if not valid_route or not wps:
                continue
            rid = str(r.get('route_id') or r.get('id') or f'route_{idx + 1}')
            rname = r.get('name') if isinstance(r.get('name'), str) and r.get('name') else rid
            item = dict(route_id=rid, name=rname, waypoints=wps)
            if isinstance(r.get('follow_mode'), str) and r['follow_mode']:
                item['follow_mode'] = r['follow_mode']
            if r.get('farm_profile'):
                item['farm_profile'] = True
            planned_routes.append(item)
    if (getattr(task, '_first_report', None) is not report or getattr(task, '_first_out', None) != output
            or (exit_event is not None and exit_event.is_set())):
        return None
    return dict(run_id=run_id, map_id=map_id, coverage_radius_units=radius,
                scan_pulses=scan_pulses, planned_routes=planned_routes)


def _co_init_thread():
    """工作线程 COM 初始化（STA）。失败不致命——BitBlt/WGC 各有兜底。"""
    try:
        import ctypes
        ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    except Exception:
        pass



class EngineRuntime:
    """引擎生命周期 + 状态快照。

    后台初始化任务、配置与本地OCR，再创建任务运行器；界面明确开始前不执行任务。
    """

    def __init__(self, root: Path):
        self.bootStateChanged = Signal('bootStateChanged')
        self.stateChanged = Signal('stateChanged')
        self.root = Path(root).resolve()
        self.task = None              # SpecialKiboScanTask instance
        self.cloud_game = None
        self.runner = None            # TaskRunner instance
        self.simulate = False         # --simulate: 不加载引擎，UI 全部可看
        self._boot_thread: threading.Thread | None = None
        self._action_thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._actions = deque()
        self._start_generation = 0
        self._pending_starts = set()
        self._patrol_loop = None
        self._egg_thief_run = None
        self._recording_lease = None
        self._manual_lease = None
        self._observation_handoffs = 0
        self._shutting_down = False
        self._boot_error: str | None = None
        self._waiting_for_map: str | None = None
        self._boot_stage = '未启动'
        self._boot_started_at = None
        self._boot_timed_out = False
        # 便捷计时（暂停累积）
        self._running_since: float | None = None
        self._accumulated = 0.0
        self._panic = None            # PanicHotkey，用户在设置里绑键后才创建
        self._start_hotkey = None     # 全局启动任务热键（HOTKEY_ID = 2）
        self._start_hotkey_handler = None  # 可由 API 层注入统一启动回调
        self._extra_stop_handler = None    # 可由 API 层注入附属任务（如磨坊）统一停机回调
        self._extra_status_provider = None # 可由 API 层注入附属任务运行状态快照回调
        from skibo.live_trajectory import PatrolObservationStream
        self._observations = PatrolObservationStream()  # 仅REST低频pull；不进入WS/HUD快照。

    # ── boot ────────────────────────────────────────────────

    def boot_async(self):
        with self._lock:
            if self._boot_thread is not None or self._shutting_down:
                return
            self._boot_started_at = time.monotonic()
            self._set_boot_stage('正在启动初始化线程…')
            self._boot_thread = threading.Thread(target=self._boot, name='engine-boot', daemon=True)
            self._boot_thread.start()

    def _set_boot_stage(self, stage):
        self._boot_stage = stage
        logger.disabled = False
        logger.info('扫描初始化：%s', stage)
        self.bootStateChanged.emit(stage, '')

    def _boot(self):
        try:
            self._set_boot_stage('初始化COM线程…')
            _co_init_thread()
            os.chdir(self.root)
            saved_argv = list(sys.argv)
            sys.argv = [sys.argv[0]]
            try:
                self._boot_inner()
            finally:
                sys.argv = saved_argv
        except BaseException as exc:
            # 第三方模块的SystemExit也不能让工作线程悄悄退出，主界面永久停在“未就绪”。
            failed_stage = self._boot_stage
            self._boot_stage = '启动失败'
            self._boot_error = f'{failed_stage}：{type(exc).__name__}: {exc}'
            logger.disabled = False
            logger.error('engine boot failed: %s\n%s', self._boot_error, traceback.format_exc())
            self.bootStateChanged.emit(self._boot_stage, self._boot_error)
            self.stateChanged.emit(self.snapshot())

    def _boot_inner(self):
        from skibo.live_setup import MapDownloadRequired, navigation_map
        self._set_boot_stage('检查已安装地图底图…')
        try:
            world, _shape = navigation_map(self.root)
        except MapDownloadRequired as exc:
            # 正常的首次安装状态，不导入任务、不初始化OCR或游戏通道；下载后明确重启。
            self._waiting_for_map = str(exc)
            self._set_boot_stage('待下载地图：' + self._waiting_for_map)
            self.stateChanged.emit(self.snapshot())
            return
        self._set_boot_stage('导入扫描任务模块…')
        try:
            raw_threads = os.environ.get('OPENCV_FOR_THREADS_NUM', '').strip()
            if raw_threads.isdigit() and int(raw_threads) > 0:
                import cv2
                cv2.setNumThreads(int(raw_threads))
        except Exception:
            pass
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask
        from src.core.task_engine import TaskRunner

        self._set_boot_stage('构造扫描任务与配置…')
        # 把已解码通过的图传给任务；元数据的文件存在探测不能覆盖真实结果。
        task = SpecialKiboScanTask(data_root=self.root, ui_icons=False, navigation_map_name=world.name)
        task.after_init()
        self._set_boot_stage('加载本地OCR模型（尚未连接输入）…')
        ocr = task.ocr_engine
        if not ocr.initialize():
            raise RuntimeError('OCR初始化失败：' + str(ocr.status.get('initialization_error') or '本地模型不可用'))

        if self._boot_timed_out:
            raise TimeoutError('初始化超过预算，请保留日志后重启；不自动开始任务')
        with self._lock:
            task._cloud_game = self.cloud_game
            self.task = task
            self.runner = TaskRunner(task)
        self._boot_stage = '就绪'
        try:
            self.apply_panic_hotkey(task.config.get('急停热键', ''))
        except (ValueError, RuntimeError) as exc:
            logger.error('急停热键未启用：%s', exc)  # 不影响启动；界面改键时会再提示
        try:
            self.apply_start_hotkey(task.config.get('启动热键', ''))
        except (ValueError, RuntimeError) as exc:
            logger.error('启动热键未启用：%s', exc)
        self.bootStateChanged.emit('引擎就绪', '')
        self.stateChanged.emit(self.snapshot())

    # ── 控制操作 ─────────────────────────────────────────────

    def _run_action(self, name, fn):
        """One FIFO worker: validate state at execution, not at submission."""
        with self._lock:
            if self._shutting_down:
                return False
            self._actions.append((name, fn))
            if self._action_thread is not None:
                return True

            def worker():
                _co_init_thread()
                while True:
                    with self._lock:
                        if not self._actions:
                            self._action_thread = None
                            return
                        action_name, action = self._actions.popleft()
                    try:
                        action()
                        if not self._boot_error:
                            self.bootStateChanged.emit(self._boot_stage, '')
                    except Exception as exc:
                        logger.error('engine action %s failed: %s', action_name, traceback.format_exc())
                        self.bootStateChanged.emit(f'{action_name}失败: {exc}', str(exc))
                    finally:
                        self.stateChanged.emit(self.snapshot())

            self._action_thread = threading.Thread(target=worker, name='engine-actions', daemon=True)
            self._action_thread.start()
            return True

    @property
    def recording_active(self):
        with self._lock:
            return self._recording_lease is not None

    @property
    def manual_observation_active(self):
        with self._lock:
            return self._manual_lease is not None

    def acquire_manual_observation(self, cancel):
        """空闲时唯一的图像观察所有权；没有键鼠或任务执行权限。"""
        with self._lock:
            task, runner = self.task, self.runner
            worker = getattr(runner, 'thread', None)
            if (not callable(cancel) or self._shutting_down or self.simulate or task is None or runner is None
                    or getattr(task, 'metadata_only', False) or self._manual_lease is not None
                    or self._recording_lease is not None or self._observation_handoffs
                    or self._patrol_loop is not None or self._pending_starts or self._actions or self._action_thread is not None
                    or task.enabled or task.paused or getattr(task, '_perception_preparing', False)
                    or getattr(runner, 'stopping', False) or getattr(runner, 'cleanup_error', None)
                    or (worker is not None and worker.is_alive())):
                raise RuntimeError('引擎非空闲或上个观察源尚未完成清理')
            lease = object()
            self._manual_lease = lease, cancel
            return lease

    def release_manual_observation(self, lease):
        with self._lock:
            if self._manual_lease is None or self._manual_lease[0] is not lease:
                return False
            self._manual_lease = None
            return True

    def stop_manual_observation(self):
        with self._lock:
            current = self._manual_lease
        if current is not None:
            current[1]()  # 锁外等待 source.close；旧 worker 仍持租约时不能交接。
        with self._lock:
            return self._manual_lease is None

    @contextmanager
    def _observation_handoff(self):
        with self._lock:
            self._observation_handoffs += 1
        try:
            if not self.stop_manual_observation():
                raise RuntimeError('坐标观察正在清理，请稍后重试')
            yield
        finally:
            with self._lock:
                self._observation_handoffs -= 1

    def switch_cloud_game(self, parent):
        """Switch only between runs, after draining any idle scanner."""
        from skibo.cloud_game import CloudGame
        with self._observation_handoff(), self._lock:
            previous = self.cloud_game
            if bool(parent) == bool(previous):
                return
            task, runner = self.task, self.runner
            worker = getattr(runner, 'thread', None)
            if (self._shutting_down or self._recording_lease or self._pending_starts or self._actions
                    or self._action_thread or self._manual_lease or self._observation_handoffs != 1
                    or (task and (task.enabled or task.paused or getattr(task, '_background_interaction', None)))
                    or (runner and (runner.stopping or runner.cleanup_error))
                    or (worker and worker.is_alive())):
                raise RuntimeError('请先停止当前任务或录制，等待清理完成后再切换游戏')
            self._start_generation += 1
            current = CloudGame(parent, self._cloud_lost) if parent else None
            if current:
                current.start()
            self.cloud_game = current
            if task:
                task._cloud_game = current
        if previous:
            previous.close()

    def _cloud_lost(self, session):
        with self._lock:
            task = self.task
            if session is self.cloud_game and task and task.enabled and not task.paused:
                self.pause()

    def acquire_recording(self, cancel):
        with self._lock:
            if self.cloud_game:
                raise RuntimeError('手飞录制需要 Windows 游戏窗口')
            generation = self._start_generation
        with self._observation_handoff():
            with self._lock:
                if generation != self._start_generation or self._shutting_down:
                    raise RuntimeError('录制启动已取消')
                return self._acquire_recording(cancel)

    def _acquire_recording(self, cancel):
        """同一轮只有一个截图所有者；不占用任务线程，也不授权输入。"""
        with self._lock:
            task, runner = self.task, self.runner
            worker = getattr(runner, 'thread', None)
            if (not callable(cancel) or self._shutting_down or task is None or runner is None
                    or getattr(task, 'metadata_only', False) or self._recording_lease is not None
                    or self._manual_lease is not None
                    or self._patrol_loop is not None or self._pending_starts or self._actions or self._action_thread is not None
                    or task.enabled or task.paused or getattr(task, '_perception_preparing', False)
                    or getattr(runner, 'stopping', False) or getattr(runner, 'cleanup_error', None)
                    or (worker is not None and worker.is_alive())):
                raise RuntimeError('引擎未就绪或巡航、录制、清理正在进行')
            lease = object()
            self._recording_lease = lease, cancel
            self._start_generation += 1  # 不让已进入启动校验的旧请求越过录制会话。
            return lease

    def release_recording(self, lease):
        with self._lock:
            if self._recording_lease is None or self._recording_lease[0] is not lease:
                return False
            self._recording_lease = None
            return True

    def start_guard(self, allowed=None):
        """API 等锁/准备前记录取消代次，急停后旧请求不能被当成新启动。"""
        with self._lock:
            generation = self._start_generation

        def current():
            if allowed is not None and not allowed():
                return False
            with self._lock:
                return not self._shutting_down and generation == self._start_generation

        return current

    def _recovery_pending(self):
        task, runner = self.task, self.runner
        worker = getattr(runner, 'thread', None)
        if (self._recording_lease is not None or task is None or runner is None or task.enabled or getattr(task, 'paused', False)
                or getattr(runner, 'stopping', False) or (worker is not None and worker.is_alive())
                or getattr(runner, 'cleanup_error', None) or self._shutting_down
                or getattr(task, '_patrol_recovery_generation', None) != self._start_generation):
            return ()
        return getattr(task, '_patrol_recovery_candidates', ())

    def prepare_recovery(self, token, config=None):
        from src.map.patrol_recovery import RecoveryLaunch, policy_for
        with self._lock:
            pending = self._recovery_pending()
            task = self.task
            if not pending:
                raise ValueError('没有可用的失败航线，或该恢复机会已失效')
        current = task.config if config is None else config
        policy = policy_for(current)
        if pending[0].authorization(policy) != token:
            raise ValueError('失败航线或处理策略已变化，请刷新后重试')
        launch = RecoveryLaunch(pending[0], policy, pending[1:])
        task.validate_patrol_recovery(launch.candidate, current)
        return launch

    def _commit_patrol_shutdown(self, loop):
        from skibo.patrol_loop import request_shutdown

        # Stop, panic and application exit invalidate ownership under this same lock.
        with self._lock:
            if self._patrol_loop is loop and not self._shutting_down:
                request_shutdown()

    def release_patrol_loop(self, loop):
        with self._lock:
            if self._patrol_loop is loop:
                self._patrol_loop = None

    def start(self, *, patrol_loop=None, guard=None, perception_snapshot=None, recovery=None, recorded_follow=None,
              egg_thief=None, today_plan=None):
        if today_plan is not None:
            from src.map.patrol_today import retry_queue
            if (not callable(guard) or any(v is not None for v in (patrol_loop, recovery, recorded_follow, egg_thief))):
                raise ValueError('今日重试不能与其他启动方式混用')
            retry_queue(today_plan)
        if egg_thief is not None:
            from src.map.egg_thief_plan import SUPPORTED_MAPS
            if (recovery is not None or recorded_follow is not None or not callable(guard)
                    or not callable(getattr(egg_thief, 'snapshot', None))
                    or not isinstance(getattr(egg_thief, 'plan', None), dict)
                    or egg_thief.plan.get('map_id') not in SUPPORTED_MAPS):
                raise ValueError('偷蛋启动计划无效，不能与巡航恢复或录制跟飞混用')
        if recorded_follow is not None:
            fields = {'map_id', 'route_id', 'route_fingerprint', 'config_fingerprint'}
            if (recovery is not None or not callable(guard) or not isinstance(recorded_follow, dict)
                    or set(recorded_follow) != fields
                    or not all(isinstance(value, str) and value for value in recorded_follow.values())):
                raise ValueError('录制跟飞启动授权无效，不能与失败恢复混用')
            recorded_follow = dict(recorded_follow)
        current = self.start_guard(guard)
        with self._observation_handoff():
            if not current():
                return False
            return self._start_after_observation(patrol_loop=patrol_loop, guard=current, perception_snapshot=perception_snapshot,
                                                 recovery=recovery, recorded_follow=recorded_follow, egg_thief=egg_thief,
                                                 today_plan=today_plan)

    def _start_after_observation(self, *, patrol_loop=None, guard=None, perception_snapshot=None, recovery=None, recorded_follow=None,
                                 egg_thief=None, today_plan=None):
        """先登记准备状态，再锁外验证感知选择；模型初始化留给 task.run。"""
        with self._lock:
            if self._shutting_down:
                raise RuntimeError('引擎已关闭，不能启动任务')
            if self.cloud_game and (recorded_follow is not None or egg_thief is not None):
                raise RuntimeError('录制跟飞和偷蛋需要 Windows 游戏窗口')
            if self._recording_lease is not None:
                raise RuntimeError('手飞录制进行中，不能开始巡航')
            if self._manual_lease is not None:
                raise RuntimeError('坐标观察尚未完成清理，不能开始巡航')
            if self.runner is None or self.task is None or self.simulate or getattr(self.task, 'metadata_only', False):
                raise RuntimeError(self._boot_error or self._waiting_for_map or '真实任务尚未初始化完成，不能启动')
            if self._patrol_loop is not None and self._patrol_loop is not patrol_loop:
                raise RuntimeError('请先停止当前巡航或取消自动关机')
            if patrol_loop is not None and (self.task.enabled or self.task.paused or not patrol_loop.current()):
                raise RuntimeError('巡航已启动或已取消')
            if self._pending_starts or getattr(self.task, '_perception_preparing', False):
                raise RuntimeError('任务正在准备启动，请等待完成或先停止')
            if recovery is not None and self._recovery_pending()[:1] != (recovery.candidate,):
                raise ValueError('上次失败航线的恢复机会已失效')
            if today_plan is not None and (self.task.enabled or self.task.paused or getattr(self.runner, 'stopping', False)):
                raise ValueError('请先结束当前巡航')
            if recorded_follow is not None and (self.task.enabled or self.task.paused):
                raise ValueError('录制跟飞只能在任务停止后开始，不能继续已暂停的巡航')
            if egg_thief is not None and (self.task.enabled or self.task.paused or getattr(self.runner, 'stopping', False)):
                raise ValueError('请先停止当前任务，再启动偷蛋')
            active_egg_run = getattr(self, '_egg_thief_run', None)
            if active_egg_run is not None and active_egg_run.snapshot().get('status') in ('preparing', 'running', 'cancelling'):
                raise ValueError('偷蛋任务尚未结束，请等待清理完成')
            generation = self._start_generation
            token = object()
            self._pending_starts.add(token)
            self._patrol_loop = patrol_loop
            self._egg_thief_run = egg_thief
            task, runner = self.task, self.runner
            resuming = bool(task.enabled and task.paused)
            cfg = getattr(task, 'config', {})
            shutdown_enabled = (not resuming and today_plan is None and egg_thief is None and recorded_follow is None
                                and recovery is None and cfg.get('循环完成后自动关机') is True
                                and cfg.get('运行模式') == '全地图巡航'
                                and cfg.get('扫描方式') in ('航点位巡航', '航线巡航'))
            regular_total = cfg.get('巡航循环次数', 1)

        handed_off = False

        def allowed():
            if egg_thief is not None and egg_thief.cancel_event.is_set():
                return False
            if guard is not None and not guard():
                return False
            with self._lock:
                return (not self._shutting_down and generation == self._start_generation
                        and self.task is task and self.runner is runner)

        def finished():
            with self._lock:
                self._pending_starts.discard(token)
                if patrol_loop is not None:
                    patrol_loop.worker = runner.thread if handed_off else None
                    if handed_off and patrol_loop.number == 1 and shutdown_enabled and patrol_loop.total:
                        patrol_loop.shutdown = self._commit_patrol_shutdown
                    patrol_loop.ready.set()
                elif (handed_off and shutdown_enabled and type(regular_total) is int and regular_total > 0
                      and generation == self._start_generation and not self._shutting_down):
                    from skibo.patrol_loop import PatrolLoop

                    current = self.start_guard()
                    batch = PatrolLoop(1, lambda: current() and not getattr(task, '_shiny_stop_all', False),
                                       None, self.release_patrol_loop)
                    batch.shutdown = self._commit_patrol_shutdown
                    self._patrol_loop = batch
                    batch.watch_batch(runner.thread)
            if egg_thief is not None and not handed_off:
                finish_egg_run(egg_thief, 'cancelled' if egg_thief.cancel_event.is_set() else 'failed',
                               '启动已取消' if egg_thief.cancel_event.is_set() else '引擎未完成任务启动，请检查日志')

        def fingerprint(snapshot):
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get('fingerprint'), str) or not snapshot['fingerprint']:
                raise ValueError('发现识别启动快照无效，请重新检查后开始')
            return snapshot['fingerprint']

        validate_perception = getattr(task, 'validate_perception_selection', None)
        frozen = None

        def checked_perception(expected=None):
            # expected 只传指纹；清单/资源复验由 task 执行，不能在 runner 锁内读模型。
            snapshot = validate_perception(expected=expected)
            current = fingerprint(snapshot)
            if expected is not None and current != expected:
                raise ValueError('发现识别模型已变化，请重新检查后开始')
            return deepcopy(snapshot)

        def do_start():
            nonlocal handed_off
            try:
                if not allowed():
                    return
                # 排队期间可能改过游戏设置；耗时检查不占用急停所需的锁。
                validate_resolution = getattr(task, 'validate_patrol_resolution', None)
                if callable(validate_resolution):
                    validate_resolution()
                confirmed = None
                if frozen is not None and not (task.enabled and task.paused):
                    if not allowed():
                        return
                    confirmed = checked_perception(fingerprint(frozen))
                # 复用 TaskRunner 的生命周期锁，最终复核与 start/resume 不被 stop 穿过。
                with getattr(runner, '_lock', nullcontext()):
                    if not allowed():
                        return
                    if egg_thief is not None and (task.enabled or task.paused or getattr(runner, 'stopping', False)):
                        raise ValueError('请先停止当前任务，再启动偷蛋')
                    if task.enabled and task.paused:
                        if today_plan is None and recovery is None and recorded_follow is None and runner.resume():
                            self._running_since = time.monotonic()
                        return
                    if task.enabled or resuming:
                        return  # 恢复请求不能在原任务结束后变成一次新启动。
                    if recovery is not None:
                        if self.prepare_recovery(recovery.candidate.authorization(recovery.policy)) != recovery:
                            raise ValueError('恢复策略或失败航线已变化，请刷新后重试')
                        if not allowed():
                            return
                    if confirmed is not None:
                        task._perception_expected = deepcopy(confirmed)
                    # A token is consumed before exposing the worker. TaskRunner still owns cleanup.
                    with self._lock:
                        if self._shutting_down or generation != self._start_generation:
                            return
                        task._patrol_recovery_candidates = ()
                        task._patrol_recovery_generation = generation
                        task._patrol_recovery_launch = recovery
                        task._patrol_recovery_guard = self.start_guard()
                        # 只在任务接管前交付，排队/被取消的请求不能污染下一次普通巡航。
                        task._patrol_today_once = deepcopy(today_plan)
                        task._recorded_follow_once = recorded_follow
                        task._egg_thief_once = egg_thief
                        task._forced_patrol_round = patrol_loop is not None
                    started = False
                    try:
                        started = runner.start()
                        if not started:
                            raise RuntimeError('启动任务失败，详见日志')
                        handed_off = True
                    finally:
                        if not started:
                            task._patrol_today_once = None
                            task._recorded_follow_once = None
                            task._egg_thief_once = None
                            task._patrol_recovery_launch = None
                            task._patrol_recovery_guard = None
                    self._running_since = time.monotonic()
                    self._accumulated = 0.0
            finally:
                finished()

        queued = False
        try:
            if not allowed():
                return False
            if not resuming and not task.enabled and callable(validate_perception):
                expected = fingerprint(perception_snapshot) if perception_snapshot is not None else None
                frozen = checked_perception(expected)
                if not allowed():
                    return False
            validate = getattr(task, 'validate_detection_assets', None)
            if callable(validate):
                validate()  # 同步拒绝缺素材，不构造输入通道或聚焦游戏。
            validate_resolution = getattr(task, 'validate_patrol_resolution', None)
            if callable(validate_resolution):
                validate_resolution()
            if not allowed():
                return False
            queued = self._run_action('启动', do_start)
            return queued
        finally:
            if not queued:
                finished()

    def pause(self):
        if self.task is None:
            return

        def do_pause():
            if self.runner is None or not self.runner.pause():
                return
            if self._running_since is not None:
                self._accumulated += time.monotonic() - self._running_since
                self._running_since = None
        self._run_action('暂停', do_pause)

    def resume(self):
        with self._observation_handoff():
            return self._resume_after_observation()

    def _resume_after_observation(self):
        if self.task is None:
            return

        def do_resume():
            if self.cloud_game and not self.cloud_game.ready:
                raise RuntimeError(self.cloud_game.status()['message'])
            if self.runner and self.task.paused and self.runner.resume():
                self._running_since = time.monotonic()
        with self._lock:
            if self._recording_lease is not None:
                return False
            return self._run_action('继续', do_resume)

    def _stop_extra_tasks(self) -> bool:
        handler = getattr(self, '_extra_stop_handler', None)
        if not callable(handler):
            return False
        try:
            return bool(handler())
        except Exception:
            logger.exception('auxiliary task stop failed')
            return False

    def stop(self):
        with self._lock:
            egg_run = self._egg_thief_run
            if egg_run is not None:
                egg_run.cancel_event.set()
            self._start_generation += 1
            self._patrol_loop = None
            recording = self._recording_lease
            manual = self._manual_lease
        extra_stopped = self._stop_extra_tasks()
        try:
            if manual is not None:
                manual[1]()
        finally:
            if recording is not None:
                recording[1]()
        if recording is not None:
            return True
        if self.task is None:
            return extra_stopped

        def do_stop():
            # 键鼠会在 stop() 入口立刻释放，这里给后台巡航线程留足 6s 优雅收尾与落盘，避免 1s 误报“仍未停止”
            completed = self.runner.stop(timeout=6.0) if self.runner else True
            self._accumulated += max(0.0, (time.monotonic() - self._running_since)) if self._running_since is not None else 0.0
            self._running_since = None
            if not completed:
                raise RuntimeError('任务线程仍在运行或截图资源尚未关闭，请稍后重试')
            if egg_run is not None:
                if getattr(self.task, '_egg_thief_once', None) is egg_run:
                    self.task._egg_thief_once = None
                finish_egg_run(egg_run, 'cancelled', '用户停止任务')
        self._run_action('停止', do_stop)

    def apply_panic_hotkey(self, spec) -> str | None:
        """按设置换绑急停热键；空 = 关闭。非法写法抛 ValueError，注册失败抛 RuntimeError。"""
        from skibo.panic_hotkey import PanicHotkey, parse_hotkey
        parsed = parse_hotkey(spec)
        with self._lock:
            if parsed is not None and self._start_hotkey is not None and self._start_hotkey.active == parsed[0]:
                raise ValueError(f'停止任务快捷键 {parsed[0]} 与开始任务快捷键冲突，请换一个组合')
            if self._panic is None:
                if parsed is None:
                    return None
                self._panic = PanicHotkey(lambda name: self.panic_stop(f'急停热键 {name}'), label='停止任务快捷键', hotkey_id=1)
            return self._panic.bind(spec)

    def apply_start_hotkey(self, spec) -> str | None:
        """按设置换绑全局开始任务热键；空 = 关闭。非法写法抛 ValueError，注册失败抛 RuntimeError。"""
        from skibo.panic_hotkey import PanicHotkey, parse_hotkey
        parsed = parse_hotkey(spec)
        with self._lock:
            if parsed is not None and self._panic is not None and self._panic.active == parsed[0]:
                raise ValueError(f'开始任务快捷键 {parsed[0]} 与停止任务快捷键冲突，请换一个组合')
            if self._start_hotkey is None:
                if parsed is None:
                    return None
                self._start_hotkey = PanicHotkey(lambda name: self._on_start_hotkey(name), label='开始任务快捷键', hotkey_id=2)
            return self._start_hotkey.bind(spec)

    def _on_start_hotkey(self, name: str) -> None:
        """全局开始热键触发：仅在当前空闲且无录制/手动观测时启动任务，避免重复启动。"""
        with self._lock:
            task = self.task
            busy = bool(self._pending_starts or self._recording_lease is not None or self._manual_lease is not None)
            handler = self._start_hotkey_handler
        if task is None:
            logger.warning('开始任务快捷键 %s：引擎尚未就绪，忽略', name)
            return
        if busy or getattr(task, 'enabled', False):
            logger.info('开始任务快捷键 %s：任务已在运行或准备中，忽略', name)
            return
        logger.warning('开始任务快捷键 %s 已按下：启动当前已选任务', name)
        try:
            if callable(handler):
                res = handler()
                if isinstance(res, dict) and not res.get('ok'):
                    logger.warning('开始任务快捷键启动未通过：%s', res.get('error') or res)
            else:
                self.start()
        except Exception:
            logger.error('开始任务快捷键触发失败: %s', traceback.format_exc())

    def panic_stop(self, source: str = '急停热键'):
        """急停：不排队，在调用线程里立即置退出、松开全部按键；再排一个常规停止收尾计时。

        控制队列里可能正有耗时操作（启动/开图），常规 ``stop`` 要等它做完，急停不能等。
        """
        with self._lock:
            egg_run = self._egg_thief_run
            if egg_run is not None:
                egg_run.cancel_event.set()
            self._start_generation += 1
            pending = bool(self._pending_starts or self._patrol_loop)
            self._patrol_loop = None
            runner, task = self.runner, self.task
            recording = self._recording_lease
            manual = self._manual_lease
        extra_stopped = self._stop_extra_tasks()
        if extra_stopped:
            logger.warning('%s：已停止附属任务（磨坊）', source)
        if manual is not None:
            manual[1]()
        if recording is not None:
            recording[1]()
            return True
        if task is None or runner is None:
            return pending or manual is not None or extra_stopped
        worker = getattr(runner, 'thread', None)
        if (not getattr(task, 'enabled', False) and not pending and egg_run is None
                and not getattr(runner, 'cleanup_error', None)
                and not (worker is not None and worker.is_alive())):
            return manual is not None or extra_stopped
        logger.warning('%s：取消待启动请求，立即停止任务并释放输入', source)
        try:
            runner.stop()
        except Exception:
            logger.error('急停释放失败: %s', traceback.format_exc())
        self.stop()
        return True

    def shutdown(self):
        """先取消并请求释放，任何结果写盘或辅助资源故障均不得截断收尾。"""
        with self._lock:
            egg_run = self._egg_thief_run
            if egg_run is not None:
                egg_run.cancel_event.set()
            self._shutting_down = True
            self._start_generation += 1
            self._patrol_loop = None
            self._actions.clear()
            self._pending_starts.clear()
            worker = self._action_thread
            task, runner = self.task, self.runner
            panic, self._panic = self._panic, None
            start_hk, self._start_hotkey = self._start_hotkey, None
            recording = self._recording_lease
            manual = self._manual_lease
        self._stop_extra_tasks()
        for owner in (task, runner):
            event = getattr(owner, 'exit_event', None)
            if event is not None:
                event.set()
        completed = runner is None
        try:
            if runner is not None:
                completed = runner.stop()
                if not completed:
                    logger.error('engine shutdown: task or capture cleanup pending')
        except Exception:
            logger.exception('engine shutdown error')
        interaction = getattr(task, '_interaction', None)
        for close in (getattr(interaction, 'close', None), manual[1] if manual else None, recording[1] if recording else None,
                      panic.stop if panic else None, start_hk.stop if start_hk else None):
            if close is not None:
                try:
                    close()
                except Exception:
                    logger.exception('engine shutdown resource cleanup failed')
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=2.0)
            if worker.is_alive():
                logger.error('engine shutdown waiting for active command; task exit requested')
        if self.cloud_game:
            self.cloud_game.close()
        if completed and egg_run is not None:
            if getattr(task, '_egg_thief_once', None) is egg_run:
                task._egg_thief_once = None
            finish_egg_run(egg_run, 'cancelled', '应用关闭')

    # ── 状态快照 ─────────────────────────────────────────────

    def _is_busy(self) -> bool:
        t = self._action_thread
        return t is not None and t.is_alive()

    def elapsed(self) -> float:
        total = self._accumulated
        if self._running_since is not None:
            total += time.monotonic() - self._running_since
        return total

    def observation_delta(self, map_id, *, stream_id=None, after=0, limit=512):
        """读取已提交观察串；不调用定位/输入，不取生产者或报告写入锁。"""
        task = self.task
        current = getattr(self.runner, 'current_task', None)
        paused = bool(getattr(task, 'paused', False))
        running = bool(getattr(task, 'enabled', False) and not paused and current is task)
        result = self._observations.read(task, map_id=map_id, stream_id=stream_id, after=after,
            limit=limit, running=running, paused=paused, recording=self._recording_lease is not None)
        if self.task is not task:
            return self._observations.read(None, map_id=map_id)
        return result

    def snapshot(self) -> dict:
        """UI 轮询用的只读快照（深拷贝 info，避免跨线程改写）。"""
        task = self.task
        preparing = bool(self._pending_starts or getattr(task, '_perception_preparing', False))
        phase = self._boot_stage
        if self.simulate:
            return {'phase': '模拟模式', 'running': False, 'paused': False, 'info': {},
                    'enabled': False, 'preparing': preparing, 'elapsed': 0.0, 'boot_error': self._boot_error or ''}
        if task is None:
            elapsed = max(0.0, time.monotonic() - self._boot_started_at) if self._boot_started_at is not None else 0.0
            thread = self._boot_thread
            if thread is not None and not self._boot_error and not self._waiting_for_map:
                if not thread.is_alive():
                    self._boot_error = '初始化线程已退出但未提供任务，请保留会话日志'
                elif elapsed > 60:
                    self._boot_timed_out = True
                    self._boot_error = f'初始化超过60秒，停在：{self._boot_stage}；请保留日志后重启'
                    frame = sys._current_frames().get(thread.ident)
                    logger.error('%s\n%s', self._boot_error, ''.join(traceback.format_stack(frame)) if frame else '线程堆栈不可用')
                if self._boot_error:
                    self._boot_stage = phase = '启动失败'
            info = {'初始化阶段': self._boot_stage, '初始化耗时(秒)': round(elapsed, 1)} if thread is not None else {}
            return {'phase': phase, 'running': False, 'paused': False, 'info': info,
                    'enabled': False, 'preparing': preparing, 'elapsed': 0.0, 'boot_error': self._boot_error or ''}
        plan = getattr(task, '_patrol_live_plan', None)  # 在复制 info 前固定身份，跨航线切换时不配错箭头。
        info = {}
        try:
            info = dict(task.info)
        except Exception:
            pass
        enabled = bool(task.enabled)
        paused = bool(getattr(task, 'paused', False))
        current = getattr(self.runner, 'current_task', None) if hasattr(self, 'runner') else None
        running = enabled and not paused and current is task
        recording = self.recording_active
        if self._boot_error:
            phase = self._boot_stage
        elif recording:
            phase = '手飞录制'
        elif running:
            phase = '运行中'
        elif getattr(self.runner, 'stopping', False):
            phase = '正在停止…'
        elif paused:
            phase = '已暂停'
        elif enabled:
            phase = '已启用'
        elif self._action_thread is not None and self._action_thread.is_alive():
            phase = '正在执行操作…'
        else:
            phase = '待机'
        state = {'phase': phase, 'running': running, 'paused': paused, 'enabled': enabled,
                 'recording_active': recording, 'preparing': preparing, 'info': info, 'elapsed': self.elapsed(), 'boot_error': self._boot_error or ''}
        loop = getattr(self, '_patrol_loop', None)
        if loop is not None:
            if loop.launch is not None:
                state['patrol_loop'] = loop.snapshot()
            remaining = loop.shutdown_remaining
            if remaining is not None:
                state['shutdown_remaining'] = remaining
                state['phase'] = '自动关机倒计时'
                state['preparing'] = True
                info['自动关机'] = f'{remaining} 秒后请求关机（停止可取消）'
        egg_run = getattr(self, '_egg_thief_run', None)
        if egg_run is not None:
            state['egg_thief'] = egg_run.snapshot()
            if egg_run.cancel_event.is_set() and state['egg_thief'].get('status') in ('preparing', 'running'):
                state['egg_thief']['status'] = 'cancelling'
            state['task_kind'] = 'egg_thief' if state['egg_thief'].get('status') in ('preparing', 'running', 'cancelling') else None
        extra_provider = getattr(self, '_extra_status_provider', None)
        if callable(extra_provider):
            try:
                extra = extra_provider() or {}
            except Exception:
                extra = {}
            if extra.get('mill_running'):
                state['mill_running'] = True
                if not state.get('task_kind') and not (running or paused or enabled or preparing or recording):
                    state['task_kind'] = 'mill'
                    state['phase'] = '磨坊生产中'
        from src.tasks.input_track_display import project_input_track
        project_input_track(task, state)
        stopping = getattr(self.runner, 'stopping', False)
        state['patrol'] = _project_patrol(task, state, plan, stopping=stopping)
        state['paused_overview'] = _project_paused_overview(task, state, plan, stopping=stopping)
        if not (enabled or paused or preparing):
            from src.map.patrol_recovery import policy_for
            pending = self._recovery_pending()
            if pending:
                try:
                    candidate = pending[0]
                    self.task.validate_patrol_recovery(candidate)
                    state['recovery'] = candidate.view(policy_for(task.config), len(pending))
                except (OSError, TypeError, ValueError) as exc:
                    state['recovery_reason'] = str(exc)
            else:
                state['recovery_reason'] = '本次会话没有可安全重试的失败航线'
        return state
