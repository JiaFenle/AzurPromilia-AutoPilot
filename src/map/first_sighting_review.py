"""巡航主线程已刹停、后台识别已暂停时，对首批疑似做同帧双标识复检。"""
from contextlib import ExitStack
import math
import time

import cv2
import numpy as np

from src.core.file_util import atomic_write_json
from src.image.detection_assets import write_image
from src.image.minimap_special_icon import detect_egg_minimap, detect_world_marker, world_buoy_matches_kind
from src.map.wasd_navigation import NavigationError


DURATION = 3.0
INTERVAL = .15


# 移动中仅触发疑似，不能作为日常巡航或离线单图的确认信号。
_Y, _X = np.mgrid[-17:18, -17:18]


def _overlap_candidate(frame, diagnostics, eggs):
    """在蛋轮廓外找一块连续的紫色主体及其下方独立的橙金底座。"""
    if not eggs or not isinstance(diagnostics, dict):
        return None
    scale = frame.shape[0] / 1080.
    size = max(1, round(35 * scale))
    found = []
    for item in diagnostics.get('suspected_specials') or ():
        if (not isinstance(item, dict) or item.get('reason') != 'core8_unverified'
                or not isinstance(item.get('confidence'), (int, float)) or not .90 <= item['confidence'] <= 1.
                or not isinstance(item.get('center'), (tuple, list)) or len(item['center']) != 2):
            continue
        center = tuple(item['center'])
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in center):
            continue
        gap = min(math.dist(center, e) for e in eggs) / scale
        if not 8 <= gap <= 21:
            continue
        visible = np.ones(_X.shape, dtype=bool)
        for ex, ey in eggs:
            visible &= (_X + (center[0]-ex)/scale)**2 + (_Y + (center[1]-ey)/scale)**2 > 10**2
        x, y = map(round, center)
        # BGRA 截图也只复制局部，避免切掉整帧 alpha 的开销。
        pad = size // 2 + 2
        if x < pad or y < pad or x+pad >= frame.shape[1] or y+pad >= frame.shape[0]:
            continue
        crop = np.ascontiguousarray(frame[y-pad:y+pad+1, x-pad:x+pad+1, :3])
        patch = cv2.getRectSubPix(crop, (size, size), (center[0]-x+pad, center[1]-y+pad))
        h, s, v = cv2.split(cv2.cvtColor(cv2.resize(patch, (35,35)), cv2.COLOR_BGR2HSV))
        violet = (visible & (_X**2 + _Y**2 <= 9**2) & (h >= 112) & (h <= 155) & (s > 34) & (v >= 155))
        base = visible & (_Y >= 6) & (abs(_X) <= 10) & (h >= 5) & (h <= 35) & (s >= 80) & (v >= 105)
        if violet[14:21,14:21].sum() < 12 or base.sum() < 12:
            continue
        regions = cv2.connectedComponentsWithStats(violet.astype(np.uint8))[2][1:]
        if any(w >= 5 and h >= 6 and area >= 28 for _, _, w, h, area in regions):
            found.append((center, float(item['confidence'])))
    return found[0] if len(found) == 1 else None


def _review_pairs(records, hits, scale, support, frame_no, stamp):
    pairs = _pairs(records, hits, scale)
    if not hits.get('overlap'):
        return pairs
    # 只接纳两个新鲜的同帧双证；复用另一帧的世界标或仅有跟踪均不成立。
    if len(pairs) != 1 or len(hits['world']) != 1:
        return {}
    key, pair = next(iter(pairs.items()))
    old = support.get(key)
    support[key] = dict(pair, frame=frame_no, stamp=stamp)
    if (old and 0 < stamp - old['stamp'] <= .9
            and math.dist(old['minimap'], pair['minimap']) <= 5 * scale
            and math.dist(old['world'], pair['world']) <= 42 * scale):
        return {key: dict(pair, support_frame=old['frame'], method='egg_overlap')}
    return {}


def _centers(frame, detector):
    """只使用这张原始截图的类别证据。历史跟踪、闪光和低分候选都不算。"""
    icons = detector.detect(frame, world_visible=True)
    if detector.status.get('state') in ('load_error', 'inference_error'):
        raise ValueError('小地图识别模型不可用')
    eggs = [tuple(map(float, e[0])) for e in detect_egg_minimap(frame, world_visible=True)]
    scale = frame.shape[0] / 1080.
    is_profile_v1 = (str(getattr(detector, '_effective', '') or '') == 'profile_v1')
    min_conf = .46 if is_profile_v1 else .90
    strong = [i for i in icons if i.confidence >= min_conf and getattr(i, 'mode', None) != 'tracked'
              and not any(math.dist(e, i.center) <= 6*scale for e in eggs)]
    mini = [tuple(map(float, i.center)) for i in strong]
    world = [tuple(map(float, c)) for c, _ in detect_world_marker(frame, world_visible=True)
             if world_buoy_matches_kind(frame, c, 'special')]
    if not mini and len(world) == 1:
        partial = _overlap_candidate(frame, getattr(detector, 'cnn_diagnostics', None), eggs)
        if partial:
            return dict(minimap=[partial[0]], world=world, eggs=eggs, scores=[partial[1]], overlap=True)
    return dict(minimap=mini, world=world, eggs=eggs, scores=[float(i.confidence) for i in strong])


def _pairs(records, hits, scale):
    """同一枚小地图图标或浮标不能给多个候选背书。优先核对原小地图中心。"""
    mini, world = hits['minimap'], hits['world']
    if not mini or not world:
        return {}
    candidates = []
    for r in records:
        if r.get('source') == 'world_marker_fallback':
            center = r.get('buoy_icon_center')
            if center and len(mini) == 1:
                for j, marker in enumerate(world):
                    gap = math.dist(center, marker)
                    if gap <= 100*scale:
                        candidates.append((1, gap, r['id'], 0, j))
        else:
            center = (r.get('icon') or {}).get('center')
            if not center:
                continue
            for i, point in enumerate(mini):
                gap = math.dist(center, point)
                if gap > 16*scale or any(math.dist(center, e) <= gap for e in hits['eggs']):
                    continue
                for j in range(len(world)):
                    candidates.append((0, gap, r['id'], i, j))
    used_mini, used_world, matches = set(), set(), {}
    for _, _, key, i, j in sorted(candidates):
        if key in matches or i in used_mini or j in used_world:
            continue
        used_mini.add(i)
        used_world.add(j)
        matches[key] = dict(minimap=mini[i], world=world[j])
    return matches


def _check_active(task, context='首次疑似复检'):
    if (not task.enabled or task.paused or task.executor.paused or task.executor.exit_event.is_set()
            or task._patrol_interrupted or task._flight._held_keys):
        raise NavigationError(f'{context}中断，巡航已暂停或按键未释放')
    task._first_check_input('capture')


class BrakeUnconfirmed(NavigationError):
    """Keep the current tap's receipt separate from the preceding movement."""
    def __init__(self, context, key, reason, released, receipt=None):
        self.key, self.reason, self.released = key, reason, released
        self.receipt = receipt
        super().__init__(f'{context}未能确认 {key} 键刹停（{reason}）')


def cancel_auto_move(task, *, clock=time, context='首次疑似复检'):
    """松开前序移动键后统一轻点 W 键解除游戏内自动前进/惯性滑行，收到释放回执后才可复检。"""
    flight = task._flight
    key = 'W'
    if flight.release_all() is False:
        raise BrakeUnconfirmed(context, key, '前序按键释放未确认', False)
    clock.sleep(.06)
    _check_active(task, context)
    previous = getattr(flight, 'last_pulse', None)
    try:
        pulse = flight.cardinal_pulse(key, .10, max_wall_seconds=.5, screen_guard=task._patrol_cruise_guard)
    finally:
        released = flight.release_all()
    if not pulse or not pulse.release_confirmed or pulse.interruption_reason or flight._held_keys or released is False:
        # A busy controller can return None without replacing the previous receipt.
        receipt = pulse or getattr(flight, 'last_pulse', None)
        if pulse is None and receipt is previous:
            receipt = None
        confirmed = bool(receipt and receipt.release_confirmed and released is True and not flight._held_keys)
        reason = (getattr(receipt, 'interruption_reason', None) or getattr(flight, 'interruption_reason', None)
                  or ('缺少本次按键回执' if receipt is None else '按键释放未确认'))
        raise BrakeUnconfirmed(context, key, reason, confirmed, receipt)
    return key


def _save_rescan(store, target, frame, center, pose, timestamp, confidence):
    from src.image.actual_special_kibo import IconObservation
    from src.image.minimap_special_icon import minimap_icon_geometry, minimap_icon_edge_clamped
    (cx,cy), _ = minimap_icon_geometry(frame.shape[1], frame.shape[0])
    x, y = center
    offset = (x-cx,y-cy)
    detected = IconObservation(center, (round(x-16), round(y-16), 32,32), confidence,
        minimap_icon_edge_clamped(offset, scale=frame.shape[0]/1080.), offset,
        math.degrees(math.atan2(offset[0], -offset[1])) % 360)
    store.observe([detected], frame, world_visible=True, confirmed=True, persist=False, rescan=target,
                  pose=pose, pose_verified=pose is not None, pose_error=3*store.units, timestamp=timestamp)
    result = store.records[-1]
    result.update(route_id=target['id'], rescan_source=target['images'])
    return result


def review_stationary(task, journal, *, clock=time, records=None, motion=None, camera=None, nav=None):
    store = journal.sightings
    if records is None:
        with journal._shared_runtime.lock:
            records = [r for r in store.records if r.get('first_review', {}).get('status') == 'pending']
    if not records:
        return
    _check_active(task)
    ids = [r['id'] for r in records]
    task.log_info(f"首次疑似 {', '.join(ids)}，已停下，连续截图复检 3 秒")
    folder = 'rescan' if records[0].get('rescan_target') else 'first_review'
    directory = store.directory / folder / ids[0]
    frames, proof, support = [], {}, {}
    rescan_evidence = None
    buoy_evidence = {}
    started = previous = due = clock.perf_counter()
    deadline = started + DURATION
    with ExitStack() as turns:
        second_angle = None
        while clock.perf_counter() < deadline:
            _check_active(task)
            now = clock.perf_counter()
            if now >= deadline:
                break
            if now < due:
                clock.sleep(min(.05, due-now, deadline-now))
                continue
            if (second_angle is None and not proof and len(records) == 1 and nav is not None
                    and (camera or {}).get('mode') == 'aim' and 1.4 <= now-started <= 2.
                    and sum(bool(f.get('overlap')) for f in frames[-7:]) >= 2):
                # 只在原有三秒内补一次小角度取景，换角前后的浮标不能拼成双证。
                from src.map.review_motion import face_target
                direction = (camera['target_deg'] + 8.) % 360.
                second_angle = turns.enter_context(face_target(task, nav, direction, clock=clock))
                camera['overlap_retry'] = second_angle
                support.clear()
                previous = clock.perf_counter()
                continue
            due = now + INTERVAL
            frame = task.next_frame()
            stamp = task.timestamp_for_frame(frame)
            if not isinstance(stamp, (float, int)) or not previous < stamp <= deadline:
                continue
            previous = task._first_capture(frame, previous)
            if task._diagnostic_screen(frame, force=True) != 'world':
                continue
            entry = dict(image=f'{len(frames)+1:03d}.jpg', elapsed=round(stamp-started, 4))
            frames.append(entry)
            try:
                hits = _centers(frame, journal.detector)
                entry.update(hits)
                matches = _review_pairs(records, hits, frame.shape[0]/1080., support, len(frames), stamp)
                entry['matched'] = list(matches)
                for key, pair in matches.items():
                    proof.setdefault(key, dict(frame=len(frames), frame_size=[frame.shape[1], frame.shape[0]], **pair))
                    if key not in buoy_evidence and pair.get('minimap'):
                        center = pair['minimap']
                        score = (hits['scores'][hits['minimap'].index(center)]
                                 if center in hits.get('minimap', ()) and hits['minimap'].index(center) < len(hits.get('scores', ()))
                                 else 0.6)
                        buoy_evidence[key] = (frame.copy(), center,
                                              clock.time()-(clock.perf_counter()-stamp), float(score))
                    if folder == 'rescan' and rescan_evidence is None:
                        from src.map.review_motion import _position
                        measured = _position(nav, frame, stamp, store.units)
                        center = pair['minimap']
                        rescan_evidence = (frame.copy(), center, measured,
                                           clock.time()-(clock.perf_counter()-stamp), hits['scores'][hits['minimap'].index(center)])
            except (ValueError, RuntimeError, cv2.error) as exc:
                entry['error'] = str(exc)[:200]
            if not write_image(directory / entry['image'], frame, [cv2.IMWRITE_JPEG_QUALITY, 88]):
                entry['image'] = None
    _check_active(task)
    elapsed = round(clock.perf_counter()-started, 3)
    valid = sum('matched' in f for f in frames)
    if valid < 2:
        raise NavigationError('首次疑似复检缺少连续的有效游戏画面，已停止巡航，未作分类')
    saved = sum(bool(f['image']) for f in frames)
    try:
        atomic_write_json(directory / 'frames.json', dict(ids=ids, duration=elapsed, frames=frames,
                                                         motion=motion, camera=camera))
    except OSError as exc:
        task.log_info(f'复检记录写入失败：{exc}')
    if saved < len(frames):
        task.log_info(f'复检截图写入不完整，已保存 {saved}/{len(frames)} 张')
    with journal._shared_runtime.lock:
        for record in records:
            key = record['id']
            match = proof.get(key)
            status = 'confirmed' if match else 'other'
            target = record.get('rescan_target')
            if target:
                target.update(status=status, folder=f'{folder}/{ids[0]}', frames=valid)
                if not match or rescan_evidence is None:
                    target['status'] = 'other'
                    continue
                record = _save_rescan(store, target, *rescan_evidence)
                record['first_review'] = dict(trigger='rescan')
                target['record_id'] = record['id']
            record['first_review'].update(status=status, duration=elapsed, frames=valid, saved=saved,
                                          folder=f'{folder}/{ids[0]}', proof=match, camera=camera,
                                          brake_retries=(motion or {}).get('brake_retries', 0),
                                          position=(motion or {}).get('position'))
            record.update(suspected=False, classification='special_kibo' if match else 'background',
                          world_buoy_confirmed=bool(match))
            record.pop('suspected_reason', None)
            if match:
                if (record.get('source') == 'world_marker_fallback'
                        and key in buoy_evidence
                        and not record.get('candidate_spawns')
                        and hasattr(store, 'backfill_review_minimap')):
                    ev_frame, ev_center, ev_ts, ev_score = buoy_evidence[key]
                    ev_pose = (motion or {}).get('position') or record.get('player_pose')
                    store.backfill_review_minimap(
                        record, ev_frame, ev_center,
                        pose=ev_pose, timestamp=ev_ts,
                        capture_timestamp=clock.perf_counter(),
                        confidence=ev_score,
                    )
                if record['id'] not in journal._unnotified_ids:
                    journal._unnotified_ids.append(record['id'])
                record['world_marker_confirmed_at'] = clock.time() - elapsed + frames[match['frame']-1]['elapsed']
        store.review_requested = any(r.get('first_review', {}).get('status') == 'pending' for r in store.records)
        journal._publish_live_snapshot()
    for key in ids:
        label = '同帧双标识，确认特殊奇波' if key in proof else '未同时检出双标识，归为其他'
        task.log_info(f'首次复检 [{key}] {valid} 帧，{label}')
