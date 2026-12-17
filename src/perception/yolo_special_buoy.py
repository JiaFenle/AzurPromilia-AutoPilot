"""独立 YOLO11s 特殊奇波 3D 浮标异步增强器（甜点方案）。

定位与约束：
- 仅检测类别 0（buoy_kibo）且严格过滤在完整内接椭圆视野（1320×790）内，不处理其他 6 类。
- 动态双频后台异步节流（主线程零阻塞）：
  * 平时低频兜底：每 800ms 一次（~1.25Hz）；
  * 紫光拥挤（一阶段紫色候选 >= 40）或主模型临界命中时自动提频至 350ms（~2.85Hz）。
- 二次极速融合复核：YOLO 检出候选框后，立即送当前激活的基础模型（v4 int8 / fp32 / 老 CNN）
  做 N=1 单框复核（~8ms），兼具 YOLO 绕过紫色初筛的召回力与 v4 极低误报率。
"""
from __future__ import annotations

from pathlib import Path
import threading
import time

import cv2
import numpy as np

IMGSZ = 960
LETTERBOX_VALUE = 114
IOU_THRESHOLD = 0.45
BUOY_KIBO_CLASS_ID = 0
YOLO_MIN_CONF = 0.75
YOLO_STRONG_CONF = 0.80

_MODEL_REL = Path("assets") / "yolo" / "buoy_v5" / "openvino" / "best.xml"
_MODEL_LOCK = threading.Lock()
_COMPILED = None
_LOAD_FAILED = False


def _find_model_xml() -> Path | None:
    roots = []
    try:
        from skibo.desktop import data_root, resource_root
        for fn in (data_root, resource_root):
            r = fn()
            if r is not None:
                roots.append(Path(r))
    except Exception:
        pass
    repo_root = Path(__file__).resolve().parents[2]
    if repo_root not in roots:
        roots.append(repo_root)
    for root in roots:
        xml = root / _MODEL_REL
        bin_p = xml.with_suffix(".bin")
        if xml.is_file() and bin_p.is_file():
            return xml
    return None


def is_yolo_model_available() -> bool:
    return _find_model_xml() is not None


def _get_compiled_model():
    global _COMPILED, _LOAD_FAILED
    if _COMPILED is not None:
        return _COMPILED
    if _LOAD_FAILED:
        return None
    with _MODEL_LOCK:
        if _COMPILED is not None:
            return _COMPILED
        if _LOAD_FAILED:
            return None
        xml = _find_model_xml()
        if xml is None:
            _LOAD_FAILED = True
            return None
        try:
            import openvino as ov
            core = ov.Core()
            model = core.read_model(str(xml))
            _COMPILED = core.compile_model(model, "CPU")
        except Exception:
            _LOAD_FAILED = True
            return None
    return _COMPILED


def _letterbox(frame_bgr: np.ndarray):
    height, width = frame_bgr.shape[:2]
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
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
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


def detect_yolo_special_buoy_verified(
    frame: np.ndarray,
    *,
    min_confidence: float = 0.80,
    min_margin: float = 0.40,
    yolo_min_conf: float = YOLO_MIN_CONF,
) -> list[tuple[tuple[float, float], float]]:
    """对单帧运行 YOLO11s 检出椭圆内特殊奇波浮标，并用当前主模型 N=1 单框复核。"""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return []
    compiled = _get_compiled_model()
    if compiled is None:
        return []
    height, width = frame.shape[:2]
    if height < 400 or width < 400:
        return []

    from src.image.minimap_special_icon import _in_world_buoy_ellipse, _predict_world_buoy_active

    canvas, scale, pad_x, pad_y = _letterbox(frame[:, :, :3])
    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    blob = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None].astype(np.float32) * (1.0 / 255.0))
    req = compiled.create_infer_request()
    out = req.infer({0: blob})
    raw = next(iter(out.values()))
    preds = np.asarray(raw, dtype=np.float32)
    if preds.ndim == 3:
        preds = preds[0]
    # YOLOv8/v11 output layout: (4 + num_classes, N)
    if preds.shape[0] < 5:
        return []
    kibo_scores = preds[4 + BUOY_KIBO_CLASS_ID]
    mask = kibo_scores >= float(yolo_min_conf)
    if not np.any(mask):
        return []
    sel = preds[:4, mask]
    scores = kibo_scores[mask]
    cx = (sel[0] - pad_x) / scale
    cy = (sel[1] - pad_y) / scale
    bw = sel[2] / scale
    bh = sel[3] / scale
    x1 = np.clip(cx - bw * 0.5, 0.0, float(width))
    y1 = np.clip(cy - bh * 0.5, 0.0, float(height))
    x2 = np.clip(cx + bw * 0.5, 0.0, float(width))
    y2 = np.clip(cy + bh * 0.5, 0.0, float(height))
    boxes = np.stack([x1, y1, x2, y2], axis=1)
    keep = _nms(boxes, scores)
    if not keep:
        return []

    sy = height / 1080.0
    verified: list[tuple[tuple[float, float], float]] = []
    for idx in keep[:4]:
        bx_c = float((boxes[idx, 0] + boxes[idx, 2]) * 0.5)
        by_c = float((boxes[idx, 1] + boxes[idx, 3]) * 0.5)
        y_conf = float(scores[idx])
        if not _in_world_buoy_ellipse(bx_c, by_c, width, height):
            continue
        # YOLO 提框 -> 当前主模型 N=1 单框极速复核，防未见地图误报
        from src.image.actual_special_kibo import (
            get_active_icon_model_variant,
            get_shared_profile_v1_detector_active,
        )
        if get_active_icon_model_variant() == "profile_v1":
            prof = get_shared_profile_v1_detector_active()
            if prof is not None:
                if prof.verify_world_center(frame, (bx_c, by_c), "special"):
                    verified.append(((bx_c, by_c), round(max(0.90, y_conf), 4)))
                continue
        c_preds, model_ok, _ = _predict_world_buoy_active(frame, [(bx_c, by_c)], sy, max_v2_candidates=1)
        if model_ok and c_preds and c_preds[0] is not None:
            cp = c_preds[0]
            if cp.get("label") == "special_kibo":
                conf_v = float(cp.get("confidence", 0.0))
                margin_v = float(cp.get("margin", 0.0))
                obj_v = float(cp.get("objectness", 1.0))
                full_pass = (obj_v >= 0.50 and conf_v >= min_confidence and margin_v >= min_margin)
                joint_pass = (
                    y_conf >= YOLO_STRONG_CONF
                    and obj_v >= 0.45
                    and conf_v >= 0.70
                    and margin_v >= 0.35
                )
                if full_pass or joint_pass:
                    verified.append(((bx_c, by_c), round(max(conf_v, y_conf), 4)))
        elif not model_ok and y_conf >= YOLO_STRONG_CONF:
            verified.append(((bx_c, by_c), round(y_conf, 4)))
    return verified


class YoloSpecialBuoyAsyncEnhancer:
    """单槽覆盖式 YOLO 特殊奇波 3D 浮标后台异步增强器（动态双频节流）。"""

    def __init__(self, *, base_interval_s: float = 0.80, burst_interval_s: float = 0.35, purple_burst_threshold: int = 40) -> None:
        from src.autopilot.pipeline import LatestWorker
        self._worker = LatestWorker("yolo-special-buoy")
        self._base_interval_s = float(base_interval_s)
        self._burst_interval_s = float(burst_interval_s)
        self._purple_burst_threshold = int(purple_burst_threshold)
        self._last_submit_t = 0.0
        self.last_elapsed_ms = 0.0

    def submit_if_due(
        self,
        frame: np.ndarray,
        *,
        purple_cand_count: int = 0,
        borderline_or_hit: bool = False,
        min_confidence: float = 0.80,
        min_margin: float = 0.40,
        capture_ts: float | None = None,
    ) -> bool:
        if frame is None or not is_yolo_model_available():
            return False
        if not self._worker.idle:
            return False
        now_t = time.perf_counter()
        interval = (
            self._burst_interval_s
            if (borderline_or_hit or int(purple_cand_count) >= self._purple_burst_threshold)
            else self._base_interval_s
        )
        if (now_t - self._last_submit_t) < interval:
            return False
        self._last_submit_t = now_t
        ts = now_t if capture_ts is None else float(capture_ts)

        def _job():
            t0 = time.perf_counter()
            hits = detect_yolo_special_buoy_verified(
                frame,
                min_confidence=min_confidence,
                min_margin=min_margin,
            )
            return {
                "hits": hits,
                "ts": ts,
                "frame": frame,
                "elapsed_ms": (time.perf_counter() - t0) * 1000.0,
            }

        return self._worker.submit(_job)

    def poll(self, *, max_age_s: float = 0.85) -> tuple[list[tuple[tuple[float, float], float]], float, np.ndarray] | None:
        try:
            res = self._worker.take()
        except Exception:
            return None
        if not isinstance(res, dict):
            return None
        self.last_elapsed_ms = float(res.get("elapsed_ms", 0.0) or 0.0)
        ts = float(res.get("ts", 0.0) or 0.0)
        if (time.perf_counter() - ts) > float(max_age_s):
            return None
        return list(res.get("hits") or ()), ts, res.get("frame")

    def invalidate(self) -> None:
        try:
            self._worker.take()
        except Exception:
            pass

    def stop(self, timeout: float = 1.5) -> None:
        try:
            self._worker.stop(timeout=timeout)
        except Exception:
            pass
