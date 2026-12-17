import unittest
from types import SimpleNamespace

from src.map.patrol_routes import validate_route
from src.tasks.combat_farm import DEFAULT_FARM_ACTIONS, execute_farm_action, normalize_farm_actions


class _FakeClock:
    def __init__(self):
        self.t = 100.0

    def perf_counter(self):
        return self.t

    def sleep(self, dt):
        self.t += max(0.0, float(dt))


class _FakeFlight:
    def __init__(self, clock):
        self.clock = clock
        self.events = []
        self.released = 0

    def release_all(self):
        self.released += 1

    def camera_yaw(self, pixels, *, screen_guard=None):
        if callable(screen_guard):
            screen_guard()
        self.events.append(('yaw', int(pixels)))

    def start_direction(self, key, *, screen_guard=None):
        if callable(screen_guard):
            screen_guard()
        self.events.append(('move_start', key))
        return True

    def stop_direction(self):
        self.events.append(('move_stop', None))

    def hold(self, key, duration, *, screen_guard=None):
        if callable(screen_guard):
            screen_guard()
        self.events.append(('key', key))
        self.clock.sleep(duration)


class TestV81CombatFarm(unittest.TestCase):
    def test_route_schema_roundtrip_combat_fields(self):
        raw = {
            'id': 'farm-test',
            'name': '蝴蝶刷怪测试',
            'actions_version': 1,
            'waypoints': [
                {'id': 'w0', 'x': -1219.1, 'y': 824.4, 'name': '起点', 'ground_arrival': True, 'actions': []},
                {
                    'id': 'w1', 'x': -1140.0, 'y': 545.0, 'name': '聚集区', 'ground_arrival': True,
                    'must_reach': True, 'actions': [],
                    'farm_seconds': 18.0, 'farm_mode': 'orbit',
                    'farm_actions': ['e', 'r', 'lmb', 'lmb'], 'farm_target': '浮蝶 / 幻蝶',
                },
            ],
        }
        parsed = validate_route(raw)
        out = parsed.to_dict()
        w1 = out['waypoints'][1]
        self.assertEqual(w1['farm_seconds'], 18.0)
        self.assertEqual(w1['farm_mode'], 'orbit')
        self.assertEqual(w1['farm_actions'], ['e', 'r', 'lmb', 'lmb'])
        self.assertEqual(w1['farm_target'], '浮蝶 / 幻蝶')

    def test_orbit_mode_loops_default_e_r_lmb_and_moves(self):
        clk = _FakeClock()
        flight = _FakeFlight(clk)
        clicks = []
        pixel_clicks = []
        task = SimpleNamespace(
            _flight=flight,
            _patrol_budget=lambda: None,
            click=lambda x, y: pixel_clicks.append((x, y)),
            click_relative=lambda rx, ry: clicks.append((rx, ry)),
        )
        res = execute_farm_action(
            task, seconds=2.5, mode='orbit', actions=list(DEFAULT_FARM_ACTIONS),
            target='浮蝶', clock=clk.perf_counter, sleeper=clk.sleep,
        )
        self.assertTrue(res.ok)
        self.assertGreaterEqual(res.cycles, 1)
        self.assertGreater(len(clicks), 0)
        self.assertEqual(clicks[0], (0.5, 0.5))
        self.assertEqual(pixel_clicks, [])
        keys = [v for k, v in flight.events if k == 'key']
        self.assertIn('e', keys)
        self.assertIn('r', keys)
        self.assertTrue(any(k == 'move_start' for k, _ in flight.events))
        self.assertTrue(any(k == 'yaw' for k, _ in flight.events))
        self.assertGreaterEqual(flight.released, 2)

    def test_spot_mode_custom_action_loop_without_orbit_walk(self):
        clk = _FakeClock()
        flight = _FakeFlight(clk)
        clicks = []
        task = SimpleNamespace(
            _flight=flight,
            _patrol_budget=lambda: None,
            click_relative=lambda rx, ry: clicks.append((rx, ry)),
        )
        res = execute_farm_action(
            task, seconds=1.5, mode='spot', actions=['lmb', 'e', 'r'],
            target='幻蝶', clock=clk.perf_counter, sleeper=clk.sleep,
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.action_sequence, ['lmb', 'e', 'r'])
        self.assertFalse(any(k == 'move_start' for k, _ in flight.events))
        self.assertGreater(len(clicks), 0)

    def test_guard_interrupt_releases_all_keys(self):
        clk = _FakeClock()
        flight = _FakeFlight(clk)
        calls = {'n': 0}

        def guard():
            calls['n'] += 1
            if calls['n'] >= 4:
                raise RuntimeError('guard_stop')

        task = SimpleNamespace(_flight=flight, _patrol_budget=lambda: None, click_relative=lambda rx, ry: None)
        with self.assertRaises(RuntimeError):
            execute_farm_action(
                task, seconds=10.0, mode='orbit', screen_guard=guard,
                clock=clk.perf_counter, sleeper=clk.sleep,
            )
        self.assertGreaterEqual(flight.released, 2)

    def test_screen_guard_false_aborts_and_returns_not_ok(self):
        clk = _FakeClock()
        flight = _FakeFlight(clk)
        clicks = []
        task = SimpleNamespace(
            _flight=flight,
            _patrol_budget=lambda: None,
            click_relative=lambda rx, ry: clicks.append((rx, ry)),
        )
        res = execute_farm_action(
            task, seconds=5.0, mode='orbit', screen_guard=lambda: False,
            clock=clk.perf_counter, sleeper=clk.sleep,
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.reason, 'screen_guard_rejected')
        self.assertEqual(res.actions_executed, 0)
        self.assertEqual(clicks, [])
        self.assertGreaterEqual(flight.released, 2)

    def test_input_rejection_returns_not_ok_without_counting_action(self):
        clk = _FakeClock()
        flight = _FakeFlight(clk)
        flight.hold = lambda key, duration, screen_guard=None: False
        task = SimpleNamespace(
            _flight=flight,
            _patrol_budget=lambda: None,
            click_relative=lambda rx, ry: True,
        )
        res = execute_farm_action(
            task, seconds=5.0, mode='spot', actions=['e', 'lmb'],
            clock=clk.perf_counter, sleeper=clk.sleep,
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.reason, 'input_rejected')
        self.assertEqual(res.actions_executed, 0)
        self.assertGreaterEqual(flight.released, 2)

    def test_outer_patrol_waypoint_farm_does_not_mark_done_on_guard_reject(self):
        import tempfile
        from pathlib import Path
        from src.map.wasd_navigation import NavigationError
        from src.tasks.onetime.special_kibo_scan_task import SpecialKiboScanTask

        clk = _FakeClock()
        flight = _FakeFlight(clk)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            task = SpecialKiboScanTask.__new__(SpecialKiboScanTask)
            task._flight = flight
            task._first_report = {}
            task._patrol_ground_guard = lambda: False
            task._patrol_budget = lambda: None
            task._first_stage = lambda msg: None
            task.logs = []
            task.log_info = lambda msg, **kw: task.logs.append(msg)
            task.click_relative = lambda rx, ry: True
            # Override storage_root property via subclass for test isolation
            class _StubTask(SpecialKiboScanTask):
                @property
                def storage_root(self):
                    return root
            task.__class__ = _StubTask

            entry = {'name': '蝴蝶聚集区', 'farm_seconds': 5.0, 'farm_mode': 'orbit'}
            with self.assertRaises(NavigationError):
                task._patrol_waypoint_farm(entry, 1)
            self.assertNotIn(1, getattr(task, '_patrol_farm_done', set()))
            recs = task._first_report.get('farm_actions', [])
            self.assertEqual(len(recs), 1)
            self.assertFalse(recs[0]['ok'])
            self.assertEqual(recs[0]['reason'], 'screen_guard_rejected')
            self.assertEqual(recs[0]['actions_executed'], 0)
            self.assertTrue(any('未完成转圈刷怪' in m for m in task.logs))
            self.assertFalse(any(' 完成转圈刷怪' in m for m in task.logs))

    def test_normalize_farm_actions_aliases(self):
        self.assertEqual(normalize_farm_actions(['左键', 'E', 'R', 'invalid']), ('lmb', 'e', 'r'))


class TestPartyDeathRecovery(unittest.TestCase):
    def _mk_party(self, hp1: float, hp2: float, hp3: float):
        from src.perception.combat_target import PartySlotStatus
        return [
            PartySlotStatus(slot=1, hp_ratio=hp1, r_charge=0.0, q_charge=0.0),
            PartySlotStatus(slot=2, hp_ratio=hp2, r_charge=0.0, q_charge=0.0),
            PartySlotStatus(slot=3, hp_ratio=hp3, r_charge=0.0, q_charge=0.0),
        ]

    def test_one_person_squad_never_false_triggers_partial_death(self):
        from src.tasks.farm_route_runner import PartyDeathTracker

        tr = PartyDeathTracker(death_retry_count=1)
        obs_alive = tr.observe(self._mk_party(0.95, 0.0, 0.0))
        self.assertEqual(obs_alive['status'], 'ok')
        self.assertEqual(tr.seen_alive_slots, {1})

        obs_dead = tr.observe(self._mk_party(0.0, 0.0, 0.0))
        self.assertEqual(obs_dead['status'], 'full_wipe')
        self.assertEqual(obs_dead['squad_size'], 1)

    def test_two_person_squad_full_wipe_beats_partial_threshold_2(self):
        from src.tasks.farm_route_runner import PartyDeathTracker

        tr = PartyDeathTracker(death_retry_count=2)
        self.assertEqual(tr.observe(self._mk_party(0.9, 0.85, 0.0))['status'], 'ok')
        self.assertEqual(tr.seen_alive_slots, {1, 2})

        obs_one = tr.observe(self._mk_party(0.9, 0.0, 0.0))
        self.assertEqual(obs_one['status'], 'ok')
        self.assertTrue(tr.is_slot_dead(2))
        self.assertFalse(tr.is_slot_dead(1))
        self.assertFalse(tr.is_slot_dead(3))

        # 两人队两人全倒：即使阈值设为2，也必须按全灭走「复苏」而非部分阵亡传送
        obs_both = tr.observe(self._mk_party(0.0, 0.0, 0.0))
        self.assertEqual(obs_both['status'], 'full_wipe')

    def test_three_person_squad_thresholds_and_full_wipe(self):
        from src.tasks.farm_route_runner import PartyDeathTracker

        tr0 = PartyDeathTracker(death_retry_count=0)
        tr0.observe(self._mk_party(1.0, 1.0, 1.0))
        self.assertEqual(tr0.observe(self._mk_party(1.0, 0.0, 0.0))['status'], 'ok')
        self.assertEqual(tr0.observe(self._mk_party(0.0, 0.0, 0.0))['status'], 'full_wipe')

        tr1 = PartyDeathTracker(death_retry_count=1)
        tr1.observe(self._mk_party(1.0, 1.0, 1.0))
        obs1 = tr1.observe(self._mk_party(1.0, 0.0, 0.8))
        self.assertEqual(obs1['status'], 'partial_death')
        self.assertEqual(obs1['dead_slots'], {2})

        tr2 = PartyDeathTracker(death_retry_count=2)
        tr2.observe(self._mk_party(1.0, 1.0, 1.0))
        self.assertEqual(tr2.observe(self._mk_party(1.0, 0.0, 0.8))['status'], 'ok')
        obs2 = tr2.observe(self._mk_party(0.0, 0.0, 0.8))
        self.assertEqual(obs2['status'], 'partial_death')
        self.assertEqual(obs2['dead_slots'], {1, 2})

    def test_revive_button_ocr_matcher_real_coordinates(self):
        from src.tasks.farm_route_runner import _find_revive_button_in_ocr_boxes

        boxes = [
            SimpleNamespace(name='CHALLENGE FAILED', x=662, y=274, width=592, height=56, confidence=0.96),
            SimpleNamespace(name='通过以下途径提升队伍实力', x=848, y=431, width=246, height=26, confidence=1.0),
            SimpleNamespace(name='复苏', x=920, y=782, width=46, height=30, confidence=1.0),
        ]
        pos = _find_revive_button_in_ocr_boxes(boxes, 1920, 1080)
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos[0], (920 + 23) / 1920.0, places=3)
        self.assertAlmostEqual(pos[1], (782 + 15) / 1080.0, places=3)

        # 非居中低置信度且无锚点不应误点
        false_boxes = [
            SimpleNamespace(name='复苏', x=100, y=100, width=40, height=25, confidence=0.70),
        ]
        self.assertIsNone(_find_revive_button_in_ocr_boxes(false_boxes, 1920, 1080))

    def test_nearest_healing_tp_excludes_bosses_and_checks_one_hop(self):
        from src.map.map_data import WorldMap
        from src.tasks.farm_route_runner import _is_route_start_healing_tp, _pick_nearest_healing_tp

        world = WorldMap(
            name='测试地图',
            boundary=[(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0), (0.0, 1000.0)],
            teleports=[
                {'name': '近处简易星脉', 'x': 200.0, 'y': 200.0, 'kind': '简易星脉'},
                {'name': '远处星脉节点', 'x': 800.0, 'y': 800.0, 'kind': '星脉节点'},
            ],
            bosses=[
                {'name': '超近Boss传送点', 'x': 105.0, 'y': 105.0},
            ],
        )
        nearest = _pick_nearest_healing_tp((100.0, 100.0), world)
        self.assertIsNotNone(nearest)
        self.assertEqual(nearest['name'], '近处简易星脉')

        self.assertTrue(_is_route_start_healing_tp(
            {'x': 200.0, 'y': 200.0, 'departure_ref': {'x': 200.0, 'y': 200.0, 'kind': 'teleport'}},
            world,
        ))
        self.assertFalse(_is_route_start_healing_tp(
            {'x': 105.0, 'y': 105.0, 'departure_ref': {'x': 105.0, 'y': 105.0, 'kind': 'boss'}},
            world,
        ))
        # 即使 departure_ref 未标 boss，坐标命中 world.bosses 也要识别为非治疗点
        self.assertFalse(_is_route_start_healing_tp(
            {'x': 105.0, 'y': 105.0, 'departure_ref': {'x': 105.0, 'y': 105.0, 'kind': 'teleport'}},
            world,
        ))

    def test_death_retry_count_pref_and_route_clamping(self):
        import tempfile
        from pathlib import Path
        from src.map.shiny_global_prefs import apply_global_prefs_to_farm_profile, save_shiny_global_prefs

        with tempfile.TemporaryDirectory() as td:
            saved = save_shiny_global_prefs(Path(td), {'rotation': {'death_retry_count': 3}})
            self.assertEqual(saved['rotation']['death_retry_count'], 2)
            merged, _ = apply_global_prefs_to_farm_profile(Path(td), {})
            self.assertEqual(merged['death_retry_count'], 2)

            saved1 = save_shiny_global_prefs(Path(td), {'rotation': {'death_retry_count': 1}})
            self.assertEqual(saved1['rotation']['death_retry_count'], 1)

        raw = {
            'id': 'farm-death-clamp',
            'name': '阵亡重试校验',
            'actions_version': 1,
            'farm_profile': {'purpose': 'shiny', 'death_retry_count': 3},
            'waypoints': [
                {'id': 'w0', 'x': 0.0, 'y': 0.0, 'name': '起点', 'ground_arrival': True, 'actions': []},
                {'id': 'w1', 'x': 10.0, 'y': 10.0, 'name': '据点', 'ground_arrival': True, 'actions': []},
            ],
        }
        parsed = validate_route(raw).to_dict()
        self.assertEqual(parsed['farm_profile']['death_retry_count'], 2)


class TestSkillReadinessHardening(unittest.TestCase):
    def _mk_hud_frame(self, *, e_dimmed: bool, draw_center_stroke: bool) -> 'np.ndarray':
        import cv2
        import numpy as np

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        # 底部 Q/E/R 按键白标区，使 hud_visible=True
        frame[1035:1055, 1650:1670] = (255, 255, 255)
        frame[1035:1055, 1740:1760] = (255, 255, 255)

        # E 按钮中心 (0.9070*1920=1741, 0.9134*1080=986), rad≈38
        cx, cy, rad = int(round(1920 * 0.9070)), int(round(1080 * 0.9134)), int(round(1080 * 0.0356))
        if e_dimmed:
            # 暗罩低分位 V<=135，同时保留一定纹理标准差（>=22）
            cv2.circle(frame, (cx, cy), rad, (80, 70, 60), -1)
            cv2.circle(frame, (cx, cy), rad // 2, (165, 130, 95), 2)
        else:
            # 就绪亮图标（V>170 且有足够明暗纹理标准差 >= 22）
            cv2.circle(frame, (cx, cy), rad, (220, 195, 165), -1)
            cv2.circle(frame, (cx, cy), rad // 2, (95, 65, 55), 5)

        if draw_center_stroke:
            # 正中央纯白垂直数字笔画（高 ~16px，宽 ~5px，质心居中）
            cv2.rectangle(frame, (cx - 2, cy - 8), (cx + 2, cy + 8), (255, 255, 255), -1)
        return frame

    def test_e_button_brightness_diff_bright_vs_dimmed(self):
        from src.perception.combat_target import read_e_button_brightness

        f_bright = self._mk_hud_frame(e_dimmed=False, draw_center_stroke=False)
        f_dim = self._mk_hud_frame(e_dimmed=True, draw_center_stroke=True)
        vb = read_e_button_brightness(f_bright)
        vd = read_e_button_brightness(f_dim)
        self.assertIsNotNone(vb)
        self.assertIsNotNone(vd)
        self.assertGreater(vb - vd, 80.0)

    def test_e_skill_ocr_confirmation_and_zero_overhead_when_ready(self):
        from src.perception.combat_target import read_skill_readiness

        class _StubOcr:
            def __init__(self, text: str):
                self.text = text
                self.calls = 0

            def ocr(self, img, box=None):
                self.calls += 1
                if not self.text:
                    return []
                return [SimpleNamespace(name=self.text, confidence=0.95)]

        # 1) 亮图标就绪：绝不触发 OCR（零开销）
        f_ready = self._mk_hud_frame(e_dimmed=False, draw_center_stroke=False)
        ocr_ready = _StubOcr('6')
        rd_ready = read_skill_readiness(f_ready, ocr_engine=ocr_ready)
        self.assertTrue(rd_ready.hud_visible)
        self.assertTrue(rd_ready.e_ready)
        self.assertEqual(ocr_ready.calls, 0)

        # 2) 暗罩 + 中心白笔画 + OCR 识别到数字 "6" -> 确认冷却中 (False)
        f_cd = self._mk_hud_frame(e_dimmed=True, draw_center_stroke=True)
        ocr_digit = _StubOcr('6')
        rd_cd = read_skill_readiness(f_cd, ocr_engine=ocr_digit)
        self.assertFalse(rd_cd.e_ready)
        self.assertEqual(ocr_digit.calls, 1)

        # 3) 暗罩 + 中心白笔画 + OCR 识别为非数字图案文本 "E" -> 判为就绪避免误判冷却 (True)
        ocr_art = _StubOcr('E')
        rd_art = read_skill_readiness(f_cd, ocr_engine=ocr_art)
        self.assertTrue(rd_art.e_ready)
        self.assertEqual(ocr_art.calls, 1)


class TestOcrEngineModes(unittest.TestCase):
    def test_clean_windows_ocr_text_strips_cjk_spaces_keeps_english(self):
        from src.core.ocr import _clean_windows_ocr_text

        self.assertEqual(_clean_windows_ocr_text('复 苏'), '复苏')
        self.assertEqual(_clean_windows_ocr_text('星 脉 节 点'), '星脉节点')
        self.assertEqual(_clean_windows_ocr_text('CHALLENGE FAILED'), 'CHALLENGE FAILED')

    def test_hybrid_mode_uses_windows_first_and_falls_back_on_empty(self):
        import numpy as np
        from unittest.mock import patch
        from src.core.geometry import Box
        from src.core.ocr import OCREngine

        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        eng = OCREngine(engine_mode='hybrid')

        # 1) Windows OCR 命中：不初始化 ONNX，直接返回
        with patch.object(eng._win_ocr, 'recognize', return_value=[Box(10, 10, 40, 20, 0.92, '复苏')]):
            with patch.object(eng, 'initialize', side_effect=AssertionError('不应加载 ONNX')):
                out = eng.ocr(frame, match='复苏')
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].name, '复苏')
        self.assertEqual(eng.status['last_backend'], 'windows')

        # 2) Windows OCR 返回空：hybrid 模式下按需回退 ONNX
        class _FakeOnnx:
            def ocr(self, img):
                return [[[[[0, 0], [30, 0], [30, 15], [0, 15]], ('125m', 0.96)]]]

        def _fake_init(retry=False):
            eng._ocr_model = _FakeOnnx()
            eng._onnx_loaded_by_init = True
            eng._initialized = True
            return True

        with patch.object(eng._win_ocr, 'recognize', return_value=[]):
            with patch.object(eng, 'initialize', side_effect=_fake_init):
                out2 = eng.ocr(frame)
        self.assertEqual(len(out2), 1)
        self.assertEqual(out2[0].name, '125m')
        self.assertEqual(eng.status['last_backend'], 'onnx')

    def test_windows_mode_does_not_load_onnx_on_empty(self):
        import numpy as np
        from unittest.mock import patch
        from src.core.ocr import OCREngine

        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        eng = OCREngine(engine_mode='windows')
        with patch.object(eng._win_ocr, 'recognize', return_value=[]):
            with patch.object(eng, 'initialize', side_effect=AssertionError('windows 模式空结果不应加载 ONNX')):
                out = eng.ocr(frame)
        self.assertEqual(out, [])
        self.assertEqual(eng.status['last_backend'], 'windows')


if __name__ == '__main__':
    unittest.main()
