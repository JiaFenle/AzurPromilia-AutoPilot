"""真实模式下按进程实例管理游戏 CPU 亲和性和优先级。"""
import ctypes
import logging
import struct
import threading

import win32api
import win32con
import win32event
import win32process

from src.core.game_window import find_game_hwnd
from src.core.game_priority import PRIORITY_CLASSES, PRIORITY_DEFAULT, PRIORITY_KEY

KEY = '游戏排除第一颗物理核心'
logger = logging.getLogger(__name__)


def first_core_mask():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    if ctypes.sizeof(ctypes.c_void_p) != 8 or kernel.GetActiveProcessorGroupCount() != 1:
        raise RuntimeError('仅支持 64 位进程及单个处理器组')
    query = kernel.GetLogicalProcessorInformationEx
    size = ctypes.c_uint32()
    query(0, None, ctypes.byref(size))  # RelationProcessorCore
    buf = ctypes.create_string_buffer(size.value)
    if not query(0, buf, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    offset = 0
    while offset < size.value:
        _, length = struct.unpack_from('<II', buf, offset)
        if not 48 <= length <= size.value - offset:
            raise RuntimeError('处理器拓扑数据异常')
        # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX 的首个 GROUP_AFFINITY.Mask
        mask, = struct.unpack_from('<Q', buf, offset + 32)
        if mask & 1:
            return mask
        offset += length
    raise RuntimeError('未找到 CPU 0 所属物理核心')


def open_game():
    hwnd = find_game_hwnd(timeout=0)
    if not hwnd:
        return None
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    rights = win32con.SYNCHRONIZE | win32con.PROCESS_SET_INFORMATION | 0x1000  # QUERY_LIMITED_INFORMATION
    handle = win32api.OpenProcess(rights, False, pid)
    try:
        if find_game_hwnd(timeout=0) == hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
            return handle
    except Exception:
        handle.Close()
        raise
    handle.Close()
    return None


def read_mask(handle):
    return win32process.GetProcessAffinityMask(handle)[0]


def verify_mask(handle, mask):
    if read_mask(handle) != mask:
        raise RuntimeError('亲和性回读值与目标不一致')


class GameAffinity:
    def __init__(self, runtime):
        self.runtime = runtime
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name='game-affinity', daemon=True)
        self.handle = None
        self.original = self.applied = None
        self.priority_original = self.priority_applied = None

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join()

    def _release(self):
        self.handle.Close()
        self.handle = None
        self.original = self.applied = None
        self.priority_original = self.priority_applied = None

    def sync(self, enabled, priority=PRIORITY_DEFAULT):
        # 持有原进程句柄，窗口重建、失焦或 PID 被复用都不会误恢复到其他进程。
        if self.handle is not None and win32event.WaitForSingleObject(self.handle, 0) == win32event.WAIT_OBJECT_0:
            self._release()
        if priority not in PRIORITY_CLASSES:
            priority = PRIORITY_DEFAULT
        if self.handle is None:
            if not enabled and priority == PRIORITY_DEFAULT:
                return
            self.handle = open_game()
            if self.handle is None:
                return
        try:
            self._sync_priority(priority)
        finally:
            # 任一设置失败时仍要尝试应用或恢复另一项。
            self._sync_affinity(enabled)
        if not enabled and priority == PRIORITY_DEFAULT:
            self._release()

    def _sync_priority(self, priority):
        target = (None if priority == PRIORITY_DEFAULT
                  else getattr(win32process, PRIORITY_CLASSES[priority]))
        if self.priority_applied == target:
            return
        current = win32process.GetPriorityClass(self.handle)
        if target is None:
            if current == self.priority_applied and current != self.priority_original:
                self._write_priority(self.priority_original)
                logger.info('已恢复游戏原始进程优先级')
            self.priority_original = self.priority_applied = None
            return
        # 连续切换档位保留首次原值；中途手动调整过则把新值作为恢复基准。
        if current != self.priority_applied:
            self.priority_original = current
        if current != target:
            self._write_priority(target)
        self.priority_applied = target
        logger.info('游戏进程优先级：%s', priority)

    def _write_priority(self, target):
        win32process.SetPriorityClass(self.handle, target)
        self.priority_applied = target
        if win32process.GetPriorityClass(self.handle) != target:
            raise RuntimeError('游戏进程优先级回读值与目标不一致')

    def _sync_affinity(self, enabled):
        if not enabled:
            if self.applied is not None and self.original != self.applied:
                if read_mask(self.handle) == self.applied:
                    win32process.SetProcessAffinityMask(self.handle, self.original)
                    verify_mask(self.handle, self.original)
                    logger.info('已恢复游戏原始 CPU 亲和性')
                else:
                    logger.info('游戏 CPU 亲和性已被外部修改，保留当前设置')
            self.original = self.applied = None
            return
        if self.applied is not None:
            return
        original = read_mask(self.handle)
        target = original & ~first_core_mask()
        if not target:
            raise RuntimeError('排除后没有可用线程，已跳过')
        self.original = original
        if original != target:
            win32process.SetProcessAffinityMask(self.handle, target)
        # 写入成功但回读失败时也保留恢复所需的原值。
        self.applied = target
        verify_mask(self.handle, target)
        logger.info('游戏已排除第一颗物理核心，剩余 %d 个逻辑处理器', target.bit_count())

    def _run(self):
        previous_error = None
        while not self.stop.is_set():
            try:
                task = getattr(self.runtime, 'task', None)
                config = task.config if task is not None else {}
                self.sync(config.get(KEY) is True, config.get(PRIORITY_KEY, PRIORITY_DEFAULT))
                previous_error = None
            except Exception as exc:
                if str(exc) != previous_error:
                    logger.warning('游戏进程设置失败：%s', exc)
                    previous_error = str(exc)
            self.stop.wait(5 if previous_error else 1)
        try:
            self.sync(False)
        except Exception:
            logger.exception('退出时恢复游戏进程设置失败')
            if self.handle is not None:
                self._release()
