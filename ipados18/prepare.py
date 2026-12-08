# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile

import workspace

ROOT = Path(__file__).resolve().parent


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run(command, timeout=60):
    return subprocess.run(
        command,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    ).stdout.strip()


def inspect_macho_arm64(data):
    if len(data) < 32:
        raise ValueError("truncated Mach-O header")
    magic, cpu, subtype, kind, ncmds, sizeofcmds, flags, _ = struct.unpack_from("<8I", data, 0)
    if magic != 0xFEEDFACF or cpu != 0x0100000C:
        raise ValueError(f"expected 64-bit arm64 Mach-O, got magic={hex(magic)} cpu={hex(cpu)}")
    if (subtype & 0xFFFFFF) != 0:
        raise ValueError(f"expected plain arm64 cpusubtype=0, got {hex(subtype)}")
    return {
        "magic": hex(magic),
        "cpu": hex(cpu),
        "cpusubtype": subtype & 0xFFFFFF,
        "filetype": kind,
        "ncmds": ncmds,
        "sizeofcmds": sizeofcmds,
        "flags": hex(flags),
    }


def build_init():
    import sources
    sweet_root, sweet_rec = sources.source_root("ios-sweet")
    init_s = sweet_root / "tools/sweet-init.S"
    pack_py = sweet_root / "tools/mkinit.py"
    if not init_s.is_file() or not pack_py.is_file():
        raise ValueError("ios-sweet tools/sweet-init.S or tools/mkinit.py missing")
    clang = run(["xcrun", "--find", "clang"])
    sdk = run(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"])
    out_dir = workspace.output_root(ROOT) / "ram-init"
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="init18-", dir=out_dir) as tmp:
        stage = Path(tmp)
        obj = stage / "init.o"
        macho = stage / "init.macho"
        subprocess.run(
            [clang, "-target", "arm64-apple-ios18.0", "-isysroot", sdk, "-c", str(init_s), "-o", str(obj)],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        env = dict(__import__("os").environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        subprocess.run(
            [sys.executable, str(pack_py), str(obj), str(macho)],
            check=True,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        raw = macho.read_bytes()
        info = inspect_macho_arm64(raw)
        dest = out_dir / "init.macho"
        macho.replace(dest)
        receipt = {
            "schema_version": 1,
            "stage": "ipados18-ram-init",
            "ios_sweet": sweet_rec,
            "compiler": run([clang, "--version"]).splitlines()[0],
            "sdk": sdk,
            "bytes": len(raw),
            "sha256": digest(raw),
            "macho": info,
        }
        write_json(out_dir / "receipt.json", receipt)
        print(json.dumps(receipt, indent=2))
        return 0


def public_check():
    manifest = read_json(ROOT / "public-files.json")
    listed = manifest["files"]
    if len(listed) != len(set(listed)) or listed != sorted(listed):
        raise ValueError("public-files.json must be sorted and unique")
    forbidden_ext = {".ipsw", ".dmg", ".aea", ".img", ".simg", ".dylib", ".bin", ".o", ".a", ".macho"}
    actual = set()
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT).as_posix()
        top = PurePosixPath(rel).parts[0]
        if top in (".cache", "out", "__pycache__") or path.name == ".DS_Store" or "__pycache__" in PurePosixPath(rel).parts:
            continue
        if path.is_symlink():
            raise ValueError(f"symlink not allowed in tracked tree: {rel}")
        if path.is_file():
            actual.add(rel)
    expected = set(listed)
    if actual != expected:
        extra = sorted(actual - expected)
        missing = sorted(expected - actual)
        raise ValueError(f"public-files.json mismatch: extra={extra} missing={missing}")
    for rel in listed:
        p = ROOT / rel
        if p.suffix.lower() in forbidden_ext:
            raise ValueError(f"forbidden binary artifact in public-files.json: {rel}")
        raw = p.read_bytes()
        if b"\x00" in raw:
            raise ValueError(f"binary NUL byte in tracked file: {rel}")
        text = raw.decode("utf-8")
        if re.search(r"/Users/[A-Za-z0-9._-]+/", text):
            raise ValueError(f"personal host path leaked in {rel}")
    print(json.dumps({"files_verified": listed, "count": len(listed)}, indent=2))
    return 0


def doctor():
    llvm_nm = shutil.which("llvm-nm")
    if not llvm_nm:
        brew_llvm = Path("/opt/homebrew/opt/llvm/bin/llvm-nm")
        if brew_llvm.is_file():
            llvm_nm = str(brew_llvm)
    info = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "xcode": run(["xcodebuild", "-version"]),
        "clang": run(["xcrun", "--find", "clang"]),
        "qemu": shutil.which("qemu-system-aarch64"),
        "ipsw": shutil.which("ipsw"),
        "llvm_nm": llvm_nm,
    }
    print(json.dumps(info, indent=2))
    return 0


def main():
    if sys.version_info < (3, 12):
        raise ValueError("Python 3.12+ required")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("build-init")
    p_ver = sub.add_parser("verify-init")
    p_ver.add_argument("path")
    sub.add_parser("public-check")
    args = parser.parse_args()
    if args.command == "doctor":
        return doctor()
    if args.command == "build-init":
        return build_init()
    if args.command == "verify-init":
        data = Path(args.path).read_bytes()
        print(json.dumps(inspect_macho_arm64(data), indent=2))
        return 0
    return public_check()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
