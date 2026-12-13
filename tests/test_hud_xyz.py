"""HUD 实时 XYZ 行离线合同：默认 140 布局不变、162 时 XYZ 对齐、GDI 坐标同步平移。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from skibo import hud_host
from skibo.hud_model import (
    HUD_HEIGHT, HUD_WIDTH, HUD_XYZ_HEIGHT, HUD_XYZ_SHIFT, MINIMAP_RECT, HudState, project_snapshot,
)
from skibo.hud_render import render_hud
from skibo.patrol_hud import _Win32Window
from tests import test_patrol_hud as hud_fixture


def ink(image, x0, x1, y0, y1):
    """返回区域内文字/图形墨迹 bbox；阈值与 test_hud_smoothing 保持一致。"""
    pixels = image.load()
    found = [(x, y) for y in range(y0, y1) for x in range(x0, x1)
             if pixels[x, y][3] > 128 and sum(pixels[x, y][:3]) / 3 > 55]
    if not found:
        return None
    xs, ys = zip(*found)
    return min(xs), min(ys), max(xs), max(ys)


def xyz_state(**overrides):
    values = dict(
        show_xyz=True, pos_z=42.5, position=(30.0, 20.0), running=True, status='运行中',
        route_id='206', route_name='林间巡航', points=((0., 0.), (100., 100.)), cursor=0,
        passed_waypoints='1', total_waypoints='3', remaining_routes='2', total_routes='5',
        done_routes='4', task_eta='剩余约8分钟',
    )
    values.update(overrides)
    return HudState(**values)


class XyzModelTests(unittest.TestCase):
    def test_default_state_keeps_140_layout_and_hides_xyz(self):
        state = HudState()
        self.assertEqual(HUD_HEIGHT, 140)
        self.assertFalse(state.show_xyz)
        self.assertIsNone(state.pos_z)
        self.assertEqual(state.height, HUD_HEIGHT)
        self.assertEqual(state.minimap_rect, MINIMAP_RECT)
        self.assertEqual(render_hud(state).size, (HUD_WIDTH, HUD_HEIGHT))
        # 开关关闭时即使模型带 Z 值也不能改变默认布局或小地图位置。
        hidden = xyz_state(show_xyz=False)
        self.assertEqual(hidden.height, HUD_HEIGHT)
        self.assertEqual(hidden.minimap_rect, MINIMAP_RECT)
        self.assertEqual(render_hud(hidden).size, (HUD_WIDTH, HUD_HEIGHT))

    def test_xyz_state_grows_to_162_and_keeps_all_columns_inside(self):
        state = xyz_state()
        self.assertEqual(state.height, HUD_XYZ_HEIGHT)
        self.assertEqual(HUD_XYZ_HEIGHT, 162)
        self.assertEqual(state.minimap_rect, (MINIMAP_RECT[0], MINIMAP_RECT[1] + HUD_XYZ_SHIFT,
                                              MINIMAP_RECT[2], MINIMAP_RECT[3]))
        self.assertEqual(render_hud(state).size, (HUD_WIDTH, HUD_XYZ_HEIGHT))


class XyzRenderTests(unittest.TestCase):
    def test_xyz_row_has_three_aligned_equal_size_values(self):
        image = render_hud(xyz_state())
        row = ink(image, 8, 276, 32, 53)
        self.assertIsNotNone(row)
        self.assertGreaterEqual(row[0], 8)
        self.assertLessEqual(row[3], 53)
        cells = [ink(image, x, x+84, 32, 53) for x in (8, 96, 184)]
        for bounds, start in zip(cells, (8, 96, 184)):
            self.assertIsNotNone(bounds)
            self.assertLessEqual(abs(bounds[0]-start), 1)
            self.assertLessEqual(abs(bounds[1]-cells[0][1]), 1)
            self.assertLessEqual(abs(bounds[3]-cells[0][3]), 1)

    def test_status_row_and_three_metrics_shift_down_22(self):
        image = render_hud(xyz_state())
        # 右栏上方只显示 Z，状态文字随指标下移。
        self.assertIsNone(ink(image, 220, 274, 34, 50))
        dot = ink(image, 176, 190, 56, 70)
        self.assertIsNotNone(dot)
        self.assertGreaterEqual(dot[1], 60)
        self.assertLessEqual(dot[3], 66)
        status = ink(image, 190, 274, 54, 73)
        self.assertIsNotNone(status)
        self.assertGreaterEqual(status[1], 54)
        self.assertLessEqual(status[3], 73)
        for center in (87, 113, 139):
            self.assertIsNone(ink(image, 174, 180, center - 10, center + 10))
            text_bounds = ink(image, 180, 270, center - 13, center + 13)
            self.assertIsNotNone(text_bounds)
            self.assertLessEqual(abs((text_bounds[1] + text_bounds[3]) / 2 - center), 2)

    def test_missing_z_still_reserves_the_row(self):
        image = render_hud(xyz_state(pos_z=None, position=None))
        self.assertEqual(image.size, (HUD_WIDTH, HUD_XYZ_HEIGHT))
        self.assertIsNotNone(ink(image, 8, 200, 32, 53))
        # 状态行仍按 show_xyz 下移，不因 Z 未知而回缩布局。
        self.assertIsNotNone(ink(image, 190, 274, 54, 73))


class XyzSnapshotTests(unittest.TestCase):
    def test_project_snapshot_maps_z_and_xyz_and_hides_by_default(self):
        self.assertFalse(project_snapshot({}).show_xyz)
        self.assertFalse(project_snapshot({'patrol': {}}).show_xyz)
        state = project_snapshot({'patrol': {'z': 42.5}})
        self.assertTrue(state.show_xyz)
        self.assertEqual((state.pos_z, state.height), (42.5, HUD_XYZ_HEIGHT))
        state = project_snapshot({'patrol': {'xyz': [30, 20, 7.5]}})
        self.assertTrue(state.show_xyz)
        self.assertEqual((state.pos_z, state.position), (7.5, (30.0, 20.0)))
        # 只有显式开关为 True 才显示空 Z 行；显式 False 优先于同快照里的 z。
        self.assertTrue(project_snapshot({'patrol': {'show_xyz': True}}).show_xyz)
        hidden = project_snapshot({'patrol': {'z': 42.5, 'show_xyz': False}})
        self.assertFalse(hidden.show_xyz)
        self.assertEqual(hidden.height, HUD_HEIGHT)
        for invalid in (float('inf'), float('nan'), '42.5', True, 10 ** 1000):
            self.assertFalse(project_snapshot({'patrol': {'z': invalid}}).show_xyz)


class XyzHostProjectionTests(unittest.TestCase):
    def test_host_projects_published_xyz_fields_and_omits_them_when_disabled(self):
        report = {
            'finalized': False, 'current_route': {'route_id': '206', 'index': 0},
            'route_cursor': 0, 'current_target': {'x': 10, 'y': 20},
            'planned_routes': [{'route_id': '206', 'waypoints': [{'x': 10, 'y': 20}]}],
        }
        task = SimpleNamespace(config={}, metadata_only=False, _first_report=report,
                               _patrol_active_route_id='206', _patrol_route_total=1,
                               _special_pose=(15.0, 25.0), _hud_xyz=True, _hud_z=42.5)
        runtime = SimpleNamespace(simulate=False, task=task,
                                  snapshot=Mock(return_value={'running': True, 'paused': False}))
        patrol = hud_host.patrol_snapshot(runtime)['patrol']
        self.assertTrue(patrol['show_xyz'])
        self.assertEqual(patrol['z'], 42.5)
        state = project_snapshot(hud_host.patrol_snapshot(runtime))
        self.assertEqual((state.show_xyz, state.pos_z, state.height), (True, 42.5, HUD_XYZ_HEIGHT))
        # 关闭开关后快照不携带键，旧宿主/旧任务自然维持 140 布局。
        task._hud_xyz = False
        patrol = hud_host.patrol_snapshot(runtime)['patrol']
        self.assertNotIn('show_xyz', patrol)
        self.assertNotIn('z', patrol)
        del task._hud_xyz
        self.assertNotIn('show_xyz', hud_host.patrol_snapshot(runtime)['patrol'])
        # 开关开启但实时高度未知：仍显示 XYZ 行，z 为 None（渲染为「Z —」）。
        task._hud_xyz, task._hud_z = True, float('nan')
        patrol = hud_host.patrol_snapshot(runtime)['patrol']
        self.assertTrue(patrol['show_xyz'])
        self.assertIsNone(patrol['z'])


class XyzPublishTests(unittest.TestCase):
    """控制线程必须在节流返回前发布开关/Z，渲染线程只读字段。"""

    def state(self):
        return SimpleNamespace(position=(1.0, 2.0), position_sigma=.1, camera_yaw=0.)

    def test_base_runner_publishes_switch_and_live_z_even_when_throttled(self):
        from src.autopilot.runner import AutopilotPatrolRunner
        frame = self.state()
        terrain = SimpleNamespace(live_est_z=Mock(return_value=12.5))
        runner = SimpleNamespace(task=SimpleNamespace(config={'追踪距离Z校正': True}),
                                 controller=SimpleNamespace(), _last_publish_at=10.,
                                 PUBLISH_INTERVAL=1., _terrain_alt=terrain,
                                 _is_pose_verified=lambda *a: False)
        AutopilotPatrolRunner._publish(runner, 10., frame)
        self.assertIs(runner.task._hud_xyz, True)
        self.assertEqual(runner.task._hud_z, 12.5)
        self.assertEqual(runner.task._special_pose, (1.0, 2.0))
        terrain.live_est_z.assert_called_once_with(10.)
        # 高度环未建立或实时值为 None 时必须发布 None，不能伪造 0。
        for terrain_alt, expected in ((None, None), (SimpleNamespace(live_est_z=Mock(return_value=None)), None)):
            runner._terrain_alt = terrain_alt
            AutopilotPatrolRunner._publish(runner, 10., frame)
            self.assertIsNone(runner.task._hud_z)
            self.assertIs(runner.task._hud_xyz, True)
        # 旧任务缺少配置/开关时默认关闭。
        runner.task.config = {}
        runner._terrain_alt = SimpleNamespace(live_est_z=Mock(return_value=3.))
        AutopilotPatrolRunner._publish(runner, 10., frame)
        self.assertIs(runner.task._hud_xyz, False)

    def test_aa_runner_async_publish_carries_same_fields(self):
        from src.autopilot.aa_runner import AAPatrolRunner
        frame = self.state()
        terrain = SimpleNamespace(live_est_z=Mock(return_value=-4.5))
        runner = SimpleNamespace(_async_report=True, task=SimpleNamespace(
                                     config={'追踪距离Z校正': True}),
                                 controller=SimpleNamespace(), writer=None, _aa_io_failure=None,
                                 _receive_io=lambda: None,
                                 _last_publish_at=10., PUBLISH_INTERVAL=1., _terrain_alt=terrain,
                                 _is_pose_verified=lambda *a: False)
        AAPatrolRunner._publish(runner, 10., frame)
        self.assertIs(runner.task._hud_xyz, True)
        self.assertEqual(runner.task._hud_z, -4.5)
        self.assertEqual(runner.task._special_pose, (1.0, 2.0))


class XyzGdiContractTests(unittest.TestCase):
    def setUp(self):
        self.native = hud_fixture.native_mocks()
        self.gui = self.native[2]
        self.window = _Win32Window(Mock(), Mock(), Mock(), native=self.native)
        self.addCleanup(self.window.close)

    def test_paint_xyz_layout_bounds_inside_280x162(self):
        self.assertTrue(self.window.show(hud_fixture.GEOMETRY, xyz_state()))
        self.window._paint(9999)
        self.assertEqual(self.gui.FillRect.call_args.args[1], (0, 0, HUD_WIDTH, HUD_XYZ_HEIGHT))
        texts = {call.args[1]: call.args[3] for call in self.gui.DrawText.call_args_list}
        self.assertEqual(texts['X 30.0'], (8, 32, 92, 53))
        self.assertEqual(texts['Y 20.0'], (96, 32, 180, 53))
        self.assertEqual(texts['Z 42.5'], (184, 32, 268, 53))
        self.assertEqual(texts['运行中'][1], 55)   # 状态行从 33 下移到 55
        for value, center in (('1/3', 87), ('4/5', 113), ('剩余约8分钟', 139)):
            left, top, right, bottom = texts[value]
            self.assertEqual(left, 180)
            self.assertEqual((top + bottom) / 2, center)
        for call in self.gui.DrawText.call_args_list:
            left, top, right, bottom = call.args[3]
            self.assertTrue(0 <= left < right <= HUD_WIDTH)
            self.assertTrue(0 <= top < bottom <= HUD_XYZ_HEIGHT)
        for call in self.gui.Polyline.call_args_list:
            self.assertTrue(all(0 <= x < HUD_WIDTH and 0 <= y < HUD_XYZ_HEIGHT
                                for x, y in call.args[1]))
        for call in self.gui.Ellipse.call_args_list:
            left, top, right, bottom = call.args[1:]
            self.assertTrue(0 <= left < right <= HUD_WIDTH)
            self.assertTrue(0 <= top < bottom <= HUD_XYZ_HEIGHT)

    def test_default_paint_stays_140_without_xyz_text(self):
        self.window.show(hud_fixture.GEOMETRY, HudState())
        self.window._paint(9999)
        self.assertEqual(self.gui.FillRect.call_args.args[1], (0, 0, HUD_WIDTH, HUD_HEIGHT))
        texts = [call.args[1] for call in self.gui.DrawText.call_args_list]
        self.assertFalse(any(str(value).startswith('Z ') for value in texts))
        for call in self.gui.DrawText.call_args_list:
            self.assertTrue(call.args[3][3] <= HUD_HEIGHT)


if __name__ == '__main__':
    unittest.main()