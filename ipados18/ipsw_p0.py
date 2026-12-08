# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import prepare
import workspace

SPI_IMAGES = [
    "Metal",
    "MetalTools",
    "QuartzCore",
    "IOMobileFramebuffer",
    "IOSurface",
    "UIKitCore",
    "SpringBoard",
    "SpringBoardHome",
    "ControlCenterUI",
    "BackBoardServices",
    "CoreDisplay",
    "TextInputUI",
    "IOKit",
    "MobileKeyBag",
    "Security",
    "libLLVM.dylib",
    "libsystem_kernel.dylib",
    "libsystem_platform.dylib",
    "libsystem_pthread.dylib",
]


def run_cmd(cmd, check=True, timeout=600, stdout_path=None):
    if stdout_path is not None:
        with Path(stdout_path).open("w", encoding="utf-8") as fh:
            res = subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE, text=True, timeout=timeout)
        if check and res.returncode != 0:
            raise ValueError(f"command failed ({res.returncode}): {' '.join(cmd)}\n{res.stderr}")
        return res
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and res.returncode != 0:
        raise ValueError(f"command failed ({res.returncode}): {' '.join(cmd)}\n{res.stdout}{res.stderr}")
    return res


def sha256_file(path):
    with Path(path).open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def verify_ipsw(ipsw_path):
    lock = prepare.read_json(prepare.ROOT / "upstream.lock.json")["ipsw_targets"]["primary"]
    ipsw_path = Path(ipsw_path)
    if not ipsw_path.is_file():
        raise ValueError(f"IPSW missing: {ipsw_path}")
    actual_bytes = ipsw_path.stat().st_size
    if actual_bytes != lock["bytes"]:
        raise ValueError(f"IPSW size mismatch: {actual_bytes} != {lock['bytes']}")
    actual_sha = sha256_file(ipsw_path)
    if actual_sha != lock["sha256"]:
        raise ValueError(f"IPSW sha256 mismatch: {actual_sha} != {lock['sha256']}")
    with zipfile.ZipFile(ipsw_path, "r") as zf:
        names = set(zf.namelist())
        for label, member in lock["members"].items():
            if member not in names:
                raise ValueError(f"IPSW missing locked member {label}: {member}")
    return lock


def run_p0_recon(ipsw_path, out_dir, keep_dmgs=False):
    lock = verify_ipsw(ipsw_path)
    ipsw_path = Path(ipsw_path)
    out_root = Path(out_dir)
    for sub in ("dtree", "aea", "dmg", "mnt_os", "dyld", "spi", "assets"):
        (out_root / sub).mkdir(parents=True, exist_ok=True)

    dtree_im4p = out_root / "dtree/DeviceTree.j171ap.im4p"
    with zipfile.ZipFile(ipsw_path, "r") as zf:
        dtree_im4p.write_bytes(zf.read(lock["members"]["device_tree"]))

    run_cmd(["ipsw", "img4", "im4p", "info", "--json", str(dtree_im4p)], stdout_path=out_root / "dtree/im4p-info.json")
    run_cmd(["ipsw", "img4", "im4p", "extract", str(dtree_im4p), "-o", str(out_root / "dtree/DeviceTree.j171ap.raw")])
    run_cmd(["ipsw", "dtree", str(dtree_im4p), "--summary"], stdout_path=out_root / "dtree/DeviceTree.j171ap.summary.txt")
    run_cmd(["ipsw", "dtree", str(dtree_im4p), "--json"], stdout_path=out_root / "dtree/DeviceTree.j171ap.json")

    run_cmd(["ipsw", "extract", "--fcs-key", "--device", "iPad7,11", "-o", str(out_root / "aea"), str(ipsw_path)], check=False)
    run_cmd(["ipsw", "extract", "--dmg", "fs", "--device", "iPad7,11", "-o", str(out_root / "dmg"), str(ipsw_path)], timeout=900)

    os_dmgs = sorted((out_root / "dmg").rglob("*.dmg"))
    if not os_dmgs:
        aea_files = sorted((out_root / "dmg").rglob("*.dmg.aea"))
        if not aea_files:
            raise ValueError("OS dmg/aea not found after ipsw extract --dmg fs")
        aea_src = aea_files[0]
        key_line = run_cmd(["ipsw", "fw", "aea", "--key", str(aea_src)]).stdout.strip().splitlines()[-1].strip()
        if not key_line.startswith("base64:"):
            key_line = "base64:" + key_line
        dec_dmg = out_root / "dmg/os-decrypted.dmg"
        run_cmd(["/usr/bin/aea", "decrypt", "-i", str(aea_src), "-o", str(dec_dmg), "-key-value", key_line], timeout=900)
        os_dmgs = [dec_dmg]
    os_dmg = os_dmgs[0]

    mnt = out_root / "mnt_os"
    arch_checks = {}
    kb_layouts = []
    try:
        run_cmd(["hdiutil", "attach", "-nobrowse", "-readonly", "-noverify", "-mountpoint", str(mnt), str(os_dmg)])
        audit_py = next(
            (prepare.ROOT.parent / name / "rootfs_prepare.py" for name in ("ios16", "ios-mindone") if (prepare.ROOT.parent / name / "rootfs_prepare.py").is_file()),
            prepare.ROOT.parent / "ios16/rootfs_prepare.py",
        )
        if audit_py.is_file():
            run_cmd(
                [sys.executable, str(audit_py), "audit-assets", "--root", str(mnt)],
                stdout_path=out_root / "assets/assets-car-audit.json",
                check=False,
            )
        for rel in ("sbin/launchd", "usr/lib/dyld", "System/Library/CoreServices/SpringBoard.app/SpringBoard"):
            target = mnt / rel
            if target.is_file():
                hdr = run_cmd(["otool", "-hv", str(target)]).stdout
                arch_checks[rel] = {
                    "macho": prepare.inspect_macho_arm64(target.read_bytes()),
                    "otool_hv": hdr,
                }
        ti_dir = mnt / "System/Library/PrivateFrameworks/TextInput.framework"
        if ti_dir.is_dir():
            kb_layouts = sorted(p.name for p in ti_dir.glob("KBLayouts_*.dat"))
    finally:
        subprocess.run(["hdiutil", "detach", str(mnt)], capture_output=True)

    run_cmd(
        ["ipsw", "extract", "--dyld", "--device", "iPad7,11", "--dyld-arch", "arm64", "-o", str(out_root / "dyld"), str(ipsw_path)],
        timeout=900,
    )
    dscs = sorted((out_root / "dyld").rglob("dyld_shared_cache_arm64"))
    if not dscs:
        raise ValueError("dyld_shared_cache_arm64 not extracted")
    dsc = dscs[0]

    run_cmd(["ipsw", "dyld", "info", "--dylibs", "--json", str(dsc)], stdout_path=out_root / "spi/dylibs.json")
    run_cmd(["ipsw", "dyld", "objc", "--class", "--proto", str(dsc)], stdout_path=out_root / "spi/objc-opt.txt", check=False)
    for img in SPI_IMAGES:
        run_cmd(
            ["ipsw", "dyld", "macho", str(dsc), img, "--loads", "--symbols"],
            stdout_path=out_root / f"spi/macho-{img}.txt",
            check=False,
        )
        hdr_dir = out_root / "spi/headers" / img
        hdr_dir.mkdir(parents=True, exist_ok=True)
        run_cmd(
            ["ipsw", "class-dump", str(dsc), img, "--headers", "-o", str(hdr_dir)],
            check=False,
            timeout=180,
        )

    if not keep_dmgs:
        shutil.rmtree(out_root / "dmg", ignore_errors=True)
        shutil.rmtree(out_root / "aea", ignore_errors=True)

    receipt = {
        "schema_version": 1,
        "stage": "ipados18-p0-ipsw-recon",
        "product": lock["product"],
        "version": lock["version"],
        "build": lock["build"],
        "ipsw_sha256": lock["sha256"],
        "plain_arm64_verified": all(v["macho"]["cpusubtype"] == 0 for v in arch_checks.values()) and bool(arch_checks),
        "arch_checks": {k: v["macho"] for k, v in arch_checks.items()},
        "kb_layouts": kb_layouts,
        "dsc_path": str(dsc),
        "spi_images_audited": SPI_IMAGES,
        "temp_dmgs_cleaned": not keep_dmgs,
    }
    prepare.write_json(out_root / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--ipsw",
        default=str(workspace.cache_root(prepare.ROOT) / "ipsw/iPad_10.2_18.7.12_22H390_Restore.ipsw"),
    )
    parser.add_argument("--out-dir", default=str(workspace.output_root(prepare.ROOT) / "p0-22H390"))
    parser.add_argument("--keep-dmgs", action="store_true")
    args = parser.parse_args()
    return run_p0_recon(args.ipsw, args.out_dir, keep_dmgs=args.keep_dmgs)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
