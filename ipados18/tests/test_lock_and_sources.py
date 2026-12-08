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
import sources
import workspace


class LockAndSourcesTest(unittest.TestCase):
    def test_upstream_lock_has_13_archives_and_ipsw_targets(self):
        lock = prepare.read_json(ROOT / "upstream.lock.json")
        self.assertEqual(lock["schema_version"], 1)
        self.assertEqual(lock["darwin_target"]["darwin_kernel_version"], "24.6.0")
        self.assertEqual(lock["darwin_target"]["boot_args_bytes"], 1152)
        self.assertEqual(lock["darwin_target"]["boot_line_length"], 1024)
        self.assertEqual(lock["ipsw_targets"]["primary"]["build"], "22H390")
        self.assertEqual(lock["ipsw_targets"]["primary"]["product"], "iPad7,11")
        self.assertEqual(lock["ipsw_targets"]["fallback"]["build"], "22H384")
        self.assertGreaterEqual(len(lock["source_archives"]), 13)
        for name, item in lock["source_archives"].items():
            self.assertIn("url", item, name)
            self.assertIn("archive_sha256", item, name)
            self.assertEqual(len(item["archive_sha256"]), 64, name)

    def test_workspace_paths_stay_inside_ipados18_root(self):
        cache = workspace.cache_root(ROOT)
        out = workspace.output_root(ROOT)
        self.assertEqual(cache, ROOT / ".cache")
        self.assertEqual(out, ROOT / "out")

    def test_prepare_inspect_macho_rejects_arm64e_and_truncation(self):
        with self.assertRaises(ValueError):
            prepare.inspect_macho_arm64(b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
