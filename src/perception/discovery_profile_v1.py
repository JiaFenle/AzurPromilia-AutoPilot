"""APAP-NEXT 轻量化特征模板检测器（profile-v1）：小地图与大世界 3D 浮标通用。

移植自 APAP-NEXT DiscoveryVision（7625 字节四模板二进制包 APAPVIS1）：
- 小地图奇波蛋 (19x23) / 小地图特殊奇波 (21x23)：184x184 基准归一化互相关 + L1/中心色/色相占比三重门控；
- 大世界 3D 奇波蛋 (24x30) / 大世界 3D 特殊奇波 (29x31)：1/4 粗筛全屏滑窗（排除小地图区域，支持 1.0x 与 1.22x 双尺度）
  + 原分辨率精细模板匹配 + L1/中心色/色相占比三重门控。
"""
from __future__ import annotations

import hashlib
import math
import threading
from pathlib import Path

import cv2
import numpy as np

from src.image.minimap_special_icon import (
    CENTER,
    minimap_icon_edge_clamped,
    minimap_icon_geometry,
)

PROFILE_MAGIC = b"APAPVIS1"
PROFILE_SIZE_BYTES = 7625
MINIMAP_REF_RADIUS_PX = 92.0  # 1080p 基准 184x184 裁切半径（与 APAP-NEXT 一致）
MINIMAP_MAX_ICON_RADIUS_PX = 78.0  # 覆盖紧贴小地图外缘的特殊奇波/奇波蛋图标
MINIMAP_EDGE_ZONE_RADIUS_PX = 56.0  # 进入外圈后圆弧边框会遮挡模板四角，允许略低的相关系数（三道像素门控不变）


def _accept_tile(field: np.ndarray, pattern: np.ndarray, x: int, y: int, *, special: bool, world: bool) -> bool:
    """三重像素门控：L1 色彩保真 + 中心 9x9 平均色 + 核心色相像素占比。"""
    ph, pw = pattern.shape[:2]
    tile = field[y:y + ph, x:x + pw]
    if tile.shape[0] != ph or tile.shape[1] != pw:
        return False
    total = ph * pw
    err = float(cv2.norm(tile, pattern, cv2.NORM_L1)) / (total * 3.0)
    err_limit = 39.0 if world else (35.0 if special else 44.0)
    if err > err_limit:
        return False
    cy0 = ph // 2 - 4
    cx0 = pw // 2 - 4
    centre = tile[cy0:cy0 + 9, cx0:cx0 + 9]
    if centre.size == 0:
        return False
    b, g, r = centre.mean(axis=(0, 1))
    if special:
        b_min = 175.0 if world else 200.0
        if b < b_min or (b - r) < 11.0 or (b - g) < 21.0 or abs(g - r) > 45.0:
            return False
        b_ch = tile[:, :, 0].astype(np.int16)
        g_ch = tile[:, :, 1].astype(np.int16)
        r_ch = tile[:, :, 2].astype(np.int16)
        mask = (b_ch > r_ch + 10) & (b_ch > g_ch + 8) & (r_ch > 89) & (b_ch > 135)
    else:
        if r < 157.0 or (r - b) < 32.0 or (g - b) < 22.0:
            return False
        b_ch = tile[:, :, 0].astype(np.int16)
        g_ch = tile[:, :, 1].astype(np.int16)
        r_ch = tile[:, :, 2].astype(np.int16)
        mask = (r_ch > b_ch + 40) & (r_ch > g_ch + 12) & (r_ch > 140)
    min_frac = 0.13 if world else (0.15 if special else 0.10)
    return float(np.count_nonzero(mask)) >= total * min_frac


class DiscoveryProfileV1Detector:
    """加载 APAPVIS1 四模板特征包并提供小地图 + 大世界 3D 浮标检测。"""

    VERSION = "discovery-profile-v1"
    CLASSES = ("egg", "special_kibo", "other_icon", "background")

    def __init__(self, profile_path: str | Path):
        path = Path(profile_path)
        data = path.read_bytes()
        if len(data) != PROFILE_SIZE_BYTES or data[:8] != PROFILE_MAGIC:
            raise ValueError(f"无效的 profile-v1 特征包：{path} (size={len(data)})")
        self.model_path = str(path.resolve())
        self.model_sha256 = hashlib.sha256(data).hexdigest()
        off = 8

        def _read_mat(w: int, h: int) -> np.ndarray:
            nonlocal off
            arr = np.frombuffer(data, dtype=np.uint8, count=w * h * 3, offset=off).reshape((h, w, 3)).copy()
            off += w * h * 3
            return arr

        self._egg = _read_mat(19, 23)
        self._special = _read_mat(21, 23)
        self._world_egg = _read_mat(24, 30)
        self._world_special = _read_mat(29, 31)

        self._world_egg_122 = cv2.resize(self._world_egg, None, fx=1.22, fy=1.22, interpolation=cv2.INTER_LINEAR)
        self._world_special_122 = cv2.resize(self._world_special, None, fx=1.22, fy=1.22, interpolation=cv2.INTER_LINEAR)

        self._egg_probe = cv2.resize(self._world_egg, (6, 8), interpolation=cv2.INTER_AREA)
        self._special_probe = cv2.resize(self._world_special, (7, 8), interpolation=cv2.INTER_AREA)
        self._egg_probe_122 = cv2.resize(
            self._world_egg_122,
            (max(4, int(round(self._world_egg_122.shape[1] * 0.25))),
             max(4, int(round(self._world_egg_122.shape[0] * 0.25)))),
            interpolation=cv2.INTER_AREA,
        )
        self._special_probe_122 = cv2.resize(
            self._world_special_122,
            (max(4, int(round(self._world_special_122.shape[1] * 0.25))),
             max(4, int(round(self._world_special_122.shape[0] * 0.25)))),
            interpolation=cv2.INTER_AREA,
        )
        self.rejected: list = []
        self.last_diagnostics: dict = {}

    @staticmethod
    def _extract_minimap_184(frame: np.ndarray):
        """按 1080p 基准 (144.5, 123) ± 92px 裁切小地图并缩放到 184x184。"""
        height, width = frame.shape[:2]
        scale = height / 1080.0
        cx = width * CENTER[0] / 1920.0
        cy = height * CENTER[1] / 1080.0
        rad = MINIMAP_REF_RADIUS_PX * scale
        x0 = max(0, int(round(cx - rad)))
        y0 = max(0, int(round(cy - rad)))
        x1 = min(width, int(round(cx + rad)))
        y1 = min(height, int(round(cy + rad)))
        if x1 - x0 < 32 or y1 - y0 < 32:
            return None, (cx, cy), scale, (x0, y0, x1 - x0, y1 - y0)
        crop = frame[y0:y1, x0:x1, :3]
        interp = cv2.INTER_AREA if crop.shape[1] > 184 else cv2.INTER_LINEAR
        ref = cv2.resize(crop, (184, 184), interpolation=interp)
        return ref, (cx, cy), scale, (x0, y0, x1 - x0, y1 - y0)

    def _find_minimap(self, frame: np.ndarray, *, special: bool) -> list[tuple[float, float, float, float, float]]:
        """返回 [(abs_cx, abs_cy, dx_px, dy_px, score)]。"""
        if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
            return []
        ref, (map_cx, map_cy), scale, (rx0, ry0, rw, rh) = self._extract_minimap_184(frame)
        if ref is None:
            return []
        pattern = self._special if special else self._egg
        ph, pw = pattern.shape[:2]
        scores = cv2.matchTemplate(ref, pattern, cv2.TM_CCOEFF_NORMED)
        scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
        # 特殊奇波贴近小地图圆弧边缘时，外圈黑边会吃掉模板四角导致相关系数略降，
        # 外圈放宽至 0.46、内圈 0.54，依然严格走 L1 + 中心 9x9 色块 + 色相占比三重门控。
        min_peak_floor = 0.46 if special else 0.69
        min_peak_inner = 0.54 if special else 0.69
        hits: list[tuple[float, float, float, float, float]] = []
        for _ in range(10):
            _, peak, _, loc = cv2.minMaxLoc(scores)
            if peak < min_peak_floor:
                break
            lx, ly = int(loc[0]), int(loc[1])
            cv2.circle(scores, (lx, ly), 12, -1.0, -1)
            dx_ref = lx + pw / 2.0 - 92.0
            dy_ref = ly + ph / 2.0 - 92.0
            r2 = dx_ref * dx_ref + dy_ref * dy_ref
            if r2 > MINIMAP_MAX_ICON_RADIUS_PX * MINIMAP_MAX_ICON_RADIUS_PX:
                continue
            if r2 < MINIMAP_EDGE_ZONE_RADIUS_PX * MINIMAP_EDGE_ZONE_RADIUS_PX and peak < min_peak_inner:
                continue
            if not _accept_tile(ref, pattern, lx, ly, special=special, world=False):
                continue
            abs_cx = rx0 + (lx + pw / 2.0) * (rw / 184.0)
            abs_cy = ry0 + (ly + ph / 2.0) * (rh / 184.0)
            dx_px = abs_cx - map_cx
            dy_px = abs_cy - map_cy
            hits.append((abs_cx, abs_cy, dx_px, dy_px, float(peak)))
        return hits

    def detect(self, frame: np.ndarray, *, world_visible: bool = False):
        """兼容 ActualSpecialKiboDetector._cnn.detect() 接口，返回 IconObservation 列表。"""
        from src.image.actual_special_kibo import IconObservation

        self.rejected = []
        self.last_diagnostics = dict(version=self.VERSION, candidates=0, accepted=0, negative=0, suspected=0)
        if not world_visible or frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
            return []
        scale = frame.shape[0] / 1080.0
        half = max(6.0, 14.0 * scale)
        found = []
        raw_hits = self._find_minimap(frame, special=True)
        for cx, cy, dx, dy, score in raw_hits:
            bbox = (round(cx - half), round(cy - half), round(2 * half), round(2 * half))
            edge = minimap_icon_edge_clamped((dx, dy), scale=scale)
            bearing = math.degrees(math.atan2(dx, -dy)) % 360.0
            found.append(IconObservation((cx, cy), bbox, score, edge, (dx, dy), bearing))
        self.last_diagnostics.update(candidates=len(raw_hits), accepted=len(found))
        return found

    def detect_minimap_eggs(self, frame: np.ndarray, *, world_visible: bool = True):
        """兼容 detect_egg_minimap() 返回格式：[(center_xy, white_area, gold_area)]。"""
        if not world_visible or frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
            return []
        scale = frame.shape[0] / 1080.0
        out = []
        for cx, cy, _dx, _dy, _score in self._find_minimap(frame, special=False):
            c_pt = (round(cx), round(cy))
            if all(math.hypot(c_pt[0] - o[0][0], c_pt[1] - o[0][1]) > 8.0 * scale for o in out):
                out.append((c_pt, int(120 * scale * scale), int(45 * scale * scale)))
        return out

    def _prepare_world_frames(self, frame: np.ndarray):
        fh, fw = frame.shape[:2]
        if fh < 400 or fw < 400:
            return None
        ratio = 1080.0 / float(fh)
        w = int(round(ratio * fw / 4.0)) * 4
        if w < 400 or w > 5120:
            return None
        bgr = frame[:, :, :3]
        if fh == 1080 and fw == w:
            world = bgr
        else:
            interp = cv2.INTER_AREA if fh > 1080 else cv2.INTER_LINEAR
            world = cv2.resize(bgr, (w, 1080), interpolation=interp)
        coarse = cv2.resize(world, (w // 4, 270), interpolation=cv2.INTER_AREA)
        # 排除左上角小地图区域（1080p 基准：中心 (144.5, 123)，半径 92 + 24px 缓冲）
        ex0 = max(0, int(round((fw * CENTER[0] / 1920.0 - MINIMAP_REF_RADIUS_PX * (fh / 1080.0)) * ratio)) - 24)
        ey0 = max(0, int(round((fh * CENTER[1] / 1080.0 - MINIMAP_REF_RADIUS_PX * (fh / 1080.0)) * ratio)) - 24)
        ex1 = min(w, int(round((fw * CENTER[0] / 1920.0 + MINIMAP_REF_RADIUS_PX * (fh / 1080.0)) * ratio)) + 24)
        ey1 = min(1080, int(round((fh * CENTER[1] / 1080.0 + MINIMAP_REF_RADIUS_PX * (fh / 1080.0)) * ratio)) + 24)
        return world, coarse, ratio, (ex0, ey0, ex1, ey1)

    @staticmethod
    def _match_world_scale(
        world: np.ndarray,
        coarse: np.ndarray,
        pattern: np.ndarray,
        probe: np.ndarray,
        *,
        special: bool,
        exclude: tuple[int, int, int, int],
        matches: list[tuple[float, float, float]],
    ) -> None:
        wh, ww = world.shape[:2]
        ph, pw = pattern.shape[:2]
        ex0, ey0, ex1, ey1 = exclude
        scores = cv2.matchTemplate(coarse, probe, cv2.TM_CCOEFF_NORMED)
        scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
        for _ in range(28):
            _, peak, _, loc = cv2.minMaxLoc(scores)
            if peak < 0.42:
                break
            lx, ly = int(loc[0]), int(loc[1])
            cv2.circle(scores, (lx, ly), 5, -1.0, -1)
            bx0 = max(0, lx * 4 - 7)
            by0 = max(0, ly * 4 - 7)
            bx1 = min(ww, lx * 4 - 7 + pw + 14)
            by1 = min(wh, ly * 4 - 7 + ph + 14)
            if bx1 - bx0 < pw or by1 - by0 < ph:
                continue
            # 排除与小地图重叠的候选框
            if bx0 < ex1 and bx1 > ex0 and by0 < ey1 and by1 > ey0:
                continue
            tile = world[by0:by1, bx0:bx1]
            high = cv2.matchTemplate(tile, pattern, cv2.TM_CCOEFF_NORMED)
            high = np.nan_to_num(high, nan=-1.0, posinf=-1.0, neginf=-1.0)
            _, fpeak, _, floc = cv2.minMaxLoc(high)
            if fpeak < 0.66:
                continue
            fx, fy = int(floc[0]), int(floc[1])
            if not _accept_tile(tile, pattern, fx, fy, special=special, world=True):
                continue
            cx_1080 = bx0 + fx + pw / 2.0
            cy_1080 = by0 + fy + ph / 2.0
            if any(abs(cx_1080 - ox) < 15.0 and abs(cy_1080 - oy) < 15.0 for ox, oy, _ in matches):
                continue
            matches.append((cx_1080, cy_1080, float(fpeak)))

    def detect_world_special(self, frame: np.ndarray, *, world_visible: bool = True) -> list[tuple[tuple[int, int], float]]:
        """检测大世界 3D 特殊奇波浮标，返回 [((cx, cy), score)]。"""
        if not world_visible or frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
            return []
        prep = self._prepare_world_frames(frame)
        if prep is None:
            return []
        world, coarse, ratio, exclude = prep
        matches: list[tuple[float, float, float]] = []
        self._match_world_scale(world, coarse, self._world_special, self._special_probe,
                                special=True, exclude=exclude, matches=matches)
        self._match_world_scale(world, coarse, self._world_special_122, self._special_probe_122,
                                special=True, exclude=exclude, matches=matches)
        matches.sort(key=lambda item: item[2], reverse=True)
        return [((round(cx / ratio), round(cy / ratio)), round(score, 4)) for cx, cy, score in matches]

    def detect_world_eggs(self, frame: np.ndarray, *, world_visible: bool = True) -> list[tuple[tuple[int, int], int, int]]:
        """检测大世界 3D 奇波蛋浮标，返回 [((cx, cy), white_area, gold_area)]。"""
        if not world_visible or frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
            return []
        prep = self._prepare_world_frames(frame)
        if prep is None:
            return []
        world, coarse, ratio, exclude = prep
        matches: list[tuple[float, float, float]] = []
        self._match_world_scale(world, coarse, self._world_egg, self._egg_probe,
                                special=False, exclude=exclude, matches=matches)
        self._match_world_scale(world, coarse, self._world_egg_122, self._egg_probe_122,
                                special=False, exclude=exclude, matches=matches)
        matches.sort(key=lambda item: item[2], reverse=True)
        fh, fw = frame.shape[:2]
        sy, sx = fh / 1080.0, fw / 1920.0
        return [((round(cx / ratio), round(cy / ratio)), int(180 * sy * sx), int(60 * sy * sx))
                for cx, cy, _score in matches]

    def verify_world_center(self, frame: np.ndarray, center: tuple[float, float], kind: str) -> bool:
        """在指定 3D 浮标中心做局部双尺度精复核（供 world_buoy_matches_kind 互斥调用）。"""
        if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3 or kind not in ("special", "egg"):
            return True
        fh, fw = frame.shape[:2]
        ratio = 1080.0 / float(fh)
        cx_1080 = float(center[0]) * ratio
        cy_1080 = float(center[1]) * ratio
        half = 36
        x0_src = max(0, int(round((cx_1080 - half) / ratio)))
        y0_src = max(0, int(round((cy_1080 - half) / ratio)))
        x1_src = min(fw, int(round((cx_1080 + half) / ratio)))
        y1_src = min(fh, int(round((cy_1080 + half) / ratio)))
        sub = frame[y0_src:y1_src, x0_src:x1_src, :3]
        if sub.size == 0:
            return False
        tw = max(1, int(round(sub.shape[1] * ratio)))
        th = max(1, int(round(sub.shape[0] * ratio)))
        tile = sub if abs(ratio - 1.0) < 1e-3 else cv2.resize(sub, (tw, th), interpolation=cv2.INTER_AREA if ratio < 1.0 else cv2.INTER_LINEAR)
        is_special = (kind == "special")
        patterns = (self._world_special, self._world_special_122) if is_special else (self._world_egg, self._world_egg_122)
        for pat in patterns:
            ph, pw = pat.shape[:2]
            if tile.shape[0] < ph or tile.shape[1] < pw:
                continue
            high = cv2.matchTemplate(tile, pat, cv2.TM_CCOEFF_NORMED)
            high = np.nan_to_num(high, nan=-1.0, posinf=-1.0, neginf=-1.0)
            _, fpeak, _, floc = cv2.minMaxLoc(high)
            if fpeak >= 0.64 and _accept_tile(tile, pat, int(floc[0]), int(floc[1]), special=is_special, world=True):
                return True
        return False


_SHARED_PROFILE_LOCK = threading.Lock()
_SHARED_PROFILE_CACHE: dict[str, DiscoveryProfileV1Detector] = {}


def get_shared_profile_v1_detector(profile_path: str | Path) -> DiscoveryProfileV1Detector:
    """进程内共享已加载的 profile-v1 检测器实例。"""
    norm = str(Path(profile_path).resolve())
    with _SHARED_PROFILE_LOCK:
        cached = _SHARED_PROFILE_CACHE.get(norm)
        if cached is not None:
            return cached
        det = DiscoveryProfileV1Detector(norm)
        _SHARED_PROFILE_CACHE[norm] = det
        return det


__all__ = [
    "DiscoveryProfileV1Detector",
    "PROFILE_MAGIC",
    "PROFILE_SIZE_BYTES",
    "get_shared_profile_v1_detector",
]
