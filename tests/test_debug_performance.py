import unittest
from types import SimpleNamespace as NS

from skibo.debug_panel import GAP, HudGeometry, performance_layout, rows
from skibo.debug_performance import Performance, grid, percentile


class PerformanceTests(unittest.TestCase):
    g = HudGeometry(1, 2, 1920, 1080)

    def setUp(self):
        self.perf = Performance()
        self.task = NS(frame_sequence=1)
        self.data = rows({'running': True, 'info': {'截图等待(ms)': 3, '截图帧龄(ms)': 8}}, '巡航', self.g)

    def test_frame_rate_duplicate_and_reset(self):
        for i, seq in enumerate((1, 5, 5)):
            self.task.frame_sequence = seq
            self.perf.update(self.task, self.data, i*.2)
        waits, ages, rates, pose = self.perf.series
        self.assertEqual(list(rates), [None, 20, 0])
        self.assertEqual(list(waits), [3, 3, None])
        self.assertEqual(list(ages), [8, 8, None])
        self.assertTrue(all(v is None for v in pose))
        self.task.frame_sequence = 1
        self.perf.update(self.task, self.data, .6)
        self.assertEqual(list(rates), [None])
        self.perf.update(self.task, self.data, 2)
        self.assertEqual(len(waits), 1)

    def test_window_bounded_missing_and_percentile(self):
        for i in range(85):
            self.task.frame_sequence += 1
            self.perf.update(self.task, self.data, i*.2)
        self.assertEqual(len(self.perf.series[0]), 60)
        self.assertEqual(percentile(range(1, 61)), 57)
        self.assertIsNone(percentile([]))
        self.data['截图等待(ms)'] = 'nan'
        self.task.frame_sequence += 1
        self.perf.update(self.task, self.data, 17)
        self.assertIsNone(self.perf.series[0][-1])

    def test_existing_diagnostics_and_stale_report(self):
        report = {'checkpoint_io': {'last_seconds': .013}}
        self.task._first_report = report
        self.task._input_track_display = NS(report=report, replay={
            'observer': {'last': {'ms': {'sift': 12}}, 'max_ms': {'sift': 22}},
            'dispatch_diagnostics': {'recent': [{'late_ms': 3}]}})
        def labels():
            return dict(item for _, _, items, _ in self.perf.specs(self.task, self.data, self.g, 1)
                        for item in items)
        self.assertEqual(labels()['最近写入'], '13.0 ms')
        self.assertEqual(labels()['SIFT'], '12.0   /   22.0')
        self.assertIn('派发迟到', labels())
        self.task._first_report = {}
        self.assertNotIn('SIFT', labels())

    def test_grid_and_render_no_hud_overlap(self):
        for w,h in ((1280,720), (1366,768), (1920,1080), (2560,1440), (3840,2160)):
            g = HudGeometry(1,2,w,h)
            slots = list(grid(g, GAP))
            self.assertEqual(len(slots), 3)
            self.assertLessEqual(slots[1][2], 468)
            left, right = slots[1:]
            self.assertEqual(left[0], 0)
            self.assertEqual(right[0]+right[2], w-2*GAP)
            self.assertGreaterEqual(right[0]-left[2], w//4)
            views = list(performance_layout(self.perf,self.task,self.data,g,1))
            self.assertEqual(len(views), 4)
            self.assertEqual(views[1][2].width, w-24)
            lx, ly, logs = views[0]
            self.assertEqual(lx, 292)
            if w in (1920, 2560):
                self.assertEqual(logs.height, 162 if w == 1920 else 282)
                self.assertEqual(views[1][2].height, 226 if w == 1920 else 282)
                self.assertTrue(all(im.width == 468 for _, _, im in views[2:]))
            self.assertEqual(ly+logs.height, h-24)
            self.assertTrue(all(y+img.height+GAP <= ly for _,y,img in views[1:]))
            for x,y,img in performance_layout(self.perf,self.task,self.data,g,1):
                self.assertTrue(x >= 292 or y+img.height <= h-198)
                self.assertLessEqual(x+img.width,w-24)
                self.assertLessEqual(y+img.height,h-24)

    def test_session_tail_appends_truncates_and_ignores_other_sessions(self):
        import logging
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from skibo.debug_panel import SessionTail, _log_view
        tail = SessionTail()
        with TemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory) / 'desktop-test.log'
            path.write_text('旧记录\n' * 5000, encoding='utf8')
            logger = logging.Logger('test')
            handler = logging.FileHandler(path, encoding='utf8')
            logger.addHandler(handler)
            try:
                with patch('skibo.debug_panel.logging.getLogger', return_value=logger):
                    self.assertEqual(tail.read(), ('旧记录',)*12)
                    logger.warning('12:34:56 [WARNING] 测试警告')
                    lines = tail.read()
                    self.assertEqual(lines[-1], '12:34:56 [WARNING] 测试警告')
                    self.assertIs(lines, tail.read())
                    self.assertEqual(_log_view(960,162,lines).size, (960,162))
                    path.write_text('新记录\n', encoding='utf8')
                    self.assertEqual(tail.read(), ('新记录',))
                    logger.removeHandler(handler)
                    self.assertEqual(tail.read(), ())
            finally:
                handler.close()
