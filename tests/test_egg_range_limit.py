"""同帧唯一读数是水平距离上界，不是额外的坐标或类别确认。"""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from src.autopilot.localizer import Fix
from src.map.discovery_journal import DiscoveryJournal
from src.map.fixed_sites import associate_egg_site, score_catalog_sites_joint
from src.map.site_binding import SiteBinder
from src.perception.world_range import WorldRangeReading, WorldRangeResult
from tests.test_bearing_catalog import catalog, observe, range_proof, record
from tests.test_fixed_sites import fake_record


def collinear_track():
    return [dict(player_pose=[offset, 0.], bearing_deg=90.) for offset in (-30., -15., 0.)]


class EggRangeLimitTests(unittest.TestCase):
    def setUp(self):
        self.sites = catalog([(167., 0.)])
        binder = SiteBinder(self.sites, map_id='fixture', units_per_meter=1.)
        self.row = record(observe(binder, range_evidence=range_proof(83)))
        self.row['bearing_track'] = collinear_track()

    def score(self, row, distance=167., units=1.):
        return score_catalog_sites_joint(row, catalog([(distance, 0.)])['eggs'],
                                         units_per_meter=units, allow_region_merge=False)

    def test_joint_rays_cannot_restore_excluded_catalog_point(self):
        original = deepcopy(self.row)
        self.assertEqual(self.row['fixed_site_binding']['total_candidates'], 0)
        decision = self.score(self.row)
        self.assertEqual(decision['status'], 'unmatched')
        self.assertEqual(decision['reason'], 'egg_range_conflict')
        self.assertEqual(self.row, original)

    def test_pose_allowance_and_distance_tolerance_are_not_counted_twice(self):
        self.assertEqual(self.score(self.row, 88.1)['status'], 'associated')
        self.assertEqual(self.score(self.row, 88.2)['status'], 'unmatched')
        self.assertEqual(self.score(self.row, 50.)['status'], 'associated')

    def test_non_unit_map_preserves_compatible_site_and_rejects_distant_one(self):
        binder = SiteBinder(self.sites, map_id='fixture', units_per_meter=2.)
        row = record(observe(binder, range_evidence=range_proof(83)))
        row['bearing_track'] = collinear_track()
        self.assertEqual(self.score(row, 166., units=2.)['status'], 'associated')
        self.assertEqual(self.score(row, 334., units=2.)['status'], 'unmatched')

    def test_auxiliary_association_cannot_reintroduce_excluded_site(self):
        row = dict(self.row, **fake_record(offset=(69., 0.)))
        row.update(map_id='fixture', run_id='run', route_id='202', capture_timestamp=10.)
        row['triangulated_position'] = dict(status='fixed', position=[167., 0.])
        unbounded = dict(row, fixed_site_binding=None)
        before = associate_egg_site(unbounded, self.sites, units_per_meter=1., source_fresh=True)
        after = associate_egg_site(row, self.sites, units_per_meter=1., source_fresh=True)
        self.assertEqual(before['status'], 'associated', before)
        self.assertNotEqual(after['status'], 'associated', after)
        self.assertFalse(after['candidates'])

    def test_stale_or_unverified_range_does_not_veto_other_evidence(self):
        for change in [dict(frame_id='f2'), dict(capture_timestamp=11.), dict(route_id='other'),
                       dict(run_id='other'), dict(map_id='other'), dict(fixed_site_binding=None),
                       dict(icon=dict(center=[212., 123.])), dict(classification='special_kibo')]:
            with self.subTest(change=change):
                self.assertEqual(self.score(dict(self.row, **change))['status'], 'associated')
        for field, value in [('confidence', .69), ('text', '12m')]:
            changed = deepcopy(self.row)
            evidence = changed['fixed_site_binding']['range_policy']['range_evidence']
            evidence['proof'][field] = value
            self.assertEqual(self.score(changed)['status'], 'associated')

    def journal_and_result(self):
        clock = SimpleNamespace(perf_counter=lambda: 10.1, time=lambda: 1_800_000_010.1)
        journal = DiscoveryJournal(detector=Mock(), sightings=None, egg_path=None, map_id='fixture',
            units_per_meter=1., radius_m=60., report={}, log=Mock(), ocr=Mock(), show_count=Mock(),
            clock=clock, boss_sites=[], fixed_catalog=self.sites)
        journal.configure_site_binding(True)
        source = dict(frame_id='f1', captured_at=10., run_id='run', route_id='202',
                      map_id='fixture', icon_epoch=journal.shared_icon_epoch)
        journal.register_icon_source(source)
        journal.accept_binding_fix(Fix((0., 0.), 1., 10., accepted=True))
        journal.drain_binding_fixes()
        row = dict(self.row, position=[167., 0.], estimated_world=[167., 0.], fixed_site_id='egg0',
                   fixed_site_binding=dict(status='associated', site_id='egg0', catalog_position=[167., 0.]))
        row['icon']['pixel_offset'] = [69., 0.]
        journal.eggs.append(row)
        reading = WorldRangeReading('egg', (600., 700.), (585., 730., 30., 16.), '83m', 83, .95)
        result = WorldRangeResult('f1', 10., ('run', '202', 'fixture'), journal.shared_icon_epoch,
                                  [reading], 'ok', icon_counts={'egg': 1, 'special': 0})
        return journal, result, row

    def test_ocr_arriving_after_joint_binding_revokes_only_incompatible_site(self):
        journal, result, row = self.journal_and_result()
        row['fixed_site_association'] = dict(status='associated', catalog_position=[167., 0.])
        journal.accept_world_range(result)
        self.assertNotEqual(row['fixed_site_binding'].get('site_id'), 'egg0')
        self.assertIsNone(row.get('fixed_site_id'))
        self.assertIsNone(row.get('fixed_site_association'))
        self.assertNotEqual(row.get('position'), [167., 0.])
        self.assertNotEqual(row.get('estimated_world'), [167., 0.])
        self.assertEqual(len(journal.eggs), 1)

    def test_independent_coordinates_survive_catalog_revocation(self):
        journal, result, row = self.journal_and_result()
        row.update(position=[42., 0.], coordinate_anchor=dict(position=[42., 0.]))
        journal.accept_world_range(result)
        self.assertIsNone(row.get('fixed_site_id'))
        self.assertEqual(row['position'], [42., 0.])
        self.assertEqual(row['coordinate_anchor']['position'], [42., 0.])

    def test_second_egg_awaiting_frame_registration_blocks_unique_pair(self):
        journal, result, row = self.journal_and_result()
        journal.eggs.append(dict(source='minimap', id='pending', capture_timestamp=10.))
        journal.accept_world_range(result)
        self.assertEqual(row['fixed_site_binding']['site_id'], 'egg0')
        self.assertFalse(row.get('world_3d_history'))
        self.assertNotIn('ocr_distance_m', row)

    def test_untrusted_reading_cannot_revoke_catalog_through_recent_match(self):
        from dataclasses import replace
        journal, result, row = self.journal_and_result()
        journal.accept_world_range(replace(result, readings=[replace(result.readings[0], confidence=.4)]))
        self.assertEqual(row['fixed_site_binding']['site_id'], 'egg0')
        self.assertFalse(row.get('world_3d_history'))
        self.assertNotIn('ocr_distance_m', row)
