import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import workspace


ROOT = Path(__file__).resolve().parent


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def checked_path(base, name):
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("invalid source path")
    path = base.joinpath(*relative.parts)
    if not path.resolve().is_relative_to(base.resolve()) or path.is_symlink():
        raise ValueError("source path escapes its directory")
    return path


def source_inputs(fetch=False):
    lock = read_json(ROOT / "upstream.lock.json")
    source = lock["fetch_sources"]["ios-sweet"]
    revision = source["revision"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("source revision must be immutable")
    if source["repository"] != "https://github.com/dipa-studio/ios-sweet":
        raise ValueError("unexpected source repository")
    base = workspace.cache_root(ROOT) / "ios-sweet" / revision
    result = {}
    for name, expected in source["files"].items():
        if type(expected["bytes"]) is not int or not 0 < expected["bytes"] <= 1024 * 1024 or not re.fullmatch(r"[0-9a-f]{64}", expected["sha256"]):
            raise ValueError("invalid locked source size or digest")
        path = checked_path(base, name)
        if fetch and not path.exists():
            url = "https://raw.githubusercontent.com/dipa-studio/ios-sweet/" + revision + "/" + name
            request = urllib.request.Request(url, headers={"User-Agent": "mindone-ios-preparation"})
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read(expected["bytes"] + 1)
            if len(data) != expected["bytes"] or digest(data) != expected["sha256"]:
                raise ValueError("download integrity failed: " + name)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(path.suffix + ".part")
            temporary.write_bytes(data)
            temporary.replace(path)
        if not path.is_file() or path.stat().st_size != expected["bytes"]:
            raise ValueError("cached source integrity failed: " + name)
        with path.open("rb") as cached:
            data = cached.read(expected["bytes"] + 1)
        if len(data) != expected["bytes"] or digest(data) != expected["sha256"]:
            raise ValueError("cached source integrity failed: " + name)
        result[name] = path
    return source, result


def run(command, timeout=60):
    return subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout).stdout.strip()


def inspect_init(data):
    if len(data) < 32:
        raise ValueError("truncated Mach-O header")
    magic, cpu, subtype, kind, count, size, flags, reserved = struct.unpack_from("<8I", data)
    if (magic, cpu, subtype, kind) != (0xFEEDFACF, 0x100000C, 0, 2):
        raise ValueError("expected static arm64 Mach-O executable")
    if (count, size, flags, reserved) != (5, 600, 1, 0):
        raise ValueError("unexpected static Mach-O header")
    if size > len(data) - 32 or count > size // 8:
        raise ValueError("invalid load command bounds")
    offset, entry, signature = 32, None, None
    segments, text_sections, commands = [], [], []
    for _ in range(count):
        if offset + 8 > 32 + size:
            raise ValueError("truncated load command")
        command, length = struct.unpack_from("<II", data, offset)
        commands.append(command)
        if length < 8 or length % 8 or offset + length > 32 + size:
            raise ValueError("invalid load command length")
        if command == 0x19:
            if length < 72:
                raise ValueError("truncated segment")
            name = data[offset + 8:offset + 24].rstrip(b"\0").decode("ascii")
            va, virtual_size, file_offset, file_size, maximum, initial, sections, seg_flags = struct.unpack_from("<4Q4I", data, offset + 24)
            if length != 72 + sections * 80 or file_offset + file_size > len(data):
                raise ValueError("invalid segment bounds")
            if initial & 2 and initial & 4:
                raise ValueError("writable executable segment")
            for index in range(sections):
                section = offset + 72 + index * 80
                section_name, segment_name, section_va, section_size, section_offset, alignment, relocation_offset, relocation_count, attributes, one, two, three = struct.unpack_from("<16s16s2Q8I", data, section)
                if (section_name.rstrip(b"\0"), segment_name.rstrip(b"\0")) != (b"__text", b"__TEXT") or name != "__TEXT":
                    raise ValueError("unexpected executable section")
                if (section_va, section_offset, alignment, relocation_offset, relocation_count, attributes, one, two, three) != (0x100000400, 0x400, 3, 0, 0, 0x80000400, 0, 0, 0):
                    raise ValueError("invalid executable section layout")
                if section_size < 4 or section_offset + section_size > file_size:
                    raise ValueError("executable section outside segment")
                text_sections.append((section_va, section_size))
            segments.append({"name": name, "address": va, "size": virtual_size,
                             "file_offset": file_offset, "file_size": file_size,
                             "protection": initial, "maximum": maximum,
                             "section_count": sections, "flags": seg_flags})
        elif command == 5:
            if length != 288 or struct.unpack_from("<2I", data, offset + 8) != (6, 68):
                raise ValueError("invalid arm64 thread state")
            entry = struct.unpack_from("<Q", data, offset + 16 + 32 * 8)[0]
        elif command == 0x1D:
            if length != 16:
                raise ValueError("invalid signature command")
            signature = struct.unpack_from("<2I", data, offset + 8)
        else:
            raise ValueError("unexpected dynamic or unsupported load command")
        offset += length
    if offset != 32 + size or commands != [0x19, 0x19, 0x19, 5, 0x1D] or [s["name"] for s in segments] != ["__PAGEZERO", "__TEXT", "__LINKEDIT"]:
        raise ValueError("unexpected static image layout")
    expected_segments = [(0, 0x100000000, 0, 0, 0, 0),
                         (0x100000000, 0x4000, 0, 5, 5, 1),
                         (0x100004000, 0x4000, 0x4000, 1, 1, 0)]
    for segment, expected in zip(segments, expected_segments):
        actual = tuple(segment[key] for key in ["address", "size", "file_offset", "protection", "maximum", "section_count"])
        if actual != expected or segment["flags"]:
            raise ValueError("invalid canonical segment layout")
    text = segments[1]
    if len(text_sections) != 1 or text["file_size"] != 0x4000 or segments[0]["file_size"] != 0:
        raise ValueError("invalid executable text layout")
    section_va, section_size = text_sections[0]
    if entry is None or entry % 4 or not section_va <= entry <= section_va + section_size - 4:
        raise ValueError("entry outside executable bytes")
    if signature is None:
        raise ValueError("missing code signature")
    sig_offset, sig_size = signature
    if sig_offset + sig_size != len(data) or sig_offset != text["file_size"]:
        raise ValueError("invalid signature bounds")
    if segments[2]["file_size"] != sig_size or sig_size > segments[2]["size"]:
        raise ValueError("invalid signature segment mapping")
    sig = data[sig_offset:]
    if len(sig) < 20 or struct.unpack_from(">3I", sig) != (0xFADE0CC0, sig_size, 1):
        raise ValueError("invalid signature superblob")
    slot, cd_offset = struct.unpack_from(">2I", sig, 12)
    if slot != 0 or cd_offset != 20 or len(sig) < cd_offset + 88:
        raise ValueError("invalid CodeDirectory index")
    cd = sig[cd_offset:]
    cd_magic, cd_size, version, cd_flags, hash_offset, ident_offset, special, slots, limit = struct.unpack_from(">9I", cd)
    hash_size, hash_type, unused, page_shift = struct.unpack_from("4B", cd, 36)
    if (cd_magic, cd_size, version, cd_flags, special, limit, hash_size, hash_type, page_shift) != (0xFADE0C02, len(cd), 0x20400, 2, 0, sig_offset, 32, 2, 12):
        raise ValueError("unexpected CodeDirectory fields")
    if ident_offset < 88 or hash_offset <= ident_offset or hash_offset + slots * 32 != len(cd):
        raise ValueError("invalid CodeDirectory hash bounds")
    if cd[ident_offset:hash_offset] != b"org.sweet.init\0":
        raise ValueError("unexpected upstream init identifier")
    page = 1 << page_shift
    hashes = b"".join(hashlib.sha256(data[start:min(start + page, limit)]).digest()
                      for start in range(0, limit, page))
    if slots != (limit + page - 1) // page or cd[hash_offset:] != hashes:
        raise ValueError("code signature page hash mismatch")
    return {"architecture": "arm64", "entry": hex(entry), "static": True,
            "signature": "ad-hoc-sha256", "code_pages_verified": slots,
            "sha256": digest(data), "bytes": len(data)}


def build_init():
    lock_before = (ROOT / "upstream.lock.json").read_bytes()
    recipe_before = Path(__file__).read_bytes()
    source, inputs = source_inputs()
    if platform.system() != "Darwin" or not shutil.which("xcrun"):
        raise ValueError("build-init requires macOS with Xcode command-line tools")
    output_root = workspace.output_root(ROOT)
    output_root.mkdir(parents=True, exist_ok=True)
    output = output_root / "ram-init"
    compiler = run(["xcrun", "--find", "clang"])
    compiler_version = run([compiler, "--version"]).splitlines()[0]
    with tempfile.TemporaryDirectory(prefix="ram-init-", dir=output_root) as temporary:
        stage = Path(temporary)
        obj, image = stage / "init.o", stage / "init.macho"
        command = [compiler, "-target", "arm64-apple-ios16.0", "-c",
                   str(inputs["tools/sweet-init.S"]), "-o", str(obj)]
        run(command)
        run([sys.executable, str(inputs["tools/mkinit.py"]), str(obj), str(image)])
        result = inspect_init(image.read_bytes())
        source_inputs()
        if lock_before != (ROOT / "upstream.lock.json").read_bytes() or recipe_before != Path(__file__).read_bytes():
            raise ValueError("build inputs changed during compilation")
        receipt = {"schema_version": 1, "stage": "host-built-upstream-ram-init",
                   "hardware_tested": False, "boot_image": False,
                   "source_revision": source["revision"], "source_files": source["files"],
                   "compiler": compiler_version, "python": platform.python_version(),
                   "target": "arm64-apple-ios16.0", "lock_sha256": digest(lock_before),
                   "recipe_sha256": digest(recipe_before),
                   "object_sha256": digest(obj.read_bytes()), "image": result}
        output.mkdir(exist_ok=True)
        (output / "receipt.json").unlink(missing_ok=True)
        obj.replace(output / "init.o")
        image.replace(output / "init.macho")
        (output / "LICENSE.ios-sweet").write_bytes(inputs["LICENSE"].read_bytes())
        write_json(output / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))


def public_inputs():
    allowlist = read_json(ROOT / "public-files.json")["files"]
    if len(allowlist) != len(set(allowlist)):
        raise ValueError("duplicate publication path")
    excluded = {".cache", "out", "__pycache__", ".git", ".DS_Store"}
    actual = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
              if not any(part in excluded for part in p.relative_to(ROOT).parts)
              and (p.is_file() or p.is_symlink())}
    if actual != set(allowlist):
        raise ValueError("publication file set differs: " + str(sorted(actual ^ set(allowlist))))
    patterns = [r"/(?:Users|Volumes|home)/[^\s/'\"]+", r"[A-Za-z]:\\Users\\",
                r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"gh[pousr]_[A-Za-z0-9]{20,}",
                r"github_pat_[A-Za-z0-9_]{20,}",
                r"https?://[^/\s]+:[^/\s]+@", r"[\u0400-\u04ff]"]
    result = {}
    for name in sorted(allowlist):
        path = checked_path(ROOT, name)
        if path.suffix.lower() in {".ipsw", ".dmg", ".img", ".dtb", ".adt", ".ko", ".so", ".a", ".dylib", ".bin", ".macho", ".zip"}:
            raise ValueError("artifact path is not publishable source: " + name)
        if not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError("unexpected publication input: " + name)
        data = path.read_bytes()
        text = data.decode("utf-8")
        if b"\0" in data or any(re.search(pattern, text) for pattern in patterns):
            raise ValueError("publication content rejected: " + name)
        result[name] = data
    return result


def export_sources():
    files = public_inputs()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, data in files.items():
            item = tarfile.TarInfo("ios-mindone/" + name)
            item.size = len(data)
            item.mode = 0o644
            archive.addfile(item, io.BytesIO(data))
    output = workspace.output_root(ROOT) / "public"
    output.mkdir(parents=True, exist_ok=True)
    artifact = output / "ios-mindone-source.tar.gz"
    with artifact.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
            compressed.write(buffer.getvalue())
    receipt = {"schema_version": 1, "archive_sha256": digest(artifact.read_bytes()),
               "files": {name: digest(data) for name, data in files.items()},
               "includes_upstream_sources": False, "includes_build_outputs": False}
    write_json(output / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))


def doctor():
    result = {"host": platform.system(), "architecture": platform.machine(),
              "python": platform.python_version(), "device_required": False,
              "xnu_build_ready": False,
              "xnu_blockers": ["pinned legacy IIG/SDK/KDK environment not prepared",
                               "MindOne boot memory map and handoff not verified",
                               "XNU platform integration and per-file license audit pending"]}
    if shutil.which("xcodebuild"):
        result["xcode"] = run(["xcodebuild", "-version"])
    result["ram_init_build_ready"] = platform.system() == "Darwin" and bool(shutil.which("xcrun"))
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["doctor", "fetch", "build-init", "verify-init", "public-check", "export"])
    parser.add_argument("path", nargs="?")
    args = parser.parse_args()
    if args.command == "doctor":
        doctor()
    elif args.command == "fetch":
        source, inputs = source_inputs(fetch=True)
        print(json.dumps({"revision": source["revision"], "files_verified": sorted(inputs)}, indent=2))
    elif args.command == "build-init":
        build_init()
    elif args.command == "verify-init":
        if args.path is None:
            parser.error("verify-init requires a Mach-O path")
        print(json.dumps(inspect_init(Path(args.path).read_bytes()), indent=2))
    elif args.command == "public-check":
        print(json.dumps({"files_verified": sorted(public_inputs())}, indent=2))
    elif args.command == "export":
        export_sources()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
