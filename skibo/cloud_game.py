"""Session state and video-only capture for the official cloud client."""
from __future__ import annotations

import base64
import threading
import time

import cv2
import numpy as np

from skibo.cloud_webview import CloudWebView

# Only return fixed states, video geometry and (on demand) a video frame.
# Never capture the page, login form, cookies or other WebView content.
_PROBE = r"""((capture, focus) => {
  const host = document.getElementById('gameVideo');
  const video = host?.tagName === 'VIDEO' ? host : (host?.querySelector('video') || document.querySelector('video'));
  const canvasEl = document.getElementById('WelinkGameVideo')
    || (host?.tagName === 'CANVAS' ? host : host?.querySelector('canvas'))
    || [...document.querySelectorAll('canvas')].find(c => c.width >= 1280 && c.height >= 720)
    || null;
  const media = video || canvasEl;
  const container = host || media?.parentElement || null;
  const inert = !!(container && container.closest('[inert]'));
  const isVideo = media?.tagName === 'VIDEO';
  const isCanvas = media?.tagName === 'CANVAS';
  const playing = !!(media && !inert && (
    (isVideo && media.readyState >= 2 && !media.paused && !media.ended)
    || (isCanvas && media.width > 0 && media.height > 0)
  ));
  const vw = isVideo ? (media.videoWidth || 0) : (isCanvas ? (media.width || 0) : 0);
  const vh = isVideo ? (media.videoHeight || 0) : (isCanvas ? (media.height || 0) : 0);
  const r = media ? media.getBoundingClientRect() : {left:0, top:0, width:0, height:0};
  const hitEl = (r.width > 0 && r.height > 0) ? document.elementFromPoint(r.left + r.width/2, r.top + r.height/2) : null;
  const hitInHost = !!(hitEl && container && (container.contains(hitEl) || hitEl === media));
  if (playing) {
    if (vw < 1280 || vh < 720 || Math.abs(vw/vh - 16/9) > .025)
      return {state:'resolution', width:vw, height:vh};
    if (hitInHost) {
      if (focus) {
        if (container) {
          if (container.tabIndex < 0) container.tabIndex = -1;
          if (!container.contains(document.activeElement)) container.focus({preventScroll:true});
        }
        if (media && isCanvas && document.activeElement !== media) {
          if (media.tabIndex < 0) media.tabIndex = -1;
          media.focus({preventScroll:true});
        }
      }
      const scale = Math.min(r.width/vw, r.height/vh);
      const result = {state:'ready', width:vw, height:vh,
        rect:[r.left+(r.width-vw*scale)/2, r.top+(r.height-vh*scale)/2, vw*scale, vh*scale],
        serial: isVideo
          ? (media.getVideoPlaybackQuality?.().totalVideoFrames || media.currentTime)
          : performance.now()};
      if (capture) {
        try {
          let canvas = window.__apapCapCanvas;
          if (!canvas) {
            canvas = window.__apapCapCanvas = document.createElement('canvas');
            canvas.width = 1920;
            canvas.height = 1080;
          }
          canvas.getContext('2d', {alpha:false}).drawImage(media, 0, 0, 1920, 1080);
          result.jpeg = canvas.toDataURL('image/jpeg', .82).split(',')[1];
        } catch { return {state:'unreadable'}; }
      }
      return result;
    }
  }
  const text = document.body?.innerText || '';
  if (/(^|\n)\s*(登录|登 录|密码登录|验证码登录|扫码登录)\s*(\n|$)|登录失效|请重新登录/.test(text)
      || [...document.querySelectorAll('input[type=password], input[autocomplete=one-time-code]')]
          .some(el => el.getClientRects().length))
    return {state:'login'};
  if (/取消排队|排队中|最小化排队|进入游戏/.test(text)) return {state:'queue'};
  if (/开始游戏|时长不足/.test(text)) return {state:'lobby'};
  if (!playing) return {state:(host || media) ? 'waiting' : 'loading'};
  return {state:'blocked'};
})"""
MESSAGES = {
    'loading': '正在加载云游戏，请在网页中登录',
    'login': '等待登录，请在云游戏网页中完成登录',
    'lobby': '请在网页中点击开始游戏，进入游戏世界',
    'queue': '正在排队，请留意网页中的进入游戏提示',
    'waiting': '等待云游戏画面，请检查连接或重新登录',
    'blocked': '请在云游戏网页中处理弹窗',
    'resolution': '请将云游戏画质设为 16:9，至少 1280×720',
    'unreadable': '无法读取云游戏视频，请重新连接',
    'failed': '云游戏网页加载失败，请重新打开',
    'ready': '云游戏已连接',
}


class CloudGame:
    def __init__(self, parent, on_lost):
        self.web = CloudWebView(parent)
        self._on_lost = on_lost
        self._lock = threading.Lock()
        self._state = 'loading'
        self._size = (0, 0)
        self._serial = None
        self._verified = False
        self._stamp = 0.
        self._last_frame = None
        self._rect = None
        self._last_probe_ts = 0.
        self._last_capture_ts = 0.
        self._monitor = threading.Thread(target=self._watch, name='cloud-state', daemon=True)

    def start(self):
        self.web.thread.start()
        self._monitor.start()

    def close(self):
        self.web.close()

    @property
    def ready(self):
        return (self._state == 'ready' and self.web.loaded.is_set()
                and not self.web.closed.is_set() and time.perf_counter() - self._stamp < 1.5)

    def status(self):
        state = self._state
        if self.web.failed or self.web.closed.is_set():
            state = 'failed'
        elif state == 'ready' and not self.ready:
            state = 'waiting'
        return dict(active=True, state=state, ready=state == 'ready', message=MESSAGES[state],
                    width=self._size[0], height=self._size[1])

    def gate(self):
        status = self.status()
        return dict(hwnd=self.web.hwnd, connected=status['ready'], resolution_ok=status['ready'],
                    title='云·蓝色星原', width=status['width'], height=status['height'],
                    is_native_1080p=self._size == (1920, 1080), reason=status['message'])

    def _watch(self):
        focused = False
        was_ready = False
        login_prompted = False
        while not self.web.closed.wait(.35):
            if self.web.loaded.is_set():
                try:
                    if not focused:
                        self.web.dispatch('Emulation.setFocusEmulationEnabled', enabled=True)
                        focused = True
                    if time.perf_counter() - self._last_probe_ts >= 0.35:
                        self.probe()
                except Exception:
                    self._state = 'failed'
            else:
                focused = False
            ready = self.ready
            if self._state == 'login' and not login_prompted:
                self.web.notify_login()
                login_prompted = True
            elif ready:
                login_prompted = False
            if was_ready and not ready:
                self._on_lost(self)
            was_ready = ready
        if was_ready:
            self._on_lost(self)

    def probe(self, capture=False, *, focus=False):
        with self._lock:
            stamp = time.perf_counter()
            self._last_probe_ts = stamp
            # Confirm canvas access at least once before sending any input.
            args = f"({str(capture or not self._verified).lower()},{str(focus).lower()})"
            result = self.web.evaluate(_PROBE + args) or {}
            state = result.get('state', 'failed')
            self._size = result.get('width', 0), result.get('height', 0)
            if state == 'ready':
                self._rect = result.get('rect') or self._rect
                if not self._verified:
                    self._verified = bool(result.get('jpeg'))
                if result['serial'] != self._serial:
                    if self._serial is not None:
                        self._stamp = stamp
                    self._serial = result['serial']
                if not self._verified:
                    state = 'unreadable'
                elif not self._stamp or time.perf_counter() - self._stamp >= 1.5:
                    state = 'waiting'
                result['stamp'] = self._stamp
            else:
                self._serial = self._last_frame = None
                self._rect = None
                self._stamp = 0.
                self._verified = False
            self._state = state
            return result if self.ready else None

    def capture_frame(self):
        if not self.ready:
            return None, None
        now = time.perf_counter()
        if now - self._last_capture_ts < 0.06:
            return None, None
        self._last_capture_ts = now
        rect = self._rect
        if not rect:
            data = self.probe(False)
            rect = data.get('rect') if data else None
        if rect and len(rect) == 4 and rect[2] > 0 and rect[3] > 0:
            try:
                x, y, w, h = rect
                shot = self.web.dispatch(
                    'Page.captureScreenshot',
                    format='jpeg',
                    quality=82,
                    fromSurface=True,
                    clip={'x': float(x), 'y': float(y), 'width': float(w), 'height': float(h), 'scale': 1},
                )
                b64 = shot.get('data') if isinstance(shot, dict) else None
                if b64:
                    raw = np.frombuffer(base64.b64decode(b64), np.uint8)
                    frame = cv2.imdecode(raw, cv2.IMREAD_COLOR)
                    if frame is not None and self.ready:
                        if frame.shape[:2] != (1080, 1920):
                            frame = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_LINEAR)
                        return frame, time.perf_counter()
            except Exception:
                pass
        data = self.probe(True)
        if not data or data['serial'] == self._last_frame:
            return None, None
        self._last_frame = data['serial']
        raw = np.frombuffer(base64.b64decode(data['jpeg']), np.uint8)
        frame = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if frame is None or frame.shape != (1080, 1920, 3) or not self.ready:
            return None, None
        return frame, data['stamp']


class CloudSource:
    """FrameSource for idle observation. Only the session owner can close WebView2."""
    def __init__(self, session, interaction):
        self.session = session
        self.interaction = interaction

    def foreground(self):
        return (self.session.web.hwnd, 0) if self.session.ready else None

    @property
    def invalid(self):
        return not self.session.ready

    @property
    def stage(self):
        return self.session.status()['message']

    def frame(self, binding):
        if not binding or binding != self.foreground():
            return None, None
        return self.capture_frame()

    def capture_frame(self):
        try:
            return self.session.capture_frame()
        except Exception:
            return None, None

    def status(self):
        return dict(active='云游戏视频流', last_error=None if self.session.ready else self.stage)

    def tap_digit(self, key):
        return self.interaction.key_press(str(key), .06)

    def close(self):
        return self.interaction.release_all()
