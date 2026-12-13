"""DEPRECATED：旧「常驻浮标识别」锚点法已退役（由 YOLO+OCR 合并路径取代）。

本模块不再被常驻观察/API 接线，``BuoyDisplayWorker`` 不再创建；仅保留：
- 屏幕中心/椭圆常量 ``CX, CY, RX, RY`` 与八方向 ``NAMES`` 供
  :mod:`src.perception.yolo_buoy` 计算方向；
- 距离解析与 OCR 辅助函数供旧代码/测试参考。

外部浮标识别接入：距离文字锚点 + 八方向，仅用于屏幕显示。

识别思路（替代旧的模板匹配）：

1. 在中央椭圆外接矩形内用项目现有 PP-OCRv5 找「以 m 结尾的数字」，
   例如 ``161m``；距离直接取读到的值。
2. 记住上一次命中的文字框，下一帧先只 OCR 该框外扩的小块；小块丢失
   再扫整个中央区域；全区域也没有再把区域放大 1.5 倍识别一次。
3. 文字框上方约 40px 即浮标图标中心；图标周围环带内若有小箭头
   （chevron），说明目标在画面外，用椭圆归一化算八方向；没有箭头则
   目标在画面内，只按水平偏移分 左前/前/右前。
4. 画面内多个浮标全部返回，图标中心相距 <30px 的合并。

本模块只返回识别结果，不参与角色移动、导航或任何决策；默认关闭时由
:class:`BuoyDisplayWorker` 保证零线程、零 OCR 调用。

坐标按 1920x1080 客户区标定：其他 16:9 分辨率等比缩放；非 16:9 直接抛
``ValueError``（不静默猜分辨率）。
"""

from __future__ import annotations

import math
import queue
import re
import threading
import time

import cv2
import numpy as np

BASE_W, BASE_H = 1920, 1080
CX, CY, RX, RY = 949, 557, 760, 378      # 浮标所在的近似椭圆

# 中央椭圆外接矩形：1080p 下约 x 189..1709, y 179..935。
# 161m/169m 这类贴底标签会被 y=910 裁掉约 9px，回退路径向下多取 16px。
CENTER_PAD_Y = 16
UPSCALE = 1.5

# 文字框中心到图标中心的经验偏移；标签与图标的实际间距 24~45px，
# 40px 是两端折中（按 31x31 图标估）。
ICON_OFFSET_Y = 40
ICON_HALF = 15

# 跟踪块：上次文字框外扩 ±60 x ±30。
TRACK_PAD_X, TRACK_PAD_Y = 60, 30

# 同屏多个浮标：图标中心间距小于该值视为同一个。
MERGE_DIST = 30

# 箭头环带（图标中心为圆心）。实测白色 i|> 标记的箭头距图标约 67px，
# 比方案里的 24~62px 略远，因此上限放宽到 70px。
ARROW_RING = (24, 70)
ARROW_AREA = (8, 150)
ARROW_MAX_SIDE = 20

DIST_RE = re.compile(r"(?<!\d)(\d{1,4})\s*m(?!s)")
NAMES = ["前", "右前", "右", "右后", "后", "左后", "左", "左前"]

_TRACK_LOCK = threading.Lock()
_LAST_TEXT_BOXES = []          # 上一次命中的文字框列表 (x, y, w, h)，整帧坐标


def reset_tracking() -> None:
    """清空「上次命中文字框」，供测试和任务重开时使用。"""
    global _LAST_TEXT_BOXES
    with _TRACK_LOCK:
        _LAST_TEXT_BOXES = []


def normalize_frame(frame_bgr):
    """统一成 1920x1080 客户区；1922x1112 裁掉标题栏，其余 16:9 等比缩放。"""
    if frame_bgr is None or getattr(frame_bgr, "ndim", 0) < 2:
        raise ValueError("浮标识别需要 BGR 整帧图像")
    height, width = frame_bgr.shape[:2]
    if (width, height) == (BASE_W, BASE_H):
        return frame_bgr
    if (width, height) == (1922, 1112):      # 100% 缩放下带标题栏的手动截图
        return frame_bgr[31:1111, 1:1921]
    if abs(width / height - 16 / 9) > 0.01:
        raise ValueError(f"只支持 16:9 客户区截图，收到 {width}x{height}")
    return cv2.resize(frame_bgr, (BASE_W, BASE_H), interpolation=cv2.INTER_AREA)


# ── OCR 与距离解析 ─────────────────────────────────────────────

def _center_rect(width: int, height: int, pad_y: int = 0):
    x0 = max(0, CX - RX)
    x1 = min(width, CX + RX)
    y0 = max(0, CY - RY - pad_y)
    y1 = min(height, CY + RY + pad_y)
    return x0, y0, x1, y1


def _parse_distance(text: str):
    r"""从 OCR 文本里取 ``(\d{1,4})m``；``ms`` 明确排除。"""
    match = DIST_RE.search(str(text or ""))
    return int(match.group(1)) if match else None


def _hits_from_boxes(boxes, offset_x: int, offset_y: int, scale: float = 1.0):
    """把 OCR 结果里的距离文字映射回整帧坐标。"""
    hits = []
    for box in boxes or ():
        distance = _parse_distance(getattr(box, "name", ""))
        if distance is None:
            continue
        x = int(round(box.x / scale)) + offset_x
        y = int(round(box.y / scale)) + offset_y
        w = max(1, int(round(box.width / scale)))
        h = max(1, int(round(box.height / scale)))
        confidence = float(getattr(box, "confidence", 0.0) or 0.0)
        hits.append((distance, confidence, (x, y, w, h)))
    return hits


def _ocr_center(img, engine, *, pad_y: int = 0, scale: float = 1.0):
    """OCR 中央椭圆外接矩形；返回 (hits, 耗时 ms)。异常一律当作没读到。"""
    height, width = img.shape[:2]
    x0, y0, x1, y1 = _center_rect(width, height, pad_y)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return [], 0.0
    if scale != 1.0:
        crop = cv2.resize(crop, None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_LINEAR)
    started = time.perf_counter()
    try:
        boxes = engine.ocr(crop)
    except Exception:  # noqa: BLE001 - OCR 失败只表示这一路没读到
        boxes = []
    elapsed = (time.perf_counter() - started) * 1000.0
    return _hits_from_boxes(boxes, x0, y0, scale), elapsed


def _track_rect(last_box, width: int, height: int):
    x, y, w, h = last_box
    return (max(0, x - TRACK_PAD_X), max(0, y - TRACK_PAD_Y),
            min(width, x + w + TRACK_PAD_X), min(height, y + h + TRACK_PAD_Y))


def _ocr_track(img, engine, last_box):
    """只 OCR 上次文字框附近的小块；返回 (hits, 耗时 ms)。"""
    height, width = img.shape[:2]
    x0, y0, x1, y1 = _track_rect(last_box, width, height)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return [], 0.0
    started = time.perf_counter()
    try:
        boxes = engine.ocr(crop)
    except Exception:  # noqa: BLE001
        boxes = []
    elapsed = (time.perf_counter() - started) * 1000.0
    return _hits_from_boxes(boxes, x0, y0, 1.0), elapsed


# ── 箭头（chevron）与方向 ──────────────────────────────────────

def _overlaps(box, text_box) -> bool:
    x, y, w, h = box
    tx, ty, tw, th = text_box
    return not (x + w < tx - 1 or tx + tw < x - 1
                or y + h < ty - 1 or ty + th < y - 1)


def _arrow_masks(hsv):
    """箭头颜色掩码。实测只有亮薄荷绿与白色两种，其余高饱和色块是背景。"""
    h = hsv[:, :, 0].astype(int)
    s = hsv[:, :, 1].astype(int)
    v = hsv[:, :, 2].astype(int)
    green = ((h >= 60) & (h <= 92) & (s >= 120) & (v >= 170)).astype(np.uint8)
    white = ((s <= 55) & (v >= 200)).astype(np.uint8)
    return green, white


def _has_chevron(img, icon_cx: int, icon_cy: int, text_box) -> bool:
    """图标周围环带内是否有小箭头；箭头颜色/形状判据见 _arrow_masks。"""
    height, width = img.shape[:2]
    radius = ARROW_RING[1] + 10
    x0 = max(0, icon_cx - radius)
    x1 = min(width, icon_cx + radius + 1)
    y0 = max(0, icon_cy - radius)
    y1 = min(height, icon_cy + radius + 1)
    roi = img[y0:y1, x0:x1]
    if roi.size == 0:
        return False
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    for mask in _arrow_masks(hsv):
        count, _, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, count):
            x, y, w, h, area = stats[i]
            if not (ARROW_AREA[0] <= area <= ARROW_AREA[1]
                    and w <= ARROW_MAX_SIDE and h <= ARROW_MAX_SIDE):
                continue
            box = (int(x) + x0, int(y) + y0, int(w), int(h))
            if text_box is not None and _overlaps(box, text_box):
                continue
            dx = float(centroids[i][0]) + x0 - icon_cx
            dy = float(centroids[i][1]) + y0 - icon_cy
            distance = math.hypot(dx, dy)
            if ARROW_RING[0] <= distance <= ARROW_RING[1]:
                return True
    return False


def _direction(icon_cx: int, icon_cy: int, offscreen: bool):
    if offscreen:   # 画面外：椭圆归一化后算八方向
        angle = math.degrees(math.atan2((icon_cx - CX) / RX,
                                        -(icon_cy - CY) / RY)) % 360
    else:           # 画面内：只按水平偏移分 左前/前/右前；600 为经验值
        angle = math.degrees(math.atan2(icon_cx - CX, 600)) % 360
    return NAMES[round(angle / 45) % 8], round(angle, 1)


# ── 类型（只在颜色/形状明确时给具体类型，否则「未知」）────────────

def _classify_icon(img, icon_cx: int, icon_cy: int) -> str:
    height, width = img.shape[:2]
    x0 = max(0, icon_cx - ICON_HALF)
    x1 = min(width, icon_cx + ICON_HALF + 1)
    y0 = max(0, icon_cy - ICON_HALF)
    y1 = min(height, icon_cy + ICON_HALF + 1)
    patch = img[y0:y1, x0:x1]
    if patch.size == 0:
        return "未知"
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    h = hsv[:, :, 0].astype(int)
    s = hsv[:, :, 1].astype(int)
    v = hsv[:, :, 2].astype(int)
    total = max(1, int((v >= 90).sum()))          # 只统计可见像素，压低背景占比
    white = float(((s <= 65) & (v >= 165)).sum()) / total
    yellow = float(((h >= 15) & (h <= 35) & (s >= 90) & (v >= 140)).sum()) / total
    brown = float(((h >= 5) & (h <= 20) & (s >= 90) & (v >= 60) & (v <= 190)).sum()) / total
    purple = float(((h >= 130) & (h <= 168) & (s >= 70) & (v >= 100)).sum()) / total
    cyan = float(((h >= 90) & (h <= 130) & (s >= 70) & (v >= 100)).sum()) / total

    if (purple >= 0.06 or cyan >= 0.15) and white >= 0.18:   # 奇波：紫/蓝鸟 + 白描边
        return "奇波"
    if white >= 0.30 and yellow >= 0.10:                      # 蛋：白壳 + 黄色雏鸟
        return "蛋"
    if brown >= 0.30 and white < 0.30:                        # 原木：棕色木堆
        return "原木"
    if white >= 0.50 and yellow < 0.08 and (purple + cyan) < 0.10 and brown < 0.20:
        return "旗子"                                         # 白色 i|> 传送标记
    return "未知"


# ── 结果组装 ───────────────────────────────────────────────────

def _merge_targets(targets):
    """图标中心相距 <MERGE_DIST 的合并；按置信度优先，最后按距离降序。"""
    ordered = sorted(targets, key=lambda t: t.get("confidence", 0.0), reverse=True)
    kept = []
    for target in ordered:
        cx, cy = target["icon_center"]
        if any(math.hypot(cx - k["icon_center"][0], cy - k["icon_center"][1]) < MERGE_DIST
               for k in kept):
            continue
        kept.append(target)
    kept.sort(key=lambda t: t.get("distance") or 0, reverse=True)
    return kept


def _build_targets(img, hits):
    targets = []
    for distance, confidence, box in hits:
        x, y, w, h = box
        icon_cx = x + w // 2
        icon_cy = y + h // 2 - ICON_OFFSET_Y
        offscreen = _has_chevron(img, icon_cx, icon_cy, box)
        direction, angle = _direction(icon_cx, icon_cy, offscreen)
        targets.append({
            "type": _classify_icon(img, icon_cx, icon_cy),
            "direction": direction,
            "angle": angle,
            "distance": distance,
            "offscreen": offscreen,
            "confidence": round(float(confidence), 3),
            "box": box,
            "icon_center": (icon_cx, icon_cy),
        })
    return _merge_targets(targets)


def _empty(path: str = "none", timings=None) -> dict:
    return {"found": False, "targets": [], "path": path,
            "ocr_ms": 0.0, "timings": timings or {"track": None, "full": None, "upscale": None}}


def detect(frame_bgr, *, with_distance: bool = True) -> dict:
    """识别内存中的 BGR 整帧，返回所有浮标的方向/距离/类型。

    返回值::

        {"found": bool, "targets": [...], "path": "track|full|upscale|none",
         "ocr_ms": float, "timings": {"track": ms|None, "full": ms|None,
                                      "upscale": ms|None}}

    任何异常都收敛为「没有浮标」，由调用方决定是否显示；不写 pose/report/control。
    """
    global _LAST_TEXT_BOXES
    timings = {"track": None, "full": None, "upscale": None}
    try:
        img = normalize_frame(frame_bgr)
    except Exception:  # noqa: BLE001 - 非法帧只表示没有浮标
        return _empty("invalid", timings)
    if not with_distance:      # 新方案以距离文字为锚点，不读距离就无法定位
        return _empty("disabled", timings)

    try:
        from src.core.ocr import get_ocr_engine
        engine = get_ocr_engine()
    except Exception:  # noqa: BLE001 - OCR 不可用时不显示
        return _empty("no_engine", timings)

    path, hits, elapsed = "none", [], 0.0
    with _TRACK_LOCK:
        last_boxes = list(_LAST_TEXT_BOXES)
    if last_boxes:
        tracked, track_ms = [], 0.0
        for last_box in last_boxes:
            block_hits, block_ms = _ocr_track(img, engine, last_box)
            tracked.extend(block_hits)
            track_ms += block_ms
        timings["track"] = track_ms
        if tracked:
            hits, path, elapsed = tracked, "track", track_ms
    if not hits:
        hits, timings["full"] = _ocr_center(img, engine, pad_y=0, scale=1.0)
        if hits:
            path, elapsed = "full", timings["full"]
    if not hits:
        hits, timings["upscale"] = _ocr_center(img, engine,
                                               pad_y=CENTER_PAD_Y, scale=UPSCALE)
        if hits:
            path, elapsed = "upscale", timings["upscale"]

    if not hits:
        return _empty("none", timings)

    targets = _build_targets(img, hits)
    if not targets:
        return _empty(path, timings)
    with _TRACK_LOCK:
        _LAST_TEXT_BOXES = [target["box"] for target in targets]
    return {"found": True, "targets": targets, "path": path,
            "ocr_ms": round(float(elapsed), 1), "timings": timings}


# ── 叠加层面板（每条结果一个独立小面板）─────────────────────────

BUOY_PANEL_X = 40
BUOY_PANEL_TOP = 360          # 第一个面板距帧底的距离
BUOY_PANEL_H = 34
BUOY_PANEL_GAP = 6
BUOY_PANEL_MIN_W, BUOY_PANEL_MAX_W = 140, 320
BUOY_PANEL_EMPTY_W = 120


def _panel_label(target) -> str:
    """单条面板文案：``蛋 右后 86m``（不带「浮标」前缀）。"""
    kind = target.get("type") or "未知"
    direction = target.get("direction") or "?"
    text = f"{kind} {direction}"
    distance = target.get("distance")
    if distance is not None:
        text += f" {distance}m"
    return text


def _panel_width(label: str) -> int:
    """按显示宽度估算面板宽度：中文 13px、ascii 7px，再留 20px 内边距。"""
    text_w = sum(13 if ord(ch) > 127 else 7 for ch in str(label or ""))
    return max(BUOY_PANEL_MIN_W, min(BUOY_PANEL_MAX_W, text_w + 20))


def format_status(result, limit: int = 2) -> str:
    """叠加层单行文案：``无浮标`` / ``浮标 未知 前 161m | 浮标 未知 左 17m``。

    最多显示 ``limit`` 条（超长截断），只读不写。
    """
    if isinstance(result, dict):
        targets = result.get("targets") or []
    else:
        targets = result or []
    if not targets:
        return "无浮标"
    parts = []
    for target in targets[:max(1, int(limit))]:
        kind = target.get("type") or "未知"
        direction = target.get("direction") or "?"
        text = f"浮标 {kind} {direction}"
        distance = target.get("distance")
        if distance is not None:
            text += f" {distance}m"
        parts.append(text)
    return " | ".join(parts)


class BuoyDisplayWorker:
    """DEPRECATED：旧锚点法的显示线程，已不再被常驻观察接线。

    独立后台线程：节流识别并写左下角叠加层。

    - ``enabled=False``：不建队列、不建线程、不调用 OCR，``submit`` 立即返回 False。
    - 队列 maxsize=1：只保留最新一帧，旧帧被覆盖。
    - 识别间隔至少 ``interval_s``（默认 1.0s），异常全部吞掉并计数。
    - 只调用 :func:`detect` 和叠加层更新，不触碰 pose/report/control。
    """

    def __init__(self, enabled: bool, *, interval_s: float = 1.0, max_lines: int = 2):
        self.enabled = bool(enabled)
        self.interval_s = max(0.5, float(interval_s))
        self.max_lines = max(1, min(3, int(max_lines)))
        self._queue = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._processed = 0
        self._errors = 0
        self._last_error = None
        self._last_result = None
        if not self.enabled:
            return
        self._queue = queue.Queue(maxsize=1)
        self._thread = threading.Thread(target=self._run, name="apap-buoy-display",
                                        daemon=True)
        self._thread.start()

    def submit(self, frame) -> bool:
        """投递最新帧；未启用/空帧/异常都立即返回 False，绝不阻塞调用线程。"""
        if not self.enabled or self._queue is None or frame is None:
            return False
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                return False
        except Exception:  # noqa: BLE001
            with self._lock:
                self._errors += 1
                self._last_error = "submit_failed"
            return False
        return True

    def stats(self) -> dict:
        with self._lock:
            return {"processed": self._processed, "errors": self._errors,
                    "last_error": self._last_error}

    def set_interval(self, interval_s: float) -> None:
        """运行时更新识别间隔；不打断已经开始的等待，下一轮生效。"""
        self.interval_s = max(0.5, float(interval_s))

    def set_max_lines(self, max_lines: int) -> None:
        self.max_lines = max(1, min(3, int(max_lines)))

    def close(self, timeout: float = 2.0) -> None:
        if not self.enabled:
            return
        self._stop.set()
        if self._queue is not None:
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            try:
                thread.join(max(0.0, float(timeout)))
            except Exception:  # noqa: BLE001
                pass

    def _run(self) -> None:
        last = 0.0
        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            except Exception:  # noqa: BLE001
                return
            if frame is None:
                return
            wait = self.interval_s - (time.monotonic() - last)
            if wait > 0 and self._stop.wait(wait):
                return
            # 等待期间可能又来了更新的帧：丢弃旧的，只处理最新。
            try:
                while True:
                    newer = self._queue.get_nowait()
                    if newer is None:
                        return
                    frame = newer
            except queue.Empty:
                pass
            last = time.monotonic()
            try:
                result = detect(frame)
                self._last_result = result
                self._publish(result, frame)
                with self._lock:
                    self._processed += 1
            except Exception as exc:  # noqa: BLE001 - 显示失败绝不影响巡航
                with self._lock:
                    self._errors += 1
                    self._last_error = f"{type(exc).__name__}: {exc}"[:200]

    def _publish(self, result: dict, frame) -> None:
        from src.perception.debug_overlay import COLOR_YELLOW, OverlayBox, get_debug_overlay
        overlay = get_debug_overlay()
        if not overlay.is_enabled():
            return
        height, width = frame.shape[:2]
        top = height - BUOY_PANEL_TOP
        targets = result.get("targets") or []
        boxes = []
        if not targets:
            boxes.append(OverlayBox(
                x=BUOY_PANEL_X, y=top, w=BUOY_PANEL_EMPTY_W, h=BUOY_PANEL_H,
                label="无浮标", color_bgr=COLOR_YELLOW, filled=True,
            ))
        else:
            for index, target in enumerate(targets[:self.max_lines]):
                label = _panel_label(target)
                boxes.append(OverlayBox(
                    x=BUOY_PANEL_X,
                    y=top + index * (BUOY_PANEL_H + BUOY_PANEL_GAP),
                    w=_panel_width(label), h=BUOY_PANEL_H, label=label,
                    color_bgr=COLOR_YELLOW, filled=True,
                ))
        overlay.update_layer("buoy_status", boxes, frame_size=(width, height))
