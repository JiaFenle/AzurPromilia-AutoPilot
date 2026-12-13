"""离线筛选的可靠平地插点库：用于「避障后重校准Z」时就近选点插旗反解高度。"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path


@dataclass(frozen=True)
class ZCalPin:
    """单个可靠平地插点（地图坐标 + 已知地面高程米）。"""
    x: float
    y: float
    z: float


@lru_cache(maxsize=8)
def _load_catalog_cached(path_str: str) -> tuple[float, tuple[ZCalPin, ...]]:
    p = Path(path_str)
    if not p.exists():
        return 1.0, ()
    try:
        raw = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return 1.0, ()
    upm = float(raw.get('units_per_meter') or 1.0)
    if not math.isfinite(upm) or upm <= 0:
        upm = 1.0
    pts: list[ZCalPin] = []
    for row in raw.get('points') or ():
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        try:
            x, y, z = float(row[0]), float(row[1]), float(row[2])
        except (TypeError, ValueError):
            continue
        if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
            pts.append(ZCalPin(x=x, y=y, z=z))
    return upm, tuple(pts)


def load_z_cal_pins(root: Path | None, map_id: str | None) -> tuple[float, tuple[ZCalPin, ...]]:
    """加载指定地图的可靠平地插点库，返回 (units_per_meter, pins)。"""
    if not map_id:
        return 1.0, ()
    candidates = []
    if root is not None:
        candidates.append(Path(root) / 'assets' / 'map' / f'z_cal_pins_{map_id}.json')
    candidates.append(Path(__file__).resolve().parents[2] / 'assets' / 'map' / f'z_cal_pins_{map_id}.json')
    for cand in candidates:
        if cand.exists():
            return _load_catalog_cached(str(cand.resolve()))
    return 1.0, ()


def find_nearest_z_cal_pin(
    root: Path | None,
    map_id: str | None,
    player_xy: tuple[float, float],
    *,
    max_radius_m: float = 120.0,
) -> tuple[ZCalPin, float] | None:
    """按玩家当前地图坐标查找最近的可靠平地插点，返回 (pin, horiz_dist_m)。"""
    px, py = float(player_xy[0]), float(player_xy[1])
    if not (math.isfinite(px) and math.isfinite(py)):
        return None
    upm, pins = load_z_cal_pins(root, map_id)
    if not pins:
        return None
    best: ZCalPin | None = None
    best_d2 = math.inf
    for pin in pins:
        dx = pin.x - px
        dy = pin.y - py
        d2 = dx * dx + dy * dy
        if d2 < best_d2:
            best_d2 = d2
            best = pin
    if best is None:
        return None
    dist_m = math.sqrt(best_d2) / upm
    if dist_m > float(max_radius_m):
        return None
    return best, dist_m
