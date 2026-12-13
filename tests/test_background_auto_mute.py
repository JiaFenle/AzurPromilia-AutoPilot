"""后台自动静音服务的纯离线单元测试；不触碰真实音频设备或游戏窗口。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from fastapi import HTTPException
try:
    from fastapi.testclient import TestClient
except RuntimeError:
    TestClient = None

from skibo.background_auto_mute import BackgroundAutoMuteService, GameFocusSnapshot
from skibo.server.api import Api
from skibo.server.app import create_app
from skibo.server.mock_runtime import MockRuntime
from skibo.ui_preferences import PreferencesError, UiPreferences


class _FakeAudioBackend:
    def __init__(self, initial_mute: dict[int, bool] | None = None, endpoint_id: str = 'dev-1'):
        self.initialized = False
        self.uninitialized = False
        self.endpoint_id = endpoint_id
        self.mute_state: dict[int, bool] = dict(initial_mute or {})
        self.calls: list[tuple[str, int, bool | None]] = []

    def initialize(self) -> None:
        self.initialized = True

    def uninitialize(self) -> None:
        self.uninitialized = True

    def get_default_endpoint_id(self) -> str | None:
        return self.endpoint_id

    def get_mute(self, pid: int) -> bool | None:
        self.calls.append(('get', pid, None))
        return self.mute_state.get(pid)

    def set_mute(self, pid: int, muted: bool) -> bool:
        self.calls.append(('set', pid, muted))
        if pid not in self.mute_state:
            return False
        self.mute_state[pid] = muted
        return True


class _FakeWindowProbe:
    def __init__(self, snapshot: GameFocusSnapshot | None = None):
        self.snapshot = snapshot or GameFocusSnapshot(frozenset(), False)
        self.last_exclude_hwnds: frozenset[int] = frozenset()

    def inspect(self, exclude_hwnds: frozenset[int] = frozenset()) -> GameFocusSnapshot:
        self.last_exclude_hwnds = exclude_hwnds
        return self.snapshot


class BackgroundAutoMuteServiceTests(unittest.TestCase):
    def test_mutes_after_grace_and_restores_immediately_on_foreground(self):
        audio = _FakeAudioBackend({1001: False})
        probe = _FakeWindowProbe(GameFocusSnapshot(frozenset({1001}), False))
        svc = BackgroundAutoMuteService(
            enabled=True,
            background_grace_sec=0.3,
            audio_backend=audio,
            window_probe=probe,
        )

        # 防抖期内不静音
        svc.step(now=10.0)
        svc.step(now=10.2)
        self.assertFalse(audio.mute_state[1001])
        self.assertEqual(svc.muted_pids, frozenset())

        # 超过防抖期后自动静音
        svc.step(now=10.35)
        self.assertTrue(audio.mute_state[1001])
        self.assertEqual(svc.muted_pids, frozenset({1001}))

        # 切回前台立刻恢复
        probe.snapshot = GameFocusSnapshot(frozenset({1001}), True)
        svc.step(now=10.4)
        self.assertFalse(audio.mute_state[1001])
        self.assertEqual(svc.muted_pids, frozenset())

    def test_respects_user_manual_mute(self):
        audio = _FakeAudioBackend({2002: True})
        probe = _FakeWindowProbe(GameFocusSnapshot(frozenset({2002}), False))
        svc = BackgroundAutoMuteService(
            enabled=True,
            background_grace_sec=0.0,
            audio_backend=audio,
            window_probe=probe,
        )

        svc.step(now=1.0)
        # 用户原本已手动静音：不接管该 PID
        self.assertEqual(svc.muted_pids, frozenset())
        self.assertTrue(audio.mute_state[2002])

        # 切回前台时不能把用户手动静音取消掉
        probe.snapshot = GameFocusSnapshot(frozenset({2002}), True)
        svc.step(now=2.0)
        self.assertTrue(audio.mute_state[2002])

    def test_disabling_restores_muted_process(self):
        audio = _FakeAudioBackend({3003: False})
        probe = _FakeWindowProbe(GameFocusSnapshot(frozenset({3003}), False))
        svc = BackgroundAutoMuteService(
            enabled=True,
            background_grace_sec=0.0,
            audio_backend=audio,
            window_probe=probe,
        )

        svc.step(now=1.0)
        self.assertTrue(audio.mute_state[3003])

        svc.set_enabled(False)
        svc.step(now=2.0)
        self.assertFalse(audio.mute_state[3003])
        self.assertEqual(svc.muted_pids, frozenset())

    def test_endpoint_change_reapplies_mute_for_background_game(self):
        audio = _FakeAudioBackend({4004: False}, endpoint_id='speakers')
        probe = _FakeWindowProbe(GameFocusSnapshot(frozenset({4004}), False))
        svc = BackgroundAutoMuteService(
            enabled=True,
            background_grace_sec=0.0,
            audio_backend=audio,
            window_probe=probe,
        )

        svc.step(now=1.0)
        self.assertTrue(audio.mute_state[4004])

        # 模拟切换默认音频设备（如插拔耳机），新设备上游戏会话默认非静音
        audio.endpoint_id = 'headphones'
        audio.mute_state[4004] = False
        svc.step(now=2.0)
        self.assertTrue(audio.mute_state[4004])

    def test_worker_thread_initializes_and_restores_on_close(self):
        audio = _FakeAudioBackend({5005: False})
        probe = _FakeWindowProbe(GameFocusSnapshot(frozenset({5005}), False))
        svc = BackgroundAutoMuteService(
            enabled=True,
            poll_interval=0.05,
            background_grace_sec=0.0,
            audio_backend=audio,
            window_probe=probe,
            exclude_hwnds_provider=lambda: frozenset({999}),
        )

        svc.start()
        try:
            # 等待工作线程至少执行一轮静音
            for _ in range(40):
                if audio.mute_state[5005]:
                    break
                import time
                time.sleep(0.02)
            self.assertTrue(audio.initialized)
            self.assertTrue(audio.mute_state[5005])
            self.assertEqual(probe.last_exclude_hwnds, frozenset({999}))
        finally:
            svc.close()

        self.assertTrue(audio.uninitialized)
        self.assertFalse(audio.mute_state[5005])
        self.assertEqual(svc.muted_pids, frozenset())

    def test_exited_game_pid_is_pruned(self):
        audio = _FakeAudioBackend({6006: False})
        probe = _FakeWindowProbe(GameFocusSnapshot(frozenset({6006}), False))
        svc = BackgroundAutoMuteService(
            enabled=True,
            background_grace_sec=0.0,
            audio_backend=audio,
            window_probe=probe,
        )
        svc.step(now=1.0)
        self.assertEqual(svc.muted_pids, frozenset({6006}))

        probe.snapshot = GameFocusSnapshot(frozenset(), False)
        svc.step(now=2.0)
        self.assertEqual(svc.muted_pids, frozenset())


class BackgroundAutoMutePreferencesAndApiTests(unittest.TestCase):
    def test_ui_preferences_defaults_validates_and_persists(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = UiPreferences(root)
            self.assertFalse(store.read()['background_auto_mute'])

            updated = store.patch({'background_auto_mute': True})
            self.assertTrue(updated['background_auto_mute'])
            self.assertTrue(UiPreferences(root).read()['background_auto_mute'])

            for bad in ('true', 1, None, []):
                with self.subTest(bad=bad), self.assertRaises(PreferencesError):
                    store.patch({'background_auto_mute': bad})

    def test_api_propagates_preference_to_service(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = MockRuntime(root)
            api = Api(runtime, root, readonly=False)
            fake_service = Mock()
            api.set_background_auto_mute(fake_service)
            try:
                res = api.set_ui_preferences({'background_auto_mute': True})
                self.assertTrue(res['ok'])
                self.assertTrue(res['preferences']['background_auto_mute'])
                fake_service.set_enabled.assert_called_with(True)

                res_off = api.set_ui_preferences({'background_auto_mute': False})
                self.assertTrue(res_off['ok'])
                self.assertFalse(res_off['preferences']['background_auto_mute'])
                fake_service.set_enabled.assert_called_with(False)
            finally:
                runtime.shutdown()

    def test_http_route_enforces_token_when_testclient_available(self):
        if TestClient is None:
            self.skipTest('httpx/TestClient 未在当前环境安装')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = MockRuntime(root)
            token = 'test-mute-token'
            app = create_app(runtime, root, token=token, readonly=False)
            fake_service = Mock()
            app.state.api.set_background_auto_mute(fake_service)

            try:
                with TestClient(app, base_url='http://127.0.0.1') as client:
                    unauth = client.post('/api/ui-preferences', json={'background_auto_mute': True})
                    self.assertEqual(unauth.status_code, 403)

                    headers = {'X-Kibo-Token': token}
                    resp = client.post('/api/ui-preferences', json={'background_auto_mute': True}, headers=headers)
                    self.assertEqual(resp.status_code, 200)
                    self.assertTrue(resp.json()['preferences']['background_auto_mute'])
                    fake_service.set_enabled.assert_called_with(True)
            finally:
                runtime.shutdown()


if __name__ == '__main__':
    unittest.main()
