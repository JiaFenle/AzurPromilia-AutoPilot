"""Real viewer, synthetic saved minimaps. No game input or live engine."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from src.image.detection_assets import write_image
from tools.frontend_ui_fixture import seed_ui_fixture
from viewer.data import ViewerData, kibo_cycle_start


class ReviewFusionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        seed_ui_fixture(self.root)
        self.v = ViewerData(self.root, create_baseline=False)
        self.run = self.root/'checkpoints/short_full_patrol/run_fusion'
        self.directory = self.run/'minimap_review'
        self.directory.mkdir(parents=True)
        (self.run/'special_icons').mkdir()
        self.t = 1800000000
        self.cycle = kibo_cycle_start(self.t)
        self.frames = []
        for i, (pose, center) in enumerate([([0, 80], [110.5, 178]), ([-30, 0], [152.9, 110])]):
            image = f'minimap_{i+1:06d}.png'
            write_image(self.directory/image, np.full((220, 220, 3), i+20, np.uint8))
            self.frames.append(dict(line=i+1, map_id='island', route_id='test', frame_id=f'run_fusion:{i}',
                position=pose, pose_verified=True, pose_error_units=1, captured_at=self.t+i*8,
                frame_size=[1920,1080], crop_xywh=[34,13,220,220], image=image, eggs=[], suspected=[],
                special=[dict(center=center, confidence=.999)]))
        self.raw = dict(id='icon_0011', route_id='test', map_id='island', run_id=self.run.name,
            first_seen=self.t+1, last_seen=self.t+10, player_pose=[-30,0], player_pose_verified=True,
            icon={'bearing_deg':90}, classification='unknown_flashing', suspected=True,
            strict_special_witnesses=['run_fusion:123'], observations=3, suspected_reason='unknown_flashing')
        self.write('summary.json', dict(map_id='island', finalized=True))
        self.sightings([self.raw])

    def write(self, name, data):
        (self.run/name).write_text(json.dumps(data), encoding='utf-8')

    def sightings(self, rows):
        self.write('special_icons/sightings.json', dict(map_id='island', units_per_meter=1,
                   minimap_radius_m=60, sightings=rows))

    def results(self):
        self.write('minimap_review/results.json', dict(map_id='island', units_per_meter=1, interval_m=50,
                   saved=len(self.frames), reviewed=len(self.frames), frames=self.frames))

    def groups(self):
        return self.v.all_sightings('island', cycle=self.cycle)['groups']

    def test_previous_flash_is_confirmed_without_editing_source_or_double_counting(self):
        self.assertFalse(any(g.get('minimap_review') for g in self.groups()))
        source = self.run/'special_icons/sightings.json'
        original = source.read_bytes()
        self.results()
        groups = self.groups()
        self.assertEqual(len(groups), 1)
        g = groups[0]
        self.assertFalse(g['suspected'])
        self.assertEqual(g['id'], 'icon_0011')
        self.assertEqual(g['position'], [0., 0.])
        self.assertEqual(g['discovery_state'], 'located')
        self.assertEqual(g['minimap_review']['action'], 'confirmed')
        self.assertEqual(g['observations'], 3)
        image, media = self.v.discovery_image('island', self.run.name, 'minimap', g['evidence_image']['id'])
        self.assertEqual(media, 'image/png')
        self.assertEqual(image, (self.directory/self.frames[1]['image']).read_bytes())
        self.assertFalse(self.v.all_sightings('island', cycle=self.cycle+86400)['groups'])
        self.assertEqual(source.read_bytes(), original)
        (self.directory/'results.json').unlink()
        self.assertFalse(any(g.get('minimap_review') for g in self.groups()))

    def test_dual_review_required_disallows_recovery_from_minimap_only(self):
        self.write('special_icons/sightings.json', dict(map_id='island', units_per_meter=1,
                   minimap_radius_m=60, require_first_review=True, sightings=[]))
        self.results()
        self.assertEqual(self.groups(), [])

    def test_dual_review_rejection_stays_excluded_and_pending_is_hidden(self):
        other = dict(self.raw, first_review=dict(status='other'), classification='background', suspected=False)
        pending = dict(self.raw, id='new', first_review=dict(status='pending'))
        self.write('special_icons/sightings.json', dict(map_id='island', units_per_meter=1,
                   minimap_radius_m=60, require_first_review=True, sightings=[other, pending]))
        self.results()
        result = self.v.all_sightings('island', cycle=self.cycle)
        self.assertEqual(result['groups'], [])
        self.assertEqual([r['id'] for r in result['excluded']], [other['id']])
        self.assertEqual(result['excluded'][0]['first_review']['status'], 'other')

    def test_dual_review_confirmed_can_be_located_later(self):
        confirmed = dict(self.raw, first_review=dict(status='confirmed'), classification='special_kibo',
                         world_buoy_confirmed=True, suspected=False, suspected_reason=None)
        self.write('special_icons/sightings.json', dict(map_id='island', units_per_meter=1,
                   minimap_radius_m=60, require_first_review=True, sightings=[confirmed]))
        self.results()
        group, = self.groups()
        self.assertEqual(group['first_review']['status'], 'confirmed')
        self.assertEqual(group['position'], [0., 0.])
        self.assertFalse(group['suspected'])

    def test_recovery_is_stable_and_can_be_hidden(self):
        self.sightings([])
        self.results()
        g, = self.groups()
        self.assertEqual(g['minimap_review']['action'], 'recovered')
        ref = g['ref']
        self.assertEqual(self.v.all_sightings('island', cycle=self.cycle)['groups'][0]['ref'], ref)
        self.v.dismiss('island','sightings','dismiss',[ref])
        self.assertEqual(self.groups(), [])
        self.v.dismiss('island','sightings','restore',[ref])
        self.assertEqual(self.groups()[0]['ref'], ref)

    def test_invalid_or_ambiguous_pairs_do_not_create_new_points(self):
        self.sightings([])
        original = self.frames[0]
        for override in [dict(frame_id=self.frames[1]['frame_id']), dict(route_id='other'),
                dict(map_id='other'), dict(captured_at=self.cycle-1), dict(pose_verified=False),
                dict(error='failed'), dict(position=[120,80]), dict(special=[]),
                dict(special=[dict(center=[110,178],confidence=.5)]),
                dict(special=original['special']*2), dict(image='../bad.png')]:
            with self.subTest(override=override):
                self.frames[0] = {**original, **override}
                self.results()
                self.assertEqual(self.groups(), [])

    def test_manual_classification_wins(self):
        self.write('special_icons/classifications.json', dict(schema=1,records={'icon_0011':dict(classification='background')}))
        self.results()
        self.assertEqual(self.groups(), [])

    def test_two_possible_live_targets_are_not_silently_chosen(self):
        self.sightings([self.raw, {**self.raw, 'id':'icon_0012'}])
        self.results()
        self.assertFalse(any(g.get('minimap_review') for g in self.groups()))

    def test_two_distinct_icons_in_both_frames_remain_separate(self):
        self.sightings([])
        for f, y in zip(self.frames, (-18,18)):
            f['position'] = [-25,y]
            f['special'] = [dict(center=[110.5+25*84.8/60,110+(y-target)*84.8/60], confidence=.99)
                            for target in (-9,9)]
        self.results()
        self.assertEqual(sorted(g['position'] for g in self.groups()), [[0.,-9.],[0.,9.]])

    def test_failed_replay_never_overwrites_previous_results(self):
        from viewer.minimap_fusion import replay_run
        self.results()
        manifest = self.directory/'frames.jsonl'
        manifest.write_text(''.join(json.dumps(row)+'\n' for row in self.frames),encoding='utf-8')
        source = self.directory/'results.json'
        original = source.read_bytes()
        (self.directory/self.frames[1]['image']).unlink()
        for mid, run in [('forest', self.run.name), ('island','..'), ('island',self.run.name)]:
            with self.assertRaises(ValueError):
                replay_run(self.v, mid, run)
        self.assertEqual(source.read_bytes(), original)
        self.assertFalse(any(g.get('minimap_review') for g in self.groups()))

    def test_no_reinterpretation_of_suspected_only_or_weak_glare(self):
        for f in self.frames:
            f['suspected'] = f.pop('special')
        self.results()
        self.assertTrue(self.groups()[0]['suspected'])

    def test_http_response_cache_updates_for_existing_run(self):
        self.v.all_sightings('island', cycle=self.cycle)
        self.results()
        data = json.loads(self.v.cached_http_json_bytes('sightings','island',cycle=self.cycle))['data']
        self.assertTrue(data['groups'][0]['position_allowed'])
        self.assertEqual(data['groups'][0]['minimap_review']['action'], 'confirmed')

    def test_egg_requires_own_evidence(self):
        self.write('eggs.json', dict(map_id='island', units_per_meter=1,
            eggs=[{**self.raw, 'classification':'egg', 'id':'egg_1', 'suspected':False, 'source':'minimap'}]))
        self.results()
        self.assertFalse(any(r.get('minimap_review') for r in self.v.all_eggs('island',cycle=self.cycle)['records']))
        for row in self.frames:
            row['eggs'] = row.pop('special')
        self.results()
        self.assertFalse(any(g.get('minimap_review') for g in self.groups()))
        egg, = self.v.all_eggs('island',cycle=self.cycle)['records']
        self.assertEqual(egg['position'], [0.,0.])
