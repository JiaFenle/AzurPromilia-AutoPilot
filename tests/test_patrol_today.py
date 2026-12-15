"""今日批次与接回回归。只使用临时记录、虚拟时钟和内存按键。"""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

from src.map.patrol_today import build_today_plan, retry_queue
from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask
from src.autopilot.aa_rejoin import FrozenLeg
from tests.test_ordinary_rejoin import OrdinaryRig
from tests.test_aa_altitude_recovery import flight_case


class TodayRetryTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.maps = {'a': NS(name='甲'), 'b': NS(name='乙')}
        self.routes = [dict(id=k) for k in ('same', 'failed', 'new', 'missed', 'done')]
        self.selected = {'a': ['done', 'new', 'same', 'new'], 'b': ['same']}

    def report(self, key, mid, success=(), failures=(), stopped=None, days=0):
        folder = self.root / 'checkpoints/short_full_patrol' / key
        folder.mkdir(parents=True)
        stamp = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
        (folder / 'summary.json').write_text(json.dumps(dict(
            map_id=mid, route_source={'kind': 'full_map'}, finished_at=stamp,
            routes_completed=[dict(route_id=k, status='complete') for k in success],
            routes_failed=[dict(route_id=k) for k in failures],
            autopilot_routes=[dict(route_id=stopped, status='NavigationError')] if stopped else []
        )), encoding='utf8')

    def plan(self):
        return build_today_plan(self.root, 'a', self.selected, self.maps, lambda mid: self.routes)

    def test_union_by_day_map_and_route_success_wins(self):
        self.report('yesterday', 'a', ['new'], ['missed'], days=1)
        self.report('early', 'a', ['same'], ['done', 'failed', 'removed'])
        self.report('later', 'a', ['done'], ['failed'], 'missed')
        plan = self.plan()
        self.assertEqual(retry_queue(plan), [('a', '甲', ['new', 'failed', 'missed']), ('b', '乙', ['same'])])
        self.assertEqual([r['failed'] for r in plan['routes']], [False, True, True, False])
        self.assertEqual(self.selected['a'], ['done', 'new', 'same', 'new'])
        self.report('fixed', 'a', ['failed'])
        self.assertNotEqual(self.plan()['token'], plan['token'])

    def test_route_indicators_use_current_map_and_success_overrides_failure(self):
        self.report('old', 'a', ['new'], days=1)
        self.report('other-map', 'b', ['same', 'new'])
        self.report('first', 'a', ['done'], ['same'], stopped='failed')
        plan = self.plan()
        self.assertEqual(plan['map_id'], 'a')
        self.assertEqual(plan['route_status'], {'done': 'complete', 'same': 'failed', 'failed': 'failed'})
        self.report('retried', 'a', ['same'])
        self.assertEqual(self.plan()['route_status']['same'], 'complete')
        self.assertEqual(self.plan()['routes'][0]['id'], 'new')
        self.selected = {'b': ['same']}
        other = build_today_plan(self.root, 'b', self.selected, self.maps, lambda mid: self.routes)
        self.assertEqual(other['route_status'], {'same': 'complete', 'new': 'complete'})

    def test_no_implicit_run_all_and_no_replay_of_deleted_or_farm(self):
        self.selected = {}
        self.routes.append(dict(id='farm', route_kind='farm'))
        self.report('one', 'a', failures=['farm', 'gone'])
        with self.assertRaises(ValueError):
            retry_queue(self.plan())
        self.report('two', 'a', failures=['failed'])
        self.assertEqual(retry_queue(self.plan()), [('a', '甲', ['failed'])])
        with self.assertRaises(ValueError):
            retry_queue(dict(self.plan(), day='2000-01-01'))

    def test_once_only_restores_autosave_selection_even_on_exception(self):
        self.report('early', 'a', ['done', 'same'])
        for second, throw in [(False, False), (True, False), (True, True)]:
            with self.subTest(second=second, throw=throw):
                task = object.__new__(SpecialKiboScanTask)
                task.info = {}
                task._reset_run = task._apply_game_locale = task.log_info = task._cleanup = Mock()
                task.enabled = True
                task.exit_event = NS(is_set=lambda: False)
                cfg = {'运行模式': '全地图巡航', '地图': '甲', '巡航航线': ['done', 'new', 'same'], '巡航循环次数': 4}
                task.config = cfg
                plan = self.plan()
                if not second:
                    plan['routes'] = [row for row in plan['routes'] if row['map_id'] == 'a']
                task._patrol_today_once = plan
                seen = []
                def run(full_map):
                    self.assertTrue(full_map)
                    self.assertIsNot(task.config, cfg)
                    seen.append((task.config['地图'], task.config['巡航航线']))
                    if throw:
                        raise RuntimeError('interrupted')
                task._run_short_patrol = run
                if throw:
                    with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                        task.run()
                else:
                    task.run()
                self.assertIs(task.config, cfg)
                self.assertIsNone(task._patrol_today_once)
                self.assertEqual(seen, [('甲', ['new'])] + ([('乙', ['same'])] if second and not throw else []))


class NavigationRetryTests(TestCase):
    def test_short_reanchored_leg_never_compared_to_old_origin(self):
        rig = OrdinaryRig(self)
        r = rig.r
        leg = FrozenLeg(r, rig.base)
        r.auto_report['stopped_recovery'] = dict(attempts=[], spent_seconds=2., last_resume=(r.brain.cursor, 20.07),
            resume_leg=((-100., 0.), leg.geometry[-1]))
        self.assertEqual(rig.run()['state'], 'ready')
        self.assertEqual(r.auto_report['stopped_recovery']['resume_leg'], leg.geometry)
        self.assertIn(('down', 's'), [e[:2] for e in rig.edges])
        self.assertEqual(sum(e[:2] == ('down', 'w') for e in rig.edges), 1)

    def test_budget_renews_at_next_cursor_only(self):
        rig = OrdinaryRig(self)
        r = rig.r
        r.auto_report['stopped_recovery'] = dict(attempts=[], spent_seconds=24.01, last_resume=None,
                                                  budget_cursor=r.brain.cursor)
        with self.assertRaisesRegex(Exception, 'rejoin_budget_exhausted'):
            rig.run()
        r.auto_report['stopped_recovery']['budget_cursor'] -= 1
        self.assertEqual(rig.run()['state'], 'ready')
        self.assertLess(r.auto_report['stopped_recovery']['spent_seconds'], 4.)

    def test_near_threshold_needs_fresh_position_evidence(self):
        rig = OrdinaryRig(self)
        r = rig.r
        leg = FrozenLeg(r, rig.base)
        r.auto_report['stopped_recovery'] = dict(attempts=[], spent_seconds=0., last_resume=(r.brain.cursor, leg.distance-8.38),
            resume_leg=leg.geometry)
        rig.xy[0] += 2.
        self.assertEqual(rig.run()['state'], 'ready')
        self.assertGreaterEqual(r.auto_report['stopped_recovery']['last_resume'][1], leg.distance+.62)

    def test_fresh_control_only_no_stale_or_concurrent_ocr(self):
        rig = OrdinaryRig(self)
        r = rig.r
        r.task._diagnostic_screen = Mock(return_value='world')
        r.pipeline = NS(slow=NS(idle=False))
        rig.advance(.8)
        r._refresh_control_guard(None, rig.now)
        r.pipeline.slow.idle = True
        r._refresh_control_guard(None, rig.now-.5)
        r.task._diagnostic_screen.assert_not_called()
        r._refresh_control_guard(None, rig.now)
        self.assertTrue(r.guard.fresh_positive())
        rig.advance(.9)
        r.task._diagnostic_screen.return_value = 'bigmap'
        r._refresh_control_guard(None, rig.now)
        self.assertFalse(r.guard.fresh_positive())

    def test_watchdog_post_release_is_not_a_second_vertical_action(self):
        reason = 'no_post_release_frame'
        r, rec = flight_case(2.54, 2.562, reason)
        r.act._task_stopped = lambda: False
        r.act.input_allowed = lambda _: True
        r.act.cancelled = lambda: bool(r.flight.interruption_reason)
        r.flight.interruption_reason = reason
        r.flight.reset_cancel.side_effect = lambda: setattr(r.flight, 'interruption_reason', None)
        r._drain = Mock()
        r._poll_vertical(100., NS())
        self.assertEqual(rec['status'], 'completed')
        r.flight.hold.assert_not_called()
        r.flight.reset_cancel.assert_called_once()
