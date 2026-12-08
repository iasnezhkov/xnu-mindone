# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pack_sweetxnu_v2 as packer


def make_synthetic_arm64_macho(cpusubtype=0):
    buf = bytearray(0x8000)
    struct.pack_into("<IIIIIII", buf, 0, 0xFEEDFACF, 0x0100000C, cpusubtype, 2, 2, 72 + 288, 0)
    text_va = 0xFFFFFE0007004000
    struct.pack_into(
        "<II16sQQQQIIII",
        buf,
        32,
        0x19,
        72,
        b"__TEXT".ljust(16, b"\x00"),
        text_va,
        0x8000,
        0,
        0x4000,
        5,
        5,
        0,
        0,
    )
    thr_off = 32 + 72
    struct.pack_into("<IIII", buf, thr_off, 0x5, 288, 6, 68)
    struct.pack_into("<Q", buf, thr_off + 16 + 32 * 8, text_va + 0x1000)
    return bytes(buf)


class PackSweetXnuV2Test(unittest.TestCase):
    def test_packs_v2_header_and_1024_cmdline(self):
        macho = make_synthetic_arm64_macho(0)
        adt = b"\x01\x00\x00\x00" * 64
        long_cmd = "debug=0x14e serial=3 " + ("x" * 700)
        payload, receipt = packer.build_sweetxnu_v2(macho, adt, cmdline=long_cmd)
        self.assertEqual(payload[0:8], b"SWEETXNU")
        version, nsegs = struct.unpack_from("<II", payload, 8)
        self.assertEqual(version, 2)
        self.assertEqual(nsegs, 1)
        self.assertEqual(receipt["version"], 2)
        self.assertEqual(receipt["kernel_cpusubtype"], 0)
        self.assertEqual(payload[0x48 : 0x48 + len(long_cmd)], long_cmd.encode("utf-8"))
        vmaddr, vmsize, foff, fsz = struct.unpack_from("<QQQQ", payload, 0x448)
        self.assertEqual(vmaddr, 0xFFFFFE0007004000)
        self.assertEqual(vmsize, 0x8000)
        self.assertEqual(fsz, 0x4000)
        self.assertEqual(foff % 4096, 0)
        adt_off = receipt["adt_off"]
        self.assertEqual(payload[adt_off : adt_off + len(adt)], adt)

    def test_rejects_arm64e_pac_kernel(self):
        macho = make_synthetic_arm64_macho(2)
        with self.assertRaises(ValueError):
            packer.build_sweetxnu_v2(macho, b"\x00" * 64)

    def test_rejects_cmdline_ge_1024(self):
        macho = make_synthetic_arm64_macho(0)
        with self.assertRaises(ValueError):
            packer.build_sweetxnu_v2(macho, b"\x00" * 64, cmdline="a" * 1024)


if __name__ == "__main__":
    unittest.main()
