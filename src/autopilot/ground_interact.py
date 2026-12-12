"""Reusable ground precision alignment & interaction controller.

Designed to be shared across Egg Thief, Chests, Mining, and Woodcutting tasks:
1. Pre-drop hover offset: positions the mount 0.3-0.5m behind the target along
   the facing direction so the slight forward shift upon dismount lands the
   character facing the target with the interact prompt immediately visible.
2. Post-landing heading sync: performs a short W tap (0.08s) leveraging the
   post-dismount 0-45 deg character-to-camera auto-alignment to lock character
   facing onto camera heading.
3. Distance-aware WASD approach + 4-directional recovery taps with re-localization
   so occluded or off-angle targets can still trigger the interact keycap.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class GroundInteractConfig:
    pre_drop_lead_m: float = 0.40
    sync_w_hold_s: float = 0.06
    sync_w_wall_s: float = 0.45
    approach_threshold_m: float = 1.00
    max_adjusts: int = 10
    max_interacts: int = 3
    four_dir_keys: tuple[str, ...] = ('w', 'd', 's', 'a')


def compute_pre_drop_hover_target(
    target_xy: tuple[float, float] | list[float],
    heading_deg: float | None,
    *,
    units: float,
    lead_m: float = 0.40,
) -> list[float]:
    """Return a hover stop point `lead_m` behind target along `heading_deg` (math angle: 0=+x, 90=+y, W=(cos, sin)).

    Matches CruiseTestController.axes['W'] = (cos(a), sin(a)) so the mount hovers
    behind the target along the forward axis, and the slight forward drop shift
    lands the character in front of the target facing it.
    """
    tx, ty = float(target_xy[0]), float(target_xy[1])
    if heading_deg is None or not math.isfinite(heading_deg) or lead_m <= 0.0 or units <= 0.0:
        return [tx, ty]
    rad = math.radians(float(heading_deg))
    fwd_x = math.cos(rad)
    fwd_y = math.sin(rad)
    offset = float(lead_m) * float(units)
    return [tx - fwd_x * offset, ty - fwd_y * offset]


def execute_heading_sync_tap(flight, *, hold_s: float = 0.08, max_wall_s: float = 0.45, screen_guard=None) -> dict:
    """Short W tap right after dismount to align character heading with camera heading."""
    from src.autopilot.precision_arrival import execute_ground_turn_tap

    return execute_ground_turn_tap(
        flight,
        0,
        key='w',
        duration=float(hold_s),
        max_wall_seconds=float(max_wall_s),
        screen_guard=screen_guard,
    )


def estimate_post_dismount_camera_heading(
    air_camera_heading: float | None,
    ground_arrow_heading: float | None,
    *,
    max_lag_deg: float = 45.0,
) -> float | None:
    """Analytically compute post-dismount camera heading without pressing W.

    On dismount/landing, the game smoothly auto-rotates the camera from
    `air_camera_heading` toward `ground_arrow_heading` along the shorter arc
    (delta in [-180, +180]), leaving a proportional residual lag:
      lag = (max_lag_deg / 180.0) * delta = 0.25 * delta
    so 0 deg -> 0 deg lag, 90 deg -> 22.5 deg lag, 180 deg -> 45 deg lag.
    """
    has_arrow = ground_arrow_heading is not None and math.isfinite(float(ground_arrow_heading))
    has_air = air_camera_heading is not None and math.isfinite(float(air_camera_heading))
    if not has_arrow:
        return float(air_camera_heading) % 360.0 if has_air else None
    arrow = float(ground_arrow_heading) % 360.0
    if not has_air:
        return arrow
    air = float(air_camera_heading) % 360.0
    delta = ((arrow - air + 180.0) % 360.0) - 180.0
    lag = (float(max_lag_deg) / 180.0) * delta
    return (arrow - lag) % 360.0


def pick_ground_recovery_key(
    attempt: int,
    pos: tuple[float, float] | list[float],
    target_xy: tuple[float, float] | list[float],
    axes,
    *,
    arrow_heading: float | None = None,
    force_directional: bool = False,
    cfg: GroundInteractConfig = GroundInteractConfig(),
) -> str:
    """Select ground recovery tap key:
    - attempt 0 (or force_directional when still far from target): directional tap toward target
    - attempt >= 1 near target: 4-directional clockwise WASD sweep (W/D/S/A) to orbit/face around target
    """
    if (attempt <= 0 or force_directional) and axes is not None:
        from src.autopilot.precision_arrival import pick_facing_key
        key = pick_facing_key(pos, target_xy, axes, arrow_heading=arrow_heading, attempt=0 if force_directional else attempt)
        if key:
            return key
    idx = max(0, int(attempt) - 1) % len(cfg.four_dir_keys)
    return cfg.four_dir_keys[idx]
