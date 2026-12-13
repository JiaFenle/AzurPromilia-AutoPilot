"""Build v4: 7 classes, real kibo as class 0, blue trident task icon as class 2."""
from __future__ import annotations

import json
import math
import os
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

import tools.build_yolo_dataset_v3 as v3

FRAME_ROOT = ROOT / "debug_frames"
DATASET = ROOT / "APAP_cnn_datasets_261210" / "yolo_buoy"
VERIFY = ROOT / ".verify" / "yolo-labels-v4"
MARKER = DATASET / ".v4_ready"
TEMPLATE = DATASET / "templates" / "kibo_real.png"

CLASS_NAMES = ["buoy_kibo", "buoy_egg", "task_icon", "hp_bar", "lockon", "kibo_ring", "buoy_other"]
COLORS = {0: (0, 255, 0), 1: (255, 160, 0), 2: (255, 0, 255),
          3: (0, 0, 255), 4: (0, 165, 255), 5: (255, 255, 0), 6: (128, 255, 128)}
SCALES = [round(0.75 + 0.05 * i, 2) for i in range(13)]
X0, Y0, X1, Y1 = 180, 170, 1720, 940
KIBO_SCORE = 0.40


def load_template():
    tpl = cv2.imread(str(TEMPLATE), cv2.IMREAD_UNCHANGED)
    a = tpl[:, :, 3]
    mean = tpl[a > 0][:, :3].mean(axis=0)
    rgb = tpl[:, :, :3].copy()
    rgb[a == 0] = mean
    return rgb, a


def color_ok(img, cx, cy, tw, th):
    x0 = max(0, int(cx - tw / 2)); y0 = max(0, int(cy - th / 2))
    x1 = min(img.shape[1], int(cx + tw / 2)); y1 = min(img.shape[0], int(cy + th / 2))
    hsv = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    yellow = ((h >= 10) & (h <= 40) & (s >= 70) & (v >= 120)).sum()
    purple = ((h >= 100) & (h <= 170) & (s >= 35) & (v >= 70)).sum()
    return int(yellow) >= 4 and int(purple) >= 15


def find_kibo(img, tpl):
    rgb, alpha = tpl
    roi = img[Y0:Y1, X0:X1]
    found = []
    for s in SCALES:
        tw = max(1, int(round(rgb.shape[1] * s)))
        th = max(1, int(round(rgb.shape[0] * s)))
        if tw >= roi.shape[1] or th >= roi.shape[0]:
            continue
        rt = cv2.resize(rgb, (tw, th), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(roi, rt, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
        work = res.copy()
        while True:
            idx = np.unravel_index(int(np.argmax(work)), work.shape)
            score = float(work[idx])
            if score < KIBO_SCORE:
                break
            cx = X0 + idx[1] + (tw - 1) / 2.0
            cy = Y0 + idx[0] + (th - 1) / 2.0
            if (cy < 944 and not (cx < 300 and cy < 280)
                    and ((cx - 949) / 760) ** 2 + ((cy - 557) / 378) ** 2 <= 1.0
                    and color_ok(img, cx, cy, tw, th)):
                found.append({"cx": cx, "cy": cy, "w": max(40, tw), "h": max(44, th),
                              "score": round(score, 4), "scale": s})
            work[max(0, idx[0] - 12):idx[0] + 13, max(0, idx[1] - 12):idx[1] + 13] = -1.0
    found.sort(key=lambda x: -x["score"])
    kept = []
    for b in found:
        if all(math.hypot(b["cx"] - k["cx"], b["cy"] - k["cy"]) > 28 for k in kept):
            kept.append(b)
    return kept


def norm_kibo(img, b):
    w, h = b["w"], b["h"]
    cx, cy = b["cx"], b["cy"]
    x0 = max(0, min(img.shape[1], int(round(cx - w / 2))))
    y0 = max(0, min(img.shape[0], int(round(cy - h / 2))))
    x1 = max(0, min(img.shape[1], int(round(cx + w / 2))))
    y1 = max(0, min(img.shape[0], int(round(cy + h / 2))))
    return {"cls": 0, "cx": (x0 + x1) / 2 / img.shape[1], "cy": (y0 + y1) / 2 / img.shape[0],
            "w": (x1 - x0) / img.shape[1], "h": (y1 - y0) / img.shape[0],
            "px": [x0, y0, x1 - x0, y1 - y0], "type": "奇波", "distance": None,
            "source": "kibo_template", "score": b["score"]}


def has_cls(rec, clss):
    return any(b["cls"] in clss for b in rec["boxes"])


def main():
    frames = v3.load_frames()
    print("frames", len(frames), flush=True)
    records, combat_keys = v3.scan_all(frames)
    tpl = load_template()
    kibo_scan = json.loads((VERIFY / "kibo_scan.json").read_text(encoding="utf-8"))

    # remap v3 classes: 0 blue trident -> task_icon 2; egg stays 1; combat stays 3/4/5
    for key, rec in records.items():
        for b in rec["boxes"]:
            if b["cls"] == 0:
                b["cls"] = 2
                b["type"] = "task_icon"
            elif b["cls"] == 1:
                b["cls"] = 1
                b["type"] = "蛋"
            elif b["cls"] == 2:
                b["cls"] = 6
        img = cv2.imread(rec["path"])
        best = kibo_scan.get(key)
        kibo_boxes = []
        if best and best[0] >= KIBO_SCORE and color_ok(img, best[2], best[3], best[4], best[5]):
            kibo_boxes = [norm_kibo(img, b) for b in find_kibo(img, tpl)]
        if kibo_boxes:
            # Remove task-icon boxes that are actually the same kibo anchor.
            rec["boxes"] = [b for b in rec["boxes"]
                            if not (b["cls"] == 2 and any(
                                math.hypot(b["px"][0] + b["px"][2] / 2 - k["px"][0] - k["px"][2] / 2,
                                           b["px"][1] + b["px"][3] / 2 - k["px"][1] - k["px"][3] / 2) <= 38
                                for k in kibo_boxes))]
            rec["boxes"].extend(kibo_boxes)
        rec["kibo_real"] = kibo_boxes
    print("kibo frames", sum(1 for r in records.values() if r["kibo_real"]), flush=True)

    old_split = v3.load_old_split()
    old_neg = v3.old_negative_keys()
    kibo_frames = sorted(k for k, r in records.items() if r["kibo_real"] and k not in combat_keys)
    egg_frames = sorted(k for k, r in records.items()
                        if any(b["cls"] == 1 for b in r["boxes"]) and k not in combat_keys
                        and k not in kibo_frames)
    task_frames = sorted(k for k, r in records.items()
                         if any(b["cls"] == 2 for b in r["boxes"]) and k not in combat_keys
                         and k not in kibo_frames and k not in egg_frames)
    pos = kibo_frames + egg_frames
    if len(pos) < 100:
        pos += task_frames
    pos = pos[:100]
    if len(pos) < 100:
        raise SystemExit(f"not enough positive frames: {len(pos)}")
    neg = [k for k, r in records.items()
           if k not in combat_keys and not has_cls(r, (0, 1, 2))
           and not r["boxes"]]
    neg_old = [k for k in neg if k in old_neg]
    neg = (neg_old + [k for k in sorted(neg) if k not in neg_old])[:41]
    if len(neg) < 41:
        raise SystemExit(f"not enough negative frames: {len(neg)}")
    combat = sorted(combat_keys)
    selected = set(pos) | set(neg) | set(combat)
    if len(combat) != 59 or len(pos) != 100 or len(neg) != 41 or len(selected) != 200:
        raise SystemExit(f"bad composition combat={len(combat)} pos={len(pos)} neg={len(neg)} total={len(selected)}")

    train, val = v3.split_selection(selected, old_split)
    v3.write_dataset.__globals__["CLASS_NAMES"] = CLASS_NAMES
    v3.write_dataset(records, train, val)
    (DATASET / "data.yaml").write_text(
        "path: " + str(DATASET).replace("\\", "/") + "\n"
        "train: images/train\nval: images/val\nnc: 7\n"
        "names: [" + ", ".join(CLASS_NAMES) + "]\n", encoding="utf-8")

    VERIFY.mkdir(parents=True, exist_ok=True)
    (VERIFY / "scan_v4.json").write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    (VERIFY / "selection.json").write_text(json.dumps({
        "positive": pos, "negative": neg, "combat": combat,
        "kibo_frames": kibo_frames, "train": sorted(train), "val": sorted(val),
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    # 15 real-kibo samples with green boxes
    tiles = []
    for i, k in enumerate(kibo_frames[:15], 1):
        rec = records[k]
        img = cv2.imread(rec["path"])
        for b in rec["boxes"]:
            if b["cls"] != 0:
                continue
            x, y, w, h = b["px"]
            cv2.rectangle(img, (x, y), (x + w, y + h), COLORS[0], 2)
            cv2.putText(img, f"kibo {b.get('score', 0):.2f}", (x, max(12, y - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, COLORS[0], 1)
        cv2.putText(img, f"{i:02d} {k}", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        out = VERIFY / f"kibo_{i:02d}_{k.replace('/', '_').replace('.png', '')}.jpg"
        cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        tiles.append(cv2.resize(img, (384, 216)))
    while len(tiles) % 5:
        tiles.append(np.zeros((216, 384, 3), np.uint8))
    rows = [np.hstack(tiles[i:i + 5]) for i in range(0, len(tiles), 5)]
    cv2.imwrite(str(VERIFY / "kibo_real_sheet.jpg"), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 92])

    class_counts = Counter()
    for k in selected:
        for b in records[k]["boxes"]:
            class_counts[CLASS_NAMES[b["cls"]]] += 1
    counts = {n: class_counts.get(n, 0) for n in CLASS_NAMES}
    bad_bounds = v3.verify_bounds(records, selected)
    neg_clean = all(not has_cls(records[k], (0, 1, 2)) and not records[k]["boxes"] for k in neg)
    summary = {
        "frames": len(selected), "train": len(train), "val": len(val),
        "kibo_frames": len(kibo_frames), "kibo_samples": min(15, len(kibo_frames)),
        "composition": {"combat": len(combat), "positive": len(pos), "negative": len(neg)},
        "class_counts": counts, "boxes": sum(counts.values()),
        "bad_bounds": bad_bounds, "neg_clean": neg_clean,
        "pos_sources": {"kibo": sum(1 for k in pos if k in kibo_frames),
                        "egg": sum(1 for k in pos if k in egg_frames),
                        "task": sum(1 for k in pos if k in task_frames)},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if (len(selected) != 200 or len(train) != 160 or len(val) != 40 or bad_bounds
            or not neg_clean or len(kibo_frames) < 1):
        raise SystemExit("self-check FAILED")

    marker = {
        "total": 200, "train": 160, "val": 40,
        "boxes": sum(counts.values()), "class_counts": counts,
        "kibo_real_frames": len(kibo_frames),
        "composition": {"combat": 59, "positive": 100, "negative": 41},
        "ellipse_ry": 378, "ts": datetime.now().isoformat(timespec="seconds"),
    }
    MARKER.write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")
    for stale in (".v2_ready", ".v3_ready"):
        p = DATASET / stale
        if p.exists():
            p.unlink()
    print("WROTE", MARKER)
    print(json.dumps(marker, ensure_ascii=False))


if __name__ == "__main__":
    main()
