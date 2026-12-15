import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np

from src.image.detection_assets import read_image
import os
import time
from src.map.patrol_minimap_review import PatrolMinimapReview, cleanup_stale_minimap_reviews
from src.map.special_kibo_sightings import SpecialKiboSightings
from src.perception.icon_tracking import TrackedSpecialObservation


class PatrolMinimapReviewTests(unittest.TestCase):
    def test_cumulative_distance_original_pixels_and_discontinuity(self):
        yy, xx = np.mgrid[0:720, 0:1280]
        original = np.stack([(xx // 5) % 256, (yy // 3) % 256, ((xx + yy) // 8) % 256], axis=-1).astype(np.uint8)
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
                self.assertLess(np.abs(frame[75:90, 79:99].astype(int) - original[75:90, 79:99].astype(int)).mean(), 4.0)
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
                self.assertTrue(row['image'].endswith('.jpg'))
                self.assertEqual(read_image(review.directory/row['image']).shape, (h, w, 3))
                self.assertLess(np.abs(read_image(review.directory/row['image']).astype(int) - original[y:y+h,x:x+w].astype(int)).mean(), 4.0)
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

    def test_cleanup_stale_minimap_reviews_respects_day_and_busy_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            now_ts = time.time()
            yesterday_ts = now_ts - 86400 * 2
            old_dir = root / 'run_old' / 'minimap_review'
            today_dir = root / 'run_today' / 'minimap_review'
            old_dir.mkdir(parents=True)
            today_dir.mkdir(parents=True)
            old_img = old_dir / 'minimap_000001.jpg'
            old_res = old_dir / 'results.json'
            today_img = today_dir / 'minimap_000001.jpg'
            old_img.write_bytes(b'jpgdata')
            old_res.write_text('{}', encoding='utf-8')
            today_img.write_bytes(b'jpgdata')
            os.utime(old_img, (yesterday_ts, yesterday_ts))
            os.utime(old_res, (yesterday_ts, yesterday_ts))
            os.utime(old_dir, (yesterday_ts, yesterday_ts))
            # Busy -> must skip
            busy_res = cleanup_stale_minimap_reviews(root, now=now_ts, is_busy=lambda: True)
            self.assertTrue(busy_res['skipped_busy'])
            self.assertTrue(old_img.exists())
            # Idle -> deletes yesterday's jpg, keeps results.json and today's jpg
            idle_res = cleanup_stale_minimap_reviews(root, now=now_ts, is_busy=lambda: False)
            self.assertFalse(idle_res['skipped_busy'])
            self.assertEqual(idle_res['deleted_files'], 1)
            self.assertFalse(old_img.exists())
            self.assertTrue(old_res.exists())
            self.assertTrue(today_img.exists())
