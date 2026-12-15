"""回归测试：同帧多 3D 浮标（特殊奇波 / 奇波蛋）互斥分配与防区域合并误吞（Issue #28）。"""
from __future__ import annotations

from collections import OrderedDict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import types
import unittest

from src.map.discovery_journal import DiscoveryJournal
from src.perception.world_range import WorldRangeReading, WorldRangeResult
from viewer.data import ViewerData, _merge_nearby_regional_groups, kibo_cycle_start


class _DummySightings:
    def __init__(self, records):
        self.records = records
        self.directory = None


class _DummyClock:
    def __init__(self, t: float):
        self._t = t

    def time(self) -> float:
        return self._t

    def perf_counter(self) -> float:
        return self._t


def _make_journal(now_ts: float = 1700000000.0) -> DiscoveryJournal:
    j = object.__new__(DiscoveryJournal)
    j._shared_runtime = types.SimpleNamespace(
        lock=threading.RLock(), source_lock=threading.Lock(),
        sources={
            now_ts: {
                'frame_id': 24703,
                'icon_epoch': 1,
                'run_id': 'run-issue28',
                'route_id': 'route-felis',
                'map_id': 'felis',
                'valid': True,
            }
        },
        fixes={now_ts: {'position': [-490.0, 995.0]}},
        range_results=OrderedDict(),
        binder=None,
    )
    j._binding_source_valid = lambda src: True
    j._publish_live_snapshot = lambda: None
    j._log = lambda *a, **kw: None
    j._clock = _DummyClock(now_ts)
    j.map_id = 'felis'
    j.units = 3.2768
    j.report = {}
    j.egg_path = None
    j._egg_dirty = False
    j._egg_pending_evidence = []
    j._spawn_points_3d = ()
    j.fixed_catalog = {}
    j.eggs = []
    j.sightings = _DummySightings([])
    return j


def test_same_frame_dual_special_buoys_keep_two_records():
    now_ts = 1700000000.0
    j = _make_journal(now_ts)
    j.sightings.records.append({
        'id': 'icon_0002',
        'run_id': 'run-issue28',
        'route_id': 'route-felis',
        'map_id': 'felis',
        'first_seen': now_ts - 1.0,
        'last_seen': now_ts - 0.2,
        'capture_timestamp': now_ts - 0.2,
        'frame_id': 24700,
        'observations': 5,
        'edge_clamped': False,
        'bearing_track': [{'t': now_ts - 0.2, 'apparent_m': 44.0, 'edge_clamped': False}],
    })
    readings = [
        types.SimpleNamespace(category='special', icon_center=(426.5, 721.2), text_box=(410, 740, 32, 16), text='80m', distance_m=80, confidence=0.92),
        types.SimpleNamespace(category='special', icon_center=(692.3, 854.1), text_box=(676, 872, 32, 16), text='46m', distance_m=46, confidence=0.95),
    ]
    res = types.SimpleNamespace(
        captured_at=now_ts, frame_id=24703, epoch=1,
        context=('run-issue28', 'route-felis', 'felis'),
        status='ok', icon_counts={'special': 2, 'egg': 0}, readings=readings,
    )
    j.accept_world_range(res)
    assert len(j.sightings.records) == 2
    r0, r1 = j.sightings.records
    assert r0['id'] == 'icon_0002' and r0['ocr_distance_m'] == 46
    assert r1['id'].startswith('world_sp_') and r1['ocr_distance_m'] == 80
    assert 24703 in r0['co_frame_buoy_ids'] and 24703 in r1['co_frame_buoy_ids']


def test_same_frame_dual_egg_buoys_keep_two_records():
    now_ts = 1700000000.0
    j = _make_journal(now_ts)
    j.eggs.append({
        'id': 'egg_0001',
        'run_id': 'run-issue28',
        'map_id': 'felis',
        'first_seen': now_ts - 1.0,
        'last_seen': now_ts - 0.2,
        'capture_timestamp': now_ts - 0.2,
        'frame_id': 24700,
        'observations': 3,
        'edge_clamped': False,
        'bearing_track': [{'t': now_ts - 0.2, 'apparent_m': 40.0, 'edge_clamped': False}],
    })
    # dev 仅保留小地图已发现的蛋。两个独立观测都要保留同帧互斥键。
    j.eggs.append(dict(j.eggs[0], id='egg_0002', edge_clamped=True,
                       bearing_track=[dict(t=now_ts-.2, apparent_m=60., edge_clamped=True)]))
    readings = [
        types.SimpleNamespace(category='egg', icon_center=(320.0, 500.0), text_box=(305, 520, 30, 14), text='75m', distance_m=75, confidence=0.91),
        types.SimpleNamespace(category='egg', icon_center=(710.0, 620.0), text_box=(695, 640, 30, 14), text='42m', distance_m=42, confidence=0.94),
    ]
    res = types.SimpleNamespace(
        captured_at=now_ts, frame_id=24703, epoch=1,
        context=('run-issue28', 'route-felis', 'felis'),
        status='ok', icon_counts={'special': 0, 'egg': 2}, readings=readings,
    )
    j.accept_world_range(res)
    assert {e['id'] for e in j.eggs} == {'egg_0001', 'egg_0002'}
    assert all(24703 in e['co_frame_buoy_ids'] for e in j.eggs)
    assert all(not e.get('world_3d_history') for e in j.eggs)


def test_co_frame_dual_buoys_not_collapsed_by_regional_merge():
    now_ts = 1700000000.0
    g1 = {
        'map_id': 'felis', 'cycle_start': 100, 'spans_refresh': False,
        'units_per_meter': 3.2768, 'position': [-552.1, 1135.5], 'position_allowed': True,
        'suspected': False, 'observations': 10, 'last_seen': now_ts,
        '_co_frame_buoy_keys': [('run-issue28', '24703')],
    }
    g2 = {
        'map_id': 'felis', 'cycle_start': 100, 'spans_refresh': False,
        'units_per_meter': 3.2768, 'position': [-520.0, 1135.5], 'position_allowed': True,
        'suspected': True, 'observations': 1, 'last_seen': now_ts,
        '_co_frame_buoy_keys': [('run-issue28', '24703')],
    }
    merged = _merge_nearby_regional_groups([g1, g2], persistent=False, radius_m=38.0)
    assert len(merged) == 2


class WorldFallbackTests(unittest.TestCase):
    def setUp(self):
        self.journal = _make_journal(500.)
        self.wall = 1_800_000_000.

    def observe(self, category, offset=0., frame=24703, route='route-felis'):
        stamp = 500. + offset
        state = self.journal._shared_runtime
        state.sources[stamp] = dict(state.sources[500.], frame_id=frame, route_id=route)
        self.journal._clock = types.SimpleNamespace(time=lambda: self.wall + offset + .25,
                                                   perf_counter=lambda: stamp + .25)
        readings = tuple(WorldRangeReading(category, center, (400, 740, 32, 16), f'{distance}m', distance, .95)
                         for center, distance in [((426.5, 721.2), 80), ((692.3, 854.1), 46)])
        self.journal.accept_world_range(WorldRangeResult(
            frame, stamp, ('run-issue28', route, 'felis'), 1, readings, 'ok', {category: 2}))

    def test_dual_fallback_survives_archive_and_viewer_without_player_pins(self):
        self.observe('special')
        self.observe('special', 1., 24704)
        rows = self.journal.sightings.records
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual((row['first_seen'], row['last_seen']), (self.wall, self.wall + 1))
            self.assertEqual(row['capture_timestamp'], 501.)
            self.assertEqual(row['world_3d_range_probe']['frame_id'], row['frame_id'])
            self.assertTrue(row['suspected'])
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / 'checkpoints/short_full_patrol/run-issue28/special_icons/sightings.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(map_id='felis', units_per_meter=3.2768, sightings=rows)), 'utf-8')
            viewer = ViewerData(root, create_baseline=False)
            viewer.maps['felis'] = types.SimpleNamespace(name='felis')
            viewer._map_names['felis'] = ('felis',)
            result = viewer.all_sightings('felis')
        self.assertEqual((result['unlocated_count'], result['located_count']), (2, 0))
        self.assertEqual({group['ocr_distance_m'] for group in result['groups']}, {46, 80})
        for group in result['groups']:
            self.assertEqual(group['cycle_start'], kibo_cycle_start(self.wall))
            self.assertIsNone(group['estimated_position'])
            self.assertIsNone(group['estimated_player_pose'])
            self.assertIsNone(group['player_pose'])
        self.assertTrue(all(item['raw_record']['player_pose'] for item in result['sightings']))

    def test_egg_fallback_replay_stays_unconfirmed(self):
        from src.map.special_kibo_sightings import egg_category_confirmed
        self.observe('egg')
        self.observe('egg')
        self.observe('egg', 1., 24704)
        self.assertEqual(self.journal.eggs, [])
        # 已有历史档案也不能由重复读数变成已确认的蛋。
        self.assertFalse(egg_category_confirmed(dict(source='world_marker_fallback',
                                                   observations=2, ocr_distance_m=80)))

    def test_pending_dual_review_is_requested_once_per_distinct_world_marker(self):
        requests = []
        def request(row):
            row['first_review'] = dict(status='pending')
            requests.append(row['id'])
        self.journal.sightings.require_first_review = True
        self.journal.sightings.request_first_review = request
        self.observe('special')
        self.observe('special', 1., 24704)
        rows = self.journal.sightings.records
        self.assertEqual(requests, ['world_sp_0001','world_sp_0002'])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row['first_review']['status'] == 'pending' for row in rows))
        self.assertTrue(all(row['observations'] == 2 for row in rows))

    def test_fallback_does_not_cross_route_or_refresh(self):
        self.wall = kibo_cycle_start(self.wall) - .5
        self.observe('special')
        self.observe('special', 1., 24704)
        self.observe('special', 2., 24705, route='next')
        self.assertEqual(len(self.journal.sightings.records), 6)

    def test_region_merge_retains_conflicts_from_absorbed_members(self):
        base = dict(map_id='felis', cycle_start=100, spans_refresh=False, units_per_meter=3.2768,
                    position=[0, 10], position_allowed=True, suspected=False, last_seen=self.wall)
        pair = dict(base, _co_frame_buoy_keys=[('run-issue28', '24703')])
        groups = [dict(base, observations=10), dict(pair, observations=5), dict(pair, observations=2)]
        self.assertEqual(len(_merge_nearby_regional_groups(groups)), 2)
