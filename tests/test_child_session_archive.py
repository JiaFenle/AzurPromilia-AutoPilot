import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from skibo.child_session import ChildSessionManager, SessionError
from skibo.diag_export import export_diagnostic_bundle


class FailureArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.m = ChildSessionManager(self.root, self.root)
        self.m.host.request = Mock(side_effect=[
            {'is_ready': True, 'is_term_service_running': True, 'other': 'private-info'},
            SessionError(r'RDP reason 516 extended=0 C:\Users\TestName\app token=secret-data')])

    def archive(self):
        files = list((self.root / 'exports').glob('APAP-child-session-*.zip'))
        self.assertEqual(len(files), 1)
        with zipfile.ZipFile(files[0]) as z:
            self.assertEqual(set(z.namelist()), {'summary.json', 'child-session.log'})
            return json.loads(z.read('summary.json')), z.read('child-session.log').decode()

    def test_rdp_failure_is_scoped_and_redacted(self):
        self.m._log('info', 'previous-attempt')
        self.m.config.values['game_exe_path'] = 'private-path'
        with self.assertRaisesRegex(SessionError, '516'):
            self.m.connect()
        summary, log = self.archive()
        self.assertEqual(summary['stage'], 'rdp')
        self.assertTrue(summary['environment']['is_term_service_running'])
        self.assertIn('516', log)
        for needle in ('TestName', 'private-path', 'private-info', 'previous-attempt', 'secret-data'):
            self.assertNotIn(needle, str(summary) + log)

    def test_unwritable_exports_preserves_error(self):
        (self.root / 'exports').touch()
        with self.assertRaisesRegex(SessionError, '516'):
            self.m.connect()
        self.assertIn('516', self.m.last_error)

    def test_unexpected_disconnect_keeps_session(self):
        self.m.attempt = 'abc123abc123'
        self.m.session_id = 7
        self.m.state = 'ready'
        self.m._event({'event': 'state_changed', 'state': 'disconnected'})
        summary, _ = self.archive()
        self.assertEqual(summary['session_id'], 7)
        self.assertEqual(summary['stage'], 'disconnected')

    @patch('skibo.child_session._game_sessions', return_value=(set(), 1))
    def test_worker_exit_only_once(self, sessions):
        self.m.attempt = 'abc123abc123'
        self.m.state = 'ready'
        self.m.worker_process = Mock()
        self.m.status(False)
        self.m.status(False)
        self.assertEqual(self.archive()[0]['stage'], 'worker_exit')

    def test_recent_logs_cannot_crowd_out_startup(self):
        self.m._log('info', 'preflight')
        for i in range(12):
            (self.root / 'logs' / f'{i}.log').write_text('test')
        result = export_diagnostic_bundle(self.root)
        with zipfile.ZipFile(self.root / 'exports' / result['filename']) as z:
            self.assertIn('logs/child-session-startup.log', z.namelist())

    def test_retention_leaves_unrelated_archives_alone(self):
        folder = self.root / 'exports'
        folder.mkdir()
        other = folder / 'APAP-child-session-user.zip'
        other.touch()
        for i in range(12):
            self.m.attempt = f'{i:012x}'
            self.m._failure_bundle('rdp', 'test')
        self.assertTrue(other.exists())
        self.assertEqual(len(list(folder.glob('*.zip'))), 11)
