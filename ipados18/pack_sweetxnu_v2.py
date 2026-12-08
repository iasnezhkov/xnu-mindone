# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys

import prepare

SWEET_MAGIC = b"SWEETXNU"
SWEET_VERSION_V2 = 2
CMDLINE_V2_LEN = 1024
SEG_TABLE_OFF_V2 = 0x448
XNU_PAGE = 0x4000
XNU_VIRT_ALIGN = 0x2000000
MINDONE_RANK1_BASE = 0x140000000
MINDONE_RANK1_MEM_SIZE = 0xFDF00000
MAX_SEGMENTS = 16
LC_UNIXTHREAD = 0x5
LC_SEGMENT_64 = 0x19
DEFAULT_CMDLINE = (
    "debug=0xc serial=3 cpus=8 keepsyms=1 -noprogress "
    "rd=ufsroot0 ufsroot=ios_root ufslun=2 ufsrw=1 rootrw=1 ufscache=1 ufswait=1 "
    "unentitled_ios_sim_launch=1 ignition_level=1 launchd_unsecure_cache=1 "
    "wdt=-1 wdt_test=no_user_checkin sweetkeys=0 sweettouch=0 sweetusb=0 "
    "sweetusblog=0 sweetlog=0 vivausb=3 vivagpu=2 sweetfb_noconsole=1 "
    "vivascanout=1 vivacpufreq=1"
)


def align_up(value, alignment):
    return (value + alignment - 1) & ~(alignment - 1)


def parse_macho_segments(kernel_bytes):
    info = prepare.inspect_macho_arm64(kernel_bytes)
    _, _, _, _, ncmds, sizeofcmds, _ = struct.unpack_from("<IIIIIII", kernel_bytes, 0)
    cmd_end = 32 + sizeofcmds
    if cmd_end > len(kernel_bytes):
        raise ValueError("truncated Mach-O load commands")
    segs = []
    entry_va = None
    off = 32
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack_from("<II", kernel_bytes, off)
        if cmdsize < 8 or (cmdsize & 3) != 0 or off + cmdsize > cmd_end:
            raise ValueError("malformed Mach-O load command")
        if cmd == LC_SEGMENT_64:
            if cmdsize < 72:
                raise ValueError("short LC_SEGMENT_64")
            vmaddr, vmsize, fileoff, filesize = struct.unpack_from("<QQQQ", kernel_bytes, off + 24)
            if vmsize > 0:
                if filesize > vmsize or fileoff + filesize > len(kernel_bytes):
                    raise ValueError("invalid Mach-O segment bounds")
                segs.append({
                    "vmaddr": vmaddr,
                    "vmsize": vmsize,
                    "fileoff": fileoff,
                    "filesize": filesize,
                })
        elif cmd == LC_UNIXTHREAD:
            if cmdsize >= 16 + 33 * 8:
                flavor, count = struct.unpack_from("<II", kernel_bytes, off + 8)
                if flavor == 6 and count >= 68:
                    (entry_va,) = struct.unpack_from("<Q", kernel_bytes, off + 16 + 32 * 8)
        off += cmdsize
    if not segs or len(segs) > MAX_SEGMENTS:
        raise ValueError(f"unsupported segment count: {len(segs)}")
    if entry_va is None:
        raise ValueError("Mach-O missing LC_UNIXTHREAD ARM64 entry")
    min_va = min(s["vmaddr"] for s in segs)
    max_va = max(s["vmaddr"] + s["vmsize"] for s in segs)
    virt_base = min_va & ~(XNU_VIRT_ALIGN - 1)
    kernel_end_va = align_up(max_va, XNU_PAGE)
    return {
        "macho": info,
        "virt_base": virt_base,
        "entry_va": entry_va,
        "kernel_end_va": kernel_end_va,
        "segs": segs,
    }


def build_sweetxnu_v2(
    kernel_bytes,
    adt_bytes,
    cmdline=DEFAULT_CMDLINE,
    phys_base=MINDONE_RANK1_BASE,
    mem_size=MINDONE_RANK1_MEM_SIZE,
):
    cmd_raw = cmdline.encode("utf-8")
    if len(cmd_raw) >= CMDLINE_V2_LEN:
        raise ValueError(f"cmdline too long ({len(cmd_raw)} >= {CMDLINE_V2_LEN})")
    parsed = parse_macho_segments(kernel_bytes)
    segs = parsed["segs"]
    cursor = align_up(SEG_TABLE_OFF_V2 + len(segs) * 32, 4096)
    seg_entries = []
    chunks = []
    for seg in segs:
        foff = cursor
        fbytes = kernel_bytes[seg["fileoff"] : seg["fileoff"] + seg["filesize"]]
        seg_entries.append((seg["vmaddr"], seg["vmsize"], foff, len(fbytes)))
        chunks.append((foff, fbytes))
        cursor = align_up(cursor + len(fbytes), 4096)
    adt_off = cursor
    chunks.append((adt_off, adt_bytes))
    total_len = align_up(adt_off + len(adt_bytes), 4096)

    out = bytearray(total_len)
    struct.pack_into(
        "<8sIIQQQQQQQ",
        out,
        0,
        SWEET_MAGIC,
        SWEET_VERSION_V2,
        len(segs),
        parsed["virt_base"],
        parsed["entry_va"],
        adt_off,
        len(adt_bytes),
        parsed["kernel_end_va"],
        phys_base,
        mem_size,
    )
    out[0x48 : 0x48 + len(cmd_raw)] = cmd_raw
    for idx, entry in enumerate(seg_entries):
        struct.pack_into("<QQQQ", out, SEG_TABLE_OFF_V2 + idx * 32, *entry)
    for off, data in chunks:
        out[off : off + len(data)] = data
    payload = bytes(out)
    receipt = {
        "schema": "mindone-sweetxnu-v2-receipt/1",
        "version": SWEET_VERSION_V2,
        "nsegs": len(segs),
        "virt_base": hex(parsed["virt_base"]),
        "entry_va": hex(parsed["entry_va"]),
        "kernel_end_va": hex(parsed["kernel_end_va"]),
        "phys_base": hex(phys_base),
        "mem_size": hex(mem_size),
        "adt_off": adt_off,
        "adt_size": len(adt_bytes),
        "cmdline_len": len(cmd_raw),
        "payload_bytes": len(payload),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "kernel_cpusubtype": parsed["macho"]["cpusubtype"],
    }
    return payload, receipt


def pack_exp_boot(mboot_bin, stage2_bin, payload_path, out_img):
    cmd = [
        str(mboot_bin),
        "pack",
        "--out",
        str(out_img),
        "--xnu-stage2",
        str(stage2_bin),
        "--xnu-payload",
        str(payload_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise ValueError(f"mboot pack failed ({res.returncode}): {res.stdout}{res.stderr}")
    data = Path(out_img).read_bytes()
    return {
        "exp_boot_path": str(out_img),
        "exp_boot_bytes": len(data),
        "exp_boot_sha256": hashlib.sha256(data).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Pack plain-arm64 xnu-11417 kernel + iPadOS 18.7 ADT into SWEETXNU v2 and exp_boot."
    )
    parser.add_argument("--kernel", required=True)
    parser.add_argument("--adt", required=True)
    parser.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    parser.add_argument("--out-payload", required=True)
    parser.add_argument("--out-exp-boot")
    parser.add_argument(
        "--mboot-bin",
        default=str(prepare.ROOT.parent / "multiboot/target/release/mboot"),
    )
    parser.add_argument(
        "--stage2-bin",
        default=str(prepare.ROOT.parent / "multiboot/out/mboot-xnu-stage2-mindone.bin"),
    )
    args = parser.parse_args()

    payload, receipt = build_sweetxnu_v2(
        Path(args.kernel).read_bytes(),
        Path(args.adt).read_bytes(),
        cmdline=args.cmdline,
    )
    out_payload = Path(args.out_payload)
    out_payload.parent.mkdir(parents=True, exist_ok=True)
    out_payload.write_bytes(payload)
    receipt["payload_path"] = str(out_payload)

    if args.out_exp_boot:
        exp_path = Path(args.out_exp_boot)
        exp_path.parent.mkdir(parents=True, exist_ok=True)
        receipt["exp_boot"] = pack_exp_boot(args.mboot_bin, args.stage2_bin, out_payload, exp_path)

    receipt_path = out_payload.with_suffix(".receipt.json")
    prepare.write_json(receipt_path, receipt)
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
