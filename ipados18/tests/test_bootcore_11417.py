# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import prepare


class BootCore11417Test(unittest.TestCase):
    def test_bootcore_receipt_confirms_1152_byte_abi(self):
        receipt_path = ROOT / "out/bootcore/receipt.json"
        if not receipt_path.is_file():
            self.skipTest("bootcore receipt not yet generated")
        rec = prepare.read_json(receipt_path)
        self.assertTrue(rec["official_11417_boot_args_abi"])
        self.assertEqual(rec["boot_args_bytes"], 1152)
        self.assertEqual(rec["boot_line_length"], 1024)

    def test_iig_probe_confirms_kernelcontent_compatibility(self):
        probe_path = ROOT / "out/iig-probe/default/receipt.json"
        if not probe_path.is_file():
            self.skipTest("iig probe receipt not yet generated")
        rec = prepare.read_json(probe_path)
        self.assertTrue(rec["iorpc_field_compatible"])
        self.assertTrue(rec["target_has_kernelContent"])


if __name__ == "__main__":
    unittest.main()
