import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np

from src.image.detection_assets import read_image
from src.map.patrol_minimap_review import PatrolMinimapReview
from src.map.special_kibo_sightings import SpecialKiboSightings
from src.perception.icon_tracking import TrackedSpecialObservation


class PatrolMinimapReviewTests(unittest.TestCase):
    def test_cumulative_distance_original_pixels_and_discontinuity(self):
        original = np.random.default_rng(5).integers(0, 256, (720, 1280, 3), dtype=np.uint8)
        with TemporaryDirectory() as tmp:
            review = PatrolMinimapReview(tmp, 'felis', 2, 50)
            def capture(t, xy):
                review.capture(original, pose=xy, stamp=t, timestamp=1000+t, route_id='r',
                               frame_id=str(t), verified=False, pose_error=3.)
            capture(1, None)
            capture(2, (0, 0))
            capture(3, (60, 0))
            capture(4, (60, 40))
            capture(4, (700, 900))
            review.reset_segment(5)
            capture(4.5, (600, 400))
            capture(6, (1000, 2000))
            detector = SimpleNamespace(status={}, cnn_diagnostics={})
            def replay(frame, *, world_visible):
                self.assertTrue(world_visible)
                self.assertEqual(frame.shape, original.shape)
                np.testing.assert_array_equal(frame[75:90, 79:99], original[75:90, 79:99])
                return []
            detector.detect = replay
            summary = review.finish(detector)
            self.assertEqual((summary['saved'], summary['reviewed']), (3, 3))
            rows = json.loads((review.directory/'results.json').read_bytes())['frames']
            self.assertEqual([r['frame_id'] for r in rows], ['2','4','6'])
            self.assertEqual([r['distance_m'] for r in rows], [0.,50.,50.])
            self.assertEqual(rows[1]['position'], [60.,40.])
            self.assertEqual(rows[1]['captured_at'], 1004)
            for row in rows:
                x,y,w,h = row['crop_xywh']
                np.testing.assert_array_equal(read_image(review.directory/row['image']), original[y:y+h,x:x+w])
            (review.directory/rows[0]['image']).unlink()
            self.assertEqual(review.finish(detector)['reviewed'], 2)

    def test_tracking_and_replayed_frames_do_not_confirm_class(self):
        with TemporaryDirectory() as tmp:
            store = SpecialKiboSightings(Path(tmp), map_id='felis')
            frame = np.zeros((1080,1920,3), np.uint8)
            def observe(seq, mode, reason=None):
                icon = TrackedSpecialObservation((165.,130.),(150,114,32,32),.99,
                                                 False,(20.5,7.),110.,mode)
                store.observe([icon], frame, pose=(0.,0.), timestamp=100.+seq, world_visible=True,
                              persist=False, frame_id=str(seq), suspected_reason=reason)
                self.assertEqual(len(store.records), 1)
                return store.records[0]
            observe(1, 'clear', 'core8_unverified')
            observe(2, 'clear')
            observe(2, 'clear')
            self.assertTrue(observe(3, 'tracked')['suspected'])
            self.assertFalse(observe(4, 'clear')['suspected'])
            self.assertFalse(observe(5, 'clear', 'core8_unverified')['suspected'])
