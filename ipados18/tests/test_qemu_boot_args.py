# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import qemu_test


class QemuBootArgs11417Test(unittest.TestCase):
    def test_packs_exact_1152_byte_xnu_11417_boot_args(self):
        cmdline = b"debug=0xc serial=3 cpus=1 keepsyms=1 rd=md0 wdt=-1"
        ba = qemu_test.pack_boot_args_11417(
            virt_base=0xFFFFFE0006000000,
            phys_base=0xB0000000,
            mem_size=0x40000000,
            top=0xB2004000,
            adt_va=0xFFFFFE0008000000,
            adt_size=0x4000,
            cmdline_bytes=cmdline,
        )
        self.assertEqual(len(ba), 1152)
        rev, ver = struct.unpack_from("<HH", ba, 0)
        self.assertEqual((rev, ver), (2, 2))
        vbase, pbase, msize, top = struct.unpack_from("<4Q", ba, 8)
        self.assertEqual(vbase, 0xFFFFFE0006000000)
        self.assertEqual(pbase, 0xB0000000)
        self.assertEqual(msize, 0x40000000)
        self.assertEqual(top, 0xB2004000)
        dt_va, dt_sz = struct.unpack_from("<QI", ba, 96)
        self.assertEqual(dt_va, 0xFFFFFE0008000000)
        self.assertEqual(dt_sz, 0x4000)
        self.assertTrue(ba[108 : 108 + len(cmdline)] == cmdline)
        flags, actual = struct.unpack_from("<QQ", ba, 1136)
        self.assertEqual(flags, 0)
        self.assertEqual(actual, 0x40000000)

    def test_truncates_overlong_cmdline_to_1023_bytes_plus_nul(self):
        ba = qemu_test.pack_boot_args_11417(
            virt_base=0xFFFFFE0006000000,
            phys_base=0xB0000000,
            mem_size=0x40000000,
            top=0xB2004000,
            adt_va=0xFFFFFE0008000000,
            adt_size=0x4000,
            cmdline_bytes=b"A" * 1200,
        )
        self.assertEqual(len(ba), 1152)
        self.assertEqual(ba[108 + 1023], 0)
        self.assertEqual(ba[108 : 108 + 1023], b"A" * 1023)


if __name__ == "__main__":
    unittest.main()
