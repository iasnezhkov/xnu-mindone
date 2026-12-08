# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import plistlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import rootfs_prepare


class RootfsPrepare18Test(unittest.TestCase):
    def test_default_preferences_disable_stage_manager_and_recents(self):
        prefs = rootfs_prepare.default_preferences_payloads()
        sb = prefs["var/mobile/Library/Preferences/com.apple.springboard.plist"]
        self.assertFalse(sb["SBShowRecentsInDock"])
        self.assertFalse(sb["SBChamoisWindowingEnabled"])
        uikit = prefs["var/mobile/Library/Preferences/com.apple.UIKit.plist"]
        self.assertEqual(uikit["UIPreferredContentSizeCategoryName"], "UICTContentSizeCategoryXL")
        kb = prefs["var/mobile/Library/Preferences/com.apple.Preferences.plist"]
        self.assertFalse(kb["KeyboardAssistant"])

    def test_merge_plist_preserves_bk_no_watchdogs_and_stamps_ipados18_identity(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sb_path = root / "private/var/mobile/Library/Preferences/com.apple.springboard.plist"
            sb_path.parent.mkdir(parents=True, exist_ok=True)
            with sb_path.open("wb") as fh:
                plistlib.dump({"BKNoWatchdogs": True, "FBLaunchWatchdogExceptions": ["SpringBoard"]}, fh, fmt=plistlib.FMT_BINARY)
            prefs = rootfs_prepare.default_preferences_payloads()
            rootfs_prepare.merge_plist_file(
                sb_path,
                prefs["var/mobile/Library/Preferences/com.apple.springboard.plist"],
                uid=None,
                gid=None,
                mode=0o600,
            )
            with sb_path.open("rb") as fh:
                sb = plistlib.load(fh)
            self.assertTrue(sb["BKNoWatchdogs"])
            self.assertEqual(sb["FBLaunchWatchdogExceptions"], ["SpringBoard"])
            self.assertFalse(sb["SBShowRecentsInDock"])
            self.assertFalse(sb["SBChamoisWindowingEnabled"])
            self.assertEqual(sb_path.stat().st_mode & 0o777, 0o600)

            ark = root / "private/var/containers/Data/System/mobileactivationd/Library/internal/data_ark.plist"
            ark.parent.mkdir(parents=True, exist_ok=True)
            with ark.open("wb") as fh:
                plistlib.dump({"-BuildVersion": "20H392", "-ProductVersion": "16.7.16"}, fh, fmt=plistlib.FMT_BINARY)
            rootfs_prepare.stamp_ipados18_identity(root, chown_ids=False)
            with (root / "private/var/mobile/Library/Preferences/com.apple.migration.plist").open("rb") as fh:
                mig = plistlib.load(fh)
            self.assertEqual(mig["LastBuildVersion"], "22H390")
            self.assertEqual(mig["LastSystemVersion"], "22H390")
            self.assertEqual(mig["DMUserDataDisposition"]["buildVersion"], "22H390")
            self.assertFalse(mig["DMUserDataDisposition"]["SyntheticDidUpgrade"])
            with ark.open("rb") as fh:
                ark_d = plistlib.load(fh)
            self.assertEqual(ark_d["-BuildVersion"], "22H390")
            self.assertEqual(ark_d["-ProductVersion"], "18.7.12")
            self.assertEqual(ark_d["ProductType"], "iPad7,11")

    def test_register_viva_daemons_in_launchd_plist(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lp = root / "System/Library/xpc/launchd.plist"
            lp.parent.mkdir(parents=True, exist_ok=True)
            with lp.open("wb") as fh:
                plistlib.dump({"LaunchDaemons": {}}, fh, fmt=plistlib.FMT_BINARY)
            rootfs_prepare.register_viva_daemons_in_launchd(root, chown_ids=False)
            with lp.open("rb") as fh:
                loaded = plistlib.load(fh)["LaunchDaemons"]
            self.assertEqual(loaded["/System/Library/LaunchDaemons/com.viva.vivad.plist"]["Label"], "com.viva.vivad")
            self.assertEqual(loaded["/System/Library/LaunchDaemons/com.viva.vivausbd.plist"]["Label"], "com.viva.vivausbd")

    def test_disable_unused_hardware_daemons_in_launchd_plist(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lp = root / "System/Library/xpc/launchd.plist"
            lp.parent.mkdir(parents=True, exist_ok=True)
            with lp.open("wb") as fh:
                plistlib.dump(
                    {
                        "LaunchDaemons": {
                            "/System/Library/LaunchDaemons/com.apple.bluetoothd.plist": {"Label": "com.apple.bluetoothd"},
                            "/System/Library/LaunchDaemons/com.apple.cameracaptured.plist": {"Label": "com.apple.cameracaptured"},
                            "/System/Library/LaunchDaemons/com.apple.SpringBoard.plist": {"Label": "com.apple.SpringBoard"},
                        }
                    },
                    fh,
                    fmt=plistlib.FMT_BINARY,
                )
            removed = rootfs_prepare.disable_unused_hardware_daemons_in_launchd(root, chown_ids=False)
            self.assertEqual(removed, ["com.apple.bluetoothd", "com.apple.cameracaptured"])
            with lp.open("rb") as fh:
                remaining = plistlib.load(fh)["LaunchDaemons"]
            self.assertEqual(list(remaining.keys()), ["/System/Library/LaunchDaemons/com.apple.SpringBoard.plist"])

    def test_verify_sparse_image_validates_header(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test.simg"
            p.write_bytes(struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, 28, 12, 4096, 1024, 4, 0))
            info = rootfs_prepare.verify_sparse_image(p)
            self.assertEqual(info["block_size"], 4096)
            self.assertEqual(info["logical_bytes"], 4096 * 1024)

            bad = Path(td) / "bad.simg"
            bad.write_bytes(b"\x00" * 28)
            with self.assertRaises(ValueError):
                rootfs_prepare.verify_sparse_image(bad)


if __name__ == "__main__":
    unittest.main()
