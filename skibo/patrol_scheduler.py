"""APAP 统一巡航定时调度服务（巡航工作台与内置 AI 助手共用单一真相源）。

特点：
1. 本地持久化到 `<data_root>/configs/patrol-schedules.local.json`（重启自动恢复，不随诊断包导出）；
2. 支持三种常用模式：
   - `daily`：每天固定时刻（如 04:05）
   - `once`：单次预约（指定具体时刻或 N 分钟后，触发一次后自动关闭）
   - `interval`：间隔循环（每 N 分钟/小时自动触发）
3. 支持单图、跨图联跑（如新芽山谷全图 → 弗利斯城邦全图）或直接沿用工作台当前勾选路线；
4. 到点安全门控：若已有巡航/录制在运行或只读模式，优雅跳过并记录原因，绝不撞车。
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

VALID_SCHEDULE_KINDS = ("daily", "once", "interval")
VALID_PLAN_MODES = ("explicit", "current")
VALID_MAP_IDS = ("sprout_valley", "felis")
MAP_LABELS = {"sprout_valley": "新芽山谷", "felis": "弗利斯城邦"}


def _now_local(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    if now.tzinfo is None:
        return now.astimezone()
    return now


def _fmt_local(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _parse_hhmm(raw: str) -> tuple[int, int]:
    text = str(raw or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError("时间格式必须为 HH:MM（24 小时制，例如 04:05）")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValueError("时间格式必须为 HH:MM（24 小时制，例如 04:05）") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("小时需在 00~23 之间，分钟需在 00~59 之间")
    return hour, minute


def _parse_once_datetime(raw: str, ref: datetime) -> datetime:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("单次预约必须提供 run_at 或 delay_minutes")
    # 简写 HH:MM → 今天或明天的该时刻
    if len(text) <= 5 and ":" in text:
        hour, minute = _parse_hhmm(text)
        cand = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= ref:
            cand += timedelta(days=1)
        return cand
    norm = text.replace("T", " ").replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(norm, fmt).replace(tzinfo=ref.tzinfo)
            return parsed
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ref.tzinfo)
        return dt.astimezone(ref.tzinfo)
    except Exception as exc:
        raise ValueError(f"无法解析预约时间：{text}（请使用 YYYY-MM-DD HH:MM 或 HH:MM）") from exc


def _compute_next_run(item: dict[str, Any], ref: datetime) -> float | None:
    if not item.get("enabled", True):
        return None
    kind = item.get("kind")
    if kind == "daily":
        hour, minute = _parse_hhmm(str(item.get("time_of_day") or "04:05"))
        cand = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= ref:
            cand += timedelta(days=1)
        return cand.timestamp()
    if kind == "interval":
        mins = max(5, min(1440, int(item.get("interval_minutes") or 120)))
        return (ref + timedelta(minutes=mins)).timestamp()
    if kind == "once":
        raw_ts = item.get("next_run_ts")
        if isinstance(raw_ts, (int, float)) and raw_ts > 0:
            return float(raw_ts)
        run_at = item.get("run_at")
        if run_at:
            return _parse_once_datetime(str(run_at), ref).timestamp()
        return None
    return None


def _normalize_plan(raw_plan: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_plan, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw_plan:
        if not isinstance(entry, dict):
            continue
        mid = str(entry.get("map_id") or "").strip()
        if mid not in VALID_MAP_IDS:
            raise ValueError(f"不支持的地图 ID：{mid}")
        if mid in seen:
            continue
        seen.add(mid)
        raw_rids = entry.get("route_ids")
        rids = [str(r).strip() for r in raw_rids if isinstance(r, str) and str(r).strip()] if isinstance(raw_rids, list) else []
        out.append({"map_id": mid, "route_ids": rids})
    return out


def _normalize_loop_count(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        try:
            if isinstance(raw, bool):
                raise ValueError("bool")
            val = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("巡航循环次数需为 0~999 的整数（0=无限循环）") from exc
    else:
        val = raw
    if not (0 <= val <= 999):
        raise ValueError("巡航循环次数需在 0~999 之间（0=无限循环）")
    return val


def _describe_plan(plan_mode: str, plan: list[dict[str, Any]], loop_count: int | None = None) -> str:
    if plan_mode == "current" or not plan:
        base = "当前工作台勾选路线"
    else:
        parts: list[str] = []
        for entry in plan:
            mid = entry["map_id"]
            label = MAP_LABELS.get(mid, mid)
            rids = entry.get("route_ids") or []
            parts.append(f"{label}({len(rids)}条)" if rids else f"{label}全图")
        base = " → ".join(parts)
    if loop_count == 0:
        return f"{base} · 无限循环"
    if isinstance(loop_count, int) and loop_count > 1:
        return f"{base} · 循环 {loop_count} 轮"
    return base


def _describe_trigger(item: dict[str, Any]) -> str:
    kind = item.get("kind")
    if kind == "daily":
        return f"每天 {item.get('time_of_day') or '04:05'}"
    if kind == "interval":
        mins = int(item.get("interval_minutes") or 120)
        if mins % 60 == 0:
            return f"每 {mins // 60} 小时"
        return f"每 {mins} 分钟"
    if kind == "once":
        ts = item.get("next_run_ts")
        if isinstance(ts, (int, float)) and ts > 0:
            return f"单次 {datetime.fromtimestamp(ts).astimezone().strftime('%m-%d %H:%M')}"
        return f"单次 {item.get('run_at') or ''}".strip()
    return str(kind or "")


class PatrolSchedulerService:
    """后台定时巡航调度器：持久化计划、守护线程轮询并在到点时安全触发巡航。"""

    def __init__(
        self,
        *,
        api: Any,
        data_root: Path,
        readonly: bool = False,
        poll_interval_s: float = 5.0,
    ):
        self.api = api
        self.data_root = Path(data_root)
        self.readonly = readonly
        self.poll_interval_s = max(0.05, float(poll_interval_s))
        self.path = self.data_root / "configs" / "patrol-schedules.local.json"
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._schedules: list[dict[str, Any]] = []
        self._load()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                daemon=True,
                name="apap-patrol-scheduler",
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception:
                pass
            self._stop_event.wait(self.poll_interval_s)

    def _load(self) -> None:
        with self._lock:
            if not self.path.is_file():
                self._schedules = []
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                items = raw.get("schedules") if isinstance(raw, dict) else raw
                if not isinstance(items, list):
                    self._schedules = []
                    return
                now = _now_local()
                loaded: list[dict[str, Any]] = []
                for entry in items:
                    if not isinstance(entry, dict) or not entry.get("id"):
                        continue
                    item = dict(entry)
                    # 重启后若 daily/interval 的 next_run_ts 已过期，自动顺延到下一次未来时刻（防止开机瞬间误补跑昨天旧任务）
                    if item.get("enabled") and item.get("kind") in ("daily", "interval"):
                        nts = item.get("next_run_ts")
                        if not isinstance(nts, (int, float)) or nts <= now.timestamp():
                            item["next_run_ts"] = _compute_next_run(item, now)
                    elif item.get("enabled") and item.get("kind") == "once":
                        nts = item.get("next_run_ts")
                        if isinstance(nts, (int, float)) and nts <= now.timestamp() - 60.0:
                            item["enabled"] = False
                            item["last_status"] = "missed"
                            item["last_message"] = "软件关闭期间错过单次预约时间，已自动停用"
                    loaded.append(item)
                self._schedules = loaded
            except Exception:
                self._schedules = []

    def _save(self, schedules: list[dict[str, Any]] | None = None, *, raise_on_error: bool = False) -> None:
        if self.readonly:
            return
        with self._lock:
            target_list = self._schedules if schedules is None else schedules
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                payload = {"version": 1, "schedules": target_list}
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError as exc:
                if raise_on_error:
                    raise RuntimeError(f"保存定时任务配置失败：{exc}") from exc

    def _public_item(self, item: dict[str, Any]) -> dict[str, Any]:
        nts = item.get("next_run_ts")
        next_at = (
            datetime.fromtimestamp(nts).astimezone().strftime("%Y-%m-%d %H:%M")
            if isinstance(nts, (int, float)) and nts > 0 and item.get("enabled")
            else None
        )
        plan_mode = str(item.get("plan_mode") or "current")
        plan = list(item.get("plan") or [])
        loop_count = item.get("loop_count")
        return {
            "id": item["id"],
            "name": str(item.get("name") or ""),
            "enabled": bool(item.get("enabled", True)),
            "kind": str(item.get("kind") or "daily"),
            "time_of_day": item.get("time_of_day"),
            "interval_minutes": item.get("interval_minutes"),
            "run_at": item.get("run_at"),
            "plan_mode": plan_mode,
            "plan": copy.deepcopy(plan),
            "loop_count": loop_count,
            "trigger_label": _describe_trigger(item),
            "plan_label": _describe_plan(plan_mode, plan, loop_count),
            "next_run_at": next_at,
            "next_run_ts": nts if item.get("enabled") else None,
            "last_run_at": item.get("last_run_at"),
            "last_status": item.get("last_status"),
            "last_message": item.get("last_message") or "",
            "created_at": item.get("created_at"),
        }

    def list_schedules(self) -> list[dict[str, Any]]:
        with self._lock:
            ordered = sorted(
                self._schedules,
                key=lambda x: (
                    0 if x.get("enabled") else 1,
                    float(x.get("next_run_ts") or 9e18),
                    str(x.get("created_at") or ""),
                ),
            )
            return [self._public_item(it) for it in ordered]

    def create_schedule(self, body: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
        if self.readonly:
            raise RuntimeError("只读模拟模式下不支持创建定时任务")
        ref = _now_local(now)
        kind = str(body.get("kind") or "daily").strip().lower()
        if kind not in VALID_SCHEDULE_KINDS:
            raise ValueError(f"不支持的定时类型：{kind}（可选 daily / once / interval）")

        plan_mode = str(body.get("plan_mode") or ("explicit" if body.get("plan") else "current")).strip().lower()
        if plan_mode not in VALID_PLAN_MODES:
            raise ValueError(f"不支持的计划模式：{plan_mode}")
        plan = _normalize_plan(body.get("plan"))
        if plan_mode == "explicit" and not plan:
            plan_mode = "current"

        time_of_day = None
        interval_minutes = None
        run_at = None
        next_ts: float | None = None

        if kind == "daily":
            h, m = _parse_hhmm(str(body.get("time_of_day") or "04:05"))
            time_of_day = f"{h:02d}:{m:02d}"
        elif kind == "interval":
            raw_iv = body.get("interval_minutes")
            if raw_iv is None:
                raise ValueError("间隔循环模式必须提供 interval_minutes（5~1440）")
            iv = int(raw_iv)
            if not (5 <= iv <= 1440):
                raise ValueError("间隔分钟数需在 5~1440 之间")
            interval_minutes = iv
        elif kind == "once":
            if body.get("delay_minutes") is not None:
                dm = float(body.get("delay_minutes"))
                if not (0.5 <= dm <= 10080):
                    raise ValueError("倒计时分钟数需在 0.5~10080 之间")
                target_dt = ref + timedelta(minutes=dm)
            else:
                target_dt = _parse_once_datetime(str(body.get("run_at") or ""), ref)
                if target_dt <= ref:
                    raise ValueError("单次预约时间必须晚于当前时间")
            run_at = target_dt.strftime("%Y-%m-%d %H:%M")
            next_ts = target_dt.timestamp()

        enabled = bool(body.get("enabled", True))
        loop_count = _normalize_loop_count(body.get("loop_count"))
        item: dict[str, Any] = {
            "id": f"sch-{uuid4().hex[:8]}",
            "name": str(body.get("name") or "").strip()[:60],
            "enabled": enabled,
            "kind": kind,
            "time_of_day": time_of_day,
            "interval_minutes": interval_minutes,
            "run_at": run_at,
            "plan_mode": plan_mode,
            "plan": plan,
            "loop_count": loop_count,
            "next_run_ts": next_ts,
            "last_run_at": None,
            "last_status": None,
            "last_message": "",
            "created_at": _fmt_local(ref),
        }
        if not item["name"]:
            item["name"] = f"{_describe_trigger(item)} · {_describe_plan(plan_mode, plan, loop_count)}"
        if enabled:
            item["next_run_ts"] = _compute_next_run(item, ref)

        with self._lock:
            next_list = [*self._schedules, item]
            self._save(next_list, raise_on_error=True)
            self._schedules = next_list
            return self._public_item(item)

    def update_schedule(self, schedule_id: str, patch: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
        if self.readonly:
            raise RuntimeError("只读模拟模式下不支持修改定时任务")
        ref = _now_local(now)
        with self._lock:
            idx = next((i for i, x in enumerate(self._schedules) if x["id"] == schedule_id), None)
            if idx is None:
                raise KeyError(schedule_id)
            item = copy.deepcopy(self._schedules[idx])

            recalc = False
            if "name" in patch and isinstance(patch["name"], str):
                item["name"] = patch["name"].strip()[:60]
            if "kind" in patch and isinstance(patch["kind"], str):
                k = patch["kind"].strip().lower()
                if k not in VALID_SCHEDULE_KINDS:
                    raise ValueError(f"不支持的定时类型：{k}")
                item["kind"] = k
                recalc = True
            if "time_of_day" in patch and patch["time_of_day"] is not None:
                h, m = _parse_hhmm(str(patch["time_of_day"]))
                item["time_of_day"] = f"{h:02d}:{m:02d}"
                recalc = True
            if "interval_minutes" in patch and patch["interval_minutes"] is not None:
                iv = int(patch["interval_minutes"])
                if not (5 <= iv <= 1440):
                    raise ValueError("间隔分钟数需在 5~1440 之间")
                item["interval_minutes"] = iv
                recalc = True
            if "delay_minutes" in patch and patch["delay_minutes"] is not None:
                dm = float(patch["delay_minutes"])
                if not (0.5 <= dm <= 10080):
                    raise ValueError("倒计时分钟数需在 0.5~10080 之间")
                tdt = ref + timedelta(minutes=dm)
                item["run_at"] = tdt.strftime("%Y-%m-%d %H:%M")
                item["next_run_ts"] = tdt.timestamp()
                recalc = True
            elif "run_at" in patch and patch["run_at"] is not None:
                tdt = _parse_once_datetime(str(patch["run_at"]), ref)
                item["run_at"] = tdt.strftime("%Y-%m-%d %H:%M")
                item["next_run_ts"] = tdt.timestamp()
                recalc = True
            if "plan" in patch:
                item["plan"] = _normalize_plan(patch["plan"])
                item["plan_mode"] = "explicit" if item["plan"] else "current"
            if "plan_mode" in patch and isinstance(patch["plan_mode"], str):
                pm = patch["plan_mode"].strip().lower()
                if pm not in VALID_PLAN_MODES:
                    raise ValueError(f"不支持的计划模式：{pm}")
                item["plan_mode"] = pm if (pm == "current" or item.get("plan")) else "current"
            if "loop_count" in patch:
                item["loop_count"] = _normalize_loop_count(patch["loop_count"])
            if "enabled" in patch:
                new_en = bool(patch["enabled"])
                if new_en and not item.get("enabled"):
                    recalc = True
                item["enabled"] = new_en

            if item.get("enabled"):
                if recalc or not item.get("next_run_ts"):
                    computed = _compute_next_run(item, ref)
                    if item["kind"] == "once" and (computed is None or computed <= ref.timestamp()):
                        # 重新启用已过期/已执行过的单次任务时，按原 HH:MM 顺延到下一个未来时刻
                        if item.get("run_at"):
                            hhmm = str(item["run_at"])[-5:]
                            tdt = _parse_once_datetime(hhmm, ref)
                            item["run_at"] = tdt.strftime("%Y-%m-%d %H:%M")
                            computed = tdt.timestamp()
                        else:
                            raise ValueError("单次预约缺少有效未来时间，请重新指定 run_at 或 delay_minutes")
                    item["next_run_ts"] = computed
            else:
                item["next_run_ts"] = None

            next_list = list(self._schedules)
            next_list[idx] = item
            self._save(next_list, raise_on_error=True)
            self._schedules = next_list
            return self._public_item(item)

    def delete_schedule(self, schedule_id: str) -> bool:
        if self.readonly:
            raise RuntimeError("只读模拟模式下不支持删除定时任务")
        with self._lock:
            next_list = [x for x in self._schedules if x["id"] != schedule_id]
            if len(next_list) == len(self._schedules):
                raise KeyError(schedule_id)
            self._save(next_list, raise_on_error=True)
            self._schedules = next_list
            return True

    def _resolve_plan_to_routes(self, item: dict[str, Any]) -> list[tuple[str, list[str]]]:
        plan_mode = str(item.get("plan_mode") or "current")
        raw_plan = list(item.get("plan") or [])
        if plan_mode == "current" or not raw_plan:
            schema = self.api.config_schema() if callable(getattr(self.api, "config_schema", None)) else {}
            cur_mid = str(schema.get("map_id") or "sprout_valley")
            sel = schema.get("map_route_selections") or {}
            resolved: list[tuple[str, list[str]]] = []
            if isinstance(sel, dict):
                cur_rids = [str(r) for r in (sel.get(cur_mid) or []) if isinstance(r, str) and r]
                if cur_rids:
                    resolved.append((cur_mid, cur_rids))
                for mid, rids in sel.items():
                    if mid == cur_mid or not isinstance(rids, list) or not rids:
                        continue
                    clean = [str(r) for r in rids if isinstance(r, str) and r]
                    if clean:
                        resolved.append((str(mid), clean))
            if not resolved:
                raise ValueError("当前工作台未勾选任何巡航航线")
            return resolved

        resolved = []
        for entry in raw_plan:
            mid = str(entry["map_id"])
            req_rids = list(entry.get("route_ids") or [])
            store = self.api.route_store(mid)
            routes = (store.get("route_store") or {}).get("routes") or store.get("routes") or []
            all_ids = [str(r.get("id") or r.get("route_id") or "") for r in routes]
            all_set = set(all_ids)
            qs_ids = [rid for rid in all_ids if rid.startswith("qs-")]
            if req_rids:
                missing = [r for r in req_rids if r not in all_set]
                if missing:
                    raise ValueError(f"地图 {mid} 中不存在路线：{', '.join(missing)}")
                rids = req_rids
            else:
                rids = qs_ids or all_ids
            if not rids:
                raise ValueError(f"地图 {mid} 没有可执行的路线")
            resolved.append((mid, rids))
        return resolved

    def _fire_item(self, item: dict[str, Any], ref: datetime, *, manual: bool = False) -> dict[str, Any]:
        item["last_run_at"] = _fmt_local(ref)
        if self.readonly:
            item["last_status"] = "skipped"
            item["last_message"] = "只读模式下无法自动启动巡航"
            return {"ok": False, "status": "skipped", "message": item["last_message"]}

        runtime = getattr(self.api, "runtime", None)
        if runtime is None:
            item["last_status"] = "error"
            item["last_message"] = "运行时未就绪"
            return {"ok": False, "status": "error", "message": item["last_message"]}

        snap = runtime.snapshot()
        if any(snap.get(k) for k in ("running", "preparing", "paused", "recording_active")):
            item["last_status"] = "skipped"
            item["last_message"] = "到点时已有巡航或录制在运行，已自动跳过本次"
            return {"ok": False, "status": "skipped", "message": item["last_message"]}

        if not manual:
            task_obj = getattr(runtime, "task", None)
            if task_obj is not None and getattr(task_obj, "_shiny_stop_hold", False):
                item["last_status"] = "skipped"
                item["last_message"] = "遇闪停机保护中，已自动跳过定时任务（手动启动后解除）"
                return {"ok": False, "status": "skipped", "message": item["last_message"]}

        try:
            resolved = self._resolve_plan_to_routes(item)
            first_mid, first_rids = resolved[0]
            multi_sel = {mid: list(rids) for mid, rids in resolved}
            sel_res = self.api.config_set("地图", first_mid, patrol_routes=first_rids)
            if not sel_res.get("ok"):
                raise RuntimeError(str(sel_res.get("error") or "切图/选线失败"))
            multi_res = self.api.config_set("_多图巡航航线", multi_sel)
            if isinstance(multi_res, dict) and multi_res.get("ok") is False:
                raise RuntimeError(str(multi_res.get("error") or "设置多图航线失败"))
            if item.get("loop_count") is not None:
                loop_res = self.api.config_set("巡航循环次数", int(item["loop_count"]))
                if isinstance(loop_res, dict) and loop_res.get("ok") is False:
                    raise RuntimeError(str(loop_res.get("error") or "设置巡航循环次数失败"))
            start_res = self.api.command("start", expected_patrol=(first_mid, first_rids))
            if not start_res.get("ok"):
                raise RuntimeError(str(start_res.get("error") or "启动巡航失败"))
            total = sum(len(rids) for _, rids in resolved)
            item["last_status"] = "triggered"
            item["last_message"] = f"已{'手动' if manual else '定时'}启动（{len(resolved)} 张图 · 共 {total} 条路线）"
            return {"ok": True, "status": "triggered", "message": item["last_message"]}
        except Exception as exc:
            item["last_status"] = "error"
            item["last_message"] = str(exc)
            return {"ok": False, "status": "error", "message": item["last_message"]}

    def run_now(self, schedule_id: str, *, now: datetime | None = None) -> dict[str, Any]:
        ref = _now_local(now)
        with self._lock:
            item = next((x for x in self._schedules if x["id"] == schedule_id), None)
            if item is None:
                raise KeyError(schedule_id)
            res = self._fire_item(item, ref, manual=True)
            self._save()
            return {"ok": res["ok"], "result": res, "schedule": self._public_item(item)}

    def tick(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """检查到期任务并触发；返回本次触发结果列表。"""
        ref = _now_local(now)
        now_ts = ref.timestamp()
        fired: list[dict[str, Any]] = []
        with self._lock:
            dirty = False
            for item in self._schedules:
                if not item.get("enabled"):
                    continue
                nts = item.get("next_run_ts")
                if not isinstance(nts, (int, float)) or nts > now_ts:
                    continue
                res = self._fire_item(item, ref, manual=False)
                if item.get("kind") == "once":
                    item["enabled"] = False
                    item["next_run_ts"] = None
                else:
                    item["next_run_ts"] = _compute_next_run(item, ref)
                dirty = True
                fired.append({"id": item["id"], **res})
            if dirty:
                self._save()
        return fired
