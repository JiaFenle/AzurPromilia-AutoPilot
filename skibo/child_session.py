"""Windows child-session host protocol and worker lifetime."""
from __future__ import annotations

import base64
import csv
import ctypes
import http.client
import json
import logging
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

DEFAULT_CONFIG = {
    'mode': 'local',
    'auto_connect_on_start': False,
    'auto_launch_game': False,
    'game_exe_path': '',
    'width': 1920,
    'height': 1080,
    'suppress_startup_apps': True,
    'logoff_on_exit': True,
    'gamepad_guard': True,
    'hidden_error_guard': True,
}
GAME_CANDIDATE = Path(r'E:\AzurPromilia\1.0.2.2\launcher.exe')
TOKEN_HEADER = 'X-Kibo-Token'
ACTIVE_KEYS = ('running', 'enabled', 'paused', 'recording_active')
logger = logging.getLogger(__name__)
DIAGNOSTIC_LIMIT = 2048
STDERR_READ_LIMIT = 8192
_SENSITIVE_KEY = re.compile(r'(?i)(?:[\w-]*token|password|passwd|pwd|secret|authorization|args(?:[-_]b64)?)$')
_SECRET_ARGUMENT = re.compile(
    r'''(?i)--(?:[\w-]*token|password|passwd|pwd|secret|args-b64)(?:=|\s+)'''
    r'''(?:"((?:\\.|[^"\\])*)"|'([^']*)'|([^\s]+))''')
_SENSITIVE_LABEL = re.compile(
    r'''(?i)(--(?:[\w-]*token|password|passwd|pwd|secret|args-b64)(?:=|\s+)'''
    r'''|\b(?:[\w-]*token|password|passwd|pwd|secret|authorization|args[-_]b64)["']?\s*[:=]\s*)[^\r\n]*''')
_PRIVATE_CONTEXT = re.compile(r'(?i)\b(?:request|command(?:[-_ ]?line)?|arguments|args)\s*[:=]')


def _safe_diagnostic(message, sensitive=()):
    text = str(message)
    # Never truncate a raw secret, or retain pieces of an oversized line.
    if len(text) > STDERR_READ_LIMIT:
        return '[诊断内容过长，已省略]'
    if re.search(r'''["'](?:cmd|args|request)["']\s*:''', text):
        return '[宿主请求内容已省略]'
    if re.search(r'--(?:child-worker|parent-pid|args-b64)\b', text, re.IGNORECASE):
        return '[宿主命令行已省略]'
    context = _PRIVATE_CONTEXT.search(text)
    if context:
        text = text[:context.start()] + '[宿主命令或请求内容已省略]'
    for value in sorted((value for value in sensitive if value), key=len, reverse=True):
        for variant in (value, json.dumps(value, ensure_ascii=False)[1:-1], json.dumps(value)[1:-1]):
            text = text.replace(variant, '[已脱敏]')
    text = _SENSITIVE_LABEL.sub(lambda match: match[1] + '[已脱敏]', text)
    text = ' '.join(text.split())
    return text if len(text) <= DIAGNOSTIC_LIMIT else text[:DIAGNOSTIC_LIMIT - 1] + '…'


def _persist_log(level, message):
    try:
        logger.log({'debug': logging.DEBUG, 'info': logging.INFO, 'warning': logging.WARNING,
                    'error': logging.ERROR}.get(level, logging.INFO), '%s', message)
    except Exception:
        # A broken handler must not interrupt host readers or process cleanup.
        pass


class _HostDiagnostics:
    def __init__(self):
        self.lines = deque(maxlen=20)
        self.sensitive = set()
        self.sensitive_size = 0
        self.omitted = False
        self.exit_error = ''
        self.lock = threading.Lock()

    def remember(self, fields):
        # Keep only values needed for redaction, never the request or command log.
        with self.lock:
            for key, value in fields.items():
                if not isinstance(value, str) or not value or not _SENSITIVE_KEY.fullmatch(key):
                    continue
                values = [value]
                if key == 'args':
                    values.append(base64.b64encode(value.encode('utf-8')).decode('ascii'))
                    values.extend(next(part for part in match.groups() if part is not None).replace('\\"', '"')
                                  for match in _SECRET_ARGUMENT.finditer(value))
                for secret in values:
                    if secret in self.sensitive:
                        continue
                    if self.sensitive_size + len(secret) > 65536:
                        self.omitted = True
                        return
                    self.sensitive.add(secret)
                    self.sensitive_size += len(secret)

    def redact(self, message):
        with self.lock:
            if self.omitted:
                return '[诊断内容已省略：敏感参数超出缓存上限]'
            return _safe_diagnostic(message, self.sensitive)

    def record(self, message):
        safe = self.redact(message)
        if safe:
            with self.lock:
                self.lines.append(safe)
        return safe

    def summary(self):
        with self.lock:
            return ' | '.join(list(self.lines)[-3:])[:DIAGNOSTIC_LIMIT]


def begin_runtime_shutdown(runtime, *, require_idle):
    # EngineRuntime uses this lock to admit starts from the API, scheduler and hotkeys.
    with runtime._lock:
        if require_idle:
            snapshot = runtime.snapshot()
            if any(snapshot.get(key) for key in ACTIVE_KEYS) or runtime._is_busy():
                return False
        runtime._shutting_down = True
        return True


class SessionError(RuntimeError):
    pass


class HostCommandError(SessionError):
    pass


def require_child_session_runtime():
    if sys.platform != 'win32':
        return
    from skibo.runtime_requirements import runtime_requirements
    desktop_runtime = next(row for row in runtime_requirements() if row['id'] == 'dotnet_desktop8')
    if not desktop_runtime['available']:
        raise SessionError('缺少 .NET 8 Desktop Runtime x64。请在“设置 → 运行资源”点击官方下载安装，完成后重启 APAP。')


def validate_config(values):
    for key, value in values.items():
        if key not in DEFAULT_CONFIG or type(value) is not type(DEFAULT_CONFIG[key]):
            raise ValueError(f'无效的子会话设置：{key}')
        if key == 'mode' and value not in ('child', 'local'):
            raise ValueError('mode 必须为 local 或 child')
        if key in ('width', 'height') and not 1 <= value <= 8192:
            raise ValueError(f'{key} 必须在 1 到 8192 之间')
        if key == 'game_exe_path' and '\0' in value:
            raise ValueError('无效的游戏程序路径')
    return values


class ChildSessionConfig:
    def __init__(self, root):
        self.path = Path(root) / 'configs' / 'child-session.local.json'
        self.values = DEFAULT_CONFIG.copy()
        if self.path.is_file():
            values = json.loads(self.path.read_text(encoding='utf-8-sig'))
            if not isinstance(values, dict):
                raise ValueError('子会话配置必须为 JSON 对象')
            self.values.update(validate_config(values))

    def save(self, values):
        from src.core.file_util import atomic_write_json

        updated = {**self.values, **validate_config(values)}
        atomic_write_json(self.path, updated)
        self.values = updated


class NativeHost:
    def __init__(self, exe, on_event):
        self.exe = exe
        self.on_event = on_event
        self.process = None
        self.reader = None
        self.stderr_reader = None
        self._readers = []
        self._diagnostics = None
        self.closed = False
        self.pending = {}
        self.lock = threading.Lock()

    def request(self, cmd, *, timeout=20, cancel=None, **fields):
        request_id = uuid.uuid4().hex
        reply = queue.Queue()
        write_failed = False
        with self.lock:
            if self.closed and cmd != 'shutdown':
                raise SessionError('子会话宿主正在关闭')
            if self.process is None or self.process.poll() is not None:
                if self.closed:
                    return {}
                if not self.exe.is_file():
                    raise SessionError(f'找不到子会话宿主：{self.exe}')
                require_child_session_runtime()
                diagnostics = _HostDiagnostics()
                diagnostics.remember(fields)
                self.process = subprocess.Popen(
                    [str(self.exe), '--parent-pid', str(os.getpid())],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    encoding='utf-8', errors='replace', bufsize=1,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
                self._diagnostics = diagnostics
                self.stderr_reader = threading.Thread(target=self._read_stderr,
                                                      args=(self.process, diagnostics), daemon=True,
                                                      name='child-session-stderr')
                self.reader = threading.Thread(target=self._read,
                                               args=(self.process, diagnostics, self.stderr_reader), daemon=True,
                                               name='child-session-stdio')
                self._readers = [entry for entry in self._readers if any(t.is_alive() for t in entry[1:])]
                self._readers.append((self.process, self.reader, self.stderr_reader))
                self.stderr_reader.start()
                self.reader.start()
            else:
                diagnostics = self._diagnostics
                diagnostics.remember(fields)
            if diagnostics.exit_error:
                raise SessionError(diagnostics.exit_error)
            process = self.process
            stderr_reader = self.stderr_reader
            self.pending[request_id] = (process, reply)
            try:
                process.stdin.write(json.dumps({'id': request_id, 'cmd': cmd, **fields},
                                               ensure_ascii=False) + '\n')
                process.stdin.flush()
            except (OSError, ValueError):
                self.pending.pop(request_id, None)
                write_failed = True
        if write_failed:
            raise SessionError(self._exit_message(process, diagnostics, stderr_reader))
        try:
            expires = time.monotonic() + timeout
            while True:
                remaining = expires - time.monotonic()
                if remaining <= 0 or (cancel is not None and cancel.is_set()):
                    if cmd in ('connect', 'launch'):
                        with self.lock:
                            try:
                                process.stdin.write(json.dumps({'cmd': 'cancel', 'target': request_id}) + '\n')
                                process.stdin.flush()
                            except (OSError, ValueError):
                                pass
                        # Keep the request registered until native cleanup acknowledges cancellation.
                        result = reply.get(timeout=18)
                        if result.get('ok') and cancel is not None:
                            cancel.set()
                        break
                    raise queue.Empty
                try:
                    result = reply.get(timeout=min(remaining, .2) if cancel is not None else remaining)
                    break
                except queue.Empty:
                    if cancel is None:
                        raise
        except queue.Empty:
            detail = diagnostics.summary()
            raise SessionError(f'子会话宿主操作超时：{cmd}' + (f'；stderr: {detail}' if detail else '')) from None
        finally:
            with self.lock:
                self.pending.pop(request_id, None)
        if result.get('host_exited'):
            raise SessionError(result['error'])
        if not result.get('ok'):
            raise HostCommandError(result.get('error') or result.get('message') or f'子会话宿主操作失败：{cmd}')
        return result.get('data') or {}

    def _emit_event(self, event):
        try:
            self.on_event(event)
        except Exception:
            if event.get('message'):
                _persist_log(event.get('level', 'warning'), event['message'])

    @staticmethod
    def _close_stream(stream):
        try:
            stream.close()
        except Exception:
            pass

    def _read_stderr(self, process, diagnostics):
        try:
            while line := process.stderr.readline(STDERR_READ_LIMIT + 1):
                if len(line) > STDERR_READ_LIMIT:
                    # Drain the rest in bounded chunks; none of a partial secret may escape.
                    while not line.endswith('\n'):
                        line = process.stderr.readline(STDERR_READ_LIMIT + 1)
                        if not line:
                            break
                    line = '[宿主 stderr 行过长，已省略]'
                message = diagnostics.record(line)
                if message:
                    self._emit_event({'type': 'event', 'event': 'log', 'level': 'warning',
                                      'message': '子会话宿主 stderr：' + message})
        except Exception:
            diagnostics.record('[宿主 stderr 读取中断]')
        finally:
            self._close_stream(process.stderr)

    @staticmethod
    def _exit_message(process, diagnostics, stderr_reader):
        code = process.poll()
        if code is None:
            try:
                code = process.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if stderr_reader is not threading.current_thread():
            stderr_reader.join(0.5)
        if code is None:
            message = '子会话宿主 stdout 已关闭（exit code: 未知，进程尚未退出）'
        else:
            message = f'子会话宿主已退出（exit code: {code}）'
        detail = diagnostics.summary()
        return message + (f'；stderr: {detail}' if detail else '')

    def _read(self, process, diagnostics, stderr_reader):
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                for key in ('message', 'error'):
                    if message.get(key):
                        message[key] = diagnostics.redact(message[key])
                if message.get('type') == 'response' and isinstance(message.get('id'), str):
                    with self.lock:
                        pending = self.pending.get(message['id'])
                        if pending and pending[0] is process:
                            pending[1].put(message)
                elif message.get('type') == 'event':
                    self._emit_event(message)
        except Exception:
            diagnostics.record('[宿主 stdout 读取中断]')
        finally:
            error = self._exit_message(process, diagnostics, stderr_reader)
            with self.lock:
                diagnostics.exit_error = error
                for owner, reply in self.pending.values():
                    if owner is process:
                        reply.put({'ok': False, 'host_exited': True, 'error': error})
            self._close_stream(process.stdin)
            self._close_stream(process.stdout)
            if not self.closed:
                self._emit_event({'type': 'event', 'event': 'state_changed', 'state': 'error', 'level': 'error', 'message': error})

    def close(self, logoff):
        with self.lock:
            self.closed = True
            process = self.process
            readers = list(self._readers)
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    self.request('shutdown', logoff=logoff, timeout=22)
                    process.wait(timeout=5)
                except (SessionError, OSError, subprocess.TimeoutExpired):
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
        finally:
            for owner, stdout_reader, stderr_reader in readers:
                for reader in (stdout_reader, stderr_reader):
                    if reader is not threading.current_thread():
                        reader.join(2)
                for stream in (owner.stdin, owner.stdout, owner.stderr):
                    self._close_stream(stream)
                for reader in (stdout_reader, stderr_reader):
                    if reader is not threading.current_thread() and reader.is_alive():
                        reader.join(2)
            with self.lock:
                self.process = self.reader = self.stderr_reader = None
                self._readers.clear()


def _game_sessions():
    if sys.platform != 'win32':
        return set(), None
    try:
        result = subprocess.run(
            ['tasklist', '/FI', 'IMAGENAME eq AzurPromilia.exe', '/FO', 'CSV', '/NH'],
            capture_output=True, text=True, errors='replace', check=True, timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        sessions = {int(row[3]) for row in csv.reader(result.stdout.splitlines())
                    if len(row) >= 4 and row[0].lower() == 'azurpromilia.exe' and row[3].isdigit()}
        return sessions, ctypes.windll.kernel32.WTSGetActiveConsoleSessionId()
    except (OSError, subprocess.SubprocessError):
        return set(), None


class EngineLease:
    """Process-owned byte lock shared across Windows sessions for this data root."""
    def __init__(self, root):
        self.file = None
        self.path = Path(root) / 'configs' / '.apap-engine.lock'

    def acquire(self, timeout: float = 5.0):
        if sys.platform != 'win32':
            return
        import msvcrt
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            handle = self.path.open('a+b')
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                self.file = handle
                return
            except OSError as exc:
                handle.close()
                if time.monotonic() >= deadline:
                    raise SessionConflict('同一数据目录已有引擎运行，请先停止旧实例') from exc
                time.sleep(0.15)

    def release(self):
        if self.file:
            self.file.close()
            self.file = None


def _worker_identity(launched, reported, session):
    if type(launched) is not int or launched <= 0 or type(reported) is not int or reported <= 0:
        return False
    if launched == reported:
        return True
    if sys.platform != 'win32' or getattr(sys, 'frozen', False) or sys.prefix == sys.base_prefix:
        return False
    # Windows venv redirectors wait for a direct child running the base interpreter.
    import psutil
    try:
        parent, worker = psutil.Process(launched), psutil.Process(reported)
        if worker.ppid() != launched or not os.path.samefile(parent.exe(), sys.executable):
            return False
        if not os.path.samefile(worker.exe(), sys._base_executable):
            return False
        for pid in (launched, reported):
            sid = ctypes.c_ulong()
            if not ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)) or sid.value != session:
                return False
        return parent.is_running() and worker.is_running()
    except (psutil.Error, OSError, AttributeError):
        return False


class ProcessWatch:
    """Keep a process handle so PID reuse cannot change the process we wait for."""
    def __init__(self, pid):
        from ctypes import wintypes

        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.OpenProcess(0x00100000, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def exited(self, seconds):
        result = self.kernel.WaitForSingleObject(self.handle, int(seconds * 1000))
        if result not in (0, 258):
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0

    def close(self):
        self.kernel.CloseHandle(self.handle)


class WorkerLifetime:
    def __init__(self, parent_pid):
        self.parent = ProcessWatch(parent_pid) if parent_pid else None
        self.stopping = threading.Event()
        if self.parent:
            threading.Thread(target=self._watch_parent, daemon=True, name='child-parent-watch').start()
        threading.Thread(target=self._keep_awake, daemon=True, name='child-keep-awake').start()

    def _watch_parent(self):
        try:
            while not self.stopping.is_set():
                if self.parent.exited(0.5):
                    self.stopping.set()
        finally:
            self.parent.close()

    def _keep_awake(self):
        if sys.platform == 'win32':
            continuous = 0x80000000
            set_state = ctypes.windll.kernel32.SetThreadExecutionState
            set_state.argtypes = [ctypes.c_uint32]
            set_state(continuous | 0x01 | 0x02)
            try:
                self.stopping.wait()
            finally:
                set_state(continuous)


class ChildSessionManager:
    def __init__(self, root, repo_root, *, force_child=False):
        self.root = Path(root)
        self.repo_root = Path(repo_root)
        self.config = ChildSessionConfig(root)
        self.mode = 'child' if force_child else self.config.values['mode']
        self.state = 'disconnected'
        self.session_id = None
        self.preview_visible = False
        self.preview_read_only = False
        self.worker_port = None
        self.worker_token = None
        self.worker_process = None
        self.identity_error = False
        self.env = {}
        self.env_until = 0
        self.env_lock = threading.Lock()
        self.start_lock = threading.Lock()
        self.attempt = ''
        self.attempt_logs = deque(maxlen=160)
        self.stage = 'idle'
        self.started_at = None
        self.failure = ''
        self.abort = threading.Event()
        self.lease = EngineLease(root)
        self.log_lock = threading.Lock()
        self.last_error = ''
        self.logs = deque(maxlen=80)
        self.lock = threading.Lock()
        self.host = NativeHost(self.repo_root / 'native' / 'apap_child_session_host.exe', self._event)
        self.cancel_connect = threading.Event()
        from skibo.child_session_guard import ChildSessionSafetyMonitor
        self.safety_guard = ChildSessionSafetyMonitor(self)

    def _diagnostic(self, message):
        return _safe_diagnostic(message, (self.worker_token,))

    def _log(self, level, message):
        message = self._diagnostic(message)
        level = level if level in ('debug', 'info', 'warning', 'error') else 'info'
        with self.lock:
            self.logs.append({'ts': datetime.now().strftime('%H:%M:%S'), 'level': level, 'message': message})
            self.attempt_logs.append(self.logs[-1].copy())
        _persist_log(level, message)
        try:
            with self.log_lock:
                path = self.root / 'logs' / 'child-session-startup.log'
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists() and path.stat().st_size > 2_000_000:
                    path.replace(path.with_suffix('.log.1'))
                with path.open('a', encoding='utf-8') as out:
                    out.write(f'{datetime.now().isoformat(timespec="milliseconds")} {self.attempt or "-"} {level} {message!r}\n')
        except OSError:
            pass

    def _failure_bundle(self, stage, error, session_id=None):
        # Never let diagnostic I/O replace the original failure or delay cleanup.
        try:
            import zipfile
            from skibo.diag_export import _app_version_tag

            with self.lock:
                attempt = self.attempt
                entries = list(self.attempt_logs)
            if not attempt:
                return

            def clean(value):
                text = self._diagnostic(value)
                return re.sub(r'(?i)[a-z]:[\\/]users[\\/][^\\/\s]+', '<profile>', text)

            now = datetime.now().astimezone()
            info = dict(schema=1, app_version=_app_version_tag(), attempt=attempt,
                        time=now.isoformat(), stage=stage, error=clean(error),
                        elapsed_s=round(time.monotonic() - self.started_at, 2) if self.started_at else None,
                        session_id=session_id, host_available=self.host.exe.is_file(),
                        windows=sys.getwindowsversion().build if hasattr(sys, 'getwindowsversion') else None,
                        packaged=bool(getattr(sys, 'frozen', False)),
                        config={k: self.config.values.get(k) for k in (
                            'width', 'height', 'suppress_startup_apps', 'logoff_on_exit', 'auto_launch_game')},
                        preview_read_only=self.preview_read_only,
                        os_display_name=clean(self.env.get('os_display_name', '')),
                        environment={k: self.env[k] for k in (
                            'is_windows_64bit', 'is_system_supported', 'is_child_sessions_enabled',
                            'is_term_service_running', 'is_schedule_service_running', 'is_rdp_hardware_gpu_enabled',
                            'active_child_session_id', 'is_ready') if k in self.env})
            folder = self.root / 'exports'
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f'APAP-child-session-{now:%Y%m%d-%H%M%S}-{attempt}.zip'
            tmp = path.with_suffix('.tmp')
            try:
                with zipfile.ZipFile(tmp, 'w', compression=zipfile.ZIP_DEFLATED) as z:
                    z.writestr('summary.json', json.dumps(info, ensure_ascii=False, indent=2))
                    z.writestr('child-session.log', '\n'.join(
                        f"{e['ts']} {e['level']} {clean(e['message'])}" for e in entries))
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
            self._log('info', f'子会话诊断包已保存到 exports/{path.name}，可反馈给作者')
            archives = [f for f in folder.glob('APAP-child-session-*.zip')
                        if re.fullmatch(r'APAP-child-session-[0-9]{8}-[0-9]{6}-[a-f0-9]{12}\.zip', f.name)
                        and f != path]
            for old in sorted(archives, key=lambda f: f.stat().st_mtime, reverse=True)[9:]:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception as exc:
            self._log('warning', f'子会话诊断包写入失败 ({type(exc).__name__})')

    def cancel_start(self, reason='启动已取消'):
        with self.lock:
            if self.state not in ('connecting', 'launching_worker'):
                return
            self.failure = self.failure or reason
            self.abort.set()

    def _event(self, event):
        dropped = False
        message = self._diagnostic(event['message']) if event.get('message') else ''
        if event.get('event') == 'transport_lost':
            self.cancel_start(message or '子会话连接已断开')
        if event.get('event') == 'state_changed':
            with self.lock:
                if (self.state in ('connecting', 'launching_worker') and
                        event.get('state') in ('disconnected', 'error', 'disconnecting')):
                    self.failure = self.failure or message or '启动期间子会话已断开'
                    self.abort.set()
                previous_session = self.session_id
                self.session_id = event.get('session_id')
                self.preview_visible = bool(event.get('preview_visible'))
                if 'preview_read_only' in event:
                    self.preview_read_only = bool(event.get('preview_read_only'))
                if (self.state == 'ready' and
                        event.get('state') in ('disconnected', 'error', 'disconnecting')):
                    self.state = 'error'
                    self.last_error = message or '子会话连接已断开'
                    dropped = True
        if message:
            self._log(event.get('level', 'info'), message)

        if dropped:
            self._failure_bundle('disconnected', self.last_error, previous_session)

    @property
    def worker_ready(self):
        return self.state == 'ready'

    def refresh_environment(self, force=False):
        with self.env_lock:
            if not force and time.monotonic() < self.env_until:
                return self.env
            self.env_until = 0
            self.env = {}
            env = self.host.request('check_env', timeout=5)
            if not isinstance(env, dict) or not isinstance(env.get('is_ready'), bool):
                raise SessionError('子会话体检未返回有效结果')
            self.env = env
            self.env_until = time.monotonic() + 30
            return env

    def status(self, local_engine_loaded, refresh=False):
        if self.host.exe.is_file() and self.state not in ('connecting', 'launching_worker', 'disconnecting'):
            try:
                self.refresh_environment(refresh)
            except (SessionError, OSError) as exc:
                self._log('warning', str(exc))
        sessions, console = _game_sessions()
        exited = False
        with self.lock:
            if self.worker_ready and self.worker_process and self.worker_process.exited(0):
                self.state = 'error'
                self.last_error = '子会话工作进程已退出'
                exited = True
            guard_fields = self.safety_guard.status_fields(probe_when_idle=(self.mode == 'child'))
            snapshot = dict(ok=True, mode=self.mode, state=self.state, session_id=self.session_id,
                        preview_visible=self.preview_visible, preview_read_only=self.preview_read_only,
                        worker_port=self.worker_port,
                        worker_ready=self.worker_ready, host_available=self.host.exe.is_file(),
                        local_engine_loaded=local_engine_loaded, game_in_main_session=console in sessions,
                        game_in_child_session=self.session_id in sessions,
                        detected_game_path=str(GAME_CANDIDATE) if GAME_CANDIDATE.is_file() else '',
                        **guard_fields,
                        config=self.config.values.copy(), env=self.env.copy(),
                        last_error=self.last_error, logs=list(self.logs))

        if exited:
            self._failure_bundle('worker_exit', snapshot['last_error'], snapshot['session_id'])
        return snapshot

    def repair(self):
        self.env_until = 0
        self.host.request('repair_env', timeout=120)
        self.refresh_environment(True)

    def preview(self, visible, read_only=None):
        fields = {'visible': visible}
        if read_only is not None:
            fields['read_only'] = bool(read_only)
        result = self.host.request('set_preview', **fields)
        self.preview_visible = bool(result.get('preview_visible', visible))
        if 'preview_read_only' in result:
            self.preview_read_only = bool(result['preview_read_only'])
        elif read_only is not None:
            self.preview_read_only = bool(read_only)

    def launch_game(self, exe_path=None):
        if not self.worker_ready or self.session_id is None:
            raise SessionError('后台子会话未连接')
        path = Path(exe_path if exe_path is not None else self.config.values['game_exe_path'])
        if not path.is_absolute() or not path.is_file() or path.suffix.lower() != '.exe':
            raise ValueError('请选择有效的游戏或启动器 EXE 路径')
        try:
            self.host.request('launch', timeout=60, session_id=self.session_id, exe=str(path), args='',
                              cwd=str(path.parent), no_window=False, elevated=True)
        except HostCommandError as exc:
            if 'no linked administrator token' not in str(exc).lower():
                raise
            self._log('warning', '当前账户无关联管理员令牌，子会话开游戏回退为标准权限启动')
            self.host.request('launch', timeout=60, session_id=self.session_id, exe=str(path), args='',
                              cwd=str(path.parent), no_window=False, elevated=False)

    def worker_request(self, path, method='GET', timeout=2):
        conn = http.client.HTTPConnection('127.0.0.1', self.worker_port, timeout=timeout)
        try:
            conn.request(method, path, headers={TOKEN_HEADER: self.worker_token})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def connect(self, show_preview=False, auto_launch_game=None):
        if not self.start_lock.acquire(False):
            raise SessionConflict('子会话正在启动')
        try:
            if self.worker_ready:
                return
            if self.worker_port is not None or self.session_id is not None:
                self.disconnect(require_idle=True)
            self._connect(show_preview, auto_launch_game)
        finally:
            self.start_lock.release()

    def _connect(self, show_preview, auto_launch_game):
        config = self.config.values
        with self.lock:
            self.attempt = uuid.uuid4().hex[:12]
            self.attempt_logs.clear()
        started = time.monotonic()
        self.started_at = started
        deadline = started + 300
        with self.lock:
            self.failure = self.last_error = ''
            self.abort.clear()
            self.state = 'connecting'

        def budget(stage, seconds):
            self.stage = stage
            if self.abort.is_set() or self.cancel_connect.is_set():
                raise SessionError(self.failure or '启动已取消')
            left = deadline - time.monotonic()
            if left <= 0:
                raise SessionError('子会话启动总时限已到')
            self._log('info', f'{stage} elapsed={time.monotonic()-started:.2f}s')
            return min(seconds, left)

        try:
            budget('preflight', 5)
            env = self.refresh_environment(True)
            if not env['is_ready']:
                raise SessionError('子会话环境未就绪 ' + ' '.join(env.get('diagnostics', [])))
            result = self.host.request('connect', timeout=budget('rdp', 300), cancel=self.abort, width=config['width'], height=config['height'],
                                       show_preview=show_preview, suppress_startup=config['suppress_startup_apps'],
                                       logoff_on_exit=config['logoff_on_exit'])
            self.session_id = result.get('session_id', self.session_id)
            budget('desktop', 5)
            if self.session_id is None:
                raise SessionError('宿主未返回子会话 ID')
            self.preview_visible = bool(result.get('preview_visible', show_preview))
            self.state = 'launching_worker'
            for retry in range(2):
                port = _worker_port()
                token = secrets.token_urlsafe(32)
                frozen = getattr(sys, 'frozen', False)
                args = [] if frozen else ['-B', str(self.repo_root / 'app_desktop.py')]
                args += ['--real', '--serve-only', '--child-worker', '--port', str(port), '--token', token,
                         '--parent-pid', str(os.getpid()), '--data-root', str(self.root)]
                launch_timeout = budget('worker', 60)
                self.worker_port, self.worker_token = port, token
                try:
                    result = self.host.request('launch', timeout=launch_timeout, cancel=self.abort, session_id=self.session_id, exe=sys.executable,
                                               args=subprocess.list2cmdline(args), no_window=True, elevated=True,
                                               cwd=str(Path(sys.executable).parent if frozen else self.repo_root))
                except HostCommandError as exc:
                    error = self._diagnostic(exc)
                    self.worker_port = self.worker_token = None
                    raise HostCommandError(error) from None
                pid = result.get('pid') or result.get('process_id')
                if pid and sys.platform == 'win32':
                    self.worker_process = ProcessWatch(pid)
                health_deadline = time.monotonic() + budget('health', 45)
                while (remaining := health_deadline - time.monotonic()) > 0 and not self.cancel_connect.is_set() and not self.abort.is_set():
                    if self.worker_process and self.worker_process.exited(0):
                        if retry or frozen:
                            raise SessionError('子会话工作进程提前退出')
                        self.worker_process.close()
                        self.worker_process = None
                        self.worker_port = self.worker_token = None
                        self._log('warning', f'工作进程 {pid} 已退出，等待桌面稳定后重试一次')
                        self.abort.wait(1.5)
                        break
                    try:
                        status, health = self.worker_request('/api/health', timeout=min(2, remaining))
                        if status == 200 and isinstance(health, dict) and health.get('ok') is True:
                            if not _worker_identity(pid, health.get('worker_pid'), self.session_id):
                                self.identity_error = True
                                raise SessionError('工作进程健康检查 PID 不匹配')
                            if pid != health['worker_pid']:
                                self._log('info', f"venv launcher={pid} worker={health['worker_pid']}")
                            if self.worker_process is None and sys.platform == 'win32':
                                self.worker_process = ProcessWatch(health['worker_pid'])
                            break
                    except (OSError, http.client.HTTPException, ValueError):
                        pass
                    self.abort.wait(0.25)
                else:
                    raise SessionError('子会话工作进程未就绪')
                if self.worker_process is not None or self.worker_port is not None:
                    break
            with self.lock:
                if self.abort.is_set() or self.cancel_connect.is_set() or self.session_id is None:
                    raise SessionError(self.failure or '启动已取消')
                self.state = 'ready'
            self.safety_guard.clear_alert()
            self.safety_guard.start()
            self._log('info', f'ready elapsed={time.monotonic()-started:.2f}s')
        except (SessionError, OSError) as exc:
            failed_session = self.session_id
            original_error = self._diagnostic(self.failure or exc)
            self.last_error = original_error
            self._log('error', original_error)
            self.state = 'error'
            try:
                self.disconnect(logoff=False, force_cleanup=True)
            except (SessionError, OSError) as cleanup:
                self._log('error', str(cleanup))
            self.last_error = original_error
            self.state = 'error'
            if not self.cancel_connect.is_set() and original_error != '启动已取消':
                self._failure_bundle(self.stage, original_error, failed_session)
            error_type = HostCommandError if isinstance(exc, HostCommandError) else SessionError
            raise error_type(original_error) from None
        launch_game = config['auto_launch_game'] if auto_launch_game is None else auto_launch_game
        if launch_game:
            self.launch_game()

    def disconnect(self, logoff=None, *, require_idle=False, force_cleanup=False):
        self.safety_guard.stop()
        logoff = self.config.values['logoff_on_exit'] if logoff is None else logoff
        prior_state = self.state
        self.state = 'disconnecting'
        try:
            if self.worker_port is not None:
                try:
                    self._stop_worker(require_idle)
                except (SessionError, OSError) as exc:
                    if not force_cleanup:
                        raise
                    # Retain the handle and endpoint until a later stop confirms exit.
                    raise SessionError(self._diagnostic(exc)) from exc
            if self.session_id is not None:
                self.host.request('disconnect', logoff=logoff)
        except SessionConflict:
            self.state = prior_state
            raise
        except (SessionError, OSError) as exc:
            self.state = 'error'
            self.last_error = self._diagnostic(exc)
            raise SessionError(self.last_error) from None
        self.session_id = None
        self.preview_visible = False
        self.preview_read_only = False
        self.state = 'disconnected'

    def _stop_worker(self, require_idle):
        process = self.worker_process
        if self.identity_error and (process is None or not process.exited(0)):
            raise SessionError('工作进程身份无法确认，已阻止向该端口发送停止请求')
        if process is None and sys.platform == 'win32':
            try:
                status, health = self.worker_request('/api/health')
                if status == 200 and health.get('worker_pid'):
                    process = self.worker_process = ProcessWatch(health['worker_pid'])
            except (OSError, http.client.HTTPException, ValueError):
                pass
        if process is None or not process.exited(0):
            try:
                status, _ = self.worker_request(
                    '/api/child-worker/shutdown' + ('?require_idle=true' if require_idle else ''), 'POST')
                if status == 409:
                    raise SessionConflict('请先停止后台子会话的巡航任务再切换模式')
                if status != 200:
                    raise SessionError('子会话工作进程拒绝停止')
            except (OSError, http.client.HTTPException, ValueError) as exc:
                if process is None or not process.exited(0):
                    raise SessionError('无法确认子会话工作进程已停止') from exc
        if process:
            if not process.exited(15):
                raise SessionError('等待子会话工作进程退出超时')
            with self.lock:
                process.close()
                self.worker_process = None
        elif sys.platform == 'win32':
            raise SessionError('无法确认子会话工作进程已退出')
        self.worker_port = self.worker_token = None
        self.identity_error = False

    def shutdown(self):
        self.safety_guard.stop()
        self.cancel_connect.set()
        self.cancel_start()
        try:
            self.disconnect()
        finally:
            self.host.close(self.config.values['logoff_on_exit'])


class SessionConflict(SessionError):
    pass


def _worker_port():
    with socket.socket() as sock:
        try:
            sock.bind(('127.0.0.1', 18766))
        except OSError:
            sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]
