# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import ctypes
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import zipfile

MIB = 0x100000
PAGE = 0x4000
TWIG = 0x2000000
SOC_BASE = 0x01000000
ARM_IO_SIZE = 0xFF000000
PHYS_BASE = 0x140000000
ARENA_SIZE = 0xFE000000
PRAM_SIZE = 0x100000
MEM_SIZE = ARENA_SIZE - PRAM_SIZE
PRAM_BASE = PHYS_BASE + MEM_SIZE
DRAM = ((0x40000000, 0x100000000), (0x140000000, 0x100000000))
LOW_BANK = (0x40000000, 0x100000000)
UPPER_RANK0 = (0x100000000, PHYS_BASE)
MARGIN = MIB
MIN_WINDOW = 8 * MIB
LOWMEM_MAX = 24
TIMEBASE_HZ = 13000000
VTIMER_INTID = 27
ATAG_VIDEOLFB = 0x54410008
FORBIDDEN_MMIO = ((0x10226000, 0x1000),)
FB_W, FB_H, FB_STRIDE = 1080, 1240, 4352
UFS_USER_LUN = 2
UFS_BLOCK_BYTES = 4096
UFS_LUN2_SECTORS_512 = 499843072
UFS_LUN2_BLOCKS = UFS_LUN2_SECTORS_512 * 512 // UFS_BLOCK_BYTES
MINDONE_ECID = 0x4D494E444F4E4501
BOOT_MANIFEST_HASH = hashlib.sha384(b"mindone boot manifest").digest()
IRQ_EDGE_RISING, IRQ_EDGE_FALLING, IRQ_LEVEL_HIGH = 1, 2, 4
HID_CSMR_POWER, HID_CSMR_VOLUME_UP, HID_CSMR_VOLUME_DOWN = 0x30, 0xE9, 0xEA
PROFILES = ("ram-minimal", "ufs-full")
POLICIES = ("none", "lt4g", "below_rk1")
LOWMEM_STATUS_UNCHECKED = 0
LOWMEM_STATUS_OK = 1
LOWMEM_STATUS_POLICY_NONE = 2
LOWMEM_STATUS_REJECTED_MISMATCH = 3
LOWMEM_STATUS_REJECTED_SAFEBOOT = 4
LOWMEM_STATUS_REJECTED_MALFORMED = 5
LOWMEM_REJECTED_PROP = "viva-lowmem-rejected"
SWEET_MAGIC = b"SWEETXNU"
SWEET_SEG_TABLE_OFF = 0x2A8
DEFAULT_CMDLINE = "debug=0xc serial=3 cpus=1 keepsyms=1 rd=md0 wdt=-1"
ADDR_CELLS = "\x23address-cells"
SIZE_CELLS = "\x23size-cells"
IRQ_CELLS = "\x23interrupt-cells"


def u32(*v):
    return struct.pack(f"<{len(v)}I", *v)


def u64(*v):
    return struct.pack(f"<{len(v)}Q", *v)


def cstr(*parts, width=0):
    raw = b"".join(p.encode("ascii") + b"\0" for p in parts)
    if width and len(raw) > width:
        raise ValueError(f"fixed slot overflow: {parts}")
    return raw.ljust(width, b"\0")


def spi(num, flags):
    return u32(32 + num, flags)


def overlaps(a, n, b, m):
    return a < b + m and b < a + n


def wifi_mac(ecid):
    return bytes([0x02]) + struct.pack(">Q", ecid)[3:7] + b"\x01"


def bt_mac(ecid):
    return bytes([0x02]) + struct.pack(">Q", ecid)[3:7] + b"\x02"


def parse_hex_int(val):
    return int(val, 16) if isinstance(val, str) else int(val)


def validate_board_json(board):
    if board.get("soc") != "MT6789":
        raise ValueError(f"unexpected board SoC: {board.get('soc')}")
    src = board.get("source_config", {})
    cpu = src.get("cpu", {})
    if cpu.get("timer_hz") != TIMEBASE_HZ:
        raise ValueError(f"timer_hz mismatch: {cpu.get('timer_hz')}")
    if cpu.get("little", {}).get("count") != 6 or cpu.get("big", {}).get("count") != 2:
        raise ValueError("unexpected CPU topology in board.json")
    geom = src.get("display_geometry_target", {})
    if geom.get("native_pixels") != [FB_W, FB_H] or geom.get("stride_bytes") != FB_STRIDE:
        raise ValueError("display geometry mismatch in board.json")
    gpu = src.get("gpu_target", {})
    if (
        parse_hex_int(gpu.get("gpu_id", 0)) != 0x90930010
        or parse_hex_int(gpu.get("mali_base", 0)) != 0x13000000
        or parse_hex_int(gpu.get("mfg_top_base", 0)) != 0x13FBF000
        or gpu.get("spis") != {"gpu": 396, "mmu": 397, "job": 398}
    ):
        raise ValueError("GPU parameters mismatch in board.json")
    storage = src.get("storage_target", {})
    if (
        parse_hex_int(storage.get("ufshci_base", 0)) != 0x11270000
        or storage.get("spi") != 137
        or storage.get("user_lun") != UFS_USER_LUN
        or storage.get("sector_bytes") != UFS_BLOCK_BYTES
    ):
        raise ValueError("UFS storage parameters mismatch in board.json")
    periph = src.get("pmic_and_peripherals", {})
    if parse_hex_int(periph.get("emimpu_forbidden_base", 0)) != FORBIDDEN_MMIO[0][0]:
        raise ValueError("EMIMPU denylist base mismatch in board.json")


def parse_reserved_memory_txt(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        name, hex_bytes = line.split(":", 1)
        raw = bytes(int(tok, 16) for tok in hex_bytes.split())
        if len(raw) < 16 or len(raw) % 16 != 0:
            raise ValueError(f"invalid reserved-memory entry: {name}")
        for off in range(0, len(raw), 16):
            pa = int.from_bytes(raw[off:off + 8], "big")
            ln = int.from_bytes(raw[off + 8:off + 16], "big")
            out.append({"name": name.strip(), "pa": pa, "len": ln})
    if not out:
        raise ValueError("no reserved-memory entries parsed")
    return out


def parse_videolfb_hex(text):
    words = [int(tok, 16) for tok in text.split()]
    if not words:
        raise ValueError("empty videolfb hex")
    return b"".join(struct.pack("<I", w) for w in words)


def parse_videolfb(raw):
    has_header = len(raw) >= 8 and struct.unpack_from("<I", raw, 4)[0] == ATAG_VIDEOLFB
    body = raw[8:] if has_header else raw
    if len(body) < 21:
        raise ValueError("atag,videolfb truncated")
    fb_base, islcmfound, fps_centi, vram = struct.unpack_from("<QIII", body, 0)
    nul = body.find(b"\0", 20)
    lcm = body[20:nul].decode("ascii") if nul > 20 else ""
    if (
        not lcm
        or not all(33 <= ord(c) < 127 for c in lcm)
        or fb_base == 0
        or (fb_base & 0xFFF)
        or vram == 0
        or (vram & 0xFFF)
    ):
        raise ValueError("invalid atag,videolfb fields")
    return {
        "layout": "atag_header" if has_header else "headerless",
        "fb_base": fb_base,
        "islcmfound": islcmfound,
        "fps_centi": fps_centi,
        "vram": vram,
        "lcm": lcm,
    }


def free_windows(bank, reserved):
    lo, hi = bank[0] + MARGIN, bank[1] - MARGIN
    cur = lo
    raw = []
    for pa, ln in sorted(reserved):
        if ln == 0:
            continue
        a, b = pa - MARGIN, pa + ln + MARGIN
        if b <= cur or a >= hi:
            continue
        if a > cur:
            raw.append((cur, a))
        cur = max(cur, b)
    raw.append((cur, hi))
    out = []
    for a, b in raw:
        a = -(-a // MIB) * MIB
        b = (b // MIB) * MIB
        if b - a >= MIN_WINDOW:
            out.append((a, b - a))
    return out


def validate_windows(windows, reserved):
    prev_end = 0
    for pa, ln in windows:
        if (
            (pa & (PAGE - 1))
            or (ln & (PAGE - 1))
            or ln < MIN_WINDOW
            or pa < prev_end
            or pa + ln > PHYS_BASE
        ):
            raise ValueError(f"invalid lowmem window: {hex(pa)}")
        if not any(d <= pa and pa + ln <= d + s for d, s in DRAM):
            raise ValueError(f"lowmem window outside DRAM: {hex(pa)}")
        if any(overlaps(pa - MARGIN, ln + 2 * MARGIN, r, m) for r, m in reserved if m > 0):
            raise ValueError(f"lowmem window violates margin: {hex(pa)}")
        prev_end = pa + ln
    if len(windows) > LOWMEM_MAX:
        raise ValueError("too many lowmem windows")


def lowmem_windows(policy, reserved):
    if policy not in POLICIES:
        raise ValueError(f"unsupported lowmem policy: {policy}")
    if policy == "none":
        return []
    w = free_windows(LOW_BANK, reserved)
    if policy == "below_rk1":
        w += free_windows(UPPER_RANK0, reserved)
    w = sorted(sorted(w, key=lambda x: (-x[1], x[0]))[:LOWMEM_MAX])
    validate_windows(w, reserved)
    return w


def validate_layout(reserved, lfb, fb_carve):
    if any(overlaps(PHYS_BASE, ARENA_SIZE, r, m) for r, m in reserved if m > 0):
        raise ValueError("Rank 1 XNU arena overlaps reserved-memory")
    if (
        (PHYS_BASE % TWIG)
        or ((PHYS_BASE + ARENA_SIZE) % TWIG)
        or (MEM_SIZE % PAGE)
        or PRAM_BASE + PRAM_SIZE != PHYS_BASE + ARENA_SIZE
    ):
        raise ValueError("Rank 1 / pram alignment invalid")
    if not (fb_carve[0] <= lfb["fb_base"] and lfb["fb_base"] + lfb["vram"] <= fb_carve[0] + fb_carve[1]):
        raise ValueError("videolfb outside framebuffer carve-out")
    if (FB_STRIDE % 64) or FB_STRIDE < FB_W * 4 or FB_STRIDE * FB_H > lfb["vram"] or lfb["islcmfound"] != 1:
        raise ValueError("framebuffer geometry invalid")


def check_not_forbidden(pa, size):
    if any(overlaps(pa, size, f_pa, f_sz) for f_pa, f_sz in FORBIDDEN_MMIO):
        raise ValueError(f"forbidden MMIO access denied: {hex(pa)}")


def io_reg(pa, size):
    if pa < SOC_BASE or pa + size > SOC_BASE + ARM_IO_SIZE:
        raise ValueError(f"MMIO outside arm-io window: {hex(pa)}")
    check_not_forbidden(pa, size)
    return u64(pa - SOC_BASE, size)


@dataclass
class Node:
    name: str
    props: list = field(default_factory=list)
    children: list = field(default_factory=list)

    def p(self, key, val, slot=None):
        self.props.append((key, bytes(val), slot))
        return self

    def add(self, name):
        kid = Node(name)
        self.children.append(kid)
        return kid


def audit_tree_denylist(root):
    def walk(node, in_arm_io):
        under_io = in_arm_io or node.name == "arm-io"
        for key, val, _ in node.props:
            if key == "reg" and len(val) >= 16 and len(val) % 16 == 0:
                pairs = struct.unpack(f"<{len(val) // 8}Q", val)
                for i in range(0, len(pairs), 2):
                    pa = (pairs[i] + SOC_BASE) if (under_io and node.name != "arm-io") else pairs[i]
                    check_not_forbidden(pa, pairs[i + 1])
        for kid in node.children:
            walk(kid, under_io)

    walk(root, False)


def serialize(root):
    audit_tree_denylist(root)
    out = bytearray()
    slots = []

    def walk(node, path):
        props = [("name", cstr(node.name), None), *node.props]
        out.extend(u32(len(props), len(node.children)))
        for key, val, slot in props:
            kbytes = key.encode("ascii")
            if not kbytes or len(kbytes) > 31 or len(val) >= 0x80000000:
                raise ValueError(f"invalid ADT property {path}/{key}")
            out.extend(kbytes.ljust(32, b"\0") + u32(len(val)))
            if slot:
                slots.append({
                    "path": path,
                    "prop": key,
                    "offset": len(out),
                    "length": len(val),
                    "policy": slot,
                    "sha256": hashlib.sha256(val).hexdigest(),
                })
            out.extend(val + bytes(-len(val) % 4))
        for kid in node.children:
            walk(kid, path.rstrip("/") + "/" + kid.name)

    walk(root, "/")
    return bytes(out), slots


def parse(buf, off=0):
    if off + 8 > len(buf):
        raise ValueError("truncated ADT node header")
    nprops, nkids = struct.unpack_from("<II", buf, off)
    off += 8
    props = {}
    order = []
    for _ in range(nprops):
        if off + 36 > len(buf):
            raise ValueError("truncated ADT property header")
        raw_key = bytes(buf[off:off + 32])
        nul = raw_key.find(b"\0")
        if nul <= 0:
            raise ValueError("invalid ADT property name")
        key = raw_key[:nul].decode("ascii")
        raw_len = struct.unpack_from("<I", buf, off + 32)[0]
        flags = raw_len >> 31
        ln = raw_len & 0x7FFFFFFF
        val_off = off + 36
        padded = (ln + 3) & ~3
        if val_off + padded > len(buf):
            raise ValueError(f"truncated ADT property value: {key}")
        props[key] = (val_off, bytes(buf[val_off:val_off + ln]), flags)
        order.append(key)
        off = val_off + padded
    kids = []
    for _ in range(nkids):
        kid, off = parse(buf, off)
        kids.append(kid)
    return {"props": props, "order": order, "kids": kids}, off


def find_node(parsed, path):
    parts = [p for p in path.strip("/").split("/") if p]
    cur = parsed
    for part in parts:
        match = None
        for kid in cur["kids"]:
            name_val = kid["props"].get("name", (0, b"", 0))[1].split(b"\0", 1)[0].decode("ascii")
            if name_val == part:
                match = kid
                break
        if match is None:
            return None
        cur = match
    return cur


def find_prop(parsed, path, prop):
    node = find_node(parsed, path)
    if node is None:
        return None
    return node["props"].get(prop)


def rename_prop_in_place(blob, path, old_name, new_name):
    new_bytes = new_name.encode("ascii")
    if not new_bytes or len(new_bytes) > 31:
        raise ValueError("invalid replacement ADT property name")
    parsed, end_off = parse(blob)
    if end_off != len(blob):
        raise ValueError("trailing bytes in ADT")
    found = find_prop(parsed, path, old_name)
    if found is None:
        raise KeyError(f"missing ADT property {path}/{old_name}")
    val_off, _, _ = found
    name_off = val_off - 36
    out = bytearray(blob)
    out[name_off:name_off + 32] = new_bytes.ljust(32, b"\0")
    return bytes(out)


def read_der_tlv(buf, off):
    if off + 2 > len(buf):
        raise ValueError("truncated DER TLV")
    tag = buf[off]
    off += 1
    ln = buf[off]
    off += 1
    if ln & 0x80:
        n = ln & 0x7F
        if n == 0 or off + n > len(buf):
            raise ValueError("invalid DER length")
        ln = int.from_bytes(buf[off:off + n], "big")
        off += n
    if off + ln > len(buf):
        raise ValueError("truncated DER value")
    return tag, buf[off:off + ln], off + ln


def extract_d22ap_product_props(ipsw_path):
    with zipfile.ZipFile(ipsw_path, "r") as zf:
        raw = zf.read("Firmware/all_flash/DeviceTree.d22ap.im4p")
    tag, seq, _ = read_der_tlv(raw, 0)
    if tag != 0x30:
        raise ValueError("DeviceTree.d22ap.im4p is not a DER SEQUENCE")
    off = 0
    fields = []
    while off < len(seq):
        t, v, off = read_der_tlv(seq, off)
        fields.append((t, v))
    if len(fields) < 4 or fields[0][1] != b"IM4P":
        raise ValueError("DeviceTree.d22ap.im4p missing IM4P header")
    payload = fields[3][1]
    if payload[:4] in (b"bvx2", b"bvx1", b"bvx-", b"bvxn"):
        lib = ctypes.CDLL("/usr/lib/libcompression.dylib")
        lib.compression_decode_buffer.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.compression_decode_buffer.restype = ctypes.c_size_t
        dst = ctypes.create_string_buffer(2 * MIB)
        n = lib.compression_decode_buffer(dst, len(dst), payload, len(payload), None, 0x801)
        if n == 0:
            raise ValueError("LZFSE decompression of DeviceTree.d22ap.im4p failed")
        payload = dst.raw[:n]
    parsed, _ = parse(payload)
    prod = find_node(parsed, "/product")
    if prod is None:
        raise ValueError("DeviceTree.d22ap.im4p missing /product node")
    out = []
    for key in prod["order"]:
        _, val, flags = prod["props"][key]
        if flags == 0 and key not in ("name", "AAPL,phandle"):
            out.append((key, val))
    return out


def build_tree(
    profile,
    policy,
    reserved,
    lfb,
    fb_carve,
    seed=None,
    corner_px=0,
    subtype=2436,
    with_ramdisk_slot=False,
    d22ap_product_props=None,
):
    if profile not in PROFILES:
        raise ValueError(f"unsupported profile: {profile}")
    validate_layout(reserved, lfb, fb_carve)
    windows = lowmem_windows(policy, reserved)
    ph = iter(range(1, 10000))
    seed_bytes = seed if seed is not None else os.urandom(64)
    if len(seed_bytes) != 64:
        raise ValueError("random-seed must be 64 bytes")

    root = Node("device-tree")
    root.p("AAPL,phandle", u32(next(ph)))
    root.p("compatible", cstr("D22AP", "iPhone10,3", "ikko,mindone", "xiaomi,sweet", "mediatek,mt6789", "AppleARM"))
    root.p("model", cstr("iPhone10,3"))
    root.p("target-type", cstr("D22"))
    root.p("target-sub-type", cstr("D22AP"))
    root.p("manufacturer", cstr("Apple Inc."))
    root.p(ADDR_CELLS, u32(2)).p(SIZE_CELLS, u32(2))

    chosen = root.add("chosen").p("AAPL,phandle", u32(next(ph)))
    chosen.p("dram-base", u64(PHYS_BASE), "verify")
    chosen.p("dram-size", u64(MEM_SIZE), "verify")
    chosen.p("viva-lowmem-policy", cstr(policy, width=16), "verify")
    chosen.p("viva-lowmem-status", u32(LOWMEM_STATUS_UNCHECKED), "fill")
    if windows:
        chosen.p("viva-lowmem", u64(*(x for w in windows for x in w)), "verify-or-disable")
    chosen.p("random-seed", seed_bytes, "fill")
    chosen.p("debug-enabled", u32(1))
    chosen.p("embedded-panic-log-size", u32(PRAM_SIZE))
    chosen.p("firmware-version", cstr("mindone-stage2", width=32), "fill")
    chosen.p("system-firmware-version", cstr("mindone-stage2", width=32), "fill")
    chosen.p("boot-manifest-hash", BOOT_MANIFEST_HASH)
    chosen.p("crypto-hash-method", cstr("sha2-384"))
    chosen.p("display-scale", u32(2))
    chosen.p("unique-chip-id", struct.pack("<Q", MINDONE_ECID))
    chosen.p("chip-id", u32(0x8015))
    chosen.p("certificate-production-status", u32(0))
    chosen.p("effective-production-status-ap", u32(0))
    chosen.p("certificate-security-mode", u32(1))
    chosen.p("effective-security-mode-sep", u32(1))
    chosen.p("mac-address-wifi0", wifi_mac(MINDONE_ECID))
    chosen.p("mac-address-bluetooth0", bt_mac(MINDONE_ECID))

    mmap = chosen.add("memory-map").p("AAPL,phandle", u32(next(ph)))
    if profile == "ram-minimal" and with_ramdisk_slot:
        mmap.p("RAMDisk", u64(0, 0), "fill")
    chosen.add("asmb").p("AAPL,phandle", u32(next(ph))).p("lp-sip0", u64(0x6F)).p("lp-sip1", u32(1))

    root.add("defaults").p("AAPL,phandle", u32(next(ph))).p("no-effaceable-storage", u32(1))

    cpus = root.add("cpus").p("AAPL,phandle", u32(next(ph))).p(ADDR_CELLS, u32(1)).p(SIZE_CELLS, u32(0))
    for core in range(8):
        big = core >= 6
        cnode = cpus.add(f"cpu{core}").p("AAPL,phandle", u32(next(ph)))
        cnode.p("device_type", cstr("cpu"))
        cnode.p("compatible", cstr("arm,cortex-a76" if big else "arm,cortex-a55", "ARM,v8"))
        cnode.p("reg", u32(core << 8))
        cnode.p("cpu-id", u32(core))
        cnode.p("cluster-id", u32(0))
        cnode.p("cluster-type", u32(0))
        cnode.p("die-cluster-id", u32(0))
        cnode.p("cluster-core-id", u32(core))
        cnode.p("l2-cache-id", u32(core))
        cnode.p("l3-cache-id", u32(0))
        cnode.p("state", cstr("running" if core == 0 else "stopped"))
        cnode.p("timebase-frequency", u32(TIMEBASE_HZ))
        cnode.p("clock-frequency", u32(2200000000 if big else 2000000000))
        cnode.p("bus-frequency", u32(100000000))
        cnode.p("memory-frequency", u32(2133000000))
        cnode.p("peripheral-frequency", u32(TIMEBASE_HZ))
        cnode.p("fixed-frequency", u32(TIMEBASE_HZ))

    arm_io = root.add("arm-io").p("AAPL,phandle", u32(next(ph)))
    arm_io.p("device_type", cstr("sweet-io")).p("compatible", cstr("sweet-io", "arm-io"))
    arm_io.p(ADDR_CELLS, u32(2)).p(SIZE_CELLS, u32(2)).p("ranges", u64(0, SOC_BASE, ARM_IO_SIZE))

    gic_ph = next(ph)
    gic = arm_io.add("gic").p("AAPL,phandle", u32(gic_ph))
    gic.p("compatible", cstr("arm,gic-v3")).p("interrupt-controller", b"").p(IRQ_CELLS, u32(2))
    gic.p("virtual-timer-intid", u32(VTIMER_INTID))
    gic.p("reg", io_reg(0x0C000000, 0x40000) + io_reg(0x0C040000, 0x200000))

    arm_io.add("wdt").p("AAPL,phandle", u32(next(ph))).p("no-pmu", u32(1))

    disp = arm_io.add("disp0").p("AAPL,phandle", u32(next(ph)))
    disp.p("device_type", cstr("display-subsystem")).p("compatible", cstr("sweet,display"))
    disp.p("canvas-width", u32(FB_W)).p("canvas-height", u32(FB_H))
    disp.p("panel-name", cstr(lfb["lcm"])).p("refresh-centihz", u32(lfb["fps_centi"]))
    disp.p("lcm-found", u32(lfb["islcmfound"]))

    if profile == "ufs-full":
        eint_ph = next(ph)
        arm_io.add("eint").p("AAPL,phandle", u32(eint_ph)).p("compatible", cstr("mediatek,mt6789-eint")).p(
            "reg", io_reg(0x1000B000, 0x1000)
        ).p("interrupt-controller", b"").p(IRQ_CELLS, u32(2)).p("interrupt-parent", u32(gic_ph)).p(
            "interrupts", spi(244, IRQ_LEVEL_HIGH)
        )
        arm_io.add("keypad").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-keypad")).p(
            "reg", io_reg(0x10010000, 0x1000)
        ).p("interrupt-parent", u32(gic_ph)).p("interrupts", spi(106, IRQ_EDGE_RISING)).p(
            "keymap", u32(0, HID_CSMR_VOLUME_DOWN, 9, HID_CSMR_VOLUME_UP)
        )
        pwrap = arm_io.add("pwrap").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-pwrap")).p(
            "reg", io_reg(0x10026000, 0x1000)
        ).p("pwrap-arb", u32(1))
        pmic = pwrap.add("pmic").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6366-pmic")).p(
            "interrupt-parent", u32(eint_ph)
        ).p("interrupts", u32(137, IRQ_LEVEL_HIGH))
        pmic.add("keys").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6366-keys")).p(
            "keymap", u32(0, HID_CSMR_POWER)
        )
        arm_io.add("gpio").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-gpio")).p(
            "reg", io_reg(0x10005000, 0x1000)
        ).p("output-pins", u32(152, 153, 156)).p("mode-pins", u32(169, 170, 171, 172))
        i2c0 = arm_io.add("i2c0").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-i2c")).p(
            "reg", io_reg(0x11E00000, 0x1000)
        ).p("interrupt-parent", u32(gic_ph)).p("interrupts", spi(144, IRQ_LEVEL_HIGH)).p("clock-frequency", u32(400000))
        i2c0.add("touch").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("hyn,66xx")).p(
            "i2c-address", u32(0x58)
        ).p("interrupt-parent", u32(eint_ph)).p("interrupts", u32(9, IRQ_EDGE_FALLING)).p(
            "reset-gpio", u32(152)
        ).p("vdd-gpio", u32(153)).p("max-x", u32(FB_W)).p("max-y", u32(FB_H))
        arm_io.add("gpu").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-mali")).p(
            "reg",
            io_reg(0x13000000, 0x4000)
            + io_reg(0x13FBF000, 0x1000)
            + io_reg(0x10006000, 0x1000)
            + io_reg(0x10000000, 0x1000)
            + io_reg(0x1000C000, 0x1000)
            + io_reg(0x10001000, 0x1000),
        ).p("interrupt-parent", u32(gic_ph)).p(
            "interrupts", spi(396, IRQ_LEVEL_HIGH) + spi(397, IRQ_LEVEL_HIGH) + spi(398, IRQ_LEVEL_HIGH)
        ).p("gpu-id", u32(0x90930010), "verify").p("mfgpll-con0", u32(0x268)).p("clk-cfg-4", u32(0x50))
        arm_io.add("afe").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-afe")).p(
            "reg", io_reg(0x11210000, 0x2000) + io_reg(0x11212000, 0xD000)
        ).p("interrupt-parent", u32(gic_ph)).p("interrupts", spi(234, IRQ_LEVEL_HIGH)).p(
            "amp-bus", u32(2)
        ).p("spk-amp", u32(0x58, 0)).p("sram-bytes", u32(0xD000))
        arm_io.add("i2c2").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-i2c")).p(
            "reg", io_reg(0x11EB0000, 0x1000)
        ).add("speaker-amp").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("awinic,aw87339")).p(
            "i2c-address", u32(0x58)
        )
        arm_io.add("i2c5").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-i2c")).p(
            "reg", io_reg(0x11017000, 0x1000)
        ).p("interrupt-parent", u32(gic_ph)).p("interrupts", spi(149, IRQ_LEVEL_HIGH)).p("clock-frequency", u32(400000))
        arm_io.add("i2c6").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-i2c")).p(
            "reg", io_reg(0x1101A000, 0x1000)
        ).p("interrupt-parent", u32(gic_ph)).p("interrupts", spi(150, IRQ_LEVEL_HIGH)).p("clock-frequency", u32(400000))
        arm_io.add("i2c7").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-i2c")).p(
            "reg", io_reg(0x11F00000, 0x1000)
        ).add("haptic").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("awinic,aw862xx-haptic")).p(
            "i2c-address", u32(0x58)
        ).p("reset-gpio", u32(156))
        arm_io.add("lvts").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-lvts")).p(
            "reg", io_reg(0x1100B000, 0x1000)
        ).p("interrupt-parent", u32(gic_ph)).p("interrupts", spi(201, IRQ_LEVEL_HIGH))
        arm_io.add("usb").p("AAPL,phandle", u32(next(ph))).p("compatible", cstr("mediatek,mt6789-usb")).p(
            "reg", io_reg(0x11200000, 0x10000) + io_reg(0x11F40000, 0x1000)
        )
        arm_io.add("wlan").p("AAPL,phandle", u32(next(ph))).p("device_type", cstr("wlan")).p(
            "compatible", cstr("mediatek,mt6789-wlan")
        ).p("reg", io_reg(0x18000000, 0x100000)).p("interrupt-parent", u32(gic_ph)).p(
            "interrupts", spi(409, IRQ_LEVEL_HIGH)
        ).p("emi-base", u64(0x7E000000)).p("local-mac-address", wifi_mac(MINDONE_ECID))

    fbcon = root.add("sweet-fbcon").p("AAPL,phandle", u32(next(ph)))
    fbcon.p("reg", u64(lfb["fb_base"], lfb["vram"]), "verify-or-patch")
    fbcon.p("width", u32(FB_W)).p("height", u32(FB_H)).p("stride", u32(FB_STRIDE))
    fbcon.p("status", cstr("okay", width=12), "fill")

    root.add("buttons").p("AAPL,phandle", u32(next(ph))).p("button-names", cstr("volup", "voldown", "hold")).p(
        "home-button-type", u32(2)
    ).p("opposed-power-vol-buttons", u32(1)).p("stage2-held", u32(0), "fill")

    root.add("pram").p("AAPL,phandle", u32(next(ph))).p("reg", u64(PRAM_BASE, PRAM_SIZE), "verify")

    prod = root.add("product").p("AAPL,phandle", u32(next(ph)))
    overrides = {
        "artwork-display-gamut": cstr("sRGB"),
        "artwork-scale-factor": u32(2),
        "artwork-device-subtype": u32(subtype),
        "display-corner-radius": u32(corner_px, 2) if corner_px else u32(0, 1),
    }
    seen_prod = set()
    if d22ap_product_props:
        for key, val in d22ap_product_props:
            prod.p(key, overrides.get(key, val))
            seen_prod.add(key)
    for key, val in overrides.items():
        if key not in seen_prod:
            prod.p(key, val)

    if profile == "ufs-full":
        ufs = root.add("sweet-ufs").p("AAPL,phandle", u32(next(ph)))
        ufs.p("compatible", cstr("mediatek,mt6789-ufshci", "mediatek,mt8183-ufshci"))
        ufs.p("reg", u64(0x11270000, 0x2300))
        ufs.p("interrupt-parent", u32(gic_ph)).p("interrupts", spi(137, IRQ_LEVEL_HIGH))
        ufs.p("user-lun", u32(UFS_USER_LUN))
        ufs.p("lun-block-size", u32(UFS_BLOCK_BYTES))
        ufs.p("lun-blocks", u64(UFS_LUN2_BLOCKS), "verify")
        ufs.p("root-partition", cstr("ios_root"))
        ufs.p("quirk-lsdbs-cap-bit29", u32(1))
        ufs.p("dma-64bit", u32(1), "verify-or-patch")

    return root, windows


def pmap_sizing(first_pa, last_pa):
    pages = (last_pa - first_pa) // PAGE
    return {
        "first_pa": hex(first_pa),
        "last_pa": hex(last_pa),
        "pages": pages,
        "pp_attr_bytes": -(-2 * pages // PAGE) * PAGE,
        "pv_head_bytes": -(-8 * pages // PAGE) * PAGE,
    }


def parse_sweet_payload_header(blob):
    if len(blob) < SWEET_SEG_TABLE_OFF:
        raise ValueError("SWEETXNU payload truncated")
    magic, version, nsegs = struct.unpack_from("<8sII", blob, 0)
    if magic != SWEET_MAGIC or version != 1 or nsegs == 0:
        raise ValueError("invalid SWEETXNU header")
    virt_base, entry_va, adt_off, adt_size, kernel_end_va, phys_base, mem_size = struct.unpack_from("<7Q", blob, 0x10)
    cmdline = blob[0x48:SWEET_SEG_TABLE_OFF].split(b"\0", 1)[0].decode("ascii", errors="replace")
    if adt_off + adt_size > len(blob):
        raise ValueError("SWEETXNU ADT bounds invalid")
    segs = []
    for i in range(nsegs):
        off = SWEET_SEG_TABLE_OFF + i * 32
        if off + 32 > len(blob):
            raise ValueError("SWEETXNU segment table truncated")
        vmaddr, vmsize, file_off, file_size = struct.unpack_from("<4Q", blob, off)
        segs.append({"vmaddr": vmaddr, "vmsize": vmsize, "file_off": file_off, "file_size": file_size})
    return {
        "version": version,
        "nsegs": nsegs,
        "virt_base": virt_base,
        "entry_va": entry_va,
        "adt_off": adt_off,
        "adt_size": adt_size,
        "kernel_end_va": kernel_end_va,
        "phys_base": phys_base,
        "mem_size": mem_size,
        "cmdline": cmdline,
        "segs": segs,
    }


def resolve_viva_tools(viva_tools_dir=None):
    if viva_tools_dir is not None:
        tools = Path(viva_tools_dir)
    else:
        import sources

        viva_root, _ = sources.source_root("ios-viva")
        tools = viva_root / "tools"
    if not (tools / "mkpayload.py").is_file():
        raise ValueError(f"mkpayload.py not found in {tools}")
    return tools


def pack_sweetxnu(kernel_path, adt_path, out_path, cmdline=DEFAULT_CMDLINE, ramdisk_path=None, viva_tools_dir=None):
    tools = resolve_viva_tools(viva_tools_dir)
    pycache_before = (tools / "__pycache__").exists()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPYCACHEPREFIX"] = str(out_path.parent / ".pycache")
    cmd = [
        sys.executable,
        "-B",
        str(tools / "mkpayload.py"),
        str(kernel_path),
        str(adt_path),
        str(out_path),
        "--cmdline",
        cmdline,
    ]
    if ramdisk_path is not None:
        cmd.extend(["--ramdisk", str(ramdisk_path)])
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        raise ValueError(f"mkpayload.py failed ({res.returncode}): {res.stdout}{res.stderr}")
    if not pycache_before and (tools / "__pycache__").exists():
        raise ValueError("mkpayload.py polluted ios-viva tools with __pycache__")

    payload = out_path.read_bytes()
    hdr = parse_sweet_payload_header(payload)
    if hdr["phys_base"] != PHYS_BASE or hdr["mem_size"] != MEM_SIZE:
        raise ValueError("packed SWEETXNU dram bounds mismatch")
    if (hdr["virt_base"] % TWIG) or ((hdr["virt_base"] - hdr["phys_base"]) % TWIG):
        raise ValueError("packed SWEETXNU 32 MiB twig alignment invalid")
    embedded_adt = payload[hdr["adt_off"]:hdr["adt_off"] + hdr["adt_size"]]
    parsed_adt, end_off = parse(embedded_adt)
    if end_off != len(embedded_adt):
        raise ValueError("embedded SWEETXNU ADT round-trip mismatch")
    ramdisk_info = None
    if ramdisk_path is not None:
        rd_prop = find_prop(parsed_adt, "/chosen/memory-map", "RAMDisk")
        if rd_prop is None or len(rd_prop[1]) != 16:
            raise ValueError("packed ADT missing /chosen/memory-map/RAMDisk")
        rd_pa, rd_size = struct.unpack("<2Q", rd_prop[1])
        if not (PHYS_BASE <= rd_pa and rd_pa + rd_size <= PRAM_BASE):
            raise ValueError("packed RAMDisk outside Rank 1 usable arena")
        ramdisk_info = {"phys": hex(rd_pa), "size": hex(rd_size)}
    else:
        raw_adt = Path(adt_path).read_bytes()
        if embedded_adt != raw_adt:
            raise ValueError("embedded ADT differs from input ADT without ramdisk")
    return {
        "payload_path": str(out_path),
        "payload_bytes": len(payload),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "version": hdr["version"],
        "nsegs": hdr["nsegs"],
        "virt_base": hex(hdr["virt_base"]),
        "entry_va": hex(hdr["entry_va"]),
        "kernel_end_va": hex(hdr["kernel_end_va"]),
        "phys_base": hex(hdr["phys_base"]),
        "mem_size": hex(hdr["mem_size"]),
        "adt_offset": hdr["adt_off"],
        "adt_bytes": hdr["adt_size"],
        "adt_sha256": hashlib.sha256(embedded_adt).hexdigest(),
        "cmdline": hdr["cmdline"],
        "ramdisk": ramdisk_info,
    }


def verify_boot_args(boot_args, receipt):
    exp = receipt["boot_args_expect"]
    vid = boot_args["Video"]
    checks = {
        "physBase": boot_args["physBase"] == exp["physBase"],
        "memSize": boot_args["memSize"] == exp["memSize"],
        "memSizeActual": boot_args.get("memSizeActual", 0) in exp["memSizeActual"],
        "twig": boot_args["physBase"] % TWIG == 0 and (boot_args["virtBase"] - boot_args["physBase"]) % TWIG == 0,
        "topOfKernelData": PHYS_BASE < boot_args["topOfKernelData"] <= PRAM_BASE,
        "deviceTreeLength": boot_args["deviceTreeLength"] == exp["deviceTreeLength"],
        "video": (vid["v_baseAddr"], vid["v_rowBytes"], vid["v_width"], vid["v_height"], vid["v_depth"] & 0xFF)
        == (exp["fb_base"], exp["rowBytes"], exp["width"], exp["height"], exp["depth"]),
    }
    return [k for k, ok in checks.items() if not ok]


def generate_adt(
    reserved_txt_path,
    videolfb_hex_path,
    out_dir,
    profile="ram-minimal",
    lowmem="lt4g",
    seed=None,
    board_path=None,
    corner_px=0,
    subtype=2436,
    with_ramdisk_slot=False,
    pack_out=None,
    kernel_path=None,
    ramdisk_path=None,
    cmdline=DEFAULT_CMDLINE,
    viva_tools_dir=None,
    d22ap_ipsw_path=None,
):
    if board_path is not None:
        validate_board_json(json.loads(Path(board_path).read_text(encoding="utf-8")))
    rsv_raw = Path(reserved_txt_path).read_bytes()
    lfb_raw = Path(videolfb_hex_path).read_bytes()
    rsv_entries = parse_reserved_memory_txt(rsv_raw.decode("utf-8"))
    reserved = [(r["pa"], r["len"]) for r in rsv_entries]
    fb_carve = next((r["pa"], r["len"]) for r in rsv_entries if "framebuffer" in r["name"])
    lfb = parse_videolfb(parse_videolfb_hex(lfb_raw.decode("utf-8")))
    seed_bytes = seed if seed is not None else hashlib.sha512(b"mindone-deterministic-seed").digest()
    d22ap_product_props = extract_d22ap_product_props(d22ap_ipsw_path) if d22ap_ipsw_path is not None else None

    root, windows = build_tree(
        profile,
        lowmem,
        reserved,
        lfb,
        fb_carve,
        seed=seed_bytes,
        corner_px=corner_px,
        subtype=subtype,
        with_ramdisk_slot=with_ramdisk_slot,
        d22ap_product_props=d22ap_product_props,
    )
    blob, slots = serialize(root)
    parsed, end_off = parse(blob)
    if end_off != len(blob):
        raise ValueError(f"ADT round-trip length mismatch: {end_off} != {len(blob)}")
    if parsed["order"][0] != "name":
        raise ValueError("ADT root property 0 is not name")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    adt_path = out_dir / f"device-tree.mindone.{profile}.{lowmem}.adt"
    adt_path.write_bytes(blob)

    total_lowmem = sum(ln for _, ln in windows)
    rec = {
        "schema": "mindone-adt-receipt/1",
        "profile": profile,
        "lowmem_policy": lowmem,
        "inputs_sha256": {
            "reserved_memory_txt": hashlib.sha256(rsv_raw).hexdigest(),
            "videolfb_hex": hashlib.sha256(lfb_raw).hexdigest(),
        },
        "adt_path": str(adt_path),
        "adt_bytes": len(blob),
        "adt_sha256": hashlib.sha256(blob).hexdigest(),
        "phys_base": hex(PHYS_BASE),
        "mem_size": hex(MEM_SIZE),
        "pram_base": hex(PRAM_BASE),
        "pram_size": hex(PRAM_SIZE),
        "ufs_lun2_blocks": UFS_LUN2_BLOCKS,
        "videolfb": lfb,
        "lowmem": {
            "count": len(windows),
            "total_mib": total_lowmem // MIB,
            "windows": [[hex(pa), hex(ln)] for pa, ln in windows],
        },
        "grand_total_mib": (MEM_SIZE + total_lowmem) // MIB,
        "pmap_tables": {
            "rank1_only": pmap_sizing(PHYS_BASE, PRAM_BASE),
            "full_span": pmap_sizing(windows[0][0] if windows else PHYS_BASE, PRAM_BASE),
        },
        "boot_args_expect": {
            "physBase": PHYS_BASE,
            "memSize": MEM_SIZE,
            "memSizeActual": [0, MEM_SIZE, MEM_SIZE + total_lowmem],
            "deviceTreeLength": len(blob),
            "fb_base": lfb["fb_base"],
            "rowBytes": FB_STRIDE,
            "width": FB_W,
            "height": FB_H,
            "depth": 32,
        },
        "slots": slots,
    }
    if pack_out is not None:
        if kernel_path is None:
            raise ValueError("--kernel is required when --pack-out is specified")
        rec["sweetxnu"] = pack_sweetxnu(
            kernel_path,
            adt_path,
            pack_out,
            cmdline=cmdline,
            ramdisk_path=ramdisk_path,
            viva_tools_dir=viva_tools_dir,
        )
        rec["boot_args_expect"]["deviceTreeLength"] = rec["sweetxnu"]["adt_bytes"]

    rec_path = out_dir / f"receipt.{profile}.{lowmem}.json"
    rec_path.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return rec, adt_path, rec_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate MindOne XNU 8796 device-tree.mindone ADT, receipt, and optional SWEETXNU v1 payload.")
    ap.add_argument("--reserved-txt", type=Path)
    ap.add_argument("--videolfb-hex", type=Path)
    ap.add_argument("--board", type=Path)
    ap.add_argument("--profile", choices=PROFILES, default="ram-minimal")
    ap.add_argument("--lowmem", choices=POLICIES, default="lt4g")
    ap.add_argument("--seed-hex")
    ap.add_argument("--corner-px", type=int, default=0)
    ap.add_argument("--subtype", type=int, default=2436)
    ap.add_argument("--with-ramdisk-slot", action="store_true")
    ap.add_argument("--out-dir", type=Path)
    ap.add_argument("--pack-out", type=Path)
    ap.add_argument("--kernel", type=Path)
    ap.add_argument("--ramdisk", type=Path)
    ap.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    ap.add_argument("--viva-tools", type=Path)
    ap.add_argument("--d22ap-ipsw", type=Path)
    ap.add_argument("--verify-boot-args", type=Path)
    ap.add_argument("--receipt", type=Path)
    args = ap.parse_args(argv)

    if args.verify_boot_args is not None:
        if args.receipt is None:
            ap.error("--receipt is required with --verify-boot-args")
        bad = verify_boot_args(
            json.loads(args.verify_boot_args.read_text(encoding="utf-8")),
            json.loads(args.receipt.read_text(encoding="utf-8")),
        )
        print(json.dumps({"ok": not bad, "failed": bad}, indent=2, sort_keys=True))
        return 1 if bad else 0

    if args.reserved_txt is None or args.videolfb_hex is None or args.out_dir is None:
        ap.error("--reserved-txt, --videolfb-hex, and --out-dir are required")

    seed = bytes.fromhex(args.seed_hex) if args.seed_hex else None
    rec, _, _ = generate_adt(
        args.reserved_txt,
        args.videolfb_hex,
        args.out_dir,
        profile=args.profile,
        lowmem=args.lowmem,
        seed=seed,
        board_path=args.board,
        corner_px=args.corner_px,
        subtype=args.subtype,
        with_ramdisk_slot=args.with_ramdisk_slot,
        pack_out=args.pack_out,
        kernel_path=args.kernel,
        ramdisk_path=args.ramdisk,
        cmdline=args.cmdline,
        viva_tools_dir=args.viva_tools,
        d22ap_ipsw_path=args.d22ap_ipsw,
    )
    print(json.dumps(rec, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
