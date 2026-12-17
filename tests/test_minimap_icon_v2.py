"""v2 小地图 CNN：移植预处理合同、真实 IR 推理与运行时接线。

真实模型/验证图缺失时跳过对应用例；不连接游戏、不启动捕获。
"""
from pathlib import Path
import json
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.perception.roi_channels import CHANNEL_NAMES, ROI_SIZE, to_channels
from src.perception.roi_features import FEATURE_DIM, describe_roi

ROOT = Path(__file__).resolve().parents[1]
MODEL_XML = ROOT / 'assets/map/special_kibo_cnn_v2.xml'
INT8_MODEL_XML = ROOT / 'assets/map/special_kibo_cnn_v2_int8.xml'
VALIDATION = Path('D:/APAP-cnn-datasets/validation_20261210')
MINIMAP_ORIGIN = (34, 13)


def pasted_frame(minimap_path):
    image = cv2.imread(str(minimap_path), cv2.IMREAD_COLOR)
    if image is None:
        raise unittest.SkipTest(f'无法读取验证图：{minimap_path}')
    if image.shape[:2] != (220, 220):
        image = cv2.resize(image, (220, 220), interpolation=cv2.INTER_AREA)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    x, y = MINIMAP_ORIGIN
    frame[y:y+220, x:x+220] = image
    return frame


class RoiPortContracts(unittest.TestCase):
    def test_channels_shape_dtype_and_finite(self):
        roi = np.zeros((96, 128, 3), np.uint8)
        roi[20:70, 30:90] = (30, 60, 180)
        channels = to_channels(roi)
        self.assertEqual(channels.shape, (10, ROI_SIZE, ROI_SIZE))
        self.assertEqual(channels.dtype, np.float32)
        self.assertTrue(np.isfinite(channels).all())
        self.assertGreaterEqual(float(channels.min()), 0.0)
        self.assertLessEqual(float(channels.max()), 1.0)
        self.assertEqual(len(CHANNEL_NAMES), 10)

    def test_descriptor_shape_dtype_and_finite(self):
        roi = np.zeros((128, 128, 3), np.uint8)
        cv2.circle(roi, (64, 64), 9, (220, 80, 175), -1)
        channels = to_channels(roi)
        descriptor = describe_roi(roi, channels)
        self.assertEqual(descriptor.shape, (FEATURE_DIM,))
        self.assertEqual(descriptor.dtype, np.float32)
        self.assertTrue(np.isfinite(descriptor).all())
        self.assertEqual(to_channels(roi).shape, (10, ROI_SIZE, ROI_SIZE))


class MinimapIconV2RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not MODEL_XML.is_file():
            raise unittest.SkipTest(f'v2 模型不存在：{MODEL_XML}')
        from src.perception.minimap_icon_v2 import MinimapIconV2Detector
        cls.detector = MinimapIconV2Detector(MODEL_XML, min_interval_seconds=0.0)

    def test_blank_frame_returns_empty_without_crashing(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        self.assertEqual(self.detector.detect(frame, world_visible=True), [])
        self.assertEqual(self.detector.last_diagnostics['accepted'], 0)
        self.assertEqual(self.detector.detect(frame, world_visible=False), [])

    def test_throttle_returns_empty_and_sets_flag(self):
        detector = self.detector
        previous_interval = detector.min_interval_seconds
        detector.min_interval_seconds = 0.5
        detector._throttle_active = True
        detector._last_inference_at = time.perf_counter()
        try:
            frame = np.zeros((1080, 1920, 3), np.uint8)
            self.assertEqual(detector.detect(frame, world_visible=True), [])
            self.assertTrue(detector.last_diagnostics['throttled'])
        finally:
            detector._throttle_active = False
            detector._last_inference_at = None
            detector.min_interval_seconds = previous_interval

    def test_real_special_minimap_is_detected(self):
        labels = VALIDATION / 'labels.jsonl'
        if not labels.is_file():
            raise unittest.SkipTest(f'验证集不存在：{labels}')
        rows = [json.loads(line) for line in labels.read_text(encoding='utf-8').splitlines()
                if line.strip()]
        special = next(row for row in rows
                       if row.get('kind') == 'minimap' and row.get('label') == 'special_kibo')
        frame = pasted_frame(VALIDATION / 'images' / special['file'])
        found = self.detector.detect(frame, world_visible=True)
        self.assertTrue(found, self.detector.last_diagnostics)
        self.assertTrue(all(0.0 <= icon.confidence <= 1.0 for icon in found))

    def test_false_positive_minimaps_do_not_produce_specials(self):
        labels = VALIDATION / 'labels.jsonl'
        if not labels.is_file():
            raise unittest.SkipTest(f'验证集不存在：{labels}')
        rows = [json.loads(line) for line in labels.read_text(encoding='utf-8').splitlines()
                if line.strip()]
        false_positives = [row for row in rows
                           if row.get('kind') == 'minimap' and row.get('label') == 'false_positive']
        self.assertEqual(len(false_positives), 3)
        for row in false_positives:
            with self.subTest(file=row['file']):
                frame = pasted_frame(VALIDATION / 'images' / row['file'])
                found = self.detector.detect(frame, world_visible=True)
                self.assertEqual(found, [], self.detector.last_diagnostics)

    def test_experimental_wiring_reports_effective_model(self):
        from src.image.actual_special_kibo import ActualSpecialKiboDetector
        detector = ActualSpecialKiboDetector(
            ROOT / 'assets/map/special_kibo_core8_source.png', variant='experimental')
        status = detector.status
        self.assertTrue(detector.cnn_enabled)
        self.assertEqual(status['effective'], 'minimap_icon_v2')
        self.assertEqual(status['version'], 'minimap-icon-v2')
        self.assertEqual(len(status['model_sha256']), 64)
        self.assertEqual(list(status['classes']), ['egg', 'special_kibo', 'other_icon', 'background'])
        self.assertEqual(status['scales'], [128, 96, 80])
        self.assertEqual(status['objectness_threshold'], 0.5)

    def test_experimental_missing_files_fall_back_to_existing_with_reason(self):
        from src.image.actual_special_kibo import ActualSpecialKiboDetector
        missing = Path('unused') / 'special_kibo_cnn_v2.xml'
        with patch('src.image.actual_special_kibo._experimental_paths',
                   return_value=(missing, missing.with_suffix('.bin'))):
            detector = ActualSpecialKiboDetector(
                ROOT / 'assets/map/special_kibo_core8_source.png', variant='experimental')
        status = detector.status
        self.assertTrue(detector.cnn_enabled)
        self.assertEqual(status['effective'], 'cnn4_special_only')
        self.assertIn('回退现有模型', status['reason'])
        self.assertIn('error', status)


    def test_experimental_load_failure_falls_back_to_existing_with_error(self):
        from tempfile import TemporaryDirectory
        from src.image.actual_special_kibo import ActualSpecialKiboDetector
        with TemporaryDirectory() as directory:
            root = Path(directory)
            xml = root / 'special_kibo_cnn_v2.xml'
            binary = root / 'special_kibo_cnn_v2.bin'
            xml.write_bytes(b'not-an-ir')
            binary.write_bytes(b'not-weights')
            with patch('src.image.actual_special_kibo._experimental_paths',
                       return_value=(xml, binary)):
                detector = ActualSpecialKiboDetector(
                    ROOT / 'assets/map/special_kibo_core8_source.png', variant='experimental')
        status = detector.status
        self.assertTrue(detector.cnn_enabled)
        self.assertEqual(status['effective'], 'cnn4_special_only')
        self.assertIn('加载失败', status['reason'])
        self.assertTrue(status.get('error'))


class MinimapIconV2Int8RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not INT8_MODEL_XML.is_file():
            raise unittest.SkipTest(f'INT8 模型不存在：{INT8_MODEL_XML}')
        from src.perception.minimap_icon_v2 import MinimapIconV2Detector
        cls.detector = MinimapIconV2Detector(INT8_MODEL_XML, precision='int8',
                                             min_interval_seconds=0.0)

    def test_precision_and_version(self):
        self.assertEqual(self.detector.precision, 'int8')
        self.assertEqual(self.detector.VERSION, 'minimap-icon-v2-int8')
        self.assertEqual(len(self.detector.model_sha256), 64)

    def test_invalid_precision_is_rejected(self):
        from src.perception.minimap_icon_v2 import MinimapIconV2Detector
        with self.assertRaises(ValueError):
            MinimapIconV2Detector(INT8_MODEL_XML, precision='fp16')

    def test_blank_frame_returns_empty_without_crashing(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        self.assertEqual(self.detector.detect(frame, world_visible=True), [])
        self.assertEqual(self.detector.last_diagnostics['accepted'], 0)
        self.assertEqual(self.detector.detect(frame, world_visible=False), [])

    def test_real_special_minimap_is_detected(self):
        labels = VALIDATION / 'labels.jsonl'
        if not labels.is_file():
            raise unittest.SkipTest(f'验证集不存在：{labels}')
        rows = [json.loads(line) for line in labels.read_text(encoding='utf-8').splitlines()
                if line.strip()]
        special = next(row for row in rows
                       if row.get('kind') == 'minimap' and row.get('label') == 'special_kibo')
        frame = pasted_frame(VALIDATION / 'images' / special['file'])
        found = self.detector.detect(frame, world_visible=True)
        self.assertTrue(found, self.detector.last_diagnostics)

    def test_false_positive_minimaps_do_not_produce_specials(self):
        labels = VALIDATION / 'labels.jsonl'
        if not labels.is_file():
            raise unittest.SkipTest(f'验证集不存在：{labels}')
        rows = [json.loads(line) for line in labels.read_text(encoding='utf-8').splitlines()
                if line.strip()]
        false_positives = [row for row in rows
                           if row.get('kind') == 'minimap' and row.get('label') == 'false_positive']
        self.assertEqual(len(false_positives), 3)
        for row in false_positives:
            with self.subTest(file=row['file']):
                frame = pasted_frame(VALIDATION / 'images' / row['file'])
                found = self.detector.detect(frame, world_visible=True)
                self.assertEqual(found, [], self.detector.last_diagnostics)

    def test_int8_wiring_reports_effective_model(self):
        from src.image.actual_special_kibo import ActualSpecialKiboDetector
        detector = ActualSpecialKiboDetector(
            ROOT / 'assets/map/special_kibo_core8_source.png', variant='experimental_int8')
        status = detector.status
        self.assertTrue(detector.cnn_enabled)
        self.assertEqual(status['effective'], 'minimap_icon_v2_int8')
        self.assertEqual(status['version'], 'minimap-icon-v2-int8')
        self.assertEqual(status['precision'], 'int8')
        self.assertEqual(len(status['model_sha256']), 64)

    def test_int8_missing_files_fall_back_to_existing_with_reason(self):
        from src.image.actual_special_kibo import ActualSpecialKiboDetector
        missing = Path('unused') / 'special_kibo_cnn_v2_int8.xml'
        with patch('src.image.actual_special_kibo._int8_paths',
                   return_value=(missing, missing.with_suffix('.bin'))):
            detector = ActualSpecialKiboDetector(
                ROOT / 'assets/map/special_kibo_core8_source.png', variant='experimental_int8')
        status = detector.status
        self.assertTrue(detector.cnn_enabled)
        self.assertEqual(status['effective'], 'cnn4_special_only')
        self.assertIn('回退现有模型', status['reason'])
        self.assertIn('error', status)

    def test_int8_load_failure_falls_back_to_existing_with_error(self):
        from tempfile import TemporaryDirectory
        from src.image.actual_special_kibo import ActualSpecialKiboDetector
        with TemporaryDirectory() as directory:
            root = Path(directory)
            xml = root / 'special_kibo_cnn_v2_int8.xml'
            binary = root / 'special_kibo_cnn_v2_int8.bin'
            xml.write_bytes(b'not-an-ir')
            binary.write_bytes(b'not-weights')
            with patch('src.image.actual_special_kibo._int8_paths',
                       return_value=(xml, binary)):
                detector = ActualSpecialKiboDetector(
                    ROOT / 'assets/map/special_kibo_core8_source.png', variant='experimental_int8')
        status = detector.status
        self.assertTrue(detector.cnn_enabled)
        self.assertEqual(status['effective'], 'cnn4_special_only')
        self.assertIn('加载失败', status['reason'])
        self.assertTrue(status.get('error'))


class VariantSelectionContracts(unittest.TestCase):
    def test_preference_and_env_resolution_order(self):
        from tempfile import TemporaryDirectory
        from src.image.actual_special_kibo import ActualSpecialKiboDetector
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'config' / 'ui_preferences.json'
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({'special_icon_model': 'experimental'}), encoding='utf-8')
            template = root / 'assets' / 'map' / 'special_kibo_core8_source.png'
            template.parent.mkdir(parents=True)
            with patch.dict('os.environ', {'APAP_SPECIAL_ICON_DETECTOR': ''}):
                self.assertEqual(
                    ActualSpecialKiboDetector._resolve_variant(None, template, None), 'profile_v1')
            config.write_text(json.dumps({
                'special_icon_model': 'experimental',
                'profile_v1_default_migrated': True,
            }), encoding='utf-8')
            with patch.dict('os.environ', {'APAP_SPECIAL_ICON_DETECTOR': ''}):
                self.assertEqual(
                    ActualSpecialKiboDetector._resolve_variant(None, template, None), 'experimental')
            with patch.dict('os.environ', {'APAP_SPECIAL_ICON_DETECTOR': 'existing'}):
                self.assertEqual(
                    ActualSpecialKiboDetector._resolve_variant(None, template, None), 'existing')
            self.assertEqual(
                ActualSpecialKiboDetector._resolve_variant('experimental', template, None),
                'experimental')
            self.assertEqual(
                ActualSpecialKiboDetector._resolve_variant('experimental_int8', template, None),
                'experimental_int8')
            with patch.dict('os.environ', {'APAP_SPECIAL_ICON_DETECTOR': 'experimental_int8'}):
                self.assertEqual(
                    ActualSpecialKiboDetector._resolve_variant(None, template, None),
                    'experimental_int8')
            self.assertEqual(
                ActualSpecialKiboDetector._resolve_variant(None, template, 'explicit.npz'),
                'existing')

    def test_cpu_compile_options_limit_threads_and_streams(self):
        from src.perception.minimap_icon_v2 import _cpu_compile_options

        f32 = _cpu_compile_options('CPU', 'f32')
        self.assertEqual(f32['PERFORMANCE_HINT'], 'LATENCY')
        self.assertEqual(f32['INFERENCE_PRECISION_HINT'], 'f32')
        self.assertEqual(f32['NUM_STREAMS'], '1')
        self.assertTrue(1 <= f32['INFERENCE_NUM_THREADS'] <= 4)

        int8 = _cpu_compile_options('CPU', 'int8')
        self.assertNotIn('INFERENCE_PRECISION_HINT', int8)
        self.assertEqual(int8['NUM_STREAMS'], '1')


if __name__ == '__main__':
    unittest.main()