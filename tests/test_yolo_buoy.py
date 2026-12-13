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


def test_publish_panel_sits_above_hud_on_1080p(monkeypatch):
    """面板锚定游戏内 HUD：HUD 顶边 = height-HUD_XYZ_HEIGHT-HUD_MARGIN，其上留间距。"""
    from skibo.hud_model import HUD_MARGIN, HUD_XYZ_HEIGHT
    captured = {}

    class _Overlay:
        def set_enabled(self, enabled):
            captured['enabled'] = enabled

        def update_layer(self, layer, boxes, **kwargs):
            captured[layer] = boxes

    monkeypatch.setattr('src.perception.debug_overlay.get_debug_overlay', lambda: _Overlay())
    worker = yolo_buoy.YoloDisplayWorker(False)
    worker._publish([
        {'class_name': 'buoy_kibo', 'class_label': '奇波浮标', 'conf': 0.86,
         'box': (100, 200, 140, 240), 'direction': '前', 'distance': 144},
        {'class_name': 'hp_bar', 'class_label': '怪物血条', 'conf': 0.55,
         'box': (500, 300, 640, 306), 'direction': '右', 'distance': None},
    ], np.zeros((1080, 1920, 3), np.uint8))
    expected_top = 1080 - HUD_XYZ_HEIGHT - HUD_MARGIN - yolo_buoy.PANEL_HUD_GAP - yolo_buoy.PANEL_H
    assert expected_top == 864
    rows = captured['yolo_status']
    assert [box.y for box in rows] == [
        expected_top, expected_top + yolo_buoy.PANEL_H + yolo_buoy.PANEL_GAP]
    assert all(box.x == HUD_MARGIN == 12 for box in rows)


def test_publish_empty_detections_clears_status_panel(monkeypatch):
    captured = {}

    class _Overlay:
        def set_enabled(self, enabled):
            pass

        def update_layer(self, layer, boxes, **kwargs):
            captured[layer] = list(boxes)

    monkeypatch.setattr('src.perception.debug_overlay.get_debug_overlay', lambda: _Overlay())
    worker = yolo_buoy.YoloDisplayWorker(False)
    worker._publish([], np.zeros((1080, 1920, 3), np.uint8))
    assert captured['yolo_status'] == []
    assert captured['yolo_boxes'] == []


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


def test_worker_interval_accepts_ui_values():
    worker = yolo_buoy.YoloDisplayWorker(False)
    for value in (0.2, 0.3, 0.5, 1.0):
        worker.set_interval(value)
        assert worker.interval_s == value
    worker.set_interval(0.1)
    assert worker.interval_s == 0.2     # UI 最短 0.2 秒，低于下限按 0.2


def test_disabled_worker_has_no_thread_or_queue():
    worker = yolo_buoy.YoloDisplayWorker(False)
    assert worker.submit(np.zeros((1080, 1920, 3), np.uint8)) is False
    assert worker._queue is None and worker._thread is None


# ── 旧锚点 chevron 离屏判定并入 YOLO 面板 ──────────────────────

def _offscreen_chevron_frame():
    """构造旧锚点实测离屏场景：图标正下方 + 环带内亮薄荷绿 chevron。

    返回 (frame, 旧 ``_build_targets`` 结果)；不使用 OCR，直接复用旧测试帧画法。
    """
    from src.image import waypoint_buoy as wb

    icon_cx, icon_cy = wb.CX, wb.CY + wb.RY          # 椭圆正下方 -> 方向「后」
    text_box = (icon_cx - 25, icon_cy + wb.ICON_OFFSET_Y - 10, 50, 20)
    frame = np.zeros((wb.BASE_H, wb.BASE_W, 3), np.uint8)
    # 图标本体：白底 + 紫色块 -> 旧分类器判为「奇波」
    frame[icon_cy - 15:icon_cy + 16, icon_cx - 15:icon_cx + 16] = (255, 255, 255)
    purple = np.full((10, 10, 3), (145, 120, 180), np.uint8)   # HSV 紫
    frame[icon_cy - 15:icon_cy - 5, icon_cx - 15:icon_cx - 5] = cv2.cvtColor(
        purple, cv2.COLOR_HSV2BGR)
    # chevron 中心距图标中心约 40px，落在 24~70px 箭头环带内
    arrow = np.full((7, 10, 3), (74, 180, 220), np.uint8)       # HSV 亮薄荷绿
    frame[icon_cy - 3:icon_cy + 4, icon_cx + 35:icon_cx + 45] = cv2.cvtColor(
        arrow, cv2.COLOR_HSV2BGR)
    return frame, wb._build_targets(frame, [(161, 0.9, text_box)])


def test_offscreen_chevron_is_merged_into_yolo_panel(monkeypatch):
    frame, anchor_targets = _offscreen_chevron_frame()
    assert len(anchor_targets) == 1
    assert anchor_targets[0]["offscreen"] is True
    assert anchor_targets[0]["direction"] == "后"

    monkeypatch.setattr("src.image.waypoint_buoy.detect",
                        lambda frame_bgr: {"found": True, "targets": anchor_targets})
    yolo_targets = [{"class_name": "hp_bar", "class_label": "怪物血条", "conf": 0.9,
                     "box": (100, 100, 200, 106), "direction": "前", "distance": None}]
    merged = yolo_buoy.merge_offscreen_targets(frame, yolo_targets)
    assert len(merged) == 2
    assert merged[0] is yolo_targets[0]
    row = merged[-1]
    assert row["offscreen"] is True and row["direction"] == "后"
    assert row["class_label"] == "奇波浮标"
    assert yolo_buoy.panel_label(row) == "奇波浮标 后 161m"


def test_merge_offscreen_dedupes_same_distance_or_near_icon():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    anchor = {"type": "奇波", "direction": "左后", "distance": 88, "offscreen": True,
              "confidence": 0.8, "icon_center": (500.0, 600.0),
              "box": (480, 610, 40, 20)}
    anchor_detect = lambda frame_bgr: {"targets": [anchor]}

    same_distance = {"class_name": "buoy_kibo", "class_label": "奇波浮标", "conf": 0.9,
                     "box": (100, 100, 140, 140), "direction": "前", "distance": 88}
    assert yolo_buoy.merge_offscreen_targets(
        frame, [same_distance], anchor_detect=anchor_detect) == [same_distance]

    near_icon = {"class_name": "buoy_egg", "class_label": "蛋浮标", "conf": 0.9,
                 "box": (490, 590, 530, 630), "direction": "前", "distance": None}
    assert len(yolo_buoy.merge_offscreen_targets(
        frame, [near_icon], anchor_detect=anchor_detect)) == 1

    far = {"class_name": "task_icon", "class_label": "任务图标", "conf": 0.9,
           "box": (100, 100, 140, 140), "direction": "前", "distance": None}
    merged = yolo_buoy.merge_offscreen_targets(frame, [far], anchor_detect=anchor_detect)
    assert len(merged) == 2 and merged[-1]["direction"] == "左后"

    onscreen = dict(anchor, offscreen=False, direction="前")
    assert yolo_buoy.merge_offscreen_targets(
        frame, [far], anchor_detect=lambda frame_bgr: {"targets": [onscreen]}) == [far]


def test_detect_runs_anchor_chevron_detection(monkeypatch):
    """YOLO 的 detect() 路径必须调用旧锚点 chevron 判定并保留方向条目。"""
    frame = np.zeros((1080, 1920, 3), np.uint8)
    anchor = {"type": "奇波", "direction": "后", "distance": 161, "offscreen": True,
              "confidence": 0.9, "icon_center": (949, 935), "box": (924, 965, 50, 20)}
    monkeypatch.setattr(yolo_buoy, "detect_yolo", lambda frame_bgr: [])
    monkeypatch.setattr("src.image.waypoint_buoy.detect",
                        lambda frame_bgr: {"found": True, "targets": [anchor]})
    targets = yolo_buoy.detect(frame)
    assert [target["direction"] for target in targets] == ["后"]
    assert targets[0]["source"] == "anchor"


def test_publish_offscreen_row_keeps_single_status_panel(monkeypatch):
    captured = {}

    class _Overlay:
        def set_enabled(self, enabled):
            captured["enabled"] = enabled

        def update_layer(self, layer, boxes, **kwargs):
            captured[layer] = [box.label for box in boxes]

    monkeypatch.setattr("src.perception.debug_overlay.get_debug_overlay", lambda: _Overlay())
    worker = yolo_buoy.YoloDisplayWorker(False)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    worker._publish([
        {"class_name": "buoy_kibo", "class_label": "奇波浮标", "conf": 0.9,
         "box": None, "direction": "后", "distance": 161, "offscreen": True},
        {"class_name": "hp_bar", "class_label": "怪物血条", "conf": 0.8,
         "box": (100, 200, 140, 206), "direction": "右", "distance": None},
    ], frame)
    assert captured["yolo_status"] == ["奇波浮标 后 161m", "怪物血条 右 -"]
    assert len(captured["yolo_boxes"]) == 1
    assert "buoy_status" not in captured   # 旧 worker 不再画第二层面板
