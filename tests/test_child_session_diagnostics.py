"""Child-session diagnostics with in-memory pipes and temporary log files only."""
import base64
import io
import json
import logging
import queue
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from skibo import child_session as sessions


class MemoryPipe:
    def __init__(self):
        self.items = queue.Queue()
        self.buffer = ''
        self.closed = False
        self.eof = False
        self.read_sizes = []

    def send(self, text):
        self.items.put(text)

    def readline(self, size=-1):
        self.read_sizes.append(size)
        if not self.buffer and not self.eof:
            item = self.items.get()
            if item is None:
                self.eof = True
            else:
                self.buffer = item
        if size < 0:
            size = len(self.buffer)
        line, self.buffer = self.buffer[:size], self.buffer[size:]
        return line

    def __iter__(self):
        while line := self.readline():
            yield line

    def close(self):
        self.closed = True
        self.items.put(None)


class MockProcess:
    def __init__(self, action=None):
        self.stdout = MemoryPipe()
        self.stderr = MemoryPipe()
        self.stdin = Mock()
        self.stdin.write.side_effect = self.write
        self.requests = []
        self.returncode = None
        self.exited = threading.Event()
        self.action = action
        self.terminate = Mock(side_effect=lambda: self.finish(-15))
        self.kill = Mock(side_effect=lambda: self.finish(-9))

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        if not self.exited.wait(timeout):
            raise subprocess.TimeoutExpired('mock-host', timeout)
        return self.returncode

    def finish(self, code):
        self.returncode = code
        self.exited.set()
        self.stdout.send(None)
        self.stderr.send(None)

    def reply(self, request, **fields):
        self.stdout.send(json.dumps({'type': 'response', 'id': request['id'], 'ok': True, **fields}) + '\n')

    def write(self, line):
        request = json.loads(line)
        self.requests.append(request)
        if request['cmd'] == 'shutdown':
            self.reply(request)
            self.finish(0)
        elif self.action:
            self.action(self, request)
        else:
            self.reply(request, data={'session_id': 7})


class ChildSessionDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.manager = sessions.ChildSessionManager(self.directory, self.directory)
        self.manager.host.exe.parent.mkdir()
        self.manager.host.exe.touch()
        # Unexpected platform or network activity is a test failure, never a real call.
        for name in ('subprocess.Popen', 'subprocess.run', 'ProcessWatch'):
            self.enterContext(patch('skibo.child_session.' + name,
                                    side_effect=AssertionError('real platform call forbidden')))
        self.enterContext(patch('skibo.child_session.ChildSessionManager.worker_request',
                                side_effect=AssertionError('real worker HTTP forbidden')))
        self.enterContext(patch('skibo.child_session._worker_port', return_value=18766))
        self.enterContext(patch('skibo.child_session._game_sessions', return_value=(set(), None)))
        self.log_output = io.StringIO()
        self.handler = logging.StreamHandler(self.log_output)
        self.addCleanup(self.handler.close)
        self.enterContext(patch.object(sessions.logger, 'handlers', [self.handler]))
        self.enterContext(patch.object(sessions.logger, 'propagate', False))
        self.enterContext(patch.object(sessions.logger, 'level', logging.DEBUG))
        self.enterContext(patch.object(sessions.logger, 'disabled', False))

    def start(self, process):
        self.addCleanup(process.finish, 0)
        self.popen = self.enterContext(patch('skibo.child_session.subprocess.Popen', return_value=process))
        self.addCleanup(self.manager.host.close, False)
        return self.manager.host

    def assert_closed(self, host, process, readers):
        host.close(False)
        self.assertTrue(all(not reader.is_alive() for reader in readers))
        self.assertTrue(process.stdout.closed and process.stderr.closed)
        process.stdin.close.assert_called()
        self.assertIsNone(host.process)
        self.assertFalse(host.pending)

    def test_exit_code_and_final_stderr_are_transport_error_not_command_error(self):
        def fail(process, request):
            process.stderr.send('SYSTEM worker: Access denied writing Medium result directory\n')
            process.finish(5)

        process = MockProcess(fail)
        host = self.start(process)
        with self.assertRaises(sessions.SessionError) as ctx:
            host.request('launch', timeout=2, args='--token private-worker-token')
        self.assertNotIsInstance(ctx.exception, sessions.HostCommandError)
        self.assertIn('exit code: 5', str(ctx.exception))
        self.assertIn('Access denied writing Medium result directory', str(ctx.exception))
        self.assertEqual(self.popen.call_args.kwargs['stderr'], subprocess.PIPE)
        self.assert_closed(host, process, (host.reader, host.stderr_reader))

    def test_eof_notifies_all_pending_requests(self):
        def fail_after_both_requests(process, request):
            if len(process.requests) == 2:
                process.stderr.send('SYSTEM worker result unavailable\n')
                process.finish(17)

        process = MockProcess(fail_after_both_requests)
        host = self.start(process)
        errors = queue.Queue()

        def request():
            try:
                host.request('status', timeout=2)
            except sessions.SessionError as exc:
                errors.put(exc)

        callers = [threading.Thread(target=request) for _ in range(2)]
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(3)
            self.assertFalse(caller.is_alive())
        self.assertEqual(errors.qsize(), 2)
        for _ in callers:
            error = errors.get_nowait()
            self.assertNotIsInstance(error, sessions.HostCommandError)
            self.assertIn('exit code: 17', str(error))
        self.assert_closed(host, process, (host.reader, host.stderr_reader))

    def test_request_secrets_are_removed_from_errors_events_stderr_and_cached_lines(self):
        token, password = 'test-token-do-not-log', 'private pass phrase'
        args = f'--token {token} --password "{password}"'
        encoded = base64.b64encode(args.encode()).decode()

        def reject(process, request):
            process.stderr.send(f'failed credential values {token}, {password}, {encoded}\n')
            process.stderr.send('args-b64=unregistered-encoded-value\n')
            process.stderr.send('password="unregistered pass phrase"\n')
            process.stdout.send(json.dumps({'type': 'event', 'event': 'log',
                                           'message': 'request: ' + json.dumps(request)}) + '\n')
            process.reply(request, ok=False, error=f'worker launch denied: {token} / {password} / {encoded}')

        process = MockProcess(reject)
        host = self.start(process)
        with self.assertRaises(sessions.HostCommandError) as ctx:
            host.request('launch', timeout=2, args=args)
        self.assert_closed(host, process, (host.reader, host.stderr_reader))
        observed = '\n'.join([str(ctx.exception), self.log_output.getvalue(),
                              json.dumps(list(self.manager.logs), ensure_ascii=False),
                              repr(list(host._diagnostics.lines))])
        for secret in (token, password, encoded, 'unregistered-encoded-value', 'unregistered pass phrase'):
            self.assertNotIn(secret, observed)
        self.assertNotIn('"cmd":', observed)
        self.assertIn('worker launch denied', observed)
        self.assertIn('[已脱敏]', observed)

    def test_oversized_stderr_is_discarded_and_both_log_buffers_are_bounded(self):
        token = 'split-secret-must-never-appear'

        def fail(process, request):
            process.stderr.send('x' * (sessions.STDERR_READ_LIMIT - 4) + token + 'y' * 20000 + '\n')
            for index in range(100):
                process.stderr.send(f'diagnostic row {index}\n')
            process.finish(19)

        process = MockProcess(fail)
        host = self.start(process)
        with self.assertRaises(sessions.SessionError):
            host.request('launch', timeout=2, args=f'--token {token}')
        self.assert_closed(host, process, (host.reader, host.stderr_reader))
        self.assertEqual(len(host._diagnostics.lines), 20)
        self.assertEqual(len(self.manager.logs), 80)
        self.assertTrue(all(0 < size <= sessions.STDERR_READ_LIMIT + 1 for size in process.stderr.read_sizes))
        self.assertTrue(all(len(row['message']) <= sessions.DIAGNOSTIC_LIMIT for row in self.manager.logs))
        self.assertNotIn(token, self.log_output.getvalue())
        self.assertNotIn('xxxx', self.log_output.getvalue())
        self.assertNotIn('yyyy', self.log_output.getvalue())
        self.assertIn('stderr 行过长', self.log_output.getvalue())
        self.assertIn('diagnostic row 99', self.log_output.getvalue())

    def test_logs_reach_existing_application_file_handler_with_redaction(self):
        from src.core.logger import configure_session_log

        root_logger = logging.getLogger()
        with (patch.object(root_logger, 'handlers', []), patch.object(root_logger, 'level', logging.INFO),
              patch.object(sessions.logger, 'handlers', []), patch.object(sessions.logger, 'propagate', True)):
            handler, path = configure_session_log(self.directory)
            try:
                self.manager.worker_token = 'worker-secret-for-file'
                for index in range(90):
                    self.manager._log('warning', f'row {index}: worker-secret-for-file password="file pass"')
                handler.flush()
                text = path.read_text(encoding='utf-8')
            finally:
                root_logger.removeHandler(handler)
                handler.close()
        self.assertEqual(len(self.manager.logs), 80)
        self.assertIn('row 0:', text)
        self.assertIn('row 89:', text)
        self.assertIn('skibo.child_session', text)
        self.assertNotIn('worker-secret-for-file', text)
        self.assertNotIn('file pass', text)
        self.assertTrue(path.is_relative_to(Path(self.directory)))

    def test_diagnostic_callback_and_logging_failure_do_not_break_replies_or_close(self):
        def respond(process, request):
            process.stderr.send('safe diagnostic\n')
            process.stdout.send(json.dumps({'type': 'event', 'message': 'safe event'}) + '\n')
            process.reply(request, data={'session_id': 7})

        process = MockProcess(respond)
        host = self.start(process)
        host.on_event = Mock(side_effect=RuntimeError('callback failed'))
        with patch.object(sessions.logger, 'log', side_effect=OSError('log handler failed')):
            self.assertEqual(host.request('status', timeout=2), {'session_id': 7})
            self.assert_closed(host, process, (host.reader, host.stderr_reader))
        host.on_event.assert_called()

    def test_stdout_eof_before_process_exit_reports_unknown_code_and_close_terminates(self):
        process = MockProcess(lambda process, request: process.stdout.send(None))
        host = self.start(process)
        with self.assertRaises(sessions.SessionError) as ctx:
            host.request('status', timeout=3)
        self.assertNotIsInstance(ctx.exception, sessions.HostCommandError)
        self.assertIn('exit code: 未知', str(ctx.exception))
        self.assert_closed(host, process, (host.reader, host.stderr_reader))
        process.terminate.assert_called_once()

    def test_close_kills_after_terminate_timeout_and_joins_both_readers(self):
        process = MockProcess()
        host = self.start(process)
        host.request('status', timeout=2)
        process.terminate.side_effect = None
        original_wait = process.wait

        def wait(timeout):
            if process.poll() is None:
                raise subprocess.TimeoutExpired('mock-host', timeout)
            return original_wait(timeout)

        with (patch.object(host, 'request', side_effect=sessions.SessionError('shutdown unavailable')),
              patch.object(process, 'wait', side_effect=wait)):
            self.assert_closed(host, process, (host.reader, host.stderr_reader))
        process.terminate.assert_called_once()
        process.kill.assert_called_once()

    def test_connect_command_error_redacts_before_clearing_worker_credentials(self):
        token = 'connect-command-secret'

        def request(cmd, **fields):
            if cmd == 'check_env':
                return {'is_ready': True}
            if cmd == 'connect':
                return {'session_id': 7}
            if cmd == 'launch':
                raise sessions.HostCommandError(f'worker permission denied: {token}')
            return {}

        with (patch.object(self.manager.host, 'request', side_effect=request),
              patch('skibo.child_session.secrets.token_urlsafe', return_value=token),
              patch.object(self.manager, '_stop_worker') as stop):
            with self.assertRaises(sessions.HostCommandError) as ctx:
                self.manager.connect()
        stop.assert_not_called()
        self.assertIsNone(self.manager.worker_token)
        self.assertIsNone(self.manager.session_id)
        self.assertNotIn(token, str(ctx.exception) + self.manager.last_error + self.log_output.getvalue())
        self.assertIn('worker permission denied', self.manager.last_error)

    def test_connect_transport_error_keeps_worker_token_for_cleanup_and_redacts_cleanup_error(self):
        token = 'connect-transport-secret'
        cleanup_tokens = []

        def request(cmd, **fields):
            if cmd == 'check_env':
                return {'is_ready': True}
            if cmd == 'connect':
                return {'session_id': 7}
            if cmd == 'launch':
                raise sessions.SessionError(f'host exit code: 5; worker {token}')
            return {}

        def stop(require_idle):
            cleanup_tokens.append(self.manager.worker_token)
            raise sessions.SessionError(f'cleanup unavailable for {token}')

        with (patch.object(self.manager.host, 'request', side_effect=request),
              patch('skibo.child_session.secrets.token_urlsafe', return_value=token),
              patch.object(self.manager, '_stop_worker', side_effect=stop)):
            with self.assertRaises(sessions.SessionError) as ctx:
                self.manager.connect()
        self.assertNotIsInstance(ctx.exception, sessions.HostCommandError)
        self.assertEqual(cleanup_tokens, [token])
        # Keep the private endpoint available for retry until exit is confirmed.
        self.assertEqual(self.manager.worker_token, token)
        self.assertEqual(self.manager.state, 'error')
        self.assertIn('exit code: 5', self.manager.last_error)
        self.assertNotIn(token, str(ctx.exception) + self.manager.last_error + self.log_output.getvalue())
        self.assertIn('cleanup unavailable', self.log_output.getvalue())


if __name__ == '__main__':
    unittest.main()
