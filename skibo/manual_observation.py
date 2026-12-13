"""常驻坐标的被动图像观察；不读取按键、不注册相对鼠标、不创建录制。"""
from __future__ import annotations

from copy import deepcopy
import math
import threading
import time
from uuid import uuid4

from skibo.recording_observer import POSITION_TTL

# 常驻坐标用于边跑图边切回软件编辑路线，保留最近一次已确认坐标，不因切后台或短时无新帧而撤点。
MANUAL_PERSIST_TTL = 3600.0


class _Cancelled(Exception):
    pass


class ManualObservationService:
    def __init__(self, runtime):
        self.runtime = runtime
        self.lock = threading.RLock()
        self.worker = None
        self.closed = False
        self.done = threading.Event()
        self.map_id = self.observation_id = None
        self.binding = self.current = self.key = None
        self.stage = '未观察'
        self.seq = 0
        self.generation = 0
        self.suspended = False
        self._scan_enabled = False
        self._buoy_enabled = False       # 兼容旧偏好，不再创建浮标识别线程
        self._buoy_interval = 1.0
        self._buoy_max_lines = 2
        self._yolo_enabled = False
        self._yolo_interval = 0.5
        self._yolo_display = None
        self._auto_refresh = False
        self._coverage_mode = '60m'
        self._refresh_interval_s = 4.5
        self._party_keys = ('1', '2', '3')
        self._refresh_idx = 0
        self._last_refresh_at = 0.0
        self._scan_snapshot = None
        self._scan_stats = {'visited': 0, 'sightings': 0, 'eggs': 0, 'vanished_eggs': 0}
        self._scan_trail: list[list[float]] = []

    def set_scan_enabled(self, enabled: bool):
        with self.lock:
            self._scan_enabled = bool(enabled)
            if not self._scan_enabled:
                self._scan_snapshot = None
                self._scan_trail = []

    def set_buoy_enabled(self, enabled: bool):
        """DEPRECATED：旧锚点法已退役；仅保留偏好状态兼容，不再创建 BuoyDisplayWorker。"""
        with self.lock:
            self._buoy_enabled = bool(enabled)
        if not enabled:
            self._clear_buoy_layer()

    def set_buoy_interval(self, interval_s: float):
        """DEPRECATED：旧锚点法已退役；仅保留配置兼容。"""
        with self.lock:
            self._buoy_interval = float(interval_s) if interval_s in (0.5, 1.0, 2.0) else 1.0

    def set_buoy_max_lines(self, max_lines: int):
        """DEPRECATED：旧锚点法已退役；仅保留配置兼容。"""
        with self.lock:
            self._buoy_max_lines = int(max_lines) if max_lines in (1, 2, 3) else 2

    def set_yolo_enabled(self, enabled: bool):
        """常驻YOLO识别：开启时建独立推理显示线程；关闭时只停自己的线程和框。"""
        with self.lock:
            enabled = bool(enabled)
            previous = self._yolo_display
            self._yolo_enabled = enabled
            if not enabled:
                self._yolo_display = None
            elif previous is None:
                self._yolo_display = self._new_yolo_worker()
        if not enabled and previous is not None:
            previous.close(timeout=.75)
            self._clear_yolo_layer()

    def set_yolo_interval(self, interval_s: float):
        """常驻YOLO识别间隔：0.2/0.3/0.5/1 秒；运行中的显示线程立即生效。"""
        value = (float(interval_s)
                 if type(interval_s) in (int, float) and interval_s in (0.2, 0.3, 0.5, 1.0)
                 else 0.5)
        with self.lock:
            self._yolo_interval = value
            worker = self._yolo_display
        if worker is not None:
            worker.set_interval(value)

    def _new_yolo_worker(self):
        from src.perception.yolo_buoy import YoloDisplayWorker
        return YoloDisplayWorker(True, interval_s=self._yolo_interval)

    @staticmethod
    def _clear_yolo_layer():
        """只清 yolo_boxes/yolo_status 层；其他功能的图层保持不动。"""
        try:
            from src.perception.debug_overlay import get_debug_overlay
            overlay = get_debug_overlay()
            overlay.update_layer('yolo_boxes', ())
            overlay.update_layer('yolo_status', ())
        except Exception:
            pass

    @staticmethod
    def _clear_buoy_layer():
        """DEPRECATED：只清旧锚点法的 buoy_status 层；不 clear() 整个叠加层。"""
        try:
            from src.perception.debug_overlay import get_debug_overlay
            get_debug_overlay().update_layer('buoy_status', ())
        except Exception:
            pass

    def _publish_observation_overlay(self, binding, frame):
        """同步叠加层窗口到游戏客户区，并发布常驻战斗叠加（与浮标线程无关）。"""
        try:
            from src.perception.debug_overlay import get_debug_overlay
            overlay = get_debug_overlay()
            overlay.set_enabled(True)
            hwnd = binding[0] if isinstance(binding, (tuple, list)) and binding else binding
            if not (isinstance(hwnd, int) and hwnd > 0):
                hwnd = None
            height, width = frame.shape[:2]
            overlay.update_layer('hwnd_sync', (), hwnd=hwnd, frame_size=(int(width), int(height)))
            # 常驻期间同时发布战斗叠加：队伍血条/技能、锁定米字星、敌方血条、奇波环
            try:
                from src.perception.combat_target import detect_kibo_nameplates, publish_combat_ui_overlay
                from src.perception.debug_overlay import COLOR_CYAN, OverlayBox
                publish_combat_ui_overlay(frame, include_targets=True)
                overlay.update_layer(
                    'idle_kibo_ring',
                    [OverlayBox(float(x), float(y), float(w), float(h), '奇波环', COLOR_CYAN)
                     for x, y, w, h in (hit.bbox for hit in detect_kibo_nameplates(frame)[:3])],
                    frame_size=(int(width), int(height)),
                )
            except Exception:
                pass
        except Exception:
            pass

    def _submit_yolo_frame(self, binding, frame):
        """把最新整帧交给 YOLO 显示线程，并同步叠加层目标窗口。"""
        worker = self._yolo_display
        if worker is None or not worker.enabled:
            return
        try:
            hwnd = binding[0] if isinstance(binding, (tuple, list)) and binding else binding
            worker.set_hwnd(hwnd)
        except Exception:
            pass
        worker.submit(frame)

    def set_auto_refresh(self, enabled: bool, *, interval_s: float | None = None,
                         party_keys: tuple[str, ...] | str | None = None):
        with self.lock:
            self._auto_refresh = bool(enabled)
            if interval_s is not None and math.isfinite(float(interval_s)):
                self._refresh_interval_s = max(1.8, float(interval_s))
            if party_keys is not None:
                self._party_keys = party_keys

    def set_coverage_mode(self, mode: str):
        with self.lock:
            self._coverage_mode = mode if mode in ('off', '60m', '90m') else '60m'

    def scan_discovery_snapshot(self):
        with self.lock:
            if self._scan_enabled and self.worker is not None and not self.done.is_set():
                return self._scan_snapshot
        return None

    def status(self):
        with self.lock:
            active = self.worker is not None and not self.done.is_set()
            current = self.current
            now = time.perf_counter()
            if (not active or current is None
                    or not current['captured_at'] <= now < current['expires']):
                current = None
            return dict(status='observing' if active else 'idle', map_id=self.map_id if active else None,
                        observation_id=self.observation_id if active else None,
                        stage=self.stage, current=deepcopy(current),
                        scan_enabled=self._scan_enabled,
                        buoy_enabled=self._buoy_enabled,
                        yolo_enabled=self._yolo_enabled,
                        buoy_interval=self._buoy_interval,
                        buoy_max_lines=self._buoy_max_lines,
                        yolo_interval=self._yolo_interval,
                        auto_refresh=self._auto_refresh,
                        scan_stats=dict(self._scan_stats),
                        scan_trail=list(self._scan_trail) if (active and self._scan_enabled) else [])

    def window(self):
        with self.lock:
            return self.binding if self.worker is not None and not self.done.is_set() else None

    def start(self, map_id, source_factory, observer_factory, *, key=None,
              scanner_factory=None, scan_enabled=False, buoy_enabled=False,
              buoy_interval=1.0, buoy_max_lines=2, yolo_enabled=False,
              yolo_interval=0.5):
        with self.lock:
            if self.closed or self.suspended or self.worker is not None:
                return False
            self.done = threading.Event()
            self.generation += 1
            generation = self.generation
            lease = self.runtime.acquire_manual_observation(self._owner_stop)
            self.map_id, self.observation_id = map_id, uuid4().hex
            self.key, self.current, self.binding, self.seq = key, None, None, 0
            self._scan_enabled = bool(scan_enabled)
            self._buoy_enabled = bool(buoy_enabled)   # 兼容旧偏好，不创建浮标线程
            self._buoy_interval = float(buoy_interval) if buoy_interval in (0.5, 1.0, 2.0) else 1.0
            self._buoy_max_lines = int(buoy_max_lines) if buoy_max_lines in (1, 2, 3) else 2
            self._yolo_enabled = bool(yolo_enabled)
            self._yolo_interval = (float(yolo_interval)
                                   if type(yolo_interval) in (int, float)
                                   and yolo_interval in (0.2, 0.3, 0.5, 1.0) else 0.5)
            if self._yolo_enabled and self._yolo_display is None:
                self._yolo_display = self._new_yolo_worker()
            self._scan_snapshot = None
            self._scan_stats = {'visited': 0, 'sightings': 0, 'eggs': 0, 'vanished_eggs': 0}
            self.stage = '正在准备小地图坐标观察'
            self._last_stamp = -math.inf
            self._last_fix_wall = -math.inf
            self._wall_offset = time.time() - time.perf_counter()
            self.worker = threading.Thread(
                target=self._run,
                args=(lease, source_factory, observer_factory, scanner_factory, generation),
                name='manual-observation', daemon=True)
            try:
                self.worker.start()
            except BaseException:
                self.worker = None
                self.done.set()
                self.runtime.release_manual_observation(lease)
                raise
            return True

    def rearm(self):
        with self.lock:
            self.suspended = False

    def _owner_stop(self):
        with self.lock:
            self.suspended = True
            if self.worker is not None:
                self.stage = '坐标观察已停止，重新开启常驻坐标可恢复'
        return self.stop()

    def stop(self, timeout=.75):
        with self.lock:
            self.done.set()
            self.current = self.binding = self._scan_snapshot = None
            worker = self.worker
            yolo = self._yolo_display
            self._yolo_display = None
        if worker is not None and worker is not threading.current_thread():
            worker.join(max(0., min(float(timeout), 1.)))
        if yolo is not None:
            yolo.close(timeout=.75)
            self._clear_yolo_layer()
        return worker is None or not worker.is_alive()

    def close(self, timeout=1.):
        with self.lock:
            self.closed = True
        return self.stop(timeout)

    def _checkpoint(self):
        if self.done.is_set():
            raise _Cancelled

    def _withdraw(self, stage):
        with self.lock:
            self.current = None
            self.stage = stage

    def _publish(self, stamp, result):
        """发布已确认坐标并保留最近有效位置，切后台编辑路线时不撤点。"""
        with self.lock:
            self._checkpoint()
            now = time.perf_counter()
            valid_stamp = (stamp is not None and type(stamp) in (int, float) and math.isfinite(stamp)
                           and stamp <= now)
            if not valid_stamp or result is None:
                if self.current is not None:
                    self.stage = '已保留上次坐标，切回游戏继续更新'
                    return
                self.stage = '等待新的游戏画面'
                return
            if now >= stamp + 2.0:
                if self.current is not None:
                    return
                self.stage = '等待新的游戏画面'
                return
            if result.position is None:
                # 短时单帧/几秒内未匹配保持稳定提示，避免 HUD 底部文字每秒闪烁；超过 4 秒才显示新提示。
                if self.current is not None and (now - getattr(self, '_last_fix_wall', -math.inf)) < 4.0:
                    self.stage = '常驻扫描中' if self._scan_enabled else '常驻坐标已同步'
                    return
                self.stage = result.stage or '正在用新画面复核小地图位置'
                return
            xy = result.position
            if (not isinstance(xy, (tuple, list)) or len(xy) != 2
                    or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e5 for v in xy)):
                return
            if stamp <= getattr(self, '_last_stamp', -math.inf):
                return
            self._last_stamp = stamp
            self._last_fix_wall = now
            self.stage = ('已确认地图位置，请按 Esc 返回' if result.anchor
                          else ('常驻扫描中' if self._scan_enabled else '常驻坐标已同步'))
            self.seq += 1
            heading = result.heading
            expires = now + MANUAL_PERSIST_TTL
            self.current = dict(source='manual_bigmap' if result.anchor else 'manual_sift',
                map_id=self.map_id, observation_id=self.observation_id, frame_seq=self.seq,
                captured_at=stamp, expires=expires,
                expires_at_ms=int((self._wall_offset + expires) * 1000),
                x=float(xy[0]), y=float(xy[1]),
                heading=heading if type(heading) in (float, int) and math.isfinite(heading) else None)

    def _run(self, lease, source_factory, observer_factory, scanner_factory, generation):
        source = observer = scanner = None
        def checkpoint():
            if generation != self.generation:
                raise _Cancelled
            self._checkpoint()
        try:
            checkpoint()
            source = source_factory()
            observer = observer_factory(checkpoint)
            previous = None
            while not self.done.is_set():
                binding = source.foreground()
                context = (binding, getattr(source, 'context', None))
                with self.lock:
                    checkpoint()
                    self.binding = binding
                if context != previous:
                    if getattr(source, 'invalid', False) or (previous is not None and binding is not None and previous[0] != binding):
                        observer.reset()
                        with self.lock:
                            self.observation_id, self.seq = uuid4().hex, 0
                        self._withdraw(getattr(source, 'stage', '请切换到游戏一次以绑定窗口'))
                    else:
                        with self.lock:
                            self.stage = ('正在从小地图寻找当前位置' if binding else
                                          '已保留上次坐标，切回游戏继续更新' if self.current is not None else
                                          getattr(source, 'stage', '请切换到游戏一次以绑定窗口'))
                    previous = context
                if binding:
                    with self.lock:
                        _ar_on = self._auto_refresh
                        _ar_iv = self._refresh_interval_s
                        _ar_keys = self._party_keys
                    if _ar_on:
                        from skibo.persistent_scanner import _tap_digit_key_win32
                        from src.autopilot.scan_pulse import parse_party_keys
                        _keys = parse_party_keys(_ar_keys)
                        _now_mono = time.monotonic()
                        if _keys and (_now_mono - self._last_refresh_at) >= _ar_iv:
                            _k = _keys[self._refresh_idx % len(_keys)]
                            self._refresh_idx = (self._refresh_idx + 1) % len(_keys)
                            if _tap_digit_key_win32(_k):
                                self._last_refresh_at = _now_mono
                    frame, stamp = source.frame(binding)
                    if frame is not None:
                        self._publish_observation_overlay(binding, frame)
                        self._submit_yolo_frame(binding, frame)
                    checkpoint()
                    result = None
                    if (frame is not None and type(stamp) in (float, int) and math.isfinite(stamp)
                            and 0 <= time.perf_counter() - stamp < 2.0):
                        result = observer.observe(frame, stamp)
                        if (self._scan_enabled and callable(scanner_factory)
                                and result is not None and not result.anchor
                                and result.position is not None):
                            if scanner is None:
                                scanner = scanner_factory()
                            if scanner is not None:
                                with self.lock:
                                    ar_on = self._auto_refresh
                                    ar_iv = self._refresh_interval_s
                                    ar_keys = self._party_keys
                                    cov_mode = self._coverage_mode
                                if callable(getattr(scanner, 'set_auto_refresh', None)):
                                    # 前台自动刷新已由 ManualObservationService 主循环统一调度，避免重复按键
                                    scanner.set_auto_refresh(False, interval_s=ar_iv, party_keys=ar_keys)
                                if callable(getattr(scanner, 'set_coverage_mode', None)):
                                    scanner.set_coverage_mode(cov_mode)
                                scanner.observe(frame, stamp, result.position)
                                with self.lock:
                                    self._scan_stats = scanner.stats()
                                    if callable(getattr(scanner, 'trail', None)):
                                        self._scan_trail = scanner.trail()
                                    if self._scan_enabled and not self.done.is_set():
                                        self._scan_snapshot = getattr(scanner, 'discovery_snapshot', None)
                    del frame
                    checkpoint()
                    after = source.foreground(), getattr(source, 'context', None)
                    if after != context:
                        previous = None
                        with self.lock:
                            self.binding = None
                            if getattr(source, 'invalid', False):
                                self.current = None
                            self.stage = ('已保留上次坐标，切回游戏继续更新' if self.current is not None else
                                          getattr(source, 'stage', '游戏已切后台，坐标观察暂停'))
                    else:
                        self._publish(stamp, result)
                self.done.wait(.10)
        except _Cancelled:
            pass
        except Exception as exc:
            from skibo.recording_observer import RecordingError
            with self.lock:
                self.suspended = True
            self._withdraw(str(exc) if isinstance(exc, RecordingError) else
                           '只读坐标观察暂不可用，请检查地图和识别资源')
        finally:
            self.done.set()
            self._withdraw(self.stage)
            cleaned = True
            try:
                if scanner is not None:
                    scanner.close()
            except Exception:
                pass
            try:
                if source is not None:
                    source.close()
            except Exception:
                cleaned = False
            try:
                close = getattr(observer, 'close', None)
                if callable(close):
                    # 取消全图工作后等待它确实退出；不释放租约给下一个真实所有者。
                    while close() is False:
                        time.sleep(.05)
            except Exception:
                cleaned = False
            if not cleaned:
                self._withdraw('坐标观察未完成清理，请重启软件')
            with self.lock:
                if generation == self.generation:
                    self.binding = None
                    if cleaned:
                        self.runtime.release_manual_observation(lease)
                    self.worker = None
