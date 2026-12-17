"""Deterministic pure-logic unit tests for tools.template_lab."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from tools.template_lab.cropper import batch_crop, export_template_index
from tools.template_lab.manifest import (
    TemplateEntry,
    TemplateManifest,
    load_manifest,
    save_manifest,
    scale_roi,
    write_image_png,
)
from tools.template_lab.matrix import evaluate_matrix, render_html_report


def _make_textured_canvas(seed: int, width: int = 320, height: int = 240) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(15, 70, size=(height, width, 3), dtype=np.uint8)


def _draw_unique_badge(img: np.ndarray, x: int, y: int) -> None:
    cv2.rectangle(img, (x, y), (x + 48, y + 28), (30, 195, 245), -1)
    cv2.circle(img, (x + 14, y + 14), 8, (25, 40, 180), -1)
    cv2.line(img, (x + 26, y + 8), (x + 42, y + 20), (255, 255, 255), 2)


def _draw_shared_close_btn(img: np.ndarray, x: int, y: int) -> None:
    cv2.rectangle(img, (x, y), (x + 28, y + 28), (220, 220, 220), -1)
    cv2.line(img, (x + 6, y + 6), (x + 22, y + 22), (30, 30, 30), 2)
    cv2.line(img, (x + 22, y + 6), (x + 6, y + 22), (30, 30, 30), 2)


class TemplateLabTest(unittest.TestCase):
    def test_manifest_roundtrip_and_scale_roi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "templates.json"
            m = TemplateManifest()
            m.upsert(TemplateEntry(name="mail_claim", page="mail", source_image="captures/mail/a.png", roi=[100, 200, 80, 40]))
            m.upsert(TemplateEntry(name="mail_claim", page="mail", source_image="captures/mail/b.png", roi=[120, 210, 90, 45]))
            save_manifest(m, mpath)

            loaded = load_manifest(mpath)
            self.assertEqual(len(loaded.templates), 1)
            self.assertEqual(loaded.get("mail_claim").roi, [120, 210, 90, 45])

            scaled = scale_roi([960, 540, 192, 108], [1920, 1080], (1280, 720))
            self.assertEqual(scaled, (640, 360, 128, 72))

    def test_crop_export_and_matrix_pass_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            mail_img = _make_textured_canvas(seed=101)
            _draw_unique_badge(mail_img, 40, 60)
            _draw_shared_close_btn(mail_img, 270, 12)
            mail_path = data_dir / "captures" / "mail" / "mail_001.png"
            write_image_png(mail_path, mail_img)

            home_img = _make_textured_canvas(seed=202)
            _draw_shared_close_btn(home_img, 270, 12)
            home_path = data_dir / "captures" / "home" / "home_001.png"
            write_image_png(home_path, home_img)

            manifest = TemplateManifest(
                templates=[
                    TemplateEntry(
                        name="mail_claim_all",
                        page="mail",
                        source_image="captures/mail/mail_001.png",
                        roi=[40, 60, 49, 29],
                        base_size=[320, 240],
                        threshold=0.85,
                    ),
                    TemplateEntry(
                        name="shared_close_btn",
                        page="mail",
                        source_image="captures/mail/mail_001.png",
                        roi=[270, 12, 29, 29],
                        base_size=[320, 240],
                        threshold=0.85,
                    ),
                ]
            )

            cropped = batch_crop(data_dir, manifest)
            self.assertEqual(len(cropped), 2)
            for p in cropped:
                self.assertTrue(p.exists())

            json_idx, cs_idx = export_template_index(data_dir, manifest)
            idx_data = json.loads(json_idx.read_text(encoding="utf-8"))
            self.assertEqual(len(idx_data["templates"]), 2)
            cs_text = cs_idx.read_text(encoding="utf-8")
            self.assertIn('public const string MailClaimAll = "mail_claim_all";', cs_text)
            self.assertIn('public const string SharedCloseBtn = "shared_close_btn";', cs_text)

            report = evaluate_matrix(data_dir, manifest)
            by_name = {r["name"]: r for r in report["rows"]}
            self.assertEqual(by_name["mail_claim_all"]["status"], "PASS")
            self.assertGreaterEqual(by_name["mail_claim_all"]["min_pos"], 0.99)
            self.assertGreater(by_name["mail_claim_all"]["margin"], 0.15)

            self.assertEqual(by_name["shared_close_btn"]["status"], "FAIL")
            self.assertEqual(by_name["shared_close_btn"]["worst_neg_page"], "home")
            self.assertGreaterEqual(by_name["shared_close_btn"]["max_neg"], 0.99)

            html_path = render_html_report(report, data_dir / "reports" / "matrix_report.html")
            html_text = html_path.read_text(encoding="utf-8")
            self.assertIn("mail_claim_all", html_text)
            self.assertIn("shared_close_btn", html_text)


if __name__ == "__main__":
    unittest.main()
