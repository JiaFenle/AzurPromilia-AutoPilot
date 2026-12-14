"""通用追踪距离读取：任意可追踪单位标记下方的整数米距离（如 69m、89m）。

``world_range`` 只认奇波蛋/特殊奇波两类图标，资源点信标等通用标记会被图标
检测丢弃；本模块不判断图标类别，只要求世界区域出现「整数 + m」文本，并可用
「文字框正上方存在高对比标记」这一图像启发式排除环境里的孤立数字。

PP-OCRv5 检测器会把长边压到 ~960，整屏或整块世界 ROI 直接识别时 1080p 下
约 12~19px 的距离文字会丢；因此按 512x384 固定块（96px 重叠）扫描世界 ROI，
每块再放大 ``upscale`` 倍，等价于始终对局部做 2x OCR。重叠与贴边过滤保证
被块边界裁断的数字（69m 截成 9m）不会被当成合法距离。
"""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
import math
import re

import cv2
import numpy as np

from src.core.ocr import OCREngine


_DISTANCE = re.compile(r'^([1-9]\d{0,2})\s*[mM]$')

# 分块扫描：单块放大 2x 后约 1024x768，检测器只轻微下采样，局部文字高度
# 仍接近 2x；1080p 世界 ROI 约 12 次 OCR 调用。
_TILE_WIDTH = 512
_TILE_HEIGHT = 384
_TILE_OVERLAP = 96

# 标记图标条带：文字框正上方 1.0~2.5 倍文字高度；水平范围取文字中心
# ±max(0.75 文字宽, 1.5 文字高)，覆盖图标通常比文字更宽的实际分布。
_MARKER_GAP_MIN_H = 1.0
_MARKER_GAP_MAX_H = 2.5

# Lab 色距 >= 50 视为与条带背景显著不同。两张用户实图按最终 bbox 计算的
# 标记条带覆盖率为 0.31 / 0.36，同尺寸阴性对照（文字右侧/下方条带）
# 覆盖率 <= 0.01，取 0.10 作为下限，对真实标记留约 3 倍余量。
_MARKER_COLOR_DISTANCE = 50.0
_MARKER_MIN_COVERAGE = 0.10

# 分块坐标里离块边缘不足 4px（放大后）的文字框视为可能被裁断，直接丢弃。
_EDGE_MARGIN = 4.0


@dataclass(frozen=True)
class TrackedDistance:
    """一次追踪距离读取结果，bbox 为原图像素坐标 x1,y1,x2,y2。"""
    distance_m: int
    confidence: float
    bbox: tuple[int, int, int, int]


def parse_distance_candidates(
    raw_boxes,
    *,
    origin: tuple[int, int] = (0, 0),
    scale: float = 1.0,
    tile_size: tuple[int, int] | None = None,
    min_distance_m: int = 1,
    max_distance_m: int = 250,
    min_confidence: float = 0.70,
    edge_margin: float = _EDGE_MARGIN,
) -> list[TrackedDistance]:
    """把单块 OCR 结果过滤成距离候选并换算回原图坐标（纯函数）。

    raw_boxes: ``OCREngine.ocr`` 返回的 Box 列表（name/x/y/width/height/confidence）。
    origin: 该块左上角在原图中的像素坐标。
    scale: 送入 OCR 前对该块的放大倍数。
    tile_size: 放大后的块尺寸 (w,h)。给出时丢弃贴近块边缘的文字框，避免把
        分块裁断的数字（如 69m -> 9m）读成合法距离。
    """
    out: list[TrackedDistance] = []
    if not math.isfinite(scale) or scale <= 0:
        return out
    ox, oy = float(origin[0]), float(origin[1])
    tile_w = tile_h = math.inf
    if tile_size is not None:
        tile_w, tile_h = float(tile_size[0]), float(tile_size[1])
    for box in raw_boxes or ():
        text = str(getattr(box, 'name', '')).strip()
        match = _DISTANCE.fullmatch(text)
        if match is None:
            continue
        try:
            confidence = float(getattr(box, 'confidence', 0.0))
            bx, by = float(getattr(box, 'x', 0.0)), float(getattr(box, 'y', 0.0))
            bw, bh = float(getattr(box, 'width', 0.0)), float(getattr(box, 'height', 0.0))
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in (confidence, bx, by, bw, bh)):
            continue
        if bw <= 0 or bh <= 0 or not min_confidence <= confidence <= 1.0:
            continue
        distance_m = int(match.group(1))
        if not min_distance_m <= distance_m <= max_distance_m:
            continue
        if tile_size is not None and (bx <= edge_margin or by <= edge_margin
                or bx + bw >= tile_w - edge_margin
                or by + bh >= tile_h - edge_margin):
            continue
        x1 = int(round(ox + bx / scale))
        y1 = int(round(oy + by / scale))
        x2 = int(round(ox + (bx + bw) / scale))
        y2 = int(round(oy + (by + bh) / scale))
        if x2 <= x1 or y2 <= y1:
            continue
        out.append(TrackedDistance(distance_m, confidence, (x1, y1, x2, y2)))
    return out


def has_marker_above(
    frame_bgr: np.ndarray,
    bbox: tuple[int, int, int, int],
    *,
    color_distance: float = _MARKER_COLOR_DISTANCE,
    min_coverage: float = _MARKER_MIN_COVERAGE,
) -> bool:
    """文字框正上方是否出现与背景显著不同的标记（纯图像启发式）。

    取文字框上方 1.0~2.5 倍文字高度的横条，统计与条带颜色中位数 Lab 距离
    >= ``color_distance`` 的像素占比；超过 ``min_coverage`` 即认为有标记。
    纯背景条带的像素距离接近 0，不属于标记。
    """
    if frame_bgr is None or getattr(frame_bgr, 'ndim', 0) != 3:
        return False
    frame_w = frame_bgr.shape[1]
    x1, y1, x2, y2 = bbox
    text_h = max(1, int(y2) - int(y1))
    text_w = max(1, int(x2) - int(x1))
    cx = (float(x1) + float(x2)) / 2.0
    half_w = max(0.75 * text_w, 1.5 * text_h)
    sx1 = max(0, int(round(cx - half_w)))
    sx2 = min(frame_w, int(round(cx + half_w)))
    sy1 = max(0, int(round(y1 - _MARKER_GAP_MAX_H * text_h)))
    sy2 = max(0, int(round(y1 - _MARKER_GAP_MIN_H * text_h)))
    strip = frame_bgr[sy1:sy2, sx1:sx2, :3]
    if strip.size == 0 or strip.shape[0] < 2 or strip.shape[1] < 2:
        return False
    lab = cv2.cvtColor(strip, cv2.COLOR_BGR2LAB).astype(np.float32)
    median = np.median(lab.reshape(-1, 3), axis=0)
    distance = np.linalg.norm(lab - median, axis=2)
    foreground = int(np.count_nonzero(distance >= color_distance))
    return foreground >= min_coverage * distance.size


def _call_ocr(ocr: OCREngine | Callable[..., list], image: np.ndarray, threshold: float) -> list:
    """兼容可调用包装（IndependentRangeOCR）与 OCREngine.ocr 两种调用面。"""
    if callable(ocr):
        return ocr(frame=image, box=None, threshold=threshold)
    return ocr.ocr(frame=image, box=None, threshold=threshold)


def read_tracked_distance(
    frame_bgr: np.ndarray,
    ocr: OCREngine | Callable[..., list],
    *,
    roi: tuple[float, float, float, float] = (0.10, 0.12, 0.90, 0.92),
    min_distance_m: int = 1,
    max_distance_m: int = 250,
    upscale: float = 2.0,
    min_confidence: float = 0.70,
    require_marker: bool = True,
) -> TrackedDistance | None:
    """读取世界画面里任意追踪单位标记下方的距离，找不到返回 None。

    ocr 兼容两种调用面：``IndependentRangeOCR`` 这类可调用包装（只有
    ``__call__``）与 ``OCREngine`` 的 ``.ocr`` 方法。
    roi 为相对整帧的世界区域 (x1,y1,x2,y2)；块扫描后按置信度与标记启发式
    选择结果，多个候选取置信度最高者。
    """
    if (frame_bgr is None or getattr(frame_bgr, 'ndim', 0) != 3
            or frame_bgr.size == 0 or ocr is None
            or not math.isfinite(upscale) or upscale <= 0):
        return None
    frame_h, frame_w = frame_bgr.shape[:2]
    rx0 = max(0, min(frame_w - 1, int(round(frame_w * roi[0]))))
    ry0 = max(0, min(frame_h - 1, int(round(frame_h * roi[1]))))
    rx1 = max(0, min(frame_w, int(round(frame_w * roi[2]))))
    ry1 = max(0, min(frame_h, int(round(frame_h * roi[3]))))
    if rx1 - rx0 < 2 or ry1 - ry0 < 2:
        return None
    candidates: list[TrackedDistance] = []
    for tx0, ty0, tx1, ty1 in _iter_tiles(rx1 - rx0, ry1 - ry0):
        tile = frame_bgr[ry0 + ty0:ry0 + ty1, rx0 + tx0:rx0 + tx1, :3]
        if tile.size == 0:
            continue
        up_w = max(1, int(round((tx1 - tx0) * upscale)))
        up_h = max(1, int(round((ty1 - ty0) * upscale)))
        up_img = cv2.resize(tile, (up_w, up_h), interpolation=cv2.INTER_CUBIC)
        candidates.extend(parse_distance_candidates(
            _call_ocr(ocr, up_img, min_confidence), origin=(rx0 + tx0, ry0 + ty0),
            scale=upscale, tile_size=(up_w, up_h), min_distance_m=min_distance_m,
            max_distance_m=max_distance_m, min_confidence=min_confidence))
    candidates = _merge_duplicates(candidates)
    if require_marker:
        candidates = [row for row in candidates if has_marker_above(frame_bgr, row.bbox)]
    if not candidates:
        return None
    return max(candidates, key=lambda row: row.confidence)


def _iter_tiles(width: int, height: int):
    """按固定块大小与重叠扫描 ROI，返回 ROI 内相对坐标 (x1,y1,x2,y2)。"""
    tile_w = min(_TILE_WIDTH, width)
    tile_h = min(_TILE_HEIGHT, height)
    xs = _axis_starts(width, tile_w)
    ys = _axis_starts(height, tile_h)
    for ty in ys:
        for tx in xs:
            yield tx, ty, tx + tile_w, ty + tile_h


def _axis_starts(total: int, tile: int) -> list[int]:
    """单轴起点：固定步长铺满后再补一个贴右/下边的块。"""
    step = max(1, tile - min(_TILE_OVERLAP, tile // 3))
    starts = list(range(0, max(1, total - tile + 1), step))
    if starts[-1] + tile < total:
        starts.append(total - tile)
    return starts


def _merge_duplicates(candidates: list[TrackedDistance]) -> list[TrackedDistance]:
    """重叠块会把同一标签识别多次；保留置信度最高的一份。"""
    kept: list[TrackedDistance] = []
    for row in sorted(candidates, key=lambda item: item.confidence, reverse=True):
        if any(row.distance_m == other.distance_m and _overlap_ratio(row.bbox, other.bbox) >= 0.5
               for other in kept):
            continue
        kept.append(row)
    return kept


def _overlap_ratio(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """交集面积 / 较小框面积；重叠块给出的同一标签框几乎重合。"""
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return 0.0
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / min(area_a, area_b)

# ── 自定义三角旗浮标极速检测（椭圆视野内两阶段掩码模板匹配 + 局部 2x OCR） ──────────

_PIN_FLAG_TEMPLATE_CACHE: dict[str, tuple[np.ndarray, np.ndarray] | None] = {}


def _load_pin_flag_template(assets_dir: Path | None = None) -> tuple[np.ndarray, np.ndarray] | None:
    """加载 1080p 基准三角小旗 RGBA 模板，返回 (gray_tpl, alpha_mask)。"""
    from pathlib import Path as _Path
    key = str(assets_dir or '')
    if key in _PIN_FLAG_TEMPLATE_CACHE:
        return _PIN_FLAG_TEMPLATE_CACHE[key]
    cands = []
    if assets_dir is not None:
        cands.append(_Path(assets_dir) / 'map' / 'custom_pin_flag_rgba.png')
    cands.append(_Path(__file__).resolve().parents[2] / 'assets' / 'map' / 'custom_pin_flag_rgba.png')
    cands.append(_Path.cwd() / 'assets' / 'map' / 'custom_pin_flag_rgba.png')
    for p in cands:
        if p.exists():
            rgba = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
            if rgba is not None and rgba.ndim == 3 and rgba.shape[2] == 4:
                gray = cv2.cvtColor(rgba[:, :, :3], cv2.COLOR_BGR2GRAY)
                mask = (rgba[:, :, 3] > 64).astype(np.uint8) * 255
                _PIN_FLAG_TEMPLATE_CACHE[key] = (gray, mask)
                return gray, mask
    _PIN_FLAG_TEMPLATE_CACHE[key] = None
    return None


def _in_pin_ellipse(cx: float, cy: float, width: int, height: int) -> bool:
    """与 3D 浮标共用的 1300×760 中心椭圆（底部略放宽 4% 容忍脚底贴边小旗）。"""
    sx = width / 1920.0
    sy = height / 1080.0
    rx = 660.0 * sx
    ry = 395.0 * sy
    if rx <= 1.0 or ry <= 1.0:
        return True
    nx = (cx - width * 0.5) / rx
    ny = (cy - 555.0 * sy) / ry
    return (nx * nx + ny * ny) <= 1.04


def detect_custom_pin_flags(
    frame_bgr: np.ndarray,
    *,
    min_score: float = 0.72,
    max_hits: int = 4,
    prefer_bottom_center: bool = True,
    assets_dir=None,
) -> list[tuple[tuple[float, float], float]]:
    """在 3D 浮标中心椭圆内检测自定义三角小旗浮标，返回 [((cx, cy), score), ...]。

    采用两阶段加速（0.5x 初筛 Top-8 -> 1.0x 原分辨率掩码精配 + 白旗前景校验），
    1080p 下耗时约 6~12ms，不依赖颜色背景，雪地/水面/草地均稳健。
    """
    if frame_bgr is None or getattr(frame_bgr, 'ndim', 0) != 3 or frame_bgr.size == 0:
        return []
    tpl_pair = _load_pin_flag_template(assets_dir)
    if tpl_pair is None:
        return []
    tpl_gray_1080, tpl_mask_1080 = tpl_pair
    fh, fw = frame_bgr.shape[:2]
    sx, sy = fw / 1920.0, fh / 1080.0
    if abs(sy - 1.0) > 0.02:
        tw = max(8, int(round(tpl_gray_1080.shape[1] * sy)))
        th = max(8, int(round(tpl_gray_1080.shape[0] * sy)))
        tpl_gray = cv2.resize(tpl_gray_1080, (tw, th), interpolation=cv2.INTER_AREA)
        tpl_mask = (cv2.resize(tpl_mask_1080, (tw, th), interpolation=cv2.INTER_NEAREST) > 64).astype(np.uint8) * 255
    else:
        tpl_gray, tpl_mask = tpl_gray_1080, tpl_mask_1080
    th, tw = tpl_gray.shape[:2]

    # 裁剪到 1300×760 椭圆外接矩形（1080p: x∈[310,1610], y∈[160,928]）
    rx0 = max(0, int(round(300 * sx)))
    rx1 = min(fw, int(round(1620 * sx)))
    ry0 = max(0, int(round(160 * sy)))
    ry1 = min(fh, int(round(950 * sy)))
    if rx1 - rx0 <= tw + 4 or ry1 - ry0 <= th + 4:
        return []

    roi_bgr = frame_bgr[ry0:ry1, rx0:rx1, :3]
    roi_gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)

    # 阶段 1：半分辨率掩码初筛
    roi_half = cv2.resize(roi_gray, (max(1, roi_gray.shape[1] // 2), max(1, roi_gray.shape[0] // 2)),
                          interpolation=cv2.INTER_AREA)
    tpl_half = cv2.resize(tpl_gray, (max(4, tw // 2), max(4, th // 2)), interpolation=cv2.INTER_AREA)
    mask_half = (cv2.resize(tpl_mask, (tpl_half.shape[1], tpl_half.shape[0]),
                            interpolation=cv2.INTER_NEAREST) > 64).astype(np.uint8) * 255
    if roi_half.shape[0] <= tpl_half.shape[0] or roi_half.shape[1] <= tpl_half.shape[1]:
        return []
    coarse = cv2.matchTemplate(roi_half, tpl_half, cv2.TM_CCOEFF_NORMED, mask=mask_half)
    coarse = np.where(np.isfinite(coarse), coarse, -1.0)

    # 提取 Top-8 粗候选并在原分辨率 ±6px 窗口内精配
    hits: list[tuple[tuple[float, float], float]] = []
    fg_mask = (tpl_gray > 165) & (tpl_mask > 0)
    fg_count = max(1, int(np.count_nonzero(fg_mask)))
    pad = max(6, int(round(6 * sy)))
    for _ in range(8):
        _, cval, _, cloc = cv2.minMaxLoc(coarse)
        if cval < min_score - 0.14:
            break
        hx, hy = cloc
        coarse[max(0, hy - 8):hy + 9, max(0, hx - 8):hx + 9] = -1.0
        fx0 = max(0, hx * 2 - pad)
        fy0 = max(0, hy * 2 - pad)
        fx1 = min(roi_gray.shape[1], hx * 2 + tw + pad)
        fy1 = min(roi_gray.shape[0], hy * 2 + th + pad)
        if fx1 - fx0 < tw or fy1 - fy0 < th:
            continue
        sub_gray = roi_gray[fy0:fy1, fx0:fx1]
        fine = cv2.matchTemplate(sub_gray, tpl_gray, cv2.TM_CCOEFF_NORMED, mask=tpl_mask)
        fine = np.where(np.isfinite(fine), fine, -1.0)
        _, fval, _, floc = cv2.minMaxLoc(fine)
        if float(fval) < min_score:
            continue
        px = fx0 + floc[0]
        py = fy0 + floc[1]
        cx = rx0 + px + tw * 0.5
        cy = ry0 + py + th * 0.5
        if not _in_pin_ellipse(cx, cy, fw, fh):
            continue
        # 白旗前景亮度校验：排除暗色纹理偶然结构相似
        patch_bgr = roi_bgr[py:py + th, px:px + tw]
        patch_gray = roi_gray[py:py + th, px:px + tw]
        if patch_gray.shape != fg_mask.shape:
            continue
        bright_ratio = float(np.count_nonzero(patch_gray[fg_mask] >= 180)) / fg_count
        if bright_ratio < 0.55:
            continue
        # 去重（20px 内只保留最高分）
        if any(math.hypot(cx - ox, cy - oy) < 20.0 * sy for (ox, oy), _ in hits):
            continue
        hits.append(((float(cx), float(cy)), float(fval)))

    if prefer_bottom_center and len(hits) > 1:
        tx, ty = fw * 0.5, fh * 0.83
        hits.sort(key=lambda item: (math.hypot(item[0][0] - tx, item[0][1] - ty) / max(1.0, fh) - item[1] * 0.35))
    else:
        hits.sort(key=lambda item: item[1], reverse=True)
    return hits[:max_hits]


def read_pin_flag_distance(
    frame_bgr: np.ndarray,
    ocr: OCREngine | Callable[..., list],
    *,
    min_distance_m: int = 1,
    max_distance_m: int = 250,
    min_score: float = 0.72,
    min_confidence: float = 0.65,
    prefer_bottom_center: bool = True,
    assets_dir=None,
) -> TrackedDistance | None:
    """极速读取自定义三角小旗浮标下方距离（模板定位 + 单次 2x 局部 OCR）。"""
    if frame_bgr is None or getattr(frame_bgr, 'ndim', 0) != 3 or frame_bgr.size == 0 or ocr is None:
        return None
    fh, fw = frame_bgr.shape[:2]
    sy = fh / 1080.0
    hits = detect_custom_pin_flags(
        frame_bgr, min_score=min_score, max_hits=3,
        prefer_bottom_center=prefer_bottom_center, assets_dir=assets_dir,
    )
    if not hits:
        return None
    for (cx, cy), _score in hits:
        x0 = max(0, int(round(cx - 44.0 * sy)))
        y0 = max(0, int(round(cy + 10.0 * sy)))
        x1 = min(fw, int(round(cx + 44.0 * sy)))
        y1 = min(fh, int(round(cy + 46.0 * sy)))
        if x1 - x0 < 12 or y1 - y0 < 8:
            continue
        sub = frame_bgr[y0:y1, x0:x1, :3]
        up = cv2.resize(sub, (max(1, sub.shape[1] * 2), max(1, sub.shape[0] * 2)),
                        interpolation=cv2.INTER_CUBIC)
        cands = parse_distance_candidates(
            _call_ocr(ocr, up, min_confidence),
            origin=(x0, y0), scale=2.0, tile_size=(up.shape[1], up.shape[0]),
            min_distance_m=min_distance_m, max_distance_m=max_distance_m,
            min_confidence=min_confidence, edge_margin=1.0,
        )
        if not cands:
            # 复杂亮背景兜底：提取纯白文字反色成白底黑字再补跑一次局部 OCR
            hsv = cv2.cvtColor(up, cv2.COLOR_BGR2HSV)
            white = (hsv[:, :, 2] >= 185) & (hsv[:, :, 1] <= 70)
            enh = np.full_like(up, 255)
            enh[white] = (0, 0, 0)
            cands = parse_distance_candidates(
                _call_ocr(ocr, enh, min_confidence),
                origin=(x0, y0), scale=2.0, tile_size=(up.shape[1], up.shape[0]),
                min_distance_m=min_distance_m, max_distance_m=max_distance_m,
                min_confidence=min_confidence, edge_margin=1.0,
            )
        if cands:
            return max(cands, key=lambda r: r.confidence)
    return None
