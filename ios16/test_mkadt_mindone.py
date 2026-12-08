# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

import mkadt_mindone as adt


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
LIVE_DIR = REPO_ROOT / "logs/session-20261205/ios-runtime"
IOS_PORT = Path(__file__).resolve().parent


def synthetic_videolfb(fb_base=0xFEFC9000, found=1, fps=9049, vram=0x00F90000, lcm="sd5302h_fhd1240_dsi_vdo_amoled_ocp2133", with_header=False):
    body = struct.pack("<QIII", fb_base, found, fps, vram) + lcm.encode("ascii") + b"\0"
    if with_header:
        words = (len(body) + 8 + 3) // 4
        return struct.pack("<II", words, adt.ATAG_VIDEOLFB) + body
    return body


class MindOneAdtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rsv_path = LIVE_DIR / "reserved-memory.txt"
        cls.lfb_path = LIVE_DIR / "videolfb.hex"
        if not cls.rsv_path.is_file() or not cls.lfb_path.is_file():
            raise unittest.SkipTest("live runtime capture fixtures unavailable")
        cls.rsv_entries = adt.parse_reserved_memory_txt(cls.rsv_path.read_text(encoding="utf-8"))
        cls.reserved = [(r["pa"], r["len"]) for r in cls.rsv_entries]
        cls.fb_carve = next((r["pa"], r["len"]) for r in cls.rsv_entries if "framebuffer" in r["name"])
        cls.lfb = adt.parse_videolfb(adt.parse_videolfb_hex(cls.lfb_path.read_text(encoding="utf-8")))
        cls.seed = hashlib.sha512(b"mindone-test-seed").digest()

    def test_live_videolfb_headerless_and_atag_prefixed(self):
        self.assertEqual(self.lfb["layout"], "headerless")
        self.assertEqual(self.lfb["fb_base"], 0xFEFC9000)
        self.assertEqual(self.lfb["islcmfound"], 1)
        self.assertEqual(self.lfb["fps_centi"], 9049)
        self.assertEqual(self.lfb["vram"], 0x00F90000)
        self.assertEqual(self.lfb["lcm"], "sd5302h_fhd1240_dsi_vdo_amoled_ocp2133")

        raw = adt.parse_videolfb_hex(self.lfb_path.read_text(encoding="utf-8"))
        wrapped = struct.pack("<II", (len(raw) + 8) // 4, adt.ATAG_VIDEOLFB) + raw
        parsed = adt.parse_videolfb(wrapped)
        self.assertEqual(parsed["layout"], "atag_header")
        for key in ("fb_base", "islcmfound", "fps_centi", "vram", "lcm"):
            self.assertEqual(parsed[key], self.lfb[key])

        for bad in (
            raw[:12],
            synthetic_videolfb(fb_base=0xFEFC9001),
            synthetic_videolfb(fb_base=0),
            synthetic_videolfb(vram=0),
            synthetic_videolfb(vram=0x1001),
            struct.pack("<QIII", 0xFEFC9000, 1, 9049, 0x00F90000) + b"no_nul_terminator",
            synthetic_videolfb(lcm="bad panel"),
        ):
            with self.assertRaises(ValueError):
                adt.parse_videolfb(bad)

    def test_lowmem_policies_on_live_33_mblocks(self):
        self.assertEqual(len(self.rsv_entries), 33)

        w_none = adt.lowmem_windows("none", self.reserved)
        self.assertEqual(w_none, [])

        w_lt4g = adt.lowmem_windows("lt4g", self.reserved)
        self.assertEqual(len(w_lt4g), 11)
        self.assertEqual(w_lt4g[0][0], 0x40100000)
        self.assertEqual(sum(ln for _, ln in w_lt4g) // adt.MIB, 2773)
        self.assertTrue(all(pa + ln <= 0x100000000 for pa, ln in w_lt4g))

        w_rk1 = adt.lowmem_windows("below_rk1", self.reserved)
        self.assertEqual(len(w_rk1), 12)
        self.assertEqual(sum(ln for _, ln in w_rk1) // adt.MIB, 3794)
        self.assertEqual(w_rk1[-1], (0x100100000, 0x3FD00000))
        self.assertEqual(w_rk1[:11], w_lt4g)

        for windows in (w_lt4g, w_rk1):
            prev = 0
            for pa, ln in windows:
                self.assertEqual(pa % adt.PAGE, 0)
                self.assertEqual(ln % adt.PAGE, 0)
                self.assertGreaterEqual(ln, adt.MIN_WINDOW)
                self.assertGreaterEqual(pa, prev)
                self.assertLessEqual(pa + ln, adt.PHYS_BASE)
                for r_pa, r_ln in self.reserved:
                    self.assertFalse(adt.overlaps(pa - adt.MARGIN, ln + 2 * adt.MARGIN, r_pa, r_ln))
                prev = pa + ln

    def test_synthetic_window_splitting_dropping_and_top24_cap(self):
        split_rsv = [(0x50000000, 0x200000), (0x44000000, 0x38000000)]
        w = adt.free_windows(adt.LOW_BANK, split_rsv)
        self.assertEqual(w[0], (0x40100000, 0x3E00000))
        self.assertFalse(any(ln < adt.MIN_WINDOW for _, ln in w))

        tiny_gap_rsv = [(0x40000000, 0x100000), (0x40A00000, 0xBF600000)]
        self.assertEqual(adt.free_windows(adt.LOW_BANK, tiny_gap_rsv), [])

        many_rsv = []
        cursor = 0x40000000
        expected_sizes = []
        for idx in range(25):
            gap_mib = 10 + idx
            res_start = cursor + (gap_mib + 2) * adt.MIB
            many_rsv.append((res_start, adt.MIB))
            expected_sizes.append(gap_mib * adt.MIB)
            cursor = res_start + adt.MIB
        many_rsv.append((cursor, 0x100000000 - cursor))
        capped = adt.lowmem_windows("lt4g", many_rsv)
        self.assertEqual(len(capped), adt.LOWMEM_MAX)
        self.assertEqual([pa for pa, _ in capped], sorted(pa for pa, _ in capped))
        self.assertNotIn(10 * adt.MIB, [ln for _, ln in capped])
        self.assertEqual(sorted(ln for _, ln in capped), sorted(expected_sizes[1:]))

    def test_serializer_slots_and_zero_shift_rename(self):
        for profile in adt.PROFILES:
            for policy in adt.POLICIES:
                root1, windows = adt.build_tree(profile, policy, self.reserved, self.lfb, self.fb_carve, seed=self.seed)
                blob1, slots1 = adt.serialize(root1)
                root2, _ = adt.build_tree(profile, policy, self.reserved, self.lfb, self.fb_carve, seed=self.seed)
                blob2, _ = adt.serialize(root2)
                self.assertEqual(blob1, blob2)
                parsed, end_off = adt.parse(blob1)
                self.assertEqual(end_off, len(blob1))
                self.assertEqual(len(blob1) % 4, 0)

                def check_node(node):
                    self.assertEqual(node["order"][0], "name")
                    for key, (_, _, flags) in node["props"].items():
                        self.assertLessEqual(len(key), 31)
                        self.assertEqual(flags, 0)
                    for kid in node["kids"]:
                        check_node(kid)

                check_node(parsed)
                for slot in slots1:
                    off = slot["offset"]
                    ln = slot["length"]
                    raw_name = blob1[off - 36:off - 4].split(b"\0", 1)[0].decode("ascii")
                    raw_len = struct.unpack_from("<I", blob1, off - 4)[0]
                    self.assertEqual(raw_name, slot["prop"])
                    self.assertEqual(raw_len, ln)
                    self.assertEqual(hashlib.sha256(blob1[off:off + ln]).hexdigest(), slot["sha256"])

                if windows:
                    renamed = adt.rename_prop_in_place(blob1, "/chosen", "viva-lowmem", adt.LOWMEM_REJECTED_PROP)
                    self.assertEqual(len(renamed), len(blob1))
                    lm_slot = next(s for s in slots1 if s["path"] == "/chosen" and s["prop"] == "viva-lowmem")
                    n_off = lm_slot["offset"] - 36
                    self.assertEqual(renamed[:n_off], blob1[:n_off])
                    self.assertEqual(renamed[n_off + 32:], blob1[n_off + 32:])
                    reparsed, rep_end = adt.parse(renamed)
                    self.assertEqual(rep_end, len(renamed))
                    self.assertIsNone(adt.find_prop(reparsed, "/chosen", "viva-lowmem"))
                    self.assertIsNotNone(adt.find_prop(reparsed, "/chosen", adt.LOWMEM_REJECTED_PROP))

    def test_emimpu_hard_denylist(self):
        for pa, sz in (
            (0x10226000, 0x1000),
            (0x10225000, 0x2000),
            (0x10226800, 0x100),
            (0x10225F00, 0x200),
        ):
            with self.assertRaisesRegex(ValueError, "forbidden MMIO"):
                adt.io_reg(pa, sz)

        rogue_io = adt.Node("device-tree")
        rogue_io.add("arm-io").add("emimpu").p("reg", adt.u64(0x10226000 - adt.SOC_BASE, 0x1000))
        with self.assertRaisesRegex(ValueError, "forbidden MMIO"):
            adt.serialize(rogue_io)

        rogue_top = adt.Node("device-tree")
        rogue_top.add("emimpu").p("reg", adt.u64(0x10226000, 0x1000))
        with self.assertRaisesRegex(ValueError, "forbidden MMIO"):
            adt.serialize(rogue_top)

    def test_geometry_pram_and_pmap_sizing(self):
        self.assertEqual(adt.PRAM_BASE, 0x23DF00000)
        self.assertEqual(adt.PRAM_BASE + adt.PRAM_SIZE, 0x23E000000)
        self.assertEqual(adt.PHYS_BASE % adt.TWIG, 0)
        self.assertEqual((adt.PHYS_BASE + adt.ARENA_SIZE) % adt.TWIG, 0)

        rk1 = adt.pmap_sizing(adt.PHYS_BASE, adt.PRAM_BASE)
        self.assertEqual(rk1["pages"], 260032)
        self.assertEqual(rk1["pp_attr_bytes"], 524288)
        self.assertEqual(rk1["pv_head_bytes"], 2080768)

        full = adt.pmap_sizing(0x40100000, adt.PRAM_BASE)
        self.assertEqual(full["pages"], 522112)
        self.assertEqual(full["pp_attr_bytes"], 1048576)
        self.assertEqual(full["pv_head_bytes"], 4177920)

        bad_rsv = self.reserved + [(0x150000000, 0x100000)]
        with self.assertRaisesRegex(ValueError, "overlaps reserved-memory"):
            adt.validate_layout(bad_rsv, self.lfb, self.fb_carve)

    def test_arm_io_cpus_profiles_and_ufs_lun2_blocks(self):
        self.assertEqual(adt.UFS_LUN2_BLOCKS, 62480384)
        self.assertEqual(adt.UFS_LUN2_BLOCKS * 4096, 499843072 * 512)

        min_root, _ = adt.build_tree("ram-minimal", "lt4g", self.reserved, self.lfb, self.fb_carve, seed=self.seed)
        min_blob, _ = adt.serialize(min_root)
        min_parsed, _ = adt.parse(min_blob)

        full_root, _ = adt.build_tree("ufs-full", "below_rk1", self.reserved, self.lfb, self.fb_carve, seed=self.seed)
        full_blob, _ = adt.serialize(full_root)
        full_parsed, _ = adt.parse(full_blob)

        self.assertIsNone(adt.find_node(min_parsed, "/sweet-ufs"))
        for absent in ("gpu", "i2c0", "i2c2", "i2c7", "wlan", "eint", "keypad", "pwrap", "gpio", "afe", "lvts", "usb"):
            self.assertIsNone(adt.find_node(min_parsed, f"/arm-io/{absent}"))

        min_top_names = {k["props"]["name"][1] for k in min_parsed["kids"]}
        full_top_names = {k["props"]["name"][1] for k in full_parsed["kids"]}
        self.assertTrue(min_top_names.issubset(full_top_names))

        ranges = struct.unpack("<3Q", adt.find_prop(full_parsed, "/arm-io", "ranges")[1])
        self.assertEqual(ranges, (0, adt.SOC_BASE, adt.ARM_IO_SIZE))
        gic_reg = struct.unpack("<4Q", adt.find_prop(full_parsed, "/arm-io/gic", "reg")[1])
        self.assertEqual(gic_reg, (0x0C000000 - adt.SOC_BASE, 0x40000, 0x0C040000 - adt.SOC_BASE, 0x200000))

        gpu_irqs = struct.unpack("<6I", adt.find_prop(full_parsed, "/arm-io/gpu", "interrupts")[1])
        self.assertEqual(gpu_irqs, (32 + 396, 4, 32 + 397, 4, 32 + 398, 4))

        ufs_blocks = struct.unpack("<Q", adt.find_prop(full_parsed, "/sweet-ufs", "lun-blocks")[1])[0]
        ufs_blksz = struct.unpack("<I", adt.find_prop(full_parsed, "/sweet-ufs", "lun-block-size")[1])[0]
        ufs_lun = struct.unpack("<I", adt.find_prop(full_parsed, "/sweet-ufs", "user-lun")[1])[0]
        self.assertEqual((ufs_lun, ufs_blksz, ufs_blocks), (2, 4096, 62480384))

        cpus = adt.find_node(full_parsed, "/cpus")["kids"]
        self.assertEqual(len(cpus), 8)
        regs = set()
        a55, a76 = 0, 0
        for idx, cpu in enumerate(cpus):
            state = cpu["props"]["state"][1].rstrip(b"\0").decode("ascii")
            self.assertEqual(state, "running" if idx == 0 else "stopped")
            self.assertEqual(struct.unpack("<I", cpu["props"]["timebase-frequency"][1])[0], 13000000)
            regs.add(struct.unpack("<I", cpu["props"]["reg"][1])[0])
            compat = cpu["props"]["compatible"][1]
            if b"arm,cortex-a55\0" in compat:
                a55 += 1
            if b"arm,cortex-a76\0" in compat:
                a76 += 1
        self.assertEqual((a55, a76, len(regs)), (6, 2, 8))

    def test_board_json_validation_and_boot_args_verify(self):
        board_path = IOS_PORT / "board.json"
        if board_path.is_file():
            board = json.loads(board_path.read_text(encoding="utf-8"))
            adt.validate_board_json(board)
            bad = json.loads(json.dumps(board))
            bad["source_config"]["gpu_target"]["spis"]["gpu"] = 274
            with self.assertRaises(ValueError):
                adt.validate_board_json(bad)

        with tempfile.TemporaryDirectory() as tmp:
            rec, _, _ = adt.generate_adt(self.rsv_path, self.lfb_path, tmp, profile="ram-minimal", lowmem="lt4g", seed=self.seed)
            valid_ba = {
                "physBase": adt.PHYS_BASE,
                "virtBase": 0xFFFFFE0006000000,
                "memSize": adt.MEM_SIZE,
                "memSizeActual": adt.MEM_SIZE,
                "topOfKernelData": adt.PHYS_BASE + 0x02400000,
                "deviceTreeLength": rec["adt_bytes"],
                "Video": {
                    "v_baseAddr": 0xFEFC9000,
                    "v_rowBytes": 4352,
                    "v_width": 1080,
                    "v_height": 1240,
                    "v_depth": 32,
                },
            }
            self.assertEqual(adt.verify_boot_args(valid_ba, rec), [])
            for key, mutate in (
                ("physBase", lambda b: b.__setitem__("physBase", adt.PHYS_BASE + 0x4000)),
                ("memSize", lambda b: b.__setitem__("memSize", adt.MEM_SIZE - 0x4000)),
                ("memSizeActual", lambda b: b.__setitem__("memSizeActual", 12345)),
                ("twig", lambda b: b.__setitem__("virtBase", 0xFFFFFE0006004000)),
                ("topOfKernelData", lambda b: b.__setitem__("topOfKernelData", adt.PRAM_BASE + 0x4000)),
                ("deviceTreeLength", lambda b: b.__setitem__("deviceTreeLength", rec["adt_bytes"] + 4)),
                ("video", lambda b: b["Video"].__setitem__("v_rowBytes", 4320)),
            ):
                mut = json.loads(json.dumps(valid_ba))
                mutate(mut)
                self.assertIn(key, adt.verify_boot_args(mut, rec))

    def test_mkpayload_packing_rank1_without_polluting_viva_cache(self):
        kernel = IOS_PORT / "out/xnu-kernel/base-ram/kernel.development.mindone"
        ramdisk = IOS_PORT / "out/ram-init/init.macho"
        viva_parent = IOS_PORT / ".cache/sources/ios-viva"
        if not kernel.is_file() or not ramdisk.is_file() or not viva_parent.is_dir():
            self.skipTest("compiled XNU kernel, init.macho, or ios-viva cache unavailable")
        tools_candidates = list(viva_parent.rglob("tools/mkpayload.py"))
        if not tools_candidates:
            self.skipTest("ios-viva mkpayload.py not found")
        tools_dir = tools_candidates[0].parent
        pycache = tools_dir / "__pycache__"
        had_pycache = pycache.exists()

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            ram_payload = out_dir / "sweetxnu-mindone-ram-minimal.bin"
            rec_ram, _, _ = adt.generate_adt(
                self.rsv_path,
                self.lfb_path,
                out_dir,
                profile="ram-minimal",
                lowmem="lt4g",
                seed=self.seed,
                board_path=IOS_PORT / "board.json",
                pack_out=ram_payload,
                kernel_path=kernel,
                ramdisk_path=ramdisk,
                viva_tools_dir=tools_dir,
            )
            sx = rec_ram["sweetxnu"]
            self.assertEqual(sx["version"], 1)
            self.assertEqual(sx["phys_base"], hex(adt.PHYS_BASE))
            self.assertEqual(sx["mem_size"], hex(adt.MEM_SIZE))
            self.assertIsNotNone(sx["ramdisk"])
            self.assertGreater(sx["adt_bytes"], rec_ram["adt_bytes"])

            ufs_payload = out_dir / "sweetxnu-mindone-ufs-full.bin"
            rec_ufs, _, _ = adt.generate_adt(
                self.rsv_path,
                self.lfb_path,
                out_dir,
                profile="ufs-full",
                lowmem="below_rk1",
                seed=self.seed,
                board_path=IOS_PORT / "board.json",
                pack_out=ufs_payload,
                kernel_path=kernel,
                ramdisk_path=None,
                cmdline="debug=0xc serial=3 cpus=8 keepsyms=1 rd=ufsroot0 ufsroot=ios_root ufslun=2 ufsrw=1",
                viva_tools_dir=tools_dir,
            )
            sx_ufs = rec_ufs["sweetxnu"]
            self.assertEqual(sx_ufs["adt_bytes"], rec_ufs["adt_bytes"])
            self.assertEqual(sx_ufs["adt_sha256"], rec_ufs["adt_sha256"])
            self.assertIsNone(sx_ufs["ramdisk"])

        if not had_pycache:
            self.assertFalse(pycache.exists(), "ios-viva tools __pycache__ was created")


if __name__ == "__main__":
    unittest.main()
