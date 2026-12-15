"""从本地巡航报告生成一次性重试队列，绝不写回航线勾选。"""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path


def today_results(root, day):
    completed, failed = set(), set()
    for path in (Path(root) / 'checkpoints' / 'short_full_patrol').glob('*/summary.json'):
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime)
            if modified.date() < day:
                continue
            report = json.loads(path.read_bytes())
            if not isinstance(report, dict):
                continue
            end = report.get('finished_at')
            when = datetime.fromisoformat(end).astimezone() if end else modified
            if when.date() != day:
                continue
            mid = report.get('map_id')
            source = report.get('route_source') or {}
            if not isinstance(mid, str) or not isinstance(source, dict) or source.get('kind') not in ('full_map', 'recovery'):
                continue
            for field in ('routes_completed', 'routes_failed', 'skipped_routes', 'autopilot_routes'):
                for row in report.get(field) or ():
                    rid = row.get('route_id') if isinstance(row, dict) else None
                    if not isinstance(rid, str) or not rid:
                        continue
                    if row.get('status') == 'complete' or (field == 'routes_completed' and not row.get('status')):
                        completed.add((mid, rid))
                    elif field != 'autopilot_routes' or row.get('status') not in (None, 'running', 'preparing'):
                        failed.add((mid, rid))
        except (OSError, ValueError, TypeError, OverflowError):
            # 不将无法核对的当天结果解释为整张地图从未执行。
            raise ValueError(f'无法核对巡航记录 {path.parent.name}，请检查 summary.json') from None
    return completed, failed - completed


def build_today_plan(root, current_mid, selected, maps, load_routes, *, day=None):
    day = day or datetime.now().date()
    completed, failed = today_results(root, day)
    rows = []
    for mid in dict.fromkeys([current_mid, *selected, *sorted({m for m, _ in failed})]):
        checked = selected.get(mid, [])
        if mid not in maps or (not checked and not any(m == mid for m, _ in failed)):
            continue
        library = {row['id']: row for row in load_routes(mid)}
        candidates = dict.fromkeys([*checked, *(rid for rid in library if (mid, rid) in failed)])
        for rid in candidates:
            route = library.get(rid)
            if (mid, rid) in completed or not route:
                continue
            if route.get('farm_profile') is not None or route.get('route_kind') == 'farm' or route.get('recorded_path'):
                continue
            rows.append(dict(map_id=mid, map_name=maps[mid].name, id=rid, name=route.get('name') or rid,
                             failed=(mid, rid) in failed, selected=rid in checked))
    body = dict(day=day.isoformat(), routes=rows)
    token = sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    # 圆点只反映当前地图的实绩，不从重试队列反推完成情况，也不参与启动校验。
    status = {rid: 'complete' for mid, rid in completed if mid == current_mid}
    status.update({rid: 'failed' for mid, rid in failed if mid == current_mid})
    return dict(body, token=token, map_id=current_mid, route_status=status)


def retry_queue(plan):
    if plan['day'] != datetime.now().date().isoformat():
        raise ValueError('日期已变化，请刷新今日重试列表')
    grouped = {}
    for row in plan['routes']:
        grouped.setdefault((row['map_id'], row['map_name']), []).append(row['id'])
    if not grouped:
        raise ValueError('今日没有失败或未执行的勾选航线')
    return [(mid, name, ids) for (mid, name), ids in grouped.items()]
