import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from skibo.server.events import EventHub


class ResourceTests(unittest.TestCase):
    def test_child_compute_defaults_and_override(self):
        code = """
import os, sys
os.environ.pop("APAP_CV_THREADS", None)
sys.argv.append("--child-worker")
import app_desktop as app
assert "cv2" not in sys.modules
assert app._COMPUTE_THREADS == 2
app._configure_engine_cv(app._COMPUTE_THREADS)
import cv2
assert cv2.getNumThreads() == 2
os.environ["APAP_CV_THREADS"] = "3"
assert app._configure_compute_threads() == 3
"""
        subprocess.run([sys.executable, "-c", code], check=True, timeout=20)

    def test_worker_no_subscribers_and_reconnect(self):
        hub = EventHub(None, child_worker=True)
        loop = hub._loop = Mock()
        loop.is_closed.return_value = False
        loop.call_soon_threadsafe.side_effect = lambda fn, event: fn(event)
        with patch("skibo.server.events.jsonable") as serialize:
            hub._publish_snapshot({"running": True})
            serialize.assert_not_called()
        for _ in range(2):
            q = hub.subscribe()
            hub._publish_snapshot({"running": True, "elapsed": 1, "xy": (1, 2)})
            hub._publish_snapshot({"running": True, "elapsed": 2, "xy": (1, 2)})
            self.assertEqual(q.get_nowait()["data"]["xy"], [1, 2])
            self.assertTrue(q.empty())
            hub.unsubscribe(q)
            self.assertFalse(hub._last_snapshot)
