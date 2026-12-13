"""运行数据清单与按预览手动清理。客户端只传分类、筛选条件和一次性确认码。"""
import json
import logging
import os
from pathlib import Path
import re
import secrets
import time

from skibo.resource_setup import safe_path


TITLES = {'corridors': '航线走廊缓存', 'resources': '地图资源缓存',
          'trace': '巡航过程日志', 'logs': '桌面与启动日志', 'debug': '失败及调试截图',
          'reports': '历史报告与记录', 'persistent': '常驻扫描日志与记录',
          'eggs': '奇波蛋证据', 'special': '特殊奇波证据', 'updates': '已下载更新包'}
PROTECTED = {'reports', 'persistent', 'eggs', 'special'}
RUN_ROOT = 'checkpoints/short_full_patrol'
CORRIDORS = 'special_kibo_outputs/route_corridors'
MAPS = ('felis', 'sprout_valley')
RUN_ID = re.compile(r'[a-f0-9]{32}|persistent_scan_(felis|sprout_valley)_\d{8}_\d{6}')


def _identity(path):
    info = path.stat(follow_symlinks=False)
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino


def _files(root, relative):
    try:
        start = safe_path(root, relative)
    except (OSError, ValueError):
        return
    for directory, folders, names in os.walk(start, followlinks=False):
        base = Path(directory)
        folders[:] = [name for name in folders if not (base / name).is_symlink()
                      and not (base / name).is_junction()]
        for name in names:
            path = base / name
            if not path.is_symlink() and path.is_file():
                yield path


def _run_info(root, run):
    try:
        path = safe_path(root, f'{RUN_ROOT}/{run}/summary.json')
        if path.stat().st_size > 32 * 1024 * 1024:
            return '', False
        metadata = json.loads(path.read_bytes())
        if isinstance(metadata, dict) and metadata.get('map_id') in MAPS:
            return metadata['map_id'], metadata.get('finalized') is True
    except (OSError, ValueError, RecursionError):
        pass
    return '', False


def _stale_resource(root, path, referenced):
    relative = path.relative_to(root / 'resource_setup').as_posix()
    if re.fullmatch(r'objects/[a-f0-9]{64}\.webp', relative):
        return bool(referenced) and path.stem not in referenced
    match = re.fullmatch(r'display_generations/([a-f0-9]{24})/([a-f0-9]{32})/(?:meta\.json|[0-4]/\d+_\d+\.jpg)', relative)
    if not match:
        return False
    try:
        base = f'resource_setup/display_generations/{match[1]}'
        pointer = safe_path(root, f'{base}/active.json')
        if pointer.stat().st_size > 4096:
            return False
        active = json.loads(pointer.read_bytes())['generation']
        if not re.fullmatch('[a-f0-9]{32}', active) or active == match[2]:
            return False
        metadata = safe_path(root, f'{base}/{active}/meta.json')
        return (metadata.stat().st_size <= 1024 * 1024 and json.loads(metadata.read_bytes())['complete'] is True
                and path.stat().st_mtime_ns < pointer.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False


def _run_category(parts, persistent):
    if parts[0] == 'egg_evidence':
        return 'eggs'
    if parts[0] == 'special_icons':
        return 'special'
    if persistent:
        return 'persistent'
    name = parts[-1]
    if parts[0] == 'autopilot' and name == 'trace.jsonl':
        return 'trace'
    if name.lower().endswith(('.jpg', '.png', '.jpeg')) and (
            (len(parts) == 2 and parts[0] in ('failure_debug', 'super_diag', 'heading_rejections', 'failure_evidence'))
            or (len(parts) == 3 and parts[0] == 'failure_debug' and re.fullmatch('[a-f0-9]{32}', parts[1])
                and re.fullmatch(r'latest_(capture|world|heading_rejection)\.(jpg|png)', name))
            or (parts[0] == 'autopilot' and re.fullmatch(r'roi_\d+\.jpg', name))
            or (len(parts) == 1 and name.startswith(('flight_', 'autopilot_anchor_', 'teleport_', 'stability_timeout_')))):
        return 'debug'
    return 'reports'


def _inventory(root, referenced, current_run, current_update):
    active_logs = {Path(handler.baseFilename) for handler in logging.getLogger().handlers
                   if hasattr(handler, 'baseFilename')}
    for path in _files(root, 'logs'):
        if (path.parent == root / 'logs' and
                re.fullmatch(r'desktop-\d{8}-\d{6}-[a-f0-9]{32}\.log|startup-\d+-\d+\.jsonl', path.name)):
            yield path, 'logs', path not in active_logs and not path.name.endswith(f'-{os.getpid()}.jsonl'), '', ''
    for path in _files(root, 'downloads'):
        if path.parent == root / 'downloads' and re.fullmatch(r'AzurPromilia-AutoPilot-v?\d+\.\d+\.\d+(?:-\d+)?\.zip', path.name):
            yield path, 'updates', path != current_update, '', ''
    for path in _files(root, CORRIDORS):
        if (path.parent.parent == root / CORRIDORS and path.parent.name in MAPS
                and re.fullmatch(r'[A-Za-z0-9_.-]{1,120}\.(png|json)', path.name)):
            yield path, 'corridors', True, path.parent.name, ''
    for path in _files(root, 'resource_setup'):
        yield path, 'resources', _stale_resource(root, path, referenced), '', ''
    runs = {}
    for path in _files(root, RUN_ROOT):
        run, *parts = path.relative_to(root / RUN_ROOT).parts
        match = RUN_ID.fullmatch(run)
        if not parts or not match:
            continue
        if run not in runs:
            runs[run] = (match[1], False) if match[1] else _run_info(root, run)
        mid, complete = runs[run]
        category = _run_category(parts, match[1])
        yield path, category, complete and run != current_run and category not in PROTECTED, mid, run


class StorageManager:
    def __init__(self, root, referenced):
        self.root = Path(root).resolve()
        self.referenced = referenced
        self.pending = None

    def scan(self, days=0, mid='', run='', *, categories=(), current_run='', current_update=None):
        if days not in (0, 3, 7, 15, 30) or mid not in ('', *MAPS) or (run and not RUN_ID.fullmatch(run)):
            raise ValueError('筛选条件无效')
        groups = {key: dict(title=title, count=0, size=0, available=0, protected=key in PROTECTED)
                  for key, title in TITLES.items()}
        cutoff = time.time_ns() - days * 86400 * 1_000_000_000 if days else None
        runs, choices = {}, {}
        for path, category, allowed, map_id, batch in _inventory(self.root, self.referenced, current_run, current_update):
            if mid and mid != map_id:
                continue
            if batch:
                runs[batch] = map_id
            if run and run != batch:
                continue
            try:
                stamp = _identity(path)
            except OSError:
                continue
            if cutoff is not None and stamp[1] > cutoff:
                continue
            group = groups[category]
            group['size'] += stamp[0]
            group['count'] += 1
            if allowed:
                group['available'] += stamp[0]
                if category in categories:
                    choices[path.relative_to(self.root).as_posix()] = (stamp, category)
        return dict(groups=groups, runs=runs), choices

    def preview(self, categories, days=0, mid='', run='', **session):
        if not categories or set(categories) - (TITLES.keys() - PROTECTED):
            raise ValueError('请选择可清理的分类')
        filters = dict(days=days, mid=mid, run=run, categories=tuple(categories))
        _, choices = self.scan(**filters, **session)
        token = secrets.token_hex(24)
        corridors = any(category == 'corridors' for _, category in choices.values())
        self.pending = token, time.monotonic() + 180, choices, corridors, filters
        return dict(token=token, count=len(choices), size=sum(stamp[0] for stamp, _ in choices.values()),
                    files=list(choices)[:20], corridors=corridors)

    def cleanup(self, token, confirm_corridors=False, **session):
        if not self.pending or token != self.pending[0] or time.monotonic() >= self.pending[1]:
            raise ValueError('清理预览已失效，请重新预览')
        _, _, choices, corridors, filters = self.pending
        self.pending = None
        if corridors and confirm_corridors is not True:
            raise ValueError('航线走廊缓存需要单独确认')
        _, current = self.scan(**filters, **session)
        count = size = 0
        for relative, (stamp, category) in choices.items():
            if current.get(relative) != (stamp, category):
                continue
            try:
                path = safe_path(self.root, relative)
                if _identity(path) != stamp or not path.is_file():
                    continue
                path.unlink()
                size += stamp[0]
                count += 1
            except (OSError, ValueError):
                continue
        return dict(count=count, size=size, skipped=len(choices) - count)
