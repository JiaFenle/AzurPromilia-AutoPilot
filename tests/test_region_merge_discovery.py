"""Tests for 2-layer regional discovery promotion (Layer 1 single-site vote + Layer 2 <=35m merge)."""
from __future__ import annotations

import math
import unittest

from viewer.data import group_sightings


UPM = 3.2768


def _ray_to(px, py, tx, ty):
    brg = math.degrees(math.atan2(tx - px, ty - py)) % 360.0
    return {'pose': [px, py], 'bearing_deg': brg, 't': 1000.0}


def _unlocated(ref, *, rays, map_id='sprout_valley', cycle=1700000000, t=1700000100.0, obs=2, run_id='r1'):
    return {
        'ref': ref,
        'id': ref,
        'run_id': run_id,
        'record_index': 0,
        'map_id': map_id,
        'cycle_start': cycle,
        'spans_refresh': False,
        'first_seen': t,
        'last_seen': t + 3.0,
        'observations': obs,
        'position': None,
        'position_allowed': False,
        'bearing_only': True,
        'discovery_state': 'unlocated',
        'position_source': None,
        'position_provenance': None,
        'coordinate_status': 'bearing_only',
        'estimated_position': None,
        'estimated_position_source': None,
        'estimated_player_pose': rays[0]['pose'] if rays else None,
        'bearing_deg': rays[0]['bearing_deg'] if rays else None,
        'player_pose': rays[0]['pose'] if rays else None,
        'bearing_track': rays,
        'world_3d_history': [],
        'world_3d_range': None,
        'triangulated_position': None,
        'suspected': True,
        'suspected_reason': None,
        'boss_suspect': None,
        'edge_clamped': True,
        'units_per_meter': UPM,
        'uncertainty_units': 10.0,
        'candidates': [],
        'position_timestamp': t,
        'evidence_image': {'status': 'unavailable'},
    }


def _located(ref, pos, *, map_id='sprout_valley', cycle=1700000000, t=1700000100.0, obs=3, suspected=True, run_id='r1'):
    return {
        'ref': ref,
        'id': ref,
        'run_id': run_id,
        'record_index': 0,
        'map_id': map_id,
        'cycle_start': cycle,
        'spans_refresh': False,
        'first_seen': t,
        'last_seen': t + 4.0,
        'observations': obs,
        'position': None if suspected else list(pos),
        'position_allowed': not suspected,
        'bearing_only': suspected,
        'discovery_state': 'unlocated' if suspected else 'located',
        'position_source': None if suspected else 'minimap_triangulation',
        'position_provenance': None,
        'coordinate_status': 'rough_estimate' if suspected else 'minimap_triangulation',
        'estimated_position': list(pos),
        'estimated_position_source': 'rough_estimate',
        'estimated_player_pose': [pos[0] - 50.0, pos[1] - 50.0],
        'bearing_deg': 45.0,
        'player_pose': [pos[0] - 50.0, pos[1] - 50.0],
        'bearing_track': [
            {'pose': [pos[0] - 50.0, pos[1] - 50.0], 'bearing_deg': 45.0, 't': t},
            {'pose': [pos[0] - 30.0, pos[1] - 60.0], 'bearing_deg': 26.6, 't': t + 1.0},
        ],
        'world_3d_history': [],
        'world_3d_range': None,
        'triangulated_position': None,
        'suspected': suspected,
        'suspected_reason': 'ray_vote_low_consensus' if suspected else None,
        'boss_suspect': None,
        'edge_clamped': True,
        'units_per_meter': UPM,
        'uncertainty_units': 10.0,
        'candidates': [],
        'position_timestamp': t,
        'evidence_image': {'status': 'unavailable'},
    }


class RegionMergeDiscoveryTests(unittest.TestCase):
    def test_single_clean_site_stays_normal_point_not_region(self):
        s1 = {'site_id': 'site_a', 'position': [0.0, 0.0]}
        s2 = {'site_id': 'site_b', 'position': [40.0 * UPM, 0.0]}
        r_a = _unlocated('u1', rays=[
            _ray_to(-80.0 * UPM, -60.0 * UPM, 0.0, 0.0),
            _ray_to(10.0 * UPM, -90.0 * UPM, 0.0, 0.0),
            _ray_to(-40.0 * UPM, 80.0 * UPM, 0.0, 0.0),
            _ray_to(60.0 * UPM, 70.0 * UPM, 0.0, 0.0),
        ], obs=4)
        groups = group_sightings([r_a], spawn_sites=[s1, s2])
        self.assertEqual(len(groups), 1)
        self.assertFalse(groups[0].get('region_merged'))
        self.assertFalse(groups[0].get('suspected'))

    def test_two_close_points_within_35m_promote_to_single_region(self):
        g1 = _located('s1', [100.0, 100.0], obs=2, suspected=True, run_id='r1')
        g2 = _located('s2', [100.0 + 25.0 * UPM, 100.0], obs=2, suspected=True, run_id='r2')
        groups = group_sightings([g1, g2], spawn_sites=[])
        self.assertEqual(len(groups), 1)
        g = groups[0]
        self.assertTrue(g.get('region_merged'))
        self.assertFalse(g.get('suspected'))
        self.assertEqual(g.get('observations'), 4)
        self.assertIsNotNone(g.get('position'))

    def test_two_points_45m_apart_stay_separate_under_35m_radius(self):
        g1 = _located('s1', [0.0, 0.0], obs=3, suspected=False, run_id='r1')
        g2 = _located('s2', [45.0 * UPM, 0.0], obs=3, suspected=False, run_id='r2')
        groups = group_sightings([g1, g2], spawn_sites=[])
        self.assertEqual(len(groups), 2)
        self.assertFalse(any(g.get('region_merged') for g in groups))

    def test_adjacent_eggs_within_35m_do_not_merge_into_regional_egg(self):
        e1 = _located('e1', [200.0, 200.0], obs=2, suspected=True, run_id='r1', cycle=1700000000)
        e2 = _located('e2', [200.0 + 25.0 * UPM, 200.0], obs=2, suspected=True, run_id='r2', cycle=1700010000)
        groups = group_sightings([e1, e2], persistent=True, spawn_sites=[])
        self.assertEqual(len(groups), 2)
        self.assertFalse(any(g.get('region_merged') for g in groups))

    def test_same_site_confirmed_and_suspected_egg_merge_and_sum_observations(self):
        site = {'site_id': 'promilia:100:egg:150137', 'position': [-393.4, 2380.5]}
        confirmed = _located('egg_confirmed', [-393.4, 2380.5], obs=27, suspected=False, run_id='r1', cycle=1797192000)
        confirmed.update(fixed_site_id=site['site_id'], fixed_site_label='egg', position_source='fixed_site_catalog')
        # 昨日同站点已确认记录，不应干扰今日未定位记录归并
        yesterday = _located('egg_yesterday', [-393.4, 2380.5], obs=32, suspected=False, run_id='r0', cycle=1797105600)
        yesterday.update(fixed_site_id=site['site_id'], fixed_site_label='egg', position_source='fixed_site_catalog')
        # 今日未定位记录（低共识多射线投票落到同一 site_id）
        suspected = _unlocated(
            'egg_suspected',
            rays=[_ray_to(-393.4 - 60.0 * UPM, 2380.5, -393.4, 2380.5)],
            obs=6,
            run_id='r1',
            cycle=1797192000,
        )
        suspected['raw_record'] = {}
        # 人为让其单帧主方位略偏，从而进入多射线投票阶段再落回同一站点
        suspected['bearing_deg'] = 0.0
        groups = group_sightings([yesterday, confirmed, suspected], persistent=True, spawn_sites=[site])
        self.assertEqual(len(groups), 2)
        today_groups = [g for g in groups if g['cycle_start'] == 1797192000]
        self.assertEqual(len(today_groups), 1)
        g = today_groups[0]
        self.assertFalse(g.get('suspected'))
        self.assertFalse(g.get('region_merged'))
        self.assertEqual(g.get('fixed_site_id'), site['site_id'])
        self.assertEqual(g.get('observations'), 33)

    def test_same_site_confirmed_and_suspected_special_merge_without_false_region(self):
        site = {'site_id': 'spawn:worldmap_100:6101574', 'position': [1404.9, -1320.9]}
        confirmed = _located('sp_confirmed', [1404.9, -1320.9], obs=18, suspected=False, run_id='r1', cycle=1797192000)
        confirmed.update(fixed_site_id=site['site_id'], fixed_site_label='special', position_source='fixed_site_catalog')
        suspected = _unlocated(
            'sp_suspected',
            rays=[_ray_to(1404.9 - 50.0 * UPM, -1320.9, 1404.9, -1320.9)],
            obs=5,
            run_id='r2',
            cycle=1797192000,
        )
        suspected['bearing_deg'] = 0.0
        groups = group_sightings([confirmed, suspected], persistent=False, spawn_sites=[site])
        self.assertEqual(len(groups), 1)
        g = groups[0]
        self.assertFalse(g.get('suspected'))
        self.assertFalse(g.get('region_merged'))
        self.assertEqual(g.get('fixed_site_id'), site['site_id'])
        self.assertEqual(g.get('observations'), 23)


if __name__ == '__main__':
    unittest.main()
