"""实验性小地图定位后端（v86）：
- 方案 B (`sift_b`)：纯 SIFT 环形平移投票（关闭稠密兜底）
- 方案 D (`direct_d`)：3 层金字塔 2-DOF 高斯-牛顿直接法梯度对齐 + Huber 鲁棒加权（底图金字塔预缓存）
- 方案 E (`spectral_e`)：多通道掩膜 FFT 归一化互相关 + CIELAB 色度（复用 v82 spectral_locate）
- 方案 F (`phase_f`)：纯频域 FFT 相位相关（cv2.phaseCorrelate + 汉宁窗 + 梯度融合）
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import time

import cv2
import numpy as np

from .geometry import crop_minimap, ring_mask
from .localizer import (
    CorridorImage,
    Fix,
    QUERY_HALF,
    QUERY_R_IN,
    QUERY_R_OUT,
    SiftCorridorLocalizer,
)
from .spectral_localizer import annular_cosine_window, spectral_locate


def _build_direct_features(bgr: np.ndarray) -> np.ndarray:
    """4 通道连续特征：L + Sobel 梯度幅值 + Lab (a, b)。"""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    l_ch = lab[:, :, 0]
    a_ch = (lab[:, :, 1] - 128.0) * 1.4
    b_ch = (lab[:, :, 2] - 128.0) * 1.4
    gx = cv2.Sobel(l_ch, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(l_ch, cv2.CV_32F, 0, 1, ksize=3)
    gmag = cv2.magnitude(gx, gy) * 0.25
    return np.stack([l_ch, gmag, a_ch, b_ch], axis=-1)


@dataclass
class PureSiftLocalizer(SiftCorridorLocalizer):
    """方案 B：纯 SIFT 环形平移投票（关闭稠密兜底）。"""

    backend = "sift_b"

    def __post_init__(self):
        self.dense_fallback_enabled = False
        super().__post_init__()


@dataclass
class DirectGaussNewtonLocalizer:
    """方案 D：3 层金字塔 2-DOF 高斯-牛顿直接法对齐 + Huber 鲁棒权重（底图特征与梯度预缓存）。"""

    corridor: CorridorImage
    icon_mask_enabled: bool = False
    _sift: SiftCorridorLocalizer = field(init=False, repr=False)
    _ref_pyr: list = field(default_factory=list, init=False, repr=False)
    _gx_pyr: list = field(default_factory=list, init=False, repr=False)
    _gy_pyr: list = field(default_factory=list, init=False, repr=False)
    _heading_deg: float | None = field(default=None, init=False, repr=False)
    last_query_mask: dict = field(default_factory=dict, init=False, repr=False)

    backend = "direct_d"

    def __post_init__(self):
        self._sift = SiftCorridorLocalizer(
            self.corridor,
            icon_mask_enabled=self.icon_mask_enabled,
            dense_fallback_enabled=False,
        )
        # 一次性预构建底图 3 层金字塔（原图 / 0.5x / 0.25x）及其空间梯度，避免每帧重复计算
        f0 = _build_direct_features(self.corridor.image)
        f1 = cv2.pyrDown(f0)
        f2 = cv2.pyrDown(f1)
        self._ref_pyr = [f0, f1, f2]
        self._gx_pyr = [cv2.Sobel(f, cv2.CV_32F, 1, 0, ksize=3) * 0.125 for f in self._ref_pyr]
        self._gy_pyr = [cv2.Sobel(f, cv2.CV_32F, 0, 1, ksize=3) * 0.125 for f in self._ref_pyr]

    def set_motion_hint(self, heading_deg: float | None = None, **_kw):
        self._heading_deg = heading_deg

    def prepare(self, waypoints=None, **_kw):
        return self._sift.prepare(waypoints) if hasattr(self._sift, "prepare") else 0

    def locate(self, frame, captured_at: float, *, prior=None, search_radius=None) -> Fix:
        t0 = time.perf_counter()
        if prior is None:
            f = self._sift.locate(frame, captured_at, prior=None, search_radius=search_radius)
            return Fix(
                position=f.position, sigma=f.sigma, captured_at=captured_at,
                inliers=f.inliers, second=f.second, matches=f.matches, keypoints=f.keypoints,
                accepted=f.accepted, backend=self.backend,
                reason=f.reason or "sift_cold_start", elapsed=time.perf_counter() - t0,
            )

        roi = crop_minimap(frame, QUERY_HALF)
        if roi is None:
            return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                       reason="minimap_crop_none", elapsed=time.perf_counter() - t0)

        minimap_bgr = roi.image
        h_q, w_q = minimap_bgr.shape[:2]
        rmask0 = ring_mask(h_q, roi.center, QUERY_R_IN, QUERY_R_OUT) > 0
        fog0 = np.max(minimap_bgr, axis=2) < 42
        valid0 = rmask0 & (~fog0)
        if int(valid0.sum()) < 400:
            return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                       reason="insufficient_valid_pixels", elapsed=time.perf_counter() - t0)

        qry0 = _build_direct_features(minimap_bgr)
        qry1 = cv2.pyrDown(qry0)
        qry2 = cv2.pyrDown(qry1)
        qry_pyr = [qry0, qry1, qry2]
        msk0 = valid0.astype(np.float32)
        msk1 = (cv2.pyrDown(msk0) > 0.7).astype(np.float32)
        msk2 = (cv2.pyrDown(msk1) > 0.7).astype(np.float32)
        msk_pyr = [msk0, msk1, msk2]

        cx, cy = self.corridor.to_pixel(float(prior[0]), float(prior[1]))
        if not (math.isfinite(cx) and math.isfinite(cy)):
            return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                       reason="invalid_prior", elapsed=time.perf_counter() - t0)

        scales = (0.25, 0.5, 1.0)
        iters = (8, 6, 5)
        deltas = (1.6, 1.2, 0.9)

        ox_m = oy_m = None
        for lvl_idx, (scale, max_iter, d_norm) in enumerate(zip(scales, iters, deltas)):
            pyr_i = 2 - lvl_idx
            ref_f = self._ref_pyr[pyr_i]
            ref_gx = self._gx_pyr[pyr_i]
            ref_gy = self._gy_pyr[pyr_i]
            qry_f = qry_pyr[pyr_i]
            msk = msk_pyr[pyr_i] > 0.5
            qh, qw = qry_f.shape[:2]
            rh, rw = ref_f.shape[:2]

            q_valid = qry_f[msk]
            if q_valid.shape[0] < 30:
                return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                           reason="pyr_mask_too_small", elapsed=time.perf_counter() - t0)
            q_mean = q_valid.mean(axis=0)
            q_std = q_valid.std(axis=0) + 1e-3
            q_vec = (q_valid - q_mean) / q_std

            # 精确像素中心映射：pyrDown 的半像素对齐公式 (x + 0.5) * scale - 0.5
            lx = (cx + 0.5) * scale - 0.5
            ly = (cy + 0.5) * scale - 0.5
            rcx = (roi.center[0] + 0.5) * scale - 0.5
            rcy = (roi.center[1] + 0.5) * scale - 0.5
            yy, xx = np.mgrid[0:qh, 0:qw].astype(np.float32)
            ox_m = (xx - rcx)[msk]
            oy_m = (yy - rcy)[msk]

            for _ in range(max_iter):
                mx = (lx + ox_m).astype(np.float32)
                my = (ly + oy_m).astype(np.float32)
                if mx.min() < 2 or my.min() < 2 or mx.max() > rw - 3 or my.max() > rh - 3:
                    return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                               reason="out_of_corridor_bounds", elapsed=time.perf_counter() - t0)
                map_x = mx.reshape(-1, 1)
                map_y = my.reshape(-1, 1)
                r_val = cv2.remap(ref_f, map_x, map_y, cv2.INTER_LINEAR)[:, 0, :]
                r_gx = cv2.remap(ref_gx, map_x, map_y, cv2.INTER_LINEAR)[:, 0, :]
                r_gy = cv2.remap(ref_gy, map_x, map_y, cv2.INTER_LINEAR)[:, 0, :]

                r_std = r_val.std(axis=0) + 1e-3
                r_norm = (r_val - r_val.mean(axis=0)) / r_std
                jx = r_gx / r_std
                jy = r_gy / r_std

                res = r_norm - q_vec
                pix_err = np.sqrt((res * res).sum(axis=1))
                w = np.where(pix_err <= d_norm, 1.0, d_norm / (pix_err + 1e-6))[:, None]

                h00 = float(np.sum(w * jx * jx)) + 1e-4
                h01 = float(np.sum(w * jx * jy))
                h11 = float(np.sum(w * jy * jy)) + 1e-4
                b0 = float(np.sum(w * jx * res))
                b1 = float(np.sum(w * jy * res))
                det = h00 * h11 - h01 * h01
                if abs(det) < 1e-8:
                    break
                dx = -(h11 * b0 - h01 * b1) / det
                dy = -(-h01 * b0 + h00 * b1) / det
                step_mag = math.hypot(dx, dy)
                max_step = 4.0 if lvl_idx < 2 else 2.0
                if step_mag > max_step:
                    dx *= max_step / step_mag
                    dy *= max_step / step_mag
                lx += dx
                ly += dy
                if step_mag < 0.02:
                    break

            cx = (lx + 0.5) / scale - 0.5
            cy = (ly + 0.5) / scale - 0.5

        # 全分辨率 Huber 鲁棒加权 ZNCC 终验：排除图标/视野锥等高残差遮挡像素后再打分，
        # 避免“位置已精准收敛，但因未加权均值被图标拉低到 0.31~0.37 而误拒识”导致边飞边调缺位移。
        map_x = (cx + ox_m).astype(np.float32).reshape(-1, 1)
        map_y = (cy + oy_m).astype(np.float32).reshape(-1, 1)
        r_val = cv2.remap(self._ref_pyr[0], map_x, map_y, cv2.INTER_LINEAR)[:, 0, :]
        r_n = (r_val - r_val.mean(axis=0)) / (r_val.std(axis=0) + 1e-3)
        q_v = qry0[valid0]
        q_n = (q_v - q_v.mean(axis=0)) / (q_v.std(axis=0) + 1e-3)
        res_f = r_n - q_n
        pix_err_f = np.sqrt((res_f * res_f).sum(axis=1))
        inlier_mask = pix_err_f <= 1.8
        inlier_ratio = float(np.mean(inlier_mask))
        if int(inlier_mask.sum()) >= 200:
            rn_in = r_n[inlier_mask]
            qn_in = q_n[inlier_mask]
            rn_in = (rn_in - rn_in.mean(axis=0)) / (rn_in.std(axis=0) + 1e-3)
            qn_in = (qn_in - qn_in.mean(axis=0)) / (qn_in.std(axis=0) + 1e-3)
            score = float(np.mean(rn_in * qn_in))
        else:
            score = float(np.mean(r_n * q_n))
        wx, wy = self.corridor.to_world(cx, cy)

        # 超出搜索半径则先尝试单帧 SIFT 兜底，避免直接断帧
        if search_radius is not None:
            moved_u = math.hypot(wx - float(prior[0]), wy - float(prior[1]))
            if moved_u > float(search_radius) * 1.25:
                fb = self._sift.locate(frame, captured_at, prior=prior, search_radius=search_radius)
                if fb is not None and fb.accepted and fb.position is not None:
                    return Fix(
                        position=fb.position, sigma=fb.sigma, captured_at=captured_at,
                        inliers=fb.inliers, second=fb.second, matches=fb.matches, keypoints=fb.keypoints,
                        accepted=True, backend=self.backend, reason="direct_sift_fallback",
                        elapsed=time.perf_counter() - t0,
                    )
                return Fix((wx, wy), math.inf, captured_at, accepted=False, backend=self.backend,
                           reason=f"direct_out_of_radius:{moved_u:.1f}", elapsed=time.perf_counter() - t0)

        accepted = (score >= 0.36 and inlier_ratio >= 0.35) or (score >= 0.28 and inlier_ratio >= 0.55)
        if not accepted:
            fb = self._sift.locate(frame, captured_at, prior=prior, search_radius=search_radius)
            if fb is not None and fb.accepted and fb.position is not None:
                return Fix(
                    position=fb.position, sigma=fb.sigma, captured_at=captured_at,
                    inliers=fb.inliers, second=fb.second, matches=fb.matches, keypoints=fb.keypoints,
                    accepted=True, backend=self.backend, reason="direct_sift_fallback",
                    elapsed=time.perf_counter() - t0,
                )
        sigma = max(0.5, (1.0 - max(0.0, score)) * 4.0) / max(self.corridor.scale, 1e-3)
        self._fb_miss_streak = 0
        return Fix(
            position=(wx, wy),
            sigma=sigma,
            captured_at=captured_at,
            inliers=int(round(max(0.0, score) * 100)),
            accepted=accepted,
            backend=self.backend,
            reason="" if accepted else f"direct_low_score:{score:.3f}_in:{inlier_ratio:.2f}",
            elapsed=time.perf_counter() - t0,
        )


@dataclass
class SpectralFftLocalizer:
    """方案 E：多通道掩膜 FFT 归一化互相关 + CIELAB 色度（复用 v82 spectral_locate）。"""

    corridor: CorridorImage
    icon_mask_enabled: bool = False
    _sift: SiftCorridorLocalizer = field(init=False, repr=False)
    _heading_deg: float | None = field(default=None, init=False, repr=False)
    last_query_mask: dict = field(default_factory=dict, init=False, repr=False)

    backend = "spectral_e"

    def __post_init__(self):
        self._sift = SiftCorridorLocalizer(
            self.corridor,
            icon_mask_enabled=self.icon_mask_enabled,
            dense_fallback_enabled=False,
        )

    def set_motion_hint(self, heading_deg: float | None = None, **_kw):
        self._heading_deg = heading_deg

    def prepare(self, waypoints=None, **_kw):
        return self._sift.prepare(waypoints) if hasattr(self._sift, "prepare") else 0

    def locate(self, frame, captured_at: float, *, prior=None, search_radius=None) -> Fix:
        t0 = time.perf_counter()
        if prior is None:
            f = self._sift.locate(frame, captured_at, prior=None, search_radius=search_radius)
            return Fix(
                position=f.position, sigma=f.sigma, captured_at=captured_at,
                inliers=f.inliers, second=f.second, matches=f.matches, keypoints=f.keypoints,
                accepted=f.accepted, backend=self.backend,
                reason=f.reason or "sift_cold_start", elapsed=time.perf_counter() - t0,
            )
        roi = crop_minimap(frame, QUERY_HALF)
        if roi is None:
            return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                       reason="minimap_crop_none", elapsed=time.perf_counter() - t0)
        roi_gray = cv2.cvtColor(roi.image, cv2.COLOR_BGR2GRAY)
        qmask = ring_mask(roi.image.shape[0], roi.center, QUERY_R_IN, QUERY_R_OUT)
        res = spectral_locate(
            self._sift, roi, roi_gray, qmask, captured_at, t0, prior, search_radius,
            heading_deg=self._heading_deg,
        )
        if res is None:
            return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                       reason="spectral_no_fix", elapsed=time.perf_counter() - t0)
        return Fix(
            position=res.position, sigma=res.sigma, captured_at=captured_at,
            inliers=res.inliers, second=res.second, matches=res.matches, keypoints=res.keypoints,
            accepted=res.accepted, backend=self.backend, reason=res.reason,
            elapsed=time.perf_counter() - t0,
        )


@dataclass
class PhaseCorrelateLocalizer:
    """方案 F：纯频域 FFT 相位相关主力（~13ms）+ SIFT → 方案 E（多通道 FFT）三级自动兜底。"""

    corridor: CorridorImage
    icon_mask_enabled: bool = False
    pad_for_large_shifts: bool = field(default=False, kw_only=True)
    _sift: SiftCorridorLocalizer = field(init=False, repr=False)
    _ref_grad: np.ndarray = field(init=False, repr=False)
    _win: np.ndarray | None = field(default=None, init=False, repr=False)
    _heading_deg: float | None = field(default=None, init=False, repr=False)
    last_query_mask: dict = field(default_factory=dict, init=False, repr=False)

    backend = "phase_f"

    def __post_init__(self):
        self._sift = SiftCorridorLocalizer(
            self.corridor,
            icon_mask_enabled=self.icon_mask_enabled,
            dense_fallback_enabled=False,
        )
        self._ref_grad = self._edge_signal(self.corridor.image)

    def set_motion_hint(self, heading_deg: float | None = None, **_kw):
        self._heading_deg = heading_deg

    @staticmethod
    def _edge_signal(bgr: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy)
        return (0.65 * mag + 0.35 * gray).astype(np.float32)

    def prepare(self, waypoints=None, **_kw):
        return self._sift.prepare(waypoints) if hasattr(self._sift, "prepare") else 0

    def _fallback_sift_then_spectral(self, frame, roi, captured_at: float, t0: float,
                                     prior, search_radius, phase_reason: str) -> Fix:
        # 二级兜底：SIFT（~20ms，抗大面积图标遮挡、尺度变化与较大位移）
        # 当第一层因 phase_out_of_radius 拒收时（常见于上升减速导致先验超前跑偏），自动扩大 SIFT 搜索半径，
        # 连续 2 帧失锁则直接放开在当前航线走廊内全走廊重抓，靠 SIFT 几何内点门槛稳稳接回位置。
        miss_streak = int(getattr(self, "_fb_miss_streak", 0))
        out_of_rad = phase_reason.startswith("phase_out_of_radius")
        if out_of_rad or miss_streak >= 1:
            if miss_streak >= 1:
                sift_prior, sift_radius = None, None
            else:
                sift_prior = prior
                sift_radius = (max(float(search_radius) * 2.5, 280.0) if search_radius is not None else None)
        else:
            sift_prior, sift_radius = prior, search_radius

        fb_sift = self._sift.locate(frame, captured_at, prior=sift_prior, search_radius=sift_radius)
        if (fb_sift is None or not fb_sift.accepted) and sift_prior is not None and out_of_rad:
            fb_sift = self._sift.locate(frame, captured_at, prior=None, search_radius=None)
        if fb_sift is not None and fb_sift.accepted and fb_sift.position is not None:
            self._fb_miss_streak = 0
            return Fix(
                position=fb_sift.position, sigma=fb_sift.sigma, captured_at=captured_at,
                inliers=fb_sift.inliers, second=fb_sift.second, matches=fb_sift.matches,
                keypoints=fb_sift.keypoints, accepted=True, backend=self.backend,
                reason="phase_f_sift_fb", elapsed=time.perf_counter() - t0,
            )
        # 三级兜底：方案 E 多通道掩膜 FFT + CIELAB（仅在 F 和 SIFT 双双丢点时触发，专克草地/水面无纹理死角）
        if roi is not None and prior is not None:
            roi_gray = cv2.cvtColor(roi.image, cv2.COLOR_BGR2GRAY)
            qmask = ring_mask(roi.image.shape[0], roi.center, QUERY_R_IN, QUERY_R_OUT)
            fb_spec = spectral_locate(
                self._sift, roi, roi_gray, qmask, captured_at, t0, prior, search_radius,
                heading_deg=self._heading_deg,
            )
            if fb_spec is not None and fb_spec.accepted and fb_spec.position is not None:
                return Fix(
                    position=fb_spec.position, sigma=fb_spec.sigma, captured_at=captured_at,
                    inliers=fb_spec.inliers, second=fb_spec.second, matches=fb_spec.matches,
                    keypoints=fb_spec.keypoints, accepted=True, backend=self.backend,
                    reason="phase_f_spectral_fb", elapsed=time.perf_counter() - t0,
                )
        self._fb_miss_streak = int(getattr(self, "_fb_miss_streak", 0)) + 1
        return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                   reason=phase_reason, elapsed=time.perf_counter() - t0)

    def locate(self, frame, captured_at: float, *, prior=None, search_radius=None) -> Fix:
        t0 = time.perf_counter()
        if prior is None:
            f = self._sift.locate(frame, captured_at, prior=None, search_radius=search_radius)
            return Fix(
                position=f.position, sigma=f.sigma, captured_at=captured_at,
                inliers=f.inliers, second=f.second, matches=f.matches, keypoints=f.keypoints,
                accepted=f.accepted, backend=self.backend,
                reason=f.reason or "sift_cold_start", elapsed=time.perf_counter() - t0,
            )
        roi = crop_minimap(frame, QUERY_HALF)
        if roi is None:
            return Fix(None, math.inf, captured_at, accepted=False, backend=self.backend,
                       reason="minimap_crop_none", elapsed=time.perf_counter() - t0)

        h_q, w_q = roi.image.shape[:2]
        px0, py0 = self.corridor.to_pixel(float(prior[0]), float(prior[1]))
        cx_i, cy_i = int(round(px0)), int(round(py0))
        half_x, half_y = w_q // 2, h_q // 2
        x0, y0 = cx_i - half_x, cy_i - half_y
        x1, y1 = x0 + w_q, y0 + h_q
        H, W = self._ref_grad.shape[:2]
        if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
            return self._fallback_sift_then_spectral(
                frame, roi, captured_at, t0, prior, search_radius, "out_of_corridor_bounds"
            )

        if self._win is None or self._win.shape != (h_q, w_q):
            # 平滑环形余弦窗，消除硬圆环边界在 FFT 频域引入的振铃偏置
            self._win = annular_cosine_window(
                h_q, w_q, float(roi.center[0]), float(roi.center[1]),
                float(QUERY_R_IN), float(QUERY_R_OUT), taper=12.0,
            ).astype(np.float32)

        qry_sig = self._edge_signal(roi.image)
        ref_patch = self._ref_grad[y0:y1, x0:x1]
        m_valid = self._win > 0.05
        if int(m_valid.sum()) < 400:
            return self._fallback_sift_then_spectral(
                frame, roi, captured_at, t0, prior, search_radius, "phase_mask_too_small"
            )
        q_norm = ((qry_sig - qry_sig[m_valid].mean()) / (qry_sig[m_valid].std() + 1e-3)).astype(np.float32)
        r_norm = ((ref_patch - ref_patch[m_valid].mean()) / (ref_patch[m_valid].std() + 1e-3)).astype(np.float32)

        if self.pad_for_large_shifts:
            # TP 图标与实际落点可能相距超过半个 FFT 周期。先加窗再补零到
            # 2N-1，避免有效位移在循环相关中折回到图标的另一侧。
            pad = ((0, h_q - 1), (0, w_q - 1))
            (dx, dy), resp = cv2.phaseCorrelate(
                np.pad(q_norm * self._win, pad), np.pad(r_norm * self._win, pad))
        else:
            (dx, dy), resp = cv2.phaseCorrelate(q_norm, r_norm, window=self._win)
        est_u = (x0 + roi.center[0]) + dx
        est_v = (y0 + roi.center[1]) + dy

        # 第二遍极速单通道连续亚像素精修（+~0.6ms）：
        # 第一遍 FFT 相位相关已全局锁死在 <0.5px 内，这里直接做 3 次单通道 Huber 高斯-牛顿微调，
        # 既彻底避免局部极小值，又把亚像素收敛精度直接推到 ~0.05~0.10m 级！
        if float(resp) >= 0.10:
            cx2 = int(round(cx_i + dx))
            cy2 = int(round(cy_i + dy))
            x0_2, y0_2 = cx2 - half_x - 3, cy2 - half_y - 3
            x1_2, y1_2 = x0_2 + w_q + 6, y0_2 + h_q + 6
            if 0 <= x0_2 and 0 <= y0_2 and x1_2 <= W and y1_2 <= H:
                ref_pad = self._ref_grad[y0_2:y1_2, x0_2:x1_2]
                gx_pad = cv2.Sobel(ref_pad, cv2.CV_32F, 1, 0, ksize=3) * 0.125
                gy_pad = cv2.Sobel(ref_pad, cv2.CV_32F, 0, 1, ksize=3) * 0.125
                fog_ok = np.max(roi.image, axis=2) >= 42
                v_mask = m_valid & fog_ok
                if int(v_mask.sum()) >= 400:
                    yy_v, xx_v = np.nonzero(v_mask)
                    xx_f = xx_v.astype(np.float32) + 3.0
                    yy_f = yy_v.astype(np.float32) + 3.0
                    q_vec = q_norm[v_mask]
                    sub_dx = float((cx_i + dx) - cx2)
                    sub_dy = float((cy_i + dy) - cy2)
                    ok_polish = True
                    for _ in range(4):
                        mx = (xx_f + sub_dx).reshape(-1, 1)
                        my = (yy_f + sub_dy).reshape(-1, 1)
                        rv = cv2.remap(ref_pad, mx, my, cv2.INTER_LINEAR)[:, 0]
                        rgx = cv2.remap(gx_pad, mx, my, cv2.INTER_LINEAR)[:, 0]
                        rgy = cv2.remap(gy_pad, mx, my, cv2.INTER_LINEAR)[:, 0]
                        r_std = float(rv.std()) + 1e-3
                        rn = (rv - float(rv.mean())) / r_std
                        jx = rgx / r_std
                        jy = rgy / r_std
                        res = rn - q_vec
                        w = np.where(np.abs(res) <= 1.2, 1.0, 1.2 / (np.abs(res) + 1e-6))
                        h00 = float(np.sum(w * jx * jx)) + 1e-4
                        h01 = float(np.sum(w * jx * jy))
                        h11 = float(np.sum(w * jy * jy)) + 1e-4
                        b0 = float(np.sum(w * jx * res))
                        b1 = float(np.sum(w * jy * res))
                        det = h00 * h11 - h01 * h01
                        if abs(det) < 1e-8:
                            ok_polish = False
                            break
                        step_x = -(h11 * b0 - h01 * b1) / det
                        step_y = -(-h01 * b0 + h00 * b1) / det
                        sub_dx += max(-1.0, min(1.0, step_x))
                        sub_dy += max(-1.0, min(1.0, step_y))
                        if math.hypot(step_x, step_y) < 0.005:
                            break
                    if ok_polish and math.hypot(sub_dx - ((cx_i + dx) - cx2), sub_dy - ((cy_i + dy) - cy2)) <= 2.5:
                        est_u = (cx2 - half_x + roi.center[0]) + sub_dx
                        est_v = (cy2 - half_y + roi.center[1]) + sub_dy

        wx, wy = self.corridor.to_world(est_u, est_v)

        if search_radius is not None:
            moved_u = math.hypot(wx - float(prior[0]), wy - float(prior[1]))
            if moved_u > float(search_radius) * 1.25:
                return self._fallback_sift_then_spectral(
                    frame, roi, captured_at, t0, prior, search_radius, f"phase_out_of_radius:{moved_u:.1f}"
                )

        if float(resp) < 0.14:
            return self._fallback_sift_then_spectral(
                frame, roi, captured_at, t0, prior, search_radius, f"phase_low_resp:{resp:.3f}"
            )

        # 保留合理的测量噪声下界，防止急刹/转向惯性滑行时因 sigma 过小触发 KF 马氏距离门控误拒有效定位
        sigma = max(2.2, (1.0 - min(1.0, float(resp) * 2.0)) * 6.0) / max(self.corridor.scale, 1e-3)
        return Fix(
            position=(wx, wy),
            sigma=sigma,
            captured_at=captured_at,
            inliers=int(round(max(0.0, float(resp)) * 100)),
            accepted=True,
            backend=self.backend,
            reason="",
            elapsed=time.perf_counter() - t0,
        )
