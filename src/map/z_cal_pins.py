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


DEFAULT_TRUSTED_Z_RADIUS_M = 35.0


def find_z_cal_pin_candidates(
    root: Path | None,
    map_id: str | None,
    player_xy: tuple[float, float],
    *,
    max_radius_m: float = DEFAULT_TRUSTED_Z_RADIUS_M,
    min_radius_m: float = 0.0,
    preferred_max_z: float | None = None,
    limit: int = 5,
) -> list[tuple[ZCalPin, float]]:
    """按玩家当前地图坐标返回半径内的可靠平地锚点 Top-K 候选，返回 [(pin, horiz_dist_m), ...]。

    - 严格只返回离线可靠平地库中的点，不做裸高程兜底。
    - 脚下（水平距 0m）不是盲区，0~35m 最佳。
    - 若传入 ``preferred_max_z``，优先排低于该高程的锚点（其次再按水平距离升序）。
    """
    px, py = float(player_xy[0]), float(player_xy[1])
    if not (math.isfinite(px) and math.isfinite(py)):
        return []
    upm, pins = load_z_cal_pins(root, map_id)
    if not pins:
        return []
    max_r = max(0.0, float(max_radius_m))
    min_r = max(0.0, float(min_radius_m))
    pref_z = float(preferred_max_z) if (preferred_max_z is not None and math.isfinite(float(preferred_max_z))) else None
    matched: list[tuple[int, float, ZCalPin]] = []
    for pin in pins:
        dist_m = math.hypot(pin.x - px, pin.y - py) / upm
        if dist_m < min_r or dist_m > max_r:
            continue
        tier = 0 if (pref_z is None or pin.z <= pref_z) else 1
        matched.append((tier, dist_m, pin))
    matched.sort(key=lambda item: (item[0], item[1]))
    cap = max(1, int(limit))
    return [(pin, dist_m) for _, dist_m, pin in matched[:cap]]


def find_safe_takeoff_pin(
    root: Path | None,
    map_id: str | None,
    player_xy: tuple[float, float],
    *,
    max_radius_m: float = DEFAULT_TRUSTED_Z_RADIUS_M,
) -> tuple[ZCalPin, float] | None:
    """判定当前坐标是否落入可信 Z 平地安全起飞区（严格仅用离线平地库）。"""
    cands = find_z_cal_pin_candidates(
        root, map_id, player_xy, max_radius_m=max_radius_m, limit=1
    )
    return cands[0] if cands else None


def find_nearest_z_cal_pin(
    root: Path | None,
    map_id: str | None,
    player_xy: tuple[float, float],
    *,
    max_radius_m: float = 120.0,
) -> tuple[ZCalPin, float] | None:
    """按玩家当前地图坐标查找最近的可靠平地插点，返回 (pin, horiz_dist_m)。"""
    cands = find_z_cal_pin_candidates(
        root, map_id, player_xy, max_radius_m=max_radius_m, limit=1
    )
    return cands[0] if cands else None
