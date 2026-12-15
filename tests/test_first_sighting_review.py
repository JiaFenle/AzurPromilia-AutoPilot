import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.autopilot.runner import AutopilotPatrolRunner
from src.image.actual_special_kibo import IconObservation
from src.map.discovery_journal import DiscoveryJournal
from src.map.first_sighting_review import _pairs, cancel_auto_move, review_stationary
from src.map.special_kibo_sightings import SpecialKiboSightings
from src.map.wasd_navigation import NavigationError


class Clock:
    now = 100.
    def perf_counter(self):
        return self.now
    def time(self):
        return self.now + 1800000000
    def sleep(self, dt):
        self.now += dt


class FirstReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock = Clock()
        self.store = SpecialKiboSightings(Path(tmp.name)/'special_icons', map_id='felis', require_first_review=True)
        self.journal = DiscoveryJournal(detector=Mock(), sightings=self.store, egg_path=None,
            map_id='felis', units_per_meter=3.2768, radius_m=60, report={}, log=Mock(),
            ocr=None, show_count=Mock(), clock=self.clock, boss_sites=[])
        self.frame = np.zeros((1080,1920,3), np.uint8)
        self.icon = IconObservation((172,186), (156,170,32,32), .995, False, (28,63), 156)
        self.observe('unknown_flashing')
        self.r = self.store.records[0]
        self.flight = NS(_held_keys=set(), direction_held='W', release_all=Mock(),
                         cardinal_pulse=Mock(return_value=NS(release_confirmed=True, interruption_reason=None)))
        def capture():
            self.clock.sleep(.01)
            return self.frame
        self.task = NS(_discoveries=self.journal, enabled=True, paused=False, _patrol_interrupted=False,
            executor=NS(paused=False, exit_event=NS(is_set=lambda: False)), _flight=self.flight,
            log_info=Mock(), next_frame=capture, timestamp_for_frame=lambda f:self.clock.now,
            _first_capture=lambda f, prev:self.clock.now, _first_check_input=Mock(),
            _diagnostic_screen=lambda f, force: 'world', _patrol_cruise_guard=lambda:True)
        self.mini = [(172.,186.)]
        self.world = [(960.,540.)]

    def observe(self, reason=None):
        self.store.observe([self.icon], self.frame, timestamp=self.clock.time(), world_visible=True,
                           suspected_reason=reason, persist=False)
        self.clock.sleep(.01)

    def review(self, hits):
        with patch('src.map.first_sighting_review._centers', side_effect=hits):
            review_stationary(self.task, self.journal, clock=self.clock)
        self.journal.flush()

    def test_at_least_three_seconds_same_frame_match_saves_proof_and_only_runs_once(self):
        self.assertTrue(self.store.review_requested)
        self.observe()
        self.observe()
        self.assertTrue(self.r['suspected'])
        self.review(lambda *_:dict(minimap=self.mini,world=self.world,eggs=[]))
        result = self.r['first_review']
        self.assertEqual(result['status'], 'confirmed')
        self.assertGreaterEqual(result['duration'],3.)
        self.assertGreaterEqual(result['saved'], 18)
        directory = self.store.directory/result['folder']
        manifest = json.loads((directory/'frames.json').read_bytes())
        self.assertTrue((directory/manifest['frames'][result['proof']['frame']-1]['image']).is_file())
        self.assertEqual(len(manifest['frames']),result['saved'])
        self.assertFalse(self.r['suspected'])
        self.observe('unknown_flashing')
        self.assertFalse(self.store.review_requested)
        self.assertEqual(self.r['classification'],'special_kibo')

    def test_never_combine_different_frames_or_promote_by_later_minimap_votes(self):
        toggle = iter([True,False]*20)
        def alternating(*_):
            mini = next(toggle)
            return dict(minimap=self.mini if mini else [],world=[] if mini else self.world,eggs=[])
        self.review(alternating)
        self.observe()
        self.observe()
        self.assertEqual(len(self.store.records),1)
        self.assertEqual(self.r['first_review']['status'],'other')
        self.assertEqual(self.r['classification'],'background')
        self.assertFalse(self.r['suspected'])
        self.assertFalse(self.store.review_requested)
        self.assertFalse(self.journal.report['special_discoveries'])

    def test_egg_or_different_icon_cannot_borrow_a_world_buoy(self):
        for point in [(232,186),(182,186)]:
            self.assertFalse(_pairs([self.r],dict(minimap=[point],world=self.world,eggs=self.mini),1))
        self.assertFalse(_pairs([self.r],dict(minimap=[(232,186)],world=self.world,eggs=[]),1))
        self.assertFalse(_pairs([self.r],dict(minimap=[],world=self.world,eggs=self.mini),1))
        second = dict(self.r,id='another', icon=dict(center=(178,186)))
        self.assertEqual(list(_pairs([second,self.r],dict(minimap=self.mini,world=self.world,eggs=[]),1)),[self.r['id']])

    def test_world_only_must_match_both_during_pause(self):
        r = dict(id='world_sp_0002',source='world_marker_fallback',buoy_icon_center=self.world[0])
        self.assertFalse(_pairs([r],dict(minimap=[],world=self.world,eggs=[]),1))
        self.assertFalse(_pairs([r],dict(minimap=self.mini,world=[(1320,480)],eggs=[]),1))
        self.assertIn(r['id'],_pairs([r],dict(minimap=self.mini,world=self.world,eggs=[]),1))

    def test_first_strong_candidate_also_requires_dual_proof(self):
        self.store.records.clear()
        self.store.review_requested=False
        self.observe()
        self.assertTrue(self.store.review_requested)
        self.assertEqual(self.store.records[0]['first_review']['status'],'pending')

    def test_stale_frames_or_interruption_do_not_finalize(self):
        self.task.timestamp_for_frame=lambda f: 0.
        with self.assertRaises(NavigationError):
            self.review(lambda *_: self.fail('stale frame'))
        self.assertTrue(self.store.review_requested)
        self.task.paused=True
        with self.assertRaises(NavigationError):
            cancel_auto_move(self.task,clock=self.clock)
        self.flight.cardinal_pulse.assert_not_called()

    def test_no_resume_on_brake_failure(self):
        self.flight.cardinal_pulse.return_value=None
        with self.assertRaises(NavigationError):
            cancel_auto_move(self.task,clock=self.clock)
        self.assertEqual(self.flight.release_all.call_count,2)
        self.assertTrue(self.store.review_requested)

    def test_runner_stops_lock_before_sampling_and_resumes_from_rest(self):
        events=[]
        self.flight.release_all.side_effect=lambda: events.append('release')
        self.flight.cardinal_pulse.side_effect=lambda key,*a,**kw: (events.append(key),
                                    NS(release_confirmed=True, interruption_reason=None))[1]
        r=object.__new__(AutopilotPatrolRunner)
        r.task=self.task
        r.clock=self.clock
        r.est=Mock()
        r.brain=Mock(phase='cruise',cursor=2)
        r._event=Mock()
        r._halt=lambda: events.append('halt')
        r._resume=lambda: events.append('resume')
        def review(**kw):
            events.append('review')
            self.review(lambda *_:dict(minimap=[],world=[],eggs=self.mini))
        self.task._review_first_sightings=review
        r._tick_index=0
        r._timed=Mock()
        r._budget_cap=lambda:None
        r._sync_hold=Mock()
        r._tick_control(self.clock.now)
        self.assertEqual(events,['release','S','release','halt','review','resume'])
        r.brain.resume.assert_called_once()
        r.est.hold_in_place.assert_called_once()
        self.assertEqual(self.r['first_review']['status'],'other')
