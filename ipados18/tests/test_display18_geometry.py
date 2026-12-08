# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mindone_display18_geometry as geom


class Display18GeometryTest(unittest.TestCase):
    def test_native_scale_and_points(self):
        self.assertEqual(geom.PANEL_WIDTH_PX, 1080)
        self.assertEqual(geom.PANEL_HEIGHT_PX, 1240)
        self.assertEqual(geom.DISPLAY_SCALE, 2)
        self.assertEqual(geom.LOGICAL_WIDTH_PT, 540)
        self.assertEqual(geom.LOGICAL_HEIGHT_PT, 620)
        self.assertEqual(geom.PRIMARY_SUBTYPE, 2266)
        self.assertIn(2160, geom.ALLOWED_SUBTYPES)
        self.assertEqual(geom.STATUS_BAR_HEIGHT_PT, 24.0)
        self.assertEqual(geom.DOCK_CONFIG["max_icons"], 5)
        self.assertFalse(geom.DOCK_CONFIG["recents_enabled"])

    def test_home_and_cc18_grids_fit_square_canvas(self):
        for name in ("4x4", "5x4"):
            fit = geom.home_grid_fit(name)
            self.assertTrue(fit["fits"], name)
            self.assertGreater(fit["h_gap"], 0.0, name)
            self.assertGreater(fit["v_gap"], 0.0, name)
        cc = geom.cc18_grid_fit()
        self.assertTrue(cc["fits"])
        usable = geom.usable_height_without_kb_bar()
        self.assertGreater(usable["ratio"], 0.85)


if __name__ == "__main__":
    unittest.main()
