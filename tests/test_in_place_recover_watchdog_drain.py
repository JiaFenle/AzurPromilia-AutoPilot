import unittest
from collections import deque
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.autopilot.aa_runner import AAPatrolRunner
from src.autopilot.brain import CRUISE
from src.autopilot.runner import AutopilotPatrolRunner
from src.interaction.flight import DirectionMotion
from src.tasks.onetime.special_kibo_scan_task import NavigationError


class _FakeClock:
    def __init__(self, t=100.0):
        self.t = t

    def perf_counter(self):
        return self.t

    def monotonic(self):
        return self.t

    def sleep(self, dt):
        self.t += dt


class TestInPlaceRecoverWatchdogDrain(unittest.TestCase):
    def test_in_place_recover_drains_stale_watchdog_receipt_before_anchor(self):
        runner = AutopilotPatrolRunner.__new__(AutopilotPatrolRunner)
        runner.scheme_label = "推荐导航"
        runner.clock = _FakeClock(100.0)
        runner.cursor = 2
        runner.route = [{}, {}, {}]
        runner.counter = 0
        runner._held_total = 0.0
        runner._held_accum = 0.0
        runner.PULSE_WINDOW = 1.0
        runner.MAX_REANCHORS = 3
        runner._reanchors = 0
        runner.recovery_enabled = False
        runner.settled_course_enabled = False
        runner._motion_clock_offset = 0.0
        runner.auto_report = {"stats": {"motion_samples": 0, "held_seconds": 0.0}}
        runner._event = MagicMock()

        stale_receipt = DirectionMotion(
            key="W",
            epoch=3,
            previous_key=None,
            pressed_at=90.0,
            sampled_at=99.8,
            elapsed_before=0.0,
            elapsed_after=9.8,
            held_seconds=9.8,
            ended_at=99.8,
            released_at=99.8,
            release_confirmed=True,
            interruption_reason="看门狗心跳超时",
        )
        motion_queue = [stale_receipt]

        def drain_motion():
            items = list(motion_queue)
            motion_queue.clear()
            return items

        runner.flight = SimpleNamespace(
            _held_keys=set(),
            release_all=MagicMock(),
            reset_cancel=MagicMock(),
            drain_direction_motion=drain_motion,
        )
        runner.act = SimpleNamespace(release=MagicMock())
        runner.brain = SimpleNamespace(cursor=2, resume=MagicMock(), _set=MagicMock())
        runner.est = SimpleNamespace(observe_arrow=MagicMock(), on_hold=MagicMock(), state=MagicMock())
        runner.reader = SimpleNamespace(
            read_robust_frame=lambda _f: SimpleNamespace(accepted=True),
            read_frame=lambda _f: SimpleNamespace(accepted=True),
        )
        runner.task = SimpleNamespace(
            log_info=MagicMock(),
            _first_check_input=MagicMock(),
            next_frame=lambda: object(),
            _diagnostic_screen=lambda _f: "world",
            _patrol_press_esc=MagicMock(),
            _patrol_takeoff=MagicMock(),
            _patrol_run_pulses=0,
        )
        runner._default_flight_status = lambda _f: "airborne"
        runner._resume = MagicMock()
        runner._rejoin_pending = None
        runner._rejoin_ready = None
        runner._blind = None
        runner._shape_recover = None

        anchored = []

        def fake_anchor(reason):
            runner._drain(strict=True)
            anchored.append(reason)

        runner._anchor = fake_anchor

        runner._in_place_recover(NavigationError("控制器已取消：看门狗心跳超时"), 1, 3)

        self.assertEqual(anchored, ["in_place_recovery"])
        runner.flight.reset_cancel.assert_called_once()
        self.assertEqual(motion_queue, [])
        self.assertEqual(runner.auto_report["stats"]["motion_samples"], 1)

    def test_in_place_recover_resets_alignment_retry_state(self):
        runner = AutopilotPatrolRunner.__new__(AutopilotPatrolRunner)
        runner.scheme_label = "推荐导航"
        runner.clock = _FakeClock(100.0)
        runner.cursor = 2
        runner.route = [{}, {}, {}]
        runner.counter = 0
        runner._held_total = 0.0
        runner._held_accum = 0.0
        runner.PULSE_WINDOW = 1.0
        runner.MAX_REANCHORS = 3
        runner._reanchors = 0
        runner.recovery_enabled = False
        runner.settled_course_enabled = False
        runner._motion_clock_offset = 0.0
        runner.auto_report = {"stats": {"motion_samples": 0, "held_seconds": 0.0}}
        runner._event = MagicMock()
        runner.flight = SimpleNamespace(
            _held_keys=set(), release_all=MagicMock(), reset_cancel=MagicMock(),
            drain_direction_motion=lambda: [],
        )
        runner.act = SimpleNamespace(release=MagicMock())
        runner.brain = SimpleNamespace(
            cursor=2, resume=MagicMock(), _set=MagicMock(),
            _alignment_deadline=120.0, _alignment_origin=(0.0, 0.0),
            _recovery_deadline=130.0, _reconfirm={'started': 90.0},
            _post_altitude=(2, 95.0), _lost_since=99.0,
            _alignment_cursor=2, _retry_used=True, _yaw_burst=180.0,
            _align_turn_dir=-1, _after_position_reanchor=True,
            _turn_arrows=deque([(99.0, 45.0)]), _recovery_arrows=deque([(99.0, 45.0)]),
        )
        runner.est = SimpleNamespace(observe_arrow=MagicMock(), on_hold=MagicMock(), state=MagicMock())
        runner.reader = SimpleNamespace(
            read_robust_frame=lambda _f: SimpleNamespace(accepted=True),
            read_frame=lambda _f: SimpleNamespace(accepted=True),
        )
        runner.task = SimpleNamespace(
            log_info=MagicMock(), _first_check_input=MagicMock(), next_frame=lambda: object(),
            _diagnostic_screen=lambda _f: "world", _patrol_press_esc=MagicMock(),
            _patrol_takeoff=MagicMock(), _patrol_run_pulses=0,
        )
        runner._default_flight_status = lambda _f: "airborne"
        runner._flight_status = lambda _f: "airborne"
        runner._resume = MagicMock()
        runner._rejoin_pending = None
        runner._rejoin_ready = None
        runner._blind = None
        runner._shape_recover = None
        runner._anchor = MagicMock()

        runner._in_place_recover(NavigationError("控制器已取消：看门狗心跳超时"), 1, 3)

        self.assertFalse(runner.brain._retry_used)
        self.assertEqual(runner.brain._alignment_cursor, 2)
        self.assertEqual(runner.brain._yaw_burst, 0.0)
        self.assertIsNone(runner.brain._align_turn_dir)
        self.assertFalse(runner.brain._after_position_reanchor)
        self.assertEqual(list(runner.brain._turn_arrows), [])
        self.assertEqual(list(runner.brain._recovery_arrows), [])

    def test_pre_capture_heartbeat_renews_w_at_200ms_only_when_guard_fresh(self):
        runner = AAPatrolRunner.__new__(AAPatrolRunner)
        runner.clock = _FakeClock(50.0)
        runner._before_yaw = True
        hold_mock = MagicMock()
        age_box = [0.25]
        runner.act = SimpleNamespace(
            holding=True,
            heartbeat_snapshot=lambda: {"heartbeat_age": age_box[0]},
            hold=hold_mock,
        )
        fresh_box = [True]
        runner.guard = SimpleNamespace(fresh_positive=lambda: fresh_box[0])

        runner._pre_capture_heartbeat(50.0)
        hold_mock.assert_called_once_with(50.0, allow_start=False)

        hold_mock.reset_mock()
        age_box[0] = 0.15
        runner._pre_capture_heartbeat(50.1)
        hold_mock.assert_not_called()

        age_box[0] = 0.30
        fresh_box[0] = False
        runner._pre_capture_heartbeat(50.2)
        hold_mock.assert_not_called()

    def test_poll_vertical_heartbeat_deadline_finishes_at_rest(self):
        from tests.test_aa_altitude_recovery import flight_case

        runner, record = flight_case(5., 2., 'heartbeat_deadline')
        result = runner._poll_vertical(100.0, SimpleNamespace())
        self.assertFalse(result.hold)
        self.assertIsNone(runner._vertical)
        self.assertFalse(runner._vertical_queue)
        self.assertEqual(record['smooth_held_seconds'], 2.0)
        self.assertGreater(record['stationary_compensation_seconds'], 0.)
        runner.flight.hold.assert_called_once()
        self.assertFalse(runner.task._patrol_action_unknown)

    def test_dispatch_late_widens_deadline_and_falls_back_to_stationary(self):
        @dataclass
        class _FakeReceipt:
            action_token: int = 1
            direction_epoch: int = 29
            direction: str = "ascend"
            requested_seconds: float = 2.92
            status: str = "ended"
            reason: str = "dispatch_late"
            dispatch_started_at: float = 100.0
            down_confirmed: bool = True
            release_confirmed: bool = True
            vertical_owned: bool = False
            held_seconds: float = 0.0

        runner = AAPatrolRunner.__new__(AAPatrolRunner)
        runner.clock = _FakeClock(100.0)
        runner._vertical_sequence = 0
        runner._vertical = None
        runner._vertical_interrupted = False
        runner._control_frame_stamp = 100.0
        runner._terrain_alt = None
        runner._event = MagicMock()
        runner._sdiag = MagicMock()
        runner._check_context = MagicMock()
        runner._live_vertical_evidence = lambda *_a, **_kw: None
        runner._vertical_source_deadline = lambda _st: 110.0
        runner._vertical_path_block = lambda *_a, **_kw: None
        runner._scale_smooth_altitude_seconds = lambda sec: round(sec * 1.123, 2)
        runner._ALTITUDE_MODE_REASONS = {"dispatch_not_confirmed": "err", "guarded_dispatch": "ok"}
        runner._vertical_coord = lambda: SimpleNamespace(build_active_guard=lambda _a, _d: (lambda: True))
        runner.auto_report = {"route_id": "qs-sv-003", "altitude_actions": []}
        runner.route = [{"id": "qs-sv-003-w0"}]
        runner.brain = SimpleNamespace(cursor=1, phase=CRUISE)
        runner.task = SimpleNamespace(
            log_info=MagicMock(),
            _patrol_action_unknown=set(),
        )
        runner.flight = SimpleNamespace(
            _held_keys=set(),
            release_all=MagicMock(),
            vertical_hold_snapshot=lambda: None,
        )

        record = {"route_id": "qs-sv-003"}
        runner._vertical_queue = deque([{
            "cursor": 0,
            "epoch": 1,
            "seconds": 2.6,
            "pre_dispatch_brake_deadline": None,
            "record": record,
        }])

        captured_deadlines = []

        def fake_start_vertical(direction, secs, tok, *, active_guard, admission_deadline):
            captured_deadlines.append(admission_deadline - 100.0)
            return _FakeReceipt()

        runner.act = SimpleNamespace(stats={"holds": 1}, start_vertical=fake_start_vertical)
        runner._fallback_vertical_to_stationary = MagicMock()

        st = SimpleNamespace(position=(0.0, 0.0), arrow_heading=90.0)
        cmd = SimpleNamespace(hold=True, continue_only=True, brake=False, request=None)
        runner._start_vertical(100.0, st, cmd)

        self.assertEqual(len(captured_deadlines), 1)
        self.assertGreaterEqual(captured_deadlines[0], 0.30)
        runner._fallback_vertical_to_stationary.assert_called_once()
        kwargs = runner._fallback_vertical_to_stationary.call_args.kwargs
        self.assertEqual(kwargs["reason"], "dispatch_late")
        self.assertTrue(kwargs["allow_reset_cancel"])


if __name__ == "__main__":
    unittest.main()
