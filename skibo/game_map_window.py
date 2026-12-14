"""WebView2 clipped to the discovery markers, filters and open detail card."""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
import time
from urllib.parse import urlsplit

from skibo.overlay_focus import is_qq_screenshot


def hit_regions(values, width, height):
    """Convert normalized DOM shapes into physical client pixels."""
    for row in values:
        if not isinstance(row, list) or len(row) not in (4, 5) or not all(
                type(n) in (int, float) and math.isfinite(n) for n in row[:4]):
            continue
        x1, y1, x2, y2 = (max(0., min(1., n)) for n in row[:4])
        left, top = math.floor(x1*width), math.floor(y1*height)
        right, bottom = math.ceil(x2*width), math.ceil(y2*height)
        if right > left and bottom > top:
            w, h = right-left, bottom-top
            shape = row[4] if len(row) == 5 else 0
            if shape != 'diamond':
                shape = min(w//2, h//2, round(shape*width)) if (
                    type(shape) in (int, float) and 0 <= shape <= 1) else 0
            yield left, top, w, h, shape


def reset_region_for(previous, current):
    """Keep the last DOM region during projection-only updates."""
    return (previous and previous[:3]) != (current and current[:3])


def promote_overlay(gui, con, hwnd, bounds=None):
    """Raise only this overlay without activating it or moving its owner's Z order."""
    flags = con.SWP_NOACTIVATE | con.SWP_NOOWNERZORDER
    keep_bounds = flags | con.SWP_NOMOVE | con.SWP_NOSIZE
    if bounds is None:
        gui.SetWindowPos(hwnd, con.HWND_TOPMOST, 0, 0, 0, 0, keep_bounds)
    else:
        gui.SetWindowPos(hwnd, con.HWND_TOPMOST, *bounds, flags | con.SWP_SHOWWINDOW)
    if gui.GetWindowLong(hwnd, con.GWL_EXSTYLE) & con.WS_EX_TOPMOST:
        return True
    # SetWindowPos can report success with WS_EX_TOPMOST still clear. Force a real transition.
    gui.SetWindowPos(hwnd, con.HWND_NOTOPMOST, 0, 0, 0, 0, keep_bounds)
    gui.SetWindowPos(hwnd, con.HWND_TOPMOST, 0, 0, 0, 0, keep_bounds)
    return bool(gui.GetWindowLong(hwnd, con.GWL_EXSTYLE) & con.WS_EX_TOPMOST)


def _configure_win32_window_api(user):
    import ctypes
    is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
    set_long_ptr = getattr(user, 'SetWindowLongPtrW' if is_64 else 'SetWindowLongW')
    get_long_ptr = getattr(user, 'GetWindowLongPtrW' if is_64 else 'GetWindowLongW')
    set_long_ptr.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    set_long_ptr.restype = ctypes.c_void_p
    get_long_ptr.argtypes = [ctypes.c_void_p, ctypes.c_int]
    get_long_ptr.restype = ctypes.c_void_p
    user.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_uint,
    ]
    user.SetWindowPos.restype = ctypes.c_bool
    return get_long_ptr, set_long_ptr


def promote_overlay_topmost(hwnd, *, user, get_long_ptr, set_long_ptr,
                            rect_bounds=None, show=False):
    """Detach any non-topmost WinForms ParkingWindow owner and enforce WS_EX_TOPMOST."""
    import ctypes
    import win32con
    import win32gui

    hwnd_ptr = ctypes.c_void_p(hwnd)
    if get_long_ptr(hwnd_ptr, win32con.GWL_HWNDPARENT):
        set_long_ptr(hwnd_ptr, win32con.GWL_HWNDPARENT, ctypes.c_void_p(0))
    ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    wanted = ex_style | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_TOPMOST
    if wanted != ex_style:
        win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, wanted)

    flags = win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER
    if show:
        flags |= win32con.SWP_SHOWWINDOW
    if rect_bounds is not None:
        x, y, w, h = (int(v) for v in rect_bounds)
        pos_flags = flags
    else:
        x = y = w = h = 0
        pos_flags = flags | win32con.SWP_NOMOVE | win32con.SWP_NOSIZE

    _HWND_TOPMOST = ctypes.c_void_p(-1)
    _HWND_NOTOPMOST = ctypes.c_void_p(-2)
    user.SetWindowPos(hwnd_ptr, _HWND_TOPMOST, x, y, w, h, pos_flags)
    ex_after = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    if not (ex_after & win32con.WS_EX_TOPMOST):
        # Retry with a NOTOPMOST -> TOPMOST bounce after re-detaching owner.
        if get_long_ptr(hwnd_ptr, win32con.GWL_HWNDPARENT):
            set_long_ptr(hwnd_ptr, win32con.GWL_HWNDPARENT, ctypes.c_void_p(0))
        user.SetWindowPos(
            hwnd_ptr, _HWND_NOTOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER | win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
        user.SetWindowPos(hwnd_ptr, _HWND_TOPMOST, x, y, w, h, pos_flags)
        ex_after = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    return bool(ex_after & win32con.WS_EX_TOPMOST)


def run_window(host):
    import pythoncom
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        _run_forms(host)
    except Exception:
        logging.getLogger(__name__).exception('Game map overlay window failed')
    finally:
        host.overlay_hwnd = 0
        pythoncom.CoUninitialize()


def _run_forms(host):
    import ctypes
    import platform
    import win32con
    import win32gui
    from skibo.desktop_clr import prepare_desktop_clr
    prepare_desktop_clr()
    from webview.util import interop_dll_path
    arch = 'win-x86' if ctypes.sizeof(ctypes.c_void_p) == 4 else (
        'win-arm64' if platform.machine().lower() == 'arm64' else 'win-x64')
    # Preload the matching loader by absolute path, including in native-host and child-worker modes.
    loader = ctypes.WinDLL(str(Path(interop_dll_path(arch)) / 'WebView2Loader.dll'))
    from System import Uri
    from System.Diagnostics import Process
    from System.Drawing import Color, Point, Rectangle, Region
    from System.Drawing.Drawing2D import GraphicsPath
    from System.Windows.Forms import Application, DockStyle, Form, FormBorderStyle, FormStartPosition, Timer
    from Microsoft.Web.WebView2.WinForms import CoreWebView2CreationProperties, WebView2

    user = ctypes.windll.user32
    user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    get_long_ptr, set_long_ptr = _configure_win32_window_api(user)
    form = Form()
    form.Text = 'APAP · 游戏地图发现'
    form.FormBorderStyle = getattr(FormBorderStyle, 'None')
    form.ShowInTaskbar = False
    form.StartPosition = FormStartPosition.Manual
    form.Location = Point(-32000, -32000)
    form.TopMost = True
    # Clipping via form.Region handles transparency & click-through natively without
    # WS_EX_LAYERED / TransparencyKey, which breaks WebView2 DirectComposition on Win11.
    form.BackColor = Color.FromArgb(24, 24, 32)
    view = WebView2()
    view.DefaultBackgroundColor = Color.FromArgb(24, 24, 32)
    props = CoreWebView2CreationProperties()
    session_id = Process.GetCurrentProcess().SessionId
    props.UserDataFolder = str(Path(host.root) / 'desktop-profile' / f'game-map-{session_id}')
    view.CreationProperties = props
    view.Dock = DockStyle.Fill
    form.Controls.Add(view)
    hwnd = form.Handle.ToInt64()
    host.overlay_hwnd = hwnd
    # Detach WinForms' hidden non-topmost ParkingWindow owner (64-bit safe) and enforce topmost.
    # Leave desktop screenshots enabled. WGC registration targets only the game HWND.
    promote_overlay_topmost(hwnd, user=user, get_long_ptr=get_long_ptr, set_long_ptr=set_long_ptr)
    region = Region()
    region.MakeEmpty()
    form.Region = region
    last_rects = ()
    bounds = None
    last = None
    generation = 0
    ready = False
    last_promotion = 0.
    first_generation = 0
    promotion_failed = False
    origin = urlsplit(host.url)

    def local(uri):
        parts = urlsplit(str(uri))
        return (parts.scheme, parts.netloc, parts.path) == (origin.scheme, origin.netloc, origin.path)

    def set_region(rects):
        nonlocal region, last_rects
        rects = tuple(rects)
        if rects == last_rects:
            return
        new = Region()
        new.MakeEmpty()
        for x, y, w, h, shape in rects:
            if not shape:
                new.Union(Rectangle(x, y, w, h))
                continue
            path = GraphicsPath()
            try:
                if shape == 'diamond':
                    path.AddLines([Point(x + w//2, y), Point(x + w, y + h//2),
                                   Point(x + w//2, y + h), Point(x, y + h//2)])
                else:
                    diameter = shape * 2
                    path.AddArc(x, y, diameter, diameter, 180, 90)
                    path.AddArc(x + w - diameter, y, diameter, diameter, 270, 90)
                    path.AddArc(x + w - diameter, y + h - diameter, diameter, diameter, 0, 90)
                    path.AddArc(x, y + h - diameter, diameter, diameter, 90, 90)
                path.CloseFigure()
                new.Union(path)
            finally:
                path.Dispose()
        form.Region = new
        region.Dispose()
        region = new
        last_rects = rects

    def message(_, event):
        nonlocal ready
        if not local(event.Source):
            return
        data = json.loads(event.WebMessageAsJson)
        if data == 'ready':
            if not ready:
                logging.getLogger(__name__).info('Game map overlay WebView2 ready')
            ready = True
        elif isinstance(data, dict) and last and bounds:
            msg_gen = data.get('generation')
            if type(msg_gen) is int and max(first_generation, generation - 2) <= msg_gen <= generation:
                values = data.get('regions')
                if isinstance(values, list):
                    rects = list(hit_regions(values, bounds[2], bounds[3]))
                    changed_cnt = len(rects) != len(last_rects)
                    set_region(rects)
                    if changed_cnt:
                        ex_now = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                        logging.getLogger(__name__).info(
                            'Game map overlay regions updated: gen=%s/%s count=%d topmost=%s vis=%s sample=%s',
                            msg_gen, generation, len(rects),
                            bool(ex_now & win32con.WS_EX_TOPMOST),
                            bool(win32gui.IsWindowVisible(hwnd)),
                            rects[:2],
                        )

    def initialized(_, event):
        if not event.IsSuccess:
            logging.getLogger(__name__).error('Game map WebView2 initialization failed: %s', event.InitializationException)
            Application.ExitThread()
            return
        core = view.CoreWebView2
        core.Settings.AreDefaultContextMenusEnabled = False
        core.Settings.AreDevToolsEnabled = False
        def navigation(_, args):
            if not local(args.Uri):
                args.Cancel = True
        def new_window(_, args):
            args.Handled = True
        core.NavigationStarting += navigation
        core.NewWindowRequested += new_window
        core.WebMessageReceived += message

    def _promote_topmost(rect_bounds=None, *, show=False):
        nonlocal hwnd, promotion_failed
        current_hwnd = form.Handle.ToInt64()
        if current_hwnd and current_hwnd != hwnd:
            hwnd = current_hwnd
            host.overlay_hwnd = hwnd
        try:
            raised = promote_overlay_topmost(
                hwnd,
                user=user,
                get_long_ptr=get_long_ptr,
                set_long_ptr=set_long_ptr,
                rect_bounds=rect_bounds,
                show=show,
            )
        except win32gui.error:
            raised = False
            if not promotion_failed:
                logging.getLogger(__name__).warning('Game map overlay SetWindowPos failed', exc_info=True)
        if not raised and not promotion_failed:
            logging.getLogger(__name__).warning('Game map overlay could not stay topmost, retrying')
        elif raised and promotion_failed:
            logging.getLogger(__name__).info('Game map overlay topmost restored')
        promotion_failed = not raised
        return raised

    def tick(_, __):
        nonlocal last, generation, bounds, last_promotion, first_generation
        if host.stopped.is_set():
            Application.ExitThread()
            return
        if not ready:
            return
        state = host.current
        now = time.perf_counter()
        if state:
            foreground = win32gui.GetForegroundWindow()
            if foreground not in (state.hwnd, hwnd):
                # Hold the visible frame past its normal timeout, below QQ's selection UI.
                if (last and last[1:3] == (state.hwnd, state.bounds)
                        and is_qq_screenshot(foreground)):
                    return
                state = None
            elif now - state.captured > 1.5:
                state = None
        signature = (state.map_id, state.hwnd, state.bounds, state.projection) if state else None
        # Fullscreen games can move above the overlay even while the map is panning.
        if state and last and state.bounds == bounds and now - last_promotion >= .5:
            _promote_topmost()
            last_promotion = now
        if signature == last:
            return
        opening = last is None
        if reset_region_for(last, signature):
            first_generation = generation + 1
            set_region(())
        last = signature
        generation += 1
        payload = {'generation': generation}
        if state:
            bounds_changed = state.bounds != bounds
            if bounds_changed:
                bounds = state.bounds
            if opening or bounds_changed:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                is_topmost = _promote_topmost(bounds, show=True)
                last_promotion = now
            else:
                is_topmost = bool(win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST)
            if opening:
                owner = get_long_ptr(ctypes.c_void_p(hwnd), win32con.GWL_HWNDPARENT)
                logging.getLogger(__name__).info(
                    'Game map overlay showing: map=%s gen=%d bounds=%s topmost=%s owner=%s',
                    state.map_id, generation, bounds, is_topmost, owner,
                )
            payload.update(mapId=state.map_id, projection=state.projection, roundedRegions=True)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        view.CoreWebView2.PostWebMessageAsJson(json.dumps(payload))

    timer = Timer()
    timer.Interval = 80
    timer.Tick += tick
    view.CoreWebView2InitializationCompleted += initialized
    try:
        form.Show()
        view.Source = Uri(host.url)
        timer.Start()
        Application.Run()
    finally:
        timer.Stop()
        timer.Dispose()
        form.Dispose()
        region.Dispose()
