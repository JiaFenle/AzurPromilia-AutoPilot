"""视觉索敌与战斗血条追踪（零 OCR 亚毫秒级定位 + 可选极小 ROI 微 OCR 名字筛选）。

基于 1080p 实机头顶 UI 标定：
1. 未进战奇波头顶：右侧高亮青蓝圆环（HSV H∈[92,106], S≥145, V≥160，近处 63×63px，远处可小至 16~22px）
   + 环内白色缺口卡片模板匹配（圆形掩膜 TM_CCOEFF_NORMED，远处 22px 实测 0.825）；
2. 进战敌方血条：高亮珊瑚红水平长条（H∈[0,9]∪[171,180]）+ 下方紧贴细白破防条，
   同时输出血条中心坐标与剩余血量比例（红条宽度 / 破防条总宽）；
3. 若指定目标物种名，仅在命中青蓝环后裁出其左下方极小文字框做 2× 放大微 OCR。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import sys
import time
import cv2
import numpy as np


_RING_TMPL_CACHE: tuple[np.ndarray, np.ndarray] | None = None


@dataclass(frozen=True)
class NameplateHit:
    cx: float
    cy: float
    diameter: float
    score: float
    bbox: tuple[int, int, int, int]  # (x, y, w, h) in full frame


@dataclass(frozen=True)
class HpBarHit:
    cx: float
    cy: float
    width: int
    total_width: int
    hp_ratio: float
    bbox: tuple[int, int, int, int]  # (x, y, w, h) in full frame


@dataclass(frozen=True)
class BossHudStatus:
    hp_ratio: float
    total_hp_ratio: float
    bars_remaining: int
    total_bars: int
    break_ratio: float
    fury_detected: bool
    is_furious: bool
    boss_name: str
    hp_width: int
    hp_total_width: int
    hp_bbox: tuple[int, int, int, int]  # (x, y, w, h) in full frame


def _load_ring_template() -> tuple[np.ndarray, np.ndarray] | None:
    global _RING_TMPL_CACHE
    if _RING_TMPL_CACHE is not None:
        return _RING_TMPL_CACHE
    candidates = [
        Path.cwd() / 'assets' / 'map' / 'kibo_nameplate_ring.png',
        Path(__file__).resolve().parents[2] / 'assets' / 'map' / 'kibo_nameplate_ring.png',
    ]
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.insert(0, Path(meipass) / 'assets' / 'map' / 'kibo_nameplate_ring.png')
    for p in candidates:
        if p.is_file():
            raw = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
            if raw is not None and raw.ndim == 3 and raw.shape[2] == 4:
                bgr = raw[:, :, :3].copy()
                mask = (raw[:, :, 3] >= 128).astype(np.uint8) * 255
                _RING_TMPL_CACHE = (bgr, mask)
                return _RING_TMPL_CACHE
    return None


def _in_minimap_box(cx: float, cy: float, fw: int, fh: int) -> bool:
    """排除游戏四周固定 HUD 干扰区（左上小地图与下方任务列表图标、右上功能键栏、右侧队伍栏、左下聊天区、底部角色血条、右下技能区），只保留有效战斗视野。"""
    if fw < 640 or fh < 360:
        return False
    # 左上角小地图
    if cx < fw * 0.145 and cy < fh * 0.235:
        return True
    # 左上角小地图下方任务列表图标区（1080p: (0, 220) ~ (90, 380)，防止任务图标误识别为米字锁定等战斗目标）
    if cx <= fw * (90.0 / 1920.0) and fh * (220.0 / 1080.0) <= cy <= fh * (380.0 / 1080.0):
        return True
    # 右上角一排游戏功能按键
    if cx > fw * 0.650 and cy < fh * 0.110:
        return True
    # 右侧队伍头像与队友血条栏
    if cx > fw * 0.860 and cy < fh * 0.480:
        return True
    # 左下角聊天/系统提示区
    if cx < fw * 0.220 and cy > fh * 0.840:
        return True
    # 底部中央角色自身血条与体力条区
    if fw * 0.250 < cx < fw * 0.750 and cy > fh * 0.875:
        return True
    # 右下角技能键位与大招图标区
    if cx > fw * 0.780 and cy > fh * 0.800:
        return True
    return False


def detect_kibo_nameplates(
    frame: np.ndarray,
    *,
    roi: tuple[float, float, float, float] | None = None,
    min_score: float = 0.68,
    min_diameter: int = 16,
    max_diameter: int = 84,
) -> list[NameplateHit]:
    """检测画面中未进战奇波头顶的青蓝圆环名牌（高精通道，避免把蓝紫草地误判为圆环）。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return []
    tmpl_pair = _load_ring_template()
    if tmpl_pair is None:
        return []
    tmpl_bgr, tmpl_mask = tmpl_pair
    fh, fw = frame.shape[:2]
    max_y1 = int(round(fh * (2.0 / 3.0))) if fh >= 360 else fh
    if roi is not None and fw >= 640 and fh >= 360:
        x0 = max(0, int(round(fw * roi[0])))
        y0 = max(0, int(round(fh * roi[1])))
        x1 = min(fw, int(round(fw * roi[2])))
        y1 = min(max_y1, int(round(fh * roi[3])))
    else:
        # 屏蔽画面下半 1/3 区域（仅保留顶部 0%~66.7%），防止底部我方血条/技能栏红光误检为敌方血条
        x0, y0, x1, y1 = 0, 0, fw, max_y1
    sub = frame[y0:y1, x0:x1]
    if sub.size == 0:
        return []

    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    cyan = cv2.inRange(hsv, (92, 145, 160), (106, 255, 255))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    cnts, _ = cv2.findContours(cv2.morphologyEx(cyan, cv2.MORPH_CLOSE, kernel), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    hits: list[NameplateHit] = []
    sh, sw = sub.shape[:2]
    for c in cnts:
        bx, by, bw, bh = cv2.boundingRect(c)
        d = max(bw, bh)
        if not (min_diameter <= d <= max_diameter):
            continue
        aspect = bw / max(1.0, float(bh))
        if not (0.74 <= aspect <= 1.35):
            continue
        pad = max(2, d // 8)
        px0 = max(0, bx - pad)
        py0 = max(0, by - pad)
        px1 = min(sw, bx + bw + pad)
        py1 = min(sh, by + bh + pad)
        patch = sub[py0:py1, px0:px1]
        if patch.shape[0] < d or patch.shape[1] < d:
            continue
        rt = cv2.resize(tmpl_bgr, (d, d), interpolation=cv2.INTER_AREA)
        rm = cv2.resize(tmpl_mask, (d, d), interpolation=cv2.INTER_NEAREST)
        res = cv2.matchTemplate(patch, rt, cv2.TM_CCOEFF_NORMED, mask=rm)
        _, mx, _, loc = cv2.minMaxLoc(res)
        if not np.isfinite(mx) or float(mx) < min_score:
            continue
        fx = x0 + px0 + loc[0]
        fy = y0 + py0 + loc[1]
        cx_new = fx + d * 0.5
        cy_new = fy + d * 0.5
        if _in_minimap_box(cx_new, cy_new, fw, fh):
            continue
        if any(abs(cx_new - h.cx) <= 14.0 and abs(cy_new - h.cy) <= 14.0 for h in hits):
            continue
        hits.append(NameplateHit(
            cx=cx_new,
            cy=cy_new,
            diameter=float(d),
            score=round(float(mx), 3),
            bbox=(int(fx), int(fy), int(d), int(d)),
        ))

    center_x = fw * 0.5
    hits.sort(key=lambda h: (abs(h.cx - center_x), -h.diameter, -h.score))
    return hits


def _has_empty_hp_trough_right(sub: np.ndarray, bx: int, by: int, bw: int, bh: int) -> int:
    """检查候选块右侧是否紧连一条暗灰低饱和的「空血条槽」（区分残血最后一点点血条 vs 锁定米字星）。
    返回检测到的空槽像素宽度（>=32 视为真实空血条槽，0 表示不是血条槽）。"""
    sh, sw = sub.shape[:2]
    tx0 = bx + bw + 1
    tx1 = min(sw, tx0 + 72)
    ty0 = max(0, by)
    ty1 = min(sh, by + max(3, min(14, bh)))
    if (tx1 - tx0) < 32 or (ty1 - ty0) < 3:
        return 0
    strip = sub[ty0:ty1, tx0:tx1]
    b_ch = strip[:, :, 0].astype(np.int16)
    g_ch = strip[:, :, 1].astype(np.int16)
    r_ch = strip[:, :, 2].astype(np.int16)
    vmax = np.maximum(np.maximum(b_ch, g_ch), r_ch)
    vmin = np.minimum(np.minimum(b_ch, g_ch), r_ch)
    # 血条空槽为深灰/暗黑低饱和水平条（V<=132 且 色彩极差<=40，兼容半透明/特效轻微遮挡）
    dark_col = ((vmax <= 132) & ((vmax - vmin) <= 40)).mean(axis=0) >= 0.58
    # 统计从左端起的连续暗槽长度（允许 3px 容差）
    run = 0
    gaps = 0
    for ok in dark_col:
        if ok:
            run += 1
            gaps = 0
        else:
            gaps += 1
            if gaps > 3:
                break
    if run < 24:
        return 0
    # 槽体必须明显比正上方或正下方 3px 背景更暗（排除纯黑夜空/暗岩壁误判）
    trough_v = float(vmax[:, :run].mean())
    above_v = float(sub[max(0, ty0 - 4):max(1, ty0 - 1), tx0:tx0 + run].max(axis=2).mean()) if ty0 >= 4 else trough_v
    below_v = float(sub[min(sh - 1, ty1 + 1):min(sh, ty1 + 4), tx0:tx0 + run].max(axis=2).mean()) if ty1 + 4 <= sh else trough_v
    if max(above_v - trough_v, below_v - trough_v) < 15.0:
        return 0
    return int(run)


def detect_enemy_hp_bars(
    frame: np.ndarray,
    *,
    roi: tuple[float, float, float, float] | None = None,
) -> list[HpBarHit]:
    """检测进战后的敌方血条（基于实机粉红->正红垂直渐变特征：B≈G, 上半粉红 G≈155 -> 下半正红 G≈60），
    结合血条高度比例精确反推满血槽宽度与剩余血量比，彻底抗红光特效误报。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return []
    fh, fw = frame.shape[:2]
    if roi is not None and fw >= 640 and fh >= 360:
        x0 = max(0, int(round(fw * roi[0])))
        y0 = max(0, int(round(fh * roi[1])))
        x1 = min(fw, int(round(fw * roi[2])))
        y1 = min(fh, int(round(fh * roi[3])))
    else:
        # 默认全屏时直接裁掉底部纯 HUD 死区（左下角 + 角色血条 + 右下技能栏），减小整帧计算开销
        x0, y0, x1, y1 = 0, 0, fw, (int(round(fh * 0.88)) if fh >= 360 else fh)
    sub = frame[y0:y1, x0:x1]
    if sub.size == 0:
        return []

    sh, sw = sub.shape[:2]
    sb = sub[:, :, 0].astype(np.int16)
    sg = sub[:, :, 1].astype(np.int16)
    sr = sub[:, :, 2].astype(np.int16)
    # 实机粉红+正红血条通道（收紧宽度与渐变门槛，杜绝花草/红字/光点误判血条导致打空气）
    pr_mask = ((sr >= 182) & ((sr - sg) >= 52) & (np.abs(sb - sg) <= 24)).astype(np.uint8) * 255
    pr_mask = cv2.morphologyEx(pr_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 1)))
    cnts, _ = cv2.findContours(pr_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    rg_diff = sr - sg
    rb_diff = sr - sb
    hits: list[HpBarHit] = []
    for c in cnts:
        bx, by, bw, bh = cv2.boundingRect(c)
        if not (3 <= bh <= 22) or bw < 6:
            continue
        aspect = bw / max(1.0, float(bh))
        fill = cv2.contourArea(c) / max(1.0, float(bw * bh))
        if fill < 0.58:
            continue
        # 残血极短红段（bw < 24）不再依赖右侧透明空槽；只要呈规整红条矩形（aspect >= 0.55）并过深红渐变校验即放行
        if bw < 24:
            if aspect < 0.55:
                continue
        elif aspect < 2.8:
            continue
        # 1) 垂直粉红->正红渐变 + 底部正红饱和度校验：
        #    实机血条上半粉红(G≈155)->下半正红(G≈66, R-G≈130~160, R-B≈125~160)；
        #    红花/泛红皮肤只有浅粉红、缺少深红通道（bot_g>115, p90_rg<100, 深红像素占比≈0），在此直接过滤。
        band_h = max(1, bh // 3)
        top_g = float(sg[by:by + band_h, bx:bx + bw].mean())
        bot_g = float(sg[by + bh - band_h:by + bh, bx:bx + bw].mean())
        top_r = float(sr[by:by + band_h, bx:bx + bw].mean())
        min_dg = 42.0 if bw < 24 else 45.0
        min_tr = 195.0 if bw < 24 else 200.0
        if (top_g - bot_g) < min_dg or top_r < min_tr or bot_g > 108.0:
            continue
        roi_r = sr[by:by + bh, bx:bx + bw]
        roi_rg = rg_diff[by:by + bh, bx:bx + bw]
        roi_rb = rb_diff[by:by + bh, bx:bx + bw]
        p90_rg = float(np.percentile(roi_rg, 90))
        p90_rb = float(np.percentile(roi_rb, 90))
        if p90_rg < 115.0 or p90_rb < 105.0:
            continue
        deep_red_frac = float(((roi_r >= 175) & (roi_rg >= 105) & (roi_rb >= 95)).mean())
        if deep_red_frac < 0.20:
            continue
        # 2) 上下边缘锐度校验：血条内部红度显著高于正上方/正下方 2px 场景背景
        bar_rg = float(roi_rg.mean())
        edge_drops: list[float] = []
        if by >= 3:
            edge_drops.append(bar_rg - float(rg_diff[by - 3:by - 1, bx:bx + bw].mean()))
        if by + bh + 3 <= sh:
            edge_drops.append(bar_rg - float(rg_diff[by + bh + 1:by + bh + 3, bx:bx + bw].mean()))
        if edge_drops and max(edge_drops) < (24.0 if bw < 24 else 26.0):
            continue

        fx = x0 + bx
        fy = y0 + by
        # 3) 按血条高度与标准槽长宽比反推完整血条槽宽（大血条 236×10 -> 23.6×bh，远距小血条 127×5 -> 25.4×bh，削去左右半圆帽约 4px）
        is_top_boss_bar = (
            fw >= 640 and fh >= 360
            and (0.28 * fw <= fx <= 0.65 * fw)
            and (0.04 * fh <= fy <= 0.14 * fh)
            and bw >= int(0.18 * fw)
            and bh >= 12
            and aspect >= 10.0
            and fill >= 0.70
        )
        if is_top_boss_bar:
            total_w = max(bw, int(round(0.30 * fw)))
        else:
            # 实机大血条 10px 高对应满槽 236px（净槽 228px），小血条 5px 高对应满槽 127px
            cap_trim = 8 if bh >= 8 else 2
            est_full = int(round(bh * (23.6 if bh >= 8 else 25.0))) - cap_trim
            total_w = max(bw, est_full)
        ratio = max(0.0, min(1.0, float(bw) / float(max(1, total_w))))
        h_cx = fx + total_w * 0.5
        h_cy = fy + bh * 0.5
        if _in_minimap_box(h_cx, h_cy, fw, fh):
            continue
        hits.append(HpBarHit(
            cx=h_cx,
            cy=h_cy,
            width=int(bw),
            total_width=int(total_w),
            hp_ratio=round(ratio, 3),
            bbox=(int(fx), int(fy), int(bw), int(bh)),
        ))
    center_x = fw * 0.5
    hits.sort(key=lambda h: (abs(h.cx - center_x), -h.total_width))
    return hits


def read_nameplate_species_ocr(frame: np.ndarray, hit: NameplateHit, ocr_engine) -> str:
    """按需极小 ROI 微 OCR：仅对青蓝环左下方名字区域做 2× 放大识别，单次 ~5-8ms。"""
    if frame is None or ocr_engine is None or hit.diameter < 18:
        return ''
    fh, fw = frame.shape[:2]
    d = hit.diameter
    x0 = max(0, int(round(hit.cx - 2.6 * d)))
    x1 = min(fw, int(round(hit.cx + 0.35 * d)))
    y0 = max(0, int(round(hit.cy + 0.45 * d)))
    y1 = min(fh, int(round(hit.cy + 1.45 * d)))
    if x1 - x0 < 16 or y1 - y0 < 10:
        return ''
    crop = frame[y0:y1, x0:x1]
    up = cv2.resize(crop, (crop.shape[1] * 2, crop.shape[0] * 2), interpolation=cv2.INTER_CUBIC)
    try:
        boxes = ocr_engine.ocr(up, box=None) or []
    except Exception:
        return ''
    parts = [str(getattr(b, 'name', '') or '').strip() for b in boxes if float(getattr(b, 'confidence', 0) or 0) >= 0.5]
    return ''.join(parts)


def detect_hostile_red_nameplates(
    frame: np.ndarray,
    *,
    roi: tuple[float, float, float, float] | None = None,
) -> list[NameplateHit]:
    """检测暗紫森林/雾效下中远距离敌对奇波头顶的红色 Lv/三角警示名牌 + 下方白色物种名。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return []
    fh, fw = frame.shape[:2]
    if roi is not None and fw >= 640 and fh >= 360:
        x0 = max(0, int(round(fw * roi[0])))
        y0 = max(0, int(round(fh * roi[1])))
        x1 = min(fw, int(round(fw * roi[2])))
        y1 = min(fh, int(round(fh * roi[3])))
    else:
        # 默认全屏时直接裁掉底部纯 HUD 死区（左下角 + 角色血条 + 右下技能栏），减小整帧计算开销
        x0, y0, x1, y1 = 0, 0, fw, (int(round(fh * 0.88)) if fh >= 360 else fh)
    sub = frame[y0:y1, x0:x1]
    if sub.size == 0:
        return []
    sb = sub[:, :, 0].astype(np.int16)
    sg = sub[:, :, 1].astype(np.int16)
    sr = sub[:, :, 2].astype(np.int16)
    # 红色警示/等级文字相对紫树/蓝雾/金宠具备显著的 R>B 且 R>G 优势
    rm = ((sr - sb >= 35) & (sr - sg >= 25) & (sr >= 115)).astype(np.uint8) * 255
    rm = cv2.morphologyEx(rm, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 3)))
    cnts, _ = cv2.findContours(rm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return []
    sub_hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    white = cv2.inRange(sub_hsv, (0, 0, 175), (180, 70, 255))
    sh, sw = sub.shape[:2]
    hits: list[NameplateHit] = []
    for c in cnts:
        bx, by, bw, bh = cv2.boundingRect(c)
        if not (18 <= bw <= 135 and 5 <= bh <= 22 and bw / max(1.0, float(bh)) >= 2.0):
            continue
        wy0, wy1 = min(sh, by + bh), min(sh, by + bh + 28)
        wx0, wx1 = max(0, bx - 6), min(sw, bx + bw + 32)
        if wy1 <= wy0 or wx1 <= wx0:
            continue
        w_cnt = int(np.count_nonzero(white[wy0:wy1, wx0:wx1]))
        if w_cnt < 14:
            continue
        fx = x0 + bx
        fy = y0 + by
        r_cx = fx + bw * 0.5
        r_cy = fy + bh * 0.5
        if _in_minimap_box(r_cx, r_cy, fw, fh):
            continue
        hits.append(NameplateHit(
            cx=r_cx,
            cy=r_cy,
            diameter=float(max(18.0, min(52.0, bw * 0.55))),
            score=round(min(1.0, w_cnt / 120.0), 3),
            bbox=(int(fx), int(fy), int(bw), int(bh + 18)),
        ))
    center_x = fw * 0.5
    hits.sort(key=lambda h: (abs(h.cx - center_x), -h.diameter))
    return hits


_LOCKON_STAR_CACHE: tuple[np.ndarray, np.ndarray] | None = None


def _load_lockon_star_template() -> tuple[np.ndarray, np.ndarray] | None:
    global _LOCKON_STAR_CACHE
    if _LOCKON_STAR_CACHE is not None:
        return _LOCKON_STAR_CACHE
    p = Path(__file__).resolve().parents[2] / 'assets' / 'map' / 'lockon_star_tpl.png'
    if not p.is_file():
        return None
    img = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if img is None or img.ndim != 3 or img.shape[2] < 4:
        return None
    wh = np.min(img[:, :, :3], axis=2).astype(np.float32)
    mask = img[:, :, 3] > 128
    if not mask.any():
        return None
    _LOCKON_STAR_CACHE = (wh, mask)
    return _LOCKON_STAR_CACHE


def _match_lockon_star_tpl(sub: np.ndarray, cx: float, cy: float, bw: int, bh: int) -> float:
    tpl = _load_lockon_star_template()
    if tpl is None:
        return 1.0
    t_wh, t_mask = tpl
    th, tw = t_wh.shape
    sh, sw = sub.shape[:2]
    half = max(10, int(round(max(bw, bh) * 0.68)))
    x0, y0 = int(round(cx)) - half, int(round(cy)) - half
    x1, y1 = int(round(cx)) + half + 1, int(round(cy)) + half + 1
    if x0 < 0 or y0 < 0 or x1 > sw or y1 > sh:
        return 0.0
    patch = cv2.resize(sub[y0:y1, x0:x1], (tw, th), interpolation=cv2.INTER_AREA)
    p_wh = np.min(patch, axis=2).astype(np.float32)
    pw = p_wh[t_mask]
    tw_v = t_wh[t_mask]
    pw_m = pw - pw.mean()
    tw_m = tw_v - tw_v.mean()
    denom = float(np.linalg.norm(pw_m) * np.linalg.norm(tw_m))
    if denom < 1e-5:
        return 0.0
    return float(np.dot(pw_m, tw_m) / denom)


def detect_lockon_star(
    frame: np.ndarray,
    *,
    roi: tuple[float, float, float, float] | None = None,
) -> list[NameplateHit]:
    """检测鼠标中键自动索敌后的白色米字星 + 四象限红光晕锁定标记（<0.5ms，不受半透明和紫树干扰）。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return []
    fh, fw = frame.shape[:2]
    if roi is not None and fw >= 640 and fh >= 360:
        x0 = max(0, int(round(fw * roi[0])))
        y0 = max(0, int(round(fh * roi[1])))
        x1 = min(fw, int(round(fw * roi[2])))
        y1 = min(fh, int(round(fh * roi[3])))
    else:
        # 默认全屏时直接裁掉底部纯 HUD 死区（左下角 + 角色血条 + 右下技能栏），减小整帧计算开销
        x0, y0, x1, y1 = 0, 0, fw, (int(round(fh * 0.88)) if fh >= 360 else fh)
    sub = frame[y0:y1, x0:x1]
    if sub.size == 0:
        return []
    sh, sw = sub.shape[:2]
    white = ((sub[:, :, 0] >= 240) & (sub[:, :, 1] >= 240) & (sub[:, :, 2] >= 245)).astype(np.uint8) * 255
    n, _, st, cen = cv2.connectedComponentsWithStats(white, 8)
    if n <= 1:
        return []
    sb = sub[:, :, 0].astype(np.int16)
    sg = sub[:, :, 1].astype(np.int16)
    sr = sub[:, :, 2].astype(np.int16)
    red_glow = (sr - sb >= 32) & (sr - sg >= 24) & (sr >= 135) & (white == 0)

    hits: list[NameplateHit] = []
    f_break_checked = False
    f_break_box: tuple[int, int, int, int] | None = None
    for i in range(1, n):
        bx = int(st[i, cv2.CC_STAT_LEFT])
        by = int(st[i, cv2.CC_STAT_TOP])
        bw = int(st[i, cv2.CC_STAT_WIDTH])
        bh = int(st[i, cv2.CC_STAT_HEIGHT])
        area = int(st[i, cv2.CC_STAT_AREA])
        # 稳态米字星约 14~45px，刚锁定大闪烁瞬间星芒可达 ~180px
        if not (10 <= bw <= 180 and 10 <= bh <= 180 and 36 <= area <= 2400):
            continue
        aspect = bw / max(1.0, float(bh))
        if not (0.65 <= aspect <= 1.55):
            continue
        fill = area / max(1.0, float(bw * bh))
        if not (0.04 <= fill <= 0.48):
            continue
        cx, cy = float(cen[i][0]), float(cen[i][1])
        tpl_score = _match_lockon_star_tpl(sub, cx, cy, bw, bh)
        if tpl_score < 0.62:
            continue
        rx0, ry0 = max(0, int(cx - 30)), max(0, int(cy - 30))
        rx1, ry1 = min(sw, int(cx + 30)), min(sh, int(cy + 30))
        patch_rg = red_glow[ry0:ry1, rx0:rx1]
        rg_cnt = int(np.count_nonzero(patch_rg))
        # 实机近/远距稳态星周围红晕可达 45~120px；若形状高度匹配实机模板(>=0.68)，放宽红晕门槛
        min_rg = 45 if tpl_score >= 0.68 else 75
        if rg_cnt < min_rg:
            continue
        h_mid, w_mid = patch_rg.shape[0] // 2, patch_rg.shape[1] // 2
        quads = int(np.count_nonzero(patch_rg[:h_mid, :w_mid]) >= 6) \
            + int(np.count_nonzero(patch_rg[:h_mid, w_mid:]) >= 6) \
            + int(np.count_nonzero(patch_rg[h_mid:, :w_mid]) >= 6) \
            + int(np.count_nonzero(patch_rg[h_mid:, w_mid:]) >= 6)
        if quads < 4:
            continue
        # 径向光晕衰减校验：过滤全屏红白大招特效；若形状高度匹配实机星标模板(>=0.68)，允许在奇波红圈预警内继续保真锁定
        ox0, oy0 = max(0, int(cx - 46)), max(0, int(cy - 46))
        ox1, oy1 = min(sw, int(cx + 46)), min(sh, int(cy + 46))
        outer_area = max(1, (ox1 - ox0) * (oy1 - oy0) - patch_rg.size)
        if outer_area >= 400 and tpl_score < 0.68:
            outer_cnt = max(0, int(np.count_nonzero(red_glow[oy0:oy1, ox0:ox1])) - rg_cnt)
            inner_ratio = rg_cnt / max(1.0, float(patch_rg.size))
            outer_ratio = outer_cnt / float(outer_area)
            if outer_ratio > 0.30 and inner_ratio < outer_ratio * 1.45:
                continue
        # 排除残血最后一点点血条被误判为米字星：若右侧紧连暗灰空血条槽，则它是残血血条而非锁定星
        if bh <= 26 and _has_empty_hp_trough_right(sub, bx, by, bw, min(bh, 14)) >= 24:
            continue
        fx = x0 + bx
        fy = y0 + by
        s_cx = x0 + cx
        s_cy = y0 + cy
        # 仅当固定位置的「[F] 失衡击破」实际亮起时，精确排除其横幅及底部小段发光区，平时零屏蔽、不误伤正常八角星
        if (fw * (1250.0 / 1920.0) <= s_cx <= fw * (1530.0 / 1920.0)
                and fh * (615.0 / 1080.0) <= s_cy <= fh * (695.0 / 1080.0)):
            if not f_break_checked:
                f_break_checked = True
                fb_ok, _, f_break_box = detect_f_break_prompt(frame)
                if not fb_ok:
                    f_break_box = None
            if f_break_box is not None:
                fbx, fby, fbw, fbh = f_break_box
                sx_f, sy_f = fw / 1920.0, fh / 1080.0
                if ((fbx - 8.0 * sx_f) <= s_cx <= (fbx + fbw + 8.0 * sx_f)
                        and (fby - 4.0 * sy_f) <= s_cy <= (fby + fbh + 22.0 * sy_f)):
                    continue
        if _in_minimap_box(s_cx, s_cy, fw, fh):
            continue
        d = float(max(bw, bh))
        hits.append(NameplateHit(
            cx=s_cx,
            cy=s_cy,
            diameter=d,
            score=round(min(1.0, rg_cnt / 180.0), 3),
            bbox=(int(fx - 6), int(fy - 6), int(bw + 12), int(bh + 12)),
        ))
    center_x = fw * 0.5
    center_y = fh * 0.5
    hits.sort(key=lambda h: (math.hypot(h.cx - center_x, h.cy - center_y), -h.score))
    return hits


@dataclass(frozen=True)
class SkillReadiness:
    """右下角技能槽实时冷却/充能观测（True=就绪，False=冷却/未充能，None=无法判定/保守放行）。"""
    q_ready: bool | None = None
    e_ready: bool | None = None
    r_ready: bool | None = None
    hud_visible: bool = True

    def is_blocked(self, key: str) -> bool:
        k = key.lower()
        if k == "q":
            return self.q_ready is False
        if k == "e":
            return self.e_ready is False
        if k == "r":
            return self.r_ready is False
        return False


def read_e_button_brightness(frame: np.ndarray) -> float | None:
    """读取右下角 E 技能按钮圆盘内部平均亮度 V（<0.1ms），用于施放前后变暗差分防吞键校验。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return None
    fh, fw = frame.shape[:2]
    if fw < 640 or fh < 360:
        return None
    cx = int(round(fw * 0.9070))
    cy = int(round(fh * 0.9134))
    rad = max(12, int(round(fh * 0.0356)))
    x0, y0 = max(0, cx - rad), max(0, cy - rad)
    x1, y1 = min(fw, cx + rad + 1), min(fh, cy + rad + 1)
    if x1 - x0 < rad or y1 - y0 < rad:
        return None
    patch = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    v_ch = patch[:, :, 2]
    yy, xx = np.ogrid[:patch.shape[0], :patch.shape[1]]
    dx = xx - (cx - x0)
    dy = yy - (cy - y0)
    btn_m = (dx * dx + dy * dy) <= (rad * 0.92) ** 2
    if not np.any(btn_m):
        return None
    return float(np.mean(v_ch[btn_m]))


def read_skill_readiness(frame: np.ndarray, *, ocr_engine=None) -> SkillReadiness:
    """自研技能冷却/充能读取（零模板，按实机 16:9 截图精标）：
    - Q / R：未充满时外环为蓝色逆时针进度环，充满后整圈外环转为纯白光圈（四象限均衡闭合）；
      以纯白光圈闭合度判定是否充满可按（w_ratio >= 0.28 且四象限均衡 -> True，w_ratio <= 0.08 -> False）；
    - E：检测按钮正中央白色冷却数字笔画 + 顺时针半透明黑色冷却遮罩低分位压暗（v_p25 <= 135）；
      当传入 ocr_engine 且疑似命中冷却数字时，对中心极小裁剪区做一次按需微 OCR 复核（正常就绪时零额外开销）。
    """
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return SkillReadiness()
    fh, fw = frame.shape[:2]
    if fw < 640 or fh < 360:
        return SkillReadiness()

    # 基于实机 16:9 截图精标的右下角 Q/E/R 按钮中心与半径
    slots = {
        "q": (0.8564, 0.9134, 0.0356),
        "e": (0.9070, 0.9134, 0.0356),
        "r": (0.9580, 0.9134, 0.0356),
    }
    ox_base, oy_base = int(fw * 0.80), int(fh * 0.83)
    hsv_br = cv2.cvtColor(frame[oy_base:, ox_base:], cv2.COLOR_BGR2HSV)
    sh, sw = hsv_br.shape[:2]
    res: dict[str, bool | None] = {"q": None, "e": None, "r": None}
    # 检查右下技能按键字母白标区（y≈0.955..0.985, x≈0.84..0.97）是否存在高亮按键字符，判断大招动画是否隐藏了全部 UI
    key_strip = hsv_br[int(fh * 0.945) - oy_base:int(fh * 0.985) - oy_base, int(fw * 0.84) - ox_base:int(fw * 0.97) - ox_base]
    key_white = int(np.count_nonzero((key_strip[:, :, 2] >= 200) & (key_strip[:, :, 1] <= 55))) if key_strip.size else 0
    hud_visible = key_white >= max(18, int(28 * (fh / 1080.0) ** 2))
    if not hud_visible:
        return SkillReadiness(q_ready=None, e_ready=None, r_ready=None, hud_visible=False)

    for k, (cx_r, cy_r, rad_r) in slots.items():
        cx = int(round(fw * cx_r)) - ox_base
        cy = int(round(fh * cy_r)) - oy_base
        rad = max(12, int(round(fh * rad_r)))
        pad = int(round(rad * 1.18)) + 2
        x0, y0 = max(0, cx - pad), max(0, cy - pad)
        x1, y1 = min(sw, cx + pad + 1), min(sh, cy + pad + 1)
        if x1 - x0 < rad or y1 - y0 < rad:
            continue
        patch = hsv_br[y0:y1, x0:x1]
        h_ch, s_ch, v_ch = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        yy, xx = np.ogrid[:patch.shape[0], :patch.shape[1]]
        dx = xx - (cx - x0)
        dy = yy - (cy - y0)
        dist2 = dx * dx + dy * dy
        inner_m = dist2 <= (rad * 0.65) ** 2
        if not np.any(inner_m):
            continue
        v_in = v_ch[inner_m]
        # 画面极暗或无技能图标（过场/飞行/纯暗背景）直接返回 None，绝不误拦截技能
        if float(v_ch.max()) < 120.0 or float(v_in.std()) < 22.0:
            continue

        if k in ("q", "r"):
            # Q/R：充能满后外环由蓝色进度环变为完整纯白光圈（V>=218, S<=48）；
            # 直接用整环纯白像素占比 + 上下左右四象限均衡校验（零循环、零固定采点）
            ring_m = (dist2 >= (rad * 0.84) ** 2) & (dist2 <= (rad * 1.08) ** 2)
            ring_tot = int(np.count_nonzero(ring_m))
            if ring_tot < 20:
                continue
            white_ring = (v_ch >= 218) & (s_ch <= 48) & ring_m
            w_ratio = float(np.count_nonzero(white_ring)) / float(ring_tot)
            # 四象限均衡校验：确保是完整闭合白光圈而非单侧高光反光
            q_masks = (
                ring_m & (dx >= 0) & (dy < 0),
                ring_m & (dx < 0) & (dy < 0),
                ring_m & (dx < 0) & (dy >= 0),
                ring_m & (dx >= 0) & (dy >= 0),
            )
            w_quads = sum(
                1 for qm in q_masks
                if int(np.count_nonzero(qm)) >= 4
                and (float(np.count_nonzero(white_ring & qm)) / float(np.count_nonzero(qm))) >= 0.20
            )
            if w_ratio >= 0.28 and w_quads == 4:
                res[k] = True
            elif w_ratio <= 0.08:
                res[k] = False
        else:
            # E 技能：正中央纯白粗体冷却数字（居中单/双位数字笔画）+ 顺时针黑罩导致的低分位变暗
            # 提高纯白阈值并校验连通域笔画填充率，避免角色技能图标自身的细白线条被误判为冷却数字
            btn_m = dist2 <= (rad * 0.92) ** 2
            v_p25 = float(np.percentile(v_ch[btn_m], 25))
            c_rad = max(8, int(round(rad * 0.58)))
            cx_l, cy_l = cx - x0, cy - y0
            cx0, cy0 = max(0, cx_l - c_rad), max(0, cy_l - c_rad)
            cx1, cy1 = min(patch.shape[1], cx_l + c_rad + 1), min(patch.shape[0], cy_l + c_rad + 1)
            c_patch_v = v_ch[cy0:cy1, cx0:cx1]
            c_patch_s = s_ch[cy0:cy1, cx0:cx1]
            w_digit = ((c_patch_v >= 235) & (c_patch_s <= 35)).astype(np.uint8) * 255
            n_cc, _, st_cc, cen_cc = cv2.connectedComponentsWithStats(w_digit, 8)
            has_center_digit = False
            min_dh = max(8, int(round(rad * 0.30)))
            max_dh = max(12, int(round(rad * 0.55)))
            max_dw = max(6, int(round(rad * 0.42)))
            local_cx, local_cy = float(cx_l - cx0), float(cy_l - cy0)
            for idx in range(1, n_cc):
                bw_c = int(st_cc[idx, cv2.CC_STAT_WIDTH])
                bh_c = int(st_cc[idx, cv2.CC_STAT_HEIGHT])
                area_c = int(st_cc[idx, cv2.CC_STAT_AREA])
                fill_c = float(area_c) / float(max(1, bw_c * bh_c))
                ccx, ccy = float(cen_cc[idx][0]), float(cen_cc[idx][1])
                if (min_dh <= bh_c <= max_dh and 2 <= bw_c <= max_dw and area_c >= 20
                        and fill_c >= 0.28
                        and abs(ccx - local_cx) <= rad * 0.22 and abs(ccy - local_cy) <= rad * 0.22):
                    has_center_digit = True
                    break
            if has_center_digit and v_p25 <= 135.0:
                is_confirmed_cd = True
                if ocr_engine is not None:
                    # 仅在命中疑似冷却数字笔画且暗罩成立时按需微 OCR 复核（~80x80 极小裁剪，正常就绪时零开销）
                    fx0 = max(0, ox_base + x0 + cx0)
                    fy0 = max(0, oy_base + y0 + cy0)
                    fx1 = min(fw, ox_base + x0 + cx1)
                    fy1 = min(fh, oy_base + y0 + cy1)
                    if fx1 - fx0 >= 12 and fy1 - fy0 >= 12:
                        crop_e = frame[fy0:fy1, fx0:fx1]
                        up_e = cv2.resize(
                            crop_e,
                            (crop_e.shape[1] * 2, crop_e.shape[0] * 2),
                            interpolation=cv2.INTER_CUBIC,
                        )
                        try:
                            e_boxes = ocr_engine.ocr(up_e, box=None) or []
                            e_txt = "".join(
                                str(getattr(b, "name", "") or "").strip()
                                for b in e_boxes
                                if float(getattr(b, "confidence", 0) or 0) >= 0.45
                            )
                            # 若 OCR 识别出非空文本但完全不含数字，说明是技能图标自带白色图案而非冷却倒计时
                            if e_txt and not any(ch.isdigit() for ch in e_txt):
                                is_confirmed_cd = False
                        except Exception:
                            pass
                res[k] = not is_confirmed_cd
            else:
                # 仅在明确出现“中央冷却倒计时数字 + 顺时针暗罩”时才判 E 冷却；其余视作就绪，避免深色/亮色技能图标长期返回 None 不放 E
                res[k] = True
    return SkillReadiness(q_ready=res["q"], e_ready=res["e"], r_ready=res["r"], hud_visible=hud_visible)


@dataclass(frozen=True)
class PartySlotStatus:
    """右侧队伍栏单个角色槽位实时状态（基于 16:9 实机纯客户区精标，后台角色同样可读）。"""
    slot: int
    hp_ratio: float      # 白色血条比例 [0.0, 1.0]
    r_charge: float      # 血条下方蓝色大招充能比例 [0.0, 1.0]
    q_charge: float      # 头像右下角红色 Q 充能环比例 [0.0, 1.0]

    @property
    def r_ready(self) -> bool:
        return self.r_charge >= 0.95

    @property
    def q_ready(self) -> bool:
        return self.q_charge >= 0.94


def read_party_status(frame: np.ndarray) -> list[PartySlotStatus]:
    """实时读取右侧 1/2/3 角色槽位的血量（白条）、大招 R 充能（蓝条）与 Q 充能（头像右下角红环），耗时 <0.3ms。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return []
    fh, fw = frame.shape[:2]
    if fw < 640 or fh < 360:
        return []

    rx0, ry0 = int(round(fw * 0.870)), int(round(fh * 0.220))
    rx1, ry1 = min(fw, int(round(fw * 0.980))), min(fh, int(round(fh * 0.440)))
    sub = frame[ry0:ry1, rx0:rx1]
    if sub.size == 0:
        return []
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    sh, sw = hsv.shape[:2]

    # 16:9 纯客户区实机精标坐标（等距步进 Δy = 0.0787 * fh）
    hp_x0 = max(0, int(round(fw * 0.8778)) - rx0)
    hp_x1 = min(sw, int(round(fw * 0.9228)) - rx0)
    r_x0 = max(0, int(round(fw * 0.8971)) - rx0)
    r_x1 = min(sw, int(round(fw * 0.9228)) - rx0)
    q_cx = int(round(fw * 0.9577)) - rx0
    q_rad = max(6.0, fh * 0.0125)

    out: list[PartySlotStatus] = []
    for slot, hp_yr, r_yr, q_yr in (
        (1, 0.2436, 0.2498, 0.2467),
        (2, 0.3219, 0.3298, 0.3254),
        (3, 0.4011, 0.4081, 0.4041),
    ):
        # 1) 白色血条：统计垂直中心 5px 带内每列是否存在纯白血条像素
        hy0 = max(0, int(round(fh * hp_yr)) - ry0 - 1)
        hy1 = min(sh, hy0 + max(4, int(round(fh * 0.0055))))
        hp_strip = hsv[hy0:hy1, hp_x0:hp_x1]
        if hp_strip.size > 0 and hp_x1 > hp_x0:
            w_cols = np.any((hp_strip[:, :, 2] >= 220) & (hp_strip[:, :, 1] <= 35), axis=0)
            hp_ratio = float(np.count_nonzero(w_cols)) / float(hp_x1 - hp_x0)
        else:
            hp_ratio = 0.0

        # 2) 蓝色大招充能条：紧贴血条下方，统计每列是否存在高饱和青蓝像素
        by0 = max(0, int(round(fh * r_yr)) - ry0 - 1)
        by1 = min(sh, by0 + max(4, int(round(fh * 0.0055))))
        r_strip = hsv[by0:by1, r_x0:r_x1]
        if r_strip.size > 0 and r_x1 > r_x0:
            b_cols = np.any(
                (r_strip[:, :, 0] >= 88) & (r_strip[:, :, 0] <= 128)
                & (r_strip[:, :, 1] >= 80) & (r_strip[:, :, 2] >= 140),
                axis=0,
            )
            r_charge = float(np.count_nonzero(b_cols)) / float(r_x1 - r_x0)
        else:
            r_charge = 0.0

        # 3) 头像右下角红色 Q 充能环：按连续圆环掩膜统计红环覆盖率
        q_cy = int(round(fh * q_yr)) - ry0
        pad = int(round(q_rad)) + 3
        qy0, qy1 = max(0, q_cy - pad), min(sh, q_cy + pad + 1)
        qx0, qx1 = max(0, q_cx - pad), min(sw, q_cx + pad + 1)
        q_patch = hsv[qy0:qy1, qx0:qx1]
        if q_patch.size > 0:
            yy, xx = np.ogrid[:q_patch.shape[0], :q_patch.shape[1]]
            dist = np.sqrt((xx - (q_cx - qx0)) ** 2 + (yy - (q_cy - qy0)) ** 2)
            ring_m = (dist >= q_rad - 0.75) & (dist <= q_rad + 0.75)
            ring_tot = int(np.count_nonzero(ring_m))
            if ring_tot >= 12:
                red_m = (((q_patch[:, :, 0] <= 12) | (q_patch[:, :, 0] >= 168))
                         & (q_patch[:, :, 1] >= 110) & (q_patch[:, :, 2] >= 140) & ring_m)
                q_charge = float(np.count_nonzero(red_m)) / float(ring_tot)
            else:
                q_charge = 0.0
        else:
            q_charge = 0.0

        out.append(PartySlotStatus(
            slot=slot,
            hp_ratio=round(min(1.0, max(0.0, hp_ratio)), 3),
            r_charge=round(min(1.0, max(0.0, r_charge)), 3),
            q_charge=round(min(1.0, max(0.0, q_charge)), 3),
        ))
    return out


@dataclass(frozen=True)
class ComboObservation:
    """连击 UI 观测结果：combo_active 表示处于战斗连击态，hit_confirmed 表示连击数字刚跳变（技能/普攻命中）。"""
    combo_active: bool
    hit_confirmed: bool
    glyph_pixels: int
    diff_ratio: float
    box: tuple[int, int, int, int] | None = None


_COMBO_TPL_CACHE: dict[tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray | None]] = {}


def detect_combo_label(frame: np.ndarray) -> tuple[bool, float, tuple[int, int, int, int] | None]:
    """检测右侧中上方固定位置「COMBO」连击标志（白字二值 + Sobel 边缘模板匹配，<0.3ms/帧）。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return False, 0.0, None
    fh, fw = frame.shape[:2]
    if fw < 640 or fh < 360:
        return False, 0.0, None
    sx, sy = fw / 1920.0, fh / 1080.0
    key = (fw, fh)
    tpl_pair = _COMBO_TPL_CACHE.get(key)
    if tpl_pair is None:
        from pathlib import Path
        import sys as _sys
        cands = [
            Path(__file__).resolve().parents[2] / "assets" / "map" / "combo_label_1080p.png",
            Path.cwd() / "assets" / "map" / "combo_label_1080p.png",
        ]
        mp = getattr(_sys, "_MEIPASS", None)
        if mp:
            cands.insert(0, Path(mp) / "assets" / "map" / "combo_label_1080p.png")
        raw = None
        for p in cands:
            if p.is_file():
                raw = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
                if raw is not None:
                    break
        if raw is None:
            return False, 0.0, None
        tw = max(24, int(round(raw.shape[1] * sx)))
        th = max(10, int(round(raw.shape[0] * sy)))
        rs = cv2.resize(raw, (tw, th), interpolation=cv2.INTER_AREA if sx < 1.0 else cv2.INTER_LINEAR)
        mask_f: np.ndarray | None = None
        if rs.ndim == 3 and rs.shape[2] == 4:
            m = (rs[:, :, 3] >= 128).astype(np.float32)
            if float(m.sum()) >= 16.0:
                mask_f = m
            rs_bgr = rs[:, :, :3]
        else:
            rs_bgr = rs[:, :, :3] if rs.ndim == 3 else cv2.cvtColor(rs, cv2.COLOR_GRAY2BGR)
        t_gray = cv2.cvtColor(rs_bgr, cv2.COLOR_BGR2GRAY)
        t_edge = cv2.magnitude(cv2.Sobel(t_gray, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(t_gray, cv2.CV_32F, 0, 1, ksize=3))
        t_hsv = cv2.cvtColor(rs_bgr, cv2.COLOR_BGR2HSV)
        t_bin = (
            (t_hsv[:, :, 0] >= 10) & (t_hsv[:, :, 0] <= 36)
            & (t_hsv[:, :, 1] >= 50) & (t_hsv[:, :, 1] <= 210)
            & (t_hsv[:, :, 2] >= 195)
        ).astype(np.float32)
        if mask_f is not None:
            t_edge = t_edge * mask_f
            t_bin = t_bin * mask_f
        tpl_pair = (t_edge, t_bin, mask_f)
        _COMBO_TPL_CACHE[key] = tpl_pair
    t_edge, t_bin, mask_f = tpl_pair
    th, tw = t_edge.shape[:2]
    rx0, ry0 = int(fw * 0.19), int(fh * 0.28)
    rx1, ry1 = int(fw * 0.33), int(fh * 0.40)
    roi = frame[ry0:ry1, rx0:rx1]
    if roi.shape[0] <= th + 2 or roi.shape[1] <= tw + 2:
        return False, 0.0, None
    p_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    p_edge = cv2.magnitude(cv2.Sobel(p_gray, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(p_gray, cv2.CV_32F, 0, 1, ksize=3))
    p_hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    p_bin = (
        (p_hsv[:, :, 0] >= 10) & (p_hsv[:, :, 0] <= 36)
        & (p_hsv[:, :, 1] >= 50) & (p_hsv[:, :, 1] <= 210)
        & (p_hsv[:, :, 2] >= 195)
    ).astype(np.float32)
    if mask_f is not None:
        re = cv2.matchTemplate(p_edge, t_edge, cv2.TM_CCOEFF_NORMED, mask=mask_f)
    else:
        re = cv2.matchTemplate(p_edge, t_edge, cv2.TM_CCOEFF_NORMED)
    rb = cv2.matchTemplate(p_bin, t_bin, cv2.TM_CCOEFF_NORMED)
    re = np.where(np.isfinite(re), re, -1.0)
    rb = np.where(np.isfinite(rb), rb, -1.0)
    comb = 0.55 * re + 0.45 * rb
    _, mx, _, loc = cv2.minMaxLoc(comb)
    sc = float(mx)
    sc_e = float(re[loc[1], loc[0]])
    sc_b = float(rb[loc[1], loc[0]])
    if sc >= 0.62 and sc_e >= 0.45 and sc_b >= 0.42:
        bx, by = rx0 + int(loc[0]), ry0 + int(loc[1])
        return True, sc, (bx, by, tw, th)
    return False, sc, None


class ComboHitTracker:
    """基于实机 1080p 右侧固定位置「COMBO」模板的战斗态与跳数字命中追踪器（<0.3ms/帧）。"""

    def __init__(self, *, hold_seconds: float = 0.40):
        self._hold_seconds = max(0.15, float(hold_seconds))
        self._prev_mask: np.ndarray | None = None
        self._last_active_t: float = 0.0
        self._last_hit_t: float = 0.0
        self._last_box: tuple[int, int, int, int] | None = None

    def reset(self) -> None:
        self._prev_mask = None
        self._last_active_t = 0.0
        self._last_hit_t = 0.0
        self._last_box = None

    @property
    def last_hit_time(self) -> float:
        return self._last_hit_t

    def observe(self, frame: np.ndarray, now: float | None = None) -> ComboObservation:
        t_now = time.perf_counter() if now is None else float(now)
        ok, sc, box = detect_combo_label(frame)
        if not ok or box is None:
            still_held = (self._last_active_t > 0.0) and ((t_now - self._last_active_t) <= self._hold_seconds)
            if not still_held:
                self._prev_mask = None
                self._last_box = None
            return ComboObservation(still_held, False, 0, 0.0, box=self._last_box if still_held else None)
        self._last_active_t = t_now
        self._last_box = box
        bx, by, bw, bh = box
        fh, fw = frame.shape[:2]
        dy0 = max(0, by - int(bh * 0.35))
        dy1 = min(fh, by + bh + int(bh * 0.25))
        dx0 = min(fw, bx + bw)
        dx1 = min(fw, bx + bw + int(bw * 1.20))
        digit_roi = frame[dy0:dy1, dx0:dx1]
        hit_confirmed = False
        diff_ratio = 0.0
        glyph_px = 0
        if digit_roi.size > 0:
            dhsv = cv2.cvtColor(digit_roi, cv2.COLOR_BGR2HSV)
            dmask = (
                (dhsv[:, :, 0] >= 10) & (dhsv[:, :, 0] <= 36)
                & (dhsv[:, :, 1] >= 45) & (dhsv[:, :, 1] <= 215)
                & (dhsv[:, :, 2] >= 195)
            ).astype(np.uint8)
            glyph_px = int(np.count_nonzero(dmask))
            if self._prev_mask is not None and self._prev_mask.shape == dmask.shape and glyph_px >= 12:
                union = int(np.count_nonzero((self._prev_mask > 0) | (dmask > 0)))
                if union > 0:
                    xor_px = int(np.count_nonzero(self._prev_mask != dmask))
                    diff_ratio = float(xor_px) / float(union)
                    if 0.04 <= diff_ratio <= 0.85:
                        hit_confirmed = True
                        self._last_hit_t = t_now
            self._prev_mask = dmask
        return ComboObservation(True, hit_confirmed, glyph_px, round(diff_ratio, 3), box=box)


_F_BREAK_TPL_CACHE: dict[tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray | None]] = {}


def detect_f_break_prompt(frame: np.ndarray) -> tuple[bool, float, tuple[int, int, int, int] | None]:
    """检测右侧交互区「[F] 星鸣合击」按钮（宽垂直 ROI 兼容多交互项/掉落物上下位移 + 去边框核心模板 + 白字二值/Sobel 边缘双匹配）。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return False, 0.0, None
    fh, fw = frame.shape[:2]
    if fw < 640 or fh < 360:
        return False, 0.0, None
    sx, sy = fw / 1920.0, fh / 1080.0
    key = (fw, fh)
    tpl_pair = _F_BREAK_TPL_CACHE.get(key)
    if tpl_pair is None:
        from pathlib import Path
        import sys as _sys
        cands = [
            Path(__file__).resolve().parents[2] / "assets" / "map" / "f_break_1080p.png",
            Path.cwd() / "assets" / "map" / "f_break_1080p.png",
        ]
        mp = getattr(_sys, "_MEIPASS", None)
        if mp:
            cands.insert(0, Path(mp) / "assets" / "map" / "f_break_1080p.png")
        raw = None
        for p in cands:
            if p.is_file():
                raw = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
                if raw is not None:
                    break
        if raw is None:
            return False, 0.0, None
        tw = max(24, int(round(raw.shape[1] * sx)))
        th = max(10, int(round(raw.shape[0] * sy)))
        rs = cv2.resize(raw, (tw, th), interpolation=cv2.INTER_AREA if sx < 1.0 else cv2.INTER_LINEAR)
        mask_f: np.ndarray | None = None
        if rs.ndim == 3 and rs.shape[2] == 4:
            m = (rs[:, :, 3] >= 128).astype(np.float32)
            if float(m.sum()) >= 16.0:
                mask_f = m
            rs_bgr = rs[:, :, :3]
        else:
            rs_bgr = rs[:, :, :3] if rs.ndim == 3 else cv2.cvtColor(rs, cv2.COLOR_GRAY2BGR)
        t_gray = cv2.cvtColor(rs_bgr, cv2.COLOR_BGR2GRAY)
        tgx = cv2.Sobel(t_gray, cv2.CV_32F, 1, 0, ksize=3)
        tgy = cv2.Sobel(t_gray, cv2.CV_32F, 0, 1, ksize=3)
        t_edge = cv2.magnitude(tgx, tgy)
        t_hsv = cv2.cvtColor(rs_bgr, cv2.COLOR_BGR2HSV)
        t_bin = ((t_hsv[:, :, 2] >= 190) & (t_hsv[:, :, 1] <= 95)).astype(np.float32)
        if mask_f is not None:
            t_edge = t_edge * mask_f
            t_bin = t_bin * mask_f
        tpl_pair = (t_edge, t_bin, mask_f)
        _F_BREAK_TPL_CACHE[key] = tpl_pair
    t_edge, t_bin, mask_f = tpl_pair
    th, tw = t_edge.shape[:2]
    # 实机 1080p 标定：兼容角色中心偏右 [F] 图标位置 (1030,419) 与右侧交互列表 (1188..1352, 554..586)
    rx0 = max(0, int(round(960.0 * sx)))
    ry0 = max(0, int(round(380.0 * sy)))
    rx1 = min(fw, int(round(1410.0 * sx)))
    ry1 = min(fh, int(round(625.0 * sy)))
    roi = frame[ry0:ry1, rx0:rx1]
    if roi.shape[0] < th + 1 or roi.shape[1] < tw + 1:
        return False, 0.0, None
    r_hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    r_bin = ((r_hsv[:, :, 2] >= 190) & (r_hsv[:, :, 1] <= 95)).astype(np.float32)
    mx_b = 0.0
    if float(r_bin.sum()) >= 35.0 * sx * sy:
        res_b = cv2.matchTemplate(r_bin, t_bin, cv2.TM_CCOEFF_NORMED, mask=mask_f) if mask_f is not None else cv2.matchTemplate(r_bin, t_bin, cv2.TM_CCOEFF_NORMED)
        res_b = np.where(np.isfinite(res_b), res_b, -1.0)
        _, mx_b, _, loc_b = cv2.minMaxLoc(res_b)
        if mx_b >= 0.42:
            return True, float(mx_b), (rx0 + int(loc_b[0]), ry0 + int(loc_b[1]), tw, th)
    # 亮特效/半透明背景淹没白字二值时，用 Sobel 梯度幅值匹配（正样本 ~0.95+，负样本 <=0.17）
    r_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    rgx = cv2.Sobel(r_gray, cv2.CV_32F, 1, 0, ksize=3)
    rgy = cv2.Sobel(r_gray, cv2.CV_32F, 0, 1, ksize=3)
    r_edge = cv2.magnitude(rgx, rgy)
    res_e = cv2.matchTemplate(r_edge, t_edge, cv2.TM_CCOEFF_NORMED, mask=mask_f) if mask_f is not None else cv2.matchTemplate(r_edge, t_edge, cv2.TM_CCOEFF_NORMED)
    res_e = np.where(np.isfinite(res_e), res_e, -1.0)
    _, mx_e, _, loc_e = cv2.minMaxLoc(res_e)
    if mx_e >= 0.38:
        return True, float(mx_e), (rx0 + int(loc_e[0]), ry0 + int(loc_e[1]), tw, th)
    return False, float(max(mx_b, mx_e)), None


def detect_red_dodge_ring(
    frame: np.ndarray,
    *,
    center_xy: tuple[float, float] | None = None,
) -> tuple[bool, float, int]:
    """检测战斗中奇波释放技能前的强红光大光环（<0.4ms）：返回 (是否命中大红环, 归一化外环半径, 红像素数)。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return False, 0.0, 0
    fh, fw = frame.shape[:2]
    # 2x 下采样加速，同时覆盖中心战斗区（若传入小图裁剪则全图检查）
    if fw >= 640 and fh >= 360:
        x0, y0 = int(round(fw * 0.16)), int(round(fh * 0.14))
        x1, y1 = int(round(fw * 0.84)), int(round(fh * 0.84))
        roi = frame[y0:y1:2, x0:x1:2]
        scale_div = 2.0
    else:
        x0, y0 = 0, 0
        roi = frame
        scale_div = 1.0
    if roi.size == 0:
        return False, 0.0, 0
    b = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    r = roi[:, :, 2].astype(np.int16)
    mask = (r >= 175) & ((r - b) >= 65) & ((r - g) >= 55)
    cnt = int(np.count_nonzero(mask))
    # 1080p 缩放基准下至少约 8000 全分辨率红像素（下采样后 >= 2000 px）
    min_cnt = int(round(2000.0 * (fh / 1080.0) ** 2)) if scale_div > 1.0 else max(800, int(roi.shape[0] * roi.shape[1] * 0.06))
    if cnt < min_cnt:
        return False, 0.0, cnt
    ys, xs = np.where(mask)
    if center_xy is not None and scale_div > 1.0:
        cx = (float(center_xy[0]) - x0) / scale_div
        cy = (float(center_xy[1]) - y0) / scale_div
    else:
        cx = float(xs.mean())
        cy = float(ys.mean())
    dists = np.hypot(xs.astype(np.float32) - cx, ys.astype(np.float32) - cy) * scale_div
    r_p80 = float(np.percentile(dists, 80)) / float(max(1, fh))
    return True, r_p80, int(cnt * (scale_div * scale_div))


class RedRingDodgeTracker:
    """时序追踪红环半径收缩：连续帧出现红环且半径明显向内收敛（或已收缩至触发区）时触发闪避。"""

    def __init__(self, *, cooldown_s: float = 2.2):
        self.cooldown_s = float(cooldown_s)
        self._last_seen_t: float = 0.0
        self._peak_r: float = 0.0
        self._prev_r: float = 0.0
        self._shrink_streak: int = 0
        self._last_dodge_t: float = 0.0

    def reset(self) -> None:
        self._last_seen_t = 0.0
        self._peak_r = 0.0
        self._prev_r = 0.0
        self._shrink_streak = 0

    def update(self, now_t: float, frame: np.ndarray, *, center_xy: tuple[float, float] | None = None) -> bool:
        hit, r_norm, _ = detect_red_dodge_ring(frame, center_xy=center_xy)
        if not hit:
            if (now_t - self._last_seen_t) > 0.65:
                self.reset()
            return False
        if (now_t - self._last_seen_t) > 1.2:
            self._peak_r = r_norm
            self._prev_r = r_norm
            self._shrink_streak = 0
            self._last_seen_t = now_t
            return False
        self._last_seen_t = now_t
        if r_norm > self._peak_r:
            self._peak_r = r_norm
        if r_norm <= self._prev_r - 0.008:
            self._shrink_streak += 1
        elif r_norm > self._prev_r + 0.015:
            self._shrink_streak = 0
        self._prev_r = r_norm
        shrunk_total = self._peak_r - r_norm
        if (now_t - self._last_dodge_t) >= self.cooldown_s and (
            (self._shrink_streak >= 2 and shrunk_total >= 0.015)
            or (shrunk_total >= 0.035 and r_norm <= 0.16)
        ):
            self._last_dodge_t = now_t
            self.reset()
            return True
        return False


def detect_boss_hud(
    frame: np.ndarray,
    *,
    ocr_engine=None,
    read_name: bool = False,
) -> BossHudStatus | None:
    """检测屏幕上方固定位置的 Boss 血条、右上角剩余血条红点、下方白色破刃条、FURY 狂暴标识与 Boss 名称。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return None
    fh, fw = frame.shape[:2]
    if fw < 640 or fh < 360:
        return None

    # 1) 固定 Boss 血条区域（1080p: x=651..1271, y=92..103）
    x0 = max(0, int(round(fw * (651.0 / 1920.0))))
    x1 = min(fw, int(round(fw * (1271.0 / 1920.0))))
    y0 = max(0, int(round(fh * (92.0 / 1080.0))))
    y1 = min(fh, int(round(fh * (103.0 / 1080.0))))
    bar_w = x1 - x0
    bar_h = y1 - y0
    if bar_w < 80 or bar_h < 3:
        return None

    hp_roi = frame[y0:y1, x0:x1]
    hb = hp_roi[:, :, 0].astype(np.int16)
    hg = hp_roi[:, :, 1].astype(np.int16)
    hr = hp_roi[:, :, 2].astype(np.int16)
    red_mask = (hr >= 150) & ((hr - hg) >= 42) & ((hr - hb) >= 30)
    col_red = red_mask.mean(axis=0) >= 0.35
    red_cols = int(col_red.sum())
    left_red = bool(col_red[:max(10, int(bar_w * 0.12))].any())
    has_normal_red_bar = (red_cols >= max(12, int(bar_w * 0.03))) and left_red

    # 半透明暗色血条槽背景仅作宽松辅助判断（亮天空背景下半透明槽可能发灰，不可作为硬门槛）
    hmax = np.maximum(np.maximum(hb, hg), hr)
    hmin = np.minimum(np.minimum(hb, hg), hr)
    dark_track_mask = (hmax <= 145) & ((hmax - hmin) <= 55)
    track_coverage = float(((red_mask | dark_track_mask).mean(axis=0) >= 0.35).mean())
    rel_darker = False
    ref_y0 = max(0, y0 - max(4, bar_h))
    if ref_y0 < y0:
        above_roi = frame[ref_y0:y0, x0:x1]
        if above_roi.size > 0 and hp_roi.size > 0:
            rel_darker = float(hp_roi.mean()) <= float(above_roi.mean()) - 10.0

    # 2) 右上角红点计数（支持 1~3 条血红点，间距约 20px：x=1221/1241/1261；无红点且无红条即视为Boss已死亡）
    dy0 = max(0, int(round(fh * (66.0 / 1080.0))))
    dy1 = min(fh, int(round(fh * (77.0 / 1080.0))))
    extra_dot_x0 = max(0, int(round(fw * (1221.0 / 1920.0))))
    extra_dot_x1 = min(fw, int(round(fw * (1233.0 / 1920.0))))
    left_dot_x0 = max(0, int(round(fw * (1241.0 / 1920.0))))
    left_dot_x1 = min(fw, int(round(fw * (1253.0 / 1920.0))))
    right_dot_x0 = max(0, int(round(fw * (1261.0 / 1920.0))))
    right_dot_x1 = min(fw, int(round(fw * (1273.0 / 1920.0))))

    def _is_dot_red(dx_a: int, dx_b: int) -> bool:
        if dy1 <= dy0 or dx_b <= dx_a:
            return False
        patch = frame[dy0:dy1, dx_a:dx_b]
        pb = patch[:, :, 0].astype(np.int16)
        pg = patch[:, :, 1].astype(np.int16)
        pr = patch[:, :, 2].astype(np.int16)
        dot_mask = (pr >= 165) & ((pr - pg) >= 48) & ((pr - pb) >= 38)
        center_red = float(dot_mask.mean())
        if center_red < 0.22:
            return False
        # 局部孤立性校验：真实 Boss 红点四周应为非红背景环，排除暖色天空/红褐地形/植被等大面积偏红背景误检
        pad_x = max(3, int(round(fw * (4.0 / 1920.0))))
        pad_y = max(3, int(round(fh * (4.0 / 1080.0))))
        ox0 = max(0, dx_a - pad_x)
        ox1 = min(fw, dx_b + pad_x)
        oy0 = max(0, dy0 - pad_y)
        oy1 = min(fh, dy1 + pad_y)
        outer = frame[oy0:oy1, ox0:ox1]
        ob = outer[:, :, 0].astype(np.int16)
        og = outer[:, :, 1].astype(np.int16)
        or_ = outer[:, :, 2].astype(np.int16)
        outer_red = (or_ >= 165) & ((or_ - og) >= 48) & ((or_ - ob) >= 38)
        iy0 = dy0 - oy0
        iy1 = dy1 - oy0
        ix0 = dx_a - ox0
        ix1 = dx_b - ox0
        ring_total = int(outer_red.size) - int(dot_mask.size)
        if ring_total > 0:
            ring_red_cnt = int(outer_red.sum()) - int(outer_red[iy0:iy1, ix0:ix1].sum())
            ring_red = float(ring_red_cnt) / float(ring_total)
            if ring_red > 0.16 or (center_red - ring_red) < 0.16:
                return False
        return True

    dot_extra = _is_dot_red(extra_dot_x0, extra_dot_x1)
    dot_left = _is_dot_red(left_dot_x0, left_dot_x1)
    dot_right = _is_dot_red(right_dot_x0, right_dot_x1)
    dot_count = int(dot_extra) + int(dot_left) + int(dot_right)

    # 3) 血条下方白色破刃条（韧性条，1080p: y=105..107）
    by0 = max(0, int(round(fh * (105.0 / 1080.0))))
    by1 = min(fh, int(round(fh * (107.0 / 1080.0))))
    break_ratio = 0.0
    has_break_bar = False
    if by1 > by0:
        brk_roi = frame[by0:by1, x0:x1]
        bb = brk_roi[:, :, 0].astype(np.int16)
        bg = brk_roi[:, :, 1].astype(np.int16)
        br = brk_roi[:, :, 2].astype(np.int16)
        bmax = np.maximum(np.maximum(bb, bg), br)
        bmin = np.minimum(np.minimum(bb, bg), br)
        wht_mask = (bmin >= 180) & ((bmax - bmin) <= 90)
        col_wht = wht_mask.mean(axis=0) >= 0.45
        wht_cols = int(col_wht.sum())
        if wht_cols >= 6:
            has_break_bar = True
            break_ratio = max(0.0, min(1.0, float(int(np.where(col_wht)[0][-1]) + 1) / float(bar_w)))

    # 4) 血条正下方 FURY 狂暴字样检测（1080p: x=874..1046, y=108..144）
    fy0 = max(0, int(round(fh * (108.0 / 1080.0))))
    fy1 = min(fh, int(round(fh * (144.0 / 1080.0))))
    fx0 = max(0, int(round(fw * (874.0 / 1920.0))))
    fx1 = min(fw, int(round(fw * (1046.0 / 1920.0))))
    fury_detected = False
    if fy1 > fy0 and fx1 > fx0:
        f_roi = frame[fy0:fy1, fx0:fx1]
        fb = f_roi[:, :, 0].astype(np.int16)
        fg = f_roi[:, :, 1].astype(np.int16)
        fr = f_roi[:, :, 2].astype(np.int16)
        fury_px = int(((fr >= 165) & ((fr - fg) >= 55) & ((fr - fb) >= 45)).sum())
        fury_thresh = max(45, int(round(180.0 * (float(fh) / 1080.0) ** 2)))
        if fury_px >= fury_thresh:
            fury_detected = True

    # 5) 综合判定 Boss HUD 是否存在（以右上角红点为核心存活依据）：
    #    - 常规：红条 >= 3% 且左端有红；
    #    - 丝血/空槽兜底：
    #      a) 右上角仍有 >=2 个红点：直接判存活（不依赖半透明暗槽，避免亮天空背景漏检）；
    #      b) 右上角仍有 1 个红点：只需任一宽松佐证（微量红条 / 破刃条 / FURY / 半透明槽略暗于上方背景）；
    #      c) 无红点（dot_count == 0）且无常规红条：直接判 Boss 已死亡（返回 None）。
    if not has_normal_red_bar:
        multi_dot_alive = dot_count >= 2
        single_dot_alive = (dot_count == 1) and (
            red_cols >= 2 or has_break_bar or fury_detected or track_coverage >= 0.30 or rel_darker
        )
        if not (multi_dot_alive or single_dot_alive):
            return None

    red_idx = np.where(col_red)[0]
    if red_idx.size > 0 and left_red:
        rightmost_red = int(red_idx[-1]) + 1
        hp_ratio = max(0.005, min(1.0, float(rightmost_red) / float(bar_w)))
    else:
        rightmost_red = 0
        hp_ratio = 0.0

    if dot_count >= 3:
        bars_remaining, total_bars = 3, 3
    elif dot_count == 2:
        bars_remaining, total_bars = 2, 2
    elif dot_count == 1:
        bars_remaining, total_bars = 1, 2
    else:
        bars_remaining, total_bars = 1, 1

    total_hp_ratio = max(0.0, min(1.0, (float(bars_remaining - 1) + hp_ratio) / float(total_bars)))
    is_furious = bool(fury_detected or (total_hp_ratio <= 0.50))

    # 5) 可选 Boss 名称 OCR（1080p: x=645..1160, y=56..90）
    boss_name = ""
    if read_name and ocr_engine is not None:
        ny0 = max(0, int(round(fh * (56.0 / 1080.0))))
        ny1 = min(fh, int(round(fh * (90.0 / 1080.0))))
        nx0 = max(0, int(round(fw * (645.0 / 1920.0))))
        nx1 = min(fw, int(round(fw * (1160.0 / 1920.0))))
        if ny1 > ny0 + 8 and nx1 > nx0 + 20:
            try:
                ncrop = frame[ny0:ny1, nx0:nx1]
                boxes = ocr_engine.ocr(ncrop, box=None) or []
                parts = [str(getattr(b, "name", "") or "").strip() for b in boxes if float(getattr(b, "confidence", 0) or 0) >= 0.45]
                boss_name = " ".join(p for p in parts if p)
            except Exception:
                boss_name = ""

    return BossHudStatus(
        hp_ratio=round(hp_ratio, 4),
        total_hp_ratio=round(total_hp_ratio, 4),
        bars_remaining=bars_remaining,
        total_bars=total_bars,
        break_ratio=round(break_ratio, 4),
        fury_detected=fury_detected,
        is_furious=is_furious,
        boss_name=boss_name,
        hp_width=rightmost_red,
        hp_total_width=bar_w,
        hp_bbox=(x0, y0, bar_w, bar_h),
    )


def publish_combat_ui_overlay(
    frame: np.ndarray,
    *,
    party: list[PartySlotStatus] | None = None,
    skill_rd: SkillReadiness | None = None,
    combo_obs: ComboObservation | None = None,
    include_targets: bool = False,
    boss_status: BossHudStatus | None = None,
    skip_normal_hp: bool = False,
) -> None:
    """将队伍 1/2/3 血条与大招蓝条、右下 Q/E/R 冷却状态、左侧连击 UI（及可选敌方血条/米字星）同步画到识别框叠加层。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return
    try:
        from src.perception.debug_overlay import (
            COLOR_CYAN,
            COLOR_GREEN,
            COLOR_ORANGE,
            COLOR_RED,
            COLOR_YELLOW,
            OverlayBox,
            get_debug_overlay,
        )
        ov = get_debug_overlay()
        if not ov.is_enabled():
            return
        fh, fw = frame.shape[:2]
        if fw < 640 or fh < 360:
            return

        # 1) 右侧队伍 1/2/3 血条 + 蓝色大招充能条
        p_list = party if party is not None else read_party_status(frame)
        p_boxes: list[OverlayBox] = []
        y_map = {1: 0.2436, 2: 0.3219, 3: 0.4011}
        for s in p_list:
            yr = y_map.get(s.slot)
            if yr is None:
                continue
            bx = fw * 0.8778
            by = fh * yr - 2.0
            bw = fw * (0.9228 - 0.8778)
            bh = fh * 0.015
            col = COLOR_RED if s.hp_ratio < 0.35 else (COLOR_YELLOW if s.r_ready else COLOR_GREEN)
            r_tag = "R满" if s.r_ready else f"R{int(round(s.r_charge * 100))}%"
            p_boxes.append(OverlayBox(bx, by, bw, bh, f"{s.slot}号 HP{int(round(s.hp_ratio * 100))}% {r_tag}", col))
        ov.update_layer("farm_party", p_boxes, frame_size=(fw, fh))

        # 2) 右下角 Q / E / R 技能槽实时状态
        rd = skill_rd if skill_rd is not None else read_skill_readiness(frame)
        s_boxes: list[OverlayBox] = []
        if rd.hud_visible:
            slot_defs = (
                ("Q", 0.8564, 0.9134, 0.0356, rd.q_ready),
                ("E", 0.9070, 0.9134, 0.0356, rd.e_ready),
                ("R", 0.9580, 0.9134, 0.0356, rd.r_ready),
            )
            for label_k, cx_r, cy_r, rad_r, state in slot_defs:
                rad = fh * rad_r
                bx = fw * cx_r - rad
                by = fh * cy_r - rad
                if state is True:
                    txt, col = f"{label_k} 就绪", COLOR_GREEN
                elif state is False:
                    txt, col = f"{label_k} {'冷却' if label_k == 'E' else '充能中'}", COLOR_ORANGE
                else:
                    txt, col = f"{label_k} --", COLOR_CYAN
                s_boxes.append(OverlayBox(bx, by, rad * 2.0, rad * 2.0, txt, col))
        ov.update_layer("farm_skills", s_boxes, frame_size=(fw, fh))

        # 3) COMBO 连击 UI 框（未显式传入 combo_obs 时自动检测，避免主循环同步叠加时把 COMBO 框清空）
        c_boxes: list[OverlayBox] = []
        if combo_obs is None:
            c_ok, c_sc, c_box = detect_combo_label(frame)
            if c_ok and c_box is not None:
                cbx, cby, cbw, cbh = c_box
                c_boxes.append(OverlayBox(
                    float(cbx),
                    float(max(0.0, cby - cbh * 0.25)),
                    float(cbw * 2.15),
                    float(cbh * 1.50),
                    f"COMBO {c_sc:.2f}",
                    COLOR_CYAN,
                ))
        elif combo_obs.combo_active:
            c_txt = "COMBO 命中!" if combo_obs.hit_confirmed else "COMBO 战斗中"
            c_col = COLOR_YELLOW if combo_obs.hit_confirmed else COLOR_CYAN
            if combo_obs.box is not None:
                cbx, cby, cbw, cbh = combo_obs.box
                c_boxes.append(OverlayBox(
                    float(cbx),
                    float(max(0.0, cby - cbh * 0.25)),
                    float(cbw * 2.15),
                    float(cbh * 1.50),
                    c_txt,
                    c_col,
                ))
            else:
                c_boxes.append(OverlayBox(fw * 0.220, fh * 0.305, fw * 0.145, fh * 0.048, c_txt, c_col))
        ov.update_layer("farm_combo", c_boxes, frame_size=(fw, fh))

        # 4) 可选同步敌方血条 + Boss 血条 + 锁定米字星 + [F] 失衡击破按钮
        if include_targets:
            t_boxes: list[OverlayBox] = []
            for st in detect_lockon_star(frame)[:3]:
                bx, by, bw, bh = st.bbox
                t_boxes.append(OverlayBox(float(bx), float(by), float(bw), float(bh), "锁定米字星", COLOR_YELLOW))
            if boss_status is not None:
                bx, by, bw, bh = boss_status.hp_bbox
                b_lbl = boss_status.boss_name or "Boss"
                fury_tag = " · FURY" if boss_status.is_furious else ""
                t_boxes.append(OverlayBox(
                    float(bx),
                    float(by),
                    float(bw),
                    float(bh),
                    f"{b_lbl} {boss_status.bars_remaining}/{boss_status.total_bars}条 {int(boss_status.hp_ratio * 100)}% 破刃{int(boss_status.break_ratio * 100)}%{fury_tag}",
                    COLOR_RED,
                ))
            if not skip_normal_hp:
                for hp in detect_enemy_hp_bars(frame)[:4]:
                    bx, by, bw, bh = hp.bbox
                    t_boxes.append(OverlayBox(float(bx), float(by), float(bw), float(bh), f"血条 {int(hp.hp_ratio * 100)}%·{hp.total_width}px", COLOR_RED))
            fb_ok, fb_sc, fb_box = detect_f_break_prompt(frame)
            if fb_ok and fb_box is not None:
                bx, by, bw, bh = fb_box
                t_boxes.append(OverlayBox(float(bx), float(by), float(bw), float(bh), f"F 星鸣合击 {fb_sc:.2f}", COLOR_GREEN))
            ov.update_layer("combat_target", t_boxes, frame_size=(fw, fh))
    except Exception:
        pass
