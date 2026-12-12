"""键鼠执行服务适配器：统一走键位映射配置与可逆按键租约。"""
from __future__ import annotations

from contextlib import nullcontext
import logging
import math
import threading
from typing import Any, Callable

from src.core.exceptions import TaskDisabledException
from src.interaction.native_input import send_timed_key_down

logger = logging.getLogger(__name__)


class DefaultInputService:
    def __init__(self, *, task: Any = None) -> None:
        self._task = task
        self._held_keys: dict[str, Callable[[], None]] = {}
        self._lock = threading.RLock()

    def resolve_key(self, action_name: str, default_key: str) -> str:
        try:
            from src.interaction.key_config import resolve_game_key
            cfg = getattr(self._task, "config", None) if self._task is not None else None
            return str(resolve_game_key(cfg, action_name, default_key))
        except Exception:
            return default_key

    def tap_key(self, key: str, hold_s: float = 0.06) -> bool:
        if self._task is None:
            return False
        send_fn = getattr(self._task, "send_key", None)
        if callable(send_fn):
            send_fn(key, down_time=hold_s)
            return True
        return False

    def hold_key_scoped(self, key: str, lease_s: float = 1.2) -> Callable[[], None]:
        """到期自动松键，也可通过返回的回调提前结束租约。"""
        from src.core.task_engine import BaseTask

        if not math.isfinite(lease_s) or lease_s <= 0:
            raise ValueError('按键租期必须为有限的正数')
        task = self._task
        if isinstance(task, BaseTask):
            task._wait_if_paused()
            interaction = task.interaction
        else:
            interaction = task
        down_fn = getattr(interaction, "send_key_down", None)
        up_fn = getattr(interaction, "send_key_up", None)
        input_lock = getattr(interaction, "_input_lock", None) or nullcontext()
        executor = getattr(task, "executor", None)
        worker = getattr(executor, "thread", None)
        paused_total = getattr(task, "_paused_total", None)

        def original_run():
            return (getattr(executor, 'thread', None) is worker and getattr(task, 'executor', None) is executor
                    and getattr(task, '_paused_total', None) == paused_total)

        def _release() -> None:
            with self._lock:
                if self._held_keys.get(key) is not _release:
                    return
                self._held_keys.pop(key)
                timer.cancel()
                try:
                    with input_lock:
                        if original_run():
                            up_fn(key)
                except Exception:
                    logger.debug('Scoped key release failed for %s', key, exc_info=True)

        timer = threading.Timer(lease_s, _release)
        timer.daemon = True
        if not callable(down_fn) or not callable(up_fn):
            return _release
        with self._lock, input_lock:
            if isinstance(task, BaseTask):
                task._check_exit()
                if task.paused or task.interaction is not interaction or not original_run():
                    return _release
            previous = self._held_keys.get(key)
            if previous is not None:
                previous()
            self._held_keys[key] = _release
            try:
                send_timed_key_down(interaction, key, math.ceil(lease_s * 1000))
                timer.start()
            except TaskDisabledException:
                _release()
                raise
            except Exception:
                _release()
                logger.debug('Scoped key hold failed for %s', key, exc_info=True)
        return _release

    def click_mmb(self) -> bool:
        if self._task is None:
            return False
        fn = getattr(self._task, "middle_click", None)
        if callable(fn):
            fn()
            return True
        return False

    def click_lmb(self, hold_s: float = 0.0) -> bool:
        if self._task is None:
            return False
        fn = getattr(self._task, "click", None)
        if callable(fn):
            fn()
            return True
        return False

    def release_all(self) -> None:
        with self._lock:
            for release in tuple(self._held_keys.values()):
                release()
