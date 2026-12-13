"""只读 F12 性能视图。统计窗口来自已有的 HUD 快照，不启动采集线程。"""
import math
import statistics
from collections import deque
from collections.abc import Mapping

from skibo.hud_model import HUD_WIDTH, HUD_XYZ_HEIGHT

DASH = '—'
MINT, BLUE, GOLD, PURPLE = '#64ebc4', '#87c5ff', '#ffcb80', '#c3adff'


def mapping(value):
    return value if isinstance(value, Mapping) else {}


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) and n >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def fmt(value, unit='', scale=1):
    n = number(value)
    return DASH if n is None else f'{n*scale:.1f}{unit}'


def pair(a, b):
    return f'{a}   /   {b}'


def percentile(values):
    return sorted(values)[math.ceil(len(values)*.95)-1] if values else None


def card(title, color, rows, graph=None):
    return title, color, tuple((str(k), str(v) if v is not None else DASH) for k, v in rows), graph


def trend(title, color, samples, unit):
    points = tuple(samples)
    valid = [v for v in points if v is not None]
    return card(title, color, (), ('trend', points, unit, (
        fmt(points[-1] if points else None),
        fmt(statistics.fmean(valid) if valid else None),
        fmt(statistics.median(valid) if valid else None),
        fmt(percentile(valid)), fmt(max(valid, default=None)), len(valid))))


def active_replay(task, state):
    report = getattr(task, '_first_report', None)
    display = getattr(task, '_input_track_display', None)
    if (not isinstance(report, Mapping) or getattr(display, 'report', None) is not report
            or report.get('finalized') or state.recording_id or state.coordinates_only):
        return {}
    return mapping(getattr(display, 'replay', None))


def light_timings(task, data):
    replay = active_replay(task, data['state'])
    last = mapping(mapping(replay.get('observer')).get('last'))
    ms = mapping(last.get('ms'))
    recent = mapping(replay.get('dispatch_diagnostics')).get('recent') or ()
    receipt = mapping(next(reversed(recent), None))
    return (
        [('截图等待', fmt(data.get('截图等待(ms)'), ' ms')),
         ('截图帧龄', fmt(data.get('截图帧龄(ms)'), ' ms')),
         ('SIFT 定位', fmt(ms.get('sift'), ' ms')),
         ('观测总耗时', fmt(ms.get('total'), ' ms'))],
        [('派发迟到', fmt(receipt.get('late_ms'), ' ms')),
         ('设备调用', fmt(receipt.get('device_ms'), ' ms'))])


class Performance:
    def __init__(self):
        self.identity = None
        self.last = None
        self.last_update = None
        self.series = [deque(maxlen=60) for _ in range(4)]

    def update(self, task, data, now):
        state = data['state']
        report = mapping(getattr(task, '_first_report', None))
        seq = number(getattr(task, 'frame_sequence', None))
        backend = data.get('截图后端', DASH)
        identity = (id(task), id(report) if report else None, backend, state.route_id,
                    state.running, state.paused, state.recording_id, state.coordinates_only)
        if (identity != self.identity or
                self.last_update is not None and now-self.last_update > 1 or
                self.last and seq is not None and seq < self.last[1]):
            for values in self.series:
                values.clear()
            self.last = None
            self.identity = identity
        self.last_update = now
        rate = None
        if seq and self.last and now > self.last[0]:
            rate = (seq-self.last[1])/(now-self.last[0])
        # 重复轮询同一帧不重复计入耗时分布。序号不可用时按快照统计。
        fresh = not seq or not self.last or seq != self.last[1]
        self.last = (now, seq) if seq else None
        for series, value in zip(self.series, (data.get('截图等待(ms)') if fresh else None,
                                               data.get('截图帧龄(ms)') if fresh else None,
                                               rate, data.get('pose_age_ms'))):
            series.append(number(value))

    def specs(self, task, data, g, now):
        state = data['state']
        seq = getattr(task, 'frame_sequence', None)
        stamp = number(getattr(task, 'frame_timestamp', None))
        age = fmt(now-stamp, ' ms', 1000) if stamp else DASH
        yield card('APAP  /  性能监控', MINT, [
            ('状态', pair(data['状态'], data['模式'])), ('已运行', state.elapsed),
            ('截图后端', data.get('截图后端')), ('登记帧号', seq or DASH),
            ('距最新帧', age), ('截图回退', data.get('截图回退原因')),
            ('窗口 / PID', pair(data['窗口'], g.process_id))])
        for title, color, samples, unit in zip(
                ('截图等待', '截图帧龄', '任务登记帧率', '定位帧龄'),
                (MINT, BLUE, GOLD, PURPLE), self.series, ('ms', 'ms', '帧/秒', 'ms')):
            yield trend(title, color, samples, unit)

        report = mapping(getattr(task, '_first_report', None))
        replay = active_replay(task, state)
        observer = mapping(replay.get('observer'))
        dispatch = mapping(replay.get('dispatch_diagnostics'))
        if observer:
            last = mapping(observer.get('last'))
            latest, maxima = mapping(last.get('ms')), mapping(observer.get('max_ms'))
            stages = [('total', '观测总计'), ('frame', '获取帧'), ('sift', 'SIFT'),
                      ('forced_ocr', '强制 OCR'), ('world_roi', '界面检测'),
                      ('phase', '飞行阶段'), ('arrow', '箭头')]
            yield card('观测耗时  ·  最近 / 峰值 ms', BLUE,
                       [(label, pair(fmt(latest.get(k)), fmt(maxima.get(k)))) for k, label in stages])
            worker = mapping(observer.get('world_ocr_worker'))
            geo = mapping(observer.get('geometry_results'))
            yield card('观测与后台 OCR', BLUE, [
                ('观测次数', observer.get('samples')), ('观测末帧龄', fmt(last.get('age_ms'), ' ms')),
                ('通过 / 拒绝', pair(geo.get('accepted', DASH), geo.get('rejected', DASH))),
                ('OCR 模式', worker.get('mode')), ('提交 / 忙碌', pair(worker.get('submitted', DASH), worker.get('busy', DASH))),
                ('接收 / 丢弃', pair(worker.get('accepted', DASH), worker.get('dropped', DASH))),
                ('延后复核', observer.get('world_recheck_deferrals'))])
        if dispatch:
            recent = list(dispatch.get('recent') or ())[-128:]
            timings = []
            for key, label in [('late_ms','派发迟到'), ('phase_wait_ms','阶段等待'),
                               ('owner_lock_ms','锁等待'), ('admission_ms','准入'),
                               ('device_ms','设备调用')]:
                values = [v for row in recent if (v := number(mapping(row).get(key))) is not None]
                timings.append((label, pair(fmt(values[-1] if values else None), fmt(percentile(values)))))
            yield card('输入包  ·  最近 / P95 ms', GOLD,
                       [('统计包数', len(recent)), *timings, ('最大迟到', fmt(dispatch.get('max_late_ms'), ' ms'))])
            yield card('派发与积压', GOLD, [
                ('已处理', dispatch.get('processed')), ('迟到告警', dispatch.get('late_warnings')),
                ('积压峰值', dispatch.get('peak_backlog_packets')),
                ('积压跨度', fmt(dispatch.get('peak_backlog_source_ms'), ' ms')),
                ('清空最长', fmt(dispatch.get('max_drain_ms'), ' ms')),
                ('最大批量', dispatch.get('max_drain_packets')), ('抖动处理', dispatch.get('jitter_drains'))])
        io = mapping(report.get('checkpoint_io'))
        if io:
            yield card('巡航存档', PURPLE, [
                ('尝试次数', io.get('attempts')), ('延后次数', io.get('deferred')),
                ('最近写入', fmt(io.get('last_seconds'), ' ms', 1000)),
                ('最长写入', fmt(io.get('max_seconds'), ' ms', 1000)),
                ('允许重试', {True:'是', False:'否'}.get(io.get('last_retry_enabled'), DASH)),
                ('报告状态', report.get('status')), ('地图', report.get('map_id'))])
        reader = getattr(task, '_patrol_shared_heading_reader', None)
        stats = mapping(getattr(reader, '_stats', None))
        if stats:
            yield card('朝向识别队列', BLUE, [
                ('提交 / 完成', pair(stats.get('submitted', DASH), stats.get('completed', DASH))),
                ('错误', stats.get('errors')), ('丢弃', stats.get('dropped')),
                ('忙碌 / 过期', pair(stats.get('dropped_busy', DASH), stats.get('dropped_stale', DASH))),
                ('快照丢弃', stats.get('dropped_snapshot')), ('队列峰值', stats.get('queue_high_water')),
                ('快照字节', stats.get('snapshots_bytes'))])
        if dispatch:
            yield card('输入轨调度', GOLD, [
                ('回放状态', replay.get('status')), ('计划时长', fmt(replay.get('duration'), ' s')),
                ('原录制时长', fmt(replay.get('original_duration'), ' s')),
                ('积压移动量', dispatch.get('peak_backlog_motion')),
                ('单批移动量', dispatch.get('max_drain_motion')),
                ('连续 / 密集', pair(dispatch.get('coherent_drains', DASH), dispatch.get('dense_drains', DASH))),
                ('释放批次', dispatch.get('release_drains'))])
        extras = [(k,v) for k,v in data['extra'] if k not in
                  ('截图后端','截图等待(ms)','截图帧龄(ms)','截图回退原因')]
        extras.sort(key=lambda kv: not any(t in kv[0] for t in ('耗时','延迟','频率','帧率','ms','FPS')))
        for i in range(0, len(extras), 7):
            yield card(f'任务遥测  /  {1+i//7:02d}', PURPLE, extras[i:i+7])


def large_display(g):
    # 使用游戏客户区的物理像素，窗口化时也按实际可用空间布局。
    return g.width >= 2304 and g.height >= 1296


def log_rect(g, gap):
    """日志与原 HUD 并排，窄窗口没有足够宽度时放在 HUD 上方。"""
    w, h = g.width-2*gap, g.height-2*gap
    x = HUD_WIDTH+gap if g.client_rect() else 0
    bottom = h
    if w-x < 320 and x:
        x = 0
        bottom -= HUD_XYZ_HEIGHT+gap
    height = min(282 if large_display(g) else HUD_XYZ_HEIGHT, bottom-110)
    if height >= 72:
        return x, bottom-height, w-x, height


DETAIL_MIN = 448


def grid(g, gap):
    """通栏总览，下方沿两侧分布，给原 HUD 和底部日志留空。"""
    w, h = g.width-2*gap, g.height-2*gap
    protected = HUD_XYZ_HEIGHT + gap if g.client_rect() else 0
    logs = log_rect(g, gap)
    available = min(h-protected, logs[1]-gap) if logs else h-protected
    top = min(282 if large_display(g) else 226, max(210, h//4), available)
    if top < 75:
        return
    yield 0, 0, w, top
    space = available-top-gap
    if space < 182:
        return
    if w < 2*DETAIL_MIN + gap:
        yield 0, top+gap, min(w, 468), space
        return
    width = min(468, max(DETAIL_MIN, w//3))
    yield 0, top+gap, width, space
    yield w-width, top+gap, width, space
