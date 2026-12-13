"""常驻 YOLO 浮标识别：用训练好的 YOLO11s 实时检测，仅把框与面板画到叠加层。

- 模型：``assets/yolo/buoy_v5/openvino``（由 ``best.pt`` 导出的 OpenVINO IR，
  960x960 输入、7 类、CPU 推理）。
- 预处理：letterbox 到 960x960；后处理：逐类置信度阈值 + NMS（IoU 0.45）。
- 距离：对浮标/任务图标框正下方条带做 4x 放大 PP-OCRv5，读不到再放大到 6x
  重试一次，正则 ``\\d{1,4}\\s*m(?!s)``。
- 方向：框中心相对屏幕中心按椭圆归一化八方向（常量沿用 waypoint_buoy）。
- 离屏：对同一帧复用旧锚点 ``waypoint_buoy.detect`` 的 chevron 判定，把画面外
  目标按方向追加到同一 HUD 上方状态面板；旧 worker 不再画自己的第二层面板。
- 只提供 :func:`detect_yolo` / :func:`detect` 与 :class:`YoloDisplayWorker`，
  不写 pose/report，不参与控制与导航；默认关闭时线程与队列都不创建。
"""

from __future__ import annotations

from pathlib import Path
import math
import queue
import re
import threading
import time

import cv2
import numpy as np

from skibo.hud_model import HUD_MARGIN, HUD_XYZ_HEIGHT

IMGSZ = 960
CONF_THRESHOLD = 0.25
IOU_THRESHOLD = 0.45
LETTERBOX_VALUE = 114

# 距离文字条带：框正下方，中心 x ±40，高 34；4x 读不到再用 6x（4*1.5）。
DISTANCE_STRIP_HALF_W = 40
DISTANCE_STRIP_H = 34
DISTANCE_UPSCALES = (4.0, 6.0)
DISTANCE_CLASSES = frozenset({"buoy_kibo", "buoy_egg", "buoy_other", "task_icon"})
DIST_RE = re.compile(r"(?<!\d)(\d{1,4})\s*m(?!s)")

# 左下角面板：锚定游戏内常驻 HUD 面板正上方（沿用 waypoint_buoy 的白色圆角布局）。
# HUD 矩形来源：skibo.hud_model.HudGeometry.client_rect()，即客户区左下角
# (HUD_MARGIN, height - hud_height - HUD_MARGIN, HUD_WIDTH, hud_height)。
# hud_height 在 HUD_HEIGHT(140) 与显示 XYZ 行时的 HUD_XYZ_HEIGHT(162) 间切换；
# 这里按较高的 162 预留，保证两种模式下都不压住 HUD 内容。1080p 下：
#   HUD 顶边 = 1080 - 162 - 12 = 906
#   面板顶边 = 906 - 8 - 34 = 864
PANEL_X = HUD_MARGIN          # 与 HUD 面板左边对齐（客户区 x=12）
PANEL_HUD_GAP = 8             # 面板底边与 HUD 顶边的间距
PANEL_H = 34
PANEL_GAP = 6
PANEL_MIN_W, PANEL_MAX_W = 140, 320

CLASS_NAMES = {
    0: "buoy_kibo",
    1: "buoy_egg",
    2: "task_icon",
    3: "hp_bar",
    4: "lockon",
    5: "kibo_ring",
    6: "buoy_other",
}

CLASS_LABELS_ZH = {
    "buoy_kibo": "奇波浮标",
    "buoy_egg": "蛋浮标",
    "task_icon": "任务图标",
    "hp_bar": "怪物血条",
    "lockon": "锁定",
    "kibo_ring": "奇波环",
    "buoy_other": "其他浮标",
}

# Win32 COLORREF 0x00BBGGRR，与 debug_overlay.OverlayBox 一致。
CLASS_COLORS = {
    "buoy_kibo": 0x002A2AFF,     # 红
    "buoy_egg": 0x0000D6FF,      # 黄
    "task_icon": 0x00FFE500,     # 青
    "hp_bar": 0x003030FF,        # 橙红
    "lockon": 0x00FF00FF,        # 品红
    "kibo_ring": 0x0050E060,     # 绿
    "buoy_other": 0x00C0C0C0,    # 灰
}
DEFAULT_COLOR = 0x00FFFFFF

_MODEL_DIR = Path(__file__).resolve().parents[2] / "assets" / "yolo" / "buoy_v5" / "openvino"
_MODEL_XML = _MODEL_DIR / "best.xml"

_MODEL_LOCK = threading.Lock()
_COMPILED = None


def model_path() -> Path:
    """OpenVINO IR 的 xml 路径；调用方可用它判断模型是否已导出。"""
    return _MODEL_XML


def _compiled():
    """惰性加载并编译 OpenVINO IR；首次调用约 1s，之后复用。"""
    global _COMPILED
    if _COMPILED is not None:
        return _COMPILED
    with _MODEL_LOCK:
        if _COMPILED is None:
            if not _MODEL_XML.is_file():
                raise FileNotFoundError(f"YOLO 模型不存在：{_MODEL_XML}")
            import openvino as ov
            core = ov.Core()
            model = core.read_model(str(_MODEL_XML))
            _COMPILED = core.compile_model(model, "CPU")
    return _COMPILED


def letterbox(frame_bgr):
    """等比缩放到 960x960 居中，返回 (canvas, scale, pad_x, pad_y)。"""
    height, width = frame_bgr.shape[:2]
    if width <= 0 or height <= 0:
        raise ValueError("YOLO 识别需要非空 BGR 整帧图像")
    scale = min(IMGSZ / width, IMGSZ / height)
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))
    resized = cv2.resize(frame_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((IMGSZ, IMGSZ, 3), LETTERBOX_VALUE, np.uint8)
    pad_x = (IMGSZ - new_w) // 2
    pad_y = (IMGSZ - new_h) // 2
    canvas[pad_y:pad_y + new_h, pad_x:pad_x + new_w] = resized
    return canvas, scale, pad_x, pad_y


def _nms(boxes: np.ndarray, scores: np.ndarray) -> list[int]:
    """单类 NMS，boxes 为 xyxy；返回保留下标（按置信度降序）。"""
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[rest] - inter
        iou = np.divide(inter, union, out=np.zeros_like(inter), where=union > 0)
        order = rest[iou <= IOU_THRESHOLD]
    return keep


def _postprocess(output: np.ndarray, scale: float, pad_x: float, pad_y: float,
                 width: int, height: int) -> list[dict]:
    """把 (1, 4+7, N) 输出解析回原图坐标。"""
    predictions = np.asarray(output, dtype=np.float32)
    if predictions.ndim == 3:
        predictions = predictions[0]
    if predictions.shape[0] != 4 + len(CLASS_NAMES):
        predictions = predictions.T
    if predictions.shape[0] != 4 + len(CLASS_NAMES):
        raise ValueError(f"YOLO 输出形状无效：{np.asarray(output).shape}")
    boxes_cxcywh = predictions[:4].T          # N x 4
    class_scores = predictions[4:].T          # N x 7
    class_ids = class_scores.argmax(axis=1)
    scores = class_scores.max(axis=1)
    keep_mask = scores >= CONF_THRESHOLD
    if not keep_mask.any():
        return []
    boxes_cxcywh = boxes_cxcywh[keep_mask]
    class_ids = class_ids[keep_mask]
    scores = scores[keep_mask]

    cx, cy, bw, bh = (boxes_cxcywh[:, i] for i in range(4))
    boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)

    detections = []
    for class_id in np.unique(class_ids):
        class_mask = class_ids == class_id
        keep = _nms(boxes[class_mask], scores[class_mask])
        if not keep:
            continue
        boxes_cls = boxes[class_mask][keep]
        scores_cls = scores[class_mask][keep]
        for box, score in zip(boxes_cls, scores_cls):
            x1 = (float(box[0]) - pad_x) / scale
            y1 = (float(box[1]) - pad_y) / scale
            x2 = (float(box[2]) - pad_x) / scale
            y2 = (float(box[3]) - pad_y) / scale
            x1 = int(round(min(max(x1, 0.0), width - 1)))
            y1 = int(round(min(max(y1, 0.0), height - 1)))
            x2 = int(round(min(max(x2, 0.0), width - 1)))
            y2 = int(round(min(max(y2, 0.0), height - 1)))
            if x2 <= x1 or y2 <= y1:
                continue
            name = CLASS_NAMES.get(int(class_id), "unknown")
            detections.append({
                "class_id": int(class_id),
                "class_name": name,
                "class_label": CLASS_LABELS_ZH.get(name, name),
                "conf": round(float(score), 3),
                "box": (x1, y1, x2, y2),
            })
    detections.sort(key=lambda item: item["conf"], reverse=True)
    return detections


def detect_yolo(frame_bgr) -> list[dict]:
    """检测一帧 BGR 图像，返回 ``[{class_name, conf, box(x1,y1,x2,y2)}, ...]``。

    坐标已映射回原图并裁剪到图像范围内；不做任何写入或控制。
    """
    if frame_bgr is None or getattr(frame_bgr, "ndim", 0) != 3 or frame_bgr.shape[2] != 3:
        raise ValueError("YOLO 识别需要 BGR 三通道整帧图像")
    height, width = frame_bgr.shape[:2]
    canvas, scale, pad_x, pad_y = letterbox(frame_bgr)
    blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    blob = np.ascontiguousarray(blob.transpose(2, 0, 1)[None, ...])
    result = _compiled()([blob])
    output = next(iter(result.values()))
    return _postprocess(output, scale, pad_x, pad_y, width, height)


# ── 距离 OCR ───────────────────────────────────────────────────

def parse_distance(text: str):
    """从 OCR 文本里取 ``(\\d{1,4})m``；``ms`` 明确排除。"""
    match = DIST_RE.search(str(text or ""))
    return int(match.group(1)) if match else None


def _distance_strip(frame_bgr, box):
    x1, y1, x2, y2 = box
    height, width = frame_bgr.shape[:2]
    cx = (int(x1) + int(x2)) // 2
    x0 = max(0, cx - DISTANCE_STRIP_HALF_W)
    x3 = min(width, cx + DISTANCE_STRIP_HALF_W)
    y0 = max(0, min(height, int(y2)))
    y3 = max(0, min(height, int(y2) + DISTANCE_STRIP_H))
    if x3 - x0 < 8 or y3 - y0 < 8:
        return None
    return frame_bgr[y0:y3, x0:x3]


def read_distance(frame_bgr, box, engine=None):
    """读取框正下方距离文字；返回米数或 None。

    ``engine`` 可注入（测试/复用）；默认懒加载项目 PP-OCRv5。
    """
    strip = _distance_strip(frame_bgr, box)
    if strip is None:
        return None
    if engine is None:
        try:
            from src.core.ocr import get_ocr_engine
            engine = get_ocr_engine()
        except Exception:  # noqa: BLE001 - OCR 不可用只表示没读到距离
            return None
    for scale in DISTANCE_UPSCALES:
        crop = cv2.resize(strip, None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_CUBIC)
        try:
            boxes = engine.ocr(crop)
        except Exception:  # noqa: BLE001
            boxes = []
        best = None
        for text_box in boxes or ():
            distance = parse_distance(getattr(text_box, "name", ""))
            if distance is None:
                continue
            confidence = float(getattr(text_box, "confidence", 0.0) or 0.0)
            if best is None or confidence > best[1]:
                best = (distance, confidence)
        if best is not None:
            return best[0]
    return None


# ── 方向与面板 ─────────────────────────────────────────────────

def direction_for_box(box):
    """框中心相对屏幕中心的椭圆归一化八方向；返回 (方向, 角度)。"""
    from src.image.waypoint_buoy import CX, CY, RX, RY, NAMES
    cx = (float(box[0]) + float(box[2])) / 2.0
    cy = (float(box[1]) + float(box[3])) / 2.0
    angle = math.degrees(math.atan2((cx - CX) / RX, (CY - cy) / RY)) % 360
    return NAMES[round(angle / 45) % 8], round(angle, 1)


def panel_label(target: dict) -> str:
    """面板一行：``奇波浮标 前 144m`` / ``怪物血条 前 -``。"""
    label = target.get("class_label") or CLASS_LABELS_ZH.get(
        target.get("class_name", ""), target.get("class_name", "未知"))
    direction = target.get("direction") or "?"
    distance = target.get("distance")
    text = f"{label} {direction}"
    return text + (f" {distance}m" if distance is not None else " -")


def _panel_width(label: str) -> int:
    text_w = sum(13 if ord(ch) > 127 else 7 for ch in str(label or ""))
    return max(PANEL_MIN_W, min(PANEL_MAX_W, text_w + 20))


def panel_top(height: int) -> int:
    """面板第一行的顶边（帧/客户区像素）：HUD 面板顶边再上移间距与一行面板高。"""
    hud_top = int(height) - HUD_XYZ_HEIGHT - HUD_MARGIN
    return hud_top - PANEL_HUD_GAP - PANEL_H


def detect(frame_bgr, *, with_distance: bool = True) -> list[dict]:
    """YOLO 检测 + 距离 OCR + 方向，返回带 ``distance``/``direction`` 的目标。

    只读；任何 OCR 失败都只让该目标 ``distance`` 为 None，不影响 YOLO 框。
    """
    targets = detect_yolo(frame_bgr)
    engine = None
    if with_distance and any(t["class_name"] in DISTANCE_CLASSES for t in targets):
        try:
            from src.core.ocr import get_ocr_engine
            engine = get_ocr_engine()
        except Exception:  # noqa: BLE001
            engine = None
    for target in targets:
        direction, angle = direction_for_box(target["box"])
        target["direction"] = direction
        target["angle"] = angle
        target["distance"] = (read_distance(frame_bgr, target["box"], engine)
                              if engine is not None and target["class_name"] in DISTANCE_CLASSES
                              else None)
    if with_distance:
        targets = merge_offscreen_targets(frame_bgr, targets)
    return targets


# 旧锚点 chevron 离屏条目：与 YOLO 检测按图标中心/距离去重。
ANCHOR_DEDUPE_PX = 30
ANCHOR_CLASS_MAP = {"奇波": "buoy_kibo", "蛋": "buoy_egg", "旗子": "task_icon"}


def _anchor_offscreen_targets(frame_bgr, *, anchor_detect=None):
    """调用旧锚点 ``waypoint_buoy.detect``，只返回 chevron 判定离屏的目标。

    旧模块负责「绿/白箭头 → 画面外」与椭圆八方向判定；这里只把结果换算回
    当前帧坐标并映射成面板类别字段，绝不由旧 worker 自己画叠加层面板。
    """
    if anchor_detect is None:
        from src.image.waypoint_buoy import detect as anchor_detect
    try:
        result = anchor_detect(frame_bgr)
        from src.image.waypoint_buoy import BASE_H, BASE_W
    except Exception:  # noqa: BLE001 - 旧链路失败只表示本帧没有离屏条目
        return []
    targets = result.get("targets") if isinstance(result, dict) else None
    if not targets:
        return []
    height, width = frame_bgr.shape[:2]
    sx, sy = width / float(BASE_W), height / float(BASE_H)
    offscreen = []
    for target in targets:
        if not target.get("offscreen"):
            continue
        class_name = ANCHOR_CLASS_MAP.get(target.get("type") or "", "buoy_other")
        icon = target.get("icon_center")
        offscreen.append({
            "class_name": class_name,
            "class_label": CLASS_LABELS_ZH.get(class_name, class_name),
            "conf": round(float(target.get("confidence", 0.0) or 0.0), 3),
            "box": None,
            "direction": target.get("direction") or "?",
            "angle": target.get("angle"),
            "distance": target.get("distance"),
            "offscreen": True,
            "source": "anchor",
            "icon_center": ((float(icon[0]) * sx, float(icon[1]) * sy)
                            if icon else None),
        })
    return offscreen


def _same_anchor_target(target, yolo_targets) -> bool:
    """按图标中心 <30px 或距离相同判定为 YOLO 已检出的同一条目标。"""
    icon = target.get("icon_center")
    distance = target.get("distance")
    for other in yolo_targets:
        other_distance = other.get("distance")
        if (distance is not None and other_distance is not None
                and int(distance) == int(other_distance)):
            return True
        box = other.get("box")
        if icon and box:
            cx = (float(box[0]) + float(box[2])) / 2.0
            cy = (float(box[1]) + float(box[3])) / 2.0
            if math.hypot(float(icon[0]) - cx, float(icon[1]) - cy) < ANCHOR_DEDUPE_PX:
                return True
    return False


def merge_offscreen_targets(frame_bgr, yolo_targets, *, anchor_detect=None):
    """把旧锚点 chevron 判出的离屏目标追加进 YOLO 面板目标列表。

    去重后仍只有 ``yolo_status`` 一层左下角面板；旧模块只提供方向判定，
    不写自己的叠加层。``anchor_detect`` 可注入，供测试复用脚本化识别结果。
    """
    merged = list(yolo_targets)
    for target in _anchor_offscreen_targets(frame_bgr, anchor_detect=anchor_detect):
        if _same_anchor_target(target, merged):
            continue
        merged.append(target)
    return merged


class YoloDisplayWorker:
    """独立后台线程：节流检测 + 距离 OCR，并把框与左下角面板写到叠加层。

    - ``enabled=False``：不建队列、不建线程、不加载模型，``submit`` 立即返回 False。
    - 队列 maxsize=1：只保留最新一帧，旧帧被覆盖。
    - 推理间隔至少 ``interval_s``（默认 1.0s）。
    - 只调用 :func:`detect` 和叠加层更新，不触碰 pose/report/control。
    """

    def __init__(self, enabled: bool, *, interval_s: float = 1.0,
                 with_distance: bool = True):
        self.enabled = bool(enabled)
        self.interval_s = max(0.2, float(interval_s))
        self.with_distance = bool(with_distance)
        self._queue = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._processed = 0
        self._errors = 0
        self._last_error = None
        self._last_result = None
        self._hwnd = None
        if not self.enabled:
            return
        self._queue = queue.Queue(maxsize=1)
        self._thread = threading.Thread(target=self._run, name="apap-yolo-display",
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

    def set_hwnd(self, hwnd) -> None:
        """同步叠加层目标窗口；None 表示沿用叠加层上次记录的窗口。"""
        self._hwnd = int(hwnd) if isinstance(hwnd, int) and hwnd > 0 else None

    def stats(self) -> dict:
        with self._lock:
            return {"processed": self._processed, "errors": self._errors,
                    "last_error": self._last_error}

    def set_interval(self, interval_s: float) -> None:
        """运行时更新推理间隔；下一轮生效。"""
        self.interval_s = max(0.2, float(interval_s))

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
                detections = detect(frame, with_distance=self.with_distance)
                self._last_result = detections
                self._publish(detections, frame)
                with self._lock:
                    self._processed += 1
            except Exception as exc:  # noqa: BLE001 - 显示失败绝不影响巡航
                with self._lock:
                    self._errors += 1
                    self._last_error = f"{type(exc).__name__}: {exc}"[:200]

    def _publish(self, detections: list[dict], frame) -> None:
        from src.perception.debug_overlay import COLOR_YELLOW, OverlayBox, get_debug_overlay
        overlay = get_debug_overlay()
        overlay.set_enabled(True)
        height, width = frame.shape[:2]
        boxes = []
        for detection in detections:
            box = detection.get("box")
            if not box:
                continue     # 旧锚点离屏条目只有方向/距离，没有 YOLO 框
            x1, y1, x2, y2 = box
            name = detection.get("class_name", "")
            label = f"{detection.get('class_label') or CLASS_LABELS_ZH.get(name, name)} {detection['conf']:.2f}"
            boxes.append(OverlayBox(
                x=float(x1), y=float(y1), w=float(max(1, x2 - x1)), h=float(max(1, y2 - y1)),
                label=label, color_bgr=CLASS_COLORS.get(name, DEFAULT_COLOR),
            ))
        overlay.update_layer("yolo_boxes", boxes, hwnd=self._hwnd,
                             frame_size=(int(width), int(height)))

        # HUD 正上方白色面板：一行一个 YOLO 目标，带方向与距离；无结果时不画。
        top = panel_top(height)
        panel = []
        for index, detection in enumerate(detections):
            label = panel_label(detection)
            panel.append(OverlayBox(
                x=PANEL_X,
                y=top + index * (PANEL_H + PANEL_GAP),
                w=_panel_width(label), h=PANEL_H, label=label,
                color_bgr=COLOR_YELLOW, filled=True,
            ))
        overlay.update_layer("yolo_status", panel, hwnd=self._hwnd,
                             frame_size=(int(width), int(height)))
