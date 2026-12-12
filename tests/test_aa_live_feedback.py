"""本轮实机反例的窄回归：假方向/假时钟/假输入，不启动游戏。"""
from dataclasses import replace
from types import SimpleNamespace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

from src.autopilot.aa_brain import AABrain
from src.autopilot.aa_runner import AAPatrolRunner
from src.autopilot.actuator import Actuator
from src.autopilot.brain import ALIGN, CRUISE, FAILED, PIVOT, BrainConfig, Command, Waypoint
from src.autopilot.estimator import NavState
from src.autopilot.guidance import GuidanceConfig
from src.autopilot.pipeline import GuardState
from tests.test_autopilot_runtime import FakeClock
from src.interaction import flight


def state(now, *, camera=0., arrow=0., captured=None, holding=False):
    return NavState(now, (0., 0.), (0., 0.), 1., 0., camera, 1., camera, 1.,
                    90., 1., 15., holding, now, False,
                    arrow_heading=arrow, arrow_captured_at=now if captured is None else captured,
                    arrow_sigma=2.)


class AAVerticalCompletionTests(unittest.TestCase):
    def test_running_vertical_keeps_screen_guard_after_admission_deadline(self):
        runner = AAPatrolRunner.__new__(AAPatrolRunner)
        runner.clock = FakeClock()
        runner._vertical_screen_guard = Mock(return_value=True)
        action = runner._vertical = dict(evidence_until=100.4)
        guard = runner._vertical_coord().build_active_guard(action, pre_brake_deadline=100.2)
        self.assertTrue(guard())
        action['dispatch_started_at'] = runner.clock.monotonic()
        runner.clock.t += .5
        self.assertTrue(guard())
        runner._vertical_screen_guard.return_value = False
        self.assertFalse(guard())
        self.assertEqual(action['guard_failure'], 'flight_guard')

    def test_actuator_returns_controller_reset_result(self):
        owner = SimpleNamespace(enabled=True, executor=SimpleNamespace(paused=False))
        controller = SimpleNamespace(reset_cancel=Mock(return_value=False))
        actuator = Actuator(owner, controller, lambda: True)
        self.assertFalse(actuator._soft_reset_cancel())
        controller.reset_cancel.return_value = True
        self.assertTrue(actuator._soft_reset_cancel())

    def test_ascent_and_descent_keep_forward_held_after_post_confirmation(self):
        for direction, key, sign in (('ascend', 'space', 1), ('descend', 'ctrl', -1)):
            for confirmed in (True, False):
                with self.subTest(direction=direction, release_confirmed=confirmed):
                    clock = FakeClock()
                    io = SimpleNamespace(send_key_down=Mock(return_value=True), renew_key=Mock(return_value=True),
                                         send_key_up=Mock(side_effect=lambda pressed: pressed == 'w' or confirmed))
                    owner = SimpleNamespace(enabled=True, log_info=Mock(), _patrol_altitude_done=set(),
                                            executor=SimpleNamespace(paused=False, interaction=io))
                    with (patch.object(flight, 'game_input_allowed', return_value=True),
                          patch.object(flight.time, 'monotonic', clock.monotonic)):
                        controller = flight.FlightController(owner)
                        controller._watcher = Mock()
                        self.addCleanup(controller.close)
                        actuator = Actuator(owner, controller, lambda: True, clock=clock,
                                            input_allowed=lambda _: True)
                        self.assertTrue(actuator.hold(clock.t))
                        self.assertEqual(controller._direction, 'W')
                        clock.t += .45 + .001
                        self.assertTrue(actuator.hold(clock.t))
                        io.renew_key.assert_called_once_with('w', ttl_ms=1000)
                        receipt = controller.start_vertical_hold(direction, .12, action_token=1,
                            screen_guard=lambda: True, active_guard=lambda: True, guard_after_release=True)
                        self.assertTrue(receipt.vertical_owned)
                        clock.t = receipt.deadline
                        controller.vertical_hold_snapshot(1)
                        clock.t += .05
                        runner = AAPatrolRunner.__new__(AAPatrolRunner)
                        runner.clock, runner.task, runner.flight, runner.act = clock, owner, controller, actuator
                        runner.brain = SimpleNamespace(phase=CRUISE)
                        runner.guard = SimpleNamespace(verdict=lambda: SimpleNamespace(stamp=clock.t))
                        runner._control_frame_stamp = clock.t
                        runner._terrain_alt = None
                        runner._vertical_screen_guard = lambda: True
                        runner._renew_vertical_evidence = Mock()
                        runner._live_vertical_evidence = Mock(return_value=None)
                        runner._publish_deferred_passes = Mock()
                        runner._event = Mock()
                        record = dict(hold_receipt={'direction_epoch': receipt.direction_epoch})
                        runner._vertical = dict(token=1, epoch=1, cursor=0, seconds=sign * .12, record=record,
                            evidence_until=clock.t + 1., pause=None, release_seen_at=clock.t - .01,
                            is_terrain_boost=True)
                        runner._poll_vertical(clock.t, None)
                        self.assertTrue(actuator.holding)
                        self.assertEqual(controller._direction_epoch, receipt.direction_epoch)
                        self.assertIsNone(controller._vertical_tail)
                        self.assertEqual(record['status'], 'completed')
                        self.assertEqual(record['release_confirmed'], confirmed)
                        io.send_key_up.assert_called_once_with(key)
                        self.assertEqual(io.send_key_down.call_args_list, [
                            call('w', activate=False, ttl_ms=1000), call(key, activate=False, ttl_ms=120)])


class AAFeedbackTests(unittest.TestCase):
    def brain(self):
        return AABrain([Waypoint(100., 0., 10.)], BrainConfig(units=2.), GuidanceConfig(units=2.), now=0.)

    def test_measured_arrow_cannot_be_bypassed_by_predicted_alignment(self):
        brain = self.brain()
        brain.phase = PIVOT
        brain._pivot = dict(started=0., taps=2, tap_until=None, pause_until=0., released_after=0.)
        cmd = Command()
        brain._pivot_tick(.1, state(.1, camera=146.633, arrow=275.319), [], brain.target, 100., .1, cmd)
        self.assertEqual(brain.phase, PIVOT)
        self.assertTrue(cmd.hold)
        self.assertFalse(brain._pivot_done)
        brain.phase, brain._pivot_done = ALIGN, True
        brain._aligned_since = 0.
        cmd = Command()
        brain._align(.3, state(.3, camera=0., arrow=143.225), [], brain.target, 100., .1, cmd)
        self.assertEqual(brain.phase, PIVOT)
        self.assertFalse(brain._pivot_done)

    def test_fresh_arrow_allows_departure_but_stale_budget_never_restarts(self):
        brain = self.brain()
        brain._aligned_since = 0.
        brain.tick(.2, state(.2), [])
        self.assertEqual(brain.phase, CRUISE)
        for captured in (-2., 2.):
            with self.subTest(captured=captured):
                brain = self.brain()
                brain._aligned_since = 0.
                brain.tick(.2, state(.2, captured=captured), [])
                deadline = brain._alignment_deadline
                self.assertEqual(brain.phase, PIVOT)
                self.assertTrue(brain.tick(.3, state(.3, captured=captured), []).hold)
                brain._set(ALIGN, .5)
                result = brain.tick(deadline + .01, state(deadline+.01, captured=0.), [])
                self.assertEqual(brain.phase, ALIGN)
                self.assertIsNone(result.request)
                self.assertFalse(result.hold)
                self.assertIsNotNone(brain._reconfirm)
                hard_deadline = brain._recovery_deadline
                brain.resume(deadline+.2, 'guard_stale')
                result = brain.tick(hard_deadline+.01, state(hard_deadline+.01, captured=0.), [])
                self.assertEqual(brain.phase, FAILED)
                self.assertEqual(result.request, 'fail')
                self.assertFalse(result.hold)

    def test_continuous_pivot_does_not_brake_and_recomputes_after_observed_alignment(self):
        brain = self.brain()
        brain.phase = PIVOT
        brain._pivot = dict(started=0.)
        for at, arrow in ((.1, 240.), (.4, 257.), (.7, 275.), (1., 300.)):
            st = replace(state(at, camera=328., arrow=arrow, holding=True), hold_seconds=at)
            cmd = brain.tick(at, st, [])
            self.assertTrue(cmd.hold)
            self.assertFalse(cmd.brake)
        for at in (1.2, 1.35, 1.5, 1.65):
            st = replace(state(at, camera=328., arrow=327., holding=True), hold_seconds=at)
            cmd = brain.tick(at, st, [])
        self.assertEqual(brain.phase, CRUISE)
        self.assertTrue(cmd.hold)
        self.assertFalse(cmd.brake)
        self.assertNotEqual(cmd.yaw_pixels, 0)
        self.assertIsNone(brain._alignment_deadline)

    def test_alignment_burst_and_displacement_are_bounded(self):
        brain = self.brain()
        brain.note_yaw(1350, 15.)
        cmd = brain.tick(.1, state(.1, camera=110., arrow=110., holding=True), [])
        self.assertEqual(brain.phase, PIVOT)
        self.assertEqual(cmd.yaw_pixels, 0)
        self.assertTrue(cmd.hold)
        far = replace(state(.2, camera=110., arrow=110., holding=True), position=(90., 0.))
        cmd = brain.tick(.2, far, [])
        self.assertIsNone(cmd.request)
        self.assertFalse(cmd.hold)
        self.assertTrue(cmd.brake)
        self.assertIsNotNone(brain._reconfirm)

    def exhaust(self):
        brain = self.brain()
        brain.phase = PIVOT
        brain.tick(0., state(0., holding=True), [])
        cmd = brain.tick(.2, replace(state(.2, camera=277., arrow=354., holding=True),
                                    position=(90., 0.)), [])
        self.assertFalse(cmd.hold)
        self.assertEqual(cmd.yaw_pixels, 0)
        return brain

    def prove_stop(self, brain):
        for at in (.3, .5, .7):
            fixes = [dict(source='sift', captured_at=t, position=(90., 0.), sigma=1.)
                     for t in (.3, .5, .7, .9) if t <= at]
            cmd = brain.tick(at, replace(state(at, camera=277., arrow=354.), position=(90., 0.)), fixes)
            self.assertFalse(cmd.hold)
        self.assertIsNone(brain._reconfirm)
        self.assertEqual(brain.phase, PIVOT)
        return cmd

    def test_budget_stops_before_one_fresh_proven_retry_without_guessing_camera(self):
        brain = self.exhaust()
        hard_deadline = brain._recovery_deadline
        self.prove_stop(brain)
        self.assertEqual(brain._recovery_deadline, hard_deadline)
        for at in (1., 1.2, 1.4):
            cmd = brain.tick(at, replace(state(at, camera=277., arrow=354., holding=True),
                                        position=(90., 0.), hold_seconds=at-.9), [])
            self.assertTrue(cmd.hold)
            self.assertEqual(cmd.yaw_pixels, 0)
            self.assertEqual(brain.phase, PIVOT)  # 稳定角色角仍不能冒充镜头角。
        for at in (1.5, 1.7, 1.9, 2.1):
            cmd = brain.tick(at, replace(state(at, camera=354., arrow=354., holding=True),
                                        position=(90., 0.), hold_seconds=at-.9), [])
        self.assertEqual(brain.phase, CRUISE)
        self.assertIsNone(brain._recovery_deadline)
        self.assertTrue(brain._retry_used)  # 同航点不能再购买一次恢复预算。

    def test_repeat_budget_failure_is_final_and_resume_cannot_buy_time(self):
        brain = self.exhaust()
        self.prove_stop(brain)
        deadline = brain._alignment_deadline
        brain.resume(1., 'guard_stale')
        self.assertEqual(brain._alignment_deadline, deadline)
        cmd = brain.tick(1.1, replace(state(1.1, camera=277., arrow=354., holding=True),
                                    position=(180., 0.)), [])
        self.assertEqual(cmd.request, 'fail')
        self.assertFalse(cmd.hold)
        self.assertTrue(cmd.brake)
        self.assertEqual(brain.phase, FAILED)
        brain.resume(1.2, 'late_guard_release')
        self.assertEqual(brain.phase, FAILED)
        self.assertEqual(brain.tick(1.3, state(1.3), []).request, 'fail')

    def test_no_stationary_proof_or_excess_coast_fails_released(self):
        for mode in ('missing', 'drift', 'model_only', 'duplicate', 'old'):
            with self.subTest(mode=mode):
                brain = self.exhaust()
                for at in (.3, .5, .7, .9):
                    stamp = .1 if mode == 'old' else .3 if mode == 'duplicate' else at
                    fixes = [] if mode == 'missing' else [dict(source='model' if mode == 'model_only' else 'sift',
                        captured_at=stamp, position=(90., 0.), sigma=1.)] * 3
                    cmd = brain.tick(at, replace(state(at, camera=277., arrow=354.),
                                        position=(111., 0.) if mode == 'drift' else (90., 0.)), fixes)
                if brain.phase != FAILED:
                    at = brain._reconfirm['deadline'] + .01
                    cmd = brain.tick(at, replace(state(at), position=(90., 0.)), [])
                self.assertEqual(cmd.request, 'fail')
                self.assertFalse(cmd.hold)
                self.assertEqual(cmd.yaw_pixels, 0)

    def test_guard_interruption_discards_stationary_votes_without_resetting_deadlines(self):
        brain = self.exhaust()
        for at in (.3, .5):
            fixes = [dict(source='sift', captured_at=t, position=(90., 0.), sigma=1.) for t in (.3, .5)]
            brain.tick(at, replace(state(at), position=(90., 0.)), fixes)
        deadline = brain._reconfirm['deadline']
        hard = brain._recovery_deadline
        brain.resume(.55, 'guard_stale')
        self.assertEqual(brain._reconfirm['deadline'], deadline)
        self.assertEqual(brain._recovery_deadline, hard)
        self.assertIsNone(brain._reconfirm['quiet_since'])
        self.assertIsNone(brain._reconfirm['released_since'])
        self.assertFalse(brain._recovery_arrows)
        old = [dict(source='sift', captured_at=t, position=(90., 0.), sigma=1.) for t in (.3, .5, .7)]
        cmd = brain.tick(.7, replace(state(.7), position=(90., 0.)), old)
        self.assertFalse(cmd.hold)
        self.assertIsNotNone(brain._reconfirm)

    def test_stationary_gate_rejects_bad_uncertainty_spread_and_future_votes(self):
        from src.autopilot.camera_course import aa_stationary_evidence
        arrows = [(1.+k*.1, (359.+k*.5)%360., 2.) for k in range(5)]
        fixes = [dict(source='sift', captured_at=1.+k*.2, position=(0., 0.), sigma=1.) for k in range(3)]
        self.assertIsNotNone(aa_stationary_evidence(1.4, 1., arrows, fixes, 1.))
        for bad in ([(t, h, 9.) for t, h, _ in arrows],
                    [(t, k*15., s) for k, (t, _, s) in enumerate(arrows)],
                    [(t, float('nan'), s) for t, _, s in arrows],
                    [(t+1., h, s) for t, h, s in arrows]):
            self.assertIsNone(aa_stationary_evidence(1.4, 1., bad, fixes, 1.))
        for bad in ([{**f, 'sigma': 4.} for f in fixes],
                    [{**f, 'position': (k*3., 0.)} for k, f in enumerate(fixes)],
                    [{**f, 'captured_at': 1.} for f in fixes],
                    [{**f, 'captured_at': f['captured_at']+1.} for f in fixes]):
            self.assertIsNone(aa_stationary_evidence(1.4, 1., arrows, bad, 1.))

    def test_recovery_remains_released_when_actuator_still_reports_w_held(self):
        brain = self.exhaust()
        for at in (.3, 1., 2.):
            cmd = brain.tick(at, replace(state(at, holding=True), position=(90., 0.)), [])
            self.assertFalse(cmd.hold)
            self.assertEqual(cmd.yaw_pixels, 0)
            self.assertIsNotNone(brain._reconfirm)
        at = brain._reconfirm['deadline'] + .01
        cmd = brain.tick(at, replace(state(at, holding=True), position=(90., 0.)), [])
        self.assertEqual(cmd.request, 'fail')
        self.assertFalse(cmd.hold)

    def runner(self, *, held=True):
        clock = FakeClock()
        runner = AAPatrolRunner.__new__(AAPatrolRunner)
        runner.clock = clock
        runner.settled_course_enabled = False
        runner.task = SimpleNamespace()
        runner.brain = SimpleNamespace(cursor=1, target=None)
        runner._vcoord = Mock()
        runner.est = SimpleNamespace(heading=SimpleNamespace(holding=held), on_mouse=Mock(), on_hold=Mock())
        runner._event = Mock()
        order = []
        runner.act = SimpleNamespace(holding=held, stats={'refreshes': 0}, heartbeat_snapshot=lambda: {})
        def hold(now):
            order.append('renew' if runner.act.holding else 'start')
            runner.act.stats['refreshes'] += 1
            runner.act.holding = True
            return True
        runner.act.hold = hold
        runner.act.yaw = lambda pixels: order.append('yaw') or True
        return runner, order

    def test_existing_hold_renews_before_yaw_but_new_w_still_starts_after_yaw(self):
        runner, order = self.runner()
        runner._actuate(100., state(100., holding=True), Command(hold=True, yaw_pixels=13))
        self.assertEqual(order[:2], ['renew', 'yaw'])
        runner, order = self.runner(held=False)
        runner._actuate(100., state(100.), Command(hold=True, yaw_pixels=13))
        self.assertEqual(order[:2], ['yaw', 'start'])

    def test_reconfirm_command_actuation_releases_w_and_resets_old_course_epoch(self):
        from src.autopilot.estimator import EstimatorConfig, NavEstimator
        runner, order = self.runner()
        runner.brain = self.exhaust()
        runner.est = NavEstimator(EstimatorConfig(units=1., speed=9., camera_course_sync=True),
                                  (0., 0.), 1., 0., camera_yaw=277.)
        runner.est.on_hold(True, 0.)
        runner.est._camera_course.arrow(.1, 354., 2.)
        runner.act.brake = Mock(return_value=True)
        runner.brake_seconds = .1
        cmd = Command(hold=False, brake=True)
        runner._actuate(.2, state(.2, holding=True), cmd)
        self.assertEqual(order, [])  # 未在释放前续持W或再转镜头。
        runner.act.brake.assert_called_once()
        self.assertFalse(runner.est.heading.holding)
        self.assertIsNone(runner.est._camera_course.hold_at)
        self.assertFalse(runner.est._camera_course.arrows)

    def test_align_and_pivot_use_same_independent_sift_arrow_camera_gate(self):
        from src.autopilot.estimator import EstimatorConfig, NavEstimator
        from tests.test_autopilot_camera_course import CameraCourseTests
        for phase in (ALIGN, PIVOT):
            with self.subTest(phase=phase):
                runner, _ = self.runner()
                runner.clock.t = 3.
                runner._before_yaw = False
                runner.brain = self.brain()
                runner.brain.phase = phase
                runner.est = NavEstimator(EstimatorConfig(units=1., speed=9., camera_course_sync=True),
                                          (0., 0.), 1., 0., camera_yaw=0.)
                runner.est.on_hold(True, 0.)
                runner.est._camera_course = CameraCourseTests().observer()
                runner.guard = GuardState(clock=runner.clock)
                runner.guard.update(3., 'world', 'airborne')
                runner._guard_seen = False
                runner._guard_ok_at = runner._resumed_at = 0.
                runner._grace = 4.
                runner.auto_report = {}
                runner._guard_check(3.)
                self.assertAlmostEqual(runner.est.state().camera_yaw, 45.)
                self.assertEqual(runner.est.state().pixels_per_degree, 15.)
                runner.brain._reconfirm = {'started': 3.}
                runner.est.sync_camera_course = Mock()
                runner._guard_check(3.)
                runner.est.sync_camera_course.assert_not_called()

    def test_discovery_only_fix_cannot_feed_aa_navigation_shadow(self):
        from src.autopilot.runner import AutopilotPatrolRunner, _DiscoveryFixResult
        from src.autopilot.localizer import Fix
        runner = AAPatrolRunner.__new__(AAPatrolRunner)
        runner._shadow = Mock()
        # 不提供shadow锁/导航缓存：旁路若继续流入shadow分支立即报错。
        wrapper = _DiscoveryFixResult(Fix((1., 2.), 1., 10., accepted=True), SimpleNamespace())
        with patch.object(AutopilotPatrolRunner, '_on_fix', return_value='journal_only'):
            self.assertEqual(runner._on_fix(wrapper), 'journal_only')
        self.assertEqual(runner._shadow.mock_calls, [])

    def test_read_only_replay_emits_stop_at_distance_budget_without_source_writes(self):
        from tools.replay_aa_navigation import replay
        rows = [dict(type='meta', units=3.2768, speed=29.72, departure=[0., 0.],
                     waypoints=[dict(x=100., y=0., radius=10.)]),
                dict(type='event', event='pivot_start', at=0., cursor=0)]
        for at, x in ((0., 0.), (3.43, 130.)):
            rows.append(dict(type='tick', t=at, stamp=at, x=x, y=0., vx=20., vy=0., sigma=1.,
                speed=20., camera=277.267, camera_sigma=2., character=354., character_sigma=2.,
                turn_rate=90., gain=1., ppd=15., holding=True,
                arrow=dict(heading=353.987, sigma_deg=2., reason=''), fix=None))
        rows.append(dict(type='event', event='aa_pivot_unconfirmed', at=3.43, cursor=0,
                         distance_m=130./3.2768, gap=76.72))
        with TemporaryDirectory() as directory:
            path = Path(directory)/'trace.jsonl'
            raw = '\n'.join(json.dumps(row) for row in rows).encode()
            path.write_bytes(raw)
            report = replay(path)
            self.assertEqual(path.read_bytes(), raw)
        self.assertTrue(report['source_unchanged'])
        pivot = report['pivots'][0]
        self.assertEqual(pivot['independent_gate_opportunities'], 0)
        self.assertEqual(pivot['post_release_recovery'], 'not_observed_in_original_trace')
        self.assertEqual(pivot['new_budget_command']['hold'], False)
        self.assertEqual(pivot['new_budget_command']['yaw'], 0)
        self.assertIsNone(pivot['new_budget_command']['request'])

    def test_read_only_replay_distinguishes_original_reconfirm_timeout_from_drift(self):
        from tools.replay_aa_navigation import replay
        rows = [dict(type='meta', units=1., speed=9., departure=[0., 0.],
                     waypoints=[dict(x=100., y=0., radius=10.)]),
                dict(type='event', event='aa_pivot_reconfirm_start', at=0., cursor=0)]
        timeout = AABrain.RECONFIRM_MAX_S + .05
        for at in (0., .1, .3, .5, .7, timeout):
            rows.append(dict(type='tick', t=at, stamp=at, x=1., y=0., vx=0., vy=0., sigma=1.,
                speed=0., camera=277., camera_sigma=2., character=354., character_sigma=2.,
                turn_rate=90., gain=1., ppd=15., holding=at == 0.,
                arrow=dict(heading=354., sigma_deg=2., reason=''),
                fix=dict(captured_at=at, accepted=False, reason='query_mask_too_small',
                         keypoints=0, backend='sift')))
        rows.append(dict(type='event', event='aa_pivot_recovery_failed', at=timeout, cursor=0))
        with TemporaryDirectory() as directory:
            path = Path(directory)/'trace.jsonl'
            raw = '\n'.join(json.dumps(row) for row in rows).encode()
            path.write_bytes(raw)
            report = replay(path)
            self.assertEqual(path.read_bytes(), raw)
        window = report['reconfirms'][0]
        self.assertEqual(window['failure']['code'], 'reconfirm_timeout')
        self.assertTrue(window['failure']['diagnostics']['gates']['drift'])
        self.assertEqual(window['recorded_fix_reasons']['query_mask_too_small'], 5)
        self.assertTrue(report['source_unchanged'])

    def test_reconfirm_failure_diagnostics_distinguish_timeout_and_drift(self):
        brain = self.exhaust()
        at = brain._reconfirm['deadline'] + .01
        cmd = brain.tick(at, replace(state(at), position=(90., 0.)), [])
        failure = next(e for e in reversed(brain.events) if e['event'] == 'aa_pivot_recovery_failed')
        self.assertEqual(failure['code'], 'reconfirm_timeout')
        self.assertTrue(failure['diagnostics']['gates']['drift'])
        self.assertIn('fix_count', failure['diagnostics']['failed_gates'])
        self.assertNotIn('滑行', cmd.reason)
        brain = self.exhaust()
        brain.tick(.3, replace(state(.3), position=(111., 0.)), [])
        failure = next(e for e in reversed(brain.events) if e['event'] == 'aa_pivot_recovery_failed')
        self.assertEqual(failure['code'], 'stop_drift')
        self.assertTrue(failure['diagnostics']['gates']['reconfirm_time'])

    def test_stationary_diagnostics_report_all_evidence_gates_without_relaxation(self):
        from src.autopilot.camera_course import aa_stationary_evidence
        arrows = [(1.+k*.1, 10.+k*10., 9.) for k in range(5)]
        fixes = [dict(source='sift', captured_at=1.+k*.2, position=(k*3., 0.), sigma=4.) for k in range(3)]
        diagnostics = {}
        self.assertIsNone(aa_stationary_evidence(1.4, 1., arrows, fixes, 1., diagnostics=diagnostics))
        self.assertTrue({'arrow_sigma', 'arrow_spread', 'fix_sigma', 'fix_spread'}
                        <= set(diagnostics['failed_gates']))
        self.assertTrue(diagnostics['gates']['arrow_count'])
        self.assertTrue(diagnostics['gates']['fix_count'])
        json.dumps(diagnostics, allow_nan=False)
        brain = self.exhaust()
        brain.tick(.3, replace(state(.3), position=(90., 0.), speed=float('nan')), fixes)
        self.assertIsNone(brain._reconfirm['quiet_since'])
        self.assertFalse(brain._reconfirm['diagnostics']['gates']['stop_speed'])
        json.dumps(brain._reconfirm['diagnostics'], allow_nan=False)

    def reconfirm_runner(self):
        runner = AAPatrolRunner.__new__(AAPatrolRunner)
        runner.brain = self.exhaust()
        runner.units = runner.brain.g.units
        runner.bcfg = runner.brain.cfg
        runner.clock = FakeClock()
        runner.clock.t = .5
        runner.brain._reconfirm['released_since'] = .3
        runner.brain._reconfirm['quiet_since'] = .3
        runner.act = SimpleNamespace(holding=False)
        runner.est = SimpleNamespace(state=Mock(return_value=replace(state(.5), position=(500., 0.))),
                                    heading=SimpleNamespace(holding=False), pos=Mock())
        runner.pipeline = SimpleNamespace(fix=SimpleNamespace(take=Mock(return_value=None),
                                                            submit=Mock(return_value=True)))
        runner._event = Mock()
        runner._shadow = None
        return runner

    def test_reconfirm_local_fix_freezes_origin_and_preserves_original_frame(self):
        runner = self.reconfirm_runner()
        prior, radius = runner._fix_prior(.49)
        self.assertEqual(prior, (90., 0.))
        runner.est.pos.state_at.assert_not_called()
        frame = object()
        self.assertTrue(runner._submit_fix(frame, .49, (500., 0.), 999., .5))
        args = runner.pipeline.fix.submit.call_args.args
        self.assertEqual(args[0], runner._aa_reconfirm_fix_job)
        self.assertIs(args[1], frame)
        self.assertEqual(args[2:5], (.49, prior, radius))
        self.assertEqual(radius, 10.*runner.units)
        self.assertEqual(runner._last_fix_submit, .5)
        from src.autopilot.localizer import Fix
        runner._fix_job = Mock(return_value=Fix((90., 0.), 1., .49, accepted=True))
        wrapped = args[0](*args[1:])
        runner._fix_job.assert_called_once_with(frame, .49, prior, radius)
        from src.autopilot.runner import AutopilotPatrolRunner
        with patch.object(AutopilotPatrolRunner, '_on_fix', return_value=True) as fused:
            self.assertTrue(runner._on_fix(wrapped))
            fused.assert_called_once_with(wrapped.fix)
        self.assertEqual(runner._event.call_args.args[0]['reason'], 'accepted')
        # KF速度回弹会重置quiet，但同一松键段的新定位仍须反馈；不借此准入重试。
        runner.brain._reconfirm['quiet_since'] = None
        with patch.object(AutopilotPatrolRunner, '_on_fix', return_value=True) as fused:
            self.assertTrue(runner._on_fix(wrapped))
            fused.assert_called_once_with(wrapped.fix)
        # guard切断后的松键代次不能接收旧结果，即使旧结果定位成功。
        runner.brain._reconfirm['released_since'] = .45
        with patch.object(AutopilotPatrolRunner, '_on_fix') as fused:
            self.assertFalse(runner._on_fix(wrapped))
            fused.assert_not_called()
        self.assertEqual(runner._event.call_args.args[0]['reason'], 'stale_reconfirm_context')

    def test_reconfirm_local_fix_rejects_old_future_held_and_expired_frames(self):
        for mode in ('old', 'future', 'pre_release', 'held', 'model_held', 'no_release', 'deadline'):
            with self.subTest(mode=mode):
                runner = self.reconfirm_runner()
                stamp, now = .49, .5
                if mode == 'old':
                    now = .9
                elif mode == 'future':
                    stamp = .51
                elif mode == 'pre_release':
                    stamp = .29
                elif mode == 'held':
                    runner.act.holding = True
                elif mode == 'model_held':
                    runner.est.heading.holding = True
                elif mode == 'no_release':
                    runner.brain._reconfirm['released_since'] = None
                elif mode == 'deadline':
                    now = runner.brain._reconfirm['deadline']
                    stamp = now-.01
                self.assertFalse(runner._submit_fix(object(), stamp, (500., 0.), 999., now))
                runner.pipeline.fix.submit.assert_not_called()

    def test_reconfirm_sampling_does_not_wait_for_kf_low_speed_or_quiet(self):
        for speed in (9., float('nan')):
            with self.subTest(speed=speed):
                runner = self.reconfirm_runner()
                runner.brain._reconfirm['quiet_since'] = None
                runner.est.state.return_value = replace(state(.5), speed=speed)
                self.assertTrue(runner._submit_fix(object(), .49, (500., 0.), 999., .5))
                self.assertEqual(runner.pipeline.fix.submit.call_args.args[-1], .3)
                self.assertIsNone(runner.brain._reconfirm['quiet_since'])

    def test_reconfirm_real_estimator_receives_fixes_before_speed_can_settle(self):
        from collections import deque
        from src.autopilot.estimator import EstimatorConfig, NavEstimator
        from src.autopilot.localizer import Fix
        runner = self.reconfirm_runner()
        runner.est = NavEstimator(EstimatorConfig(units=runner.units, speed=29.72,
            camera_course_sync=True), (90., 0.), 1., .2, camera_yaw=277.)
        runner.est.pos.latest.x[2] = 9.
        runner.brain._reconfirm['released_since'] = None
        runner.brain._reconfirm['quiet_since'] = None
        runner.auto_report = dict(stats=dict(fixes=0, fixes_accepted=0, fixes_fused=0,
                                             fix_reasons={}))
        runner.report = dict(calibration_strategy=dict(minimap_attempts=0, minimap_accepted=0))
        runner.task = SimpleNamespace()
        runner.backend = 'sift'
        runner._raw_fixes = deque(maxlen=24)
        runner._timing = Mock()
        runner._fix_job = lambda frame, stamp, prior, radius: Fix((90., 0.), 1., stamp, accepted=True)
        runner.est.advance(.3)
        runner.brain.tick(.3, runner.est.state(), list(runner.est.recent_fixes))
        recovery = runner.brain._reconfirm
        hard, deadline = runner.brain._recovery_deadline, recovery['deadline']
        self.assertIsNone(recovery['quiet_since'])
        self.assertEqual(recovery['released_since'], .3)
        self.assertGreater(runner.est.state(deadline).speed, runner.bcfg.stop_speed_m*runner.units)
        fused_while_fast = False
        for index in range(1, 23):
            at = round(.3+index*.1, 6)
            runner.clock.t = at
            runner.est.advance(at)
            runner.est.observe_arrow(SimpleNamespace(accepted=True, heading=354., sigma_deg=2.), at)
            if index % 2 == 1:
                fast = runner.est.state().speed > runner.bcfg.stop_speed_m*runner.units
                self.assertTrue(runner._submit_fix(object(), at, (500., 0.), 999., at))
                args = runner.pipeline.fix.submit.call_args.args
                self.assertTrue(runner._on_fix(args[0](*args[1:])))
                fused_while_fast |= fast
            cmd = runner.brain.tick(at, runner.est.state(), list(runner.est.recent_fixes))
            self.assertFalse(cmd.hold)
            self.assertEqual(cmd.yaw_pixels, 0)
            if runner.brain._reconfirm is None:
                break
        self.assertTrue(fused_while_fast)
        self.assertGreaterEqual(runner.auto_report['stats']['fixes_fused'], 3)
        self.assertIsNone(runner.brain._reconfirm)
        self.assertEqual(runner.brain.phase, PIVOT)
        self.assertEqual(runner.brain._recovery_deadline, hard)
        self.assertLess(runner.clock.t, deadline)
        # 静止取证不校正camera、不跳点、不重锚；它只准入一次v5连续W取证。
        self.assertAlmostEqual(runner.est.state().camera_yaw, 277.)
        self.assertEqual(runner.brain.cursor, 0)
        self.assertFalse(runner.brain.passed)
        self.assertFalse(any(e['event'] in ('anchor', 'position_reset', 'camera_course_sync')
                             for e in runner.est.drain_events()))

    def test_reconfirm_fast_or_missing_fixes_never_buy_permission_to_hold(self):
        brain = self.exhaust()
        hard = brain._recovery_deadline
        for at in (.3, .5, .7, .9):
            fixes = [dict(source='sift', captured_at=t, position=(90., 0.), sigma=1.)
                     for t in (.3, .5, .7, .9) if t <= at]
            cmd = brain.tick(at, replace(state(at, camera=277., arrow=354.),
                                        position=(90., 0.), speed=9.), fixes)
            self.assertFalse(cmd.hold)
            self.assertEqual(cmd.yaw_pixels, 0)
            self.assertIsNone(brain._reconfirm['quiet_since'])
            self.assertEqual(brain._reconfirm['released_since'], .3)
            self.assertFalse(brain._reconfirm['diagnostics']['gates']['stop_speed'])
        at = brain._reconfirm['deadline'] + .01
        cmd = brain.tick(at, replace(state(at), position=(90., 0.), speed=9.), [])
        self.assertEqual(cmd.request, 'fail')
        self.assertFalse(cmd.hold)
        self.assertEqual(brain._recovery_deadline, hard)
        self.assertFalse(any(e['event'] == 'aa_pivot_reconfirmed' for e in brain.events))

    def test_reconfirm_late_result_does_not_fuse_or_restart_budget(self):
        from src.autopilot.aa_runner import _AAReconfirmFix
        from src.autopilot.localizer import Fix
        from src.autopilot.runner import AutopilotPatrolRunner
        runner = self.reconfirm_runner()
        recovery = runner.brain._reconfirm
        result = _AAReconfirmFix(Fix((90., 0.), 1., .49, accepted=True),
            runner.brain.cursor, recovery['started'], recovery['deadline'], .3)
        runner.clock.t = recovery['deadline']
        hard = runner.brain._recovery_deadline
        with patch.object(AutopilotPatrolRunner, '_on_fix') as fused:
            self.assertFalse(runner._on_fix(result))
            fused.assert_not_called()
        self.assertEqual(runner.brain._recovery_deadline, hard)
        self.assertEqual(recovery['deadline'], recovery['started'] + AABrain.RECONFIRM_MAX_S)
        self.assertEqual(hard, recovery['started'] + AABrain.RECOVERY_MAX_S)

    def test_short_positive_window_does_not_hide_aging_input_heartbeat(self):
        runner, _ = self.runner()
        runner.guard = GuardState(clock=runner.clock)
        runner._guard_seen = True
        runner._guard_ok_at = runner._resumed_at = 100.
        runner._grace = 4.
        runner.auto_report = {}
        runner._release = Mock()
        runner.clock.t = 101.4
        runner.guard.update(101.3, 'world', 'airborne')
        runner.clock.t = 101.95  # 源已过0.6秒；last_fresh只过0.55秒。
        runner.act.heartbeat_snapshot = lambda: {'heartbeat_age': runner.GUARD_STALE_RELEASE + .1}
        runner._guard_check(runner.clock.t)
        runner._release.assert_called_once_with(runner.clock.t, 'aa_renewal_stale')


if __name__ == '__main__':
    unittest.main()
