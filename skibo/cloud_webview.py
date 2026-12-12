"""APAP's own child WebView2. All COM calls run on its STA, never on the task thread."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import threading
from concurrent.futures import Future
from pathlib import Path
from urllib.parse import urlsplit

URL = 'https://azurpromilia.manjuu.com/cloudgame/'


def official(url):
    parsed = urlsplit(str(url))
    return (parsed.scheme == 'https' and parsed.netloc == 'azurpromilia.manjuu.com'
            and (parsed.path == '/cloudgame' or parsed.path.startswith('/cloudgame/')))


def viewport_layout(bounds, radius, width, height):
    """Fit the video inside the CSS panel and express its clip in child pixels."""
    x, y, w, h = bounds
    left, top = round(x * width), round(y * height)
    right, bottom = round((x + w) * width), round((y + h) * height)
    panel_w, panel_h = right - left, bottom - top
    video_w = min(panel_w, round(panel_h * 16 / 9))
    video_h = min(panel_h, round(panel_w * 9 / 16))
    dx, dy = (panel_w - video_w) // 2, (panel_h - video_h) // 2
    position = left + dx, top + dy, video_w, video_h
    r = min(round(radius * width), panel_w // 2, panel_h // 2)
    if max(dx, dy) >= r:
        return position, None
    # GDI's round rect excludes its last row and column. Preserve the full
    # straight edges and clip only where the outer arc overlaps the video.
    return position, (-dx, -dy, panel_w - dx + 1, panel_h - dy + 1, 2*r, 2*r)


def apply_clip(hwnd, clip):
    import win32gui
    if clip is None:
        win32gui.SetWindowRgn(hwnd, 0, True)
        return
    region = win32gui.CreateRoundRectRgn(*clip)
    win32gui.SetWindowRgn(hwnd, region, True)
    region.Detach()  # SetWindowRgn transferred ownership to Windows.


class CloudWebView:
    def __init__(self, parent, profile=None):
        self.parent = parent
        self.profile = profile or Path(os.environ['LOCALAPPDATA']) / 'APAP' / 'cloudgame'
        self.bounds = None
        self.radius = 0.
        self.hwnd = 0
        self._view = None
        self.closed = threading.Event()
        self.loaded = threading.Event()
        self.failed = False
        self.thread = threading.Thread(target=self._run, name='cloud-webview', daemon=True)

    def notify_login(self):
        # Signal the taskbar only. Logging in must never steal keyboard focus.
        import win32gui
        try:
            if win32gui.GetForegroundWindow() != self.parent:
                win32gui.FlashWindowEx(self.parent, 2, 3, 0)
        except Exception:
            logging.getLogger(__name__).debug('云游戏登录提醒不可用', exc_info=True)

    def close(self):
        self.closed.set()
        if self.thread.is_alive():
            self.thread.join(2)

    def _call(self, action):
        from System import Action
        view = self._view
        if not self.loaded.is_set() or self.closed.is_set() or view is None:
            raise RuntimeError('云游戏网页尚未加载')
        pending = Future()

        def invoke():
            if not pending.set_running_or_notify_cancel():
                return
            try:
                core = view.CoreWebView2
                if self.closed.is_set() or not self.loaded.is_set() or not official(core.Source):
                    raise RuntimeError('云游戏网页已关闭或正在跳转')
                pending.set_result(action(core))
            except Exception as exc:
                pending.set_exception(exc)

        view.BeginInvoke(Action(invoke))
        try:
            task = pending.result(timeout=1)
        finally:
            pending.cancel()
        if not task.Wait(1500):
            raise TimeoutError('云游戏网页响应超时')
        return json.loads(str(task.Result))

    def evaluate(self, script):
        return self._call(lambda core: core.ExecuteScriptAsync(script))

    def dispatch(self, method, **params):
        return self._call(lambda core: core.CallDevToolsProtocolMethodAsync(method, json.dumps(params)))

    def _run(self):
        import pythoncom
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            self._forms()
        except Exception:
            logging.getLogger(__name__).exception('云游戏 WebView2 启动失败')
            self.failed = True
        finally:
            self.closed.set()
            self.loaded.clear()
            self._view = None
            self.hwnd = 0
            pythoncom.CoUninitialize()

    def _forms(self):
        import win32gui
        import win32con
        from skibo.desktop_clr import prepare_desktop_clr
        prepare_desktop_clr()
        from webview.util import interop_dll_path
        arch = 'win-x86' if ctypes.sizeof(ctypes.c_void_p) == 4 else (
            'win-arm64' if platform.machine().lower() == 'arm64' else 'win-x64')
        loader = ctypes.WinDLL(str(Path(interop_dll_path(arch)) / 'WebView2Loader.dll'))
        from System import Uri
        from System.Windows.Forms import Application, Timer
        from Microsoft.Web.WebView2.WinForms import CoreWebView2CreationProperties, WebView2

        user = ctypes.windll.user32
        user.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
        dpi = user.GetWindowDpiAwarenessContext(ctypes.c_void_p(self.parent))
        user.SetThreadDpiAwarenessContext(ctypes.c_void_p(dpi))
        view = self._view = WebView2()
        props = CoreWebView2CreationProperties()
        props.UserDataFolder = str(self.profile)
        props.AdditionalBrowserArguments = (
            '--disable-background-timer-throttling --disable-renderer-backgrounding '
            '--disable-backgrounding-occluded-windows')
        view.CreationProperties = props
        view.SetBounds(-10000, 0, 1280, 720)
        hwnd = self.hwnd = view.Handle.ToInt64()
        win32gui.SetParent(hwnd, self.parent)
        previous = None
        previous_clip = None

        def starting(_, event):
            if not official(event.Uri):
                event.Cancel = True
                return
            self.loaded.clear()

        def completed(_, event):
            self.failed = not event.IsSuccess
            if event.IsSuccess and official(view.CoreWebView2.Source):
                self.loaded.set()

        def popup(_, event):
            event.Handled = True

        def initialized(_, event):
            if not event.IsSuccess:
                self.failed = True
                return
            core = view.CoreWebView2
            core.Settings.AreDevToolsEnabled = False
            core.Settings.AreDefaultContextMenusEnabled = False
            core.Settings.IsWebMessageEnabled = False
            core.NavigationStarting += starting
            core.NavigationCompleted += completed
            core.NewWindowRequested += popup

        def tick(*_):
            nonlocal previous, previous_clip
            if self.closed.is_set() or not win32gui.IsWindow(self.parent) or not win32gui.IsWindow(hwnd):
                Application.ExitThread()
                return
            # Keep the same live control when returning to the map. Hiding it suspends video.
            rect = self.bounds
            if rect:
                _, _, w, h = win32gui.GetClientRect(self.parent)
                if w <= 0 or h <= 0:
                    return
                position, clip = viewport_layout(rect, self.radius, w, h)
            else:
                position = (-10000, 0, *(previous[2:] if previous else (1280, 720)))
                clip = None
            if position != previous:
                win32gui.SetWindowPos(hwnd, win32con.HWND_TOP, *position,
                                      win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
                previous = position
            if clip != previous_clip:
                apply_clip(hwnd, clip)
                previous_clip = clip

        timer = Timer()
        timer.Interval = 50
        timer.Tick += tick
        view.CoreWebView2InitializationCompleted += initialized
        try:
            tick()
            view.Source = Uri(URL)
            timer.Start()
            Application.Run()
        finally:
            timer.Stop()
            timer.Dispose()
            view.Dispose()
