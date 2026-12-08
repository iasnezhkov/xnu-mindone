# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import time

import prepare
import sources
import workspace

FB_BASE = 0x9C000000
FB_W = 1080
FB_H = 2400
FB_STRIDE = FB_W * 4
STUB_PA = 0x40200000
BOOT_LINE_LENGTH_11417 = 1024
BOOT_ARGS_BYTES_11417 = 1152
DEFAULT_CMDLINE = "debug=0xc serial=3 cpus=1 keepsyms=1 rd=md0 wdt=-1"


def resolve_llvm_nm():
    found = shutil.which("llvm-nm")
    if found:
        return found
    for cand in (
        "/opt/homebrew/opt/llvm/bin/llvm-nm",
        "/usr/local/opt/llvm/bin/llvm-nm",
    ):
        if Path(cand).is_file():
            return cand
    return shutil.which("nm") or "nm"


def pack_boot_args_11417(
    virt_base,
    phys_base,
    mem_size,
    top,
    adt_va,
    adt_size,
    cmdline_bytes,
    fb_base=FB_BASE,
    fb_stride=FB_STRIDE,
    fb_w=FB_W,
    fb_h=FB_H,
):
    cmd = cmdline_bytes.split(b"\0", 1)[0][: BOOT_LINE_LENGTH_11417 - 1].ljust(BOOT_LINE_LENGTH_11417, b"\0")
    ba = struct.pack(
        "<HH4x4Q6QI4xQI",
        2,
        2,
        virt_base,
        phys_base,
        mem_size,
        top,
        fb_base,
        1,
        fb_stride,
        fb_w,
        fb_h,
        32,
        0,
        adt_va,
        adt_size,
    )
    ba += cmd + (b"\0" * 4) + struct.pack("<QQ", 0, mem_size)
    if len(ba) != BOOT_ARGS_BYTES_11417:
        raise ValueError(f"unexpected 11417 boot_args length: {len(ba)}")
    return ba


def build_image_11417(payload_bytes, run_dir):
    if payload_bytes[:8] != b"SWEETXNU":
        raise ValueError("invalid SWEETXNU payload magic")
    version, nsegs = struct.unpack_from("<II", payload_bytes, 8)
    if version == 1:
        cmd_len = 608
        seg_off = 0x2A8
    elif version == 2:
        cmd_len = BOOT_LINE_LENGTH_11417
        seg_off = 0x448
    else:
        raise ValueError(f"unsupported SWEETXNU version {version}")
    virt_base, entry_va, adt_off, adt_size, kernel_end_va, phys_base, mem_size = struct.unpack_from(
        "<7Q", payload_bytes, 16
    )
    cmdline = payload_bytes[0x48 : 0x48 + cmd_len]
    segs = []
    for i in range(nsegs):
        va, vmsz, foff, fsz = struct.unpack_from("<4Q", payload_bytes, seg_off + i * 32)
        segs.append((va, vmsz, foff, fsz))

    delta = virt_base - phys_base
    adt_pa = (kernel_end_va - delta + 0x3FFF) & ~0x3FFF
    ba_pa = (adt_pa + adt_size + 0x3FFF) & ~0x3FFF
    top = (ba_pa + 0x4000 + 0x3FFF) & ~0x3FFF
    entry_pa = entry_va - delta

    img_size = top - phys_base
    ram = bytearray(img_size)
    for va, vmsz, foff, fsz in segs:
        off = va - virt_base
        if fsz:
            ram[off : off + fsz] = payload_bytes[foff : foff + fsz]
    ram[adt_pa - phys_base : adt_pa - phys_base + adt_size] = payload_bytes[adt_off : adt_off + adt_size]

    ba = pack_boot_args_11417(
        virt_base=virt_base,
        phys_base=phys_base,
        mem_size=mem_size,
        top=top,
        adt_va=adt_pa + delta,
        adt_size=adt_size,
        cmdline_bytes=cmdline,
    )
    ram[ba_pa - phys_base : ba_pa - phys_base + len(ba)] = ba

    stub = struct.pack(
        "<4I2Q",
        0x58000080,
        0x580000A1,
        0xD61F0020,
        0xD503201F,
        ba_pa,
        entry_pa,
    )
    ram_path = run_dir / "ram.bin"
    stub_path = run_dir / "stub.bin"
    ram_path.write_bytes(ram)
    stub_path.write_bytes(stub)
    return {
        "ram_path": ram_path,
        "stub_path": stub_path,
        "phys_base": phys_base,
        "mem_size": mem_size,
        "entry_pa": entry_pa,
        "ba_pa": ba_pa,
        "adt_pa": adt_pa,
        "top": top,
    }


def qmp_call(sock_file, execute, **arguments):
    sock_file.write(json.dumps({"execute": execute, "arguments": arguments}) + "\n")
    sock_file.flush()
    while True:
        line = sock_file.readline()
        if not line:
            return {}
        resp = json.loads(line)
        if "return" in resp or "error" in resp:
            return resp


def load_iso_font(kernel_path, payload_bytes):
    nm_bin = resolve_llvm_nm()
    candidates = [
        kernel_path.parents[4] / "build/xnu.obj/DEVELOPMENT_ARM64_SWEET/kernel.development.sweet.unstripped"
        if len(kernel_path.parents) > 4
        else kernel_path,
        kernel_path.with_name("kernel.development.sweet.unstripped"),
        kernel_path,
    ]
    font_va = None
    for cand in candidates:
        if not cand.is_file():
            continue
        res = subprocess.run([nm_bin, str(cand)], capture_output=True, text=True)
        if res.returncode != 0:
            continue
        for ln in res.stdout.splitlines():
            parts = ln.split()
            if len(parts) >= 3 and parts[2] == "_iso_font":
                font_va = int(parts[0], 16)
                break
        if font_va is not None:
            break
    if font_va is None:
        return None
    version, nsegs = struct.unpack_from("<II", payload_bytes, 8)
    seg_off = 0x2A8 if version == 1 else 0x448
    for i in range(nsegs):
        vmaddr, _, foff, fsize = struct.unpack_from("<4Q", payload_bytes, seg_off + 32 * i)
        if vmaddr <= font_va and font_va + 4096 <= vmaddr + fsize:
            off = foff + font_va - vmaddr
            return payload_bytes[off : off + 4096]
    return None


def decode_fbcon(raw, font):
    if font is None or len(raw) < FB_STRIDE * FB_H:
        return "", -1
    glyphs = {font[c * 16 : (c + 1) * 16]: chr(c) for c in range(32, 127)}
    rows = []
    unknown = 0
    for row in range(FB_H // 32):
        chars = []
        for col in range(FB_W // 16):
            glyph = bytearray(16)
            for y in range(16):
                offset = (row * 32 + y * 2) * FB_STRIDE + col * 16 * 4
                for x in range(8):
                    if raw[offset + x * 8 : offset + x * 8 + 4] == b"\xff\xff\xff\xff":
                        glyph[y] |= 1 << x
            key = bytes(glyph)
            ch = glyphs.get(key)
            if ch is None:
                unknown += 1
                chars.append("?")
            else:
                chars.append(ch)
        rows.append("".join(chars).rstrip())
    return "\n".join(rows).rstrip() + "\n", unknown


def run_qemu_case(kernel_path, init_path, cpu, highmem, secs, cmdline, run_dir):
    viva_root, _ = sources.source_root("ios-viva")
    tools = viva_root / "tools"
    run_dir.mkdir(parents=True, exist_ok=True)
    adt_path = run_dir / "qemu.adt"
    payload_path = run_dir / "payload.sweetxnu"

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    mkadt_cmd = [sys.executable, "-B", str(tools / "mkadt.py"), str(adt_path), "--qemu"]
    if highmem:
        mkadt_cmd.append("--highmem")
    subprocess.run(mkadt_cmd, env=env, check=True, capture_output=True, text=True, timeout=60)

    mkpayload_cmd = [
        sys.executable,
        "-B",
        str(tools / "mkpayload.py"),
        str(kernel_path),
        str(adt_path),
        str(payload_path),
        "--cmdline",
        cmdline,
        "--ramdisk",
        str(init_path),
    ]
    subprocess.run(mkpayload_cmd, env=env, check=True, capture_output=True, text=True, timeout=120)

    payload_bytes = payload_path.read_bytes()
    font = load_iso_font(kernel_path, payload_bytes)
    info = build_image_11417(payload_bytes, run_dir)
    ram_gib = max(4, -(-(info["phys_base"] + info["mem_size"] - 0x40000000) // (1 << 30)))
    serial_path = run_dir / "serial.txt"
    fb_raw_path = run_dir / "fb.raw"
    fb_txt_path = run_dir / "fb.txt"
    qlog_path = run_dir / "qemu.log"
    mon_sock = run_dir / "mon.sock"
    mon_sock.unlink(missing_ok=True)

    qemu_bin = shutil.which("qemu-system-aarch64")
    if not qemu_bin:
        raise ValueError("qemu-system-aarch64 not found")

    cmd = [
        qemu_bin,
        "-M",
        "virt,gic-version=3",
        "-cpu",
        cpu,
        "-smp",
        "1",
        "-m",
        f"{ram_gib}G",
        "-nographic",
        "-serial",
        f"file:{serial_path}",
        "-qmp",
        f"unix:{mon_sock},server,nowait",
        "-d",
        "int,guest_errors,unimp",
        "-D",
        str(qlog_path),
        "-no-reboot",
        "-device",
        f"loader,file={info['ram_path']},addr={hex(info['phys_base'])},force-raw=on",
        "-device",
        f"loader,file={info['stub_path']},addr={hex(STUB_PA)},force-raw=on",
        "-device",
        f"loader,addr={hex(STUB_PA)},cpu-num=0",
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + secs
    fb_text = ""
    unknown_glyphs = -1
    try:
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(min(2.0, max(0.2, deadline - time.monotonic())))
            if mon_sock.exists():
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(4.0)
                        s.connect(str(mon_sock))
                        sf = s.makefile("rw")
                        sf.readline()
                        qmp_call(sf, "qmp_capabilities")
                        qmp_call(sf, "pmemsave", val=FB_BASE, size=FB_STRIDE * FB_H, filename=str(fb_raw_path))
                    if fb_raw_path.is_file():
                        fb_text, unknown_glyphs = decode_fbcon(fb_raw_path.read_bytes(), font)
                        if (
                            ("SWEET init: still alive" in fb_text and "*** SWEET userspace: init running as PID 1 ***" in fb_text)
                            or "panic(cpu " in fb_text
                            or "SWEET EARLY PANIC:" in fb_text
                        ):
                            break
                except OSError:
                    pass
        if mon_sock.exists() and proc.poll() is None:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(4.0)
                    s.connect(str(mon_sock))
                    sf = s.makefile("rw")
                    sf.readline()
                    qmp_call(sf, "qmp_capabilities")
                    qmp_call(sf, "stop")
                    qmp_call(sf, "pmemsave", val=FB_BASE, size=FB_STRIDE * FB_H, filename=str(fb_raw_path))
                    regs = qmp_call(sf, "human-monitor-command", **{"command-line": "info registers"})
                    (run_dir / "regs.txt").write_text(str(regs.get("return", "")), encoding="utf-8")
                    qmp_call(sf, "quit")
            except OSError:
                pass
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        info["ram_path"].unlink(missing_ok=True)
        mon_sock.unlink(missing_ok=True)

    if fb_raw_path.is_file():
        fb_text, unknown_glyphs = decode_fbcon(fb_raw_path.read_bytes(), font)
        fb_txt_path.write_text(fb_text, encoding="utf-8")
        fb_raw_path.unlink(missing_ok=True)

    has_pid1 = "*** SWEET userspace: init running as PID 1 ***" in fb_text
    has_alive = "SWEET init: still alive" in fb_text
    has_banner = (
        "Darwin Kernel Version 24.6.0" in fb_text
        or "xnu-11417" in fb_text
        or "SWEET pthread: libpthread-536 registered" in fb_text
        or has_pid1
    )
    has_panic = (
        ("panic(cpu " in fb_text)
        or ("SWEET EARLY PANIC:" in fb_text)
        or ("processor_start failed" in fb_text)
    )
    ok = has_banner and has_pid1 and has_alive and not has_panic
    result = {
        "cpu": cpu,
        "highmem": highmem,
        "ram_gib": ram_gib,
        "passed": ok,
        "has_banner": has_banner,
        "has_pid1": has_pid1,
        "has_alive": has_alive,
        "has_panic": has_panic,
        "unknown_glyphs": unknown_glyphs,
        "fb_bytes": len(fb_text),
        "fb_tail": "\n".join(fb_text.splitlines()[-35:]),
    }
    prepare.write_json(run_dir / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kernel", required=True)
    parser.add_argument("--init", required=True)
    parser.add_argument("--cpu", default="cortex-a55")
    parser.add_argument("--highmem", action="store_true")
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--secs", type=int, default=50)
    parser.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    parser.add_argument("--out-dir", default=str(workspace.output_root(prepare.ROOT) / "qemu-11417"))
    args = parser.parse_args()

    out_root = Path(args.out_dir)
    cases = (
        [("cortex-a55", False), ("cortex-a76", False), ("cortex-a55", True), ("cortex-a76", True)]
        if args.matrix
        else [(args.cpu, args.highmem)]
    )
    results = []
    all_ok = True
    for cpu, hm in cases:
        tag = f"{cpu}{'-highmem' if hm else ''}"
        res = run_qemu_case(Path(args.kernel), Path(args.init), cpu, hm, args.secs, args.cmdline, out_root / tag)
        results.append(res)
        if not res["passed"]:
            all_ok = False
    summary = {"all_passed": all_ok, "cases": results}
    prepare.write_json(out_root / "matrix-summary.json", summary)
    print(json.dumps(summary, indent=2))
    return 0 if all_ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
