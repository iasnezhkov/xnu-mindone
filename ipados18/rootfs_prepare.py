# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import zipfile

import mindone_display18_geometry as geom
import prepare
import sources
import workspace

EXPECTED_PRODUCT = "iPad7,11"
EXPECTED_VERSION = "18.7.12"
EXPECTED_BUILD = "22H390"
ANDROID_SPARSE_MAGIC = 0xED26FF3A
GPL3_7B_ATTRIBUTION = "viva-gpu by Nicola Leone Ciardi - https://github.com/Nik300/viva-gpu"
UNUSED_HARDWARE_DAEMONS = (
    "com.apple.CommCenterMobileHelper",
    "com.apple.CommCenterRootHelper",
    "com.apple.bluetoothd",
    "com.apple.cameracaptured",
    "com.apple.fairplayd.A2",
    "com.apple.fairplaydeviceidentityd",
    "com.apple.replicatord",
    "com.apple.security.cryptexd",
    "com.apple.spaceattributiond",
    "com.apple.wifip2pd",
)
SYSTEMBAG_PLIST = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
    '<plist version="1.0"><dict><key>KeyBagKeys</key><data>U1dFRVQ=</data></dict></plist>\n'
)


def run_cmd(cmd, timeout=900):
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise ValueError(f"command failed ({res.returncode}): {' '.join(cmd)}\n{res.stdout}{res.stderr}")
    return res


def inspect_ipsw(ipsw_path):
    lock = prepare.read_json(prepare.ROOT / "upstream.lock.json")["ipsw_targets"]["primary"]
    ipsw_path = Path(ipsw_path)
    if not ipsw_path.is_file():
        raise ValueError(f"IPSW not found: {ipsw_path}")
    with zipfile.ZipFile(ipsw_path, "r") as zf:
        bm = plistlib.loads(zf.read("BuildManifest.plist"))
        ver = bm.get("ProductVersion")
        bld = bm.get("ProductBuildVersion")
        prods = bm.get("SupportedProductTypes", [])
        if EXPECTED_PRODUCT not in prods or ver != EXPECTED_VERSION or bld != EXPECTED_BUILD:
            raise ValueError(
                f"unexpected IPSW identity: products={prods} version={ver} build={bld} "
                f"(want {EXPECTED_PRODUCT} {EXPECTED_VERSION} {EXPECTED_BUILD})"
            )
        names = set(zf.namelist())
        for label, member in lock["members"].items():
            if member not in names:
                raise ValueError(f"IPSW missing member {label}: {member}")
    return {
        "product": EXPECTED_PRODUCT,
        "version": ver,
        "build": bld,
        "bytes": ipsw_path.stat().st_size,
        "members": lock["members"],
    }


def verify_viva_gpu_bundle(bundle_dir):
    bundle_dir = Path(bundle_dir)
    binary = bundle_dir / "VivaMTLDriver"
    info_plist = bundle_dir / "Info.plist"
    code_sig = bundle_dir / "_CodeSignature/CodeResources"
    if not (binary.is_file() and info_plist.is_file() and code_sig.is_file()):
        raise ValueError(f"incomplete VivaMTLDriver.bundle at {bundle_dir}")
    macho = prepare.inspect_macho_arm64(binary.read_bytes())
    return {
        "bundle": str(bundle_dir),
        "binary_bytes": binary.stat().st_size,
        "binary_sha256": prepare.digest(binary.read_bytes()),
        "cpusubtype": macho["cpusubtype"],
    }


def verify_display_dylib(dylib_path):
    dylib_path = Path(dylib_path)
    if not dylib_path.is_file():
        raise ValueError(f"MindOneDisplay18.dylib missing: {dylib_path}")
    macho = prepare.inspect_macho_arm64(dylib_path.read_bytes())
    otool = run_cmd(["otool", "-L", str(dylib_path)]).stdout
    for forbidden in ("UIKit", "GameController", "SpringBoard"):
        if forbidden in otool:
            raise ValueError(f"MindOneDisplay18.dylib links forbidden framework: {forbidden}")
    return {
        "path": str(dylib_path),
        "bytes": dylib_path.stat().st_size,
        "sha256": prepare.digest(dylib_path.read_bytes()),
        "cpusubtype": macho["cpusubtype"],
        "zero_uikit_link": True,
    }


def merge_plist_file(path, payload, uid=None, gid=None, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = {}
    if path.is_file():
        with path.open("rb") as fh:
            loaded = plistlib.load(fh)
        if isinstance(loaded, dict):
            merged.update(loaded)
    merged.update(payload)
    with path.open("wb") as fh:
        plistlib.dump(merged, fh, fmt=plistlib.FMT_BINARY)
    if uid is not None and gid is not None:
        os.chown(path, uid, gid)
    os.chmod(path, mode)
    return merged


def stamp_ipados18_identity(mnt_root, chown_ids=True):
    mnt_root = Path(mnt_root)
    u501 = 501 if chown_ids else None
    u0 = 0 if chown_ids else None
    mig = mnt_root / "private/var/mobile/Library/Preferences/com.apple.migration.plist"
    merge_plist_file(
        mig,
        {
            "LastBuildVersion": EXPECTED_BUILD,
            "LastSystemVersion": EXPECTED_BUILD,
            "DMUserDataDisposition": {
                "SyntheticDidUpgrade": False,
                "buildVersion": EXPECTED_BUILD,
            },
        },
        uid=u501,
        gid=u501,
        mode=0o600,
    )
    buddy = mnt_root / "private/var/mobile/Library/Preferences/com.apple.purplebuddy.plist"
    merge_plist_file(
        buddy,
        {
            "SetupFinishedAllSteps": True,
            "SetupState": 10,
            "SetupVersion": 18,
            "SetupLastExit": EXPECTED_BUILD,
        },
        uid=u501,
        gid=u501,
        mode=0o600,
    )
    ark_candidates = (
        mnt_root / "private/var/containers/Data/System/mobileactivationd/Library/internal/data_ark.plist",
        mnt_root / "private/var/root/Library/Lockdown/data_ark.plist",
    )
    for ark in ark_candidates:
        if ark.is_file() or ark.parent.is_dir():
            merge_plist_file(
                ark,
                {
                    "-ActivationState": "Activated",
                    "-BuildVersion": EXPECTED_BUILD,
                    "-ProductVersion": EXPECTED_VERSION,
                    "ProductType": EXPECTED_PRODUCT,
                },
                uid=u0,
                gid=u0,
                mode=0o644,
            )


def disable_unused_hardware_daemons_in_launchd(mnt_root, chown_ids=True):
    mnt_root = Path(mnt_root)
    lp = mnt_root / "System/Library/xpc/launchd.plist"
    if not lp.is_file():
        return []
    with lp.open("rb") as fh:
        plist = plistlib.load(fh)
    daemons = plist.get("LaunchDaemons")
    if not isinstance(daemons, dict):
        return []
    removed = []
    targets = set(UNUSED_HARDWARE_DAEMONS)
    for key in list(daemons.keys()):
        entry = daemons.get(key)
        label = entry.get("Label") if isinstance(entry, dict) else None
        if label in targets or Path(key).stem in targets:
            del daemons[key]
            removed.append(label or Path(key).stem)
    if removed:
        with lp.open("wb") as fh:
            plistlib.dump(plist, fh, fmt=plistlib.FMT_BINARY)
        if chown_ids:
            os.chown(lp, 0, 0)
        os.chmod(lp, 0o644)
    return sorted(removed)


def register_viva_daemons_in_launchd(mnt_root, chown_ids=True):
    mnt_root = Path(mnt_root)
    entries = (
        ("com.viva.vivad", "/var/jb/usr/sbin/vivad"),
        ("com.viva.vivausbd", "/var/jb/usr/sbin/vivausbd"),
    )
    ld_dir = mnt_root / "System/Library/LaunchDaemons"
    ld_dir.mkdir(parents=True, exist_ok=True)
    for label, program in entries:
        job = {
            "Label": label,
            "Program": program,
            "ProgramArguments": [program],
            "RunAtLoad": True,
            "KeepAlive": True,
            "UserName": "root",
            "StandardErrorPath": "/dev/console",
            "StandardOutPath": "/dev/console",
        }
        p = ld_dir / f"{label}.plist"
        with p.open("wb") as fh:
            plistlib.dump(job, fh, fmt=plistlib.FMT_BINARY)
        if chown_ids:
            os.chown(p, 0, 0)
        os.chmod(p, 0o644)

    lp = mnt_root / "System/Library/xpc/launchd.plist"
    if lp.is_file():
        with lp.open("rb") as fh:
            plist = plistlib.load(fh)
        daemons = plist.setdefault("LaunchDaemons", {})
        for label, program in entries:
            for key in [k for k, v in daemons.items() if isinstance(v, dict) and v.get("Label") == label]:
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
        with lp.open("wb") as fh:
            plistlib.dump(plist, fh, fmt=plistlib.FMT_BINARY)
        if chown_ids:
            os.chown(lp, 0, 0)
        os.chmod(lp, 0o644)


def stage_userspace_and_wifi_firmware(mnt_root, userspace_dir=None, wifi_fw_dir=None, chown_ids=True):
    mnt_root = Path(mnt_root)
    staged = {"userspace": [], "wifi_fw": []}
    if userspace_dir is not None and Path(userspace_dir).is_dir():
        ud = Path(userspace_dir)
        bins = (
            ("vivad", "private/var/jb/usr/sbin/vivad"),
            ("vivausbd", "private/var/jb/usr/sbin/vivausbd"),
            ("vctl", "private/var/jb/usr/bin/vctl"),
            ("vln", "private/var/jb/usr/bin/vln"),
            ("vbootrec", "private/var/jb/usr/bin/vbootrec"),
            ("lsreg", "private/var/jb/usr/bin/lsreg"),
            ("seed_logd", "private/var/jb/usr/bin/seed_logd"),
        )
        for name, rel in bins:
            src = ud / name
            if src.is_file():
                dst = mnt_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                if chown_ids:
                    os.chown(dst, 0, 0)
                os.chmod(dst, 0o755)
                staged["userspace"].append(name)
        if "vivad" in staged["userspace"] and "vivausbd" in staged["userspace"]:
            register_viva_daemons_in_launchd(mnt_root, chown_ids=chown_ids)
    if wifi_fw_dir is not None and Path(wifi_fw_dir).is_dir():
        wd = Path(wifi_fw_dir)
        fw_dst = mnt_root / "usr/share/firmware/wifi/mindone"
        fw_dst.mkdir(parents=True, exist_ok=True)
        if chown_ids:
            os.chown(fw_dst, 0, 0)
        for fname in (
            "WIFI",
            "WIFI_RAM_CODE_soc2_2_1d_1.bin",
            "soc2_2_ram_bt_1d_1_hdr.bin",
            "soc2_2_ram_mcu_1d_1_hdr.bin",
            "soc2_2_ram_wifi_1d_1_hdr.bin",
        ):
            src = wd / fname
            if src.is_file():
                dst = fw_dst / fname
                shutil.copy2(src, dst)
                if chown_ids:
                    os.chown(dst, 0, 0)
                os.chmod(dst, 0o644)
                staged["wifi_fw"].append(fname)
    return staged


def verify_sparse_image(simg_path):
    simg_path = Path(simg_path)
    with simg_path.open("rb") as fh:
        data = fh.read(28)
    if len(data) < 28:
        raise ValueError("truncated sparse image")
    magic, maj, minv, file_hdr_sz, chunk_hdr_sz, blk_sz, total_blks, total_chunks, _ = struct.unpack("<IHHHHIIII", data)
    if magic != ANDROID_SPARSE_MAGIC:
        raise ValueError(f"invalid sparse magic: {hex(magic)}")
    if maj != 1 or file_hdr_sz < 28 or chunk_hdr_sz < 12 or blk_sz == 0 or total_blks == 0 or total_chunks == 0:
        raise ValueError("invalid sparse header parameters")
    return {
        "magic": hex(magic),
        "version": f"{maj}.{minv}",
        "block_size": blk_sz,
        "total_blocks": total_blks,
        "total_chunks": total_chunks,
        "logical_bytes": blk_sz * total_blks,
    }


def default_preferences_payloads():
    return {
        "var/mobile/Library/Preferences/com.apple.springboard.plist": {
            "SBShowRecentsInDock": False,
            "SBChamoisWindowingEnabled": False,
        },
        "var/mobile/Library/Preferences/com.apple.UIKit.plist": {
            "UIPreferredContentSizeCategoryName": geom.DYNAMIC_TYPE_DEFAULT,
        },
        "var/mobile/Library/Preferences/com.apple.Preferences.plist": {
            "KeyboardAssistant": False,
        },
    }


def decrypt_aea_member(aea_path, out_dmg):
    key_line = run_cmd(["ipsw", "fw", "aea", "--key", str(aea_path)]).stdout.strip().splitlines()[-1].strip()
    if not key_line.startswith("base64:"):
        key_line = "base64:" + key_line
    run_cmd(["/usr/bin/aea", "decrypt", "-i", str(aea_path), "-o", str(out_dmg), "-key-value", key_line], timeout=1200)
    return out_dmg


def build_rootfs(ipsw_path, gpu_bundle, display_dylib, out_dir, size_gb=22, dry_run=False, sparse=True):
    ipsw_info = inspect_ipsw(ipsw_path)
    gpu_info = verify_viva_gpu_bundle(gpu_bundle)
    disp_info = verify_display_dylib(display_dylib)
    prefs = default_preferences_payloads()
    brew_rsync = Path("/opt/homebrew/bin/rsync")
    rsync_bin = str(brew_rsync) if brew_rsync.is_file() else (shutil.which("rsync") or "rsync")
    vmprobe_path = Path(gpu_bundle).parent / "vmprobe18"

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = {
        "schema_version": 1,
        "stage": "ipados18-rootfs-prepare",
        "dry_run": dry_run,
        "sparse": sparse,
        "rsync": rsync_bin,
        "ipsw": ipsw_info,
        "gpu_bundle": gpu_info,
        "display_dylib": disp_info,
        "vmprobe18_present": vmprobe_path.is_file(),
        "size_gb": size_gb,
        "preferences_files": sorted(prefs.keys()),
        "injection_targets": [
            "/var/jb/usr/lib/MindOneDisplay18.dylib",
            "/var/jb/usr/bin/vmprobe18",
            "/System/Library/Viva/mindone-display18-hooks.plist",
            "/System/Library/Extensions/VivaMTLDriver.bundle",
            "com.apple.SpringBoard",
            "com.apple.InputUI",
        ],
    }
    if dry_run:
        prepare.write_json(out_dir / "rootfs-plan.json", plan)
        print(json.dumps(plan, indent=2))
        return 0
    if os.geteuid() != 0:
        raise ValueError("live HFS+ rootfs build requires root (run with sudo to preserve UID/GID and xattrs)")

    tmp_dir = out_dir / "rootfs-tmp"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True)
    raw_img = out_dir / f"ipados18-{EXPECTED_BUILD}-mindone.hfs.img"
    mnt_root = tmp_dir / "mnt_target"
    mnt_os = tmp_dir / "mnt_os"
    mnt_sys = tmp_dir / "mnt_sys"
    mnt_app = tmp_dir / "mnt_app"
    for d in (mnt_root, mnt_os, mnt_sys, mnt_app):
        d.mkdir(parents=True, exist_ok=True)

    viva_root, _ = sources.source_root("ios-viva")
    viva_tools = viva_root / "tools"
    tweaks_script = viva_tools / "sweet-root-tweaks.py"
    img2simg = viva_tools / "viva-img2simg.py"
    if not (tweaks_script.is_file() and img2simg.is_file()):
        raise ValueError(f"missing ios-viva tools in {viva_tools}")
    gpu_repo = Path(gpu_bundle).resolve().parents[2]
    notice_path = gpu_repo / "NOTICE"
    license_path = gpu_repo / "LICENSE"
    if not notice_path.is_file() or GPL3_7B_ATTRIBUTION not in notice_path.read_text(encoding="utf-8"):
        raise ValueError(f"GPL-3.0 section 7(b) NOTICE missing or invalid: {notice_path}")

    py_env = dict(os.environ)
    py_env["PYTHONDONTWRITEBYTECODE"] = "1"
    py_env["PYTHONPYCACHEPREFIX"] = str(tmp_dir / ".pycache")
    attached = []
    mounted_root = False
    try:
        with zipfile.ZipFile(ipsw_path, "r") as zf:
            os_aea = tmp_dir / ipsw_info["members"]["os_dmg"]
            sys_aea = tmp_dir / ipsw_info["members"]["cryptex_system_os"]
            app_dmg = tmp_dir / ipsw_info["members"]["cryptex_app_os"]
            for target_file, member in (
                (os_aea, ipsw_info["members"]["os_dmg"]),
                (sys_aea, ipsw_info["members"]["cryptex_system_os"]),
                (app_dmg, ipsw_info["members"]["cryptex_app_os"]),
            ):
                with zf.open(member) as src, target_file.open("wb") as dst:
                    shutil.copyfileobj(src, dst, 4 * 1024 * 1024)

        os_dmg = decrypt_aea_member(os_aea, tmp_dir / "os.dmg")
        os_aea.unlink(missing_ok=True)
        sys_dmg = decrypt_aea_member(sys_aea, tmp_dir / "sys.dmg")
        sys_aea.unlink(missing_ok=True)

        def attach_ro(dmg_file, mp, raw=False):
            cmd = ["hdiutil", "attach", "-nobrowse", "-readonly", "-noverify", "-owners", "on"]
            if raw:
                cmd.extend(["-imagekey", "diskimage-class=CRawDiskImage"])
            cmd.extend(["-mountpoint", str(mp), str(dmg_file)])
            out = run_cmd(cmd, timeout=300).stdout
            dev = out.splitlines()[0].split()[0]
            attached.append(dev)
            return dev

        attach_ro(os_dmg, mnt_os, raw=False)
        attach_ro(sys_dmg, mnt_sys, raw=True)
        attach_ro(app_dmg, mnt_app, raw=True)

        for rel in ("sbin/launchd", "usr/lib/dyld"):
            prepare.inspect_macho_arm64((mnt_os / rel).read_bytes())

        raw_img.unlink(missing_ok=True)
        run_cmd(["mkfile", "-n", f"{size_gb}g", str(raw_img)])
        dev_out = run_cmd(
            ["hdiutil", "attach", "-nomount", "-imagekey", "diskimage-class=CRawDiskImage", str(raw_img)],
            timeout=120,
        ).stdout.strip().splitlines()[0].split()[0]
        attached.append(dev_out)
        raw_dev = "/dev/r" + dev_out.removeprefix("/dev/")
        run_cmd(["newfs_hfs", "-s", "-J", "-v", "iPadOS18", raw_dev], timeout=300)
        run_cmd(["mount_hfs", "-o", "nobrowse", dev_out, str(mnt_root)], timeout=120)
        mounted_root = True

        (mnt_root / ".fseventsd").mkdir(parents=True, exist_ok=True)
        (mnt_root / ".fseventsd/no_log").write_bytes(b"")
        (mnt_root / ".metadata_never_index").write_bytes(b"")

        for src_mp, dst_dir in (
            (mnt_os, mnt_root),
            (mnt_sys, mnt_root / "private/preboot/Cryptexes/OS"),
            (mnt_app, mnt_root / "private/preboot/Cryptexes/App"),
        ):
            dst_dir.mkdir(parents=True, exist_ok=True)
            run_cmd([rsync_bin, "-aH", "--numeric-ids", f"{src_mp}/", f"{dst_dir}/"], timeout=3600)

        dsc_src = mnt_root / "private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld"
        dsc_dst = mnt_root / "System/Library/Caches/com.apple.dyld"
        dsc_dst.mkdir(parents=True, exist_ok=True)
        if dsc_src.is_dir():
            for item in sorted(dsc_src.iterdir()):
                target = dsc_dst / item.name
                if not target.exists():
                    os.link(item, target)

        for cname in ("OS", "App"):
            cbase = mnt_root / "private/preboot/Cryptexes" / cname
            if not cbase.is_dir():
                continue
            for dirpath, _, filenames in os.walk(cbase):
                dp = Path(dirpath)
                for fn in filenames:
                    src_f = dp / fn
                    rel = src_f.relative_to(cbase)
                    if rel.as_posix().startswith("System/Library/Caches/com.apple.dyld/"):
                        continue
                    dst_f = mnt_root / rel
                    if not dst_f.exists() and not dst_f.is_symlink():
                        dst_f.parent.mkdir(parents=True, exist_ok=True)
                        if src_f.is_symlink():
                            os.symlink(os.readlink(src_f), dst_f)
                        else:
                            os.link(src_f, dst_f)

        db = mnt_root / "private/var/db"
        for sub, mode in (("diagnostics", 0o751), ("uuidtext", 0o755), ("diagnostics/timesync", 0o755)):
            d = db / sub
            d.mkdir(parents=True, exist_ok=True)
            os.chown(d, 272, 272)
            os.chmod(d, mode)
            mig = d / ".migrated"
            mig.write_bytes(b"")
            os.chown(mig, 272, 272)
            os.chmod(mig, 0o644)

        log_prefs = mnt_root / "Library/Preferences/Logging"
        for sub in (log_prefs, log_prefs / "Processes", log_prefs / "Subsystems"):
            sub.mkdir(parents=True, exist_ok=True)
            os.chown(sub, 272, 272)
            os.chmod(sub, 0o755)
        log_mig = log_prefs / ".migrated"
        log_mig.write_bytes(b"")
        os.chown(log_mig, 272, 272)
        os.chmod(log_mig, 0o644)

        kb_dir = mnt_root / "private/var/keybags"
        kb_dir.mkdir(parents=True, exist_ok=True)
        os.chown(kb_dir, 0, 0)
        os.chmod(kb_dir, 0o700)
        kb = kb_dir / "systembag.kb"
        kb.write_text(SYSTEMBAG_PLIST, encoding="utf-8")
        os.chown(kb, 0, 0)
        os.chmod(kb, 0o600)

        res_tweaks = subprocess.run(
            [sys.executable, "-B", str(tweaks_script), str(mnt_root)],
            env=py_env,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if res_tweaks.returncode != 0:
            raise ValueError(f"sweet-root-tweaks failed: {res_tweaks.stdout}{res_tweaks.stderr}")

        stamp_ipados18_identity(mnt_root, chown_ids=True)
        plan["disabled_daemons"] = disable_unused_hardware_daemons_in_launchd(mnt_root, chown_ids=True)

        ext_dst = mnt_root / "System/Library/Extensions/VivaMTLDriver.bundle"
        if ext_dst.exists():
            shutil.rmtree(ext_dst)
        shutil.copytree(gpu_bundle, ext_dst, symlinks=True)
        for p in (ext_dst, *ext_dst.rglob("*")):
            os.chown(p, 0, 0)
        os.chmod(ext_dst / "VivaMTLDriver", 0o755)

        doc_dir = mnt_root / "usr/share/doc/viva-gpu"
        doc_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(notice_path, doc_dir / "NOTICE")
        os.chown(doc_dir, 0, 0)
        os.chown(doc_dir / "NOTICE", 0, 0)
        if license_path.is_file():
            shutil.copy2(license_path, doc_dir / "LICENSE")
            os.chown(doc_dir / "LICENSE", 0, 0)
        shutil.copy2(notice_path, out_dir / "NOTICE.viva-gpu")

        jb_lib = mnt_root / "private/var/jb/usr/lib"
        jb_lib.mkdir(parents=True, exist_ok=True)
        dylib_dst = jb_lib / "MindOneDisplay18.dylib"
        shutil.copy2(display_dylib, dylib_dst)
        os.chown(dylib_dst, 0, 0)
        os.chmod(dylib_dst, 0o755)
        if vmprobe_path.is_file():
            jb_bin = mnt_root / "private/var/jb/usr/bin"
            jb_bin.mkdir(parents=True, exist_ok=True)
            vp_dst = jb_bin / "vmprobe18"
            shutil.copy2(vmprobe_path, vp_dst)
            os.chown(vp_dst, 0, 0)
            os.chmod(vp_dst, 0o755)
        viva_dir = mnt_root / "System/Library/Viva"
        viva_dir.mkdir(parents=True, exist_ok=True)
        os.chown(viva_dir, 0, 0)
        hooks_dst = viva_dir / "mindone-display18-hooks.plist"
        shutil.copy2(prepare.ROOT / "native/mindone-display18-hooks.plist", hooks_dst)
        os.chown(hooks_dst, 0, 0)
        os.chmod(hooks_dst, 0o644)

        for rel_plist, payload in prefs.items():
            p = mnt_root / "private" / rel_plist
            merge_plist_file(p, payload, uid=501, gid=501, mode=0o600)

        ios_out = next(
            (prepare.ROOT.parent / name / "out" for name in ("ios16", "ios-mindone") if (prepare.ROOT.parent / name / "out").is_dir()),
            prepare.ROOT.parent / "ios16/out",
        )
        plan["staged_extra"] = stage_userspace_and_wifi_firmware(
            mnt_root,
            userspace_dir=ios_out / "userspace",
            wifi_fw_dir=ios_out / "wave2-push/wifi",
            chown_ids=True,
        )

        compressed_out = run_cmd(["find", str(mnt_root), "-flags", "+compressed", "-print", "-quit"], timeout=300).stdout.strip()
        if compressed_out:
            raise ValueError(f"HFS+ compressed file left in rootfs: {compressed_out}")

        for junk in (".Spotlight-V100", ".Trashes"):
            jp = mnt_root / junk
            if jp.exists():
                shutil.rmtree(jp)

        run_cmd(["umount", str(mnt_root)], timeout=120)
        mounted_root = False
        run_cmd(["fsck_hfs", "-f", "-n", raw_dev], timeout=600)
    finally:
        if mounted_root or mnt_root.is_mount():
            subprocess.run(["umount", "-f", str(mnt_root)], capture_output=True, timeout=60)
        detach_errors = []
        for dev in reversed(attached):
            res = subprocess.run(["hdiutil", "detach", "-force", str(dev)], capture_output=True, text=True, timeout=60)
            if res.returncode != 0:
                detach_errors.append(f"{dev}: {res.stderr.strip()}")
        if not detach_errors:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    plan["raw_img"] = str(raw_img)
    plan["raw_img_bytes"] = raw_img.stat().st_size
    if sparse:
        simg_path = out_dir / f"ipados18-{EXPECTED_BUILD}-mindone.simg"
        part = simg_path.with_suffix(".simg.part")
        res_simg = subprocess.run(
            [sys.executable, "-B", str(img2simg), str(raw_img), str(part)],
            env=py_env,
            capture_output=True,
            text=True,
            timeout=3600,
        )
        if res_simg.returncode != 0:
            part.unlink(missing_ok=True)
            raise ValueError(f"viva-img2simg failed: {res_simg.stdout}{res_simg.stderr}")
        plan["sparse_header"] = verify_sparse_image(part)
        part.replace(simg_path)
        plan["sparse_img"] = str(simg_path)
    prepare.write_json(out_dir / "rootfs-receipt.json", plan)
    print(json.dumps(plan, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--ipsw",
        default=str(workspace.cache_root(prepare.ROOT) / "ipsw/iPad_10.2_18.7.12_22H390_Restore.ipsw"),
    )
    parser.add_argument(
        "--gpu-bundle",
        default=str(workspace.output_root(prepare.ROOT) / "viva-gpu-work/repo/ios/out/VivaMTLDriver.bundle"),
    )
    parser.add_argument(
        "--display-dylib",
        default=str(workspace.output_root(prepare.ROOT) / "display/MindOneDisplay18.dylib"),
    )
    parser.add_argument("--out-dir", default=str(workspace.output_root(prepare.ROOT) / "rootfs"))
    parser.add_argument("--size-gb", type=int, default=22)
    parser.add_argument("--no-sparse", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return build_rootfs(
        args.ipsw,
        args.gpu_bundle,
        args.display_dylib,
        args.out_dir,
        size_gb=args.size_gb,
        dry_run=args.dry_run,
        sparse=not args.no_sparse,
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
