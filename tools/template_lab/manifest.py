"""Manifest schema, ROI scaling, and Unicode-safe image I/O for Template Lab."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

DEFAULT_DATA_DIR = Path(r"D:\Code\APAP-Private\template_lab_data")


def read_image_bgr(path: Path) -> np.ndarray:
    """Read an image into BGR ndarray with full Windows Unicode path support."""
    data = np.fromfile(str(path), dtype=np.uint8)
    if data.size == 0:
        raise FileNotFoundError(f"Empty or unreadable image file: {path}")
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Failed to decode image: {path}")
    return img


def write_image_png(path: Path, image: np.ndarray) -> None:
    """Write a lossless PNG image with full Windows Unicode path support."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError(f"Failed to encode PNG for: {path}")
    buf.tofile(str(path))


@dataclass
class TemplateEntry:
    name: str
    page: str
    source_image: str
    roi: list[int]
    base_size: list[int] = field(default_factory=lambda: [1920, 1080])
    search_roi: list[int] | None = None
    threshold: float = 0.85
    notes: str = ""

    def validate(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("TemplateEntry.name must be non-empty")
        if not self.page or not self.page.strip():
            raise ValueError("TemplateEntry.page must be non-empty")
        if len(self.roi) != 4 or self.roi[2] <= 0 or self.roi[3] <= 0:
            raise ValueError(f"Invalid roi for {self.name}: {self.roi}")
        if len(self.base_size) != 2 or self.base_size[0] <= 0 or self.base_size[1] <= 0:
            raise ValueError(f"Invalid base_size for {self.name}: {self.base_size}")
        if self.search_roi is not None:
            if len(self.search_roi) != 4 or self.search_roi[2] <= 0 or self.search_roi[3] <= 0:
                raise ValueError(f"Invalid search_roi for {self.name}: {self.search_roi}")


@dataclass
class TemplateManifest:
    version: int = 1
    templates: list[TemplateEntry] = field(default_factory=list)

    def get(self, name: str) -> TemplateEntry | None:
        for item in self.templates:
            if item.name == name:
                return item
        return None

    def upsert(self, entry: TemplateEntry) -> None:
        entry.validate()
        for idx, existing in enumerate(self.templates):
            if existing.name == entry.name:
                self.templates[idx] = entry
                return
        self.templates.append(entry)


def load_manifest(path: Path) -> TemplateManifest:
    if not path.exists():
        return TemplateManifest()
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    entries = [TemplateEntry(**item) for item in raw.get("templates", [])]
    for e in entries:
        e.validate()
    return TemplateManifest(version=int(raw.get("version", 1)), templates=entries)


def save_manifest(manifest: TemplateManifest, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": manifest.version,
        "templates": [asdict(t) for t in manifest.templates],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def scale_roi(
    roi: list[int],
    base_size: list[int],
    target_size: tuple[int, int],
) -> tuple[int, int, int, int]:
    """Scale [x, y, w, h] from base_size (bw, bh) to target_size (tw, th), clamped."""
    bw, bh = int(base_size[0]), int(base_size[1])
    tw, th = int(target_size[0]), int(target_size[1])
    sx = tw / float(bw)
    sy = th / float(bh)
    x = max(0, min(tw - 1, int(round(roi[0] * sx))))
    y = max(0, min(th - 1, int(round(roi[1] * sy))))
    w = max(1, min(tw - x, int(round(roi[2] * sx))))
    h = max(1, min(th - y, int(round(roi[3] * sy))))
    return x, y, w, h
