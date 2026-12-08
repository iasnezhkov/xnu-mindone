#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
VIVA_LINK_GLOB = ".cache/sources/ios-viva/*/*/tools/viva-link.py"


def find_viva_link():
    try:
        import sources
        viva_dir, _ = sources.source_root("ios-viva")
        candidate = viva_dir / "tools" / "viva-link.py"
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    matches = sorted(ROOT.glob(VIVA_LINK_GLOB))
    if not matches:
        raise FileNotFoundError(f"viva-link.py not found under {ROOT / VIVA_LINK_GLOB}")
    return matches[0]


DISABLED_LAUNCHD_LABELS = (
    "com.apple.vmd",
    "com.apple.bluetoothd",
    "com.apple.fairplayd.H2",
    "com.apple.wifip2pd",
)


def wave2_manifest():
    items = [
        (OUT / "display/MindOneDisplay.dylib", "/var/jb/usr/lib/MindOneDisplay.dylib", "755"),
        (OUT / "userspace/vivad", "/var/jb/usr/sbin/vivad", "755"),
        (OUT / "userspace/vivausbd", "/var/jb/usr/sbin/vivausbd", "755"),
        (OUT / "userspace/vctl", "/var/jb/usr/bin/vctl", "755"),
        (OUT / "userspace/vln", "/var/jb/usr/bin/vln", "755"),
        (OUT / "userspace/vbootrec", "/var/jb/usr/bin/vbootrec", "755"),
        (OUT / "userspace/lsreg", "/var/jb/usr/bin/lsreg", "755"),
        (OUT / "userspace/seed_logd", "/var/jb/usr/bin/seed_logd", "755"),
        (OUT / "apps/MindOneDemo.app/MindOneDemo", "/Applications/MindOneDemo.app/MindOneDemo", "755"),
        (OUT / "apps/MindOneDemo.app/Info.plist", "/Applications/MindOneDemo.app/Info.plist", "644"),
        (OUT / "wave2-push/wifi/soc2_2_ram_mcu_1d_1_hdr.bin", "/usr/share/firmware/wifi/mindone/soc2_2_ram_mcu_1d_1_hdr.bin", "644"),
        (OUT / "wave2-push/wifi/soc2_2_ram_bt_1d_1_hdr.bin", "/usr/share/firmware/wifi/mindone/soc2_2_ram_bt_1d_1_hdr.bin", "644"),
        (OUT / "wave2-push/wifi/soc2_2_ram_wifi_1d_1_hdr.bin", "/usr/share/firmware/wifi/mindone/soc2_2_ram_wifi_1d_1_hdr.bin", "644"),
        (OUT / "wave2-push/wifi/WIFI_RAM_CODE_soc2_2_1d_1.bin", "/usr/share/firmware/wifi/mindone/WIFI_RAM_CODE_soc2_2_1d_1.bin", "644"),
        (OUT / "wave2-push/wifi/WIFI", "/usr/share/firmware/wifi/mindone/WIFI", "644"),
    ]
    wallpaper = OUT / "wallpaper-ios18-1080x1240.jpg"
    if not wallpaper.is_file():
        wallpaper = OUT / "wallpaper-ios27-1080x1240.jpg"
    if wallpaper.is_file():
        items.append((wallpaper, "/var/jb/usr/share/mindone/wallpaper.jpg", "644"))
    return items


def run_viva(viva_link, args, dry_run=False):
    cmd = [sys.executable, str(viva_link), *args]
    if dry_run:
        print("DRY-RUN:", " ".join(cmd))
        return ""
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.stdout:
        sys.stdout.write(res.stdout)
    if res.stderr:
        sys.stderr.write(res.stderr)
    if res.returncode != 0:
        raise RuntimeError(f"viva-link failed ({res.returncode}): {' '.join(args)}")
    return res.stdout


def cmd_check(_args):
    report = []
    missing = 0
    for local, remote, mode in wave2_manifest():
        exists = local.is_file()
        if not exists:
            missing += 1
        report.append({
            "local": str(local.relative_to(ROOT)),
            "remote": remote,
            "mode": mode,
            "present": exists,
            "bytes": local.stat().st_size if exists else 0,
        })
    print(json.dumps({"total": len(report), "missing": missing, "files": report}, indent=2))
    return 0 if missing == 0 else 2


def patch_launchd_plist(src_path, dst_path):
    with open(src_path, "rb") as fh:
        plist = plistlib.load(fh)
    daemons = plist.setdefault("LaunchDaemons", {})
    for disabled in DISABLED_LAUNCHD_LABELS:
        for key in [k for k, job in daemons.items() if isinstance(job, dict) and job.get("Label") == disabled]:
            del daemons[key]
    entries = (
        ("com.viva.vivad", "/var/jb/usr/sbin/vivad"),
        ("com.viva.vivausbd", "/var/jb/usr/sbin/vivausbd"),
    )
    for label, program in entries:
        for key in [k for k, job in daemons.items() if isinstance(job, dict) and job.get("Label") == label]:
            del daemons[key]
        daemons[f"/System/Library/LaunchDaemons/{label}.plist"] = {
            "Label": label,
            "Program": program,
            "ProgramArguments": [program],
            "RunAtLoad": True,
            "KeepAlive": True,
            "UserName": "root",
            "StandardErrorPath": "/dev/console",
            "StandardOutPath": "/dev/console",
        }
    with open(dst_path, "wb") as fh:
        plistlib.dump(plist, fh, fmt=plistlib.FMT_BINARY)
    with open(dst_path, "rb") as fh:
        loaded = plistlib.load(fh)["LaunchDaemons"]
    for label, _ in entries:
        if loaded.get(f"/System/Library/LaunchDaemons/{label}.plist", {}).get("Label") != label:
            raise RuntimeError(f"launchd.plist verification failed for {label}")
    for disabled in DISABLED_LAUNCHD_LABELS:
        if any(isinstance(job, dict) and job.get("Label") == disabled for job in loaded.values()):
            raise RuntimeError(f"launchd.plist still contains disabled daemon {disabled}")


def cmd_push(args):
    viva = find_viva_link()
    for local, remote, mode in wave2_manifest():
        if not local.is_file():
            raise FileNotFoundError(f"missing staged artifact: {local}")
        run_viva(viva, ["push", str(local), remote, mode], dry_run=args.dry_run)
    if args.register_daemons:
        if args.dry_run:
            print("DRY-RUN: pull /System/Library/xpc/launchd.plist, add com.viva.vivad/vivausbd, push 644")
        else:
            with tempfile.TemporaryDirectory(prefix="mindone-launchd-") as td:
                src = Path(td) / "launchd.in.plist"
                dst = Path(td) / "launchd.out.plist"
                run_viva(viva, ["pull", "/System/Library/xpc/launchd.plist", str(src)])
                patch_launchd_plist(src, dst)
                run_viva(viva, ["push", str(dst), "/System/Library/xpc/launchd.plist", "644"])
    if args.seed_logd:
        run_viva(viva, ["cmd", "run /var/jb/usr/bin/seed_logd"], dry_run=args.dry_run)
    if args.register_demo:
        run_viva(viva, ["cmd", "run /var/jb/usr/bin/lsreg /Applications/MindOneDemo.app"], dry_run=args.dry_run)
    return 0


def cmd_telemetry(args):
    viva = find_viva_link()
    commands = [
        "stat",
        "disp kv",
        "disp regs",
        "cpu status",
        "cpu kv",
        "gpu status",
        "wifi status",
        "kbd status",
        "ps",
    ]
    for command in commands:
        run_viva(viva, ["cmd", command], dry_run=args.dry_run)
    return 0


def cmd_wifi(args):
    viva = find_viva_link()
    if args.detect_only:
        run_viva(viva, ["cmd", "wifi detect"], dry_run=args.dry_run)
        return 0
    for step in ("wifi status", "wifi on", "wifi wmt", "wifi fw", "wifi cap", "wifi init", "wifi scan"):
        run_viva(viva, ["cmd", step], dry_run=args.dry_run)
    return 0


def cmd_kbd(args):
    viva = find_viva_link()
    run_viva(viva, ["cmd", "kbd status"], dry_run=args.dry_run)
    if args.text:
        run_viva(viva, ["cmd", f"kbd type {args.text}"], dry_run=args.dry_run)
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Stage check, push, telemetry, Wi-Fi bring-up, and Kumi HID test helper for iOS 16 Wave 2B/2C."
    )
    parser.add_argument("--dry-run", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    p_push = sub.add_parser("push")
    p_push.add_argument("--register-daemons", action="store_true")
    p_push.add_argument("--seed-logd", action="store_true")
    p_push.add_argument("--register-demo", action="store_true")
    sub.add_parser("telemetry")
    p_wifi = sub.add_parser("wifi")
    p_wifi.add_argument("--detect-only", action="store_true")
    p_kbd = sub.add_parser("kbd")
    p_kbd.add_argument("--text", default="")
    args = parser.parse_args()
    handlers = {
        "check": cmd_check,
        "push": cmd_push,
        "telemetry": cmd_telemetry,
        "wifi": cmd_wifi,
        "kbd": cmd_kbd,
    }
    sys.exit(handlers[args.command](args))


if __name__ == "__main__":
    main()
