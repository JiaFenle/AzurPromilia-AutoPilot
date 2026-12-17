"""刷闪工坊全局运行时偏好存储：独立于单条线路的战斗排轴与强制实时 A* 开关。"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

PREFS_FILE = "shiny_global_prefs.json"
_LOCK = threading.RLock()

DEFAULT_ROTATION: dict[str, Any] = {
    "smart_mash": True,
    "use_q": True,
    "use_e": True,
    "use_r": True,
    "scan_switch_enabled": True,
    "smart_mash_chars": [1],
    "smart_mash_main_char": 1,
    "smart_mash_main_s": 24.0,
    "smart_mash_sub_s": 6.0,
    "smart_mash_combo_char": 1,
    "smart_mash_combo": ["lmb_hold", "wait05", "lmb", "lmb", "lmb", "lmb", "lmb"],
    "smart_mash_r_after_s": 3.0,
    "smart_mash_e_after_s": 1.5,
    "step_interval_ms": 140,
    "lmb_hold_s": 0.65,
    "ranged_pull_char": 1,
    "ranged_pull_next_char": 0,
    "auto_f_break": True,
    "auto_ult_switch": False,
    "low_hp_switch": True,
    "death_retry_count": 0,
    "actions": ["2", "e", "r", "1", "q", "e", "lmb", "lmb", "lmb", "r", "3", "e", "1"],
    "rotation_name": "智能滚键盘",
    "refresh_interval_s": 0,
    "refresh_keys": ["1", "2", "3"],
    "char_roles": {"1": "主C", "2": "辅助", "3": "副C"},
    "skill_cooldowns": {},
}

ROTATION_KEYS = tuple(DEFAULT_ROTATION.keys())


def _prefs_path(storage_root: str | Path) -> Path:
    return Path(storage_root) / "special_kibo_outputs" / PREFS_FILE


def _normalize_rotation(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {
        "smart_mash": bool(src.get("smart_mash", DEFAULT_ROTATION["smart_mash"])),
        "use_q": bool(src.get("use_q", DEFAULT_ROTATION["use_q"])),
        "use_e": bool(src.get("use_e", DEFAULT_ROTATION["use_e"])),
        "use_r": bool(src.get("use_r", DEFAULT_ROTATION["use_r"])),
        "scan_switch_enabled": bool(src.get("scan_switch_enabled", DEFAULT_ROTATION["scan_switch_enabled"])),
        "auto_f_break": bool(src.get("auto_f_break", DEFAULT_ROTATION["auto_f_break"])),
        "auto_ult_switch": bool(src.get("auto_ult_switch", DEFAULT_ROTATION["auto_ult_switch"])),
        "low_hp_switch": bool(src.get("low_hp_switch", DEFAULT_ROTATION["low_hp_switch"])),
    }

    raw_chars = src.get("smart_mash_chars")
    chars: list[int] = []
    if isinstance(raw_chars, list):
        for c in raw_chars:
            try:
                ci = int(c)
            except (TypeError, ValueError):
                continue
            if ci in (1, 2, 3) and ci not in chars:
                chars.append(ci)
    if not chars:
        chars = list(DEFAULT_ROTATION["smart_mash_chars"])
    out["smart_mash_chars"] = chars

    try:
        main_c = int(src.get("smart_mash_main_char", chars[0]))
    except (TypeError, ValueError):
        main_c = chars[0]
    out["smart_mash_main_char"] = main_c if main_c in chars else chars[0]

    def _f(key: str, default: float, lo: float, hi: float) -> float:
        try:
            v = float(src.get(key, default) if src.get(key) is not None else default)
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    def _i(key: str, default: int, lo: int, hi: int) -> int:
        try:
            v = int(src.get(key, default) if src.get(key) is not None else default)
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    out["smart_mash_main_s"] = _f("smart_mash_main_s", float(DEFAULT_ROTATION["smart_mash_main_s"]), 2.0, 120.0)
    out["smart_mash_sub_s"] = _f("smart_mash_sub_s", float(DEFAULT_ROTATION["smart_mash_sub_s"]), 1.0, 60.0)
    out["smart_mash_combo_char"] = _i("smart_mash_combo_char", int(DEFAULT_ROTATION["smart_mash_combo_char"]), 0, 3)
    raw_combo = src.get("smart_mash_combo")
    out["smart_mash_combo"] = (
        [str(t).strip().lower() for t in raw_combo[:24] if str(t).strip()]
        if isinstance(raw_combo, list)
        else list(DEFAULT_ROTATION["smart_mash_combo"])
    )
    out["smart_mash_r_after_s"] = _f("smart_mash_r_after_s", float(DEFAULT_ROTATION["smart_mash_r_after_s"]), 0.0, 10.0)
    out["smart_mash_e_after_s"] = _f("smart_mash_e_after_s", float(DEFAULT_ROTATION["smart_mash_e_after_s"]), 0.0, 10.0)
    out["step_interval_ms"] = _i("step_interval_ms", int(DEFAULT_ROTATION["step_interval_ms"]), 40, 1000)
    out["lmb_hold_s"] = _f("lmb_hold_s", float(DEFAULT_ROTATION["lmb_hold_s"]), 0.15, 3.0)
    out["ranged_pull_char"] = _i("ranged_pull_char", int(DEFAULT_ROTATION["ranged_pull_char"]), 0, 3)
    out["ranged_pull_next_char"] = _i("ranged_pull_next_char", int(DEFAULT_ROTATION["ranged_pull_next_char"]), 0, 3)
    out["death_retry_count"] = _i("death_retry_count", int(DEFAULT_ROTATION["death_retry_count"]), 0, 2)

    raw_actions = src.get("actions")
    if isinstance(raw_actions, list):
        out["actions"] = [str(t).strip().lower() for t in raw_actions[:80] if str(t).strip()]
    else:
        out["actions"] = list(DEFAULT_ROTATION["actions"])

    out["rotation_name"] = str(src.get("rotation_name") or ("智能滚键盘" if out["smart_mash"] else "普通排轴"))[:60]
    out["refresh_interval_s"] = _f("refresh_interval_s", 0.0, 0.0, 300.0)
    raw_rkeys = src.get("refresh_keys")
    out["refresh_keys"] = [str(k) for k in raw_rkeys if str(k) in ("1", "2", "3")] if isinstance(raw_rkeys, list) else ["1", "2", "3"]
    if not out["refresh_keys"]:
        out["refresh_keys"] = ["1", "2", "3"]

    raw_roles = src.get("char_roles")
    out["char_roles"] = dict(raw_roles) if isinstance(raw_roles, dict) else dict(DEFAULT_ROTATION["char_roles"])
    raw_cds = src.get("skill_cooldowns")
    out["skill_cooldowns"] = dict(raw_cds) if isinstance(raw_cds, dict) else {}
    return out


def _normalize_prefs(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    return {
        "force_realtime_astar": bool(src.get("force_realtime_astar", True)),
        "rotation": _normalize_rotation(src.get("rotation")),
    }


def load_shiny_global_prefs(storage_root: str | Path) -> dict[str, Any]:
    path = _prefs_path(storage_root)
    with _LOCK:
        if not path.is_file():
            return _normalize_prefs({})
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
        return _normalize_prefs(raw)


def save_shiny_global_prefs(storage_root: str | Path, patch: dict[str, Any]) -> dict[str, Any]:
    path = _prefs_path(storage_root)
    with _LOCK:
        current = load_shiny_global_prefs(storage_root)
        merged: dict[str, Any] = {
            "force_realtime_astar": current["force_realtime_astar"],
            "rotation": dict(current["rotation"]),
        }
        if isinstance(patch, dict):
            if "force_realtime_astar" in patch:
                merged["force_realtime_astar"] = bool(patch["force_realtime_astar"])
            if isinstance(patch.get("rotation"), dict):
                rot = dict(merged["rotation"])
                rot.update(patch["rotation"])
                merged["rotation"] = rot
        normalized = _normalize_prefs(merged)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return normalized


def apply_global_prefs_to_farm_profile(
    storage_root: str | Path,
    fp: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """用全局排轴与强制实时 A* 偏好覆盖单条线路的运行时配置（不修改线路源文件）。"""
    prefs = load_shiny_global_prefs(storage_root)
    merged = dict(fp or {})
    rot = prefs.get("rotation") or {}
    for k in ROTATION_KEYS:
        if k in rot:
            merged[k] = rot[k]
    force_astar = bool(prefs.get("force_realtime_astar", True))
    if force_astar:
        merged["realtime_astar"] = True
    return merged, force_astar
