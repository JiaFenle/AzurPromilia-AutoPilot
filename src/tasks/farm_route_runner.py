"""刷怪 / 刷闪线路独立执行引擎 v2（多据点电子围栏 + 配队打轴 + 角色技能 CD + 遇闪分级响应）。

核心能力：
1. 逐航点多电子围栏：支持在单条线路上串接多个刷怪/刷闪据点（每个据点独立围栏半径、驻留时长、无怪提前离开），
   未设围栏的航点自动作为赶路途经点；若未单独设点则兼容整线单围栏/多点闭环模式。
2. 真正配队打轴：支持 1/2/3 切人 + Q/E/R/普攻/Shift/F拾取/停顿(0.5s/1s) 任意编排，支持按角色配置 Q/E/R 冷却秒数
   （未填 CD 直接滚键盘，填了 CD 在冷却期间自动跳过或补普攻）。
3. 两种用途与两种线路循环：
   - shiny（刷闪）：双源监控（小地图 CNN v6 + 近距 3D 浮标 CNN/模板），确认命中立刻停手升空响铃停机。
   - farm（纯刷怪）：持续按轴清怪循环。
   - loop_mode='once'：跑完本线所有据点后干净交棒给巡航队列中的下一条线路（配合 10 分钟刷新冷却跨 TP 循环）。
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np


_VALID_ROTATION_TOKENS = frozenset(("lmb", "lmb_hold", "q", "e", "r", "shift", "f", "1", "2", "3", "wait05", "wait1"))


def _dispatch_lmb_hold(task, hold_s: float = 0.65, *, screen_guard=None) -> bool:
    """重击：长按鼠标左键（默认 0.65s）。"""
    if callable(screen_guard) and screen_guard() is False:
        return False
    if getattr(task, '_cloud_game', None):
        return task.interaction.click(960, 540, delay=max(.25, min(2., float(hold_s))))
    try:
        import ctypes
        u32 = ctypes.windll.user32
        u32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
        time.sleep(max(0.25, min(2.0, float(hold_s))))
        return True
    except Exception:
        return False
    finally:
        try:
            import ctypes
            ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP
        except Exception:
            pass


def _play_shiny_chime(task) -> None:
    """严格遵循设置里的特殊奇波提示音开关：未开启则完全静音，开启时复用同一套提示音。"""
    try:
        from skibo.desktop import resource_root
        from skibo.special_kibo_alarm import SpecialKiboAlarm
        alarm = SpecialKiboAlarm(task.storage_root, resource_root(), readonly=True)
        try:
            state = alarm.read()
            if not state.get("enabled"):
                return
            alarm.test_play()
        finally:
            alarm.close()
    except Exception:
        return


class _FarmPlanFLocalizer:
    """速度/精度自适应定位封装（统一复用 AdaptiveModeLocalizer）：
    - 慢速步行/静止/近距精校（<=8m/s）自动以方案 D（4 通道 Lab+梯度 + Huber 鲁棒加权）为主力，
      压低特效与图标遮挡，消除单帧跳偏又跳回；
    - 骑陆行坐骑高速奔跑（>8m/s）自动切换方案 F（FFT 相位相关 + 亚像素精修 + SIFT/E 兜底）；
    - 偶发极端遮挡时降级陆行双层快层兜底，并用速度感知跳变共识门控拦截单帧毛刺。
    """

    def __init__(self, ground_loc, phase_f_loc, *, units_per_meter: float = 3.2768, adaptive_loc=None):
        self.ground = ground_loc
        self.phase_f = phase_f_loc
        self.adaptive = adaptive_loc
        self.units = max(0.5, float(units_per_meter or 3.2768))
        self._last_t = 0.0
        self._miss_streak = 0
        self._last_wide_t = 0.0
        self._pending_jump: tuple[float, float, float] | None = None
        self._ground_pending_jump: tuple[float, float, float] | None = None
        self.last_backend = "direct_d"

    def _current_speed_m_s(self) -> float:
        if self.ground is not None:
            sp = getattr(self.ground, "_speed_u_s", None)
            if isinstance(sp, (int, float)) and math.isfinite(sp) and sp > 0:
                return float(sp) / self.units
        return 0.0

    def _clear_pending_jumps(self) -> None:
        self._pending_jump = None
        self._ground_pending_jump = None
        if self.adaptive is not None and hasattr(self.adaptive, "_pending_jump"):
            try:
                self.adaptive._pending_jump = None
            except Exception:
                pass

    def reset_after_teleport(self) -> None:
        """传送或复活落地后清空历史位姿缓存，强制下一帧按新落点重新定位。"""
        self._last_t = 0.0
        self._miss_streak = 0
        self._last_wide_t = 0.0
        self._clear_pending_jumps()
        if self.ground is not None:
            try:
                self.ground._last_pos = None
                self.ground._last_t = 0.0
                self.ground._blind_since = None
            except Exception:
                pass

    def _accept_position(
        self,
        px: float,
        py: float,
        prior,
        captured_at: float,
        *,
        source: str = "primary",
        flight_mode: bool = False,
    ) -> bool:
        """速度感知跳变共识门控：主层与兜底层各自独立维护待确认跳变槽，避免双层互覆死锁。"""
        if source == "primary" and (not flight_mode) and self.adaptive is not None:
            ok = self.adaptive.accept_jump(
                px, py, prior, captured_at, speed_m_s=self._current_speed_m_s(),
            )
            if ok:
                self._clear_pending_jumps()
            return ok
        if prior is None or self._last_t <= 0.0:
            self._clear_pending_jumps()
            return True
        dist_m = math.hypot(px - float(prior[0]), py - float(prior[1])) / self.units
        dt_fix = max(0.08, captured_at - self._last_t)
        if flight_mode:
            normal_lim = min(70.0, max(22.0, dt_fix * 28.0))
        else:
            normal_lim = min(36.0, max(7.0, dt_fix * max(11.0, self._current_speed_m_s() * 1.6)))
        if dist_m <= normal_lim:
            self._clear_pending_jumps()
            return True
        pending = self._ground_pending_jump if source == "ground" else self._pending_jump
        if pending is not None:
            jx, jy, jt = pending
            if (captured_at - jt) <= 3.5 and (math.hypot(px - jx, py - jy) / self.units) <= (12.0 if flight_mode else 6.0):
                self._clear_pending_jumps()
                return True
        if source == "ground":
            self._ground_pending_jump = (px, py, captured_at)
        else:
            self._pending_jump = (px, py, captured_at)
        return False

    def locate(self, frame, captured_at: float, *, prior=None, force_sift: bool = False,
               moving: bool = False, heading_hint: float | None = None, precision: bool | None = None,
               flight_mode: bool = False):
        need_wide = bool(force_sift or self._miss_streak >= 3)
        # 空中飞行段强制切至巡航同款方案 F（PhaseCorrelateLocalizer），避免陆行方案 D 高速掉锁/飘移
        use_phase_f_direct = bool(flight_mode and self.phase_f is not None)
        primary = self.phase_f if use_phase_f_direct else (self.adaptive if self.adaptive is not None else self.phase_f)
        if primary is not None:
            try:
                primary.set_motion_hint(heading_deg=heading_hint)
                if use_phase_f_direct:
                    sr = 420.0 if need_wide else 240.0
                    fix_f = self.phase_f.locate(frame, captured_at, prior=prior, search_radius=sr)
                else:
                    sr = 360.0 if need_wide else 150.0
                    spd = self._current_speed_m_s()
                    eff_prec = True if precision is None else bool(precision)
                    if self.adaptive is not None:
                        fix_f = self.adaptive.locate(
                            frame, captured_at, prior=prior, search_radius=sr,
                            precision=eff_prec,
                            speed_m_s=spd if moving else 0.0,
                        )
                    else:
                        fix_f = self.phase_f.locate(frame, captured_at, prior=prior, search_radius=sr)
                # TP 落点若偏离 Boss 图标超过搜索半径，或连续失锁时，放宽至全图重抓（限频每 2.0s 一次）
                if not getattr(fix_f, "accepted", False) and need_wide and (captured_at - self._last_wide_t) >= 2.0:
                    self._last_wide_t = captured_at
                    if use_phase_f_direct or self.adaptive is None:
                        fix_f = self.phase_f.locate(frame, captured_at, prior=None, search_radius=None)
                    else:
                        fix_f = self.adaptive.locate(
                            frame, captured_at, prior=None, search_radius=None, precision=True,
                        )
                if getattr(fix_f, "accepted", False) and fix_f.position is not None:
                    px, py = float(fix_f.position[0]), float(fix_f.position[1])
                    if self._accept_position(px, py, prior, captured_at, source="primary", flight_mode=flight_mode):
                        self._last_t = captured_at
                        self._miss_streak = 0
                        self.last_backend = (
                            "phase_f"
                            if use_phase_f_direct
                            else str(getattr(fix_f, "reason", "") or getattr(fix_f, "backend", "") or "direct_d")
                        )
                        # 同步高精度结果到陆行快层，保证降级兜底与落地切回陆行时零跳变
                        if self.ground is not None:
                            try:
                                self.ground._last_pos = (px, py)
                                self.ground._last_t = captured_at
                                self.ground._blind_since = None
                            except Exception:
                                pass
                        return fix_f
            except Exception:
                pass
        if (not use_phase_f_direct) and self.ground is not None:
            fix_g = self.ground.locate(
                frame,
                captured_at,
                prior=None if (need_wide and self._miss_streak >= 8) else prior,
                force_sift=need_wide,
                moving=moving,
                heading_hint=heading_hint,
            )
            if getattr(fix_g, "accepted", False) and fix_g.position is not None:
                px_g, py_g = float(fix_g.position[0]), float(fix_g.position[1])
                if self._accept_position(px_g, py_g, prior, captured_at, source="ground", flight_mode=flight_mode):
                    self._last_t = captured_at
                    self._miss_streak = 0
                    self.last_backend = str(getattr(fix_g, "backend", "") or "ground_fb")
                    return fix_g
        self._miss_streak += 1
        return None


HEALING_TP_KINDS = ("星脉节点", "简易星脉")
MAX_CONSECUTIVE_DEATH_RETRIES = 3


class PartyDeathTracker:
    """队伍存活槽位追踪与全灭/部分阵亡分类器（自动适配 1/2/3 人编队）。

    - 通过正常世界帧上观测到的 `hp_ratio > 0.08` 动态确认当前队伍的有效编队槽位集合
      `seen_alive_slots`（避免 1 人或 2 人队把空槽位误判为阵亡）。
    - 优先级铁律：先判全员阵亡（所有已知编队槽位 HP <= 0.03 -> `full_wipe`），
      仅当仍有存活角色（`alive >= 1`）且阵亡数达到用户设置的阈值（1 或 2）时才触发 `partial_death`。
    """

    def __init__(self, death_retry_count: int = 0) -> None:
        self.death_retry_count = max(0, min(2, int(death_retry_count or 0)))
        self.seen_alive_slots: set[int] = set()
        self.last_hp_map: dict[int, float] = {}

    def observe(self, party_statuses, *, is_world_frame: bool = True) -> dict[str, Any]:
        hp_map: dict[int, float] = {}
        for st in (party_statuses or ()):
            slot = int(getattr(st, "slot", 0) or 0)
            if slot in (1, 2, 3):
                hp = float(getattr(st, "hp_ratio", 0.0) or 0.0)
                hp_map[slot] = hp
                if is_world_frame and hp > 0.08:
                    self.seen_alive_slots.add(slot)
        if hp_map:
            self.last_hp_map = hp_map

        if not self.seen_alive_slots:
            if hp_map and all(hp_map.get(s, 0.0) <= 0.02 for s in (1, 2, 3)):
                return {
                    "status": "suspect_wipe",
                    "alive_slots": set(),
                    "dead_slots": set(),
                    "squad_size": 0,
                }
            return {
                "status": "ok",
                "alive_slots": set(),
                "dead_slots": set(),
                "squad_size": 0,
            }

        alive_slots = {s for s in self.seen_alive_slots if hp_map.get(s, self.last_hp_map.get(s, 0.0)) > 0.03}
        dead_slots = self.seen_alive_slots - alive_slots
        squad_size = len(self.seen_alive_slots)

        if len(alive_slots) == 0:
            return {
                "status": "full_wipe",
                "alive_slots": alive_slots,
                "dead_slots": dead_slots,
                "squad_size": squad_size,
            }

        if self.death_retry_count in (1, 2) and len(dead_slots) >= self.death_retry_count:
            return {
                "status": "partial_death",
                "alive_slots": alive_slots,
                "dead_slots": dead_slots,
                "squad_size": squad_size,
            }

        return {
            "status": "ok",
            "alive_slots": alive_slots,
            "dead_slots": dead_slots,
            "squad_size": squad_size,
        }

    def is_slot_dead(self, slot: int) -> bool:
        if slot not in self.seen_alive_slots:
            return False
        if slot not in self.last_hp_map:
            return False
        return self.last_hp_map[slot] <= 0.03

    def reset_after_revive(self) -> None:
        self.last_hp_map.clear()


def _find_revive_button_in_ocr_boxes(boxes, frame_w: int, frame_h: int) -> tuple[float, float] | None:
    """在 OCR 识别框中定位全灭「复苏」按钮（带 CHALLENGE FAILED / 提升队伍实力 锚点复核）。"""
    if not boxes or frame_w <= 0 or frame_h <= 0:
        return None
    has_anchor = False
    btn_candidates: list[tuple[int, float, float, float]] = []
    for box in boxes:
        raw_txt = str(getattr(box, "name", "") or getattr(box, "text", "") or "")
        compact = "".join(raw_txt.split())
        if not compact:
            continue
        low = compact.lower()
        if "challengefailed" in low or "提升队伍实力" in compact or "通过以下途径" in compact:
            has_anchor = True
        if compact in ("复苏", "复活"):
            bx = float(getattr(box, "x", 0.0))
            by = float(getattr(box, "y", 0.0))
            bw = float(getattr(box, "width", 0.0))
            bh = float(getattr(box, "height", 0.0))
            conf = float(getattr(box, "confidence", 1.0) or 1.0)
            rx = (bx + bw * 0.5) / float(frame_w)
            ry = (by + bh * 0.5) / float(frame_h)
            if 0.32 <= rx <= 0.68 and 0.60 <= ry <= 0.92:
                prio = 2 if compact == "复苏" else 1
                btn_candidates.append((prio, conf, rx, ry))
    if not btn_candidates:
        return None
    btn_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, best_conf, rx, ry = btn_candidates[0]
    if has_anchor:
        return (rx, ry)
    if best_conf >= 0.85 and 0.42 <= rx <= 0.58 and 0.68 <= ry <= 0.84:
        return (rx, ry)
    return None


def _ocr_find_revive_button(task, frame) -> tuple[float, float] | None:
    """调用任务 OCR 引擎在屏幕中轴区域检索全灭复苏按钮坐标（归一化 0~1），减少整帧扫描开销。"""
    if frame is None or not hasattr(frame, "shape") or len(frame.shape) < 2:
        return None
    fh, fw = int(frame.shape[0]), int(frame.shape[1])
    if fw < 100 or fh < 100:
        return None
    # 复苏弹窗标题与「复苏」按钮固定在屏幕中轴（x: 28%~72%, y: 22%~88%），裁剪后面积减少 ~71%
    ox = int(round(fw * 0.28))
    oy = int(round(fh * 0.22))
    x1 = min(fw, int(round(fw * 0.72)))
    y1 = min(fh, int(round(fh * 0.88)))
    crop = frame[oy:y1, ox:x1]
    boxes = None
    ocr_fn = getattr(task, "ocr", None)
    if callable(ocr_fn):
        try:
            boxes = ocr_fn(frame=crop)
        except Exception:
            boxes = None
    if boxes is None:
        try:
            from src.core.ocr import get_ocr_engine
            eng = get_ocr_engine()
            boxes = eng.ocr(crop)
        except Exception:
            boxes = None
    if not boxes:
        return None
    from src.core.geometry import Box
    shifted = [
        Box(
            x=ox + int(getattr(b, "x", 0)),
            y=oy + int(getattr(b, "y", 0)),
            width=int(getattr(b, "width", 0)),
            height=int(getattr(b, "height", 0)),
            confidence=float(getattr(b, "confidence", 0.0)),
            name=str(getattr(b, "name", "")),
        )
        for b in boxes
    ]
    return _find_revive_button_in_ocr_boxes(shifted, fw, fh)


def _is_route_start_healing_tp(tp_entry: dict[str, Any] | None, world) -> bool:
    """判断当前线路起点 TP 是否本身就是可满血治疗的纯传送点（星脉节点 / 简易星脉，排除 Boss TP）。"""
    if not isinstance(tp_entry, dict):
        return False
    dep = tp_entry.get("departure_ref") if isinstance(tp_entry.get("departure_ref"), dict) else {}
    dep_kind = str(dep.get("kind") or "").strip().lower()
    if dep_kind == "boss":
        return False
    tp_x = float(dep.get("x", tp_entry.get("x", 0.0)))
    tp_y = float(dep.get("y", tp_entry.get("y", 0.0)))
    if world is not None:
        for b in (getattr(world, "bosses", None) or ()):
            if isinstance(b, dict) and "x" in b and "y" in b:
                if math.hypot(tp_x - float(b["x"]), tp_y - float(b["y"])) <= 35.0:
                    return False
        for t in (getattr(world, "teleports", None) or ()):
            if isinstance(t, dict) and "x" in t and "y" in t:
                t_kind = str(t.get("kind") or "").strip()
                if (not t_kind or t_kind in HEALING_TP_KINDS or t_kind.lower() == "teleport") and (
                    math.hypot(tp_x - float(t["x"]), tp_y - float(t["y"])) <= 35.0
                ):
                    return True
    return dep_kind != "boss"


def _pick_nearest_healing_tp(pos_xy: tuple[float, float], world) -> dict[str, Any] | None:
    """从当前地图的纯传送点（星脉节点 / 简易星脉）中选出距离当前位置最近的一个，严格排除 Boss 传送点。"""
    if world is None:
        return None
    px, py = float(pos_xy[0]), float(pos_xy[1])
    boss_coords = [
        (float(b["x"]), float(b["y"]))
        for b in (getattr(world, "bosses", None) or ())
        if isinstance(b, dict) and "x" in b and "y" in b
    ]
    best_tp: dict[str, Any] | None = None
    best_d2 = float("inf")
    for t in (getattr(world, "teleports", None) or ()):
        if not isinstance(t, dict) or "x" not in t or "y" not in t:
            continue
        t_kind = str(t.get("kind") or "").strip()
        if t_kind and t_kind not in HEALING_TP_KINDS and t_kind.lower() != "teleport":
            continue
        tx, ty = float(t["x"]), float(t["y"])
        if any(math.hypot(tx - bx, ty - by) <= 20.0 for bx, by in boss_coords):
            continue
        d2 = (tx - px) ** 2 + (ty - py) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_tp = {
                "x": tx,
                "y": ty,
                "name": str(t.get("name") or t_kind or "星脉节点"),
                "kind": "teleport",
            }
    return best_tp


def _build_localizer_for_farm(task, route_id: str, map_id: str):
    """构建陆行统一定位器：默认全程使用方案 D（DirectGaussNewton）精定位，失锁时由方案 F 重抓并经方案 D 精修，极端遮挡兜底陆行快层。"""
    try:
        from pathlib import Path
        from src.autopilot.experimental_localizers import PhaseCorrelateLocalizer
        from src.autopilot.ground_localizer import GroundHybridLocalizer
        from src.autopilot.precision_arrival import PrecisionLocalizer

        units = float(getattr(task, "_patrol_units", 3.2768))
        reg = getattr(task, "_registry", None)
        world = None
        if reg is not None:
            world = reg.get(task.config.get("地图"))
            if world is None and map_id:
                world = reg.get(map_id)
        if world is None:
            return None
        asset_dir = Path(task.storage_root) / "assets" / "map"
        if not asset_dir.is_dir():
            asset_dir = Path(getattr(task, "data_root", task.storage_root)) / "assets" / "map"
        # 关闭 icon_mask_enabled：Boss 传送点附近大图标 + 亮地形易触发 query_mask_too_small 导致全帧失锁
        ground_loc = GroundHybridLocalizer.from_world(
            world,
            units_per_meter=units,
            asset_dir=asset_dir if asset_dir.is_dir() else None,
            icon_mask_enabled=False,
        )
        phase_f_loc = None
        try:
            phase_f_loc = PhaseCorrelateLocalizer(ground_loc.corridor, icon_mask_enabled=False)
        except Exception:
            phase_f_loc = None
        adaptive_loc = None
        try:
            adaptive_loc = PrecisionLocalizer(
                ground_loc.corridor,
                fallback_localizer=phase_f_loc,
                units_per_meter=units,
                icon_mask_enabled=False,
            )
        except Exception:
            adaptive_loc = None
        return _FarmPlanFLocalizer(
            ground_loc, phase_f_loc, units_per_meter=units, adaptive_loc=adaptive_loc,
        )
    except Exception as exc:
        try:
            task.log_info(f"【刷怪定位器初始化异常】{type(exc).__name__}: {exc}")
        except Exception:
            pass
        return None


SHINY_BUOY_DEFAULT_LEVEL = "2"

SHINY_BUOY_LEVELS: dict[str, dict[str, Any]] = {
    "1": {
        "level": 1,
        "label": "1档",
        "min_confidence": 0.950,
        "min_margin": 0.70,
        "min_template_score": 0.88,
        "min_frames": 3,
        "min_span_s": 0.60,
    },
    "2": {
        "level": 2,
        "label": "2档",
        "min_confidence": 0.970,
        "min_margin": 0.76,
        "min_template_score": 0.92,
        "min_frames": 4,
        "min_span_s": 1.00,
    },
    "3": {
        "level": 3,
        "label": "3档",
        "min_confidence": 0.980,
        "min_margin": 0.82,
        "min_template_score": 0.94,
        "min_frames": 5,
        "min_span_s": 1.30,
    },
    "4": {
        "level": 4,
        "label": "4档",
        "min_confidence": 0.988,
        "min_margin": 0.87,
        "min_template_score": 0.955,
        "min_frames": 6,
        "min_span_s": 1.60,
    },
    "5": {
        "level": 5,
        "label": "5档",
        "min_confidence": 0.993,
        "min_margin": 0.91,
        "min_template_score": 0.970,
        "min_frames": 7,
        "min_span_s": 1.90,
    },
    "6": {
        "level": 6,
        "label": "6档",
        "min_confidence": 0.996,
        "min_margin": 0.94,
        "min_template_score": 0.980,
        "min_frames": 8,
        "min_span_s": 2.20,
    },
}

_LEGACY_BUOY_LEVEL_MAP: dict[str, str] = {
    "low": "1",
    "medium": "2",
    "strict": "2",
    "high": "2",
    "ultra": "3",
}


def _resolve_buoy_level(raw: Any) -> str:
    if isinstance(raw, bool) or raw is None:
        return SHINY_BUOY_DEFAULT_LEVEL
    if isinstance(raw, (int, float)) and math.isfinite(float(raw)):
        clamped = max(1, min(6, int(round(float(raw)))))
        return str(clamped)
    val = str(raw).strip().lower()
    if val in _LEGACY_BUOY_LEVEL_MAP:
        return _LEGACY_BUOY_LEVEL_MAP[val]
    if val in SHINY_BUOY_LEVELS:
        return val
    try:
        clamped = max(1, min(6, int(round(float(val)))))
        return str(clamped)
    except (TypeError, ValueError):
        return SHINY_BUOY_DEFAULT_LEVEL


SHINY_ACTION_OPTIONS = ("avoid_route", "stop_all", "off")
SHINY_OCR_GATE_MODES = ("soft", "strict", "off")
_MM_SPECIAL_CACHE: dict[str, Any] = {"variant": None, "detector": None, "reason": ""}


def _resolve_shiny_action(config: dict[str, Any] | None) -> str:
    """解析刷闪遇闪动作：avoid_route（默认）/ stop_all / off；兼容旧布尔开关。"""
    cfg = config if isinstance(config, dict) else {}
    raw = str(cfg.get("刷闪遇闪动作") or "").strip().lower()
    if raw in SHINY_ACTION_OPTIONS:
        # 若旧布尔开关被显式关闭且动作未改，则以关闭为准
        if raw != "off" and cfg.get("刷闪遇闪停机起飞") is False:
            return "off"
        return raw
    if cfg.get("刷闪遇闪停机起飞") is False:
        return "off"
    return "avoid_route"


def _resolve_ocr_gate_mode(raw: Any) -> str:
    val = str(raw or "soft").strip().lower()
    return val if val in SHINY_OCR_GATE_MODES else "soft"


def _get_minimap_special_detector():
    """刷闪小地图三模型（v1 CNN / 新-int8 / 新-fp32）动态热切换检测器。

    跟随用户设置中的模型档位自动切换，无需重启；仅在显式 legacy 回退或权重缺失时禁用。
    """
    try:
        from src.image.actual_special_kibo import (
            ActualSpecialKiboDetector,
            get_active_icon_model_variant,
        )
        wanted = get_active_icon_model_variant()
        if _MM_SPECIAL_CACHE["variant"] == wanted and _MM_SPECIAL_CACHE["detector"] is not None:
            return _MM_SPECIAL_CACHE["detector"]
        det = ActualSpecialKiboDetector(variant=wanted)
        if not getattr(det, "cnn_enabled", False):
            _MM_SPECIAL_CACHE.update(variant=wanted, detector=None, reason=str(det.cnn_status.get("reason") or "非CNN回退"))
            return None
        _MM_SPECIAL_CACHE.update(variant=wanted, detector=det, reason="")
        return det
    except Exception as exc:
        _MM_SPECIAL_CACHE.update(variant=None, detector=None, reason=f"{type(exc).__name__}: {exc}")
        return None


def _local_ocr_distance_verify(task, frame, buoy_xy: tuple[float, float] | None) -> tuple[str, int | None, str]:
    """复用巡航的浮标正下方局部 OCR（2×放大+白字反色增强，仅 ~30ms）。

    返回 (state, distance_m, reason)：state ∈ verified / no_label / ocr_unavailable。
    """
    ocr_fn = getattr(task, "ocr", None)
    if not callable(ocr_fn) or buoy_xy is None:
        return "ocr_unavailable", None, "no_ocr_or_xy"
    try:
        from src.perception.world_range import read_distance_below_buoy
        dm, _conf, st = read_distance_below_buoy(frame, ocr_fn, buoy_xy, budget_seconds=0.35)
        if st == "verified" and dm is not None:
            return "verified", int(dm), ""
        if st.startswith("ocr_unavailable"):
            return "ocr_unavailable", None, st
        return "no_label", None, st
    except Exception as exc:
        return "ocr_unavailable", None, f"{type(exc).__name__}: {exc}"


def _probe_shiny(
    frame,
    *,
    buoy_level: Any = SHINY_BUOY_DEFAULT_LEVEL,
    minimap_channel: bool = False,
) -> tuple[bool, float, str, tuple[float, float] | None, bool, bool, str]:
    """刷闪双通道检测：3D 特殊奇波浮标（含精确中心坐标）+ 可选小地图三模型通道（仅裁切圆盘 ~6–9ms）。"""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return False, 0.0, "", None, False, False, ""
    cfg = SHINY_BUOY_LEVELS.get(_resolve_buoy_level(buoy_level), SHINY_BUOY_LEVELS[SHINY_BUOY_DEFAULT_LEVEL])
    ov = None
    ov_on = False
    try:
        from src.perception.debug_overlay import COLOR_RED, COLOR_YELLOW, OverlayBox, get_debug_overlay
        ov = get_debug_overlay()
        ov_on = ov.is_enabled()
    except Exception:
        ov = None
        ov_on = False
    buoy_boxes = []
    matched = False
    best_score = 0.0
    best_xy: tuple[float, float] | None = None
    detail = ""
    try:
        from src.image.minimap_special_icon import (
            detect_world_marker,
            world_buoy_has_active_model,
            world_buoy_matches_kind,
        )
        hits = detect_world_marker(
            frame,
            world_visible=True,
            min_confidence=float(cfg["min_confidence"]),
            min_margin=float(cfg["min_margin"]),
            min_template_score=float(cfg["min_template_score"]),
        )
        need_extra_kind_check = not world_buoy_has_active_model()
        for hit in hits:
            center = hit[0]
            score = float(hit[1]) if len(hit) > 1 else 0.0
            if need_extra_kind_check and not world_buoy_matches_kind(
                frame, center, "special", min_confidence=float(cfg["min_confidence"]),
            ):
                continue
            cx, cy = float(center[0]), float(center[1])
            if ov_on:
                buoy_boxes.append(
                    OverlayBox(
                        cx - 24.0,
                        cy - 24.0,
                        48.0,
                        48.0,
                        f"3D特殊浮标 {score:.2f}",
                        COLOR_RED if score >= float(cfg["min_confidence"]) else COLOR_YELLOW,
                    )
                )
            if score > best_score:
                best_score = score
                best_xy = (cx, cy)
                matched = True
                detail = f"3D 特殊奇波浮标命中（档位={cfg['label']}，score={score:.2f}）"
    except Exception:
        pass
    if ov_on and ov is not None:
        try:
            f_sz = (int(frame.shape[1]), int(frame.shape[0])) if getattr(frame, "ndim", 0) >= 2 else None
            ov.update_layer("world_buoy", buoy_boxes, frame_size=f_sz)
        except Exception:
            pass

    mm_matched = False
    mm_edge_clamped = False
    mm_detail = ""
    mm_boxes = []
    if minimap_channel:
        try:
            mm_det = _get_minimap_special_detector()
            if mm_det is not None:
                obs = mm_det.detect(frame, world_visible=True)
                if obs:
                    best_obs = max(obs, key=lambda o: float(getattr(o, "confidence", 0.0)))
                    mm_matched = True
                    mm_edge_clamped = bool(getattr(best_obs, "edge_clamped", False))
                    mm_conf = float(getattr(best_obs, "confidence", 0.0))
                    mm_variant = str(getattr(mm_det, "variant", "") or "cnn")
                    mm_detail = (
                        f"小地图特殊奇波命中（模型={mm_variant}，conf={mm_conf:.2f}"
                        f"{'，贴边' if mm_edge_clamped else ''}）"
                    )
                    if ov_on and ov is not None:
                        scale_mm = float(frame.shape[0]) / 1080.0 if getattr(frame, "ndim", 0) >= 2 else 1.0
                        half_mm = 16.0 * scale_mm
                        for o in obs:
                            ctr = getattr(o, "center", None)
                            if ctr is not None and len(ctr) == 2:
                                ox, oy = float(ctr[0]), float(ctr[1])
                                oc = float(getattr(o, "confidence", 0.0) or 0.0)
                                mm_boxes.append(OverlayBox(ox - half_mm, oy - half_mm, 2 * half_mm, 2 * half_mm, f"刷闪小地图 {oc:.2f}", COLOR_RED))
        except Exception:
            pass
    if ov_on and ov is not None and minimap_channel:
        try:
            f_sz = (int(frame.shape[1]), int(frame.shape[0])) if getattr(frame, "ndim", 0) >= 2 else None
            ov.update_layer("farm_minimap", mm_boxes, frame_size=f_sz)
        except Exception:
            pass
    return matched, best_score, detail, best_xy, mm_matched, mm_edge_clamped, mm_detail


def _ensure_dismounted(task, flight, frame) -> None:
    """持续下坐骑保护：若检测到处于飞行状态（右侧 Space/Ctrl 出现），自动补按召唤/下坐骑键。

    注意：掉坑起飞脱困期间（_farm_pit_escape_active）、显式飞行段执行期间（_farm_flight_leg_active）
    及其落地宽限期内必须彻底规避，避免把主动起飞误当成意外起飞而提前按 T 拍落。
    """
    try:
        if getattr(task, "_farm_pit_escape_active", False) or getattr(task, "_farm_flight_leg_active", False):
            return
        now_t = time.perf_counter()
        if now_t < float(getattr(task, "_farm_pit_escape_grace_until", 0.0) or 0.0):
            return
        if now_t - float(getattr(task, "_farm_last_auto_dismount_at", 0.0) or 0.0) < 1.2:
            return
        from src.image.flight_pixel_detector import detect_flight_pixels
        if frame is not None and detect_flight_pixels(frame).status == "airborne":
            task._farm_last_auto_dismount_at = now_t
            flight.release_all()
            dismount_k = str(getattr(flight, "dismount_key", "") or "t")
            if hasattr(task, "log_info"):
                task.log_info(f"[持续下坐骑保护] 检测到飞行状态，仅按 {dismount_k.upper()} 退出骑乘（绝不按 Ctrl）")
            flight.hold(dismount_k, 0.06)
            time.sleep(0.35)
    except Exception:
        pass


def _accept_arrow_heading(
    raw_hdg: float,
    prev_hdg: float,
    *,
    has_history: bool,
    pending_hdg: float | None,
    in_turn_window: bool = False,
    jump_thresh_deg: float = 55.0,
) -> tuple[bool, float, float | None]:
    """小地图箭头单帧跳变过滤：
    非大转向期间若单帧角度相对上一可信朝向突变超过 jump_thresh_deg，先暂存为待复核角并保留旧朝向；
    仅当下一帧连续落在待复核角 30° 内才采纳，否则直接丢弃该单帧误读（正常行进 0 延迟）。
    """
    ang = float(raw_hdg) % 360.0
    if (not has_history) or in_turn_window:
        return True, ang, None
    jump = abs(((ang - float(prev_hdg) + 180.0) % 360.0) - 180.0)
    if jump <= jump_thresh_deg:
        return True, ang, None
    if pending_hdg is not None:
        confirm_diff = abs(((ang - float(pending_hdg) + 180.0) % 360.0) - 180.0)
        if confirm_diff <= 30.0:
            return True, ang, None
    return False, float(prev_hdg), ang


def _turn_toward_bearing(
    task,
    cur_heading_deg: float,
    target_deg: float,
    *,
    px_per_deg: float = 15.0,
    deadband_deg: float = 8.0,
) -> float:
    """按世界方位角（东=0°, 北=90°, 逆时针为正）转向目标：复用共享 200px 线性区转向计算。"""
    from src.autopilot.shared_steering import compute_linear_turn_dx
    dx, new_hdg = compute_linear_turn_dx(cur_heading_deg, target_deg, px_per_deg, deadband_deg=deadband_deg)
    if dx != 0 and hasattr(task, "active_and_send_mouse_delta"):
        task.active_and_send_mouse_delta(dx, 0, activate=False, steps=1, delay=0.0)
        return new_hdg
    return cur_heading_deg


def _dispatch_mmb(task, *, screen_guard=None) -> bool:
    """将光标落入游戏窗口中心后发送原生鼠标中键点击，触发游戏自带自动索敌（米字星锁定）。"""
    if callable(screen_guard) and screen_guard() is False:
        return False
    if getattr(task, '_cloud_game', None):
        return task.interaction.click(960, 540, button='middle')
    try:
        import ctypes
        import win32gui
        u32 = ctypes.windll.user32
        get_hwnd = getattr(task, "get_game_hwnd", None)
        hwnd = get_hwnd() if callable(get_hwnd) else getattr(getattr(task, "hwnd", None), "hwnd", None)
        if hwnd:
            rect = win32gui.GetClientRect(int(hwnd))
            cx, cy = (rect[2] - rect[0]) // 2, (rect[3] - rect[1]) // 2
            sx, sy = win32gui.ClientToScreen(int(hwnd), (cx, cy))
            u32.SetCursorPos(int(sx), int(sy))
        u32.mouse_event(0x0020, 0, 0, 0, 0)  # MOUSEEVENTF_MIDDLEDOWN
        time.sleep(0.05)
        u32.mouse_event(0x0040, 0, 0, 0, 0)  # MOUSEEVENTF_MIDDLEUP
        return True
    except Exception:
        return False


def _filter_farm_hp_bars(hp_bars, lock_stars, *, in_combat_already: bool = False):
    """刷闪/刷怪血条过滤：
    1. 未进战且未检测到米字星锁定时，低于 10% 血量的血条判定为环境误识别（非怪），直接剔除，防止打空气；
       已处于战斗输出中时保留所有残血条（<10%），避免打到丝血因特效遮挡米字星而提前停手；
    2. 存在米字星锁定时，优先匹配位于米字星上方（血条在上、米字星在下）的血条并按水平对齐排序。
    """
    if not hp_bars:
        return []
    if not lock_stars:
        if in_combat_already:
            return list(hp_bars)
        return [b for b in hp_bars if float(getattr(b, "hp_ratio", 0.0)) >= 0.10]
    star = lock_stars[0]
    above = [b for b in hp_bars if float(b.cy) <= float(star.cy) + 12.0]
    if above:
        above.sort(key=lambda b: (abs(float(b.cx) - float(star.cx)), -int(b.total_width)))
        return above
    if in_combat_already:
        return list(hp_bars)
    return [b for b in hp_bars if float(getattr(b, "hp_ratio", 0.0)) >= 0.10]


_COMBAT_CROP_STORAGE_ROOT: str | None = None


def _detect_combat_target(
    frame,
    *,
    target_name: str = "",
    ocr=None,
    in_combat_already: bool = False,
    allow_boss_hp: bool = False,
    suppress_normal_hp: bool = False,
    read_boss_name: bool = False,
) -> dict[str, Any] | None:
    """基于「鼠标中键锁定米字星 + 进战红血条/Boss固定血条 + 高精奇波环」的零 OCR 索敌（已剔除高误检的敌对红名检测）。"""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return None
    from src.perception.combat_target import (
        detect_boss_hud,
        detect_enemy_hp_bars,
        detect_kibo_nameplates,
        detect_lockon_star,
        read_nameplate_species_ocr,
    )

    fw = float(frame.shape[1])
    lock_stars = detect_lockon_star(frame)
    raw_hp_bars = [] if suppress_normal_hp else detect_enemy_hp_bars(frame)
    hp_bars = _filter_farm_hp_bars(raw_hp_bars, lock_stars, in_combat_already=in_combat_already) if raw_hp_bars else []
    boss_status = detect_boss_hud(frame, ocr_engine=ocr, read_name=read_boss_name) if allow_boss_hp else None
    ov = None
    ov_on = False
    try:
        from src.perception.debug_overlay import COLOR_CYAN, COLOR_RED, COLOR_YELLOW, OverlayBox, get_debug_overlay
        ov = get_debug_overlay()
        ov_on = ov.is_enabled()
    except Exception:
        ov = None
        ov_on = False
    plates = detect_kibo_nameplates(frame) if (_COMBAT_CROP_STORAGE_ROOT or ov_on) else []
    if _COMBAT_CROP_STORAGE_ROOT:
        try:
            from src.perception.combat_target_cnn import collect_combat_target_crops
            collect_combat_target_crops(
                frame,
                storage_root=_COMBAT_CROP_STORAGE_ROOT,
                hp_bars=raw_hp_bars,
                lock_stars=lock_stars,
                kibo_rings=plates,
            )
        except Exception:
            pass
    if ov_on and ov is not None:
        try:
            cboxes = []
            for s in lock_stars[:2]:
                bx, by, bw, bh = s.bbox
                cboxes.append(OverlayBox(float(bx), float(by), float(bw), float(bh), "锁定米字星", COLOR_YELLOW))
            if boss_status is not None:
                bx, by, bw, bh = boss_status.hp_bbox
                b_lbl = boss_status.boss_name or "Boss"
                fury_tag = " · FURY" if boss_status.is_furious else ""
                cboxes.append(OverlayBox(
                    float(bx),
                    float(by),
                    float(bw),
                    float(bh),
                    f"{b_lbl} {boss_status.bars_remaining}/{boss_status.total_bars}条 {int(boss_status.hp_ratio * 100)}% 破刃{int(boss_status.break_ratio * 100)}%{fury_tag}",
                    COLOR_RED,
                ))
            for b in hp_bars[:6]:
                bx, by, bw, bh = b.bbox
                cboxes.append(OverlayBox(float(bx), float(by), float(max(16, bw)), float(max(8, bh)), f"血条 {int(round(float(b.hp_ratio) * 100))}% · {int(b.total_width)}px", COLOR_RED))
            for p in plates[:6]:
                bx, by, bw, bh = p.bbox
                cboxes.append(OverlayBox(float(bx), float(by), float(bw), float(bh), f"奇波环 {p.score:.2f}", COLOR_CYAN))
            ov.update_layer("farm_combat", cboxes)
        except Exception:
            pass
    hp_w = int(hp_bars[0].total_width) if hp_bars else (int(boss_status.hp_total_width) if boss_status is not None else 0)
    # 游戏中同时只能锁定一个目标：若检测到 >=2 个“锁定米字星”，其中必有残血红点/战斗受击光斑，直接判为已进战开打（不再切人引怪）
    # 仅在真正见到红血条/Boss血条时才算进战并有血条宽度；禁止多星框伪造 hp_total_width=100 跳过 2 号位远程拉怪
    if lock_stars:
        star = lock_stars[0]
        return {
            "found": True,
            "locked": True,
            "in_combat": bool(hp_bars or boss_status is not None),
            "hp_total_width": hp_w if (hp_bars or boss_status is not None) else 0,
            "source": "lockon",
            "bbox": star.bbox,
            "offset_x_px": float(star.cx) - fw * 0.5,
            "ring_diameter_px": 48.0,
            "boss": boss_status,
            "is_boss": bool(boss_status is not None),
        }
    if boss_status is not None:
        return {
            "found": True,
            "locked": False,
            "in_combat": True,
            "hp_total_width": hp_w,
            "source": "boss",
            "bbox": boss_status.hp_bbox,
            "offset_x_px": 0.0,
            "ring_diameter_px": 48.0,
            "boss": boss_status,
            "is_boss": True,
        }
    if hp_bars:
        bar = hp_bars[0]
        return {
            "found": True,
            "locked": False,
            "in_combat": True,
            "hp_total_width": hp_w,
            "source": "hp",
            "bbox": bar.bbox,
            "offset_x_px": float(bar.cx) - fw * 0.5,
            "ring_diameter_px": 48.0,
            "is_boss": False,
        }
    # 奇波环仅作视觉辅助定位与调试叠加框展示；未锁中米字星且未出红血条时一律不动手、不硬走过去
    return None


def _is_valid_rotation_token(tok: str) -> bool:
    if tok in _VALID_ROTATION_TOKENS:
        return True
    if tok.startswith("wait:"):
        try:
            v = float(tok[5:])
            return math.isfinite(v) and 0.05 <= v <= 10.0
        except ValueError:
            return False
    return False


def _normalize_rotation(raw_actions) -> list[str]:
    if not isinstance(raw_actions, (list, tuple)):
        return ["e", "r", "lmb", "lmb", "lmb"]
    out = [str(t).strip().lower() for t in raw_actions[:48] if _is_valid_rotation_token(str(t).strip().lower())]
    return out or ["e", "r", "lmb", "lmb", "lmb"]


def _extract_wp_actions(wp_obj, entry: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = getattr(wp_obj, "actions", None) if wp_obj is not None else None
    if not raw and isinstance(entry, dict):
        raw = entry.get("actions")
    out: list[dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for a in raw:
        if isinstance(a, dict):
            kind = str(a.get("kind") or "").strip().lower()
            sec = float(a.get("seconds") or 0.0)
            mode = str(a.get("mode") or "stop").strip().lower()
        else:
            kind = str(getattr(a, "kind", "") or "").strip().lower()
            sec = float(getattr(a, "seconds", 0.0) or 0.0)
            mode = str(getattr(a, "mode", "stop") or "stop").strip().lower()
        if kind:
            out.append({"kind": kind, "seconds": max(0.0, sec), "mode": mode})
    return out


DEFAULT_BOSS_RESPAWN_S = 60.0
DEFAULT_BOSS_DAILY_LIMIT = 5


class _BossDailyKillStore:
    """Boss 每日有效击杀次数持久化存储（按本地自然日分桶，仅在多重死亡确认后递增，杜绝阵亡/重试误算）。"""

    def __init__(self, storage_root: Any):
        from pathlib import Path
        base = Path(storage_root) if storage_root else Path(".")
        self._path = base / "special_kibo_outputs" / "boss_daily_kills.json"

    @staticmethod
    def _today_key() -> str:
        import datetime as _dt
        return _dt.datetime.now().strftime("%Y-%m-%d")

    @staticmethod
    def boss_key(map_id: str, boss_site: dict[str, Any] | None, fallback_xy: tuple[float, float]) -> str:
        bname = str((boss_site or {}).get("name") or "").strip()
        if bname:
            return f"{map_id}:{bname}"
        return f"{map_id}:{round(float(fallback_xy[0]), 1)},{round(float(fallback_xy[1]), 1)}"

    def _load(self) -> dict[str, dict[str, int]]:
        import json
        try:
            if self._path.is_file():
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
        except Exception:
            pass
        return {}

    def _save(self, data: dict[str, dict[str, int]]) -> None:
        import json
        try:
            today = self._today_key()
            pruned = {k: v for k, v in data.items() if k >= today or len(data) <= 7}
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(pruned, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            pass

    def get_count(self, key: str) -> int:
        data = self._load()
        bucket = data.get(self._today_key())
        if isinstance(bucket, dict):
            try:
                return max(0, int(bucket.get(key, 0) or 0))
            except Exception:
                return 0
        return 0

    def increment(self, key: str) -> int:
        data = self._load()
        today = self._today_key()
        bucket = data.get(today)
        if not isinstance(bucket, dict):
            bucket = {}
            data[today] = bucket
        cur = 0
        try:
            cur = max(0, int(bucket.get(key, 0) or 0))
        except Exception:
            cur = 0
        nxt = cur + 1
        bucket[key] = nxt
        self._save(data)
        return nxt


def _build_station_plan(planned, route_entries: list[dict[str, Any]], fp: dict[str, Any]) -> list[dict[str, Any]]:
    """构造逐航点执行序列：支持任意数量独立电子围栏据点 + 纯途经点 + 飞行/陆行混合段，并向后兼容 v1 单围栏/闭环。"""
    wps = list(getattr(planned, "waypoints", ()) or ())
    default_r = float(fp.get("fence_radius_m", 25.0))
    stations: list[dict[str, Any]] = []
    has_explicit_zone = False
    for idx, entry in enumerate(route_entries):
        if idx == 0 and len(route_entries) >= 2:
            continue  # wp0 为 TP 锚点
        wp_obj = wps[idx] if idx < len(wps) else None
        r_m = float(getattr(wp_obj, "farm_fence_radius_m", 0.0) or entry.get("farm_fence_radius_m", 0.0) or 0.0)
        stay_s = float(getattr(wp_obj, "farm_seconds", 0.0) or entry.get("farm_seconds", 0.0) or 0.0)
        idle_s = float(getattr(wp_obj, "farm_idle_leave_s", 0.0) or entry.get("farm_idle_leave_s", 0.0) or 0.0)
        soft_fence = list(getattr(wp_obj, "soft_fence", ()) or entry.get("soft_fence") or [])
        patrol_loop = list(getattr(wp_obj, "patrol_loop", ()) or entry.get("patrol_loop") or [])
        default_rep = int(fp.get("patrol_loop_repeats", 1) if fp.get("patrol_loop_repeats") is not None else 1)
        raw_rep = getattr(wp_obj, "patrol_loop_repeats", None)
        if raw_rep is None:
            raw_rep = entry.get("patrol_loop_repeats", default_rep)
        patrol_loop_repeats = max(0, min(10, int(raw_rep if raw_rep is not None else default_rep)))
        wp_rt = getattr(wp_obj, "realtime_astar", None)
        if wp_rt is None:
            wp_rt = entry.get("realtime_astar", None)
        if wp_rt is None:
            realtime_astar = bool(fp.get("realtime_astar", True))
        else:
            realtime_astar = bool(wp_rt)
        wp_ga = getattr(wp_obj, "ground_arrival", None)
        if wp_ga is None:
            wp_ga = entry.get("ground_arrival", None)
        ground_arrival = True if wp_ga is None else bool(wp_ga)
        wp_actions = _extract_wp_actions(wp_obj, entry)
        is_zone = r_m > 0.0 or stay_s > 0.0 or len(soft_fence) >= 3
        if is_zone:
            has_explicit_zone = True
        stations.append({
            "idx": idx,
            "x": float(entry["x"]),
            "y": float(entry["y"]),
            "name": str(getattr(wp_obj, "name", "") or entry.get("name", "") or f"点{idx + 1}"),
            "is_zone": is_zone,
            "radius_m": r_m if r_m > 0 else default_r,
            "stay_s": stay_s if stay_s > 0 else 45.0,
            "idle_leave_s": idle_s if idle_s > 0 else 8.0,
            "soft_fence": soft_fence,
            "patrol_loop": patrol_loop,
            "patrol_loop_repeats": patrol_loop_repeats,
            "realtime_astar": realtime_astar,
            "ground_arrival": ground_arrival,
            "actions": wp_actions,
            "boss_respawn_s": float(
                getattr(wp_obj, "boss_respawn_s", None)
                if getattr(wp_obj, "boss_respawn_s", None) is not None
                else (entry.get("boss_respawn_s") or fp.get("boss_respawn_s") or DEFAULT_BOSS_RESPAWN_S)
            ),
            "boss_daily_limit": int(
                getattr(wp_obj, "boss_daily_limit", None)
                if getattr(wp_obj, "boss_daily_limit", None) is not None
                else (
                    entry.get("boss_daily_limit")
                    if entry.get("boss_daily_limit") is not None
                    else (fp.get("boss_daily_limit") if fp.get("boss_daily_limit") is not None else DEFAULT_BOSS_DAILY_LIMIT)
                )
            ),
            "boss_camp_kills": int(
                getattr(wp_obj, "boss_camp_kills", None)
                if getattr(wp_obj, "boss_camp_kills", None) is not None
                else (
                    entry.get("boss_camp_kills")
                    if entry.get("boss_camp_kills") is not None
                    else (fp.get("boss_camp_kills") if fp.get("boss_camp_kills") is not None else DEFAULT_BOSS_DAILY_LIMIT)
                )
            ),
            "boss_zone_mode": (
                str(
                    getattr(wp_obj, "boss_zone_mode", None)
                    or entry.get("boss_zone_mode")
                    or "auto"
                ).strip().lower()
                if str(
                    getattr(wp_obj, "boss_zone_mode", None)
                    or entry.get("boss_zone_mode")
                    or "auto"
                ).strip().lower() in ("auto", "boss", "normal")
                else "auto"
            ),
        })
    if not stations and route_entries:
        e0 = route_entries[0]
        stations.append({
            "idx": 0, "x": float(e0["x"]), "y": float(e0["y"]), "name": "起点据点",
            "is_zone": True, "radius_m": default_r, "stay_s": 60.0, "idle_leave_s": 0.0,
            "ground_arrival": True, "actions": _extract_wp_actions(wps[0] if wps else None, e0),
        })
        return stations
    if not has_explicit_zone:
        # 兼容 v1：未给单个航点设围栏时，整条线按 roam_shape 执行；
        # 若有多个航点（如飞行落地点 -> 最终目标据点），保留前置途经/落地点并把最后一个航点设为战斗据点
        if str(fp.get("roam_shape", "zone")).lower() == "zone":
            target_st = stations[-1]
            target_st["is_zone"] = True
            target_st["radius_m"] = default_r
            target_st["stay_s"] = 60.0
            target_st["idle_leave_s"] = 0.0
            return stations
        for st in stations:
            st["is_zone"] = True
            st["radius_m"] = min(18.0, default_r)
            st["stay_s"] = 20.0
            st["idle_leave_s"] = 5.0
    return stations


def run_farm_route(task, planned, route_entries: list[dict[str, Any]], report: dict[str, Any]) -> dict[str, Any]:
    """执行刷怪 / 刷闪线路（TP 已由上层完成，进入本函数时位于起点附近）。"""
    from src.image.arrow_heading import heading_from_arrow_sprite
    from src.perception.combat_target import ComboHitTracker
    from src.tasks.combat_farm import _dispatch_lmb
    from src.perception.combat_target import RedRingDodgeTracker
    combo_tracker = ComboHitTracker(hold_seconds=1.8)
    red_dodge_tracker = RedRingDodgeTracker()

    fp = dict(getattr(planned, "farm_profile", None) or {})
    force_realtime_astar = False
    try:
        from src.map.shiny_global_prefs import apply_global_prefs_to_farm_profile
        fp, force_realtime_astar = apply_global_prefs_to_farm_profile(
            getattr(task, "storage_root", Path(__file__).resolve().parents[2]),
            fp,
        )
    except Exception as _gp_exc:
        task.log_info(f"[刷闪全局配置] 读取失败，回退线路内配置: {_gp_exc}")
    v89_mode = str(fp.get("v89_mode") or "").strip().lower()  # '' | 'no_mesh_recorded' | 'mesh_astar'
    v89_anchors = [a for a in (fp.get("v89_anchors") or []) if isinstance(a, dict)]
    v89_fired_anchors: set[str] = set()
    v89_hardened = None
    v89_guard = None
    v89_dead_man_braking = False
    if v89_mode in ("no_mesh_recorded", "mesh_astar"):
        try:
            from src.autopilot.transit_guard import TransitGuard, TransitGuardConfig
            v89_guard = TransitGuard(
                TransitGuardConfig(units_per_meter=float(getattr(task, "_patrol_units", 3.900952))),
            )
            task.log_info(f"[v89刷闪] 已启用模式={v89_mode}（复用方案F高精度定位 + 失锁停步保护 + 防拉怪偏航护栏，锚点数={len(v89_anchors)}）")
        except Exception as _v89_exc:
            task.log_info(f"[v89刷闪] 护栏模块加载失败，回退常规模式: {_v89_exc}")
            v89_mode = ""
    purpose = "shiny"
    loop_mode = "once"
    loop_value = max(1, int(fp.get("loop_value", 10)))
    actions = _normalize_rotation(fp.get("actions"))
    target_name = ""
    scan_switch_enabled = bool(fp.get("scan_switch_enabled", True))
    refresh_interval_s = float(fp.get("refresh_interval_s", 15.0))
    refresh_keys = ["1", "2", "3"]
    suspected_action = "pause"
    use_q = bool(fp.get("use_q", True))
    use_e = bool(fp.get("use_e", True))
    use_r = bool(fp.get("use_r", True))
    auto_ult_switch = bool(fp.get("auto_ult_switch", False)) and use_r
    low_hp_switch = bool(fp.get("low_hp_switch", False))
    death_retry_count = max(0, min(2, int(fp.get("death_retry_count", 0) or 0)))
    death_tracker = PartyDeathTracker(death_retry_count=death_retry_count)
    death_retry_triggered = ""
    consecutive_death_retries = 0
    last_death_poll_t = 0.0
    auto_f_break = bool(fp.get("auto_f_break", True))
    raw_rpc = str(fp.get("ranged_pull_char", 0) or "0").strip()
    ranged_pull_char = raw_rpc if raw_rpc in ("1", "2", "3") else ""
    raw_rpnc = str(fp.get("ranged_pull_next_char", 0) or "0").strip()
    ranged_pull_next_char = raw_rpnc if raw_rpnc in ("1", "2", "3") else ""
    raw_sm_cc = str(fp.get("smart_mash_combo_char", 0) or "0").strip()
    smart_mash_combo_char = raw_sm_cc if raw_sm_cc in ("1", "2", "3") else ""
    raw_sm_combo = fp.get("smart_mash_combo")
    smart_mash_combo: list[str] = []
    if isinstance(raw_sm_combo, list):
        for t in raw_sm_combo:
            st_c = str(t).strip().lower()
            if st_c in ("lmb", "lmb_hold", "wait05", "wait1") or (st_c.startswith("wait:") and _is_valid_rotation_token(st_c)):
                smart_mash_combo.append(st_c)
            if len(smart_mash_combo) >= 24:
                break
    smart_mash_r_after_s = max(0.0, min(10.0, float(fp.get("smart_mash_r_after_s", 4.5) if fp.get("smart_mash_r_after_s") is not None else 4.5)))
    smart_mash_e_after_s = max(0.0, min(10.0, float(fp.get("smart_mash_e_after_s", 2.5) if fp.get("smart_mash_e_after_s") is not None else 2.5)))
    smart_mash_combo_idx = 0
    smart_mash_combo_unlock_at = 0.0
    er_interlock_until = 0.0
    last_er_key = ""
    skill_ready_since: dict[tuple[str, str], float] = {}
    hud_miss_streak = 0
    smart_slot_stats: dict[str, int] = {
        "r": 0, "e": 0, "q": 0,
        "e_cd": 0, "e_lock": 0, "e_deb": 0, "e_swallow": 0,
    }
    smart_mash = bool(fp.get("smart_mash", False))
    raw_sm_chars = fp.get("smart_mash_chars")
    smart_mash_chars = [str(c) for c in raw_sm_chars if str(c) in ("1", "2", "3")] if isinstance(raw_sm_chars, list) else ["1", "2", "3"]
    if not smart_mash_chars:
        smart_mash_chars = ["1"]
    smart_mash_main_char = str(fp.get("smart_mash_main_char", 1) or "1")
    if smart_mash_main_char not in ("1", "2", "3"):
        smart_mash_main_char = "1"
    smart_mash_main_s = max(2.0, float(fp.get("smart_mash_main_s", 24.0) or 24.0))
    smart_mash_sub_s = max(1.0, float(fp.get("smart_mash_sub_s", 6.0) or 6.0))
    step_gap_s = max(0.04, min(1.0, float(fp.get("step_interval_ms", 140) or 140) / 1000.0))
    lmb_hold_s = max(0.15, min(3.0, float(fp.get("lmb_hold_s", 0.65) or 0.65)))
    smart_char_entered_at = time.perf_counter()
    smart_char_idx = 0
    last_f_break_at = 0.0
    skill_cooldowns: dict[str, dict[str, float]] = fp.get("skill_cooldowns") or {}
    last_auto_ult_at: dict[int, float] = {}
    rotation_name = str(fp.get("rotation_name", "") or "自定义打轴")

    flight = task._flight
    units = float(getattr(task, "_patrol_units", 3.2768))
    rid = str(getattr(planned, "route_id", "") or getattr(task, "_patrol_active_route_id", ""))
    mid = str(getattr(task, "_patrol_map_id", "sprout_valley"))
    map_id = mid
    from src.autopilot.shared_steering import load_effective_ppd
    raw_ppd = float(task.config.get("镜头转向灵敏度(像素/度)", 15.0) or 15.0)
    px_per_deg = load_effective_ppd(task, raw_ppd)
    world_guard = getattr(task, "_patrol_world_guard", None)

    localizer = _build_localizer_for_farm(task, rid, mid)
    shiny_action = _resolve_shiny_action(task.config)
    stop_on_shiny = (shiny_action != "off")
    mm_channel_on = stop_on_shiny
    ocr_gate_mode = _resolve_ocr_gate_mode(task.config.get("刷闪OCR距离复核", "soft"))
    buoy_level = _resolve_buoy_level(task.config.get("刷闪浮标识别档位", SHINY_BUOY_DEFAULT_LEVEL))
    buoy_level_cfg = SHINY_BUOY_LEVELS[buoy_level]
    if purpose == "shiny" and stop_on_shiny:
        try:
            from src.image.actual_special_kibo import get_active_icon_model_variant
            from src.image.minimap_special_icon import _get_world_buoy_cnn
            active_var = get_active_icon_model_variant()
            if active_var == "profile_v1":
                buoy_model_txt = "轻量精准(profile_v1)"
            elif active_var in ("experimental", "experimental_int8"):
                buoy_model_txt = active_var
            else:
                buoy_model_txt = "world_buoy_cnn" if _get_world_buoy_cnn() is not None else "模板回退"
        except Exception:
            buoy_model_txt = "模板回退"
        mm_det_init = _get_minimap_special_detector() if mm_channel_on else None
        mm_status_txt = (
            f"开启({getattr(mm_det_init, 'variant', 'cnn')})"
            if mm_det_init is not None
            else ("已开启但未加载CNN" if mm_channel_on else "关闭")
        )
        action_txt = "仅回避本线" if shiny_action == "avoid_route" else "停全部任务"
        task.log_info(
            f"[刷闪] 已启用遇闪保护（动作={action_txt}，3D档位={buoy_level_cfg['label']}，"
            f"3D模型={buoy_model_txt}，"
            f"小地图通道={mm_status_txt}，局部OCR距离门={ocr_gate_mode}）"
        )
    elif purpose == "shiny" and not stop_on_shiny:
        task.log_info("[刷闪] 遇闪动作已设为「关闭遇闪停机」（纯刷怪模式），跳过全部遇闪视觉检测")
    task.log_info(
        f"[刷闪全局配置] 排轴={'智能滚键盘' if smart_mash else '普通排轴'}（{rotation_name}）"
        f" | 强制实时A*={'开启（所有节点强制走A*）' if force_realtime_astar else '关闭（按单节点勾选）'}"
    )
    nav_graph = None
    if bool(fp.get("use_astar", False)) or force_realtime_astar:
        from src.map.nav_astar import get_nav_astar
        nav_graph = get_nav_astar(Path(__file__).resolve().parents[2], mid)
        if nav_graph is not None:
            task.log_info(f"[刷闪+导航] 已加载 2m 地面导航网格 ({mid}, {nav_graph.gw}x{nav_graph.gw})，启用 A* 绕障与隔墙防拉怪")
        else:
            task.log_info(f"[刷闪+导航] 当前地图 ({mid}) 无可用地面导航网格，自动退回普通寻路")
    stations = _build_station_plan(planned, route_entries, fp)
    zone_count = sum(1 for s in stations if s["is_zone"])

    started = time.perf_counter()
    deadline = started + loop_value * 60.0 if loop_mode == "minutes" else float("inf")
    max_rounds = 1 if loop_mode == "once" else (loop_value if loop_mode == "rounds" else 10**9)
    rounds_done = 0
    last_refresh = started
    refresh_pos = 0
    actions_executed = 0
    fights = 0
    active_char = "1"
    last_skill_cast: dict[tuple[str, str], float] = {}
    def _zone_respawn_cd_s() -> float:
        """读取用户在刷闪页右下角设置的「每轮奇波刷新冷却（分钟）」，未配置时默认 10 分钟。"""
        try:
            cfg_obj = getattr(task, "config", None)
            if cfg_obj is not None and hasattr(cfg_obj, "get"):
                for key in ("刷怪刷新冷却(分钟)", "刷闪刷新冷却(分钟)"):
                    val = cfg_obj.get(key)
                    if val is not None:
                        return max(0.0, float(val) * 60.0)
        except Exception:
            pass
        return 600.0

    zone_cd_map: dict[str, dict[str, Any]] = getattr(task, "_farm_zone_cd_map", None)
    if not isinstance(zone_cd_map, dict):
        zone_cd_map = {}
        setattr(task, "_farm_zone_cd_map", zone_cd_map)
    last_state_text = ""

    def _set_farm_state(text: str) -> None:
        nonlocal last_state_text
        if text == last_state_text:
            return
        last_state_text = text
        try:
            if hasattr(task, "info_set"):
                task.info_set("刷怪状态", text)
        except Exception:
            pass

    def _zone_key(st: dict[str, Any]) -> str:
        return f"{mid}:{round(float(st['x']), 1)},{round(float(st['y']), 1)}"

    def _publish_zone_cds() -> None:
        now_w = time.time()
        expired = [k for k, v in zone_cd_map.items() if float(v.get("ready_at", 0.0)) <= now_w - 5.0]
        for k in expired:
            zone_cd_map.pop(k, None)
        active_items = [
            {
                "name": str(v.get("name", "")),
                "x": round(float(v["x"]), 2),
                "y": round(float(v["y"]), 2),
                "radius_m": round(float(v.get("radius_m", 25.0)), 1),
                "ready_at": round(float(v["ready_at"]), 1),
                "kills": int(v.get("kills", 1)),
            }
            for v in zone_cd_map.values()
            if float(v.get("ready_at", 0.0)) > now_w and str(v.get("map_id", mid)) == mid
        ]
        try:
            if hasattr(task, "info_set"):
                task.info_set("围栏刷新冷却", json.dumps(active_items, ensure_ascii=False) if active_items else "")
        except Exception:
            pass

    def _record_zone_kill(
        st: dict[str, Any],
        *,
        override_cd_s: float | None = None,
        reset_timer: bool = False,
        override_kills: int | None = None,
    ) -> None:
        """击杀目标时记录该围栏冷却：普通据点沿用全局刷闪冷却；Boss 据点使用单航点 Boss 刷新时长（默认 60s）并重置倒计时。"""
        now_w = time.time()
        zk = _zone_key(st)
        cd_s = float(override_cd_s) if override_cd_s is not None else _zone_respawn_cd_s()
        if cd_s <= 0.0:
            zone_cd_map.pop(zk, None)
            _publish_zone_cds()
            return
        cur_cd = zone_cd_map.get(zk)
        if cur_cd is None or float(cur_cd.get("ready_at", 0.0)) <= now_w or reset_timer:
            prev_k = int(cur_cd.get("kills", 0)) if (cur_cd is not None and reset_timer) else 0
            next_k = int(override_kills) if override_kills is not None else (prev_k + 1)
            zone_cd_map[zk] = {
                "map_id": mid,
                "name": st["name"],
                "x": float(st["x"]),
                "y": float(st["y"]),
                "radius_m": float(st["radius_m"]),
                "ready_at": now_w + cd_s,
                "kills": max(1, next_k),
            }
            cd_total_s = int(round(cd_s))
            if override_cd_s is None:
                task.log_info(
                    f"【围栏冷却】据点「{st['name']}」首杀奇波，已启动 {cd_total_s // 60:02d}:{cd_total_s % 60:02d} 刷新倒计时"
                )
        else:
            cur_cd["kills"] = int(override_kills) if override_kills is not None else (int(cur_cd.get("kills", 0)) + 1)
        _publish_zone_cds()

    def _zone_cd_remaining(st: dict[str, Any]) -> float:
        cur_cd = zone_cd_map.get(_zone_key(st))
        if not cur_cd:
            return 0.0
        return max(0.0, float(cur_cd.get("ready_at", 0.0)) - time.time())

    _publish_zone_cds()

    pts0 = route_entries[0] if route_entries else {"x": 0.0, "y": 0.0}
    # 优先用 TP 落地实测坐标初始化当前位置，避免起点偏移
    traj = report.get("trajectory") if isinstance(report, dict) else None
    if isinstance(traj, list) and traj and isinstance(traj[-1], dict) and "x" in traj[-1] and "y" in traj[-1]:
        cur_pos = [float(traj[-1]["x"]), float(traj[-1]["y"])]
    else:
        cur_pos = [float(pts0["x"]), float(pts0["y"])]
    cur_heading = float(getattr(task, "_patrol_arrival_heading", 0.0) or 0.0)

    # 加载地图大小/中/小 Boss 点位（小 Boss 黄点 + 可 TP 大中 Boss 点），用于 37m/35m 距离门控
    _boss_world = None
    try:
        _reg_b = getattr(task, "_registry", None)
        if _reg_b is not None:
            _boss_world = _reg_b.get(task.config.get("地图")) or _reg_b.get(mid)
    except Exception:
        _boss_world = None
    try:
        from src.map.boss_sites import boss_sites as _load_boss_sites
        _real_boss_sites = [
            s for s in _load_boss_sites(mid, _boss_world)
            if s.get("kind") in ("minor", "teleport")
        ]
    except Exception:
        _real_boss_sites = []

    BOSS_DETECT_RANGE_M = 37.0
    BOSS_SUPPRESS_NORMAL_HP_RANGE_M = 35.0
    # 当前正在执行的软围栏据点目标模式：'auto'（按距离自动）| 'boss'（强制刷 Boss）| 'normal'（强制刷附近普通奇波）
    active_zone_boss_mode = "auto"

    def _resolve_station_boss_site(
        st_obj: dict[str, Any],
        radius_override_m: float | None = None,
    ) -> dict[str, Any] | None:
        """根据据点的 boss_zone_mode 与 Boss 距离解析所属 Boss 点：
        - 'normal'：强制按普通奇波据点处理，返回 None（不走 Boss 每日上限、原地等刷新与面向 Boss 强锁）；
        - 'boss'：强制按 Boss 据点处理，绑定附近最近的 Boss 点（放宽绑定半径至 max(r+35m, 80m)）；
        - 'auto'（默认/兼容老线路）：沿用既有距离阈值 <= max(r+15m, 35m)。
        """
        if not _real_boss_sites:
            return None
        mode = str(st_obj.get("boss_zone_mode") or "auto").strip().lower()
        if mode == "normal":
            return None
        sx, sy = float(st_obj["x"]), float(st_obj["y"])
        best_s = None
        best_d2 = float("inf")
        for _bs in _real_boss_sites:
            _d2 = (sx - float(_bs["x"])) ** 2 + (sy - float(_bs["y"])) ** 2
            if _d2 < best_d2:
                best_d2 = _d2
                best_s = _bs
        if best_s is None:
            return None
        dist_m = math.sqrt(best_d2) / max(0.5, units)
        rm = float(radius_override_m if radius_override_m is not None else st_obj.get("radius_m", 20.0))
        if mode == "boss":
            return best_s if dist_m <= max(rm + 35.0, 80.0) else None
        return best_s if dist_m <= max(rm + 15.0, 35.0) else None

    boss_daily_store = _BossDailyKillStore(getattr(task, "storage_root", None) or getattr(task, "data_root", None))
    boss_fight_state: dict[str, Any] = {
        "active": False,
        "name": "",
        "ocr_tried": False,
        "bars": 0,
        "total_bars": 0,
        "furious": False,
        "last_log_t": 0.0,
        "started_t": 0.0,
        "last_seen_t": 0.0,
        "miss_since_t": 0.0,
        "last_hp_ratio": 1.0,
        "min_hp_ratio": 1.0,
    }

    def _reset_boss_fight_state() -> None:
        boss_fight_state.update(
            active=False,
            name="",
            ocr_tried=False,
            bars=0,
            total_bars=0,
            furious=False,
            last_log_t=0.0,
            started_t=0.0,
            last_seen_t=0.0,
            miss_since_t=0.0,
            last_hp_ratio=1.0,
            min_hp_ratio=1.0,
        )

    def _boss_proximity_state() -> tuple[dict[str, Any] | None, float, bool, bool]:
        """返回 (最近Boss点, 距离_m, 是否允许识别Boss血条<=37m, 是否关闭普通血条识别<=35m)。"""
        # 空中飞行转场期间路过 Boss 区域不开战，关闭 Boss 血条检测与叠加框
        if getattr(task, "_farm_flight_leg_active", False):
            return None, float("inf"), False, False
        # 据点显式设为「刷附近普通奇波」时：全程屏蔽 Boss 顶部血条检测、保留普通奇波红血条识别
        if active_zone_boss_mode == "normal":
            return None, float("inf"), False, False
        if not _real_boss_sites:
            if active_zone_boss_mode == "boss":
                return None, float("inf"), True, True
            return None, float("inf"), False, False
        px, py = float(cur_pos[0]), float(cur_pos[1])
        best_site = None
        best_d2 = float("inf")
        for s in _real_boss_sites:
            d2 = (px - float(s["x"])) ** 2 + (py - float(s["y"])) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_site = s
        dist_m = math.sqrt(best_d2) / max(0.5, units)
        if active_zone_boss_mode == "boss":
            return best_site, dist_m, True, True
        return best_site, dist_m, (dist_m <= BOSS_DETECT_RANGE_M), (dist_m <= BOSS_SUPPRESS_NORMAL_HP_RANGE_M)

    def _observe_boss_status(boss_st, nearest_boss: dict[str, Any] | None, *, frame=None, hud_visible: bool | None = None) -> None:
        now_b = time.perf_counter()
        if boss_st is None:
            if not boss_fight_state["active"]:
                return
            # 大招演出/过场动画隐藏 UI 时，直接冻结 Boss 存活状态，绝不误判为血条消失
            eff_hud_vis = hud_visible
            if eff_hud_vis is None and frame is not None:
                try:
                    from src.perception.combat_target import read_skill_readiness
                    eff_hud_vis = bool(read_skill_readiness(frame).hud_visible)
                except Exception:
                    eff_hud_vis = True
            if eff_hud_vis is False:
                return
            if float(boss_fight_state.get("miss_since_t", 0.0) or 0.0) <= 0.0:
                boss_fight_state["miss_since_t"] = now_b
                return
            miss_dur = now_b - float(boss_fight_state["miss_since_t"])
            was_low_final = (
                int(boss_fight_state.get("bars", 1) or 1) <= 1
                and float(boss_fight_state.get("last_hp_ratio", 1.0)) <= 0.25
            )
            need_miss_s = 1.6 if was_low_final else 3.2
            if miss_dur < need_miss_s:
                return
            bname = boss_fight_state["name"] or (nearest_boss.get("name") if nearest_boss else "") or "Boss"
            task.log_info(f"【Boss战结束】「{bname}」血条连续消失 {miss_dur:.1f}s")
            _reset_boss_fight_state()
            return
        boss_fight_state["miss_since_t"] = 0.0
        boss_fight_state["last_seen_t"] = now_b
        if not boss_fight_state["name"]:
            ocr_name = (getattr(boss_st, "boss_name", "") or "").strip()
            site_name = (nearest_boss.get("name") if nearest_boss else "") or ""
            boss_fight_state["name"] = ocr_name or site_name
        if getattr(boss_st, "boss_name", ""):
            boss_fight_state["ocr_tried"] = True
        bname = boss_fight_state["name"] or "Boss"
        total_b = max(int(boss_fight_state["total_bars"]), int(boss_st.total_bars))
        bars_b = min(total_b, int(boss_st.bars_remaining)) if total_b > 0 else int(boss_st.bars_remaining)
        cur_hp_r = float(boss_st.hp_ratio)
        eff_total_hp = (float(bars_b - 1) + cur_hp_r) / float(max(1, total_b))
        is_fur = bool(boss_st.fury_detected or eff_total_hp <= 0.50)

        if not boss_fight_state["active"]:
            boss_fight_state.update(
                active=True,
                bars=bars_b,
                total_bars=total_b,
                furious=is_fur,
                last_log_t=now_b,
                started_t=now_b,
                last_seen_t=now_b,
                miss_since_t=0.0,
                last_hp_ratio=cur_hp_r,
                min_hp_ratio=eff_total_hp,
            )
            task.log_info(
                f"【Boss战】锁定「{bname}」（{bars_b}/{total_b}条血 · HP {int(round(cur_hp_r * 100))}% · 破刃 {int(round(boss_st.break_ratio * 100))}%）"
            )
            return

        boss_fight_state["total_bars"] = total_b
        boss_fight_state["last_hp_ratio"] = cur_hp_r
        if eff_total_hp < float(boss_fight_state.get("min_hp_ratio", 1.0)):
            boss_fight_state["min_hp_ratio"] = eff_total_hp
        if bars_b < int(boss_fight_state["bars"]):
            boss_fight_state["bars"] = bars_b
            task.log_info(f"【Boss换血】「{bname}」剩余 {bars_b}/{total_b} 条血")
        if is_fur and not boss_fight_state["furious"]:
            boss_fight_state["furious"] = True
            reason_f = "检测到 FURY 标识" if boss_st.fury_detected else f"总血量 {int(round(eff_total_hp * 100))}% <= 50%"
            task.log_info(f"【Boss狂暴】「{bname}」进入狂暴状态（{reason_f}）")

    def _detect_combat_here(frame, *, in_combat_already: bool = False) -> dict[str, Any] | None:
        nearest_b, _, allow_b, suppress_n = _boss_proximity_state()
        need_name = bool(allow_b and not boss_fight_state["ocr_tried"])
        ocr_eng = getattr(task, "ocr", None) if need_name else None
        det = _detect_combat_target(
            frame,
            target_name="",
            ocr=ocr_eng,
            in_combat_already=in_combat_already,
            allow_boss_hp=allow_b,
            suppress_normal_hp=suppress_n,
            read_boss_name=need_name,
        )
        if allow_b:
            _observe_boss_status(det.get("boss") if isinstance(det, dict) else None, nearest_b, frame=frame)
        return det

    task.log_info(
        f"刷闪工作站启动："
        f"据点 {zone_count} 个，排轴「{rotation_name}」（{len(actions)} 步），"
        f"循环={'单程交棒' if loop_mode == 'once' else ('无限' if loop_mode == 'infinite' else f'{loop_value} ' + ('轮' if loop_mode == 'rounds' else '分钟'))}",
        notify=True,
    )

    def _alive() -> bool:
        return (
            getattr(task, "enabled", True)
            and not getattr(task.executor, "paused", False)
            and not getattr(task.executor, "exit_event").is_set()
        )

    def _grab_world():
        f = task.next_frame()
        if f is None or task._diagnostic_screen(f) != "world":
            return None
        try:
            from src.perception.debug_overlay import get_debug_overlay
            ov_enabled = bool(getattr(task, "config", {}).get("识别框叠加显示", False))
            ov = get_debug_overlay()
            ov.set_enabled(ov_enabled)
            if ov_enabled:
                get_hwnd = getattr(task, "get_game_hwnd", None)
                hwnd_val = get_hwnd() if callable(get_hwnd) else getattr(getattr(task, "hwnd", None), "hwnd", None)
                if hwnd_val:
                    ov.update_layer("hwnd_sync", (), hwnd=int(hwnd_val), frame_size=(f.shape[1], f.shape[0]))
        except Exception:
            pass
        return f

    heading_reader = task._patrol_heading_reader() if hasattr(task, "_patrol_heading_reader") else None
    fwd_key = str(getattr(flight, "forward_key", "w") or "w")
    is_walking = False
    first_fix_done = False
    last_fix_ok_t = time.perf_counter()
    last_blind_log_t = 0.0
    last_pose_publish = 0.0
    last_nav_log = 0.0
    last_crop_save = 0.0
    saved_crops = 0
    last_refresh_pos = (cur_pos[0], cur_pos[1])

    def _set_combat_anchor(ax: float, ay: float, radius_m: float = 20.0) -> None:
        if hasattr(task, "info_set"):
            try:
                task.info_set("战斗锚点圈", f"{ax:.1f},{ay:.1f},{radius_m:.0f}")
            except Exception:
                pass

    def _clear_combat_anchor() -> None:
        if hasattr(task, "info_set"):
            try:
                task.info_set("战斗锚点圈", "")
            except Exception:
                pass

    def _maybe_switch_refresh_35m() -> None:
        """赶路/绕圈时每移动满 35m 自动按 1→2→3 切一次角色，刷新游戏 35m 特殊奇波探测范围。"""
        nonlocal last_refresh_pos, refresh_pos, active_char
        if not scan_switch_enabled:
            return
        moved_m = math.hypot(cur_pos[0] - last_refresh_pos[0], cur_pos[1] - last_refresh_pos[1]) / units
        if moved_m >= 35.0:
            rk = str(refresh_keys[refresh_pos % len(refresh_keys)])
            refresh_pos += 1
            last_refresh_pos = (cur_pos[0], cur_pos[1])
            if _tap_key(rk, 0.05) and rk in ("1", "2", "3"):
                active_char = rk

    def _cnn_scan_burst(frames: int = 3) -> bool:
        """走出 20m 战斗临时范围后连续采样几帧执行 CNN 刷闪扫描，命中返回 True。"""
        if purpose != "shiny":
            return False
        for _ in range(max(1, frames)):
            if not _alive():
                return False
            f_b = _grab_world()
            if f_b is not None:
                _update_pose(f_b)
                if _check_shiny_stop(f_b):
                    return True
            time.sleep(0.14)
        return False

    def _tap_key(key: str, hold_s: float = 0.06) -> bool:
        """直通发送按键（绕开飞行控制器状态机锁死，自动按用户按键绑定映射动作键）。"""
        if callable(world_guard) and world_guard() is False:
            return False
        from src.interaction.key_config import get_game_keys
        gk = get_game_keys(task)
        act_map = {
            "f": gk["interact"],
            "e": gk["skill_e"],
            "r": gk["skill_r"],
            "q": gk["skill_q"],
            "shift": gk["sprint"],
            "space": gk["ascend"],
            "t": gk["mount"],
        }
        actual_key = act_map.get(str(key).lower(), key)
        duration = max(0.03, float(hold_s))
        try:
            task.send_key_down(actual_key, activate=False, ttl_ms=math.ceil(duration * 1000))
            time.sleep(duration)
            return True
        except Exception:
            return False
        finally:
            try:
                task.send_key_up(actual_key)
            except Exception:
                pass

    def _keep_walking(lease_s: float = 1.0) -> None:
        """在地面守卫允许时按住或续期前进键。"""
        nonlocal is_walking
        if not _alive() or (callable(world_guard) and world_guard() is False):
            _stop_walking()
            return
        ttl_ms = math.ceil(lease_s * 1000)
        try:
            if is_walking:
                renew = getattr(task.interaction, 'renew_key', None)
                if callable(renew):
                    renew(fwd_key, ttl_ms=ttl_ms)
            else:
                is_walking = task.send_key_down(fwd_key, activate=False, ttl_ms=ttl_ms)
        except OSError as exc:
            task.log_debug(f'前进键派发异常：{exc}')

    def _stop_walking() -> None:
        nonlocal is_walking
        if is_walking:
            try:
                task.send_key_up(fwd_key)
            except Exception:
                pass
            is_walking = False

    def _walk_forward(duration_s: float) -> None:
        """短距离贴近（用于锁定后冲向怪物）。"""
        dur = max(0.08, min(1.5, float(duration_s)))
        _keep_walking(dur + 0.25)
        time.sleep(dur)
        _stop_walking()

    def _maybe_save_combat_crop(frame, det_label: str, bbox: tuple[int, int, int, int]) -> None:
        nonlocal last_crop_save, saved_crops
        cfg_c = getattr(task, "config", None) or {}
        if saved_crops >= 120 or not (bool(cfg_c.get("识别框叠加显示", False)) and bool(cfg_c.get("诊断模式", False) or cfg_c.get("超级诊断模式", False))):
            return
        now_c = time.perf_counter()
        if now_c - last_crop_save < 1.5:
            return
        try:
            from pathlib import Path
            fh, fw = frame.shape[:2]
            bx, by, bw, bh = bbox
            cx, cy = bx + bw // 2, by + bh // 2
            x0, y0 = max(0, cx - 48), max(0, cy - 48)
            x1, y1 = min(fw, cx + 48), min(fh, cy + 48)
            if x1 - x0 < 20 or y1 - y0 < 20:
                return
            out_dir = Path(task.storage_root) / "special_kibo_outputs" / "combat_target_crops"
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = out_dir / f"{int(time.time())}_{saved_crops:03d}_{det_label}.jpg"
            ok, buf = cv2.imencode(".jpg", frame[y0:y1, x0:x1], [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if ok:
                buf.tofile(str(fname))
                last_crop_save = now_c
                saved_crops += 1
        except Exception:
            pass

    def _update_pose(frame):
        nonlocal cur_pos, cur_heading, last_pose_publish, first_fix_done, last_fix_ok_t, v89_dead_man_braking
        now = time.perf_counter()
        got_arrow_hdg = False
        # 停步刚转镜头后角色身体尚未起步，小地图箭头仍停在旧朝向，0.55s 内禁止用旧箭头覆盖已转好的镜头角
        arrow_locked = now < getattr(_update_pose, "_turn_lock_until", 0.0)
        if heading_reader is not None and not arrow_locked:
            try:
                ch = heading_reader.read(frame, source="minimap_arrow")
                if ch is not None and ch.heading is not None and math.isfinite(float(ch.heading)):
                    has_hist = bool(getattr(_update_pose, "_has_arrow_hist", False))
                    pend_hdg = getattr(_update_pose, "_pending_arrow_hdg", None)
                    in_turn_win = now < getattr(_update_pose, "_expected_turn_until", 0.0)
                    accepted_h, next_h, next_pend = _accept_arrow_heading(
                        float(ch.heading),
                        cur_heading,
                        has_history=has_hist,
                        pending_hdg=pend_hdg,
                        in_turn_window=in_turn_win,
                    )
                    setattr(_update_pose, "_pending_arrow_hdg", next_pend)
                    if accepted_h:
                        if has_hist:
                            diff_h = ((next_h - cur_heading + 180.0) % 360.0) - 180.0
                            alpha_h = 0.65 if in_turn_win else 0.35
                            cur_heading = (cur_heading + diff_h * alpha_h) % 360.0
                        else:
                            cur_heading = next_h
                        setattr(_update_pose, "_has_arrow_hist", True)
                        got_arrow_hdg = True
            except Exception:
                pass
        if localizer is not None:
            try:
                in_flight_leg = bool(getattr(task, "_farm_flight_leg_active", False))
                prev_px, prev_py = cur_pos[0], cur_pos[1]
                dt_since_fix = now - last_fix_ok_t
                stale_fix = (not first_fix_done) or (dt_since_fix >= 1.5)
                # 步行/飞行时沿当前朝向做速度前推作为搜索起点（不改 cur_pos）：
                # 飞行段按 ~16m/s 前推并切方案 F，步行段按 ~4.2m/s 前推。
                if first_fix_done and is_walking and 0.03 <= dt_since_fix <= 0.80:
                    rad_p = math.radians(cur_heading)
                    if in_flight_leg:
                        lead_u = min(12.0, dt_since_fix * 16.0) * units
                    else:
                        lead_u = min(4.0, dt_since_fix * 4.2) * units
                    prior_xy = (prev_px + math.cos(rad_p) * lead_u, prev_py + math.sin(rad_p) * lead_u)
                else:
                    prior_xy = (prev_px, prev_py)
                t_loc0 = time.perf_counter()
                fix = localizer.locate(
                    frame,
                    now,
                    prior=prior_xy,
                    force_sift=stale_fix,
                    moving=is_walking,
                    heading_hint=cur_heading,
                    flight_mode=in_flight_leg,
                )
                setattr(_update_pose, "_last_loc_ms", (time.perf_counter() - t_loc0) * 1000.0)
                if fix is not None and getattr(fix, "accepted", False) and fix.position is not None:
                    cur_pos = [float(fix.position[0]), float(fix.position[1])]
                    last_fix_ok_t = now
                    v89_dead_man_braking = False
                    if first_fix_done and not got_arrow_hdg and is_walking:
                        mdx, mdy = cur_pos[0] - prev_px, cur_pos[1] - prev_py
                        disp_u = math.hypot(mdx, mdy)
                        if in_flight_leg:
                            # 飞行段禁止单帧位移毛刺直接覆盖朝向，仅在位移显著且与当前朝向夹角 <=50° 时平滑微调
                            if disp_u >= 3.0 * units:
                                disp_hdg = math.degrees(math.atan2(mdy, mdx)) % 360.0
                                diff_d = ((disp_hdg - cur_heading + 180.0) % 360.0) - 180.0
                                if abs(diff_d) <= 50.0:
                                    cur_heading = (cur_heading + diff_d * 0.25) % 360.0
                        elif disp_u >= 2.0 * units:
                            cur_heading = math.degrees(math.atan2(mdy, mdx)) % 360.0
                    first_fix_done = True
                    if not got_arrow_hdg and getattr(fix, "heading", None) is not None and math.isfinite(float(fix.heading)):
                        fh_deg = float(fix.heading) % 360.0
                        if in_flight_leg:
                            diff_fh = ((fh_deg - cur_heading + 180.0) % 360.0) - 180.0
                            if abs(diff_fh) <= 50.0:
                                cur_heading = (cur_heading + diff_fh * 0.35) % 360.0
                        else:
                            cur_heading = fh_deg
                elif v89_mode in ("no_mesh_recorded", "mesh_astar") and first_fix_done and (now - last_fix_ok_t) >= 1.8:
                    v89_dead_man_braking = True
            except Exception as _loc_exc:
                if now - getattr(_update_pose, "_last_err_log", 0.0) >= 5.0:
                    setattr(_update_pose, "_last_err_log", now)
                    task.log_info(f"[刷怪定位异常] {type(_loc_exc).__name__}: {_loc_exc}")
        if now - last_pose_publish >= 0.15:
            last_pose_publish = now
            try:
                from src.map.geometry import Point
                # 仅在取得真实视觉定位后才上报轨迹与实际覆盖，避免未定位时在 TP/Boss 锚点原地画假覆盖圈
                if first_fix_done and hasattr(task, "_patrol_trace"):
                    task._patrol_trace(Point(cur_pos[0], cur_pos[1]), 6.0, "estimated", label="farm", captured_at=now)
                if hasattr(task, "info_set"):
                    task.info_set("当前坐标", f"{cur_pos[0]:.1f}, {cur_pos[1]:.1f}")
                    task.info_set("当前朝向", f"{cur_heading:.1f}°")
            except Exception:
                pass
            # 刷闪全程同步战斗 HUD + 敌方血条/锁定星识别框叠加（仅在用户开启叠加显示时运行）
            try:
                from src.perception.debug_overlay import get_debug_overlay
                if get_debug_overlay().is_enabled():
                    from src.perception.combat_target import detect_boss_hud, publish_combat_ui_overlay
                    _, _, _ov_allow_b, _ov_suppress_n = _boss_proximity_state()
                    _ov_boss = detect_boss_hud(frame) if _ov_allow_b else None
                    publish_combat_ui_overlay(frame, include_targets=True, boss_status=_ov_boss, skip_normal_hp=_ov_suppress_n)
            except Exception:
                pass

    def _sync_takeoff_mode() -> str:
        from src.interaction.flight import TAKEOFF_DOUBLE_PRESS, TAKEOFF_HOLD
        cfg_mode = str(task.config.get("起飞方式", "连续跳跃") or "连续跳跃")
        flight.takeoff_mode = TAKEOFF_HOLD if cfg_mode in ("长按跳跃", "长按空格") else TAKEOFF_DOUBLE_PRESS
        return cfg_mode

    def _is_airborne_now() -> tuple[bool, str]:
        try:
            from src.image.flight_pixel_detector import detect_flight_pixels
            f_air = _grab_world()
            if f_air is None:
                return False, "no_frame"
            res = detect_flight_pixels(f_air)
            return res.status == "airborne", str(res.status)
        except Exception as exc:
            return False, f"err:{type(exc).__name__}"

    def _takeoff_and_ascend(ascend_s: float) -> tuple[bool, str]:
        """复用巡航同款起飞逻辑并同步用户配置的「起飞方式」（连续跳跃 / 长按跳跃），带脱战重试与离地实测校验。"""
        cfg_mode = _sync_takeoff_mode()
        airborne, status = _is_airborne_now()
        if airborne:
            task.log_info(f"【遇闪起飞】当前已处于飞行状态（起飞方式={cfg_mode}），直接拉升 {ascend_s:.1f}s")
        else:
            for attempt in range(1, 4):
                try:
                    if hasattr(flight, "takeoff"):
                        flight.takeoff(screen_guard=world_guard)
                    else:
                        flight.hold(flight.ascend_key, 0.75, screen_guard=world_guard)
                except Exception as exc:
                    task.log_info(f"【遇闪起飞】第 {attempt}/3 次调用起飞异常（起飞方式={cfg_mode}）：{type(exc).__name__}: {exc}")
                time.sleep(0.45)
                airborne, status = _is_airborne_now()
                task.log_info(f"【遇闪起飞】第 {attempt}/3 次校验（起飞方式={cfg_mode}）：status={status}")
                if airborne:
                    break
                if attempt < 3:
                    # 战斗后摇或受击硬直期间可能吞掉起飞键：短暂后撤拉开后再试
                    try:
                        _tap_key("s", 0.65)
                        time.sleep(0.25)
                    except Exception:
                        time.sleep(0.35)
        if airborne and ascend_s > 0:
            try:
                flight.hold(flight.ascend_key, ascend_s, screen_guard=world_guard)
            except Exception as exc:
                task.log_info(f"【遇闪起飞】升空拉高异常：{type(exc).__name__}: {exc}")
        return airborne, cfg_mode

    def _pit_takeoff_escape(
        target_xy: tuple[float, float] | None = None,
        *,
        attempt_num: int = 1,
        max_attempts: int = 2,
    ) -> str:
        """掉坑起飞脱困外层保护：全程挂起陆行防起飞自动按 T 保护，落地后留 1.5s 宽限期再恢复。"""
        task._farm_pit_escape_active = True
        try:
            return _pit_takeoff_escape_impl(target_xy, attempt_num=attempt_num, max_attempts=max_attempts)
        finally:
            task._farm_pit_escape_active = False
            task._farm_pit_escape_grace_until = time.perf_counter() + 1.5

    def _pit_takeoff_escape_impl(
        target_xy: tuple[float, float] | None = None,
        *,
        attempt_num: int = 1,
        max_attempts: int = 2,
    ) -> str:
        """掉坑/大高低差起飞脱困：
        1. 先按后退键 S 2.5s 拉开与崖壁/坑壁的距离（避免贴墙攀爬状态无法起飞）；
        2. 再按前进键 W 0.5s 摆正朝向；
        3. 使用巡航同款起飞方式（空格、空格、长按 0.5s 空格）起飞；
        4. 边往前飞（W）边持续上升（Space）4.0s，随后立刻按 T 下落落地；
        全程保持最高优先级异色奇波检测，遇闪立即中断并传回起点结束全部任务。
        """
        nonlocal cur_heading
        from src.interaction.flight import TAKEOFF_DOUBLE_PRESS, DEFAULT_DISMOUNT_KEY

        _stop_walking()
        try:
            flight.release_all()
        except Exception:
            pass
        start_xy = (float(cur_pos[0]), float(cur_pos[1]))
        _set_farm_state(f"掉坑起飞脱困 ({attempt_num}/{max_attempts})")
        task.log_info(
            f"[掉坑起飞脱困] 第 {attempt_num}/{max_attempts} 次：后退 S 2.5s -> 前进 W 0.5s -> 巡航同款起飞(空格×2+长按0.5s) -> 边飞边升 4.0s -> 按 T 下落"
        )

        def _hold_checked(keys: tuple[str, ...], duration_s: float) -> str:
            t_end = time.perf_counter() + max(0.0, float(duration_s))
            held_now: list[str] = []
            try:
                for k in keys:
                    task.send_key_down(k, activate=False, ttl_ms=max(1, math.ceil((t_end - time.perf_counter()) * 1000)))
                    held_now.append(k)
                while time.perf_counter() < t_end:
                    if not _alive():
                        return "stopped"
                    f_chk = _grab_world()
                    if f_chk is not None:
                        _update_pose(f_chk)
                        if _check_shiny_stop(f_chk):
                            return "shiny_stop"
                    time.sleep(min(0.18, max(0.03, t_end - time.perf_counter())))
                return "ok"
            finally:
                for k in reversed(held_now):
                    try:
                        task.send_key_up(k)
                    except Exception:
                        pass

        # 1. 后退 S 2.5s 留出起飞余量空间
        st_s = _hold_checked(("s",), 2.5)
        if st_s != "ok":
            return st_s
        time.sleep(0.08)

        # 若有目标点，起飞前把朝向对齐目标方向
        if target_xy is not None and _alive():
            f_turn = _grab_world()
            if f_turn is not None:
                _update_pose(f_turn)
                if _check_shiny_stop(f_turn):
                    return "shiny_stop"
            brg_esc = math.degrees(math.atan2(target_xy[1] - cur_pos[1], target_xy[0] - cur_pos[0])) % 360.0
            for _ in range(5):
                if not _alive():
                    return "stopped"
                cur_heading = _turn_toward_bearing(task, cur_heading, brg_esc, px_per_deg=px_per_deg, deadband_deg=5.0)
                if abs(((brg_esc - cur_heading + 180.0) % 360.0) - 180.0) <= 22.0:
                    break
                time.sleep(0.025)

        # 2. 前进 W 0.5s 摆正姿态且不贴死墙面
        st_w = _hold_checked(("w",), 0.5)
        if st_w != "ok":
            return st_w
        time.sleep(0.06)

        # 3. 巡航同款起飞：空格、空格、长按 0.5s 空格
        prev_mode = getattr(flight, "takeoff_mode", TAKEOFF_DOUBLE_PRESS)
        try:
            flight.takeoff_mode = TAKEOFF_DOUBLE_PRESS
            if hasattr(flight, "takeoff"):
                flight.takeoff(screen_guard=world_guard)
            else:
                _tap_key("space", 0.05)
                time.sleep(0.12)
                _tap_key("space", 0.05)
                time.sleep(0.12)
                _tap_key("space", 0.50)
        except Exception as exc:
            task.log_info(f"[掉坑起飞脱困] 起飞调用异常：{type(exc).__name__}: {exc}")
        finally:
            try:
                flight.takeoff_mode = prev_mode
            except Exception:
                pass

        if not _alive():
            return "stopped"
        f_after_to = _grab_world()
        if f_after_to is not None:
            _update_pose(f_after_to)
            if _check_shiny_stop(f_after_to):
                return "shiny_stop"

        # 4. 边往前飞（W）边持续上升（Space）4.0s，随后立刻按 T 下落
        ascend_k = str(getattr(flight, "ascend_key", "space") or "space")
        st_fly = _hold_checked(("w", ascend_k), 4.0)
        if st_fly == "shiny_stop":
            return "shiny_stop"
        if st_fly == "stopped":
            return "stopped"

        dismount_k = str(getattr(flight, "dismount_key", DEFAULT_DISMOUNT_KEY) or "t")
        _tap_key(dismount_k, 0.08)
        t_land_end = time.perf_counter() + 0.55
        while time.perf_counter() < t_land_end:
            if not _alive():
                return "stopped"
            f_land = _grab_world()
            if f_land is not None:
                _update_pose(f_land)
                if _check_shiny_stop(f_land):
                    return "shiny_stop"
            time.sleep(0.12)

        moved_m = math.hypot(cur_pos[0] - start_xy[0], cur_pos[1] - start_xy[1]) / units
        task.log_info(
            f"[掉坑起飞脱困] 第 {attempt_num}/{max_attempts} 次完成（已按 {dismount_k.upper()} 下落，净位移 {moved_m:.1f}m）"
        )
        return "escaped" if moved_m >= 2.2 else "failed"

    def _safe_disengage_for_shiny() -> None:
        """战斗中遇闪保护：先停手松全部键 + 解锁中键 + 若仍在进战则后撤拉脱，再尝试起飞升空。"""
        _stop_walking()
        try:
            flight.release_all()
        except Exception:
            pass
        try:
            ex = getattr(task, "executor", None)
            if ex is not None and hasattr(ex, "mouse_up"):
                ex.mouse_up(key="left")
        except Exception:
            pass
        time.sleep(0.15)
        try:
            f_sh = _grab_world()
            if f_sh is not None:
                from src.perception.combat_target import detect_boss_hud, detect_enemy_hp_bars, detect_lockon_star
                _, _, _sh_allow_b, _sh_suppress_n = _boss_proximity_state()
                stars_sh = detect_lockon_star(f_sh)
                if stars_sh:
                    _dispatch_mmb(task, screen_guard=world_guard)
                    task.log_info("【遇闪保护】已停手并按中键解除目标锁定")
                    time.sleep(0.18)
                    stars_sh = []
                _sh_boss = detect_boss_hud(f_sh) if _sh_allow_b else None
                _sh_hp = False if _sh_suppress_n else bool(_filter_farm_hp_bars(detect_enemy_hp_bars(f_sh), stars_sh))
                if _sh_boss is not None or _sh_hp:
                    task.log_info("【遇闪保护】检测到仍处于战斗状态，后撤拉开尝试脱战…")
                    _tap_key("s", 1.25)
                    time.sleep(0.22)
        except Exception as exc:
            task.log_info(f"【遇闪保护】停手脱战检测异常：{type(exc).__name__}: {exc}")

    def _teleport_to_point(tp_target: dict[str, Any], *, log_prefix: str = "【自动传送】") -> tuple[bool, str]:
        tp_name = str(tp_target.get("name") or "目标传送点")
        tp_x = float(tp_target.get("x", 0.0))
        tp_y = float(tp_target.get("y", 0.0))
        if not hasattr(task, "_patrol_teleport"):
            task.log_info(f"{log_prefix}当前执行环境不支持自动传送，请手动传送回「{tp_name}」")
            return False, tp_name
        try:
            from src.map.geometry import Point

            task.log_info(f"{log_prefix}正在打开大地图传送至「{tp_name}」({tp_x:.1f}, {tp_y:.1f})…")
            task._patrol_teleport(tp_target, Point(cur_pos[0], cur_pos[1]), 20.0, skip_arrival_calibration=True)
            task.log_info(f"{log_prefix}已传送至「{tp_name}」")
            return True, tp_name
        except Exception as exc:
            task.log_info(f"{log_prefix}传送至「{tp_name}」失败：{type(exc).__name__}: {exc}")
            return False, tp_name

    def _route_start_tp_target() -> dict[str, Any] | None:
        tp_entry = route_entries[0] if route_entries else None
        if not isinstance(tp_entry, dict):
            return None
        tp_name = str(tp_entry.get("name") or "线路起点")
        dep = tp_entry.get("departure_ref") if isinstance(tp_entry.get("departure_ref"), dict) else {}
        tp_x = float(dep.get("x", tp_entry.get("x", 0.0)))
        tp_y = float(dep.get("y", tp_entry.get("y", 0.0)))
        tp_kind = str(dep.get("kind") or "teleport")
        return {"x": tp_x, "y": tp_y, "name": tp_name, "kind": tp_kind}

    def _teleport_back_to_route_start(*, log_prefix: str = "【遇闪回城】") -> tuple[bool, str]:
        """打开大地图并传送回当前刷闪线路的 TP 起点。"""
        tp_target = _route_start_tp_target()
        if tp_target is None:
            return False, ""
        return _teleport_to_point(tp_target, log_prefix=log_prefix)

    def _click_norm_pos(rx: float, ry: float) -> bool:
        click_rel = getattr(task, "click_relative", None)
        if callable(click_rel):
            try:
                return click_rel(float(rx), float(ry)) is not False
            except Exception:
                return False
        inter = getattr(task, "_interaction", None)
        if inter is not None and hasattr(inter, "click_relative"):
            try:
                return inter.click_relative(float(rx), float(ry)) is not False
            except Exception:
                return False
        return False

    def _release_all_combat_inputs() -> None:
        _stop_walking()
        try:
            flight.release_all()
        except Exception:
            pass
        try:
            ex = getattr(task, "executor", None)
            if ex is not None and hasattr(ex, "mouse_up"):
                ex.mouse_up(key="left")
        except Exception:
            pass

    def _handle_full_wipe_revive(*, watch_s: float = 7.5) -> bool:
        """全队阵亡兜底：在复苏弹窗淡入前即停手观察，确认「复苏」按钮后点击并等待满血复活回大世界。

        返回 True 表示已确认并完成全灭复苏；返回 False 表示期间队伍血量自行恢复（如大招动画/UI隐藏）可继续战斗。
        """
        nonlocal death_retry_triggered
        from src.perception.combat_target import read_party_status

        _release_all_combat_inputs()
        _set_farm_state("全队血量归零 · 等待复苏界面")
        task.log_info("【全队阵亡兜底】检测到队伍全员血量归零，停手进入复苏弹窗观察窗口…")
        watch_end = time.perf_counter() + max(2.0, float(watch_s))
        clicked_revive = False
        while _alive() and time.perf_counter() < watch_end:
            if shiny_triggered_flag:
                return False
            f_raw = task.next_frame()
            if f_raw is not None:
                btn_xy = _ocr_find_revive_button(task, f_raw)
                if btn_xy is not None:
                    rx, ry = btn_xy
                    _set_farm_state("全队阵亡 · 点击「复苏」")
                    task.log_info(
                        f"【全队阵亡兜底】检测到「复苏」界面（按钮位置 {rx:.3f}, {ry:.3f}），点击复苏并等待满血复活",
                        notify=True,
                    )
                    for click_try in range(3):
                        if not _alive() or shiny_triggered_flag:
                            return False
                        _click_norm_pos(rx, ry)
                        clicked_revive = True
                        time.sleep(1.1)
                        f_chk = task.next_frame()
                        if f_chk is None:
                            break
                        still_btn = _ocr_find_revive_button(task, f_chk)
                        if still_btn is None:
                            break
                        rx, ry = still_btn
                        task.log_info(f"【全队阵亡兜底】「复苏」按钮仍在画面上，补点第 {click_try + 2} 次…")
                    break
                # 若仍处于正常大世界且有已知槽位血量恢复（如大招演出/瞬时UI闪烁），立刻恢复战斗不误触发
                try:
                    is_world_raw = (task._diagnostic_screen(f_raw) == "world")
                except Exception:
                    is_world_raw = False
                if is_world_raw and death_tracker.seen_alive_slots:
                    p_chk = read_party_status(f_raw)
                    if any(
                        p.slot in death_tracker.seen_alive_slots and p.hp_ratio > 0.05
                        for p in p_chk
                    ):
                        death_tracker.observe(p_chk, is_world_frame=True)
                        task.log_info("【全队阵亡兜底】观测窗口内队伍血量已恢复（疑似演出/UI瞬隐），恢复正常战斗")
                        return False
            time.sleep(0.55)

        if not clicked_revive:
            task.log_info("【全队阵亡兜底】观察窗口结束未检测到「复苏」按钮，继续外层检测")
            return False

        # 点击复苏后等待加载完成并返回大世界满血状态
        _set_farm_state("全队阵亡 · 等待复苏加载")
        wait_end = time.perf_counter() + 14.0
        while _alive() and time.perf_counter() < wait_end:
            f_w = _grab_world()
            if f_w is not None:
                p_w = read_party_status(f_w)
                if any(p.hp_ratio > 0.20 for p in p_w):
                    death_tracker.reset_after_revive()
                    death_tracker.observe(p_w, is_world_frame=True)
                    task.log_info("【全队阵亡兜底】已完成满血复苏并回到大世界，准备传回线路起点重试当前线路")
                    break
            time.sleep(0.45)
        death_retry_triggered = "full_wipe"
        return True

    def _check_party_death(
        frame,
        *,
        party=None,
        min_interval_s: float = 0.0,
        allow_raw_revive_probe: bool = False,
    ) -> str:
        """统一检测全队阵亡与非全灭部分阵亡；遇闪命中始终优先于阵亡重试。"""
        nonlocal death_retry_triggered, last_death_poll_t
        if shiny_triggered_flag:
            return ""
        if death_retry_triggered:
            return "death_retry"
        now_d = time.perf_counter()
        if min_interval_s > 0.0 and (now_d - last_death_poll_t) < min_interval_s:
            return ""
        last_death_poll_t = now_d

        if frame is None:
            if allow_raw_revive_probe:
                f_raw = task.next_frame()
                if f_raw is not None and _ocr_find_revive_button(task, f_raw) is not None:
                    if _handle_full_wipe_revive(watch_s=5.0):
                        return "death_retry"
            return ""

        from src.perception.combat_target import read_party_status

        p_st = party if party else read_party_status(frame)
        obs = death_tracker.observe(p_st, is_world_frame=True)
        st_code = obs["status"]
        if st_code == "full_wipe":
            if _handle_full_wipe_revive(watch_s=7.5):
                return "death_retry"
            return ""
        if st_code == "suspect_wipe" and allow_raw_revive_probe:
            if _ocr_find_revive_button(task, frame) is not None:
                if _handle_full_wipe_revive(watch_s=5.0):
                    return "death_retry"
            return ""
        if st_code == "partial_death":
            # 二次采样复核（防单帧 UI 闪烁），并同步检查是否已升级为全灭
            time.sleep(0.32)
            if not _alive() or shiny_triggered_flag:
                return ""
            f_c = _grab_world()
            if f_c is None:
                # 画面已切离大世界，优先探测是否弹出全灭复苏界面
                f_raw_c = task.next_frame()
                if f_raw_c is not None and _ocr_find_revive_button(task, f_raw_c) is not None:
                    if _handle_full_wipe_revive(watch_s=5.0):
                        return "death_retry"
                return ""
            obs2 = death_tracker.observe(read_party_status(f_c), is_world_frame=True)
            if obs2["status"] == "full_wipe":
                if _handle_full_wipe_revive(watch_s=7.5):
                    return "death_retry"
                return ""
            if obs2["status"] == "partial_death":
                dead_list = sorted(obs2["dead_slots"])
                task.log_info(
                    f"【角色阵亡重试】检测到非全灭阵亡 {len(dead_list)} 人（槽位 {dead_list}，编队 {obs2['squad_size']} 人，"
                    f"阈值={death_retry_count}），准备打开大地图传送至纯星脉节点治疗并重试当前线路",
                    notify=True,
                )
                death_retry_triggered = "partial_death"
                return "death_retry"
        return ""

    def _recover_from_death_and_reset_route(reason: str) -> bool:
        """执行阵亡后治疗传送与回起点重置：
        - partial_death：若线路起点本身是纯星脉节点/简易星脉，单跳直传起点同时满血+重置；
          若线路起点是 Boss 传送点，先传最近纯星脉节点/简易星脉满血复活，再传回线路起点。
        - full_wipe：已通过「复苏」满血复活，直接传送回线路起点。
        """
        nonlocal cur_pos, active_char, last_refresh_pos, first_fix_done, last_fix_ok_t, smart_char_entered_at
        _release_all_combat_inputs()
        start_tp = _route_start_tp_target()
        if start_tp is None:
            return False

        if reason == "partial_death":
            start_is_healer = _is_route_start_healing_tp(route_entries[0] if route_entries else None, _boss_world)
            if start_is_healer:
                _set_farm_state("阵亡重试 · 传送回起点星脉治疗")
                task.log_info(f"【角色阵亡重试】当前线路起点「{start_tp['name']}」为纯星脉节点，单跳传送即可满血并重置起点")
                tp_ok, _ = _teleport_to_point(start_tp, log_prefix="【阵亡治疗传送】")
                if not tp_ok:
                    return False
            else:
                heal_tp = _pick_nearest_healing_tp((cur_pos[0], cur_pos[1]), _boss_world)
                if heal_tp is None:
                    task.log_info("【角色阵亡重试】当前地图未找到可用纯星脉节点/简易星脉，回退直接传回线路起点")
                else:
                    _set_farm_state(f"阵亡重试 · 传送「{heal_tp['name']}」满血治疗")
                    task.log_info(
                        f"【角色阵亡重试】线路起点「{start_tp['name']}」为 Boss 传送点无法治疗，先传送至最近纯星脉「{heal_tp['name']}」满血复活"
                    )
                    heal_ok, _ = _teleport_to_point(heal_tp, log_prefix="【阵亡治疗传送】")
                    if not heal_ok:
                        return False
                    cur_pos = [float(heal_tp["x"]), float(heal_tp["y"])]
                    time.sleep(0.9)
                _set_farm_state("阵亡重试 · 传回线路起点重开")
                tp_ok, _ = _teleport_to_point(start_tp, log_prefix="【阵亡回起点】")
                if not tp_ok:
                    return False
        else:
            _set_farm_state("全灭复苏 · 传回线路起点重开")
            tp_ok, _ = _teleport_to_point(start_tp, log_prefix="【复苏回起点】")
            if not tp_ok:
                return False

        # 落地后重置坐标、定位器、队伍存活缓存与战斗状态，从第 1 站重新执行当前线路
        cur_pos = [float(start_tp["x"]), float(start_tp["y"])]
        last_refresh_pos = (cur_pos[0], cur_pos[1])
        first_fix_done = False
        last_fix_ok_t = time.perf_counter()
        smart_char_entered_at = time.perf_counter()
        if localizer is not None and hasattr(localizer, "reset_after_teleport"):
            try:
                localizer.reset_after_teleport()
            except Exception:
                pass
        boss_fight_state.update(active=False, name="", ocr_tried=False, bars=0, total_bars=0, furious=False)
        death_tracker.reset_after_revive()
        async_perc.invalidate()
        f_post_tp = _grab_world()
        if f_post_tp is not None:
            try:
                from src.perception.combat_target import read_party_status
                death_tracker.observe(read_party_status(f_post_tp), is_world_frame=True)
            except Exception:
                pass
            _ensure_dismounted(task, flight, f_post_tp)
        return True

    def _handle_shiny_hit(
        level: str,
        detail: str,
        frame=None,
        *,
        channel: str = "buoy3d",
        ocr_distance_m: int | None = None,
    ) -> str | None:
        # 严格要求达到「已确认（confirmed）」级别才停手截图、报警并执行回避或回城停机
        if level != "confirmed":
            return None
        hit_frame = frame if frame is not None else _grab_world()
        hit_pos = (float(cur_pos[0]), float(cur_pos[1]))
        _stop_walking()
        try:
            flight.release_all()
        except Exception:
            pass
        try:
            ex = getattr(task, "executor", None)
            if ex is not None and hasattr(ex, "mouse_up"):
                ex.mouse_up(key="left")
        except Exception:
            pass
        has_other_routes = bool(getattr(task, "_shiny_has_other_routes", False))
        do_avoid_only = (shiny_action == "avoid_route" and has_other_routes)
        _play_shiny_chime(task)
        if do_avoid_only:
            _set_farm_state("遇闪命中 · 回避本线切换下一线")
            tp_ok, tp_name = False, ""
            report["shiny_avoided"] = True
        else:
            _set_farm_state("遇闪命中 · 正在传回起点停机")
            tp_ok, tp_name = _teleport_back_to_route_start()
            setattr(task, "_shiny_stop_all", True)
        route_name = str(getattr(planned, "name", "") or fp.get("route_name") or rid or "刷闪线路")
        elapsed_now = max(0.0, time.perf_counter() - started)
        saved_rec = None
        try:
            from src.map.shiny_history import record_shiny_encounter
            saved_rec = record_shiny_encounter(
                task.storage_root,
                frame=hit_frame,
                map_id=mid,
                route_id=rid,
                route_name=route_name,
                position=hit_pos,
                detail=detail,
                buoy_level=buoy_level,
                elapsed_s=elapsed_now,
                fights=fights,
                stations_done=rounds_done * max(1, zone_count),
                tp_name=tp_name,
                tp_return_ok=tp_ok,
                channel=channel,
                ocr_distance_m=ocr_distance_m,
                action="avoid_route" if do_avoid_only else "stop_all",
            )
        except Exception as exc:
            task.log_info(f"【刷闪记录】保存遇闪截图/历史失败：{type(exc).__name__}: {exc}")

        if do_avoid_only:
            _set_farm_state("遇闪命中 · 已回避本线")
            task.log_info(
                f"【刷闪命中·回避本线】{detail}！已截图记录位置 ({hit_pos[0]:.1f}, {hit_pos[1]:.1f})，跳过本线并切换其余未遇闪线路",
                notify=True,
            )
        else:
            _set_farm_state("遇闪命中 · 已传回起点停机" if tp_ok else "遇闪命中 · 已截图停机")
            reason_tail = "（单线/末线已无其余可回避线路）" if shiny_action == "avoid_route" else ""
            if tp_ok:
                task.log_info(
                    f"【刷闪命中】{detail}！已截图记录位置 ({hit_pos[0]:.1f}, {hit_pos[1]:.1f}) 并传送回「{tp_name}」，停止任务{reason_tail}",
                    notify=True,
                )
            else:
                task.log_info(
                    f"【刷闪命中】{detail}！已截图记录位置 ({hit_pos[0]:.1f}, {hit_pos[1]:.1f}) 并停止任务（回城传送未完成，请手动接管）{reason_tail}",
                    notify=True,
                )
        report["shiny_hit"] = {
            "level": "confirmed",
            "channel": channel,
            "ocr_distance_m": ocr_distance_m,
            "action": "avoid_route" if do_avoid_only else "stop_all",
            "detail": detail,
            "position": list(hit_pos),
            "tp_return_ok": tp_ok,
            "tp_name": tp_name,
            "history_id": saved_rec.get("id") if isinstance(saved_rec, dict) else None,
        }
        return "avoid" if do_avoid_only else "stop"

    shiny_streak: dict[str, Any] = {
        "buoy_hits": [],   # list[tuple[float, tuple[float, float] | None, bool]] -> (ts, xy, from_yolo)
        "mm_hits": [],     # list[tuple[float, bool]] -> (ts, edge_clamped)
        "ocr_extended": False,
    }
    shiny_triggered_flag = False
    SHINY_WINDOW_S = 4.0

    def _consume_shiny_probe(
        matched: bool,
        detail: str,
        frame,
        *,
        now_s: float | None = None,
        buoy_xy: tuple[float, float] | None = None,
        from_yolo: bool = False,
        mm_matched: bool = False,
        mm_edge_clamped: bool = False,
        mm_detail: str = "",
    ) -> bool:
        nonlocal shiny_triggered_flag
        if shiny_triggered_flag:
            return True
        if purpose != "shiny" or not stop_on_shiny:
            return False
        t_now = time.perf_counter() if now_s is None else float(now_s)
        # 4 秒双通道独立滑动时间窗 + 双通道交叉互证：
        # 1) 3D 浮标（含 YOLO 补位）与小地图三模型各自维护 4 秒滑动窗，抗卡帧/战斗特效闪烁；
        # 2) 若 4 秒内 3D 与小地图双通道均有 ≥2 帧命中（跨度 ≥0.4s），强互证直接确认不漏报；
        # 3) 仅 3D 单通道达标时，走巡航同款「浮标正下方局部 OCR」（~30ms，YOLO 复核命中免拦截）；
        # 4) 仅小地图单通道达标时，采用更严格门限（+2 帧，跨度 ≥1.3s，贴边再 +1 帧）防误报。
        buoy_hits = [row for row in shiny_streak["buoy_hits"] if (t_now - row[0]) <= SHINY_WINDOW_S]
        mm_hits = [row for row in shiny_streak["mm_hits"] if (t_now - row[0]) <= SHINY_WINDOW_S]
        if matched:
            buoy_hits.append((t_now, buoy_xy, bool(from_yolo)))
        if mm_matched:
            mm_hits.append((t_now, bool(mm_edge_clamped)))
        shiny_streak["buoy_hits"] = buoy_hits
        shiny_streak["mm_hits"] = mm_hits

        min_frames = int(buoy_level_cfg["min_frames"])
        min_span_s = float(buoy_level_cfg["min_span_s"])

        # (A) 双通道交叉互证：3D 浮标与小地图 4 秒内均 ≥2 帧命中，且任一通道跨度 ≥0.4s -> 快速确认
        if len(buoy_hits) >= 2 and len(mm_hits) >= 2:
            b_span = buoy_hits[-1][0] - buoy_hits[0][0]
            m_span = mm_hits[-1][0] - mm_hits[0][0]
            if max(b_span, m_span) >= 0.40:
                latest_xy = next((row[1] for row in reversed(buoy_hits) if row[1] is not None), buoy_xy)
                ocr_dm = None
                if ocr_gate_mode != "off" and latest_xy is not None:
                    st, dm, _ = _local_ocr_distance_verify(task, frame, latest_xy)
                    if st == "verified" and dm is not None:
                        ocr_dm = dm
                dual_detail = f"双通道互证命中（3D {len(buoy_hits)}帧 + 小地图 {len(mm_hits)}帧）"
                if ocr_dm is not None:
                    dual_detail += f"，局部OCR距离 {ocr_dm}m"
                shiny_streak["buoy_hits"] = []
                shiny_streak["mm_hits"] = []
                shiny_streak["ocr_extended"] = False
                if _handle_shiny_hit("confirmed", dual_detail, frame=frame, channel="dual", ocr_distance_m=ocr_dm) in ("stop", "avoid"):
                    shiny_triggered_flag = True
                    return True

        # (B) 3D 浮标单通道达标（含 YOLO 补位）
        if len(buoy_hits) >= min_frames and (buoy_hits[-1][0] - buoy_hits[0][0]) >= min_span_s:
            yolo_corroborated = any(row[2] for row in buoy_hits)
            latest_xy = next((row[1] for row in reversed(buoy_hits) if row[1] is not None), buoy_xy)
            ocr_dm = None
            final_detail = detail or "3D 特殊奇波浮标命中"
            if ocr_gate_mode != "off" and latest_xy is not None:
                st, dm, reason = _local_ocr_distance_verify(task, frame, latest_xy)
                if st == "verified" and dm is not None:
                    ocr_dm = dm
                    final_detail = f"{final_detail}，局部OCR距离 {ocr_dm}m"
                elif st == "no_label" and not yolo_corroborated:
                    if ocr_gate_mode == "strict":
                        task.log_info(f"[刷闪] 3D 浮标达标但局部 OCR 未读到距离（严格模式，{reason}），重置窗口继续巡逻")
                        shiny_streak["buoy_hits"] = []
                        return False
                    if not shiny_streak["ocr_extended"]:
                        shiny_streak["ocr_extended"] = True
                        shiny_streak["buoy_hits"] = buoy_hits[-max(1, min_frames - 2):]
                        task.log_info("[刷闪] 3D 浮标达标但局部 OCR 首轮未读到距离（软复核），延长一轮确认")
                        return False
            shiny_streak["buoy_hits"] = []
            shiny_streak["mm_hits"] = []
            shiny_streak["ocr_extended"] = False
            ch = "yolo" if yolo_corroborated else "buoy3d"
            if _handle_shiny_hit("confirmed", final_detail, frame=frame, channel=ch, ocr_distance_m=ocr_dm) in ("stop", "avoid"):
                shiny_triggered_flag = True
                return True

        # (C) 小地图单通道独立达标（更严门限：比 3D 多 2 帧、跨度 ≥1.3s，贴边再 +1 帧）
        if mm_channel_on and mm_hits:
            any_edge = any(row[1] for row in mm_hits)
            mm_min_frames = min_frames + 2 + (1 if any_edge else 0)
            mm_min_span_s = max(min_span_s + 0.30, 1.30)
            if len(mm_hits) >= mm_min_frames and (mm_hits[-1][0] - mm_hits[0][0]) >= mm_min_span_s:
                shiny_streak["buoy_hits"] = []
                shiny_streak["mm_hits"] = []
                shiny_streak["ocr_extended"] = False
                if _handle_shiny_hit(
                    "confirmed",
                    mm_detail or f"小地图特殊奇波持续命中（{len(mm_hits)}帧）",
                    frame=frame,
                    channel="minimap",
                ) in ("stop", "avoid"):
                    shiny_triggered_flag = True
                    return True
        return False

    def _check_shiny_stop(frame) -> bool:
        """非阻塞遇闪复检（战斗期与巡逻/转场期统一复用异步后台槽位，避免主线程卡顿）。"""
        if shiny_triggered_flag:
            return True
        if purpose != "shiny" or not stop_on_shiny:
            return False
        sh_hit, _, _ = async_perc.poll()
        if sh_hit:
            return True
        if frame is not None:
            async_perc.submit(frame, want_shiny=True, want_combat=False)
        return False

    class _FarmAsyncPerception:
        """单槽覆盖式后台识别线程（复用巡航 LatestWorker 架构）：
        - 巡逻/赶路期与战斗期均异步执行 3D 特殊奇波浮标 + 小地图三模型双通道检测（以及独立 YOLO 增强兜底）；
        - 携带采帧时间戳，超过 0.55s 的陈旧遇闪结果自动丢弃，避免切阶段或退战后的残留误触发；
        - 进战、切点、脱困或停止时通过 invalidate() 递增 generation 立刻作废旧帧索敌结果。
        """

        def __init__(self) -> None:
            from src.autopilot.pipeline import LatestWorker
            self._worker = LatestWorker("farm-perception")
            self._generation = 0
            self.last_bg_ms = 0.0
            self._yolo = None
            if purpose == "shiny" and stop_on_shiny:
                try:
                    from src.image.actual_special_kibo import is_farm_yolo_special_buoy_enabled
                    if is_farm_yolo_special_buoy_enabled():
                        from src.perception.yolo_special_buoy import YoloSpecialBuoyAsyncEnhancer
                        self._yolo = YoloSpecialBuoyAsyncEnhancer(
                            base_interval_s=0.80,
                            burst_interval_s=0.35,
                            purple_burst_threshold=40,
                        )
                except Exception:
                    self._yolo = None

        def invalidate(self) -> None:
            self._generation += 1
            try:
                self._worker.take()
            except Exception:
                pass
            if self._yolo is not None:
                self._yolo.invalidate()

        def submit(
            self,
            frame,
            *,
            want_shiny: bool = False,
            want_combat: bool = False,
            combat_light_lockon_only: bool = False,
            combat_target_name: str = "",
        ) -> bool:
            if frame is None or (not want_shiny and not want_combat):
                return False
            ts = time.perf_counter()
            # 独立 YOLO 刷闪特殊奇波增强：按动态双频节流异步投递（不抢占主检测槽位）
            if want_shiny and self._yolo is not None:
                try:
                    from src.image.minimap_special_icon import get_last_world_marker_diag
                    diag = get_last_world_marker_diag()
                    self._yolo.submit_if_due(
                        frame,
                        purple_cand_count=int(diag.get("purple_count", 0) or 0),
                        borderline_or_hit=bool(diag.get("borderline", False)),
                        min_confidence=float(buoy_level_cfg["min_confidence"]),
                        min_margin=float(buoy_level_cfg["min_margin"]),
                        capture_ts=ts,
                    )
                except Exception:
                    pass
            if not self._worker.idle:
                return False
            gen = self._generation

            def _job():
                t0 = time.perf_counter()
                shiny_res = None
                combat_res = None
                if want_shiny:
                    m, _sc, det_s, b_xy, mm_m, mm_edge, mm_det_s = _probe_shiny(
                        frame, buoy_level=buoy_level, minimap_channel=mm_channel_on,
                    )
                    shiny_res = (bool(m), str(det_s), b_xy, bool(mm_m), bool(mm_edge), str(mm_det_s), frame, ts)
                if want_combat:
                    if combat_light_lockon_only:
                        from src.perception.combat_target import detect_lockon_star
                        if detect_lockon_star(frame):
                            combat_res = {"locked": True, "found": True}
                    else:
                        _, _, _bg_allow_b, _bg_suppress_n = _boss_proximity_state()
                        combat_res = _detect_combat_target(
                            frame,
                            target_name=combat_target_name,
                            ocr=None,
                            allow_boss_hp=_bg_allow_b,
                            suppress_normal_hp=_bg_suppress_n,
                        )
                return {
                    "gen": gen,
                    "ts": ts,
                    "elapsed_ms": (time.perf_counter() - t0) * 1000.0,
                    "shiny": shiny_res,
                    "combat": combat_res,
                    "has_combat": want_combat,
                }

            return self._worker.submit(_job)

        def poll(self, *, max_age_s: float = 0.65) -> tuple[bool, bool, dict[str, Any] | None]:
            """非阻塞取回最新后台结果：返回 (shiny_stop, has_combat_update, combat_det)。"""
            shiny_stop = False
            # 先检查独立 YOLO 增强器的最新复核命中（如主模型被紫色杂色挤占，由 YOLO 补位）
            if self._yolo is not None:
                y_polled = self._yolo.poll(max_age_s=0.85)
                if y_polled is not None:
                    y_hits, y_ts, y_frame = y_polled
                    if y_hits:
                        try:
                            from src.perception.debug_overlay import COLOR_RED, OverlayBox, get_debug_overlay
                            ov = get_debug_overlay()
                            if ov.is_enabled():
                                y_boxes = [
                                    OverlayBox(float(hxy[0]) - 24.0, float(hxy[1]) - 24.0, 48.0, 48.0,
                                               f"YOLO·3D浮标 {float(hsc):.2f}", COLOR_RED)
                                    for hxy, hsc in y_hits
                                ]
                                f_sz = (int(y_frame.shape[1]), int(y_frame.shape[0])) if getattr(y_frame, "ndim", 0) >= 2 else None
                                ov.update_layer("world_buoy", y_boxes, frame_size=f_sz)
                        except Exception:
                            pass
                        best_xy, best_sc = max(y_hits, key=lambda item: float(item[1]))
                        y_xy = (float(best_xy[0]), float(best_xy[1]))
                        y_detail = f"YOLO+3D浮标复核命中({y_xy[0]:.0f},{y_xy[1]:.0f},conf={float(best_sc):.3f})"
                        shiny_stop = _consume_shiny_probe(
                            True, y_detail, y_frame, now_s=y_ts, buoy_xy=y_xy, from_yolo=True,
                        )
                        if shiny_stop:
                            return True, False, None
            try:
                res = self._worker.take()
            except Exception:
                return False, False, None
            if not isinstance(res, dict):
                return False, False, None
            self.last_bg_ms = float(res.get("elapsed_ms", 0.0) or 0.0)
            sh = res.get("shiny")
            if sh is not None:
                m, det_s, b_xy, mm_m, mm_edge, mm_det_s, f_ref, ts_s = sh
                if (time.perf_counter() - float(ts_s)) <= 0.55:
                    shiny_stop = _consume_shiny_probe(
                        m, det_s, f_ref, now_s=ts_s, buoy_xy=b_xy,
                        mm_matched=mm_m, mm_edge_clamped=mm_edge, mm_detail=mm_det_s,
                    )
            if shiny_stop:
                return True, False, None
            if res.get("has_combat") and int(res.get("gen", -1)) == self._generation:
                if (time.perf_counter() - float(res.get("ts", 0.0))) <= max_age_s:
                    return False, True, res.get("combat")
            return False, False, None

        def stop(self, timeout: float = 2.0) -> None:
            if self._yolo is not None:
                self._yolo.stop(timeout=min(1.5, timeout))
            try:
                self._worker.stop(timeout=timeout)
            except Exception:
                pass

    async_perc = _FarmAsyncPerception()

    def _is_target_still_alive_fast(frame) -> bool:
        """极速战斗存活复检（<0.6ms，只查米字星与红血条，不跑 CNN/蓝环，避免打轴卡顿发呆）。"""
        if frame is None:
            return False
        from src.perception.combat_target import detect_boss_hud, detect_enemy_hp_bars, detect_lockon_star
        _, _, _fast_allow_b, _fast_suppress_n = _boss_proximity_state()
        if _fast_allow_b and detect_boss_hud(frame) is not None:
            return True
        if _fast_suppress_n:
            return False
        stars_f = detect_lockon_star(frame)
        return bool(_filter_farm_hp_bars(detect_enemy_hp_bars(frame), stars_f, in_combat_already=True))

    def _run_rotation_cycle(*, on_far=None, min_hp_width: int = 92, is_out_of_fence=None) -> bool:
        """执行一轮打轴；每 3 步极速复检（<0.8ms）：
        - 目标死亡/消失（无米字星 + 无红血条 + 无连击态）：立刻中断停手；
        - 怪拉开距离（血条总宽 < min_hp_width）或连击数字 2.2s 未跳动且无掉血（打空气）：暂停打轴先追近；
        - 施放 Q/E/R 前实时读取右下技能槽冷却/充能状态，明确在 CD 时自动改补普攻不发呆。
        """
        nonlocal active_char, actions_executed, smart_char_entered_at, smart_char_idx, last_f_break_at, smart_mash_combo_idx, smart_mash_combo_unlock_at, er_interlock_until, last_er_key, hud_miss_streak
        from src.perception.combat_target import (
            detect_boss_hud,
            detect_enemy_hp_bars,
            detect_f_break_prompt,
            detect_lockon_star,
            publish_combat_ui_overlay,
            read_e_button_brightness,
            read_party_status,
            read_skill_readiness,
        )

        def _flush_smart_slot_stats(slot_id: str, stay_s: float) -> None:
            tot = sum(smart_slot_stats.values())
            if tot > 0 and stay_s >= 1.5:
                task.log_info(
                    f"【技能统计】{slot_id}号位站场 {stay_s:.1f}s："
                    f"R×{smart_slot_stats['r']} E×{smart_slot_stats['e']} Q×{smart_slot_stats['q']}"
                    f"（E拦截: 冷却={smart_slot_stats['e_cd']} 互锁={smart_slot_stats['e_lock']} "
                    f"防抖={smart_slot_stats['e_deb']} 吞键={smart_slot_stats['e_swallow']}）"
                )
            for _k in smart_slot_stats:
                smart_slot_stats[_k] = 0

        def _wait_ult_animation(cast_t0: float, slot_id: str, *, source: str = "常规") -> tuple[bool, float]:
            """放宽大招起手 UI 隐藏捕获窗口至 0.65s，精确测量 UI 隐藏时长与 R 就绪态 True→False 耗时。"""
            anim_start: float | None = None
            r_false_at: float | None = None
            last_r_ready: bool | None = None
            capture_end = cast_t0 + 0.65
            while _alive() and time.perf_counter() < capture_end:
                time.sleep(0.10)
                f_chk = _grab_world()
                if f_chk is None:
                    continue
                rd_chk = read_skill_readiness(f_chk)
                now_c = time.perf_counter()
                if not rd_chk.hud_visible:
                    anim_start = now_c
                    break
                last_r_ready = rd_chk.r_ready
                if rd_chk.r_ready is False and r_false_at is None:
                    r_false_at = now_c
            if anim_start is not None:
                _set_farm_state("大招动画中 · 等待 UI 恢复")
                ult_end = anim_start + 5.5
                anim_end = anim_start
                while _alive() and time.perf_counter() < ult_end:
                    time.sleep(0.14)
                    f_u = _grab_world()
                    if f_u is None:
                        continue
                    rd_u = read_skill_readiness(f_u)
                    if rd_u.hud_visible:
                        anim_end = time.perf_counter()
                        last_r_ready = rd_u.r_ready
                        if rd_u.r_ready is False and r_false_at is None:
                            r_false_at = anim_end
                        break
                else:
                    anim_end = time.perf_counter()
                hide_dur = max(0.0, anim_end - anim_start)
                total_dur = max(0.0, anim_end - cast_t0)
                r_desc = f"已耗尽({r_false_at - cast_t0:.2f}s)" if r_false_at is not None else f"r_ready={last_r_ready}"
                task.log_info(
                    f"【大招演出】{slot_id}号位 R 动画结束（{source}）："
                    f"UI隐藏 {hide_dur:.2f}s，按键至恢复 {total_dur:.2f}s，{r_desc}"
                )
                return True, anim_end
            now_end = time.perf_counter()
            r_desc = f"已耗尽({r_false_at - cast_t0:.2f}s)" if r_false_at is not None else f"r_ready={last_r_ready}"
            task.log_info(
                f"【大招演出】{slot_id}号位 R 未触发UI隐藏（{source}，0.65s内）：{r_desc}"
            )
            return False, now_end
        def _maybe_red_ring_dodge(f_chk, now_chk: float, stars_chk) -> bool:
            center_xy = (float(stars_chk[0].cx), float(stars_chk[0].cy)) if stars_chk else None
            if not red_dodge_tracker.update(now_chk, f_chk, center_xy=center_xy):
                return False
            from src.interaction.key_config import resolve_game_key
            dodge_key = resolve_game_key(task, "按键_冲刺", "shift")
            _stop_walking()
            _tap_key(dodge_key, 0.08)
            task.log_info(f"【红圈预警闪避】检测到奇波红圈收缩，已按「{dodge_key}」闪避")
            time.sleep(0.14)
            return True

        def _try_trigger_f_break(f_init) -> bool:
            """最高优先级执行「[F] 星鸣合击」：暂停当前打轴，连点并确认提示消失，留足演出衔接时间避免被技能前摇吞键。"""
            nonlocal last_f_break_at, actions_executed
            now_fb = time.perf_counter()
            if not auto_f_break or (now_fb - last_f_break_at) < 0.6 or f_init is None:
                return False
            fb_ok, fb_sc, fb_box = detect_f_break_prompt(f_init)
            if not fb_ok:
                return False
            fb_y = fb_box[1] if fb_box else -1
            task.log_info(f"【星鸣合击】检测到 [F] 星鸣合击（score={fb_sc:.2f}，y={fb_y}），暂停打轴优先触发 F")
            _stop_walking()
            triggered = False
            for _ in range(4):
                if not _alive():
                    break
                _tap_key("f", 0.12)
                actions_executed += 1
                time.sleep(0.24)
                f_chk = _grab_world()
                if f_chk is None:
                    break
                still_fb, _, _ = detect_f_break_prompt(f_chk)
                if not still_fb:
                    triggered = True
                    break
            # 给击破动画/处决衔接留足时间，避免立刻续打轴顶掉 F 动作
            time.sleep(0.38 if triggered else 0.16)
            last_f_break_at = time.perf_counter()
            return True

        def _async_tap_w_reface(hold_s: float = 0.12) -> None:
            """并行短按 W 拉正角色面向，不阻塞主线程继续平A/释放技能。"""
            import threading
            def _w_job():
                if callable(world_guard) and world_guard() is False:
                    return
                try:
                    duration = max(0.06, min(0.22, float(hold_s)))
                    task.send_key_down(fwd_key, activate=False, ttl_ms=math.ceil(duration * 1000))
                    time.sleep(duration)
                except Exception:
                    pass
                finally:
                    try:
                        task.send_key_up(fwd_key)
                    except Exception:
                        pass
            threading.Thread(target=_w_job, name='farm-w-reface', daemon=True).start()

        def _combat_strafe_reface(f_s, stars_s, hps_s, *, now_s: float, last_strafe_t: float) -> float:
            """战斗中动态比例 A/D 横移居中血条/锁定星，随后并行短按 W 回正角色朝向，立即继续打轴不拖慢平A节奏。"""
            if (not stars_s and not hps_s) or (now_s - last_strafe_t) < 1.15:
                return last_strafe_t
            fh_s, fw_s = f_s.shape[:2]
            ref_obj = stars_s[0] if stars_s else hps_s[0]
            scx = float(ref_obj.cx)
            scy = float(ref_obj.cy)
            ea = max(1.0, fw_s * (660.0 / 1920.0))
            eb = max(1.0, fh_s * (395.0 / 1080.0))
            rn_s = math.hypot((scx - fw_s * 0.5) / ea, (scy - fh_s * (555.0 / 1080.0)) / eb)
            ox_s = scx - fw_s * 0.5
            if rn_s > 0.45 or abs(ox_s) > fw_s * 0.13:
                _stop_walking()
                ratio = abs(ox_s) / max(1.0, fw_s * 0.5)
                strafe_s = max(0.14, min(0.48, 0.10 + 0.58 * ratio))
                _tap_key("a" if ox_s < 0 else "d", strafe_s)
                _async_tap_w_reface(0.12)
                return time.perf_counter()
            return last_strafe_t

        COMBAT_HP_GRACE_S = 2.5

        # 智能滚键盘模式：Q/E/R 哪里亮了点哪里，出现「[F] 失衡击破」最高优先级暂停打轴触发 F，其余全程连续平A
        if smart_mash:
            last_hp_seen_at = time.perf_counter()
            switch_grace_until = 0.0
            last_combat_strafe_t = 0.0
            no_lock_hp_streak = 0
            last_combat_relock_t = 0.0
            # 若此前 35m 切人扫描停在了非输出角色上，进战时立刻切回选定的站场输出角色
            if smart_mash_chars and active_char not in smart_mash_chars:
                target_c = smart_mash_main_char if smart_mash_main_char in smart_mash_chars else smart_mash_chars[0]
                _tap_key(target_c, 0.06)
                active_char = target_c
                smart_char_entered_at = time.perf_counter()
                smart_mash_combo_idx = 0
                smart_mash_combo_unlock_at = 0.0
                er_interlock_until = 0.0
                hud_miss_streak = 0
                skill_ready_since.clear()
                switch_grace_until = time.perf_counter() + 0.8
            for step_sm in range(18):
                if not _alive():
                    return False
                now_sm = time.perf_counter()
                f_sm = _grab_world()
                if f_sm is not None:
                    # 战斗中每 2 步抽检一次 3D 特殊奇波浮标，遇闪立刻中止输出并保护停机
                    if step_sm % 2 == 0 and _check_shiny_stop(f_sm):
                        return False
                    # 每 5 步做一次定位与围栏复核，保证主C平A与技能节奏紧凑连贯
                    if step_sm % 5 == 0:
                        _update_pose(f_sm)
                        if callable(is_out_of_fence) and is_out_of_fence():
                            return False
                    nearest_b_sm, _, allow_b_sm, suppress_n_sm = _boss_proximity_state()
                    need_bname_sm = bool(allow_b_sm and not boss_fight_state["ocr_tried"])
                    boss_sm = detect_boss_hud(f_sm, ocr_engine=getattr(task, "ocr", None) if need_bname_sm else None, read_name=need_bname_sm) if allow_b_sm else None
                    if allow_b_sm:
                        _observe_boss_status(boss_sm, nearest_b_sm, frame=f_sm)
                    stars_sm = detect_lockon_star(f_sm)
                    raw_hps_sm = [] if suppress_n_sm else detect_enemy_hp_bars(f_sm)
                    hps_sm = _filter_farm_hp_bars(raw_hps_sm, stars_sm, in_combat_already=True) if raw_hps_sm else []
                    if _COMBAT_CROP_STORAGE_ROOT and (raw_hps_sm or stars_sm):
                        try:
                            from src.perception.combat_target_cnn import collect_combat_target_crops
                            collect_combat_target_crops(
                                f_sm,
                                storage_root=_COMBAT_CROP_STORAGE_ROOT,
                                hp_bars=raw_hps_sm,
                                lock_stars=stars_sm,
                            )
                        except Exception:
                            pass
                    party_sm = read_party_status(f_sm)
                    rd_sm = read_skill_readiness(f_sm, ocr_engine=getattr(task, "ocr", None))
                    c_obs_sm = combo_tracker.observe(f_sm, now_sm)
                    publish_combat_ui_overlay(f_sm, party=party_sm or None, skill_rd=rd_sm, combo_obs=c_obs_sm, include_targets=True, boss_status=boss_sm, skip_normal_hp=suppress_n_sm)
                    if _check_party_death(f_sm, party=party_sm, allow_raw_revive_probe=True) == "death_retry":
                        return False
                    # 0) 最高优先级检测「[F] 失衡击破」：亮起立刻暂停打轴，连点确认触发后再继续
                    if _try_trigger_f_break(f_sm):
                        last_hp_seen_at = time.perf_counter()
                        continue
                    in_switch_grace = now_sm < switch_grace_until
                    if hps_sm or boss_sm is not None:
                        last_hp_seen_at = now_sm
                        if hps_sm and (not in_switch_grace) and callable(on_far) and int(hps_sm[0].total_width) < min_hp_width:
                            on_far(bool(stars_sm))
                    elif not in_switch_grace:
                        # COMBO 还在但看不到血条超过 1.2s：立刻退回外层重锁/转视角找怪，绝不对空气瞎打也不误判脱战
                        # COMBO 已消失且无血条超过 1.6s：确认仇恨清空脱战
                        miss_lim = 1.2 if c_obs_sm.combo_active else 1.6
                        if (now_sm - last_hp_seen_at) >= miss_lim:
                            _flush_smart_slot_stats(active_char, now_sm - smart_char_entered_at)
                            return False
                    if not in_switch_grace:
                        _maybe_red_ring_dodge(f_sm, now_sm, stars_sm)
                        last_combat_strafe_t = _combat_strafe_reface(f_sm, stars_sm, hps_sm, now_s=now_sm, last_strafe_t=last_combat_strafe_t)
                        if hps_sm and (not stars_sm) and boss_sm is None and bool(getattr(rd_sm, "hud_visible", True)):
                            no_lock_hp_streak += 1
                            if no_lock_hp_streak >= 3 and (now_sm - last_combat_relock_t) >= 3.0:
                                _dispatch_mmb(task, screen_guard=world_guard)
                                last_combat_relock_t = time.perf_counter()
                                no_lock_hp_streak = 0
                                task.log_info("【战斗补锁】普通奇波有红血条但连续未锁定，已补按中键锁定")
                        else:
                            no_lock_hp_streak = 0
                    else:
                        no_lock_hp_streak = 0
                    # 1) 按主C / 副角色站场时长自动轮切（自动跳过已阵亡槽位，避免切人失步）
                    alive_sm_chars = [c for c in smart_mash_chars if not death_tracker.is_slot_dead(int(c))]
                    if len(alive_sm_chars) > 1:
                        stay_lim = smart_mash_main_s if active_char == smart_mash_main_char else smart_mash_sub_s
                        if (now_sm - smart_char_entered_at) >= stay_lim or death_tracker.is_slot_dead(int(active_char) if active_char in ("1", "2", "3") else 1):
                            if active_char in alive_sm_chars:
                                nxt_c = alive_sm_chars[(alive_sm_chars.index(active_char) + 1) % len(alive_sm_chars)]
                            else:
                                nxt_c = alive_sm_chars[0]
                            smart_char_idx = smart_mash_chars.index(nxt_c) if nxt_c in smart_mash_chars else 0
                            _flush_smart_slot_stats(active_char, now_sm - smart_char_entered_at)
                            task.log_info(f"【智能轮切】{active_char}号位站场满 {stay_lim:.0f}s，切换至 {nxt_c}号位")
                            _tap_key(nxt_c, 0.08)
                            active_char = nxt_c
                            smart_char_entered_at = now_sm
                            smart_mash_combo_idx = 0
                            smart_mash_combo_unlock_at = 0.0
                            er_interlock_until = 0.0
                            hud_miss_streak = 0
                            skill_ready_since.clear()
                            switch_grace_until = time.perf_counter() + 1.0
                            time.sleep(0.20)
                            actions_executed += 1
                            continue
                    elif len(alive_sm_chars) == 1 and active_char != alive_sm_chars[0]:
                        nxt_c = alive_sm_chars[0]
                        _flush_smart_slot_stats(active_char, now_sm - smart_char_entered_at)
                        _tap_key(nxt_c, 0.08)
                        active_char = nxt_c
                        smart_char_entered_at = now_sm
                        er_interlock_until = 0.0
                        hud_miss_streak = 0
                        switch_grace_until = time.perf_counter() + 0.8
                        time.sleep(0.18)
                        continue
                    # 2) 低血保命 / 大招 R 满自动切人
                    if low_hp_switch and party_sm:
                        cur_n = int(active_char) if active_char in ("1", "2", "3") else 1
                        cur_st = next((p for p in party_sm if p.slot == cur_n), None)
                        if cur_st is not None and 0.01 < cur_st.hp_ratio < 0.35:
                            healthy = [p for p in party_sm if p.slot != cur_n and p.hp_ratio >= 0.50]
                            if healthy:
                                best_p = max(healthy, key=lambda p: p.hp_ratio)
                                _flush_smart_slot_stats(active_char, now_sm - smart_char_entered_at)
                                task.log_info(
                                    f"【低血保命】{active_char}号位血量 {cur_st.hp_ratio * 100:.0f}%，切换至 {best_p.slot}号位"
                                )
                                _tap_key(str(best_p.slot), 0.05)
                                active_char = str(best_p.slot)
                                smart_char_entered_at = now_sm
                                er_interlock_until = 0.0
                                hud_miss_streak = 0
                                switch_grace_until = time.perf_counter() + 1.0
                                time.sleep(0.16)
                                continue
                    elif auto_ult_switch and use_r and len(smart_mash_chars) > 1 and party_sm:
                        cur_n = int(active_char) if active_char in ("1", "2", "3") else 1
                        ready_ult = [
                            p for p in party_sm
                            if p.slot != cur_n
                            and str(p.slot) in smart_mash_chars
                            and p.r_ready
                            and (now_sm - last_auto_ult_at.get(p.slot, -99.0)) >= 8.0
                        ]
                        if ready_ult:
                            u_p = ready_ult[0]
                            last_auto_ult_at[u_p.slot] = now_sm
                            _flush_smart_slot_stats(active_char, now_sm - smart_char_entered_at)
                            task.log_info(
                                f"【大招切人】后台 {u_p.slot}号位大招就绪，从 {active_char}号位切出施放 R"
                            )
                            _tap_key(str(u_p.slot), 0.05)
                            active_char = str(u_p.slot)
                            smart_char_entered_at = now_sm
                            switch_grace_until = time.perf_counter() + 1.2
                            last_hp_seen_at = time.perf_counter()
                            time.sleep(0.18)
                            r_u_t0 = time.perf_counter()
                            _tap_key("r", 0.10)
                            last_er_key = "r"
                            smart_slot_stats["r"] += 1
                            _, anim_end_u = _wait_ult_animation(r_u_t0, active_char, source="切人大招")
                            last_hp_seen_at = time.perf_counter()
                            smart_mash_combo_idx = 0
                            # 仅在动画结束 + 0.35s 缓冲内互锁 E，动画结束后立刻允许副C/主C补放 E
                            er_interlock_until = max(er_interlock_until, anim_end_u + 0.35)
                            smart_mash_combo_unlock_at = max(smart_mash_combo_unlock_at, r_u_t0 + smart_mash_r_after_s)
                            hud_miss_streak = 0
                            skill_ready_since.clear()
                            actions_executed += 1
                            continue
                    # 3) Q/E/R 优先级 R→E→Q；E 防抖缩短至 0.25s（R/Q 0.60s），容忍 ≤2 帧 HUD 瞬闪不清空计时
                    enabled_sm_skills = tuple(
                        (sk_k, sk_val)
                        for sk_k, sk_on, sk_val in (
                            ("r", use_r, rd_sm.r_ready),
                            ("e", use_e, rd_sm.e_ready),
                            ("q", use_q, rd_sm.q_ready),
                        )
                        if sk_on
                    )
                    if rd_sm.hud_visible and enabled_sm_skills:
                        hud_miss_streak = 0
                        for sk_k, sk_val in enabled_sm_skills:
                            if sk_val is True:
                                skill_ready_since.setdefault((active_char, sk_k), now_sm)
                            elif sk_val is False:
                                skill_ready_since.pop((active_char, sk_k), None)
                                if sk_k == "e":
                                    smart_slot_stats["e_cd"] += 1
                    else:
                        hud_miss_streak += 1
                        if hud_miss_streak >= 3:
                            skill_ready_since.clear()
                    cast_key = None
                    if rd_sm.hud_visible and enabled_sm_skills:
                        for sk_k, _ in enabled_sm_skills:
                            # R/E 短互锁仅覆盖大招动画结束 + 0.35s 缓冲（与 1 号位重击短轴 smart_mash_combo_unlock_at 解耦）
                            if sk_k in ("r", "e") and now_sm < er_interlock_until and sk_k != last_er_key:
                                if sk_k == "e":
                                    smart_slot_stats["e_lock"] += 1
                                continue
                            since_t = skill_ready_since.get((active_char, sk_k))
                            deb_s = 0.25 if sk_k == "e" else 0.60
                            if since_t is None:
                                continue
                            if (now_sm - since_t) < deb_s:
                                if sk_k == "e":
                                    smart_slot_stats["e_deb"] += 1
                                continue
                            if (now_sm - last_skill_cast.get((active_char, sk_k), -99.0)) >= 1.2:
                                cast_key = sk_k
                                break
                    if cast_key is not None:
                        e_v_before = read_e_button_brightness(f_sm) if cast_key == "e" else None
                        cast_t0 = time.perf_counter()
                        _tap_key(cast_key, 0.10)
                        last_skill_cast[(active_char, cast_key)] = cast_t0
                        skill_ready_since.pop((active_char, cast_key), None)
                        actions_executed += 1
                        if cast_key == "r":
                            last_er_key = "r"
                            smart_slot_stats["r"] += 1
                            _, anim_end_r = _wait_ult_animation(cast_t0, active_char, source="常规")
                            # R→E 互锁仅持续至大招动画结束 + 0.35s；主C重击短轴仍受 smart_mash_r_after_s 控制
                            last_hp_seen_at = time.perf_counter()
                            smart_mash_combo_idx = 0
                            er_interlock_until = max(er_interlock_until, anim_end_r + 0.35)
                            smart_mash_combo_unlock_at = max(smart_mash_combo_unlock_at, cast_t0 + smart_mash_r_after_s)
                        elif cast_key == "e":
                            last_er_key = "e"
                            # 施放后 0.26s 亮度差分 + 冷却复核：确认放成功则正常计入，若疑似被闪避/普攻吞键则 ~0.55s 后快速补按
                            time.sleep(0.26)
                            f_e0 = _grab_world()
                            e_confirmed = True
                            if f_e0 is not None:
                                rd_e0 = read_skill_readiness(f_e0, ocr_engine=getattr(task, "ocr", None))
                                e_v_after = read_e_button_brightness(f_e0)
                                darkened = (
                                    e_v_before is not None
                                    and e_v_after is not None
                                    and (e_v_before - e_v_after) >= 18.0
                                )
                                if rd_e0.hud_visible and rd_e0.e_ready is True and not darkened:
                                    e_confirmed = False
                            if e_confirmed:
                                smart_slot_stats["e"] += 1
                                er_interlock_until = max(er_interlock_until, cast_t0 + 0.45)
                                smart_mash_combo_idx = 0
                                smart_mash_combo_unlock_at = max(smart_mash_combo_unlock_at, cast_t0 + smart_mash_e_after_s)
                            else:
                                smart_slot_stats["e_swallow"] += 1
                                # 回退部分冷却时间戳，使 E 在约 0.55s 后即可快速补按而不等待整套 2.2s
                                last_skill_cast[(active_char, "e")] = cast_t0 - 0.65
                        elif cast_key == "q":
                            smart_slot_stats["q"] += 1
                        # Q 无后摇且不重置短轴；Q/E/R 按完后均不跳过，顺延穿插本步平A（140ms 间隔不变）
                        time.sleep(step_gap_s)
                # 满 R/E 后摇后：选中角色切换为「平A+重击+延迟」短轴计数循环（不再自动穿插额外平A）
                # 未满后摇期间 / 其他非选中角色：保持常规 140ms 节奏穿插平A
                if (smart_mash_combo_char
                        and active_char == smart_mash_combo_char
                        and smart_mash_combo
                        and time.perf_counter() >= smart_mash_combo_unlock_at):
                    c_tok = smart_mash_combo[smart_mash_combo_idx % len(smart_mash_combo)]
                    smart_mash_combo_idx += 1
                    if c_tok == "lmb_hold":
                        _dispatch_lmb_hold(task, lmb_hold_s, screen_guard=world_guard)
                        time.sleep(step_gap_s)
                        actions_executed += 1
                    elif c_tok == "lmb":
                        _dispatch_lmb(task, screen_guard=world_guard)
                        time.sleep(step_gap_s)
                        actions_executed += 1
                    elif c_tok == "wait05":
                        time.sleep(0.5)
                    elif c_tok == "wait1":
                        time.sleep(1.0)
                    elif c_tok.startswith("wait:"):
                        try:
                            time.sleep(max(0.05, min(10.0, float(c_tok[5:]))))
                        except ValueError:
                            pass
                else:
                    _dispatch_lmb(task, screen_guard=world_guard)
                    time.sleep(step_gap_s)
                    actions_executed += 1
            f_end_sm = _grab_world()
            return _is_target_still_alive_fast(f_end_sm) if f_end_sm is not None else False

        last_hp_seen_at = time.perf_counter()
        last_hp_ratio: float | None = None
        no_hit_since = last_hp_seen_at
        miss_checks = 0
        last_hud_frame = None
        no_lock_hp_streak_m = 0
        last_combat_relock_t_m = 0.0
        last_hud_t = 0.0
        switch_grace_until = 0.0
        last_combat_strafe_t = 0.0
        for step_i, tok in enumerate(actions):
            if not _alive():
                return False
            now_t = time.perf_counter()
            # 最高优先级：每步执行轴动作前先查「[F] 失衡击破」，亮起立即暂停打轴直到触发并给足衔接时间
            if auto_f_break and (now_t - last_f_break_at) >= 0.6:
                f_fb = _grab_world()
                if f_fb is not None:
                    last_hud_frame = f_fb
                    last_hud_t = now_t
                    if _try_trigger_f_break(f_fb):
                        last_hp_seen_at = time.perf_counter()
                        last_hud_frame = None
                        now_t = time.perf_counter()
            # 每 3 步极速抽检（<1.2ms）：联合红血条（3.5s 消失缓冲）+ 积极 A/D 居中 + 队伍状态
            if step_i > 0 and step_i % 3 == 0:
                f_mid = last_hud_frame if (last_hud_frame is not None and (now_t - last_hud_t) <= 0.12) else _grab_world()
                if f_mid is not None:
                    if _check_shiny_stop(f_mid):
                        return False
                    _update_pose(f_mid)
                    if callable(is_out_of_fence) and is_out_of_fence():
                        return False
                    last_hud_frame = f_mid
                    last_hud_t = now_t
                    nearest_b_m, _, allow_b_m, suppress_n_m = _boss_proximity_state()
                    need_bname_m = bool(allow_b_m and not boss_fight_state["ocr_tried"])
                    boss_m = detect_boss_hud(f_mid, ocr_engine=getattr(task, "ocr", None) if need_bname_m else None, read_name=need_bname_m) if allow_b_m else None
                    if allow_b_m:
                        _observe_boss_status(boss_m, nearest_b_m, frame=f_mid)
                    stars_m = detect_lockon_star(f_mid)
                    raw_hps_m = [] if suppress_n_m else detect_enemy_hp_bars(f_mid)
                    hps_m = _filter_farm_hp_bars(raw_hps_m, stars_m, in_combat_already=True) if raw_hps_m else []
                    if _COMBAT_CROP_STORAGE_ROOT and (raw_hps_m or stars_m):
                        try:
                            from src.perception.combat_target_cnn import collect_combat_target_crops
                            collect_combat_target_crops(
                                f_mid,
                                storage_root=_COMBAT_CROP_STORAGE_ROOT,
                                hp_bars=raw_hps_m,
                                lock_stars=stars_m,
                            )
                        except Exception:
                            pass
                    c_obs = combo_tracker.observe(f_mid, now_t)
                    party_m = read_party_status(f_mid)
                    rd_m = read_skill_readiness(f_mid) if bool(getattr(task, "config", {}).get("识别框叠加显示", False)) else None
                    publish_combat_ui_overlay(f_mid, party=party_m or None, skill_rd=rd_m, combo_obs=c_obs, include_targets=True, boss_status=boss_m, skip_normal_hp=suppress_n_m)
                    if _check_party_death(f_mid, party=party_m, allow_raw_revive_probe=True) == "death_retry":
                        return False
                    in_switch_grace = now_t < switch_grace_until
                    if hps_m or boss_m is not None:
                        last_hp_seen_at = now_t
                    elif not in_switch_grace:
                        miss_lim_m = 1.2 if c_obs.combo_active else 1.6
                        if (now_t - last_hp_seen_at) >= miss_lim_m:
                            return False
                    if not in_switch_grace:
                        _maybe_red_ring_dodge(f_mid, now_t, stars_m)
                        last_combat_strafe_t = _combat_strafe_reface(f_mid, stars_m, hps_m, now_s=now_t, last_strafe_t=last_combat_strafe_t)
                        hud_vis_m = bool(getattr(rd_m, "hud_visible", True)) if rd_m is not None else True
                        if hps_m and (not stars_m) and boss_m is None and hud_vis_m:
                            no_lock_hp_streak_m += 1
                            if no_lock_hp_streak_m >= 2 and (now_t - last_combat_relock_t_m) >= 3.0:
                                _dispatch_mmb(task, screen_guard=world_guard)
                                last_combat_relock_t_m = time.perf_counter()
                                no_lock_hp_streak_m = 0
                                task.log_info("【战斗补锁】普通奇波有红血条但连续未锁定，已补按中键锁定")
                        else:
                            no_lock_hp_streak_m = 0
                        # 1) 低血量自动切人保命（勾选生效）
                        if low_hp_switch and party_m:
                            cur_slot_n = int(active_char) if active_char in ("1", "2", "3") else 1
                            cur_st = next((p for p in party_m if p.slot == cur_slot_n), None)
                            if cur_st is not None and 0.01 < cur_st.hp_ratio < 0.35:
                                healthy = [p for p in party_m if p.slot != cur_slot_n and p.hp_ratio >= 0.50]
                                if healthy:
                                    best_p = max(healthy, key=lambda p: p.hp_ratio)
                                    task.log_info(f"【低血保命】{cur_slot_n}号位血量 {cur_st.hp_ratio * 100:.0f}%，自动切换至 {best_p.slot}号位")
                                    _tap_key(str(best_p.slot), 0.05)
                                    active_char = str(best_p.slot)
                                    last_hud_frame = None
                                    time.sleep(0.16)
                        # 2) 后台大招 R 满自动切人释放（勾选生效）
                        elif auto_ult_switch and party_m:
                            cur_slot_n = int(active_char) if active_char in ("1", "2", "3") else 1
                            ready_ult = [
                                p for p in party_m
                                if p.slot != cur_slot_n and p.r_ready and (now_t - last_auto_ult_at.get(p.slot, -99.0)) >= 8.0
                            ]
                            if ready_ult:
                                u_p = ready_ult[0]
                                last_auto_ult_at[u_p.slot] = now_t
                                task.log_info(f"【满大招切人】检测到 {u_p.slot}号位大招 R 已满，切出释放大招")
                                _tap_key(str(u_p.slot), 0.05)
                                active_char = str(u_p.slot)
                                last_hud_frame = None
                                time.sleep(0.18)
                                _tap_key("r", 0.06)
                                actions_executed += 1
                                time.sleep(0.26)
                                f_ur = _grab_world()
                                if f_ur is not None and not read_skill_readiness(f_ur).hud_visible:
                                    _set_farm_state(f"{u_p.slot}号位大招动画中 · 等待 UI 恢复")
                                    ult_end = time.perf_counter() + 4.8
                                    while _alive() and time.perf_counter() < ult_end:
                                        time.sleep(0.16)
                                        f_u2 = _grab_world()
                                        if f_u2 is not None and read_skill_readiness(f_u2).hud_visible:
                                            break
                                    no_hit_since = time.perf_counter()
                                    miss_checks = 0
                        hp_dropped = False
                        if hps_m:
                            cur_ratio = float(hps_m[0].hp_ratio)
                            if last_hp_ratio is not None and (last_hp_ratio - cur_ratio) >= 0.015:
                                hp_dropped = True
                            last_hp_ratio = cur_ratio
                        if hp_dropped:
                            no_hit_since = now_t
                        if callable(on_far) and not in_switch_grace:
                            too_far = bool(hps_m and int(hps_m[0].total_width) < min_hp_width)
                            whiffing = (now_t - no_hit_since) >= 3.2 and bool(hps_m)
                            if too_far or whiffing:
                                if whiffing and not too_far:
                                    task.log_info("[命中反馈] 连续攻击未见掉血，暂停打轴重新贴近")
                                on_far(bool(stars_m))
                                no_hit_since = time.perf_counter()
            if tok in ("1", "2", "3"):
                _tap_key(tok, 0.05)
                active_char = tok
                last_hud_frame = None  # 切人后刷新技能冷却观测
                switch_grace_until = time.perf_counter() + 1.0
                no_hit_since = time.perf_counter()
                miss_checks = 0
                time.sleep(max(0.10, step_gap_s))
                actions_executed += 1
            elif (tok == "q" and not use_q) or (tok == "e" and not use_e) or (tok == "r" and not use_r):
                continue
            elif tok == "lmb":
                _dispatch_lmb(task, screen_guard=world_guard)
                time.sleep(step_gap_s)
                actions_executed += 1
            elif tok == "lmb_hold":
                _dispatch_lmb_hold(task, lmb_hold_s, screen_guard=world_guard)
                time.sleep(step_gap_s)
                actions_executed += 1
            elif tok in ("q", "e", "r"):
                cd = float((skill_cooldowns.get(active_char) or {}).get(tok, 0.0) or 0.0)
                if cd > 0.0 and (now_t - last_skill_cast.get((active_char, tok), -999.0)) < cd:
                    _dispatch_lmb(task, screen_guard=world_guard)
                    time.sleep(0.14)
                    actions_executed += 1
                    continue
                # 实时 HUD 冷却/充能检测（缓存 0.18s 内帧，明确处于冷却暗态时直接补普攻跳过）
                f_sk = last_hud_frame if (last_hud_frame is not None and (now_t - last_hud_t) <= 0.18) else _grab_world()
                pre_rd = None
                if f_sk is not None:
                    last_hud_frame = f_sk
                    last_hud_t = now_t
                    pre_rd = read_skill_readiness(f_sk)
                    if pre_rd.is_blocked(tok):
                        _dispatch_lmb(task, screen_guard=world_guard)
                        time.sleep(0.14)
                        actions_executed += 1
                        continue
                _tap_key(tok, 0.10)
                last_skill_cast[(active_char, tok)] = now_t
                actions_executed += 1
                last_hud_frame = None
                if tok == "r":
                    # R 为大招：按下后所有 UI 会彻底消失播放动画 2~4 秒；等待动画播完、UI 恢复再继续后续打轴，防止空按或误判脱战
                    time.sleep(0.26)
                    f_r = _grab_world()
                    rd_r = read_skill_readiness(f_r) if f_r is not None else None
                    # 若刚才 R 确实满充能但按完后 UI 没消失且白环仍在（被前摇吞键），补按 1 次
                    if rd_r is not None and rd_r.hud_visible and pre_rd is not None and pre_rd.r_ready is True and rd_r.r_ready is True:
                        _tap_key("r", 0.06)
                        time.sleep(0.24)
                        f_r = _grab_world()
                        rd_r = read_skill_readiness(f_r) if f_r is not None else None
                    if rd_r is not None and not rd_r.hud_visible:
                        _set_farm_state("大招动画中 · 等待 UI 恢复")
                        ult_end = time.perf_counter() + 4.8
                        while _alive() and time.perf_counter() < ult_end:
                            time.sleep(0.16)
                            f_u = _grab_world()
                            if f_u is not None and read_skill_readiness(f_u).hud_visible:
                                break
                        # 大招期间重置血条消失缓冲计时，避免动画遮挡导致误判脱战
                        last_hp_seen_at = time.perf_counter()
                else:
                    # Q / E 防吞键校验：若按下前明确就绪，0.18s 后状态仍未切到归零/变暗，补按 1 次再继续
                    time.sleep(0.18)
                    if pre_rd is not None and ((tok == "q" and pre_rd.q_ready is True) or (tok == "e" and pre_rd.e_ready is True)):
                        f_qe = _grab_world()
                        if f_qe is not None:
                            rd_qe = read_skill_readiness(f_qe)
                            still_ready = (rd_qe.q_ready is True) if tok == "q" else (rd_qe.e_ready is True)
                            if rd_qe.hud_visible and still_ready:
                                _tap_key(tok, 0.06)
                                time.sleep(0.14)
            elif tok == "shift":
                _tap_key("shift", 0.06)
                time.sleep(0.14)
                actions_executed += 1
            elif tok == "f":
                _tap_key("f", 0.05)
                time.sleep(0.14)
                actions_executed += 1
            elif tok == "wait05":
                time.sleep(0.5)
            elif tok == "wait1":
                time.sleep(1.0)
            elif tok.startswith("wait:"):
                try:
                    time.sleep(max(0.05, min(10.0, float(tok[5:]))))
                except ValueError:
                    pass
        f_end = _grab_world()
        return _is_target_still_alive_fast(f_end) if f_end is not None else False

    def _walk_to(tx: float, ty: float, arrive_m: float = 6.5, timeout_s: float = 28.0, *, allow_sprint: bool = True, use_astar: bool = True, stop_on_arrive: bool = True) -> str:
        from src.map.shiny_nav_2d import extract_hard_fence_polygons, get_road_astar, segment_intersects_polygon
        if v89_mode in ("no_mesh_recorded", "mesh_astar"):
            # 赶路阶段先禁用 Shift，避免未按稳 W 时触发往后闪身
            allow_sprint = False
        if force_realtime_astar:
            use_astar = True
        elif v89_mode == "no_mesh_recorded":
            use_astar = bool(use_astar)
        hard_fences_raw = fp.get("hard_fences") if isinstance(fp.get("hard_fences"), list) else []
        hard_polys = extract_hard_fence_polygons(hard_fences_raw)
        want_realtime_2d = bool(use_astar)
        if want_realtime_2d:
            direct_m = math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units
            blocked_direct = any(
                segment_intersects_polygon((cur_pos[0], cur_pos[1]), (tx, ty), hp, margin_u=1.5 * units)
                for hp in hard_polys
            )
            if direct_m > max(arrive_m + 2.0, 10.0) or blocked_direct:
                road_astar_2d = get_road_astar(Path(__file__).resolve().parents[2], map_id, units_per_meter=units)
                pts_2d = road_astar_2d.find_path(
                    (cur_pos[0], cur_pos[1]), (tx, ty),
                    hard_fences=hard_fences_raw, max_seg_m=14.0,
                )
                if len(pts_2d) >= 2:
                    sub_pts_2d = pts_2d[1:]
                    path_len_m = sum(
                        math.hypot(b[0] - a[0], b[1] - a[1]) / units
                        for a, b in zip(pts_2d[:-1], pts_2d[1:])
                    )
                    eff_timeout_s = min(180.0, max(timeout_s, path_len_m / 4.2 + 18.0))
                    task.log_info(
                        f"[无Mesh实时A*] 规划 {len(sub_pts_2d)} 段路径 (直线 {direct_m:.1f}m / 绕障 {path_len_m:.1f}m，硬围栏 {len(hard_polys)} 块)"
                    )
                    t_budget_end = time.perf_counter() + eff_timeout_s
                    wp_i2 = 0
                    replans_2d = 0
                    pit_escape_2d = 0
                    dyn_block_fences: list[dict[str, Any]] = []
                    while _alive() and time.perf_counter() < t_budget_end and wp_i2 < len(sub_pts_2d):
                        if math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units <= arrive_m:
                            if stop_on_arrive:
                                _stop_walking()
                            return "arrived"
                        px2, py2 = sub_pts_2d[wp_i2]
                        is_last = (wp_i2 == len(sub_pts_2d) - 1)
                        sub_arr = arrive_m if is_last else min(5.0, max(4.0, arrive_m * 0.8))
                        rem_s = max(4.0, t_budget_end - time.perf_counter())
                        res_sub = _walk_to_raw(
                            px2, py2, arrive_m=sub_arr, timeout_s=min(rem_s, 14.0 if not is_last else rem_s),
                            allow_sprint=allow_sprint, early_abort_on_stuck=True,
                            stop_on_arrive=(stop_on_arrive if is_last else False),
                        )
                        if res_sub == "shiny_stop":
                            return "shiny_stop"
                        if res_sub == "death_retry" or death_retry_triggered:
                            return "death_retry"
                        if not _alive() or res_sub == "stopped":
                            return "stopped"
                        if res_sub == "arrived":
                            wp_i2 += 1
                            continue
                        # 阶段二：常规攀爬/侧移失败后，先尝试巡航同款起飞脱困（最多 2 次），再升级到 A* 绕障
                        if res_sub == "stuck" and pit_escape_2d < 2:
                            pit_escape_2d += 1
                            esc_res = _pit_takeoff_escape((px2, py2), attempt_num=pit_escape_2d, max_attempts=2)
                            if esc_res == "shiny_stop":
                                return "shiny_stop"
                            if esc_res == "stopped":
                                return "stopped"
                            t_budget_end = max(t_budget_end, time.perf_counter() + 18.0)
                            continue
                        # 阶段三：起飞脱困 2 次仍未通过，升级为高惩罚避坎 2D A* 绕障
                        if replans_2d < 3 and time.perf_counter() < t_budget_end - 4.0:
                            replans_2d += 1
                            # 在当前受阻位置前方注入临时动态硬围栏，避免重规划再次命中同一崖壁/障碍
                            dx_blk = float(px2) - float(cur_pos[0])
                            dy_blk = float(py2) - float(cur_pos[1])
                            d_blk = math.hypot(dx_blk, dy_blk)
                            shift_u = min(4.2 * units, d_blk * 0.5) if d_blk > 1e-3 else 0.0
                            bx_c = float(cur_pos[0]) + (dx_blk / d_blk * shift_u if d_blk > 1e-3 else 0.0)
                            by_c = float(cur_pos[1]) + (dy_blk / d_blk * shift_u if d_blk > 1e-3 else 0.0)
                            rad_u = 2.2 * units
                            blk_poly = [
                                [round(bx_c + rad_u * math.cos(2.0 * math.pi * k / 8.0), 2),
                                 round(by_c + rad_u * math.sin(2.0 * math.pi * k / 8.0), 2)]
                                for k in range(8)
                            ]
                            dyn_block_fences.append({"points": blk_poly, "name": f"dyn_stuck_{replans_2d}"})
                            eff_fences = list(hard_fences_raw) + dyn_block_fences
                            task.log_info(
                                f"[脱困三段A*绕障] 起飞脱困仍受阻({res_sub})，已封锁受阻点前方 4.2m 处并切换高惩罚避坎 2D A* 绕行 (第 {replans_2d}/3 次)"
                            )
                            new_2d = road_astar_2d.find_path(
                                (cur_pos[0], cur_pos[1]), (tx, ty),
                                hard_fences=eff_fences, max_seg_m=12.0,
                                avoid_ledge_weight=8.5,
                            )
                            if len(new_2d) >= 2:
                                sub_pts_2d = new_2d[1:]
                                wp_i2 = 0
                                continue
                        # 阶段四：A* 绕障仍失败 -> 返回 route_failed 触发统一传回起点重跑兜底
                        return "route_failed"
                    if math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units <= arrive_m:
                        return "arrived"
                    return "route_failed"
        if use_astar and nav_graph is not None:
            direct_m = math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units
            if (
                direct_m > max(arrive_m + 2.0, 10.0)
                and nav_graph.in_bounds_map(cur_pos[0], cur_pos[1])
                and nav_graph.in_bounds_map(tx, ty)
            ):
                pts = nav_graph.find_ground_path((cur_pos[0], cur_pos[1]), (tx, ty), max_seg_m=12.0)
                if len(pts) >= 2:
                    sub_pts = pts[1:]
                    path_len_m = sum(
                        math.hypot(b[0] - a[0], b[1] - a[1]) / units
                        for a, b in zip(pts[:-1], pts[1:])
                    )
                    eff_timeout_s = min(180.0, max(timeout_s, path_len_m / 4.2 + 18.0))
                    task.log_info(
                        f"[刷闪+实时A*] 规划 {len(sub_pts)} 段地面路径 (直线 {direct_m:.1f}m / 绕行 {path_len_m:.1f}m，限时 {eff_timeout_s:.0f}s)"
                    )
                    t_budget_end = time.perf_counter() + eff_timeout_s
                    wp_idx = 0
                    replans = 0
                    pit_escape_nav = 0
                    max_replans = 4
                    while _alive() and time.perf_counter() < t_budget_end and wp_idx < len(sub_pts):
                        if math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units <= arrive_m:
                            if stop_on_arrive:
                                _stop_walking()
                            return "arrived"
                        px, py = sub_pts[wp_idx]
                        is_last = (wp_idx == len(sub_pts) - 1)
                        sub_arr = arrive_m if is_last else min(5.0, max(4.0, arrive_m * 0.8))
                        rem_s = max(4.0, t_budget_end - time.perf_counter())
                        seg_timeout = min(rem_s, 14.0 if not is_last else rem_s)
                        res_sub = _walk_to_raw(
                            px,
                            py,
                            arrive_m=sub_arr,
                            timeout_s=seg_timeout,
                            allow_sprint=allow_sprint,
                            early_abort_on_stuck=True,
                            stop_on_arrive=(stop_on_arrive if is_last else False),
                        )
                        if res_sub == "shiny_stop":
                            return "shiny_stop"
                        if res_sub == "death_retry" or death_retry_triggered:
                            return "death_retry"
                        if not _alive() or res_sub == "stopped":
                            return "stopped"
                        if res_sub == "arrived":
                            wp_idx += 1
                            continue
                        if math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units <= arrive_m:
                            if stop_on_arrive:
                                _stop_walking()
                            return "arrived"
                        if res_sub == "stuck" and pit_escape_nav < 2:
                            pit_escape_nav += 1
                            esc_res = _pit_takeoff_escape((px, py), attempt_num=pit_escape_nav, max_attempts=2)
                            if esc_res == "shiny_stop":
                                return "shiny_stop"
                            if esc_res == "stopped":
                                return "stopped"
                            t_budget_end = max(t_budget_end, time.perf_counter() + 18.0)
                            continue
                        if replans < max_replans and time.perf_counter() < t_budget_end - 4.0:
                            replans += 1
                            try:
                                st_ent = nav_graph.record_stuck_point(
                                    cur_pos[0], cur_pos[1], ahead_xy=(px, py),
                                )
                                task.log_info(
                                    f"[刷闪+实时A*] 已记录卡点记忆 ({st_ent.get('mx')},{st_ent.get('my')}) 权重={st_ent.get('weight')} 主路保护={st_ent.get('main_road')}"
                                )
                            except Exception:
                                pass
                            new_pts = nav_graph.find_ground_path((cur_pos[0], cur_pos[1]), (tx, ty), max_seg_m=12.0)
                            if len(new_pts) >= 2:
                                sub_pts = new_pts[1:]
                                wp_idx = 0
                                rem_dist = math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units
                                task.log_info(
                                    f"[刷闪+实时A*] 路点受阻({res_sub})，从当前位置 ({cur_pos[0]:.1f},{cur_pos[1]:.1f}) 实时重规划 {len(sub_pts)} 段 (剩余 {rem_dist:.1f}m，第 {replans}/{max_replans} 次)"
                                )
                                continue
                        return "route_failed"
                    if math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units <= arrive_m:
                        return "arrived"
                    return "route_failed"
                task.log_info(f"[刷闪+实时A*] 未找到地面连通路径 ({direct_m:.1f}m)，尝试直线保底赶路")
                timeout_s = min(120.0, max(timeout_s, direct_m / 4.5 + 15.0))
        # 直走兜底分支：常规行走/攀爬 -> 最多 2 次掉坑起飞脱困 -> 强制 2D A* 绕障 -> route_failed
        pit_escape_direct = 0
        while _alive():
            res_dir = _walk_to_raw(
                tx, ty, arrive_m=arrive_m, timeout_s=timeout_s,
                allow_sprint=allow_sprint, early_abort_on_stuck=True,
                stop_on_arrive=stop_on_arrive,
            )
            if res_dir in ("arrived", "shiny_stop", "stopped"):
                return res_dir
            if res_dir == "stuck" and pit_escape_direct < 2:
                pit_escape_direct += 1
                esc_res = _pit_takeoff_escape((tx, ty), attempt_num=pit_escape_direct, max_attempts=2)
                if esc_res == "shiny_stop":
                    return "shiny_stop"
                if esc_res == "stopped":
                    return "stopped"
                continue
            # 2 次起飞脱困仍卡住 -> 升级为强制 2D A* 避坎绕障
            try:
                road_astar_fb = get_road_astar(Path(__file__).resolve().parents[2], map_id, units_per_meter=units)
                dx_b = float(tx) - float(cur_pos[0])
                dy_b = float(ty) - float(cur_pos[1])
                d_b = math.hypot(dx_b, dy_b)
                shift_b = min(4.0 * units, d_b * 0.5) if d_b > 1e-3 else 0.0
                bxc = float(cur_pos[0]) + (dx_b / d_b * shift_b if d_b > 1e-3 else 0.0)
                byc = float(cur_pos[1]) + (dy_b / d_b * shift_b if d_b > 1e-3 else 0.0)
                rad_b = 2.2 * units
                blk_p = [
                    [round(bxc + rad_b * math.cos(2.0 * math.pi * k / 8.0), 2),
                     round(byc + rad_b * math.sin(2.0 * math.pi * k / 8.0), 2)]
                    for k in range(8)
                ]
                eff_f_fb = list(hard_fences_raw) + [{"points": blk_p, "name": "dyn_stuck_direct"}]
                pts_fb = road_astar_fb.find_path(
                    (cur_pos[0], cur_pos[1]), (tx, ty),
                    hard_fences=eff_f_fb, max_seg_m=12.0, avoid_ledge_weight=8.5,
                )
                if len(pts_fb) >= 2:
                    task.log_info(f"[脱困三段A*绕障] 直走与起飞脱困 2 次均受阻，切换高避坎 2D A* 绕行 ({len(pts_fb) - 1} 段)")
                    for fi, (fx2, fy2) in enumerate(pts_fb[1:]):
                        is_l = (fi == len(pts_fb) - 2)
                        rf = _walk_to_raw(
                            fx2, fy2,
                            arrive_m=arrive_m if is_l else min(5.0, max(4.0, arrive_m * 0.8)),
                            timeout_s=14.0 if not is_l else max(16.0, timeout_s),
                            allow_sprint=allow_sprint, early_abort_on_stuck=True,
                            stop_on_arrive=(stop_on_arrive if is_l else False),
                        )
                        if rf == "shiny_stop":
                            return "shiny_stop"
                        if rf == "stopped" or not _alive():
                            return "stopped"
                        if rf != "arrived":
                            return "route_failed"
                    return "arrived"
            except Exception as exc:
                task.log_info(f"[脱困三段A*绕障] 兜底 2D A* 规划异常：{type(exc).__name__}: {exc}")
            return "route_failed"
        return "stopped"

    def _walk_to_raw(tx: float, ty: float, arrive_m: float = 6.5, timeout_s: float = 28.0, *, allow_sprint: bool = True, early_abort_on_stuck: bool = False, stop_on_arrive: bool = True) -> str:
        """飞控级铁线陆行：航段投影贴线 + 急转弯先对齐再起跑 + 严格先 W 后 Shift + 助跑/侧跳脱困。"""
        nonlocal cur_heading, last_nav_log, last_blind_log_t
        t_end = min(deadline, time.perf_counter() + timeout_s)
        sx, sy = cur_pos[0], cur_pos[1]
        seg_dx, seg_dy = tx - sx, ty - sy
        seg_len_u = math.hypot(seg_dx, seg_dy)
        prog_pos = (cur_pos[0], cur_pos[1])
        prog_t = time.perf_counter()
        last_transit_dash = 0.0
        last_ledge_jump = 0.0
        last_steer_t = 0.0
        arrived_ok = False
        walk_started_at = time.perf_counter() if is_walking else 0.0
        unstuck_side = 0
        walk_lock_streak = 0
        last_walk_unlock_t = 0.0
        last_walk_shiny_t = 0.0
        last_walk_combat_t = 0.0
        async_perc.invalidate()
        try:
            while _alive() and time.perf_counter() < t_end:
                frame = _grab_world()
                if frame is None:
                    _stop_walking()
                    walk_started_at = 0.0
                    if _check_party_death(None, min_interval_s=1.2, allow_raw_revive_probe=True) == "death_retry":
                        return "death_retry"
                    time.sleep(0.10)
                    continue
                _ensure_dismounted(task, flight, frame)
                _update_pose(frame)
                _maybe_switch_refresh_35m()
                if _check_party_death(frame, min_interval_s=1.0, allow_raw_revive_probe=True) == "death_retry":
                    _stop_walking()
                    return "death_retry"
                now_wchk = time.perf_counter()
                sh_stop_w, has_cb_w, d_walk = async_perc.poll()
                if sh_stop_w:
                    _stop_walking()
                    return "shiny_stop"
                want_sh_w = (purpose == "shiny" and stop_on_shiny and (now_wchk - last_walk_shiny_t) >= 0.25)
                want_cb_w = (now_wchk - last_walk_combat_t) >= (0.35 if v89_guard is not None else 0.25)
                if want_sh_w or want_cb_w:
                    if async_perc.submit(
                        frame,
                        want_shiny=want_sh_w,
                        want_combat=want_cb_w,
                        combat_light_lockon_only=(v89_guard is None),
                        combat_target_name=target_name,
                    ):
                        if want_sh_w:
                            last_walk_shiny_t = now_wchk
                        if want_cb_w:
                            last_walk_combat_t = now_wchk
                if has_cb_w:
                    if d_walk is not None and d_walk.get("locked"):
                        walk_lock_streak += 1
                    else:
                        walk_lock_streak = 0
                if walk_lock_streak >= 2 and (now_wchk - last_walk_unlock_t) >= 0.90:
                    last_walk_unlock_t = now_wchk
                    walk_lock_streak = 0
                    _stop_walking()
                    walk_started_at = 0.0
                    _dispatch_mmb(task, screen_guard=world_guard)
                    task.log_info("[赶路脱锁] 检测到移动期间残留锁定星标，已按中键解锁")
                    time.sleep(0.16)
                    continue
                dist_m = math.hypot(tx - cur_pos[0], ty - cur_pos[1]) / units
                if dist_m <= arrive_m:
                    arrived_ok = True
                    if stop_on_arrive:
                        _stop_walking()
                    return "arrived"
                now_n = time.perf_counter()
                if v89_mode in ("no_mesh_recorded", "mesh_astar") and v89_dead_man_braking:
                    _stop_walking()
                    walk_started_at = 0.0
                    if now_n - last_blind_log_t >= 2.0:
                        last_blind_log_t = now_n
                        task.log_info("[v89定位急停] 视觉失锁 >1.8s，停步等待方案F重新锁定")
                    time.sleep(0.10)
                    continue
                elif localizer is not None and (now_n - last_fix_ok_t) >= 1.8:
                    _stop_walking()
                    walk_started_at = 0.0
                    if now_n - last_blind_log_t >= 3.0:
                        last_blind_log_t = now_n
                        task.log_info("[定位保护] 视觉定位短暂失锁，停步原地重定位（禁止盲走）")
                    time.sleep(0.16)
                    continue
                if v89_anchors and first_fix_done:
                    for _anc in v89_anchors:
                        _aid = str(_anc.get("id") or "")
                        if not _aid or _aid in v89_fired_anchors:
                            continue
                        _ax, _ay = float(_anc.get("x", 0.0)), float(_anc.get("y", 0.0))
                        _arad = max(1.5, float(_anc.get("trigger_radius_m", 2.8)))
                        if math.hypot(cur_pos[0] - _ax, cur_pos[1] - _ay) / units <= _arad:
                            v89_fired_anchors.add(_aid)
                            _akind = str(_anc.get("kind") or "jump")
                            _ahold = max(0.08, min(0.60, float(_anc.get("hold_s", 0.18))))
                            if _akind == "jump":
                                task.log_info(f"[v89无Mesh锚点] 触发空间跳跃 ({_ax:.0f},{_ay:.0f})")
                                _tap_key("space", _ahold)
                            elif _akind == "mount_toggle":
                                _mkey = str(getattr(flight, "mount_key", "t") or "t")
                                task.log_info(f"[v89无Mesh锚点] 触发坐骑切换 {_mkey.upper()} ({_ax:.0f},{_ay:.0f})")
                                _tap_key(_mkey, _ahold)
                if v89_guard is not None and first_fix_done:
                    _tgt_b = math.degrees(math.atan2(ty - cur_pos[1], tx - cur_pos[0])) % 360.0
                    _gd = v89_guard.step(
                        now_n,
                        position=(cur_pos[0], cur_pos[1]),
                        heading_deg=cur_heading,
                        target_heading_deg=_tgt_b,
                        aggro_detected=bool(d_walk is not None and d_walk.get("found")),
                        in_combat_zone=False,
                    )
                    if _gd.triggered and allow_sprint and (now_n - last_transit_dash) >= 1.2:
                        last_transit_dash = now_n
                        task.log_info(f"[v89赶路护栏] 检测到异常拉扯({_gd.cause})，疾跑脱战保持航向")
                        _tap_key("shift", 0.14)
                # 卡脚两段式自救（1.5s 内净位移 < 1.4m）：
                # 一段：按住 W 贴墙 + 连续 2~3 次节奏空格（二段跳/贴墙攀爬翻越 1.5~2.5m 高低差台阶）并前冲 ~1.2s；
                # 二段：连续 2 次攀爬/侧移仍受阻时返回 stuck，由外层 _walk_to 触发高避坎 2D A* 绕行缓坡/主路。
                if math.hypot(cur_pos[0] - prog_pos[0], cur_pos[1] - prog_pos[1]) / units >= 1.4:
                    prog_pos = (cur_pos[0], cur_pos[1])
                    prog_t = now_n
                    unstuck_side = 0
                elif now_n - prog_t >= 1.50:
                    prog_t = now_n
                    prog_pos = (cur_pos[0], cur_pos[1])
                    unstuck_side += 1
                    if early_abort_on_stuck and unstuck_side >= 3:
                        _stop_walking()
                        return "stuck"
                    if unstuck_side == 1:
                        task.log_info("[刷怪脱困-一段攀爬] 检测到卡脚阻挡，按住 W + 节奏二段跳/贴墙攀爬翻越台阶")
                        _keep_walking(1.5)
                        if walk_started_at <= 0.0:
                            walk_started_at = now_n
                        for _climb_tap in range(3):
                            if not _alive():
                                break
                            _tap_key("space", 0.14)
                            time.sleep(0.22)
                        time.sleep(0.35)
                    else:
                        strafe_key = "a" if ((unstuck_side // 2) % 2 == 1) else "d"
                        task.log_info(f"[刷怪脱困-侧移攀爬] 连续阻挡，侧移 {strafe_key.upper()} + 二段跳攀爬绕障")
                        _stop_walking()
                        walk_started_at = 0.0
                        try:
                            task.send_key_down(strafe_key, activate=False)
                            time.sleep(0.06)
                            _tap_key("space", 0.14)
                            time.sleep(0.20)
                            _tap_key("space", 0.14)
                            time.sleep(0.24)
                        finally:
                            try:
                                task.send_key_up(strafe_key)
                            except Exception:
                                pass
                        _keep_walking(1.2)
                        walk_started_at = time.perf_counter()
                    continue

                # 航段投影铁线前瞻：偏离 AB 走廊时瞄准线上前方 9m 投影点，强力拉回录制路线
                aim_x, aim_y = tx, ty
                if seg_len_u > max(12.0 * units, arrive_m * units) and dist_m > 9.0:
                    t_proj = ((cur_pos[0] - sx) * seg_dx + (cur_pos[1] - sy) * seg_dy) / (seg_len_u * seg_len_u)
                    t_proj = max(0.0, min(1.0, t_proj))
                    proj_x = sx + t_proj * seg_dx
                    proj_y = sy + t_proj * seg_dy
                    cte_m = math.hypot(cur_pos[0] - proj_x, cur_pos[1] - proj_y) / units
                    if cte_m >= 2.0:
                        look_u = min(seg_len_u * (1.0 - t_proj), 9.0 * units)
                        aim_x = proj_x + (seg_dx / seg_len_u) * look_u
                        aim_y = proj_y + (seg_dy / seg_len_u) * look_u

                bearing = math.degrees(math.atan2(aim_y - cur_pos[1], aim_x - cur_pos[0])) % 360.0
                delta_w = abs(((bearing - cur_heading + 180.0) % 360.0) - 180.0)
                if now_n - last_nav_log >= 3.0:
                    last_nav_log = now_n
                    task.log_info(f"[刷怪寻路] pos=({cur_pos[0]:.1f},{cur_pos[1]:.1f}) hdg={cur_heading:.0f}° -> ({tx:.1f},{ty:.1f}) dist={dist_m:.1f}m bearing={bearing:.0f}°")

                # 急转弯处理：偏差 >65° 时才停步原地对齐至 ≤22° 再起步，中缓弯边走边平滑转弯
                if delta_w > 65.0:
                    _stop_walking()
                    walk_started_at = 0.0
                    for _t_i in range(6):
                        cur_heading = _turn_toward_bearing(task, cur_heading, bearing, px_per_deg=px_per_deg, deadband_deg=4.5)
                        setattr(_update_pose, "_turn_lock_until", time.perf_counter() + 0.35)
                        setattr(_update_pose, "_expected_turn_until", time.perf_counter() + 0.55)
                        setattr(_update_pose, "_pending_arrow_hdg", None)
                        time.sleep(0.025)
                        if abs(((bearing - cur_heading + 180.0) % 360.0) - 180.0) <= 22.0:
                            break
                    _keep_walking(1.2)
                    walk_started_at = time.perf_counter()
                    last_steer_t = walk_started_at
                    time.sleep(0.05)
                    continue

                if delta_w > 6.5 and (now_n - last_steer_t) >= 0.12:
                    cur_heading = _turn_toward_bearing(task, cur_heading, bearing, px_per_deg=px_per_deg, deadband_deg=6.5)
                    last_steer_t = now_n
                was_w = is_walking
                _keep_walking(1.2)
                if (not was_w) or walk_started_at <= 0.0:
                    walk_started_at = time.perf_counter()
                now_sprint = time.perf_counter()
                # 严格先 W 后 Shift：必须已持续按住 W 起跑 >=0.32s 且朝向偏差 <=22° 才允许补 Shift 冲刺
                if (
                    allow_sprint
                    and is_walking
                    and (now_sprint - walk_started_at) >= 0.32
                    and delta_w <= 22.0
                    and dist_m > 12.0
                    and (now_sprint - last_transit_dash) >= 2.4
                ):
                    last_transit_dash = now_sprint
                    _tap_key("shift", 0.05)
                # 地形高低落差主动跳跃：有 Mesh 时按高度差检测，无 Mesh 时按 2D 导航位图 climb_ledge(2) 主动二段跳攀爬
                if (
                    is_walking
                    and delta_w <= 25.0
                    and (now_sprint - walk_started_at) >= 0.25
                    and (now_sprint - last_ledge_jump) >= 1.5
                ):
                    if nav_graph is not None and nav_graph.in_bounds_map(cur_pos[0], cur_pos[1]):
                        rc_h = nav_graph.map_to_rc(cur_pos[0], cur_pos[1])
                        h_here = float(nav_graph.ground_h[rc_h[0], rc_h[1]])
                        if h_here > -1e8:
                            rad_b = math.radians(bearing)
                            need_hop = False
                            for probe_m in (2.5, 4.2):
                                px_p = cur_pos[0] + math.cos(rad_b) * units * probe_m
                                py_p = cur_pos[1] + math.sin(rad_b) * units * probe_m
                                if nav_graph.in_bounds_map(px_p, py_p):
                                    rc_p = nav_graph.map_to_rc(px_p, py_p)
                                    hp = float(nav_graph.ground_h[rc_p[0], rc_p[1]])
                                    if hp > -1e8:
                                        dh_p = hp - h_here
                                        if (0.55 <= dh_p <= 2.0) or (-6.5 <= dh_p <= -1.8):
                                            need_hop = True
                                            break
                            if need_hop:
                                last_ledge_jump = now_sprint
                                _tap_key("space", 0.14)
                    elif nav_graph is None:
                        from src.map.shiny_nav_2d import get_official_nav2d
                        nav2d = get_official_nav2d(Path(__file__).resolve().parents[2], map_id)
                        if nav2d is not None:
                            rad_b = math.radians(bearing)
                            hit_ledge = False
                            for probe_m in (2.2, 3.8):
                                px_p = cur_pos[0] + math.cos(rad_b) * units * probe_m
                                py_p = cur_pos[1] + math.sin(rad_b) * units * probe_m
                                if nav2d.state_at_map(px_p, py_p) == 2:
                                    hit_ledge = True
                                    break
                            if hit_ledge:
                                last_ledge_jump = now_sprint
                                _tap_key("space", 0.14)
                                time.sleep(0.18)
                                _tap_key("space", 0.14)
                time.sleep(0.05)
            return "timeout"
        finally:
            if stop_on_arrive or not arrived_ok:
                _stop_walking()

    def _farm_inside_zone(st: dict[str, Any], *, return_to_center: bool = True) -> str:
        """电子围栏内严格闭环状态机：
        1. 仅在「中键锁定米字星」或「红血条进战」时开打（绝不对误报蓝环乱放技能）；
        2. 锁定后按 W 靠近（血条总宽 >= 130px 或箭头快转停步）-> 打轴（目标消失立刻中断停手）；
        3. 锁定消失后原地连按最多 3 次中键尝试续锁（附微转视角），锁中继续打；
        4. 锁不中则沿电子围栏外圈 6 等分点绕圈 + 边走边按中键索敌；
        5. 整圈走完确认圈内再无怪（或达到驻留上限），回到本点中心后再前往下一点。
        """
        nonlocal last_refresh, refresh_pos, fights, cur_heading, last_blind_log_t
        from src.map.shiny_nav_2d import (
            ensure_soft_polygon,
            extract_hard_fence_polygons,
            generate_inset_patrol_loop,
            nearest_point_on_polygon,
            point_in_polygon,
        )
        cx, cy = st["x"], st["y"]
        r_m = float(st["radius_m"])
        hard_fences_raw = fp.get("hard_fences") if isinstance(fp.get("hard_fences"), list) else []
        hard_polys = extract_hard_fence_polygons(hard_fences_raw)
        soft_poly = ensure_soft_polygon(cx, cy, r_m, units, st.get("soft_fence"))
        inset_ratio = float(fp.get("patrol_loop_inset", 0.40) or 0.40)
        custom_loop = st.get("patrol_loop") or []
        if isinstance(custom_loop, (list, tuple)) and len(custom_loop) >= 2:
            ring_pts = [(float(p[0]), float(p[1])) for p in custom_loop if len(p) >= 2]
        else:
            auto_loop = generate_inset_patrol_loop(
                soft_poly,
                inset_ratio=inset_ratio,
                hard_fences=hard_fences_raw,
                units_per_meter=units,
                root=Path(__file__).resolve().parents[2],
                map_id=map_id,
            )
            ring_pts = [(float(p[0]), float(p[1])) for p in auto_loop if len(p) >= 2]
        if not ring_pts:
            ring_pts = [(cx, cy)]
        _ring_dists_m = [
            math.hypot(pt[0] - cx, pt[1] - cy) / units
            for pt in ring_pts
            if math.hypot(pt[0] - cx, pt[1] - cy) > 1e-3
        ]
        if _ring_dists_m:
            ring_r_m = max(3.5, min(r_m * 0.85, sum(_ring_dists_m) / len(_ring_dists_m)))
        else:
            ring_r_m = max(3.5, r_m * max(0.25, min(0.85, 1.0 - inset_ratio)))
        r_u = ring_r_m * units
        patrol_repeats = max(0, min(10, int(st.get("patrol_loop_repeats", fp.get("patrol_loop_repeats", 1)) or 0)))
        target_clean_pts = len(ring_pts) * patrol_repeats

        # 多边形巡逻环折线参数与安全回退点（避免锚点贴近软/硬围栏边缘导致反复越界死循环）
        use_poly_ring = len(ring_pts) >= 3
        ring_seg_lens: list[float] = []
        ring_cum_s: list[float] = [0.0]
        if use_poly_ring:
            for _ri in range(len(ring_pts)):
                _ra = ring_pts[_ri]
                _rb = ring_pts[(_ri + 1) % len(ring_pts)]
                _rl = max(1e-3, math.hypot(_rb[0] - _ra[0], _rb[1] - _ra[1]))
                ring_seg_lens.append(_rl)
                ring_cum_s.append(ring_cum_s[-1] + _rl)
        ring_perim_u = ring_cum_s[-1] if use_poly_ring else 0.0

        def _is_in_hard_fence(px: float, py: float) -> bool:
            return any(point_in_polygon(px, py, hp) for hp in hard_polys)

        def _pick_safe_return_xy() -> tuple[float, float]:
            """优先返回巡逻环内距离当前位置最近的安全点，避免退回贴边锚点再次触发越界。"""
            cands = [
                pt for pt in ring_pts
                if (not _is_in_hard_fence(pt[0], pt[1]))
                and (len(soft_poly) < 3 or point_in_polygon(pt[0], pt[1], soft_poly))
            ]
            if cands:
                return min(cands, key=lambda pt: math.hypot(pt[0] - cur_pos[0], pt[1] - cur_pos[1]))
            if (not _is_in_hard_fence(cx, cy)) and (len(soft_poly) < 3 or point_in_polygon(cx, cy, soft_poly)):
                return (cx, cy)
            return ring_pts[0]

        def _ring_point_at_s(s_u: float) -> tuple[float, float]:
            if not use_poly_ring or ring_perim_u <= 1e-3:
                return ring_pts[0]
            s_mod = s_u % ring_perim_u
            for _ri, _sl in enumerate(ring_seg_lens):
                if s_mod <= _sl or _ri == len(ring_seg_lens) - 1:
                    t = max(0.0, min(1.0, s_mod / max(1e-6, _sl)))
                    _ra = ring_pts[_ri]
                    _rb = ring_pts[(_ri + 1) % len(ring_pts)]
                    return (_ra[0] + (_rb[0] - _ra[0]) * t, _ra[1] + (_rb[1] - _ra[1]) * t)
                s_mod -= _sl
            return ring_pts[0]

        def _ring_project(px: float, py: float) -> tuple[float, float, int]:
            """将 (px, py) 投影到闭合多边形巡逻环，返回 (沿环累计弧长 s_u, 垂距 dist_u, 所在边序号)。"""
            best_d2 = float("inf")
            best_s = 0.0
            best_i = 0
            for _ri, _sl in enumerate(ring_seg_lens):
                _ax, _ay = ring_pts[_ri]
                _bx, _by = ring_pts[(_ri + 1) % len(ring_pts)]
                _dx, _dy = _bx - _ax, _by - _ay
                _l2 = _dx * _dx + _dy * _dy
                if _l2 <= 1e-9:
                    _t = 0.0
                else:
                    _t = max(0.0, min(1.0, ((px - _ax) * _dx + (py - _ay) * _dy) / _l2))
                _qx = _ax + _dx * _t
                _qy = _ay + _dy * _t
                _d2 = (px - _qx) ** 2 + (py - _qy) ** 2
                if _d2 < best_d2:
                    best_d2 = _d2
                    best_s = ring_cum_s[_ri] + _sl * _t
                    best_i = _ri
            return best_s, math.sqrt(best_d2), best_i

        def _forward_fence_clearance_m(max_probe_m: float = 6.0, soft_pad_m: float = 2.0) -> float:
            """沿当前面朝方向 cur_heading 探测距离硬围栏或软围栏(+soft_pad_m)边界还有几米。"""
            rad = math.radians(cur_heading)
            ux, uy = math.cos(rad), math.sin(rad)
            step_m = 1.0
            d = step_m
            while d <= max_probe_m + 1e-6:
                qx = cur_pos[0] + ux * d * units
                qy = cur_pos[1] + uy * d * units
                if _is_in_hard_fence(qx, qy):
                    return max(0.0, d - step_m)
                if len(soft_poly) >= 3 and (not point_in_polygon(qx, qy, soft_poly)):
                    _, _, de_u = nearest_point_on_polygon(qx, qy, soft_poly)
                    if (de_u / units) > soft_pad_m:
                        return max(0.0, d - step_m)
                d += step_m
            return max_probe_m

        def _pick_smooth_ring_index() -> int:
            """选取距离当前位置最近的巡逻环线顶点作为并轨起点。"""
            if len(ring_pts) <= 1:
                return 0
            best_i = min(
                range(len(ring_pts)),
                key=lambda i: math.hypot(ring_pts[i][0] - cur_pos[0], ring_pts[i][1] - cur_pos[1]),
            )
            return (best_i + 1) % len(ring_pts)

        ring_i = _pick_smooth_ring_index()
        merged_on_ring = False
        clean_pts_done = 0  # 并轨进环后连续无遇敌走过的环点数，满 len(ring_pts)*patrol_repeats 即完成巡逻
        zone_start = time.perf_counter()
        zone_end = min(deadline, zone_start + max(45.0, float(st["stay_s"])))
        last_mmb_probe_t = 0.0
        CLOSE_HP_WIDTH_PX = 112  # 整体血槽总宽门槛（<112px 表示目标较远、整体血条偏小，切主C后先靠近再开打）

        def _outside_fence(margin: float = 1.0, *, extra_m: float = 1.5) -> bool:
            px, py = cur_pos[0], cur_pos[1]
            # 1) 硬围栏强制阻挡：一旦误入硬围栏障碍区，立刻视为越界触发绕障返回
            for hp in hard_polys:
                if point_in_polygon(px, py, hp):
                    return True
            # 2) 多边形软围栏边界（带 extra_m 缓冲容差，防贴边抖动）
            if len(soft_poly) >= 3:
                if point_in_polygon(px, py, soft_poly):
                    return False
                _, _, dist_edge_u = nearest_point_on_polygon(px, py, soft_poly)
                return (dist_edge_u / units) > max(0.5, extra_m)
            limit_m = max(r_m * margin, r_m + extra_m)
            return (math.hypot(px - cx, py - cy) / units) > limit_m

        def _ensure_unlocked() -> None:
            """多帧确认解锁：防止单帧闪烁漏检导致带锁按 W 原地绕怪转圈。"""
            from src.perception.combat_target import detect_lockon_star
            for _u_try in range(2):
                saw_star = False
                for _chk_i in range(2):
                    f_u = _grab_world()
                    if f_u is not None and detect_lockon_star(f_u):
                        saw_star = True
                        break
                    if _chk_i == 0:
                        time.sleep(0.09)
                if not saw_star:
                    return
                _dispatch_mmb(task, screen_guard=world_guard)
                time.sleep(0.18)

        def _try_mmb_lock(attempts: int = 1, *, require_lockon: bool = False) -> dict[str, Any] | None:
            """发鼠标中键索敌并留足识别余量（0.15s + 0.18s），避免连按过快把刚锁上的星又关掉。
            当 require_lockon=True（如 Boss 顶部血条已出现但尚未出现锁定米字星）时，只接受真实 locked=True，
            防止被固定显示的 Boss 血条提前放行而漏锁。
            """
            nonlocal cur_heading
            if _outside_fence():
                return None
            yaw_steps = (0, 140, -280)
            for k in range(max(1, attempts)):
                if not _alive() or _outside_fence():
                    return None
                if k > 0 and hasattr(task, "active_and_send_mouse_delta"):
                    dx = yaw_steps[k % len(yaw_steps)]
                    task.active_and_send_mouse_delta(dx, 0, activate=False, steps=2, delay=0.02)
                    cur_heading = (cur_heading - dx / max(1.0, px_per_deg)) % 360.0
                    time.sleep(0.10)
                _dispatch_mmb(task, screen_guard=world_guard)
                for wait_s in (0.15, 0.18):
                    time.sleep(wait_s)
                    f_l = _grab_world()
                    if f_l is not None:
                        _update_pose(f_l)
                        d_l = _detect_combat_here(f_l)
                        if d_l is not None:
                            if require_lockon:
                                if d_l.get("locked"):
                                    return d_l
                            elif d_l.get("locked") or d_l.get("in_combat"):
                                return d_l
            return None

        def _face_boss_and_lock(
            boss_xy: tuple[float, float],
            *,
            max_attempts: int = 3,
            step_in_if_far: bool = True,
        ) -> dict[str, Any] | None:
            """Boss 节点专属面向锁定：先将镜头对准 Boss 坐标中心再尝试中键锁定（强制校验锁定米字星），
            若仍未锁中且距 Boss 中心 >10m，沿直线短步贴近后再补锁一次，彻底解决“血条已出却先绕外圈切线”的问题。
            """
            nonlocal cur_heading
            bx, by = float(boss_xy[0]), float(boss_xy[1])
            _stop_walking()
            # 1) 转向面朝 Boss 坐标中心（最多 3 拍平滑转向，避免小地图朝向未就位时盲按中键）
            for _ in range(3):
                if not _alive():
                    return None
                dx_b = bx - float(cur_pos[0])
                dy_b = by - float(cur_pos[1])
                if math.hypot(dx_b, dy_b) < 1.5 * units:
                    break
                bearing_b = math.degrees(math.atan2(dy_b, dx_b)) % 360.0
                err_b = ((bearing_b - cur_heading + 180.0) % 360.0) - 180.0
                if abs(err_b) <= 10.0:
                    break
                cur_heading = _turn_toward_bearing(task, cur_heading, bearing_b, px_per_deg=px_per_deg, deadband_deg=8.0)
                setattr(_update_pose, "_turn_lock_until", time.perf_counter() + 0.35)
                time.sleep(0.08)
            f_pre = _grab_world()
            if f_pre is not None:
                _update_pose(f_pre)
                d_pre = _detect_combat_here(f_pre)
                if d_pre is not None and d_pre.get("locked"):
                    return d_pre
            # 2) 面朝 Boss 尝试中键锁定（必须拿到锁定米字星，不被 620px 固定 Boss 血条糊弄）
            d_lk = _try_mmb_lock(attempts=max_attempts, require_lockon=True)
            if d_lk is not None:
                return d_lk
            # 3) 若仍在较远位置（>10m），面朝 Boss 直线走近一小段再补锁 2 次
            dist_b_m = math.hypot(bx - float(cur_pos[0]), by - float(cur_pos[1])) / max(0.5, units)
            if step_in_if_far and dist_b_m > 10.0 and not _outside_fence(extra_m=2.0):
                _walk_forward(0.85)
                f_step = _grab_world()
                if f_step is not None:
                    _update_pose(f_step)
                    d_step = _detect_combat_here(f_step)
                    if d_step is not None and d_step.get("locked"):
                        return d_step
                d_lk2 = _try_mmb_lock(attempts=2, require_lockon=True)
                if d_lk2 is not None:
                    return d_lk2
            return None

        def _star_ellipse_norm(frame_s, det_s: dict[str, Any] | None) -> tuple[float, float, float]:
            """返回目标在 3D 浮标同款中心椭圆坐标系中的归一化半径 r_norm 及 (cx_p, cy_p)：
            r_norm <= 0.70 为 70% 宽松舒适区；<= 1.00 为有效椭圆内；> 1.00 为极端偏移（飞高/贴边）。
            """
            if frame_s is None or det_s is None or "bbox" not in det_s:
                return 0.0, 960.0, 540.0
            fh_s, fw_s = frame_s.shape[:2]
            bx, by, bw, bh = det_s["bbox"]
            scx, scy = float(bx) + float(bw) * 0.5, float(by) + float(bh) * 0.5
            ea = max(1.0, 660.0 * (fw_s / 1920.0))
            eb = max(1.0, 395.0 * (fh_s / 1080.0))
            rn = math.hypot((scx - fw_s * 0.5) / ea, (scy - 555.0 * (fh_s / 1080.0)) / eb)
            return rn, scx, scy

        def _relock_sector_180(*, force_unlock_first: bool = False) -> dict[str, Any] | None:
            """意外脱锁/星甩出画面补救：先按需补按一次中键解除可能残留的远距/屏外锁死视角，再纯按鼠标相对位移在 180° 扇形内做 3×60° 扫查 + 轻按 W + 中键重锁。"""
            if _outside_fence():
                return None
            # 1) 仅在连续确认当前画面确实看不到八角星且无血条时，才按一次中键解除可能残留的屏外锁定，绝不误解当前可见目标！
            if force_unlock_first:
                f_u1 = _grab_world()
                d_u1 = _detect_combat_here(f_u1) if f_u1 is not None else None
                if d_u1 is not None and (d_u1.get("locked") or d_u1.get("in_combat")):
                    return d_u1
                _dispatch_mmb(task, screen_guard=world_guard)
                time.sleep(0.16)
            # 3) 3 次 60° 扇形扫查（最大覆盖 180°，不依赖原地不动的小地图箭头）
            step_degs = (60.0, -120.0, 180.0)
            for idx_s, deg in enumerate(step_degs):
                if not _alive() or _outside_fence():
                    return None
                if hasattr(task, "active_and_send_mouse_delta"):
                    dx_s = int(round(deg * max(5.0, px_per_deg)))
                    for _ in range(3):
                        task.active_and_send_mouse_delta(int(round(dx_s / 3.0)), 0, activate=False, steps=1, delay=0.015)
                        time.sleep(0.02)
                _tap_key(fwd_key, 0.08)
                time.sleep(0.06)
                _dispatch_mmb(task, screen_guard=world_guard)
                for wait_s in (0.14, 0.18):
                    time.sleep(wait_s)
                    f_rs = _grab_world()
                    if f_rs is not None:
                        _update_pose(f_rs)
                        d_rs = _detect_combat_here(f_rs)
                        if d_rs is not None and (d_rs.get("locked") or d_rs.get("in_combat")):
                            task.log_info(f"【意外脱锁重锁】第 {idx_s + 1}/3 次 60° 扇形扫查重新锁定成功")
                            return d_rs
            return None

        def _center_lockon_strafe(det_hint: dict[str, Any] | None = None, *, max_steps: int = 2, flow_forward: bool = True) -> dict[str, Any] | None:
            """锁定后一步到位大幅 A/D 侧移居中，去掉多次顿挫，侧移完立刻流畅接 W 往前修正。"""
            d_cur = det_hint
            steps_cap = min(max(1, max_steps), 2)
            moved_any = False
            for step_c in range(steps_cap):
                if not _alive() or _outside_fence():
                    break
                f_c = _grab_world()
                if f_c is None:
                    break
                _update_pose(f_c)
                if step_c > 0 or d_cur is None or "bbox" not in d_cur:
                    d_new = _detect_combat_here(f_c)
                    if d_new is not None and (d_new.get("locked") or d_new.get("in_combat")):
                        d_cur = d_new
                    elif step_c > 0:
                        break
                if d_cur is None or "bbox" not in d_cur:
                    break
                rn_c, scx_c, _ = _star_ellipse_norm(f_c, d_cur)
                fw_c = float(f_c.shape[1])
                ox_c = scx_c - fw_c * 0.5
                tol_px = fw_c * (0.085 if step_c == 0 else 0.07)
                if abs(ox_c) <= tol_px and rn_c <= 0.45:
                    break
                _stop_walking()
                off_ratio = abs(ox_c) / max(1.0, fw_c * 0.5)
                strafe_s = max(0.26, min(0.44, 0.22 + 0.48 * off_ratio))
                _tap_key("a" if ox_c < 0 else "d", strafe_s)
                moved_any = True
                time.sleep(0.02)
                if off_ratio <= 0.32:
                    break
            if moved_any and flow_forward and _alive() and not _outside_fence():
                _walk_forward(0.14)
            return d_cur

        def _approach_target(max_s: float = 4.2, *, locked: bool = True, allow_jump: bool = True) -> tuple[bool, bool, bool, bool]:
            """锁定后贴近：
            - 先用 A/D 横向走动让锁定点居中，再持续按 W 靠近；
            - 途中锁定点偏离中心 >7.5% 时立刻停 W 用 A/D 横向走动拉回居中；
            - 实时累计小地图箭头旋转角：单帧 >=26° 或连续累计旋转 >=55° 即判定已绕怪近身，立刻停 W 开打；
            - 血条总宽 >= CLOSE_HP_WIDTH_PX 也立刻停步；
            返回 (still_locked_or_combat, seen_hp, last_in_ellipse, close_by_spin)。
            """
            nonlocal cur_heading
            t_lim = time.perf_counter() + max_s
            prev_h = cur_heading
            cum_spin = 0.0
            last_spin_t = time.perf_counter()
            close_by_spin = False
            app_prog_pos = (cur_pos[0], cur_pos[1])
            app_prog_t = time.perf_counter()
            last_nudge_lmb_t = time.perf_counter()
            app_stalls = 0
            app_miss_streak = 0
            seen_hp_local = False
            last_in_ellipse_local = True
            still_locked_local = locked
            # 起步前先用 A/D 把锁定点横向居中，避免一按 W 就斜着绕圈
            _center_lockon_strafe(max_steps=2)
            _keep_walking()
            while _alive() and time.perf_counter() < t_lim:
                time.sleep(0.14)
                f_chk = _grab_world()
                if f_chk is None:
                    break
                _update_pose(f_chk)
                if _outside_fence(extra_m=8.0 if seen_hp_local else 3.5):
                    _stop_walking()
                    return False, seen_hp_local, last_in_ellipse_local, False
                now_a = time.perf_counter()
                # 累计小地图箭头旋转判定：只要箭头在持续旋转（累计 >=55° 或单步 >=26°），说明已贴近奇波开始绕圈，立刻停 W 开打！
                spin = abs(((cur_heading - prev_h + 180.0) % 360.0) - 180.0)
                prev_h = cur_heading
                if spin >= 5.0:
                    cum_spin += spin
                    last_spin_t = now_a
                elif (now_a - last_spin_t) >= 0.65:
                    cum_spin = 0.0
                if spin >= 26.0 or cum_spin >= 55.0:
                    close_by_spin = True
                    _stop_walking()
                    task.log_info(f"【贴近判定】小地图箭头持续旋转（单步 {spin:.0f}° / 累计 {cum_spin:.0f}°），判定已近身，停步平A开打")
                    break
                if math.hypot(cur_pos[0] - app_prog_pos[0], cur_pos[1] - app_prog_pos[1]) / units >= 0.8:
                    app_prog_pos = (cur_pos[0], cur_pos[1])
                    app_prog_t = now_a
                elif now_a - app_prog_t >= 0.90:
                    app_stalls += 1
                    app_prog_t = now_a
                    app_prog_pos = (cur_pos[0], cur_pos[1])
                    if app_stalls >= 2:
                        # 仅用 1m 2D 导航位图（已烘焙真实悬崖断层）复核前方 2.5m 内是否真撞不可走墙体
                        try:
                            from src.map.shiny_nav_2d import get_official_nav2d
                            nav2d_chk = get_official_nav2d(Path(__file__).resolve().parents[2], map_id)
                            if nav2d_chk is not None:
                                rad_h = math.radians(cur_heading)
                                probe_ok = True
                                for dm in (1.0, 2.0, 3.0):
                                    px_p = cur_pos[0] + math.cos(rad_h) * units * dm
                                    py_p = cur_pos[1] + math.sin(rad_h) * units * dm
                                    rr_p, cc_p = nav2d_chk.map_to_rc(px_p, py_p)
                                    if (not nav2d_chk.in_bounds_rc(rr_p, cc_p)) or int(nav2d_chk.grid[rr_p, cc_p]) < 2:
                                        probe_ok = False
                                        break
                                if not probe_ok:
                                    _stop_walking()
                                    _ensure_unlocked()
                                    task.log_info(f"[防卡建筑] 追怪连续卡顿且前方 3m 内为不可走墙体/悬崖，立即解锁放弃")
                                    return False, seen_hp_local, last_in_ellipse_local, False
                        except Exception:
                            pass
                    if app_stalls >= 3:
                        _stop_walking()
                        _ensure_unlocked()
                        task.log_info(f"[贴近绕障] 据点「{st['name']}」目标被地形阻挡不可达，解锁放弃")
                        return False, seen_hp_local, last_in_ellipse_local, False
                    skey_a = "a" if (app_stalls % 2 == 1) else "d"
                    if allow_jump:
                        _keep_walking(0.8)
                        _tap_key("space", 0.16)
                        time.sleep(0.08)
                    _stop_walking()
                    _tap_key(skey_a, 0.36)
                    _keep_walking(1.2)
                    continue
                d_chk = _detect_combat_here(f_chk)
                if d_chk is None or not (d_chk.get("locked") or d_chk.get("in_combat")):
                    # 未检测到目标时立刻停步，绝不按着 W 盲冲往围栏边缘跑；连续 3 帧看不到时先补 1-2 下平 A 试探（防怪贴脸绕出屏幕外）
                    _stop_walking()
                    app_miss_streak += 1
                    if app_miss_streak >= 3:
                        if still_locked_local and _alive() and not _outside_fence(extra_m=8.0 if seen_hp_local else 3.5):
                            for probe_idx in range(2):
                                _dispatch_lmb(task, screen_guard=world_guard)
                                time.sleep(0.18)
                                if not _alive() or _outside_fence(extra_m=8.0 if seen_hp_local else 3.5):
                                    break
                                f_probe = _grab_world()
                                if f_probe is not None:
                                    _update_pose(f_probe)
                                    d_probe = _detect_combat_here(f_probe)
                                    if d_probe is not None and d_probe.get("in_combat"):
                                        return True, True, last_in_ellipse_local, True
                        return False, seen_hp_local, last_in_ellipse_local, False
                    continue
                app_miss_streak = 0
                still_locked_local = bool(d_chk.get("locked") or d_chk.get("in_combat"))
                if d_chk.get("in_combat"):
                    seen_hp_local = True
                # 普通小怪按浮动血条总宽 >= CLOSE_HP_WIDTH_PX 判近身；
                # Boss 顶部固定血条恒为 ~620px，严禁用它直接判近身，改按距 Boss 坐标 <= 7.5m 或箭头绕怪旋转判近身
                if d_chk.get("is_boss"):
                    _, b_dist_m, _, _ = _boss_proximity_state()
                    if b_dist_m <= 7.5 and (now_a - (t_lim - max_s)) >= 0.45:
                        _stop_walking()
                        return True, seen_hp_local, last_in_ellipse_local, True
                elif int(d_chk.get("hp_total_width", 0) or 0) >= CLOSE_HP_WIDTH_PX:
                    _stop_walking()
                    return True, seen_hp_local, last_in_ellipse_local, True
                rn, scx, scy = _star_ellipse_norm(f_chk, d_chk)
                last_in_ellipse_local = (rn <= 1.0)
                fh_c, fw_c = f_chk.shape[:2]
                ox_c = scx - fw_c * 0.5
                if rn > 1.0:
                    # 极端偏移（飞高奇波或甩到屏幕边缘）：停 W 防继续绕圈，闭环 A/D 横向拉回居中 + 偏上方补跳 + 平 A
                    _stop_walking()
                    _center_lockon_strafe(d_chk, max_steps=3)
                    if allow_jump and scy < fh_c * 0.38:
                        _tap_key("space", 0.07)
                        time.sleep(0.05)
                    _dispatch_lmb(task, screen_guard=world_guard)
                    time.sleep(0.16)
                    _dispatch_lmb(task, screen_guard=world_guard)
                    last_nudge_lmb_t = now_a
                    continue
                if rn > 0.38 or abs(ox_c) > fw_c * 0.075:
                    # 锁定点偏离中心 >7.5% 时停 W，用 A/D 横向走动拉回居中后再续按 W（不再刚横移完就盲冲把偏移抵消）
                    _stop_walking()
                    _center_lockon_strafe(d_chk, max_steps=2)
                    _keep_walking(1.2)
                else:
                    _keep_walking(1.2)
                # W 多 A 少：持续奔跑每满 1.15s 才极短点 1 下平 A 尝试开怪，几乎不打断奔跑节奏
                if (not seen_hp_local) and (now_a - last_nudge_lmb_t) >= 1.15:
                    _stop_walking()
                    _dispatch_lmb(task, screen_guard=world_guard)
                    last_nudge_lmb_t = now_a
                    time.sleep(0.08)
                    _keep_walking(1.2)
            _stop_walking()
            # 跑到近身后，若仍未出红血条但保持锁定，先居中再平 A 1 下确认开怪（不再连点 3 下）
            if still_locked_local and not seen_hp_local and _alive() and not _outside_fence():
                _center_lockon_strafe(max_steps=2)
                _dispatch_lmb(task, screen_guard=world_guard)
                time.sleep(0.20)
                f_ag = _grab_world()
                if f_ag is not None:
                    _update_pose(f_ag)
                    d_ag = _detect_combat_here(f_ag)
                    if d_ag is not None and d_ag.get("in_combat"):
                        seen_hp_local = True
            return still_locked_local, seen_hp_local, last_in_ellipse_local, close_by_spin

        # 判断当前据点是否为 Boss 据点（供进圈锁定、死亡确认与跳过死后绕圈共享）
        station_boss_site = _resolve_station_boss_site(st, radius_override_m=r_m)

        def _confirm_boss_dead() -> tuple[str, dict[str, Any] | None]:
            """多重 Boss 死亡确认（防开大 UI 瞬隐与阵亡误判）：
            - 大招/过场导致技能 HUD 不可见时冻结计时，绝不误判死亡；
            - 若中途触发队伍阵亡，立刻返回 death_retry（绝不计入击杀）；
            - 消失前为末条低血（<=25%）需连续 1.6s 三无（无 Boss 血条/红点 + 无锁定星 + 无 COMBO）；
              否则需连续 3.0s 三无并面朝 Boss 中心补按 1 次中键复核无目标，才确认 Boss 已死亡。
            """
            from src.perception.combat_target import read_skill_readiness
            was_low_final = (
                int(boss_fight_state.get("bars", 1) or 1) <= 1
                and float(boss_fight_state.get("last_hp_ratio", 1.0)) <= 0.25
            )
            need_clear_s = 1.6 if was_low_final else 3.0
            clear_acc = 0.0
            t_start_cd = time.perf_counter()
            max_wait_s = need_clear_s + 3.8
            last_t_cd = t_start_cd
            while _alive() and (time.perf_counter() - t_start_cd) < max_wait_s:
                time.sleep(0.22)
                now_cd = time.perf_counter()
                dt_cd = max(0.0, now_cd - last_t_cd)
                last_t_cd = now_cd
                f_cd = _grab_world()
                if f_cd is None:
                    if _check_party_death(None, min_interval_s=0.8, allow_raw_revive_probe=True) == "death_retry":
                        return "death_retry", None
                    continue
                if _check_party_death(f_cd, min_interval_s=0.8, allow_raw_revive_probe=True) == "death_retry":
                    return "death_retry", None
                _update_pose(f_cd)
                # 大招演出/过场动画隐藏 HUD 时冻结死亡倒计时
                try:
                    if not bool(read_skill_readiness(f_cd).hud_visible):
                        continue
                except Exception:
                    pass
                d_cd = _detect_combat_here(f_cd, in_combat_already=True)
                if d_cd is not None and (d_cd.get("locked") or d_cd.get("in_combat")):
                    return "alive", d_cd
                c_cd = combo_tracker.observe(f_cd, now_cd)
                if c_cd.combo_active:
                    clear_acc = 0.0
                    continue
                clear_acc += dt_cd
                if clear_acc >= need_clear_s:
                    # 高血量突然消失时，再面朝 Boss 中心补按 1 次中键复核，防镜头遮挡/意外脱锁误判死亡
                    if (not was_low_final) and station_boss_site is not None:
                        d_re = _face_boss_and_lock(
                            (float(station_boss_site["x"]), float(station_boss_site["y"])),
                            max_attempts=1,
                            step_in_if_far=False,
                        )
                        if d_re is not None and (d_re.get("locked") or d_re.get("in_combat")):
                            return "alive", d_re
                    return "dead", None
            return "uncertain", None

        def _engage_locked_loop(init_det: dict[str, Any]) -> str:
            """锁定后一条龙（纯红血条作为进入战斗的唯一依据 + 远程拉怪角色 + 电子围栏越界硬拦截 + 首杀 10 分钟 CD）。"""
            nonlocal fights, zone_end, active_char, smart_char_entered_at, smart_mash_combo_idx, smart_mash_combo_unlock_at, er_interlock_until, hud_miss_streak
            fight_t0 = time.perf_counter()
            det_cur: dict[str, Any] | None = init_det
            melee_ok = False
            seen_hp_bar = bool(init_det.get("in_combat", False))
            was_boss_fight = bool(init_det.get("is_boss", False) or boss_fight_state.get("active", False))
            last_star_in_ellipse = True
            was_locked_any = bool(init_det.get("locked", False))
            no_hp_approach_tries = 0
            tried_ranged_pull = False
            switched_to_pull_next = False
            last_normal_relock_t = 0.0
            combo_tracker.reset()
            combat_ax, combat_ay = cur_pos[0], cur_pos[1]
            _set_combat_anchor(combat_ax, combat_ay, 20.0)
            try:
                while _alive() and time.perf_counter() < deadline and det_cur is not None:
                    if _outside_fence(extra_m=8.0 if seen_hp_bar else 3.5):
                        if was_locked_any:
                            _dispatch_mmb(task, screen_guard=world_guard)
                            time.sleep(0.14)
                        task.log_info(f"[围栏保护] 追怪超出电子围栏（R={r_m:.0f}m），中止索敌并解锁回巡逻环")
                        return "out_of_fence"
                    fights += 1
                    is_locked = bool(det_cur.get("locked", False))
                    in_combat = bool(det_cur.get("in_combat", False))
                    is_boss_tgt = bool(det_cur.get("is_boss", False))
                    if is_boss_tgt:
                        was_boss_fight = True
                    # Boss 固定血条一靠近就会显示，若未拿到锁定米字星，先主动面向 Boss 坐标中心完成中键锁定
                    if is_boss_tgt and not is_locked:
                        nb_e, _, _, _ = _boss_proximity_state()
                        b_xy_e = (float(nb_e["x"]), float(nb_e["y"])) if nb_e is not None else (cx, cy)
                        d_boss_lk = _face_boss_and_lock(b_xy_e, max_attempts=3, step_in_if_far=True)
                        if d_boss_lk is not None and d_boss_lk.get("locked"):
                            det_cur = d_boss_lk
                            is_locked = True
                            in_combat = bool(det_cur.get("in_combat", False))
                            is_boss_tgt = bool(det_cur.get("is_boss", False))
                            task.log_info(f"【Boss面向锁定】据点「{st['name']}」已面朝 Boss 并命中锁定米字星")
                    elif (not is_boss_tgt) and in_combat and (not is_locked) and (time.perf_counter() - last_normal_relock_t) >= 3.0:
                        # 普通奇波已有红血条但未锁定：先复检 1 帧确认并非短暂特效遮挡，避免中键开关把已锁目标误解锁
                        time.sleep(0.10)
                        f_nl = _grab_world()
                        d_nl = _detect_combat_here(f_nl, in_combat_already=True) if f_nl is not None else None
                        if d_nl is not None and d_nl.get("locked"):
                            det_cur = d_nl
                            is_locked = True
                            in_combat = bool(det_cur.get("in_combat", False)) or in_combat
                        elif d_nl is not None and d_nl.get("in_combat") and (not d_nl.get("is_boss")):
                            _dispatch_mmb(task, screen_guard=world_guard)
                            last_normal_relock_t = time.perf_counter()
                            time.sleep(0.10)
                            f_nl2 = _grab_world()
                            d_nl2 = _detect_combat_here(f_nl2, in_combat_already=True) if f_nl2 is not None else None
                            if d_nl2 is not None and (d_nl2.get("locked") or d_nl2.get("in_combat")):
                                det_cur = d_nl2
                                is_locked = bool(det_cur.get("locked", False))
                                in_combat = bool(det_cur.get("in_combat", False)) or in_combat
                            task.log_info(
                                f"【进战补锁】据点「{st['name']}」普通奇波有红血条但未锁定，已补按中键（锁定={'成功' if is_locked else '待续'}）"
                            )
                    if is_locked:
                        was_locked_any = True
                    if in_combat:
                        seen_hp_bar = True
                    # 刚锁定且未进战（无红血条）且未配置远程拉怪时：检查正前方朝向距软/硬围栏余量
                    # 若往前不到 4m 就要撞硬围栏或冲出软围栏，大概率锁中了隔壁据点/圈外的怪，直接放弃并保留巡逻进度
                    if is_locked and (not in_combat) and (not seen_hp_bar) and (not ranged_pull_char):
                        fwd_clear_m = _forward_fence_clearance_m(max_probe_m=5.0, soft_pad_m=2.0)
                        if fwd_clear_m < 4.0:
                            _stop_walking()
                            _ensure_unlocked()
                            task.log_info(
                                f"[防追圈外怪] 锁定朝向前方仅剩 {fwd_clear_m:.1f}m 即出围栏，跳过圈外目标继续本区巡逻"
                            )
                            return "edge_skip"
                    hp_w_pre = int(det_cur.get("hp_total_width", 0) or 0)
                    # 不再在刚锁定时用旧 2m nav_graph 沿小地图朝向 cur_heading 做预拒拉怪：
                    # 1) 刚锁定时小地图朝向尚未对准目标，易误扫身旁/身后障碍；
                    # 2) 旧 2m apnav 存在树冠/多层高度噪点，会在平地误报 0.0m~4.5m 墙体导致“锁了却不平A拉怪”。
                    # 真正被障碍挡住时，由后续远程拉怪 miss / 贴近阶段 app_stalls 实测判定脱困或放弃。
                    # 远程拉怪角色：只要配置了远程拉怪角色且目标尚未近身（未出红血条，或血条仍较远），强制切到远程位先用 A/D 居中再平 A 拉怪
                    if ranged_pull_char and (not tried_ranged_pull) and ((not in_combat) or (0 < hp_w_pre < CLOSE_HP_WIDTH_PX)):
                        tried_ranged_pull = True
                        _stop_walking()
                        time.sleep(0.10)
                        # 不信任缓存且防刹步/后摇吞键：间隔 0.12s 连发 2 次切人键（已在目标位时再按无副作用）
                        _tap_key(ranged_pull_char, 0.10)
                        time.sleep(0.12)
                        _tap_key(ranged_pull_char, 0.10)
                        active_char = ranged_pull_char
                        smart_char_entered_at = time.perf_counter()
                        time.sleep(0.22)
                        _set_farm_state(f"{st['name']} · {ranged_pull_char}号位远程拉怪")
                        dist_edge_m = math.hypot(cur_pos[0] - cx, cur_pos[1] - cy) / units
                        fwd_clear_rp = _forward_fence_clearance_m(max_probe_m=5.0, soft_pad_m=2.0)
                        no_step_forward = fwd_clear_rp < 4.0
                        near_fence_edge = (dist_edge_m >= (r_m * 0.78)) or no_step_forward
                        EDGE_FACE_HP_PX = 82
                        if no_step_forward:
                            task.log_info(f"【原地试探拉怪】锁定朝向前方仅剩 {fwd_clear_rp:.1f}m 即出围栏，仅原地平A试探不迈步防追圈外怪")
                        elif near_fence_edge:
                            task.log_info(f"【边缘试探拉怪】当前距中心 {dist_edge_m:.1f}m（≥78% 围栏半径），仅做 1 次试探拉怪防追圈外怪")
                        else:
                            task.log_info(f"【梯度远程拉怪】已切至 {ranged_pull_char}号位（A1标准步 → A2加长步 → A3标准步）")
                        det_cur = _center_lockon_strafe(det_cur, max_steps=1, flow_forward=not no_step_forward) or det_cur
                        rp_miss = 0
                        max_beats = 2 if near_fence_edge else 4
                        edge_tiny_hp = False
                        for rp_beat in range(max_beats):
                            if not _alive():
                                break
                            _dispatch_lmb(task, screen_guard=world_guard)
                            time.sleep(0.24)
                            f_rp = _grab_world()
                            if f_rp is None:
                                break
                            _update_pose(f_rp)
                            if _outside_fence(extra_m=8.0 if seen_hp_bar else 3.5):
                                _ensure_unlocked()
                                task.log_info(f"[围栏保护] 远程拉怪时超出电子围栏（R={r_m:.0f}m），解锁回巡逻环")
                                return "out_of_fence"
                            d_rp = _detect_combat_here(f_rp)
                            if d_rp is not None and d_rp.get("in_combat"):
                                rp_hp_w = int(d_rp.get("hp_total_width", 0) or 0)
                                if near_fence_edge and 0 < rp_hp_w < EDGE_FACE_HP_PX:
                                    edge_tiny_hp = True
                                    task.log_info(f"【边缘防追圈外】血条过小（{rp_hp_w}px < {EDGE_FACE_HP_PX}px），判定目标在圈外，取消锁定退回环线")
                                    break
                                det_cur = d_rp
                                in_combat = True
                                seen_hp_bar = True
                                # 只有整体血条总宽 >= CLOSE_HP_WIDTH_PX 才算已近身；整体偏小时切主C后先靠近再输出
                                melee_ok = (rp_hp_w >= CLOSE_HP_WIDTH_PX)
                                no_hp_approach_tries = 0
                                if ranged_pull_next_char:
                                    _tap_key(ranged_pull_next_char, 0.10)
                                    time.sleep(0.10)
                                    _tap_key(ranged_pull_next_char, 0.10)
                                    active_char = ranged_pull_next_char
                                    switched_to_pull_next = True
                                    smart_char_entered_at = time.perf_counter()
                                    smart_mash_combo_idx = 0
                                    time.sleep(0.18)
                                    task.log_info(f"【远程拉怪】{ranged_pull_char}号位命中并出现红血条（{rp_hp_w}px），切换至 {ranged_pull_next_char}号位开打")
                                else:
                                    task.log_info(f"【远程拉怪】{ranged_pull_char}号位命中并出现红血条，直接进入正常输出")
                                break
                            if d_rp is None or not d_rp.get("locked"):
                                rp_miss += 1
                                if rp_miss >= 2:
                                    break
                            else:
                                rp_miss = 0
                                det_cur = d_rp
                            if (not no_step_forward) and rp_beat < (max_beats - 1) and _alive() and not _outside_fence(extra_m=8.0 if seen_hp_bar else 3.5):
                                step_segs = (0.48, 0.48, 0.48) if ((not near_fence_edge) and rp_beat == 1) else (0.44, 0.42)
                                hit_during_step = False
                                for seg_i, seg_s in enumerate(step_segs):
                                    if not _alive() or _outside_fence(extra_m=8.0 if seen_hp_bar else 3.5):
                                        break
                                    if _forward_fence_clearance_m(max_probe_m=3.5, soft_pad_m=2.0) < 2.2:
                                        no_step_forward = True
                                        near_fence_edge = True
                                        break
                                    _walk_forward(seg_s)
                                    if seg_i < len(step_segs) - 1:
                                        f_rpm = _grab_world()
                                        if f_rpm is not None:
                                            _update_pose(f_rpm)
                                            if _outside_fence(extra_m=8.0 if seen_hp_bar else 3.5):
                                                _ensure_unlocked()
                                                task.log_info(f"[围栏保护] 远程拉怪迈步超出电子围栏（R={r_m:.0f}m），解锁回巡逻环")
                                                return "out_of_fence"
                                            d_rpm = _detect_combat_here(f_rpm)
                                            if d_rpm is not None and d_rpm.get("in_combat"):
                                                rpm_hp_w = int(d_rpm.get("hp_total_width", 0) or 0)
                                                if near_fence_edge and 0 < rpm_hp_w < EDGE_FACE_HP_PX:
                                                    edge_tiny_hp = True
                                                    hit_during_step = True
                                                    break
                                                det_cur = d_rpm
                                                in_combat = True
                                                seen_hp_bar = True
                                                melee_ok = (rpm_hp_w >= CLOSE_HP_WIDTH_PX)
                                                no_hp_approach_tries = 0
                                                if ranged_pull_next_char:
                                                    _tap_key(ranged_pull_next_char, 0.10)
                                                    time.sleep(0.10)
                                                    _tap_key(ranged_pull_next_char, 0.10)
                                                    active_char = ranged_pull_next_char
                                                    switched_to_pull_next = True
                                                    smart_char_entered_at = time.perf_counter()
                                                    smart_mash_combo_idx = 0
                                                    time.sleep(0.18)
                                                    task.log_info(f"【远程拉怪】{ranged_pull_char}号位命中并出现红血条（{rpm_hp_w}px），切换至 {ranged_pull_next_char}号位开打")
                                                hit_during_step = True
                                                break
                                if hit_during_step:
                                    break
                        if near_fence_edge and (not in_combat or edge_tiny_hp):
                            _stop_walking()
                            _ensure_unlocked()
                            if _alive():
                                _tap_key("s", 0.45)
                            task.log_info(f"【边缘防追圈外】据点「{st['name']}」边缘试探未命中近身怪，已解锁后退并续跑原环线（保留已扫角度）")
                            return "edge_skip"
                    # 若已走完远程梯度拉怪仍未打出红血条，说明目标太远或被地形阻挡：直接解锁放弃，绝不对着空气硬冲
                    if tried_ranged_pull and not in_combat:
                        _ensure_unlocked()
                        task.log_info(f"【拉怪放弃】据点「{st['name']}」远程梯度拉怪未打出红血条，解锁继续绕圈")
                        return "abandoned"
                    hp_w = int(det_cur.get("hp_total_width", 0) or 0)
                    if is_boss_tgt:
                        _, b_dist_now, _, _ = _boss_proximity_state()
                        need_approach = (not melee_ok) and (b_dist_now > 9.0)
                    else:
                        need_approach = (not in_combat) or (hp_w > 0 and hp_w < CLOSE_HP_WIDTH_PX and not melee_ok)
                    if need_approach:
                        _set_farm_state(f"{st['name']} · 贴近锁定目标")
                        reached, app_hp, app_in_ell, _ = _approach_target(3.6 if not in_combat else 2.2, locked=is_locked)
                        if app_hp:
                            in_combat = True
                            seen_hp_bar = True
                        last_star_in_ellipse = app_in_ell
                        if _outside_fence(extra_m=8.0 if seen_hp_bar else 3.5):
                            _ensure_unlocked()
                            task.log_info(f"[围栏保护] 靠近目标时超出电子围栏（R={r_m:.0f}m），中止索敌并解锁回巡逻环")
                            return "out_of_fence"
                        if not reached:
                            melee_ok = False
                            no_hp_approach_tries = 0
                            tried_ranged_pull = False
                            det_cur = _relock_sector_180(force_unlock_first=False)
                            was_locked_any = bool(det_cur and det_cur.get("locked"))
                            seen_hp_bar = bool(det_cur and det_cur.get("in_combat"))
                            continue
                        if not in_combat:
                            # 仅允许 1 次贴近确认；未配远程拉怪且贴近仍无红血条时直接解锁放弃，绝不对空气开打
                            _ensure_unlocked()
                            task.log_info(f"【贴近放弃】据点「{st['name']}」贴近后仍未出红血条，解锁继续绕圈")
                            return "abandoned"
                        no_hp_approach_tries = 0
                        melee_ok = True
                    elif (not is_boss_tgt) and hp_w >= CLOSE_HP_WIDTH_PX:
                        melee_ok = True
                    elif is_boss_tgt:
                        melee_ok = True
                    # 严格进战闸门：只有真正打出红血条才切主C进大轴，绝不凭箭头旋转对着空气输出
                    if not in_combat:
                        continue
                    # 无论是远程4发命中还是贴近后打出的红血条，进战首拍统一按「拉怪后优先切」切到目标位并重置站场计时
                    if ranged_pull_next_char and not switched_to_pull_next:
                        switched_to_pull_next = True
                        if active_char != ranged_pull_next_char:
                            _tap_key(ranged_pull_next_char, 0.08)
                            active_char = ranged_pull_next_char
                            time.sleep(0.20)
                            task.log_info(f"【拉怪切人】已打出红血条，优先切换至 {ranged_pull_next_char}号位开打")
                        smart_char_entered_at = time.perf_counter()
                        smart_mash_combo_idx = 0
                        smart_mash_combo_unlock_at = 0.0
                        er_interlock_until = 0.0
                        hud_miss_streak = 0
                        skill_ready_since.clear()
                    _stop_walking()
                    _set_farm_state(f"{st['name']} · 打轴输出（已遇敌 {fights}）")
                    _run_rotation_cycle(
                        on_far=lambda lk: _approach_target(1.6, locked=lk, allow_jump=False)[0],
                        min_hp_width=60,
                        is_out_of_fence=lambda: _outside_fence(extra_m=8.0),
                    )
                    if shiny_triggered_flag:
                        return "shiny_stop"
                    if death_retry_triggered:
                        return "death_retry"
                    f_post = _grab_world()
                    if f_post is None:
                        if _check_party_death(None, allow_raw_revive_probe=True) == "death_retry":
                            return "death_retry"
                    if f_post is not None:
                        if _check_party_death(f_post, allow_raw_revive_probe=True) == "death_retry":
                            return "death_retry"
                        _update_pose(f_post)
                        if _outside_fence(extra_m=8.0 if seen_hp_bar else 3.5):
                            _ensure_unlocked()
                            task.log_info(f"[围栏保护] 战斗移出电子围栏（R={r_m:.0f}m），解锁并回巡逻环继续绕圈")
                            return "out_of_fence"
                        drift_m = math.hypot(cur_pos[0] - combat_ax, cur_pos[1] - combat_ay) / units
                        if drift_m > 20.0:
                            _clear_combat_anchor()
                            task.log_info(f"[战斗20m范围] 已远离原战斗点 {drift_m:.1f}m，触发 CNN 刷闪扫描…")
                            if _cnn_scan_burst(3):
                                return "shiny_stop"
                            combat_ax, combat_ay = cur_pos[0], cur_pos[1]
                            _set_combat_anchor(combat_ax, combat_ay, 20.0)
                        d_post = _detect_combat_here(f_post, in_combat_already=seen_hp_bar)
                        if d_post is not None and (d_post.get("locked") or d_post.get("in_combat")):
                            rn_p, _, _ = _star_ellipse_norm(f_post, d_post)
                            last_star_in_ellipse = (rn_p <= 1.0)
                            if d_post.get("in_combat"):
                                seen_hp_bar = True
                            else:
                                # 刚击杀完一只怪，游戏自动锁定下一只较远奇波（仅有八角星无红血条）：重置进战与拉怪标记，先拉怪/靠近出红血条再打
                                if seen_hp_bar:
                                    _record_zone_kill(st)
                                    if _check_shiny_stop(f_post):
                                        return "shiny_stop"
                                seen_hp_bar = False
                                melee_ok = False
                                no_hp_approach_tries = 0
                                tried_ranged_pull = False
                                switched_to_pull_next = False
                            det_cur = d_post
                            continue
                        # 若右侧 COMBO 仍在：说明附近仇恨未清（目标可能残血被遮挡或飞出镜头），绝不提前判脱战，直接旋转视角+中键重锁找回
                        combo_post = combo_tracker.observe(f_post)
                        if combo_post.combo_active:
                            task.log_info(f"[COMBO维持] 据点「{st['name']}」右侧 COMBO 仍在（仇恨未清），原地旋转视角重锁找回目标继续补刀")
                            melee_ok = False
                            tried_ranged_pull = False
                            det_cur = _relock_sector_180(force_unlock_first=False)
                            if det_cur is None and _alive():
                                _tap_key("a", 0.28)
                                det_cur = _try_mmb_lock(attempts=2)
                            was_locked_any = bool(det_cur and det_cur.get("locked"))
                            seen_hp_bar = bool(det_cur and det_cur.get("in_combat")) or seen_hp_bar
                            continue
                        # COMBO 已消失：区分「正常击杀（曾出红血条且星在椭圆内消失）」与「意外脱锁/屏外失锁」
                        if seen_hp_bar and last_star_in_ellipse:
                            # Boss 据点专属：走多重死亡确认（防开大 UI 瞬隐误判），确认死亡后立刻结束本节点不绕圈
                            if was_boss_fight and station_boss_site is not None:
                                b_verdict, b_det = _confirm_boss_dead()
                                if b_verdict == "death_retry":
                                    return "death_retry"
                                if b_verdict == "alive" and b_det is not None:
                                    det_cur = b_det
                                    was_locked_any = bool(b_det.get("locked"))
                                    seen_hp_bar = bool(b_det.get("in_combat")) or seen_hp_bar
                                    continue
                                if b_verdict == "dead":
                                    bname_k = boss_fight_state.get("name") or str(station_boss_site.get("name") or st["name"])
                                    _reset_boss_fight_state()
                                    task.log_info(f"【Boss击杀确认】「{bname_k}」已确认死亡，跳过剩余巡逻环绕圈")
                                    if _check_shiny_stop(f_post):
                                        return "shiny_stop"
                                    return "boss_killed"
                                # uncertain（例如大招/遮挡导致未确认死活）：绝不误记击杀或启动 6 分钟冷却，直接面向 Boss 重锁复核
                                melee_ok = False
                                tried_ranged_pull = False
                                det_cur = _face_boss_and_lock(
                                    (float(station_boss_site["x"]), float(station_boss_site["y"])),
                                    max_attempts=2,
                                    step_in_if_far=False,
                                )
                                was_locked_any = bool(det_cur and det_cur.get("locked"))
                                seen_hp_bar = bool(det_cur and det_cur.get("in_combat")) or seen_hp_bar
                                continue
                            _record_zone_kill(st)
                            if _check_shiny_stop(f_post):
                                return "shiny_stop"
                            seen_hp_bar = False
                            was_locked_any = False
                            melee_ok = False
                            tried_ranged_pull = False
                            switched_to_pull_next = False
                            det_cur = _try_mmb_lock(attempts=3)
                            if det_cur is not None:
                                was_locked_any = bool(det_cur.get("locked"))
                                seen_hp_bar = bool(det_cur.get("in_combat"))
                                task.log_info(f"【中键续锁】据点「{st['name']}」锁定下一只奇波，继续拉怪靠近开打")
                            continue
                        # 意外脱锁或星在椭圆外消失：先不盲按中键解锁（防止中键开关把仍在锁定的目标关掉），直接 180° 扇形重锁
                        melee_ok = False
                        tried_ranged_pull = False
                        det_cur = _relock_sector_180(force_unlock_first=False)
                        was_locked_any = bool(det_cur and det_cur.get("locked"))
                        seen_hp_bar = bool(det_cur and det_cur.get("in_combat"))
                        continue
                    if time.perf_counter() >= zone_end:
                        return "cleared"
                    melee_ok = False
                    tried_ranged_pull = False
                    det_cur = _try_mmb_lock(attempts=3)
                return "cleared"
            finally:
                _clear_combat_anchor()
                # 战斗结束后补回战斗耗时，且保证至少留足 25s 完成一圈干净的 60% 环线复查
                now_fin = time.perf_counter()
                zone_end = min(deadline, max(zone_end + (now_fin - fight_t0), now_fin + 25.0))

        def _return_to_fence_center(reason: str) -> str:
            _stop_walking()
            _ensure_unlocked()
            _set_farm_state(f"{st['name']} · 越界回巡逻环")
            ret_x, ret_y = _pick_safe_return_xy()
            task.log_info(f"【电子围栏回退】{reason}，先返回据点「{st['name']}」巡逻环安全点再重新绕圈索敌")
            mv_back = _walk_to(ret_x, ret_y, arrive_m=min(4.0, max(2.5, r_m * 0.18)), timeout_s=18.0, allow_sprint=False)
            if mv_back in ("shiny_stop", "route_failed", "death_retry"):
                return mv_back
            return "ok"

        task.log_info(f"进入电子围栏据点「{st['name']}」（R={r_m:.0f}m），开始绕外圈 + 中键索敌")
        mmb_abandon_until = 0.0
        edge_skip_until = 0.0
        if station_boss_site is not None:
            d0 = _face_boss_and_lock(
                (float(station_boss_site["x"]), float(station_boss_site["y"])),
                max_attempts=3,
                step_in_if_far=True,
            )
        else:
            # 进圈先按一次中键，脚边有怪直接开打（越界则立刻回中心）
            d0 = _try_mmb_lock(attempts=1)
        if d0 is not None:
            task.log_info(f"【中键索敌】据点「{st['name']}」命中锁定米字星，贴近开打")
            res_e0 = _engage_locked_loop(d0)
            if res_e0 in ("shiny_stop", "death_retry", "boss_killed"):
                return res_e0
            if res_e0 == "out_of_fence":
                ret_e0 = _return_to_fence_center("进圈首战超出电子围栏")
                if ret_e0 in ("shiny_stop", "route_failed", "death_retry"):
                    return ret_e0
            elif res_e0 == "edge_skip":
                now_es0 = time.perf_counter()
                edge_skip_until = now_es0 + 3.0
                mmb_abandon_until = now_es0 + 3.0
            elif res_e0 == "abandoned":
                mmb_abandon_until = time.perf_counter() + 4.0

        prog_pos = (cur_pos[0], cur_pos[1])
        prog_t = time.perf_counter()
        unstuck_side = 0
        w_pulse_on_since = 0.0
        in_ring_pulse_pause = False

        def _reset_after_combat(res_code: str) -> None:
            nonlocal clean_pts_done, merged_on_ring, ring_i, prog_pos, prog_t, last_mmb_probe_t, mmb_abandon_until, edge_skip_until, w_pulse_on_since, in_ring_pulse_pause
            now_rc = time.perf_counter()
            prog_pos = (cur_pos[0], cur_pos[1])
            prog_t = now_rc
            last_mmb_probe_t = now_rc
            w_pulse_on_since = 0.0
            in_ring_pulse_pause = False
            if res_code == "edge_skip":
                edge_skip_until = now_rc + 3.0
                mmb_abandon_until = now_rc + 3.0
                async_perc.invalidate()
                return
            clean_pts_done = 0
            merged_on_ring = False
            setattr(_farm_inside_zone, "_cw_swept_deg", 0.0)
            setattr(_farm_inside_zone, "_poly_swept_u", 0.0)
            setattr(_farm_inside_zone, "_poly_prev_s", None)
            ring_i = _pick_smooth_ring_index()
            if res_code == "abandoned":
                mmb_abandon_until = now_rc + 4.0
            async_perc.invalidate()

        try:
            eff_target_clean_pts = max(1, target_clean_pts)
            last_zone_shiny_t = 0.0
            last_zone_combat_t = 0.0
            last_zone_tick_t = 0.0
            last_zone_perf_log_t = 0.0
            async_perc.invalidate()
            while _alive() and time.perf_counter() < zone_end and clean_pts_done < eff_target_clean_pts:
                now = time.perf_counter()
                tick_dt_ms = (now - last_zone_tick_t) * 1000.0 if last_zone_tick_t > 0.0 else 0.0
                last_zone_tick_t = now
                t_grab0 = time.perf_counter()
                frame = _grab_world()
                grab_ms = (time.perf_counter() - t_grab0) * 1000.0
                if frame is None:
                    _stop_walking()
                    w_pulse_on_since = 0.0
                    in_ring_pulse_pause = False
                    if _check_party_death(None, min_interval_s=1.2, allow_raw_revive_probe=True) == "death_retry":
                        return "death_retry"
                    time.sleep(0.12)
                    continue
                _ensure_dismounted(task, flight, frame)
                _update_pose(frame)
                _maybe_switch_refresh_35m()
                if _check_party_death(frame, min_interval_s=1.0, allow_raw_revive_probe=True) == "death_retry":
                    _stop_walking()
                    return "death_retry"
                sh_stop_z, has_cb_z, det_now = async_perc.poll()
                if sh_stop_z:
                    return "shiny_stop"
                want_sh_z = (purpose == "shiny" and stop_on_shiny and (now - last_zone_shiny_t) >= 0.20)
                want_cb_z = (now - last_zone_combat_t) >= 0.18
                if want_sh_z or want_cb_z:
                    if async_perc.submit(frame, want_shiny=want_sh_z, want_combat=want_cb_z):
                        if want_sh_z:
                            last_zone_shiny_t = now
                        if want_cb_z:
                            last_zone_combat_t = now

                # 严格电子围栏边界：硬围栏 0 容差禁入，软围栏留 2.5m 绕圈防抖缓冲
                if _outside_fence(extra_m=2.5):
                    ret_out = _return_to_fence_center("绕圈偏离超出电子围栏")
                    if ret_out in ("shiny_stop", "route_failed", "death_retry"):
                        return ret_out
                    _reset_after_combat("out_of_fence")
                    continue

                # 定时切人刷新（仅当开启切人扫描且配置了额外刷新间隔时触发）
                if scan_switch_enabled and refresh_interval_s > 0 and (now - last_refresh) >= refresh_interval_s:
                    rk = refresh_keys[refresh_pos % len(refresh_keys)]
                    refresh_pos += 1
                    last_refresh = now
                    _tap_key(rk, 0.05)
                    continue

                # 仅在已有真实红血条进战且不在边缘放弃 3s CD 内时自动切战斗；巡逻期间由后台单槽线程异步索敌，进战后切回同步闭环
                if not has_cb_z:
                    det_now = None
                if now >= edge_skip_until and det_now is not None and det_now.get("in_combat"):
                    async_perc.invalidate()
                    res_e = _engage_locked_loop(det_now)
                    if res_e in ("shiny_stop", "death_retry", "boss_killed"):
                        return res_e
                    if res_e == "out_of_fence":
                        ret_c1 = _return_to_fence_center("战斗追击超出电子围栏")
                        if ret_c1 in ("shiny_stop", "route_failed", "death_retry"):
                            return ret_c1
                    _reset_after_combat(res_e)
                    continue

                # 若处于放弃冷却期却仍残留锁定星：立刻停步解锁，绝不带锁按 W 绕怪转圈
                if now < mmb_abandon_until and det_now is not None and det_now.get("locked"):
                    _stop_walking()
                    _ensure_unlocked()
                    continue
                # 若当前帧已检测到锁定八角星：先复检 1 帧确认不是单帧误报，确认后直接拉怪/贴近开打，绝不再按中键开关把它解锁！
                if now >= mmb_abandon_until and det_now is not None and det_now.get("locked"):
                    time.sleep(0.14)
                    f_lk = _grab_world()
                    d_lk = _detect_combat_here(f_lk) if f_lk is not None else None
                    if d_lk is not None and (d_lk.get("locked") or d_lk.get("in_combat")):
                        task.log_info(f"【持续锁定】据点「{st['name']}」检测到已锁定目标，直接拉怪贴近（不重复按中键）")
                        res_e = _engage_locked_loop(d_lk)
                        if res_e in ("shiny_stop", "death_retry", "boss_killed"):
                            return res_e
                        if res_e == "out_of_fence":
                            ret_c2 = _return_to_fence_center("持续锁定追击超出电子围栏")
                            if ret_c2 in ("shiny_stop", "route_failed", "death_retry"):
                                return ret_c2
                        _reset_after_combat(res_e)
                        continue

                # 边沿环线全速奔跑边按中键索敌（不停 W 急刹，跑动中直接触发中键；锁中后由下一拍/即时检测停步进战）
                if now >= mmb_abandon_until and now - last_mmb_probe_t >= 1.35:
                    last_mmb_probe_t = now
                    _dispatch_mmb(task, screen_guard=world_guard)
                    time.sleep(0.06)
                    f_probe = _grab_world()
                    if f_probe is not None:
                        _update_pose(f_probe)
                        cand = _detect_combat_here(f_probe)
                        if cand is not None and (cand.get("in_combat") or cand.get("locked")):
                            _stop_walking()
                            task.log_info(f"【中键索敌】据点「{st['name']}」绕圈中锁中目标，贴近开打")
                            res_e = _engage_locked_loop(cand)
                            if res_e in ("shiny_stop", "death_retry", "boss_killed"):
                                return res_e
                            if res_e == "out_of_fence":
                                ret_c3 = _return_to_fence_center("中键索敌追击超出电子围栏")
                                if ret_c3 in ("shiny_stop", "route_failed", "death_retry"):
                                    return ret_c3
                            _reset_after_combat(res_e)
                            continue

                # 防盲走保护：绕圈期间若视觉定位超过 1.8s 未刷新，立刻停步原地重定位，绝不按着 W 一路跑出围栏
                if localizer is not None and (now - last_fix_ok_t) >= 1.8:
                    _stop_walking()
                    w_pulse_on_since = 0.0
                    in_ring_pulse_pause = False
                    if now - last_blind_log_t >= 3.0:
                        last_blind_log_t = now
                        task.log_info("[定位保护] 绕圈时视觉定位短暂失锁，停步原地重定位（禁止盲走出圈）")
                    time.sleep(0.18)
                    continue

                # 仅在确实处于前走状态（含短暂 W 脉冲松键间隙）时才累计卡障计时，彻底杜绝原地转向/停步触发“反复跳跃微移”死循环
                moved_prog_m = math.hypot(cur_pos[0] - prog_pos[0], cur_pos[1] - prog_pos[1]) / units
                if moved_prog_m >= 0.9:
                    prog_pos = (cur_pos[0], cur_pos[1])
                    prog_t = now
                    setattr(_farm_inside_zone, "_ring_stalls", 0)
                    setattr(_farm_inside_zone, "_zone_pit_stalls", 0)
                    setattr(_farm_inside_zone, "_zone_pit_escapes", 0)
                elif (not is_walking) and (not in_ring_pulse_pause):
                    prog_pos = (cur_pos[0], cur_pos[1])
                    prog_t = now
                elif now - prog_t >= 1.65:
                    prog_t = now
                    prog_pos = (cur_pos[0], cur_pos[1])
                    ring_stalls = int(getattr(_farm_inside_zone, "_ring_stalls", 0)) + 1
                    zone_pit_stalls = int(getattr(_farm_inside_zone, "_zone_pit_stalls", 0)) + 1
                    setattr(_farm_inside_zone, "_ring_stalls", ring_stalls)
                    setattr(_farm_inside_zone, "_zone_pit_stalls", zone_pit_stalls)
                    w_pulse_on_since = 0.0
                    in_ring_pulse_pause = False
                    # 圈内连续掉坑/卡死升级链：常规脱困 -> 巡航同款起飞脱困(最多2次) -> A*绕障回安全环点 -> route_failed(传回起点)
                    if zone_pit_stalls >= 3:
                        zone_pit_escapes = int(getattr(_farm_inside_zone, "_zone_pit_escapes", 0))
                        ret_x_z, ret_y_z = _pick_safe_return_xy()
                        if zone_pit_escapes < 2:
                            zone_pit_escapes += 1
                            setattr(_farm_inside_zone, "_zone_pit_escapes", zone_pit_escapes)
                            esc_z = _pit_takeoff_escape((ret_x_z, ret_y_z), attempt_num=zone_pit_escapes, max_attempts=2)
                            if esc_z == "shiny_stop":
                                return "shiny_stop"
                            if esc_z == "stopped":
                                return "stopped"
                            prog_pos = (cur_pos[0], cur_pos[1])
                            prog_t = time.perf_counter()
                            continue
                        task.log_info(f"[圈内掉坑升级A*] 据点「{st['name']}」起飞脱困 2 次仍受阻，切换 A* 绕障返回安全点")
                        mv_z_ast = _walk_to(ret_x_z, ret_y_z, arrive_m=min(4.0, max(2.5, r_m * 0.18)), timeout_s=18.0, allow_sprint=False, use_astar=True)
                        if mv_z_ast in ("shiny_stop", "route_failed", "stopped"):
                            return mv_z_ast
                        setattr(_farm_inside_zone, "_zone_pit_stalls", 0)
                        setattr(_farm_inside_zone, "_zone_pit_escapes", 0)
                        prog_pos = (cur_pos[0], cur_pos[1])
                        prog_t = time.perf_counter()
                        continue
                    if ring_stalls >= 2:
                        ring_i = (ring_i + 1) % len(ring_pts)
                        if merged_on_ring:
                            clean_pts_done += 1
                        setattr(_farm_inside_zone, "_ring_stalls", 0)
                        _farm_inside_zone._ring_pt_i = ring_i
                        _farm_inside_zone._ring_pt_t0 = now
                        task.log_info(f"[环线绕障] 当前环点被障碍阻挡，顺时针切往下一环点 {ring_i + 1}/{len(ring_pts)}")
                        _keep_walking(0.8)
                        _tap_key("space", 0.16)
                        time.sleep(0.10)
                        continue
                    skey = "a" if (unstuck_side % 2 == 0) else "d"
                    unstuck_side += 1
                    _keep_walking(1.2)
                    _tap_key("space", 0.14)
                    time.sleep(0.20)
                    _tap_key("space", 0.14)
                    time.sleep(0.18)
                    _stop_walking()
                    _tap_key(skey, 0.50)
                    _walk_forward(0.45)
                    prog_t = time.perf_counter()
                    continue

                if use_poly_ring and ring_perim_u > 1e-3:
                    # 真正沿用户保存的多边形巡逻环折线（ring_pts）做 Pure Pursuit 连续前瞻追踪，绝不画正圆撞硬围栏
                    s_now, dist_ring_u, seg_now = _ring_project(cur_pos[0], cur_pos[1])
                    dist_ring_m = dist_ring_u / units
                    if not merged_on_ring:
                        if dist_ring_m <= max(4.0, min(6.0, r_m * 0.22)):
                            merged_on_ring = True
                            clean_pts_done = 0
                            setattr(_farm_inside_zone, "_poly_swept_u", 0.0)
                            setattr(_farm_inside_zone, "_poly_prev_s", s_now)
                            setattr(_farm_inside_zone, "_ring_stalls", 0)
                            task.log_info(f"[环线并轨] 已平滑并入多边形巡逻环（{len(ring_pts)} 顶点 · 周长 {ring_perim_u / units:.0f}m），开始贴环巡逻")
                        else:
                            # 未上环时向最近投影点沿环前方 3.5m 平滑切入
                            gx, gy = _ring_point_at_s(s_now + 3.5 * units)
                            _set_farm_state(f"{st['name']} · 平滑并轨巡逻环（距环线 {dist_ring_m:.0f}m）")
                    if merged_on_ring:
                        prev_s = getattr(_farm_inside_zone, "_poly_prev_s", None)
                        if prev_s is None:
                            prev_s = s_now
                        step_u = (s_now - float(prev_s)) % ring_perim_u
                        # 限制单帧最大正向推进 <=16m，防定位抖动或跨边跳变虚增进度
                        if 0.0 < step_u <= min(ring_perim_u * 0.45, 16.0 * units):
                            poly_swept_u = float(getattr(_farm_inside_zone, "_poly_swept_u", 0.0)) + step_u
                            setattr(_farm_inside_zone, "_poly_swept_u", poly_swept_u)
                            setattr(_farm_inside_zone, "_poly_prev_s", s_now)
                        else:
                            poly_swept_u = float(getattr(_farm_inside_zone, "_poly_swept_u", 0.0))
                            if step_u > ring_perim_u * 0.55 and (ring_perim_u - step_u) <= 3.5 * units:
                                # 轻微倒退不更新 prev_s，保持进度单调
                                pass
                            else:
                                setattr(_farm_inside_zone, "_poly_prev_s", s_now)
                        target_perim_u = ring_perim_u * max(1, patrol_repeats) * 0.92
                        frac_done = min(1.0, poly_swept_u / max(1e-3, target_perim_u))
                        clean_pts_done = min(eff_target_clean_pts, int(frac_done * eff_target_clean_pts))
                        if poly_swept_u >= target_perim_u:
                            clean_pts_done = eff_target_clean_pts
                            continue
                        _set_farm_state(
                            f"{st['name']} · 贴环巡逻 {min(eff_target_clean_pts, clean_pts_done + 1)}/{eff_target_clean_pts}（{int(frac_done * 100)}% · 距环 {dist_ring_m:.1f}m）"
                        )
                        base_la = max(2.4, min(3.8, (ring_perim_u / units) * 0.06))
                        lookahead_m = base_la if dist_ring_m <= 2.5 else 2.2
                        gx, gy = _ring_point_at_s(s_now + lookahead_m * units)
                else:
                    # 兜底：无多边形巡逻环（<3点）时退回同心圆弧前瞻
                    dist_c_m = math.hypot(cur_pos[0] - cx, cur_pos[1] - cy) / units
                    rad_err_m = abs(dist_c_m - ring_r_m)
                    ang_now = math.degrees(math.atan2(cur_pos[1] - cy, cur_pos[0] - cx)) % 360.0
                    if not merged_on_ring:
                        if rad_err_m <= max(3.5, r_m * 0.18):
                            merged_on_ring = True
                            ring_i = _pick_smooth_ring_index()
                            clean_pts_done = 0
                            setattr(_farm_inside_zone, "_cw_swept_deg", 0.0)
                            setattr(_farm_inside_zone, "_cw_prev_ang", ang_now)
                            setattr(_farm_inside_zone, "_ring_stalls", 0)
                            task.log_info(f"[环线并轨] 已平滑并入 50% 顺时针圆环（R={ring_r_m:.1f}m），开始连续圆弧绕圈")
                        else:
                            carrot_deg = (ang_now - 34.0) % 360.0
                            gx = cx + r_u * math.cos(math.radians(carrot_deg))
                            gy = cy + r_u * math.sin(math.radians(carrot_deg))
                            _set_farm_state(f"{st['name']} · 顺时针并轨进环（距中心 {dist_c_m:.0f}m）")
                    if merged_on_ring:
                        prev_ang = getattr(_farm_inside_zone, "_cw_prev_ang", ang_now)
                        step_cw = (prev_ang - ang_now) % 360.0
                        if 0.0 < step_cw <= 45.0 and dist_c_m >= max(2.5, ring_r_m * 0.40):
                            cw_swept = float(getattr(_farm_inside_zone, "_cw_swept_deg", 0.0)) + step_cw
                            setattr(_farm_inside_zone, "_cw_swept_deg", cw_swept)
                        else:
                            cw_swept = float(getattr(_farm_inside_zone, "_cw_swept_deg", 0.0))
                        setattr(_farm_inside_zone, "_cw_prev_ang", ang_now)
                        target_swept_deg = 340.0 * max(1, patrol_repeats)
                        clean_pts_done = min(eff_target_clean_pts, int(cw_swept // 56.0))
                        if cw_swept >= target_swept_deg:
                            clean_pts_done = eff_target_clean_pts
                            continue
                        _set_farm_state(f"{st['name']} · 顺时针绕圈 {min(eff_target_clean_pts, clean_pts_done + 1)}/{eff_target_clean_pts}（{cw_swept:.0f}° · 距中心 {dist_c_m:.0f}m）")
                        rad_diff = dist_c_m - ring_r_m
                        target_r_m = max(
                            ring_r_m * 0.72,
                            min(ring_r_m * 1.25, ring_r_m * 1.04 - rad_diff * 0.65),
                        )
                        if dist_c_m > r_m * 0.74:
                            target_r_m = min(target_r_m, ring_r_m * 0.80)
                        lookahead_deg = 14.0 if rad_err_m <= 2.5 else 18.0
                        carrot_deg = (ang_now - lookahead_deg) % 360.0
                        target_r_u = target_r_m * units
                        gx = cx + target_r_u * math.cos(math.radians(carrot_deg))
                        gy = cy + target_r_u * math.sin(math.radians(carrot_deg))
                bearing_g = math.degrees(math.atan2(gy - cur_pos[1], gx - cur_pos[0])) % 360.0
                delta_g = abs(((bearing_g - cur_heading + 180.0) % 360.0) - 180.0)
                turn_stop_thresh = 42.0 if use_poly_ring else 95.0
                turn_done_thresh = 18.0 if use_poly_ring else 35.0
                if delta_g > turn_stop_thresh:
                    # 多边形巡逻环拐角偏差 >42° 时先停步转正至 <=18°，避免边跑边慢转甩出拐角撞硬围栏
                    _stop_walking()
                    for _turn_step in range(5):
                        cur_heading = _turn_toward_bearing(task, cur_heading, bearing_g, px_per_deg=px_per_deg, deadband_deg=2.0)
                        setattr(_update_pose, "_turn_lock_until", time.perf_counter() + 0.35)
                        setattr(_update_pose, "_expected_turn_until", time.perf_counter() + 0.55)
                        setattr(_update_pose, "_pending_arrow_hdg", None)
                        time.sleep(0.02)
                        if abs(((bearing_g - cur_heading + 180.0) % 360.0) - 180.0) <= turn_done_thresh:
                            break
                    _keep_walking(1.2)
                    in_ring_pulse_pause = False
                    prog_t = time.perf_counter()
                    prog_pos = (cur_pos[0], cur_pos[1])
                    time.sleep(0.015)
                else:
                    # 全程持续按住 W + 1.5° 微死区连续微调，贴合圆弧不再直冲 8° 再拐
                    cur_heading = _turn_toward_bearing(task, cur_heading, bearing_g, px_per_deg=px_per_deg, deadband_deg=1.5)
                    _keep_walking(1.2)
                    in_ring_pulse_pause = False
                    time.sleep(0.015)
                if (now - last_zone_perf_log_t) >= 5.0:
                    last_zone_perf_log_t = now
                    loc_ms = float(getattr(_update_pose, "_last_loc_ms", 0.0) or 0.0)
                    loc_bk = str(getattr(localizer, "last_backend", "none") if localizer is not None else "none")
                    task.log_info(
                        f"[刷闪定位节拍] tick={tick_dt_ms:.0f}ms grab={grab_ms:.0f}ms loc={loc_ms:.0f}ms({loc_bk}) "
                        f"bg={async_perc.last_bg_ms:.0f}ms hdg={cur_heading:.0f}°->{bearing_g:.0f}°(Δ={delta_g:.0f}°)"
                    )
        finally:
            _stop_walking()
            _ensure_unlocked()

        # 一圈绕完或驻留时间到：若后续仍有据点/下一轮则先回中心；末站收尾直接结束不再折返
        if _alive() and time.perf_counter() < deadline:
            if not return_to_center:
                task.log_info(f"据点「{st['name']}」已清完（{clean_pts_done}/{len(ring_pts)}），末站收尾直接结束不回中心")
                return "done"
            _set_farm_state(f"{st['name']} · 清圈回巡逻点")
            if clean_pts_done >= len(ring_pts):
                task.log_info(f"据点「{st['name']}」50% 环线已完整绕清（{clean_pts_done}/{len(ring_pts)}），返回安全点后前往下一点")
            else:
                task.log_info(f"据点「{st['name']}」驻留时间到（已绕环线 {clean_pts_done}/{len(ring_pts)}），返回安全点后前往下一点")
            ret_x, ret_y = _pick_safe_return_xy()
            mv_c = _walk_to(ret_x, ret_y, arrive_m=3.0, timeout_s=12.0, allow_sprint=False)
            if mv_c in ("shiny_stop", "death_retry"):
                return mv_c
        return "done"

    def _dismount_to_foot(reason: str = "落地/退出骑乘") -> None:
        """统一按 T 退出骑乘切换为角色陆行（飞行态与陆行坐骑态通用，绝不按 Ctrl 避免触发慢走）。"""
        from src.interaction.flight import DEFAULT_DISMOUNT_KEY
        _stop_walking()
        try:
            flight.release_all()
        except Exception:
            pass
        dismount_k = str(getattr(flight, "dismount_key", DEFAULT_DISMOUNT_KEY) or "t")
        task.log_info(f"[刷闪飞行] {reason}：按 {dismount_k.upper()} 退出骑乘切换陆行（绝不按 Ctrl）")
        try:
            flight.hold(dismount_k, 0.06, screen_guard=world_guard)
        except Exception:
            _tap_key(dismount_k, 0.06)
        task._farm_pit_escape_grace_until = time.perf_counter() + 2.0
        time.sleep(0.35)

    def _run_air_vertical_actions(act_list: list[dict[str, Any]]) -> str:
        """在飞行态下执行 ascend / descend 动作（仅下降动作使用 Ctrl，绝不在落地时按 Ctrl）。"""
        for act in act_list:
            kind = str(act.get("kind") or "").lower()
            sec = float(act.get("seconds") or 0.0)
            if kind not in ("ascend", "descend") or sec <= 0.0:
                continue
            v_key = str(getattr(flight, "ascend_key" if kind == "ascend" else "descend_key", "space" if kind == "ascend" else "ctrl"))
            task.log_info(f"[刷闪飞行] 执行空中{'上升' if kind == 'ascend' else '下降'} {sec:.1f}s（按键 {v_key}）")
            t_end = time.perf_counter() + sec
            try:
                task.send_key_down(v_key, activate=False, ttl_ms=max(1, math.ceil(sec * 1000) + 120))
                while time.perf_counter() < t_end:
                    if not _alive():
                        return "stopped"
                    f_v = _grab_world()
                    if f_v is not None:
                        _update_pose(f_v)
                        if _check_shiny_stop(f_v):
                            return "shiny_stop"
                    time.sleep(min(0.16, max(0.03, t_end - time.perf_counter())))
            finally:
                try:
                    task.send_key_up(v_key)
                except Exception:
                    pass
        return "ok"

    def _fly_to(
        tx: float,
        ty: float,
        *,
        arrive_m: float = 6.5,
        timeout_s: float = 45.0,
        departure_actions: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
        arrival_actions: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
        dismount_on_arrive: bool = True,
        label: str = "",
    ) -> str:
        """刷闪混合路线飞行段执行器：按航点动作起飞/升降，空中直飞至目标点，落地统一按 T 退出骑乘。"""
        nonlocal cur_heading, last_nav_log
        task._farm_flight_leg_active = True
        try:
            _stop_walking()
            dep_list = list(departure_actions or ())
            arr_list = list(arrival_actions or ())
            airborne_now, _ = _is_airborne_now()
            if not airborne_now:
                _set_farm_state(f"起飞准备 -> {label or '飞行点'}")
                ok_air, cfg_m = _takeoff_and_ascend(0.0)
                if not ok_air:
                    task.log_info(f"[刷闪飞行] 起飞未确认离地（起飞方式={cfg_m}），继续尝试空中航段")
            st_v = _run_air_vertical_actions(dep_list)
            if st_v != "ok":
                return st_v

            t_start = time.perf_counter()
            best_dist = float("inf")
            arrived = False
            try:
                while _alive() and (time.perf_counter() - t_start) < timeout_s:
                    f_fly = _grab_world()
                    if f_fly is None:
                        _stop_walking()
                        time.sleep(0.06)
                        continue
                    _update_pose(f_fly)
                    if _check_shiny_stop(f_fly):
                        return "shiny_stop"
                    dx = float(tx) - float(cur_pos[0])
                    dy = float(ty) - float(cur_pos[1])
                    dist_m = math.hypot(dx, dy) / max(0.5, units)
                    if dist_m < best_dist:
                        best_dist = dist_m
                    if dist_m <= arrive_m or (best_dist <= arrive_m * 1.5 and dist_m > best_dist + 2.5):
                        arrived = True
                        break
                    bearing = math.degrees(math.atan2(dy, dx)) % 360.0
                    cur_heading = _turn_toward_bearing(task, cur_heading, bearing, px_per_deg=px_per_deg, deadband_deg=4.0)
                    _keep_walking(1.6)
                    now_f = time.perf_counter()
                    if (now_f - last_nav_log) >= 2.5:
                        last_nav_log = now_f
                        loc_tag = str(getattr(localizer, "last_backend", "") or "none")
                        task.log_info(
                            f"[刷闪飞行] pos=({cur_pos[0]:.1f},{cur_pos[1]:.1f}) hdg={cur_heading:.0f}° "
                            f"-> ({tx:.1f},{ty:.1f}) dist={dist_m:.1f}m bearing={bearing:.0f}° loc={loc_tag}"
                        )
                    time.sleep(0.04)
            finally:
                _stop_walking()

            if not _alive():
                return "stopped"
            has_land_or_dismount = any(a.get("kind") in ("land", "dismount") for a in arr_list)
            if has_land_or_dismount or dismount_on_arrive:
                _dismount_to_foot(f"到达「{label or '落地点'}」")
            else:
                st_av = _run_air_vertical_actions(arr_list)
                if st_av != "ok":
                    return st_av
            return "arrived" if arrived else "timeout"
        finally:
            task._farm_flight_leg_active = False

    wps_planned = list(getattr(planned, "waypoints", ()) or ())
    wp0_actions = _extract_wp_actions(wps_planned[0] if wps_planned else None, route_entries[0]) if route_entries else []
    first_leg_flight = bool(stations) and (
        (not bool(stations[0].get("ground_arrival", True)))
        or any(a.get("kind") == "takeoff" for a in wp0_actions)
    )

    f0 = _grab_world()
    if not first_leg_flight:
        _ensure_dismounted(task, flight, f0)
    if f0 is not None:
        try:
            from src.perception.combat_target import read_party_status
            death_tracker.observe(read_party_status(f0), is_world_frame=True)
        except Exception:
            pass

    global _COMBAT_CROP_STORAGE_ROOT
    combat_crop_enabled = bool(getattr(task, "config", {}).get("战斗目标CNN切片采集", False))
    if combat_crop_enabled:
        try:
            from src.perception.combat_target_cnn import get_dataset_dir, reset_collection_session
            reset_collection_session()
            crop_dir = get_dataset_dir(task.storage_root)
            _COMBAT_CROP_STORAGE_ROOT = str(task.storage_root)
            task.log_info(f"[战斗CNN切片采集] 已开启（独立于 3D 浮标模型），样本目录：{crop_dir}")
        except Exception as exc:
            _COMBAT_CROP_STORAGE_ROOT = None
            task.log_info(f"[战斗CNN切片采集] 初始化失败：{exc}")
    else:
        _COMBAT_CROP_STORAGE_ROOT = None

    status = "complete"
    shiny_stopped = False
    route_failed = False
    route_fail_reason = ""
    try:
        while _alive() and rounds_done < max_rounds and time.perf_counter() < deadline:
            _publish_zone_cds()
            ready_zones = [s for s in stations if s["is_zone"] and _zone_cd_remaining(s) <= 0.0]
            round_death_retry = ""
            pending_depart_actions = list(wp0_actions) if rounds_done == 0 else []
            in_flight_mode = False
            for st_idx, st in enumerate(stations):
                if not _alive() or time.perf_counter() >= deadline:
                    break
                if st["is_zone"]:
                    rem_cd = _zone_cd_remaining(st)
                    if rem_cd > 0.0 and ready_zones:
                        mm_s = f"{int(rem_cd) // 60:02d}:{int(rem_cd) % 60:02d}"
                        task.log_info(f"【围栏冷却】据点「{st['name']}」冷却中（剩余 {mm_s}），跳过前往已刷新据点")
                        continue
                st_actions = list(st.get("actions") or ())
                has_takeoff_dep = any(a.get("kind") == "takeoff" for a in pending_depart_actions)
                is_flight_leg = (not bool(st.get("ground_arrival", True))) or has_takeoff_dep
                has_land_arr = any(a.get("kind") in ("land", "dismount") for a in st_actions)
                next_is_ground = (st_idx + 1 < len(stations)) and bool(stations[st_idx + 1].get("ground_arrival", True))
                need_dismount_arr = has_land_arr or bool(st["is_zone"]) or next_is_ground or (st_idx == len(stations) - 1)
                if is_flight_leg:
                    _set_farm_state(f"飞行赶路 -> {st['name']}")
                    mv = _fly_to(
                        st["x"],
                        st["y"],
                        arrive_m=6.5,
                        departure_actions=pending_depart_actions,
                        arrival_actions=st_actions,
                        dismount_on_arrive=need_dismount_arr,
                        label=st["name"],
                    )
                    in_flight_mode = not need_dismount_arr
                else:
                    if in_flight_mode or any(a.get("kind") in ("land", "dismount") for a in pending_depart_actions):
                        _dismount_to_foot(f"切换陆行段 -> {st['name']}")
                        in_flight_mode = False
                    _set_farm_state(f"陆行赶路 -> {st['name']}")
                    keep_moving = (not st["is_zone"]) and (st_idx + 1 < len(stations))
                    is_boss_st = bool(st["is_zone"]) and (_resolve_station_boss_site(st) is not None)
                    walk_arrive_m = (
                        4.5
                        if keep_moving
                        else (
                            3.5
                            if not st["is_zone"]
                            else (
                                min(10.0, max(6.0, st["radius_m"] * 0.5))
                                if is_boss_st
                                else min(6.0, max(3.5, st["radius_m"] * 0.45))
                            )
                        )
                    )
                    mv = _walk_to(
                        st["x"],
                        st["y"],
                        arrive_m=walk_arrive_m,
                        use_astar=True if force_realtime_astar else bool(st.get("realtime_astar", True)),
                        stop_on_arrive=not keep_moving,
                    )
                pending_depart_actions = [a for a in st_actions if a.get("kind") in ("takeoff", "ascend", "descend", "mount")] if need_dismount_arr else st_actions
                if mv == "shiny_stop" or shiny_triggered_flag:
                    shiny_stopped = True
                    break
                if mv == "death_retry" or death_retry_triggered:
                    round_death_retry = death_retry_triggered or "full_wipe"
                    break
                if mv == "route_failed":
                    route_failed = True
                    route_fail_reason = f"前往据点「{st['name']}」常规脱困、起飞脱困(2次)及 A* 绕障均失败"
                    break
                if st["is_zone"]:
                    rem_dist_m = math.hypot(st["x"] - cur_pos[0], st["y"] - cur_pos[1]) / units
                    if mv != "arrived" and rem_dist_m > max(st["radius_m"] * 1.15, 18.0):
                        route_failed = True
                        route_fail_reason = f"未能到达据点「{st['name']}」（剩余 {rem_dist_m:.1f}m，状态={mv}）"
                        break
                    is_final_station = (st_idx == len(stations) - 1) and (loop_mode == "once" or (rounds_done + 1) >= max_rounds)
                    # 判断是否为 Boss 据点：支持原地 60s 刷新蹲守 + 每日 5 次有效击杀上限（阵亡/重试绝不误算）
                    _cur_zone_bzm = str(st.get("boss_zone_mode") or "auto").strip().lower()
                    active_zone_boss_mode = _cur_zone_bzm if _cur_zone_bzm in ("auto", "boss", "normal") else "auto"
                    if active_zone_boss_mode == "normal":
                        task.log_info(f"【据点目标】「{st['name']}」设为刷普通奇波（已关闭 Boss 血条与每日上限判定）")
                    elif active_zone_boss_mode == "boss":
                        task.log_info(f"【据点目标】「{st['name']}」设为刷 Boss（强制启用 Boss 血条与据点驻守）")
                    st_boss_site = _resolve_station_boss_site(st)
                    if st_boss_site is not None:
                        b_key = _BossDailyKillStore.boss_key(mid, st_boss_site, (st["x"], st["y"]))
                        b_name = str(st_boss_site.get("name") or st["name"])
                        b_daily_lim = max(0, int(st.get("boss_daily_limit", DEFAULT_BOSS_DAILY_LIMIT)))
                        b_camp_target = max(1, int(st.get("boss_camp_kills", b_daily_lim or 1)))
                        b_respawn_s = max(5.0, float(st.get("boss_respawn_s", DEFAULT_BOSS_RESPAWN_S)))
                        cur_today_kills = boss_daily_store.get_count(b_key)
                        if b_daily_lim > 0 and cur_today_kills >= b_daily_lim:
                            active_zone_boss_mode = "auto"
                            task.log_info(
                                f"【Boss每日上限】「{b_name}」今日已击杀 {cur_today_kills}/{b_daily_lim} 次，跳过该 Boss 据点"
                            )
                            continue
                        boss_session_kills = 0
                        res_z = "cleared"
                        while _alive() and time.perf_counter() < deadline:
                            res_z = _farm_inside_zone(st, return_to_center=False)
                            if res_z in ("shiny_stop", "death_retry", "route_failed"):
                                break
                            if res_z == "boss_killed":
                                today_cnt = boss_daily_store.increment(b_key)
                                boss_session_kills += 1
                                # 地图围栏冷却徽章同步显示 Boss 专属刷新时长（默认 01:00）与今日真实击杀数（清1..清5）
                                _record_zone_kill(
                                    st,
                                    override_cd_s=b_respawn_s,
                                    reset_timer=True,
                                    override_kills=today_cnt,
                                )
                                lim_txt = f"{today_cnt}/{b_daily_lim}" if b_daily_lim > 0 else str(today_cnt)
                                task.log_info(
                                    f"【Boss击杀计数】「{b_name}」本次驻守第 {boss_session_kills}/{b_camp_target} 次有效击杀（今日累计 {lim_txt}）"
                                )
                                if (b_daily_lim > 0 and today_cnt >= b_daily_lim) or boss_session_kills >= b_camp_target:
                                    task.log_info(
                                        f"【Boss驻守完成】「{b_name}」已达驻守目标（今日 {lim_txt}），结束该据点"
                                    )
                                    break
                                # 先回到 Boss 刷新点附近（<=8m）并面朝 Boss 中心站位，确保刷新瞬间血条即显、首拍即锁
                                _stop_walking()
                                bx_c, by_c = float(st_boss_site["x"]), float(st_boss_site["y"])
                                dist_bc_m = math.hypot(bx_c - float(cur_pos[0]), by_c - float(cur_pos[1])) / max(0.5, units)
                                if dist_bc_m > 8.0:
                                    _set_farm_state(f"返回「{b_name}」刷新点等待")
                                    mv_c = _walk_to(bx_c, by_c, arrive_m=6.0, timeout_s=10.0, allow_sprint=False)
                                    if mv_c in ("shiny_stop", "death_retry"):
                                        res_z = mv_c
                                        break
                                for _ in range(3):
                                    if not _alive():
                                        break
                                    dx_w = bx_c - float(cur_pos[0])
                                    dy_w = by_c - float(cur_pos[1])
                                    if math.hypot(dx_w, dy_w) < 1.5 * units:
                                        break
                                    br_w = math.degrees(math.atan2(dy_w, dx_w)) % 360.0
                                    if abs(((br_w - cur_heading + 180.0) % 360.0) - 180.0) <= 10.0:
                                        break
                                    cur_heading = _turn_toward_bearing(task, cur_heading, br_w, px_per_deg=px_per_deg, deadband_deg=8.0)
                                    setattr(_update_pose, "_turn_lock_until", time.perf_counter() + 0.35)
                                    time.sleep(0.08)
                                # 原地等待 Boss 刷新（默认 60s），期间持续遇闪守护与阵亡监控，20s 后若提前检测到 Boss 血条立刻开打
                                wait_end = min(deadline, time.perf_counter() + b_respawn_s)
                                wait_start = time.perf_counter()
                                task.log_info(
                                    f"【Boss原地等刷新】「{b_name}」已面朝刷新点原地等待 {int(round(b_respawn_s))}s（今日 {lim_txt}）"
                                )
                                from src.perception.combat_target import detect_boss_hud
                                wait_aborted = False
                                boss_respawn_seen = False
                                while _alive() and time.perf_counter() < wait_end:
                                    rem_w = max(0, int(math.ceil(wait_end - time.perf_counter())))
                                    _set_farm_state(f"等待「{b_name}」刷新 ({rem_w}s) · 今日 {lim_txt}")
                                    f_w = _grab_world()
                                    if f_w is not None:
                                        _update_pose(f_w)
                                        if _check_shiny_stop(f_w):
                                            res_z = "shiny_stop"
                                            wait_aborted = True
                                            break
                                        if _check_party_death(f_w, min_interval_s=1.2, allow_raw_revive_probe=True) == "death_retry":
                                            res_z = "death_retry"
                                            wait_aborted = True
                                            break
                                        if (time.perf_counter() - wait_start) >= min(20.0, b_respawn_s * 0.5):
                                            if detect_boss_hud(f_w) is not None:
                                                boss_respawn_seen = True
                                                task.log_info(f"【Boss提前刷新】检测到「{b_name}」血条重现，提前结束等待开打")
                                                break
                                    time.sleep(0.45)
                                if wait_aborted or (not _alive()):
                                    break
                                # 若满 60s 仍未见到 Boss 血条：给 10s 宽限期面朝刷新点补按中键探测；仍无目标则说明已达游戏每日上限，直接跳过不死等
                                if not boss_respawn_seen:
                                    grace_end = min(deadline, time.perf_counter() + 10.0)
                                    while _alive() and time.perf_counter() < grace_end:
                                        _dispatch_mmb(task, screen_guard=world_guard)
                                        time.sleep(0.35)
                                        f_g = _grab_world()
                                        if f_g is not None:
                                            _update_pose(f_g)
                                            d_g = _detect_combat_here(f_g)
                                            if d_g is not None and (d_g.get("locked") or d_g.get("in_combat")):
                                                boss_respawn_seen = True
                                                break
                                        time.sleep(0.85)
                                    if not boss_respawn_seen:
                                        task.log_info(
                                            f"【Boss未刷新跳过】等待 {int(round(b_respawn_s))}s + 10s 后仍未检测到「{b_name}」刷新（可能已达游戏今日上限），结束该 Boss 据点"
                                        )
                                        break
                                continue
                            # 非 boss_killed（如到点时 Boss 仍在冷却或今日已达游戏上限未刷新）则正常退出本据点，不死等
                            break
                    else:
                        res_z = _farm_inside_zone(st, return_to_center=not is_final_station)
                    active_zone_boss_mode = "auto"
                    if res_z == "shiny_stop" or shiny_triggered_flag:
                        shiny_stopped = True
                        break
                    if res_z == "death_retry" or death_retry_triggered:
                        round_death_retry = death_retry_triggered or "full_wipe"
                        break
                    if res_z == "route_failed":
                        route_failed = True
                        route_fail_reason = f"据点「{st['name']}」内掉坑起飞脱困(2次)及 A* 绕障均失败"
                        break
            if shiny_stopped or shiny_triggered_flag:
                shiny_stopped = True
                break
            if round_death_retry:
                death_retry_triggered = ""
                consecutive_death_retries += 1
                reason_label = "全员阵亡复苏" if round_death_retry == "full_wipe" else "非全灭角色阵亡"
                if consecutive_death_retries > MAX_CONSECUTIVE_DEATH_RETRIES:
                    route_failed = True
                    route_fail_reason = f"{reason_label}连续重试已达上限（{MAX_CONSECUTIVE_DEATH_RETRIES} 次），结束当前线路"
                else:
                    task.log_info(
                        f"【阵亡线路重试】触发原因={reason_label}（第 {consecutive_death_retries}/{MAX_CONSECUTIVE_DEATH_RETRIES} 次），"
                        f"正在执行恢复传送并从起点重跑当前线路",
                        notify=True,
                    )
                    if _recover_from_death_and_reset_route(round_death_retry):
                        continue
                    route_failed = True
                    route_fail_reason = f"{reason_label}恢复传送失败，无法重试当前线路"
            if route_failed:
                status = "route_failed"
                _set_farm_state("线路受阻 · 传回起点重来")
                task.log_info(
                    f"【刷闪失败兜底】{route_fail_reason}；统一传送回线路起点并结束本轮循环（计入已执行循环次数）",
                    notify=True,
                )
                _stop_walking()
                try:
                    flight.release_all()
                except Exception:
                    pass
                _teleport_back_to_route_start()
                rounds_done += 1
                break
            consecutive_death_retries = 0
            rounds_done += 1
            task.log_info(f"刷闪工作站完成第 {rounds_done} 轮（累计遇敌 {fights} 次，动作 {actions_executed} 次）")
    except Exception as exc:
        if not shiny_stopped and _alive():
            route_failed = True
            status = "route_failed"
            route_fail_reason = f"{type(exc).__name__}: {exc}"
            task.log_info(
                f"【刷闪失败兜底】执行异常（{route_fail_reason}）；统一传送回线路起点并结束本轮循环（计入已执行循环次数）",
                notify=True,
            )
            _stop_walking()
            try:
                flight.release_all()
            except Exception:
                pass
            _teleport_back_to_route_start()
            rounds_done += 1
        else:
            raise
    finally:
        if _COMBAT_CROP_STORAGE_ROOT:
            try:
                from src.perception.combat_target_cnn import get_collection_stats
                st_cnt = get_collection_stats()
                task.log_info(
                    f"[战斗CNN切片采集] 本轮采集完成：低血量={st_cnt.get('hp_bar_low', 0)}，"
                    f"蓝色奇波环={st_cnt.get('kibo_ring', 0)}"
                )
            except Exception:
                pass
        _COMBAT_CROP_STORAGE_ROOT = None
        async_perc.stop()
        _stop_walking()
        try:
            from src.perception.debug_overlay import get_debug_overlay
            get_debug_overlay().set_enabled(False)
        except Exception:
            pass
        _clear_combat_anchor()
        flight.release_all()
        task._farm_pit_escape_active = False
        task._farm_flight_leg_active = False
        shiny_avoided = bool(report.get("shiny_avoided", False))
        shiny_stop_all_flag = bool(shiny_stopped and not shiny_avoided)
        report["farm_workstation"] = {
            "purpose": purpose,
            "rotation_name": rotation_name,
            "zones": zone_count,
            "rounds_done": rounds_done,
            "fights": fights,
            "actions_executed": actions_executed,
            "shiny_stopped": shiny_stop_all_flag,
            "shiny_avoided": shiny_avoided,
            "route_failed": route_failed,
            "route_fail_reason": route_fail_reason,
            "elapsed_seconds": round(time.perf_counter() - started, 1),
        }

    return {
        "status": status,
        "shiny_stopped": shiny_stop_all_flag,
        "shiny_avoided": shiny_avoided,
        "route_failed": route_failed,
        "route_fail_reason": route_fail_reason,
        "pulses": getattr(task, "_patrol_run_pulses", 0),
        "waypoints": len(route_entries),
        "passed": [{"point_id": e.get("point_id", ""), "kind": "farm_complete"} for e in route_entries],
    }
