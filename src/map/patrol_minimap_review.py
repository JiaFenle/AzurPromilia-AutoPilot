"""巡航原始小地图的按里程采样及离线逐图复检。"""
from datetime import datetime
import json
import math
import re
import threading
import time
from pathlib import Path
from queue import Full, Queue

import numpy as np

from src.core.file_util import atomic_write_json
from src.image.detection_assets import read_image, write_image
from src.image.minimap_special_icon import detect_egg_minimap, minimap_icon_geometry


class PatrolMinimapReview:
    def __init__(self, run_dir, map_id, units_per_meter, interval_m):
        self.directory = Path(run_dir) / 'minimap_review'
        self.map_id = map_id
        self.units = float(units_per_meter)
        self.interval = float(interval_m)
        if not (math.isfinite(self.units) and self.units > 0 and 1 <= self.interval <= 10000):
            raise ValueError('小地图留图间距须为 1～10000 米，地图单位比例须大于零')
        self._lock = threading.Lock()
        self._pending = Queue(maxsize=16)
        self._worker = None
        self._closed = False
        self._stamp = -math.inf
        self._previous = None
        self._route = None
        self._total = self._remainder = 0.
        self._sequence = self._backpressure = 0
        self._write_errors = []

    def reset_segment(self, stamp):
        with self._lock:
            self._previous = None
            self._remainder = 0.
            self._stamp = max(stamp, self._stamp)

    def capture(self, frame, *, pose, stamp, timestamp, route_id, frame_id, verified, pose_error):
        if (pose is None or len(pose) != 2 or not all(map(math.isfinite, pose))
                or frame is None or frame.ndim != 3 or frame.shape[2] < 3 or frame.dtype != np.uint8
                or not math.isfinite(stamp)):
            return
        with self._lock:
            if self._closed or stamp <= self._stamp:
                return
            self._stamp = stamp
            first = self._previous is None or self._route != route_id
            if first:
                self._remainder = 0.
            else:
                step = math.dist(self._previous, pose) / self.units
                self._total += step
                self._remainder += step
            self._previous = tuple(pose)
            self._route = route_id
            if not first and self._remainder < self.interval:
                return
            height, width = frame.shape[:2]
            (cx, cy), _ = minimap_icon_geometry(width, height)
            half = max(1, round(110 * height / 1080))
            x, y = round(cx) - half, round(cy) - half
            x0, y0, x1, y1 = max(0, x), max(0, y), min(width, x+2*half), min(height, y+2*half)
            name = f'minimap_{self._sequence+1:06d}.jpg'
            entry = dict(image=name, map_id=self.map_id, route_id=route_id, frame_id=frame_id,
                         captured_at=timestamp, position=[float(v) for v in pose],
                         pose_verified=bool(verified), pose_error_units=pose_error if pose_error is not None
                         and math.isfinite(pose_error) else None, distance_m=round(self._total, 3),
                         frame_size=[width, height], crop_xywh=[x0, y0, x1-x0, y1-y0])
            if self._worker is None:
                self._worker = threading.Thread(target=self._write, name='minimap-jpg', daemon=True)
                self._worker.start()
            try:
                self._pending.put_nowait((entry, frame[y0:y1, x0:x1].copy()))
            except Full:
                self._backpressure += 1
                if first:
                    self._previous = None
                return
            self._sequence += 1
            self._remainder %= self.interval

    def _write(self):
        while True:
            item = self._pending.get()
            if item is None:
                return
            entry, pixels = item
            path = self.directory / entry['image']
            try:
                temporary = path.with_suffix('.tmp.jpg')
                if not write_image(temporary, pixels):
                    raise OSError(f'无法写入 {path.name}')
                temporary.replace(path)
                with (self.directory / 'frames.jsonl').open('a', encoding='utf-8') as stream:
                    stream.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + '\n')
            except Exception as exc:
                self._write_errors.append(dict(image=path.name, error=str(exc)))

    def finish(self, detector, *, previous=None):
        with self._lock:
            self._closed = True
        if self._worker is not None and self._worker.is_alive():
            self._pending.put(None)
            self._worker.join()
        rows = []
        manifest = self.directory / 'frames.jsonl'
        if manifest.exists():
            with manifest.open(encoding='utf-8') as stream:
                for line_number, line in enumerate(stream, 1):
                    row = dict(line=line_number)
                    try:
                        meta = json.loads(line)
                        if previous is not None:
                            old = previous['frames'][line_number-1]
                            if (meta.get('map_id') != self.map_id or
                                    any(meta.get(k) != old.get(k) for k in
                                        ('image','captured_at','frame_id','route_id','frame_size','crop_xywh','position'))):
                                raise ValueError('原图清单与上次巡航不一致')
                        row.update(meta)
                        row.update(self._inspect(row, detector))
                    except Exception as exc:
                        row['error'] = str(exc)
                    rows.append(row)
        summary = dict(map_id=self.map_id, interval_m=self.interval, units_per_meter=self.units,
                       saved=len(rows), reviewed=sum('error' not in row for row in rows),
                       special_frames=sum(bool(row.get('special')) for row in rows),
                       suspected_frames=sum(bool(row.get('suspected')) for row in rows),
                       egg_frames=sum(bool(row.get('eggs')) for row in rows),
                       write_errors=self._write_errors, queue_full_events=self._backpressure,
                       results='minimap_review/results.json')
        if previous is not None:
            if not rows or len(rows) != previous['saved'] or summary['reviewed'] != len(rows):
                raise ValueError('原图缺失、损坏或识别失败，已保留上次复检结果')
            for key in ('queue_full_events','write_errors'):
                if key in previous:
                    summary[key] = previous[key]
        atomic_write_json(self.directory / 'results.json', dict(**summary, frames=rows))
        return summary

    def resume_sampling(self):
        """补扫续写到原清单，保留序号；只可在上一批写盘、复检结束后恢复。"""
        with self._lock:
            if not self._closed or (self._worker is not None and self._worker.is_alive()):
                raise RuntimeError('小地图复检写入尚未结束')
            self._worker = None
            self._closed = False
            self._previous = None

    def _inspect(self, row, detector):
        name = row['image']
        if not isinstance(name, str) or not re.fullmatch(r'minimap_[0-9]{6}\.(?:jpg|png)', name):
            raise ValueError('无效的小地图原图名称')
        path = self.directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8*1024*1024:
            raise ValueError('复检原图不可读')
        x, y, w, h = row['crop_xywh']
        width, height = row['frame_size']
        if (not all(type(v) is int and 0 <= v <= 8192 for v in (x,y,w,h,width,height))
                or not (0 < w <= width-x and 0 < h <= height-y and width*height <= 34000000)):
            raise ValueError('无效的小地图裁剪尺寸')
        image = read_image(path)
        if image is None or image.shape[:2] != (h, w):
            raise ValueError('原图缺失、损坏或尺寸不符')
        frame = np.zeros((height, width, 3), np.uint8)
        frame[y:y+h, x:x+w] = image[:, :, :3]
        specials = detector.detect(frame, world_visible=True)
        if detector.status.get('state') in ('load_error', 'inference_error'):
            raise RuntimeError(detector.status.get('error') or '识别模型不可用')
        def local(center):
            return [float(center[0]-x), float(center[1]-y)]

        return dict(special=[dict(center=local(s.center), confidence=s.confidence) for s in specials],
                    suspected=[dict(s, center=local(s['center'])) for s in
                               detector.cnn_diagnostics.get('suspected_specials', ())],
                    eggs=[dict(center=local(e[0])) for e in detect_egg_minimap(frame)])


_REVIEW_IMAGE_RE = re.compile(r'^(?:minimap_[0-9]{6}\.(?:jpg|jpeg|png)|minimap_[0-9]{6}\.tmp\.(?:jpg|jpeg|png))$', re.IGNORECASE)


def cleanup_stale_minimap_reviews(runs_root, *, now=None, is_busy=None) -> dict:
    """Delete previous-day minimap_review image files only while no task is active."""
    if callable(is_busy) and is_busy():
        return {'deleted_files': 0, 'deleted_dirs': 0, 'skipped_busy': True}
    base = Path(runs_root)
    if not base.is_dir():
        return {'deleted_files': 0, 'deleted_dirs': 0, 'skipped_busy': False}
    now_ts = float(time.time() if now is None else now)
    today = datetime.fromtimestamp(now_ts).date()
    deleted_files = 0
    deleted_dirs = 0
    try:
        candidates = list(base.iterdir())
    except OSError:
        return {'deleted_files': 0, 'deleted_dirs': 0, 'skipped_busy': False}
    for run_dir in candidates:
        if callable(is_busy) and is_busy():
            return {'deleted_files': deleted_files, 'deleted_dirs': deleted_dirs, 'skipped_busy': True}
        if not run_dir.is_dir():
            continue
        review_dir = run_dir / 'minimap_review'
        if review_dir.is_symlink() or not review_dir.is_dir():
            continue
        try:
            entries = list(review_dir.iterdir())
        except OSError:
            continue
        image_files = [p for p in entries if p.is_file() and not p.is_symlink() and _REVIEW_IMAGE_RE.match(p.name)]
        if not image_files:
            continue
        latest_mtime = 0.0
        for p in entries:
            try:
                mt = p.stat().st_mtime
                if mt > latest_mtime:
                    latest_mtime = mt
            except OSError:
                continue
        if latest_mtime <= 0.0 or datetime.fromtimestamp(latest_mtime).date() >= today:
            continue
        for img in image_files:
            if callable(is_busy) and is_busy():
                return {'deleted_files': deleted_files, 'deleted_dirs': deleted_dirs, 'skipped_busy': True}
            try:
                img.unlink(missing_ok=True)
                deleted_files += 1
            except OSError:
                pass
        try:
            if not any(review_dir.iterdir()):
                review_dir.rmdir()
                deleted_dirs += 1
        except OSError:
            pass
    return {'deleted_files': deleted_files, 'deleted_dirs': deleted_dirs, 'skipped_busy': False}
