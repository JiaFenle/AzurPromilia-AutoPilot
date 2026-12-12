"""Cloud integration without a live account, native windows or desktop input."""
import base64
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from skibo.cloud_game import CloudGame, CloudSource
from skibo.cloud_webview import official, viewport_layout
from skibo.engine import EngineRuntime
from skibo.manual_observation import ManualObservationService
from skibo.server.app import create_app
from src.interaction.background_runtime import install_background, close_background
from src.interaction.cloud import CloudInteraction
from src.interaction.flight import game_input_allowed
from src.map.wasd_navigation import NavigationError


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.game = CloudGame(42, Mock())
        self.web = self.game.web
        self.web.hwnd = 77
        self.web.loaded.set()
        self.web.evaluate = Mock(return_value={'state': 'login'})
        self.web.dispatch = Mock()
        self.io = CloudInteraction(self.game, lambda: True)
        self.task = NS(config={}, enabled=True, paused=False, _cloud_game=self.game, info_set=Mock(),
                       exit_event=threading.Event(), executor=NS(paused=False, exit_event=threading.Event()),
                       _capture=None, _interaction=None, get_game_hwnd=Mock(side_effect=AssertionError))

    def video(self, serial=1):
        self.web.evaluate.return_value = dict(state='ready', width=1280, height=720,
                                              rect=[100, 50, 960, 540], serial=serial, jpeg='test')
        self.game.probe()

    def ready(self):
        self.video()
        self.assertFalse(self.game.ready)
        self.video(2)
        self.assertTrue(self.game.ready)

    def test_cloud_clip_follows_outer_panel_and_letterboxing(self):
        # 1600x900 child, six black pixels above and below, 18px CSS corner.
        bounds = (0, 0, 1, 1)
        position, clip = viewport_layout(bounds, 18/1600, 1600, 912)
        self.assertEqual(position, (0, 6, 1600, 900))
        self.assertEqual(clip, (0, -6, 1601, 907, 36, 36))
        position, clip = viewport_layout(bounds, 18/1612, 1612, 900)
        self.assertEqual(position, (6, 0, 1600, 900))
        self.assertEqual(clip, (-6, 0, 1607, 901, 36, 36))
        self.assertIsNone(viewport_layout(bounds, 18/1600, 1600, 960)[1])
        self.assertIsNone(viewport_layout(bounds, 0, 1600, 900)[1])

    def test_cloud_clip_scales_with_parent_dpi(self):
        bounds = (.1, .1, .8, .8)
        self.assertEqual(viewport_layout(bounds, .01, 2000, 1125),
                         ((200, 112, 1600, 900), (0, 0, 1601, 901, 40, 40)))

    def test_only_official_cloud_navigation(self):
        self.assertTrue(official('https://azurpromilia.manjuu.com/cloudgame/'))
        for url in ('http://azurpromilia.manjuu.com/cloudgame', 'https://azurpromilia.manjuu.com/cloudgameX',
                    'https://azurpromilia.manjuu.com.example.org/cloudgame', 'file:///cloudgame'):
            self.assertFalse(official(url))

    def test_login_queue_and_lost_session_never_enable_input(self):
        for state in ('login', 'queue', 'lobby', 'blocked', 'resolution', 'unreadable'):
            self.web.evaluate.return_value = {'state': state}
            self.game.probe()
            self.assertEqual(self.game.status()['state'], state)
            self.assertFalse(self.game.gate()['resolution_ok'])
            self.assertEqual(self.game.capture_frame(), (None, None))
            self.assertFalse(self.io.send_key_down('w'))
            self.assertFalse(self.io.click(200, 300))
            with self.assertRaises(NavigationError):
                install_background(self.task)
        self.web.dispatch.assert_not_called()
        self.ready()
        self.web.evaluate.return_value = {'state': 'login'}
        self.assertFalse(self.io.send_key_down('w'))
        self.web.dispatch.assert_not_called()

    def test_bgr_capture_uses_video_stamp_once_and_stale_frames_block(self):
        self.ready()
        image = np.full((1080, 1920, 3), (40, 80, 200), dtype=np.uint8)
        self.web.evaluate.return_value['jpeg'] = base64.b64encode(cv2.imencode('.jpg', image)[1]).decode()
        frame, stamp = self.game.capture_frame()
        self.assertEqual(frame.shape, image.shape)
        np.testing.assert_allclose(frame[2, 4], image[2, 4], atol=3)
        self.assertEqual(stamp, self.game._stamp)
        self.assertEqual(self.game.capture_frame(), (None, None))
        with patch('skibo.cloud_game.time.perf_counter', return_value=stamp+2):
            self.game.probe()
            self.assertFalse(self.io.send_key_down('space'))
            self.assertEqual(self.game.status()['state'], 'waiting')

    def test_cloud_binding_owns_keys_and_never_needs_windows_foreground(self):
        self.ready()
        with patch('src.interaction.background_runtime.BackgroundInteraction', side_effect=AssertionError), \
                patch('win32gui.GetForegroundWindow', side_effect=AssertionError):
            install_background(self.task)
            self.assertTrue(game_input_allowed(self.task))
            self.assertIsInstance(self.task._capture, CloudSource)
            io = self.task._interaction
            self.assertTrue(io.send_key_down('shift'))
            self.assertTrue(io.send_key_down('w'))
            self.assertEqual(self.web.dispatch.call_args.kwargs['modifiers'], 8)
            self.assertTrue(io.mouse_down(960, 540))
            self.assertEqual(self.web.dispatch.call_args.kwargs['x'], 580)
            self.assertEqual(self.web.dispatch.call_args.kwargs['y'], 320)
            self.task.executor.paused = True
            self.assertFalse(game_input_allowed(self.task))
            self.assertFalse(io.send_key_down('a'))
            self.assertTrue(close_background(self.task))
            self.assertIsNone(self.task._interaction)
            self.assertIsNone(self.task._capture)
            self.task.executor.paused = False
            self.assertFalse(io.send_key_down('w'))
            self.assertFalse(game_input_allowed(self.task))
            types = [c.kwargs['type'] for c in self.web.dispatch.call_args_list]
            self.assertEqual(types.count('rawKeyDown'), 2)
            self.assertEqual(types.count('keyUp'), 2)
            self.assertEqual(types.count('mouseReleased'), 1)

    def test_patrol_preflight_and_frame_registry_use_the_same_cloud_source(self):
        from src.core.task_engine import TaskRunner
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask
        with TemporaryDirectory() as folder, patch('skibo.gates.game_gate', side_effect=AssertionError), \
                patch('src.tasks.onetime.special_kibo_scan_task.ScreenCapture', side_effect=AssertionError), \
                patch('src.core.task_engine.NativeInteraction', side_effect=AssertionError):
            task = SpecialKiboScanTask(data_root=Path(folder), ui_icons=False, navigation_map_name='新芽山谷')
            task.executor = TaskRunner(task)
            task._cloud_game = self.game
            self.game.probe()
            with self.assertRaisesRegex(NavigationError, '等待登录'):
                task.validate_patrol_resolution()
            self.ready()
            self.assertTrue(task.validate_patrol_resolution()['resolution_ok'])
            task.prepare_capture()
            task.enabled = True
            install_background(task)
            try:
                jpeg = cv2.imencode('.jpg', np.zeros((1080, 1920, 3), np.uint8))[1]
                self.web.evaluate.return_value['jpeg'] = base64.b64encode(jpeg).decode()
                task._patrol_preflight_resolution()
                self.assertTrue(task._patrol_resolution_checked)
                self.assertEqual(task.timestamp_for_frame(task.frame), self.game._stamp)
                task._first_check_input('测试')
                self.assertTrue(task.send_key_down('w'))
                self.assertTrue(task.send_key_up('w'))
            finally:
                self.assertTrue(close_background(task))

    def test_nested_presses_and_pause_cleanup_keep_pair_counts(self):
        from src.interaction.flight import FlightController
        self.ready()
        self.assertTrue(self.io.send_key_down('w'))
        self.assertTrue(self.io.send_key_down('W'))
        self.assertEqual(FlightController._vertical_adapter_count(self.io, 'w'), 2)
        self.assertTrue(self.io.send_key_up('w'))
        self.assertEqual(FlightController._vertical_adapter_count(self.io, 'w'), 1)
        self.assertTrue(self.io.release_all())
        self.assertEqual(FlightController._vertical_adapter_count(self.io, 'w'), 0)
        self.assertEqual([c.kwargs['type'] for c in self.web.dispatch.call_args_list], ['rawKeyDown', 'keyUp'])

    def test_failed_release_can_be_retried_after_disconnect(self):
        self.ready()
        self.assertTrue(self.io.send_key_down('w'))
        self.web.evaluate.return_value = {'state': 'login'}
        self.game.probe()
        self.web.dispatch.side_effect = TimeoutError
        self.assertFalse(self.io.release_all())
        self.web.dispatch.side_effect = None
        self.assertTrue(self.io.release_all())
        self.assertEqual(self.web.dispatch.call_args.kwargs['type'], 'keyUp')

    def test_manual_refresh_uses_cloud_and_waits_for_stream(self):
        self.task.enabled = False
        rt = EngineRuntime(Path('.'))
        rt.task, rt.runner = self.task, NS()
        service = ManualObservationService(rt)
        self.addCleanup(service.close)
        service.set_auto_refresh(True, party_keys='1,2,3')
        source = CloudSource(self.game, self.io)
        source.capture_frame = Mock(return_value=(None, None))
        with patch('skibo.persistent_scanner._tap_digit_key_win32') as native:
            self.assertTrue(service.start('felis', lambda: source, lambda _: Mock()))
            time.sleep(.15)
            self.web.dispatch.assert_not_called()
            self.ready()
            deadline = time.monotonic()+1
            while not self.web.dispatch.called and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(service.stop())
            native.assert_not_called()
            self.assertEqual(self.web.dispatch.call_args_list[0].kwargs['code'], 'Digit1')
            self.assertEqual(self.web.dispatch.call_args.kwargs['type'], 'keyUp')

    def test_api_requires_token_blocks_busy_switch_and_restores_windows(self):
        with TemporaryDirectory() as folder:
            rt = EngineRuntime(Path(folder))
            rt.task = self.task
            rt.runner = NS(stopping=False, cleanup_error=None)
            app = create_app(rt, rt.root, token='test', readonly=False)
            api = app.state.api
            api.desktop_chrome = NS(hwnd=42)
            client = TestClient(app, base_url='http://127.0.0.1')
            url = '/api/cloud-game'
            self.assertEqual(client.get(url).status_code, 401)
            self.assertEqual(client.post(url, json={'action': 'open'}).status_code, 401)
            client.headers.update({'X-Kibo-Token': 'test'})
            self.assertEqual(client.post(url, json={'action': 'open'}).status_code, 400)
            self.task.enabled = False
            with patch('skibo.cloud_game.CloudGame', return_value=self.game), patch.object(self.game, 'start'):
                self.assertTrue(client.post(url, json={'action': 'open'}).json()['active'])
                self.assertIs(rt.task._cloud_game, self.game)
                self.assertEqual(client.post(url, json=dict(action='layout', bounds=[0, 0, 2, 1])).status_code, 400)
                self.assertEqual(client.post(url, json=dict(action='layout', bounds=[0, 0, 1, 1], radius=-1)).status_code, 400)
                self.assertEqual(client.post(url, json=dict(action='layout', bounds=[0, 0, 1, 1], radius=.01)).status_code, 200)
                self.assertEqual(self.web.radius, .01)
                self.assertEqual(self.web.bounds, (0, 0, 1, 1))
                self.task.enabled = True
                with patch.object(rt, 'pause') as pause:
                    rt._cloud_lost(self.game)
                    pause.assert_called_once()
                self.assertEqual(client.post(url, json={'action': 'close'}).status_code, 400)
                self.task.enabled = False
                self.assertFalse(client.post(url, json={'action': 'close'}).json()['active'])
                self.assertIsNone(rt.task._cloud_game)
                self.assertTrue(self.web.closed.is_set())
