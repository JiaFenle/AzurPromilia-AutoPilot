"""Windows 客户区截图与 SendInput 相对坐标点击（零外部截图依赖，兼容 Pillow / mss）。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time
from typing import Protocol

import numpy as np

try:
    import mss
except ImportError:  # pragma: no cover
    mss = None

try:
    from PIL import ImageGrab
except ImportError:  # pragma: no cover
    ImageGrab = None


class WindowIO(Protocol):
    def capture(self) -> np.ndarray | None:
        ...

    def click_rel(self, x: float, y: float, after_sleep: float = 0.0) -> None:
        ...

    def send_key(self, key: str, after_sleep: float = 0.0, hold_sec: float = 0.06) -> None:
        ...

    def scroll_rel(self, x: float, y: float, clicks: int, after_sleep: float = 0.0) -> None:
        ...


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_WHEEL = 0x0800
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_SCANCODE = 0x0008
_KEY_MAP: dict[str, tuple[int, int]] = {
    "esc": (0x1B, 0x01),
    "escape": (0x1B, 0x01),
    "w": (0x57, 0x11),
    "s": (0x53, 0x1F),
}


def find_window_by_keywords(keywords: tuple[str, ...]) -> int | None:
    _enable_dpi_awareness()
    user32 = ctypes.windll.user32
    self_pid = os.getpid()
    exact_matches: list[int] = []
    partial_matches: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == self_pid:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        lower = title.lower()
        # 排除 APAP 自身或浏览器控制台窗口
        if "autopilot" in lower or "apap" in lower:
            return True
        if any(lower == kw.lower() for kw in keywords):
            exact_matches.append(hwnd)
        elif any(kw.lower() in lower for kw in keywords):
            partial_matches.append(hwnd)
        return True

    user32.EnumWindows(enum_cb, 0)
    if exact_matches:
        return exact_matches[0]
    return partial_matches[0] if partial_matches else None


class Win32WindowIO:
    """Windows 客户区截图与 SendInput 点击实现。"""

    def __init__(self, keywords: tuple[str, ...] = ("AzurPromilia", "蓝色星原"), hwnd: int | None = None):
        _enable_dpi_awareness()
        self._keywords = keywords
        self._hwnd = hwnd
        self._sct = mss.mss() if mss is not None else None

    def ensure_hwnd(self) -> int:
        if self._hwnd and ctypes.windll.user32.IsWindow(self._hwnd):
            return self._hwnd
        hwnd = find_window_by_keywords(self._keywords)
        if hwnd is None:
            raise RuntimeError(f"未找到游戏窗口（匹配关键词: {self._keywords}）")
        self._hwnd = hwnd
        return hwnd

    def client_rect(self) -> tuple[int, int, int, int]:
        hwnd = self.ensure_hwnd()
        user32 = ctypes.windll.user32
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            raise RuntimeError("无法获取游戏窗口客户区尺寸")
        pt = wintypes.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
            raise RuntimeError("无法转换游戏窗口客户区坐标")
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width <= 0 or height <= 0:
            raise RuntimeError("游戏窗口可能已最小化，无法截图")
        return pt.x, pt.y, width, height

    def capture(self) -> np.ndarray | None:
        left, top, width, height = self.client_rect()
        if self._sct is not None:
            raw = self._sct.grab({"left": left, "top": top, "width": width, "height": height})
            return np.asarray(raw)[:, :, :3].copy()
        if ImageGrab is not None:
            img = ImageGrab.grab(bbox=(left, top, left + width, top + height), all_screens=True)
            rgb = np.asarray(img)
            return rgb[:, :, ::-1].copy()
        raise RuntimeError("缺少截图依赖（Pillow 或 mss），无法截取游戏画面。")

    def focus_window(self) -> None:
        hwnd = self.ensure_hwnd()
        user32 = ctypes.windll.user32
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            time.sleep(0.15)
        if user32.GetForegroundWindow() != hwnd:
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.25)

    def click_rel(self, x: float, y: float, after_sleep: float = 0.0) -> None:
        self.focus_window()
        left, top, width, height = self.client_rect()
        abs_x = int(round(left + x * width))
        abs_y = int(round(top + y * height))
        user32 = ctypes.windll.user32
        user32.SetCursorPos(abs_x, abs_y)
        time.sleep(0.02)

        down = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=_MOUSEEVENTF_LEFTDOWN)))
        up = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=_MOUSEEVENTF_LEFTUP)))
        arr = (_INPUT * 2)(down, up)
        sent = user32.SendInput(2, arr, ctypes.sizeof(_INPUT))
        if sent != 2:
            raise RuntimeError("SendInput 发送点击失败，请确认是否以管理员权限运行。")
        if after_sleep > 0:
            time.sleep(after_sleep)

    def send_key(self, key: str, after_sleep: float = 0.0, hold_sec: float = 0.06) -> None:
        vk, scan = _KEY_MAP[key.lower()]
        self.focus_window()
        user32 = ctypes.windll.user32
        down = _INPUT(
            type=_INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=0)),
        )
        up = _INPUT(
            type=_INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=_KEYEVENTF_KEYUP)),
        )
        # 按下与抬起分开发送并保持指定时长，避免游戏按帧轮询漏掉瞬时按键
        s1 = user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_INPUT))
        time.sleep(max(0.05, hold_sec))
        s2 = user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_INPUT))
        if s1 != 1 or s2 != 1:
            raise RuntimeError(f"SendInput 发送按键 {key} 失败，请确认是否以管理员权限运行。")
        if after_sleep > 0:
            time.sleep(after_sleep)

    def scroll_rel(self, x: float, y: float, clicks: int, after_sleep: float = 0.0) -> None:
        self.focus_window()
        left, top, width, height = self.client_rect()
        abs_x = int(round(left + x * width))
        abs_y = int(round(top + y * height))
        user32 = ctypes.windll.user32
        user32.SetCursorPos(abs_x, abs_y)
        time.sleep(0.02)
        step = 1 if clicks > 0 else -1
        for _ in range(abs(clicks)):
            wheel_delta = ctypes.c_uint32(step * 120).value
            inp = _INPUT(
                type=_INPUT_MOUSE,
                union=_INPUT_UNION(mi=_MOUSEINPUT(mouseData=wheel_delta, dwFlags=_MOUSEEVENTF_WHEEL)),
            )
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
            time.sleep(0.02)
        if after_sleep > 0:
            time.sleep(after_sleep)
