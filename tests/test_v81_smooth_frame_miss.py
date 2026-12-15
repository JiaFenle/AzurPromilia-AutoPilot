import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from src.autopilot.aa_runner import AAPatrolRunner, SmoothAltitudeInterrupted
from src.map.wasd_navigation import NavigationError
from src.autopilot.brain import CRUISE, Command


class _FakeClock:
    def __init__(self, now=100.0):
        self.now = now

    def perf_counter(self):
        return self.now

    def monotonic(self):
        return self.now


class TestV81SmoothFrameMiss(unittest.TestCase):
    def _make_runner(self, *, active=True, last_frame_age=0.07, path_block=None):
        r = object.__new__(AAPatrolRunner)
        r.clock = _FakeClock(100.0)
        r.units = 1.0
        r.brain = SimpleNamespace(phase=CRUISE, cursor=5)
        r.act = SimpleNamespace(
            holding=True,
            cancelled=lambda: False,
            stats={'holds': 15},
            release=Mock(),
        )
        r.guard = SimpleNamespace(verdict=lambda: SimpleNamespace(stamp=99.95), fresh_positive=lambda: False)
        r._vertical_screen_guard = lambda: True
        r._vertical_path_block = Mock(return_value=path_block)
        r._straight_tick = lambda now, st: Command(hold=True, yaw_pixels=0, reason='straight')
        r._control_frame_stamp = None
        r._frame_stamp = 100.0 - last_frame_age
        r._tick_arrow = None
        r._blind = None
        r._vertical_queue = []
        r._deferred_passes = []
        r._vertical_interrupted = None
        r._vertical = {
            'token': 3,
            'epoch': 15,
            'cursor': 4,
            'seconds': -14.0,
            'pause': None,
            'last_arrow': (99.85, 46.5),
            'evidence_until': 101.10,
            'release_seen_at': None,
            'record': {'status': 'started', 'hold_receipt': {'direction_epoch': 15}},
        }
        receipt = SimpleNamespace(
            action_token=3,
            direction_epoch=15,
            status='active' if active else 'ended',
            down_confirmed=True,
            vertical_owned=active,
            release_confirmed=not active,
            reason='active' if active else 'deadline_expired',
            safety_reason=None,
            deadline=102.0 if active else 99.95,
            released_at=None if active else 99.95,
            held_seconds=2.0 if active else 14.0,
            late_seconds=0.0,
            post_guarded=True,
        )
        r.flight = SimpleNamespace(
            release_all=Mock(),
            vertical_hold_snapshot=lambda token: receipt,
            VERTICAL_POST_SECONDS=1.5,
            _held_keys=set(),
            interruption_reason=None,
        )

        def fail(reason):
            raise SmoothAltitudeInterrupted(f'平滑升降：{reason}', reason=reason, dispatched=True, release_confirmed=True)

        r._vertical_failure = fail
        st = SimpleNamespace(
            holding=True,
            last_fix_at=99.9,
            position_sigma=1.8,
            arrow_sigma=2.0,
            arrow_captured_at=99.85,
            arrow_heading=46.5,
        )
        return r, st

    def test_single_transient_frame_miss_coasts_without_false_abort(self):
        r, st = self._make_runner(active=True, last_frame_age=0.07)
        old_until = r._vertical['evidence_until']
        cmd = r._poll_vertical(100.0, st)
        self.assertIsNotNone(cmd)
        self.assertEqual(cmd.reason, 'vertical_frame_miss_wait')
        self.assertTrue(cmd.continue_only)
        self.assertEqual(cmd.yaw_pixels, 0)
        self.assertEqual(r._vertical['evidence_until'], old_until)
        r._vertical_path_block.assert_called_once()
        # _actuate accepts vertical_frame_miss_wait cleanly without dispatching yaw/renew
        r._actuate(100.0, st, cmd)

    def test_sustained_frame_miss_past_fresh_window_still_aborts_frame_stale(self):
        r, st = self._make_runner(active=True, last_frame_age=0.90)
        with self.assertRaises(SmoothAltitudeInterrupted) as ctx:
            r._poll_vertical(100.0, st)
        self.assertEqual(ctx.exception.reason, 'hold_not_owned')

    def test_transient_frame_miss_still_enforces_path_block_safety(self):
        r, st = self._make_runner(active=True, last_frame_age=0.07, path_block='vertical_envelope')
        with self.assertRaises(SmoothAltitudeInterrupted) as ctx:
            r._poll_vertical(100.0, st)
        self.assertEqual(ctx.exception.reason, 'vertical_envelope')

    def test_post_release_transient_frame_miss_waits_for_fresh_frame(self):
        r, st = self._make_runner(active=False, last_frame_age=0.07)
        cmd = r._poll_vertical(100.0, st)
        self.assertIsNotNone(cmd)
        self.assertEqual(cmd.reason, 'vertical_frame_miss_wait')
        self.assertTrue(cmd.continue_only)

    def _make_fallback_runner(self, *, verdicts, held_seconds=1.0, keys_stuck=False):
        r = object.__new__(AAPatrolRunner)
        clock = _FakeClock(100.0)
        clock.sleep = lambda dt: setattr(clock, 'now', clock.now + dt)
        r.clock = clock
        r.units = 1.0
        r.brain = SimpleNamespace(phase=CRUISE, cursor=5)
        r.act = SimpleNamespace(
            holding=False,
            cancelled=lambda: False,
            stats={'holds': 15},
            release=Mock(),
        )
        verdict_iter = iter(verdicts)
        last_v = [verdicts[-1]]
        def _verdict():
            try:
                last_v[0] = next(verdict_iter)
            except StopIteration:
                pass
            return last_v[0]
        r.guard = SimpleNamespace(verdict=_verdict, lenient=lambda slack=0.6: False)
        r._check_context = Mock()
        r._collect = Mock()
        r._exit_brake = Mock()
        r._event = Mock()
        r._publish_deferred_passes = Mock()
        r._terrain_alt = None
        r._vertical_queue = []
        r._deferred_takeoff_climb = None
        r._vertical_interrupted = False
        r.pipeline = None
        r.route = [{'point_id': f'p{i}'} for i in range(6)]
        r.auto_report = {'route_id': 'r1', 'stats': {'actions': 0}}
        r.report = {'altitude_actions': []}
        r.task = SimpleNamespace(
            _patrol_altitude_done=set(),
            _patrol_action_done=set(),
            _patrol_action_unknown=set(),
            _patrol_world_guard=None,
            log_info=Mock(),
        )
        r.est = SimpleNamespace(state=lambda t: SimpleNamespace(position=(0.0, 0.0)))
        r.flight = SimpleNamespace(
            ascend_key='space',
            descend_key='ctrl',
            _held_keys={'space'} if keys_stuck else set(),
            interruption_reason=None,
            release_all=Mock(),
            reset_cancel=Mock(),
            hold=Mock(return_value=True),
        )
        return r

    def test_flight_guard_transient_jitter_recovers_within_half_second_and_finishes_in_place(self):
        v_stale = SimpleNamespace(fresh=False, screen='unknown', flight='airborne')
        v_ok = SimpleNamespace(fresh=True, screen='world', flight='airborne')
        r = self._make_fallback_runner(verdicts=[v_stale, v_stale, v_ok], held_seconds=1.0)
        rec = {'status': 'started'}
        r._fallback_vertical_to_stationary(
            index=4, seconds=2.5, reason='flight_guard', held_seconds=1.0,
            record=rec, allow_reset_cancel=True,
        )
        self.assertEqual(rec['status'], 'completed')
        self.assertEqual(rec['actual_mode'], 'stopped_fallback')
        self.assertEqual(rec['fallback_reason'], 'flight_guard')
        self.assertGreater(rec['stationary_compensation_seconds'], 0.0)
        r.flight.hold.assert_called_once()
        self.assertIn(4, r.task._patrol_altitude_done)
        self.assertFalse(r._vertical_interrupted)

    def test_flight_guard_real_menu_screen_still_hard_stops(self):
        v_menu = SimpleNamespace(fresh=True, screen='menu', flight='unknown')
        r = self._make_fallback_runner(verdicts=[v_menu], held_seconds=1.0)
        rec = {'status': 'started'}
        with self.assertRaises(SmoothAltitudeInterrupted) as ctx:
            r._fallback_vertical_to_stationary(
                index=4, seconds=2.5, reason='flight_guard', held_seconds=1.0,
                record=rec, allow_reset_cancel=True,
            )
        self.assertEqual(ctx.exception.reason, 'flight_guard')
        r.flight.hold.assert_not_called()
        self.assertTrue(r._vertical_interrupted)

    def test_flight_guard_timeout_without_recovery_still_hard_stops(self):
        v_stale = SimpleNamespace(fresh=False, screen='unknown', flight='unknown')
        r = self._make_fallback_runner(verdicts=[v_stale], held_seconds=1.0)
        rec = {'status': 'started'}
        with self.assertRaises(SmoothAltitudeInterrupted) as ctx:
            r._fallback_vertical_to_stationary(
                index=4, seconds=2.5, reason='flight_guard', held_seconds=1.0,
                record=rec, allow_reset_cancel=True,
            )
        self.assertEqual(ctx.exception.reason, 'flight_guard')
        r.flight.hold.assert_not_called()
        self.assertTrue(r._vertical_interrupted)

    def test_unreleased_key_red_line_never_falls_back_to_stationary(self):
        v_ok = SimpleNamespace(fresh=True, screen='world', flight='airborne')
        r = self._make_fallback_runner(verdicts=[v_ok], held_seconds=1.0, keys_stuck=True)
        with self.assertRaises(SmoothAltitudeInterrupted) as ctx:
            r._fallback_vertical_to_stationary(
                index=4, seconds=2.5, reason='vertical_stopping_room', held_seconds=1.0,
            )
        self.assertFalse(ctx.exception.release_confirmed)
        r.flight.hold.assert_not_called()
        self.assertTrue(r._vertical_interrupted)

    def test_locked_report_does_not_consume_stage_or_append(self):
        runner = object.__new__(AAPatrolRunner)
        runner._async_report = True
        runner.task = SimpleNamespace()
        runner._is_pose_verified = Mock(return_value=True)
        runner.controller = SimpleNamespace()
        runner._receive_io = Mock()
        runner._aa_io_failure = None
        runner._last_publish_at = 0.
        runner.writer = None
        runner.pipeline = SimpleNamespace(report_lock=Mock())
        runner.pipeline.report_lock.acquire.return_value = False
        runner.report = {'trajectory': []}
        runner._stage = 'old'
        runner._publish(10., SimpleNamespace(position=(0., 0.), position_sigma=1., camera_yaw=0.))
        runner.pipeline.report_lock.acquire.assert_called_once_with(blocking=False)
        self.assertEqual(runner.report, {'trajectory': []})
        self.assertEqual(runner._stage, 'old')
        self.assertEqual(runner._last_publish_at, 0.)

    def test_rejoin_preserves_crossing_cursor_and_expected_flight(self):
        from src.autopilot.runner import AutopilotPatrolRunner
        from src.map.geometry import Point
        for ground, farm, takeoffs in ((False, False, 1), (True, False, 0), (False, True, 0)):
            runner = object.__new__(AutopilotPatrolRunner)
            runner.task = SimpleNamespace(_patrol_resume_cursor=7, _patrol_farm_route=farm,
                _patrol_flight_state=Mock(return_value=False), _patrol_takeoff=Mock())
            runner.route = [dict(x=index, y=0) for index in range(24)]
            runner.route[7]['ground_arrival'] = ground
            runner.origin = SimpleNamespace(position=Point(22., 0.))
            runner.origin_error = runner.units = 1.
            runner._depart()
            self.assertEqual(runner.cursor, 7)
            self.assertEqual(runner.task._patrol_takeoff.call_count, takeoffs)

    def test_capture_jitter_waits_for_real_frame(self):
        runner = object.__new__(AAPatrolRunner)
        runner.clock = _FakeClock()
        runner.clock.sleep = Mock()
        runner._frame_stamp = 99.98
        runner.task = SimpleNamespace(next_frame=Mock(side_effect=['duplicate', 'late', 'fresh']),
            _first_capture=Mock(side_effect=[NavigationError('截图时间戳重复或未递增'),
                NavigationError('截图时间戳轻微乱序'), 100.]))
        runner.auto_report = {'stats': {'frames': 0}}
        runner._miss = Mock()
        self.assertEqual(runner._capture(100.), ('fresh', 100.))
        runner._miss.assert_not_called()
        self.assertEqual(runner.clock.sleep.call_count, 2)

    def test_failed_compensation_keeps_action_unknown(self):
        runner = self._make_fallback_runner(verdicts=[SimpleNamespace(fresh=True, screen='world', flight='airborne')])
        runner.flight.hold.return_value = False
        runner._terrain_alt = Mock()
        record = {}
        with self.assertRaises(SmoothAltitudeInterrupted):
            runner._fallback_vertical_to_stationary(index=4, seconds=3., held_seconds=1.5,
                reason='navigation_interrupted', action_id='climb', record=record)
        self.assertEqual(record['status'], 'interrupted')
        self.assertEqual(runner.task._patrol_action_unknown, {'climb'})
        self.assertFalse(runner.task._patrol_altitude_done)
        runner._terrain_alt.on_stationary_vertical.assert_not_called()

    def test_partial_hold_uses_actual_seconds_once(self):
        runner, state = self._make_runner()
        runner._vertical['seconds'] = 3.
        receipt = runner.flight.vertical_hold_snapshot(3)
        receipt.safety_reason = 'heartbeat_deadline'
        receipt.release_confirmed = True
        receipt.held_seconds = 1.5
        runner.task = SimpleNamespace()
        runner._scale_smooth_altitude_seconds = Mock(return_value=6.)
        runner._poll_vertical(100., state)
        self.assertEqual(runner._vertical_coord().duration(runner._deferred_takeoff_climb), 1.5)
        runner._scale_smooth_altitude_seconds.assert_not_called()

    def test_guard_failure_never_marks_remaining_time_done(self):
        runner, state = self._make_runner()
        receipt = runner.flight.vertical_hold_snapshot(3)
        receipt.safety_reason = 'heartbeat_deadline'
        receipt.release_confirmed = True
        runner._vertical_screen_guard = lambda: False
        runner.task = SimpleNamespace(_patrol_altitude_done=set())
        with self.assertRaises(SmoothAltitudeInterrupted):
            runner._poll_vertical(100., state)
        self.assertFalse(runner.task._patrol_altitude_done)

    def test_rejoin_denied_no_progress_preserves_waypoint(self):
        from unittest.mock import patch
        from src.autopilot.brain import Brain, BrainConfig, GuidanceConfig, Waypoint
        from src.map.input_timeline import ReplayDenied

        r = self._make_fallback_runner(verdicts=[SimpleNamespace(fresh=True, screen='world', flight='airborne')])
        wps = [
            Waypoint(0.0, 0.0, 10.0, point_id='w0'),
            Waypoint(50.0, 0.0, 10.0, point_id='w1', must_reach=False, final=False),
            Waypoint(100.0, 0.0, 10.0, point_id='w2', must_reach=True, final=True),
        ]
        r.brain = Brain(wps, BrainConfig(allow_skip=True, max_stalls_per_point=2), GuidanceConfig(units=1.0), start_cursor=1, now=100.0)
        r.route = [{'point_id': w.point_id, 'name': w.point_id} for w in wps]
        r.auto_report = {'route_id': 'r1', 'stats': {'actions': 0, 'skips': 0}}
        for reason in ('guard_stale', 'aa_renewal_stale', 'frame_miss'):
            r._rejoin_pending = (SimpleNamespace(token=1), reason, 100.)
            with patch('src.autopilot.aa_rejoin.source_token', return_value=1), \
                    patch('src.autopilot.aa_rejoin.perform', side_effect=ReplayDenied('rejoin_progress_insufficient')):
                with self.assertRaises(NavigationError):
                    r._request(Command(request='stopped_rejoin', reason=reason))
        self.assertEqual(r.brain.cursor, 1)
        self.assertFalse(r.brain._stalls)
        self.assertFalse(r.brain.passed)
        r.brain._pending = ('skip', 'stuck')
        r.brain.on_skip_done(101., (0., 0.))
        self.assertIsNone(r.brain._pending)

    def test_rejoin_denied_no_progress_still_raises_on_final_waypoint(self):
        from unittest.mock import patch
        from src.autopilot.brain import Brain, BrainConfig, GuidanceConfig, Waypoint
        from src.map.input_timeline import ReplayDenied

        r = self._make_fallback_runner(verdicts=[SimpleNamespace(fresh=True, screen='world', flight='airborne')])
        wps = [
            Waypoint(0.0, 0.0, 10.0, point_id='w0'),
            Waypoint(100.0, 0.0, 10.0, point_id='w1', must_reach=True, final=True),
        ]
        r.brain = Brain(wps, BrainConfig(allow_skip=True, max_stalls_per_point=2), GuidanceConfig(units=1.0), start_cursor=1, now=100.0)
        r.route = [{'point_id': w.point_id, 'name': w.point_id} for w in wps]
        r.auto_report = {'route_id': 'r1', 'stats': {'actions': 0, 'skips': 0}}
        r._rejoin_pending = (SimpleNamespace(token=1), 'stuck', 100.)
        with patch('src.autopilot.aa_rejoin.source_token', return_value=1), \
                patch('src.autopilot.aa_rejoin.perform', side_effect=ReplayDenied('rejoin_budget_exhausted')):
            with self.assertRaises(NavigationError):
                r._request(Command(request='stopped_rejoin', reason='stuck'))
        self.assertEqual(r.brain.cursor, 1)

    def test_smooth_altitude_dispatched_with_confirmed_release_returns_skip(self):
        from unittest.mock import patch
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask

        task = object.__new__(SpecialKiboScanTask)
        task.enabled = True
        task._flight = SimpleNamespace(release_all=Mock(return_value=True), _held_keys=set(), interruption_reason=None)
        task._special_motion = None
        task._special_flush = Mock()
        task._patrol_close_wasd_b = Mock(return_value=True)
        task._first_report = {'autopilot': {'pipeline_stopped': True, 'world_range_stopped': True}}
        task._patrol_interrupted = False
        task._first_failure_close_map = Mock()
        task._confirm_positive_world_screen = Mock(return_value=True)
        task._patrol_action_unknown = {'climb'}

        with patch('src.tasks.onetime.special_kibo_scan_task.game_input_allowed', return_value=True):
            exc_ok = SmoothAltitudeInterrupted('原地补做未确认', reason='stationary_compensation_failed', dispatched=True, release_confirmed=True)
            self.assertEqual(task._classify_smooth_altitude_batch_action(exc_ok), 'skip')

            exc_unreleased = SmoothAltitudeInterrupted('松键未确认', reason='release_unconfirmed', dispatched=True, release_confirmed=False)
            self.assertEqual(task._classify_smooth_altitude_batch_action(exc_unreleased), 'pause')

    def test_rejoin_exempts_final_waypoint_from_9m_progress_gate(self):
        from unittest.mock import patch
        from src.autopilot import aa_rejoin
        from src.autopilot.brain import Brain, BrainConfig, GuidanceConfig, Waypoint
        from src.map.input_timeline import ReplayDenied

        def _make_rejoin_runner(*, start_cursor):
            r = self._make_fallback_runner(verdicts=[SimpleNamespace(fresh=True, screen='world', flight='airborne')])
            wps = [
                Waypoint(0.0, 0.0, 10.0, point_id='w0'),
                Waypoint(50.0, 0.0, 10.0, point_id='w1', must_reach=False, final=False),
                Waypoint(100.0, 0.0, 10.0, point_id='w2', must_reach=True, final=True),
            ]
            r.brain = Brain(wps, BrainConfig(allow_skip=True, max_stalls_per_point=2), GuidanceConfig(units=1.0), start_cursor=start_cursor, now=100.0)
            r.brain._recovery_deadline = None
            r.route = [{'point_id': w.point_id, 'name': w.point_id} for w in wps]
            r.bcfg = SimpleNamespace(lost_fix_age_s=10.0)
            r.units = 1.0
            r._context = 'ctx'
            r._resumed_at = 0.0
            r.report = {}
            r.auto_report = {
                'route_id': 'r1',
                'stopped_recovery': {'attempts': [], 'spent_seconds': 0.0, 'last_resume': (start_cursor, 45.0)},
            }
            r._vertical = None
            r._vertical_queue = []
            r._deferred_passes = []
            r._vertical_interrupted = False
            r.controller = SimpleNamespace(clearance=lambda pt: 10.0, safe_leg=lambda a, b: True)
            r.est = SimpleNamespace(state=lambda t: SimpleNamespace(pixels_per_degree=5.0))
            r.task = SimpleNamespace(_patrol_deadline=200.0, log_info=Mock())
            r._halt = Mock(side_effect=RuntimeError('entered_halt'))
            r._drain = Mock()
            r.act = SimpleNamespace(release=Mock())
            return r

        # 非终点航点仍触发 9m 进度门槛
        r_mid = _make_rejoin_runner(start_cursor=1)
        base_mid = SimpleNamespace(token=aa_rejoin.source_token(r_mid), stamp=99.0, xy=(47.0, 0.0))
        with self.assertRaisesRegex(ReplayDenied, 'rejoin_progress_insufficient'):
            aa_rejoin.perform(r_mid, base_mid, 'stuck', started_at=100.0)

        # 终点航点豁免 9m 进度门槛，能够正常进入停车接回流程
        r_fin = _make_rejoin_runner(start_cursor=2)
        base_fin = SimpleNamespace(token=aa_rejoin.source_token(r_fin), stamp=99.0, xy=(97.0, 0.0))
        with self.assertRaisesRegex(RuntimeError, 'entered_halt'):
            aa_rejoin.perform(r_fin, base_fin, 'stuck', started_at=100.0)

    def test_zero_remaining_fallback_skips_halt_and_stationary_compensation(self):
        v_ok = SimpleNamespace(fresh=True, screen='world', flight='airborne')
        r = self._make_fallback_runner(verdicts=[v_ok], held_seconds=10.375)
        r.pipeline = object()
        r._halt = Mock()
        r._resume = Mock()
        r.brain = SimpleNamespace(phase=CRUISE, cursor=5, _begin_stop=Mock())
        rec = {'status': 'started'}
        r._fallback_vertical_to_stationary(
            index=4, seconds=10.42, reason='frame_miss', held_seconds=10.375,
            action_id='climb_4', record=rec,
        )
        self.assertEqual(rec['status'], 'completed')
        self.assertEqual(rec['actual_mode'], 'smooth')
        self.assertEqual(rec['stationary_compensation_seconds'], 0.0)
        r._halt.assert_not_called()
        r._resume.assert_not_called()
        r.act.release.assert_not_called()
        r.flight.hold.assert_not_called()
        r.brain._begin_stop.assert_not_called()
        self.assertEqual(r.brain.phase, CRUISE)
        self.assertIn(4, r.task._patrol_altitude_done)
        self.assertIn('climb_4', r.task._patrol_action_done)
        log_msg = r.task.log_info.call_args.args[0]
        self.assertIn('无需原地补做', log_msg)
        self.assertNotIn('+0.00s', log_msg)
        ev = r._event.call_args.args[0]
        self.assertTrue(ev['skipped_stationary'])


if __name__ == '__main__':
    unittest.main()
