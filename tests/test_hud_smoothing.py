"""HUD透明边缘/可读字号与隐藏确认；不操作游戏或真实输入。"""
from dataclasses import replace
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from skibo import patrol_hud
from skibo.hud_model import HudState, HUD_WIDTH, HUD_HEIGHT, project_snapshot
from skibo.hud_render import FONT_SIZES, METRIC_TEXT_LEFT, render_hud


class HudSmoothingTests(unittest.TestCase):
    def test_alpha_edges_have_partial_coverage_and_text_is_larger(self):
        image = render_hud(HudState())
        self.assertEqual(image.size, (HUD_WIDTH, HUD_HEIGHT))
        alpha = image.getchannel('A')
        self.assertEqual(alpha.getpixel((0, 0)), 0)
        self.assertTrue(any(0 < alpha.getpixel((x, y)) < 240 for y in range(12) for x in range(12)))
        self.assertEqual(alpha.getpixel((140, 70)), 232)
        self.assertGreaterEqual(FONT_SIZES['small'], 12)
        self.assertGreaterEqual(FONT_SIZES['metric'], 17)

    def test_light_dark_error_and_long_name_remain_fixed_size(self):
        for theme in ('light', 'dark'):
            state = replace(HudState(), theme=theme, palette='neutral',
                            route_name='很长的航线名称需要省略而不是撑大窗口', info='起飞被中断：具体原因')
            self.assertEqual(render_hud(state).size, (HUD_WIDTH, HUD_HEIGHT))

    def test_metric_rows_are_text_only_and_left_aligned(self):
        state = project_snapshot({'running': True, 'patrol': {
            'route_id': '125', 'route_name': '临风驿道', 'points': [[0, 0], [100, 100]],
            'position': [30, 20], 'cursor': 0, 'remaining_routes': 8, 'total_routes': 9,
            'passed_waypoints': 1, 'total_waypoints': 9, 'task_eta_seconds': 2040}})
        image = render_hud(state)
        pixels = image.load()

        def ink(x0, x1, y0, y1):
            found = [(x, y) for y in range(y0, y1) for x in range(x0, x1)
                     if pixels[x, y][3] > 128 and sum(pixels[x, y][:3]) / 3 > 55]
            xs, ys = zip(*found)
            return min(xs), min(ys), max(xs), max(ys)

        for center in (65, 91, 117):
            left, top, _, bottom = ink(174, 270, center-12, center+12)
            self.assertIn(left, range(METRIC_TEXT_LEFT, METRIC_TEXT_LEFT+3))
            self.assertLessEqual(abs((top+bottom)/2-center), 1)

    def test_suspend_waits_for_actual_hide_and_nested_scope(self):
        token = object()
        with patrol_hud._rect_lock:
            patrol_hud._active_rects[token] = 123, (0, 0, 280, 140)
        def hide():
            self.assertTrue(patrol_hud._is_suspended(123))
            with patrol_hud._rect_lock:
                patrol_hud._active_rects.pop(token, None)
        with patch.object(patrol_hud.time, 'sleep', side_effect=lambda _: hide()):
            with patrol_hud.suspend_for_input(123):
                self.assertIsNone(patrol_hud.active_client_rect(123))
                with patrol_hud.suspend_for_input(123):
                    self.assertTrue(patrol_hud._is_suspended(123))
                self.assertTrue(patrol_hud._is_suspended(123))
        self.assertFalse(patrol_hud._is_suspended(123))

    def test_failed_hide_keeps_exclusion_and_does_not_enter_input_scope(self):
        token = object()
        with patrol_hud._rect_lock:
            patrol_hud._active_rects[token] = 456, (0, 0, 280, 140)
        try:
            with self.assertRaisesRegex(RuntimeError, '隐藏未确认'):
                with patrol_hud.suspend_for_input(456, timeout=0):
                    self.fail('不得进入输入阶段')
            self.assertIsNotNone(patrol_hud.active_client_rect(456))
            self.assertFalse(patrol_hud._is_suspended(456))
        finally:
            with patrol_hud._rect_lock:
                patrol_hud._active_rects.pop(token, None)

class TakeoffDiagnosticsTests(unittest.TestCase):
    def make_task(self):
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask
        task = SpecialKiboScanTask.__new__(SpecialKiboScanTask)
        task.config = {}
        task._first_report = {}
        task._patrol_active_route_id = '110'
        task._patrol_flight_state = Mock()
        task._patrol_world_guard = Mock()
        task._flight = Mock(interruption_reason=None)
        return task

    def test_before_takeoff_rejection_never_attempts_input_or_reads_receipt(self):
        from src.map.wasd_navigation import NavigationError
        task = self.make_task()
        original = NavigationError('焦点/输入门控拒绝')
        task._patrol_flight_state.side_effect = original
        with self.assertRaises(NavigationError) as raised:
            task._patrol_takeoff()
        self.assertIs(raised.exception, original)
        task._patrol_flight_state.assert_called_once_with('before_takeoff')
        task._flight.takeoff.assert_not_called()
        task._flight.hold_snapshot.assert_not_called()
        task._flight.ascend.assert_not_called()
        attempt, = task._first_report['takeoff_attempts']
        self.assertEqual(attempt['error_stage'], 'before_takeoff')
        self.assertIsNone(attempt['input_skipped'])
        self.assertEqual(attempt['flight_evidence_indices'], [])
        self.assertNotIn('takeoff_input', task._first_report)

    def test_takeoff_failure_preserves_hold_reason_without_retry(self):
        from dataclasses import asdict
        from src.interaction.flight import HoldReceipt
        from src.map.wasd_navigation import NavigationError
        task = self.make_task()
        task._patrol_flight_state.return_value = False
        task._flight.takeoff.return_value = False
        task._flight.interruption_reason = '屏幕门控拒绝'
        receipt = HoldReceipt(key='space', requested=.05, pressed_at=None, released_at=None,
                              release_confirmed=True, reason='屏幕门控拒绝', held_seconds=0.)
        task._flight.hold_snapshot.return_value = receipt
        with self.assertRaisesRegex(NavigationError, '起飞被中断：屏幕门控拒绝'):
            task._patrol_takeoff()
        task._patrol_flight_state.assert_called_once_with('before_takeoff')
        task._flight.takeoff.assert_called_once_with(screen_guard=task._patrol_world_guard)
        task._flight.hold_snapshot.assert_called_once_with()
        task._flight.ascend.assert_not_called()
        attempt, = task._first_report['takeoff_attempts']
        self.assertEqual(attempt['error_stage'], 'takeoff_input')
        self.assertIs(attempt['input_skipped'], False)
        self.assertEqual(task._first_report['takeoff_input'][attempt['input_receipt_index']]['hold'],
                         asdict(receipt))

    def test_airborne_skips_only_takeoff_input_and_preserves_ascent_order(self):
        from unittest.mock import call
        task = self.make_task()
        timeline = Mock()
        timeline.attach_mock(task._patrol_flight_state, 'hud')
        timeline.attach_mock(task._flight, 'flight')
        task._patrol_flight_state.return_value = True
        task._patrol_takeoff(7.)
        self.assertEqual(timeline.mock_calls, [call.hud('before_takeoff'),
            call.flight.ascend(7., screen_guard=task._patrol_world_guard), call.hud('after_takeoff')])
        attempt, = task._first_report['takeoff_attempts']
        self.assertIs(attempt['input_skipped'], True)
        self.assertIs(attempt['after_airborne'], True)
        self.assertIsNone(attempt['input_receipt_index'])
        self.assertNotIn('error_stage', attempt)
        self.assertNotIn('takeoff_input', task._first_report)

    def test_dispatched_but_hud_absent_records_original_receipt_and_source_frames(self):
        from pathlib import Path
        from unittest.mock import call
        import numpy as np
        from src.core.capture import FrameMetadata
        from src.interaction.flight import HoldReceipt
        from src.map.wasd_navigation import NavigationError
        from src.tasks.onetime import special_kibo_scan_task as module
        task = self.make_task()
        del task._patrol_flight_state  # 只模拟捕获、界面和写图；执行原有飞行 HUD 检测。
        task._first_out = Path('.')
        task._patrol_budget = Mock()
        task._diagnostic_images_enabled = lambda: True
        before, after1, after2 = (np.zeros((1080, 1920, 3), dtype=np.uint8) for _ in range(3))
        task._first_fresh_frame = Mock(side_effect=[(before, 100.), (after1, 101.), (after2, 101.5)])
        task.metadata_for_frame = Mock(side_effect=[FrameMetadata(100., 10), FrameMetadata(101., 11), FrameMetadata(101.5, 12)])
        task._diagnostic_screen = Mock(return_value='world')
        task._flight.takeoff.return_value = True
        task._flight.hold_snapshot.return_value = HoldReceipt(key='space', requested=.05,
            pressed_at=100.1, released_at=100.15, release_confirmed=True, reason='completed', held_seconds=.05)
        with patch.object(module, 'write_image', return_value=True) as write, \
                patch.object(module.time, 'sleep') as sleep_mock, \
                patch.object(module.time, 'perf_counter', side_effect=[100.2, 101.3, 101.7]):
            with self.assertRaisesRegex(NavigationError, '未检测到飞行标识'):
                task._patrol_takeoff()
        sleep_mock.assert_called_once()
        task._flight.takeoff.assert_called_once_with(screen_guard=task._patrol_world_guard)
        task._flight.hold_snapshot.assert_called_once_with()
        task._flight.ascend.assert_not_called()
        self.assertEqual(task._first_fresh_frame.call_args_list, [call(), call(), call()])
        self.assertEqual(write.call_count, 3)
        for got, expected in zip(task.metadata_for_frame.call_args_list, (before, after1, after2)):
            self.assertIs(got.args[0], expected)
        attempt, = task._first_report['takeoff_attempts']
        self.assertEqual(attempt['route_id'], '110')
        self.assertEqual(attempt['error_stage'], 'after_takeoff')
        self.assertIs(attempt['after_airborne'], False)
        self.assertIs(attempt['after_airborne_retried'], True)
        self.assertIsNotNone(task._first_report['takeoff_input'][attempt['input_receipt_index']]['hold']['pressed_at'])
        evidence = [task._first_report['flight_evidence'][i] for i in attempt['flight_evidence_indices']]
        self.assertEqual([(e['label'], e['capture_timestamp'], e['frame_sequence'], e['screen'],
                           e['status'], e['hud_gate_accepted']) for e in evidence],
                         [('before_takeoff', 100., 10, 'world', 'ground', True),
                          ('after_takeoff', 101., 11, 'world', 'ground', True),
                          ('after_takeoff_retry', 101.5, 12, 'world', 'ground', True)])

    def test_takeoff_after_retry_recovers_from_fade_in(self):
        from unittest.mock import call
        from src.tasks.onetime import special_kibo_scan_task as module
        task = self.make_task()
        task._flight.takeoff.return_value = True
        task._patrol_flight_state = Mock(side_effect=[False, False, True])
        with patch.object(module.time, 'sleep') as sleep_mock:
            task._patrol_takeoff()
        sleep_mock.assert_called_once()
        self.assertEqual(task._patrol_flight_state.call_args_list,
                         [call('before_takeoff'), call('after_takeoff'), call('after_takeoff_retry')])
        attempt, = task._first_report['takeoff_attempts']
        self.assertIs(attempt['after_airborne'], True)
        self.assertIs(attempt['after_airborne_retried'], True)

    def test_stale_hud_frame_is_rejected_without_additional_capture(self):
        from pathlib import Path
        import numpy as np
        from src.core.capture import FrameMetadata
        from src.map.wasd_navigation import NavigationError
        from src.tasks.onetime import special_kibo_scan_task as module
        task = self.make_task()
        del task._patrol_flight_state
        task._first_out = Path('.')
        task._patrol_budget = Mock()
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task._first_fresh_frame = Mock(return_value=(frame, 100.))
        task.metadata_for_frame = Mock(return_value=FrameMetadata(99., 9))  # 不借用其它帧编号。
        task._diagnostic_screen = Mock(return_value='world')
        with patch.object(module, 'write_image', return_value=True), \
                patch.object(module.time, 'perf_counter', return_value=100.8):
            with self.assertRaisesRegex(NavigationError, '没有新鲜'):
                task._patrol_takeoff()
        task._first_fresh_frame.assert_called_once_with()
        task._flight.takeoff.assert_not_called()
        attempt, = task._first_report['takeoff_attempts']
        self.assertEqual(attempt['error_stage'], 'before_takeoff')
        frame_evidence, = task._first_report['flight_evidence']
        self.assertIsNone(frame_evidence['frame_sequence'])
        self.assertAlmostEqual(frame_evidence['frame_age_seconds'], .8)
        self.assertIs(frame_evidence['hud_gate_accepted'], False)


if __name__ == '__main__':
    unittest.main()
