import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import prepare
import sources


class SourceArchiveControls(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.patcher = patch.object(prepare, "ROOT", self.root)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def fixture(self, unsafe=None):
        revision = "a" * 40
        name = "source-" + revision
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            directory = tarfile.TarInfo(name)
            directory.type = tarfile.DIRTYPE
            archive.addfile(directory)
            item = tarfile.TarInfo(name + "/input.h")
            data = b"source fixture\n"
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
            if unsafe == "path":
                item = tarfile.TarInfo(name + "/../../escape")
                item.size = 1
                archive.addfile(item, io.BytesIO(b"x"))
            elif unsafe == "link":
                item = tarfile.TarInfo(name + "/escape")
                item.type = tarfile.SYMTYPE
                item.linkname = "../../escape"
                archive.addfile(item)
        blob = buffer.getvalue()
        spec = {"revision": revision, "repository": "https://github.com/example/source",
                "archive_url": "https://codeload.github.com/example/source/tar.gz/" + revision,
                "archive_bytes": len(blob), "archive_sha256": prepare.digest(blob)}
        prepare.write_json(self.root / "upstream.lock.json", {"source_archives": {"fixture": spec}})
        path = sources.archive_path("fixture", spec)
        path.parent.mkdir(parents=True)
        path.write_bytes(blob)
        return path

    def test_extract_and_verify_exact_contents(self):
        self.fixture()
        root, receipt = sources.source_root("fixture", fetch=True)
        self.assertEqual((root / "input.h").read_bytes(), b"source fixture\n")
        self.assertEqual(receipt["files_verified"], 1)
        self.assertEqual(sources.source_root("fixture")[1], receipt)

    def test_changed_source_rejected(self):
        self.fixture()
        root, _ = sources.source_root("fixture", fetch=True)
        (root / "input.h").write_bytes(b"source changed\n")
        with self.assertRaisesRegex(ValueError, "content mismatch"):
            sources.source_root("fixture")

    def test_extra_source_rejected(self):
        self.fixture()
        root, _ = sources.source_root("fixture", fetch=True)
        (root / "extra").write_text("fixture")
        with self.assertRaisesRegex(ValueError, "file set mismatch"):
            sources.source_root("fixture")

    def test_archive_corruption_rejected(self):
        path = self.fixture()
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            sources.source_root("fixture", fetch=True)

    def test_unsafe_archive_paths_rejected(self):
        self.fixture("path")
        with self.assertRaisesRegex(ValueError, "archive path"):
            sources.source_root("fixture", fetch=True)
        self.assertFalse((self.root / "escape").exists())

    def test_unsafe_archive_link_rejected(self):
        self.fixture("link")
        with self.assertRaises(tarfile.TarError):
            sources.source_root("fixture", fetch=True)
        self.assertFalse((self.root / "escape").exists())

    def test_zero_output_iig_cannot_reuse_previous_generation(self):
        self.fixture()
        tool = self.root / "fake-iig"
        tool.write_text("fixture tool")
        output = self.root / "out" / "iig-probe" / "default"
        output.mkdir(parents=True)
        previous = b"previous accepted receipt"
        (output / "receipt.json").write_bytes(previous)
        (output / "OSObject.h").write_text("old header")
        (output / "OSObject.iig.cpp").write_text("OSObject::Dispatch old output")
        completed = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(sources, "source_root", return_value=(self.root, {"fixture": True})), \
             patch.object(prepare, "run", return_value="fixture-sdk"), \
             patch.object(subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(ValueError, "no fresh header"):
                sources.probe_iig(str(tool))
        self.assertEqual((output / "receipt.json").read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
