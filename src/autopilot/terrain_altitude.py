"""3D 融合地形高度实时闭环：维护绝对高度 Z 估计、航点净空修偏、巡航前瞻防撞爬升与落地重置。

2026-12-02 真机 380 帧 Unity 世界枢轴 (x, y, z) 实测标定参数：
- 原地起飞: ΔY = +4.03 m
- 原地上升: ΔY = +8.74 * t - 3.00 m  (稳态 8.74 m/s, 死区 0.34 s)
- 原地下降: ΔY = -8.72 * t + 3.18 m  (稳态 8.72 m/s, 死区 0.36 s)
- 边飞边升: ΔY = +6.21 * t - 1.72 m  (稳态 6.21 m/s, 死区 0.28 s)
- 边飞边降: ΔY = -6.06 * t + 1.15 m  (稳态 6.06 m/s, 死区 0.19 s)
"""
from __future__ import annotations

import math
from pathlib import Path

from src.map.elevation import load_elevation_field, sample_elevation
from .geometry import unit

# 2026-12-02 实测标定垂速与起停惯性死区（按 900 速坐骑为线路库统一基准）
VERTICAL_REF_HUD_SPEED = 900.0
VERTICAL_SPEED_SCALE_MIN = 0.55
VERTICAL_SPEED_SCALE_MAX = 1.85
STOP_ASCEND_MPS = 8.74
STOP_ASCEND_DEADBAND_S = 0.34
STOP_DESCEND_MPS = 8.72
STOP_DESCEND_DEADBAND_S = 0.36
SMOOTH_ASCEND_MPS = 6.21
SMOOTH_ASCEND_DEADBAND_S = 0.28
SMOOTH_DESCEND_MPS = 6.06
SMOOTH_DESCEND_DEADBAND_S = 0.19

# 兼容旧引用常量
CLIMB_MPS = 0.5 * (STOP_ASCEND_MPS + STOP_DESCEND_MPS)
SMOOTH_RATIO = 0.5 * (SMOOTH_ASCEND_MPS / STOP_ASCEND_MPS + SMOOTH_DESCEND_MPS / STOP_DESCEND_MPS)
SMOOTH_CLIMB_MPS = 0.5 * (SMOOTH_ASCEND_MPS + SMOOTH_DESCEND_MPS)

WP_TARGET_AGL = 35.0              # 航点目标离地高度（m）
MID_MIN_AGL = 15.0                # 航段中段最低净空（m）
CRUISE_GUARD_MIN_AGL = 12.0       # 巡航前瞻触发自动补爬升的净空阈值（m）
CRUISE_GUARD_RECOVER_AGL = 20.0   # 触发自动补爬升后的目标净空（m）
CRUISE_OBS_MIN_CLEAR_M = 6.5      # 巡航前瞻针对建筑/全高巨树顶高的最低净空（m）
CRUISE_OBS_RECOVER_CLEAR_M = 11.0 # 触发防撞爬升后距建筑/树顶的目标净空（m）
TAKEOFF_BASE_AGL = 4.03           # 起飞/落地重新起飞的实测离地基准（m）

# 绝对 Z 观测（如追踪距离反解）准入上限
ABS_Z_MAX_SIGMA_M = 30.0          # 观测 1σ 上限，超过视为不可信
ABS_Z_MAX_JUMP_M = 40.0           # 相对当前估计的最大跳变；覆盖 2s 内 8.74 m/s 合法最快变化（约 17.5m）的余量

# 绝对 Z 估计自身的不确定度（1σ，米）：地面重置初值 + 升降死推算累积
ABS_Z_SIGMA_GROUND_M = 2.0        # 地面重置后的初始 1σ：地形采样 + 起飞基准误差
ABS_Z_SIGMA_RATE_PER_SEC = 0.15   # 升降死推算每秒累积的 σ，约为 8.74 m/s 的 1.7%
ABS_Z_SIGMA_UNKNOWN_M = 10.0      # 观测 σ 未知时的保守值


def vertical_speed_scale(hud_speed: float | None = None, *, satiety_ratio: float = 1.0) -> float:
    """按 900 速基准与当前有效 HUD 坐骑速度 × 饱食度计算垂直速度缩放倍率。"""
    if hud_speed is None:
        return 1.0
    try:
        panel = float(hud_speed)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(panel) or panel <= 0.0:
        return 1.0
    try:
        sat = float(satiety_ratio)
    except (TypeError, ValueError):
        sat = 1.0
    if not math.isfinite(sat) or not (0.5 <= sat <= 1.0):
        sat = 1.0
    eff = max(300.0, panel * sat)
    return max(VERTICAL_SPEED_SCALE_MIN, min(VERTICAL_SPEED_SCALE_MAX, eff / VERTICAL_REF_HUD_SPEED))


def _clamp_speed_scale(speed_scale: float) -> float:
    try:
        s = float(speed_scale)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(s) or s <= 0.0:
        return 1.0
    return max(VERTICAL_SPEED_SCALE_MIN, min(VERTICAL_SPEED_SCALE_MAX, s))


def _vertical_params(sign: float, mode: str) -> tuple[float, float]:
    """返回 (稳态垂速 m/s, 起停死区秒数)。"""
    is_smooth = (mode == 'smooth')
    if sign >= 0:
        return (SMOOTH_ASCEND_MPS, SMOOTH_ASCEND_DEADBAND_S) if is_smooth else (STOP_ASCEND_MPS, STOP_ASCEND_DEADBAND_S)
    return (SMOOTH_DESCEND_MPS, SMOOTH_DESCEND_DEADBAND_S) if is_smooth else (STOP_DESCEND_MPS, STOP_DESCEND_DEADBAND_S)


def vertical_delta_m(signed_seconds: float, mode: str = 'stop', *, speed_scale: float = 1.0) -> float:
    """给定带符号按键时长（正=升，负=降）计算实际高度变化（米，含起停死区与坐骑速度缩放）。"""
    if not math.isfinite(signed_seconds) or abs(signed_seconds) <= 1e-4:
        return 0.0
    sign = 1.0 if signed_seconds > 0 else -1.0
    rate, dead = _vertical_params(sign, mode)
    scale = _clamp_speed_scale(speed_scale)
    eff = max(0.0, abs(signed_seconds) - dead)
    return sign * eff * (rate * scale)


def vertical_seconds_for_delta(delta_m: float, mode: str = 'stop', *, speed_scale: float = 1.0) -> float:
    """给定目标高度变化（米，正=升，负=降）反算所需按键时长（秒，含起停死区与坐骑速度缩放）。"""
    if not math.isfinite(delta_m) or abs(delta_m) < 0.5:
        return 0.0
    sign = 1.0 if delta_m > 0 else -1.0
    rate, dead = _vertical_params(sign, mode)
    scale = _clamp_speed_scale(speed_scale)
    return sign * (abs(delta_m) / max(0.5, rate * scale) + dead)


def scale_authored_altitude_seconds(
    signed_seconds: float,
    mode: str = 'stop',
    *,
    speed_scale: float = 1.0,
    max_seconds: float = 22.0,
) -> float:
    """将按 900 速基准编排的航点升降秒数折算为当前坐骑速度下的等高度按键时长（秒）。"""
    if not math.isfinite(signed_seconds) or abs(signed_seconds) <= 1e-4:
        return 0.0
    scale = _clamp_speed_scale(speed_scale)
    if abs(scale - 1.0) < 1e-4:
        return round(float(signed_seconds), 2)
    sign = 1.0 if signed_seconds > 0 else -1.0
    target_m = vertical_delta_m(float(signed_seconds), mode, speed_scale=1.0)
    if abs(target_m) >= 0.5:
        out = vertical_seconds_for_delta(target_m, mode, speed_scale=scale)
    else:
        out = float(signed_seconds) / scale
    lim = max(1.0, float(max_seconds))
    out = sign * min(lim, abs(out))
    return round(out, 2)


def smooth_remaining_to_stop_seconds(remaining_smooth_s: float, direction: str = 'ascend') -> float:
    """将剩余边飞边调时长按实测物理模型折算为等效原地补按时长（秒）。"""
    if not math.isfinite(remaining_smooth_s) or remaining_smooth_s <= 0.05:
        return 0.0
    sign = 1.0 if direction == 'ascend' else -1.0
    rate_sm, _ = _vertical_params(sign, 'smooth')
    rate_st, dead_st = _vertical_params(sign, 'stop')
    # 边飞边调已处于稳态，剩余高度按稳态垂速算；原地补按需重新起步，补足原地起停死区
    rem_m = remaining_smooth_s * rate_sm
    return max(0.0, rem_m / rate_st + dead_st)


def effective_waypoint_altitude_seconds(entry: dict) -> float:
    """统一读取航点的升降秒数（兼容旧 altitude_seconds 与新版 actions 动作流）。"""
    if not isinstance(entry, dict):
        return 0.0
    acts = entry.get('actions') or []
    if acts:
        total = 0.0
        for act in acts:
            if not isinstance(act, dict):
                continue
            kind = act.get('kind')
            if kind == 'ascend':
                total += float(act.get('seconds') or 0.0)
            elif kind == 'descend':
                total -= float(act.get('seconds') or 0.0)
        if abs(total) > 1e-4:
            return total
    return float(entry.get('altitude_seconds') or 0.0)


class TerrainAltitudeLoop:
    """基于 256×256 融合地形的实时高度软闭环控制器。"""

    def __init__(
        self,
        data_root: Path | str | None,
        map_id: str | None,
        start_xy: tuple[float, float] | None = None,
        boosts_enabled: bool = True,
        speed_scale: float = 1.0,
    ):
        self.field = None
        self.enabled = False
        # 仅控制巡航自动补升派发；绝对 Z 观测/实时估计与 HUD 预览始终可用。
        self.boosts_enabled = bool(boosts_enabled)
        self.speed_scale = _clamp_speed_scale(speed_scale)
        self.upm = 3.2768
        self.ceiling_z = 9999.0
        self.est_z: float | None = None
        self.z_sigma: float | None = None  # 绝对 Z 估计的 1σ（米）；None 表示未知
        self._active_vertical: tuple[float, float, str] | None = None  # (sign, started_at, mode)
        self.boosts = 0
        self.trims = 0
        self.resets = 0
        self.z_corrections = 0
        self.events: list[dict] = []
        self._last_check_at = -1e9
        self._boost_cooldown_until = -1e9
        self._nav = None

        if data_root and map_id:
            try:
                field = load_elevation_field(Path(data_root), str(map_id))
                if field is not None:
                    self.field = field
                    self.enabled = True
                    from src.map.terrain import resolve_map_units_per_meter; self.upm = resolve_map_units_per_meter(str(map_id), Path(data_root))
                    if field.get('ceiling_z') is not None and math.isfinite(float(field['ceiling_z'])):
                        self.ceiling_z = float(field['ceiling_z'])
            except Exception:
                self.enabled = False
            try:
                from src.map.nav_astar import get_nav_astar
                self._nav = get_nav_astar(Path(data_root), str(map_id))
            except Exception:
                self._nav = None
        if self.enabled and start_xy is not None:
            self.reset_at_ground(start_xy, reason='departure_init')

    def ground_z(self, xy: tuple[float, float]) -> float | None:
        if not self.enabled or self.field is None:
            return None
        v = sample_elevation(self.field, float(xy[0]), float(xy[1]))
        return float(v) if v is not None and math.isfinite(v) else None

    def obstacle_top_z(self, xy: tuple[float, float], *, corridor_m: float = 6.0) -> tuple[float | None, bool]:
        """返回 (3D建筑+全高树顶高, 是否贴近空气墙)；未加载 3D 碰撞图时回退地表高度。"""
        if self._nav is not None:
            try:
                o_top, _g_top, near_aw = self._nav.sample_air_obstacle_top(float(xy[0]), float(xy[1]), corridor_m=corridor_m)
                if math.isfinite(o_top):
                    return o_top, near_aw
            except Exception:
                pass
        return self.ground_z(xy), False

    def _record(self, event: dict):
        self.events.append(event)
        if len(self.events) > 40:
            del self.events[:-40]

    def reset_at_ground(self, xy: tuple[float, float], *, reason: str = 'ground_reset') -> float | None:
        g = self.ground_z(xy)
        if g is None:
            return self.est_z
        self.est_z = min(self.ceiling_z, g + TAKEOFF_BASE_AGL)
        self.z_sigma = ABS_Z_SIGMA_GROUND_M
        self.resets += 1
        self._record(dict(event=reason, x=round(xy[0], 1), y=round(xy[1], 1),
                          ground_z=round(g, 1), est_z=round(self.est_z, 1)))
        return self.est_z

    def _clamp_z(self, z: float, xy: tuple[float, float] | None) -> float:
        g = self.ground_z(xy) if xy is not None else None
        lo = (g + 2.0) if g is not None else -1000.0
        return max(lo, min(self.ceiling_z, z))

    def begin_vertical(self, sign: float, started_at: float, mode: str = 'smooth'):
        """记录正在进行中的平滑/原地升降起点，供实时高度查询连续插值。"""
        if sign != 0 and math.isfinite(started_at):
            self._active_vertical = (1.0 if sign > 0 else -1.0, float(started_at), mode)

    def end_vertical(self):
        self._active_vertical = None

    def set_speed_scale(self, hud_speed: float | None = None, *, satiety_ratio: float = 1.0) -> float:
        """按实时 HUD 坐骑速度 × 饱食度刷新垂直速度缩放倍率。"""
        self.speed_scale = vertical_speed_scale(hud_speed, satiety_ratio=satiety_ratio)
        return self.speed_scale

    def live_est_z(self, now: float | None = None) -> float | None:
        """返回含进行中升降实时插值的瞬时高度 Z，消除爬升期间高度冻结与结束跳变。"""
        if self.est_z is None:
            return None
        act = self._active_vertical
        if act is None or now is None:
            return self.est_z
        sign, started_at, mode = act
        elapsed = max(0.0, min(22.0, float(now) - started_at))
        return self._clamp_z(self.est_z + vertical_delta_m(sign * elapsed, mode, speed_scale=self.speed_scale), None)

    def on_stationary_vertical(self, signed_held_seconds: float, xy: tuple[float, float] | None = None):
        self._active_vertical = None
        if not self.enabled or not math.isfinite(signed_held_seconds):
            return
        if self.est_z is None and xy is not None:
            self.reset_at_ground(xy, reason='lazy_init')
        if self.est_z is None:
            return
        self.est_z = self._clamp_z(
            self.est_z + vertical_delta_m(signed_held_seconds, 'stop', speed_scale=self.speed_scale), xy
        )
        if self.z_sigma is not None:
            self.z_sigma += ABS_Z_SIGMA_RATE_PER_SEC * abs(signed_held_seconds)

    def on_smooth_vertical(self, signed_held_seconds: float, xy: tuple[float, float] | None = None):
        self._active_vertical = None
        if not self.enabled or not math.isfinite(signed_held_seconds):
            return
        if self.est_z is None and xy is not None:
            self.reset_at_ground(xy, reason='lazy_init')
        if self.est_z is None:
            return
        self.est_z = self._clamp_z(
            self.est_z + vertical_delta_m(signed_held_seconds, 'smooth', speed_scale=self.speed_scale), xy
        )
        if self.z_sigma is not None:
            self.z_sigma += ABS_Z_SIGMA_RATE_PER_SEC * abs(signed_held_seconds)

    def observe_absolute_z(
        self,
        z: float,
        *,
        xy: tuple[float, float] | None = None,
        at: float | None = None,
        sigma: float | None = None,
        source: str = 'tracked_range',
        max_sigma: float = ABS_Z_MAX_SIGMA_M,
        max_jump: float = ABS_Z_MAX_JUMP_M,
    ) -> bool:
        """按 σ 逆方差融合一次绝对 Z 观测（如追踪距离反解），采纳返回 True，拒绝返回 False。

        仅允许控制线程调用；本方法不加锁，与 begin_vertical/live_est_z 等方法的
        线程边界由调用方保证（与高度环其余接口一致）。

        拒绝条件：升降插值进行中（``_active_vertical`` 非空，避免与 end_vertical
        的整段 delta 双重计数）；z 非有限；sigma 非有限或为负、超过 max_sigma；
        at 非有限；观测经 _clamp_z 限幅后与 live_est_z(at) 的差超过 max_jump
        （离群观测，避免一次性把估计拉飞）。sigma 缺省按
        ``ABS_Z_SIGMA_UNKNOWN_M`` 保守处理。

        采纳时按逆方差加权：w=1/σ²，est=(est*w_e+obs*w_o)/(w_e+w_o)，
        融合后 σ=sqrt(1/(w_e+w_o))。估计或 σ 未知时直接采纳观测。
        """
        if self._active_vertical is not None:
            return False
        if not math.isfinite(z):
            return False
        if sigma is not None and (not math.isfinite(sigma) or sigma < 0.0 or sigma > max_sigma):
            return False
        if at is not None and not math.isfinite(at):
            return False
        z_obs = self._clamp_z(float(z), xy)
        est_live = self.live_est_z(at)
        if est_live is not None and abs(z_obs - est_live) > max_jump:
            return False
        sigma_obs = float(sigma) if sigma is not None else ABS_Z_SIGMA_UNKNOWN_M
        est_before = self.est_z
        sigma_before = self.z_sigma
        if est_before is None or sigma_before is None:
            self.est_z = z_obs
            self.z_sigma = sigma_obs
            weight_obs = 1.0
        else:
            # 1e-9 下限仅防御 σ=0 的除零；正常观测远大于该值。
            w_e = 1.0 / max(float(sigma_before), 1e-9) ** 2
            w_o = 1.0 / max(sigma_obs, 1e-9) ** 2
            self.est_z = (est_before * w_e + z_obs * w_o) / (w_e + w_o)
            self.z_sigma = math.sqrt(1.0 / (w_e + w_o))
            weight_obs = w_o / (w_e + w_o)
        self.z_corrections += 1
        self._record(dict(
            event='absolute_z',
            source=source,
            z=round(z_obs, 1),
            sigma=round(float(sigma), 2) if sigma is not None else None,
            at=round(float(at), 2) if at is not None else None,
            est_before=round(est_before, 2) if est_before is not None else None,
            z_obs=round(z_obs, 2),
            sigma_obs=round(sigma_obs, 2),
            sigma_est_before=round(sigma_before, 2) if sigma_before is not None else None,
            z_after=round(self.est_z, 2),
            sigma_after=round(self.z_sigma, 2),
            weight_obs=round(weight_obs, 3),
        ))
        return True

    def leg_max_ground(self, a_xy: tuple[float, float], b_xy: tuple[float, float]) -> float | None:
        if not self.enabled:
            return None
        dist_m = math.hypot(b_xy[0] - a_xy[0], b_xy[1] - a_xy[1]) / self.upm
        steps = max(4, int(math.ceil(dist_m / 8.0)))
        max_g = None
        for s in range(steps + 1):
            t = s / steps
            g = self.ground_z((a_xy[0] + (b_xy[0] - a_xy[0]) * t, a_xy[1] + (b_xy[1] - a_xy[1]) * t))
            if g is not None:
                max_g = g if max_g is None else max(max_g, g)
        return max_g

    def leg_max_obstacle(self, a_xy: tuple[float, float], b_xy: tuple[float, float]) -> float | None:
        if not self.enabled:
            return None
        dist_m = math.hypot(b_xy[0] - a_xy[0], b_xy[1] - a_xy[1]) / self.upm
        steps = max(4, int(math.ceil(dist_m / 6.0)))
        max_o = None
        for s in range(steps + 1):
            t = s / steps
            pt = (a_xy[0] + (b_xy[0] - a_xy[0]) * t, a_xy[1] + (b_xy[1] - a_xy[1]) * t)
            o, _ = self.obstacle_top_z(pt, corridor_m=6.0)
            if o is not None:
                max_o = o if max_o is None else max(max_o, o)
        return max_o

    def trim_waypoint_seconds(
        self,
        route: list[dict],
        index: int,
        planned_seconds: float,
        mode: str,
        cur_xy: tuple[float, float],
    ) -> float:
        """评估航点显式升降与估算 3D 地形/建筑/全高树净空的关系。

        安全原则：绝不静默反转用户显式升降方向、不加长显式动作、也不归零跳过显式动作；
        仅在估算模型认为存在净空冲突时单列告警事件，巡航自动补升仍由独立链路负责。
        """
        if (not self.enabled or self.est_z is None or index + 1 >= len(route)
                or route[index + 1].get('ground_arrival') or abs(planned_seconds) < 1e-6):
            return planned_seconds
        nxt = route[index + 1]
        nxt_xy = (float(nxt['x']), float(nxt['y']))
        nxt_g = self.ground_z(nxt_xy)
        leg_g = self.leg_max_ground(cur_xy, nxt_xy)
        leg_o = self.leg_max_obstacle(cur_xy, nxt_xy)
        if nxt_g is None:
            return planned_seconds
        min_safe_z = max(
            (leg_g if leg_g is not None else nxt_g) + MID_MIN_AGL,
            (leg_o + CRUISE_OBS_MIN_CLEAR_M) if leg_o is not None else -1e9,
        )
        projected_z = self.est_z + vertical_delta_m(planned_seconds, mode, speed_scale=self.speed_scale)
        if projected_z < min_safe_z:
            self._record(dict(
                event='trim_clearance_conflict',
                cursor=index,
                mode=mode,
                planned=round(planned_seconds, 2),
                est_z=round(self.est_z, 1),
                projected_z=round(projected_z, 1),
                min_safe_z=round(min_safe_z, 1),
                leg_obs_top=round(leg_o, 1) if leg_o is not None else None,
            ))
        return planned_seconds

    def check_cruise_clearance(
        self,
        now: float,
        xy: tuple[float, float],
        heading_deg: float,
    ) -> tuple[float, float, float] | None:
        """巡航前瞻（0m/14m/28m/42m）：同时检测裸地净空(<12m)与3D建筑/全高树顶净空(<6.5m)，不足时自动平滑补爬升。"""
        if not self.enabled or self.est_z is None:
            return None
        if now - self._last_check_at < 0.5 or now < self._boost_cooldown_until:
            return None
        self._last_check_at = now
        ux, uy = unit(heading_deg)
        ahead_g = None
        ahead_o = None
        near_air_wall = False
        for d_m in (0.0, 14.0, 28.0, 42.0):
            px = xy[0] + ux * d_m * self.upm
            py = xy[1] + uy * d_m * self.upm
            g = self.ground_z((px, py))
            if g is not None:
                ahead_g = g if ahead_g is None else max(ahead_g, g)
            o, aw = self.obstacle_top_z((px, py), corridor_m=6.0)
            if o is not None:
                ahead_o = o if ahead_o is None else max(ahead_o, o)
            if aw:
                near_air_wall = True
        if ahead_g is None and ahead_o is None:
            return None
        g_ref = ahead_g if ahead_g is not None else (ahead_o or 0.0)
        o_ref = ahead_o if ahead_o is not None else g_ref
        clear_g = self.est_z - g_ref
        clear_o = self.est_z - o_ref
        need_g = max(0.0, CRUISE_GUARD_RECOVER_AGL - clear_g) if clear_g < CRUISE_GUARD_MIN_AGL else 0.0
        need_o = max(0.0, CRUISE_OBS_RECOVER_CLEAR_M - clear_o) if clear_o < CRUISE_OBS_MIN_CLEAR_M else 0.0
        need_m = max(need_g, need_o)
        if need_m <= 0.1:
            return None
        if self.est_z >= self.ceiling_z - 2.0:
            return None
        boost_m = min(self.ceiling_z - self.est_z, need_m)
        boost_s = round(max(0.8, min(5.5, vertical_seconds_for_delta(boost_m, 'smooth', speed_scale=self.speed_scale))), 1)
        self._boost_cooldown_until = now + boost_s + 2.8
        self.boosts += 1
        trigger_by = 'obstacle_3d' if need_o > need_g else 'terrain'
        effective_clear = min(clear_g, clear_o)
        effective_top = max(g_ref, o_ref)
        self._record(dict(event='cruise_boost', trigger=trigger_by, x=round(xy[0], 1), y=round(xy[1], 1),
                          est_z=round(self.est_z, 1), ahead_ground_z=round(g_ref, 1),
                          ahead_obs_z=round(o_ref, 1), clearance_m=round(effective_clear, 1),
                          near_air_wall=near_air_wall, boost_s=boost_s))
        return boost_s, effective_clear, effective_top

    def summary(self) -> dict:
        return dict(
            enabled=self.enabled,
            boosts_enabled=self.boosts_enabled,
            speed_scale=round(self.speed_scale, 3),
            est_z=round(self.est_z, 1) if self.est_z is not None else None,
            z_sigma=round(self.z_sigma, 2) if self.z_sigma is not None else None,
            boosts=self.boosts,
            trims=self.trims,
            resets=self.resets,
            z_corrections=self.z_corrections,
            events=self.events[-20:],
        )
