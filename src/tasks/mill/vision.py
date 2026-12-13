"""磨坊视觉层：多分辨率模板匹配与 OCR 适配（复用 APAP 内置 OCREngine）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Callable

import cv2
import numpy as np


@dataclass(frozen=True)
class TextBox:
    x: float
    y: float
    width: float
    height: float
    text: str
    score: float = 1.0

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)


@dataclass(frozen=True)
class MatchBox:
    x: int
    y: int
    width: int
    height: int
    score: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)


def join_words(words: list[TextBox]) -> list[TextBox]:
    lines: list[TextBox] = []
    for word in sorted(words, key=lambda b: b.x):
        if not word.text:
            continue
        for i, line in enumerate(lines):
            height = max(line.height, word.height)
            gap = word.x - (line.x + line.width)
            line_cy = line.y + line.height / 2.0
            word_cy = word.y + word.height / 2.0
            if not -height * 0.3 <= gap <= height or abs(line_cy - word_cy) > height * 0.45:
                continue
            new_x2 = max(line.x + line.width, word.x + word.width)
            new_y1 = min(line.y, word.y)
            new_y2 = max(line.y + line.height, word.y + word.height)
            lines[i] = TextBox(
                x=line.x,
                y=new_y1,
                width=new_x2 - line.x,
                height=new_y2 - new_y1,
                text=f"{line.text}{word.text}",
                score=min(line.score, word.score),
            )
            break
        else:
            lines.append(word)
    return lines


def parse_ref_resolution(template_path: Path) -> tuple[int, int]:
    match = re.search(r"_(\d+)x(\d+)_", template_path.name)
    if match:
        return int(match.group(1)), int(match.group(2))
    return 1920, 1080


class TemplateStore:
    def __init__(self, templates_dir: Path):
        self._dir = Path(templates_dir)
        self._raw: dict[str, tuple[np.ndarray, int, int]] = {}
        self._scaled_cache: dict[tuple[str, int, int], np.ndarray] = {}

    def get(self, filename: str, frame_w: int, frame_h: int) -> np.ndarray:
        if filename not in self._raw:
            path = self._dir / filename
            img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                raise FileNotFoundError(f"无法读取磨坊模板图片: {path}")
            ref_w, ref_h = parse_ref_resolution(path)
            self._raw[filename] = (img, ref_w, ref_h)

        cache_key = (filename, frame_w, frame_h)
        if cache_key not in self._scaled_cache:
            img, ref_w, ref_h = self._raw[filename]
            if frame_w == ref_w and frame_h == ref_h:
                self._scaled_cache[cache_key] = img
            else:
                scale_x = frame_w / ref_w
                scale_y = frame_h / ref_h
                new_w = max(1, round(img.shape[1] * scale_x))
                new_h = max(1, round(img.shape[0] * scale_y))
                interp = cv2.INTER_AREA if scale_x < 1.0 else cv2.INTER_CUBIC
                self._scaled_cache[cache_key] = cv2.resize(img, (new_w, new_h), interpolation=interp)
        return self._scaled_cache[cache_key]


def _nms_boxes(matches: list[MatchBox], iou_threshold: float = 0.3) -> list[MatchBox]:
    if not matches:
        return []
    ordered = sorted(matches, key=lambda m: m.score, reverse=True)
    kept: list[MatchBox] = []
    for cand in ordered:
        overlap = False
        for prev in kept:
            ix1 = max(cand.x, prev.x)
            iy1 = max(cand.y, prev.y)
            ix2 = min(cand.x + cand.width, prev.x + prev.width)
            iy2 = min(cand.y + cand.height, prev.y + prev.height)
            inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
            union = cand.width * cand.height + prev.width * prev.height - inter
            if union > 0 and inter / union > iou_threshold:
                overlap = True
                break
        if not overlap:
            kept.append(cand)
    return kept


class VisionEngine:
    """模板匹配与 OCR 引擎（优先使用 APAP 内置 OCREngine，不可用时回退 RapidOCR）。"""

    def __init__(
        self,
        templates_dir: Path,
        ocr_fn: Callable[[np.ndarray], list[TextBox]] | None = None,
    ):
        self.templates = TemplateStore(templates_dir)
        self._ocr_fn = ocr_fn
        self._rapidocr = None

    def _default_ocr(self, crop: np.ndarray) -> list[TextBox]:
        try:
            from src.core.ocr import get_ocr_engine

            engine = get_ocr_engine()
            status = engine.status
            if status.get("available") or engine.initialize():
                boxes = engine.ocr(crop, threshold=0.2)
                return [
                    TextBox(
                        x=float(b.x),
                        y=float(b.y),
                        width=float(b.width),
                        height=float(b.height),
                        text=str(b.name),
                        score=float(getattr(b, "confidence", 1.0)),
                    )
                    for b in boxes
                ]
        except Exception:
            pass

        if self._rapidocr is None:
            try:
                from rapidocr import RapidOCR

                self._rapidocr = RapidOCR()
            except ImportError as exc:
                raise RuntimeError("OCR 引擎未就绪，请先配置 APAP OCR 模型目录或安装 rapidocr。") from exc

        output = self._rapidocr(crop)
        if not output:
            return []
        boxes: list[TextBox] = []
        if hasattr(output, "boxes") and hasattr(output, "txts"):
            raw_boxes = output.boxes
            txts = output.txts or ()
            scores = output.scores or ()
            if raw_boxes is None or len(txts) == 0:
                return []
            for quad, text, score in zip(raw_boxes, txts, scores):
                xs = [float(p[0]) for p in quad]
                ys = [float(p[1]) for p in quad]
                x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
                boxes.append(TextBox(x=x1, y=y1, width=x2 - x1, height=y2 - y1, text=str(text), score=float(score)))
            return boxes
        return []

    def ocr_region(
        self,
        frame: np.ndarray,
        rel_box: tuple[float, float, float, float],
        *,
        enlarge: bool = False,
        min_score: float = 0.35,
    ) -> list[TextBox]:
        h, w = frame.shape[:2]
        left = max(0, round(rel_box[0] * w))
        top = max(0, round(rel_box[1] * h))
        right = min(w, round(rel_box[2] * w))
        bottom = min(h, round(rel_box[3] * h))
        if right <= left or bottom <= top:
            return []
        crop = frame[top:bottom, left:right]
        scale = 2.0 if enlarge else 1.0
        if enlarge:
            crop = cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        pad = 16
        crop = cv2.copyMakeBorder(crop, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
        fn = self._ocr_fn or self._default_ocr
        raw_boxes = [b for b in fn(crop) if b.score >= min_score]
        mapped = [
            TextBox(
                x=left + (b.x - pad) / scale,
                y=top + (b.y - pad) / scale,
                width=b.width / scale,
                height=b.height / scale,
                text=b.text,
                score=b.score,
            )
            for b in raw_boxes
        ]
        return join_words(mapped)

    @staticmethod
    def _white_mask(img: np.ndarray) -> np.ndarray:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        return cv2.inRange(hsv, np.array([0, 0, 195]), np.array([180, 45, 255]))

    def find_templates(
        self,
        frame: np.ndarray,
        template_name: str,
        rel_box: tuple[float, float, float, float],
        *,
        threshold: float = 0.75,
        limit: int = 8,
        white_mask: bool = False,
    ) -> list[MatchBox]:
        h, w = frame.shape[:2]
        left = max(0, round(rel_box[0] * w))
        top = max(0, round(rel_box[1] * h))
        right = min(w, round(rel_box[2] * w))
        bottom = min(h, round(rel_box[3] * h))
        roi = frame[top:bottom, left:right]
        tpl = self.templates.get(template_name, w, h)
        th, tw = tpl.shape[:2]
        if roi.shape[0] < th or roi.shape[1] < tw:
            return []

        if white_mask:
            res = cv2.matchTemplate(self._white_mask(roi), self._white_mask(tpl), cv2.TM_CCOEFF_NORMED)
        else:
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= threshold)
        raw: list[MatchBox] = [
            MatchBox(
                x=left + int(x),
                y=top + int(y),
                width=tw,
                height=th,
                score=float(res[y, x]),
            )
            for y, x in zip(ys, xs)
        ]
        return _nms_boxes(raw)[:limit]

    def find_one_template(
        self,
        frame: np.ndarray,
        template_name: str,
        rel_box: tuple[float, float, float, float],
        *,
        threshold: float = 0.75,
        white_mask: bool = False,
    ) -> MatchBox | None:
        matches = self.find_templates(
            frame,
            template_name,
            rel_box,
            threshold=threshold,
            limit=1,
            white_mask=white_mask,
        )
        return matches[0] if matches else None
