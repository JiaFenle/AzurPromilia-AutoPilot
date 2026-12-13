"""Build the v3 buoy+combat YOLO dataset (200 frames: 59 combat / 100 positive / 41 negative, 6 classes).

Run from the repository root with the project venv:
    .venv/Scripts/python.exe -I tools/build_yolo_dataset_v3.py
"""

from __future__ import annotations

import json
import math
import os
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from src.image import waypoint_buoy as wb
from src.perception.combat_target import (
    detect_enemy_hp_bars,
    detect_kibo_nameplates,
    detect_lockon_star,
)

FRAME_ROOT = ROOT / "debug_frames"
DATASET = ROOT / "APAP_cnn_datasets_261210" / "yolo_buoy"
VERIFY = ROOT / ".verify" / "yolo-labels-v3"
SCAN_JSON = VERIFY / "scan_v3.json"
MARKER = DATASET / ".v3_ready"

CLASS_NAMES = ["buoy_kibo", "buoy_egg", "buoy_other", "hp_bar", "lockon", "kibo_ring"]
BUOY_CLASS = {"奇波": 0, "蛋": 1}
COMBAT_CLASS = {"hp_bar": 3, "lockon": 4, "kibo_ring": 5}
CLASS_COLORS = {
    0: (0, 255, 0),      # buoy_kibo  green
    1: (255, 160, 0),    # buoy_egg   blue
    2: (255, 0, 255),    # buoy_other magenta
    3: (0, 0, 255),      # hp_bar     red
    4: (0, 165, 255),    # lockon     orange
    5: (255, 255, 0),    # kibo_ring  cyan
}

ELL_X0, ELL_Y0 = wb.CX - wb.RX, wb.CY - wb.RY
ELL_X1, ELL_Y1 = wb.CX + wb.RX, wb.CY + wb.RY
MINIMAP_W, MINIMAP_H = 300, 280
HUD_Y = 944
TEMPLATE_SCORE = 0.75
ANCHOR_MERGE_DIST = 25.0
TEMPLATE_NMS_DIST = 12.0
ANCHOR_W, ANCHOR_H = 40, 44

TEMPLATES = {
    "奇波": ROOT / "assets" / "map" / "special_world_buoy_rgba.png",
    "蛋": ROOT / "assets" / "map" / "egg_world_buoy_rgba.png",
}


def key_of(path: str) -> str:
    return path.replace("\\", "/").replace("debug_frames/", "")


def load_frames():
    frames = {}
    for d in sorted(p for p in FRAME_ROOT.iterdir() if p.is_dir()):
        for p in sorted(d.glob("frame_*.png")):
            frames[f"{d.name}/{p.name}"] = p
    return frames


def load_old_split():
    split = {}
    for name in ("train", "val"):
        img_dir = DATASET / "images" / name
        if not img_dir.is_dir():
            continue
        for p in img_dir.glob("*.png"):
            stem = p.stem
            if "_frame_" in stem:
                d, f = stem.split("_frame_", 1)
                split[f"{d}/frame_{f}.png"] = name
    return split


def old_negative_keys():
    keys = set()
    for name in ("train", "val"):
        lbl_dir = DATASET / "labels" / name
        img_dir = DATASET / "images" / name
        if not img_dir.is_dir():
            continue
        for p in img_dir.glob("*.png"):
            lp = lbl_dir / (p.stem + ".txt")
            if lp.is_file() and not any(line.strip() for line in lp.read_text().splitlines()):
                d, f = p.stem.split("_frame_", 1)
                keys.add(f"{d}/frame_{f}.png")
    return keys


def load_templates():
    out = {}
    for kind, path in TEMPLATES.items():
        tpl = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if tpl is None or tpl.shape[2] != 4:
            raise SystemExit(f"bad template: {path}")
        out[kind] = tpl
    return out


def masked_ncc(gray: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    """Zero-mean normalized cross-correlation restricted to alpha pixels."""
    t = cv2.cvtColor(tpl[:, :, :3], cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    m = (tpl[:, :, 3] > 0).astype(np.float32)
    tm = t * m
    img = gray.astype(np.float32) / 255.0
    sum_m = float(m.sum())
    sum_t = float(tm.sum())
    var_t = float((t * t * m).sum()) - sum_t * sum_t / sum_m
    sum_i = cv2.matchTemplate(img, m, cv2.TM_CCORR)
    sum_i2 = cv2.matchTemplate(img * img, m, cv2.TM_CCORR)
    sum_it = cv2.matchTemplate(img, tm, cv2.TM_CCORR)
    mean_i = sum_i / sum_m
    var_i = sum_i2 - sum_i * mean_i
    num = sum_it - mean_i * sum_t
    res = num / np.sqrt(np.maximum(var_i, 1e-9) * max(var_t, 1e-9))
    return np.clip(res, -1.0, 1.0)


def in_ellipse(cx: float, cy: float) -> bool:
    return ((cx - wb.CX) / wb.RX) ** 2 + ((cy - wb.CY) / wb.RY) ** 2 <= 1.0


def match_template(img, tpl, kind):
    """Return (accepted matches, frame-wide max score) inside the centre ellipse."""
    th, tw = tpl.shape[:2]
    x0, y0 = int(ELL_X0), int(ELL_Y0)
    x1, y1 = int(ELL_X1) + 1, int(ELL_Y1) + 1
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(img.shape[1], x1), min(img.shape[0], y1)
    roi = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    res = masked_ncc(roi, tpl)
    res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)

    # Peak extraction with greedy NMS; score map coordinates are top-left.
    work = res.copy()
    peaks = []
    while True:
        idx = np.unravel_index(int(np.argmax(work)), work.shape)
        score = float(work[idx])
        if score < TEMPLATE_SCORE:
            break
        cx = x0 + idx[1] + (tw - 1) / 2.0
        cy = y0 + idx[0] + (th - 1) / 2.0
        if in_ellipse(cx, cy) and not (cx < MINIMAP_W and cy < MINIMAP_H) and cy < HUD_Y:
            peaks.append({"center": (cx, cy), "score": score, "w": tw, "h": th, "type": kind})
        r = int(math.ceil(TEMPLATE_NMS_DIST))
        work[max(0, idx[0] - r): idx[0] + r + 1, max(0, idx[1] - r): idx[1] + r + 1] = -1.0

    # Max score anywhere in the ellipse (used to vet negatives).
    max_score = 0.0
    ys, xs = np.where(res >= 0)
    if len(xs):
        cxs = x0 + xs + (tw - 1) / 2.0
        cys = y0 + ys + (th - 1) / 2.0
        ok = (((cxs - wb.CX) / wb.RX) ** 2 + ((cys - wb.CY) / wb.RY) ** 2 <= 1.0)
        ok &= ~((cxs < MINIMAP_W) & (cys < MINIMAP_H))
        ok &= cys < HUD_Y
        if ok.any():
            max_score = float(res[ys[ok], xs[ok]].max())
    return peaks, max_score


def buoy_cls(kind: str) -> int:
    return BUOY_CLASS.get(kind, 2)


def anchor_boxes(targets):
    boxes = []
    for t in targets:
        cx, cy = t["icon_center"]
        kind = t.get("type") or "未知"
        boxes.append({
            "center": (float(cx), float(cy)),
            "w": ANCHOR_W,
            "h": ANCHOR_H,
            "type": kind,
            "cls": buoy_cls(kind),
            "distance": t.get("distance"),
            "source": "anchor",
        })
    return boxes


def union_boxes(anchors, matches):
    boxes = list(anchors)
    for m in matches:
        cx, cy = m["center"]
        near = next((b for b in boxes
                     if math.hypot(cx - b["center"][0], cy - b["center"][1]) <= ANCHOR_MERGE_DIST), None)
        if near is not None:
            # The template is more reliable for the egg silhouette than the
            # colour classifier that produced the OCR anchor type.
            if m["type"] != near["type"]:
                near["type"] = m["type"]
                near["cls"] = buoy_cls(m["type"])
                near["template_score"] = round(m["score"], 4)
            continue
        w = max(40, int(round(m["w"] * 1.35)))
        h = max(44, int(round(m["h"] * 1.35)))
        boxes.append({"center": (cx, cy), "w": w, "h": h, "type": m["type"],
                      "cls": buoy_cls(m["type"]),
                      "score": round(m["score"], 4), "source": "template"})
    return boxes


def clip_norm(box, width, height):
    cx, cy = box["center"]
    w, h = box["w"], box["h"]
    x0 = max(0, min(width, int(round(cx - w / 2.0))))
    y0 = max(0, min(height, int(round(cy - h / 2.0))))
    x1 = max(0, min(width, int(round(cx + w / 2.0))))
    y1 = max(0, min(height, int(round(cy + h / 2.0))))
    if x1 <= x0:
        x0, x1 = max(0, x1 - 1), min(width, x0 + 1)
    if y1 <= y0:
        y0, y1 = max(0, y1 - 1), min(height, y0 + 1)
    bw, bh = x1 - x0, y1 - y0
    return {
        "cls": int(box.get("cls", 0)),
        "cx": (x0 + x1) / 2.0 / width,
        "cy": (y0 + y1) / 2.0 / height,
        "w": bw / width,
        "h": bh / height,
        "px": [x0, y0, bw, bh],
        "type": box.get("type") or "未知",
        "distance": box.get("distance"),
        "source": box.get("source", "anchor"),
    }


def bbox_norm(bbox, cls, width, height, kind=""):
    x, y, w, h = [int(round(v)) for v in bbox]
    x0 = max(0, min(width, x))
    y0 = max(0, min(height, y))
    x1 = max(0, min(width, x0 + max(1, w)))
    y1 = max(0, min(height, y0 + max(1, h)))
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    return {
        "cls": int(cls),
        "cx": (x0 + x1) / 2.0 / width,
        "cy": (y0 + y1) / 2.0 / height,
        "w": bw / width,
        "h": bh / height,
        "px": [x0, y0, bw, bh],
        "type": kind,
        "distance": None,
        "source": "combat_detect",
    }


def scan_all(frames):
    combat_raw = json.loads((FRAME_ROOT / "combat_scan.json").read_text(encoding="utf-8"))
    combat_keys = {key_of(x["file"]) for x in combat_raw}
    templates = load_templates()
    records = {}
    for i, (key, path) in enumerate(sorted(frames.items()), 1):
        img = cv2.imread(str(path))
        if img is None:
            raise SystemExit(f"cannot read {path}")
        wb.reset_tracking()
        result = wb.detect(img)
        anchors = anchor_boxes(result["targets"])
        matches, max_scores = [], {}
        for kind, tpl in templates.items():
            found, max_score = match_template(img, tpl, kind)
            matches.extend(found)
            max_scores[kind] = round(max_score, 4)
        boxes = [clip_norm(b, img.shape[1], img.shape[0]) for b in union_boxes(anchors, matches)]
        h, w = img.shape[:2]
        combat_hits = {"hp_bar": [], "lockon": [], "kibo_ring": []}
        for hit in detect_enemy_hp_bars(img):
            combat_hits["hp_bar"].append(bbox_norm(hit.bbox, 3, w, h, "hp_bar"))
        for hit in detect_lockon_star(img):
            combat_hits["lockon"].append(bbox_norm(hit.bbox, 4, w, h, "lockon"))
        for hit in detect_kibo_nameplates(img):
            combat_hits["kibo_ring"].append(bbox_norm(hit.bbox, 5, w, h, "kibo_ring"))
        for kind, hits in combat_hits.items():
            boxes.extend(hits)
        records[key] = {
            "key": key,
            "path": str(path),
            "width": img.shape[1],
            "height": img.shape[0],
            "ocr_path": result.get("path"),
            "anchors": [
                {"cx": t["icon_center"][0], "cy": t["icon_center"][1],
                 "type": t.get("type"), "distance": t.get("distance")}
                for t in result["targets"]
            ],
            "template_hits": [
                {"cx": round(m["center"][0], 1), "cy": round(m["center"][1], 1),
                 "score": round(m["score"], 4), "type": m["type"]}
                for m in matches
            ],
            "max_scores": max_scores,
            "boxes": boxes,
            "combat": key in combat_keys,
        }
        if i % 25 == 0 or i == len(frames):
            print(f"scan {i}/{len(frames)}", flush=True)
    return records, combat_keys


def has_buoy(record):
    return any(b["cls"] <= 2 for b in record["boxes"])


def pick_positive(records, combat_keys, old_split, limit=100):
    pos = [k for k, r in records.items() if has_buoy(r) and k not in combat_keys]
    by_dir = defaultdict(list)
    for k in pos:
        by_dir[k.split("/")[0]].append(k)
    order = []
    # 1) all positive frames from the kibo-preferred capture
    order += sorted(by_dir.get("20261213_101547", []))
    # 2) frames already used by the previous dataset, then the rest
    for d in ("20261213_101217", "20261213_100432"):
        keys = sorted(by_dir.get(d, []))
        order += [k for k in keys if k in old_split]
        order += [k for k in keys if k not in old_split]
    seen, uniq = set(), []
    for k in order:
        if k not in seen:
            seen.add(k)
            uniq.append(k)
    if len(uniq) < limit:
        raise SystemExit(f"not enough positive frames: {len(uniq)}")
    return uniq[:limit]


def pick_negative(records, combat_keys, old_neg, limit=41):
    neg = [k for k, r in records.items()
           if not has_buoy(r) and k not in combat_keys
           and max(r["max_scores"].values(), default=0.0) < TEMPLATE_SCORE]
    old = sorted(k for k in neg if k in old_neg)
    rest = sorted(k for k in neg if k not in old_neg)
    picked = old + rest
    if len(picked) < limit:
        raise SystemExit(f"not enough clean negative frames: {len(picked)}")
    return picked[:limit]


def contiguous_groups(keys):
    groups = []
    for key in sorted(keys, key=lambda k: (k.split("/")[0], int(k.rsplit("_", 1)[1].split(".")[0]))):
        d, f = key.split("/")
        idx = int(f.rsplit("_", 1)[1].split(".")[0])
        if groups and groups[-1]["dir"] == d and idx == groups[-1]["last"] + 1:
            groups[-1]["keys"].append(key)
            groups[-1]["last"] = idx
        else:
            groups.append({"dir": d, "keys": [key], "last": idx})
    return groups


def split_selection(keys, old_split):
    groups = contiguous_groups(keys)
    target = 40
    # DP: total frames -> (cost, list of group indices assigned to val)
    dp = {0: (0, [])}
    for gi, g in enumerate(groups):
        n = len(g["keys"])
        old_val = sum(1 for k in g["keys"] if old_split.get(k) == "val")
        old_train = sum(1 for k in g["keys"] if old_split.get(k) == "train")
        cost_val, cost_train = old_train, old_val
        nxt = dict(dp)
        for total, (cost, chosen) in dp.items():
            if total + n > target:
                continue
            cand = cost + cost_val
            if total + n not in nxt or cand < nxt[total + n][0]:
                nxt[total + n] = (cand, chosen + [gi])
        dp = nxt
    if target not in dp:
        raise SystemExit("cannot split 160/40 without crossing adjacent frames")
    val_groups = set(dp[target][1])
    val = set()
    for gi, g in enumerate(groups):
        if gi in val_groups:
            val.update(g["keys"])
    train = set(keys) - val
    assert len(val) == 40 and len(train) == 160
    return train, val


def write_dataset(records, train, val):
    for sub in ("images/train", "images/val", "labels/train", "labels/val"):
        d = DATASET / sub
        d.mkdir(parents=True, exist_ok=True)
        for p in d.iterdir():
            if p.is_file():
                p.unlink()
    for split, keys in (("train", train), ("val", val)):
        for key in keys:
            r = records[key]
            name = key.replace("/", "_")
            shutil.copy2(r["path"], DATASET / "images" / split / name)
            lines = []
            for b in r["boxes"]:
                lines.append(f"{b['cls']} {b['cx']:.6f} {b['cy']:.6f} {b['w']:.6f} {b['h']:.6f}")
            (DATASET / "labels" / split / (Path(name).stem + ".txt")).write_text(
                "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    (DATASET / "data.yaml").write_text(
        "path: " + str(DATASET).replace("\\", "/") + "\n"
        "train: images/train\nval: images/val\nnc: 6\n"
        "names: [" + ", ".join(CLASS_NAMES) + "]\n", encoding="utf-8")
    return len(train), len(val)


def stats_of(records, keys):
    boxes = [b for k in keys for b in records[k]["boxes"]]
    types = Counter(b["type"] for b in boxes)
    classes = Counter(CLASS_NAMES[b["cls"]] for b in boxes)
    kibo_frames = sum(1 for k in keys if any(b["cls"] == 0 for b in records[k]["boxes"]))
    return {
        "boxes": len(boxes),
        "types": dict(types),
        "classes": dict(classes),
        "kibo_frames": kibo_frames,
        "avg_boxes": round(len(boxes) / max(1, len(keys)), 3),
    }


def verify_bounds(records, keys):
    bad = []
    for k in keys:
        for b in records[k]["boxes"]:
            x, y, w, h = b["px"]
            if not (0 <= x < records[k]["width"] and 0 <= y < records[k]["height"]
                    and w > 0 and h > 0 and x + w <= records[k]["width"]
                    and y + h <= records[k]["height"]):
                bad.append(k)
            if not (0.0 <= b["cx"] <= 1.0 and 0.0 <= b["cy"] <= 1.0
                    and 0.0 < b["w"] <= 1.0 and 0.0 < b["h"] <= 1.0):
                bad.append(k)
    return sorted(set(bad))


def draw_sample(record, out_path, title=""):
    img = cv2.imread(record["path"])
    for b in record["boxes"]:
        x, y, w, h = b["px"]
        color = CLASS_COLORS.get(b["cls"], (0, 0, 255))
        cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
        label = CLASS_NAMES[b["cls"]]
        if b["cls"] <= 2 and b.get("distance") is not None:
            label += f" {b['distance']}m"
        if b.get("source") == "template":
            label += f" T{b.get('score', 0):.2f}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        cv2.rectangle(img, (x, max(0, y - th - 4)), (x + tw + 4, y), color, -1)
        cv2.putText(img, label, (x + 2, max(10, y - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (255, 255, 255), 1, cv2.LINE_AA)
    if not has_buoy(record):
        cv2.putText(img, "NO BUOY", (40, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 255), 3)
    if title:
        cv2.putText(img, title, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    cv2.imwrite(str(out_path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])


def make_v3_samples(records, combat, pos):
    VERIFY.mkdir(parents=True, exist_ok=True)
    # 20 combat frames, prioritising frames that actually contain combat UI boxes.
    def combat_rank(k):
        cls = Counter(b["cls"] for b in records[k]["boxes"] if b["cls"] >= 3)
        return (-len(cls), -sum(cls.values()), k)
    combat_keys = sorted(combat, key=combat_rank)[:20]
    # 10 buoy frames, always including the two previously-missed examples.
    buoy_keys = ["20261213_101217/frame_0033.png", "20261213_101217/frame_0075.png"]
    for k in sorted(pos):
        if len(buoy_keys) >= 10:
            break
        if k not in buoy_keys:
            buoy_keys.append(k)

    combat_tiles, buoy_tiles = [], []
    for i, k in enumerate(combat_keys, 1):
        out = VERIFY / f"combat_{i:02d}_{k.replace('/', '_').replace('.png', '')}.jpg"
        counts = Counter(CLASS_NAMES[b["cls"]] for b in records[k]["boxes"] if b["cls"] >= 3)
        draw_sample(records[k], out, f"combat {i:02d} " + " ".join(f"{n}:{c}" for n, c in sorted(counts.items())))
        tile = cv2.resize(cv2.imread(str(out)), (480, 270))
        combat_tiles.append(tile)
    for i, k in enumerate(buoy_keys, 1):
        out = VERIFY / f"buoy_{i:02d}_{k.replace('/', '_').replace('.png', '')}.jpg"
        counts = Counter(CLASS_NAMES[b["cls"]] for b in records[k]["boxes"] if b["cls"] <= 2)
        draw_sample(records[k], out, f"buoy {i:02d} " + " ".join(f"{n}:{c}" for n, c in sorted(counts.items())))
        tile = cv2.resize(cv2.imread(str(out)), (384, 216))
        buoy_tiles.append(tile)

    rows = [np.hstack(combat_tiles[i:i + 4]) for i in range(0, len(combat_tiles), 4)]
    cv2.imwrite(str(VERIFY / "combat_sheet.jpg"), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 90])
    rows = [np.hstack(buoy_tiles[i:i + 5]) for i in range(0, len(buoy_tiles), 5)]
    cv2.imwrite(str(VERIFY / "buoy_sheet.jpg"), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 90])
    return combat_keys, buoy_keys


def main():
    frames = load_frames()
    print(f"frames={len(frames)}")
    if len(frames) != 294:
        print(f"WARNING expected 294 frames, got {len(frames)}")
    records, combat_keys = scan_all(frames)
    old_split = load_old_split()
    old_neg = old_negative_keys()
    pos = pick_positive(records, combat_keys, old_split, 100)
    neg = pick_negative(records, combat_keys, old_neg, 41)
    combat = sorted(combat_keys)
    selected = set(pos) | set(neg) | set(combat)
    if len(combat) != 59:
        raise SystemExit(f"combat count {len(combat)} != 59")
    if len(selected) != 200:
        raise SystemExit(f"selected {len(selected)} != 200 (pos={len(pos)} neg={len(neg)} combat={len(combat)})")
    overlap = (set(pos) & set(neg)) | (set(pos) & set(combat)) | (set(neg) & set(combat))
    if overlap:
        raise SystemExit(f"classes overlap: {sorted(overlap)}")

    train, val = split_selection(selected, old_split)
    n_train, n_val = write_dataset(records, train, val)

    # scans are evidence for label provenance
    VERIFY.mkdir(parents=True, exist_ok=True)
    SCAN_JSON.write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    (VERIFY / "selection.json").write_text(json.dumps({
        "positive": pos, "negative": neg, "combat": combat,
        "train": sorted(train), "val": sorted(val),
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    combat_samples, buoy_samples = make_v3_samples(records, combat, pos)
    all_stats = stats_of(records, selected)
    pos_stats = stats_of(records, pos)
    neg_stats = stats_of(records, neg)
    train_stats = stats_of(records, train)
    val_stats = stats_of(records, val)

    bad_bounds = verify_bounds(records, selected)
    neg_clean = all(not has_buoy(records[k]) and max(records[k]["max_scores"].values(), default=0.0) < TEMPLATE_SCORE
                    for k in neg)
    neg_buoy_boxes = sum(1 for k in neg for b in records[k]["boxes"] if b["cls"] <= 2)
    combat_with_boxes = [k for k in combat if any(b["cls"] >= 3 for b in records[k]["boxes"])]
    combat_cls_counts = Counter(CLASS_NAMES[b["cls"]] for k in combat for b in records[k]["boxes"] if b["cls"] >= 3)

    mandatory = {
        "0033_kibo_332m": any(
            math.hypot(b["px"][0] + b["px"][2] / 2 - 1579, b["px"][1] + b["px"][3] / 2 - 465) <= 40
            and b["cls"] <= 2 and b["source"] == "anchor"
            for b in records["20261213_101217/frame_0033.png"]["boxes"]),
        "0075_egg_96m": any(
            math.hypot(b["px"][0] + b["px"][2] / 2 - 814, b["px"][1] + b["px"][3] / 2 - 882) <= 40
            and b["cls"] == 1
            for b in records["20261213_101217/frame_0075.png"]["boxes"]),
    }

    class_counts = {name: all_stats["classes"].get(name, 0) for name in CLASS_NAMES}
    summary = {
        "frames": len(selected), "train": n_train, "val": n_val,
        "composition": {"combat": len(combat), "positive": len(pos), "negative": len(neg)},
        "boxes": all_stats["boxes"], "class_counts": class_counts,
        "avg_boxes_all": all_stats["avg_boxes"], "avg_boxes_pos": pos_stats["avg_boxes"],
        "kibo_frames": all_stats["kibo_frames"],
        "train_boxes": train_stats["boxes"], "val_boxes": val_stats["boxes"],
        "neg_buoy_boxes": neg_buoy_boxes, "neg_clean": neg_clean,
        "combat_with_boxes": len(combat_with_boxes), "combat_class_counts": dict(combat_cls_counts),
        "bad_bounds": bad_bounds,
        "mandatory": mandatory, "combat_samples": len(combat_samples), "buoy_samples": len(buoy_samples),
        "old_neg_used": len([k for k in neg if k in old_neg]),
        "unreliable_classes": [n for n in CLASS_NAMES[3:] if class_counts[n] < 10],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    checks = (len(selected) == 200 and n_train == 160 and n_val == 40
              and len(combat) == 59 and len(pos) == 100 and len(neg) == 41
              and not bad_bounds and neg_clean and neg_buoy_boxes == 0
              and len(combat_samples) == 20 and len(buoy_samples) == 10
              and all(mandatory.values()))
    if not checks:
        raise SystemExit("self-check FAILED; marker not written")

    marker = {
        "total": 200, "train": 160, "val": 40,
        "boxes": all_stats["boxes"], "class_counts": class_counts,
        "composition": {"combat": 59, "positive": 100, "negative": 41},
        "kibo_frames": all_stats["kibo_frames"], "ellipse_ry": 378,
        "unreliable_classes": summary["unreliable_classes"],
        "ts": datetime.now().isoformat(timespec="seconds"),
    }
    MARKER.write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")
    print("WROTE", MARKER)
    print(json.dumps(marker, ensure_ascii=False))


if __name__ == "__main__":
    main()