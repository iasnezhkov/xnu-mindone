# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

EXPECTED_PRODUCT = "iPhone10,3"
EXPECTED_VERSION = "16.7.16"
EXPECTED_BUILD = "20H392"
GPL3_7B_ATTRIBUTION = "viva-gpu by Nicola Leone Ciardi - https://github.com/Nik300/viva-gpu"
MACHO_MAGIC_64 = 0xFEEDFACF
MACHO_CPU_ARM64 = 0x0100000C
SPARSE_MAGIC = 0xED26FF3A
HFS_BLOCK_BYTES = 4096
DEFAULT_IMAGE_SIZE = "16g"
APPLE_FORBIDDEN_SUFFIXES = {
    ".ipsw",
    ".dmg",
    ".img",
    ".simg",
    ".car",
    ".im4p",
    ".img4",
    ".macho",
    ".dylib",
    ".bin",
    ".zip",
}
DISABLED_LAUNCHD_LABELS = (
    "com.apple.vmd",
    "com.apple.bluetoothd",
    "com.apple.fairplayd.H2",
    "com.apple.wifip2pd",
)
SYSTEMBAG_PLIST = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
    '<plist version="1.0"><dict><key>KeyBagKeys</key><data>U1dFRVQ=</data></dict></plist>\n'
)


def sha256_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def parse_size_bytes(spec):
    m = re.fullmatch(r"(\d+)([kmgKMG]?)", str(spec).strip())
    if not m:
        raise ValueError(f"invalid image size specification: {spec}")
    num = int(m.group(1))
    unit = m.group(2).lower()
    mult = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[unit]
    total = num * mult
    if total < 64 * 1024 * 1024 or total % HFS_BLOCK_BYTES != 0:
        raise ValueError(f"image size must be >= 64 MiB and multiple of 4096 bytes: {spec}")
    return total


def find_git_root(path):
    cur = Path(path).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def ensure_non_committable_path(path, repo_root=None):
    target = Path(path).resolve()
    root = Path(repo_root).resolve() if repo_root is not None else find_git_root(target)
    if root is None:
        return target
    if not target.is_relative_to(root):
        return target
    rel = target.relative_to(root)
    rel_parts = rel.parts
    if any(part in ("out", ".cache") for part in rel_parts):
        return target
    if (root / ".git").exists():
        res = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", str(target)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0:
            return target
    raise ValueError(f"refusing to write Apple/rootfs artifact inside tracked git tree: {rel.as_posix()}")


def audit_public_files_no_apple_artifacts(port_root):
    port_root = Path(port_root).resolve()
    pf_path = port_root / "public-files.json"
    if not pf_path.is_file():
        raise ValueError(f"missing public-files.json in {port_root}")
    allowlist = json.loads(pf_path.read_text(encoding="utf-8")).get("files", [])
    violations = []
    for entry in allowlist:
        p = PurePosixPath(entry)
        low = entry.lower()
        if p.suffix.lower() in APPLE_FORBIDDEN_SUFFIXES:
            violations.append(f"forbidden suffix: {entry}")
        if any(tok in low for tok in ("vivamtldriver", "apple", "ipsw", "assets.car", "cryptex", "systembag", "moraea-glass")):
            violations.append(f"forbidden artifact name: {entry}")
    if violations:
        raise ValueError("public-files.json boundary violation: " + "; ".join(violations))
    return {"checked_entries": len(allowlist), "violations": []}


def validate_zip_member_path(member):
    p = PurePosixPath(member)
    if not member or p.is_absolute() or ".." in p.parts or "\\" in member:
        raise ValueError(f"unsafe IPSW archive path: {member}")
    return member


def inspect_ipsw(ipsw_path, expected_product=EXPECTED_PRODUCT, expected_version=EXPECTED_VERSION, expected_build=EXPECTED_BUILD):
    ipsw_path = Path(ipsw_path)
    if not ipsw_path.is_file():
        raise ValueError(f"user-supplied IPSW not found: {ipsw_path}")
    with zipfile.ZipFile(ipsw_path, "r") as zf:
        names = set(zf.namelist())
        if "BuildManifest.plist" not in names:
            raise ValueError("IPSW missing BuildManifest.plist")
        manifest = plistlib.loads(zf.read("BuildManifest.plist"))
        version = str(manifest.get("ProductVersion", ""))
        build = str(manifest.get("ProductBuildVersion", ""))
        products = list(manifest.get("SupportedProductTypes", []))
        if version != expected_version:
            raise ValueError(f"IPSW ProductVersion mismatch: got {version}, expected {expected_version}")
        if build != expected_build:
            raise ValueError(f"IPSW ProductBuildVersion mismatch: got {build}, expected {expected_build}")
        if expected_product not in products:
            raise ValueError(f"IPSW does not support {expected_product}: {products}")
        identities = manifest.get("BuildIdentities", [])
        if not identities:
            raise ValueError("IPSW BuildManifest has no BuildIdentities")
        ident_manifest = identities[0].get("Manifest", {})
        images = {}
        for key, label in (
            ("OS", "os_dmg"),
            ("Cryptex1,SystemOS", "system_os_dmg"),
            ("Cryptex1,AppOS", "app_os_dmg"),
        ):
            entry = ident_manifest.get(key, {}).get("Info", {}).get("Path")
            if not entry:
                raise ValueError(f"IPSW BuildManifest missing {key}.Info.Path")
            member = validate_zip_member_path(entry)
            if member not in names:
                raise ValueError(f"IPSW archive missing referenced image: {member}")
            zi = zf.getinfo(member)
            images[label] = {
                "path": member,
                "file_size": zi.file_size,
                "compress_size": zi.compress_size,
                "crc32": hex(zi.CRC),
            }
        dt_entry = ident_manifest.get("DeviceTree", {}).get("Info", {}).get("Path")
        dt_info = None
        if dt_entry and validate_zip_member_path(dt_entry) in names:
            zi = zf.getinfo(dt_entry)
            dt_info = {"path": dt_entry, "file_size": zi.file_size, "crc32": hex(zi.CRC)}
    return {
        "ipsw_path": str(ipsw_path),
        "ipsw_bytes": ipsw_path.stat().st_size,
        "product_version": version,
        "product_build": build,
        "supported_products": products,
        "images": images,
        "device_tree": dt_info,
    }


def verify_viva_gpu_bundle(bundle_dir, notice_path):
    bundle_dir = Path(bundle_dir)
    notice_path = Path(notice_path)
    if not bundle_dir.is_dir():
        raise ValueError(f"VivaMTLDriver.bundle directory missing: {bundle_dir}")
    stray_glass = [p.name for p in bundle_dir.rglob("*moraea-glass*")]
    if stray_glass:
        raise ValueError(f"excluded moraea-glass files in bundle: {stray_glass}")
    binary = bundle_dir / "VivaMTLDriver"
    if not binary.is_file():
        raise ValueError(f"VivaMTLDriver executable missing: {binary}")
    hdr = binary.read_bytes()[:16]
    if len(hdr) < 16:
        raise ValueError("VivaMTLDriver binary truncated")
    magic, cputype, cpusub, _ = struct.unpack("<4I", hdr)
    if magic != MACHO_MAGIC_64 or cputype != MACHO_CPU_ARM64 or (cpusub & 0xFFFFFF) != 0:
        raise ValueError("VivaMTLDriver is not a plain arm64 64-bit Mach-O")
    info_plist = bundle_dir / "Info.plist"
    if not info_plist.is_file():
        raise ValueError("VivaMTLDriver.bundle/Info.plist missing")
    info = plistlib.loads(info_plist.read_bytes())
    if info.get("CFBundleExecutable") != "VivaMTLDriver" or info.get("CFBundleIdentifier") != "org.viva.VivaMTLDriver":
        raise ValueError("VivaMTLDriver.bundle/Info.plist identity mismatch")
    code_res = bundle_dir / "_CodeSignature/CodeResources"
    if not code_res.is_file():
        raise ValueError("VivaMTLDriver.bundle/_CodeSignature/CodeResources missing")
    plistlib.loads(code_res.read_bytes())
    if not notice_path.is_file():
        raise ValueError(f"GPL-3.0 section 7(b) NOTICE missing: {notice_path}")
    notice_text = notice_path.read_text(encoding="utf-8")
    if GPL3_7B_ATTRIBUTION not in notice_text:
        raise ValueError("NOTICE missing required GPL-3.0 section 7(b) viva-gpu attribution")
    license_path = notice_path.parent / "LICENSE"
    return {
        "bundle_dir": str(bundle_dir),
        "binary_bytes": binary.stat().st_size,
        "binary_sha256": sha256_file(binary),
        "bundle_identifier": info["CFBundleIdentifier"],
        "code_signature_present": True,
        "notice_path": str(notice_path),
        "notice_sha256": sha256_file(notice_path),
        "license_present": license_path.is_file(),
        "license_path": str(license_path) if license_path.is_file() else None,
        "gpl3_7b_attribution_verified": True,
    }


def parse_assetutil_info(entries):
    if not isinstance(entries, list):
        raise ValueError("assetutil --info JSON must be a list")
    scale_counts = {"1x": 0, "2x": 0, "3x": 0, "other": 0}
    names_by_scale = {"1x": set(), "2x": set(), "3x": set()}
    idioms = set()
    total_assets = 0
    for item in entries:
        if not isinstance(item, dict) or "Scale" not in item:
            continue
        total_assets += 1
        scale = item.get("Scale")
        idiom = item.get("Idiom")
        if idiom:
            idioms.add(str(idiom))
        name = str(item.get("Name") or item.get("RenditionName") or "")
        if scale == 1:
            scale_counts["1x"] += 1
            if name:
                names_by_scale["1x"].add(name)
        elif scale == 2:
            scale_counts["2x"] += 1
            if name:
                names_by_scale["2x"].add(name)
        elif scale == 3:
            scale_counts["3x"] += 1
            if name:
                names_by_scale["3x"].add(name)
        else:
            scale_counts["other"] += 1
    only_3x_names = sorted(names_by_scale["3x"] - names_by_scale["2x"] - names_by_scale["1x"])
    if total_assets == 0:
        status = "empty"
    elif scale_counts["2x"] > 0 and not only_3x_names:
        status = "ok_has_2x"
    elif scale_counts["3x"] > 0 and scale_counts["2x"] == 0:
        status = "only_3x_fallback_risk"
    elif only_3x_names:
        status = "partial_2x_with_3x_only"
    else:
        status = "only_1x_or_vector"
    return {
        "total_assets": total_assets,
        "scale_counts": scale_counts,
        "idioms": sorted(idioms),
        "only_3x_count": len(only_3x_names),
        "only_3x_sample": only_3x_names[:20],
        "status": status,
    }


def audit_assets_car(car_path, assetutil_cmd=None):
    cmd = list(assetutil_cmd) if assetutil_cmd is not None else ["xcrun", "assetutil"]
    res = subprocess.run(
        cmd + ["--info", str(car_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.returncode != 0:
        raise ValueError(f"assetutil failed for {car_path}: {res.stderr.strip()}")
    data = json.loads(res.stdout)
    summary = parse_assetutil_info(data)
    summary["car_path"] = str(car_path)
    return summary


def audit_assets_tree(root_dir, limit=0, assetutil_cmd=None):
    root = Path(root_dir)
    cars = sorted(root.rglob("Assets.car"))
    if limit > 0:
        cars = cars[:limit]
    results = []
    status_totals = {}
    total_only_3x = 0
    for car in cars:
        entry = audit_assets_car(car, assetutil_cmd=assetutil_cmd)
        entry["relative_path"] = car.relative_to(root).as_posix()
        status = entry["status"]
        status_totals[status] = status_totals.get(status, 0) + 1
        total_only_3x += entry["only_3x_count"]
        results.append(entry)
    return {
        "root": str(root),
        "catalogs_scanned": len(results),
        "status_totals": status_totals,
        "total_only_3x_assets": total_only_3x,
        "catalogs": results,
    }


def check_host_tools():
    brew_rsync = Path("/opt/homebrew/bin/rsync")
    sys_rsync = shutil.which("rsync")
    rsync_bin = str(brew_rsync) if brew_rsync.is_file() else (sys_rsync or "")
    tools = {
        "platform": platform.system(),
        "is_root": os.geteuid() == 0 if hasattr(os, "geteuid") else False,
        "hdiutil": shutil.which("hdiutil"),
        "newfs_hfs": shutil.which("newfs_hfs") or ("/sbin/newfs_hfs" if Path("/sbin/newfs_hfs").is_file() else None),
        "mount_hfs": shutil.which("mount_hfs") or ("/sbin/mount_hfs" if Path("/sbin/mount_hfs").is_file() else None),
        "fsck_hfs": shutil.which("fsck_hfs") or ("/sbin/fsck_hfs" if Path("/sbin/fsck_hfs").is_file() else None),
        "mkfile": shutil.which("mkfile") or ("/usr/sbin/mkfile" if Path("/usr/sbin/mkfile").is_file() else None),
        "xcrun": shutil.which("xcrun"),
        "rsync": rsync_bin or None,
        "rsync_is_homebrew_gnu": brew_rsync.is_file(),
    }
    missing = [k for k in ("hdiutil", "newfs_hfs", "mount_hfs", "fsck_hfs", "mkfile", "xcrun", "rsync") if not tools[k]]
    tools["missing"] = missing
    tools["ready_for_live_build"] = tools["platform"] == "Darwin" and not missing and tools["is_root"]
    return tools


def resolve_viva_tools(viva_tools_dir=None):
    if viva_tools_dir is not None:
        tools = Path(viva_tools_dir)
    else:
        import sources

        viva_root, _ = sources.source_root("ios-viva")
        tools = viva_root / "tools"
    for req in ("sweet-root-tweaks.py", "viva-img2simg.py"):
        if not (tools / req).is_file():
            raise ValueError(f"missing ios-viva tool: {tools / req}")
    return tools


def verify_sparse_image(path):
    p = Path(path)
    size = p.stat().st_size
    with p.open("rb") as fh:
        hdr = fh.read(28)
        if len(hdr) < 28:
            raise ValueError("sparse image header truncated")
        magic, _, _, hdr_sz, chunk_hdr_sz, blk_sz, total_blks, total_chunks, _ = struct.unpack("<IHHHHIIII", hdr)
        if magic != SPARSE_MAGIC or blk_sz != HFS_BLOCK_BYTES:
            raise ValueError("invalid Android sparse header")
        fh.seek(hdr_sz)
        seen_blks = 0
        for _ in range(total_chunks):
            ch = fh.read(chunk_hdr_sz)
            if len(ch) < chunk_hdr_sz:
                raise ValueError("truncated sparse chunk header")
            _, _, chunk_blks, total_sz = struct.unpack("<HHII", ch[:12])
            if total_sz < chunk_hdr_sz:
                raise ValueError("invalid sparse chunk size")
            fh.seek(total_sz - chunk_hdr_sz, os.SEEK_CUR)
            seen_blks += chunk_blks
        if seen_blks != total_blks or fh.tell() != size:
            raise ValueError("sparse image block count or length mismatch")
    return {"blocks": seen_blks, "chunks": total_chunks, "bytes": size}


def run_cmd(cmd, env=None, capture=True, timeout=3600):
    res = subprocess.run(cmd, env=env, capture_output=capture, text=True, timeout=timeout)
    if res.returncode != 0:
        detail = (res.stdout or "") + (res.stderr or "")
        raise ValueError(f"command failed ({res.returncode}): {' '.join(str(x) for x in cmd)}\n{detail[-1000:]}")
    return res.stdout if capture else ""


def tune_mindone_launchd_plist(mounted_root):
    lp = Path(mounted_root) / "System/Library/xpc/launchd.plist"
    if not lp.is_file():
        return {"removed": [], "registered": []}
    st = os.stat(lp)
    plist = plistlib.loads(lp.read_bytes())
    daemons = plist.setdefault("LaunchDaemons", {})
    removed = []
    for disabled in DISABLED_LAUNCHD_LABELS:
        for key in [k for k, job in daemons.items() if isinstance(job, dict) and job.get("Label") == disabled]:
            del daemons[key]
            removed.append(disabled)
    registered = []
    for label, program in (
        ("com.viva.vivad", "/var/jb/usr/sbin/vivad"),
        ("com.viva.vivausbd", "/var/jb/usr/sbin/vivausbd"),
    ):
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
        registered.append(label)
    lp.write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_BINARY))
    if os.geteuid() == 0:
        os.chown(lp, st.st_uid, st.st_gid)
    os.chmod(lp, st.st_mode & 0o7777)
    return {"removed": removed, "registered": registered}


def build_pipeline_plan(ipsw_info, out_img, size_spec, bundle_info, viva_tools, sparse_out=None):
    size_bytes = parse_size_bytes(size_spec)
    imgs = ipsw_info["images"]
    steps = [
        {"step": "extract_ipsw_dmgs", "members": [imgs["os_dmg"]["path"], imgs["system_os_dmg"]["path"], imgs["app_os_dmg"]["path"]]},
        {"step": "attach_apfs_readonly", "os": "udif", "system_os": "CRawDiskImage", "app_os": "CRawDiskImage"},
        {"step": "create_hfsplus_volume", "out_img": str(out_img), "size_spec": size_spec, "size_bytes": size_bytes, "format": "newfs_hfs -s -J -v iOSRoot"},
        {"step": "rsync_decompress_to_hfs", "targets": ["/", "/private/preboot/Cryptexes/OS", "/private/preboot/Cryptexes/App"]},
        {"step": "hardlink_dyld_and_cryptex", "dyld_dir": "/System/Library/Caches/com.apple.dyld"},
        {"step": "seed_logd_and_systembag", "logd_uid": 272, "keybag": "/private/var/keybags/systembag.kb"},
        {"step": "apply_sweet_root_tweaks", "script": str(viva_tools / "sweet-root-tweaks.py"), "bytecode_disabled": True, "disabled_daemons": list(DISABLED_LAUNCHD_LABELS)},
        {
            "step": "install_viva_gpu_bundle",
            "bundle_dest": "/System/Library/Extensions/VivaMTLDriver.bundle",
            "notice_dest": "/usr/share/doc/viva-gpu/NOTICE",
            "host_notice_copy": str(Path(out_img).parent / "NOTICE.viva-gpu"),
            "bundle_sha256": bundle_info["binary_sha256"],
            "notice_sha256": bundle_info["notice_sha256"],
            "preserves_codesign_sealing": True,
        },
        {"step": "audit_assets_car_2x_3x", "tool": "xcrun assetutil --info", "target_scale": 2},
        {"step": "verify_zero_hfs_compressed_and_fsck", "check": "fsck_hfs -f -n"},
    ]
    if sparse_out is not None:
        steps.append({"step": "convert_android_sparse", "script": str(viva_tools / "viva-img2simg.py"), "out_simg": str(sparse_out)})
    return steps


def prepare_rootfs(
    ipsw_path,
    out_img,
    bundle_dir,
    notice_path,
    size_spec=DEFAULT_IMAGE_SIZE,
    sparse_out=None,
    viva_tools_dir=None,
    port_root=None,
    repo_root=None,
    dry_run=True,
    run_asset_audit=True,
    asset_audit_limit=0,
):
    out_img = ensure_non_committable_path(out_img, repo_root=repo_root)
    if sparse_out is not None:
        sparse_out = ensure_non_committable_path(sparse_out, repo_root=repo_root)
    if port_root is not None:
        boundary_audit = audit_public_files_no_apple_artifacts(port_root)
    else:
        boundary_audit = None

    ipsw_info = inspect_ipsw(ipsw_path)
    bundle_info = verify_viva_gpu_bundle(bundle_dir, notice_path)
    viva_tools = resolve_viva_tools(viva_tools_dir)
    host = check_host_tools()
    steps = build_pipeline_plan(ipsw_info, out_img, size_spec, bundle_info, viva_tools, sparse_out=sparse_out)

    receipt = {
        "schema": "mindone-ios-rootfs-receipt/1",
        "hardware_tested": False,
        "redistributable": False,
        "apple_files_committed": False,
        "dry_run": dry_run,
        "out_img": str(out_img),
        "sparse_out": str(sparse_out) if sparse_out is not None else None,
        "image_size_bytes": parse_size_bytes(size_spec),
        "host_tools": host,
        "public_files_audit": boundary_audit,
        "ipsw": ipsw_info,
        "viva_gpu_bundle": bundle_info,
        "steps": steps,
        "assets_audit": None,
        "sparse_verified": None,
    }
    if dry_run:
        return receipt

    if not host["ready_for_live_build"]:
        raise ValueError(f"host not ready for live HFS+ rootfs build (platform={host['platform']}, root={host['is_root']}, missing={host['missing']})")
    if out_img.exists():
        raise ValueError(f"refusing to overwrite existing output image: {out_img}")
    if sparse_out is not None and sparse_out.exists():
        raise ValueError(f"refusing to overwrite existing sparse image: {sparse_out}")

    pycache_before = (viva_tools / "__pycache__").exists()
    out_img.parent.mkdir(parents=True, exist_ok=True)
    attached = []
    work = Path(tempfile.mkdtemp(prefix="mindone-iosroot-"))
    py_env = dict(os.environ)
    py_env["PYTHONDONTWRITEBYTECODE"] = "1"
    py_env["PYTHONPYCACHEPREFIX"] = str(work / ".pycache")
    mounted_root = work / "root"
    try:
        imgs = ipsw_info["images"]
        extracted = {}
        with zipfile.ZipFile(ipsw_path, "r") as zf:
            for key in ("os_dmg", "system_os_dmg", "app_os_dmg"):
                member = imgs[key]["path"]
                dst = work / Path(member).name
                with zf.open(member, "r") as src, dst.open("wb") as out_f:
                    shutil.copyfileobj(src, out_f, 4 * 1024 * 1024)
                extracted[key] = dst

        def attach_ro(img_file, mount_dir, raw=False):
            mount_dir.mkdir(parents=True, exist_ok=True)
            cmd = [host["hdiutil"], "attach", "-nobrowse", "-readonly", "-noverify", "-owners", "on"]
            if raw:
                cmd.extend(["-imagekey", "diskimage-class=CRawDiskImage"])
            cmd.extend(["-mountpoint", str(mount_dir), str(img_file)])
            out = run_cmd(cmd, timeout=300)
            dev = out.splitlines()[0].split()[0]
            attached.append(dev)
            return dev

        attach_ro(extracted["os_dmg"], work / "os", raw=False)
        attach_ro(extracted["system_os_dmg"], work / "sysos", raw=True)
        attach_ro(extracted["app_os_dmg"], work / "appos", raw=True)

        run_cmd([host["mkfile"], "-n", str(size_spec), str(out_img)], timeout=120)
        attach_out = run_cmd(
            [host["hdiutil"], "attach", "-nomount", "-imagekey", "diskimage-class=CRawDiskImage", str(out_img)],
            timeout=120,
        )
        out_dev = attach_out.splitlines()[0].split()[0]
        attached.append(out_dev)
        raw_dev = "/dev/r" + out_dev.removeprefix("/dev/")
        run_cmd([host["newfs_hfs"], "-s", "-J", "-v", "iOSRoot", raw_dev], timeout=300)
        mounted_root.mkdir(parents=True, exist_ok=True)
        run_cmd([host["mount_hfs"], "-o", "nobrowse", out_dev, str(mounted_root)], timeout=120)

        (mounted_root / ".fseventsd").mkdir(parents=True, exist_ok=True)
        (mounted_root / ".fseventsd/no_log").write_bytes(b"")
        (mounted_root / ".metadata_never_index").write_bytes(b"")

        for src_dir, dst_dir in (
            (work / "os", mounted_root),
            (work / "sysos", mounted_root / "private/preboot/Cryptexes/OS"),
            (work / "appos", mounted_root / "private/preboot/Cryptexes/App"),
        ):
            dst_dir.mkdir(parents=True, exist_ok=True)
            run_cmd([host["rsync"], "-aH", "--numeric-ids", str(src_dir) + "/", str(dst_dir) + "/"], timeout=3600)

        dsc_src = mounted_root / "private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld"
        dsc_dst = mounted_root / "System/Library/Caches/com.apple.dyld"
        dsc_dst.mkdir(parents=True, exist_ok=True)
        for item in sorted(dsc_src.iterdir()):
            target = dsc_dst / item.name
            if not target.exists():
                os.link(item, target)

        for cname in ("OS", "App"):
            cbase = mounted_root / "private/preboot/Cryptexes" / cname
            for dirpath, _, filenames in os.walk(cbase):
                dp = Path(dirpath)
                for fn in filenames:
                    src_f = dp / fn
                    rel = src_f.relative_to(cbase)
                    if rel.as_posix().startswith("System/Library/Caches/com.apple.dyld/"):
                        continue
                    dst_f = mounted_root / rel
                    if not dst_f.exists() and not dst_f.is_symlink():
                        dst_f.parent.mkdir(parents=True, exist_ok=True)
                        if src_f.is_symlink():
                            os.symlink(os.readlink(src_f), dst_f)
                        else:
                            os.link(src_f, dst_f)

        db = mounted_root / "private/var/db"
        for sub, mode in (("diagnostics", 0o751), ("uuidtext", 0o755), ("diagnostics/timesync", 0o755)):
            d = db / sub
            d.mkdir(parents=True, exist_ok=True)
            os.chown(d, 272, 272)
            os.chmod(d, mode)
            mig = d / ".migrated"
            mig.write_bytes(b"")
            os.chown(mig, 272, 272)
            os.chmod(mig, 0o644)

        log_prefs = mounted_root / "Library/Preferences/Logging"
        log_prefs.mkdir(parents=True, exist_ok=True)
        for sub in (log_prefs, log_prefs / "Processes", log_prefs / "Subsystems"):
            sub.mkdir(parents=True, exist_ok=True)
            os.chown(sub, 272, 272)
            os.chmod(sub, 0o755)
        log_mig = log_prefs / ".migrated"
        log_mig.write_bytes(b"")
        os.chown(log_mig, 272, 272)
        os.chmod(log_mig, 0o644)

        kb_dir = mounted_root / "private/var/keybags"
        kb_dir.mkdir(parents=True, exist_ok=True)
        os.chown(kb_dir, 0, 0)
        os.chmod(kb_dir, 0o700)
        kb = kb_dir / "systembag.kb"
        kb.write_text(SYSTEMBAG_PLIST, encoding="utf-8")
        os.chown(kb, 0, 0)
        os.chmod(kb, 0o600)

        run_cmd([sys.executable, "-B", str(viva_tools / "sweet-root-tweaks.py"), str(mounted_root)], env=py_env, timeout=600)
        receipt["launchd_tuning"] = tune_mindone_launchd_plist(mounted_root)
        wallpaper_src = Path(__file__).resolve().parent / "out/wallpaper-ios27-1080x1240.jpg"
        if wallpaper_src.is_file():
            wp_dst = mounted_root / "private/var/jb/usr/share/mindone/wallpaper.jpg"
            wp_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wallpaper_src, wp_dst)
            os.chown(wp_dst, 0, 0)
            os.chmod(wp_dst, 0o644)

        ext_dst = mounted_root / "System/Library/Extensions/VivaMTLDriver.bundle"
        if ext_dst.exists():
            shutil.rmtree(ext_dst)
        shutil.copytree(bundle_dir, ext_dst, symlinks=True)
        for p in (ext_dst, *ext_dst.rglob("*")):
            os.chown(p, 0, 0)
        os.chmod(ext_dst / "VivaMTLDriver", 0o755)

        doc_dir = mounted_root / "usr/share/doc/viva-gpu"
        doc_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(notice_path, doc_dir / "NOTICE")
        os.chown(doc_dir, 0, 0)
        os.chown(doc_dir / "NOTICE", 0, 0)
        if bundle_info["license_path"]:
            shutil.copy2(bundle_info["license_path"], doc_dir / "LICENSE")
            os.chown(doc_dir / "LICENSE", 0, 0)
        shutil.copy2(notice_path, out_img.parent / "NOTICE.viva-gpu")

        if run_asset_audit:
            receipt["assets_audit"] = audit_assets_tree(mounted_root, limit=asset_audit_limit)

        compressed_out = run_cmd(["find", str(mounted_root), "-flags", "+compressed", "-print", "-quit"], timeout=300).strip()
        if compressed_out:
            raise ValueError(f"HFS+ compressed file left in rootfs: {compressed_out}")

        for junk in (".Spotlight-V100", ".Trashes"):
            jp = mounted_root / junk
            if jp.exists():
                shutil.rmtree(jp)

        run_cmd(["umount", str(mounted_root)], timeout=120)
        run_cmd([host["fsck_hfs"], "-f", "-n", raw_dev], timeout=600)
    finally:
        if mounted_root.is_mount():
            subprocess.run(["umount", "-f", str(mounted_root)], capture_output=True, timeout=60)
        for dev in reversed(attached):
            subprocess.run([host["hdiutil"], "detach", "-force", dev], capture_output=True, timeout=60)
        shutil.rmtree(work, ignore_errors=True)

    if not pycache_before and (viva_tools / "__pycache__").exists():
        raise ValueError("ios-viva tools polluted with __pycache__")

    if sparse_out is not None:
        part = sparse_out.with_suffix(sparse_out.suffix + ".part")
        run_cmd([sys.executable, "-B", str(viva_tools / "viva-img2simg.py"), str(out_img), str(part)], env=py_env, timeout=3600)
        receipt["sparse_verified"] = verify_sparse_image(part)
        part.replace(sparse_out)

    return receipt


def main(argv=None):
    ap = argparse.ArgumentParser(description="Prepare local MindOne iOS 16.7.16 (20H392) HFS+ rootfs from user-supplied IPSW.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect-ipsw")
    p_ins.add_argument("--ipsw", type=Path, required=True)

    p_aud = sub.add_parser("audit-assets")
    p_aud.add_argument("--car", type=Path)
    p_aud.add_argument("--root", type=Path)
    p_aud.add_argument("--limit", type=int, default=0)

    p_chk = sub.add_parser("check-boundaries")
    p_chk.add_argument("--path", type=Path, required=True)
    p_chk.add_argument("--port-root", type=Path)

    p_bld = sub.add_parser("prepare")
    p_bld.add_argument("--ipsw", type=Path, required=True)
    p_bld.add_argument("--out-img", type=Path, required=True)
    p_bld.add_argument("--bundle", type=Path, required=True)
    p_bld.add_argument("--notice", type=Path, required=True)
    p_bld.add_argument("--size", default=DEFAULT_IMAGE_SIZE)
    p_bld.add_argument("--sparse-out", type=Path)
    p_bld.add_argument("--viva-tools", type=Path)
    p_bld.add_argument("--port-root", type=Path)
    p_bld.add_argument("--receipt", type=Path)
    p_bld.add_argument("--dry-run", action="store_true")
    p_bld.add_argument("--skip-asset-audit", action="store_true")
    p_bld.add_argument("--asset-audit-limit", type=int, default=0)

    args = ap.parse_args(argv)
    if args.cmd == "inspect-ipsw":
        print(json.dumps(inspect_ipsw(args.ipsw), indent=2, sort_keys=True))
        return 0
    if args.cmd == "audit-assets":
        if args.car is not None:
            out = audit_assets_car(args.car)
        elif args.root is not None:
            out = audit_assets_tree(args.root, limit=args.limit)
        else:
            ap.error("audit-assets requires --car or --root")
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    if args.cmd == "check-boundaries":
        target = ensure_non_committable_path(args.path)
        pub = audit_public_files_no_apple_artifacts(args.port_root) if args.port_root else None
        print(json.dumps({"allowed_local_output": str(target), "public_files_audit": pub}, indent=2, sort_keys=True))
        return 0
    if args.cmd == "prepare":
        rec = prepare_rootfs(
            args.ipsw,
            args.out_img,
            args.bundle,
            args.notice,
            size_spec=args.size,
            sparse_out=args.sparse_out,
            viva_tools_dir=args.viva_tools,
            port_root=args.port_root,
            dry_run=args.dry_run,
            run_asset_audit=not args.skip_asset_audit,
            asset_audit_limit=args.asset_audit_limit,
        )
        if args.receipt is not None:
            rec_path = ensure_non_committable_path(args.receipt)
            rec_path.parent.mkdir(parents=True, exist_ok=True)
            rec_path.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(rec, indent=2, sort_keys=True))
        return 0
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
