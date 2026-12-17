"""Cross-page template matching matrix evaluator and HTML heatmap renderer."""

from __future__ import annotations

from datetime import datetime
import html
import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .cropper import template_output_path
from .manifest import TemplateEntry, TemplateManifest, read_image_bgr, scale_roi


def _discover_captures(data_dir: Path) -> dict[str, list[Path]]:
    captures_root = data_dir / "captures"
    if not captures_root.exists():
        return {}
    pages: dict[str, list[Path]] = {}
    for page_dir in sorted(p for p in captures_root.iterdir() if p.is_dir()):
        imgs = sorted(page_dir.glob("*.png"))
        if imgs:
            pages[page_dir.name] = imgs
    return pages


def _match_score(frame_bgr: np.ndarray, tpl_bgr: np.ndarray, entry: TemplateEntry) -> float:
    region = frame_bgr
    if entry.search_roi is not None:
        fh, fw = frame_bgr.shape[:2]
        x, y, rw, rh = scale_roi(entry.search_roi, entry.base_size, (fw, fh))
        region = frame_bgr[y : y + rh, x : x + rw]
    rh, rw = region.shape[:2]
    th, tw = tpl_bgr.shape[:2]
    if rh < th or rw < tw:
        return 0.0
    res = cv2.matchTemplate(region, tpl_bgr, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, _ = cv2.minMaxLoc(res)
    if np.isnan(max_val) or np.isinf(max_val):
        return 0.0
    return float(max_val)


def evaluate_matrix(
    data_dir: Path,
    manifest: TemplateManifest,
    margin_warn: float = 0.08,
    margin_fail: float = 0.03,
) -> dict[str, Any]:
    """Run all templates against all captured pages and compute margin & status."""
    page_files = _discover_captures(data_dir)
    all_pages = sorted(page_files.keys())
    frame_cache: dict[Path, np.ndarray] = {}
    for files in page_files.values():
        for f in files:
            frame_cache[f] = read_image_bgr(f)

    rows: list[dict[str, Any]] = []
    summary = {"PASS": 0, "WARN": 0, "FAIL": 0, "ERROR": 0}

    for entry in manifest.templates:
        tpl_path = template_output_path(data_dir, entry)
        if not tpl_path.exists():
            summary["ERROR"] += 1
            rows.append(
                {
                    "name": entry.name,
                    "page": entry.page,
                    "threshold": entry.threshold,
                    "status": "ERROR",
                    "error": f"Template PNG missing: {tpl_path.name}",
                    "min_pos": 0.0,
                    "max_neg": 0.0,
                    "worst_neg_page": "",
                    "margin": 0.0,
                    "recommended_threshold": entry.threshold,
                    "page_scores": {},
                }
            )
            continue

        tpl_bgr = read_image_bgr(tpl_path)
        pos_scores: list[float] = []
        neg_scores: list[tuple[float, str]] = []
        page_scores: dict[str, float] = {}

        for page_name in all_pages:
            scores = [_match_score(frame_cache[f], tpl_bgr, entry) for f in page_files[page_name]]
            if not scores:
                continue
            if page_name == entry.page:
                pos_scores.extend(scores)
                page_scores[page_name] = round(min(scores), 4)
            else:
                best_neg = max(scores)
                neg_scores.append((best_neg, page_name))
                page_scores[page_name] = round(best_neg, 4)

        if not pos_scores:
            summary["ERROR"] += 1
            rows.append(
                {
                    "name": entry.name,
                    "page": entry.page,
                    "threshold": entry.threshold,
                    "status": "ERROR",
                    "error": f"No positive captures found for page {entry.page!r}",
                    "min_pos": 0.0,
                    "max_neg": 0.0,
                    "worst_neg_page": "",
                    "margin": 0.0,
                    "recommended_threshold": entry.threshold,
                    "page_scores": page_scores,
                }
            )
            continue

        min_pos = min(pos_scores)
        if neg_scores:
            max_neg, worst_neg_page = max(neg_scores, key=lambda x: x[0])
        else:
            max_neg, worst_neg_page = 0.0, ""

        margin = min_pos - max_neg
        if min_pos > max_neg:
            rec_thr = max(0.50, min(0.98, (min_pos + max_neg) / 2.0))
        else:
            rec_thr = max(0.50, min(0.98, min_pos))

        if min_pos < entry.threshold or max_neg >= entry.threshold or margin < margin_fail:
            status = "FAIL"
        elif margin < margin_warn:
            status = "WARN"
        else:
            status = "PASS"

        summary[status] += 1
        rows.append(
            {
                "name": entry.name,
                "page": entry.page,
                "threshold": round(entry.threshold, 4),
                "status": status,
                "min_pos": round(min_pos, 4),
                "max_neg": round(max_neg, 4),
                "worst_neg_page": worst_neg_page,
                "margin": round(margin, 4),
                "recommended_threshold": round(rec_thr, 4),
                "page_scores": page_scores,
            }
        )

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "pages": all_pages,
        "summary": summary,
        "rows": rows,
    }
    report_path = data_dir / "reports" / "matrix_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def render_html_report(report: dict[str, Any], out_path: Path) -> Path:
    """Render a standalone color-coded HTML heatmap from an evaluation report."""
    pages: list[str] = report.get("pages", [])
    rows: list[dict[str, Any]] = report.get("rows", [])
    summary: dict[str, int] = report.get("summary", {})

    page_headers = "".join(f"<th>{html.escape(p)}</th>" for p in pages)
    body_rows: list[str] = []
    for r in rows:
        st = r["status"]
        badge_cls = st.lower()
        cells = []
        for p in pages:
            val = r.get("page_scores", {}).get(p)
            if val is None:
                cells.append("<td>-</td>")
                continue
            is_pos = p == r["page"]
            if is_pos:
                cls = "pos-ok" if val >= r["threshold"] else "pos-bad"
            else:
                cls = "neg-bad" if val >= r["threshold"] else ("neg-warn" if val >= r["threshold"] - 0.08 else "neg-ok")
            cells.append(f'<td class="{cls}">{val:.3f}</td>')
        body_rows.append(
            "<tr>"
            f"<td><strong>{html.escape(r['name'])}</strong></td>"
            f"<td>{html.escape(r['page'])}</td>"
            f'<td><span class="badge {badge_cls}">{st}</span></td>'
            f"<td>{r['min_pos']:.3f}</td>"
            f"<td>{r['max_neg']:.3f}</td>"
            f"<td>{html.escape(r['worst_neg_page'] or '-')}</td>"
            f"<td>{r['margin']:.3f}</td>"
            f"<td>{r['recommended_threshold']:.3f}</td>"
            + "".join(cells)
            + "</tr>"
        )

    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>APAP Template Lab Matrix</title>
<style>
body{{font-family:Segoe UI,system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:24px}}
h1{{margin:0 0 8px;font-size:20px}}
.meta{{color:#94a3b8;font-size:13px;margin-bottom:16px}}
table{{border-collapse:collapse;width:100%;font-size:13px;background:#1e293b}}
th,td{{border:1px solid #334155;padding:6px 10px;text-align:center}}
th{{background:#0f172a;position:sticky;top:0}}
td:first-child{{text-align:left}}
.badge{{padding:2px 8px;border-radius:999px;font-weight:600;font-size:11px}}
.pass{{background:#14532d;color:#86efac}} .warn{{background:#713f12;color:#fde047}}
.fail,.error{{background:#7f1d1d;color:#fca5a5}}
.pos-ok{{background:#14532d66}} .pos-bad{{background:#7f1d1d99}}
.neg-ok{{background:#0f172a}} .neg-warn{{background:#713f1266}} .neg-bad{{background:#991b1baa;font-weight:700}}
</style></head><body>
<h1>APAP Template Lab - Cross-Page Matching Matrix</h1>
<div class="meta">Generated: {html.escape(str(report.get("generated_at", "")))} |
PASS: {summary.get("PASS", 0)} | WARN: {summary.get("WARN", 0)} |
FAIL: {summary.get("FAIL", 0)} | ERROR: {summary.get("ERROR", 0)}</div>
<table><thead><tr>
<th>Template</th><th>Page</th><th>Status</th><th>Min Pos</th><th>Max Neg</th>
<th>Worst Neg Page</th><th>Margin</th><th>Rec Thr</th>{page_headers}
</tr></thead><tbody>{"".join(body_rows)}</tbody></table></body></html>"""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path
