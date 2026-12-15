"""无边框窗口控制；不接触引擎，关闭仍触发原生closing保护。"""
import ctypes
from ctypes import wintypes
import sys
import threading
import time

_WM_NCLBUTTONDOWN = 0x00A1
_HTCAPTION = 2
_VK_LBUTTON = 0x01
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_SWP_SHOWWINDOW = 0x0040
_SW_MAXIMIZE = 3
_SW_RESTORE = 9
_MINIMAP_LOGICAL_SIZE = 420
_MIN_LOGICAL_W = 420
_MIN_LOGICAL_H = 320
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_MONITOR_DEFAULTTONEAREST = 2
_RESIZE_DIRS = frozenset((
    'resize-w', 'resize-e', 'resize-n', 'resize-s',
    'resize-nw', 'resize-ne', 'resize-sw', 'resize-se',
))
_RESIZE_LOCK = threading.Lock()
_RESIZE_ACTIVE = False


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('rcMonitor', wintypes.RECT),
        ('rcWork', wintypes.RECT),
        ('dwFlags', wintypes.DWORD),
    ]


def _compute_resize_min_size(dpi: int, cur_w: int, cur_h: int, work_w: int = 0, work_h: int = 0, *, physical_coords: bool = True) -> tuple[int, int]:
    """计算与当前坐标系一致的最小宽高；绝不超出当前屏幕工作区，也不在点击瞬间强行拉宽已更小的窗口。"""
    scale = (dpi / 96.0) if (physical_coords and dpi >= 72) else 1.0
    min_w = max(360, int(round(_MIN_LOGICAL_W * scale)))
    min_h = max(280, int(round(_MIN_LOGICAL_H * scale)))
    if work_w > 0:
        min_w = min(min_w, max(360, int(work_w * 0.85)))
    if work_h > 0:
        min_h = min(min_h, max(280, int(work_h * 0.85)))
    if cur_w > 0:
        min_w = min(min_w, max(360, cur_w))
    if cur_h > 0:
        min_h = min(min_h, max(280, cur_h))
    return min_w, min_h


def _start_win32_resize(hwnd: int, action: str) -> None:
    """无边框窗口（无 WS_THICKFRAME）专用平滑缩放：统一 Per-Monitor-V2 DPI 坐标系后跟踪左键拖拽。"""
    global _RESIZE_ACTIVE
    if sys.platform != 'win32' or not hwnd or action not in _RESIZE_DIRS:
        return
    with _RESIZE_LOCK:
        if _RESIZE_ACTIVE:
            return
        _RESIZE_ACTIVE = True

    edges = action.split('-', 1)[1]  # e.g. 'se', 'w', 'n'

    def _worker():
        global _RESIZE_ACTIVE
        prev_dpi_ctx = None
        set_dpi_ctx = None
        try:
            user32 = ctypes.windll.user32
            # 统一缩放线程为 Per-Monitor-V2 物理坐标系，避免 Python 进程 DPI-unaware 时
            # GetWindowRect 返回 96-DPI 逻辑值却乘了 GetDpiForWindow 物理 DPI 导致 min_w 暴涨至全屏宽。
            physical_coords = False
            try:
                set_dpi_ctx = user32.SetThreadDpiAwarenessContext
                set_dpi_ctx.argtypes = [ctypes.c_void_p]
                set_dpi_ctx.restype = ctypes.c_void_p
                prev_dpi_ctx = set_dpi_ctx(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
                physical_coords = bool(prev_dpi_ctx)
            except Exception:
                prev_dpi_ctx = None
                physical_coords = False

            hwnd_arg = wintypes.HWND(hwnd)
            if user32.IsZoomed(hwnd_arg):
                return
            user32.ReleaseCapture()
            pt0 = wintypes.POINT()
            rect0 = wintypes.RECT()
            if not user32.GetCursorPos(ctypes.byref(pt0)) or not user32.GetWindowRect(hwnd_arg, ctypes.byref(rect0)):
                return
            dpi = 96
            if physical_coords:
                try:
                    d = int(user32.GetDpiForWindow(hwnd_arg))
                    if d >= 72:
                        dpi = d
                except Exception:
                    pass
            work_w = work_h = 0
            try:
                hmon = user32.MonitorFromWindow(hwnd_arg, _MONITOR_DEFAULTTONEAREST)
                if hmon:
                    mi = _MonitorInfo()
                    mi.cbSize = ctypes.sizeof(_MonitorInfo)
                    if user32.GetMonitorInfoW(wintypes.HMONITOR(hmon), ctypes.byref(mi)):
                        work_w = mi.rcWork.right - mi.rcWork.left
                        work_h = mi.rcWork.bottom - mi.rcWork.top
            except Exception:
                pass

            l0, t0, r0, b0 = rect0.left, rect0.top, rect0.right, rect0.bottom
            min_w, min_h = _compute_resize_min_size(
                dpi, r0 - l0, b0 - t0, work_w, work_h, physical_coords=physical_coords,
            )
            last = (l0, t0, r0, b0)
            pt = wintypes.POINT()
            # 只要左键按住就以 ~120Hz 同步窗口边界；最多保护 60s 防止异常卡死
            deadline = time.perf_counter() + 60.0
            while time.perf_counter() < deadline:
                if not (user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000):
                    break
                if not user32.GetCursorPos(ctypes.byref(pt)):
                    break
                dx = pt.x - pt0.x
                dy = pt.y - pt0.y
                if dx == 0 and dy == 0:
                    time.sleep(0.008)
                    continue
                nl, nt, nr, nb = l0, t0, r0, b0
                if 'w' in edges:
                    nl = min(r0 - min_w, l0 + dx)
                if 'e' in edges:
                    nr = max(l0 + min_w, r0 + dx)
                if 'n' in edges:
                    nt = min(b0 - min_h, t0 + dy)
                if 's' in edges:
                    nb = max(t0 + min_h, b0 + dy)
                cur = (nl, nt, nr, nb)
                if cur != last:
                    user32.SetWindowPos(hwnd_arg, 0, nl, nt, nr - nl, nb - nt, _SWP_NOZORDER | _SWP_NOACTIVATE)
                    last = cur
                time.sleep(0.008)
        except Exception:
            pass
        finally:
            if set_dpi_ctx is not None and prev_dpi_ctx:
                try:
                    set_dpi_ctx(ctypes.c_void_p(prev_dpi_ctx))
                except Exception:
                    pass
            with _RESIZE_LOCK:
                _RESIZE_ACTIVE = False

    threading.Thread(target=_worker, name='apap-window-resize', daemon=True).start()


def _is_topmost(hwnd: int) -> bool:
    if sys.platform != 'win32' or not hwnd:
        return False
    try:
        return bool(ctypes.windll.user32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE) & _WS_EX_TOPMOST)
    except Exception:
        return False


def _set_topmost(hwnd: int, on: bool) -> bool:
    if sys.platform != 'win32' or not hwnd:
        return False
    try:
        ctypes.windll.user32.SetWindowPos(
            wintypes.HWND(hwnd),
            wintypes.HWND(_HWND_TOPMOST if on else _HWND_NOTOPMOST),
            0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
        )
        return _is_topmost(hwnd)
    except Exception:
        return False


def _window_dpi(hwnd: int) -> int:
    try:
        dpi = int(ctypes.windll.user32.GetDpiForWindow(wintypes.HWND(hwnd)))
        if dpi >= 72:
            return dpi
    except Exception:
        pass
    return 96


def _monitor_work_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    try:
        user32 = ctypes.windll.user32
        hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), _MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcWork
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    return None


def _toggle_minimap_pin(hwnd: int, saved_state: dict) -> tuple[bool, bool]:
    """Toggle topmost minimap mode: shrink to a square window on pin, restore previous bounds/maximized state on unpin."""
    if sys.platform != 'win32' or not hwnd:
        return False, False
    user32 = ctypes.windll.user32
    hw = wintypes.HWND(hwnd)
    entering = not _is_topmost(hwnd)
    if entering:
        was_zoomed = bool(user32.IsZoomed(hw))
        rect = wintypes.RECT()
        got_rect = bool(user32.GetWindowRect(hw, ctypes.byref(rect)))
        work = _monitor_work_rect(hwnd)
        if got_rect:
            saved_state['bounds'] = (
                int(rect.left),
                int(rect.top),
                max(200, int(rect.right - rect.left)),
                max(200, int(rect.bottom - rect.top)),
            )
        saved_state['was_zoomed'] = was_zoomed
        if was_zoomed:
            user32.ShowWindow(hw, _SW_RESTORE)
        scale = _window_dpi(hwnd) / 96.0
        sq = max(360, int(round(_MINIMAP_LOGICAL_SIZE * scale)))
        if work is not None:
            wl, wt, wr, wb = work
            sq = min(sq, max(320, wr - wl - 32), max(320, wb - wt - 32))
            if was_zoomed or not got_rect:
                margin = int(round(16 * scale))
                nx = wr - sq - margin
                ny = wt + margin
            else:
                nx = max(wl, min(int(rect.right) - sq, wr - sq))
                ny = max(wt, min(int(rect.top), wb - sq))
        elif got_rect:
            nx = int(rect.right) - sq
            ny = int(rect.top)
        else:
            nx, ny = 80, 80
        user32.SetWindowPos(
            hw,
            wintypes.HWND(_HWND_TOPMOST),
            int(nx), int(ny), int(sq), int(sq),
            _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
        )
        return _is_topmost(hwnd), bool(user32.IsZoomed(hw))
    else:
        was_zoomed = bool(saved_state.pop('was_zoomed', False))
        bounds = saved_state.pop('bounds', None)
        if was_zoomed:
            user32.SetWindowPos(
                hw,
                wintypes.HWND(_HWND_NOTOPMOST),
                0, 0, 0, 0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
            )
            user32.ShowWindow(hw, _SW_MAXIMIZE)
        elif bounds is not None:
            bx, by, bw, bh = bounds
            user32.SetWindowPos(
                hw,
                wintypes.HWND(_HWND_NOTOPMOST),
                int(bx), int(by), int(bw), int(bh),
                _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
            )
        else:
            _set_topmost(hwnd, False)
        return _is_topmost(hwnd), bool(user32.IsZoomed(hw))


class DesktopChrome:
    def __init__(self, window):
        self.window = window
        self.maximized = False
        self._pin_saved = {}
        window.events.maximized += self._maximized
        window.events.restored += self._restored

    @property
    def hwnd(self):
        return int(self.window.native.Handle.ToInt64())

    def _maximized(self, *_args):
        self.maximized = True

    def _restored(self, *_args):
        self.maximized = False

    def state(self):
        try:
            top = _is_topmost(self.hwnd)
        except Exception:
            top = False
        return {'ok': True, 'maximized': bool(self.maximized), 'always_on_top': top}

    def _start_native_nc_action(self, ht_code: int):
        """使用 Windows 原生 WM_NCLBUTTONDOWN(HT*) 拖动或缩放无边框窗口，绕开 pywebview JS 拖动卡死。"""
        if sys.platform != 'win32':
            return
        native = getattr(self.window, 'native', None)
        if native is None:
            return
        try:
            handle = native.Handle
            hwnd = int(handle.ToInt64()) if hasattr(handle, 'ToInt64') else int(handle)
        except Exception:
            return
        if not hwnd:
            return
        user32 = ctypes.windll.user32

        def _do_nc():
            try:
                user32.ReleaseCapture()
                user32.PostMessageW(hwnd, _WM_NCLBUTTONDOWN, int(ht_code), 0)
            except Exception:
                pass

        try:
            from System import Action
            if getattr(native, 'InvokeRequired', False):
                native.BeginInvoke(Action(_do_nc))
            else:
                _do_nc()
        except Exception:
            _do_nc()

    def _start_native_drag(self):
        self._start_native_nc_action(_HTCAPTION)

    def command(self, action):
        if action == 'minimize':self.window.minimize()
        elif action == 'maximize':
            # 无边框窗口的 maximized/restored 事件可能不派发；如果只靠事件更新状态，
            # 再次点击仍会执行“最大化”且按钮图标没有变化。按当前状态显式切换并乐观记录。
            target = not self.maximized
            if target:self.window.maximize()
            else:self.window.restore()
            self.maximized = target
        elif action == 'close':self.window.destroy()
        elif action == 'pin':
            _top, zoomed = _toggle_minimap_pin(self.hwnd, self._pin_saved)
            self.maximized = zoomed
        elif action == 'drag':self._start_native_drag()
        elif action in _RESIZE_DIRS:
            if not self.maximized:
                native = getattr(self.window, 'native', None)
                hwnd = 0
                if native is not None:
                    try:
                        handle = native.Handle
                        hwnd = int(handle.ToInt64()) if hasattr(handle, 'ToInt64') else int(handle)
                    except Exception:
                        hwnd = 0
                if hwnd:
                    _start_win32_resize(hwnd, action)
        else:raise ValueError('未知窗口操作')
        try:
            top = _is_topmost(self.hwnd)
        except Exception:
            top = False
        return {'ok': True, 'maximized': self.maximized, 'always_on_top': top}


class NativeDesktopChrome:
    """独立 C# 原生无边框桌面宿主的窗口控制桥接（零 pywebview / CLR 依赖）。"""

    def __init__(self, proc, hwnd: int = 0):
        self._proc = proc
        self._hwnd = int(hwnd or 0)
        self.maximized = False
        self._pin_saved = {}

    @property
    def hwnd(self):
        return self._hwnd

    def _is_zoomed(self) -> bool:
        if sys.platform == 'win32' and self._hwnd:
            try:
                return bool(ctypes.windll.user32.IsZoomed(self._hwnd))
            except Exception:
                pass
        return bool(self.maximized)

    def state(self):
        self.maximized = self._is_zoomed()
        return {'ok': True, 'maximized': self.maximized, 'always_on_top': _is_topmost(self._hwnd)}

    def _send(self, token: str):
        stdin = getattr(self._proc, 'stdin', None)
        if stdin is None:
            return
        try:
            stdin.write(token + '\n')
            stdin.flush()
        except Exception:
            pass

    def command(self, action):
        if action == 'minimize':
            self._send('MINIMIZE')
        elif action == 'maximize':
            self.maximized = not self._is_zoomed()
            self._send('MAXIMIZE')
        elif action == 'close':
            self._send('CLOSE')
        elif action == 'pin':
            _top, zoomed = _toggle_minimap_pin(self._hwnd, self._pin_saved)
            self.maximized = zoomed
        elif action == 'drag':
            self._send('DRAG')
        elif action in _RESIZE_DIRS:
            if self._hwnd and not self._is_zoomed():
                _start_win32_resize(self._hwnd, action)
        else:
            raise ValueError('未知窗口操作')
        return {'ok': True, 'maximized': self.maximized, 'always_on_top': _is_topmost(self._hwnd)}
