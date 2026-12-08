# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

import prepare
import workspace


def archive_spec(name):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("invalid source component name")
    spec = prepare.read_json(prepare.ROOT / "upstream.lock.json")["source_archives"][name]
    revision = spec["revision"]
    repo = spec["repo"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("invalid immutable source reference")
    expected_url = f"https://codeload.github.com/{repo}/tar.gz/{revision}"
    if (
        spec["url"] != expected_url
        or type(spec["archive_bytes"]) is not int
        or not 0 < spec["archive_bytes"] <= 200 * 1024 * 1024
        or not re.fullmatch(r"[0-9a-f]{64}", spec["archive_sha256"])
    ):
        raise ValueError("invalid locked archive: " + name)
    return spec


def archive_path(name, spec):
    return workspace.cache_root(prepare.ROOT) / "archives" / f"{name}-{spec['revision']}.tar.gz"


def shared_ios_archive_candidate(name, spec):
    for sibling in ("ios16", "ios-mindone"):
        cand = prepare.ROOT.parent / sibling / ".cache/archives" / f"{name}-{spec['revision']}.tar.gz"
        if cand.is_file() and not cand.is_symlink() and cand.stat().st_size == spec["archive_bytes"]:
            with cand.open("rb") as fh:
                if hashlib.file_digest(fh, "sha256").hexdigest() == spec["archive_sha256"]:
                    return cand
    return None


def checked_archive(name, fetch=False):
    spec = archive_spec(name)
    path = archive_path(name, spec)
    if fetch and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        shared = shared_ios_archive_candidate(name, spec)
        if shared is not None:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stage:
                temporary = Path(stage.name)
                try:
                    with shared.open("rb") as src_fh:
                        shutil.copyfileobj(src_fh, stage, 1024 * 1024)
                    stage.flush()
                    if prepare.digest(temporary.read_bytes()) != spec["archive_sha256"]:
                        raise ValueError("shared archive integrity failed: " + name)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
        else:
            request = urllib.request.Request(spec["url"], headers={"User-Agent": "mindone-ipados18-source-prep"})
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stage:
                temporary = Path(stage.name)
                try:
                    with urllib.request.urlopen(request, timeout=90) as response:
                        total = 0
                        while data := response.read(1024 * 1024):
                            total += len(data)
                            if total > spec["archive_bytes"]:
                                raise ValueError("source archive exceeds locked size: " + name)
                            stage.write(data)
                    stage.flush()
                    if total != spec["archive_bytes"] or prepare.digest(temporary.read_bytes()) != spec["archive_sha256"]:
                        raise ValueError("download archive integrity failed: " + name)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
    if path.is_symlink() or not path.is_file() or path.stat().st_size != spec["archive_bytes"]:
        raise ValueError("source archive size or type mismatch: " + name)
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != spec["archive_sha256"]:
            raise ValueError("source archive digest mismatch: " + name)
    return spec, path


def source_root(name, fetch=False):
    spec, path = checked_archive(name, fetch)
    target = workspace.cache_root(prepare.ROOT) / "sources" / name / spec["revision"]
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
        if not members or len(members) > 80000 or sum(m.size for m in members) > 1024 * 1024 * 1024:
            raise ValueError("source archive resource limit exceeded: " + name)
        roots = set()
        seen = set()
        for member in members:
            rel = PurePosixPath(member.name)
            if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.as_posix() != member.name or member.name in seen:
                raise ValueError("invalid or duplicate archive path: " + member.name)
            seen.add(member.name)
            roots.add(rel.parts[0])
            if not (member.isfile() or member.isdir() or member.issym()):
                raise ValueError("unsupported archive member: " + member.name)
        if len(roots) != 1:
            raise ValueError("source archive must have one root: " + name)
        root_name = next(iter(roots))
        expected_root = spec["repo"].rsplit("/", 1)[1] + "-" + spec["revision"]
        if root_name != expected_root:
            raise ValueError(f"unexpected archive root for {name}: {root_name} != {expected_root}")
        root = target / root_name
        if fetch and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=name + "-", dir=target.parent) as temporary:
                stage = Path(temporary)
                archive.extractall(stage, filter="data")
                stage.rename(target)
        if not root.is_dir() or root.is_symlink():
            raise ValueError("source tree missing: " + name)
        entries = {p.relative_to(target).as_posix() for p in root.rglob("*")}
        entries.add(root_name)
        if entries != seen:
            raise ValueError("source tree file set mismatch: " + name)
        files = 0
        for member in members:
            disk = target / member.name
            if member.issym():
                if not disk.is_symlink() or disk.readlink().as_posix() != member.linkname or not disk.resolve().is_relative_to(root.resolve()):
                    raise ValueError("source symlink mismatch: " + member.name)
            elif member.isdir():
                if not disk.is_dir() or disk.is_symlink():
                    raise ValueError("source directory mismatch: " + member.name)
            else:
                if disk.is_symlink() or not disk.is_file() or disk.stat().st_size != member.size:
                    raise ValueError("source file size or type mismatch: " + member.name)
                with disk.open("rb") as actual:
                    actual_hash = hashlib.file_digest(actual, "sha256").digest()
                expected = archive.extractfile(member)
                if expected is None or actual_hash != hashlib.file_digest(expected, "sha256").digest():
                    raise ValueError("source file content mismatch: " + member.name)
                files += 1
    return root, {"revision": spec["revision"], "archive_sha256": spec["archive_sha256"], "files_verified": files}


def probe_iig(executable=None, deployment_target=None):
    root, source_receipt = source_root("xnu")
    sdk = prepare.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"])
    tool = Path(executable or prepare.run(["xcrun", "--find", "iig"])).resolve()
    tool_hash = prepare.digest(tool.read_bytes())
    output_root = workspace.output_root(prepare.ROOT) / "iig-probe"
    output_root.mkdir(parents=True, exist_ok=True)
    output = output_root / (deployment_target or "default")
    with tempfile.TemporaryDirectory(prefix="generation-", dir=output_root) as temporary:
        stage = Path(temporary)
        command = [
            str(tool), "--def", str(root / "iokit/DriverKit/OSObject.iig"),
            "--header", str(stage / "OSObject.h"), "--impl", str(stage / "OSObject.iig.cpp"),
            "--framework-name", "DriverKit", "--", "-I" + str(root / "iokit"),
            "-isysroot", sdk, "-x", "c++", "-std=gnu++1z", "-D__IIG=1",
            "-DDRIVERKIT_PRIVATE=1", "-DPRIVATE_WIFI_ONLY=1",
        ]
        if deployment_target:
            command[1:1] = ["--deployment-target", deployment_target]
        completed = subprocess.run(command, text=True, capture_output=True, timeout=60)
        (stage / "generator.txt").write_text(completed.stdout + completed.stderr)
        receipt = {
            "stage": "xnu-11417-iig-probe",
            "source": source_receipt,
            "generator_exit": completed.returncode,
            "iig_sha256": tool_hash,
            "iorpc_field_compatible": False,
            "sdk": sdk,
            "deployment_target": deployment_target,
        }
        if completed.returncode == 0:
            generated = (stage / "OSObject.iig.cpp").read_text()
            header = (root / "iokit/DriverKit/IORPC.h").read_text()
            match = re.search(r"struct IORPC\s*\{(.*?)\};", header, re.S)
            if match is None:
                raise ValueError("target IORPC declaration not found")
            target_has_field = bool(re.search(r"\bkernelContent\b", match.group(1)))
            uses = len(re.findall(r"(?:\brpc\s*\.|\.\s*)kernelContent\b", generated))
            receipt.update({
                "target_has_kernelContent": target_has_field,
                "generated_kernelContent_uses": uses,
                "iorpc_field_compatible": (not uses) or target_has_field,
            })
        output.mkdir(parents=True, exist_ok=True)
        for path in stage.iterdir():
            path.replace(output / path.name)
        prepare.write_json(output / "receipt.json", receipt)
        print(json.dumps(receipt, indent=2))
        return 0 if receipt["iorpc_field_compatible"] else 2


def build_core():
    root, source_receipt = source_root("xnu")
    compiler = Path(prepare.run(["xcrun", "--find", "clang"]))
    sdk = prepare.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"])
    output_root = workspace.output_root(prepare.ROOT)
    output_root.mkdir(parents=True, exist_ok=True)
    output = output_root / "bootcore"
    with tempfile.TemporaryDirectory(prefix="bootcore-", dir=output_root) as temporary:
        stage = Path(temporary)
        native = prepare.ROOT / "native"
        commands = [
            [str(compiler), "-isysroot", sdk, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
             "-fsanitize=address,undefined", str(native / "bootcore.c"), str(native / "test_bootcore.c"),
             "-o", str(stage / "host-test")],
            [str(stage / "host-test")],
            [str(compiler), "-target", "aarch64-none-elf", "-std=c11", "-O2", "-ffreestanding",
             "-fno-builtin", "-fno-stack-protector", "-Wall", "-Wextra", "-Werror", "-c",
             str(native / "bootcore.c"), "-o", str(stage / "bootcore.arm64.o")],
            [str(compiler), "-target", "arm64-apple-macos15.6", "-isysroot", sdk, "-std=c11",
             "-ffreestanding", "-Wall", "-Wextra", "-Werror", "-I" + str(root / "pexpert"),
             "-c", str(native / "abi_probe.c"), "-o", str(stage / "abi.arm64.o")],
            ["xcrun", "nm", "-u", str(stage / "bootcore.arm64.o")],
        ]
        results = []
        for idx, cmd in enumerate(commands):
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            (stage / f"step-{idx}.txt").write_text(res.stdout + res.stderr)
            if res.returncode != 0:
                raise ValueError(f"native check step {idx} failed:\n{res.stdout}{res.stderr}")
            results.append(res.stdout)
        if "PASS: 1152-byte 11417 boot_args handoff" not in results[1] or results[4].strip():
            raise ValueError("native proof failed or ARM64 core has runtime imports")
        receipt = {
            "stage": "xnu-11417-boot-args-abi-proof",
            "source": source_receipt,
            "boot_args_bytes": 1152,
            "boot_line_length": 1024,
            "host_test": results[1].strip(),
            "arm64_runtime_imports": False,
            "official_11417_boot_args_abi": True,
        }
        output.mkdir(exist_ok=True)
        for path in stage.iterdir():
            if path.is_file():
                path.replace(output / path.name)
        prepare.write_json(output / "receipt.json", receipt)
        print(json.dumps(receipt, indent=2))
        return 0


def main():
    if sys.version_info < (3, 12):
        raise ValueError("Python 3.12+ required")
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["fetch", "verify", "probe-iig", "build-core"])
    parser.add_argument("--iig")
    parser.add_argument("--deployment-target")
    args = parser.parse_args()
    if args.command == "probe-iig":
        return probe_iig(args.iig, args.deployment_target)
    if args.command == "build-core":
        return build_core()
    result = {}
    for name in prepare.read_json(prepare.ROOT / "upstream.lock.json")["source_archives"]:
        _, receipt = source_root(name, fetch=args.command == "fetch")
        result[name] = receipt
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
