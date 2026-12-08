#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mindone_display_geometry as mdg


class TestMindOneDisplayGeometry(unittest.TestCase):
    def test_panel_and_stride_invariants(self):
        doc = mdg.build_geometry()
        panel = doc["panel"]
        self.assertEqual(panel["px"], [1080, 1240])
        self.assertEqual(panel["mm"], [67.06, 77.0])
        self.assertEqual(panel["stride_bytes"], 4352)
        self.assertEqual(panel["stride_px"], 1088)
        self.assertTrue(panel["stride_aligned_64"])
        self.assertEqual(round(panel["ppi_diag"]), 409)
        self.assertEqual(panel["refresh_modes_hz"], [60, 96])

    def test_points_and_scale_modes(self):
        doc = mdg.build_geometry()
        self.assertEqual(doc["points"], [540.0, 620.0])
        scales = {row["mode"]: row for row in doc["scale"]}
        self.assertTrue(scales["2x"]["integral"])
        self.assertFalse(scales["2x"]["needs_scaler"])
        self.assertEqual(scales["2x"]["points"], [540.0, 620.0])
        self.assertEqual(scales["2x"]["render_px"], [1080, 1240])
        self.assertFalse(scales["3x"]["integral"])
        self.assertTrue(scales["native2.5"]["needs_scaler"])

    def test_notchless_status_bar_and_safe_areas(self):
        doc = mdg.build_geometry()
        self.assertIsNone(doc["status_bar"]["shape"])
        self.assertEqual(doc["status_bar"]["provider"], "_UIStatusBarVisualProvider_LegacyPhone")
        self.assertEqual(doc["status_bar"]["height"], 20.0)
        self.assertEqual(doc["safe_area"]["portrait"], {"top": 20.0, "left": 0.0, "bottom": 21.0, "right": 0.0})
        self.assertEqual(doc["safe_area"]["landscape"], {"top": 0.0, "left": 0.0, "bottom": 21.0, "right": 0.0})
        self.assertEqual(doc["safe_area"]["periphery"], {"top": 0.0, "left": 0.0, "bottom": 0.0, "right": 0.0})

    def test_control_center_fit4_symmetry(self):
        doc = mdg.build_geometry()
        cc = doc["control_center"]
        self.assertEqual(cc["recommended"], "fit4")
        self.assertEqual(cc["recommended_5col"], "fit5")
        cands = {c["name"]: c for c in cc["candidates"]}
        fit4 = cands["fit4"]
        self.assertEqual(fit4["columns"], 4)
        self.assertEqual(fit4["item"], 78)
        self.assertEqual(fit4["gutter"], 16)
        self.assertEqual(fit4["margin"], 90.0)
        self.assertEqual(fit4["grid_w"], 360)
        self.assertEqual(fit4["grid_h"], 548)
        self.assertTrue(fit4["fits"])
        self.assertTrue(fit4["objc_hookable"])
        self.assertAlmostEqual(2 * fit4["margin"] + fit4["grid_w"], 540.0)

    def test_keyboard_derived_mapping(self):
        doc = mdg.build_geometry()
        kb = doc["keyboard"]
        self.assertEqual(kb["family"], "iPhone-PortraitTruffle")
        self.assertFalse(kb["derived_match"])
        self.assertEqual(kb["reference_size_map"]["portrait"], [430.0, 932.0])
        self.assertEqual(kb["reference_size_map"]["landscape"], [932.0, 430.0])
        self.assertIn(tuple(kb["reference_size_map"]["portrait"]), mdg.KB_DERIVED)

    def test_mobilegestalt_key_and_kernel_block(self):
        doc = mdg.build_geometry()
        mg = doc["mobilegestalt"]
        self.assertEqual(mg["main-screen-width"], 1080)
        self.assertEqual(mg["main-screen-height"], 1240)
        self.assertEqual(mg["main-screen-scale"], 2)
        self.assertEqual(mg["main-screen-pitch"], 409)
        self.assertEqual(mg["screen_class_key"], "0x43804d8020199")
        fb = doc["kernel"]["SweetFramebuffer"]
        self.assertEqual(fb["width"], 1080)
        self.assertEqual(fb["height"], 1240)
        self.assertEqual(fb["stride"], 4352)
        self.assertEqual(fb["fDotPitch"], 409)
        hid = doc["kernel"]["SweetHID"]
        self.assertEqual(hid["SurfaceWidth_16_16"], 6706 * 65536 // 100)
        self.assertEqual(hid["SurfaceHeight_16_16"], 7700 * 65536 // 100)

    def test_adt_subtype_and_corner_validation(self):
        doc0 = mdg.build_geometry(subtype=2436, corner_radius_px=0)
        self.assertEqual(doc0["adt"]["/product/display-corner-radius"], [0, 1])
        self.assertEqual(doc0["adt"]["corner_radius_source"], "unmeasured")
        doc24 = mdg.build_geometry(subtype=2436, corner_radius_px=24)
        self.assertEqual(doc24["adt"]["/product/display-corner-radius"], [24, 2])
        self.assertEqual(doc24["adt"]["corner_radius_pt"], 12.0)
        self.assertEqual(doc24["adt"]["corner_radius_source"], "measured")
        for bad_sub in (999, 2556, 2796):
            with self.assertRaises(ValueError):
                mdg.build_geometry(subtype=bad_sub)
        with self.assertRaises(ValueError):
            mdg.build_geometry(corner_radius_px=-1)

    def test_cli_geometry_output(self):
        script = Path(__file__).resolve().parent / "mindone_display_geometry.py"
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "geom.json"
            res = subprocess.run(
                [sys.executable, str(script), "geometry", "--out", str(out_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(res.returncode, 0)
            data = json.loads(out_path.read_text())
            self.assertEqual(data["points"], [540.0, 620.0])
            self.assertEqual(data["kernel"]["SweetFramebuffer"]["fDotPitch"], 409)
            bad = subprocess.run(
                [sys.executable, str(script), "geometry", "--subtype", "2556", "--out", str(out_path)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad.returncode, 0)


if __name__ == "__main__":
    unittest.main()
