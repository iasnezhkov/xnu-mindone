# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys


def volume_info(path):
    existing = path
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    result = subprocess.run(
        ["diskutil", "info", "-plist", str(existing)],
        capture_output=True,
        check=True,
        timeout=15,
    )
    return plistlib.loads(result.stdout)


def validate_location(path, expected_uuid=None, expected_mount=None, allow_internal_case_sensitive=False):
    path = Path(path).expanduser()
    if not path.is_absolute():
        raise ValueError("workspace must be an absolute path")
    path = path.resolve()
    info = volume_info(path)
    mount = Path(info.get("MountPoint", "/")).resolve()
    fs_type = info.get("FilesystemType")
    if fs_type != "apfs":
        raise ValueError("workspace requires an APFS volume")
    if info.get("Internal") is not False:
        if not (allow_internal_case_sensitive and info.get("CaseSensitive") is True and mount != Path("/")):
            raise ValueError("workspace requires an external APFS volume or case-sensitive mounted APFS volume")
    if not mount.is_absolute() or mount == Path("/") or not os.path.ismount(mount):
        raise ValueError("workspace volume is not mounted")
    if path == mount or not path.is_relative_to(mount):
        raise ValueError("workspace must be a directory inside its volume")
    uuid = info.get("VolumeUUID")
    if not isinstance(uuid, str) or not uuid:
        raise ValueError("volume has no UUID")
    if expected_uuid is not None and uuid.upper() != expected_uuid.upper():
        raise ValueError("workspace volume UUID changed")
    if expected_mount is not None and mount != Path(expected_mount):
        raise ValueError("workspace mount point changed")
    return {
        "schema_version": 1,
        "path": str(path),
        "volume_uuid": uuid,
        "mount_point": str(mount),
        "allow_internal_case_sensitive": bool(allow_internal_case_sensitive),
    }


def configured_root(source_root, required=False):
    config = source_root / ".cache" / "workspace.json"
    if config.is_symlink():
        raise ValueError("invalid workspace configuration file")
    if not config.exists():
        if required:
            raise ValueError("external workspace is not configured")
        return None
    if not config.is_file():
        raise ValueError("invalid workspace configuration file")
    setting = json.loads(config.read_text())
    if not isinstance(setting, dict) or setting.get("schema_version") != 1:
        raise ValueError("unsupported workspace configuration")
    if any(not isinstance(setting.get(k), str) or not setting[k] for k in ("path", "volume_uuid", "mount_point")):
        raise ValueError("invalid workspace configuration")
    validated = validate_location(
        setting["path"],
        setting["volume_uuid"],
        setting["mount_point"],
        allow_internal_case_sensitive=bool(setting.get("allow_internal_case_sensitive", False)),
    )
    return Path(validated["path"])


def cache_root(source_root):
    external = configured_root(source_root)
    target = external / "cache" if external is not None else source_root / ".cache"
    if external is not None and target.is_symlink():
        raise ValueError("workspace cache directory cannot be a symlink")
    return target


def output_root(source_root):
    external = configured_root(source_root)
    target = external / "out" if external is not None else source_root / "out"
    if external is not None and target.is_symlink():
        raise ValueError("workspace output directory cannot be a symlink")
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["configure", "status", "require"])
    parser.add_argument("path", nargs="?")
    parser.add_argument("--allow-internal-case-sensitive", action="store_true")
    args = parser.parse_args()
    source_root = Path(__file__).resolve().parent
    if args.command == "configure":
        if args.path is None:
            parser.error("configure requires a workspace path")
        setting = validate_location(args.path, allow_internal_case_sensitive=args.allow_internal_case_sensitive)
        config = source_root / ".cache" / "workspace.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        if config.is_symlink():
            raise ValueError("workspace configuration cannot be a symlink")
        config.write_text(json.dumps(setting, indent=2) + "\n")
        print(json.dumps(setting, indent=2))
    else:
        external = configured_root(source_root, required=args.command == "require")
        print(json.dumps({
            "external_configured": external is not None,
            "external_root": str(external) if external is not None else None,
        }, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, plistlib.InvalidFileException) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
