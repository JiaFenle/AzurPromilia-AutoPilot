import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from skibo.child_session import ChildSessionManager, SessionError


class StartupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.m = ChildSessionManager(temp.name, temp.name)
        self.m.host.request = Mock(side_effect=[
            {"is_ready": True}, {"session_id": 7}, {"pid": 321}, {}
        ])

    def test_refresh_cache_and_invalid_response(self):
        m = self.m
        m.refresh_environment()
        m.refresh_environment()
        self.assertEqual(m.host.request.call_count, 1)
        with self.assertRaises(SessionError):
            m.refresh_environment(True)
        self.assertFalse(m.env)
        self.assertEqual(m.env_until, 0)

    def test_preflight_overrides_cached_success(self):
        m = self.m
        m.refresh_environment()
        m.host.request.side_effect = [{"is_ready": False, "diagnostics": ["blocked"]}]
        with self.assertRaisesRegex(SessionError, "blocked"):
            m.connect()
        self.assertEqual(m.host.request.call_count, 2)

    @patch("skibo.child_session.ProcessWatch")
    def test_disconnect_wins_over_health(self, watch):
        m = self.m
        watch.return_value.exited.return_value = False
        def health(*args, **kwargs):
            m._event({"event": "transport_lost", "message": "original"})
            return 200, {"ok": True, "worker_pid": 321}
        m.worker_request = health
        with patch.object(m, "_stop_worker", side_effect=SessionError("cleanup")):
            with self.assertRaisesRegex(SessionError, "original"):
                m.connect()
            self.assertEqual(m.last_error, "original")
            self.assertTrue(m.worker_token)
            with self.assertRaisesRegex(SessionError, "cleanup"):
                m.connect()
        self.assertEqual(m.host.request.call_count, 3)

    @patch("skibo.child_session.ProcessWatch")
    def test_wrong_pid_never_receives_shutdown(self, watch):
        m = self.m
        watch.return_value.exited.return_value = False
        m.worker_request = Mock(return_value=(200, {"ok": True, "worker_pid": 322}))
        with self.assertRaisesRegex(SessionError, "PID"):
            m.connect()
        self.assertEqual(m.worker_request.call_count, 1)
        self.assertFalse(m.worker_ready)

    @unittest.skipUnless(sys.platform == "win32", "Windows process watch")
    @patch("skibo.child_session.ProcessWatch")
    def test_early_exit_retries_once(self, watch):
        m = self.m
        m.host.request.side_effect = [{"is_ready": True}, {"session_id": 7}, {"pid": 321}, {"pid": 322}]
        watch.return_value.exited.side_effect = [True, False]
        m.worker_request = Mock(return_value=(200, {"ok": True, "worker_pid": 322}))
        with patch.object(m.abort, "wait"):
            m.connect(auto_launch_game=False)
        self.assertTrue(m.worker_ready)
        self.assertEqual(watch.call_count, 2)
        watch.return_value.close.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32" and sys.prefix != sys.base_prefix, "Windows venv")
    def test_real_venv_identity(self):
        import os
        import ctypes
        from skibo.child_session import _worker_identity
        sid = ctypes.c_ulong()
        self.assertTrue(ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)))
        with subprocess.Popen([sys.executable, "-c",
                               "import os;print(os.getpid(),flush=True);input()"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                pid = int(child.stdout.readline())
                self.assertTrue(_worker_identity(child.pid, pid, sid.value))
                if child.pid != pid:
                    self.assertFalse(_worker_identity(child.pid, pid, sid.value + 1))
                self.assertFalse(_worker_identity(child.pid, os.getpid(), sid.value))
            finally:
                child.communicate(b"\n", timeout=5)

    def test_secret_redacted(self):
        m = self.m
        m.worker_token = "secret-test-value"
        m._log("error", "unexpected " + m.worker_token)
        log = m.root / "logs" / "child-session-startup.log"
        self.assertNotIn(m.worker_token, log.read_text(encoding="utf-8"))

    @unittest.skipUnless(sys.platform == "win32", "Windows engine lock")
    def test_second_process_blocked_until_release(self):
        lease = self.m.lease
        script = """
import sys
from skibo.child_session import EngineLease, SessionConflict
lock = EngineLease(sys.argv[1])
try:
    lock.acquire()
except SessionConflict:
    sys.exit(9)
lock.release()
"""
        cmd = [sys.executable, "-c", script, str(self.m.root)]
        lease.acquire()
        try:
            self.assertEqual(subprocess.run(cmd, timeout=10).returncode, 9)
        finally:
            lease.release()
        self.assertEqual(subprocess.run(cmd, timeout=10).returncode, 0)
