"""输入交互基类。

职责：面向游戏窗口的**底层输入通道**——鼠标消息（PostMessage 后台点击）、
键盘（前台原生主机或 pynput）、以及大地图的光标停放。

坐标系约定：``click`` / ``mouse_*`` 收到的 x/y 均为**游戏客户区像素**。
键盘输入依赖窗口处于前台；``send_key_down(activate=True)`` 会先尝试把窗口
置前，失败即返回 False（不静默发送）。
"""

from __future__ import annotations

import threading
import time
from typing import Any

import win32api
import win32con
import win32gui
from pynput.keyboard import Controller, Key, KeyCode

from src.core.game_window import find_game_hwnd
from src.core.logger import Logger
from src.interaction.native_input import NativeLiveKeyboard

logger = Logger.get_logger(__name__)

# pynput 已提供的键名直接查属性；只保留调用方使用的语义差异。
_KEY_NAMES = {"escape": "esc", "pageup": "page_up", "pagedown": "page_down"}


def convert_key(key: Any) -> Any:
    """原生键对象直通；字符串按 pynput 属性及左右修饰键规则解析。"""
    if isinstance(key, (Key, KeyCode)):
        return key
    name = str(key).lower()
    name = _KEY_NAMES.get(name, name)
    if name[:1] in ("l", "r") and name[1:] in ("shift", "ctrl", "alt"):
        name = f"{name[1:]}_{name[0]}"
    return getattr(Key, name, name)


class _HwndWindowStub:
    """兼容旧接口：承载当前目标窗口句柄。"""

    def __init__(self, hwnd: int = 0):
        self.hwnd = hwnd


class NativeInteraction:
    """游戏窗口消息与前台键盘交互层。"""

    def __init__(self, hwnd: int | None = None, *, keyboard=None):
        self._hwnd = hwnd or 0
        self.hwnd_window = _HwndWindowStub(self._hwnd)
        self.keyboard = keyboard if keyboard is not None else Controller()
        self._live = NativeLiveKeyboard() if keyboard is None else None
        self._input_lock = threading.RLock()
        self._pressed_buttons = {}
        self._pressed_keys: dict[str, int] = {}
        self._pressed_objects: dict[str, Any] = {}

    # ── 窗口 ─────────────────────────────────────────────

    @property
    def hwnd(self) -> int:
        """目标窗口句柄；失效或未设置时重新按配置查找。"""
        if not self._hwnd or not win32gui.IsWindow(self._hwnd):
            self._hwnd = find_game_hwnd() or 0
            self.hwnd_window.hwnd = self._hwnd
        return self._hwnd

    def in_foreground(self) -> bool:
        """目标窗口是否在前台。"""
        target = self.hwnd
        return bool(target) and win32gui.GetForegroundWindow() == target

    def activate(self) -> bool:
        """尝试把目标窗口置前；返回是否确认成功。"""
        from src.interaction.mouse import active_and_send_mouse_delta

        target = self.hwnd
        if not target:
            return False
        if win32gui.GetForegroundWindow() == target:
            return True
        return bool(active_and_send_mouse_delta(target, only_activate=True))

    # ── 鼠标（PostMessage）───────────────────────────────

    def post(self, msg: int, wparam: int = 0, lparam: int = 0) -> bool:
        """向目标窗口 PostMessage。"""
        target = self.hwnd
        if not target:
            return False
        try:
            win32gui.PostMessage(target, msg, wparam, lparam)
            return True
        except Exception as e:
            logger.debug("PostMessage 失败: %s", e)
            return False

    @staticmethod
    def _make_lparam(x: int, y: int) -> int:
        return (int(y) << 16) | (int(x) & 0xFFFF)

    def click(self, x: int, y: int, delay: float = 0.05) -> bool:
        """后台点击指定客户区像素位置。"""
        if not self.mouse_down(x, y):
            return False
        try:
            if delay > 0:
                time.sleep(delay)
        finally:
            released = self.mouse_up(x, y)
        return released

    @staticmethod
    def _button_messages(button):
        messages = {
            "left": (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON),
            "right": (win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.MK_RBUTTON),
            "middle": (win32con.WM_MBUTTONDOWN, win32con.WM_MBUTTONUP, win32con.MK_MBUTTON),
        }
        if button not in messages:
            raise ValueError(f"未知的鼠标按键：{button}")
        return messages[button]

    def mouse_down(self, x: int, y: int, button: str = "left") -> bool:
        from src.interaction.input_regions import hud_path_blocked

        msg, _, wparam = self._button_messages(button)
        with self._input_lock:
            if hud_path_blocked(self.hwnd, (x, y)):
                return False
            if self.post(msg, wparam, self._make_lparam(x, y)):
                self._pressed_buttons[button] = (x, y)
                return True
            return False

    def mouse_up(self, x: int, y: int, button: str = "left") -> bool:
        _, msg, _ = self._button_messages(button)
        with self._input_lock:
            if self.post(msg, 0, self._make_lparam(x, y)):
                self._pressed_buttons.pop(button, None)
                return True
            return False

    def mouse_move(self, x: int, y: int) -> bool:
        from src.interaction.input_regions import hud_path_blocked

        with self._input_lock:
            wparam = 0
            if self._pressed_buttons:
                hwnd = self.hwnd
                for button, previous in self._pressed_buttons.items():
                    if hud_path_blocked(hwnd, previous, (x, y)):
                        return False
                    wparam |= self._button_messages(button)[2]
            if not self.post(win32con.WM_MOUSEMOVE, wparam, self._make_lparam(x, y)):
                return False
            # 下一段从实际提交的位置开始；拒绝或提交失败不改变释放位置。
            for button in self._pressed_buttons:
                self._pressed_buttons[button] = (x, y)
            return True

    def scroll(self, x: int, y: int, delta: int) -> bool:
        """滚轮滚动（delta: 正向前，负向后）；HUD 覆盖目标时不提交。"""
        from src.interaction.input_regions import hud_path_blocked

        with self._input_lock:
            if hud_path_blocked(self.hwnd, (x, y)):
                return False
            wparam = (int(delta) & 0xFFFF) << 16
            return self.post(win32con.WM_MOUSEWHEEL, wparam, self._make_lparam(x, y))

    # ── 前台键盘和鼠标键（左/右/侧键） ─────────────────────

    _MOUSE_XBUTTON_DATA = {"xbutton1": 0x0001, "xbutton2": 0x0002}
    _MOUSEEVENTF_XDOWN = 0x0080
    _MOUSEEVENTF_XUP = 0x0100
    # 鼠标按键 -> (down_flag, up_flag, dwData)
    _MOUSE_BUTTON_EVENTS = {
        "lbutton": (0x0002, 0x0004, 0),
        "rbutton": (0x0008, 0x0010, 0),
        "xbutton1": (0x0080, 0x0100, 0x0001),
        "xbutton2": (0x0080, 0x0100, 0x0002),
    }

    @classmethod
    def _mouse_xbutton(cls, key: Any) -> str | None:
        if not isinstance(key, str):
            return None
        low = key.strip().lower()
        if low in cls._MOUSE_BUTTON_EVENTS:
            return low
        if low in ("mouse1", "mb1", "lmb", "mouse_left", "left_click"):
            return "lbutton"
        if low in ("mouse2", "mb2", "rmb", "mouse_right", "right_click"):
            return "rbutton"
        if low in ("mouse4", "mb4", "x1"):
            return "xbutton1"
        if low in ("mouse5", "mb5", "x2"):
            return "xbutton2"
        return None

    @staticmethod
    def _key_identity(key: Any) -> str:
        """按键身份归一：esc 与 escape 视为同一个键；鼠标侧键归一为 xbutton1/xbutton2。"""
        xb = NativeInteraction._mouse_xbutton(key)
        if xb is not None:
            return xb
        converted = convert_key(key)
        character = getattr(converted, "char", None)
        return str(character if character is not None else converted).lower()

    @staticmethod
    def _virtual_key(key):
        if isinstance(key, Key):
            return key.value.vk
        if isinstance(key, KeyCode):
            if key.vk is not None:
                return key.vk
            key = key.char
        if isinstance(key, str) and len(key) == 1:
            if key.isascii() and key.isalnum():
                return ord(key.upper())
            code = win32api.VkKeyScan(key)
            if 0 <= code < 255:
                return code
        return None

    def prepare_keyboard(self):
        if self._live is None:
            return
        with self._input_lock:
            if not self._hwnd or not win32gui.IsWindow(self._hwnd):
                self._hwnd = find_game_hwnd(timeout=0) or 0
                self.hwnd_window.hwnd = self._hwnd
            if self._live.hwnd != self._hwnd:
                if self._live.hwnd:
                    self.close()
                if self._hwnd:
                    self._live.start(self._hwnd)

    def send_key_down(self, key: Any, activate: bool = True, *, ttl_ms: int = 1000) -> bool:
        if activate and not self.in_foreground() and not self.activate():
            logger.warning("按键按下被拒绝：窗口未能置前 key=%s", key)
            return False
        xb = self._mouse_xbutton(key)
        identity = self._key_identity(key)
        with self._input_lock:
            pressed_obj = xb or convert_key(key)
            if self._live:
                self.prepare_keyboard()
                if xb is None and self._live.active:
                    pressed_obj = self._virtual_key(pressed_obj) or pressed_obj
                if not self._hwnd or win32gui.GetForegroundWindow() != self._hwnd:
                    return False
            if identity in self._pressed_objects:
                pressed_obj = self._pressed_objects[identity]
            self._pressed_keys[identity] = self._pressed_keys.get(identity, 0) + 1
            self._pressed_objects[identity] = pressed_obj
            try:
                if isinstance(pressed_obj, int):
                    if self._pressed_keys[identity] > 1:
                        return True
                    sent = self._live.send(f'HOLD\t{pressed_obj}\t{max(1, int(ttl_ms))}')
                elif xb is not None:
                    down_flag, _, dw_data = self._MOUSE_BUTTON_EVENTS[xb]
                    sent = win32api.mouse_event(down_flag, 0, 0, dw_data, 0)
                else:
                    sent = self.keyboard.press(pressed_obj)
                if sent is not False:
                    return True
            except Exception as e:
                logger.warning("按键按下失败 key=%s: %s", key, e)
            self.send_key_up(key)
            return False

    def renew_key(self, key: Any, ttl_ms: int = 1000) -> bool:
        with self._input_lock:
            pressed_obj = self._pressed_objects.get(self._key_identity(key))
            if isinstance(pressed_obj, int):
                return self._live.send(f'HOLD\t{pressed_obj}\t{max(1, int(ttl_ms))}')
            return pressed_obj is not None

    def send_key_up(self, key: Any) -> bool:
        """松开按键；只释放确实按下过的键（配对保护）。"""
        identity = self._key_identity(key)
        with self._input_lock:
            if identity not in self._pressed_keys:
                return True
            pressed_obj = self._pressed_objects[identity]
            self._pressed_keys[identity] -= 1
            if not self._pressed_keys[identity]:
                del self._pressed_keys[identity]
                del self._pressed_objects[identity]
            if isinstance(pressed_obj, int):
                return identity in self._pressed_keys or self._live.send(f'UP\t{pressed_obj}')
            for _ in range(4):
                try:
                    if identity in self._MOUSE_BUTTON_EVENTS:
                        _, up_flag, dw_data = self._MOUSE_BUTTON_EVENTS[identity]
                        sent = win32api.mouse_event(up_flag, 0, 0, dw_data, 0)
                    else:
                        sent = self.keyboard.release(pressed_obj)
                    if sent is not False:
                        return True
                except Exception:
                    continue
            logger.warning("按键松开未确认 key=%s", key)
            return False

    def release_all(self) -> bool:
        """先通知实时主机释放，再逐一处理其他通道持有的键。"""
        with self._input_lock:
            ok = True
            if self._live and self._live.active:
                ok = self._live.send('RELEASE_ALL')
            for identity, count in tuple(self._pressed_keys.items()):
                key = self._pressed_objects[identity]
                if isinstance(key, int):
                    del self._pressed_keys[identity]
                    del self._pressed_objects[identity]
                    continue
                for _ in range(count):
                    if not self.send_key_up(key):
                        ok = False
            for button, (x, y) in tuple(self._pressed_buttons.items()):
                if not self.mouse_up(x, y, button):
                    ok = False
            return ok

    def close(self) -> bool:
        with self._input_lock:
            try:
                return self.release_all()
            finally:
                if self._live:
                    self._live.close()

    def key_press(self, key: Any, down_time: float = 0.02, *, activate: bool = True) -> bool:
        """单击一次（按下 → 短暂停顿 → 松开）。"""
        if not self.send_key_down(key, activate=activate, ttl_ms=round(down_time * 1000)):
            return False
        try:
            if down_time > 0:
                time.sleep(down_time)
        finally:
            released = self.send_key_up(key)
        return released

    # ── 大地图光标停放 ───────────────────────────────────

    def park_map_cursor(self, hwnd: int, frame_shape, allowed):
        """把物理光标停到大地图左侧（防悬停误触地图元素）。

        调用方必须已确认处于大地图；本方法绝不激活窗口。窗口不符 / 未获授权 /
        客户区尺寸与帧尺寸不一致时返回 None——不做任何猜测性缩放补偿，
        也不在失焦后恢复光标（避免误移镜头或其他应用的光标）。

        Returns:
            ``(原光标位置, 停放位置)``；不满足条件时 None。
        """
        if hwnd != self.hwnd or not allowed() or win32gui.GetForegroundWindow() != hwnd:
            return None
        from src.interaction.mouse import physical_dpi_context
        with physical_dpi_context():
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            cw, ch = right - left, bottom - top
            if cw <= 80 or ch <= 80:
                return None
            original = win32api.GetCursorPos()
            park_x = max(8, min(40, cw // 20))
            park_y = max(8, ch // 2)
            parked = win32gui.ClientToScreen(hwnd, (park_x, park_y))
            if not allowed() or win32gui.GetForegroundWindow() != hwnd:
                return None
            try:
                win32api.SetCursorPos(parked)
            except Exception:
                return None
            return original, parked
