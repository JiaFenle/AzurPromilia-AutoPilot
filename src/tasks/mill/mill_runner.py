"""磨坊界面内独立自动排产器。"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from typing import Callable

import cv2
import numpy as np

from src.tasks.mill.config import MillConfig, PRODUCTS
from src.tasks.mill.vision import TextBox, VisionEngine
from src.tasks.mill.win32_io import Win32WindowIO, WindowIO

# 导航界面识别与点击区域 (16:9 基准)
_MAIN_GUIDE_BOX = (0.10, 0.00, 0.28, 0.22)
_MENU_BOTTOM_BOX = (0.075, 0.88, 0.932, 0.97)
_MENU_HOME_BTN = (0.3015, 0.9032)
_HOME_KIBO_BOX = (0.86, 0.82, 1.00, 0.99)
_HOME_BUILDING_MANAGE_BOX = (0.00, 0.55, 0.25, 0.80)
_HOME_BUILDING_BTN = (0.1151, 0.6778)
_BUILDING_CHECK_BOX = (0.82, 0.10, 0.99, 0.24)
_BUILDING_GRID_BOX = (0.08, 0.20, 0.80, 0.78)

# 磨坊界面相对坐标 (16:9 基准)
_MILL_ICON_BOX = (0.1224, 0.3454, 0.2010, 0.4389)
_IDLE_SLOT_BOX = (0.105, 0.510, 0.165, 0.866)
_FIRST_CLAIM_BOX = (0.210, 0.490, 0.248, 0.555)
_FIRST_CLAIM_CLICK_POS = (0.145, 0.535)
_CLAIM_SETTLE_DELAY = 2.0
_RECIPE_GRID = (0.240, 0.140, 0.630, 0.820)
_DETAIL_TITLE = (0.655, 0.186, 0.765, 0.225)

# 品质优先切换按钮区域（替代旧版选料弹窗）
_QUALITY_TOGGLE_BOX = (0.625, 0.485, 0.765, 0.540)
_QUALITY_TOGGLE_BTN = (0.692, 0.512)

# 原料数量行（如 1/3、354/3），避开上方原料图标和星级菱形
_INGREDIENT_COUNT_BOX = (0.640, 0.382, 0.710, 0.415)
_RED_PIXEL_MIN_RATIO = 0.004

_QUANTITY_MAX = (0.866, 0.770)
_START_BUTTON = (0.766, 0.839)

_TPL_MAIN_GUIDE = "main_guide_book_1920x1080_0_0.png"
_TPL_HOME_KIBO = "home_kibo_manage_1920x1080_1776_943.png"
_TPL_BUILDING_MANAGE = "home_building_manage_1920x1080_23_652.png"
_TPL_BUILDING_CHECK = "home_building_check_1920x1080_1689_157.png"
_TPL_MILL_ICON = "home_building_mill_1920x1080_249_484.png"
_TPL_IDLE_SLOT = "home_production_idle_1920x1080_234_869.png"
_TPL_COLLECT = "home_hatch_collect_2560x1440_555_728.png"

_CARD_DIM_DELTA = 10

_HIGH_QUALITY_RE = re.compile(r"(?i)(?:优先高品质|優先高品質|highquality|prioritizehigh)")
_LOW_QUALITY_RE = re.compile(r"(?i)(?:优先低品质|優先低品質|lowquality|prioritizelow)")
_MENU_HOME_RE = re.compile(r"(?i)(?:家园中枢|家園中樞|homestead|ホーム)")
_MILL_NAME_RE = re.compile(r"(?i)(?:磨坊|mill|製粉)")

_PRODUCT_PATTERNS: dict[str, re.Pattern[str]] = {
    key: re.compile(pattern) for key, _, pattern in PRODUCTS
}
_PRODUCT_NAMES: dict[str, str] = {key: label for key, label, _ in PRODUCTS}


class RecipeError(RuntimeError):
    """单个配方识别或确认失败。"""


class MillStoppedError(RuntimeError):
    """收到停止信号退出磨坊生产。"""


def normalize_text(text: str | None) -> str:
    return "".join(unicodedata.normalize("NFKC", text or "").split()).casefold()


def match_product(key: str, text: str, *, suffix: bool = False) -> bool:
    pattern = _PRODUCT_PATTERNS[key]
    value = normalize_text(text)
    if not value:
        return False
    if suffix:
        return any(m.end() == len(value) for m in pattern.finditer(value))
    return pattern.fullmatch(value) is not None


class MillRunner:
    """磨坊界面内独立自动排产器。"""

    QUEUE_CAPACITY = 4

    def __init__(
        self,
        config: MillConfig | None = None,
        *,
        io: WindowIO | None = None,
        vision: VisionEngine | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        stop_event: threading.Event | None = None,
        logger: logging.Logger | None = None,
        on_progress: Callable[[int], None] | None = None,
    ):
        self.config = config or MillConfig()
        self.io: WindowIO = io or Win32WindowIO(self.config.window_title_keywords)
        self.vision: VisionEngine = vision or VisionEngine(self.config.templates_dir)
        self._sleep = sleep_fn
        self._now = time_fn
        self._stop_event = stop_event
        self.logger = logger or logging.getLogger("apap.mill")
        self._on_progress = on_progress

        self.total_started = 0
        self._product_offset = 0

    def _check_stop(self) -> None:
        if self._stop_event is not None and self._stop_event.is_set():
            raise MillStoppedError("收到停止信号，已退出磨坊生产。")

    def _sleep_checked(self, seconds: float) -> None:
        self._check_stop()
        if seconds <= 0:
            return
        if self._stop_event is not None:
            if self._stop_event.wait(seconds):
                raise MillStoppedError("收到停止信号，已退出磨坊生产。")
        else:
            self._sleep(seconds)
            self._check_stop()

    def _capture(self) -> np.ndarray | None:
        self._check_stop()
        return self.io.capture()

    def _in_main(self, frame: np.ndarray | None) -> bool:
        if frame is None:
            return False
        return (
            self.vision.find_one_template(
                frame, _TPL_MAIN_GUIDE, _MAIN_GUIDE_BOX, threshold=0.65, white_mask=True
            )
            is not None
        )

    def _find_menu_home(self, frame: np.ndarray | None) -> tuple[float, float] | None:
        if frame is None:
            return None
        h, w = frame.shape[:2]
        for enlarge in (False, True):
            words = self.vision.ocr_region(frame, _MENU_BOTTOM_BOX, enlarge=enlarge, min_score=0.3)
            for word in words:
                if _MENU_HOME_RE.search(normalize_text(word.text)):
                    cx, cy = word.center
                    return (cx / w, cy / h)
        return None

    def _in_home(self, frame: np.ndarray | None) -> bool:
        if frame is None:
            return False
        return (
            self.vision.find_one_template(frame, _TPL_HOME_KIBO, _HOME_KIBO_BOX, threshold=0.7)
            is not None
        )

    def _in_home_building(self, frame: np.ndarray | None) -> bool:
        if frame is None:
            return False
        return (
            self.vision.find_one_template(frame, _TPL_BUILDING_CHECK, _BUILDING_CHECK_BOX, threshold=0.7)
            is not None
        )

    def _in_mill(self, frame: np.ndarray | None) -> bool:
        if frame is None:
            return False
        icon = self.vision.find_one_template(frame, _TPL_MILL_ICON, _MILL_ICON_BOX, threshold=0.6)
        return icon is not None and not self._in_home_building(frame)

    def _wait_state(self, predicate: Callable[[np.ndarray | None], bool], time_out: float) -> bool:
        deadline = self._now() + time_out
        while self._now() <= deadline:
            if predicate(self._capture()):
                return True
            self._sleep_checked(0.15)
        return False

    def _ensure_main(self, max_esc: int = 5) -> bool:
        if self._in_main(self._capture()):
            return True
        self.logger.info("当前不在大世界主界面，尝试按 ESC 返回主界面（最多 %d 次）...", max_esc)
        for attempt in range(1, max_esc + 1):
            self.io.send_key("esc", after_sleep=0.9)
            if self._wait_state(self._in_main, time_out=1.0):
                self.logger.info("第 %d 次 ESC 后已回到大世界主界面。", attempt)
                return True
        return False

    def _open_building_manage(self) -> None:
        frame = self._capture()
        match = (
            self.vision.find_one_template(frame, _TPL_BUILDING_MANAGE, _HOME_BUILDING_MANAGE_BOX, threshold=0.7)
            if frame is not None
            else None
        )
        if match is not None and frame is not None:
            h, w = frame.shape[:2]
            cx, cy = match.center
            self.io.click_rel(cx / w, cy / h, after_sleep=1.0)
        else:
            self.io.click_rel(*_HOME_BUILDING_BTN, after_sleep=1.0)
        if not self._wait_state(self._in_home_building, time_out=6.0):
            raise RuntimeError("点击「建筑管理」后未能进入建筑管理界面。")

    @staticmethod
    def _grid_fingerprint(frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        x1, y1 = round(_BUILDING_GRID_BOX[0] * w), round(_BUILDING_GRID_BOX[1] * h)
        x2, y2 = round(_BUILDING_GRID_BOX[2] * w), round(_BUILDING_GRID_BOX[3] * h)
        roi = frame[y1:y2, x1:x2]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        return cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)

    def _find_mill_in_building_frame(self, frame: np.ndarray) -> tuple[float, float] | None:
        h, w = frame.shape[:2]
        # 1. 优先模板匹配（工作中横幅显示「工作中」而非「磨坊」，此时图标仍清晰可见）
        match = self.vision.find_one_template(frame, _TPL_MILL_ICON, _BUILDING_GRID_BOX, threshold=0.72)
        if match is not None:
            cx, cy = match.center
            return (cx / w, cy / h)
        # 2. OCR 识别「磨坊」兜底（防止图标被气泡/派驻遮挡或缩放失真）
        words = self.vision.ocr_region(frame, _BUILDING_GRID_BOX, min_score=0.35)
        for word in words:
            if _MILL_NAME_RE.search(normalize_text(word.text)):
                cx, cy = word.center
                return (cx / w, max(0.15, cy / h - 0.08))
        return None

    def _enter_mill_from_building_list(self) -> None:
        max_scrolls = 8
        for scroll_idx in range(max_scrolls + 1):
            deadline = self._now() + 1.0
            target_pos: tuple[float, float] | None = None
            last_frame: np.ndarray | None = None
            while self._now() <= deadline:
                frame = self._capture()
                if frame is not None:
                    last_frame = frame
                    target_pos = self._find_mill_in_building_frame(frame)
                    if target_pos is not None:
                        break
                self._sleep_checked(0.15)
            if target_pos is not None:
                self.logger.info("建筑管理中找到磨坊 (%.3f, %.3f)，点击进入...", target_pos[0], target_pos[1])
                self.io.click_rel(target_pos[0], target_pos[1], after_sleep=1.0)
                if self._wait_state(self._in_mill, time_out=6.0):
                    self.logger.info("已成功进入磨坊界面。")
                    return
                raise RuntimeError("点击磨坊后未能进入磨坊详情界面。")
            if scroll_idx >= max_scrolls:
                break
            before_fp = self._grid_fingerprint(last_frame) if last_frame is not None else None
            self.logger.info("当前页未见磨坊，小步向下滚动建筑列表 (%d/%d)...", scroll_idx + 1, max_scrolls)
            self.io.scroll_rel(0.5, 0.5, -9, after_sleep=0.45)
            after_frame = self._capture()
            if before_fp is not None and after_frame is not None:
                diff = float(np.abs(before_fp - self._grid_fingerprint(after_frame)).mean())
                if diff < 2.0:
                    self.logger.info("建筑列表已滚到底部（画面变化 %.2f），停止滚动。", diff)
                    break
        raise RuntimeError("未在建筑管理中找到磨坊，请确认磨坊已建在「生产建筑」中。")

    def _enter_mill(self) -> None:
        frame = self._capture()
        if self._in_mill(frame):
            self.logger.info("当前已在磨坊界面，直接开始生产。")
            return
        if self._in_home_building(frame):
            self.logger.info("当前已在建筑管理界面，直接查找磨坊。")
            self._enter_mill_from_building_list()
            return
        if self._in_home(frame):
            self.logger.info("当前已在家园中枢，进入建筑管理...")
            self._open_building_manage()
            self._enter_mill_from_building_list()
            return

        if not self._ensure_main(max_esc=5):
            raise RuntimeError("未检测到主界面，连续按 ESC 仍无法返回大世界主界面，已结束此次操作。")

        self.logger.info("已确认大世界主界面，按 ESC 打开菜单...")
        home_pos: tuple[float, float] | None = None
        for retry in range(3):
            if retry > 0:
                self.logger.info("按 ESC 未打开主菜单，前后走两步后重试 (%d/2)...", retry)
                self.io.send_key("w", after_sleep=0.15, hold_sec=0.35)
                self.io.send_key("s", after_sleep=0.25, hold_sec=0.35)
            self.io.send_key("esc", after_sleep=0.8)
            deadline = self._now() + 3.5
            while self._now() <= deadline:
                home_pos = self._find_menu_home(self._capture())
                if home_pos is not None:
                    break
                self._sleep_checked(0.15)
            if home_pos is not None:
                break
        if home_pos is None:
            raise RuntimeError("按 ESC 后未能打开主菜单（前后移动重试 2 次后仍失败），已结束此次操作。")

        self.logger.info("检测到「家园中枢」(%.3f, %.3f)，点击进入...", home_pos[0], home_pos[1])
        self.io.click_rel(home_pos[0], home_pos[1], after_sleep=1.0)
        if not self._wait_state(self._in_home, time_out=8.0):
            raise RuntimeError("未能进入家园中枢界面。")

        self._open_building_manage()
        self._enter_mill_from_building_list()

    def _return_to_main(self) -> None:
        if self._ensure_main(max_esc=5):
            self.logger.info("磨坊生产已完成，已返回大世界主界面。")
        else:
            self.logger.warning("磨坊生产已完成，但未能确认返回大世界主界面。")

    def _count_idle_slots(self, frame: np.ndarray | None) -> int | None:
        if frame is None:
            return None
        matches = self.vision.find_templates(
            frame,
            _TPL_IDLE_SLOT,
            _IDLE_SLOT_BOX,
            threshold=0.75,
            limit=self.QUEUE_CAPACITY,
        )
        return len(matches)

    def _wait_idle_count(
        self,
        accept_idle: Callable[[int], bool] | None = None,
        *,
        time_out: float = 5.0,
        settle_time: float = 0.0,
        raise_on_timeout: bool = True,
    ) -> int | None:
        deadline = self._now() + time_out
        stable_since: float | None = None

        while self._now() <= deadline:
            frame = self._capture()
            if self._in_mill(frame):
                free = self._count_idle_slots(frame)
                if free is not None and (accept_idle is None or accept_idle(free)):
                    now = self._now()
                    if settle_time <= 0:
                        return free
                    if stable_since is None:
                        stable_since = now
                    elif now - stable_since >= settle_time:
                        return free
                else:
                    stable_since = None
            else:
                stable_since = None
            self._sleep_checked(0.15)

        if raise_on_timeout:
            raise RuntimeError("磨坊操作未确认，请检查当前是否处于磨坊界面。")
        return None

    def _wait_click_collect(self, time_out: float = 2.0) -> bool:
        deadline = self._now() + time_out
        while self._now() <= deadline:
            frame = self._capture()
            if frame is not None:
                match = self.vision.find_one_template(frame, _TPL_COLLECT, _FIRST_CLAIM_BOX, threshold=0.75)
                if match is not None:
                    self._sleep_checked(_CLAIM_SETTLE_DELAY)
                    self.io.click_rel(*_FIRST_CLAIM_CLICK_POS, after_sleep=1.0)
                    return True
            self._sleep_checked(0.15)
        return False

    def _collect(self) -> int:
        free = self._wait_idle_count()
        assert free is not None
        for attempt in range(2):
            clicked = self._wait_click_collect(time_out=2.0)
            if not clicked and attempt == 0:
                return free
            updated = self._wait_idle_count(
                lambda count: count > free,
                time_out=5.0,
                settle_time=1.0,
                raise_on_timeout=False,
            )
            if updated is not None:
                self.logger.info("磨坊领取已确认，空位 %d -> %d", free, updated)
                return updated
            self.logger.info("磨坊第 %d 次领取未确认，领取前空位 %d", attempt + 1, free)
        raise RuntimeError("磨坊领取成品未确认，请检查游戏画面和生产队列。")

    def _detail_matches(self, frame: np.ndarray, key: str) -> bool:
        words = self.vision.ocr_region(frame, _DETAIL_TITLE)
        return any(match_product(key, w.text, suffix=True) for w in words)

    def _has_red_ingredient(self, frame: np.ndarray) -> bool:
        h, w = frame.shape[:2]
        x1 = max(0, round(_INGREDIENT_COUNT_BOX[0] * w))
        y1 = max(0, round(_INGREDIENT_COUNT_BOX[1] * h))
        x2 = min(w, round(_INGREDIENT_COUNT_BOX[2] * w))
        y2 = min(h, round(_INGREDIENT_COUNT_BOX[3] * h))
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0:
            return False
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        red_low = cv2.inRange(hsv, np.array([0, 100, 120]), np.array([10, 255, 255]))
        red_high = cv2.inRange(hsv, np.array([170, 100, 120]), np.array([179, 255, 255]))
        red_ratio = float(((red_low > 0) | (red_high > 0)).mean())
        return red_ratio >= _RED_PIXEL_MIN_RATIO

    def _card_level(self, frame: np.ndarray, word: TextBox) -> float | None:
        h, w = frame.shape[:2]
        cx, cy = word.center
        x1 = max(int(cx - 0.02 * w), 0)
        x2 = max(int(cx + 0.02 * w), 0)
        y1 = max(int(cy - 0.035 * h), 0)
        y2 = max(int(cy - 0.012 * h), 0)
        roi = frame[y1:y2, x1:x2]
        return float(roi.mean()) if roi.size else None

    def _card_dimmed(
        self, frame: np.ndarray, word: TextBox, key: str, words: list[TextBox]
    ) -> bool:
        """以同帧所有产物卡片（含盐）的最高亮度为白卡基准，明显更暗则判灰卡跳过。"""
        level = self._card_level(frame, word)
        if level is None:
            return False
        peers: list[float] = []
        for other in words:
            if other is word:
                continue
            if not any(match_product(k, other.text) for k in _PRODUCT_PATTERNS):
                continue
            peer_level = self._card_level(frame, other)
            if peer_level is not None:
                peers.append(peer_level)
        if not peers:
            return False
        reference = max(peers)
        dimmed = level < reference - _CARD_DIM_DELTA
        if dimmed:
            self.logger.info(
                "灰卡跳过（亮度 %.0f < 基准 %.0f - %d）: %s",
                level,
                reference,
                _CARD_DIM_DELTA,
                _PRODUCT_NAMES.get(key, key),
            )
        return dimmed

    def _find_recipe(self, key: str) -> TextBox | None:
        enlarge = False
        deadline = self._now() + 3.0
        while self._now() <= deadline:
            frame = self._capture()
            if self._in_mill(frame):
                assert frame is not None
                words = self.vision.ocr_region(frame, _RECIPE_GRID, enlarge=enlarge)
                for word in words:
                    if match_product(key, word.text):
                        return None if self._card_dimmed(frame, word, key, words) else word
                enlarge = True
            self._sleep_checked(0.15)
        raise RecipeError(f"未找到磨坊配方卡片: {_PRODUCT_NAMES.get(key, key)}")

    def _select_recipe(self, card: TextBox, key: str, frame_shape: tuple[int, int]) -> bool:
        h, w = frame_shape
        cx, cy = card.center
        for dx in (0.09, 0.0):
            self.io.click_rel(min(0.98, cx / w + dx), cy / h)
            deadline = self._now() + 1.5
            while self._now() <= deadline:
                frame = self._capture()
                if frame is not None and self._in_mill(frame) and self._detail_matches(frame, key):
                    return True
                self._sleep_checked(0.15)
        return False

    def _read_quality_toggle_state(self, frame: np.ndarray) -> str:
        for enlarge in (False, True):
            words = self.vision.ocr_region(frame, _QUALITY_TOGGLE_BOX, enlarge=enlarge)
            joined = "".join(normalize_text(w.text) for w in words)
            if not joined:
                continue
            if _HIGH_QUALITY_RE.search(joined):
                return "high"
            if _LOW_QUALITY_RE.search(joined):
                return "low"
        return "none"

    def _ensure_quality_priority(self, key: str) -> None:
        frame = self._capture()
        if frame is None or not self._in_mill(frame):
            raise RecipeError(f"切换品质前不在磨坊界面: {_PRODUCT_NAMES.get(key, key)}")
        target = "high" if self.config.prefer_high_quality else "low"
        opposite = "low" if self.config.prefer_high_quality else "high"
        target_label = "优先高品质食材" if self.config.prefer_high_quality else "优先低品质食材"

        state = self._read_quality_toggle_state(frame)
        if state != opposite:
            return

        self.logger.info("检测到非目标品质策略，点击切换为「%s」(%s)", target_label, _PRODUCT_NAMES.get(key, key))
        self.io.click_rel(*_QUALITY_TOGGLE_BTN, after_sleep=0.35)
        deadline = self._now() + 1.5
        while self._now() <= deadline:
            next_frame = self._capture()
            if next_frame is not None and self._in_mill(next_frame):
                if self._read_quality_toggle_state(next_frame) == target:
                    return
            self._sleep_checked(0.15)
        raise RecipeError(f"未能确认切换为{target_label}: {_PRODUCT_NAMES.get(key, key)}")

    def _produce_one(self, key: str, free: int) -> bool:
        card = self._find_recipe(key)
        if card is None:
            return False
        frame = self._capture()
        if frame is None:
            return False
        if not self._select_recipe(card, key, frame.shape[:2]):
            raise RecipeError(f"点击配方后未匹配详情标题: {_PRODUCT_NAMES.get(key, key)}")

        self._ensure_quality_priority(key)

        cur = self._capture()
        if cur is not None and self._in_mill(cur) and self._detail_matches(cur, key):
            if self._has_red_ingredient(cur):
                self.logger.info("跳过 %s：原料不足（检测到红字）", _PRODUCT_NAMES.get(key, key))
                return False

        self.io.click_rel(*_QUANTITY_MAX, after_sleep=0.5)
        self.logger.info("磨坊排产 %s（MAX，排产前空位 %d）", _PRODUCT_NAMES.get(key, key), free)
        self.io.click_rel(*_START_BUTTON, after_sleep=0.2)
        updated = self._wait_idle_count(
            lambda count: count == free - 1,
            time_out=5.0,
            settle_time=1.0,
            raise_on_timeout=False,
        )
        if updated is None:
            raise RecipeError(f"点击开始生产后队列空位未减少: {_PRODUCT_NAMES.get(key, key)}")
        return True

    def _produce(self, keys: list[str], free: int) -> int:
        started = 0
        while free > 0 and keys:
            previous_free = free
            offset = self._product_offset
            for step in range(len(keys)):
                index = (offset + step) % len(keys)
                key = keys[index]
                try:
                    ok = self._produce_one(key, free)
                except RecipeError as exc:
                    if not self.config.skip_on_recipe_error:
                        raise
                    self.logger.warning("配方异常已跳过 (%s): %s", _PRODUCT_NAMES.get(key, key), exc)
                    continue
                if not ok:
                    continue
                self._product_offset = (index + 1) % len(keys)
                free -= 1
                started += 1
                self.total_started += 1
                if self._on_progress is not None:
                    self._on_progress(self.total_started)
                if free <= 0:
                    break
            if free == previous_free:
                break
        return started

    def _wait_next_round(self, free: int, made_progress: bool) -> None:
        if self.config.loop_interval_sec > 0:
            self._sleep_checked(self.config.loop_interval_sec)
            return
        if made_progress and free > 0:
            return
        deadline = self._now() + 6 * 3600
        while self._now() <= deadline:
            frame = self._capture()
            if not self._in_mill(frame):
                return
            assert frame is not None
            if (
                self._count_idle_slots(frame) != free
                or self.vision.find_one_template(frame, _TPL_COLLECT, _FIRST_CLAIM_BOX, threshold=0.75) is not None
            ):
                return
            self._sleep_checked(3.0)

    def run(self) -> int:
        self.total_started = 0
        self._product_offset = 0

        keys = [k for k in self.config.products if k in _PRODUCT_PATTERNS]
        if not keys:
            self.logger.warning("未配置任何有效磨坊产物，退出。")
            return 0

        if hasattr(self.io, "focus_window"):
            self.io.focus_window()
            self._sleep_checked(0.3)

        self._enter_mill()

        while True:
            free = self._collect()
            started = self._produce(keys, free)
            after = self._collect()
            if not self.config.loop_enabled:
                break
            if not started and free == after == self.QUEUE_CAPACITY:
                self.logger.info("队列已空且所有产物均无法排产，自动结束。")
                break
            self._wait_next_round(after, bool(started or free != after))

        if not self.config.loop_enabled:
            self._return_to_main()

        return self.total_started
