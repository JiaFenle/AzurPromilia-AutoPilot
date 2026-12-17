"""Full route scheduler and AA hover-timeout regression, no game input."""
import unittest
from types import SimpleNamespace as State
from unittest.mock import Mock, patch

from src.autopilot.brain import Command
from src.autopilot.runner import AutopilotPatrolRunner
from src.interaction.flight import FlightController
from src.map.patrol_recovery import FailureCode, RouteExecutionFailure
from src.map.wasd_navigation import NavigationError, SmoothAltitudeInterrupted
from tests import test_v79_phase1_smooth_batch as batch
from tests.test_aa_altitude_recovery import flight_case
from tests.test_first_sighting_review import Clock
from tests.test_icon_tracking import _frame

LIMIT = '单条航线最大重试次数'
DONE = dict(status='complete', pulses=2, waypoints=2, passed=[])


class RouteRetryTests(unittest.TestCase):
    _make_route = batch.Phase1RealProductionBatchLoopTests._make_route
    _build_batch_task = batch.Phase1RealProductionBatchLoopTests._build_batch_task
    _run_batch = batch.Phase1RealProductionBatchLoopTests._run_batch

    def make(self, names='AB', limit=None):
        task = self._build_batch_task([self._make_route(n, n) for n in names])
        task.config['航线失败处理'] = ''
        task.config['单条航线失败重试'] = True
        if limit is not None:
            task.config[LIMIT] = limit
        self.task = task
        self.calls = []
        return task

    def tp(self, target, *_):
        self.calls.append(target['name'][3:])
        frame = str(len(self.calls))
        self.task._first_report['teleport'] = dict(target=target, status='arrival marker verified',
            arrival_visual_verified=True, arrival_source='minimap', landing_frame_id=frame)
        return State(position=batch.Point(0.,0.),source='minimap',verified=True,frame_id=frame), 1.

    def exercise(self, outcomes, **kw):
        self._run_batch(self.task, tp_side_effect=self.tp, follow_side_effect=outcomes, **kw)
        return self.task._first_report

    def test_independent_budgets_mixed_failures_and_fresh_full_route(self):
        task = self.make('ABC')
        # The three failures for A are all part of the same budget.
        report = self.exercise([NavigationError('定位失锁'),
            SmoothAltitudeInterrupted('悬停确认超时', reason='hover_timeout', dispatched=False, release_confirmed=True),
            dict(DONE, status='航线无进展'), NavigationError('卡住'), NavigationError('定位失锁'), DONE, DONE])
        self.assertEqual(self.calls, list('AAABBBC'))
        self.assertEqual([r['route_id'] for r in report['routes_completed']], ['B','C'])
        self.assertEqual([r['route_id'] for r in report['routes_failed']], ['A'])
        self.assertEqual([r['route_id'] for r in report['skipped_routes']], ['A'])
        self.assertEqual([r['retry'] for r in report['route_retry_history']], [1,2,1,2])
        self.assertEqual(report['routes_failed'][0]['retries_used'], 2)
        for call in task._patrol_follow_route.call_args_list:
            self.assertEqual([wp['id'] for wp in call.args[2]], ['w0','w1'])

    def test_zero_and_last_exhaustion(self):
        for limit in (0,1,3):
            with self.subTest(limit=limit):
                self.make(limit=limit)
                report = self.exercise([NavigationError('路径卡住') for _ in range(2*(limit+1))])
                self.assertEqual(self.calls, list('A'*(limit+1)+'B'*(limit+1)))
                self.assertEqual(len(report['skipped_routes']),2)
                self.assertFalse(report['routes_completed'])
                self.assertEqual(report['status'],'configured route batch finished with skipped routes')

    def test_confirmed_reconfirm_timeout_retries(self):
        task = self.make(limit=1)
        exc = RouteExecutionFailure('定位超时',code=FailureCode.RECONFIRM_TIMEOUT,
            cursor=1,confirmed=(),pulses=2,report={'pipeline_stopped':True})
        report = self.exercise([exc,DONE,DONE])
        self.assertEqual(self.calls,list('AAB'))
        self.assertEqual(len(report['routes_completed']),2)
        self.assertFalse(report.get('routes_failed'))

    def interrupted_descent(self):
        # Sprout Valley 006. Ctrl and W released, then S admission expired.
        r, rec = flight_case(-4.68, 4.344)
        r.clock = Clock()
        r.clock.monotonic = r.clock.perf_counter
        r.pipeline, r._halt, r._resume = Mock(), Mock(), Mock()
        r.est.on_brake, r.est.observe_anchor, r.est.hold_in_place = Mock(), Mock(), Mock()
        r._raw_fixes, r.units = [], 1.
        r._fix_prior = lambda t: ((0., 0.), 25.)
        r._fix_job = lambda f,t,*a: State(accepted=True, position=(0.,0.), captured_at=t, backend='sift', sigma=1.)
        t = r.task
        t.enabled, t.paused, t._patrol_interrupted = True, False, False
        t.executor = State(paused=False, exit_event=State(is_set=lambda:False),
                           interaction=State(send_key_down=Mock(return_value=True), send_key_up=Mock(return_value=True)))
        t.loop = lambda **kw: range(6)
        # Exercise the production controller's admission clock and pulse receipt.
        timer = patch('src.interaction.flight.time', r.clock)
        timer.start()
        self.addCleanup(timer.stop)
        f = t._flight = FlightController(t)
        f._allowed = Mock(return_value=True)
        f._watcher = Mock()
        f.hold, f.vertical_hold_snapshot = r.flight.hold, r.flight.vertical_hold_snapshot
        f.cardinal_pulse = Mock(wraps=f.cardinal_pulse)
        r.flight = f
        r.act.cancelled = lambda: bool(f.interruption_reason or f._cancel.is_set())
        r.act.input_allowed = lambda task: f._allowed()
        t._first_check_input, t._diagnostic_screen = Mock(), Mock(return_value='world')
        t._patrol_units, t._patrol_minimap_radius_m = r.units, 60.
        frame = _frame([(110,90),(126,90),(190,100),(160,157)])
        t.next_frame = lambda: r.clock.sleep(.01) or frame
        t.timestamp_for_frame = t._first_capture = lambda *a: r.clock.now
        t._patrol_cruise_guard = Mock(side_effect=lambda: r.clock.sleep(.58) or True)
        return r, rec

    def test_sprout_006_expired_brake_already_stationary_only_finishes_remainder(self):
        r, rec = self.interrupted_descent()
        with patch.object(AutopilotPatrolRunner, 'run', side_effect=lambda: r._soft_degrade_vertical('frame_stale')):
            r.run()
        self.assertEqual(rec['status'], 'completed')
        self.assertEqual(rec['smooth_held_seconds'], 4.344)
        self.assertFalse(r.task._patrol_action_unknown)
        r.flight.cardinal_pulse.assert_called_once()
        r.flight.hold.assert_called_once()
        self.assertEqual(r.flight.hold.call_args.args, ('ctrl', abs(r._remaining_stationary_seconds(-4.68, 4.344))))
        r._resume.assert_called_once()
        r.task.executor.interaction.send_key_down.assert_not_called()
        self.assertIn('准入超过时限', rec['brake_failures'][0]['reason'])

    def test_expired_brake_does_not_clear_concurrent_stop_or_focus_loss(self):
        for cause in ('cancel', 'focus'):
            with self.subTest(cause=cause):
                r, rec = self.interrupted_descent()
                def stop_after_pulse():
                    if r.flight.last_pulse:
                        if cause == 'cancel':
                            r.flight._cancel.set()
                        else:
                            r.flight._allowed.return_value = False
                    return True
                r.task._first_check_input.side_effect = lambda stage: stop_after_pulse()
                with patch.object(AutopilotPatrolRunner, 'run', side_effect=lambda: r._soft_degrade_vertical('frame_stale')), \
                        self.assertRaises(SmoothAltitudeInterrupted) as err:
                    r.run()
                self.assertFalse(err.exception.release_confirmed)
                r.flight.hold.assert_not_called()
                r._resume.assert_not_called()

    def test_repeated_timeouts_after_confirmed_partial_descent_retry_then_skip(self):
        task = self.make(limit=1)
        def follow(*args, **kw):
            if self.calls[-1] == 'B':
                return DONE
            r, rec = self.interrupted_descent()
            task._first_report.setdefault('altitude_actions', []).append(rec)
            task._patrol_action_unknown = r.task._patrol_action_unknown
            # No movement evidence, so no second S and no blind height adjustment.
            r._fix_job = lambda *a: State(accepted=False)
            r.task.next_frame().fill(0)
            with patch.object(AutopilotPatrolRunner, 'run', side_effect=lambda: r._soft_degrade_vertical('frame_stale')):
                try:
                    r.run()
                finally:
                    r.flight.hold.assert_not_called()
                    r.flight.cardinal_pulse.assert_called_once()
        report = self.exercise(follow)
        self.assertEqual(self.calls, list('AAB'))
        self.assertEqual(report['skipped_routes'][0]['retries_used'], 1)
        self.assertEqual(report['routes_completed'][0]['route_id'], 'B')

    def test_still_moving_after_expired_brake_rechecks_a_single_extra_tap(self):
        r, rec = self.interrupted_descent()
        f, t = r.flight, r.task
        sent = t.executor.interaction.send_key_down
        t._patrol_cruise_guard.side_effect = lambda: (f.cardinal_pulse.call_count > 1 or r.clock.sleep(.58) or True)
        def fix(frame, stamp, *args):
            x = 0. if sent.called else round(10. * (stamp - 100.), 2)
            return State(accepted=True, position=(x, 0.), captured_at=stamp, backend='sift', sigma=1.)
        r._fix_job = fix
        with patch.object(AutopilotPatrolRunner, 'run', side_effect=lambda: r._soft_degrade_vertical('frame_stale')):
            r.run()
        self.assertEqual(f.cardinal_pulse.call_count, 2)
        self.assertEqual(rec['recovery']['brake_retries'], 1)
        sent.assert_called_once()
        t.executor.interaction.send_key_up.assert_called_once_with('w')
        r._resume.assert_called_once()

    def test_unconfirmed_s_key_up_stops_batch_without_replaying_descent(self):
        r, rec = self.interrupted_descent()
        r.task._patrol_cruise_guard.side_effect = None
        r.task._patrol_cruise_guard.return_value = True
        r.task.executor.interaction.send_key_up.return_value = False
        with patch.object(AutopilotPatrolRunner, 'run', side_effect=lambda: r._soft_degrade_vertical('frame_stale')), \
                self.assertRaises(SmoothAltitudeInterrupted) as err:
            r.run()
        self.assertNotIn('疑似', str(err.exception))
        self.assertFalse(err.exception.release_confirmed)
        self.assertEqual(rec['interruption_reason'], 'hover_brake_unconfirmed')
        r.flight.hold.assert_not_called()
        self.make()
        with self.assertRaises(SmoothAltitudeInterrupted):
            self.exercise([err.exception, DONE])
        self.assertEqual(self.calls, ['A'])

    def test_stale_brake_screen_goes_through_verified_route_recovery(self):
        r, rec = self.interrupted_descent()
        r.task._patrol_cruise_guard.side_effect = None
        r.task._patrol_cruise_guard.return_value = False
        with patch.object(AutopilotPatrolRunner, 'run', side_effect=lambda: r._soft_degrade_vertical('frame_stale')), \
                self.assertRaises(SmoothAltitudeInterrupted) as err:
            r.run()
        self.assertTrue(err.exception.release_confirmed)
        self.assertIn('屏幕门控拒绝', str(err.exception))
        r.task.executor.interaction.send_key_down.assert_not_called()
        r.flight.hold.assert_not_called()
        for world in (True, False):
            task = self.make()
            def follow(*args, **kw):
                if len(self.calls) == 1:
                    task._flight.interruption_reason = r.flight.interruption_reason
                    raise err.exception
                return DONE
            def reset():
                task._flight.interruption_reason = None
                return True
            task._flight.reset_cancel = Mock(side_effect=reset)
            if world:
                self.exercise(follow)
                self.assertEqual(self.calls, list('AAB'))
            else:
                with self.assertRaises(SmoothAltitudeInterrupted):
                    self.exercise(follow, world_confirmed=False)
                self.assertEqual(self.calls, ['A'])

    def test_hover_timeout_preserves_key_receipt_and_routes_to_start(self):
        from src.map.review_motion import RestVerificationTimeout
        r,_ = flight_case()
        r._vertical = None
        r._vertical_attempted = set()
        r._deferred_takeoff_climb = dict(index=9, seconds=2.519)
        r.fixed_altitude_z = None
        r.flight.MAX_ROUTE_VERTICAL_HOLD_SECONDS = 15
        r.pipeline = Mock()
        r._halt = Mock()
        r.task._first_check_input = Mock()
        r.est.on_brake = Mock()
        r.brain.cursor = 10
        r.brain.target = State(xy=(1502.7,770.3))
        r.brain.phase, r.brain._after_stop, r.brain._stop_reason = 'stopping','arrive','sharp_turn'
        r._vertical_coord().past_brake_boundary = lambda *args:False
        st = State(position=(1559.8,743.4),last_fix_at=99.7)
        with patch.object(AutopilotPatrolRunner,'run',side_effect=lambda:r._safety(100.,st,Command(brake=True))), \
             patch('src.map.first_sighting_review.cancel_auto_move',return_value='S'), \
             patch('src.map.review_motion.wait_for_rest',side_effect=RestVerificationTimeout('无法从小地图确认已停稳')), \
             self.assertRaises(SmoothAltitudeInterrupted) as caught:
            r.run()
        exc=caught.exception
        self.assertEqual(exc.reason,'hover_timeout')
        self.assertFalse(exc.dispatched)
        self.assertTrue(exc.release_confirmed)
        self.assertEqual(r.report['altitude_actions'][-1]['status'],'not_dispatched')
        r.flight.hold.assert_not_called()
        self.make()
        report=self.exercise([exc,DONE,DONE])
        self.assertEqual(self.calls,list('AAB'))
        self.assertFalse(report.get('routes_failed'))

    def test_manual_stop_unsafe_release_or_pipeline_do_not_send_next_tp(self):
        for case in ('cancel','release','dirty','world','budget','interrupted','unknown'):
            with self.subTest(case=case):
                task=self.make()
                def fail(*_,**kw):
                    if case=='cancel':
                        task.enabled=False
                    if case=='release':
                        task._flight.release_all.return_value=False
                    if case=='dirty':
                        task._first_report['autopilot']={'pipeline_stopped':False}
                    if case=='budget':
                        raise NavigationError('巡航预算用尽')
                    if case=='interrupted':
                        task._patrol_interrupted=True
                    if case=='unknown':
                        raise SmoothAltitudeInterrupted('未确认松键', release_confirmed=False)
                    raise NavigationError('定位失锁')
                with self.assertRaises(NavigationError):
                    self.exercise(fail, world_confirmed=case!='world')
                self.assertEqual(self.calls,['A'])

    def test_failed_retry_landing_consumes_same_allowance_and_never_flies_unverified(self):
        task = self.make(limit=2)
        def tp(target,*args):
            result=self.tp(target,*args)
            if len(self.calls) in (2,3):
                task._first_report['teleport']['arrival_visual_verified']=False
            return result
        self._run_batch(task,tp_side_effect=tp,follow_side_effect=[NavigationError('卡住'),DONE])
        self.assertEqual(self.calls,list('AAAB'))
        self.assertEqual(task._patrol_follow_route.call_count,2)
        report=task._first_report
        self.assertEqual([x['route_id'] for x in report['skipped_routes']],['A'])
        self.assertEqual([x['route_id'] for x in report['routes_completed']],['B'])

    def test_next_round_and_two_separate_starts_each_get_full_budget(self):
        for _ in range(2):
            self.make('A',limit=1)
            report=self.exercise([NavigationError('无进展'),DONE])
            self.assertEqual(self.calls,list('AA'))
            self.assertEqual(report['route_retry_history'][0]['retry'],1)

    def test_abort_without_focus_before_teleport(self):
        task=self.make()
        def lose_focus(*_, **kw):
            task._patrol_interrupted=True
            return True
        task._first_failure_close_map.side_effect=lose_focus
        with self.assertRaises(NavigationError):
            self.exercise([NavigationError('定位超时'),DONE])
        self.assertEqual(self.calls,['A'])

    def test_custom_settings(self):
        from src.map.patrol_recovery import route_retry_limit, policy_for, Policy, POLICY_KEY
        from skibo.server.api import Api
        task=self.make()
        meta=Api._item(object.__new__(Api),LIMIT,task.default_config,
                       task.config_description,task.config_type,task.config)
        self.assertEqual(meta['value'],2)
        self.assertIs(task.default_config['单条航线失败重试'], False)
        self.assertEqual(policy_for(task.default_config),Policy.REJOIN_THEN_SKIP)
        self.assertEqual(policy_for(task.config),Policy.RETRY_THEN_SKIP)
        self.assertEqual(policy_for({POLICY_KEY:'rejoin_then_skip'}),Policy.REJOIN_THEN_SKIP)
        self.assertEqual([route_retry_limit({LIMIT:v}) for v in [None,True,-1,0,4,12]], [2,2,0,0,4,10])
