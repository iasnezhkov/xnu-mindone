# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mkadt_ipados18 as mkadt


def parse_raw_adt_nodes(blob, off=0):
    nprops, nchildren = struct.unpack_from("<II", blob, off)
    off += 8
    props = []
    for _ in range(nprops):
        key = blob[off:off + 32].split(b"\0", 1)[0].decode("ascii")
        raw_len = struct.unpack_from("<I", blob, off + 32)[0]
        length = raw_len & 0x7FFFFFFF
        val = blob[off + 36:off + 36 + length]
        off += 36 + ((length + 3) & ~3)
        props.append((key, val))
    children = []
    for _ in range(nchildren):
        child, off = parse_raw_adt_nodes(blob, off)
        children.append(child)
    name = next(val.split(b"\0", 1)[0].decode("ascii") for k, val in props if k == "name")
    return {"name": name, "props": props, "children": children}, off


class MkAdtIpados18Test(unittest.TestCase):
    def test_generates_valid_j171ap_adt_for_2266_and_2160(self):
        rsv = REPO / "logs/session-20261205/ios-runtime/reserved-memory.txt"
        lfb = REPO / "logs/session-20261205/ios-runtime/videolfb.hex"
        if not (rsv.is_file() and lfb.is_file()):
            self.skipTest("mindone runtime reserved/videolfb fixture missing")
        for subtype in (2266, 2160):
            blob, receipt = mkadt.build_ipados18_tree(
                reserved_txt_path=rsv,
                videolfb_hex_path=lfb,
                board_path=mkadt.ios16_sibling_root() / "board.json",
                lowmem="lt4g",
                subtype=subtype,
            )
            self.assertEqual(receipt["model"], "iPad7,11")
            self.assertEqual(receipt["board"], "J171AP")
            self.assertEqual(receipt["chip_id"], "0x8010")
            self.assertEqual(receipt["board_id"], "0x1c")
            self.assertEqual(receipt["display_scale"], 2)
            self.assertEqual(receipt["subtype"], subtype)
            self.assertEqual(receipt["lowmem_count"], 11)
            self.assertEqual(receipt["lowmem_total_mib"], 2773)
            self.assertGreater(len(blob), 12000)

            tree, end_off = parse_raw_adt_nodes(blob)
            self.assertEqual(end_off, len(blob))

            def check_no_dups(node):
                keys = [k for k, _ in node["props"]]
                self.assertEqual(len(keys), len(set(keys)), f"duplicate keys on {node['name']}: {keys}")
                for child in node["children"]:
                    check_no_dups(child)

            check_no_dups(tree)
            root_props = dict(tree["props"])
            self.assertTrue(root_props["compatible"].startswith(b"J171AP\0iPad7,11\0"))
            self.assertEqual(root_props["model"], b"iPad7,11\0")

            arm_io = next(c for c in tree["children"] if c["name"] == "arm-io")
            gpio = next(c for c in arm_io["children"] if c["name"] == "gpio")
            gpio_props = dict(gpio["props"])
            self.assertEqual(
                struct.unpack("<6I", gpio_props["mode-pins"]),
                (169, 171, 172, 173, 175, 176),
            )
            afe = next(c for c in arm_io["children"] if c["name"] == "afe")
            afe_props = dict(afe["props"])
            self.assertEqual(len(afe_props["reg"]), 32)
            self.assertEqual(struct.unpack("<I", afe_props["sram-bytes"])[0], 0x9C00)
            self.assertEqual(struct.unpack("<I", afe_props["amp-bus"])[0], 2)

            bat = next(c for c in arm_io["children"] if c["name"] == "battery")
            bat_props = dict(bat["props"])
            self.assertEqual(bat_props["compatible"], b"ikko,mindone-battery\0")
            self.assertEqual(struct.unpack("<2I", bat_props["charger-buses"]), (5, 6))
            self.assertEqual(struct.unpack("<I", bat_props["design-mah"])[0], 2200)

            for bus_name in ("i2c5", "i2c6"):
                bus = next(c for c in arm_io["children"] if c["name"] == bus_name)
                chg = next(c for c in bus["children"] if c["name"] == "charger")
                chg_props = dict(chg["props"])
                self.assertEqual(chg_props["compatible"], b"eta,eta6965\0")
                self.assertEqual(struct.unpack("<I", chg_props["i2c-address"])[0], 0x6B)

            i2c7 = next(c for c in arm_io["children"] if c["name"] == "i2c7")
            hap = next(c for c in i2c7["children"] if c["name"] == "haptic")
            hap_props = dict(hap["props"])
            self.assertEqual(struct.unpack("<I", hap_props["reset-gpio"])[0], 156)
            self.assertEqual(struct.unpack("<I", hap_props["irq-gpio"])[0], 8)
            self.assertEqual(struct.unpack("<I", hap_props["f0-pre"])[0], 1758)

            prod = next(c for c in tree["children"] if c["name"] == "product")
            prod_props = dict(prod["props"])
            self.assertEqual(prod_props["artwork-device-idiom"], b"pad\0")
            self.assertEqual(prod_props["graphics-featureset-class"], b"APPLE3\0")
            self.assertIn(b"APPLE3v1", prod_props["graphics-featureset-fallbacks"])
            self.assertEqual(prod_props["app-macho-architecture"], b"arm64\0")
            self.assertEqual(struct.unpack("<I", prod_props["device-perf-memory-class"])[0], 4)
            self.assertEqual(struct.unpack("<I", prod_props["exclaves-enabled"])[0], 0)
            self.assertEqual(struct.unpack("<I", prod_props["has-exclaves"])[0], 0)
            self.assertNotIn("haptics", prod_props)
            self.assertIsNone(next((c for c in prod["children"] if c["name"] == "haptics"), None))

        blob_h, _ = mkadt.build_ipados18_tree(
            reserved_txt_path=rsv,
            videolfb_hex_path=lfb,
            board_path=mkadt.ios16_sibling_root() / "board.json",
            lowmem="lt4g",
            subtype=2266,
            with_haptics=True,
        )
        tree_h, _ = parse_raw_adt_nodes(blob_h)
        prod_h = next(c for c in tree_h["children"] if c["name"] == "product")
        prod_h_props = dict(prod_h["props"])
        self.assertEqual(struct.unpack("<I", prod_h_props["haptics"])[0], 1)
        phap = next(c for c in prod_h["children"] if c["name"] == "haptics")
        phap_props = dict(phap["props"])
        self.assertEqual(struct.unpack("<I", phap_props["closed-loop"])[0], 1)
        self.assertEqual(struct.unpack("<I", phap_props["supports-3rd-party-haptics"])[0], 1)

    def test_rejects_invalid_subtype(self):
        rsv = REPO / "logs/session-20261205/ios-runtime/reserved-memory.txt"
        lfb = REPO / "logs/session-20261205/ios-runtime/videolfb.hex"
        if not (rsv.is_file() and lfb.is_file()):
            self.skipTest("mindone runtime reserved/videolfb fixture missing")
        with self.assertRaises(ValueError):
            mkadt.build_ipados18_tree(rsv, lfb, subtype=2436)


if __name__ == "__main__":
    unittest.main()
