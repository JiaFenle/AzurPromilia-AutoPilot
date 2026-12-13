"""v5: rewrite hp_bar labels with total_width, rebuild verify zooms, write .v5_ready."""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from src.perception.combat_target import detect_enemy_hp_bars

DATASET = ROOT / "APAP_cnn_datasets_261210" / "yolo_buoy"
V4 = ROOT / ".verify" / "yolo-labels-v4"
V5 = ROOT / ".verify" / "yolo-labels-v5"
CLASS_NAMES = ["buoy_kibo", "buoy_egg", "task_icon", "hp_bar", "lockon", "kibo_ring", "buoy_other"]


def norm_hp(hit, width, height):
    fx, fy, _bw, bh = [int(round(v)) for v in hit.bbox]
    total = max(1, int(hit.total_width))
    x0 = max(0, min(width, fx))
    y0 = max(0, min(height, fy))
    x1 = max(0, min(width, fx + total))
    y1 = max(0, min(height, fy + bh))
    return {
        "cls": 3, "cx": (x0 + x1) / 2 / width, "cy": (y0 + y1) / 2 / height,
        "w": (x1 - x0) / width, "h": (y1 - y0) / height,
        "px": [x0, y0, x1 - x0, y1 - y0], "type": "hp_bar", "distance": None,
        "source": "combat_detect", "hp_ratio": hit.hp_ratio,
        "fill_px": int(hit.width), "total_px": total,
    }


def draw_hp(img, hit, out, title):
    fx, fy, bw, bh = [int(v) for v in hit.bbox]
    total = int(hit.total_width)
    pad_x, pad_y = 35, 22
    x0 = max(0, fx - pad_x); y0 = max(0, fy - pad_y)
    x1 = min(img.shape[1], fx + total + pad_x); y1 = min(img.shape[0], fy + bh + pad_y)
    crop = img[y0:y1, x0:x1].copy()
    s = max(2, int(round(520.0 / max(1, crop.shape[1]))))
    crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_NEAREST)
    cv2.rectangle(crop, ((fx - x0) * s, (fy - y0) * s),
                  ((fx + total - x0) * s, (fy + bh - y0) * s), (0, 0, 255), 2)
    # green tick marks the red-fill end (old bbox right edge)
    cv2.line(crop, ((fx + bw - x0) * s, (fy - y0) * s - 6),
             ((fx + bw - x0) * s, (fy + bh - y0) * s + 6), (0, 255, 0), 2)
    cv2.putText(crop, title, (4, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
    cv2.putText(crop, f"ratio={hit.hp_ratio:.2f} fill={bw} total={total}",
                (4, crop.shape[0] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
    cv2.imwrite(str(out), crop, [cv2.IMWRITE_JPEG_QUALITY, 94])
    return crop


def main():
    V5.mkdir(parents=True, exist_ok=True)
    records = json.loads((V4 / "scan_v4.json").read_text(encoding="utf-8"))
    sel = json.loads((V4 / "selection.json").read_text(encoding="utf-8"))
    train, val = sel["train"], sel["val"]
    selected = set(train) | set(val)

    hp_by_key = {}
    examples_full, examples_half = [], []
    for key in sorted(selected):
        rec = records[key]
        img = cv2.imread(rec["path"])
        hits = detect_enemy_hp_bars(img)
        hp_by_key[key] = hits
        rec["boxes"] = [b for b in rec["boxes"] if b["cls"] != 3]
        rec["boxes"].extend([norm_hp(h, img.shape[1], img.shape[0]) for h in hits])
        for h in hits:
            if h.hp_ratio >= 0.95:
                examples_full.append((h.hp_ratio, key, h))
            elif 0.30 <= h.hp_ratio <= 0.70 and h.width < h.total_width:
                examples_half.append((h.hp_ratio, key, h))

    # rewrite labels only (images already in place)
    for split, keys in (("train", train), ("val", val)):
        for key in keys:
            rec = records[key]
            name = key.replace("/", "_")
            lines = [f"{b['cls']} {b['cx']:.6f} {b['cy']:.6f} {b['w']:.6f} {b['h']:.6f}"
                     for b in rec["boxes"]]
            (DATASET / "labels" / split / (Path(name).stem + ".txt")).write_text(
                "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    # full / half hp zooms
    examples_full.sort(key=lambda x: -x[0])
    examples_half.sort(key=lambda x: abs(x[0] - 0.5))
    full_ratio, full_key, full_hit = examples_full[0]
    half_ratio, half_key, half_hit = examples_half[0]
    full_img = cv2.imread(records[full_key]["path"])
    half_img = cv2.imread(records[half_key]["path"])
    full_out = V5 / f"hp_full_{full_key.replace('/', '_').replace('.png', '')}.jpg"
    half_out = V5 / f"hp_half_{half_key.replace('/', '_').replace('.png', '')}.jpg"
    full_crop = draw_hp(full_img, full_hit, full_out, f"FULL {full_key}")
    half_crop = draw_hp(half_img, half_hit, half_out, f"HALF {half_key}")
    wmax = max(full_crop.shape[1], half_crop.shape[1])
    def pad_width(a):
        c = np.zeros((a.shape[0], wmax, 3), np.uint8)
        c[:, :a.shape[1]] = a
        return c
    sheet = np.vstack([pad_width(full_crop), pad_width(half_crop)])
    cv2.imwrite(str(V5 / "hp_zoom.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 92])

    # ring zoom on combat_01
    ring_key = "20261213_100432/frame_0047.png"
    ring_rec = records[ring_key]
    ring_boxes = [b for b in ring_rec["boxes"] if b["cls"] == 5]
    ring_img = cv2.imread(ring_rec["path"])
    tiles = []
    for i, b in enumerate(ring_boxes, 1):
        x, y, w, h = b["px"]
        pad = 55
        x0 = max(0, x - pad); y0 = max(0, y - pad)
        x1 = min(ring_img.shape[1], x + w + pad); y1 = min(ring_img.shape[0], y + h + pad)
        crop = ring_img[y0:y1, x0:x1].copy()
        s = max(2, int(round(520.0 / max(1, crop.shape[1]))))
        crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_NEAREST)
        cv2.rectangle(crop, ((x - x0) * s, (y - y0) * s),
                      ((x + w - x0) * s, (y + h - y0) * s), (255, 255, 0), 2)
        cv2.putText(crop, f"kibo_ring {i} bbox={b['px']}", (4, 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1)
        tiles.append(crop)
    maxw = max(t.shape[1] for t in tiles)
    fixed = []
    for t in tiles:
        c = np.zeros((t.shape[0], maxw, 3), np.uint8)
        c[:t.shape[0], :t.shape[1]] = t
        fixed.append(c)
    cv2.imwrite(str(V5 / "ring_zoom.jpg"), np.vstack(fixed), [cv2.IMWRITE_JPEG_QUALITY, 92])

    # stats and checks
    counts = Counter()
    for key in selected:
        for b in records[key]["boxes"]:
            counts[CLASS_NAMES[b["cls"]]] += 1
    class_counts = {n: counts.get(n, 0) for n in CLASS_NAMES}
    hp_ok = True
    for key in selected:
        for b in records[key]["boxes"]:
            if b["cls"] == 3 and (b["px"][2] <= 0 or b["px"][2] > records[key]["width"]):
                hp_ok = False
    bad = []
    for key in selected:
        for b in records[key]["boxes"]:
            if not (0 <= b["cx"] <= 1 and 0 <= b["cy"] <= 1 and 0 < b["w"] <= 1 and 0 < b["h"] <= 1):
                bad.append(key)

    summary = {
        "frames": len(selected), "train": len(train), "val": len(val),
        "boxes": sum(class_counts.values()), "class_counts": class_counts,
        "hp_full": {"key": full_key, "ratio": full_ratio, "fill_px": full_hit.width,
                    "total_px": full_hit.total_width, "file": str(full_out.relative_to(ROOT))},
        "hp_half": {"key": half_key, "ratio": half_ratio, "fill_px": half_hit.width,
                    "total_px": half_hit.total_width, "file": str(half_out.relative_to(ROOT))},
        "hp_ok": hp_ok, "bad_bounds": sorted(set(bad)),
        "ring_boxes": len(ring_boxes), "ring_zoom": str((V5 / "ring_zoom.jpg").relative_to(ROOT)),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if len(selected) != 200 or len(train) != 160 or len(val) != 40 or bad or not hp_ok:
        raise SystemExit("self-check FAILED; marker not written")

    marker = {
        "total": 200, "train": 160, "val": 40,
        "boxes": sum(class_counts.values()), "class_counts": class_counts,
        "hp_full_example": summary["hp_full"],
        "hp_half_example": summary["hp_half"],
        "ring_example": summary["ring_zoom"],
        "composition": {"combat": 59, "positive": 100, "negative": 41},
        "kibo_real_frames": len(sel["kibo_frames"]),
        "ts": datetime.now().isoformat(timespec="seconds"),
    }
    (DATASET / ".v5_ready").write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")
    old = DATASET / ".v4_ready"
    if old.exists():
        old.unlink()
    print("WROTE", DATASET / ".v5_ready")
    print(json.dumps(marker, ensure_ascii=False))


if __name__ == "__main__":
    main()
