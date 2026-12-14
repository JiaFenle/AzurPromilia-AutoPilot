"""Exercise the HTTP guard without a live desktop or Windows power action."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from skibo.server.app import create_app


@unittest.skipUnless(os.name == "nt", "Windows desktop only")
class WorkflowShutdownTest(unittest.TestCase):
    @patch("skibo.patrol_loop.request_shutdown")
    def test_shutdown_requires_confirmation_and_idle_desktop(self, shutdown):
        state = {"phase": "待机"}
        runtime = SimpleNamespace(simulate=False, _lock=threading.RLock(), _is_busy=lambda: False,
                                  _shutting_down=False, _patrol_loop=None, snapshot=lambda: state)
        with tempfile.TemporaryDirectory() as root:
            app = create_app(runtime, Path(root), token="fixture", readonly=False)
            api = app.state.api
            client = TestClient(app, base_url="http://127.0.0.1")
            self.addCleanup(client.close)

            def send(confirmed=True):
                return client.post("/api/workflow/shutdown", json={"confirmed": confirmed}).status_code

            self.assertEqual(send(), 401)
            client.headers["X-Kibo-Token"] = "fixture"
            self.assertEqual(send(), 403)
            api.desktop_chrome = object()
            self.assertEqual(send(False), 403)
            self.assertEqual(send("true"), 403)
            for owner, attr in ((api, "readonly"), (runtime, "simulate")):
                with patch.object(owner, attr, True):
                    self.assertEqual(send(), 403)
            for key in ("running", "enabled", "paused", "preparing", "recording_active", "boot_error"):
                with patch.dict(state, {key: True}):
                    self.assertEqual(send(), 409)
            with patch.dict(state, {"egg_thief": {"status": "cancelling"}}):
                self.assertEqual(send(), 409)
            with patch.object(runtime, "_patrol_loop", object()):
                self.assertEqual(send(), 409)
            shutdown.assert_not_called()
            self.assertEqual(send(), 200)
            shutdown.assert_called_once_with()
