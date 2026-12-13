"""调试存帧器：默认关闭零副作用、节流、非阻塞丢帧、close 冲刷。"""
import inspect
import time

import cv2
import numpy as np

from src.autopilot.debug_frames import DebugFrameSaver


def _wait(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _frames(out_dir):
    return sorted(out_dir.glob("*.png"))


def _frame():
    return np.random.default_rng(0).integers(0, 256, (1080, 1920, 3), dtype=np.uint8)


def test_disabled_is_noop_and_creates_nothing(tmp_path):
    out = tmp_path / "frames"
    saver = DebugFrameSaver(False, out_dir=out)
    frame = _frame()

    assert saver.submit(frame) is False
    assert saver.stats() == {"saved": 0, "dropped": 0, "last_error": None}
    assert saver._thread is None and saver._queue is None
    assert not out.exists()

    saver.close()
    assert not out.exists()


def test_enabled_throttles_first_immediate_then_interval(tmp_path):
    out = tmp_path / "frames"
    saver = DebugFrameSaver(True, out_dir=out, interval_s=2.0)
    frame = _frame()
    try:
        assert saver.submit(frame) is True
        assert saver.submit(frame) is False
        assert saver.submit(frame) is False
        assert _wait(lambda: saver.stats()["saved"] == 1)
        assert len(_frames(out)) == 1

        saver.interval_s = 0.05
        time.sleep(0.1)
        assert saver.submit(frame) is True
        assert _wait(lambda: saver.stats()["saved"] == 2)
    finally:
        saver.close()

    files = _frames(out)
    assert len(files) == 2
    assert [p.name for p in files] == ["frame_0001.png", "frame_0002.png"]
    for path in files:
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        assert image is not None
        assert image.shape == frame.shape
        assert image.dtype == frame.dtype


def test_full_queue_drops_without_blocking_caller(tmp_path):
    saver = DebugFrameSaver(True, out_dir=tmp_path / "frames", interval_s=0.0, max_queue=1)

    def slow_write(path, frame):
        time.sleep(0.2)
        path.write_bytes(b"png")

    saver._write = slow_write
    frame = np.zeros((360, 640, 3), np.uint8)
    started = time.monotonic()
    for _ in range(25):
        saver.submit(frame)
    elapsed = time.monotonic() - started
    try:
        assert elapsed < 0.2
        assert saver.stats()["dropped"] > 0
        assert saver.stats()["last_error"] is None
    finally:
        saver.close(timeout=5.0)


def test_close_flushes_and_file_count_matches_saved(tmp_path):
    out = tmp_path / "frames"
    saver = DebugFrameSaver(True, out_dir=out, interval_s=0.0)
    frame = _frame()
    for _ in range(3):
        assert saver.submit(frame) is True

    saver.close(timeout=10.0)

    stats = saver.stats()
    assert stats["saved"] == 3
    assert stats["dropped"] == 0
    assert len(_frames(out)) == stats["saved"]


# ── 接线守卫：farm 执行器（静态断言，不真跑刷闪线路）────────────────

def test_farm_route_runner_wires_debug_frame_saver():
    """接线守卫：刷闪执行器创建/投递/关闭存帧器；默认关闭零开销由上面的 disabled 用例覆盖。"""
    from src.tasks import farm_route_runner

    source = inspect.getsource(farm_route_runner)
    assert "DebugFrameSaver(bool(getattr(task,'config',{}).get('调试存帧', False)))" in source

    wrapper = source.split("def run_farm_route(", 1)[1].split("def _run_farm_route_impl(", 1)[0]
    assert "try:" in wrapper and "finally:" in wrapper
    assert "saver.close()" in wrapper

    grab = source.split("def _grab_world():", 1)[1].split("heading_reader =", 1)[0]
    assert "saver.submit(f)" in grab
    # 必须在确认有效世界帧之后、任何用帧逻辑之前投递
    assert grab.index('!= "world"') < grab.index("saver.submit(f)")
    assert grab.index("saver.submit(f)") < grab.index("get_debug_overlay")
