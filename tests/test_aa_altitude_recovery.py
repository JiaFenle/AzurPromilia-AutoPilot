"""Replay interrupted smooth flight with real runner logic and no game inputs."""
from collections import deque
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from src.autopilot.aa_runner import AAPatrolRunner, SmoothAltitudeInterrupted
from src.autopilot.brain import CRUISE, ALIGN
from src.autopilot.terrain_altitude import vertical_delta_m, vertical_seconds_for_delta
from src.interaction.flight import VerticalHoldReceipt


def flight_case(seconds=-6.59, held=5.22, reason=None):
    r = object.__new__(AAPatrolRunner)
    r.clock = NS(perf_counter=lambda: 100., monotonic=lambda: 60.)
    r.brain = NS(phase=CRUISE, cursor=11, events=[], passed=[], on_anchor=Mock())
    r.act = NS(holding=False, cancelled=lambda: False, stats={'holds': 85}, release=Mock())
    r.route = [{'point_id': f'p{i}'} for i in range(13)]
    r.route[10]['_single_vertical_action'] = 'descend-5'
    r.task = NS(_patrol_altitude_done=set(), _patrol_action_done=set(),
                _patrol_action_unknown={'descend-5'}, _patrol_world_guard=Mock(return_value=True),
                _patrol_cruise_guard=Mock(return_value=True), log_info=Mock())
    r._check_context = Mock()
    r._check_execution_active = Mock()
    r._event = Mock()
    r._terrain_alt = r.pipeline = r._deferred_takeoff_climb = None
    r._vertical_queue = deque()
    r._deferred_passes = deque([dict(cursor=10, point_id='p10', kind='arrival',
                                     has_action=True, captured_at=94.)])
    r._vertical_interrupted = False
    r.auto_report = {'route_id': 'r', 'stats': {'actions': 0}}
    r.report = {}
    r.est = NS(state=lambda t: NS(position=(0., 0.), hold_seconds=5.))
    r.guard = NS(verdict=lambda: NS(fresh=True, screen='world', flight='airborne'),
                 lenient=lambda **kw: True)
    receipt = VerticalHoldReceipt(29, 85, 'descend' if seconds < 0 else 'ascend',
        'ctrl' if seconds < 0 else 'space', abs(seconds), 51., 51.35, status='ended',
        dispatch_started_at=51., down_confirmed=True, release_confirmed=True,
        held_seconds=held, safety_reason=reason)
    r.flight = NS(ascend_key='space', descend_key='ctrl', _held_keys=set(),
                  interruption_reason=None, release_all=Mock(return_value=True),
                  reset_cancel=Mock(return_value=True), hold=Mock(return_value=True),
                  vertical_hold_snapshot=Mock(return_value=receipt))
    rec = dict(status='started', action_id='descend-5', hold_receipt={'direction_epoch': 85})
    r._vertical = dict(token=29, epoch=85, cursor=10, seconds=seconds, record=rec)
    r._straight_tick = Mock(return_value=NS(hold=True))
    r._renew_vertical_evidence = Mock()
    return r, rec


class AltitudeRecoveryTests(unittest.TestCase):
    def test_felis_renewal_stale_finishes_only_remaining_height_and_releases_waypoint(self):
        r, rec = flight_case()
        r._release(100., 'aa_renewal_stale')
        self.assertFalse(r._vertical_queue)
        self.assertIsNone(r._vertical)
        expected = vertical_seconds_for_delta(
            vertical_delta_m(-6.59, 'smooth') - vertical_delta_m(-5.22, 'smooth'), 'stop')
        r.flight.hold.assert_called_once()
        self.assertEqual(r.flight.hold.call_args.args, ('ctrl', round(abs(expected), 2)))
        self.assertEqual(rec['status'], 'completed')
        self.assertEqual(rec['smooth_held_seconds'], 5.22)
        self.assertFalse(r.task._patrol_action_unknown)
        self.assertEqual(r.task._patrol_action_done, {'descend-5'})
        self.assertEqual([p['cursor'] for p in r.brain.passed], [10])
        self.assertEqual(r.brain.phase, ALIGN)

    def test_short_remainder_closes_action_without_orphaned_unknown(self):
        r, rec = flight_case(-6.59, 6.57, 'heartbeat_deadline')
        cmd = r._poll_vertical(100., NS())
        self.assertFalse(cmd.hold)
        self.assertFalse(r.task._patrol_action_unknown)
        self.assertEqual(len(r.report['route_actions']), 1)
        self.assertFalse(r._vertical_queue)
        self.assertEqual(rec['status'], 'completed')
        r.flight.hold.assert_not_called()

    def test_lost_position_rechecks_rest_and_reanchors_before_resuming(self):
        r, rec = flight_case(-4.24, 3.484)
        r.pipeline = Mock()
        r._halt = Mock()
        r._resume = Mock()
        r._anchor = Mock()
        r._sync_brain = Mock()
        r.allow_in_place_recovery = True
        r.est.on_brake = Mock()
        r.est.hold_in_place = Mock()
        r.units = 3.2768
        r.task._first_check_input = Mock()
        order = []
        r.flight.hold.side_effect = lambda *a, **kw: order.append('adjust') or True
        r._resume.side_effect = lambda: order.append('resume')
        r._anchor.side_effect = lambda *args, **kwargs: order.append('anchor')
        def lose_fix(now):
            r._vertical_failure('native_fix_missing')
        with patch('src.autopilot.runner.AutopilotPatrolRunner._tick', side_effect=lose_fix), \
             patch('src.map.first_sighting_review.cancel_auto_move', side_effect=lambda *a, **kw: order.append('brake')), \
             patch('src.map.review_motion.wait_for_rest', side_effect=lambda *a, **kw:
                   order.append('still') or {'samples': [], 'position': None}):
            r._tick(100.)
        self.assertEqual(order, ['brake', 'still', 'anchor', 'adjust', 'resume'])
        self.assertEqual(rec['fallback_reason'], 'native_fix_missing')
        self.assertEqual(r.brain.cursor, 11)
        self.assertFalse(r.task._patrol_action_unknown)
        self.assertEqual(len(r.brain.passed), 1)

    def test_unconfirmed_stationary_input_does_not_complete_or_repeat(self):
        r, rec = flight_case()
        r.flight.hold.return_value = False
        with self.assertRaises(SmoothAltitudeInterrupted):
            r._release(100., 'aa_renewal_stale')
        self.assertEqual(rec['status'], 'interrupted')
        self.assertFalse(r.brain.passed)
        self.assertFalse(r.task._patrol_altitude_done)
        self.assertEqual(r.task._patrol_action_unknown, {'descend-5'})
        r.flight.hold.assert_called_once()

    def test_second_action_already_queued_is_not_discarded(self):
        r, first = flight_case(5.93, 3.27)
        r.route[11]['_single_vertical_action'] = 'up-next'
        r._scale_smooth_altitude_seconds = lambda seconds: seconds * .95
        second = dict(status='queued')
        r._vertical_queue.append(dict(cursor=11, seconds=3., epoch=85, record=second))
        r._deferred_passes.append(dict(cursor=11, point_id='p11', kind='arrival',
                                       has_action=True, captured_at=95.))
        r._soft_degrade_vertical('frame_stale')
        self.assertEqual([d['status'] for d in (first, second)], ['completed', 'completed'])
        self.assertEqual([p['cursor'] for p in r.brain.passed], [10, 11])
        self.assertEqual(r.flight.hold.call_count, 2)
        self.assertEqual(r.task._patrol_action_done, {'descend-5', 'up-next'})
        self.assertFalse(r.task._patrol_action_unknown)
        self.assertFalse(r._vertical_queue)

    def test_stuck_during_descent_stops_descending_and_checks_progress_on_restart(self):
        r, rec = flight_case(-5.93, .39)
        r._soft_degrade_vertical('vertical_stuck')
        r.flight.hold.assert_called_once()
        self.assertEqual(r.flight.hold.call_args.args[0], 'space')
        self.assertLessEqual(r.flight.hold.call_args.args[1], 1.)
        self.assertEqual(rec['actual_mode'], 'obstacle_clearance')
        self.assertTrue(rec['descent_cancelled'])
        self.assertEqual(r.report['route_actions'][0]['kind'], 'ascend')
        self.assertEqual(r.brain.phase, ALIGN)
        self.assertEqual(r._unstick['cursor'], 11)
        self.assertIsNone(r._unstick['started'])

    def test_blocked_release_and_focus_loss_cannot_send_recovery_inputs(self):
        for failure in ('input_guard', 'mismatched_epoch', 'unreleased'):
            with self.subTest(failure=failure):
                r, rec = flight_case(reason='input_guard' if failure == 'input_guard' else None)
                if failure == 'mismatched_epoch':
                    rec['hold_receipt']['direction_epoch'] = 999
                if failure == 'unreleased':
                    r.flight.release_all.return_value = False
                    r.flight._held_keys.add('ctrl')
                with self.assertRaises(SmoothAltitudeInterrupted):
                    r._release(100., 'aa_renewal_stale')
                r.flight.hold.assert_not_called()
                r.flight.reset_cancel.assert_not_called()
                self.assertFalse(r.brain.passed)

    def test_queued_hold_loss_and_navigation_change_realign_after_two_fixes(self):
        for reason in ('hold_not_owned', 'navigation_interrupted', 'frame_stale'):
            with self.subTest(reason=reason):
                r, rec = flight_case(5.93, 3.27)
                r.allow_in_place_recovery = True
                r.pipeline = Mock()
                r._sync_brain = Mock()
                r._halt, r._resume, r._anchor = Mock(), Mock(), Mock()
                r._raw_fixes = []
                r.est.on_brake, r.est.observe_anchor, r.est.hold_in_place = Mock(), Mock(), Mock()
                r.task._first_check_input = Mock()
                r.units = 3.2768
                if reason == 'hold_not_owned':
                    r._vertical = None
                    rec.clear()
                    rec.update(status='queued')
                    r.task._patrol_action_unknown.clear()
                    r._vertical_queue.append(dict(cursor=10, record=rec, seconds=6.3))
                    r._scale_smooth_altitude_seconds = lambda s: 5.93
                motion = dict(samples=[dict(stamp=99.5, position=(7., 4.)), dict(stamp=99.9, position=(7.1, 4.))])
                with patch('src.autopilot.runner.AutopilotPatrolRunner._tick',
                           side_effect=lambda now: r._vertical_failure(reason)), \
                     patch('src.map.first_sighting_review.cancel_auto_move', return_value='S'), \
                     patch('src.map.review_motion.wait_for_rest', return_value=motion):
                    r._tick(100.)
                r.est.observe_anchor.assert_called_once()
                r._anchor.assert_not_called()
                self.assertEqual(r.brain.phase, ALIGN)
                self.assertEqual(r.brain.cursor, 11)
                self.assertEqual(r.task._patrol_action_done, {'descend-5'})
                self.assertFalse(r._vertical_queue)
                self.assertEqual(r.flight.hold.call_args.args[0], 'space')
                self.assertEqual(rec['status'], 'completed')
                r._resume.assert_called_once()

    def test_post_release_frame_gap_resolves_finished_action_without_second_descent(self):
        r, rec = flight_case(-2.64, 2.64, 'no_post_release_frame')
        cmd = r._poll_vertical(100., NS())
        self.assertFalse(cmd.hold)
        self.assertEqual(rec['status'], 'completed')
        self.assertFalse(r.task._patrol_action_unknown)
        r.flight.hold.assert_not_called()
