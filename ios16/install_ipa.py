#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile

MACHO_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_CIGAM = 0xBEBAFECA
CPU_ARM64 = 0x0100000C
LC_CODE_SIGNATURE = 0x1D
LC_ENCRYPTION_INFO_64 = 0x2C
LC_BUILD_VERSION = 0x32
LC_VERSION_MIN_IPHONEOS = 0x25
CSMAGIC_SUPERBLOB = 0xFADE0CC0
CSMAGIC_XML_ENTITLEMENTS = 0xFADE7171


def run(cmd, check=True):
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(f"failed ({res.returncode}): {' '.join(cmd)}\n{res.stdout}{res.stderr}")
    return res


def inspect_macho(path):
    data = Path(path).read_bytes()
    magic = struct.unpack_from("<I", data, 0)[0]
    slice_off = 0
    if magic in (FAT_MAGIC, FAT_CIGAM):
        nfat = struct.unpack_from(">I", data, 4)[0]
        found = False
        for i in range(nfat):
            cpu, sub, off, _, _ = struct.unpack_from(">5I", data, 8 + i * 20)
            if cpu == CPU_ARM64 and (sub & 0xFFFFFF) == 0:
                slice_off = off
                found = True
                break
        if not found:
            raise ValueError(f"{path}: universal binary has no plain arm64 slice")
        magic = struct.unpack_from("<I", data, slice_off)[0]
    if magic != MACHO_64:
        raise ValueError(f"{path}: not 64-bit Mach-O ({hex(magic)})")
    _, cpu, sub, _, ncmds, _, _, _ = struct.unpack_from("<8I", data, slice_off)
    if cpu != CPU_ARM64 or (sub & 0xFFFFFF) != 0:
        raise ValueError(f"{path}: expected plain arm64, got cpu={hex(cpu)} sub={hex(sub)}")
    off = slice_off + 32
    cryptid = 0
    minos = None
    has_xml_ent = False
    for _ in range(ncmds):
        cmd, sz = struct.unpack_from("<II", data, off)
        if cmd == LC_ENCRYPTION_INFO_64:
            _, _, cryptid = struct.unpack_from("<III", data, off + 8)
        elif cmd == LC_BUILD_VERSION:
            _, minos_raw, _ = struct.unpack_from("<III", data, off + 8)
            minos = f"{(minos_raw >> 16) & 0xFFFF}.{(minos_raw >> 8) & 0xFF}"
        elif cmd == LC_VERSION_MIN_IPHONEOS:
            minos_raw = struct.unpack_from("<I", data, off + 8)[0]
            minos = f"{(minos_raw >> 16) & 0xFFFF}.{(minos_raw >> 8) & 0xFF}"
        elif cmd == LC_CODE_SIGNATURE:
            cs_off, _ = struct.unpack_from("<II", data, off + 8)
            smagic, _, scnt = struct.unpack_from(">III", data, slice_off + cs_off)
            if smagic == CSMAGIC_SUPERBLOB:
                for i in range(scnt):
                    _, boff = struct.unpack_from(">II", data, slice_off + cs_off + 12 + i * 8)
                    bmagic = struct.unpack_from(">I", data, slice_off + cs_off + boff)[0]
                    if bmagic == CSMAGIC_XML_ENTITLEMENTS:
                        has_xml_ent = True
        off += sz
    return {"cryptid": cryptid, "minos": minos, "has_xml_ent": has_xml_ent}


def build_entitlements(bundle_id, app_groups, system_no_container=False):
    team_id = "MINDONE000"
    app_id = f"{team_id}.{bundle_id}" if not system_no_container else bundle_id
    ent = {
        "application-identifier": app_id,
        "keychain-access-groups": [app_id],
        "get-task-allow": True,
    }
    if app_groups:
        ent["com.apple.security.application-groups"] = list(app_groups)
    if system_no_container:
        ent["platform-application"] = True
        ent["com.apple.private.security.no-container"] = True
    return ent


def extract_original_groups(exec_path):
    res = run(["codesign", "-d", "--entitlements", "-", "--xml", str(exec_path)], check=False)
    if res.returncode == 0 and res.stdout.strip().startswith("<?xml"):
        try:
            d = plistlib.loads(res.stdout.encode("utf-8"))
            groups = d.get("com.apple.security.application-groups")
            if isinstance(groups, list):
                return [str(g) for g in groups]
        except Exception:
            pass
    return []


def sign_bundle(app_dir, exec_path, ent_plist, bundle_id, signer):
    fw_dir = app_dir / "Frameworks"
    if fw_dir.is_dir():
        for item in sorted(fw_dir.rglob("*")):
            if item.suffix == ".dylib" and item.is_file():
                if signer == "ldid":
                    run(["ldid", "-S", str(item)])
                else:
                    run(["codesign", "-s", "-", "-f", str(item)])
            elif item.suffix == ".framework" and item.is_dir():
                if signer == "ldid":
                    bin_f = item / item.stem
                    if bin_f.is_file():
                        run(["ldid", "-S", str(bin_f)])
                else:
                    run(["codesign", "-s", "-", "-f", str(item)])
    if signer == "ldid":
        run(["ldid", f"-I{bundle_id}", f"-S{ent_plist}", str(exec_path)])
    else:
        run(["codesign", "-s", "-", "-f", "-i", bundle_id, "--entitlements", str(ent_plist), str(app_dir)])
    info = inspect_macho(exec_path)
    if not info["has_xml_ent"]:
        raise RuntimeError(f"XML entitlements blob (0xfade7171) missing after {signer} signing")


def main():
    ap = argparse.ArgumentParser(description="Re-sign and install decrypted arm64 IPA or .app onto MindOne iOS 16.7.16")
    ap.add_argument("source", type=Path, help="Decrypted .ipa file or .app directory")
    ap.add_argument("--signer", choices=("codesign", "ldid"), default="codesign")
    ap.add_argument("--viva-link", type=Path, default=None)
    ap.add_argument("--registrar", choices=("lsreg", "uicache"), default="lsreg")
    ap.add_argument("--offline-root", type=Path, default=None, help="Mounted HFS+ rootfs path for offline install")
    ap.add_argument("--no-container", action="store_true")
    ap.add_argument("--app-name", default=None, help="Override target .app bundle directory name")
    ap.add_argument("--launch", action="store_true")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="mindone-ipa-") as td:
        tmp = Path(td)
        if args.source.is_dir() and args.source.suffix == ".app":
            target_name = args.app_name or args.source.name
            if not target_name.endswith(".app"):
                target_name += ".app"
            app_dir = tmp / target_name
            shutil.copytree(args.source, app_dir, symlinks=True)
        elif args.source.is_file() and args.source.suffix == ".ipa":
            with zipfile.ZipFile(args.source, "r") as zf:
                zf.extractall(tmp / "unzip")
            apps = sorted((tmp / "unzip/Payload").glob("*.app"))
            if not apps:
                raise RuntimeError("IPA contains no Payload/*.app")
            target_name = args.app_name or apps[0].name
            if not target_name.endswith(".app"):
                target_name += ".app"
            app_dir = tmp / target_name
            shutil.move(str(apps[0]), str(app_dir))
        else:
            raise RuntimeError(f"unsupported source: {args.source}")

        info_plist = plistlib.loads((app_dir / "Info.plist").read_bytes())
        bundle_id = str(info_plist["CFBundleIdentifier"])
        exec_name = str(info_plist["CFBundleExecutable"])
        exec_path = app_dir / exec_name
        macho = inspect_macho(exec_path)
        if macho["cryptid"] != 0:
            raise RuntimeError(f"{exec_path.name} is FairPlay-encrypted (cryptid={macho['cryptid']}); decrypted arm64 IPA required")
        if macho["minos"]:
            maj, minor = (int(x) for x in macho["minos"].split(".")[:2])
            if (maj, minor) > (16, 7):
                raise RuntimeError(f"{bundle_id} requires iOS {macho['minos']} (> 16.7.16; for Chrome use <= 137)")

        orig_groups = extract_original_groups(exec_path)
        for junk in ("PlugIns", "Watch", "_CodeSignature", "embedded.mobileprovision", "SC_Info"):
            p = app_dir / junk
            if p.is_dir():
                shutil.rmtree(p)
            elif p.is_file():
                p.unlink()

        ent = build_entitlements(bundle_id, orig_groups, system_no_container=args.no_container)
        ent_path = tmp / "ent.plist"
        ent_path.write_bytes(plistlib.dumps(ent, fmt=plistlib.FMT_XML))
        os.chmod(exec_path, 0o755)
        sign_bundle(app_dir, exec_path, ent_path, bundle_id, args.signer)
        print(f"signed {app_dir.name} ({bundle_id}, minos={macho['minos']}, signer={args.signer}, xml_ent=OK)")

        if args.offline_root:
            dst = args.offline_root / "Applications" / app_dir.name
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(app_dir, dst, symlinks=True)
            if os.geteuid() == 0:
                for p in (dst, *dst.rglob("*")):
                    if not p.is_symlink():
                        os.chown(p, 0, 0)
            os.chmod(dst / exec_name, 0o755)
            print(f"installed offline to {dst}")
            return 0

        if not args.viva_link:
            raise RuntimeError("pass --viva-link PATH or --offline-root PATH")

        tar_path = tmp / f"{app_dir.stem}.tar"
        with tarfile.open(tar_path, "w", format=tarfile.GNU_FORMAT) as tf:
            tf.add(app_dir, arcname=app_dir.name)
        remote_tar = f"/private/var/tmp/{tar_path.name}"
        remote_app = f"/Applications/{app_dir.name}"
        subprocess.run([sys.executable, str(args.viva_link), "push", str(tar_path), remote_tar, "644"], check=True)
        if args.registrar == "uicache":
            cmd = f"cd /Applications && rm -rf {app_dir.name} && tar xf {remote_tar} && chown -R root:wheel {app_dir.name} && rm -f {remote_tar} && /var/jb/usr/bin/uicache -p {remote_app}"
            subprocess.run([sys.executable, str(args.viva_link), "run", "--", "/var/jb/bin/sh", "-c", cmd], check=True)
        else:
            subprocess.run([sys.executable, str(args.viva_link), "run", "--", "/var/jb/usr/bin/lsreg", "untar", remote_tar, "/Applications"], check=True)
            subprocess.run([sys.executable, str(args.viva_link), "run", "--", "/var/jb/usr/bin/lsreg", "register", remote_app], check=True)
        if args.launch:
            subprocess.run([sys.executable, str(args.viva_link), "run", "--", "/var/jb/usr/bin/vctl", "open", bundle_id], check=True)
        print(f"installed & registered {bundle_id} at {remote_app}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
