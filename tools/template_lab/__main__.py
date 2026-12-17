"""CLI entrypoint: python -m tools.template_lab {capture|pick|crop|matrix}."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .capture import run_hotkey_capture
from .cropper import batch_crop, export_template_index, pick_roi_interactive
from .manifest import DEFAULT_DATA_DIR, load_manifest
from .matrix import evaluate_matrix, render_html_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.template_lab",
        description="APAP Template Lab: hotkey burst capture, ROI cropper, and cross-page matching matrix.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help=f"Private data directory outside Git (default: {DEFAULT_DATA_DIR})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_cap = sub.add_parser("capture", help="Hotkey burst capture (F8) for a game UI page.")
    p_cap.add_argument("--page", required=True, help="Logical page/screen ID, e.g. mail, home, daily")
    p_cap.add_argument("--window", default="Azur Promilia", help="Window title substring to capture")

    p_pick = sub.add_parser("pick", help="Interactively pick ROI on a captured frame and save template.")
    p_pick.add_argument("--page", required=True, help="Logical page/screen ID")
    p_pick.add_argument("--name", required=True, help="Unique template ID, e.g. mail_claim_all")
    p_pick.add_argument("--source", type=Path, default=None, help="Optional specific PNG path")
    p_pick.add_argument("--threshold", type=float, default=0.85, help="Default match threshold")

    sub.add_parser("crop", help="Batch-crop all templates in templates.json and export JSON + C# IDs.")

    p_mat = sub.add_parser("matrix", help="Evaluate all templates against all captured pages.")
    p_mat.add_argument("--html", action="store_true", help="Also generate HTML heatmap report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    data_dir: Path = args.data_dir
    manifest_path = data_dir / "templates.json"

    if args.command == "capture":
        run_hotkey_capture(data_dir=data_dir, page=args.page, window_title=args.window)
        return 0

    if args.command == "pick":
        entry = pick_roi_interactive(
            data_dir=data_dir,
            manifest_path=manifest_path,
            page=args.page,
            name=args.name,
            source_image=args.source,
            threshold=args.threshold,
        )
        print(f"[pick] Saved {entry.name} ({entry.page}) roi={entry.roi}")
        return 0

    if args.command == "crop":
        manifest = load_manifest(manifest_path)
        cropped = batch_crop(data_dir, manifest)
        json_path, cs_path = export_template_index(data_dir, manifest)
        print(f"[crop] Cropped {len(cropped)} templates -> {json_path.name}, {cs_path.name}")
        return 0

    if args.command == "matrix":
        manifest = load_manifest(manifest_path)
        report = evaluate_matrix(data_dir, manifest)
        s = report["summary"]
        print(f"[matrix] PASS={s['PASS']} WARN={s['WARN']} FAIL={s['FAIL']} ERROR={s['ERROR']}")
        for row in report["rows"]:
            print(
                f"  [{row['status']:5s}] {row['name']} ({row['page']}): "
                f"min_pos={row['min_pos']:.3f} max_neg={row['max_neg']:.3f} "
                f"worst_neg={row['worst_neg_page'] or '-'} margin={row['margin']:.3f} "
                f"rec_thr={row['recommended_threshold']:.3f}"
            )
        if args.html:
            html_path = render_html_report(report, data_dir / "reports" / "matrix_report.html")
            print(f"[matrix] HTML report -> {html_path}")
        return 1 if (s["FAIL"] > 0 or s["ERROR"] > 0) else 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
