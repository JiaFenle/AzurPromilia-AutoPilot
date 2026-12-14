import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from skibo.debug_panel import render, rows, toggle_pressed
from skibo.hud_host import HudHost
from skibo.hud_model import HudGeometry


class DebugPanelTests(unittest.TestCase):
    geometry = HudGeometry(123, 456, 1280, 720)

    def test_plain_f12_only_once_and_task_hotkeys_win(self):
        runtime = NS()
        self.assertTrue(toggle_pressed(runtime, True, False, False, 'F12'))
        self.assertFalse(toggle_pressed(runtime, True, True, False, 'F12'))
        self.assertFalse(toggle_pressed(runtime, True, False, True, 'F12'))
        self.assertFalse(toggle_pressed(runtime, False, True, False, 'F12'))
        for attr in ('_panic', '_start_hotkey'):
            self.assertFalse(toggle_pressed(NS(**{attr: NS(active='F12')}), True, False, False, 'F12'))

    def test_idle_independent_of_patrol_switch(self):
        host = HudHost(NS(task=None), NS())
        with patch('skibo.hud_host._default_geometry', return_value=self.geometry), patch.object(
                host, 'config', return_value={}):
            self.assertEqual(host.debug_geometry(), self.geometry)
            self.assertIsNone(host.geometry())

    def test_no_other_instance_on_invalid_binding(self):
        task = NS(enabled=True, _interaction=NS(_invalidated=True))
        with patch('skibo.hud_host._default_geometry') as find:
            self.assertIsNone(HudHost(NS(task=task), NS()).debug_geometry())
            find.assert_not_called()

    def test_target_distance_and_warning_preserve_status(self):
        data = {'paused': True, 'info': {'HUD': '读取异常', '识别耗时': 32},
                'patrol': {'points': [(3, 4)], 'position': (0, 0), 'cursor': 0}}
        values = dict(rows(data, '巡航', self.geometry))
        self.assertIn('已暂停', values['状态'])
        self.assertIn('距离 5.0', values['目标'])
        self.assertEqual(values['提示'], '读取异常')
        self.assertEqual(values['识别耗时'], '32')

    def test_no_position_or_route_required(self):
        for data in ({'running': False}, {'manual_observation': {'status': 'observing'}},
                     {'recording': {'status': 'recording', 'session_id': 'test'}}):
            lines = rows(data, '模式', self.geometry)
            self.assertIn('等待定位', dict(lines)['位置'])
            self.assertEqual(render(lines, self.geometry).mode, 'RGBA')

    def test_small_window_stale_pose_and_long_labels(self):
        snapshot = {'paused': True, 'input_track_pose': {'expires_at_ms': 1},
                    'info': {'HUD': '等待定位' * 50, 'X': '旧值', '名称' * 60: '内容' * 60}}
        for width, height in ((260, 100), (320, 240), (1280, 720)):
            g = HudGeometry(1, 2, width, height)
            lines = rows(snapshot, '巡航', g)
            self.assertIn('已过期', dict(lines)['定位源'])
            self.assertNotIn('X', dict(lines))
            panel = render(lines, g)
            self.assertLessEqual(panel.width, width - 24)
            self.assertLessEqual(panel.height, height - 24)

    def test_cards_leave_original_hud_clear(self):
        from skibo.debug_panel import GAP, layout
        from skibo.hud_model import HUD_XYZ_HEIGHT
        for w, h in ((800, 600), (1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (3840, 2160)):
            g = HudGeometry(1, 2, w, h)
            occupied = [g.client_rect(HUD_XYZ_HEIGHT)]
            data = rows({'running':True,'patrol':{'route_id':'01'}}, '巡航', g)
            for x, y, image in layout(data,g):
                width, height = image.size
                self.assertIn(x, (0, w-2*GAP-width))
                x, y = x+GAP, y+GAP
                self.assertLessEqual(x+width, w-GAP)
                self.assertLessEqual(y+height, h-GAP)
                for a, b, c, d in occupied:
                    self.assertTrue(x+width+GAP <= a or y+height+GAP <= b or
                                    a+c+GAP <= x or b+d+GAP <= y)
                occupied.append((x, y, width, height))
            if w >= 1280:
                self.assertEqual(len(occupied)-1, 2)

    def test_event_history_and_extra_cards(self):
        from skibo.debug_panel import History, layout
        g = HudGeometry(1, 2, 1920, 1080)
        data = rows({'running': True, 'info': {str(i): i for i in range(24)}}, '巡航', g)
        history = History()
        history.observe(data)
        first = data['events']
        history.observe(data)
        self.assertEqual(first, data['events'])
        data['提示'] = '定位过期'
        history.observe(data)
        self.assertIn('定位过期', data['events'][0][1])
        self.assertEqual(len(list(layout(data, g))), 2)
        from skibo.debug_panel import light_sections
        left, right = light_sections(data, g)
        self.assertEqual(right[0][2][0], ('提示','定位过期'))
        self.assertEqual(len(left), 1)
        self.assertFalse(any(k.isdigit() for group in (left,right) for _,_,items,_ in group for k,_ in items))
        self.assertEqual(len(data['extra']), 24)

    def test_light_timings_hide_unknown_and_stale_replay(self):
        from skibo.debug_panel import light_sections
        report = {}
        task = NS(_first_report=report, _input_track_display=NS(report=report, replay={
            'observer': {'last': {'ms': {'sift': 7.52, 'total': 24}}},
            'dispatch_diagnostics': {'recent': [{'late_ms': 0, 'device_ms': .31}]}}))
        data = rows({'running': True, 'info': {'截图等待(ms)': 8, '截图帧龄(ms)': 16.2}}, '巡航', self.geometry)
        def fields():
            return dict(item for side in light_sections(data, self.geometry, task)
                        for _, _, items, _ in side for item in items)
        self.assertEqual(fields()['截图等待'], '8.0 ms')
        self.assertEqual(fields()['截图帧龄'], '16.2 ms')
        self.assertEqual(fields()['SIFT 定位'], '7.5 ms')
        self.assertEqual(fields()['观测总耗时'], '24.0 ms')
        self.assertEqual(fields()['派发迟到'], '0.0 ms')
        self.assertEqual(fields()['设备调用'], '0.3 ms')
        report['finalized'] = True
        self.assertNotIn('输入延迟', [s[0] for s in light_sections(data,self.geometry,task)[1]])
        self.assertNotIn('SIFT 定位', fields())

    def test_debug_hotkey_rebind_and_modifiers(self):
        from skibo.debug_panel import current_binding, poll_binding
        runtime = NS(task=NS(config={}))
        self.assertIsNone(current_binding(runtime))
        runtime.task.config['调试叠加层热键'] = 'F12'
        self.assertEqual(current_binding(runtime), ('F12', 0, 0x7b))
        runtime.task.config['调试叠加层热键'] = 'Ctrl+Shift+F9'
        binding = current_binding(runtime)
        held = {0x78,0x11,0x10}
        def state(key):
            return 0x8000 if key in held else 0
        self.assertEqual(poll_binding(runtime, binding, False, state), (True, True))
        self.assertEqual(poll_binding(runtime, binding, True, state), (False, True))
        held.add(0x12)
        self.assertFalse(poll_binding(runtime, binding, False, state)[0])
        held.remove(0x11)
        held.remove(0x12)
        self.assertFalse(poll_binding(runtime, binding, False, state)[0])
        runtime.task.config['调试叠加层热键'] = ''
        self.assertIsNone(current_binding(runtime))
