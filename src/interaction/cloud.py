"""WebView2-scoped keyboard and mouse. Never inject into the Windows desktop."""
from __future__ import annotations

import threading
import time

_NAMED = {
    'space': (' ', 'Space', 32), 'ctrl': ('Control', 'ControlLeft', 17),
    'shift': ('Shift', 'ShiftLeft', 16), 'alt': ('Alt', 'AltLeft', 18),
    'esc': ('Escape', 'Escape', 27), 'enter': ('Enter', 'Enter', 13),
    'tab': ('Tab', 'Tab', 9), 'caps_lock': ('CapsLock', 'CapsLock', 20),
    'insert': ('Insert', 'Insert', 45), 'delete': ('Delete', 'Delete', 46),
    'home': ('Home', 'Home', 36), 'end': ('End', 'End', 35),
    'page_up': ('PageUp', 'PageUp', 33), 'page_down': ('PageDown', 'PageDown', 34),
    **{f'f{i}': (f'F{i}', f'F{i}', 111+i) for i in range(1, 13)},
}
_PUNCTUATION = {
    ';': ('Semicolon', 186), '=': ('Equal', 187), ',': ('Comma', 188),
    '-': ('Minus', 189), '.': ('Period', 190), '/': ('Slash', 191),
    '\x60': ('Backquote', 192), '[': ('BracketLeft', 219), '\\': ('Backslash', 220),
    ']': ('BracketRight', 221), "'": ('Quote', 222),
}
_BUTTONS = {'left': 1, 'right': 2, 'middle': 4, 'back': 8, 'forward': 16}
_SIDE = {'lbutton': 'left', 'rbutton': 'right', 'xbutton1': 'back', 'xbutton2': 'forward'}


def _key_data(key):
    if len(key) == 1 and key.isascii() and key.isalnum():
        return key, ('Key' if key.isalpha() else 'Digit') + key.upper(), ord(key.upper())
    if key in _PUNCTUATION:
        return key, *_PUNCTUATION[key]
    return _NAMED.get(key)


class CloudInteraction:
    def __init__(self, session, allowed):
        self.session = session
        self.allowed = allowed
        self._input_lock = threading.RLock()
        self._pressed_keys = {}
        self._buttons = set()
        self._point = (960, 540)
        self._rect = None
        self._error = ''

    @property
    def hwnd(self):
        return self.session.web.hwnd

    def status(self):
        return dict(transport='cloud', last_error=self._error if self.session.ready
                    else self.session.status()['message'])

    def can_input(self):
        return self.session.ready and self.allowed()

    in_foreground = activate = can_input

    def _check(self):
        if not self.can_input():
            return False
        try:
            data = self.session.probe(focus=True)
            if data and self.can_input():
                self._rect = data['rect']
                return True
        except Exception:
            self._error = '云游戏状态检查失败'
        return False

    def _send(self, method, **params):
        try:
            self.session.web.dispatch('Input.' + method, **params)
            self._error = ''
            return True
        except Exception:
            self._error = '云游戏输入未确认'
            return False

    @staticmethod
    def _modifiers(keys):
        return sum(bit for key, bit in (('alt', 1), ('ctrl', 2), ('shift', 8)) if key in keys)

    @staticmethod
    def _key_identity(key):
        key = str(key).lower()
        return {'escape': 'esc', 'lshift': 'shift', 'lctrl': 'ctrl', 'control': 'ctrl',
                'lalt': 'alt', 'return': 'enter',
                'mouse1': 'lbutton', 'mb1': 'lbutton', 'lmb': 'lbutton',
                'mouse2': 'rbutton', 'mb2': 'rbutton', 'rmb': 'rbutton',
                'mouse4': 'xbutton1', 'mb4': 'xbutton1', 'x1': 'xbutton1',
                'mouse5': 'xbutton2', 'mb5': 'xbutton2', 'x2': 'xbutton2'}.get(key, key)

    def _key(self, key, down):
        key = self._key_identity(key)
        with self._input_lock:
            count = self._pressed_keys.get(key, 0)
            if not down and not count:
                return True
            if down and count:
                if not self.can_input():
                    return False
                self._pressed_keys[key] += 1
                return True
            if not down and count > 1:
                self._pressed_keys[key] -= 1
                return True
            if key in _SIDE:
                if not self._button(*self._point, _SIDE[key], down):
                    return False
                if down:
                    self._pressed_keys[key] = 1
                else:
                    del self._pressed_keys[key]
                return True
            data = _key_data(key)
            if not data:
                self._error = '云游戏不支持该按键'
                return False
            if down and not self._check():
                return False
            name, code, vk = data
            # Track even an unconfirmed press so cleanup can issue the paired release.
            if down:
                self._pressed_keys[key] = 1
            if not self._send('dispatchKeyEvent', type='rawKeyDown' if down else 'keyUp',
                              key=name, code=code, windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk,
                              modifiers=self._modifiers(self._pressed_keys if down else self._pressed_keys.keys() - {key})):
                return False
            if not down:
                del self._pressed_keys[key]
            return True

    def send_key_down(self, key, activate=True):
        return self._key(key, True)

    def send_key_up(self, key):
        return self._key(key, False)

    def key_press(self, key, down_time=.02):
        if not self.send_key_down(key):
            return False
        try:
            time.sleep(max(0, down_time))
        finally:
            released = self.send_key_up(key)
        return released

    def _mouse(self, kind, x, y, button='none', **kwargs):
        with self._input_lock:
            release = kind == 'mouseReleased'
            if not release and (not 0 <= x < 1920 or not 0 <= y < 1080 or not self._check()):
                return False
            if not self._rect:
                return False
            left, top, w, h = self._rect
            if kind == 'mousePressed':
                self._buttons.add(button)
            held = self._buttons - {button} if release else self._buttons
            self._point = (x, y)
            if not self._send('dispatchMouseEvent', type=kind, x=left+x*w/1920, y=top+y*h/1080,
                              button=button, buttons=sum(_BUTTONS[b] for b in held),
                              modifiers=self._modifiers(self._pressed_keys), **kwargs):
                return False
            if release:
                self._buttons.discard(button)
            return True

    def _button(self, x, y, button, down):
        with self._input_lock:
            if button not in _BUTTONS:
                return False
            if down == (button in self._buttons):
                return not down
            return self._mouse('mousePressed' if down else 'mouseReleased', x, y, button, clickCount=1)

    def mouse_down(self, x, y, button='left'):
        return self._button(x, y, button, True)

    def mouse_up(self, x, y, button='left'):
        return self._button(x, y, button, False)

    def mouse_move(self, x, y):
        return self._mouse('mouseMoved', x, y, next(iter(self._buttons), 'none'))

    def scroll(self, x, y, delta):
        return self._mouse('mouseWheel', x, y, deltaX=0, deltaY=-delta)

    def click(self, x, y, delay=.05, button='left'):
        if not self.mouse_move(x, y) or not self.mouse_down(x, y, button):
            return False
        try:
            time.sleep(max(0, delay))
        finally:
            released = self.mouse_up(x, y, button)
        return released

    def relative(self, dx, dy, steps, delay):
        # Relative camera deltas have no CDP mouse-event field. Deliver them to
        # the game surface without moving the Windows pointer or changing its speed.
        steps = max(1, int(steps))
        for i in range(steps):
            x = round(dx*(i+1)/steps) - round(dx*i/steps)
            y = round(dy*(i+1)/steps) - round(dy*i/steps)
            if not x and not y:
                continue
            with self._input_lock:
                if not self._check():
                    return False
                script = """((dx,dy) => {
                  const host = document.getElementById('gameVideo');
                  const target = document.pointerLockElement || document.elementFromPoint(innerWidth/2,innerHeight/2);
                  if (!host || !host.contains(target)) return false;
                  target.dispatchEvent(new MouseEvent('mousemove', {bubbles:true, cancelable:true,
                    clientX:innerWidth/2, clientY:innerHeight/2, movementX:dx, movementY:dy}));
                  return true;
                })"""
                if not self.session.web.evaluate(f'{script}({x},{y})'):
                    return False
            if delay and i < steps-1:
                time.sleep(delay)
        return True

    def park_map_cursor(self, hwnd, frame_shape, allowed):
        previous = self._point
        target = (40, 540)
        if hwnd == self.hwnd and allowed() and self.mouse_move(*target):
            return previous, target
        return None

    def release_all(self):
        with self._input_lock:
            if self.session.web.closed.is_set():
                self._pressed_keys.clear()
                self._buttons.clear()
            for key in list(self._pressed_keys):
                self._pressed_keys[key] = 1
                self.send_key_up(key)
            for button in list(self._buttons):
                self.mouse_up(*self._point, button)
            return not (self._pressed_keys or self._buttons)
