import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import workspace


class ExternalWorkspaceControls(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.mount = self.root / "ssd"
        self.mount.mkdir()
        self.target = self.mount / "mindone-ios"
        self.info = {"Internal": False, "FilesystemType": "apfs", "MountPoint": str(self.mount),
                     "VolumeUUID": "11111111-2222-3333-4444-555555555555"}

    def validate(self, uuid=None):
        with patch.object(workspace, "volume_info", return_value=self.info), \
             patch.object(workspace.os.path, "ismount", return_value=True):
            return workspace.validate_location(self.target, expected_uuid=uuid)

    def test_unconfigured_heavy_work_rejected_without_creation(self):
        with self.assertRaisesRegex(ValueError, "not configured"):
            workspace.configured_root(self.root, required=True)
        self.assertFalse((self.root / ".cache").exists())

    def test_unconfigured_light_preparation_uses_local_paths(self):
        self.assertEqual(workspace.cache_root(self.root), self.root / ".cache")
        self.assertEqual(workspace.output_root(self.root), self.root / "out")

    def test_broken_config_symlink_cannot_enable_local_fallback(self):
        (self.root / ".cache").mkdir()
        (self.root / ".cache/workspace.json").symlink_to(self.root / "missing")
        with self.assertRaisesRegex(ValueError, "configuration file"):
            workspace.cache_root(self.root)

    def test_external_location_checked_without_creation(self):
        result = self.validate()
        self.assertEqual(result["path"], str(self.target))
        self.assertFalse(self.target.exists())

    def test_internal_apfs_volume_rejected(self):
        self.info["Internal"] = True
        with self.assertRaisesRegex(ValueError, "external APFS"):
            self.validate()

    def test_non_apfs_volume_rejected(self):
        self.info["FilesystemType"] = "exfat"
        with self.assertRaisesRegex(ValueError, "external APFS"):
            self.validate()

    def test_wrong_volume_uuid_rejected(self):
        with self.assertRaisesRegex(ValueError, "UUID changed"):
            self.validate("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")

    def test_missing_mount_does_not_fall_back_to_internal_disk(self):
        (self.root / ".cache").mkdir()
        setting = self.validate()
        (self.root / ".cache/workspace.json").write_text(json.dumps(setting))
        self.info["Internal"] = True
        with patch.object(workspace, "volume_info", return_value=self.info):
            with self.assertRaisesRegex(ValueError, "external APFS"):
                workspace.cache_root(self.root)
        self.assertFalse(self.target.exists())

    def test_configured_paths_use_external_root(self):
        (self.root / ".cache").mkdir()
        (self.root / ".cache/workspace.json").write_text(json.dumps(self.validate()))
        with patch.object(workspace, "volume_info", return_value=self.info), \
             patch.object(workspace.os.path, "ismount", return_value=True):
            self.assertEqual(workspace.cache_root(self.root), self.target / "cache")
            self.assertEqual(workspace.output_root(self.root), self.target / "out")

    def test_cache_and_output_symlinks_cannot_redirect_writes(self):
        (self.root / ".cache").mkdir()
        (self.root / ".cache/workspace.json").write_text(json.dumps(self.validate()))
        self.target.mkdir()
        for name, operation in [("cache", workspace.cache_root), ("out", workspace.output_root)]:
            with self.subTest(name=name):
                path = self.target / name
                path.symlink_to(self.root / "internal")
                with patch.object(workspace, "volume_info", return_value=self.info), \
                     patch.object(workspace.os.path, "ismount", return_value=True):
                    with self.assertRaisesRegex(ValueError, "symlink"):
                        operation(self.root)
                path.unlink()
        self.assertFalse((self.root / "internal").exists())


if __name__ == "__main__":
    unittest.main()
