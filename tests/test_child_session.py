import asyncio
from http.client import HTTPConnection
import io
import json
import os
import queue
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from starlette.responses import JSONResponse, StreamingResponse
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from skibo.child_session import (ChildSessionConfig, ChildSessionManager, DEFAULT_CONFIG,
                                 HostCommandError, WorkerLifetime)
from skibo.child_session_gateway import ApapHostDispatcher, TOKEN_HEADER


PARENT_TOKEN = 'test-parent'


def http(port, path, *, method='GET', token=PARENT_TOKEN, body=None, headers=None, chunked=False):
    outgoing = dict(headers or {})
    if token is not None:
        outgoing[TOKEN_HEADER] = token
    if isinstance(body, dict):
        outgoing['Content-Type'] = 'application/json'
        body = json.dumps(body).encode()
    conn = HTTPConnection('127.0.0.1', port, timeout=8)
    try:
        conn.request(method, path, body=body, headers=outgoing, encode_chunked=chunked)
        response = conn.getresponse()
        return response.status, response.headers, response.read()
    finally:
        conn.close()


@contextmanager
def serve(app, port=0):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', port))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port,
                                           log_config=None, access_log=False, ws='websockets-sansio',
                                           timeout_graceful_shutdown=2))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        if not server.started:
            raise RuntimeError('test server startup failed')
        yield port, server, thread
    finally:
        server.should_exit = True
        thread.join(6)
        if thread.is_alive():
            raise RuntimeError('test server did not shut down')


class StdioProcess:
    def __init__(self):
        self.output = queue.Queue()
        self.stdout = self.lines()
        self.stderr = io.StringIO()
        self.stdin = Mock()
        self.stdin.write.side_effect = self.write
        self.requests = []
        self.done = False

    def lines(self):
        while (line := self.output.get()) is not None:
            yield line

    def poll(self):
        return 0 if self.done else None

    def wait(self, timeout):
        return 0

    def write(self, line):
        request = json.loads(line)
        self.requests.append(request)
        self.output.put('not json\n')
        self.output.put(json.dumps({'type': 'event', 'event': 'log', 'level': 'info',
                                    'message': 'host event'}) + '\n')
        self.output.put(json.dumps({'type': 'event', 'event': 'state_changed', 'state': 'connected',
                                    'session_id': 7, 'preview_visible': True}) + '\n')
        self.output.put(json.dumps({'type': 'response', 'id': 'unrelated', 'ok': False}) + '\n')
        self.output.put(json.dumps({'type': 'response', 'id': request['id'], 'ok': True,
                                    'data': {'session_id': 7}, 'error': None}) + '\n')
        if request['cmd'] == 'shutdown':
            self.done = True
            self.output.put(None)


class ChildSessionTests(unittest.TestCase):
    def test_config_validation_defaults_and_persistence(self):
        with tempfile.TemporaryDirectory() as temp:
            config = ChildSessionConfig(temp)
            self.assertEqual(config.values, DEFAULT_CONFIG)
            config.save({'mode': 'child', 'width': 1280})
            with self.assertRaises(ValueError):
                config.save({'auto_launch_game': 1})
            with self.assertRaises(ValueError):
                config.save({'width': 0})
            with self.assertRaises(ValueError):
                config.save({'mode': 'other'})
            self.assertEqual(ChildSessionConfig(temp).values, {**DEFAULT_CONFIG, 'mode': 'child', 'width': 1280})
            self.assertEqual(list(config.path.parent.iterdir()), [config.path])

    def test_host_stdio_matches_ids_and_consumes_async_events(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = ChildSessionManager(temp, temp)
            manager.host.exe.parent.mkdir()
            manager.host.exe.touch()
            process = StdioProcess()
            with patch('skibo.child_session.subprocess.Popen', return_value=process) as popen:
                self.assertEqual(manager.host.request('status'), {'session_id': 7})
                manager.host.close(False)
            self.assertEqual(manager.session_id, 7)
            self.assertTrue(manager.preview_visible)
            self.assertEqual(manager.logs[0]['message'], 'host event')
            self.assertEqual([r['cmd'] for r in process.requests], ['status', 'shutdown'])
            self.assertNotEqual(process.requests[0]['id'], process.requests[1]['id'])
            self.assertEqual(popen.call_args.args[0][1:], ['--parent-pid', str(os.getpid())])
            process.stdin.close.assert_called()
            self.assertTrue(process.stderr.closed)

    def test_host_error_reads_message_field_and_launch_failure_cleans_up_session(self):
        class FailingLaunchProcess(StdioProcess):
            def write(self, line):
                request = json.loads(line)
                self.requests.append(request)
                cmd = request['cmd']
                if cmd == 'check_env':
                    self.output.put(json.dumps({'type': 'response', 'id': request['id'], 'ok': True,
                                                'data': {'is_ready': True}}) + '\n')
                elif cmd == 'connect':
                    self.output.put(json.dumps({'type': 'response', 'id': request['id'], 'ok': True,
                                                'data': {'session_id': 8, 'preview_visible': False}}) + '\n')
                elif cmd == 'launch':
                    self.output.put(json.dumps({'type': 'response', 'id': request['id'], 'ok': False,
                                                'message': 'Desktop token not ready'}) + '\n')
                else:
                    self.output.put(json.dumps({'type': 'response', 'id': request['id'], 'ok': True}) + '\n')
                    if cmd == 'shutdown':
                        self.done = True
                        self.output.put(None)

        with tempfile.TemporaryDirectory() as temp:
            manager = ChildSessionManager(temp, temp)
            manager.host.exe.parent.mkdir()
            manager.host.exe.touch()
            process = FailingLaunchProcess()
            with (patch('skibo.child_session.subprocess.Popen', return_value=process),
                  patch('skibo.child_session._worker_port', return_value=18766)):
                with self.assertRaises(HostCommandError) as ctx:
                    manager.connect()
                manager.host.close(False)
            self.assertEqual(str(ctx.exception), 'Desktop token not ready')
            self.assertEqual(manager.last_error, 'Desktop token not ready')
            self.assertIsNone(manager.worker_port)
            self.assertIsNone(manager.session_id)
            self.assertEqual([r['cmd'] for r in process.requests], ['check_env', 'connect', 'launch', 'disconnect', 'shutdown'])

    def test_child_worker_cli_and_parent_watchdog(self):
        import app_desktop

        with patch.object(sys, 'argv', ['app_desktop.py', '--child-worker', '--parent-pid', '42']):
            args = app_desktop._parse_args()
        self.assertTrue(args.real and args.serve_only)
        process = Mock()
        process.exited.return_value = True
        with patch('skibo.child_session.ProcessWatch', return_value=process) as watch:
            worker = WorkerLifetime(42)
            self.assertTrue(worker.stopping.wait(1))
        watch.assert_called_once_with(42)
        process.close.assert_called_once()


    def test_desktop_entry_in_child_mode_never_constructs_engine(self):
        import app_desktop

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ChildSessionConfig(root).save({'mode': 'child'})
            (root / 'index.html').touch()
            server = SimpleNamespace(should_exit=False, _kibo_thread=Mock(is_alive=Mock(return_value=False)))
            args = ['app_desktop.py', '--real', '--serve-only', '--data-root', str(root), '--token', PARENT_TOKEN]
            with (patch.object(sys, 'argv', args), patch.object(app_desktop, 'DIST', root),
                  patch.object(app_desktop, 'is_admin', return_value=True),
                  patch.object(app_desktop.os, 'chdir'),
                  patch.object(app_desktop, '_make_runtime') as make,
                  patch.object(app_desktop, '_start_server', return_value=server) as start,
                  patch('src.core.logger.configure_session_log', return_value=(None, root / 'test.log'))):
                self.assertEqual(app_desktop.main(), 0)
            make.assert_not_called()
            self.assertIsInstance(start.call_args.args[0], ApapHostDispatcher)
            self.assertEqual(start.call_args.args[0].manager.mode, 'child')
            self.assertTrue(server.should_exit)

    def test_worker_health_and_shutdown_use_the_worker_token(self):
        from skibo.server.app import create_app
        from skibo.server.mock_runtime import MockRuntime

        with tempfile.TemporaryDirectory() as temp:
            runtime = MockRuntime(Path(temp))
            stop = threading.Event()
            app = create_app(runtime, Path(temp), readonly=True, token='worker-only', child_worker_stop=stop)
            with serve(app) as (port, _, _):
                self.assertEqual(http(port, '/api/health', token=None)[0], 401)
                code, _, raw = http(port, '/api/health', token='worker-only')
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)['worker_pid'], os.getpid())
                endpoint = '/api/child-worker/shutdown?require_idle=true'
                self.assertEqual(http(port, endpoint, method='POST')[0], 401)
                with patch.object(runtime, 'snapshot', return_value={'paused': True}):
                    self.assertEqual(http(port, endpoint, method='POST', token='worker-only')[0], 409)
                self.assertFalse(stop.is_set())
                with patch.object(runtime, '_is_busy', return_value=False, create=True):
                    self.assertEqual(http(port, endpoint, method='POST', token='worker-only')[0], 200)
                self.assertTrue(stop.is_set())


class FakeWorkerHost:
    def __init__(self, manager, events, stack):
        self.exe = Path('missing-test-native-host.exe')
        self.manager = manager
        self.events = events
        self.stack = stack
        self.running = False
        self.server = None
        self.thread = None
        self.launch_commands = []

    def request(self, cmd, **fields):
        if cmd == 'check_env':
            return {'is_ready': True}
        if cmd == 'connect':
            self.events.append('connect')
            return {'session_id': 7, 'preview_visible': fields['show_preview']}
        if cmd == 'launch':
            self.launch_commands.append(fields)
            if not fields['no_window']:
                return {}
            self.events.append('worker.launch')
            app = FastAPI()
            token = self.manager.worker_token

            @app.get('/api/health')
            async def health(request: Request):
                if request.headers.get(TOKEN_HEADER) != token:
                    return JSONResponse({}, 401)
                return {'ok': True, 'worker_pid': 321, 'worker': True}

            @app.get('/api/settings/all')
            async def protected(request: Request):
                return JSONResponse({'ok': True}, 200 if request.headers.get(TOKEN_HEADER) == token else 401)

            @app.post('/api/echo')
            async def echo(request: Request):
                return JSONResponse({'content': (await request.body()).hex(),
                                     'token': request.headers.get(TOKEN_HEADER),
                                     'header': request.headers.get('x-test'),
                                     'query': request.url.query}, 207, headers={'X-Worker': 'echo'})

            @app.get('/api/image')
            async def image():
                async def chunks():
                    yield b'\x89PNG'
                    await asyncio.sleep(.02)
                    yield b'\x00\xff'
                response = StreamingResponse(chunks(), media_type='image/png', status_code=206)
                response.raw_headers.extend([(b'set-cookie', b'a=1'), (b'set-cookie', b'b=2')])
                return response

            @app.websocket('/api/ws')
            async def ws(client: WebSocket):
                await client.accept(subprotocol='test')
                await client.send_json({'token': client.query_params['t'],
                                        'tokens': client.query_params.getlist('t'),
                                        'params': client.query_params.getlist('a'),
                                        'header': client.headers['x-test']})
                await client.send_bytes(await client.receive_bytes())

            @app.post('/api/child-worker/shutdown')
            async def shutdown(request: Request, require_idle: bool = False):
                if request.headers.get(TOKEN_HEADER) != token:
                    return JSONResponse({}, 401)
                if require_idle and self.running:
                    return JSONResponse({'ok': False}, 409)
                self.events.append('worker.stop')
                self.server.should_exit = True
                return {'ok': True}

            _, self.server, self.thread = self.stack.enter_context(serve(app, self.manager.worker_port))
            return {'pid': 321}
        if cmd == 'disconnect':
            assert not self.thread or not self.thread.is_alive()
            self.events.append(('disconnect', fields['logoff']))
        if cmd == 'set_preview':
            self.events.append(('preview', fields['visible']))
        return {}

    def close(self, logoff):
        self.events.append(('host.shutdown', logoff))


class GatewayTests(unittest.TestCase):
    @contextmanager
    def gateway(self, mode):
        from contextlib import ExitStack

        with ExitStack() as workers, ExitStack() as stack:
            temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            (temp / 'index.html').write_text('test desktop', encoding='utf-8')
            config = ChildSessionConfig(temp)
            config.save({'mode': mode})
            manager = ChildSessionManager(temp, temp)
            events = []
            host = manager.host = FakeWorkerHost(manager, events, workers)
            process = Mock()
            process.exited.side_effect = lambda seconds: self._worker_exited(host.thread, seconds)
            stack.enter_context(patch('skibo.child_session.ProcessWatch', return_value=process))
            stack.enter_context(patch('skibo.child_session._game_sessions', return_value=({7, 1}, 1)))

            def local_factory():
                events.append('local.create')
                runtime = Mock()
                runtime._lock = threading.RLock()
                runtime.snapshot.return_value = {'running': False}
                runtime._is_busy.return_value = False
                runtime._boot_thread = runtime.runner = None
                runtime.shutdown.side_effect = lambda: events.append('local.shutdown')

                @asynccontextmanager
                async def lifespan(_app):
                    events.append('local.lifespan.start')
                    try:
                        yield
                    finally:
                        events.append('local.lifespan.stop')

                local = FastAPI(lifespan=lifespan)
                local.state.api = SimpleNamespace(release_runtime_models=lambda: events.append('local.ocr.release'))

                @local.get('/api/test')
                async def test():
                    return {'local': True}

                return runtime, local, lambda: events.append('local.boot'), lambda: events.append('local.close')

            dispatcher = ApapHostDispatcher(manager, PARENT_TOKEN, temp, local_factory)
            port, _, _ = stack.enter_context(serve(dispatcher))
            yield port, dispatcher, host, events
        self.assertEqual(events[-1], ('host.shutdown', True))

    @staticmethod
    def _worker_exited(thread, seconds):
        if not thread:
            return True
        thread.join(seconds)
        return not thread.is_alive()

    @staticmethod
    def post(port, action, body=None):
        status, _, raw = http(port, '/api/child-session/' + action, method='POST', body=body)
        return status, json.loads(raw)

    def test_child_startup_has_no_local_runtime_and_uses_local_control_routes(self):
        with self.gateway('child') as (port, app, _host, events):
            self.assertEqual(http(port, '/')[2], b'test desktop')
            for route in ('/api/health', '/api/gates', '/api/config/schema', '/api/maps', '/api/snapshot'):
                self.assertEqual(http(port, route, token=None)[0], 200)
            code, _, body = http(port, '/api/engine/start', method='POST')
            self.assertEqual((code, json.loads(body)['ok']), (503, False))
            self.assertEqual(http(port, '/api/child-session/status', token=None)[0], 401)
            self.assertEqual(http(port, '/api/child-session/status', headers={'Host': 'example.test'})[0], 403)
            self.assertEqual(self.post(port, 'config', {'suppress_startup_apps': False})[0], 200)
            _, _, status = http(port, '/api/child-session/status')
            self.assertFalse(json.loads(status)['local_engine_loaded'])
            self.assertEqual(events, [])
            self.assertIsNone(app.runtime)

    def test_active_patrol_blocks_switch_and_only_one_engine_is_loaded(self):
        with self.gateway('local') as (port, app, _host, events):
            self.assertEqual(json.loads(http(port, '/api/test')[2]), {'local': True})
            app.runtime.snapshot.return_value = {'running': True}
            self.assertEqual(self.post(port, 'connect')[0], 409)
            self.assertNotIn('connect', events)
            app.runtime.snapshot.return_value = {'running': False}
            status, body = self.post(port, 'connect', {'show_preview': True})
            self.assertEqual(status, 200, body)
            self.assertTrue(body['worker_ready'] and body['preview_visible'])
            self.assertTrue(body['game_in_main_session'] and body['game_in_child_session'])
            self.assertIsNone(app.runtime)
            self.assertLess(events.index('local.shutdown'), events.index('local.ocr.release'))
            self.assertLess(events.index('local.ocr.release'), events.index('connect'))
            launch = _host.launch_commands[0]
            self.assertEqual(launch['session_id'], 7)
            self.assertEqual(launch['exe'], sys.executable)
            self.assertIn('--child-worker', launch['args'])
            self.assertIn('--parent-pid', launch['args'])
            _host.running = True
            self.assertEqual(self.post(port, 'mode', {'mode': 'local'})[0], 409)
            self.assertTrue(app.manager.worker_ready)
            _host.running = False
            self.assertEqual(self.post(port, 'mode', {'mode': 'local'})[0], 200)
            self.assertIsNone(app.runtime)
            self.assertEqual(json.loads(http(port, '/api/test')[2]), {'local': True})
            self.assertLess(events.index('worker.stop'), events.index(('disconnect', True)))
            self.assertLess(events.index(('disconnect', True)), events.index('local.create', 1))
            self.assertEqual(ChildSessionConfig(app.manager.root).values['mode'], 'local')

    def test_http_and_websocket_forwarding_and_graceful_cleanup(self):
        with self.gateway('child') as (port, app, host, events):
            self.assertEqual(self.post(port, 'connect')[0], 200)
            token = app.manager.worker_token
            route = '/api/echo?k=a%2Bb&k=2'
            for payload, chunked in [(b'\x00\xff', False), (iter([b'\x00', b'\xff']), True)]:
                status, headers, body = http(port, route, method='POST', body=payload,
                                             headers={'X-Test': 'preserve'}, chunked=chunked)
                self.assertEqual((status, headers['X-Worker']), (207, 'echo'))
                self.assertEqual(json.loads(body), {'content': '00ff', 'token': token,
                                                    'header': 'preserve', 'query': 'k=a%2Bb&k=2'})
            status, headers, body = http(port, '/api/image', token=None)
            self.assertEqual((status, headers['Content-Type'], body), (206, 'image/png', b'\x89PNG\x00\xff'))
            self.assertEqual(headers.get_all('Set-Cookie'), ['a=1', 'b=2'])
            self.assertEqual(http(port, '/api/settings/all', token=None)[0], 401)
            self.assertEqual(http(port, '/api/settings/all', token=token)[0], 401)
            self.assertEqual(http(port, '/api/settings/all')[0], 200)
            self.assertEqual(http(port, '/api/child-worker/shutdown', method='POST')[0], 404)
            self.assertEqual(http(port, '/api/child-session/status', token=None)[0], 401)
            self.assertEqual(self.post(port, 'preview', {'visible': True})[0], 200)
            exe = app.manager.root / 'Game Launcher.exe'
            exe.touch()
            self.assertEqual(self.post(port, 'launch-game', {'exe_path': str(exe)})[0], 200)
            self.assertEqual(host.launch_commands[-1]['exe'], str(exe))
            self.assertFalse(host.launch_commands[-1]['no_window'])
            with self.assertRaises(InvalidStatus):
                connect(f'ws://127.0.0.1:{port}/api/ws?t=wrong', proxy=None)
            ws_url = f'ws://127.0.0.1:{port}/api/ws?t=ignored&a=a%2Bb&a=2&t={PARENT_TOKEN}'
            with connect(ws_url, additional_headers={'X-Test': 'ws'}, subprotocols=['test'], proxy=None) as ws:
                self.assertEqual(ws.subprotocol, 'test')
                self.assertEqual(json.loads(ws.recv(timeout=2)), {'token': token, 'tokens': [token],
                                                                 'params': ['a+b', '2'], 'header': 'ws'})
                ws.send(b'\x01\xff')
                self.assertEqual(ws.recv(timeout=2), b'\x01\xff')
                with self.assertRaises(ConnectionClosed):
                    ws.recv(timeout=2)
            self.assertNotIn('local.create', events)
            self.assertNotIn('worker.stop', events)
        self.assertIn('worker.stop', events)
        self.assertIn(('disconnect', True), events)

    def test_auto_connect_runs_in_background(self):
        with self.gateway('child') as (port, app, _host, events):
            app.connect_async()
            deadline = time.monotonic() + 5
            while not app.manager.worker_ready and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(app.manager.worker_ready, app.manager.last_error)
            self.assertNotIn('local.create', events)
            self.assertEqual(json.loads(http(port, '/api/health', token=None)[2])['worker'], True)


if __name__ == '__main__':
    unittest.main()
