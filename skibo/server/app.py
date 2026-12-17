"""FastAPI 后端：新前端（frontend/）唯一的数据入口。

业务逻辑复用 ``skibo.server.api.Api``（配置 schema、ViewerData、瓦片、门控），
这里只负责 HTTP 路由、WebSocket 推送、本机访问安全和静态文件托管。

安全模型（服务只绑 127.0.0.1）：
  * Host 头必须是 127.0.0.1 / localhost —— 挡 DNS rebinding；
  * 所有非 GET 请求与 WebSocket 必须携带会话令牌 —— 挡浏览器里其他网页的 CSRF；
    令牌由启动器随机生成，通过 URL ``?t=`` 交给前端，前端放进 ``X-Kibo-Token`` 头。
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Query, Request, Security, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.security import APIKeyHeader
import mimetypes
from fastapi.staticfiles import StaticFiles

# Windows ?????? .js ??? text/plain??? WebView2 ?? ES module ???GitHub Issue #3?
mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('application/javascript', '.mjs')
mimetypes.add_type('text/css', '.css')
mimetypes.add_type('image/svg+xml', '.svg')
mimetypes.add_type('application/wasm', '.wasm')
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, model_validator

from skibo.egg_thief import MAX_TARGETS
from skibo.server.events import EventHub
from skibo.server.api import DESKTOP_LAYERS, RAINBOW, Api
from skibo.server.contract import COMMANDS, jsonable
from skibo.special_kibo_alarm import AlarmError, MAX_MP3_BYTES
from skibo.storage_manager import StorageManager
from src.map.patrol_routes import MAX_ROUTE_DOCUMENT_BYTES, RouteError
from src.map.map_upload import MAX_MAP_REQUEST

ALLOWED_HOSTS = {'127.0.0.1', 'localhost'}
TOKEN_HEADER = 'x-kibo-token'
PATROL_TOKEN = Security(APIKeyHeader(name=TOKEN_HEADER, scheme_name='KiboToken'))


class EngineCommandBody(BaseModel):
    forced_rounds: StrictInt | None = Field(default=None, ge=0, le=999)
    expected_perception: StrictStr | None = None
    recovery_token: StrictStr | None = None
    retry_today: StrictStr | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    mode: StrictStr | None = None
    map_id: StrictStr | None = None
    route_id: StrictStr | None = None
    launch_token: StrictStr | None = None

    @model_validator(mode='after')
    def require_full_recorded_follow_request(self):
        fields = {'mode', 'map_id', 'route_id', 'launch_token'}
        if self.model_fields_set & fields and any(getattr(self, field) is None for field in fields):
            raise ValueError('录制跟飞需要模式、地图、航线与启动许可。')
        return self


class EggThiefPreviewBody(BaseModel, extra='forbid'):
    target_ids: list[StrictStr] = Field(min_length=1, max_length=MAX_TARGETS)
    include_suspected: StrictBool = False


class EggThiefStartBody(BaseModel, extra='forbid'):
    plan_id: StrictStr = Field(min_length=1, max_length=128)


class EggThiefSkipBody(BaseModel, extra='forbid'):
    run_id: StrictStr = Field(min_length=1, max_length=128)
    target_id: StrictStr = Field(min_length=1, max_length=256)
    attempt_id: StrictStr = Field(min_length=1, max_length=128)


class MillStartBody(BaseModel, extra='forbid'):
    products: list[StrictStr] | None = None
    prefer_high_quality: bool = False
    loop_enabled: bool = False
    loop_interval_sec: float = Field(0.0, ge=0.0, le=86400.0)
    skip_on_recipe_error: bool = True


class RecordingStartBody(BaseModel):
    map_id: StrictStr
    takeoff_mode: StrictStr


class RecordingSessionBody(BaseModel):
    session_id: StrictStr


class RecordingDraftBody(RecordingSessionBody):
    smoothing: StrictInt | None = None
    segment: StrictInt | None = None  # 12 版调用方兼容，新面板默认生成整场。

    @model_validator(mode='after')
    def validate_preview(self):
        if self.segment is not None and (self.segment < 1 or self.smoothing is not None):
            raise ValueError('整场平滑度与旧版分段参数不能混用')
        if self.smoothing is not None and not 0 <= self.smoothing <= 100:
            raise ValueError('平滑与精简强度须在 0～100 之间')
        return self


class RecordingCompilePreviewBody(RecordingSessionBody):
    purpose: StrictStr = 'auto'
    smoothing: StrictInt = 50
    trim_idle: bool = True
    route_name: StrictStr | None = None
    farm_overrides: dict | None = None


class RecordingSaveV2Body(RecordingSessionBody):
    save_mode: StrictStr = 'route'
    purpose: StrictStr = 'auto'
    smoothing: StrictInt = 50
    trim_idle: bool = True
    route_name: StrictStr | None = None
    farm_overrides: dict | None = None


class RecordingSaveMacroBody(RecordingSessionBody):
    mode: StrictStr = 'macro'
    smoothing: StrictInt = 50

    @model_validator(mode='after')
    def validate_macro(self):
        if self.mode not in ('macro', 'both'):
            raise ValueError('保存模式须为 macro 或 both')
        if not 0 <= self.smoothing <= 100:
            raise ValueError('平滑与精简强度须在 0～100 之间')
        return self


class ResourceSetupBody(BaseModel):
    package_ids: list[StrictStr]
    source: StrictStr | None = None


class UpdateDownloadBody(BaseModel):
    url: StrictStr
    file_name: StrictStr = ''


class StoragePreviewBody(BaseModel, extra='forbid'):
    categories: list[StrictStr] = Field(min_length=1, max_length=10)
    days: StrictInt = 0
    mid: StrictStr = ''
    run: StrictStr = ''


class StorageConfirmBody(BaseModel, extra='forbid'):
    token: StrictStr
    confirm_corridors: StrictBool = False


class SpecialKiboAlarmBody(BaseModel):
    enabled: StrictBool | None = None
    repeat_count: StrictInt | None = None


class ConfigSetBody(BaseModel):
    key: str
    value: Any = None


class ConfigResetBody(BaseModel):
    key: str | None = None


class PatrolSelectionBody(BaseModel):
    route_ids: list[StrictStr] = Field(min_length=1)


class TakeoffConfirmBody(BaseModel):
    mode: StrictStr


class MapExplorationBody(BaseModel):
    choice: str | None = None
    mask: StrictBool | None = None

    @model_validator(mode='after')
    def require_choice_or_mask(self):
        if self.choice is None and self.mask is None:
            raise ValueError('请提供探索度或掩膜设置')
        if self.choice is not None and self.choice not in ('high', 'low'):
            raise ValueError('探索度必须选择高或低')
        return self


class RouteSaveBody(BaseModel):
    route: dict[str, Any]
    activate: StrictBool = False

    @model_validator(mode='before')
    @classmethod
    def accept_bare_route(cls, value):
        # 同时接受裸 route + activate，以及显式的 {route, activate} 请求体。
        if isinstance(value, dict) and 'route' not in value:
            return {'route': {key: item for key, item in value.items() if key != 'activate'},
                    'activate': value.get('activate', False)}
        return value


class PlaybackCheckBody(BaseModel, extra='forbid'):
    route: dict[str, Any]


class RecordedFollowPreflightBody(BaseModel, extra='forbid'):
    route_id: StrictStr
    use_patrol_selection: StrictBool = False


class RecordedEditPreviewBody(BaseModel, extra='forbid'):
    route: dict[str, Any]
    candidate: dict[str, Any]


class RecordedVerticalPreviewBody(BaseModel, extra='forbid'):
    route: dict[str, Any]
    source_id: StrictStr
    start: float | None
    seconds: float | None

    @model_validator(mode='before')
    @classmethod
    def validate_numbers(cls, value):
        if isinstance(value, dict) and any(value.get(key) is not None and type(value[key]) not in (float, int)
                                           for key in ('start', 'seconds')):
            raise ValueError('起始位置和持续时间必须为数字。')
        return value


class ShapePreviewBody(BaseModel):
    route: dict[str, Any]
    low: StrictInt
    high: StrictInt
    wanted: StrictInt
    tolerance: float


class DiagExportBody(BaseModel, extra='forbid'):
    run_id: StrictStr | None = None
    run_ids: list[StrictStr] | None = None
    open_folder: StrictBool = True


class RouteFolderManageBody(BaseModel, extra='forbid'):
    action: StrictStr
    name: StrictStr
    new_name: StrictStr | None = None
    delete_routes: StrictBool = False


class RoutesFolderAssignBody(BaseModel, extra='forbid'):
    route_ids: list[StrictStr] = Field(min_length=1, max_length=300)
    folder: StrictStr = ''


class DiscoveryEvidenceExportBody(BaseModel, extra='forbid'):
    map_id: StrictStr
    items: list[dict[str, Any]]
    run_ids: list[StrictStr] = []


class RouteResetBody(BaseModel):
    route_id: str | None = None


class RouteGenerateBody(BaseModel):
    scope: str = 'pending'


class RouteReportBody(BaseModel):
    run_id: str
    route_id: str


class ArchiveBody(BaseModel):
    action: str
    ids: list[str]


class DismissBody(BaseModel):
    kind: str = 'sightings'
    action: str = 'hide'
    refs: list[Any] = []


def _ok(obj: Any) -> JSONResponse:
    return JSONResponse(jsonable(obj))


def _route_call(fn, *args, **kwargs):
    try:
        return _ok(fn(*args, **kwargs))
    except KeyError as exc:
        raise HTTPException(404, '地图或航线不存在。') from exc
    except RouteError as exc:
        detail = f'航线操作失败：{exc}'
        if exc.issues and exc.issues[0]['message'] not in detail:
            detail += f"（{exc.issues[0]['message']}）"
        try:
            import logging
            mid_arg = args[0] if args else None
            raw_arg = args[1] if len(args) > 1 else None
            r_obj = raw_arg.get('route') if isinstance(raw_arg, dict) and isinstance(raw_arg.get('route'), dict) else raw_arg
            wps = (r_obj.get('waypoints') or [])[:3] if isinstance(r_obj, dict) else []
            wps_brief = [(w.get('x'), w.get('y')) for w in wps if isinstance(w, dict)]
            logging.getLogger('skibo.server').warning(
                'RouteError in %s(mid=%r, doc_map=%r, rid=%r, wps0_2=%r): %s | issues=%r',
                getattr(fn, '__name__', repr(fn)),
                mid_arg,
                raw_arg.get('map_id') if isinstance(raw_arg, dict) else None,
                r_obj.get('id') if isinstance(r_obj, dict) else None,
                wps_brief,
                detail,
                exc.issues,
            )
        except Exception:
            pass
        return JSONResponse({'detail': detail, 'issues': exc.issues}, status_code=400)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, f'航线操作失败：{exc}') from exc
    except OSError as exc:
        raise HTTPException(500, '航线文件读写失败，请检查文件权限与磁盘状态。') from exc


def create_app(runtime, root: Path, *, token: str, readonly: bool | None = None,
               static_dir: Path | None = None, allow_resource_install: bool = False,
               child_worker_stop=None, game_map_overlay_url=None) -> FastAPI:
    root = Path(root)
    api = Api(runtime, root, readonly=readonly)
    api.resource_install_enabled = allow_resource_install
    api.frontend_dir = Path(static_dir).resolve() if static_dir is not None else None
    hub = EventHub(runtime, child_worker=child_worker_stop is not None, on_poll=api.poll_special_kibo_alarm
                   if not api.readonly and getattr(runtime, 'simulate', True) is False else None)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        api.warmup_async()
        hub.start(asyncio.get_running_loop())
        if api.runtime is not None and not api.readonly:
            api.patrol_scheduler()
        overlay = None
        bg_mute = None
        affinity = None
        if not api.readonly and getattr(runtime, 'simulate', True) is False:
            prefs_res = api.ui_preferences()
            prefs_data = (prefs_res.get('preferences') or {}) if prefs_res.get('ok') else {}
            from src.core.ocr import set_ocr_engine_mode
            set_ocr_engine_mode(str(prefs_data.get('ocr_engine') or 'hybrid'))
            if game_map_overlay_url:
                from skibo.game_map_overlay import GameMapOverlay
                overlay_on = bool(prefs_data.get('game_map_overlay_enabled', False))
                overlay = GameMapOverlay(root, game_map_overlay_url, enabled=overlay_on, busy_fn=api._resource_busy)
                api.set_game_map_overlay(overlay)
                overlay.start()
            from skibo.background_auto_mute import BackgroundAutoMuteService
            mute_on = bool(prefs_data.get('background_auto_mute', False))

            def _exclude_hwnds():
                ov = api._game_map_overlay
                hwnd = getattr(ov, 'overlay_hwnd', 0) if ov is not None else 0
                return frozenset({hwnd}) if hwnd else frozenset()

            bg_mute = BackgroundAutoMuteService(enabled=mute_on, exclude_hwnds_provider=_exclude_hwnds)
            api.set_background_auto_mute(bg_mute)
            bg_mute.start()
            if os.name == 'nt':
                from skibo.game_affinity import GameAffinity
                affinity = GameAffinity(runtime)
                affinity.start()
        try:
            yield
        finally:
            if affinity:
                await asyncio.to_thread(affinity.close)
            if bg_mute:
                api.set_background_auto_mute(None)
                await asyncio.to_thread(bg_mute.close)
            if overlay:
                api.set_game_map_overlay(None)
                await asyncio.to_thread(overlay.close)
            sched = getattr(api, '_patrol_scheduler_service', None)
            if sched is not None:
                try:
                    sched.stop()
                except Exception:
                    pass
            rd = getattr(api, '_route_doctor_service', None)
            if rd is not None:
                try:
                    rd.shutdown()
                except Exception:
                    pass
            api.special_kibo_alarm.close()
            api.close_recording()
            api.close_manual_observation()
            api.close_combat_crop_collector()
            api.close_resource_setup()
            api.close_map_display()
            hub.stop()

    app = FastAPI(title='AzurPromilia-AutoPilot API', version='v0.3.2-92', lifespan=lifespan)
    app.state.api = api
    app.state.hub = hub
    from skibo.github_update import CURRENT_VERSION, UpdateDownloader, check_github_updates
    update_downloader = UpdateDownloader(api.root)
    storage = None

    def storage_service():
        nonlocal storage
        if storage is None:
            storage = StorageManager(api.root, api._resources().referenced_tiles())
        return storage

    def storage_session():
        run = getattr(getattr(runtime, 'task', None), '_first_out', None)
        saved = update_downloader.status().get('saved_path')
        return dict(current_run=Path(run).name if run else '', current_update=Path(saved) if saved else None)

    def check_storage_write():
        if api.readonly:
            raise HTTPException(403, '只读模式下不可清理运行数据')
        if (api._resource_busy() or getattr(getattr(runtime, 'runner', None), 'stopping', False)
                or api._resources().worker_active() or update_downloader.status()['status'] == 'downloading'
                or (api._map_display is not None and api._map_display.preparing())):
            raise HTTPException(409, '请等待任务、资源下载及地图生成结束后清理')

    def token_ok(value: str | None) -> bool:
        return bool(value) and hmac.compare_digest(str(value), token)

    @app.middleware('http')
    async def guard(request: Request, call_next):
        read_path = request.url.path.rstrip('/')
        egg_path = read_path.startswith('/api/maps/') and '/egg-thief/' in read_path
        storage_path = read_path.startswith('/api/storage/')
        headers = {'Cache-Control': 'no-store'} if egg_path or storage_path else {}
        host = (request.headers.get('host') or '').rsplit(':', 1)[0].strip('[]')
        if host not in ALLOWED_HOSTS:
            return JSONResponse({'ok': False, 'error': 'forbidden host'}, 403, headers=headers)
        protected_read = (egg_path or storage_path or read_path.startswith('/api/map-icons/')
                          or read_path.startswith('/api/runs/export/')
                          or read_path.startswith('/api/ai/')
                          or read_path in ('/api/cloud-game', '/api/schedules', '/api/settings/all', '/api/daily-summary')
                          or read_path in ('/api/environment', '/api/perception/models', '/api/setup/resources',
                                           '/api/recording', '/api/manual-observation', '/api/special-kibo-alarm',
                                           '/api/updates/check', '/api/updates/download/status')
                          or (read_path.startswith('/api/maps/') and
                              (read_path.endswith(('/trial-discoveries', '/observations', '/diagnose'))
                               or '/discovery-images/' in read_path)))
        if child_worker_stop is not None and request.url.path == '/api/health':
            protected_read = True
        if (protected_read or request.method not in ('GET', 'HEAD', 'OPTIONS')) and not token_ok(request.headers.get(TOKEN_HEADER)):
            return JSONResponse({'ok': False, 'error': 'missing or invalid token'}, 401, headers=headers)
        response = await call_next(request)
        if egg_path or storage_path:
            response.headers['Cache-Control'] = 'no-store'
        return response

    # ── 引擎 ────────────────────────────────────────────────

    @app.get('/api/health')
    def health(request: Request):
        from src.tasks.recorded_follow import FOCUS_WAIT_SECONDS
        simulated = bool(getattr(runtime, 'simulate', False))
        child_info = {} if child_worker_stop is None else {'worker_pid': os.getpid()}
        native_window = (api.desktop_chrome is not None or
                         (child_worker_stop is not None and request.headers.get('x-apap-native-window') == 'true'))
        return {'ok': True, 'readonly': api.readonly, 'simulate': simulated, 'clients': hub.clients,
                'native_window': native_window,
                'cloud_game_available': native_window and child_worker_stop is None and not api.readonly and not simulated,
                'build': api.identity.summary(), **child_info,
                **({} if simulated else {'recorded_follow_focus_wait_s': FOCUS_WAIT_SECONDS,
                                         'recorded_follow_auto_focus': True})}

    if child_worker_stop is not None:
        from skibo.child_session import begin_runtime_shutdown

        @app.post('/api/child-worker/shutdown', include_in_schema=False)
        def shutdown_worker(require_idle: bool = False):
            if not begin_runtime_shutdown(runtime, require_idle=require_idle):
                return JSONResponse({'ok': False, 'error': '请先停止后台子会话的巡航任务'}, 409)
            child_worker_stop.set()
            return {'ok': True}

    @app.get('/api/environment')
    def environment():
        return JSONResponse(api.environment(), headers={'Cache-Control': 'no-store'})

    @app.get('/api/storage/usage')
    def storage_usage(days: int = 0, mid: str = '', run: str = ''):
        with api._lock:
            service, session = storage_service(), storage_session()
        try:
            return service.scan(days, mid, run, **session)[0]
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/storage/preview')
    def storage_preview(body: StoragePreviewBody):
        with api._lock:
            check_storage_write()
            try:
                return storage_service().preview(**body.model_dump(), **storage_session())
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

    @app.post('/api/storage/cleanup')
    def storage_cleanup(body: StorageConfirmBody):
        with api._lock:
            check_storage_write()
            try:
                return storage_service().cleanup(**body.model_dump(), **storage_session())
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

    @app.get('/api/updates/check')
    def updates_check():
        try:
            ver = (api.identity.summary().get('app_version') or CURRENT_VERSION)
            result = check_github_updates(ver)
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post('/api/updates/download')
    def updates_download_start(body: UpdateDownloadBody):
        if api.readonly:
            raise HTTPException(403, '只读模式下不可下载更新包')
        try:
            with api._lock:
                result = update_downloader.start(body.url, body.file_name)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.get('/api/updates/download/status')
    def updates_download_status():
        return JSONResponse(update_downloader.status(), headers={'Cache-Control': 'no-store'})

    @app.post('/api/updates/download/cancel')
    def updates_download_cancel():
        return JSONResponse(update_downloader.cancel(), headers={'Cache-Control': 'no-store'})

    @app.post('/api/updates/apply')
    def updates_apply():
        if api.readonly:
            raise HTTPException(403, '只读模式下不可安装更新')
        try:
            with api._lock:
                result = update_downloader.apply_downloaded()
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post('/api/runs/export')
    def runs_export(body: DiagExportBody | None = None):
        if api.readonly:
            raise HTTPException(403, '只读模式下不可写出诊断包')
        from skibo.diag_export import export_diagnostic_bundle
        try:
            env_info = api.environment()
        except Exception:
            env_info = None
        try:
            result = export_diagnostic_bundle(
                root,
                run_id=body.run_id if body else None,
                run_ids=body.run_ids if body else None,
                environment=env_info,
                open_folder=bool(body.open_folder) if body else True,
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.get('/api/runs/export/{filename}')
    def runs_export_download(filename: str):
        from skibo.diag_export import resolve_export_file
        try:
            target = resolve_export_file(root, filename)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        return FileResponse(target, media_type='application/zip', filename=target.name)

    @app.post('/api/discoveries/evidence-export')
    def discoveries_evidence_export(body: DiscoveryEvidenceExportBody):
        if api.readonly:
            raise HTTPException(403, '只读模式下不可写出证据诊断包')
        from skibo.diag_export import export_discovery_evidence_bundle
        try:
            env_info = api.environment()
        except Exception:
            env_info = None
        try:
            result = export_discovery_evidence_bundle(
                root,
                map_id=body.map_id,
                items=body.items,
                run_ids=body.run_ids,
                environment=env_info,
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.get('/api/setup/resources')
    def resource_setup_status():
        return JSONResponse(api.resource_setup_status(), headers={'Cache-Control': 'no-store'})

    @app.post('/api/setup/resources/start')
    def resource_setup_start(body: ResourceSetupBody):
        if not 1 <= len(body.package_ids) <= 16:
            raise HTTPException(400, '每次请选择1～16项运行资源')
        try:
            result = api.resource_setup_start(body.package_ids, source=body.source)
        except (ValueError, RuntimeError, PermissionError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.post('/api/setup/resources/cancel')
    def resource_setup_cancel():
        return JSONResponse(api.resource_setup_cancel(), headers={'Cache-Control': 'no-store'})

    @app.get('/api/perception/models')
    def perception_models():
        return JSONResponse(jsonable(api.perception_models()), headers={'Cache-Control': 'no-store'})

    @app.get('/api/snapshot')
    def snapshot():
        return _ok({'ok': True, 'snapshot': runtime.snapshot()})

    @app.get('/api/patrol/retry-today')
    def retry_today():
        try:
            return JSONResponse(jsonable(api.patrol_today()), headers={'Cache-Control': 'no-store'})
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/engine/{action}')
    def engine_command(action: str, body: EngineCommandBody | None = None):
        if action not in COMMANDS:
            raise HTTPException(400, f'unknown action: {action}; allowed: {list(COMMANDS)}')
        res = api.command(action, **(body.model_dump(exclude_none=True) if body else {}))
        res['snapshot'] = runtime.snapshot()
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.get('/api/cloud-game')
    def cloud_status():
        return _ok(api.cloud_status())

    @app.post('/api/cloud-game')
    def cloud_command(body: dict[str, Any]):
        try:
            return _ok(api.cloud_command(body))
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get('/api/gates')
    def gates():
        return _ok(api.gates())

    # ── 任务配置 ────────────────────────────────────────────

    @app.get('/api/ui-preferences')
    def ui_preferences():
        result = api.ui_preferences()
        return JSONResponse(result, status_code=200 if result.get('ok') else 400,
                            headers={'Cache-Control': 'no-store'})

    @app.post('/api/ui-preferences')
    def save_ui_preferences(body: dict[str, Any]):
        result = api.set_ui_preferences(body)
        if result.get('ok'):
            hub.publish({'type': 'ui_preferences_changed'})
        return JSONResponse(result, status_code=200 if result.get('ok') else 400,
                            headers={'Cache-Control': 'no-store'})

    @app.get('/api/kibo-cursors/catalog')
    def kibo_cursor_catalog(refresh: int = 0):
        from skibo.kibo_cursors import fetch_bwiki_catalog
        result = fetch_bwiki_catalog(root, force=bool(refresh))
        return JSONResponse(result, status_code=200, headers={'Cache-Control': 'no-store'})

    @app.get('/api/kibo-cursors/sprite/{pet_id}')
    def kibo_cursor_sprite(pet_id: str):
        from skibo.kibo_cursors import get_sprite_png
        raw = get_sprite_png(root, None, pet_id)
        if not raw:
            return JSONResponse({'ok': False, 'error': '未找到奇波像素动画'}, status_code=404)
        return Response(content=raw, media_type='image/png', headers={'Cache-Control': 'public, max-age=86400'})

    @app.get('/api/special-icon-model')
    def special_icon_model():
        return JSONResponse(jsonable(api.special_icon_model()), headers={'Cache-Control': 'no-store'})

    @app.get('/api/special-kibo-alarm')
    def read_special_kibo_alarm():
        try:
            return JSONResponse(api.special_kibo_alarm.read(), headers={'Cache-Control': 'no-store'})
        except AlarmError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/special-kibo-alarm')
    def save_special_kibo_alarm(body: SpecialKiboAlarmBody):
        return _ok(api.change_special_kibo_alarm(enabled=body.enabled, repeat_count=body.repeat_count))

    @app.post('/api/special-kibo-alarm/sound')
    async def save_special_kibo_alarm_sound(request: Request):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_MP3_BYTES:
                raise HTTPException(413, '请选择不超过 5 MB 的 MP3 文件。')
            content.extend(chunk)
        try:
            filename = unquote(request.headers.get('x-alarm-filename', ''), errors='strict')
        except UnicodeError as exc:
            raise HTTPException(400, '无效的 MP3 文件名。') from exc
        return _ok(await asyncio.to_thread(api.change_special_kibo_alarm, filename=filename, audio=content))

    @app.delete('/api/special-kibo-alarm/sound')
    def reset_special_kibo_alarm_sound():
        return _ok(api.change_special_kibo_alarm(reset=True))

    @app.post('/api/special-kibo-alarm/test')
    def test_special_kibo_alarm_sound():
        return _ok(api.test_special_kibo_alarm())

    @app.get('/api/config/schema')
    def config_schema():
        return _ok(api.config_schema())

    @app.post('/api/config')
    def config_set(body: ConfigSetBody):
        return _ok(api.config_set(body.key, body.value))

    @app.post('/api/config/reset')
    def config_reset(body: ConfigResetBody):
        return _ok(api.config_reset(body.key))

    @app.post('/api/config/takeoff/confirm')
    def takeoff_confirm(body: TakeoffConfirmBody):
        return _ok(api.confirm_takeoff(body.mode))

    # ── 地图与记录 ──────────────────────────────────────────

    def recording_call(fn, *args):
        headers = {'Cache-Control': 'no-store'}
        try:
            return JSONResponse(fn(*args), headers=headers)
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=400, headers=headers)
        except Exception as exc:
            return JSONResponse({'ok': False, 'error': f'{type(exc).__name__}: {exc}'}, status_code=500, headers=headers)

    @app.get('/api/manual-observation')
    def manual_observation_status():
        return JSONResponse(api.manual_observation_read(), headers={'Cache-Control': 'no-store'})

    @app.get('/api/recording')
    def recording_status():
        return recording_call(api.recording_status)

    @app.post('/api/recording/start')
    def recording_start(body: RecordingStartBody):
        return recording_call(api.recording_start, body.map_id, body.takeoff_mode)

    @app.post('/api/recording/stop')
    def recording_stop(body: RecordingSessionBody):
        return recording_call(api.recording_stop, body.session_id)

    @app.post('/api/recording/cancel')
    def recording_cancel(body: RecordingSessionBody):
        return recording_call(api.recording_cancel, body.session_id)

    @app.post('/api/recording/saved-shape')
    def preview_saved_shape(body: ShapePreviewBody):
        return _route_call(api.preview_saved_shape, body.route, body.low, body.high, body.wanted, body.tolerance)

    @app.post('/api/recording/draft')
    def recording_draft(body: RecordingDraftBody):
        return recording_call(api.recording_draft, body.session_id, body.segment, body.smoothing)

    @app.post('/api/recording/save-macro')
    def recording_save_macro(body: RecordingSaveMacroBody):
        return recording_call(api.recording_save_macro, body.session_id, body.mode, body.smoothing)

    @app.post('/api/recording/compile-preview')
    def recording_compile_preview(body: RecordingCompilePreviewBody):
        return recording_call(
            api.recording_compile_preview,
            body.session_id,
            purpose=body.purpose,
            smoothing=body.smoothing,
            trim_idle=body.trim_idle,
            route_name=body.route_name,
            farm_overrides=body.farm_overrides,
        )

    @app.post('/api/recording/save-v2')
    def recording_save_v2(body: RecordingSaveV2Body):
        return recording_call(
            api.recording_save_v2,
            body.session_id,
            save_mode=body.save_mode,
            purpose=body.purpose,
            smoothing=body.smoothing,
            trim_idle=body.trim_idle,
            route_name=body.route_name,
            farm_overrides=body.farm_overrides,
        )

    @app.get('/api/layers')
    def layers():
        return {'ok': True, 'rainbow': RAINBOW, 'layers': [
            {'key': k, 'label': lb, 'color': c, 'default': d, 'swatch': sw}
            for k, lb, c, d, sw in DESKTOP_LAYERS]}

    @app.get('/api/maps')
    def maps():
        return _ok(api.maps())

    @app.get('/api/maps/manage')
    def map_management():
        return _ok(api.map_management())

    @app.post('/api/maps/reload')
    def reload_maps():
        return _ok(api.reload_maps())

    @app.post('/api/maps/import')
    async def import_maps(request: Request):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_MAP_REQUEST:
                raise HTTPException(413, '地图上传请求过大')
            content.extend(chunk)
        try:
            body = json.loads(content.decode('utf-8'))
            if not isinstance(body, dict) or any(type(body.get(key, default)) is not bool for key, default in [('preview', True), ('replace', False)]):
                raise ValueError('请求必须是对象，preview/replace必须为布尔值')
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise HTTPException(400, '地图导入请求不是合法JSON对象') from exc
        return _ok(api.import_maps(body.get('files'), preview=body.get('preview', True),
                                   replace=body.get('replace', False), revision=body.get('revision')))

    @app.get('/api/maps/{mid}/exploration')
    def map_exploration(mid: str):
        return _ok(api.map_exploration(mid))

    @app.post('/api/maps/{mid}/exploration')
    def save_map_exploration(mid: str, body: MapExplorationBody):
        return _ok(api.map_exploration(mid, choice=body.choice, mask=body.mask))

    @app.get('/api/maps/{mid}/geometry')
    def map_geometry(mid: str):
        res = api.map_geometry(mid)
        # image_path / image 是本机绝对路径，前端不需要
        if res.get('ok'):
            for k in ('image', 'image_path', 'image_version'):
                res['map'].pop(k, None)
        return _ok(res)

    @app.get('/api/maps/{mid}/tiles')
    def tiles_meta(mid: str):
        return api.map_tiles_meta(mid)

    @app.get('/api/maps/{mid}/tiles/{z}/{x}/{y}')
    def tile(mid: str, z: int, x: int, y: int, v: str = ''):
        path = api.map_tile_path(mid, z, x, y, v)
        if path is None:
            raise HTTPException(404, 'tile not ready or source changed')
        media = {'.png': 'image/png', '.webp': 'image/webp'}.get(path.suffix.lower(), 'image/jpeg')
        cache = 'public, max-age=86400' if v else 'no-cache'
        return FileResponse(path, media_type=media, headers={'Cache-Control': cache})

    @app.get('/api/maps/{mid}/image')
    def map_image(mid: str, w: int = 2048,
                  x0: float | None = Query(None, ge=0, le=1, allow_inf_nan=False),
                  y0: float | None = Query(None, ge=0, le=1, allow_inf_nan=False),
                  x1: float | None = Query(None, ge=0, le=1, allow_inf_nan=False),
                  y1: float | None = Query(None, ge=0, le=1, allow_inf_nan=False)):
        region = None
        if any(v is not None for v in (x0, y0, x1, y1)):
            if any(v is None for v in (x0, y0, x1, y1)) or x0 >= x1 or y0 >= y1:
                raise HTTPException(422, 'invalid image region')
            region = (x0, y0, x1, y1)
        data, ctype = api.map_image(mid, w, region=region)
        if not data:
            raise HTTPException(404, 'map image unavailable')
        return Response(data, media_type=ctype, headers={'Cache-Control': 'public, max-age=600'})

    # ── 航线库：写请求仍统一经过令牌与 Host 中间件 ─────────

    @app.get('/api/maps/{mid}/routes')
    def routes(mid: str):
        return _route_call(api.route_store, mid)

    @app.post('/api/maps/{mid}/patrol/selection', operation_id='select_patrol_routes', dependencies=[PATROL_TOKEN])
    def select_patrol_routes(mid: str, body: PatrolSelectionBody):
        """设定执行地图并保存选中的巡航路线。"""
        result = api.config_set('地图', mid, patrol_routes=body.route_ids)
        if result['ok']:
            hub.publish({'type': 'config_changed'})
        return JSONResponse(jsonable(result), 200 if result['ok'] else 400)

    @app.post('/api/maps/{mid}/patrol/start', operation_id='start_patrol_routes', dependencies=[PATROL_TOKEN])
    def start_patrol_routes(mid: str, body: PatrolSelectionBody):
        """启动与当前选择一致的航点位巡航。"""
        result = api.command('start', expected_patrol=(mid, body.route_ids))
        hub.publish({'type': 'config_changed'})
        result['snapshot'] = runtime.snapshot()
        return JSONResponse(jsonable(result), 200 if result['ok'] else 400)

    @app.post('/api/maps/{mid}/routes')
    def save_routes(mid: str, body: RouteSaveBody):
        return _route_call(api.save_routes, mid, body.route, body.activate)

    @app.post('/api/maps/{mid}/routes/validate')
    def inspect_route(mid: str, body: RouteSaveBody):
        return _route_call(api.inspect_route, mid, body.route)

    @app.post('/api/maps/{mid}/routes/playback-check')
    def playback_check(mid: str, body: PlaybackCheckBody):
        return _route_call(api.playback_check, mid, body.route)

    @app.post('/api/maps/{mid}/routes/recorded-follow-preflight')
    def recorded_follow_preflight(mid: str, body: RecordedFollowPreflightBody):
        result = api.recorded_follow_preflight(mid, body.route_id, use_patrol_selection=body.use_patrol_selection)
        return JSONResponse(result, 200 if result['ok'] else 400, headers={'Cache-Control': 'no-store'})

    @app.post('/api/maps/{mid}/routes/recorded-edit-preview')
    def recorded_edit_preview(mid: str, body: RecordedEditPreviewBody):
        response = _route_call(api.recorded_edit_preview, mid, body.route, body.candidate)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.post('/api/maps/{mid}/routes/recorded-vertical-preview')
    def recorded_vertical_preview(mid: str, body: RecordedVerticalPreviewBody):
        response = _route_call(api.recorded_vertical_preview, mid, body.route, body.source_id, body.start, body.seconds)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.post('/api/maps/{mid}/routes/confirm-ground-space')
    def confirm_ground_space(mid: str, body: RouteSaveBody):
        return _route_call(api.confirm_ground_space, mid, body.route)

    @app.post('/api/maps/{mid}/routes/reset')
    def reset_routes(mid: str, body: RouteResetBody | None = None):
        return _route_call(api.reset_routes, mid, body.route_id if body is not None else None)

    @app.post('/api/maps/{mid}/routes/active')
    def select_recording_route(mid: str, body: RouteResetBody):
        return _route_call(api.set_active, mid, body.route_id)

    @app.post('/api/maps/{mid}/routes/{rid}/activate')
    def activate_route(mid: str, rid: str):
        return _route_call(api.set_active, mid, rid)

    @app.delete('/api/maps/{mid}/routes/{rid}')
    def delete_route(mid: str, rid: str):
        return _route_call(api.delete_route, mid, rid)

    @app.post('/api/maps/{mid}/route-folders')
    def manage_route_folder(mid: str, body: RouteFolderManageBody):
        res = _route_call(
            api.manage_route_folder, mid, body.action, body.name, body.new_name,
            delete_routes=body.delete_routes,
        )
        hub.publish({'type': 'routes_changed', 'map_id': mid})
        return res

    @app.post('/api/maps/{mid}/routes/folder')
    def set_routes_folder(mid: str, body: RoutesFolderAssignBody):
        res = _route_call(api.set_routes_folder, mid, body.route_ids, body.folder)
        hub.publish({'type': 'routes_changed', 'map_id': mid})
        return res

    @app.get('/api/routehub/route-meta/{hub_id}')
    async def routehub_route_meta(hub_id: str):
        return await asyncio.to_thread(api.routehub_route_meta, hub_id)

    @app.post('/api/maps/{mid}/routes/generate')
    def generate_route_previews(mid: str, body: RouteGenerateBody):
        return _route_call(api.generate_route_previews, mid, body.scope)

    @app.post('/api/maps/{mid}/routes/from-report')
    def route_draft_from_report(mid: str, body: RouteReportBody):
        return _route_call(api.route_draft_from_report, mid, body.run_id, body.route_id)

    @app.post('/api/maps/{mid}/routes/import')
    async def import_route(mid: str, request: Request):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_ROUTE_DOCUMENT_BYTES:
                raise HTTPException(413, f'路线 JSON 不能超过 {MAX_ROUTE_DOCUMENT_BYTES // 1024} KiB。')
            content.extend(chunk)
        try:
            document = json.loads(content.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise HTTPException(400, '路线 JSON 不是有效的 UTF-8 JSON。') from exc
        return await asyncio.to_thread(_route_call, api.import_route, mid, document)

    @app.get('/api/maps/{mid}/routes/{rid}/export')
    def export_route(mid: str, rid: str):
        response = _route_call(api.export_route, mid, rid)
        response.headers['Content-Disposition'] = f'attachment; filename="patrol-route-{rid}.json"'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/api/maps/{mid}/observations')
    def observation_delta(mid: str, stream: str | None = Query(None, max_length=64),
                          after: int = Query(0, ge=0), limit: int = Query(512, ge=1, le=512)):
        return JSONResponse(api.observation_delta(mid, stream_id=stream, after=after, limit=limit),
                            headers={'Cache-Control': 'no-store'})

    @app.get('/api/maps/{mid}/viewer')
    def viewer_state(mid: str, run: str | None = None):
        return _ok(api.viewer_state(mid, run))

    @app.get('/api/maps/{mid}/sightings')
    def sightings(mid: str, cycle: int | None = None):
        scope = {} if cycle is None else {'cycle': cycle}
        raw = api.sightings_json_bytes(mid, **scope)
        if raw is not None:
            return Response(raw, media_type='application/json')
        return _ok(api.sightings(mid, **scope))

    # 偷蛋预览纯读；执行仍经同一 token、只读检查和 TaskRunner。
    def egg_call(fn, *args, **kwargs):
        try:
            result = fn(*args, **kwargs)
            return JSONResponse(jsonable(result), 400 if result.get('ok') is False else 200,
                                headers={'Cache-Control': 'no-store'})
        except (ValueError, TypeError, KeyError, RuntimeError) as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, 400,
                                headers={'Cache-Control': 'no-store'})
        except OSError:
            return JSONResponse({'ok': False, 'error': '偷蛋数据读取或保存失败，请查看日志并检查目录权限'}, 500,
                                headers={'Cache-Control': 'no-store'})

    @app.get('/api/maps/{mid}/egg-thief/candidates', dependencies=[PATROL_TOKEN])
    def egg_thief_candidates(mid: str, include_suspected: bool = False):
        return egg_call(api.egg_thief_candidates, mid, include_suspected)

    @app.post('/api/maps/{mid}/egg-thief/preview', dependencies=[PATROL_TOKEN])
    def egg_thief_preview(mid: str, body: EggThiefPreviewBody):
        return egg_call(api.egg_thief_preview, mid, body.target_ids, body.include_suspected)

    @app.post('/api/maps/{mid}/egg-thief/start', dependencies=[PATROL_TOKEN])
    def egg_thief_start(mid: str, body: EggThiefStartBody):
        return egg_call(api.egg_thief_start, mid, body.plan_id)

    @app.get('/api/maps/{mid}/egg-thief/status', dependencies=[PATROL_TOKEN])
    def egg_thief_status(mid: str):
        return egg_call(api.egg_thief_status, mid)

    @app.get('/api/maps/{mid}/egg-thief/results', dependencies=[PATROL_TOKEN])
    def egg_thief_results(mid: str):
        return egg_call(api.egg_thief_results, mid)

    @app.get('/api/maps/{mid}/egg-thief/history', dependencies=[PATROL_TOKEN])
    def egg_thief_history(mid: str):
        return egg_call(api.egg_thief_history, mid)

    @app.get('/api/maps/{mid}/egg-thief/evidence/{run_dir}/{filename}')
    def egg_thief_evidence(mid: str, run_dir: str, filename: str):
        path = api.egg_thief_evidence_path(mid, run_dir, filename)
        if path is None:
            raise HTTPException(status_code=404, detail='not_found')
        suffix = path.suffix.lower()
        media = 'image/jpeg' if suffix in ('.jpg', '.jpeg') else ('image/webp' if suffix == '.webp' else 'image/png')
        return FileResponse(path, media_type=media)

    @app.post('/api/maps/{mid}/egg-thief/skip', dependencies=[PATROL_TOKEN])
    def egg_thief_skip(mid: str, body: EggThiefSkipBody):
        return egg_call(api.egg_thief_skip, mid, body.run_id, body.target_id, body.attempt_id)

    @app.get('/api/mill/status', dependencies=[PATROL_TOKEN])
    def mill_status():
        return JSONResponse(jsonable(api.mill_status()), headers={'Cache-Control': 'no-store'})

    @app.post('/api/mill/start', dependencies=[PATROL_TOKEN])
    def mill_start(body: MillStartBody):
        res = api.mill_start(body.model_dump())
        return JSONResponse(jsonable(res), 400 if res.get('ok') is False else 200, headers={'Cache-Control': 'no-store'})

    @app.post('/api/mill/stop', dependencies=[PATROL_TOKEN])
    def mill_stop():
        return JSONResponse(jsonable(api.mill_stop()), headers={'Cache-Control': 'no-store'})

    @app.get('/api/maps/{mid}/eggs')
    def eggs(mid: str, cycle: int | None = None):
        scope = {} if cycle is None else {'cycle': cycle}
        raw = api.eggs_json_bytes(mid, **scope)
        if raw is not None:
            return Response(raw, media_type='application/json')
        return _ok(api.eggs(mid, **scope))

    @app.get('/api/maps/{mid}/official-points')
    def official_points(mid: str):
        return _ok(api.official_points(mid))

    @app.get('/api/maps/{mid}/macro-plan')
    def macro_plan(mid: str):
        return _ok(api.macro_plan(mid))

    @app.get('/api/maps/{mid}/trial-discoveries')
    def trial_discoveries(mid: str):
        try:
            return JSONResponse(api.trial_discoveries(mid), headers={'Cache-Control': 'no-store'})
        except KeyError as exc:
            raise HTTPException(404, '地图不存在。') from exc
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(503, '试验摘要暂时无法读取。') from exc

    @app.get('/api/maps/{mid}/discovery-images/{run_id}/{kind}/{source_id}')
    def discovery_image(mid: str, run_id: str, kind: str, source_id: str):
        try:
            data, media = api.discovery_image(mid, run_id, kind, source_id)
            return Response(data, media_type=media,
                            headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})
        except (KeyError, OSError, ValueError, TypeError) as exc:
            raise HTTPException(404, '此来源图片缺失、已变化或不可读取。',
                                headers={'Cache-Control': 'no-store'}) from exc

    @app.get('/api/map-icons/{key}')
    def map_icon(key: str):
        result = api.map_icon(key)
        if result is None:
            raise HTTPException(404, '本地目录图标不可用', headers={'Cache-Control': 'no-store'})
        data, media = result
        return Response(data, media_type=media,
                        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @app.get('/api/maps/{mid}/last-result')
    def last_result(mid: str):
        raw = api.last_result_json_bytes(mid)
        if raw is not None:
            return Response(raw, media_type='application/json', headers={'Cache-Control': 'no-store'})
        response = _ok(api.last_result(mid))
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/api/maps/{mid}/reports')
    def report_index(mid: str):
        return _ok(api.report_index(mid))

    @app.post('/api/maps/{mid}/reports/archive')
    def archive_runs(mid: str, body: ArchiveBody):
        return _ok(api.archive_runs(mid, body.action, body.ids))

    @app.post('/api/maps/{mid}/dismiss')
    def dismiss(mid: str, body: DismissBody):
        return _ok(api.dismiss(mid, body.kind, body.action, body.refs))

    @app.post('/api/maps/{mid}/minimap-review/{run_id}')
    def replay_minimaps(mid: str, run_id: str):
        return _ok(api.replay_minimaps(mid, run_id))

    @app.get('/api/maps/{mid}/discovery-reviews')
    def discovery_reviews(mid: str):
        return _ok(api.discovery_reviews(mid))

    @app.post('/api/maps/{mid}/discovery-reviews')
    def set_discovery_review(mid: str, body: dict):
        result = api.set_discovery_review(mid, str(body.get('key', '')), str(body.get('status', '')))
        if result.get('ok'):
            hub.publish({'type': 'discovery_review_changed', 'map_id': mid})
        return _ok(result)

    @app.get('/api/logs')
    def logs():
        return _ok(api.logs())

    @app.get('/api/native/window')
    def window_state():
        return _ok(api.window_state())

    @app.post('/api/native/window/{action}')
    def window_command(action: str):
        return _ok(api.window_command(action))

    @app.post('/api/game/borderless')
    def toggle_game_borderless():
        return _ok(api.toggle_game_borderless())

    @app.post('/api/native/open-output')
    def open_output():
        return _ok(api.open_output())

    @app.post('/api/workflow/shutdown')
    def workflow_shutdown(body: dict):
        """单次运行会话内工作流倒计时结束后提交关机，沿用巡航原有关机能力。"""
        if (body.get('confirmed') is not True or child_worker_stop is not None
                or api.readonly or api.desktop_chrome is None or os.name != 'nt'
                or getattr(runtime, 'simulate', True) is not False):
            raise HTTPException(403, '仅支持已确认的本机桌面工作流关机')
        from skibo.patrol_loop import request_shutdown

        with runtime._lock:
            state = runtime.snapshot()
            if (runtime._shutting_down or runtime._patrol_loop is not None or runtime._is_busy()
                    or state.get('phase') != '空闲' or state.get('boot_error')
                    or state.get('shutdown_remaining') is not None or api._start_resources_busy()
                    or any(state.get(k) for k in ('enabled', 'running', 'paused', 'preparing', 'recording_active'))
                    or (state.get('egg_thief') or {}).get('status') in ('preparing', 'running', 'cancelling')):
                raise HTTPException(409, '引擎未空闲，已取消关机')
            try:
                request_shutdown()
            except OSError as exc:
                raise HTTPException(500, '系统未接受关机请求') from exc
        return {'ok': True}

    @app.post('/api/app/restart')
    def restart_app():
        if child_worker_stop is not None:
            return JSONResponse({'ok': False, 'error': '请通过桌面端重新连接子会话'}, 409)
        # 用户显式重启：写保护由令牌/Host中间件承担，业务在 Api.restart_app，不写用户数据。
        response = _ok(api.restart_app())
        response.headers['Cache-Control'] = 'no-store'
        return response

    # ── 外观 ────────────────────────────────────────────────

    @app.get('/api/appearance')
    def appearance():
        return _ok(api.appearance())

    @app.post('/api/appearance')
    def set_appearance(patch: dict):
        return _ok(api.set_appearance(patch))

    # ── 采集框架与成果统计 ──────────────────────────────────

    @app.get('/api/gathering')
    def get_gathering(map_id: str | None = None):
        return _ok(api.gathering_state(map_id))

    @app.post('/api/gathering/config')
    def set_gathering_config(patch: dict):
        return _ok(api.update_gathering_config(patch))

    @app.delete('/api/gathering/records')
    def clear_gathering():
        return _ok(api.clear_gathering_records())

    # ── AI 助手（左侧独立对话框 · 纯 Python 受控 Agent，零侵入飞行核心）──

    @app.get('/api/ai/config')
    def ai_config():
        return JSONResponse({'ok': True, 'readonly': api.readonly, 'config': api.route_doctor().config_store.public_dict()},
                            headers={'Cache-Control': 'no-store'})

    @app.post('/api/ai/config')
    def save_ai_config(patch: dict):
        try:
            cfg = api.route_doctor().config_store.save(patch if isinstance(patch, dict) else {})
            return JSONResponse({'ok': True, 'readonly': api.readonly, 'config': cfg}, headers={'Cache-Control': 'no-store'})
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get('/api/ai/models')
    def ai_models():
        try:
            models = api.route_doctor().list_available_models()
            return JSONResponse(jsonable({'ok': True, 'models': models}), headers={'Cache-Control': 'no-store'})
        except Exception as exc:
            return JSONResponse(jsonable({'ok': False, 'models': [], 'error': str(exc)}), headers={'Cache-Control': 'no-store'})

    @app.get('/api/ai/chats')
    def ai_chats_list():
        return JSONResponse(jsonable({'ok': True, 'chats': api.route_doctor().list_chats()}),
                            headers={'Cache-Control': 'no-store'})

    @app.post('/api/ai/chats/new')
    def ai_chats_new():
        svc = api.route_doctor()
        chat = svc.create_chat()
        return JSONResponse(jsonable({'ok': True, 'chat': chat, 'chats': svc.list_chats()}),
                            headers={'Cache-Control': 'no-store'})

    @app.delete('/api/ai/chats/{chat_id}')
    def ai_chats_delete(chat_id: str):
        svc = api.route_doctor()
        chat = svc.delete_chat(chat_id)
        return JSONResponse(jsonable({'ok': True, 'chat': chat, 'chats': svc.list_chats()}),
                            headers={'Cache-Control': 'no-store'})

    @app.get('/api/ai/chat')
    def ai_chat_state(chat_id: str = 'latest'):
        try:
            return JSONResponse(jsonable({'ok': True, 'chat': api.route_doctor().get_chat(chat_id)}),
                                headers={'Cache-Control': 'no-store'})
        except KeyError as exc:
            raise HTTPException(404, '对话不存在。') from exc

    @app.post('/api/ai/chat/send')
    def ai_chat_send(body: dict):
        payload = body if isinstance(body, dict) else {}
        svc = api.route_doctor()
        if svc.on_routes_changed is None:
            svc.on_routes_changed = lambda mid: hub.publish({'type': 'routes_changed', 'map_id': mid})
        try:
            chat = svc.send_message(
                str(payload.get('message') or ''),
                chat_id=str(payload.get('chat_id') or 'default'),
                context_map_id=str(payload.get('map_id') or ''),
                context_route_id=str(payload.get('route_id') or ''),
                model_override=str(payload.get('model') or ''),
                reasoning_effort_override=str(payload.get('reasoning_effort') or ''),
            )
            return JSONResponse(jsonable({'ok': True, 'chat': chat}), headers={'Cache-Control': 'no-store'})
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/ai/chat/cancel')
    def ai_chat_cancel(body: dict | None = None):
        cid = str((body or {}).get('chat_id') or 'default')
        try:
            return JSONResponse(jsonable({'ok': True, 'chat': api.route_doctor().cancel_chat(cid)}),
                                headers={'Cache-Control': 'no-store'})
        except KeyError as exc:
            raise HTTPException(404, '对话不存在。') from exc

    @app.post('/api/ai/chat/reset')
    def ai_chat_reset(body: dict | None = None):
        cid = str((body or {}).get('chat_id') or 'default')
        return JSONResponse(jsonable({'ok': True, 'chat': api.route_doctor().reset_chat(cid)}),
                            headers={'Cache-Control': 'no-store'})

    @app.post('/api/ai/chat/compact')
    def ai_chat_compact(body: dict | None = None):
        cid = str((body or {}).get('chat_id') or 'default')
        try:
            return JSONResponse(jsonable(api.route_doctor().compact_chat_now(cid)),
                                headers={'Cache-Control': 'no-store'})
        except KeyError as exc:
            raise HTTPException(404, '对话不存在。') from exc
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get('/api/maps/{mid}/routes/{rid}/diagnose')
    def route_doctor_diagnose(mid: str, rid: str, include_logs: bool = True):
        try:
            diag = api.route_doctor().diagnose(mid, rid, include_logs=include_logs)
            return JSONResponse(jsonable({'ok': True, 'diagnosis': diag}), headers={'Cache-Control': 'no-store'})
        except KeyError as exc:
            raise HTTPException(404, f'找不到地图或航线：{exc}') from exc

    @app.post('/api/maps/{mid}/routes/{rid}/doctor/rollback')
    def route_doctor_rollback(mid: str, rid: str, body: dict | None = None):
        backup_id = str((body or {}).get('backup_id') or '').strip() or None
        try:
            res = api.route_doctor().rollback(mid, rid, backup_id)
            hub.publish({'type': 'routes_changed', 'map_id': mid})
            return JSONResponse(jsonable(res), headers={'Cache-Control': 'no-store'})
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get('/api/ai/tools')
    def ai_tools_manifest():
        """开放给外部 Agent（如 Claude Code / Codex / Cursor / MCP 封装）的工具清单与参数 Schema。"""
        svc = api.route_doctor()
        return JSONResponse(
            jsonable({'ok': True, 'readonly': api.readonly, 'tools': svc.list_tools()}),
            headers={'Cache-Control': 'no-store'},
        )

    @app.post('/api/ai/tools/{tool_name}')
    def ai_tools_invoke(tool_name: str, body: dict | None = None):
        """开放给外部 Agent 直接调用内置受控工具（复用同一白名单、护栏与实时前端刷新通知）。"""
        svc = api.route_doctor()
        if svc.on_routes_changed is None:
            svc.on_routes_changed = lambda mid: hub.publish({'type': 'routes_changed', 'map_id': mid})
        args = body if isinstance(body, dict) else {}
        try:
            res = svc.execute_tool(tool_name, args)
        except KeyError as exc:
            raise HTTPException(404, f'找不到目标资源：{exc}') from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        status = 200 if res.get('ok', True) is not False else 400
        return JSONResponse(jsonable(res), status_code=status, headers={'Cache-Control': 'no-store'})

    @app.get('/api/settings/all')
    def settings_all_read(category: str | None = None, keyword: str | None = None):
        """统一读取 APAP 全量配置（任务参数/速度/日志开关/外观/常驻偏好/报警/探索度/采集）。"""
        res = api.route_doctor().execute_tool('inspect_settings', {'category': category, 'keyword': keyword})
        return JSONResponse(jsonable(res), headers={'Cache-Control': 'no-store'})

    @app.post('/api/settings/all')
    def settings_all_write(body: dict):
        """统一修改 APAP 任意配置（支持单项 key+value、reset=true 恢复默认或 updates 批量修改）。"""
        res = api.route_doctor().execute_tool('update_setting', body if isinstance(body, dict) else {})
        status = 200 if res.get('ok') else 400
        return JSONResponse(jsonable(res), status_code=status, headers={'Cache-Control': 'no-store'})

    @app.get('/api/daily-summary')
    def daily_summary_read(map_id: str | None = None):
        """统一读取每日巡航战报、特殊奇波/奇波蛋发现与采集统计。"""
        res = api.route_doctor().execute_tool('get_daily_summary', {'map_id': map_id} if map_id else {})
        return JSONResponse(jsonable(res), headers={'Cache-Control': 'no-store'})

    # ── 定时巡航调度（巡航工作台与 AI 助手共用，随 lifespan 启停）────

    @app.get('/api/schedules')
    def schedules_list():
        from datetime import datetime
        return JSONResponse(
            jsonable({
                'ok': True,
                'readonly': api.readonly,
                'now': datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S'),
                'schedules': api.patrol_scheduler().list_schedules(),
            }),
            headers={'Cache-Control': 'no-store'},
        )

    @app.post('/api/schedules')
    def schedules_create(body: dict):
        try:
            item = api.patrol_scheduler().create_schedule(body if isinstance(body, dict) else {})
            return JSONResponse(
                jsonable({'ok': True, 'schedule': item, 'schedules': api.patrol_scheduler().list_schedules()}),
                headers={'Cache-Control': 'no-store'},
            )
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.patch('/api/schedules/{schedule_id}')
    def schedules_update(schedule_id: str, body: dict):
        try:
            item = api.patrol_scheduler().update_schedule(schedule_id, body if isinstance(body, dict) else {})
            return JSONResponse(
                jsonable({'ok': True, 'schedule': item, 'schedules': api.patrol_scheduler().list_schedules()}),
                headers={'Cache-Control': 'no-store'},
            )
        except KeyError as exc:
            raise HTTPException(404, '定时任务不存在。') from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete('/api/schedules/{schedule_id}')
    def schedules_delete(schedule_id: str):
        try:
            api.patrol_scheduler().delete_schedule(schedule_id)
            return JSONResponse(
                jsonable({'ok': True, 'schedules': api.patrol_scheduler().list_schedules()}),
                headers={'Cache-Control': 'no-store'},
            )
        except KeyError as exc:
            raise HTTPException(404, '定时任务不存在。') from exc
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/schedules/{schedule_id}/run-now')
    def schedules_run_now(schedule_id: str):
        try:
            res = api.patrol_scheduler().run_now(schedule_id)
            return JSONResponse(
                jsonable({**res, 'schedules': api.patrol_scheduler().list_schedules()}),
                headers={'Cache-Control': 'no-store'},
            )
        except KeyError as exc:
            raise HTTPException(404, '定时任务不存在。') from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    # ── 刷闪+（实验性：基于地面导航网格与 A*）──────────────────

    @app.get('/api/shiny-plus/status')
    def shiny_plus_status():
        return _ok(api.shiny_plus_status())

    @app.get('/api/shiny-plus/catalog')
    def shiny_plus_catalog(map_id: str):
        return _ok(api.shiny_plus_catalog(map_id))

    @app.post('/api/shiny-plus/plan')
    def shiny_plus_plan(body: dict):
        return _route_call(api.shiny_plus_plan, body if isinstance(body, dict) else {})

    @app.get('/api/shiny-lab/status')
    def shiny_lab_status():
        return _ok(api.shiny_lab_status())

    @app.post('/api/shiny-lab/config')
    def shiny_lab_config(body: dict):
        return _route_call(api.shiny_lab_config, body if isinstance(body, dict) else {})

    @app.post('/api/shiny-lab/probe/start')
    def shiny_lab_probe_start(body: dict):
        return _route_call(api.shiny_lab_probe_start, body if isinstance(body, dict) else {})

    @app.post('/api/shiny-lab/probe/stop')
    def shiny_lab_probe_stop():
        return _ok(api.shiny_lab_probe_stop())

    @app.post('/api/shiny-lab/selftest')
    def shiny_lab_selftest():
        return _ok(api.shiny_lab_selftest())

    @app.get('/api/shiny-lab/track-a/routes')
    def shiny_lab_track_a_routes(map_id: str = 'sprout_valley'):
        return _ok(api.shiny_lab_track_a_routes(map_id))

    @app.post('/api/shiny-lab/track-a/convert')
    def shiny_lab_track_a_convert(body: dict):
        return _route_call(api.shiny_lab_track_a_convert, body if isinstance(body, dict) else {})

    @app.post('/api/shiny-lab/track-a/fences')
    def shiny_lab_track_a_fences(body: dict):
        return _route_call(api.shiny_lab_track_a_save_fences, body if isinstance(body, dict) else {})

    @app.post('/api/shiny-lab/track-a/simulate')
    def shiny_lab_track_a_simulate(body: dict):
        return _route_call(api.shiny_lab_track_a_simulate, body if isinstance(body, dict) else {})

    @app.get('/api/shiny-lab/experience-graph')
    def shiny_lab_experience_graph(map_id: str = 'sprout_valley'):
        return _ok(api.shiny_lab_experience_graph(map_id))

    @app.get('/api/shiny-lab/track-b/overview')
    def shiny_lab_track_b_overview(map_id: str = 'sprout_valley'):
        return _ok(api.shiny_lab_track_b_overview(map_id))

    @app.post('/api/shiny-lab/track-b/plan')
    def shiny_lab_track_b_plan(body: dict):
        return _route_call(api.shiny_lab_track_b_plan, body if isinstance(body, dict) else {})

    @app.post('/api/shiny-lab/track-b/blacklist')
    def shiny_lab_track_b_blacklist(body: dict):
        return _route_call(api.shiny_lab_track_b_blacklist, body if isinstance(body, dict) else {})

    @app.post('/api/shiny-lab/no-mesh/start')
    def shiny_lab_no_mesh_start(body: dict):
        res = api.shiny_lab_no_mesh_start(body if isinstance(body, dict) else {})
        if res.get('ok'):
            hub.publish({'type': 'config_changed'})
            res['snapshot'] = runtime.snapshot()
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.post('/api/shiny-lab/mesh/start')
    def shiny_lab_mesh_start(body: dict):
        res = api.shiny_lab_mesh_start(body if isinstance(body, dict) else {})
        if res.get('ok'):
            hub.publish({'type': 'config_changed'})
            res['snapshot'] = runtime.snapshot()
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.get('/api/shiny-lab/routes')
    def shiny_lab_routes_list(map_id: str = 'sprout_valley'):
        return _ok(api.shiny_lab_routes_list(map_id))

    @app.post('/api/shiny-lab/routes/no-mesh')
    def shiny_lab_route_create_no_mesh(body: dict):
        res = api.shiny_lab_route_create_no_mesh(body if isinstance(body, dict) else {})
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.post('/api/shiny-lab/routes/no-mesh/optimize-path')
    def shiny_lab_optimize_no_mesh_path(body: dict):
        try:
            res = api.shiny_lab_optimize_no_mesh_path(body if isinstance(body, dict) else {})
            return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)
        except Exception as exc:
            return JSONResponse({'ok': False, 'error': f'避障补点失败: {exc}'}, 400)

    @app.post('/api/shiny-lab/routes/mesh')
    def shiny_lab_route_create_mesh(body: dict):
        res = api.shiny_lab_route_create_mesh(body if isinstance(body, dict) else {})
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.delete('/api/shiny-lab/routes/{route_id}')
    def shiny_lab_route_delete(route_id: str, map_id: str = 'sprout_valley'):
        return _ok(api.shiny_lab_route_delete(map_id, route_id))

    @app.post('/api/shiny-lab/routes/{route_id}/start')
    def shiny_lab_route_start(route_id: str, body: dict | None = None, map_id: str = 'sprout_valley'):
        try:
            b = body if isinstance(body, dict) else {}
            mid = str(b.get('map_id') or map_id or 'sprout_valley')
            res = api.shiny_lab_route_start(mid, route_id, b)
            if res.get('ok'):
                hub.publish({'type': 'config_changed'})
                res['snapshot'] = runtime.snapshot()
            return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)
        except Exception as exc:
            return JSONResponse({'ok': False, 'error': f'启动刷闪线路失败: {exc}'}, 400)

    # ── 统一刷闪工坊（无 Mesh 2D 路网 + 软/硬围栏 + 奇波搜索自动生线）──

    @app.get('/api/shiny-workshop/catalog')
    def shiny_workshop_catalog(map_id: str = 'sprout_valley'):
        return _ok(api.shiny_workshop_catalog(map_id))

    @app.post('/api/shiny-workshop/plan')
    def shiny_workshop_plan(body: dict):
        res = api.shiny_workshop_plan(body if isinstance(body, dict) else {})
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.post('/api/shiny-workshop/inset-loop')
    def shiny_workshop_inset_loop(body: dict):
        res = api.shiny_workshop_inset_loop(body if isinstance(body, dict) else {})
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.post('/api/shiny-workshop/generate-hard-fences')
    def shiny_workshop_generate_hard_fences(body: dict):
        res = api.shiny_workshop_generate_hard_fences(body if isinstance(body, dict) else {})
        return JSONResponse(jsonable(res), 200 if res.get('ok') else 400)

    @app.get('/api/shiny-workshop/global-prefs')
    def shiny_workshop_global_prefs_get():
        from src.map.shiny_global_prefs import load_shiny_global_prefs
        return _ok({'ok': True, 'prefs': load_shiny_global_prefs(api.root)})

    @app.post('/api/shiny-workshop/global-prefs')
    def shiny_workshop_global_prefs_save(body: dict):
        from src.map.shiny_global_prefs import save_shiny_global_prefs
        saved = save_shiny_global_prefs(api.root, body if isinstance(body, dict) else {})
        return _ok({'ok': True, 'prefs': saved})

    @app.get('/api/shiny-workshop/history')
    def shiny_workshop_history_list(map_id: str | None = None):
        from src.map.shiny_history import list_shiny_history
        return _ok({'records': list_shiny_history(api.root, map_id=map_id or None)})

    @app.get('/api/shiny-workshop/history/image/{filename}')
    def shiny_workshop_history_image(filename: str):
        from src.map.shiny_history import get_shiny_image_path
        path = get_shiny_image_path(api.root, filename)
        if path is None:
            return JSONResponse({'ok': False, 'error': '截图不存在'}, 404)
        return FileResponse(path, media_type='image/jpeg')

    @app.post('/api/shiny-workshop/history/{record_id}/review')
    async def shiny_workshop_history_review(record_id: str, request: Request, map_id: str | None = None):
        from src.map.shiny_history import list_shiny_history, update_shiny_review
        body = await request.json()
        status = str((body or {}).get('review_status') or '').strip().lower()
        updated = update_shiny_review(api.root, record_id, status)
        return _ok({'updated': updated, 'records': list_shiny_history(api.root, map_id=map_id or None)})

    @app.delete('/api/shiny-workshop/history/{record_id}')
    def shiny_workshop_history_delete(record_id: str, map_id: str | None = None):
        from src.map.shiny_history import delete_shiny_record, list_shiny_history
        deleted = delete_shiny_record(api.root, record_id)
        return _ok({'deleted': deleted, 'records': list_shiny_history(api.root, map_id=map_id or None)})

    @app.delete('/api/shiny-workshop/history')
    def shiny_workshop_history_clear(map_id: str | None = None):
        from src.map.shiny_history import clear_shiny_history, list_shiny_history
        count = clear_shiny_history(api.root, map_id=map_id or None)
        return _ok({'deleted_count': count, 'records': list_shiny_history(api.root, map_id=map_id or None)})

    # ── 实时推送 ────────────────────────────────────────────

    @app.websocket('/api/ws')
    async def ws(socket: WebSocket):
        host = (socket.headers.get('host') or '').rsplit(':', 1)[0].strip('[]')
        if host not in ALLOWED_HOSTS or not token_ok(socket.query_params.get('t')):
            await socket.close(code=4401)
            return
        await socket.accept()
        q = hub.subscribe()

        async def disconnected():
            # 客户端关闭时立即退订，不等下一次状态变更或 15 秒心跳。
            while (await socket.receive())['type'] != 'websocket.disconnect':
                pass

        closed = asyncio.create_task(disconnected())
        pending = asyncio.create_task(q.get())
        try:
            await socket.send_json(jsonable({'type': 'state', 'data': runtime.snapshot()}))
            while True:
                ready, _ = await asyncio.wait((closed, pending), timeout=15,
                                              return_when=asyncio.FIRST_COMPLETED)
                if closed in ready:
                    closed.result()
                    break
                if pending in ready:
                    event = pending.result()
                    pending = asyncio.create_task(q.get())
                else:
                    event = {'type': 'ping'}
                await socket.send_json(event)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.unsubscribe(q)
            closed.cancel()
            pending.cancel()
            await asyncio.gather(closed, pending, return_exceptions=True)

    # ── 静态前端（frontend/dist）────────────────────────────

    if static_dir is not None and (static_dir / 'index.html').is_file():
        assets = static_dir / 'assets'
        if assets.is_dir():
            app.mount('/assets', StaticFiles(directory=assets), name='assets')
        index_html = static_dir / 'index.html'

        @app.get('/{path:path}', include_in_schema=False)
        def spa(path: str):
            if path.startswith('api/'):
                raise HTTPException(404, 'not found')
            target = (static_dir / path).resolve()
            if path and target.is_file() and static_dir.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(index_html, headers={'Cache-Control': 'no-store'})
    else:
        @app.get('/', include_in_schema=False)
        def no_frontend():
            return HTMLResponse('<p style="font-family:sans-serif">前端尚未构建：'
                                '<code>cd frontend && npm install && npm run build</code>，'
                                '或用 <code>python app_desktop.py --dev</code> 连接 Vite 开发服务器。</p>')

    return app
