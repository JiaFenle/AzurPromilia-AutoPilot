"""Regression cases for TP handoff, overlapping markers and split tracks."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import time
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.map.geometry import Point
from src.map.patrol_routes import consume_departure
from src.map.tp_arrival import matches
from src.map.wasd_navigation import Context, NavigationError


class FastArrival(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        path = Path(self.tmp) / 'special_kibo_outputs/route_corridors/test'
        path.mkdir(parents=True)
        (path/'r.json').write_text(json.dumps(dict(bbox_world=[0,0,1800,1800], px_per_unit=1)))
        self.corridor_path = path / 'r.png'
        self.corridor_path.write_bytes(cv2.imencode('.png', np.zeros((1800,1800,3),np.uint8))[1].tobytes())
        self.tp = dict(x=900.,y=900.,catalog_kind='teleport',catalog_map_id='test')
        self.route = [dict(point_id='tp', departure_ref=dict(map_id='test',kind='teleport',x=900.,y=900.))]
        self.task = NS(storage_root=Path(self.tmp), _patrol_map_id='test', _patrol_active_route_id='r',
            _wasd_context=Context('test','a','b','run'), _first_report=dict(observations=[],teleport=dict(target=self.tp)),
            _patrol_units=4., _patrol_minimap_radius_m=50., _patrol_arrival_heading=187.,
            _diagnostic_screen=Mock(return_value='world'), _patrol_trace=Mock(), log_info=Mock(),
            _patrol_budget=Mock(), _patrol_waypoint_altitude=Mock())

    def locate(self, phase='ground', sigma=6., skew=0.):
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask
        stamp = time.perf_counter()
        self.task._first_fresh_frame = Mock(return_value=(np.zeros((1080,1920,3),np.uint8), stamp))
        fix = NS(position=(1105.6,900.), sigma=sigma, accepted=True, captured_at=stamp+skew)
        with patch('src.autopilot.experimental_localizers.PhaseCorrelateLocalizer.locate',return_value=fix), \
             patch('src.image.flight_pixel_detector.detect_flight_pixels',return_value=NS(status=phase)):
            return SpecialKiboScanTask._patrol_minimap_tp_arrival(self.task,self.tp,Point(900.,900.),240.)

    def test_direct_fix_supplies_current_registration_before_actions(self):
        from src.map.patrol_routes import departure_count
        origin, error = self.locate()
        self.task._first_report['teleport'].update(landing_frame_id=origin.frame_id,arrival_visual_verified=True)
        self.assertTrue(matches(self.task,origin,error))
        self.assertEqual(departure_count(self.task,self.route,origin,error),1)
        self.task._patrol_waypoint_altitude.assert_not_called()
        with self.assertRaises(NavigationError):
            departure_count(self.task,self.route,replace(origin,frame_id='other'),error)
        self.assertEqual(consume_departure(self.task,self.route,origin,error,Mock()),1)
        self.task._patrol_waypoint_altitude.assert_called_once()

    def test_reject_unknown_phase_stale_or_inaccurate_fix(self):
        for kwargs in (dict(phase='unknown'),dict(skew=-1.),dict(sigma=17.),dict(sigma=-2.)):
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(self.locate(**kwargs))
                self.assertNotIn('minimap_registration',self.task._first_report['teleport'])

    def test_direct_fix_does_not_wrap_across_teleport_marker(self):
        from src.autopilot.experimental_localizers import PhaseCorrelateLocalizer
        from src.autopilot.geometry import MINIMAP_RADIUS_PX, crop_minimap
        from src.autopilot.localizer import QUERY_HALF
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask

        # 每个地图单位对应一个像素，分别跨过横向和纵向的旧 FFT 半周期。
        self.task._patrol_minimap_radius_m = MINIMAP_RADIUS_PX / self.task._patrol_units
        terrain = np.zeros((1800, 1800, 3), np.uint8)
        terrain[700:1100, 700:1100] = np.random.default_rng(53).integers(
            40, 210, (400, 400, 3), dtype=np.uint8)
        self.corridor_path.write_bytes(cv2.imencode('.png', terrain)[1].tobytes())
        shift = cv2.getOptimalDFTSize(2 * QUERY_HALF + 1) // 2 + 2
        frame = np.zeros((1080, 1920, 3), np.uint8)
        minimap = crop_minimap(frame, QUERY_HALF).image
        self.task._first_fresh_frame = lambda: (frame, time.perf_counter())
        self.enterContext(patch('src.image.flight_pixel_detector.detect_flight_pixels',
                                return_value=NS(status='ground')))
        fallback = self.enterContext(patch.object(PhaseCorrelateLocalizer, '_fallback_sift_then_spectral'))
        for dx, dy in ((0, shift), (-shift, 0), (0, -shift), (shift, 0), (8, -5)):
            with self.subTest(dx=dx, dy=dy):
                x, y = 900 + dx, 900 + dy
                minimap[:] = terrain[y-QUERY_HALF:y+QUERY_HALF+1, x-QUERY_HALF:x+QUERY_HALF+1]
                result = SpecialKiboScanTask._patrol_minimap_tp_arrival(
                    self.task, self.tp, Point(900., 900.), 240.)
                fallback.assert_not_called()
                self.assertIsNotNone(result)
                origin, _ = result
                self.assertAlmostEqual(origin.position.x, 900 + dx, delta=1.)
                self.assertAlmostEqual(origin.position.y, 900 - dy, delta=1.)


class AnchorConflict(unittest.TestCase):
    def sample(self):
        from src.map.special_kibo_sightings import SpecialKiboSightings
        from src.image.actual_special_kibo import IconObservation
        site = NS(point_id='here',position=(20.,0.))
        store = SpecialKiboSightings(self.enterContext(TemporaryDirectory()),map_id='test',
                                      units_per_meter=1.,radius_m=50.,require_first_review=True,candidates=[site])
        self.frame = np.zeros((1080,1920,3),np.uint8)
        self.icon = IconObservation((174.5,123.),(159,107,32,32),.99,False,(30.,0.),90.)
        self.kw = dict(pose=(0.,0.),pose_error=1.,pose_verified=True,run_id='run',route_id='r',
                       world_visible=True,persist=False)
        for stamp in (100.,100.3):
            store.observe([self.icon],self.frame,frame_id=str(stamp),timestamp=stamp,**self.kw)
        row = store.records[0]
        row.update(position=[100.,0.],fixed_site_id='far',classification='special_kibo',
                   suspected=False,first_review={'status':'confirmed'},world_buoy_confirmed=True,
                   fixed_site_binding=dict(status='associated',site_id='far',catalog_position=[100.,0.]))
        return store,row

    def test_continuation_and_same_frame_second_icon(self):
        store,row = self.sample()
        self.assertEqual(store.observe([self.icon,self.icon],self.frame,frame_id='new',
                                       timestamp=100.6,**self.kw),['icon_0002'])
        self.assertEqual(row['last_minimap_frame_id'],'new')

    def test_history_uses_supported_anchor_without_mutation(self):
        from viewer.data import coordinate_view
        _,row = self.sample()
        before = json.dumps(row)
        self.assertEqual(coordinate_view(row,1.)['position'],[20.,0.])
        self.assertEqual(before,json.dumps(row))
        row['coordinate_anchor']['player_pose_verified'] = False
        self.assertNotEqual(coordinate_view(row,1.)['position'],[20.,0.])

    def test_anchor_frame_wins_over_drifting_fused_sample(self):
        from viewer.data import coordinate_view
        from src.map.fixed_sites import score_catalog_sites_joint
        _,row = self.sample()
        row['coordinate_anchor']['position'] = [85.,0.]
        self.assertEqual(coordinate_view(row,1.)['position'],[20.,0.])
        out = score_catalog_sites_joint(row,[dict(site_id='far',position=[100.,0.])],units_per_meter=1.)
        self.assertEqual(out['reason'],'conflicts_with_minimap_anchor')

    def test_different_day_and_unsubstantiated_anchor_remain_separate(self):
        from viewer.data import coordinate_view
        _,row = self.sample()
        row.pop('bearing_fix',None)
        row['interior_samples'][-1]['t'] += 86400
        self.assertNotEqual(coordinate_view(row,1.)['position'],[20.,0.])
        row['interior_samples'][-1]['t'] -= 86400
        row['coordinate_anchor']['edge_clamped'] = True
        self.assertNotEqual(coordinate_view(row,1.)['position'],[20.,0.])

    def test_missing_height_never_confirms_far_site_by_slant_range(self):
        from src.map.fixed_sites import score_catalog_sites_joint
        row = dict(source='minimap',classification='special_kibo',world_3d_history=[
            dict(player_pose=[x,0],d_3d_m=100-x,d_horiz_m=100-x,player_z=None) for x in [1,5,10]])
        sites = [dict(site_id='far',position=[100.,0.])]
        self.assertNotEqual(score_catalog_sites_joint(row,sites,units_per_meter=1.)['status'],'associated')
        for sample in row['world_3d_history']:
            sample.update(player_z=30.)
        sites[0]['position'].append(30.)
        self.assertEqual(score_catalog_sites_joint(row,sites,units_per_meter=1.)['status'],'associated')


class EggOverlap(unittest.TestCase):
    def setUp(self):
        from tests.test_first_sighting_review import FirstReviewTests
        self.case = FirstReviewTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.hit = dict(minimap=[(172.,186.)],eggs=[(161.,191.)],world=[(960.,540.)],
                        scores=[.99],overlap=True)

    def test_one_frame_cannot_confirm_overlap(self):
        seq = iter([self.hit]+[dict(self.hit,world=[])]*25)
        self.case.review(lambda *_:next(seq))
        self.assertEqual(self.case.r['first_review']['status'],'other')

    def test_persistent_partial_icon_keeps_two_fresh_proofs(self):
        self.case.review(lambda *_:self.hit)
        proof = self.case.r['first_review']['proof']
        self.assertGreater(proof['frame'],proof['support_frame'])

    def test_unstable_or_unpaired_icons_do_not_confirm(self):
        choices = iter([self.hit,dict(self.hit,minimap=[(181.,186.)])]*15)
        self.case.review(lambda *_:next(choices))
        self.assertEqual(self.case.r['first_review']['status'],'other')

    def test_local_pixels_required_outside_egg(self):
        from src.map.first_sighting_review import _overlap_candidate
        f = self.case.frame
        diag = dict(suspected_specials=[dict(reason='core8_unverified',center=[172.,186.],
                                               confidence=.98, margin=.92)])
        self.assertIsNone(_overlap_candidate(f,diag,self.hit['eggs']))
        cv2.circle(f,(172,186),5,(240,145,168),-1)
        self.assertIsNone(_overlap_candidate(f,diag,self.hit['eggs']))
        cv2.rectangle(f,(170,196),(177,199),(0,165,230),-1)
        self.assertIsNotNone(_overlap_candidate(f,diag,self.hit['eggs']))
        self.assertIsNone(_overlap_candidate(f,diag,[(172.,186.)]))
        diag['suspected_specials'][0]['confidence'] = .75
        self.assertIsNone(_overlap_candidate(f,diag,self.hit['eggs']))

    def test_overlap_second_angle_once_then_restore(self):
        from contextlib import contextmanager
        from src.map.first_sighting_review import review_stationary
        calls = []
        @contextmanager
        def turn(task, nav, direction, *, clock):
            calls.append(direction)
            try:
                yield dict(mode='aim',target_deg=direction)
            finally:
                calls.append('restored')
        # 两个图标位置不稳定，试一次第二视角，绝不能单凭转镜确认。
        choices = iter([self.hit,dict(self.hit,minimap=[(181.,186.)])]*15)
        with patch('src.map.first_sighting_review._centers',side_effect=lambda *_:next(choices)), \
             patch('src.map.review_motion.face_target',turn):
            review_stationary(self.case.task,self.case.journal,clock=self.case.clock,
                              camera=dict(mode='aim',target_deg=30.),nav=Mock())
        self.assertEqual(calls,[38.,'restored'])
        self.assertEqual(self.case.r['first_review']['status'],'other')


class DepartureBatch(unittest.TestCase):
    def test_rejected_departure_never_takes_off_or_ends_whole_batch(self):
        from tests.test_patrol_route_retry import RouteRetryTests, DONE, LIMIT
        case = RouteRetryTests()
        self.addCleanup(case.doCleanups)
        routes = [case._make_route(n,n) for n in 'AB']
        routes[0].waypoints[0]['departure_ref'] = dict(map_id='alpha',kind='teleport',x=0.,y=0.)
        task = case.task = case._build_batch_task(routes)
        case.calls = []
        task.config['航线失败处理'] = ''
        task.config[LIMIT] = 1
        with patch('src.tasks.onetime.special_kibo_scan_task.departure_count',
                   side_effect=NavigationError('传送出发点身份或本次实测落点未确认')):
            report = case.exercise([DONE])
        self.assertEqual(case.calls,['A','A','B'])
        self.assertEqual(task._patrol_takeoff.call_count,1)
        self.assertEqual(task._patrol_follow_route.call_count,1)
        self.assertEqual(report['skipped_routes'][0]['route_id'],'A')
