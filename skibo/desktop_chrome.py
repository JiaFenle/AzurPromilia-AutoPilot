"""无边框窗口控制；不接触引擎，关闭仍触发原生closing保护。"""
import ctypes
from ctypes import wintypes
import sys
import threading
import time

_WM_NCLBUTTONDOWN = 0x00A1
_HTCAPTION = 2
_VK_LBUTTON = 0x01
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_MIN_LOGICAL_W = 1100
_MIN_LOGICAL_H = 700
_RESIZE_DIRS = frozenset((
    'resize-w', 'resize-e', 'resize-n', 'resize-s',
    'resize-nw', 'resize-ne', 'resize-sw', 'resize-se',
))
_RESIZE_LOCK = threading.Lock()
_RESIZE_ACTIVE = False


def _start_win32_resize(hwnd: int, action: str) -> None:
    """无边框窗口（无 WS_THICKFRAME）专用平滑缩放：用 GetCursorPos + SetWindowPos 跟踪左键拖拽并锁定最小尺寸。"""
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
        try:
            user32 = ctypes.windll.user32
            if user32.IsZoomed(hwnd):
                return
            user32.ReleaseCapture()
            pt0 = wintypes.POINT()
            rect0 = wintypes.RECT()
            if not user32.GetCursorPos(ctypes.byref(pt0)) or not user32.GetWindowRect(hwnd, ctypes.byref(rect0)):
                return
            dpi = 96
            try:
                d = int(user32.GetDpiForWindow(hwnd))
                if d >= 72:
                    dpi = d
            except Exception:
                pass
            min_w = max(800, int(round(_MIN_LOGICAL_W * dpi / 96.0)))
            min_h = max(560, int(round(_MIN_LOGICAL_H * dpi / 96.0)))

            l0, t0, r0, b0 = rect0.left, rect0.top, rect0.right, rect0.bottom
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
                    user32.SetWindowPos(hwnd, 0, nl, nt, nr - nl, nb - nt, _SWP_NOZORDER | _SWP_NOACTIVATE)
                    last = cur
                time.sleep(0.008)
        except Exception:
            pass
        finally:
            with _RESIZE_LOCK:
                _RESIZE_ACTIVE = False

    threading.Thread(target=_worker, name='apap-window-resize', daemon=True).start()


class DesktopChrome:
    def __init__(self, window):
        self.window = window
        self.maximized = False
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
        return {'ok': True, 'maximized': bool(self.maximized)}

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
        return {'ok': True, 'maximized': self.maximized}


class NativeDesktopChrome:
    """独立 C# 原生无边框桌面宿主的窗口控制桥接（零 pywebview / CLR 依赖）。"""

    def __init__(self, proc, hwnd: int = 0):
        self._proc = proc
        self._hwnd = int(hwnd or 0)
        self.maximized = False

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
        return {'ok': True, 'maximized': self.maximized}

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
        elif action == 'drag':
            self._send('DRAG')
        elif action in _RESIZE_DIRS:
            if self._hwnd and not self._is_zoomed():
                _start_win32_resize(self._hwnd, action)
        else:
            raise ValueError('未知窗口操作')
        return {'ok': True, 'maximized': self.maximized}
