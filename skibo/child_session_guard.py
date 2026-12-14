"""User-mode gamepad penetration fuse and hidden-mode abnormal-stop guard for child sessions."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from datetime import datetime

logger = logging.getLogger(__name__)

_XINPUT_DLL_NAMES = ('xinput1_4.dll', 'xinput1_3.dll', 'xinput9_1_0.dll')
_XINPUT_TRIGGER_THRESHOLD = 40
_XINPUT_THUMB_DEADZONE = 10000
_JOY_AXIS_DELTA_THRESHOLD = 6000
_JOY_RETURNALL = 0x000000FF
_JOY_POVCENTERED = 0xFFFF
_ALERT_COOLDOWN_S = 20.0
_ABNORMAL_STOP_KEYWORDS = ('失败', '异常', '错误', '被拒绝', '超时', 'NavigationError', '中止')


class _XInputGamepad(ctypes.Structure):
    _fields_ = [
        ('wButtons', ctypes.c_ushort),
        ('bLeftTrigger', ctypes.c_ubyte),
        ('bRightTrigger', ctypes.c_ubyte),
        ('sThumbLX', ctypes.c_short),
        ('sThumbLY', ctypes.c_short),
        ('sThumbRX', ctypes.c_short),
        ('sThumbRY', ctypes.c_short),
    ]


class _XInputState(ctypes.Structure):
    _fields_ = [
        ('dwPacketNumber', ctypes.c_uint32),
        ('Gamepad', _XInputGamepad),
    ]


class _JoyInfoEx(ctypes.Structure):
    _fields_ = [
        ('dwSize', ctypes.c_uint32),
        ('dwFlags', ctypes.c_uint32),
        ('dwXpos', ctypes.c_uint32),
        ('dwYpos', ctypes.c_uint32),
        ('dwZpos', ctypes.c_uint32),
        ('dwRpos', ctypes.c_uint32),
        ('dwUpos', ctypes.c_uint32),
        ('dwVpos', ctypes.c_uint32),
        ('dwButtons', ctypes.c_uint32),
        ('dwButtonNumber', ctypes.c_uint32),
        ('dwPOV', ctypes.c_uint32),
        ('dwReserved1', ctypes.c_uint32),
        ('dwReserved2', ctypes.c_uint32),
    ]


_xinput_fn = None
_xinput_loaded = False
_winmm_lib = None
_winmm_loaded = False


def _get_xinput_fn():
    global _xinput_fn, _xinput_loaded
    if _xinput_loaded:
        return _xinput_fn
    _xinput_loaded = True
    if sys.platform != 'win32':
        return None
    for name in _XINPUT_DLL_NAMES:
        try:
            lib = ctypes.WinDLL(name)
            fn = lib.XInputGetState
            fn.argtypes = [ctypes.c_uint32, ctypes.POINTER(_XInputState)]
            fn.restype = ctypes.c_uint32
            _xinput_fn = fn
            return fn
        except OSError:
            continue
    return None


def _get_winmm():
    global _winmm_lib, _winmm_loaded
    if _winmm_loaded:
        return _winmm_lib
    _winmm_loaded = True
    if sys.platform != 'win32':
        return None
    try:
        lib = ctypes.WinDLL('winmm.dll')
        lib.joyGetNumDevs.argtypes = []
        lib.joyGetNumDevs.restype = ctypes.c_uint32
        lib.joyGetPosEx.argtypes = [ctypes.c_uint32, ctypes.POINTER(_JoyInfoEx)]
        lib.joyGetPosEx.restype = ctypes.c_uint32
        _winmm_lib = lib
    except (OSError, AttributeError):
        _winmm_lib = None
    return _winmm_lib


def detect_gamepads():
    """Read-only user-mode poll of connected XInput and HID/DirectInput gamepads."""
    snapshot = {}
    xinput_count = 0
    xinput_fn = _get_xinput_fn()
    if xinput_fn is not None:
        state = _XInputState()
        for idx in range(4):
            try:
                if xinput_fn(idx, ctypes.byref(state)) == 0:
                    xinput_count += 1
                    gp = state.Gamepad
                    snapshot[f'xinput:{idx}'] = {
                        'kind': 'xinput',
                        'buttons': int(gp.wButtons),
                        'triggers': (int(gp.bLeftTrigger), int(gp.bRightTrigger)),
                        'axes': (int(gp.sThumbLX), int(gp.sThumbLY), int(gp.sThumbRX), int(gp.sThumbRY)),
                    }
            except Exception:
                continue

    joy_count = 0
    winmm = _get_winmm()
    if winmm is not None:
        try:
            max_devs = min(int(winmm.joyGetNumDevs()), 16)
        except Exception:
            max_devs = 0
        info = _JoyInfoEx()
        info.dwSize = ctypes.sizeof(_JoyInfoEx)
        info.dwFlags = _JOY_RETURNALL
        for idx in range(max_devs):
            try:
                if winmm.joyGetPosEx(idx, ctypes.byref(info)) == 0:
                    joy_count += 1
                    snapshot[f'joy:{idx}'] = {
                        'kind': 'joy',
                        'buttons': int(info.dwButtons),
                        'pov': int(info.dwPOV),
                        'axes': (
                            int(info.dwXpos), int(info.dwYpos), int(info.dwZpos),
                            int(info.dwRpos), int(info.dwUpos), int(info.dwVpos),
                        ),
                    }
            except Exception:
                continue

    # XInput controllers often also appear in winmm; avoid double-counting.
    connected_count = max(xinput_count, joy_count)
    return connected_count, snapshot


def detect_gamepad_activity(baselines, current):
    """Return a short reason string if any connected gamepad shows real user input."""
    for dev_id, reading in current.items():
        if reading['kind'] == 'xinput':
            if reading['buttons'] != 0:
                return '检测到 XInput 手柄按键输入'
            if any(t > _XINPUT_TRIGGER_THRESHOLD for t in reading['triggers']):
                return '检测到 XInput 手柄扳机输入'
            if any(abs(a) > _XINPUT_THUMB_DEADZONE for a in reading['axes']):
                return '检测到 XInput 手柄摇杆移动'
        else:
            if reading['buttons'] != 0:
                return '检测到手柄按键输入'
            pov = reading['pov']
            if pov != _JOY_POVCENTERED and pov < 36000:
                return '检测到手柄方向键输入'
            base = baselines.get(dev_id)
            if base is not None:
                if any(abs(a - b) > _JOY_AXIS_DELTA_THRESHOLD for a, b in zip(reading['axes'], base['axes'])):
                    return '检测到手柄摇杆或扳机移动'
    return None


def notify_desktop_alert(title, message):
    """Fire a non-blocking Windows warning sound and topmost desktop dialog."""
    if sys.platform != 'win32':
        return

    def _show():
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            pass
        try:
            # MB_OK | MB_ICONWARNING | MB_TOPMOST | MB_SETFOREGROUND
            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x00000030 | 0x00040000 | 0x00010000)
        except Exception:
            pass

    threading.Thread(target=_show, daemon=True, name='child-session-alert').start()


def _is_abnormal_stop(snapshot):
    if not isinstance(snapshot, dict):
        return ''
    if snapshot.get('boot_error'):
        return str(snapshot['boot_error'])
    if snapshot.get('recovery'):
        return '任务中断且存在待恢复航线'
    info = snapshot.get('info')
    if isinstance(info, dict):
        for key in ('任务状态', '异常', '错误', 'WASD', '状态'):
            val = info.get(key)
            if isinstance(val, str) and any(kw in val for kw in _ABNORMAL_STOP_KEYWORDS):
                return val
    phase = str(snapshot.get('phase') or '')
    if any(kw in phase for kw in _ABNORMAL_STOP_KEYWORDS):
        return phase
    return ''


class ChildSessionSafetyMonitor:
    """Background monitor for gamepad penetration and hidden-mode abnormal stops."""

    def __init__(self, manager):
        self.manager = manager
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._gamepad_count = 0
        self._safety_alert: dict | None = None
        self._last_gamepad_alert_at = 0.0
        self._last_error_alert_at = 0.0
        self._was_task_running = False
        self._snapshot_path: str | None = None
        self._panic_hotkey = None
        self._panic_hotkey_spec: str | None = None

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._was_task_running = False
            self._thread = threading.Thread(target=self._run, daemon=True, name='child-session-safety')
            self._thread.start()

    def stop(self):
        self._stop_event.set()
        self._release_panic_hotkey()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        with self._lock:
            self._thread = None
            self._was_task_running = False

    def clear_alert(self):
        with self._lock:
            self._safety_alert = None

    def status_fields(self, *, probe_when_idle: bool = False):
        if probe_when_idle and (self._thread is None or not self._thread.is_alive()):
            try:
                count, _ = detect_gamepads()
                with self._lock:
                    self._gamepad_count = count
            except Exception:
                pass
        with self._lock:
            return {
                'gamepad_connected': self._gamepad_count > 0,
                'gamepad_count': self._gamepad_count,
                'safety_alert': dict(self._safety_alert) if self._safety_alert is not None else None,
            }

    def _set_alert(self, kind, title, message, actions):
        alert = {
            'kind': kind,
            'title': title,
            'message': message,
            'ts': datetime.now().strftime('%H:%M:%S'),
            'actions': list(actions),
        }
        with self._lock:
            self._safety_alert = alert
        return alert

    def _fetch_worker_snapshot(self):
        paths = [self._snapshot_path] if self._snapshot_path else ['/api/engine/snapshot', '/api/snapshot']
        for path in paths:
            try:
                status, data = self.manager.worker_request(path, method='GET', timeout=1.5)
                if status == 200 and isinstance(data, dict):
                    self._snapshot_path = path
                    return data.get('snapshot') if isinstance(data.get('snapshot'), dict) else data
            except Exception:
                continue
        return None

    def _stop_all_worker_tasks(self, source: str) -> bool:
        stopped = False
        for path, timeout in (('/api/engine/stop', 3.0), ('/api/mill/stop', 1.5)):
            try:
                status, _ = self.manager.worker_request(path, method='POST', timeout=timeout)
                if status == 200:
                    stopped = True
            except Exception as exc:
                logger.debug('%s -> %s failed: %s', source, path, exc)
        return stopped

    def _release_panic_hotkey(self):
        with self._lock:
            hk = self._panic_hotkey
            self._panic_hotkey = None
            self._panic_hotkey_spec = None
        if hk is not None:
            try:
                hk.stop()
            except Exception:
                pass

    def _on_main_desktop_panic(self, name: str):
        self.manager._log('warning', f'[子会话热键穿透] 停止任务快捷键 {name} 已按下，立即停止子会话内全部任务')
        self._stop_all_worker_tasks(f'子会话热键穿透 {name}')

    def _sync_panic_hotkey(self):
        spec = None
        try:
            status, data = self.manager.worker_request('/api/config/schema', method='GET', timeout=1.5)
            if status == 200 and isinstance(data, dict):
                items = data.get('items') if isinstance(data.get('items'), list) else []
                for item in items:
                    if isinstance(item, dict) and item.get('key') == '急停热键':
                        spec = str(item.get('value') or '').strip()
                        break
        except Exception:
            return
        if spec is None:
            return
        with self._lock:
            if spec == self._panic_hotkey_spec:
                return
            hk = self._panic_hotkey
        if not spec:
            self._release_panic_hotkey()
            with self._lock:
                self._panic_hotkey_spec = ''
            return
        try:
            from skibo.panic_hotkey import PanicHotkey
            if hk is None:
                hk = PanicHotkey(self._on_main_desktop_panic, label='子会话穿透停止快捷键', hotkey_id=11)
            hk.bind(spec)
            with self._lock:
                self._panic_hotkey = hk
                self._panic_hotkey_spec = spec
        except Exception as exc:
            logger.debug('child session panic hotkey sync failed (%s): %s', spec, exc)

    def _trigger_gamepad_fuse(self, reason):
        actions = []
        if self._stop_all_worker_tasks('手柄穿透熔断'):
            actions.append('已触发全局停机（巡航/刷闪/偷蛋/磨坊）并释放按键')
        if not self.manager.preview_visible:
            try:
                self.manager.preview(True, read_only=True)
                actions.append('已自动弹出只读预览画面')
            except Exception as exc:
                self.manager._log('warning', f'手柄熔断弹出预览失败：{exc}')
        title = 'APAP 后台子会话安全告警：检测到手柄输入'
        action_text = '；'.join(actions) if actions else '请立即检查子会话窗口'
        message = (
            f'{reason}。Windows 子会话无法隔离手柄输入，手柄按键会穿透到子会话内的游戏窗口。'
            f'（{action_text}）请先断开手柄或关闭子会话内游戏后再继续在主桌面使用手柄。'
        )
        self.manager._log('warning', f'[安全熔断] {message}')
        self._set_alert('gamepad_input', title, message, actions)
        notify_desktop_alert(title, message)

    def _trigger_hidden_error_guard(self, reason):
        actions = []
        if not self.manager.preview_visible:
            try:
                self.manager.preview(True, read_only=True)
                actions.append('已自动恢复只读预览画面')
            except Exception as exc:
                self.manager._log('warning', f'异常停机恢复预览失败：{exc}')
        title = 'APAP 后台子会话告警：隐藏态任务异常停机'
        action_text = '；'.join(actions) if actions else '请及时检查子会话内游戏状态'
        message = f'子会话处于隐藏画面状态时巡航任务异常停机（{reason}）。{action_text}，避免后台游戏滞留响应意外输入。'
        self.manager._log('warning', f'[隐藏态停机保护] {message}')
        self._set_alert('hidden_error_stop', title, message, actions)
        notify_desktop_alert(title, message)

    def _run(self):
        baselines = {}
        last_snapshot_at = 0.0
        while not self._stop_event.wait(0.4):
            if self.manager.state != 'ready' or not self.manager.worker_ready:
                continue
            now = time.monotonic()
            cfg = self.manager.config.values

            # 1. Gamepad penetration detection & fuse
            try:
                count, current = detect_gamepads()
                with self._lock:
                    self._gamepad_count = count
                for dev_id in list(baselines):
                    if dev_id not in current:
                        del baselines[dev_id]
                for dev_id, reading in current.items():
                    baselines.setdefault(dev_id, reading)
                if cfg.get('gamepad_guard', True) and count > 0:
                    reason = detect_gamepad_activity(baselines, current)
                    if reason and now - self._last_gamepad_alert_at >= _ALERT_COOLDOWN_S:
                        self._last_gamepad_alert_at = now
                        self._trigger_gamepad_fuse(reason)
            except Exception:
                logger.debug('gamepad poll failed', exc_info=True)

            # 2. Hidden-mode abnormal stop guard
            if cfg.get('hidden_error_guard', True) and now - last_snapshot_at >= 1.5:
                last_snapshot_at = now
                snap = self._fetch_worker_snapshot()
                if isinstance(snap, dict):
                    running_now = bool(snap.get('running') or snap.get('enabled') or snap.get('mill_running'))
                    paused_now = bool(snap.get('paused'))
                    if running_now:
                        self._was_task_running = True
                    elif self._was_task_running and not paused_now:
                        self._was_task_running = False
                        reason = _is_abnormal_stop(snap)
                        if (reason and not self.manager.preview_visible
                                and now - self._last_error_alert_at >= _ALERT_COOLDOWN_S):
                            self._last_error_alert_at = now
                            self._trigger_hidden_error_guard(reason)
