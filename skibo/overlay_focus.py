"""Foreground exceptions for already visible game overlays."""


def is_qq_screenshot(hwnd: int) -> bool:
    """Recognize QQ's selection window, without treating ordinary QQ chat as a game."""
    if not hwnd:
        return False
    import psutil
    import pywintypes
    import win32process

    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return pid > 0 and psutil.Process(pid).name().casefold() == 'qqscreenshot.exe'
    except (OSError, psutil.Error, pywintypes.error):
        # The selector can exit between the foreground and process queries.
        return False
