"""特殊奇波 CNN 的紫色证据门槛回归测试。

背景：v0.2.7-88 实机误报（sprout_valley / icon_0001）是地图上的一段海岸线弧，
它靠 1~2 个抗锯齿边缘像素通过了「≥1 紫色像素」的旧门槛，随后被 CNN 判成
special_kibo 0.965。真阳性在同一位置实测有 57~132 个紫色像素，所以把门槛
提高到 LOOSE_PURPLE_MIN_PIXELS 只挡偶然命中，不动真实目标。
"""
from __future__ import annotations

import unittest

import numpy as np

from src.perception.special_icon_cnn import (
    LOOSE_PURPLE_MIN_PIXELS, _has_loose_purple_pixel, _loose_purple_pixels,
)

#: RGB 空间里的紫：H≈146 / S≈162 / V≈220，落在宽松掩膜的 115~170 区间内。
PURPLE_RGB = (200, 80, 220)


def make_patch(center_pixels: int = 0, *, seed: int = 0) -> np.ndarray:
    """造一张 3×32×32 的 float32 RGB 图；只在中心 18×18 里放指定数量的紫色像素。"""
    patch = np.zeros((3, 32, 32), np.float32)
    rng = np.random.default_rng(seed)
    # 一点低亮度噪声，避免整块纯黑被当成"退化输入"
    patch += rng.random((3, 32, 32), dtype=np.float32) * 0.02
    placed = 0
    for row in range(7, 25):
        for col in range(7, 25):
            if placed >= center_pixels:
                return patch
            patch[:, row, col] = np.array(PURPLE_RGB, np.float32) / 255.0
            placed += 1
    return patch


class LoosePurpleGateTests(unittest.TestCase):
    def test_no_purple_is_rejected(self):
        patch = make_patch(0)
        self.assertEqual(_loose_purple_pixels(patch), 0)
        self.assertFalse(_has_loose_purple_pixel(patch))

    def test_few_stray_pixels_are_rejected(self):
        """1~3 个像素正是误报混过关的区间，必须全部挡住。"""
        for count in range(1, LOOSE_PURPLE_MIN_PIXELS):
            with self.subTest(pixels=count):
                patch = make_patch(count)
                self.assertEqual(_loose_purple_pixels(patch), count)
                self.assertFalse(_has_loose_purple_pixel(patch))

    def test_real_icon_level_purple_passes(self):
        """真阳性实测最少 57 个，这里取门槛值和接近真阳的量级各测一次。"""
        for count in (LOOSE_PURPLE_MIN_PIXELS, 60):
            with self.subTest(pixels=count):
                patch = make_patch(count)
                self.assertTrue(_has_loose_purple_pixel(patch))

    def test_undecidable_input_stays_permissive(self):
        """形状不对时保持原语义：不阻断，交给后续 CNN 判断。"""
        self.assertTrue(_has_loose_purple_pixel(None))
        self.assertTrue(_has_loose_purple_pixel(np.zeros((32, 32), np.float32)))

    def test_threshold_stays_within_measured_margin(self):
        """门槛必须明显低于真阳最小值（57），又高于偶发边缘像素（≤3）。"""
        self.assertTrue(4 <= LOOSE_PURPLE_MIN_PIXELS <= 16)


if __name__ == "__main__":
    unittest.main()
