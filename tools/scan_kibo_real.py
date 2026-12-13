"""Scan all debug frames for the real kibo icon with multi-scale TM_CCOEFF_NORMED."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

TEMPLATE = ROOT / "APAP_cnn_datasets_261210" / "yolo_buoy" / "templates" / "kibo_real.png"
OUT = ROOT / ".verify" / "yolo-labels-v4" / "kibo_scan.json"
SCALES = [round(0.75 + 0.05 * i, 2) for i in range(13)]
X0, Y0, X1, Y1 = 180, 170, 1720, 940
CX, CY, RX, RY = 949, 557, 760, 378

_TEMPLATE = None


def _load():
    global _TEMPLATE
    if _TEMPLATE is None:
        tpl = cv2.imread(str(TEMPLATE), cv2.IMREAD_UNCHANGED)
        a = tpl[:, :, 3]
        mean = tpl[a > 0][:, :3].mean(axis=0)
        rgb = tpl[:, :, :3].copy()
        rgb[a == 0] = mean
        _TEMPLATE = (rgb, a)
    return _TEMPLATE


def scan_one(args):
    key, path = args
    rgb, alpha = _load()
    img = cv2.imread(path)
    if img is None:
        return key, None
    roi = img[Y0:Y1, X0:X1]
    best = None
    for s in SCALES:
        tw = max(1, int(round(rgb.shape[1] * s)))
        th = max(1, int(round(rgb.shape[0] * s)))
        if tw >= roi.shape[1] or th >= roi.shape[0]:
            continue
        rt = cv2.resize(rgb, (tw, th), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(roi, rt, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
        # Mask the ellipse and minimap before taking the max.
        ys, xs = np.where(res >= 0.40)
        if len(xs) == 0:
            continue
        cxs = X0 + xs + (tw - 1) / 2.0
        cys = Y0 + ys + (th - 1) / 2.0
        ok = (((cxs - CX) / RX) ** 2 + ((cys - CY) / RY) ** 2 <= 1.0)
        ok &= ~((cxs < 300) & (cys < 280))
        ok &= cys < 944
        if not ok.any():
            continue
        vals = res[ys[ok], xs[ok]]
        i = int(np.argmax(vals))
        score = float(vals[i])
        if best is None or score > best[0]:
            best = [score, s, float(cxs[ok][i]), float(cys[ok][i]), tw, th]
    return key, best


def main():
    frames = []
    for d in sorted(p for p in (ROOT / "debug_frames").iterdir() if p.is_dir()):
        for p in sorted(d.glob("frame_*.png")):
            frames.append((f"{d.name}/{p.name}", str(p)))
    print("frames", len(frames), flush=True)
    from multiprocessing import Pool
    with Pool(4) as pool:
        out = {}
        for i, (key, best) in enumerate(pool.imap_unordered(scan_one, frames), 1):
            out[key] = best
            if i % 30 == 0 or i == len(frames):
                print("scan", i, flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    ranked = sorted(((v[0], k, v) for k, v in out.items() if v), reverse=True)
    print("top20", json.dumps([(round(s, 3), k, v[1:]) for s, k, v in ranked[:20]], ensure_ascii=False, indent=1))
    print("hits>=0.70", sum(1 for s, _, _ in ranked if s >= 0.70))


if __name__ == "__main__":
    main()
