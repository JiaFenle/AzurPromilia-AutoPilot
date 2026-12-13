"""游戏切到后台时自动静音（Windows Core Audio / WASAPI，零新增依赖）。

职责：
  * 仅作用于目标游戏进程 PID（复用 ``src.core.game_window.DEFAULT_WINDOW_CONFIG``），
    不影响系统其他应用及 APAP 自身提示音。
  * 只恢复由本服务主动静音的进程，尊重用户在系统音量合成器中的手动静音。
  * 所有 COM / WASAPI 调用严格限定在单一后台守护线程内，避免跨线程套间问题；
    关闭开关或退出程序时自动恢复游戏声音。
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import sys
import threading
import time
from typing import Callable, Protocol

from src.core.game_window import DEFAULT_WINDOW_CONFIG

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class GameFocusSnapshot:
    game_pids: frozenset[int]
    foreground_is_game: bool


class AudioBackend(Protocol):
    def initialize(self) -> None: ...
    def uninitialize(self) -> None: ...
    def get_default_endpoint_id(self) -> str | None: ...
    def get_mute(self, pid: int) -> bool | None: ...
    def set_mute(self, pid: int, muted: bool) -> bool: ...


class WindowProbe(Protocol):
    def inspect(self, exclude_hwnds: frozenset[int] = frozenset()) -> GameFocusSnapshot: ...


def _normalized_exes(window_config: dict | None = None) -> frozenset[str]:
    raw = (window_config or {}).get('exe') or DEFAULT_WINDOW_CONFIG['exe']
    items = (raw,) if isinstance(raw, str) else raw or ()
    return frozenset(str(item).casefold() for item in items if item)


class Win32GameWindowProbe:
    """轻量检测游戏进程列表及当前前台窗口是否属于游戏。"""

    def __init__(self, window_config: dict | None = None):
        self._executables = _normalized_exes(window_config)

    def inspect(self, exclude_hwnds: frozenset[int] = frozenset()) -> GameFocusSnapshot:
        if sys.platform != 'win32' or not self._executables:
            return GameFocusSnapshot(frozenset(), False)
        import psutil
        import pywintypes
        import win32gui
        import win32process

        game_pids: set[int] = set()
        for proc in psutil.process_iter(('pid', 'name')):
            try:
                name = proc.info.get('name')
                pid = proc.info.get('pid')
                if pid and name and name.casefold() in self._executables:
                    game_pids.add(int(pid))
            except (psutil.Error, OSError):
                continue

        if not game_pids:
            return GameFocusSnapshot(frozenset(), False)

        foreground_is_game = False
        try:
            fg_hwnd = win32gui.GetForegroundWindow()
            if fg_hwnd:
                if fg_hwnd in exclude_hwnds:
                    foreground_is_game = True
                else:
                    _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
                    foreground_is_game = int(fg_pid) in game_pids
        except (pywintypes.error, OSError):
            foreground_is_game = False

        return GameFocusSnapshot(frozenset(game_pids), foreground_is_game)


def _define_wasapi_interfaces():
    """延迟定义最小化 WASAPI COM 接口，仅在 Windows 实机线程内加载。"""
    import ctypes
    from ctypes import HRESULT, POINTER, c_float, c_int, c_uint, c_void_p, c_wchar_p
    from comtypes import COMMETHOD, GUID, IUnknown

    CLSID_MMDeviceEnumerator = GUID('{BCDE0395-E52F-467C-8E3D-C4579291692E}')
    CLSCTX_ALL = 23
    E_RENDER = 0
    E_CONSOLE = 0
    E_MULTIMEDIA = 1

    class ISimpleAudioVolume(IUnknown):
        _iid_ = GUID('{87CE5498-68D6-44E5-9215-6DA47EF883D8}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'SetMasterVolume', (['in'], c_float, 'fLevel'), (['in'], c_void_p, 'EventContext')),
            COMMETHOD([], HRESULT, 'GetMasterVolume', (['out'], POINTER(c_float), 'pfLevel')),
            COMMETHOD([], HRESULT, 'SetMute', (['in'], c_int, 'bMute'), (['in'], c_void_p, 'EventContext')),
            COMMETHOD([], HRESULT, 'GetMute', (['out'], POINTER(c_int), 'pbMute')),
        ]

    class IAudioSessionControl(IUnknown):
        _iid_ = GUID('{F4B1A599-7266-4319-A8CA-E70ACB11E8CD}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'GetState', (['out'], POINTER(c_int), 'pRetVal')),
            COMMETHOD([], HRESULT, 'GetDisplayName', (['out'], POINTER(c_wchar_p), 'pRetVal')),
            COMMETHOD([], HRESULT, 'SetDisplayName', (['in'], c_wchar_p, 'Value'), (['in'], c_void_p, 'EventContext')),
            COMMETHOD([], HRESULT, 'GetIconPath', (['out'], POINTER(c_wchar_p), 'pRetVal')),
            COMMETHOD([], HRESULT, 'SetIconPath', (['in'], c_wchar_p, 'Value'), (['in'], c_void_p, 'EventContext')),
            COMMETHOD([], HRESULT, 'GetGroupingParam', (['out'], c_void_p, 'pRetVal')),
            COMMETHOD([], HRESULT, 'SetGroupingParam', (['in'], c_void_p, 'Override'), (['in'], c_void_p, 'EventContext')),
            COMMETHOD([], HRESULT, 'RegisterAudioSessionNotification', (['in'], c_void_p, 'NewNotifications')),
            COMMETHOD([], HRESULT, 'UnregisterAudioSessionNotification', (['in'], c_void_p, 'NewNotifications')),
        ]

    class IAudioSessionControl2(IAudioSessionControl):
        _iid_ = GUID('{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'GetSessionIdentifier', (['out'], POINTER(c_wchar_p), 'pRetVal')),
            COMMETHOD([], HRESULT, 'GetSessionInstanceIdentifier', (['out'], POINTER(c_wchar_p), 'pRetVal')),
            COMMETHOD([], HRESULT, 'GetProcessId', (['out'], POINTER(c_uint), 'pRetVal')),
            COMMETHOD([], HRESULT, 'IsSystemSoundsSession'),
            COMMETHOD([], HRESULT, 'SetDuckingPreference', (['in'], c_int, 'optOut')),
        ]

    class IAudioSessionEnumerator(IUnknown):
        _iid_ = GUID('{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'GetCount', (['out'], POINTER(c_int), 'SessionCount')),
            COMMETHOD([], HRESULT, 'GetSession', (['in'], c_int, 'SessionCount'),
                      (['out'], POINTER(POINTER(IAudioSessionControl)), 'Session')),
        ]

    class IAudioSessionManager(IUnknown):
        _iid_ = GUID('{BFA971F1-4D5E-40BB-935E-967039BFBEE4}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'GetAudioSessionControl', (['in'], c_void_p, 'AudioSessionGuid'),
                      (['in'], c_uint, 'StreamFlags'), (['out'], POINTER(POINTER(IAudioSessionControl)), 'SessionControl')),
            COMMETHOD([], HRESULT, 'GetSimpleAudioVolume', (['in'], c_void_p, 'AudioSessionGuid'),
                      (['in'], c_uint, 'StreamFlags'), (['out'], POINTER(POINTER(ISimpleAudioVolume)), 'AudioVolume')),
        ]

    class IAudioSessionManager2(IAudioSessionManager):
        _iid_ = GUID('{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'GetSessionEnumerator',
                      (['out'], POINTER(POINTER(IAudioSessionEnumerator)), 'SessionEnum')),
            COMMETHOD([], HRESULT, 'RegisterSessionNotification', (['in'], c_void_p, 'SessionNotification')),
            COMMETHOD([], HRESULT, 'UnregisterSessionNotification', (['in'], c_void_p, 'SessionNotification')),
            COMMETHOD([], HRESULT, 'RegisterDuckNotification', (['in'], c_wchar_p, 'SessionID'),
                      (['in'], c_void_p, 'duckNotification')),
            COMMETHOD([], HRESULT, 'UnregisterDuckNotification', (['in'], c_void_p, 'duckNotification')),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID('{D666063F-1587-4E43-81F1-B948E807363F}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'Activate', (['in'], POINTER(GUID), 'iid'), (['in'], c_uint, 'dwClsCtx'),
                      (['in'], c_void_p, 'pActivationParams'), (['out'], POINTER(POINTER(IUnknown)), 'ppInterface')),
            COMMETHOD([], HRESULT, 'OpenPropertyStore', (['in'], c_uint, 'stgmAccess'),
                      (['out'], POINTER(c_void_p), 'ppProperties')),
            COMMETHOD([], HRESULT, 'GetId', (['out'], POINTER(c_wchar_p), 'ppstrId')),
            COMMETHOD([], HRESULT, 'GetState', (['out'], POINTER(c_uint), 'pdwState')),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID('{A95664D2-9614-4F35-A746-DE8DB63617E6}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'EnumAudioEndpoints', (['in'], c_int, 'dataFlow'),
                      (['in'], c_uint, 'dwStateMask'), (['out'], POINTER(c_void_p), 'ppDevices')),
            COMMETHOD([], HRESULT, 'GetDefaultAudioEndpoint', (['in'], c_int, 'dataFlow'),
                      (['in'], c_int, 'role'), (['out'], POINTER(POINTER(IMMDevice)), 'ppEndpoint')),
            COMMETHOD([], HRESULT, 'GetDevice', (['in'], c_wchar_p, 'pwstrId'),
                      (['out'], POINTER(POINTER(IMMDevice)), 'ppDevice')),
            COMMETHOD([], HRESULT, 'RegisterEndpointNotificationCallback', (['in'], c_void_p, 'pClient')),
            COMMETHOD([], HRESULT, 'UnregisterEndpointNotificationCallback', (['in'], c_void_p, 'pClient')),
        ]

    return {
        'CLSID_MMDeviceEnumerator': CLSID_MMDeviceEnumerator,
        'CLSCTX_ALL': CLSCTX_ALL,
        'E_RENDER': E_RENDER,
        'E_CONSOLE': E_CONSOLE,
        'E_MULTIMEDIA': E_MULTIMEDIA,
        'IMMDeviceEnumerator': IMMDeviceEnumerator,
        'IAudioSessionManager2': IAudioSessionManager2,
        'IAudioSessionControl2': IAudioSessionControl2,
        'ISimpleAudioVolume': ISimpleAudioVolume,
        'byref': ctypes.byref,
    }


class WasapiProcessAudioBackend:
    """基于 comtypes + WASAPI 的按进程静音控制器。"""

    def __init__(self):
        self._com_initialized = False
        self._iface = None

    def initialize(self) -> None:
        if sys.platform != 'win32':
            return
        import comtypes
        comtypes.CoInitialize()
        self._com_initialized = True
        self._iface = _define_wasapi_interfaces()

    def uninitialize(self) -> None:
        if self._com_initialized:
            import comtypes
            try:
                comtypes.CoUninitialize()
            finally:
                self._com_initialized = False
                self._iface = None

    def _get_default_device(self):
        if not self._iface:
            return None
        import comtypes
        enumerator = comtypes.CoCreateInstance(
            self._iface['CLSID_MMDeviceEnumerator'],
            interface=self._iface['IMMDeviceEnumerator'],
            clsctx=self._iface['CLSCTX_ALL'],
        )
        try:
            return enumerator.GetDefaultAudioEndpoint(self._iface['E_RENDER'], self._iface['E_MULTIMEDIA'])
        except Exception:
            return enumerator.GetDefaultAudioEndpoint(self._iface['E_RENDER'], self._iface['E_CONSOLE'])

    def get_default_endpoint_id(self) -> str | None:
        try:
            device = self._get_default_device()
            if not device:
                return None
            return str(device.GetId() or '')
        except Exception:
            return None

    def _iter_pid_volumes(self, pid: int):
        if not self._iface:
            return []
        device = self._get_default_device()
        if not device:
            return []
        mgr_iid = self._iface['IAudioSessionManager2']._iid_
        raw_mgr = device.Activate(self._iface['byref'](mgr_iid), self._iface['CLSCTX_ALL'], None)
        mgr = raw_mgr.QueryInterface(self._iface['IAudioSessionManager2'])
        enum = mgr.GetSessionEnumerator()
        count = enum.GetCount()
        volumes = []
        for idx in range(count):
            try:
                ctrl = enum.GetSession(idx)
                ctrl2 = ctrl.QueryInterface(self._iface['IAudioSessionControl2'])
                if int(ctrl2.GetProcessId()) == pid:
                    volumes.append(ctrl.QueryInterface(self._iface['ISimpleAudioVolume']))
            except Exception:
                continue
        return volumes

    def get_mute(self, pid: int) -> bool | None:
        try:
            volumes = self._iter_pid_volumes(pid)
            if not volumes:
                return None
            return all(bool(vol.GetMute()) for vol in volumes)
        except Exception:
            log.debug('WASAPI get_mute failed for pid=%s', pid, exc_info=True)
            return None

    def set_mute(self, pid: int, muted: bool) -> bool:
        try:
            volumes = self._iter_pid_volumes(pid)
            if not volumes:
                return False
            flag = 1 if muted else 0
            ok = False
            for vol in volumes:
                vol.SetMute(flag, None)
                ok = True
            return ok
        except Exception:
            log.debug('WASAPI set_mute(%s) failed for pid=%s', muted, pid, exc_info=True)
            return False


class BackgroundAutoMuteService:
    """后台自动静音常驻服务：游戏失去前台焦点时静音，切回前台/关闭开关/退出时恢复。"""

    def __init__(
        self,
        *,
        enabled: bool = False,
        window_config: dict | None = None,
        poll_interval: float = 0.25,
        background_grace_sec: float = 0.3,
        audio_backend: AudioBackend | None = None,
        window_probe: WindowProbe | None = None,
        exclude_hwnds_provider: Callable[[], frozenset[int]] | None = None,
    ):
        self._lock = threading.RLock()
        self._enabled = bool(enabled)
        self._poll_interval = max(0.05, float(poll_interval))
        self._background_grace_sec = max(0.0, float(background_grace_sec))
        self._audio = audio_backend if audio_backend is not None else WasapiProcessAudioBackend()
        self._probe = window_probe if window_probe is not None else Win32GameWindowProbe(window_config)
        self._exclude_hwnds_provider = exclude_hwnds_provider
        self._muted_by_us: set[int] = set()
        self._background_since: float | None = None
        self._last_endpoint_id: str | None = None
        self._stopped = threading.Event()
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def muted_pids(self) -> frozenset[int]:
        with self._lock:
            return frozenset(self._muted_by_us)

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)
        self._wake.set()

    def start(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._stopped.clear()
            self._wake.clear()
            self._worker = threading.Thread(
                target=self._run_loop,
                name='background-auto-mute',
                daemon=True,
            )
            self._worker.start()

    def close(self) -> None:
        self._stopped.set()
        self._wake.set()
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(3.0)

    def _restore_all(self) -> None:
        if not self._muted_by_us:
            return
        for pid in tuple(self._muted_by_us):
            try:
                self._audio.set_mute(pid, False)
            except Exception:
                log.debug('Failed to restore mute for pid=%s', pid, exc_info=True)
            finally:
                self._muted_by_us.discard(pid)

    def step(self, now: float | None = None) -> None:
        """执行单次前后台状态检查与静音同步（可由测试直接调用）。"""
        ts = time.monotonic() if now is None else now
        with self._lock:
            enabled = self._enabled

        if not enabled:
            self._background_since = None
            self._restore_all()
            return

        exclude_hwnds: frozenset[int] = frozenset()
        if self._exclude_hwnds_provider is not None:
            try:
                exclude_hwnds = frozenset(h for h in self._exclude_hwnds_provider() if h)
            except Exception:
                exclude_hwnds = frozenset()

        snapshot = self._probe.inspect(exclude_hwnds=exclude_hwnds)
        game_pids = snapshot.game_pids

        # 清理已退出的游戏进程 PID，避免残留。
        self._muted_by_us.intersection_update(game_pids)

        if not game_pids:
            self._background_since = None
            return

        if snapshot.foreground_is_game:
            self._background_since = None
            self._restore_all()
            return

        # 游戏在后台：先过短暂防抖，再按需静音。
        if self._background_since is None:
            self._background_since = ts
        if ts - self._background_since < self._background_grace_sec:
            return

        # 若默认音频输出设备发生切换（如插拔耳机），对我们静音中的 PID 重新应用静音。
        endpoint_id = self._audio.get_default_endpoint_id()
        endpoint_changed = (
            endpoint_id is not None
            and self._last_endpoint_id is not None
            and endpoint_id != self._last_endpoint_id
        )
        if endpoint_id is not None:
            self._last_endpoint_id = endpoint_id

        for pid in game_pids:
            if pid in self._muted_by_us:
                if endpoint_changed:
                    self._audio.set_mute(pid, True)
                continue
            current_mute = self._audio.get_mute(pid)
            if current_mute is None:
                # 游戏音频会话尚未建立，下一轮重试。
                continue
            if current_mute:
                # 用户此前已手动静音，不接管该 PID。
                continue
            if self._audio.set_mute(pid, True):
                self._muted_by_us.add(pid)

    def _run_loop(self) -> None:
        try:
            self._audio.initialize()
        except Exception:
            log.warning('Background auto-mute audio backend init failed', exc_info=True)
            return

        try:
            while not self._stopped.is_set():
                try:
                    self.step()
                except Exception:
                    log.warning('Background auto-mute tick failed', exc_info=True)
                self._wake.wait(self._poll_interval)
                self._wake.clear()
        finally:
            try:
                self._restore_all()
            finally:
                try:
                    self._audio.uninitialize()
                except Exception:
                    log.debug('Background auto-mute audio uninitialize failed', exc_info=True)
