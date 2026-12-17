"""Validated user-authored routes shared by the offline viewer and navigation.

Only explicit saves write the store. Corrupt/unknown schemas are never replaced.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import threading
from copy import deepcopy
from datetime import datetime
from dataclasses import dataclass, replace
from pathlib import Path

from src.map.daily_patrol import map_identity, segment_allowed
from src.map.input_track import number as track_number, validate_input_track
from src.map.route_actions import MAX_ACTIONS, RouteAction, validate_actions

DEFAULT_PATH = Path(__file__).resolve().parents[2] / 'special_kibo_outputs/patrol_routes.json'
#: 发行默认航线：新芽 qs-sv-001～009、弗利斯 qs-felis-001～009（共 18 条巡航），以及下列 2 条默认刷闪线路，共 20 条。
#: 保留旧默认 ID 100001-100012 / 101001-101012 / 101-112 / 201-212 的兼容保护；
#: 默认航线允许删除与原位编辑保存，可通过“恢复全部出厂线路”从基线还原。
MAP_CODES = {'sprout_valley': 100, 'felis': 101}
DEFAULT_ROUTE_IDS = frozenset(
    [str(n) for n in range(100001, 100013)] + [str(n) for n in range(101001, 101013)]
    + [str(n) for n in range(201, 213)] + [str(n) for n in range(101, 113)]
    + [f'qs-felis-{n:03d}' for n in range(1, 10)] + [f'qs-sv-{n:03d}' for n in range(1, 10)]
    + ['farm-491a45dd-e920-43ac-be55-9432a3aa50fe',
       'shiny-360776ed-a6bb-4a67-aada-a73970bf7f5e',
       'shiny-ea5d79435e',
       'shiny-afdb3f7e-6f26-4b84-ad96-452fd406e24e',
       'shiny-55aedf28-8719-4957-9515-f50609f8542f']
)
_BASELINE_PATH = DEFAULT_PATH.with_name('patrol_routes_baseline.json')
MAX_ROUTE_DOCUMENT_BYTES = 4 * 1024 * 1024
_LOCK = threading.RLock()
# list_routes 校验结果按（文件版本, 地图对象）缓存：实时地图每秒轮询，逐条航线对 384 顶点边界
# 校验约 1.6 秒纯 Python，会抢 GIL 把巡航控制环拖过 1.8 秒看门狗。本进程写入时整体清空。
_LISTED = {}
_ID = re.compile(r'^[A-Za-z0-9_-]{1,80}$')


class RouteError(ValueError):
    """校验失败保持原异常文字，并附加可定位的安全结构化信息。"""
    def __init__(self, message, *, issues=None):
        super().__init__(message)
        self.issues = issues or [{'code': 'route_invalid', 'message': str(message)}]



# 只保存录制/编辑的 Shift 区间。巡航动作分派不读取这个字段。
SPRINT_KEYS = ('W', 'A', 'S', 'D', 'Space', 'Ctrl')
MAX_SPRINT_INTERVALS = 4096
FARM_ACTIONS = frozenset(('lmb', 'lmb_hold', 'q', 'e', 'r', 'shift', 'f', '1', '2', '3', 'wait05', 'wait1'))


@dataclass(frozen=True)
class SprintInterval:
    offset_seconds: float
    duration_seconds: float
    keys: tuple[str, ...]

    def to_dict(self):
        return dict(offset_seconds=self.offset_seconds, duration_seconds=self.duration_seconds, keys=list(self.keys))


@dataclass(frozen=True)
class DepartureRef:
    """目录标识不依赖本地化显示名；同一张图的同类坐标必须唯一。"""
    map_id: str
    kind: str
    x: float
    y: float

    def to_dict(self):
        return dict(map_id=self.map_id, kind=self.kind, x=self.x, y=self.y)

    def resolve(self, world_map):
        if self.map_id != map_identity(world_map):
            return None
        catalog = world_map.teleports if self.kind == 'teleport' else world_map.bosses
        hits = [tp for tp in catalog if (tp['x'], tp['y']) == (self.x, self.y)]
        return hits[0] if len(hits) == 1 else None


@dataclass(frozen=True)
class RouteWaypoint:
    """Arrival action metadata, not an absolute height or an immediate input.

    After reaching this waypoint, before flying the NEXT leg: positive seconds
    hold Space (ascent), negative seconds hold Ctrl (descent), zero does nothing.
    ``ground_arrival`` marks the leg ARRIVING at this waypoint as ground travel
    (陆行)：the character walks it without taking off (multiplayer zones such as
    Felis City forbid flight); takeoff happens only when the NEXT leg is a
    flight leg. The defaulted fields are appended to preserve legacy positional
    constructors; schema-1 routes without them remain valid and require no
    on-disk migration.
    """
    waypoint_id: str
    x: float
    y: float
    name: str = ''
    must_reach: bool = False
    altitude_seconds: float = 0.0
    ground_arrival: bool = False
    #: 陆行段（ground_arrival）开始前若仍在飞：按 T 退出飞行后等多少秒落地。默认 0。
    landing_seconds: float = 0.0
    altitude_mode: str | None = None
    sprint_intervals: tuple[SprintInterval, ...] = ()
    departure_ref: DepartureRef | None = None
    recording_gap_before: bool = False
    track_t: float | None = None
    actions: tuple[RouteAction, ...] = ()
    #: 到达该航点后按 F 采集的时长（秒）；0 表示不采集。支持普通线路与录制线路。
    gather_seconds: float = 0.0
    gather_item: str = ''
    #: 到达该航点后执行自动刷怪战斗循环的时长（秒）；0 表示不刷怪。
    farm_seconds: float = 0.0
    #: 刷怪模式：'orbit'（聚集区转圈刷怪）或 'spot'（定点刷怪）。
    farm_mode: str = ''
    #: 可自选循环战斗动作序列（如 ('e', 'r', 'lmb', 'lmb', 'lmb')）。
    farm_actions: tuple[str, ...] = ()
    farm_target: str = ''
    farm_fence_radius_m: float = 0.0
    farm_idle_leave_s: float = 0.0
    #: 可编辑多边形软围栏顶点（地图坐标 [[x, y], ...]）；空时由 farm_fence_radius_m 自动转正八边形。
    soft_fence: tuple[tuple[float, float], ...] = ()
    #: 软围栏内缩 40% 自动生成的巡逻锁定怪环线顶点（支持手动拖拽编辑）。
    patrol_loop: tuple[tuple[float, float], ...] = ()
    #: 软围栏内清怪后沿巡逻环线重复巡查的次数（默认 1 次）。
    patrol_loop_repeats: int = 1
    #: 到达本航点的路段在运行时是否启用无 Mesh 实时 A* 寻路。
    realtime_astar: bool = False
    #: Boss 据点单次驻守目标击杀次数（None 时运行时默认 5 次）。
    boss_camp_kills: int | None = None
    #: Boss 据点原地等待刷新时长（秒，None 时运行时默认 60s）。
    boss_respawn_s: float | None = None
    #: Boss 每日击杀上限（0=不限，None 时运行时默认 5 次）。
    boss_daily_limit: int | None = None
    #: 软围栏据点 Boss 目标模式：None/'auto'（按距离自动）| 'boss'（强制刷 Boss）| 'normal'（强制刷附近普通奇波）。
    boss_zone_mode: str | None = None


def effective_altitude_mode(seconds, mode=None):
    """仅推导航点意图；不改原草稿，运行时仍须满足飞行条件。"""
    return mode if mode is not None else ('smooth' if 0 < abs(seconds) <= 3 else 'stop')


#: 落地等待上限（秒）。
LANDING_SECONDS_MAX = 10.0
#: 单次按 F 采集时长上限（秒）。
GATHER_SECONDS_MAX = 30.0
#: 单航点自动刷怪时长上限（秒）。
FARM_SECONDS_MAX = 180.0
FARM_MODES = frozenset(('orbit', 'spot'))
FARM_ACTION_TOKENS = FARM_ACTIONS
#: 路线文件夹名称长度、每图文件夹数量与每图航线数量上限。
MAX_FOLDER_NAME_LEN = 60
MAX_FOLDERS_PER_MAP = 100
MAX_ROUTES_PER_MAP = 300


def normalize_folder_name(raw, *, allow_empty=True) -> str:
    """规范化并校验路线文件夹名称（拒绝控制字符，最长 60 字）。"""
    if raw is None:
        text = ''
    elif isinstance(raw, str):
        text = raw.strip()
    else:
        raise RouteError('文件夹名称必须是文本')
    if not text:
        if allow_empty:
            return ''
        raise RouteError('文件夹名称不能为空')
    if len(text) > MAX_FOLDER_NAME_LEN:
        raise RouteError(f'文件夹名称不能超过 {MAX_FOLDER_NAME_LEN} 个字符')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise RouteError('文件夹名称不能包含控制字符')
    return text


def is_recorded_path(route_id, follow_mode=None):
    return follow_mode == 'recorded_path' or bool(re.fullmatch(r'rec-[0-9a-f]{12}-(?:all|[1-9][0-9]*)', route_id or ''))


@dataclass(frozen=True)
class PatrolRoute:
    route_id: str
    name: str
    waypoints: tuple[RouteWaypoint, ...]
    follow_mode: str | None = None
    input_track: dict | None = None
    departure_input: str | None = None
    departure_input_digest: str | None = None
    actions_version: int | None = None
    recorded_edit: dict | None = None
    recorded_vertical: dict | None = None
    macro_track: dict | None = None
    farm_profile: dict | None = None
    folder: str = ''
    updatetime: str | None = None

    @property
    def is_farm_route(self):
        return self.farm_profile is not None

    @property
    def recorded_path(self):
        return (self.input_track is not None or self.macro_track is not None
                or is_recorded_path(self.route_id, self.follow_mode))

    @property
    def positions(self):
        return [(p.x, p.y) for p in self.waypoints]

    def to_dict(self):
        return {'id': self.route_id, 'name': self.name,
                **({'folder': self.folder} if self.folder else {}),
                **({'updatetime': self.updatetime} if self.updatetime else {}),
                **({'input_track': deepcopy(self.input_track)} if self.input_track is not None else {}),
                **({'macro_track': deepcopy(self.macro_track)} if self.macro_track is not None else {}),
                **({'farm_profile': deepcopy(self.farm_profile)} if self.farm_profile is not None else {}),
                **({'departure_input':self.departure_input, 'departure_input_digest':self.departure_input_digest}
                   if self.departure_input else {}),
                **({'follow_mode': self.follow_mode} if self.follow_mode else {}),
                **({'actions_version': self.actions_version} if self.actions_version is not None else {}),
                **({'recorded_edit': deepcopy(self.recorded_edit)} if self.recorded_edit is not None else {}),
                **({'recorded_vertical': deepcopy(self.recorded_vertical)} if self.recorded_vertical is not None else {}),
                'waypoints': [
            {'id': p.waypoint_id, 'x': p.x, 'y': p.y, 'name': p.name,
             'must_reach': p.must_reach, 'altitude_seconds': p.altitude_seconds,
             'ground_arrival': p.ground_arrival, 'landing_seconds': p.landing_seconds,
             **({'actions': [action.to_dict() for action in p.actions]} if self.actions_version is not None else {}),
             **({'track_t': p.track_t} if p.track_t is not None else {}),
             **({'departure_ref': p.departure_ref.to_dict()} if p.departure_ref else {}),
             **({'recording_gap_before': True} if p.recording_gap_before else {}),
             **({'altitude_mode': p.altitude_mode} if p.altitude_mode is not None else {}),
             **({'sprint_intervals': [item.to_dict() for item in p.sprint_intervals]} if p.sprint_intervals else {}),
             **({'gather_seconds': p.gather_seconds} if p.gather_seconds > 0 else {}),
             **({'gather_item': p.gather_item} if p.gather_item else {}),
             **({'farm_seconds': p.farm_seconds} if p.farm_seconds > 0 else {}),
             **({'farm_mode': p.farm_mode} if p.farm_mode else {}),
             **({'farm_actions': list(p.farm_actions)} if p.farm_actions else {}),
             **({'farm_target': p.farm_target} if p.farm_target else {}),
             **({'farm_fence_radius_m': p.farm_fence_radius_m} if p.farm_fence_radius_m > 0 else {}),
             **({'farm_idle_leave_s': p.farm_idle_leave_s} if p.farm_idle_leave_s > 0 else {}),
             **({'soft_fence': [[pt[0], pt[1]] for pt in p.soft_fence]} if len(p.soft_fence) >= 3 else {}),
             **({'patrol_loop': [[pt[0], pt[1]] for pt in p.patrol_loop]} if len(p.patrol_loop) >= 2 else {}),
             **({'patrol_loop_repeats': p.patrol_loop_repeats} if p.patrol_loop_repeats != 1 else {}),
             **({'realtime_astar': True} if p.realtime_astar else {}),
             **({'boss_camp_kills': p.boss_camp_kills} if p.boss_camp_kills is not None else {}),
             **({'boss_respawn_s': p.boss_respawn_s} if p.boss_respawn_s is not None else {}),
             **({'boss_daily_limit': p.boss_daily_limit} if p.boss_daily_limit is not None else {}),
             **({'boss_zone_mode': p.boss_zone_mode} if p.boss_zone_mode in ('boss', 'normal') else {})}
            for p in self.waypoints]}


def plan_authored_departure(route, world_map, units):
    """单航线、全图与重试共用同一份运行投影；不迁移用户库。"""
    first = route.waypoints[0]
    ref = first.departure_ref
    if (ref is None and route.recorded_path and first.must_reach and not first.ground_arrival
            and not first.altitude_seconds and not first.landing_seconds and not first.sprint_intervals
            and re.fullmatch(r'wp-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}', first.waypoint_id)
            and route.waypoints[1].waypoint_id == 'w1'):
        # 旧编辑器插入的空动作 UUID 点 + 录制首样本，不靠显示名或接近程度解除必达。
        for kind, prefix in (('teleport', 'TP · '), ('boss', 'Boss · ')):
            candidate = DepartureRef(map_identity(world_map), kind, first.x, first.y)
            if first.name.startswith(prefix) and candidate.resolve(world_map) is not None:
                ref = candidate
                break
    entries = []
    for p in route.to_dict()['waypoints']:
        p.update(point_id=p.pop('id'), kind='waypoint')
        if route.actions_version is not None:
            p['_actions_version'] = route.actions_version
        entries.append(p)
    if ref is not None:
        target = ref.resolve(world_map)
        if target is None:
            raise RouteError('传送出发点已不在本图目录中')
        entries[0]['departure_ref'] = ref.to_dict()
        return entries, dict(target, catalog_kind=ref.kind, catalog_map_id=ref.map_id)
    start = (first.x, first.y)
    candidates = [tp for tp in [*world_map.teleports, *world_map.bosses]
                  if math.dist((tp['x'], tp['y']), start) <= 500 * units
                  and segment_allowed((tp['x'], tp['y']), start, world_map)]
    return entries, min(candidates, key=lambda tp: math.dist((tp['x'], tp['y']), start), default=None)


def departure_count(task, route, origin, error):
    """只消费有身份的目录标记和有独立实测的原始录制起点；不按半径批量收点。"""
    from src.map.wasd_navigation import NavigationError
    teleport = task._first_report.get('teleport', {})
    tp = teleport.get('target', {})
    first = route[0]
    ref = first.get('departure_ref')
    if ref is None:
        # 旧航线首点既有 2 世界单位容差、可用缓存；不外推到必达点或任何后续点。
        xy = (tp.get('x'), tp.get('y'))
        if (first.get('must_reach') or not all(type(v) in (float, int) and math.isfinite(v) for v in xy)
                or math.dist((first['x'], first['y']), xy) > 2.):
            return 0
        count = 1
    else:
        # 明确的目录标记不是可追逐的世界目标；身份/落点不确定时停下，不退回追图标。
        from src.map.tp_arrival import matches
        current_minimap = matches(task, origin, error)
        if ((ref['map_id'], ref['kind'], ref['x'], ref['y']) !=
                (tp.get('catalog_map_id'), tp.get('catalog_kind'), tp.get('x'), tp.get('y'))
                or ref['map_id'] != getattr(task, '_patrol_map_id', None)
                or origin.context != getattr(task, '_wasd_context', None)
                or teleport.get('landing_frame_id') != origin.frame_id
                or not (current_minimap or teleport.get('arrival_visual_verified') is True and origin.verified
                        and origin.source == 'bigmap_player_marker')
                or not math.isfinite(error) or error < 0):
            raise NavigationError('传送出发点身份或本次实测落点未确认；不追图标、不执行出发动作')
        count = 1
        if len(route) > 2 and getattr(task, '_patrol_recorded_path', False):
            w1 = route[1]
            if (w1['point_id'] == 'w1' and not w1.get('must_reach') and not w1.get('ground_arrival')
                    and not w1.get('recording_gap_before') and not route[2].get('ground_arrival')):
                distance = math.dist(origin.position.as_tuple(), (w1['x'], w1['y']))
                # 位置中心与误差盘同时满足；若中心就在起点但实测过宽，不把它交给宽松普通到点门。
                if distance <= 2 * task._patrol_units:
                    if distance + error > 6 * task._patrol_units:
                        raise NavigationError('录制起点落点误差过大；不执行出发动作')
                    count = 2
    return count


def consume_departure(task, route, origin, error, record_pass):
    count = departure_count(task, route, origin, error)
    for index in range(count):
        entry = route[index]
        task._patrol_budget()
        defer_smooth = (
            index == 0
            and getattr(task, '_patrol_aa_takeoff_smooth_supported', False)
            and effective_altitude_mode(entry.get('altitude_seconds', 0.), entry.get('altitude_mode')) == 'smooth'
            and float(entry.get('altitude_seconds', 0.) or 0.) != 0.
            and len(route) > 1
            and not route[1].get('ground_arrival')
            and not entry.get('must_reach')
        )
        if defer_smooth:
            total_smooth = float(entry['altitude_seconds'])
            # 起飞先做 1.5s 原地短拉起（约 +11.5m）避开 TP 点周边树冠，剩余爬升折算后转好方向再边飞边升
            pop_stop = 1.5 if total_smooth > 2.5 else 0.0
            if pop_stop > 0.0:
                pop_entry = dict(entry, altitude_seconds=pop_stop, altitude_mode='stop')
                task._patrol_waypoint_altitude(pop_entry, index, origin.position, brake=False)
                task._patrol_altitude_done.discard(index)
                rem_smooth = round(max(0.0, total_smooth - (pop_stop / 0.71)), 1)
            else:
                rem_smooth = total_smooth
            if rem_smooth >= 0.4:
                task._patrol_deferred_takeoff_climb = dict(
                    index=0,
                    waypoint_id=entry['point_id'],
                    seconds=rem_smooth,
                    pop_stop_seconds=pop_stop,
                )
                task.log_info(
                    f"waypoint 0: popped {pop_stop:g}s above TP trees, deferring smooth takeoff climb "
                    f"({rem_smooth:+g}s) until heading aligned to waypoint 1",
                    notify=True,
                )
            else:
                task._patrol_altitude_done.add(index)
        else:
            task._patrol_waypoint_altitude(entry, index, origin.position, brake=False)
        task._patrol_budget()
        record_pass(dict(point_id=entry['point_id'], kind='tp_departure' if index == 0 else 'recorded_departure_action'))
    return count


def _text(value, identifier=False):
    if not isinstance(value, str) or len(value) > 160 or (identifier and not _ID.fullmatch(value)):
        raise RouteError('航线名称或 ID 无效')
    return value


def _sprint_intervals(raw, remaining):
    if not isinstance(raw, list) or len(raw) > remaining:
        raise ValueError('Shift 区间数量超限或格式不是列表')
    result = []
    for interval in raw:
        if not isinstance(interval, dict) or set(interval) != {'offset_seconds', 'duration_seconds', 'keys'}:
            raise ValueError('Shift 区间需包含起始偏移、持续秒数和同时按住的键')
        start, duration, keys = (interval[k] for k in ('offset_seconds', 'duration_seconds', 'keys'))
        if (type(start) not in (float, int) or not 0 <= start <= 1800
                or type(duration) not in (float, int) or not 0 < duration <= 1800):
            raise ValueError('Shift 起始偏移须在 0～1800 秒内，持续时长须大于 0 且不超过 1800 秒')
        if (not isinstance(keys, list) or len(keys) > len(SPRINT_KEYS) or any(k not in SPRINT_KEYS for k in keys)
                or len(set(keys)) != len(keys)):
            raise ValueError('Shift 组合键只接受不重复的 W/A/S/D/Space/Ctrl')
        result.append(SprintInterval(float(start), float(duration), tuple(k for k in SPRINT_KEYS if k in keys)))
    return tuple(result)


def validate_route(data, world_map=None):
    def fail(message, code, explanation, **context):
        raise RouteError(message, issues=[{'code': code, 'message': explanation, **context}])
    if not isinstance(data, dict):
        fail('Route must be an object', 'route_type', '航线必须是对象。')
    try:
        identity = _text(data.get('id'), True)
    except RouteError:
        fail('航线名称或 ID 无效', 'route_id', '航线ID无效。', field='id')
    try:
        name = _text(data.get('name', ''))
    except RouteError:
        fail('航线名称或 ID 无效', 'route_name', '航线名称须为160字以内的文本。', field='name')
    try:
        folder = normalize_folder_name(data.get('folder', ''), allow_empty=True)
    except RouteError as exc:
        fail(str(exc), 'route_folder', str(exc), field='folder')
    follow_mode = data.get('follow_mode')
    if 'follow_mode' in data and follow_mode != 'recorded_path':
        fail('未知的跟随方式', 'follow_mode', '手飞录制航线可设为 recorded_path；普通航线请省略此字段。', field='follow_mode')
    points = data.get('waypoints')
    if not isinstance(points, list) or not 2 <= len(points) <= 2048:
        fail('Route requires 2–2048 waypoints', 'waypoint_count', '航线需要2～2048个航点。', field='waypoints')
    track = None
    if 'input_track' in data:
        try:
            track = validate_input_track(data['input_track'])
        except ValueError as exc:
            fail(str(exc), 'input_track', str(exc), field='input_track')
    actions_version = data.get('actions_version')
    if 'actions_version' in data and (type(actions_version) is not int or actions_version != 1):
        fail('未知动作版本。', 'actions_version', '仅支持动作版本1。', field='actions_version')
    if track is not None and actions_version is not None:
        fail('录制动作由原输入轨或派生进度调度。', 'track_action_conflict', '录制不能叠加普通到点动作。')
    sample_times = {s['t'] for s in track['samples']} if track is not None else set()
    previous_t = -1
    result, ids = [], set()
    action_ids, remaining_actions = set(), MAX_ACTIONS
    remaining_intervals = MAX_SPRINT_INTERVALS
    for index, p in enumerate(points):
        context = {'waypoint_index': index}
        if not isinstance(p, dict):
            fail('Invalid waypoint', 'waypoint_type', f'第{index+1}个航点必须是对象。', **context)
        try:
            pid = _text(p.get('id'), True)
        except RouteError:
            fail('航线名称或 ID 无效', 'waypoint_id', f'第{index+1}个航点的ID无效。', field='id', **context)
        context['waypoint_id'] = pid
        if pid in ids:
            fail('Duplicate waypoint ID', 'duplicate_waypoint_id', f'第{index+1}个航点的ID与前面的航点重复。', field='id', **context)
        ids.add(pid)
        for key in ('x', 'y'):
            if isinstance(p.get(key), bool) or not isinstance(p.get(key), (int, float)) or not -1e12 <= p[key] <= 1e12 or not math.isfinite(p[key]):
                fail('Coordinates must be finite numbers', 'coordinate_range', f'第{index+1}个航点的{key.upper()}须为绝对值不超过10¹²的有限数。', field=key, **context)
        must_reach = p.get('must_reach', False)
        if must_reach is None:
            must_reach = False
        if not isinstance(must_reach, bool):
            fail('must_reach must be a boolean', 'must_reach_type', f'第{index+1}个航点的必达标记须为布尔值。', field='must_reach', **context)
        altitude_seconds = p.get('altitude_seconds', 0.0)
        if (isinstance(altitude_seconds, bool) or not isinstance(altitude_seconds, (int, float))
                or not -15 <= altitude_seconds <= 15 or not math.isfinite(altitude_seconds)):
            fail('altitude_seconds must be a finite number in [-15, 15] seconds (not boolean)', 'altitude_range', f'第{index+1}个航点的升降秒数须在−15～15之间。', field='altitude_seconds', **context)
        altitude_mode = p.get('altitude_mode')
        if 'altitude_mode' in p and altitude_mode not in ('stop', 'smooth'):
            fail('altitude_mode must be stop or smooth', 'altitude_mode_value',
                 f'第{index+1}个航点的升降方式须为 stop 或 smooth；自动方式请省略该字段。',
                 field='altitude_mode', **context)
        ground_arrival = p.get('ground_arrival', False)
        if ground_arrival is None:
            ground_arrival = False
        if not isinstance(ground_arrival, bool):
            fail('ground_arrival must be a boolean', 'ground_arrival_type', f'第{index+1}个航点的到达方式标记须为布尔值。', field='ground_arrival', **context)
        if index == 0 and ground_arrival:
            # 首点为传送起点没有入段，自动归零避免巡航落地后触发非法陆行报错
            ground_arrival = False
        landing_seconds = p.get('landing_seconds', 0.0)
        if landing_seconds is None:
            landing_seconds = 0.0
        if (isinstance(landing_seconds, bool) or not isinstance(landing_seconds, (int, float))
                or not math.isfinite(landing_seconds) or not 0 <= landing_seconds <= LANDING_SECONDS_MAX):
            fail(f'landing_seconds must be a finite number in [0, {LANDING_SECONDS_MAX:g}] seconds',
                 'landing_range', f'第{index+1}个航点的落地等待须在0～{LANDING_SECONDS_MAX:g}秒之间。',
                 field='landing_seconds', **context)
        try:
            point_name = _text(p.get('name', ''))
        except RouteError:
            fail('航线名称或 ID 无效', 'waypoint_name', f'第{index+1}个航点的名称须为160字以内的文本。', field='name', **context)
        try:
            intervals = _sprint_intervals(p['sprint_intervals'], remaining_intervals) if 'sprint_intervals' in p else ()
        except ValueError as exc:
            fail(str(exc), 'sprint_intervals', str(exc), field='sprint_intervals', **context)
        remaining_intervals -= len(intervals)
        gap = p.get('recording_gap_before', False)
        if type(gap) is not bool:
            fail('录制缺口标记须为布尔值', 'recording_gap_before', '录制缺口标记须为布尔值。', field='recording_gap_before', **context)
        ref = None
        if 'departure_ref' in p:
            raw = p['departure_ref']
            if (index != 0 or must_reach or ground_arrival or gap or not isinstance(raw, dict)
                    or set(raw) != {'map_id', 'kind', 'x', 'y'} or raw['kind'] not in ('teleport', 'boss')
                    or not isinstance(raw['map_id'], str) or not 0 < len(raw['map_id']) <= 160
                    or any(type(raw[k]) not in (int, float) or raw[k] != p[k] for k in ('x', 'y'))):
                fail('传送出发点引用无效', 'departure_ref', '出发点须为首点、非必达，其坐标须与本图 TP / Boss 引用完全一致。', field='departure_ref', **context)
            ref = DepartureRef(**raw)
            if world_map is not None and ref.resolve(world_map) is None:
                fail('未找到唯一的本图目录点', 'departure_catalog', '出发点与当前地图的 TP / Boss 目录不符。', field='departure_ref', **context)
        track_t = p.get('track_t')
        if 'track_t' in p:
            if (ref is not None or track is None or not track_number(track_t, 0, track['duration'])
                    or track_t <= previous_t or track_t not in sample_times):
                fail('航点时间必须按顺序引用原始样本，传送标记不占时间。', 'track_t', '无效的原始样本时间。', field='track_t', **context)
            previous_t = track_t
        actions = ()
        if 'actions' in p:
            if actions_version != 1:
                fail('动作列表需要明确版本。', 'actions_version', '请声明动作版本1。', field='actions', **context)
            try:
                actions = validate_actions(p['actions'], action_ids, remaining_actions)
            except ValueError as exc:
                fail(str(exc), 'route_actions', str(exc), field='actions', **context)
            remaining_actions -= len(actions)
        if actions_version is not None and (altitude_seconds or landing_seconds or altitude_mode is not None):
            fail('独立动作不能与旧升降／落地字段重复。', 'legacy_action_conflict', '独立动作线路请清空旧动作字段。', **context)
        if track is not None and (altitude_seconds or landing_seconds or intervals or altitude_mode is not None or actions):
            fail('输入轨已是动作来源，不能再叠加航点升降、落地等待或冲刺动作。', 'track_action_conflict', '动作来源冲突。', **context)
        gather_seconds = p.get('gather_seconds', 0.0)
        if gather_seconds is None:
            gather_seconds = 0.0
        if (isinstance(gather_seconds, bool) or not isinstance(gather_seconds, (int, float))
                or not math.isfinite(gather_seconds) or not 0 <= gather_seconds <= GATHER_SECONDS_MAX):
            fail(f'gather_seconds must be a finite number in [0, {GATHER_SECONDS_MAX:g}] seconds',
                 'gather_range', f'第{index+1}个航点的采集时长须在0～{GATHER_SECONDS_MAX:g}秒之间。',
                 field='gather_seconds', **context)
        gather_item = p.get('gather_item', '') or ''
        if not isinstance(gather_item, str) or len(gather_item.strip()) > 80:
            fail('gather_item must be a string up to 80 chars', 'gather_item',
                 f'第{index+1}个航点的采集物名称须为80字以内文本。', field='gather_item', **context)
        gather_item = gather_item.strip() if gather_seconds > 0 else ''
        farm_seconds = p.get('farm_seconds', 0.0)
        if farm_seconds is None:
            farm_seconds = 0.0
        if (isinstance(farm_seconds, bool) or not isinstance(farm_seconds, (int, float))
                or not math.isfinite(farm_seconds) or not 0 <= farm_seconds <= FARM_SECONDS_MAX):
            fail(f'farm_seconds must be a finite number in [0, {FARM_SECONDS_MAX:g}] seconds',
                 'farm_seconds', f'第{index+1}个航点的刷怪时长须在 0~{FARM_SECONDS_MAX:g} 秒之间。',
                 field='farm_seconds', **context)
        farm_mode = str(p.get('farm_mode', '') or '').strip().lower()
        if farm_seconds > 0:
            if not farm_mode:
                farm_mode = 'orbit'
            elif farm_mode not in FARM_MODES:
                fail('farm_mode must be orbit or spot', 'farm_mode',
                     f'第{index+1}个航点的刷怪模式仅支持 orbit（转圈）或 spot（定点）。',
                     field='farm_mode', **context)
        else:
            farm_mode = ''
        raw_farm_actions = p.get('farm_actions')
        farm_actions: tuple[str, ...] = ()
        if farm_seconds > 0 and raw_farm_actions is not None:
            if not isinstance(raw_farm_actions, list) or len(raw_farm_actions) > 24:
                fail('farm_actions must be a list of up to 24 actions', 'farm_actions',
                     f'第{index+1}个航点的战斗动作列表最多 24 步。', field='farm_actions', **context)
            cleaned_actions = []
            for tok in raw_farm_actions:
                val = str(tok or '').strip().lower()
                if val not in FARM_ACTION_TOKENS:
                    fail(f'unsupported farm action: {tok}', 'farm_actions',
                         f'第{index+1}个航点包含不支持的战斗动作：{tok}。', field='farm_actions', **context)
                cleaned_actions.append(val)
            farm_actions = tuple(cleaned_actions)
        farm_target = p.get('farm_target', '') or ''
        if not isinstance(farm_target, str) or len(farm_target.strip()) > 80:
            fail('farm_target must be a string up to 80 chars', 'farm_target',
                 f'第{index+1}个航点的刷怪目标名称须为80字以内文本。', field='farm_target', **context)
        farm_target = farm_target.strip() if farm_seconds > 0 else ''
        farm_fence_radius_m = p.get('farm_fence_radius_m', 0.0)
        if farm_fence_radius_m is None or isinstance(farm_fence_radius_m, bool) or not isinstance(farm_fence_radius_m, (int, float)) or not math.isfinite(farm_fence_radius_m):
            farm_fence_radius_m = 0.0
        farm_fence_radius_m = round(max(10.0, min(120.0, float(farm_fence_radius_m))), 1) if farm_fence_radius_m > 0 else 0.0
        farm_idle_leave_s = p.get('farm_idle_leave_s', 0.0)
        if farm_idle_leave_s is None or isinstance(farm_idle_leave_s, bool) or not isinstance(farm_idle_leave_s, (int, float)) or not math.isfinite(farm_idle_leave_s):
            farm_idle_leave_s = 0.0
        farm_idle_leave_s = round(max(3.0, min(60.0, float(farm_idle_leave_s))), 1) if farm_idle_leave_s > 0 else 0.0
        def _clean_poly(raw_poly, max_pts=64):
            if not isinstance(raw_poly, (list, tuple)):
                return ()
            cleaned = []
            for pt in raw_poly[:max_pts]:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    px, py = pt[0], pt[1]
                elif isinstance(pt, dict):
                    px, py = pt.get('x'), pt.get('y')
                else:
                    continue
                if isinstance(px, bool) or isinstance(py, bool):
                    continue
                if isinstance(px, (int, float)) and isinstance(py, (int, float)) and math.isfinite(px) and math.isfinite(py):
                    cleaned.append((round(float(px), 2), round(float(py), 2)))
            return tuple(cleaned)
        soft_fence = _clean_poly(p.get('soft_fence'), max_pts=64)
        if len(soft_fence) < 3:
            soft_fence = ()
        patrol_loop = _clean_poly(p.get('patrol_loop'), max_pts=48)
        if len(patrol_loop) < 2:
            patrol_loop = ()
        raw_repeats = p.get('patrol_loop_repeats', 1)
        if isinstance(raw_repeats, bool) or not isinstance(raw_repeats, (int, float)) or not math.isfinite(raw_repeats):
            patrol_loop_repeats = 1
        else:
            patrol_loop_repeats = max(0, min(10, int(round(float(raw_repeats)))))
        realtime_astar = bool(p.get('realtime_astar', False))
        raw_bck = p.get('boss_camp_kills')
        boss_camp_kills = (
            max(1, min(20, int(round(float(raw_bck)))))
            if (raw_bck is not None and not isinstance(raw_bck, bool)
                and isinstance(raw_bck, (int, float)) and math.isfinite(raw_bck))
            else None
        )
        raw_brsp = p.get('boss_respawn_s')
        boss_respawn_s = (
            round(max(5.0, min(600.0, float(raw_brsp))), 1)
            if (raw_brsp is not None and not isinstance(raw_brsp, bool)
                and isinstance(raw_brsp, (int, float)) and math.isfinite(raw_brsp))
            else None
        )
        raw_bdl = p.get('boss_daily_limit')
        boss_daily_limit = (
            max(0, min(50, int(round(float(raw_bdl)))))
            if (raw_bdl is not None and not isinstance(raw_bdl, bool)
                and isinstance(raw_bdl, (int, float)) and math.isfinite(raw_bdl))
            else None
        )
        raw_bzm = p.get('boss_zone_mode')
        boss_zone_mode = (
            str(raw_bzm).strip().lower()
            if isinstance(raw_bzm, str) and str(raw_bzm).strip().lower() in ('boss', 'normal')
            else None
        )
        result.append(RouteWaypoint(pid, float(p['x']), float(p['y']), point_name, must_reach, float(altitude_seconds),
                                    ground_arrival, float(landing_seconds), altitude_mode, intervals, ref, gap, track_t,
                                    actions, float(gather_seconds), gather_item,
                                    float(farm_seconds), farm_mode, farm_actions, farm_target,
                                    float(farm_fence_radius_m), float(farm_idle_leave_s),
                                    soft_fence, patrol_loop, patrol_loop_repeats, realtime_astar,
                                    boss_camp_kills, boss_respawn_s, boss_daily_limit, boss_zone_mode))
    mode, digest = data.get('departure_input'), data.get('departure_input_digest')
    if 'departure_input' in data or 'departure_input_digest' in data:
        from src.map.input_origin import departure_digest
        try:
            if mode != 'ground_space_confirmed' or type(digest) is not str or digest != departure_digest(data):
                raise ValueError('输入轨或传送点的地面起飞确认已失效，请重新确认。')
        except ValueError as exc:
            fail(str(exc), 'departure_input', str(exc), field='departure_input')
    edit = None
    if 'recorded_edit' in data:
        from src.map.recorded_route_edit import canonical_edit
        try:
            edit = canonical_edit(track, points, data['recorded_edit'])
        except ValueError as exc:
            fail(str(exc), 'recorded_edit', str(exc), field='recorded_edit')
    vertical = None
    if 'recorded_vertical' in data:
        from src.map.recorded_vertical import canonical_vertical
        try:
            vertical = canonical_vertical(track, data['recorded_vertical'])
        except ValueError as exc:
            fail(str(exc), 'recorded_vertical', str(exc), field='recorded_vertical')
    macro_track = None
    if 'macro_track' in data and data['macro_track'] is not None:
        raw_macro = data['macro_track']
        if not isinstance(raw_macro, dict) or not isinstance(raw_macro.get('events'), list):
            fail('按键宏数据格式无效', 'macro_track', '按键宏必须包含有效的事件列表。', field='macro_track')
        macro_track = deepcopy(raw_macro)
    farm_profile = None
    if 'farm_profile' in data and data['farm_profile'] is not None:
        raw_fp = data['farm_profile']
        if not isinstance(raw_fp, dict):
            fail('刷怪线路配置必须是对象', 'farm_profile', '刷怪线路配置格式无效。', field='farm_profile')
        purpose = str(raw_fp.get('purpose', 'shiny') or 'shiny').strip().lower()
        if purpose not in ('shiny', 'farm'):
            fail('刷怪用途模式无效', 'farm_profile', 'purpose 必须为 shiny 或 farm。', field='farm_profile')
        loop_mode = 'once'
        loop_value = raw_fp.get('loop_value', 10)
        if isinstance(loop_value, bool) or not isinstance(loop_value, (int, float)) or not math.isfinite(loop_value) or loop_value < 1 or loop_value > 1440:
            loop_value = 10
        roam_shape = str(raw_fp.get('roam_shape', 'zone') or 'zone').strip().lower()
        if roam_shape not in ('zone', 'loop'):
            fail('游走形态无效', 'farm_profile', 'roam_shape 必须为 zone 或 loop。', field='farm_profile')
        fence_radius_m = raw_fp.get('fence_radius_m', 25.0)
        if isinstance(fence_radius_m, bool) or not isinstance(fence_radius_m, (int, float)) or not math.isfinite(fence_radius_m):
            fence_radius_m = 25.0
        fence_radius_m = max(10.0, min(120.0, float(fence_radius_m)))
        raw_acts = raw_fp.get('actions')
        acts = []
        if isinstance(raw_acts, list):
            for tok in raw_acts[:48]:
                t = str(tok).strip().lower()
                if t in FARM_ACTIONS:
                    acts.append(t)
                elif t.startswith('wait:'):
                    try:
                        wv = float(t[5:])
                        if math.isfinite(wv) and 0.05 <= wv <= 10.0:
                            acts.append(f'wait:{round(wv, 2):g}')
                    except ValueError:
                        pass
        if not acts:
            acts = ['e', 'r', 'lmb', 'lmb', 'lmb']
        target_name = str(raw_fp.get('target_name', '') or '').strip()[:80]
        refresh_interval_s = raw_fp.get('refresh_interval_s', 15.0)
        if isinstance(refresh_interval_s, bool) or not isinstance(refresh_interval_s, (int, float)) or not math.isfinite(refresh_interval_s):
            refresh_interval_s = 15.0
        refresh_interval_s = max(0.0, min(180.0, float(refresh_interval_s)))
        raw_rkeys = raw_fp.get('refresh_keys')
        rkeys = [str(k).strip() for k in raw_rkeys if str(k).strip() in ('1', '2', '3')] if isinstance(raw_rkeys, list) else ['1', '2', '3']
        if not rkeys:
            rkeys = ['1', '2', '3']
        suspected_action = str(raw_fp.get('suspected_action', 'pause') or 'pause').strip().lower()
        if suspected_action not in ('pause', 'notify_continue'):
            suspected_action = 'pause'
        rotation_name = str(raw_fp.get('rotation_name', '') or '').strip()[:60]
        raw_roles = raw_fp.get('char_roles')
        char_roles = {}
        if isinstance(raw_roles, dict):
            for ck in ('1', '2', '3'):
                val = str(raw_roles.get(ck, '') or '').strip()[:24]
                if val:
                    char_roles[ck] = val
        raw_cds = raw_fp.get('skill_cooldowns')
        skill_cooldowns = {}
        if isinstance(raw_cds, dict):
            for ck in ('1', '2', '3'):
                sub = raw_cds.get(ck)
                if isinstance(sub, dict):
                    cleaned_sub = {}
                    for sk in ('q', 'e', 'r'):
                        v = sub.get(sk)
                        if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and 0 < v <= 120:
                            cleaned_sub[sk] = round(float(v), 1)
                    if cleaned_sub:
                        skill_cooldowns[ck] = cleaned_sub
        raw_sm_chars = raw_fp.get('smart_mash_chars')
        sm_chars = [int(c) for c in raw_sm_chars if str(c).strip() in ('1', '2', '3')] if isinstance(raw_sm_chars, list) else [1, 2, 3]
        sm_chars = sorted(set(sm_chars)) or [1]
        sm_main_char = raw_fp.get('smart_mash_main_char', 1)
        if isinstance(sm_main_char, bool) or str(sm_main_char).strip() not in ('1', '2', '3'):
            sm_main_char = 1
        else:
            sm_main_char = int(str(sm_main_char).strip())
        sm_main_s = raw_fp.get('smart_mash_main_s', 24.0)
        if isinstance(sm_main_s, bool) or not isinstance(sm_main_s, (int, float)) or not math.isfinite(sm_main_s):
            sm_main_s = 24.0
        sm_main_s = max(2.0, min(180.0, float(sm_main_s)))
        sm_sub_s = raw_fp.get('smart_mash_sub_s', 6.0)
        if isinstance(sm_sub_s, bool) or not isinstance(sm_sub_s, (int, float)) or not math.isfinite(sm_sub_s):
            sm_sub_s = 6.0
        sm_sub_s = max(1.0, min(120.0, float(sm_sub_s)))
        step_interval_ms = raw_fp.get('step_interval_ms', 140)
        if isinstance(step_interval_ms, bool) or not isinstance(step_interval_ms, (int, float)) or not math.isfinite(step_interval_ms):
            step_interval_ms = 140
        step_interval_ms = int(round(max(40, min(1000, float(step_interval_ms)))))
        lmb_hold_s = raw_fp.get('lmb_hold_s', 0.65)
        if isinstance(lmb_hold_s, bool) or not isinstance(lmb_hold_s, (int, float)) or not math.isfinite(lmb_hold_s):
            lmb_hold_s = 0.65
        lmb_hold_s = round(max(0.15, min(3.0, float(lmb_hold_s))), 2)
        raw_ranged = raw_fp.get('ranged_pull_char', 0)
        if isinstance(raw_ranged, bool) or str(raw_ranged).strip() not in ('1', '2', '3'):
            ranged_pull_char = 0
        else:
            ranged_pull_char = int(str(raw_ranged).strip())
        raw_ranged_next = raw_fp.get('ranged_pull_next_char', 0)
        if isinstance(raw_ranged_next, bool) or str(raw_ranged_next).strip() not in ('1', '2', '3'):
            ranged_pull_next_char = 0
        else:
            ranged_pull_next_char = int(str(raw_ranged_next).strip())
        raw_sm_combo_char = raw_fp.get('smart_mash_combo_char', 0)
        if isinstance(raw_sm_combo_char, bool) or str(raw_sm_combo_char).strip() not in ('1', '2', '3'):
            sm_combo_char = 0
        else:
            sm_combo_char = int(str(raw_sm_combo_char).strip())
        raw_sm_combo = raw_fp.get('smart_mash_combo')
        sm_combo = []
        if isinstance(raw_sm_combo, list):
            for t in raw_sm_combo:
                st = str(t).strip().lower()
                if st in ('lmb', 'lmb_hold', 'wait05', 'wait1'):
                    sm_combo.append(st)
                elif st.startswith('wait:'):
                    try:
                        wv = float(st[5:])
                        if math.isfinite(wv) and 0.05 <= wv <= 10.0:
                            sm_combo.append(f'wait:{round(wv, 2):g}')
                    except ValueError:
                        pass
                if len(sm_combo) >= 24:
                    break
        sm_r_after_s = raw_fp.get('smart_mash_r_after_s', 4.5)
        if isinstance(sm_r_after_s, bool) or not isinstance(sm_r_after_s, (int, float)) or not math.isfinite(sm_r_after_s):
            sm_r_after_s = 4.5
        sm_r_after_s = round(max(0.0, min(10.0, float(sm_r_after_s))), 2)
        sm_e_after_s = raw_fp.get('smart_mash_e_after_s', 2.5)
        if isinstance(sm_e_after_s, bool) or not isinstance(sm_e_after_s, (int, float)) or not math.isfinite(sm_e_after_s):
            sm_e_after_s = 2.5
        sm_e_after_s = round(max(0.0, min(10.0, float(sm_e_after_s))), 2)
        farm_profile = {
            'purpose': 'shiny',
            'loop_mode': loop_mode,
            'loop_value': int(round(loop_value)),
            'roam_shape': roam_shape,
            'fence_radius_m': round(fence_radius_m, 1),
            'actions': acts,
            'target_name': target_name,
            'scan_switch_enabled': bool(raw_fp.get('scan_switch_enabled', True)),
            'refresh_interval_s': round(refresh_interval_s, 1),
            'refresh_keys': rkeys,
            'suspected_action': suspected_action,
            'use_q': bool(raw_fp.get('use_q', True)),
            'use_e': bool(raw_fp.get('use_e', True)),
            'use_r': bool(raw_fp.get('use_r', True)),
            'auto_ult_switch': bool(raw_fp.get('auto_ult_switch', False)),
            'low_hp_switch': bool(raw_fp.get('low_hp_switch', False)),
            'death_retry_count': (
                max(0, min(2, int(raw_fp.get('death_retry_count', 0))))
                if not isinstance(raw_fp.get('death_retry_count', 0), bool)
                and isinstance(raw_fp.get('death_retry_count', 0), (int, float))
                and math.isfinite(raw_fp.get('death_retry_count', 0))
                else 0
            ),
            'auto_f_break': bool(raw_fp.get('auto_f_break', True)),
            'ranged_pull_char': ranged_pull_char,
            'ranged_pull_next_char': ranged_pull_next_char,
            'smart_mash': bool(raw_fp.get('smart_mash', False)),
            'smart_mash_chars': sm_chars,
            'smart_mash_main_char': sm_main_char,
            'smart_mash_main_s': round(sm_main_s, 1),
            'smart_mash_sub_s': round(sm_sub_s, 1),
            'smart_mash_combo_char': sm_combo_char,
            'smart_mash_combo': sm_combo,
            'smart_mash_r_after_s': sm_r_after_s,
            'smart_mash_e_after_s': sm_e_after_s,
            'step_interval_ms': step_interval_ms,
            'lmb_hold_s': lmb_hold_s,
            **({'rotation_name': rotation_name} if rotation_name else {}),
            **({'char_roles': char_roles} if char_roles else {}),
            **({'skill_cooldowns': skill_cooldowns} if skill_cooldowns else {}),
            **({'use_astar': True} if bool(raw_fp.get('use_astar', False)) else {}),
            **({'v89_mode': str(raw_fp['v89_mode']).strip().lower()}
               if str(raw_fp.get('v89_mode') or '').strip().lower() in ('no_mesh_recorded', 'mesh_astar') else {}),
            **({'v89_anchors': [
                {
                    'id': str(a.get('id') or f'anc-{idx + 1}')[:48],
                    'kind': str(a.get('kind') or 'jump')[:24],
                    'x': round(float(a.get('x', 0.0)), 2),
                    'y': round(float(a.get('y', 0.0)), 2),
                    'trigger_radius_m': round(max(1.0, min(10.0, float(a.get('trigger_radius_m', 2.8) or 2.8))), 2),
                    'hold_s': round(max(0.05, min(1.0, float(a.get('hold_s', 0.18) or 0.18))), 3),
                }
                for idx, a in enumerate((raw_fp.get('v89_anchors') or [])[:64])
                if isinstance(a, dict)
            ]} if isinstance(raw_fp.get('v89_anchors'), list) and len(raw_fp.get('v89_anchors') or []) > 0 else {}),
            **({'hard_fences': [
                {
                    'id': str(hf.get('id') or f'hf-{idx + 1}')[:48],
                    'name': str(hf.get('name') or f'硬围栏 {idx + 1}')[:40],
                    **({'source': str(hf['source'])[:16]} if hf.get('source') else {}),
                    'points': [
                        [round(float(pt[0]), 2), round(float(pt[1]), 2)]
                        for pt in (hf.get('points') or [])[:64]
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2
                        and not isinstance(pt[0], bool) and not isinstance(pt[1], bool)
                        and isinstance(pt[0], (int, float)) and isinstance(pt[1], (int, float))
                        and math.isfinite(pt[0]) and math.isfinite(pt[1])
                    ],
                }
                for idx, hf in enumerate((raw_fp.get('hard_fences') or [])[:64])
                if isinstance(hf, dict) and isinstance(hf.get('points'), list) and len(hf.get('points') or []) >= 3
            ]} if isinstance(raw_fp.get('hard_fences'), list) and len(raw_fp.get('hard_fences') or []) > 0 else {}),
            **({'patrol_loop_inset': round(max(0.10, min(0.80, float(raw_fp['patrol_loop_inset']))), 2)}
               if not isinstance(raw_fp.get('patrol_loop_inset'), bool)
               and isinstance(raw_fp.get('patrol_loop_inset'), (int, float))
               and math.isfinite(raw_fp.get('patrol_loop_inset')) else {}),
            **({'patrol_loop_repeats': max(0, min(10, int(round(float(raw_fp['patrol_loop_repeats'])))))}
               if not isinstance(raw_fp.get('patrol_loop_repeats'), bool)
               and isinstance(raw_fp.get('patrol_loop_repeats'), (int, float))
               and math.isfinite(raw_fp.get('patrol_loop_repeats')) else {}),
            **({'realtime_astar': bool(raw_fp['realtime_astar'])} if 'realtime_astar' in raw_fp else {}),
            **({'target_species': [str(s).strip()[:40] for s in (raw_fp.get('target_species') or [])[:32] if str(s).strip()]}
               if isinstance(raw_fp.get('target_species'), list) and len(raw_fp.get('target_species') or []) > 0 else {}),
        }
    raw_updatetime = data.get('updatetime')
    updatetime = None
    if isinstance(raw_updatetime, str) and raw_updatetime.strip():
        updatetime = raw_updatetime.strip()[:64]
    elif isinstance(raw_updatetime, (int, float)) and not isinstance(raw_updatetime, bool) and math.isfinite(float(raw_updatetime)) and float(raw_updatetime) > 0:
        updatetime = datetime.fromtimestamp(float(raw_updatetime)).astimezone().replace(microsecond=0).isoformat()
    route = PatrolRoute(identity, name, tuple(result), follow_mode, track, mode, digest,
                        actions_version, edit, vertical, macro_track, farm_profile, folder, updatetime)
    if len(json.dumps(route.to_dict(), ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > MAX_ROUTE_DOCUMENT_BYTES:
        fail('航线 JSON 超过 4 MiB。', 'route_size', '请按原始分段导出，不会截断输入轨。')
    if world_map is not None:
        for index, (a, b) in enumerate(zip(route.positions, route.positions[1:])):
            if not segment_allowed(a, b, world_map):
                fail('路线越过地图边界或禁区；请增加绕行航点', 'segment_outside', f'第{index+1}段（航点{index+1}到{index+2}）越过边界或禁区。',
                     segment_index=index, waypoint_index=index+1, waypoint_id=result[index+1].waypoint_id,
                     start_waypoint_id=result[index].waypoint_id, end_waypoint_id=result[index+1].waypoint_id)
    return route


def parse_route_document(data, map_id, world_map=None):
    """校验版本化航线文档或裸航线，只生成导入草稿。"""
    if not isinstance(data, dict):
        raise RouteError('路线 JSON 必须是对象。')
    raw = data
    if 'schema_version' in data or 'route' in data:
        if type(data.get('schema_version')) is not int or data['schema_version'] not in (1, 2, 3):
            raise RouteError('仅支持 schema_version 1、2 或 3。')
        if isinstance(data.get('route'), dict):
            has_vertical = 'recorded_vertical' in data['route']
            if has_vertical and data['schema_version'] < 3:
                raise RouteError('录制升降编辑需要 schema_version 3。')
            if not has_vertical and data['schema_version'] == 3:
                raise RouteError('schema_version 3 文档缺少录制升降编辑。')
        if data['schema_version'] == 1 and isinstance(data.get('route'), dict) and any(
                key in data['route'] for key in ('actions_version', 'recorded_edit')):
            raise RouteError('独立动作和派生录制需要 schema_version 2。')
        if data.get('map_id') != map_id:
            raise RouteError('map_id 必须与当前地图相同。')
        raw = data.get('route')
    if not isinstance(raw, dict):
        raise RouteError('route 必须是航线对象。')
    # 旧版导入允许这些可选字段为 null；只规范化副本，不改调用方数据。
    normalized = dict(raw)
    if normalized.get('name') is None:
        normalized['name'] = ''
    if normalized.get('folder') is None:
        normalized['folder'] = ''
    if not normalized.get('folder') and isinstance(data.get('folder'), str) and data.get('folder').strip():
        normalized['folder'] = data.get('folder').strip()
    if isinstance(raw.get('waypoints'), list):
        normalized['waypoints'] = []
        for point in raw['waypoints']:
            if isinstance(point, dict):
                point = dict(point)
                for key, default in (('name', ''), ('must_reach', False),
                                     ('altitude_seconds', 0.0), ('ground_arrival', False),
                                     ('landing_seconds', 0.0)):
                    if point.get(key) is None:
                        point[key] = default
            normalized['waypoints'].append(point)
    return validate_route(normalized, world_map).to_dict()


def _route_source(path):
    """用户库优先；全新目录只读回退基线，不创建或覆盖用户文件。"""
    if path.exists():
        return path
    local = path.with_name('patrol_routes_baseline.json')
    if local.is_file():
        return local
    if getattr(sys, 'frozen', False):
        bundled = Path(sys._MEIPASS) / 'special_kibo_outputs/patrol_routes_baseline.json'
        if bundled.is_file():
            return bundled
    return path


def _read(path):
    path = _route_source(path)
    if not path.exists():
        return {'schema_version': 1, 'maps': {}}
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            raise RouteError('航线库文件过大')
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or type(data.get('schema_version')) is not int or data.get('schema_version') != 1 or not isinstance(data.get('maps'), dict):
            raise RouteError('不支持的航线数据结构')
        for key, state in data['maps'].items():
            if not isinstance(key, str) or not isinstance(state, dict) or not isinstance(state.get('routes'), dict):
                raise RouteError('地图航线状态无效')
            for rid, raw in state['routes'].items():
                if validate_route(raw).route_id != rid:
                    raise RouteError('航线 ID 与记录不一致')
            active = state.get('active_route_id')
            if active is not None and active not in state['routes']:
                raise RouteError('当前激活的航线不存在')
            raw_folders = state.get('folders')
            if raw_folders is not None:
                if not isinstance(raw_folders, list):
                    raise RouteError('航线文件夹列表无效')
                for fname in raw_folders:
                    normalize_folder_name(fname, allow_empty=False)
        return data
    except (OSError, ValueError, TypeError) as exc:
        raise RouteError(f'无法读取航线库：{exc}') from exc


def _write(path, data):
    _LISTED.clear()
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    if len(payload.encode('utf-8')) > 16 * 1024 * 1024:
        raise RouteError('航线库文件过大')
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
            name = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def list_routes(world_map, path=None):
    target = Path(path or DEFAULT_PATH)
    with _LOCK:
        source = _route_source(target)
        try:
            stat = source.stat()
            version = (str(source.absolute()), stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino)
        except FileNotFoundError:
            version = None
        key = (str(target.absolute()), id(world_map))
        cached = _LISTED.get(key)
        if cached is not None and cached[0] == version and cached[1] is world_map:
            return deepcopy(cached[2])
        state = _read(target)['maps'].get(map_identity(world_map), {})
        routes_out = [
            {**validate_route(raw, world_map).to_dict(),
             'is_default': raw.get('id') in DEFAULT_ROUTE_IDS}
            for raw in state.get('routes', {}).values()
        ]
        folders_out: list[str] = []
        seen_folders: set[str] = set()
        for fname in state.get('folders') or ():
            clean = normalize_folder_name(fname, allow_empty=True)
            if clean and clean not in seen_folders:
                seen_folders.add(clean)
                folders_out.append(clean)
        for item in routes_out:
            clean = item.get('folder') or ''
            if clean and clean not in seen_folders:
                seen_folders.add(clean)
                folders_out.append(clean)
        result = {
            'active_route_id': state.get('active_route_id'),
            'folders': folders_out,
            'routes': routes_out,
        }
        if len(_LISTED) >= 16:
            _LISTED.clear()
        _LISTED[key] = (version, world_map, result)  # 持有地图对象，防止 id 复用
        return deepcopy(result)


def load_active_route(world_map, path=None):
    state = list_routes(world_map, path)
    return next((validate_route(r, world_map) for r in state['routes'] if r['id'] == state['active_route_id']), None)


def save_route(world_map, route, *, activate=True, path=None):
    parsed = validate_route(route, world_map)
    target = Path(path or DEFAULT_PATH)
    with _LOCK:
        data = _read(target)
        state = data['maps'].setdefault(map_identity(world_map), {'active_route_id': None, 'routes': {}})
        existing = state['routes'].get(parsed.route_id)
        if existing is not None and 'input_track' in existing and parsed.input_track != existing['input_track']:
            raise RouteError('原始输入轨不可改写；请保留原轨，通过派生编辑修改执行路径，或另存为新航线。')
        if parsed.route_id not in state['routes'] and len(state['routes']) >= MAX_ROUTES_PER_MAP:
            raise RouteError(f'每张地图最多 {MAX_ROUTES_PER_MAP} 条航线')
        now_iso = datetime.now().astimezone().replace(microsecond=0).isoformat()
        parsed = replace(parsed, updatetime=now_iso)
        state['routes'][parsed.route_id] = parsed.to_dict()
        if parsed.folder:
            folders = list(state.get('folders') or ())
            if parsed.folder not in folders:
                if len(folders) >= MAX_FOLDERS_PER_MAP:
                    raise RouteError(f'每张地图最多 {MAX_FOLDERS_PER_MAP} 个文件夹')
                folders.append(parsed.folder)
                state['folders'] = folders
        if activate:
            state['active_route_id'] = parsed.route_id
        _write(target, data)
    return parsed


def set_routes_folder(world_map, route_ids, folder, path=None):
    """批量修改指定航线所属文件夹（空串表示移回默认/未分组）；不触碰原始输入轨。"""
    clean_folder = normalize_folder_name(folder, allow_empty=True)
    if not isinstance(route_ids, (list, tuple)) or not route_ids:
        raise RouteError('请至少选择一条航线')
    ids = [str(rid or '').strip() for rid in route_ids if str(rid or '').strip()]
    if not ids:
        raise RouteError('航线 ID 无效')
    target = Path(path or DEFAULT_PATH)
    with _LOCK:
        data = _read(target)
        state = data['maps'].setdefault(map_identity(world_map), {'active_route_id': None, 'routes': {}})
        for rid in ids:
            if rid not in state['routes']:
                raise RouteError(f'未知的航线 ID：{rid}')
        if clean_folder:
            folders = list(state.get('folders') or ())
            if clean_folder not in folders:
                if len(folders) >= MAX_FOLDERS_PER_MAP:
                    raise RouteError(f'每张地图最多 {MAX_FOLDERS_PER_MAP} 个文件夹')
                folders.append(clean_folder)
                state['folders'] = folders
        for rid in ids:
            raw = dict(state['routes'][rid])
            if clean_folder:
                raw['folder'] = clean_folder
            else:
                raw.pop('folder', None)
            state['routes'][rid] = raw
        _write(target, data)


def manage_route_folder(world_map, action, name, new_name=None, *, delete_routes=False, path=None):
    """管理地图下的路线文件夹：create（新建）/ rename（重命名）/ delete（删除文件夹）。"""
    act = str(action or '').strip().lower()
    if act not in ('create', 'rename', 'delete'):
        raise RouteError('不支持的文件夹操作，仅支持 create / rename / delete')
    clean_name = normalize_folder_name(name, allow_empty=False)
    target = Path(path or DEFAULT_PATH)
    with _LOCK:
        data = _read(target)
        state = data['maps'].setdefault(map_identity(world_map), {'active_route_id': None, 'routes': {}})
        folders = []
        for f in state.get('folders') or ():
            cf = normalize_folder_name(f, allow_empty=True)
            if cf and cf not in folders:
                folders.append(cf)
        for raw in state['routes'].values():
            cf = normalize_folder_name(raw.get('folder', ''), allow_empty=True)
            if cf and cf not in folders:
                folders.append(cf)

        if act == 'create':
            if clean_name not in folders:
                if len(folders) >= MAX_FOLDERS_PER_MAP:
                    raise RouteError(f'每张地图最多 {MAX_FOLDERS_PER_MAP} 个文件夹')
                folders.append(clean_name)
        elif act == 'rename':
            clean_new = normalize_folder_name(new_name, allow_empty=False)
            if clean_name not in folders:
                raise RouteError(f'文件夹不存在：{clean_name}')
            if clean_new != clean_name:
                next_folders = []
                for f in folders:
                    mapped = clean_new if f == clean_name else f
                    if mapped not in next_folders:
                        next_folders.append(mapped)
                folders = next_folders
                for rid, raw in list(state['routes'].items()):
                    if normalize_folder_name(raw.get('folder', ''), allow_empty=True) == clean_name:
                        updated = dict(raw)
                        updated['folder'] = clean_new
                        state['routes'][rid] = updated
        elif act == 'delete':
            folders = [f for f in folders if f != clean_name]
            deleted_defaults = set(state.get('deleted_defaults') or [])
            for rid, raw in list(state['routes'].items()):
                if normalize_folder_name(raw.get('folder', ''), allow_empty=True) == clean_name:
                    if delete_routes:
                        del state['routes'][rid]
                        if rid in DEFAULT_ROUTE_IDS:
                            deleted_defaults.add(rid)
                        if state.get('active_route_id') == rid:
                            state['active_route_id'] = None
                    else:
                        updated = dict(raw)
                        updated.pop('folder', None)
                        state['routes'][rid] = updated
            if deleted_defaults:
                state['deleted_defaults'] = sorted(deleted_defaults)

        if folders:
            state['folders'] = folders
        else:
            state.pop('folders', None)
        _write(target, data)


def set_active_route(world_map, route_id, path=None):
    target = Path(path or DEFAULT_PATH)
    with _LOCK:
        data = _read(target)
        state = data['maps'].setdefault(map_identity(world_map), {'active_route_id': None, 'routes': {}})
        if route_id is not None:
            if route_id not in state['routes']:
                raise RouteError('未知的航线 ID')
            validate_route(state['routes'][route_id], world_map)
        state['active_route_id'] = route_id
        _write(target, data)


def baseline_path(path=None):
    """Baseline lives beside the store; the viewer builds it, this module reads it."""
    return Path(path or DEFAULT_PATH).with_name('patrol_routes_baseline.json')


def _baseline_routes(path=None):
    baseline = baseline_path(path)
    if not baseline.exists():
        raise RouteError('默认航线基线不存在；无法重置')
    data = json.loads(baseline.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('maps'), dict):
        raise RouteError('不支持的航线基线数据结构')
    return {mid: (state.get('routes') or {}) for mid, state in data['maps'].items()
            if isinstance(state, dict)}


def reset_route(world_map, route_id, path=None):
    """Restore one default route from the baseline; user routes have no baseline."""
    if route_id not in DEFAULT_ROUTE_IDS:
        raise RouteError('只有默认航线（100001-100012 / 101001-101012）可以重置')
    target = Path(path or DEFAULT_PATH)
    raw = _baseline_routes(path).get(map_identity(world_map), {}).get(route_id)
    if not isinstance(raw, dict):
        raise RouteError(f'基线中没有 {map_identity(world_map)} 的 {route_id} 航线')
    parsed = validate_route({**raw, 'id': route_id}, world_map)
    with _LOCK:
        data = _read(target)
        state = data['maps'].setdefault(map_identity(world_map), {'active_route_id': None, 'routes': {}})
        state['routes'][route_id] = parsed.to_dict()
        if isinstance(state.get('deleted_defaults'), list) and route_id in state['deleted_defaults']:
            next_del = [rid for rid in state['deleted_defaults'] if rid != route_id]
            if next_del:
                state['deleted_defaults'] = next_del
            else:
                state.pop('deleted_defaults', None)
        _write(target, data)
    return parsed


def reset_default_routes(world_map, path=None):
    """Restore every default route of this map from the baseline; customs untouched.

    每张图只要求基线覆盖**本图**的默认 ID（felis=201-212，sprout=101-112），
    不拿另一张图的默认集合来校验。
    """
    mid = map_identity(world_map)
    baseline = _baseline_routes(path).get(mid, {})
    baseline = {rid: raw for rid, raw in baseline.items() if rid in DEFAULT_ROUTE_IDS}
    if not baseline:
        raise RouteError(f'基线中没有 {mid} 的默认航线；无法重置')
    restored = {}
    with _LOCK:
        target = Path(path or DEFAULT_PATH)
        data = _read(target)
        state = data['maps'].setdefault(mid, {'active_route_id': None, 'routes': {}})
        for route_id in sorted(baseline):
            parsed = validate_route({**baseline[route_id], 'id': route_id}, world_map)
            state['routes'][route_id] = parsed.to_dict()
            restored[route_id] = parsed
        state.pop('deleted_defaults', None)
        _write(target, data)
    return restored


def delete_route(world_map, route_id, path=None):
    """Delete a route from the runtime store; default routes can be restored via reset_default_routes."""
    target = Path(path or DEFAULT_PATH)
    with _LOCK:
        data = _read(target)
        state = data['maps'].setdefault(map_identity(world_map), {'active_route_id': None, 'routes': {}})
        if route_id not in state['routes']:
            raise RouteError('未知的航线 ID')
        del state['routes'][route_id]
        if route_id in DEFAULT_ROUTE_IDS:
            deleted = set(state.get('deleted_defaults') or [])
            deleted.add(route_id)
            state['deleted_defaults'] = sorted(deleted)
        if state.get('active_route_id') == route_id:
            state['active_route_id'] = None
        _write(target, data)
