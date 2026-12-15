"""弗利斯城多视角回放。使用合成时间和独立临时记录。"""
from copy import deepcopy
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import numpy as np

from src.image.actual_special_kibo import IconObservation
from src.map.special_kibo_sightings import SpecialKiboSightings
from viewer.data import group_sightings, sighting_view


U = 3.2768
SITE = (346.1, -558.2)
FIRST = 1_800_000_000.
SCOPE = dict(run_id='run', map_id='felis', route_id='city')


def confirmed():
    return dict(**SCOPE, id='icon_0002', first_seen=FIRST, last_seen=FIRST+8, frame_size=[1920,1080],
                classification='special_kibo', source='minimap', suspected=False, observations=9,
                position=list(SITE), fixed_site_id='catalog:42', world_buoy_confirmed=True,
                first_review=dict(status='confirmed', position=[188.65,-571.94],
                                  proof=dict(minimap=[213.69,113.31], world=[1020.95,887.63])))


def buoy():
    return dict(**SCOPE, id='world_sp_0003', first_seen=FIRST+12.4, last_seen=FIRST+12.4,
                source='world_marker_fallback', classification='special_kibo', suspected=False,
                world_buoy_confirmed=True, observations=1, ocr_distance_m=50, player_pose=[264.2,-448.],
                world_3d_range_probe=dict(icon_counts={'special': 1}),
                first_review=dict(status='confirmed', trigger='world_buoy_only', position=[288.5,-418.5],
                                  proof=dict(minimap=[173.28,180.45], world=[1318.34,825.89])))


def displayed(*rows):
    views = [sighting_view(r, r['run_id'], i, r['map_id'], U) for i,r in enumerate(rows)]
    for r, view in zip(rows, views):
        if r.get('position'):
            view.update(position=r['position'], position_source='fixed_site_catalog', position_allowed=True,
                        fixed_site_id=r['fixed_site_id'], position_timestamp=r['first_seen'])
    return group_sightings(views)


class ConfirmedIdentity(unittest.TestCase):
    def test_world_review_from_another_view_joins_only_supported_anchor(self):
        old, other = confirmed(), buoy()
        before = deepcopy(other)
        groups = displayed(old, other)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]['members']), 2)
        self.assertEqual(list(groups[0]['position']), list(SITE))
        self.assertEqual(other, before)

    def test_no_merge_if_direction_range_route_time_or_multiplicity_conflict(self):
        for key in ('angle','distance','route','run','cycle','missing','two','multiple_sites'):
            a, b = confirmed(), buoy()
            extra = []
            if key == 'angle':
                b['first_review']['proof']['minimap'] = [78., 150.]
            if key == 'distance':
                b['ocr_distance_m'] = 18
            if key == 'route':
                b['route_id'] = 'north'
            if key == 'run':
                b['run_id'] = 'another'
            if key == 'cycle':
                b['first_seen'] = b['last_seen'] = FIRST + 86400
            if key == 'missing':
                b['first_review']['proof'] = None
            if key == 'two':
                b['world_3d_range_probe']['icon_counts']['special'] = 2
            if key == 'multiple_sites':
                extra.append(dict(a, id='other', fixed_site_id='catalog:43', position=[350.,-559.]))
            with self.subTest(key=key):
                self.assertTrue(any(x['position'] is None for x in displayed(a,b,*extra)))

    def store(self, *extra):
        directory = self.enterContext(TemporaryDirectory())
        sites = [NS(point_id=str(i),position=pt) for i,pt in enumerate([SITE,*extra])]
        store = SpecialKiboSightings(Path(directory), map_id='felis', radius_m=60., units_per_meter=U,
                                     require_first_review=True, candidates=sites)
        self.frame = np.zeros((1080,1920,3), np.uint8)
        return store

    @staticmethod
    def icon(offset):
        x,y = offset
        return IconObservation((144.5+x,123+y),(round(128.5+x),round(107+y),32,32),
                               .9999,False,offset,math.degrees(math.atan2(x,-y))%360.)

    def capture(self, store, dt, pose, *offsets, route='city'):
        return store.observe([self.icon(o) for o in offsets], self.frame, world_visible=True,
                             timestamp=FIRST+dt, pose=pose, pose_error=3.,pose_verified=True,
                             frame_id=f'run:{dt}', run_id='run', route_id=route, persist=False)

    def test_repeat_felis_site_after_camera_turns_does_not_stop_again(self):
        store = self.store((288.9,-456.3))
        self.capture(store, 0, (272.023,-443.543), (31.07,50.05))
        old = store.records[0]
        old.update(confirmed(), id='icon_0001')
        store.review_requested = False
        for dt,pose,off in [(28.78,(437.752,-558.346),(-44.31,-10.78)),
                            (37.53,(422.192,-604.551),(-37.37,-33.88))]:
            self.assertEqual(self.capture(store, dt, pose, off), [])
            self.assertFalse(store.review_requested)
        self.assertEqual(len(store.records), 1)
        self.assertEqual(old['first_review'], confirmed()['first_review'])
        self.assertEqual(old['observations'], 11)

    def pending_buoy(self, *, edits=None, anchor_edits=None):
        store = self.store((288.9,-456.3))
        parent = confirmed()
        parent.pop('position')
        parent.pop('fixed_site_id')
        parent.update(id='icon_0001', **(anchor_edits or {}))
        extra = buoy()
        extra.pop('first_review')
        extra.update(suspected=True, suspected_reason='world_buoy_only',
                     classification='world_buoy_fallback', buoy_pose_fresh=True)
        extra.update(edits or {})
        store.records.extend([parent, extra])
        store.request_first_review(extra)
        return store, parent, extra

    def test_one_brake_for_four_felis_triggers(self):
        store, old, extra = self.pending_buoy()
        self.assertTrue(store.defer_first_review())
        self.assertTrue(store.review_requested)  # route end still drains unfinished reviews
        for dt, pose, off in [(12.78,(269.14,-446.94),(35.61,48.26)),
                              (12.96,(272.023,-443.543),(31.07,50.05)),
                              (28.78,(437.752,-558.346),(-44.31,-10.78)),
                              (37.53,(422.192,-604.551),(-37.37,-33.88))]:
            self.assertEqual(self.capture(store, dt, pose, off), [])
            self.assertFalse(store.review_requested)
        self.assertEqual(extra['first_review']['status'], 'linked')
        self.assertEqual(extra['first_review']['duplicate_of'], old['id'])
        self.assertEqual(old['first_review'], confirmed()['first_review'])
        self.assertEqual(len(store.records), 2)

    def test_uncertain_or_new_world_marker_still_brakes(self):
        for edits in [dict(route_id='north'), dict(ocr_distance_m=15), dict(buoy_pose_fresh=False),
                      dict(world_3d_range_probe=dict(icon_counts={'special':2})),
                      dict(co_frame_buoy_ids=['f1']), dict(run_id='x'), dict(first_seen=FIRST+90)]:
            with self.subTest(edits=edits):
                store, _, extra = self.pending_buoy(edits=edits)
                self.assertTrue(store.review_requested)
                self.assertFalse(store.defer_first_review())
                self.assertEqual(extra['first_review']['status'], 'pending')

    def test_grace_expires_and_unrelated_pending_review_preempts_it(self):
        with patch('src.map.special_kibo_sightings.time.monotonic', return_value=10.) as clock:
            store, _, extra = self.pending_buoy()
            self.assertTrue(store.defer_first_review())
            clock.return_value = 11.
            self.assertFalse(store.defer_first_review())
            self.capture(store, 12.96, (272.023,-443.543), (31.07,50.05))
            self.assertTrue(store.review_requested)
            self.assertEqual(extra['first_review']['status'], 'pending')
            store, _, extra = self.pending_buoy()
            self.capture(store, 12.96,(272.023,-443.543),(31.07,50.05),(7.,-5.))
            self.assertFalse(store.defer_first_review())
            self.assertTrue(store.review_requested)
            self.assertEqual(extra['first_review']['status'], 'pending')

    def test_two_minimap_icons_or_a_different_patrol_are_not_suppressed(self):
        for reason in ('route','same_frame','another_site','ambiguous'):
            with self.subTest(reason=reason):
                store = self.store((380.,-558.2) if reason == 'another_site' else (288.9,-456.3))
                self.capture(store,0,(272.023,-443.543),(31.07,50.05))
                store.records[0].update(confirmed(), id='icon_0001')
                store.review_requested = False
                if reason == 'ambiguous':
                    store.candidates.append(('near',(324.,-556.)))
                if reason == 'same_frame':
                    ids = self.capture(store,12.,(272.023,-443.543),(31.07,50.05),(42.,49.))
                elif reason == 'another_site':
                    ids = self.capture(store,12.,(295.,-458.),(36.,43.))
                elif reason == 'ambiguous':
                    ids = self.capture(store,37.53,(422.192,-604.551),(-37.37,-33.88))
                else:
                    ids = self.capture(store,12.,(272.023,-443.543),(31.07,50.05),route='north')
                self.assertEqual(len(ids),1)
                self.assertTrue(store.review_requested)

    def test_nearby_second_candidate_beyond_twelve_meters_prevents_extended_match(self):
        # 当前投影 (335.55, -526.) 离第一个点 10.34 m，离第二个点 12.5 m。
        store = self.store((335.55,-485.))
        self.capture(store,0,(272.023,-443.543),(31.07,50.05))
        store.records[0].update(confirmed(), id='icon_0001')
        store.review_requested = False
        self.assertEqual(len(self.capture(store,37.53,(422.192,-604.551),(-37.37,-33.88))),1)
        self.assertTrue(store.review_requested)

    def test_actual_world_range_channel_links_fresh_fix_only(self):
        from tests.test_dual_buoy_same_frame import _make_journal
        for age in (0., 2.):
            with self.subTest(age=age):
                t = 484327.77
                j = _make_journal(t)
                j._clock.perf_counter = lambda: t
                j._clock._t = FIRST + 12.4
                j._shared_runtime.sources[t].update(SCOPE)
                j._shared_runtime.fixes = {t-age: dict(position=[264.2,-448.])}
                store = j.sightings = self.store()
                store.records.append(confirmed())
                reading = NS(category='special', icon_center=(1300,815), text_box=(1280,829,32,16),
                             text='50m', distance_m=50, confidence=.98)
                j.accept_world_range(NS(captured_at=t, frame_id=24703, epoch=1,
                    context=('run','city','felis'), status='ok', icon_counts={'special':1}, readings=[reading]))
                self.assertEqual(len(store.records), 2)
                self.assertEqual(store.defer_first_review(), age == 0)
                self.capture(store,12.78,(269.14,-446.94),(35.61,48.26))
                self.assertEqual(store.records[1]['first_review']['status'], 'pending' if age else 'linked')
                self.assertEqual(store.review_requested, bool(age))

    def test_never_link_across_four_am_even_within_seconds(self):
        boundary = (FIRST//86400)*86400 - 14400
        a, b = confirmed(), buoy()
        a.update(first_seen=boundary-8, last_seen=boundary-5)
        b.update(first_seen=boundary+1, last_seen=boundary+1)
        self.assertEqual(len(displayed(a,b)),2)

    def test_low_uncertainty_does_not_hide_competing_site(self):
        store = self.store((254.,-558.2))
        self.capture(store,0,(272.023,-443.543),(31.07,50.05))
        store.records[0].update(confirmed(), id='icon_0001')
        store.review_requested = False
        self.assertEqual(len(self.capture(store, 17., (309.42,-558.2), (-1.,0.))),1)
        self.assertTrue(store.review_requested)

    def test_conflicting_or_multiple_prior_confirmations_do_not_skip_review(self):
        for conflict in ('angle', 'parents', 'site', 'unconfirmed'):
            with self.subTest(reason=conflict):
                st = self.store()
                one = confirmed()
                st.records.append(one)
                if conflict == 'angle':
                    one['first_review']['proof']['minimap'] = [80.,133.]
                elif conflict == 'parents':
                    st.records.append(dict(one,id='another'))
                elif conflict == 'site':
                    one['position'] = [-100.,50.]
                else:
                    one['first_review']['status'] = 'other'
                fresh = dict(buoy(),suspected=True, buoy_pose_fresh=True)
                fresh.pop('first_review')
                st.records.append(fresh)
                st.request_first_review(fresh)
                self.assertTrue(st.review_requested)
                self.assertFalse(st.defer_first_review())
