"""自研 OCR 文字识别引擎（支持 Windows OCR 加速与 PP-OCRv5 / OpenVINO 兜底）。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from pathlib import Path

import cv2
import numpy as np

from src.core.file_util import read_json_file
from src.core.geometry import Box, sort_boxes
from src.core.logger import Logger
from src.core.ocr_text import LOCALE_ZH_TW, canonicalize_ocr_text, get_game_locale

logger = Logger.get_logger(__name__)

OCR_ENGINE_MODES = ("hybrid", "windows", "onnx")
OCR_ENGINE_ENV = "APAP_OCR_ENGINE"
_OCR_ENGINE_OVERRIDE: str | None = None
_CJK_INNER_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+(?=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])")


def normalize_ocr_engine_mode(value) -> str | None:
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    return v if v in OCR_ENGINE_MODES else None


def set_ocr_engine_mode(value: str | None) -> str:
    global _OCR_ENGINE_OVERRIDE
    mode = normalize_ocr_engine_mode(value) or "hybrid"
    _OCR_ENGINE_OVERRIDE = mode
    return mode


def get_ocr_engine_mode() -> str:
    env = normalize_ocr_engine_mode(os.environ.get(OCR_ENGINE_ENV))
    if env is not None:
        return env
    if _OCR_ENGINE_OVERRIDE is not None:
        return _OCR_ENGINE_OVERRIDE
    try:
        pref_path = Path(__file__).resolve().parents[2] / "config" / "ui_preferences.json"
        if pref_path.is_file():
            raw = json.loads(pref_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                saved = normalize_ocr_engine_mode(raw.get("ocr_engine"))
                if saved is not None:
                    return saved
    except Exception:
        pass
    return "hybrid"


def _clean_windows_ocr_text(text: str) -> str:
    """移除 Windows OCR 在中文字符间插入的空格，同时保留英文词间空格。"""
    if not text:
        return ""
    cleaned = _CJK_INNER_SPACE_RE.sub("", text.strip())
    return canonicalize_ocr_text(cleaned)


class _WindowsOcrBackend:
    """Windows 原生 WinRT OCR 后端（按需懒加载 + 独立事件循环线程，零模型内存）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._checked = False
        self._available = False
        self._error: str | None = None
        self._engine = None
        self._engine_locale: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None

    @property
    def available(self) -> bool:
        return self._available

    @property
    def error(self) -> str | None:
        return self._error

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None and self._loop.is_running():
            return self._loop
        ready = threading.Event()

        def _run_loop():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            loop.run_forever()

        t = threading.Thread(target=_run_loop, name="apap-win-ocr", daemon=True)
        t.start()
        self._loop_thread = t
        ready.wait(timeout=3.0)
        assert self._loop is not None
        return self._loop

    def _ensure_engine(self):
        locale = get_game_locale()
        with self._lock:
            if self._checked and self._engine is not None and self._engine_locale == locale:
                return self._engine
            if self._checked and not self._available:
                return None
            if os.name != "nt":
                self._checked = True
                self._available = False
                self._error = "non-windows"
                return None
            try:
                from winrt.windows.globalization import Language
                from winrt.windows.media.ocr import OcrEngine as WinOcrEngine

                candidates = (
                    ("zh-Hant-TW", "zh-Hant", "zh-Hans-CN", "zh-Hans")
                    if locale == LOCALE_ZH_TW
                    else ("zh-Hans-CN", "zh-Hans", "zh-Hant-TW")
                )
                engine = None
                for tag in candidates:
                    try:
                        lang = Language(tag)
                        if WinOcrEngine.is_language_supported(lang):
                            engine = WinOcrEngine.try_create_from_language(lang)
                            if engine is not None:
                                break
                    except Exception:
                        continue
                if engine is None:
                    engine = WinOcrEngine.try_create_from_user_profile_languages()
                if engine is None:
                    self._checked = True
                    self._available = False
                    self._error = "未安装可用的 Windows OCR 语言包"
                    logger.info("Windows OCR 不可用（%s），将回退内置 PP-OCRv5", self._error)
                    return None
                self._engine = engine
                self._engine_locale = locale
                self._checked = True
                self._available = True
                self._error = None
                logger.info("Windows OCR 后端初始化成功（locale=%s）", locale)
                return self._engine
            except Exception as exc:
                self._checked = True
                self._available = False
                self._error = f"{type(exc).__name__}: {exc}"
                logger.info("Windows OCR 不可用（%s），将回退内置 PP-OCRv5", self._error)
                return None

    def recognize(
        self,
        image: np.ndarray,
        offset_x: int,
        offset_y: int,
        threshold: float,
    ) -> list[Box] | None:
        """返回 Box 列表；若后端不可用或异常返回 None 以便上层回退 ONNX。"""
        engine = self._ensure_engine()
        if engine is None:
            return None
        try:
            from winrt.windows.graphics.imaging import (
                BitmapAlphaMode,
                BitmapPixelFormat,
                SoftwareBitmap,
            )
            from winrt.windows.storage.streams import DataWriter

            if image.ndim == 2:
                bgra = cv2.cvtColor(image, cv2.COLOR_GRAY2BGRA)
            elif image.shape[2] == 4:
                bgra = np.ascontiguousarray(image)
            else:
                bgra = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
            h, w = bgra.shape[:2]
            if w <= 0 or h <= 0:
                return []
            dw = DataWriter()
            dw.write_bytes(bgra.tobytes())
            buf = dw.detach_buffer()
            sb = SoftwareBitmap.create_copy_from_buffer(
                buf, BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.PREMULTIPLIED,
            )
            loop = self._ensure_loop()

            async def _run():
                return await engine.recognize_async(sb)

            fut = asyncio.run_coroutine_threadsafe(_run(), loop)
            res = fut.result(timeout=8.0)
            boxes: list[Box] = []
            # Windows OCR 不暴露置信度分数，按统一高置信 0.92 参与阈值过滤
            win_conf = 0.92
            if win_conf < threshold:
                return []
            for line in res.lines:
                txt = _clean_windows_ocr_text(getattr(line, "text", "") or "")
                if not txt:
                    continue
                words = list(getattr(line, "words", []) or [])
                if not words:
                    continue
                x0 = min(float(wd.bounding_rect.x) for wd in words)
                y0 = min(float(wd.bounding_rect.y) for wd in words)
                x1 = max(float(wd.bounding_rect.x + wd.bounding_rect.width) for wd in words)
                y1 = max(float(wd.bounding_rect.y + wd.bounding_rect.height) for wd in words)
                boxes.append(Box(
                    x=offset_x + int(round(x0)),
                    y=offset_y + int(round(y0)),
                    width=max(1, int(round(x1 - x0))),
                    height=max(1, int(round(y1 - y0))),
                    confidence=win_conf,
                    name=txt,
                ))
            return boxes
        except Exception as exc:
            logger.warning("Windows OCR 推理异常，准备回退: %s", exc)
            return None


class OCREngine:
    """包装 Windows OCR 与 ONNX / OpenVINO PP-OCRv5，支持三档引擎模式与模糊字符容错。"""

    def __init__(
        self,
        assets_dir: str = "assets",
        model_dir: str | Path | None = None,
        engine_mode: str | None = None,
    ):
        self.assets_dir = Path(assets_dir)
        explicit = model_dir or os.environ.get("SKIBO_OCR_MODEL_DIR")
        self.model_dir = Path(explicit).expanduser().resolve() if explicit else None
        self._explicit_mode = normalize_ocr_engine_mode(engine_mode)
        self._char_confusion: dict[str, tuple[str, ...]] = {}
        self._ocr_model = None
        self._onnx_loaded_by_init = False
        self._initialized = False
        self._win_ocr = _WindowsOcrBackend()
        # 发行包的检测 / 识别器有可变推理状态；初始化、重试与推理共用锁。
        self._lock = threading.RLock()
        self._initialization_error: str | None = None
        self._last_call = "not_run"
        self._last_error: str | None = None
        self._last_backend: str | None = None
        self._load_char_confusion()

    @property
    def engine_mode(self) -> str:
        if self._explicit_mode is not None:
            return self._explicit_mode
        return get_ocr_engine_mode()

    def _load_char_confusion(self):
        fix_dir = self.assets_dir / "ocr_fix"
        if not fix_dir.is_dir():
            return
        fix_map: dict[str, set[str]] = {}
        for json_file in fix_dir.glob("*.json"):
            data = read_json_file(str(json_file), default={})
            if isinstance(data, dict):
                for orig, confused in data.items():
                    if isinstance(confused, list):
                        fix_map.setdefault(orig, set()).update(confused)
                    elif isinstance(confused, str):
                        fix_map.setdefault(orig, set()).add(confused)
        self._char_confusion = {k: tuple(v) for k, v in fix_map.items()}

    @property
    def status(self) -> dict[str, str | bool | None]:
        """返回状态快照；查询不会触发模型载入或把失败当作正常无文字。

        initialization_error 保留载入失败原因，last_error 记录最近一次推理失败。
        初始化失败后需显式 retry_initialization，避免每帧重复载入。
        """
        with self._lock:
            if self._ocr_model is not None:
                initialization = "ready"
                available = True
            elif self._initialized:
                initialization = "failed"
                available = False
            elif self._win_ocr.available:
                initialization = "ready"
                available = True
            else:
                initialization = "not_initialized"
                available = False
            return {
                "initialization": initialization,
                "available": available,
                "initialization_error": self._initialization_error,
                "last_call": self._last_call,
                "last_error": self._last_error,
                "last_backend": self._last_backend,
                "engine_mode": self.engine_mode,
                "windows_ocr_available": self._win_ocr.available,
                "onnx_loaded": self._ocr_model is not None,
                "game_locale": get_game_locale(),
            }

    def initialize(self, retry: bool = False) -> bool:
        """只载入实装发行包内的本地模型；不下载、不切换备用依赖。"""
        with self._lock:
            if self._ocr_model is not None:
                return True
            if self._initialized and not retry:
                return False
            try:
                from onnxocr.onnx_paddleocr import ONNXPaddleOcr
                # 0.0.14 必须显式给 use_openvino；项目已声明此后端依赖。
                options = {}
                if self.model_dir is not None:
                    paths = {'det_model_dir': self.model_dir/'det/det.onnx',
                             'rec_model_dir': self.model_dir/'rec/rec.onnx',
                             'rec_char_dict_path': self.model_dir/'ppocrv5_dict.txt'}
                    for path in paths.values():
                        if not path.is_file() or path.stat().st_size == 0:
                            raise FileNotFoundError(f'缺少本地OCR文件：{path}')
                    options = {key: str(path) for key, path in paths.items()}
                _ov = None
                _orig_compile = None
                ov_threads = max(2, min(6, (os.cpu_count() or 4) // 2))
                try:
                    import openvino as _ov
                    _orig_compile = _ov.Core.compile_model
                    def _limited_compile(core_self, model, device_name=None, config=None, *a, **kw):
                        cfg = dict(config) if isinstance(config, dict) else {}
                        if device_name is None or 'CPU' in str(device_name).upper():
                            cfg.setdefault('INFERENCE_NUM_THREADS', ov_threads)
                            cfg.setdefault('NUM_STREAMS', '1')
                        if device_name is not None:
                            return _orig_compile(core_self, model, device_name, cfg, *a, **kw)
                        return _orig_compile(core_self, model, config=cfg, *a, **kw)
                    _ov.Core.compile_model = _limited_compile
                except Exception:
                    _ov = None
                try:
                    self._ocr_model = ONNXPaddleOcr(
                        **options, use_angle_cls=False, use_openvino=True, use_npu=False,
                        save_crop_res=False, drop_score=0.0, logger=logger,
                    )
                    self._onnx_loaded_by_init = True
                finally:
                    if _ov is not None and _orig_compile is not None:
                        _ov.Core.compile_model = _orig_compile
            except Exception as exc:
                self._ocr_model = None
                self._onnx_loaded_by_init = False
                self._initialization_error = f"{type(exc).__name__}: {exc}"
                logger.warning("OCR 推理引擎未就绪: %s", self._initialization_error)
            else:
                self._initialization_error = None
                self._last_call = "not_run"
                self._last_error = None
                logger.info("ONNXPaddleOcr 本地模型初始化成功（CPU threads=%d）", ov_threads)
            self._initialized = True
            return self._ocr_model is not None

    def retry_initialization(self) -> bool:
        """失败后重试；已经可用的模型不会重复载入。"""
        return self.initialize(retry=True)

    def _get_model(self):
        with self._lock:
            self.initialize()
            return self._ocr_model

    def _record_call(self, outcome: str, error: str | None = None):
        with self._lock:
            self._last_call = outcome
            self._last_error = error

    @staticmethod
    def _parse_result(results, offset_x: int, offset_y: int, threshold: float) -> list[Box]:
        """解析实装 ONNXPaddleOcr.ocr 的单帧嵌套结果 [[quad, (text, score)]]."""
        if results is None:
            return []
        if not isinstance(results, (list, tuple)):
            raise ValueError("OCR 结果必须为单帧外层列表")
        if len(results) == 0:
            return []
        if len(results) != 1:
            raise ValueError("OCR 单帧结果必须只有一个外层元素")
        items = results[0]
        if items is None:
            return []
        if not isinstance(items, (list, tuple)):
            raise ValueError("OCR 帧结果必须为文字项列表")
        boxes = []
        for item in items:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("OCR 文字项必须包含多边形与文本置信度")
            poly, text_info = item
            if not isinstance(text_info, (list, tuple)) or len(text_info) != 2:
                raise ValueError("OCR 文本结果必须为 (text, score)")
            text, score = text_info[0], float(text_info[1])
            points = np.asarray(poly, dtype=float)
            if (points.shape != (4, 2) or not np.isfinite(points).all()
                    or not np.isfinite(score)):
                raise ValueError("OCR 多边形或置信度无效")
            if score < threshold:
                continue
            x_min, y_min = points.min(axis=0)
            x_max, y_max = points.max(axis=0)
            boxes.append(Box(
                x=offset_x + int(x_min), y=offset_y + int(y_min),
                width=int(x_max - x_min), height=int(y_max - y_min),
                confidence=score, name=canonicalize_ocr_text(str(text).strip()),
            ))
        return boxes

    def _compile_fuzzy_pattern(self, pattern_str: str) -> re.Pattern:
        """根据字符混淆表构建模糊正则。"""
        if not self._char_confusion:
            return re.compile(re.escape(pattern_str))

        parts = []
        for ch in pattern_str:
            if ch in self._char_confusion:
                confused = "".join(re.escape(c) for c in self._char_confusion[ch])
                parts.append(f"[{re.escape(ch)}{confused}]")
            else:
                parts.append(re.escape(ch))
        return re.compile("".join(parts))

    def ocr(
        self,
        frame: np.ndarray,
        box: Box | tuple[int, int, int, int] | None = None,
        match: str | re.Pattern | None = None,
        threshold: float = 0.0,
    ) -> list[Box]:
        """对给定图像帧或区域执行文字识别。

        Returns:
            list[Box]: 识别出的文字区域框列表，name 字段为识别到的文字内容。
        """
        if frame is None or frame.size == 0:
            self._record_call("empty_input")
            return []

        offset_x, offset_y = 0, 0
        target_img = frame

        if box is not None:
            h, w = frame.shape[:2]
            if isinstance(box, Box):
                bx, by, bw, bh = box.x, box.y, box.width, box.height
            else:
                bx, by, bw, bh = box
            bx = max(0, min(w, bx))
            by = max(0, min(h, by))
            bw = max(0, min(w - bx, bw))
            bh = max(0, min(h - by, bh))
            if bw <= 0 or bh <= 0:
                self._record_call("empty_input")
                return []
            target_img = frame[by:by + bh, bx:bx + bw]
            offset_x, offset_y = bx, by

        with self._lock:
            pattern = (
                (self._compile_fuzzy_pattern(match) if isinstance(match, str) else match)
                if match is not None
                else None
            )
            # 若调用方/单测显式注入了内存替身模型（未经过 initialize），直接走注入模型
            injected_double = self._ocr_model is not None and not self._onnx_loaded_by_init
            mode = "onnx" if injected_double else self.engine_mode

            if mode in ("windows", "hybrid"):
                win_raw = self._win_ocr.recognize(target_img, offset_x, offset_y, threshold)
                if win_raw is not None:
                    win_boxes = sort_boxes(win_raw)
                    if pattern is not None:
                        win_boxes = [b for b in win_boxes if pattern.search(b.name)]
                    if mode == "windows" or win_boxes:
                        self._last_backend = "windows"
                        self._record_call("ok" if win_boxes else "empty")
                        return win_boxes
                    # hybrid 模式下 Windows OCR 未识别到文字（或未命中 match），按需懒加载 PP-OCRv5 兜底

            model = self._get_model()
            if model is None:
                self._record_call("unavailable", self._initialization_error)
                return []
            try:
                # .ocr 返回单帧嵌套结果；__call__ 是内部检测/识别元组协议。
                results = model.ocr(target_img)
                boxes = sort_boxes(self._parse_result(results, offset_x, offset_y, threshold))
                if pattern is not None:
                    boxes = [b for b in boxes if pattern.search(b.name)]
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                self._record_call("error", error)
                logger.warning("OCR 处理异常: %s", error)
                return []
            self._last_backend = "onnx"
            self._record_call("ok" if boxes else "empty")
            return boxes

    def try_ocr_with_status(self, image):
        """后台使用已预热的模型；与框一起取本次状态，不在调用方再读共享状态。"""
        if not self._lock.acquire(blocking=False):
            return (), 'busy'
        try:
            if self._ocr_model is None and not self._win_ocr.available:
                return (), 'unavailable'
            return self.ocr(image), self._last_call
        finally:
            self._lock.release()


_OCR: OCREngine | None = None
_OCR_LOCK = threading.Lock()


def get_ocr_engine() -> OCREngine:
    global _OCR
    with _OCR_LOCK:
        if _OCR is None:
            _OCR = OCREngine()
        return _OCR
