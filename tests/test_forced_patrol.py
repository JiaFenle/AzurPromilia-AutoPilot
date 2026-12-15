"""Exercise the real API and engine with no game, capture or input."""
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from skibo.engine import EngineRuntime
from skibo.patrol_loop import PatrolLoop
from skibo.server.api import Api


class ForcedPatrolTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        runtime = self.runtime = EngineRuntime(root)
        config = {'地图': 'test', '巡航航线': ['r'], '运行模式': '全地图巡航',
                  '扫描方式': '航点位巡航', '巡航循环次数': 7}
        task = runtime.task = SimpleNamespace(config=config, default_config={}, enabled=False, paused=False, info={})
        runner = runtime.runner = SimpleNamespace(thread=None, stop=Mock(return_value=True))
        self.starts = []
        self.finish = threading.Event()
        self.addCleanup(self.finish.set)
        self.addCleanup(runtime.stop)

        def start():
            self.starts.append(task._forced_patrol_round)
            task.enabled = True

            def run():
                try:
                    if len(self.starts) == 1:
                        raise RuntimeError('simulated navigation failure')
                except RuntimeError:
                    pass
                finally:
                    task.enabled = False
                    self.finish.wait(2)

            runner.thread = threading.Thread(target=run)
            runner.thread.start()
            return True

        runner.start = start
        runtime._run_action = lambda name, fn: (fn(), True)[1]
        api = self.api = Api(runtime, root)
        api.gates = lambda: {'rows': []}
        api._resolve_task_map = lambda value: ('test', None)
        api._start_resources_busy = lambda: False
        self.route = {'id': 'r'}
        api._vd = lambda: SimpleNamespace(route_store_state=lambda mid: {'routes': [self.route]})
        self.enterContext(patch.object(PatrolLoop, 'delay', 0.05))
        self.shutdown = self.enterContext(patch('skibo.patrol_loop.request_shutdown'))
        self.enterContext(patch.object(PatrolLoop, 'countdown', 0.2))

    def wait_for(self, condition):
        until = time.monotonic() + 2
        while not condition():
            self.assertLess(time.monotonic(), until)
            time.sleep(0.01)

    def begin(self, count):
        result = self.api.command('start', forced_rounds=count)
        self.assertTrue(result['ok'], result)

    def offline_runner(self, trace):
        from src.core.task_engine import TaskRunner

        task = self.runtime.task
        task.name = 'offline-patrol'
        task.metadata_only = False
        task.exit_event = threading.Event()
        task._interaction = None
        task.prepare_capture = Mock()
        task.unpause = Mock()
        task.disable = Mock()
        task.log_error = Mock()
        task._capture = SimpleNamespace(close=lambda: trace.append('清理'))
        self.runtime.runner = TaskRunner(task)
        return task

    def offline_http(self, trace):
        from fastapi.testclient import TestClient
        from skibo.server.app import create_app
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask

        task = self.offline_runner(trace)
        task.config['循环完成后自动关机'] = True
        task._apply_game_locale = task._clear_patrol_live_plan = task._reset_run = Mock()
        task.log_info = Mock()
        task.info_set = task.info.__setitem__
        task._cleanup = Mock()
        task.sleep = Mock()
        task.interaction = task._interaction = Mock()
        task.run = lambda: SpecialKiboScanTask.run(task)
        # Exercise the actual asynchronous action queue and in-process HTTP endpoint.
        del self.runtime._run_action
        with patch('skibo.server.app.Api', return_value=self.api):
            app = create_app(self.runtime, self.api.root, token='offline')
        client = TestClient(app, base_url='http://127.0.0.1', headers={'X-Kibo-Token': 'offline'})
        self.addCleanup(client.close)

        def drain():
            self.runtime.stop()
            worker = self.runtime._action_thread
            if worker:
                worker.join(2)

        self.addCleanup(drain)
        return task, client

    def test_http_today_is_single_use_does_not_start_all_or_shutdown(self):
        trace = []
        task, client = self.offline_http(trace)
        library = [dict(id='r'), dict(id='second')]
        self.api._vd = lambda: SimpleNamespace(maps={'test': SimpleNamespace(name='test')},
                                                route_store_state=lambda mid: {'routes': library})
        task._run_short_patrol = lambda full_map: trace.append(list(task.config['巡航航线']))
        preview = client.get('/api/patrol/retry-today')
        self.assertEqual(preview.status_code, 200, preview.text)
        body = {'retry_today': preview.json()['token']}
        task.config['巡航航线'] = ['second']
        self.assertEqual(client.post('/api/engine/start', json=body).status_code, 400)
        task.config['巡航航线'] = ['r']
        self.assertEqual(client.post('/api/engine/start', json=dict(body, forced_rounds=2)).status_code, 400)
        self.assertFalse(trace)
        result = client.post('/api/engine/start', json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.wait_for(lambda: '清理' in trace)
        self.assertEqual(trace, [['r'], '清理'])
        self.assertIsNone(task._patrol_today_once)
        self.assertIsNone(self.runtime._patrol_loop)
        self.shutdown.assert_not_called()

    def test_http_watchdog_restart_then_shutdown(self):
        from src.interaction.flight import FlightController
        from src.tasks.onetime.special_kibo_scan_task import NavigationError, SpecialKiboScanTask

        trace = []
        task, client = self.offline_http(trace)
        task.config['看门狗自恢复次数'] = 4
        self.shutdown.side_effect = lambda: trace.append('关机')

        def route(full_map):
            trace.append('起点')
            task._flight = flight = FlightController(task)
            if trace.count('起点') == 1:
                flight._held_keys.add(flight.forward_key)
                task.interaction.send_key_up.return_value = True
                flight._key_interactions[flight.forward_key] = (task.interaction, True, 0)
                flight._verified_at -= flight.HEARTBEAT_SECONDS + 1
            if not flight.verify():
                if not SpecialKiboScanTask._patrol_recover_direction_heartbeat(task, 4):
                    trace.append(flight.interruption_reason)
                    raise NavigationError(flight.interruption_reason)
            trace.append('终点')

        task._run_short_patrol = route
        with patch.object(FlightController, '_allowed', return_value=True):
            response = client.post('/api/engine/start', json={'forced_rounds': 2})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['snapshot']['patrol_loop']['total'], 2)
            self.wait_for(lambda: self.runtime._patrol_loop is None)
        self.assertEqual(trace, ['起点', '看门狗心跳超时', '清理', '起点', '终点', '清理', '关机'])
        self.assertEqual(task._cleanup.call_count, 2)
        task.log_info.assert_any_call('任务停止: 看门狗心跳超时', notify=True)
        task.log_error.assert_not_called()
        self.assertEqual(task.config['巡航循环次数'], 7)
        self.shutdown.assert_called_once()
        snapshot = client.get('/api/snapshot').json()['snapshot']
        self.assertNotIn('patrol_loop', snapshot)
        self.assertNotIn('shutdown_remaining', snapshot)
        self.assertFalse(snapshot['enabled'])

    def test_http_regular_loop_cancel_shutdown(self):
        trace = []
        task, client = self.offline_http(trace)
        task.config['巡航循环次数'] = 3
        task._run_short_patrol = lambda full_map: trace.append('巡航')
        for value in (-1, True, 1000):
            self.assertEqual(client.post('/api/engine/start', json={'forced_rounds': value}).status_code, 422)
        self.assertEqual(client.post('/api/engine/start', json={}).status_code, 200)
        self.wait_for(lambda: self.runtime.snapshot().get('shutdown_remaining'))
        snapshot = client.get('/api/snapshot').json()['snapshot']
        self.assertTrue(snapshot['preparing'])
        self.assertGreater(snapshot['shutdown_remaining'], 0)
        self.assertEqual(trace, ['巡航'] * 3 + ['清理'])
        result = client.post('/api/engine/stop', json={})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotIn('shutdown_remaining', result.json()['snapshot'])
        time.sleep(0.3)
        self.shutdown.assert_not_called()

    def test_watchdog_timeout_after_recovery_budget_restarts_patrol(self):
        from src.interaction.flight import FlightController
        from src.tasks.onetime.special_kibo_scan_task import NavigationError, SpecialKiboScanTask

        trace = []
        task = self.offline_runner(trace)
        task.interaction = task._interaction = Mock()
        task.config['看门狗自恢复次数'] = 4
        controllers = []

        def patrol():
            flight = task._flight = FlightController(task)
            controllers.append(flight)
            trace.extend(['A', 'B'])
            if len(controllers) == 1:
                # Only simulate the held key and elapsed time. verify() performs the real expiry check.
                flight._held_keys.add(flight.forward_key)
                task.interaction.send_key_up.return_value = True
                flight._key_interactions[flight.forward_key] = (task.interaction, True, 0)
                flight._verified_at -= flight.HEARTBEAT_SECONDS + 1
            try:
                if not flight.verify():
                    if not SpecialKiboScanTask._patrol_recover_direction_heartbeat(task, recoveries=4):
                        raise NavigationError(f'连续巡航输入被中断（{flight.interruption_reason}）')
                trace.append('C')
            except NavigationError as exc:
                # The patrol task handles NavigationError locally and returns normally.
                trace.append(str(exc))

        task.run = patrol
        with patch.object(FlightController, '_allowed', return_value=True):
            self.begin(2)
            self.wait_for(lambda: self.runtime._patrol_loop is None)
        task.log_error.assert_not_called()
        self.assertEqual(trace, ['A', 'B', '连续巡航输入被中断（看门狗心跳超时）', '清理',
                                 'A', 'B', 'C', '清理'])
        self.assertEqual(len(controllers), 2)
        task.interaction.send_key_up.assert_called_once_with(controllers[0].forward_key)
        self.assertFalse(controllers[0]._held_keys)
        self.assertIsNone(controllers[1].interruption_reason)
        self.assertFalse(task.enabled)

    def test_real_runner_restarts_at_first_waypoint_after_error(self):
        trace = []
        task = self.offline_runner(trace)

        def patrol():
            for point in ('A', 'B', 'C'):
                trace.append(point)
                if point == 'B' and trace.count('A') == 1:
                    raise RuntimeError('模拟航点 B 失败')

        task.run = patrol
        self.begin(2)
        self.wait_for(lambda: self.runtime._patrol_loop is None)
        task.log_error.assert_called_once()
        self.assertIn('模拟航点 B 失败', task.log_error.call_args.args[0])
        self.assertEqual(trace, ['A', 'B', '清理', 'A', 'B', 'C', '清理'])
        self.assertFalse(task.enabled)
        self.assertFalse(self.runtime.runner.thread.is_alive())

    def test_shutdown_once_after_final_error_and_cleanup(self):
        trace = []
        task = self.offline_runner(trace)
        task.config.update({'巡航循环次数': 0, '循环完成后自动关机': True})

        def fail():
            trace.append('报错')
            raise RuntimeError('看门狗心跳超时')

        task.run = fail
        self.shutdown.side_effect = lambda: trace.append('关机')
        self.begin(3)
        self.wait_for(lambda: self.runtime._patrol_loop is None)
        self.assertEqual(trace, ['报错', '清理'] * 3 + ['关机'])
        self.shutdown.assert_called_once()
        self.assertEqual(task.log_error.call_count, 3)

    def test_regular_failure_counts_down_without_restarting(self):
        trace = []
        task = self.offline_runner(trace)
        task.config['循环完成后自动关机'] = True
        task.run = Mock(side_effect=RuntimeError('巡航熔断'))
        self.assertTrue(self.api.command('start')['ok'])
        self.wait_for(lambda: self.runtime.snapshot().get('shutdown_remaining') == 1)
        self.assertEqual(trace, ['清理'])
        self.wait_for(lambda: self.runtime._patrol_loop is None)
        task.run.assert_called_once()
        self.shutdown.assert_called_once()

    def test_regular_success_waits_for_cleanup(self):
        task = self.runtime.task
        task.config['循环完成后自动关机'] = True
        task.config['巡航循环次数'] = 1
        self.starts.append(False)  # The fixture only fails its first attempt.
        self.assertTrue(self.api.command('start')['ok'])
        self.assertNotIn('shutdown_remaining', self.runtime.snapshot())
        self.finish.set()
        self.wait_for(lambda: self.runtime._patrol_loop is None)
        self.shutdown.assert_called_once()

    def test_interrupt_between_rounds_cancels_shutdown(self):
        self.runtime.task.config['循环完成后自动关机'] = True
        self.finish.set()
        with patch.object(PatrolLoop, 'delay', 0.4):
            self.begin(2)
            self.wait_for(lambda: self.runtime.snapshot()['patrol_loop']['waiting'])
            self.runtime.stop()
            time.sleep(0.5)
        self.assertEqual(self.starts, [True])
        self.shutdown.assert_not_called()

    def test_cancel_pending_shutdown(self):
        self.finish.set()
        self.runtime.task.config['循环完成后自动关机'] = True
        for stop in (self.runtime.stop, self.runtime.panic_stop):
            self.begin(1)
            self.wait_for(lambda: self.runtime.snapshot().get('shutdown_remaining') == 1)
            stop()
            self.assertNotIn('shutdown_remaining', self.runtime.snapshot())
            time.sleep(0.3)
            self.shutdown.assert_not_called()

    def test_no_shutdown_when_disabled_or_infinite(self):
        self.finish.set()
        self.begin(1)
        self.wait_for(lambda: self.runtime._patrol_loop is None)
        self.runtime.task.config['循环完成后自动关机'] = True
        self.begin(0)
        self.wait_for(lambda: len(self.starts) >= 3)
        self.runtime.stop()
        self.runtime.task.config['巡航循环次数'] = 0
        self.assertTrue(self.api.command('start')['ok'])
        self.assertIsNone(self.runtime._patrol_loop)
        self.shutdown.assert_not_called()

    def test_full_cleanup_then_restart_and_restore(self):
        self.begin(3)
        time.sleep(0.15)
        self.assertEqual(self.starts, [True])
        self.finish.set()
        self.wait_for(lambda: self.runtime._patrol_loop is None)
        self.assertEqual(self.starts, [True] * 3)
        self.assertEqual(self.runtime.task.config['巡航循环次数'], 7)
        self.assertTrue(self.api.command('start')['ok'])
        self.assertFalse(self.starts[-1])

    def test_stop_and_panic_between_rounds(self):
        self.finish.set()
        for stop in (self.runtime.stop, self.runtime.panic_stop):
            self.begin(0)
            self.wait_for(lambda: self.runtime.snapshot()['patrol_loop']['waiting'])
            self.assertFalse(self.api.command('start')['ok'])
            stop()
            self.assertNotIn('patrol_loop', self.runtime.snapshot())
            time.sleep(0.15)
        self.assertEqual(self.starts, [True, True])

    def test_reject_farm_and_non_patrol(self):
        self.route['farm_profile'] = {}
        self.assertIn('刷闪', self.api.command('start', forced_rounds=2)['error'])
        for count in (-1, True, 1000):
            self.assertFalse(self.api.command('start', forced_rounds=count)['ok'])
        self.assertFalse(self.api.command('start', forced_rounds=2, recovery_token='a'*64)['ok'])
        self.assertFalse(self.starts)
