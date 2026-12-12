"""独立于 3D 浮标模型（world_buoy_cnn）的战斗目标 CNN 采集与推理模块。

当前仅采集两类核心战斗视觉候选：
- hp_bar_low：敌方低血量/残血血条（<=25%）
- kibo_ring：蓝色奇波环（奇波位置引导）

支持在实验性开关开启并切回游戏窗口后立刻后台实时采集，方便手动将怪打到残血并转动视角获取多角度切片。
"""

from __future__ import annotations

import logging
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

import cv2

DATASET_SUBDIR = "combat_target_cnn_dataset"
CATEGORIES = ("hp_bar_low", "kibo_ring")
LOW_HP_RATIO_MAX = 0.25

_LOCK = threading.Lock()
_LAST_SAVE_T: dict[str, float] = {}
_SAVE_COUNTS: dict[str, int] = {}

_MIN_INTERVAL_S: dict[str, float] = {
    "hp_bar_low": 0.12,
    "kibo_ring": 0.15,
}
_MAX_PER_CATEGORY = 3000


def get_dataset_dir(storage_root: str | Path) -> Path:
    root = Path(storage_root) / "special_kibo_outputs" / DATASET_SUBDIR
    for sub in CATEGORIES:
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def reset_collection_session() -> None:
    with _LOCK:
        _LAST_SAVE_T.clear()
        _SAVE_COUNTS.clear()


def get_collection_stats() -> dict[str, int]:
    with _LOCK:
        return dict(_SAVE_COUNTS)


def _crop_with_pad(frame, bbox: tuple[int, int, int, int], *, kind: str):
    fh, fw = frame.shape[:2]
    bx, by, bw, bh = (int(bbox[0]), int(bbox[1]), max(1, int(bbox[2])), max(1, int(bbox[3])))
    cx = bx + bw // 2
    cy = by + bh // 2
    if kind == "kibo_ring":
        # 紧贴蓝色奇波圆环本体（约 56×56~64×64），避免带出旁边的等级和奇波名称噪音
        half = max(26, min(34, int(max(bw, bh) * 0.65)))
        x0, y0 = max(0, cx - half), max(0, cy - half)
        x1, y1 = min(fw, cx + half), min(fh, cy + half)
    else:
        # 低血量/残血血条：纵向严控留白（总高约 24~32px），切掉上方属性圆标、等级与 ELITE 字样噪音
        pad_x = max(12, int(bw * 0.12))
        pad_y = max(6, int(bh * 0.70))
        half_w = max(36, bw // 2 + pad_x)
        half_h = max(12, min(16, bh // 2 + pad_y))
        x0, y0 = max(0, cx - half_w), max(0, cy - half_h)
        x1, y1 = min(fw, cx + half_w), min(fh, cy + half_h)
    if (x1 - x0) < 16 or (y1 - y0) < 12:
        return None
    return frame[y0:y1, x0:x1]


def _save_one(root: Path, cat: str, crop, tag: str) -> bool:
    if crop is None or getattr(crop, "size", 0) == 0:
        return False
    now = time.perf_counter()
    with _LOCK:
        cnt = _SAVE_COUNTS.get(cat, 0)
        if cnt >= _MAX_PER_CATEGORY:
            return False
        if (now - _LAST_SAVE_T.get(cat, 0.0)) < _MIN_INTERVAL_S.get(cat, 0.15):
            return False
        _LAST_SAVE_T[cat] = now
        _SAVE_COUNTS[cat] = cnt + 1
        seq = cnt + 1
    ts = time.strftime("%Y%m%d_%H%M%S")
    out_path = root / cat / f"{ts}_{tag}_{seq:04d}.jpg"
    try:
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if ok:
            buf.tofile(str(out_path))
            return True
    except Exception:
        pass
    return False


def collect_combat_target_crops(
    frame,
    *,
    storage_root: str | Path,
    hp_bars: Sequence[Any] = (),
    lock_stars: Sequence[Any] = (),
    kibo_rings: Sequence[Any] = (),
) -> int:
    """仅采集低血量血条（<=25%）与蓝色奇波环候选框切片，保存到独立数据集目录；返回本次新存张数。"""
    del lock_stars  # 不再采集锁定米字星
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return 0
    if not hp_bars and not kibo_rings:
        return 0
    try:
        root = get_dataset_dir(storage_root)
    except Exception:
        return 0

    saved = 0
    for b in hp_bars[:4]:
        bbox = getattr(b, "bbox", None)
        if not bbox:
            continue
        ratio = float(getattr(b, "hp_ratio", 1.0))
        if ratio > LOW_HP_RATIO_MAX:
            continue
        tw = int(getattr(b, "total_width", 0) or 0)
        crop = _crop_with_pad(frame, bbox, kind="hp_bar_low")
        tag = f"hplow_r{int(round(ratio * 100)):03d}_w{tw:03d}"
        if _save_one(root, "hp_bar_low", crop, tag):
            saved += 1
            break

    for p in kibo_rings[:4]:
        bbox = getattr(p, "bbox", None)
        if not bbox:
            continue
        sc = float(getattr(p, "score", 0.0))
        crop = _crop_with_pad(frame, bbox, kind="kibo_ring")
        tag = f"ring_s{int(round(sc * 100)):03d}"
        if _save_one(root, "kibo_ring", crop, tag):
            saved += 1
            break
    return saved


class LiveCombatCropCollector:
    """开启实验性开关并切到游戏窗口后立刻运行的轻量后台采集线程（仅采低血量与奇波环）。"""

    def __init__(
        self,
        storage_root: str | Path,
        *,
        is_busy: Callable[[], bool] | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.storage_root = Path(storage_root)
        self._is_busy = is_busy
        self._log_fn = log_fn
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _log(self, msg: str) -> None:
        if callable(self._log_fn):
            try:
                self._log_fn(msg)
                return
            except Exception:
                pass
        logging.getLogger("skibo").info(msg)

    @property
    def active(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and not self._stop.is_set():
                return
            self._stop.clear()
            reset_collection_session()
            crop_dir = get_dataset_dir(self.storage_root)
            self._thread = threading.Thread(
                target=self._run,
                name="combat-crop-collector",
                daemon=True,
            )
            self._thread.start()
        self._log(
            f"[战斗CNN切片采集] 已开启实时采集（仅低血量 <=25% + 蓝色奇波环），切回游戏窗口后立即采集；目录：{crop_dir}"
        )

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            th = self._thread
            if th is None:
                return
            self._stop.set()
        if th.is_alive() and th is not threading.current_thread():
            th.join(timeout=timeout)
        with self._lock:
            if self._thread is th:
                self._thread = None
        st = get_collection_stats()
        self._log(
            f"[战斗CNN切片采集] 已停止实时采集：低血量={st.get('hp_bar_low', 0)}，"
            f"蓝色奇波环={st.get('kibo_ring', 0)}"
        )

    def _run(self) -> None:
        from skibo.recording_observer import ManualWindowSource
        from src.perception.combat_target import detect_enemy_hp_bars, detect_kibo_nameplates

        source = None
        bound_logged = False
        last_logged_total = 0
        try:
            source = ManualWindowSource()
            while not self._stop.is_set():
                if callable(self._is_busy) and self._is_busy():
                    self._stop.wait(0.25)
                    continue
                binding = source.foreground()
                if not binding:
                    self._stop.wait(0.18)
                    continue
                if not bound_logged:
                    bound_logged = True
                    self._log("[战斗CNN切片采集] 已检测到游戏回到前台，开始实时采集低血量与蓝色奇波环切片…")
                frame, stamp = source.frame(binding)
                if (frame is not None and type(stamp) in (float, int) and math.isfinite(stamp)
                        and 0 <= time.perf_counter() - stamp < 2.0):
                    hp_bars = detect_enemy_hp_bars(frame)
                    plates = detect_kibo_nameplates(frame)
                    try:
                        from src.perception.debug_overlay import get_debug_overlay
                        if get_debug_overlay().is_enabled():
                            from src.perception.combat_target import publish_combat_ui_overlay
                            publish_combat_ui_overlay(frame, include_targets=True)
                    except Exception:
                        pass
                    saved = collect_combat_target_crops(
                        frame,
                        storage_root=self.storage_root,
                        hp_bars=hp_bars,
                        kibo_rings=plates,
                    )
                    if saved > 0:
                        st = get_collection_stats()
                        total = st.get("hp_bar_low", 0) + st.get("kibo_ring", 0)
                        if total == 1 or (total - last_logged_total) >= 10:
                            last_logged_total = total
                            self._log(
                                f"[战斗CNN切片采集] 已采集：低血量={st.get('hp_bar_low', 0)}，"
                                f"蓝色奇波环={st.get('kibo_ring', 0)}"
                            )
                self._stop.wait(0.08)
        except Exception as exc:
            self._log(f"[战斗CNN切片采集] 后台采集异常退出：{exc}")
        finally:
            if source is not None:
                try:
                    source.close()
                except Exception:
                    pass
