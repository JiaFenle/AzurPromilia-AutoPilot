"""Win32 window capture and hotkey burst recorder for Template Lab."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import json
from pathlib import Path
import time

import numpy as np

from .manifest import write_image_png

PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
VK_F8 = 0x77
VK_ESCAPE = 0x1B


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def find_window_by_title(title_substring: str) -> tuple[int, str] | None:
    """Return (hwnd, full_title) for the first visible window matching substring."""
    user32 = ctypes.windll.user32
    needle = title_substring.lower()
    matched: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if needle in title.lower():
            matched.append((int(hwnd), title))
            return False
        return True

    user32.EnumWindows(_enum_cb, 0)
    return matched[0] if matched else None


def capture_window_bgr(hwnd: int) -> np.ndarray:
    """Capture the client area of hwnd as a BGR numpy array."""
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError(f"GetClientRect failed for hwnd={hwnd}")
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise RuntimeError(f"Window client area is minimized or empty ({width}x{height})")

    hwnd_dc = user32.GetDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    old_obj = gdi32.SelectObject(mem_dc, bmp)
    try:
        ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            gdi32.BitBlt(mem_dc, 0, 0, width, height, hwnd_dc, 0, 0, SRCCOPY)

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        buf = ctypes.create_string_buffer(width * height * 4)
        rows = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if rows != height:
            raise RuntimeError(f"GetDIBits returned {rows}/{height} rows")
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 4))
        return arr[:, :, :3].copy()
    finally:
        gdi32.SelectObject(mem_dc, old_obj)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def save_capture_frame(
    data_dir: Path,
    page: str,
    frame_bgr: np.ndarray,
    window_title: str = "",
) -> Path:
    """Save a captured frame as lossless PNG + JSON metadata sidecar."""
    now = datetime.now()
    stamp = now.strftime("%Y%m%d_%H%M%S_") + f"{now.microsecond // 1000:03d}"
    page_dir = data_dir / "captures" / page
    img_path = page_dir / f"{page}_{stamp}.png"
    write_image_png(img_path, frame_bgr)

    h, w = frame_bgr.shape[:2]
    meta = {
        "page": page,
        "captured_at": now.isoformat(timespec="milliseconds"),
        "width": int(w),
        "height": int(h),
        "window_title": window_title,
    }
    meta_path = img_path.with_suffix(".json")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return img_path


def run_hotkey_capture(
    data_dir: Path,
    page: str,
    window_title: str,
    hotkey_vk: int = VK_F8,
    poll_interval: float = 0.05,
) -> list[Path]:
    """Poll hotkey (default F8) to burst-capture window frames until ESC or Ctrl+C."""
    found = find_window_by_title(window_title)
    if found is None:
        raise RuntimeError(f"No visible window matching title: {window_title!r}")
    hwnd, full_title = found
    user32 = ctypes.windll.user32
    saved: list[Path] = []
    was_down = False
    print(f"[capture] Locked window: {full_title!r} (hwnd={hwnd})")
    print(f"[capture] Page={page!r} | Press F8 to capture, ESC or Ctrl+C to finish.")
    try:
        while True:
            if user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000:
                break
            is_down = bool(user32.GetAsyncKeyState(hotkey_vk) & 0x8000)
            if is_down and not was_down:
                frame = capture_window_bgr(hwnd)
                out = save_capture_frame(data_dir, page, frame, window_title=full_title)
                saved.append(out)
                print(f"[capture] #{len(saved)} saved -> {out}")
            was_down = is_down
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        pass
    print(f"[capture] Finished. Total frames saved: {len(saved)}")
    return saved
