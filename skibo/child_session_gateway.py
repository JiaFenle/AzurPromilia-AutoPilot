"""Persistent desktop shell and mode-aware ASGI dispatch."""
from __future__ import annotations

import asyncio
import gc
import hmac
import http.client
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode

from fastapi import FastAPI, Request, WebSocket
from pydantic import BaseModel, ConfigDict
from starlette.requests import ClientDisconnect
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from skibo.child_session import (TOKEN_HEADER, SessionConflict, SessionError,
                                 begin_runtime_shutdown, require_child_session_runtime)

WAITING = '等待启动后台子会话'
UNAVAILABLE = '后台子会话未连接，请先点击启动子会话'
HOP_HEADERS = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
               'proxy-connection', 'te', 'trailer', 'transfer-encoding', 'upgrade'}


def error(status, message):
    return JSONResponse({'ok': False, 'error': message}, status)


def allowed_host(value):
    host, _, port = value.partition(':')
    return host in ('127.0.0.1', 'localhost') and (not port or port.isascii() and port.isdecimal())


def valid_token(value, token):
    return bool(value) and hmac.compare_digest(value.encode('utf-8'), token.encode('utf-8'))


def _forward_headers(headers, excluded=()):
    blocked = HOP_HEADERS.union(excluded)
    for key, value in headers:
        if key.lower() == 'connection':
            blocked.update(item.strip().lower() for item in value.split(','))
    return [(key, value) for key, value in headers if key.lower() not in blocked]


def _target(scope, query=None):
    raw_path = scope.get('raw_path') or quote(scope['path']).encode('ascii')
    if query is None:
        query = scope['query_string'].decode('ascii')
    return raw_path.decode('ascii') + ('?' + query if query else '')


async def proxy_http(scope, receive, send, port, token, *, native_window=False):
    request = Request(scope, receive)
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=120)
    headers = _forward_headers(request.headers.items(), {'host', TOKEN_HEADER.lower(), 'x-apap-native-window'})

    def open_upstream():
        connection.putrequest(request.method, _target(scope), skip_accept_encoding=True)
        for name, value in headers:
            connection.putheader(name, value)
        if token:
            connection.putheader(TOKEN_HEADER, token)
        if request.url.path == '/api/health':
            connection.putheader('X-Apap-Native-Window', str(native_window).lower())
        if chunked:
            connection.putheader('Transfer-Encoding', 'chunked')
        connection.endheaders()

    try:
        has_length = any(name.lower() == 'content-length' for name, _ in headers)
        stream = request.stream()
        first = await anext(stream)
        chunked = bool(first) and not has_length
        await asyncio.to_thread(open_upstream)
        async for block in _body(first, stream):
            if block:
                payload = (f'{len(block):X}\r\n'.encode() + block + b'\r\n') if chunked else block
                await asyncio.to_thread(connection.send, payload)
        if chunked:
            await asyncio.to_thread(connection.send, b'0\r\n\r\n')
        upstream = await asyncio.to_thread(connection.getresponse)
    except ClientDisconnect:
        connection.close()
        return
    except (OSError, http.client.HTTPException):
        connection.close()
        await error(502, '无法连接子会话工作进程')(scope, receive, send)
        return
    except BaseException:
        connection.close()
        raise

    async def body():
        while block := await asyncio.to_thread(upstream.read1, 65536):
            yield block

    response = StreamingResponse(body(), status_code=upstream.status)
    origin = f'http://127.0.0.1:{port}'
    response.raw_headers = [
        (name.lower().encode('ascii'),
         (value[len(origin):] if name.lower() == 'location' and value.startswith(origin + '/') else value)
         .encode('latin-1'))
        for name, value in _forward_headers(upstream.getheaders())
    ]
    try:
        await response(scope, receive, send)
    finally:
        connection.close()


async def _body(first, remaining):
    yield first
    async for block in remaining:
        yield block


async def proxy_websocket(scope, receive, send, port, token):
    client = WebSocket(scope, receive, send)
    await client.receive()
    # Keep the client's query encoding and duplicate parameters intact.
    query = '&'.join([*(part for part in scope['query_string'].decode('ascii').split('&')
                        if part and not any(key == 't' for key, _ in parse_qsl(part, keep_blank_values=True))),
                      urlencode({'t': token})])
    headers = _forward_headers(client.headers.items(),
                               {'host', TOKEN_HEADER.lower(), *[k.lower() for k in client.headers
                                                               if k.lower().startswith('sec-websocket-')]})
    headers.append((TOKEN_HEADER, token))

    async def upload(upstream):
        while True:
            event = await client.receive()
            if event['type'] == 'websocket.disconnect':
                return
            await upstream.send(event['text'] if event.get('text') is not None else event['bytes'])

    async def download(upstream):
        while True:
            data = await upstream.recv()
            if isinstance(data, str):
                await client.send_text(data)
            else:
                await client.send_bytes(data)

    try:
        async with connect(f'ws://127.0.0.1:{port}{_target(scope, query)}', additional_headers=headers,
                           subprotocols=scope.get('subprotocols') or None, proxy=None,
                           compression=None, max_queue=4, open_timeout=5, close_timeout=2, max_size=None) as upstream:
            await client.accept(subprotocol=upstream.subprotocol)
            tasks = [asyncio.create_task(pump(upstream)) for pump in (upload, download)]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except ConnectionClosed as exc:
        close = exc.rcvd
        await client.close(close.code if close else 1011, close.reason if close else '')
    except (OSError, WebSocketException, TimeoutError):
        await client.close(1013)


class StrictBody(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')


class ModeBody(StrictBody):
    mode: str


class ConnectBody(StrictBody):
    show_preview: bool = False
    auto_launch_game: bool | None = None


class DisconnectBody(StrictBody):
    logoff: bool | None = None


class PreviewBody(StrictBody):
    visible: bool
    read_only: bool | None = None


class LaunchBody(StrictBody):
    exe_path: str | None = None


class ApapHostDispatcher:
    """Own exactly one engine location and keep desktop routes alive through transitions."""

    def __init__(self, manager, token, static_dir, local_factory):
        self.manager = manager
        self.token = token
        self.static_dir = Path(static_dir).resolve() if static_dir is not None else None
        self.local_factory = local_factory
        self.local = self.runtime = self.local_lifespan = self.close_local_resources = None
        self.desktop_chrome = None
        self.on_restart = None
        self.transition = asyncio.Lock()
        self.drained = asyncio.Event()
        self.drained.set()
        self.requests = 0
        self.sockets = set()
        self.switching = False
        self.loop = None
        self.auto_connect = None
        self.local_online = False
        self.shell = FastAPI(lifespan=self._lifespan, docs_url=None, redoc_url=None, openapi_url=None)
        self._register_routes()

    @asynccontextmanager
    async def _lifespan(self, _app):
        self.loop = asyncio.get_running_loop()
        try:
            yield
        finally:
            self.manager.cancel_connect.set()
            self.manager.cancel_start()
            if self.auto_connect:
                await asyncio.gather(self.auto_connect, return_exceptions=True)
            async with self.transition:
                try:
                    await self._unload_local(force=True)
                finally:
                    await asyncio.to_thread(self.manager.shutdown)

    async def start_local(self):
        async with self.transition:
            if self.manager.mode == 'local' and self.runtime is None:
                self.manager.lease.acquire()
                try:
                    runtime, app, start, close = self.local_factory()
                except BaseException:
                    self.manager.lease.release()
                    raise
                self.runtime, self.local = runtime, app
                self.close_local_resources = close
                app.state.api.on_restart = self.on_restart
                life = app.router.lifespan_context(app)
                try:
                    await life.__aenter__()
                    self.local_lifespan = life
                    start()
                    self.local_online = True
                except BaseException:
                    await self._unload_local(force=True)
                    raise

    def connect_async(self):
        def schedule():
            self.auto_connect = asyncio.create_task(self._operate(lambda: asyncio.to_thread(self.manager.connect)))
        self.loop.call_soon_threadsafe(schedule)

    async def _unload_local(self, force=False):
        if self.runtime is None:
            return
        runtime = self.runtime
        boot = getattr(runtime, '_boot_thread', None)
        if boot and boot.is_alive():
            await asyncio.to_thread(boot.join, 45 if not force else 3)
            if boot.is_alive() and not force:
                raise SessionConflict('引擎正在初始化，请稍后再切换子会话')
        if not begin_runtime_shutdown(runtime, require_idle=not force):
            raise SessionConflict('请先停止当前巡航任务再切换子会话')
        self.local_online = False
        if self.close_local_resources is not None:
            await asyncio.to_thread(self.close_local_resources)
            self.close_local_resources = None
        if self.local_lifespan is not None:
            await self.local_lifespan.__aexit__(None, None, None)
            self.local_lifespan = None
        await asyncio.to_thread(runtime.shutdown)
        runner = getattr(runtime, 'runner', None)
        thread = getattr(runner, 'thread', None)
        if not force and (runtime._is_busy() or (thread and thread.is_alive())
                          or getattr(runner, 'cleanup_error', None)):
            raise SessionConflict('本地引擎尚未完成停止，请稍后重试')
        await asyncio.to_thread(self.local.state.api.release_runtime_models)
        self.runtime = self.local = None
        self.manager.lease.release()
        del runtime, runner, thread
        await asyncio.to_thread(gc.collect)

    @property
    def runner(self):
        return getattr(self.runtime, 'runner', None)

    @property
    def _boot_thread(self):
        return getattr(self.runtime, '_boot_thread', None)

    def _is_busy(self):
        runtime = self.runtime
        return runtime is not None and runtime._is_busy()

    def snapshot(self):
        if self.runtime is not None:
            return self.runtime.snapshot()
        if self.manager.worker_ready:
            status, body = self.manager.worker_request('/api/snapshot')
            if status == 200:
                return body['snapshot']
            raise SessionError('无法读取子会话工作进程状态')
        return {'running': False, 'enabled': False, 'paused': False, 'phase': WAITING}

    def stop(self):
        if self.runtime is not None:
            return self.runtime.stop()
        if self.manager.worker_ready:
            return self.manager.worker_request('/api/engine/stop', 'POST')

    def shutdown(self):
        self.manager.cancel_connect.set()
        self.manager.cancel_start()

    async def _switch(self, mode):
        if mode == 'child':
            require_child_session_runtime()
        if mode == self.manager.mode:
            if self.manager.config.values['mode'] != mode:
                self.manager.config.save({'mode': mode})
            return
        if mode == 'child':
            await self._unload_local()
        else:
            await asyncio.to_thread(self.manager.disconnect, require_idle=True)
        self.manager.config.save({'mode': mode})
        self.manager.mode = mode

    async def _operate(self, operation, *, drain=True):
        # A request may be cancelled while a native command is still executing.
        return await asyncio.shield(self._mutate(operation, drain))

    async def _mutate(self, operation, drain):
        async with self.transition:
            self.switching = drain
            try:
                if drain:
                    await asyncio.wait_for(self.drained.wait(), 15)
                    sockets = list(self.sockets)
                    for task in sockets:
                        task.cancel()
                    if sockets:
                        await asyncio.gather(*sockets, return_exceptions=True)
                await operation()
            except SessionConflict as exc:
                return error(409, str(exc))
            except ValueError as exc:
                return error(422, str(exc))
            except (OSError, SessionError, TimeoutError) as exc:
                return error(503, str(exc) or '等待当前请求结束超时')
            finally:
                self.switching = False
        return await self._status()

    async def _status(self):
        return await asyncio.to_thread(self.manager.status, self.runtime is not None)

    def _register_routes(self):
        shell = self.shell
        prefix = '/api/child-session'

        @shell.get(prefix + '/status')
        async def status(refresh: bool = False):
            if refresh:
                return await asyncio.to_thread(self.manager.status, self.runtime is not None, True)
            return await self._status()

        @shell.post(prefix + '/mode')
        async def mode(body: ModeBody):
            if body.mode not in ('child', 'local'):
                return error(422, 'mode 必须为 local 或 child')
            if body.mode == 'local':
                self.manager.cancel_start()
            return await self._operate(lambda: self._switch(body.mode))

        @shell.post(prefix + '/config')
        async def config(body: dict):
            from skibo.child_session import validate_config

            async def save():
                validate_config(body)
                if 'mode' in body:
                    await self._switch(body['mode'])
                self.manager.config.save(body)
            return await self._operate(save, drain='mode' in body)

        @shell.post(prefix + '/repair')
        async def repair():
            return await self._operate(lambda: asyncio.to_thread(self.manager.repair), drain=False)

        @shell.post(prefix + '/connect')
        async def connect_worker(body: ConnectBody | None = None):
            body = body or ConnectBody()

            async def connect_current_mode():
                await self._switch('child')
                await asyncio.to_thread(self.manager.connect, body.show_preview, body.auto_launch_game)
            return await self._operate(connect_current_mode)

        @shell.post(prefix + '/disconnect')
        async def disconnect(body: DisconnectBody | None = None):
            self.manager.cancel_start()
            return await self._operate(lambda: asyncio.to_thread(
                self.manager.disconnect, body.logoff if body else None))

        @shell.post(prefix + '/preview')
        async def preview(body: PreviewBody):
            return await self._operate(lambda: asyncio.to_thread(self.manager.preview, body.visible, body.read_only),
                                       drain=False)

        @shell.post(prefix + '/launch-game')
        async def launch_game(body: LaunchBody | None = None):
            return await self._operate(lambda: asyncio.to_thread(
                self.manager.launch_game, body.exe_path if body else None), drain=False)

        @shell.post(prefix + '/clear-alert')
        async def clear_alert():
            self.manager.safety_guard.clear_alert()
            return await self._status()

        @shell.get('/api/desktop/window')
        @shell.get('/api/native/window')
        def window_state():
            if self.desktop_chrome is not None:
                return self.desktop_chrome.state()
            return {'ok': False, 'maximized': False, 'error': '当前为浏览器页面，没有原生窗口'}

        @shell.post('/api/desktop/window/{action}')
        @shell.post('/api/native/window/{action}')
        def window_command(action: str):
            if self.desktop_chrome is None:
                return {'ok': False, 'error': '当前为浏览器页面，没有原生窗口'}
            try:
                return self.desktop_chrome.command(action)
            except Exception as exc:
                return {'ok': False, 'error': str(exc)}

        @shell.get('/{path:path}', include_in_schema=False)
        def frontend(path: str):
            if path.startswith('api/'):
                return error(404, 'not found')
            if self.static_dir is not None:
                target = (self.static_dir / path).resolve()
                if path and self.static_dir in target.parents and target.is_file():
                    return FileResponse(target)
                if path.startswith('assets/'):
                    return error(404, 'not found')
                index = self.static_dir / 'index.html'
                if index.is_file():
                    return FileResponse(index, headers={'Cache-Control': 'no-store'})
            return HTMLResponse('前端尚未构建')

    def _placeholder(self, path, method):
        values = {
            '/api/health': {'ok': True, 'readonly': False, 'simulate': False,
                            'clients': 0, 'native_window': self.desktop_chrome is not None},
            '/api/snapshot': {'ok': True, 'snapshot': {'running': False, 'enabled': False,
                                                       'paused': False, 'phase': WAITING}},
            '/api/gates': {'ok': True, 'readonly': False, 'rows': [
                {'name': '后台子会话', 'ok': False, 'text': WAITING}]},
            '/api/config/schema': {'ready': False, 'hint': WAITING},
            '/api/maps': {'ok': True, 'maps': []},
        }
        if method in ('GET', 'HEAD') and path in values:
            return JSONResponse(values[path])
        return error(503, UNAVAILABLE)

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            return await self.shell(scope, receive, send)
        path = scope['path'].rstrip('/')
        ws = scope['type'] == 'websocket'
        headers = Request(scope).headers if not ws else WebSocket(scope, receive, send).headers
        if not allowed_host(headers.get('host', '')):
            response = error(403, 'forbidden host')
        elif ws:
            if valid_token(WebSocket(scope, receive, send).query_params.get('t'), self.token):
                return await self._dispatch(scope, receive, send, ws=True)
            response = None
        else:
            method = scope['method']
            authenticated = valid_token(headers.get(TOKEN_HEADER), self.token)
            control = path == '/api/child-session' or path.startswith('/api/child-session/')
            desktop = (path == '/api/native/window' or
                       path.startswith(('/api/desktop/', '/api/native/window/')))
            if (control or method not in ('GET', 'HEAD', 'OPTIONS')) and not authenticated:
                response = error(401, 'missing or invalid token')
            elif control or desktop or not (path.startswith('/api/') or path in ('/docs', '/openapi.json', '/redoc')):
                return await self.shell(scope, receive, send)
            elif path.startswith('/api/child-worker/'):
                response = error(404, 'not found')
            else:
                return await self._dispatch(scope, receive, send, authenticated=authenticated)
        if ws:
            await send({'type': 'websocket.close', 'code': 4401})
        else:
            await response(scope, receive, send)

    async def _dispatch(self, scope, receive, send, *, ws=False, authenticated=False):
        if self.manager.mode == 'local' and not self.switching and self.runtime is None:
            await self.start_local()
        if self.switching or not (self.local_online or self.manager.worker_ready):
            if ws:
                await send({'type': 'websocket.close', 'code': 1013})
                return
            return await self._placeholder(scope['path'].rstrip('/'), scope['method'])(scope, receive, send)

        task = asyncio.current_task()
        if ws:
            self.sockets.add(task)
        else:
            self.requests += 1
            self.drained.clear()
        try:
            if self.manager.mode == 'local':
                self.local.state.api.desktop_chrome = self.desktop_chrome
                await self.local(scope, receive, send)
            elif ws:
                await proxy_websocket(scope, receive, send, self.manager.worker_port, self.manager.worker_token)
            else:
                token = self.manager.worker_token if authenticated or scope['path'].rstrip('/') == '/api/health' else None
                await proxy_http(scope, receive, send, self.manager.worker_port, token,
                                 native_window=self.desktop_chrome is not None)
        except asyncio.CancelledError:
            if not ws:
                raise
            await send({'type': 'websocket.close', 'code': 1012})
        finally:
            if ws:
                self.sockets.discard(task)
            else:
                self.requests -= 1
                if not self.requests:
                    self.drained.set()
