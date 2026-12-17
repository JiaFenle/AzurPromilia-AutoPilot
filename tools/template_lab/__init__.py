"""Lightweight APC-style template capture, cropping, and cross-page matrix lab."""

from .manifest import (
    DEFAULT_DATA_DIR,
    TemplateEntry,
    TemplateManifest,
    load_manifest,
    read_image_bgr,
    save_manifest,
    scale_roi,
    write_image_png,
)
from .cropper import batch_crop, crop_entry, export_template_index
from .matrix import evaluate_matrix, render_html_report

__all__ = [
    "DEFAULT_DATA_DIR",
    "TemplateEntry",
    "TemplateManifest",
    "load_manifest",
    "save_manifest",
    "scale_roi",
    "read_image_bgr",
    "write_image_png",
    "crop_entry",
    "batch_crop",
    "export_template_index",
    "evaluate_matrix",
    "render_html_report",
]
