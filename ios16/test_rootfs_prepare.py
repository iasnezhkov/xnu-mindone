# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import json
import os
from pathlib import Path
import plistlib
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import rootfs_prepare as rp


def find_repo_root():
    env_root = os.environ.get("MINDONE_REPO_ROOT")
    if env_root:
        return Path(env_root).resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "ios16/board.json").is_file() or (parent / "ports/ios-mindone/board.json").is_file():
            return parent
    return here.parent


REPO_ROOT = find_repo_root()
IOS_PORT = Path(__file__).resolve().parent


def make_mock_ipsw(
    path,
    product="iPhone10,3",
    version="16.7.16",
    build="20H392",
    os_name="090-00001-001.dmg",
    sys_name="090-00002-001.dmg",
    app_name="090-00003-001.dmg",
    include_members=True,
):
    manifest = {
        "ProductVersion": version,
        "ProductBuildVersion": build,
        "SupportedProductTypes": [product],
        "BuildIdentities": [
            {
                "Manifest": {
                    "OS": {"Info": {"Path": os_name}},
                    "Cryptex1,SystemOS": {"Info": {"Path": sys_name}},
                    "Cryptex1,AppOS": {"Info": {"Path": app_name}},
                    "DeviceTree": {"Info": {"Path": "Firmware/all_flash/DeviceTree.d22ap.im4p"}},
                }
            }
        ],
    }
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("BuildManifest.plist", plistlib.dumps(manifest))
        if include_members:
            for name in (os_name, sys_name, app_name, "Firmware/all_flash/DeviceTree.d22ap.im4p"):
                if not name.startswith("/") and ".." not in name:
                    zf.writestr(name, b"mock-payload-" + name.encode("ascii"))


def make_mock_bundle(base_dir, cputype=rp.MACHO_CPU_ARM64, attribution=True, with_glass=False, with_sig=True):
    bundle = base_dir / "VivaMTLDriver.bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    macho = struct.pack("<4I", rp.MACHO_MAGIC_64, cputype, 0, 6) + bytes(48)
    (bundle / "VivaMTLDriver").write_bytes(macho)
    info = {
        "CFBundleExecutable": "VivaMTLDriver",
        "CFBundleIdentifier": "org.viva.VivaMTLDriver",
    }
    (bundle / "Info.plist").write_bytes(plistlib.dumps(info))
    if with_sig:
        sig_dir = bundle / "_CodeSignature"
        sig_dir.mkdir(exist_ok=True)
        (sig_dir / "CodeResources").write_bytes(plistlib.dumps({"files": {}, "rules2": {"^.*": True}}))
    if with_glass:
        (bundle / "moraea-glass.frag").write_text("shader", encoding="utf-8")
    notice = base_dir / "NOTICE"
    notice.write_text(
        (rp.GPL3_7B_ATTRIBUTION + "\n") if attribution else "no attribution\n",
        encoding="utf-8",
    )
    (base_dir / "LICENSE").write_text("GNU GENERAL PUBLIC LICENSE Version 3\n", encoding="utf-8")
    return bundle, notice


def make_sparse_image(path, total_blocks=4, corrupt_blocks=False):
    raw_chunk = struct.pack("<HHII", 0xCAC1, 0, 1, 12 + 4096) + bytes(4096)
    fill_chunk = struct.pack("<HHII", 0xCAC2, 0, 1, 16) + struct.pack("<I", 0)
    dc_chunk = struct.pack("<HHII", 0xCAC3, 0, 2, 12)
    declared = total_blocks + (1 if corrupt_blocks else 0)
    hdr = struct.pack("<IHHHHIIII", rp.SPARSE_MAGIC, 1, 0, 28, 12, 4096, declared, 3, 0)
    Path(path).write_bytes(hdr + raw_chunk + fill_chunk + dc_chunk)


class RootfsPrepareTests(unittest.TestCase):
    def test_inspect_ipsw_valid_and_rejects_mismatches(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            good = t / "iPhone10,3_16.7.16_20H392_Restore.ipsw"
            make_mock_ipsw(good)
            info = rp.inspect_ipsw(good)
            self.assertEqual(info["product_version"], "16.7.16")
            self.assertEqual(info["product_build"], "20H392")
            self.assertIn("iPhone10,3", info["supported_products"])
            self.assertEqual(info["images"]["os_dmg"]["path"], "090-00001-001.dmg")
            self.assertEqual(info["images"]["system_os_dmg"]["path"], "090-00002-001.dmg")
            self.assertEqual(info["images"]["app_os_dmg"]["path"], "090-00003-001.dmg")

            for label, kwargs in (
                ("wrong-product", {"product": "iPhone14,2"}),
                ("wrong-version", {"version": "16.7.15"}),
                ("wrong-build", {"build": "20H390"}),
                ("traversal", {"os_name": "../escape.dmg"}),
                ("missing-dmg", {"include_members": False}),
            ):
                bad = t / f"{label}.ipsw"
                make_mock_ipsw(bad, **kwargs)
                with self.subTest(case=label), self.assertRaises(ValueError):
                    rp.inspect_ipsw(bad)

    def test_git_and_public_files_boundary_rejects_apple_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = Path(tmp) / "repo"
            (fake_repo / ".git").mkdir(parents=True)
            (fake_repo / "ports/ios-mindone/native").mkdir(parents=True)
            (fake_repo / "ports/ios-mindone/out/rootfs").mkdir(parents=True)

            for forbidden in (
                fake_repo / "ports/ios-mindone/ios_root.img",
                fake_repo / "ports/ios-mindone/native/rootfs.img",
                fake_repo / "docs/Apple.ipsw",
            ):
                with self.assertRaisesRegex(ValueError, "tracked git tree"):
                    rp.ensure_non_committable_path(forbidden, repo_root=fake_repo)

            allowed_out = rp.ensure_non_committable_path(
                fake_repo / "ports/ios-mindone/out/rootfs/ios_root.img",
                repo_root=fake_repo,
            )
            self.assertTrue(str(allowed_out).endswith("out/rootfs/ios_root.img"))

            outside = Path(tmp) / "outside/ios_root.img"
            self.assertEqual(rp.ensure_non_committable_path(outside, repo_root=fake_repo), outside.resolve())

            pf_dir = fake_repo / "ports/ios-mindone"
            (pf_dir / "public-files.json").write_text(
                json.dumps({"files": ["README.md", "mkadt_mindone.py", "rootfs_prepare.py"]}),
                encoding="utf-8",
            )
            res = rp.audit_public_files_no_apple_artifacts(pf_dir)
            self.assertEqual(res["violations"], [])

            for bad_entry in ("ios16.ipsw", "root.img", "Assets.car", "VivaMTLDriver.bundle/VivaMTLDriver", "moraea-glass.frag"):
                (pf_dir / "public-files.json").write_text(
                    json.dumps({"files": ["README.md", bad_entry]}),
                    encoding="utf-8",
                )
                with self.subTest(bad_entry=bad_entry), self.assertRaisesRegex(ValueError, "boundary violation"):
                    rp.audit_public_files_no_apple_artifacts(pf_dir)

        if (IOS_PORT / "public-files.json").is_file():
            self.assertEqual(rp.audit_public_files_no_apple_artifacts(IOS_PORT)["violations"], [])

    def test_viva_gpu_bundle_verification_real_and_negative(self):
        real_bundle = IOS_PORT / "out/viva-gpu-work/repo/ios/out/VivaMTLDriver.bundle"
        real_notice = IOS_PORT / "out/viva-gpu-work/repo/NOTICE"
        if real_bundle.is_dir() and real_notice.is_file():
            res = rp.verify_viva_gpu_bundle(real_bundle, real_notice)
            self.assertTrue(res["gpl3_7b_attribution_verified"])
            self.assertTrue(res["code_signature_present"])
            self.assertEqual(res["bundle_identifier"], "org.viva.VivaMTLDriver")
            self.assertGreater(res["binary_bytes"], 1_000_000)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            b_ok, n_ok = make_mock_bundle(t / "ok")
            self.assertTrue(rp.verify_viva_gpu_bundle(b_ok, n_ok)["gpl3_7b_attribution_verified"])

            b_x86, n_x86 = make_mock_bundle(t / "x86", cputype=0x01000007)
            with self.assertRaisesRegex(ValueError, "plain arm64"):
                rp.verify_viva_gpu_bundle(b_x86, n_x86)

            b_noattr, n_noattr = make_mock_bundle(t / "noattr", attribution=False)
            with self.assertRaisesRegex(ValueError, "GPL-3.0 section 7"):
                rp.verify_viva_gpu_bundle(b_noattr, n_noattr)

            b_glass, n_glass = make_mock_bundle(t / "glass", with_glass=True)
            with self.assertRaisesRegex(ValueError, "moraea-glass"):
                rp.verify_viva_gpu_bundle(b_glass, n_glass)

            b_nosig, n_nosig = make_mock_bundle(t / "nosig", with_sig=False)
            with self.assertRaisesRegex(ValueError, "CodeResources"):
                rp.verify_viva_gpu_bundle(b_nosig, n_nosig)

    def test_assets_car_2x_3x_audit_and_sparse_verification(self):
        ok_data = [
            {"AssetStorageVersion": "Xcode 14"},
            {"Name": "AppIcon", "Scale": 2, "Idiom": "phone"},
            {"Name": "AppIcon", "Scale": 3, "Idiom": "phone"},
        ]
        s_ok = rp.parse_assetutil_info(ok_data)
        self.assertEqual(s_ok["status"], "ok_has_2x")
        self.assertEqual(s_ok["only_3x_count"], 0)

        only3_data = [
            {"AssetStorageVersion": "Xcode 14"},
            {"Name": "NotchGlyph", "Scale": 3, "Idiom": "phone"},
            {"Name": "IslandMask", "Scale": 3, "Idiom": "phone"},
        ]
        s_3x = rp.parse_assetutil_info(only3_data)
        self.assertEqual(s_3x["status"], "only_3x_fallback_risk")
        self.assertEqual(s_3x["only_3x_count"], 2)
        self.assertEqual(s_3x["only_3x_sample"], ["IslandMask", "NotchGlyph"])

        partial_data = [
            {"Name": "Shared", "Scale": 2, "Idiom": "phone"},
            {"Name": "Shared", "Scale": 3, "Idiom": "phone"},
            {"Name": "Only3xIcon", "Scale": 3, "Idiom": "phone"},
        ]
        s_part = rp.parse_assetutil_info(partial_data)
        self.assertEqual(s_part["status"], "partial_2x_with_3x_only")
        self.assertEqual(s_part["only_3x_sample"], ["Only3xIcon"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            car1 = root / "System/Library/CoreServices/SpringBoard.app/Assets.car"
            car2 = root / "Applications/Preferences.app/Assets.car"
            car1.parent.mkdir(parents=True)
            car2.parent.mkdir(parents=True)
            car1.write_bytes(b"mock1")
            car2.write_bytes(b"mock2")

            def fake_audit(car_path, assetutil_cmd=None):
                data = only3_data if "SpringBoard" in str(car_path) else ok_data
                res = rp.parse_assetutil_info(data)
                res["car_path"] = str(car_path)
                return res

            with patch.object(rp, "audit_assets_car", side_effect=fake_audit):
                tree = rp.audit_assets_tree(root)
            self.assertEqual(tree["catalogs_scanned"], 2)
            self.assertEqual(tree["total_only_3x_assets"], 2)
            self.assertEqual(tree["status_totals"]["only_3x_fallback_risk"], 1)
            self.assertEqual(tree["status_totals"]["ok_has_2x"], 1)

            good_simg = root / "good.simg"
            bad_simg = root / "bad.simg"
            make_sparse_image(good_simg, total_blocks=4, corrupt_blocks=False)
            make_sparse_image(bad_simg, total_blocks=4, corrupt_blocks=True)
            sv = rp.verify_sparse_image(good_simg)
            self.assertEqual(sv["blocks"], 4)
            self.assertEqual(sv["chunks"], 3)
            with self.assertRaises(ValueError):
                rp.verify_sparse_image(bad_simg)

    def test_dry_run_end_to_end_pipeline_with_real_bundle_and_viva_tools(self):
        viva_parent = IOS_PORT / ".cache/sources/ios-viva"
        tools_matches = list(viva_parent.rglob("tools/sweet-root-tweaks.py")) if viva_parent.is_dir() else []
        real_bundle = IOS_PORT / "out/viva-gpu-work/repo/ios/out/VivaMTLDriver.bundle"
        real_notice = IOS_PORT / "out/viva-gpu-work/repo/NOTICE"

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            ipsw = t / "iPhone10,3_16.7.16_20H392_Restore.ipsw"
            make_mock_ipsw(ipsw)
            if real_bundle.is_dir() and real_notice.is_file():
                bundle, notice = real_bundle, real_notice
            else:
                bundle, notice = make_mock_bundle(t / "gpu")
            if tools_matches:
                tools_dir = tools_matches[0].parent
            else:
                tools_dir = t / "viva-tools"
                tools_dir.mkdir()
                (tools_dir / "sweet-root-tweaks.py").write_text("", encoding="utf-8")
                (tools_dir / "viva-img2simg.py").write_text("", encoding="utf-8")

            out_img = t / "out/ios_root.img"
            out_simg = t / "out/ios_root.simg"
            rec = rp.prepare_rootfs(
                ipsw,
                out_img,
                bundle,
                notice,
                size_spec="16g",
                sparse_out=out_simg,
                viva_tools_dir=tools_dir,
                port_root=IOS_PORT if (IOS_PORT / "public-files.json").is_file() else None,
                dry_run=True,
            )
            self.assertTrue(rec["dry_run"])
            self.assertFalse(rec["redistributable"])
            self.assertFalse(rec["apple_files_committed"])
            self.assertEqual(rec["image_size_bytes"], 16 * 1024 ** 3)
            self.assertEqual(len(rec["steps"]), 11)
            gpu_step = next(s for s in rec["steps"] if s["step"] == "install_viva_gpu_bundle")
            self.assertEqual(gpu_step["bundle_dest"], "/System/Library/Extensions/VivaMTLDriver.bundle")
            self.assertEqual(gpu_step["notice_dest"], "/usr/share/doc/viva-gpu/NOTICE")
            self.assertTrue(gpu_step["preserves_codesign_sealing"])


if __name__ == "__main__":
    unittest.main()
