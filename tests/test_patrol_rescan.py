"""Hardware-free patrol tests. The only inputs are generated pixels and stubbed receipts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.map.discovery_journal import DiscoveryJournal
from src.map.first_sighting_review import review_stationary
from src.map.patrol_minimap_review import PatrolMinimapReview
from src.map.patrol_rescan import plan_rescans, target_row
from src.map.review_motion import face_target, review_groups, wait_for_rest
from src.map.special_kibo_sightings import SpecialKiboSightings
from src.map.wasd_navigation import NavigationError
from tests.test_first_sighting_review import Clock
from tests.test_icon_tracking import _frame, _special


class RescanTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clock = Clock()
        self.store = SpecialKiboSightings(self.root/'special_icons', map_id='felis',
                                          units_per_meter=1., require_first_review=True)
        self.journal = DiscoveryJournal(detector=NS(cnn_enabled=True, cnn_diagnostics={}),
            sightings=self.store, egg_path=None, map_id='felis', units_per_meter=1.,
            radius_m=60, report={}, log=Mock(), ocr=None, show_count=Mock(), clock=self.clock, boss_sites=[])
        self.frame = _frame([(110,90),(126,90),(190,100),(160,157)])
        def capture():
            self.clock.sleep(.01)
            return self.frame
        self.flight = NS(_held_keys=set(), direction_held=None, release_all=Mock(),
                         cardinal_pulse=Mock(return_value=NS(release_confirmed=True, interruption_reason=None)))
        self.task = NS(_discoveries=self.journal, _patrol_units=1., _patrol_minimap_radius_m=60.,
            enabled=True, paused=False, _patrol_interrupted=False,
            executor=NS(paused=False, exit_event=NS(is_set=lambda: False)), _flight=self.flight,
            log_info=Mock(), next_frame=capture, timestamp_for_frame=lambda f:self.clock.now,
            _first_capture=lambda f, prev:self.clock.now, _first_check_input=Mock(),
            _diagnostic_screen=lambda f, force: 'world', _patrol_cruise_guard=lambda:True)
        self.nav = NS(est=NS(state=lambda t:NS(camera_yaw=0.,pixels_per_degree=15.),on_mouse=Mock()),
            act=NS(wasd_mode=False,invert=False),_fix_prior=lambda t:((-30.,0.),25.),
            _fix_job=lambda f,t,*a:NS(accepted=True,position=(-30.,0.),captured_at=t,backend='sift',sigma=2.))
        self.world = NS(boundary=((-200,-200),(200,-200),(200,200),(-200,200)), holes=[])
        self.routes = {'original':([dict(x=-60,y=0,point_id='a'),dict(x=10,y=0,point_id='b')],dict(x=-60,y=0))}
        self.frames = [dict(map_id='felis',route_id='original', frame_id=f'run:{i}',image=f'minimap_{i:06d}.png',
            captured_at=self.clock.time()+i*8, position=xy, pose_verified=True, pose_error_units=1.,
            frame_size=[1920,1080],crop_xywh=[34,13,220,220],special=[dict(center=pt,confidence=.999)])
            for i,(xy,pt) in enumerate([([0,80],[110.5,178]),([-30,0],[152.9,110])])]

    def plans(self):
        return plan_rescans(self.frames,self.store,self.routes,self.world,'run',self.clock.time()+10)

    def test_distinct_special_and_egg_keep_their_tracks(self):
        j = self.journal
        j.configure_shared_icon_tracking(True,variant='multitracked')
        j._shared_runtime.context=('run','felis','route',0)
        sp,eg,_=j._arbitrate_special_cnn([_special()], [((126.,90.),90.,28.)], [], [], scale=1.)
        self.assertEqual((len(sp),len(eg)),(1,1))
        for i in range(3):
            s,e,_=j._shared_track(sp,eg,[],self.frame,frame_id=f'run:{i}',captured_at=100.+.2*i,
                                   pose=None,pose_error=1.,verified=False,stamp=self.clock.time()+.2*i)
        self.assertEqual((len(s),len(e)),(1,1))
        self.assertEqual(len({t.track_id for t in j._shared_runtime.tracker._tracks}),2)
        sp,eg,_=j._arbitrate_special_cnn([_special()],[],[((112.,90.),90.,30.)],[],scale=1.)
        self.assertFalse(sp or eg)

    def test_concentric_ring_preserves_egg_but_does_not_create_one(self):
        j=self.journal
        j.detector.cnn_diagnostics={'neutral_candidates':[dict(center=(171.9,186.),shape='golden_ring')]}
        for eggs in ([], [((172.,186.),120.,45.)]):
            _,kept,_=j._arbitrate_special_cnn([], eggs, [], [], scale=1.)
            self.assertEqual(eggs,kept)

    def test_stable_background_and_coordinates(self):
        result=wait_for_rest(self.task,self.nav,clock=self.clock)
        self.assertEqual(result['position'],(-30.,0.))
        self.assertEqual(result['brake_retries'],0)
        self.assertGreaterEqual(result['seconds'],.6)
        self.flight.cardinal_pulse.assert_not_called()

    def test_terrain_drift_retries_once_before_accepting_stationary(self):
        terrain=np.random.default_rng(4).integers(40,185,(161,161,3),dtype=np.uint8)
        def moving():
            self.clock.sleep(.01)
            shift=0 if self.flight.cardinal_pulse.called else round(20*(self.clock.now-100))
            self.frame[43:204,64:225]=np.roll(terrain,shift,axis=1)
            return self.frame
        self.task.next_frame=moving
        result=wait_for_rest(self.task,clock=self.clock)
        self.assertEqual(result['brake_retries'],1)
        self.flight.cardinal_pulse.assert_called_once()
        self.assertGreater(result['samples'][0]['shift_px'],1.3)

    def test_unreliable_terrain_without_position_does_not_pass(self):
        self.frame.fill(0)
        with self.assertRaises(NavigationError):
            wait_for_rest(self.task,clock=self.clock)
        self.flight.cardinal_pulse.assert_not_called()

    def test_camera_uses_shortest_turn_and_restores_on_exception(self):
        with patch('src.map.review_motion.Actuator') as act:
            with self.assertRaisesRegex(ValueError,'sample failure'):
                with face_target(self.task,self.nav,340,clock=self.clock) as m:
                    self.assertEqual(m['pixels'],300)
                    raise ValueError('sample failure')
            self.assertEqual([c.args[0] for c in act.return_value.yaw.call_args_list],[300,-300])
            self.assertEqual(self.nav.est.on_mouse.call_count,2)

    def test_fixed_camera_never_sends_mouse(self):
        self.nav.act.wasd_mode=True
        with patch('src.map.review_motion.Actuator') as act:
            with face_target(self.task,self.nav,180,clock=self.clock) as m:
                self.assertEqual(m['mode'],'original')
            act.assert_not_called()

    def test_facing_groups_separate_opposing_targets(self):
        groups=review_groups([dict(icon=dict(pixel_offset=v)) for v in [(30,0),(32,-1),(-30,0)]])
        self.assertEqual([(round(d),len(g)) for d,g in groups],[(0,2),(180,1)])

    def test_only_two_strong_current_valid_views_form_one_plan(self):
        p,=self.plans()
        self.assertEqual(p['rescan']['position'],[0.,0.])
        self.assertEqual(p['route'][-1]['x'],-30.)
        self.assertTrue(p['route'][-1]['must_reach'])
        self.assertEqual(len(self.routes['original'][0]),2)
        self.assertIsNone(target_row(p['rescan'],(-60.,0.),self.store))
        self.frames[1]['special'][0]['confidence']=.94
        self.assertFalse(self.plans())
        self.frames[1]['special'][0]['confidence']=.99
        self.frames[1]['pose_verified']=False
        self.assertFalse(self.plans())
        self.frames[1]['pose_verified']=True
        self.clock.sleep(86400)
        self.assertFalse(self.plans())

    def test_no_revisit_for_known_target_or_blocked_leg(self):
        self.store.records=[dict(first_review=dict(status='confirmed'),position=(0,0),last_seen=self.clock.time())]
        self.assertFalse(self.plans())
        self.store.records.clear()
        self.world.holes=[[(-50,-3),(-45,-3),(-45,3),(-50,3)]]
        self.assertFalse(self.plans())

    def test_return_requires_dual_proof_and_preserves_old_exclusion(self):
        self.store.records=[dict(id='original',classification='background',first_review=dict(status='other'))]
        plan,=self.plans()
        target=plan['rescan']
        row=target_row(target,(-30.,0.),self.store)
        hits=dict(minimap=[(186.9,123.)],scores=[.998],world=[],eggs=[])
        with patch('src.map.first_sighting_review._centers',return_value=hits):
            review_stationary(self.task,self.journal,clock=self.clock,records=[row],nav=self.nav)
            self.assertEqual(len(self.store.records),1)
            self.assertEqual(target['status'],'other')
            hits['world']=[(960.,545.)]
            review_stationary(self.task,self.journal,clock=self.clock,records=[row],nav=self.nav)
        self.assertEqual(target['status'],'confirmed')
        self.assertEqual(len(self.store.records),2)
        self.assertEqual(self.store.records[0]['classification'],'background')
        self.assertEqual(self.store.records[1]['first_review']['trigger'],'rescan')
        self.assertFalse(self.store.records[1]['suspected'])
        self.assertFalse(self.plans())

    def test_rescan_keeps_numbering_and_original_png(self):
        review=PatrolMinimapReview(self.root,'felis',1,50)
        detector=NS(detect=lambda *a,**kw:[],cnn_diagnostics={},status={'state':'ready'})
        for i in (1,2):
            review.capture(self.frame,pose=(0.,0.),stamp=i,timestamp=self.clock.time(),route_id=f'r{i}',
                           frame_id=f'run:{i}',verified=True,pose_error=1)
            stats=review.finish(detector)
            self.assertEqual(stats['reviewed'],i)
            first=review.directory/'minimap_000001.png'
            if i==1:
                before=first.read_bytes()
                review.resume_sampling()
        self.assertEqual(first.read_bytes(),before)
        self.assertEqual([r['route_id'] for r in json.loads((review.directory/'results.json').read_bytes())['frames']],['r1','r2'])
