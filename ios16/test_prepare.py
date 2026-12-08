import contextlib
import io
from pathlib import Path
import struct
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import prepare


class MachOControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = prepare.workspace.output_root(prepare.ROOT) / "ram-init" / "init.macho"
        if not path.is_file():
            raise unittest.SkipTest("run prepare.py fetch and build-init first")
        cls.image = path.read_bytes()

    def test_real_arm64_output(self):
        result = prepare.inspect_init(self.image)
        self.assertEqual(result["architecture"], "arm64")
        self.assertEqual(result["signature"], "ad-hoc-sha256")
        self.assertEqual(result["code_pages_verified"], 4)

    def test_modified_code_rejected(self):
        data = bytearray(self.image)
        data[0x400] ^= 1
        with self.assertRaisesRegex(ValueError, "page hash mismatch"):
            prepare.inspect_init(data)

    def test_truncated_image_rejected(self):
        for length in [0, 31, 40, 1024, len(self.image) - 1]:
            with self.subTest(length=length), self.assertRaises(ValueError):
                prepare.inspect_init(self.image[:length])

    def test_wrong_architecture_rejected(self):
        data = bytearray(self.image)
        struct.pack_into("<I", data, 4, 0x1000007)
        with self.assertRaisesRegex(ValueError, "arm64"):
            prepare.inspect_init(data)

    def test_load_command_overrun_rejected(self):
        data = bytearray(self.image)
        struct.pack_into("<I", data, 36, 0xFFFFFFF8)
        with self.assertRaisesRegex(ValueError, "load command"):
            prepare.inspect_init(data)

    def test_entry_outside_text_rejected(self):
        data = bytearray(self.image)
        offset = 32
        for _ in range(struct.unpack_from("<I", data, 16)[0]):
            command, length = struct.unpack_from("<2I", data, offset)
            if command == 5:
                struct.pack_into("<Q", data, offset + 16 + 32 * 8, 0)
                break
            offset += length
        with self.assertRaisesRegex(ValueError, "entry outside"):
            prepare.inspect_init(data)

    def test_resigned_invalid_layouts_rejected(self):
        offsets = {}
        offset = 32
        for _ in range(struct.unpack_from("<I", self.image, 16)[0]):
            command, length = struct.unpack_from("<2I", self.image, offset)
            if command == 0x19:
                offsets[self.image[offset + 8:offset + 24].rstrip(b"\0").decode()] = offset
            elif command == 5:
                offsets["thread"] = offset
            elif command == 0x1D:
                signature_offset = struct.unpack_from("<I", self.image, offset + 8)[0]
            offset += length
        cd_offset = signature_offset + struct.unpack_from(">I", self.image, signature_offset + 16)[0]
        hash_offset = cd_offset + struct.unpack_from(">I", self.image, cd_offset + 16)[0]
        mutations = [
            ("header-entry", "<Q", offsets["thread"] + 16 + 32 * 8, 0x100000000),
            ("misaligned-entry", "<Q", offsets["thread"] + 16 + 32 * 8, 0x100000401),
            ("text-not-executable", "<I", offsets["__TEXT"] + 60, 1),
            ("text-empty-vm", "<Q", offsets["__TEXT"] + 32, 0),
            ("text-file-offset", "<Q", offsets["__TEXT"] + 40, 64),
            ("linkedit-overlap", "<Q", offsets["__LINKEDIT"] + 40, 0),
            ("section-outside-text", "<Q", offsets["__TEXT"] + 72 + 32, 0x400000000),
        ]
        for name, fmt, location, value in mutations:
            with self.subTest(mutation=name):
                data = bytearray(self.image)
                struct.pack_into(fmt, data, location, value)
                for index, start in enumerate(range(0, signature_offset, 4096)):
                    digest = bytes.fromhex(prepare.digest(data[start:min(start + 4096, signature_offset)]))
                    data[hash_offset + 32 * index:hash_offset + 32 * (index + 1)] = digest
                with self.assertRaisesRegex(ValueError, "layout|entry outside|section outside"):
                    prepare.inspect_init(data)


class PreparationControls(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.patcher = patch.object(prepare, "ROOT", self.root)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def sources(self):
        revision = "a" * 40
        cache = self.root / ".cache" / "ios-sweet" / revision
        cache.mkdir(parents=True)
        data = b"source fixture\n"
        (cache / "input.py").write_bytes(data)
        lock = {"fetch_sources": {"ios-sweet": {"repository": "https://github.com/dipa-studio/ios-sweet",
                "revision": revision, "files": {"input.py": {"bytes": len(data), "sha256": prepare.digest(data)}}}}}
        prepare.write_json(self.root / "upstream.lock.json", lock)
        return cache

    def public_tree(self):
        prepare.write_json(self.root / "public-files.json", {"files": ["README.md", "public-files.json"]})
        (self.root / "README.md").write_text("Source fixture\n")

    def test_cache_tampering_rejected_before_execution(self):
        cache = self.sources()
        (cache / "input.py").write_text("changed source\n")
        with patch.object(prepare, "run") as command:
            with self.assertRaisesRegex(ValueError, "integrity failed"):
                prepare.build_init()
            command.assert_not_called()

    def test_failed_rebuild_preserves_previous_complete_output(self):
        cache = self.sources()
        output = self.root / "out" / "ram-init"
        output.mkdir(parents=True)
        previous = {"init.o": b"old object", "init.macho": b"old image", "receipt.json": b"old receipt"}
        for name, data in previous.items():
            (output / name).write_bytes(data)
        source = {"revision": "a" * 40, "files": {}}
        inputs = {"tools/sweet-init.S": cache / "input.py"}
        failure = subprocess.CalledProcessError(1, ["compiler"])
        with patch.object(prepare, "source_inputs", return_value=(source, inputs)), \
             patch.object(prepare.platform, "system", return_value="Darwin"), \
             patch.object(prepare.shutil, "which", return_value="tool"), \
             patch.object(prepare, "run", side_effect=["compiler", "version", failure]):
            with self.assertRaises(subprocess.CalledProcessError):
                prepare.build_init()
        self.assertEqual({name: (output / name).read_bytes() for name in previous}, previous)

    def test_unpinned_revision_rejected(self):
        self.sources()
        lock = prepare.read_json(self.root / "upstream.lock.json")
        lock["fetch_sources"]["ios-sweet"]["revision"] = "main"
        prepare.write_json(self.root / "upstream.lock.json", lock)
        with self.assertRaisesRegex(ValueError, "immutable"):
            prepare.source_inputs()

    def test_source_traversal_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid source path"):
            prepare.checked_path(self.root, "../escape.py")

    def test_source_symlink_rejected(self):
        outside = self.root / "outside"
        outside.write_text("fixture")
        (self.root / "link").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "escapes"):
            prepare.checked_path(self.root, "link")

    def test_unlisted_file_rejected(self):
        self.public_tree()
        (self.root / "device.log").write_text("private fixture")
        with self.assertRaisesRegex(ValueError, "file set differs"):
            prepare.public_inputs()

    def test_private_content_rejected(self):
        self.public_tree()
        for value in ["/" + "Users/fixture", "gh" + "p_" + "A" * 40,
                      "github" + "_pat_" + "A" * 40,
                      "://".join(["https", "user:password@example.invalid/source"]), "binary\0fixture"]:
            with self.subTest(value=value):
                (self.root / "README.md").write_text(value)
                with self.assertRaisesRegex(ValueError, "content rejected"):
                    prepare.public_inputs()

    def test_artifact_rejected_even_when_allowlisted(self):
        prepare.write_json(self.root / "public-files.json", {"files": ["root.img", "public-files.json"]})
        (self.root / "root.img").write_text("fixture")
        with self.assertRaisesRegex(ValueError, "artifact path"):
            prepare.public_inputs()

    def test_export_reproducible_and_excludes_outputs(self):
        self.public_tree()
        (self.root / "out").mkdir()
        (self.root / "out" / "private.img").write_bytes(b"private fixture")
        with contextlib.redirect_stdout(io.StringIO()):
            prepare.export_sources()
            first = (self.root / "out" / "public" / "ios-mindone-source.tar.gz").read_bytes()
            prepare.export_sources()
            second = (self.root / "out" / "public" / "ios-mindone-source.tar.gz").read_bytes()
        self.assertEqual(first, second)
        with tarfile.open(fileobj=io.BytesIO(first), mode="r:gz") as archive:
            self.assertEqual(archive.getnames(), ["ios-mindone/README.md", "ios-mindone/public-files.json"])
            self.assertTrue(all(item.isreg() and item.uid == item.gid == item.mtime == 0
                                for item in archive.getmembers()))


if __name__ == "__main__":
    unittest.main()
