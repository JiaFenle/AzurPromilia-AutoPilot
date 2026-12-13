"""常驻 YOLO 识别：真实 OpenVINO 模型 + 距离 OCR + 方向/面板的冒烟测试。

模型未导出时跳过；不训练、不写任何数据。
"""
import glob
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.perception import yolo_buoy

ROOT = Path(__file__).resolve().parents[1]
FRAMES = sorted(glob.glob(str(ROOT / 'debug_frames' / '*' / '*.png')))


@pytest.mark.skipif(not yolo_buoy.model_path().is_file(), reason='YOLO OpenVINO 模型未导出')
def test_detect_yolo_returns_boxes_inside_real_frame():
    assert FRAMES, '需要 debug_frames 里至少一张真实帧'
    frame = cv2.imread(FRAMES[0])
    assert frame is not None
    height, width = frame.shape[:2]
    detections = yolo_buoy.detect_yolo(frame)
    assert isinstance(detections, list)
    for detection in detections:
        assert detection['class_name'] in yolo_buoy.CLASS_NAMES.values()
        assert 0.25 <= detection['conf'] <= 1.0
        x1, y1, x2, y2 = detection['box']
        assert 0 <= x1 < x2 <= width
        assert 0 <= y1 < y2 <= height


@pytest.mark.skipif(not yolo_buoy.model_path().is_file(), reason='YOLO OpenVINO 模型未导出')
def test_detect_adds_direction_and_distance_fields():
    frame = cv2.imread(FRAMES[0])
    targets = yolo_buoy.detect(frame)
    assert isinstance(targets, list) and targets, '首帧应至少检测到一个目标'
    for target in targets:
        assert target['direction'] in ('前', '右前', '右', '右后', '后', '左后', '左', '左前')
        assert 'distance' in target


@pytest.mark.skipif(not yolo_buoy.model_path().is_file(), reason='YOLO OpenVINO 模型未导出')
def test_read_distance_from_synthetic_strip_on_real_frame():
    frame = cv2.imread(FRAMES[0])
    detections = yolo_buoy.detect_yolo(frame)
    if not detections:
        pytest.skip('首帧没有检测框，无法放置距离文字')
    x1, y1, x2, y2 = detections[0]['box']
    height, width = frame.shape[:2]
    cx = (x1 + x2) // 2
    x0 = max(0, cx - yolo_buoy.DISTANCE_STRIP_HALF_W)
    x3 = min(width, cx + yolo_buoy.DISTANCE_STRIP_HALF_W)
    y3 = min(height, y2 + yolo_buoy.DISTANCE_STRIP_H)
    annotated = frame.copy()
    cv2.rectangle(annotated, (x0, y2), (x3, y3), (0, 0, 0), -1)
    cv2.putText(annotated, '144m', (x0 + 3, y2 + 27), cv2.FONT_HERSHEY_SIMPLEX,
                0.9, (255, 255, 255), 2, cv2.LINE_AA)
    assert yolo_buoy.read_distance(annotated, (x1, y1, x2, y2)) == 144


def test_direction_for_box_uses_ellipse_geometry():
    from src.image.waypoint_buoy import CX, CY, RX, RY
    centered = (CX - 10, CY - 10, CX + 10, CY + 10)
    right = (CX + RX // 2 - 10, CY - 10, CX + RX // 2 + 10, CY + 10)
    below = (CX - 10, CY + RY // 2 - 10, CX + 10, CY + RY // 2 + 10)
    assert yolo_buoy.direction_for_box(centered)[0] == '前'
    assert yolo_buoy.direction_for_box(right)[0] == '右'
    assert yolo_buoy.direction_for_box(below)[0] == '后'


def test_panel_label_formats_distance_and_placeholder():
    assert yolo_buoy.panel_label(
        {'class_label': '奇波浮标', 'direction': '前', 'distance': 144}) == '奇波浮标 前 144m'
    assert yolo_buoy.panel_label(
        {'class_label': '蛋浮标', 'direction': '右后', 'distance': 26}) == '蛋浮标 右后 26m'
    assert yolo_buoy.panel_label(
        {'class_label': '怪物血条', 'direction': '前', 'distance': None}) == '怪物血条 前 -'


def test_publish_writes_yolo_boxes_and_left_panel(monkeypatch):
    captured = {}

    class _Overlay:
        def set_enabled(self, enabled):
            captured['enabled'] = enabled

        def update_layer(self, layer, boxes, **kwargs):
            captured[layer] = [box.label for box in boxes]
            captured['frame_size'] = kwargs.get('frame_size')

    monkeypatch.setattr('src.perception.debug_overlay.get_debug_overlay', lambda: _Overlay())
    worker = yolo_buoy.YoloDisplayWorker(False)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    worker._publish([
        {'class_name': 'buoy_kibo', 'class_label': '奇波浮标', 'conf': 0.86,
         'box': (100, 200, 140, 240), 'direction': '前', 'distance': 144},
        {'class_name': 'hp_bar', 'class_label': '怪物血条', 'conf': 0.55,
         'box': (500, 300, 640, 306), 'direction': '右', 'distance': None},
    ], frame)
    assert captured['enabled'] is True
    assert captured['yolo_status'] == ['奇波浮标 前 144m', '怪物血条 右 -']
    assert len(captured['yolo_boxes']) == 2
    assert captured['frame_size'] == (1920, 1080)


def test_letterbox_keeps_aspect_ratio_and_maps_back():
    frame = np.zeros((720, 1280, 3), np.uint8)
    canvas, scale, pad_x, pad_y = yolo_buoy.letterbox(frame)
    assert canvas.shape == (960, 960, 3)
    assert scale == pytest.approx(0.75)
    assert (pad_x, pad_y) == (0, 210)


def test_parse_distance_rejects_milliseconds():
    assert yolo_buoy.parse_distance('144m') == 144
    assert yolo_buoy.parse_distance('26 m') == 26
    assert yolo_buoy.parse_distance('161ms') is None
    assert yolo_buoy.parse_distance('12345m') is None


def test_disabled_worker_has_no_thread_or_queue():
    worker = yolo_buoy.YoloDisplayWorker(False)
    assert worker.submit(np.zeros((1080, 1920, 3), np.uint8)) is False
    assert worker._queue is None and worker._thread is None
