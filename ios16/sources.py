import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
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
    repository = spec["repository"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or not re.fullmatch(r"https://github.com/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid immutable source reference")
    expected_url = repository.replace("https://github.com/", "https://codeload.github.com/") + "/tar.gz/" + revision
    if spec["archive_url"] != expected_url or type(spec["archive_bytes"]) is not int or not 0 < spec["archive_bytes"] <= 200 * 1024 * 1024 or not re.fullmatch(r"[0-9a-f]{64}", spec["archive_sha256"]):
        raise ValueError("invalid locked archive")
    return spec


def archive_path(name, spec):
    return workspace.cache_root(prepare.ROOT) / "archives" / (name + "-" + spec["revision"] + ".tar.gz")


def checked_archive(name, fetch=False):
    spec = archive_spec(name)
    path = archive_path(name, spec)
    if fetch and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(spec["archive_url"], headers={"User-Agent": "mindone-ios-source-preparation"})
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stage:
            temporary = Path(stage.name)
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    total = 0
                    while data := response.read(1024 * 1024):
                        total += len(data)
                        if total > spec["archive_bytes"]:
                            raise ValueError("source archive exceeds locked size")
                        stage.write(data)
                stage.flush()
                if total != spec["archive_bytes"] or prepare.digest(temporary.read_bytes()) != spec["archive_sha256"]:
                    raise ValueError("download archive integrity failed")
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
        if not members or len(members) > 60000 or sum(member.size for member in members) > 1024 * 1024 * 1024:
            raise ValueError("source archive resource limit exceeded")
        roots = set()
        seen = set()
        for member in members:
            relative = PurePosixPath(member.name)
            if relative.is_absolute() or ".." in relative.parts or not relative.parts or relative.as_posix() != member.name or member.name in seen:
                raise ValueError("invalid or duplicate archive path")
            seen.add(member.name)
            roots.add(relative.parts[0])
            if not (member.isfile() or member.isdir() or member.issym()):
                raise ValueError("unsupported archive member")
        if len(roots) != 1:
            raise ValueError("source archive must have one root")
        root_name = next(iter(roots))
        expected_root = spec["repository"].rsplit("/", 1)[1] + "-" + spec["revision"]
        if root_name != expected_root:
            raise ValueError("unexpected source archive root")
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
                    raise ValueError("source symlink mismatch")
            elif member.isdir():
                if not disk.is_dir() or disk.is_symlink():
                    raise ValueError("source directory mismatch")
            else:
                if disk.is_symlink() or not disk.is_file() or disk.stat().st_size != member.size:
                    raise ValueError("source file size or type mismatch")
                with disk.open("rb") as actual:
                    actual_hash = hashlib.file_digest(actual, "sha256").digest()
                expected = archive.extractfile(member)
                if expected is None or actual_hash != hashlib.file_digest(expected, "sha256").digest():
                    raise ValueError("source file content mismatch: " + member.name)
                files += 1
    checked_archive(name)
    return root, {"revision": spec["revision"], "archive_sha256": spec["archive_sha256"], "files_verified": files}


def probe_iig(executable=None, deployment_target=None):
    if deployment_target is not None and not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", deployment_target):
        raise ValueError("invalid deployment target")
    lock_before = (prepare.ROOT / "upstream.lock.json").read_bytes()
    recipe_before = Path(__file__).read_bytes()
    root, source_receipt = source_root("xnu")
    sdk = prepare.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"])
    tool = Path(executable or prepare.run(["xcrun", "--find", "iig"])).resolve()
    tool_hash = prepare.digest(tool.read_bytes())
    output_root = workspace.output_root(prepare.ROOT) / "iig-probe"
    output_root.mkdir(parents=True, exist_ok=True)
    output = output_root / (deployment_target or "default")
    with tempfile.TemporaryDirectory(prefix="generation-", dir=output_root) as temporary:
        stage = Path(temporary)
        return run_iig_probe(root, source_receipt, sdk, tool, tool_hash, stage, output,
                             lock_before, recipe_before, deployment_target)


def run_iig_probe(root, source_receipt, sdk, tool, tool_hash, stage, output,
                  lock_before, recipe_before, deployment_target):
    command = [str(tool), "--def", str(root / "iokit/DriverKit/OSObject.iig"),
               "--header", str(stage / "OSObject.h"), "--impl", str(stage / "OSObject.iig.cpp"),
               "--framework-name", "DriverKit", "--", "-I" + str(root / "iokit"),
               "-isysroot", sdk, "-x", "c++", "-std=gnu++1z", "-D__IIG=1",
               "-DDRIVERKIT_PRIVATE=1", "-DPRIVATE_WIFI_ONLY=1"]
    if deployment_target:
        command[1:1] = ["--deployment-target", deployment_target]
    completed = subprocess.run(command, text=True, capture_output=True, timeout=60)
    (stage / "generator.txt").write_text(completed.stdout + completed.stderr)
    receipt = {"stage": "xnu-iig-source-compatibility-probe", "source": source_receipt,
               "generator_exit": completed.returncode, "iig_sha256": tool_hash,
               "iorpc_field_compatible": False, "full_kernel_built": False, "hardware_tested": False,
               "command": command, "sdk": sdk, "deployment_target": deployment_target,
               "recipe_sha256": prepare.digest(recipe_before), "lock_sha256": prepare.digest(lock_before)}
    if completed.returncode == 0:
        if not (stage / "OSObject.h").is_file() or not (stage / "OSObject.h").stat().st_size:
            raise ValueError("generator produced no fresh header")
        generated = (stage / "OSObject.iig.cpp").read_text()
        if "OSObject::Dispatch" not in generated:
            raise ValueError("generator produced no expected dispatch implementation")
        header = (root / "iokit/DriverKit/IORPC.h").read_text()
        match = re.search(r"struct IORPC\s*\{(.*?)\};", header, re.S)
        if match is None:
            raise ValueError("target IORPC declaration not found")
        target_has_field = bool(re.search(r"\bkernelContent\b", match.group(1)))
        uses = len(re.findall(r"(?:\brpc\s*\.|\.\s*)kernelContent\b", generated))
        receipt.update({"target_has_kernelContent": target_has_field,
                        "generated_kernelContent_uses": uses,
                        "generated_sha256": prepare.digest(generated.encode()),
                        "iorpc_field_compatible": not uses or target_has_field})
    _, after = source_root("xnu")
    if after != source_receipt or lock_before != (prepare.ROOT / "upstream.lock.json").read_bytes() or recipe_before != Path(__file__).read_bytes() or tool_hash != prepare.digest(tool.read_bytes()):
        raise ValueError("probe inputs changed during generation")
    output.mkdir(parents=True, exist_ok=True)
    (output / "receipt.json").unlink(missing_ok=True)
    for path in stage.iterdir():
        path.replace(output / path.name)
    prepare.write_json(output / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["iorpc_field_compatible"] else 2


def build_core():
    paths = ["native/bootcore.c", "native/bootcore.h", "native/test_bootcore.c",
             "native/abi_probe.c", "sources.py", "prepare.py", "workspace.py", "upstream.lock.json"]
    before = {name: prepare.digest((prepare.ROOT / name).read_bytes()) for name in paths}
    root, source_receipt = source_root("xnu")
    compiler = Path(prepare.run(["xcrun", "--find", "clang"]))
    compiler_hash = prepare.digest(compiler.read_bytes())
    sdk = prepare.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"])
    output_root = workspace.output_root(prepare.ROOT)
    output_root.mkdir(exist_ok=True)
    output = output_root / "bootcore"
    with tempfile.TemporaryDirectory(prefix="bootcore-", dir=output_root) as temporary:
        stage = Path(temporary)
        native = prepare.ROOT / "native"
        commands = [
            [str(compiler), "-isysroot", sdk, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
             "-fsanitize=address,undefined", str(native / "bootcore.c"), str(native / "test_bootcore.c"), "-o", str(stage / "host-test")],
            [str(stage / "host-test")],
            [str(compiler), "-target", "aarch64-none-elf", "-std=c11", "-O2", "-ffreestanding",
             "-fno-builtin", "-fno-stack-protector", "-Wall", "-Wextra", "-Werror", "-c",
             str(native / "bootcore.c"), "-o", str(stage / "bootcore.arm64.o")],
            [str(compiler), "-target", "arm64-apple-macos13.5", "-isysroot", sdk, "-std=c11",
             "-ffreestanding", "-Wall", "-Wextra", "-Werror", "-I" + str(root / "pexpert"),
             "-c", str(native / "abi_probe.c"), "-o", str(stage / "abi.arm64.o")],
            ["xcrun", "nm", "-u", str(stage / "bootcore.arm64.o")]
        ]
        results = []
        for index, command in enumerate(commands):
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
            (stage / ("step-" + str(index) + ".txt")).write_text(result.stdout + result.stderr)
            if result.returncode:
                raise ValueError("native check failed: " + result.stdout + result.stderr)
            results.append(result.stdout)
        if "PASS: synthetic headless handoff" not in results[1] or results[4].strip():
            raise ValueError("native proof failed or ARM64 core has runtime imports")
        elf = (stage / "bootcore.arm64.o").read_bytes()
        if elf[:6] != b"\x7fELF\x02\x01" or int.from_bytes(elf[18:20], "little") != 183:
            raise ValueError("expected little-endian AArch64 ELF object")
        _, after_source = source_root("xnu")
        after = {name: prepare.digest((prepare.ROOT / name).read_bytes()) for name in paths}
        if before != after or source_receipt != after_source or compiler_hash != prepare.digest(compiler.read_bytes()):
            raise ValueError("native build inputs changed")
        receipt = {"stage": "synthetic-headless-boot-argument-handoff", "source": source_receipt,
                   "inputs": before, "compiler_sha256": compiler_hash, "sdk": sdk,
                   "compiler": prepare.run([str(compiler), "--version"]).splitlines()[0],
                   "commands": commands, "host_test": results[1].strip(),
                   "arm64_runtime_imports": False, "official_arm64_boot_args_abi": True,
                   "entry_instruction_executed": False, "adt_content_validated": False,
                   "hardware_tested": False, "xnu_kernel_built": False,
                   "outputs": {name: prepare.digest((stage / name).read_bytes())
                               for name in ["host-test", "bootcore.arm64.o", "abi.arm64.o"]}}
        output.mkdir(exist_ok=True)
        (output / "receipt.json").unlink(missing_ok=True)
        for path in stage.iterdir():
            if path.is_file():
                path.replace(output / path.name)
        prepare.write_json(output / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))
    return 0


def main():
    if sys.version_info < (3, 12):
        raise ValueError("source preparation requires Python 3.12 or newer")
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
        root, receipt = source_root(name, fetch=args.command == "fetch")
        result[name] = receipt
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
