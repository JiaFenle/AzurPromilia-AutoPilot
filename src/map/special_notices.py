"""特殊奇波短时通知去重，不修改原始观测、分类或发现分组。"""
from collections import deque
from dataclasses import dataclass
import math

from src.map.special_identity import DAY_OFFSET, corroborated_anchor


@dataclass
class _Notice:
    scope: tuple
    first: float
    site: str | None
    point: tuple | None
    frames: set
    anchored: bool


def _point(value):
    if (isinstance(value, (tuple, list)) and len(value) == 2
            and all(type(coord) in (int, float) and math.isfinite(coord) for coord in value)):
        return tuple(value)
    return None


class SpecialNoticeGate:
    """同批次、同地图、同刷新周期，按首次通知起算五分钟，不滚动续期。"""

    def __init__(self):
        self._recent = deque(maxlen=64)

    def accept(self, record, now, units):
        if not record.get('run_id') or not record.get('map_id'):
            return True
        scope = (record['run_id'], record['map_id'], math.floor((now + DAY_OFFSET) / 86400))
        binding = record.get('fixed_site_binding') or {}
        site = record.get('fixed_site_id')
        point = _point(record.get('position'))
        if binding.get('status') in ('catalog_associated', 'associated'):
            site = site or binding.get('site_id')
            point = point or _point(binding.get('catalog_position')) or _point(binding.get('position'))
        snap = (record.get('bearing_fix') or {}).get('snap') or {}
        if snap.get('status') == 'unique':
            point = point or _point((snap.get('best') or {}).get('position'))
        point = point or _point((record.get('coordinate_anchor') or {}).get('position'))
        # 同地图分组共用实测锚点，旧联合定位写入的远处编号不能拆开连续提醒。
        anchor = corroborated_anchor(record, units)
        if anchor:
            bound = _point(binding.get('catalog_position')) or _point(binding.get('position')) or point
            if not bound or math.dist(bound, anchor) > 2 * units:
                site = None
            point = tuple(anchor)
        if not site and not point:
            return True
        frames = {str(frame) for frame in record.get('co_frame_buoy_ids') or () if frame is not None}
        if record.get('frame_id') is not None:
            frames.add(str(record['frame_id']))
        elif record.get('first_seen') is not None:
            frames.add(('time', record['first_seen']))
        for entry in reversed(self._recent):
            if entry.scope != scope or not 0 <= now - entry.first <= 300 or frames & entry.frames:
                continue
            if anchor and entry.anchored and math.dist(point, entry.point) > 2 * units:
                continue
            if site and entry.site:
                if site != entry.site:
                    continue
            elif (not point or not entry.point or type(units) not in (float, int) or not math.isfinite(units)
                  or units <= 0 or math.dist(point, entry.point) > 5 * units):
                continue
            if anchor:
                entry.point, entry.anchored = point, True
            entry.site = site or entry.site
            entry.frames.update(frames)
            return False
        self._recent.append(_Notice(scope, now, site, point, frames, bool(anchor)))
        return True
