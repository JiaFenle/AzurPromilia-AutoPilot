"""One user start per patrol round. Never change the saved patrol count."""
import logging
import math
import subprocess
import threading
import time

logger = logging.getLogger(__name__)


def request_shutdown():
    subprocess.Popen(['shutdown', '/s', '/t', '15'],
                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


class PatrolLoop:
    delay = 5
    countdown = 30

    def __init__(self, total, current, launch, release):
        self.total = total
        self.current = current
        self.launch = launch
        self.release = release
        self.number = 1
        self.shutdown = None
        self.shutdown_remaining = None
        self.ready = threading.Event()
        self.worker = None
        self.deadline = None

    def snapshot(self):
        return dict(round=self.number, total=self.total,
                    waiting=self.deadline is not None)

    def watch_batch(self, worker):
        """A regular patrol already owns its internal rounds. Join that one worker."""
        self.worker = worker
        self.ready.set()
        self._start_monitor()

    def _start_monitor(self):
        threading.Thread(target=self._monitor, name='patrol-loop', daemon=True).start()

    def _count_down(self):
        end = time.monotonic() + self.countdown
        logger.info('巡航已结束，%s 秒后请求关机，停止或急停可取消', self.countdown)
        while self.current():
            remaining = math.ceil(end - time.monotonic())
            if remaining <= 0:
                self.shutdown_remaining = 0
                try:
                    self.shutdown(self)
                except OSError:
                    logger.exception('自动关机调用失败')
                return
            self.shutdown_remaining = remaining
            time.sleep(0.1)
        logger.info('已取消自动关机')

    def start(self):
        result = self.launch(self)
        if result.get('ok'):
            self._start_monitor()
        else:
            self.release(self)
        return result

    def _monitor(self):
        try:
            while self.current():
                # Engine start is asynchronous. Wait for handoff, then full input/capture cleanup.
                while not self.ready.wait(0.2):
                    if not self.current():
                        return
                if self.worker is not None:
                    self.worker.join()
                if not self.current():
                    return
                if self.total and self.number >= self.total:
                    if self.shutdown is not None:
                        self._count_down()
                    return
                self.deadline = time.monotonic() + self.delay
                while time.monotonic() < self.deadline:
                    if not self.current():
                        return
                    time.sleep(0.1)
                if not self.current():
                    return
                self.deadline = None
                self.number += 1
                self.ready.clear()
                self.worker = None
                logger.info('强制自动循环：开始第 %s 轮', self.number)
                result = self.launch(self)
                if not result.get('ok'):
                    logger.warning('强制自动循环启动失败：%s', result.get('error'))
                    self.ready.set()
        finally:
            self.release(self)
