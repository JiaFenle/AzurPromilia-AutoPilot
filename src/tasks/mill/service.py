"""APAP 磨坊后台任务管理器：供 Web API 查询状态、启停及读取实时日志。"""

from __future__ import annotations

from collections import deque
from datetime import datetime
import logging
from pathlib import Path
import threading
import time
from typing import Any

from src.tasks.mill.config import DEFAULT_PRODUCT_ORDER, MillConfig, PRODUCTS
from src.tasks.mill.mill_runner import MillRunner, MillStoppedError


class _RingBufferHandler(logging.Handler):
    def __init__(self, buf: deque[str], lock: threading.Lock):
        super().__init__()
        self._buf = buf
        self._lock = lock
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            msg = record.getMessage()
        with self._lock:
            self._buf.append(msg)


class MillService:
    """管理磨坊后台线程生命周期与实时状态。"""

    def __init__(self, root: Path, *, readonly: bool = False):
        self._root = Path(root)
        self._readonly = readonly
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._running = False
        self._started_count = 0
        self._last_error: str | None = None
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._logs: deque[str] = deque(maxlen=100)
        self._config = MillConfig()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "running": self._running,
                "started_count": self._started_count,
                "last_error": self._last_error,
                "started_at": self._started_at,
                "finished_at": self._finished_at,
                "logs": list(self._logs),
                "config": {
                    "products": list(self._config.products),
                    "prefer_high_quality": self._config.prefer_high_quality,
                    "loop_enabled": self._config.loop_enabled,
                    "loop_interval_sec": self._config.loop_interval_sec,
                    "skip_on_recipe_error": self._config.skip_on_recipe_error,
                },
                "available_products": [
                    {"key": key, "label": label} for key, label, _ in PRODUCTS
                ],
            }

    def start(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._readonly:
            return {"ok": False, "error": "模拟/只读模式下不执行真实磨坊点击操作，请以真实模式启动。"}
        data = payload or {}
        valid_keys = {key for key, _, _ in PRODUCTS}
        raw_products = data.get("products")
        products = (
            [str(k) for k in raw_products if str(k) in valid_keys]
            if isinstance(raw_products, list)
            else list(DEFAULT_PRODUCT_ORDER)
        )
        if not products:
            return {"ok": False, "error": "请至少选择一种磨坊产物。"}

        with self._lock:
            if self._running:
                return {"ok": False, "error": "磨坊任务已在运行中，请先停止后再启动。"}
            self._config = MillConfig(
                products=products,
                prefer_high_quality=bool(data.get("prefer_high_quality", False)),
                loop_enabled=bool(data.get("loop_enabled", False)),
                loop_interval_sec=max(0.0, float(data.get("loop_interval_sec", 0.0) or 0.0)),
                skip_on_recipe_error=bool(data.get("skip_on_recipe_error", True)),
            )
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._running = True
            self._started_count = 0
            self._last_error = None
            self._started_at = time.time()
            self._finished_at = None
            self._logs.clear()

            t = threading.Thread(
                target=self._run_worker,
                args=(self._config, stop_event),
                name="apap-mill-worker",
                daemon=True,
            )
            self._thread = t
            t.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._stop_event is not None:
                self._stop_event.set()
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        return self.status()

    def _run_worker(self, config: MillConfig, stop_event: threading.Event) -> None:
        logger = logging.getLogger(f"apap.mill.{id(stop_event)}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.handlers.clear()

        ring_handler = _RingBufferHandler(self._logs, self._lock)
        logger.addHandler(ring_handler)

        file_handler: logging.FileHandler | None = None
        try:
            logs_dir = self._root / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            log_path = logs_dir / f"mill_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
            file_handler = logging.FileHandler(log_path, encoding="utf-8")
            file_handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
            )
            logger.addHandler(file_handler)
            logger.info("磨坊任务启动，日志文件: %s", log_path)
        except Exception:
            file_handler = None

        def on_progress(count: int) -> None:
            with self._lock:
                self._started_count = count

        try:
            runner = MillRunner(
                config,
                stop_event=stop_event,
                logger=logger,
                on_progress=on_progress,
            )
            total = runner.run()
            logger.info("磨坊任务结束，本次共排产 %d 格。", total)
        except MillStoppedError:
            logger.info("磨坊任务已手动停止。")
        except Exception as exc:
            logger.error("磨坊任务异常: %s", exc)
            with self._lock:
                self._last_error = str(exc)
        finally:
            if file_handler is not None:
                file_handler.close()
            logger.handlers.clear()
            with self._lock:
                self._running = False
                self._finished_at = time.time()
