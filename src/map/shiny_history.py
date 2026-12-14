"""刷闪遇闪历史记录存储：保存每次遇闪截图（JPEG 轻量压缩）、角色位置与运行概要。"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import cv2

SHINY_HISTORY_DIR = "shiny_history"
RECORDS_FILE = "records.json"
MAX_RECORDS = 200
_SAFE_FILENAME = re.compile(r"^[A-Za-z0-9_.-]{1,120}\.(jpg|jpeg|png)$", re.IGNORECASE)
_LOCK = threading.RLock()


def _history_dir(storage_root: str | Path) -> Path:
    return Path(storage_root) / "special_kibo_outputs" / SHINY_HISTORY_DIR


def _read_records_unlocked(hdir: Path) -> list[dict[str, Any]]:
    path = hdir / RECORDS_FILE
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict) and r.get("id")]
    except Exception:
        pass
    return []


def _write_records_unlocked(hdir: Path, records: list[dict[str, Any]]) -> None:
    hdir.mkdir(parents=True, exist_ok=True)
    tmp = hdir / f"{RECORDS_FILE}.tmp"
    tmp.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(hdir / RECORDS_FILE)


def record_shiny_encounter(
    storage_root: str | Path,
    *,
    frame=None,
    map_id: str,
    route_id: str,
    route_name: str,
    position: tuple[float, float] | list[float],
    detail: str,
    buoy_level: str = "medium",
    elapsed_s: float = 0.0,
    fights: int = 0,
    stations_done: int = 0,
    tp_name: str = "",
    tp_return_ok: bool = False,
    channel: str = "buoy3d",
    ocr_distance_m: int | None = None,
    action: str = "stop_all",
) -> dict[str, Any]:
    """写入一条刷闪遇闪历史记录，并将触发帧保存为压缩 JPEG 截图。"""
    hdir = _history_dir(storage_root)
    now_dt = datetime.now().astimezone()
    rec_id = f"sh-{now_dt.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}"
    image_name = ""

    with _LOCK:
        hdir.mkdir(parents=True, exist_ok=True)
        if frame is not None:
            try:
                ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                if ok:
                    fname = f"{rec_id}.jpg"
                    buf.tofile(str(hdir / fname))
                    image_name = fname
            except Exception:
                image_name = ""

        record: dict[str, Any] = {
            "id": rec_id,
            "timestamp": now_dt.isoformat(timespec="seconds"),
            "unix_ts": round(time.time(), 3),
            "map_id": str(map_id or ""),
            "route_id": str(route_id or ""),
            "route_name": str(route_name or route_id or "未命名刷闪线路"),
            "position": [round(float(position[0]), 2), round(float(position[1]), 2)],
            "detail": str(detail or ""),
            "buoy_level": str(buoy_level or "medium"),
            "channel": str(channel or "buoy3d"),
            "ocr_distance_m": int(ocr_distance_m) if ocr_distance_m is not None else None,
            "action": str(action or "stop_all"),
            "review_status": "",
            "image": image_name,
            "elapsed_s": round(max(0.0, float(elapsed_s)), 1),
            "fights": max(0, int(fights)),
            "stations_done": max(0, int(stations_done)),
            "tp_name": str(tp_name or ""),
            "tp_return_ok": bool(tp_return_ok),
        }

        records = _read_records_unlocked(hdir)
        records.insert(0, record)
        # 超过上限时连同最旧记录的截图一起清理，避免长期累积占盘
        if len(records) > MAX_RECORDS:
            for old in records[MAX_RECORDS:]:
                old_img = str(old.get("image") or "")
                if old_img and _SAFE_FILENAME.fullmatch(old_img):
                    try:
                        (hdir / old_img).unlink(missing_ok=True)
                    except OSError:
                        pass
            records = records[:MAX_RECORDS]
        _write_records_unlocked(hdir, records)
    return record


def list_shiny_history(storage_root: str | Path, map_id: str | None = None) -> list[dict[str, Any]]:
    hdir = _history_dir(storage_root)
    with _LOCK:
        records = _read_records_unlocked(hdir)
    if map_id:
        records = [r for r in records if str(r.get("map_id") or "") == str(map_id)]
    # 标注图片文件是否真实存在，避免前端出现裂图
    out: list[dict[str, Any]] = []
    for r in records:
        item = dict(r)
        img = str(item.get("image") or "")
        if img and _SAFE_FILENAME.fullmatch(img) and (hdir / img).is_file():
            item["image_url"] = f"/api/shiny-workshop/history/image/{img}"
        else:
            item["image_url"] = ""
        out.append(item)
    return out


def get_shiny_image_path(storage_root: str | Path, filename: str) -> Path | None:
    if not isinstance(filename, str) or not _SAFE_FILENAME.fullmatch(filename):
        return None
    hdir = _history_dir(storage_root)
    candidate = (hdir / filename).resolve()
    try:
        candidate.relative_to(hdir.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def update_shiny_review(storage_root: str | Path, record_id: str, review_status: str) -> bool:
    """更新遇闪历史记录的人工复核状态：''（未标记）/ 'captured'（已捕获）/ 'false_positive'（误报）。"""
    status = str(review_status or "").strip().lower()
    if status not in ("", "captured", "false_positive"):
        return False
    hdir = _history_dir(storage_root)
    with _LOCK:
        records = _read_records_unlocked(hdir)
        updated = False
        for r in records:
            if str(r.get("id") or "") == str(record_id):
                r["review_status"] = status
                updated = True
                break
        if updated:
            _write_records_unlocked(hdir, records)
        return updated


def delete_shiny_record(storage_root: str | Path, record_id: str) -> bool:
    hdir = _history_dir(storage_root)
    with _LOCK:
        records = _read_records_unlocked(hdir)
        kept: list[dict[str, Any]] = []
        removed = False
        for r in records:
            if str(r.get("id") or "") == str(record_id):
                removed = True
                img = str(r.get("image") or "")
                if img and _SAFE_FILENAME.fullmatch(img):
                    try:
                        (hdir / img).unlink(missing_ok=True)
                    except OSError:
                        pass
            else:
                kept.append(r)
        if removed:
            _write_records_unlocked(hdir, kept)
        return removed


def clear_shiny_history(storage_root: str | Path, map_id: str | None = None) -> int:
    hdir = _history_dir(storage_root)
    with _LOCK:
        records = _read_records_unlocked(hdir)
        kept: list[dict[str, Any]] = []
        deleted = 0
        for r in records:
            if map_id and str(r.get("map_id") or "") != str(map_id):
                kept.append(r)
                continue
            deleted += 1
            img = str(r.get("image") or "")
            if img and _SAFE_FILENAME.fullmatch(img):
                try:
                    (hdir / img).unlink(missing_ok=True)
                except OSError:
                    pass
        if deleted:
            _write_records_unlocked(hdir, kept)
        return deleted
