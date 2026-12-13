"""可配置快捷键的只读调试面板。与巡航显示开关、识别框 TTL 和输入派发独立。"""
import ctypes
import logging
import math
from pathlib import Path
import re
import threading
import time
from collections import deque
from collections.abc import Mapping
from functools import lru_cache

from skibo.hud_model import (HUD_MARGIN, HUD_WIDTH, HUD_XYZ_HEIGHT, HudGeometry,
                             project_minimap, project_snapshot)
from skibo.patrol_hud import _physical_pixels
from skibo.panic_hotkey import MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, parse_hotkey
from skibo.debug_performance import DETAIL_MIN, Performance, grid, large_display, light_timings, log_rect

log = logging.getLogger(__name__)


@lru_cache(maxsize=16)
def debug_binding(spec):
    try:
        return parse_hotkey(spec)
    except ValueError:
        return None


def current_binding(runtime):
    config = getattr(getattr(runtime, 'task', None), 'config', None)
    spec = config.get('调试叠加层热键', 'F12') if config is not None else 'F12'
    return debug_binding(spec) if isinstance(spec, str) else None


def poll_binding(runtime, binding, previous, key_state):
    name, expected, vk = binding
    down = bool(key_state(vk) & 0x8000)
    if not down or previous:
        return False, down
    modifiers = 0
    for mask, keys in ((MOD_CONTROL, (0x11,)), (MOD_ALT, (0x12,)), (MOD_SHIFT, (0x10,)),
                       (MOD_WIN, (0x5B, 0x5C))):
        if any(key_state(key) & 0x8000 for key in keys):
            modifiers |= mask
    return toggle_pressed(runtime, down, previous, modifiers != expected, name), down


def toggle_pressed(runtime, down, previous, modified, name='F12'):
    if not down or previous or modified:
        return False
    return all(getattr(getattr(runtime, key, None), 'active', None) != name
               for key in ('_panic', '_start_hotkey'))


MINT, BLUE, GOLD, VIOLET = '#64ebc4', '#87c5ff', '#ffcb80', '#c3adff'
INK, MUTED = '#f0f6ff', '#abbfd1'
GAP, HEIGHT = 12, 244


def rows(snapshot, mode, geometry):
    state = project_snapshot(snapshot)
    data = {'状态': state.status, '模式': str(mode), '提示': state.info or state.guide,
            '窗口': f'{geometry.width} × {geometry.height}', 'state': state}
    if state.position:
        data.update(X=f'{state.position[0]:.1f}', Y=f'{state.position[1]:.1f}')
    else:
        data['位置'] = state.coordinate_text
    data['Z'] = '—' if state.pos_z is None else f'{state.pos_z:.1f}'
    if state.cursor is not None:
        point = state.points[state.cursor]
        data['目标点'] = f'#{state.cursor+1}   {point[0]:.1f}, {point[1]:.1f}'
        if state.position:
            dx, dy = (a-b for a, b in zip(point, state.position))
            data['目标'] = f'距离 {math.hypot(dx, dy):.1f}'
            data['位移'] = f'{dx:+.1f}  /  {dy:+.1f}'
            if dx or dy:
                bearing = math.degrees(math.atan2(dy, dx)) % 360
                data['目标方向'] = f'{bearing:.1f}°'
                if state.heading is not None:
                    data['偏角'] = f'{(bearing-state.heading+180)%360-180:+.1f}°'
    pose = snapshot.get('input_track_pose')
    for key in ('recording', 'manual_observation'):
        if isinstance(snapshot.get(key), Mapping):
            pose = snapshot[key].get('current')
    if isinstance(pose, Mapping) and pose:
        expiry = pose.get('expires_at_ms')
        if isinstance(expiry, (int, float)):
            remaining = expiry - time.time()*1000
            data['有效期'] = '已过期' if remaining <= 0 else f'剩余 {remaining:.0f} ms'
        stamp = pose.get('captured_at')
        if isinstance(stamp, (int, float)) and stamp <= time.perf_counter():
            data['pose_age_ms'] = (time.perf_counter()-stamp)*1000
            data['帧龄'] = f"{data['pose_age_ms']:.0f} ms"
        data['定位源'] = str(pose.get('source') or '—') + '  ' + data.get('有效期', '')
        for key, field in [('来源','source'), ('地图','map_id'), ('帧号','frame_seq'), ('误差','uncertainty_world')]:
            value = pose.get(field)
            if value is not None:
                data[key] = f'{value:.2f}' if isinstance(value, float) else str(value)
    info = snapshot.get('info')
    extra = []
    if isinstance(info, Mapping):
        for key, value in info.items():
            if key not in {'操作提示', 'HUD', 'X', 'Y', 'Z'} and isinstance(value, (str, float, int)):
                extra.append((str(key), str(value)))
                data.setdefault(str(key), str(value))
    data['extra'] = tuple(extra)
    return data


class History:
    """仅保存此次开启以来的状态变化，不写入任务日志。"""
    def __init__(self):
        self.last = {}
        self.events = deque(maxlen=3)

    def observe(self, data):
        state = data['state']
        for key, value in [('状态', data['状态']), ('航线', state.route_title),
                           ('阶段', data.get('执行阶段')), ('提示', data['提示'])]:
            if value and value != self.last.get(key):
                self.events.appendleft((time.strftime('%H:%M:%S'), f'{key}  {value}'))
            self.last[key] = value
        data['events'] = tuple(self.events)


SIDE_HEADINGS = (('定位、识别与航线', BLUE), ('输入与任务执行', GOLD))


def light_sections(data, g, task=None):
    """只保留能判断当前位置、目标和当前动作的字段。"""
    state = data['state']
    values = {name: dict(items) for name, _, items, _ in cards(data, g)}
    left, right = [], []

    def add(side, title, pairs):
        items = tuple((k, str(v)) for k, v in pairs if v not in (None, '', '—'))
        if items:
            side.append((title, INK, items, None))

    pos = values['定位与帧质量']
    nav = values['目标与航向']
    add(left, '定位与帧质量', [
        ('有效期', '已过期' if data.get('有效期') == '已过期' else None),
        ('X / Y', pos['X / Y']), ('高度 Z', pos['高度 Z']),
        ('配准状态', data.get('配准状态')), ('定位误差', pos['定位误差']),
        ('定位帧龄', data.get('帧龄'))])
    add(left, '目标与航向', [(k, nav[k]) for k in ('目标航点','直线距离','朝向','偏角')])
    observation, dispatch = light_timings(task, data)
    add(left, '截图与观测延迟', observation)
    if state.recording_id:
        add(left, '手飞录制', values['手飞录制'].items())
    elif state.route_id != '—' or state.route_name != '—' and not state.coordinates_only:
        add(left, '航线与进度', [('航线', state.route_title),
                              ('航点 / 航线', values['航线与进度']['航点 / 航线'])])
    add(right, '运行状态', [('提示', data['提示']), ('状态', state.status), ('模式', data['模式']),
                           ('执行阶段', data.get('执行阶段')), ('已运行', state.elapsed)])
    add(right, '当前控制', [('当前动作', nav['当前动作']), ('WASD', data.get('WASD')),
                           ('移动状态', data.get('移动状态')), ('刷怪状态', data.get('刷怪状态'))])
    add(right, '输入延迟', dispatch)
    add(right, '扫描与发现', [('扫描状态', data.get('扫描状态')), ('扫描进度', data.get('扫描进度')),
                              ('特殊奇波', state.special_count)])
    return left, right


def cards(data, g):
    s = data['state']
    def fields(*keys):
        return tuple((key, data.get(key, '—')) for key in keys)
    def card(title, accent, items, graph=None):
        return title, accent, tuple(items), graph

    extra = dict(data['extra'])
    def take(key, fallback='—'):
        return extra.pop(key, fallback)

    yield card('APAP  /  运行与事件', GOLD if data['提示'] or s.paused else MINT,
               [*fields('状态', '模式'), ('执行阶段', take('执行阶段')),
                ('提示', data['提示'] or '—'), *data.get('events', ())])
    position = f"{data['X']}   /   {data['Y']}" if s.position else '等待定位'
    source = take('位置来源', data.get('来源', '—'))
    error = take('定位误差', data.get('误差', '—'))
    yield card('定位与帧质量', GOLD if data.get('有效期') == '已过期' else MINT,
               [('X / Y', position), ('高度 Z', data['Z']), ('定位来源', source),
                ('定位误差', error), ('地图', data.get('地图', '—')),
                ('帧号 / 帧龄', f"{data.get('帧号', '—')}   /   {data.get('帧龄', '—')}"),
                ('有效期', data.get('有效期', '—'))])
    heading = take('当前朝向')
    yield card('目标与航向', BLUE,
               [('朝向', f'{s.heading:.1f}°' if s.heading is not None else heading),
                *fields('目标方向', '偏角'), ('目标航点', data.get('目标点', '—')),
                ('直线距离', data.get('目标', '—').removeprefix('距离 ')),
                ('ΔX / ΔY', data.get('位移', '—')), ('当前动作', take('当前动作'))],
               ('dial', s.heading))
    if s.recording_id:
        route = [('采样 / 操作', f'{s.point_metric}   /   {s.route_metric}'), ('阶段', s.guide_phase or '—'),
                 ('录制时间', s.task_eta)]
    else:
        route = [('航线', s.route_title), ('航点 / 航线', f'{s.point_metric}    /    {s.route_metric}'),
                 ('本线 / 任务', f'{s.eta}    /    {s.task_eta if s.running else "—"}')]
    yield card('手飞录制' if s.recording_id else '航线与进度', MINT, route, ('map', s))
    perf_keys = [k for k in extra if any(t in k for t in ('耗时','频率','帧率','延迟'))]
    perf = [(k, extra.pop(k)) for k in perf_keys[:3]]
    yield card('运行时与窗口', VIOLET, [('已运行', s.elapsed), *perf,
               ('分辨率', data['窗口']), ('PID', str(g.process_id)), ('屏幕原点', f'{g.screen_left}, {g.screen_top}')])
    if extra.get('运行模式') == data['模式']:
        extra.pop('运行模式')
    items = list(extra.items())
    for i in range(0, len(items), 7):
        yield card('任务遥测' if not i else f'任务遥测  /  {i//7+1}', BLUE, items[i:i+7])


@lru_cache(maxsize=12)
def _panel_font(size, face):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(f'C:/Windows/Fonts/{face}', size)
    except OSError:
        from skibo.hud_render import _font
        return _font(round(size / 3))


def _dial(draw, cx, cy, heading, accent):
    draw.ellipse((cx-36, cy-36, cx+36, cy+36), '#172a3c', '#42607a')
    for deg in range(0, 360, 30):
        dx, dy = math.cos(math.radians(deg)), -math.sin(math.radians(deg))
        draw.line((cx+30*dx, cy+30*dy, cx+35*dx, cy+35*dy), MUTED)
    if heading is not None:
        angle = math.radians(heading)
        dx, dy = math.cos(angle), -math.sin(angle)
        draw.polygon([(cx+a*dx-b*dy, cy+a*dy+b*dx) for a,b in
                      ((25,0),(-14,11),(-7,0),(-14,-11))], accent)
    else:
        draw.line((cx-7,cy,cx+7,cy), MUTED, 2)


@lru_cache(maxsize=48)
def draw_card(width, height, title, accent, items, graph, embedded=False, hotkey='F12'):
    from PIL import Image, ImageDraw
    image = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(image)
    ink = INK

    def label(x, y, value, limit, color=ink, size=14, face='msyh.ttc', align='l'):
        font = _panel_font(size, face)
        text = str(value)[:128].replace('\n', ' ').replace('\r', ' ')
        if draw.textlength(text, font) > limit:
            low, high = 0, len(text)
            while low < high:
                mid = (low + high + 1) // 2
                if draw.textlength(text[:mid] + '…', font) <= limit:
                    low = mid
                else:
                    high = mid - 1
            text = text[:low] + '…'
        draw.text((x, y), text, color, font, anchor=align + 'm')

    if not embedded:
        draw.rounded_rectangle((0, 0, width-1, height-1), 13, (12, 22, 34, 226), '#485d71')
    draw.rounded_rectangle((15, 15, 18, 30), 2, accent)
    limit = width-147 if title.startswith('APAP') else width-96 if graph else width-45
    label(28, 22, '性能监控' if embedded and title.startswith('APAP') else title, limit, accent, 15, 'msyhbd.ttc')
    if title.startswith('APAP'):
        label(width-15, 22, hotkey+'  关闭', width-112, INK, 12, align='r')
    draw.line((16, 43, width-16, 43), '#354758')
    if graph and graph[0] == 'trend':
        _, points, unit, (current, mean, median, p95, peak, count) = graph
        label(width-16, 22, f'{count} / 60', 77, MUTED, 13, 'consola.ttf', 'r')
        label(16, 67, current, width-115, accent, 26, 'consolab.ttf')
        label(width-16, 67, unit, 80, MUTED, 13, align='r')
        if height < 160:
            return image
        top, bottom = 92, height-68
        draw.rounded_rectangle((15, top, width-16, bottom), 7, '#162939')
        for i in range(1, 4):
            y = top + (bottom-top)*i/4
            draw.line((22, y, width-23, y), '#304757')
        if count:
            high = max(max(v for v in points if v is not None), .01)
            previous = None
            for i, v in enumerate(points):
                if v is None:
                    previous = None
                    continue
                x = width-24-(len(points)-1-i)*(width-48)/59
                y = bottom-8-(bottom-top-16)*v/high
                if previous:
                    draw.line((*previous, x, y), accent, 2)
                if not previous or i == len(points)-1 or v == high:
                    draw.ellipse((x-2,y-2,x+2,y+2), GOLD if v == high else accent)
                previous = x, y
        else:
            label(width//2, (top+bottom)//2, '暂无数据', width-40, MUTED, 13, align='m')
        for i, (name, value) in enumerate(zip(('均值','中位数','P95','峰值'), (mean, median, p95, peak))):
            x = 10 + (i+.5)*(width-20)/4
            label(x, height-48, name, width//4-6, MUTED, 12, align='m')
            label(x, height-23, value, width//4-6, INK, 16, 'consolab.ttf', 'm')
        return image
    is_map = graph and graph[0] == 'map'
    dial = graph and graph[0] == 'dial' and height >= 200
    if is_map:
        label(width-87, 22, '位置', 40, BLUE, 12)
        label(width-47, 22, '目标', 40, GOLD, 12)
        m = project_minimap(graph[1], (16, 136, width-32, height-148))
        for x in range(24, width-16, 18):
            for y in range(137, height-10, 18):
                draw.point((x, y), '#526a80')
        for path in m.paths:
            if len(path) > 1:
                draw.line(path, accent, 2)
        for point in m.waypoints:
            if point:
                x, y = point
                draw.ellipse((x-2,y-2,x+2,y+2), INK)
        for point, color in ((m.target, GOLD), (m.position, BLUE)):
            if point:
                x, y = point
                draw.ellipse((x-5,y-5,x+5,y+5), color, '#122432')
    if dial:
        _dial(draw, width-63, 84, graph[1], accent)
    step = max(16 if embedded else 20, min(27, (height-56)//7))
    for i, (key, value) in enumerate(items):
        y = 48 + step//2 + i*step
        if y+10 > height:
            break
        if (dial and i == 3) or (title.startswith('运行时') and key == '分辨率') or (title.startswith('APAP') and i == 4) or (title == '定位与帧质量' and i == 4):
            draw.line((16, y-step//2, width-16, y-step//2), '#354758')
        right = width-122 if dial and i < 3 else width-16
        split = min(112, width//3)
        if embedded and key == '窗口 / PID':
            key = '尺寸 / PID'
            split = 88
        label(16, y, key, split-22, MUTED, 13)
        numeric = key in ('X / Y', '高度 Z', '朝向', '偏角', '目标方向')
        color = GOLD if value == '已过期' or key == '提示' and value != '—' else (
            accent if i == 0 or numeric else INK)
        label(right, y, value, right-split, color, 18 if numeric else 14,
              'consolab.ttf' if numeric else 'msyh.ttc', 'r')
    return image


def layout(data, g, task=None):
    available = g.width - 2*GAP
    width = min(380 if large_display(g) else 340, (available-GAP)//2 if available >= 572 else available)
    groups = light_sections(data,g,task)
    for side in (1,0):
        if not side and width == available:
            continue
        x = available-width if side else 0
        room = g.height-2*GAP
        if g.client_rect() and x < HUD_WIDTH+GAP:
            room -= HUD_XYZ_HEIGHT+GAP
        step = 27 if large_display(g) else 23
        sections = []
        remaining = room-50
        for title,color,items,graph in groups[side]:
            take = min(len(items), (remaining-36)//step)
            if take < 1:
                break
            sections.append((title,color,items[:take],graph))
            remaining -= 36+take*step
        if sections:
            title, color = SIDE_HEADINGS[side]
            hint = data.get('debug_hotkey', 'F12')+'  性能' if side else ''
            yield x,0,_details(width,title,color,tuple(sections),hint,step)


def _sheet(width, height):
    from PIL import Image, ImageDraw
    image = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width-1, height-1), 13, (12, 22, 34, 230), '#485d71')
    return image, draw


@lru_cache(maxsize=4)
def _overview(width, height, specs, hotkey):
    image, draw = _sheet(width, height)
    for i, spec in enumerate(specs):
        left, right = i*width//len(specs), (i+1)*width//len(specs)
        if i:
            draw.line((left, 16, left, height-16), '#354758')
        image.alpha_composite(draw_card(right-left, height, *spec, embedded=True, hotkey=hotkey), (left, 0))
    return image


DETAIL_TWO_COLUMNS = DETAIL_MIN


def _paired(spec, wide):
    # 航线名、预计时间和事件描述需要完整行宽。
    return wide and spec[0] != '最近变化' and not (spec[3] and spec[3][0] == 'map')


def _section_height(spec, wide, step):
    n = len(spec[2])
    if spec[3] and spec[3][0]=='map' and wide:
        return 102 + max(0, step-22)*3
    return (26 if step <= 20 else 36) + ((n+1)//2 if _paired(spec, wide) else n)*step + (90 if spec[3] and spec[3][0]=='map' else 0)


@lru_cache(maxsize=12)
def _details(width, title, color, sections, page_text, step):
    allow_pairs = width >= DETAIL_TWO_COLUMNS
    height = 50 + sum(_section_height(s, allow_pairs, step) for s in sections)
    image, draw = _sheet(width, height)
    def text(x, y, value, limit, fill, size=14, bold=False, right=False):
        font = _panel_font(size, 'msyhbd.ttc' if bold else 'msyh.ttc')
        value = str(value).replace('\n',' ')[:128]
        if draw.textlength(value, font) > limit:
            lo, hi = 0, len(value)
            while lo < hi:
                mid = (lo+hi+1)//2
                if draw.textlength(value[:mid]+'…',font) <= limit:
                    lo = mid
                else:
                    hi = mid-1
            value = value[:lo]+'…'
        draw.text((x,y), value, fill, font, anchor='rm' if right else 'lm')

    text(18, 23, title, width-110, color, 16, True)
    text(width-18, 23, page_text, width-158, MUTED, 13, right=True)
    y = 42
    for spec in sections:
        name, _, items, graph = spec
        draw.line((17,y,width-17,y), '#354758')
        compact = step <= 20
        pad = 23 if compact else 30
        caption = y + (13 if compact else 17)
        inline_map = allow_pairs and graph and graph[0]=='map'
        text(18, caption, name, width-110, INK, 13, True)
        if graph and graph[0]=='map':
            text(width-90, caption, '位置', 36, BLUE, 12)
            text(width-50, caption, '目标', 36, GOLD, 12)
        wide = _paired(spec, allow_pairs)
        n = (len(items)+1)//2 if wide else len(items)
        if wide:
            draw.line((width//2, y+pad, width//2, y+pad+n*step), '#2c4053')
        for i,(key,value) in enumerate(items):
            span = width//2 if wide else width
            left = (i//n)*span
            cy = y+pad+(i%n)*step+step//2
            # 数值从固定列起排，避免宽屏下短数字与标签相隔太远。
            value_x = 100 if wide else min(110, span//3 + 6)
            text(left+18, cy, key, value_x-26, MUTED, 14 if step > 25 else 13)
            if inline_map:
                value = value.replace('    /    ', ' / ')
            text(left+value_x, cy, value, (265 if inline_map else span)-value_x-12, GOLD if value=='已过期' or key=='提示' else INK, 13 if inline_map or (wide and step <= 25) else 14)
        if graph and graph[0]=='map':
            cx = 295 if inline_map else 62
            cy = y+60 if inline_map else y+75+n*step
            _dial(draw, cx, cy, graph[1].heading, BLUE)
            m = project_minimap(graph[1], (cx+46,cy-39,width-cx-60,78))
            for path in m.paths:
                if len(path)>1:
                    draw.line(path, MINT, 2)
            for point in m.waypoints:
                if point:
                    x, py = point
                    draw.ellipse((x-2,py-2,x+2,py+2), INK)
            for point, fill in ((m.target,GOLD),(m.position,BLUE)):
                if point:
                    x, py = point
                    draw.ellipse((x-5,py-5,x+5,py+5), fill)
        y += _section_height(spec, allow_pairs, step)
    return image


class SessionTail:
    """仅查看当前进程已配置的桌面日志，不跨会话查找或安装处理器。"""
    def __init__(self):
        self.version = None
        self.lines = ()

    def read(self):
        path = next((Path(handler.baseFilename) for handler in reversed(logging.getLogger().handlers)
                     if isinstance(handler, logging.FileHandler)
                     and Path(handler.baseFilename).match('desktop-*.log')), None)
        if path is None:
            return ()
        try:
            stat = path.stat()
            version = path, stat.st_size, stat.st_mtime_ns
            if version != self.version:
                with path.open('rb') as stream:
                    offset = max(0, stat.st_size-16384)
                    stream.seek(offset)
                    raw = stream.read(16384)
                if offset and b'\n' in raw:
                    raw = raw.split(b'\n', 1)[1]
                self.lines = tuple(line[:512] for line in raw.decode('utf-8', 'replace').splitlines()[-12:])
                self.version = version
            return self.lines
        except OSError:
            return ('[WARN] 会话日志暂时不可读，正在重试',)


_LOG_LINE = re.compile(r'^(?:(\d{2}:\d{2}:\d{2}) )?\[([A-Z]+)\]\s*(.*)$')


@lru_cache(maxsize=3)
def _log_view(width, height, lines):
    image, draw = _sheet(width, height)
    body = _panel_font(14 if height >= 282 else 13, 'msyh.ttc')
    mono = _panel_font(13, 'consola.ttf')
    draw.text((16, 18), '实时日志', MINT, _panel_font(15, 'msyhbd.ttc'), anchor='lm')
    draw.text((width-16, 18), '当前会话  ·  自动跟随', MUTED, body, anchor='rm')
    draw.line((16, 35, width-16, 35), '#354758')
    if not lines:
        draw.text((16, 55), '等待本次会话的日志…', MUTED, body, anchor='lm')
    n = max(1, (height-42)//20)
    for i, line in enumerate(lines[-n:]):
        stamp, level, message = ('', '', line)
        match = _LOG_LINE.match(line)
        if match:
            stamp, level, message = match.groups('')
        level = {'WARNING':'WARN', 'CRITICAL':'FATAL'}.get(level, level[:5])
        color = {'ERROR':'#ff9398', 'FATAL':'#ff9398', 'WARN':GOLD, 'INFO':BLUE}.get(level, MUTED)
        y = 49 + i*20
        draw.text((16,y), stamp, MUTED, mono, anchor='lm')
        draw.text((90,y), level, color, _panel_font(13,'consolab.ttf'), anchor='lm')
        limit = width-158
        message = message.replace('\t', '  ')
        if draw.textlength(message, body) > limit:
            lo, hi = 0, len(message)
            while lo < hi:
                mid = (lo+hi+1)//2
                if draw.textlength(message[:mid]+'…',body) <= limit:
                    lo = mid
                else:
                    hi = mid-1
            message = message[:lo]+'…'
        draw.text((140,y), message, color if level in ('WARN','ERROR','FATAL') else INK, body, anchor='lm')
    return image


def performance_layout(performance, task, data, g, now):
    rect = log_rect(g, GAP)
    if rect:
        lx, ly, lw, lh = rect
        yield lx, ly, _log_view(lw, lh, data.get('log_lines', ()))
    positions = list(grid(g, GAP))
    if not positions:
        return
    specs = list(performance.specs(task, data, g, now))
    x,y,w,h = positions[0]
    overview = specs[:5]
    if w < 1140:
        # 窄屏固定概要，分批显示曲线。
        batch = max(1, w//230-1)
        start = int(now//6)*batch % 4
        overview = [specs[0]] + [specs[1+(start+i)%4] for i in range(batch)]
        if w < 460:
            overview = [specs[int(now//6)%5]]
    yield x,y,_overview(w,h,tuple(overview),data.get('debug_hotkey','F12'))
    left, right, telemetry = [], [], []
    for spec in specs[5:]:
        name = spec[0]
        if name.startswith('任务遥测'):
            telemetry.extend(spec[2])
        elif name.startswith(('观测','朝向')):
            left.append(spec)
        else:
            right.append(spec)
    navigation = [spec for spec in cards(data,g) if spec[0] in
                  ('定位与帧质量','目标与航向','航线与进度','手飞录制')]
    left[:0] = navigation
    # 已在定位和航向中展示的同值字段不在右侧重复。
    visible = dict(item for spec in navigation for item in spec[2])
    visible['运行模式'] = data['模式']
    aliases = {'位置来源':'定位来源', '当前朝向':'朝向'}
    telemetry = [(k,v) for k,v in telemetry if visible.get(aliases.get(k,k)) != v]
    for start in range(0,len(telemetry),8):
        right.append(('任务遥测', MINT, tuple(telemetry[start:start+8]), None))
    if data.get('events'):
        right.append(('最近变化', GOLD, data['events'], None))
    if not right:
        right.append(('运行与事件', GOLD, next(cards(data,g))[2], None))
    groups = (left, right)
    headings = SIDE_HEADINGS
    count = len(positions)-1
    if not count:
        return
    for idx, (x,y,w,h) in enumerate(positions[1:]):
        sections = [spec for group in groups[idx::count] for spec in group]
        wide = w >= DETAIL_TWO_COLUMNS
        step = 29 if large_display(g) else 25 if wide else 21
        while step > 18 and 50+sum(_section_height(s,wide,step) for s in sections)>h:
            step -= 1
        pages = [[]]
        used = 50
        for spec in sections:
            need = _section_height(spec,wide,step)
            if used+need > h and pages[-1]:
                pages.append([])
                used = 50
            if need+50 <= h:
                pages[-1].append(spec)
                used += need
        page = int(now//6)%len(pages)
        label = f'{page+1} / {len(pages)}' if len(pages)>1 else ''
        title,color = headings[idx]
        if pages[page]:
            yield x,y,_details(w,title if count==2 else '性能明细',color,tuple(pages[page]),label,step)


def render(data, geometry):
    """预览合成。实时显示只更新单张卡片，不上传整屏位图。"""
    from PIL import Image
    image = Image.new('RGBA', (geometry.width-2*GAP, geometry.height-2*GAP))
    for x, y, card in layout(data, geometry):
        image.alpha_composite(card, (x, y))
    return image


class DebugPanel(threading.Thread):
    def __init__(self, host):
        super().__init__(name='apap-debug-panel', daemon=True)
        self.host = host
        self.stop_event = threading.Event()

    def sample(self, geometry):
        from skibo.hud_host import patrol_snapshot
        runtime, api = self.host.runtime, self.host.api
        if getattr(runtime, 'recording_active', False):
            return rows(api.recording_status(), '手飞录制', geometry)
        if getattr(runtime, 'manual_observation_active', False):
            return rows({'manual_observation': api.manual_observation_status()}, '手动观察', geometry)
        config = getattr(getattr(runtime, 'task', None), 'config', None) or {}
        return rows(patrol_snapshot(runtime), config.get('运行模式', '—'), geometry)

    def run(self):
        try:
            with _physical_pixels():
                self._loop()
        except Exception:
            log.exception('调试面板已停止')

    def _loop(self):
        import win32api
        import win32con as c
        import win32gui as gui
        from skibo.hud_surface import LayeredSurface

        windows = []
        frames = {}
        history = History()
        tail = SessionTail()

        def hide_from(index):
            for idx in list(frames):
                if idx >= index:
                    gui.ShowWindow(windows[idx], c.SW_HIDE)
                    del frames[idx]

        mode = 0
        performance = Performance()
        previous = warned = False
        refresh = promote = 0.
        surface = LayeredSurface()
        try:
            while not self.stop_event.wait(.025):
                gui.PumpWaitingMessages()
                binding = current_binding(self.host.runtime)
                if binding is None:
                    if mode:
                        hide_from(0)
                        mode = 0
                        history = History()
                        performance = Performance()
                    previous = False
                    continue
                edge, previous = poll_binding(self.host.runtime, binding, previous, win32api.GetAsyncKeyState)
                now = time.monotonic()
                if not edge and (not mode or now < refresh):
                    continue
                refresh = now + .2
                try:
                    g = HudGeometry.from_client(self.host.debug_geometry())
                    if edge and g:
                        mode = (mode+1) % 3
                        if mode == 0:
                            history = History()
                            performance = Performance()
                    if not mode or not g or g.width < 260 or g.height < 100:
                        hide_from(0)
                        continue
                    try:
                        data = self.sample(g)
                    except Exception as exc:
                        data = rows({'info': {'HUD': f'状态读取失败 {exc}'}}, '—', g)
                    data['debug_hotkey'] = binding[0]
                    if mode == 2:
                        data['log_lines'] = tail.read()
                    history.observe(data)
                    task = getattr(self.host.runtime, 'task', None)
                    stamp = time.perf_counter()
                    performance.update(task, data, stamp)
                    views = performance_layout(performance, task, data, g, stamp) if mode == 2 else layout(data, g, task)
                    count = 0
                    for idx, (x, y, image) in enumerate(views):
                        if idx == len(windows):
                            style = c.WS_EX_TOPMOST | c.WS_EX_TOOLWINDOW | c.WS_EX_NOACTIVATE | c.WS_EX_LAYERED | c.WS_EX_TRANSPARENT
                            hwnd = gui.CreateWindowEx(style, 'STATIC', '', c.WS_POPUP, 0, 0, 1, 1,
                                                      0, 0, win32api.GetModuleHandle(None), None)
                            windows.append(hwnd)
                            if not surface.user.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), 0x11):
                                log.error('无法排除调试面板截图，停止显示')
                                return
                        hwnd = windows[idx]
                        pos = (g.screen_left + GAP + x, g.screen_top + GAP + y)
                        old = frames.get(idx)
                        if old is None or old[0] != pos or old[1] is not image:
                            surface.present(hwnd, image, pos)
                            frames[idx] = pos, image
                        if old is None or now >= promote:
                            gui.SetWindowPos(hwnd, c.HWND_TOPMOST, 0, 0, 0, 0,
                                             c.SWP_NOMOVE | c.SWP_NOSIZE | c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW)
                        count += 1
                    hide_from(count)
                    if now >= promote:
                        promote = now + .6
                    warned = False
                except Exception:
                    if not warned:
                        log.exception('调试面板更新失败')
                    warned = True
                    hide_from(0)
        finally:
            for hwnd in windows:
                gui.DestroyWindow(hwnd)
