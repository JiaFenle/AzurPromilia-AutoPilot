"""两张地图比例尺不同时，今日已访问不得因“尺子”不同被整桶丢弃。"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.core.file_util import atomic_write_json
from src.map.daily_patrol import SCAN_RADIUS_METERS, kibo_day
from viewer.data import ViewerData


class ViewerMapUnits(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for mid, name in (('sprout_valley', '新芽山谷'), ('felis', '弗利斯城邦')):
            self.write(f'assets/map/{mid}.json', {
                'name': name, 'world_size': [4096, 4096],
                'boundary': [[-2000, -2000], [2000, -2000], [2000, 2000], [-2000, 2000]]})
        # 旧全局配置只保留 3.2768，模拟新芽山谷被写成 3.90095 之后配置又变回默认值。
        self.write('configs/SpecialKiboScanTask.json', {'米↔单位换算': 3.2768})
        self.enterContext(patch('skibo.desktop.resource_root', return_value=self.root / 'mock_resources'))
        self.viewer = ViewerData(root=self.root)

    def write(self, path, value):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, value)
        return target

    def daily(self, buckets):
        return self.write('special_kibo_outputs/daily_patrol.json',
                          {'schema_version': 1, 'days': {kibo_day().isoformat(): buckets}})

    def test_visited_merges_every_v3_bucket_of_the_same_map_and_day(self):
        self.daily({
            'sprout_valley': {
                'daily-scan78-v3-units-3.90095': {'confirmed': {'pt-a': {'status': 'visited'}}},
                'daily-scan45-v3-units-3.2768': {'confirmed': {'pt-b': {'status': 'visited'}}},
                'daily-scan78-v2': {'confirmed': {'pt-stale': {'status': 'visited'}}},
            },
            'felis': {'daily-scan78-v3-units-3.2768': {'confirmed': {'felis-a': {'status': 'visited'}}}},
        })
        state = self.viewer.state('sprout_valley')
        self.assertIn('pt-a', state['visited'])
        self.assertIn('pt-b', state['visited'])
        self.assertNotIn('pt-stale', state['visited'])
        self.assertNotIn('felis-a', state['visited'])
        self.assertEqual({'felis-a'}, set(self.viewer.state('felis')['visited']))

    def test_coverage_band_uses_the_map_scale_not_the_global_config(self):
        self.daily({})
        coverage = self.viewer.state('sprout_valley')['coverage']
        self.assertAlmostEqual(coverage['radius_units'], SCAN_RADIUS_METERS * 3.900952, places=3)
        self.assertAlmostEqual(self.viewer.state('felis')['coverage']['radius_units'],
                               SCAN_RADIUS_METERS * 3.2768, places=3)

    def test_units_per_meter_prefers_the_map_then_report(self):
        self.daily({})
        self.assertAlmostEqual(self.viewer.units_per_meter(mid='sprout_valley'), 3.900952, places=6)
        self.assertAlmostEqual(self.viewer.units_per_meter(mid='felis'), 3.2768, places=6)
        # 报告自带的实测值仍然优先，历史报告不会被改写。
        self.assertAlmostEqual(self.viewer.units_per_meter({'units_per_meter': 3.5}, mid='felis'), 3.5)


if __name__ == '__main__':
    unittest.main()
