# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys

import prepare
import sources
import workspace

BEARSSL_SHA = "7bea48e5e850ab4cafbe68d3765cdaba13a86d6f"
BEARSSL_URLS = [
    "https://www.bearssl.org/git/BearSSL",
    "https://github.com/edmaren/BearSSL",
    "https://github.com/mitchcapper/BearSSL",
]
RC_DARWIN_KERNEL_VERSION = "24.6.0"
TIGHTBEAMC = "tightbeamc-not-supported"
BOOTSTRAP_CMDS_VER = "bootstrap_cmds-138"
DEFAULT_BUILD_DATE = "Wed Aug 20 00:00:00 UTC 2025"


def run_logged(command, cwd, env, log_path, timeout=3600):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log_file:
        log_file.write("$ " + " ".join(str(part) for part in command) + "\n")
        log_file.flush()
        result = subprocess.run(
            command,
            cwd=str(cwd),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
    if result.returncode != 0:
        tail = "\n".join(log_path.read_text(errors="replace").splitlines()[-80:])
        raise ValueError(f"command failed ({result.returncode}): {log_path.name}\n{tail}")


def capture_env(command, env, cwd=None, timeout=60):
    result = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        raise ValueError(f"command failed ({result.returncode}): {command}: {result.stderr.strip()}")
    return result.stdout.strip()


def resolve_developer_dir(explicit):
    if explicit:
        dev = Path(explicit).expanduser().resolve()
    elif os.environ.get("DEVELOPER_DIR"):
        dev = Path(os.environ["DEVELOPER_DIR"]).expanduser().resolve()
    else:
        dev = Path(prepare.run(["xcode-select", "-p"])).resolve()
    if not dev.is_dir():
        raise ValueError(f"DEVELOPER_DIR not found: {dev}")
    return dev


def toolchain_env(developer_dir):
    toolchain_bin = developer_dir / "Toolchains/XcodeDefault.xctoolchain/usr/bin"
    xcode_usr_bin = developer_dir / "usr/bin"
    base_path = [str(toolchain_bin), str(xcode_usr_bin), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    for extra in ("/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/local/sbin"):
        if Path(extra).is_dir():
            base_path.append(extra)
    env = dict(os.environ)
    env["DEVELOPER_DIR"] = str(developer_dir)
    env["PATH"] = ":".join(base_path)
    for var in ("CC", "CXX", "LD", "AR", "RANLIB", "STRIP", "LIBTOOL", "SDKROOT", "MAKEFLAGS"):
        env.pop(var, None)
    env["CC"] = capture_env(["xcrun", "-find", "clang"], env)
    env["CXX"] = capture_env(["xcrun", "-find", "clang++"], env)
    env["LD"] = capture_env(["xcrun", "-find", "ld"], env)
    env["AR"] = capture_env(["xcrun", "-find", "ar"], env)
    env["RANLIB"] = capture_env(["xcrun", "-find", "ranlib"], env)
    env["STRIP"] = capture_env(["xcrun", "-find", "strip"], env)
    env["LIBTOOL"] = capture_env(["xcrun", "-find", "libtool"], env)
    return env


def xcodebuild_env(base_env):
    env = dict(base_env)
    env["LD"] = base_env["CC"]
    env["LDPLUSPLUS"] = base_env["CXX"]
    return env


def hw_overrides():
    mem_bytes = prepare.run(["/usr/sbin/sysctl", "-n", "hw.memsize"])
    phys_cpu = prepare.run(["/usr/sbin/sysctl", "-n", "hw.physicalcpu"])
    log_cpu = prepare.run(["/usr/sbin/sysctl", "-n", "hw.logicalcpu"])
    return mem_bytes, phys_cpu, log_cpu


def copy_clean(source, dest):
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest, symlinks=True)


def init_git_repo(path, env):
    run_logged(["git", "init", "-q"], path, env, path.parent / f"git-init-{path.name}.log", timeout=60)


def apply_patch_if_clean(repo_dir, patch_path, env, log_dir, required=False):
    check = subprocess.run(
        ["git", "apply", "--check", str(patch_path)],
        cwd=str(repo_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if check.returncode != 0:
        if required:
            raise ValueError(f"required patch failed check: {patch_path.name}\n{check.stderr}")
        return False
    run_logged(["git", "apply", str(patch_path)], repo_dir, env, log_dir / f"apply-{patch_path.name}.log", timeout=60)
    return True


def patch_xnu_build_wiring(xnu_dir):
    aliasing = xnu_dir / "bsd/sys/make_symbol_aliasing.sh"
    aliasing.write_text(
        re.sub(
            r'^AVAILABILITY_PL="\$\{SDKROOT\}/\$\{DRIVERKITROOT\}',
            'AVAILABILITY_PL="${FAKEROOT_DIR}',
            aliasing.read_text(),
            flags=re.M,
        )
    )
    libsys = xnu_dir / "libsyscall/Libsyscall.xcconfig"
    libsys.write_text(re.sub(r"^#include.*BSD\.xcconfig.*$", "", libsys.read_text(), flags=re.M))
    def_file = xnu_dir / "makedefs/MakeInc.def"
    def_text = def_file.read_text()
    def_text = re.sub(
        r"^LDFLAGS_KERNEL_SDK\t= -L\$\(SDKROOT\).*$",
        "LDFLAGS_KERNEL_SDK\t= -L$(FAKEROOT_DIR)/usr/local/lib/kernel",
        def_text,
        flags=re.M,
    )
    def_text = re.sub(
        r"^INCFLAGS_SDK\t= -I\$\(SDKROOT\)/usr/local/include/kernel.*$",
        "INCFLAGS_SDK\t= -I$(FAKEROOT_DIR)/usr/local/include/kernel",
        def_text,
        flags=re.M,
    )
    def_file.write_text(def_text)
    cmd_file = xnu_dir / "makedefs/MakeInc.cmd"
    cmd_text = cmd_file.read_text()
    cmd_text = cmd_text.replace(
        "export MIG := $(shell $(XCRUN) -sdk $(SDKROOT) -find mig)",
        'export MIG := $(shell find $(FAKEROOT_DIR) -name "mig")',
    )
    cmd_text = cmd_text.replace(
        "export MIGCOM := $(shell $(XCRUN) -sdk $(SDKROOT) -find migcom)",
        'export MIGCOM := $(shell find $(FAKEROOT_DIR) -name "migcom")',
    )
    cmd_file.write_text(cmd_text)


def bearssl_digest(root_dir):
    req = ("LICENSE.txt", "src/symcipher/aes_ct.c", "src/hash/sha2small.c")
    h = hashlib.sha256()
    for rel in req:
        p = root_dir / rel
        if not p.is_file():
            return None
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
    return h.hexdigest()


def ensure_bearssl_cache(env):
    cache_dir = workspace.cache_root(prepare.ROOT) / "bearssl" / BEARSSL_SHA
    marker = cache_dir / ".bearssl-verified.json"
    if marker.is_file():
        try:
            meta = prepare.read_json(marker)
            dig = bearssl_digest(cache_dir)
            if meta.get("commit") == BEARSSL_SHA and dig is not None and meta.get("digest") == dig:
                return cache_dir
        except (ValueError, KeyError, OSError):
            pass
        shutil.rmtree(cache_dir, ignore_errors=True)
    shared = next(
        (prepare.ROOT.parent / name / ".cache/bearssl" / BEARSSL_SHA for name in ("ios16", "ios-mindone") if bearssl_digest(prepare.ROOT.parent / name / ".cache/bearssl" / BEARSSL_SHA) is not None),
        prepare.ROOT.parent / "ios16/.cache/bearssl" / BEARSSL_SHA,
    )
    if bearssl_digest(shared) is not None:
        cache_dir.parent.mkdir(parents=True, exist_ok=True)
        stage = cache_dir.parent / (BEARSSL_SHA + ".copy")
        if stage.exists():
            shutil.rmtree(stage)
        shutil.copytree(shared, stage)
        dig = bearssl_digest(stage)
        prepare.write_json(stage / ".bearssl-verified.json", {"commit": BEARSSL_SHA, "digest": dig})
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
        stage.rename(cache_dir)
        return cache_dir
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = cache_dir.parent / (BEARSSL_SHA + ".staging")
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(stage)], check=True, env=env, timeout=30)
    fetched = False
    for url in BEARSSL_URLS:
        res = subprocess.run(
            ["git", "-C", str(stage), "fetch", "-q", "--depth", "1", url, BEARSSL_SHA],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if res.returncode == 0:
            fetched = True
            break
    if not fetched:
        shutil.rmtree(stage, ignore_errors=True)
        raise ValueError("failed to fetch pinned BearSSL commit")
    subprocess.run(["git", "-C", str(stage), "checkout", "-q", "FETCH_HEAD"], check=True, env=env, timeout=30)
    head = capture_env(["git", "-C", str(stage), "rev-parse", "HEAD"], env)
    if head != BEARSSL_SHA:
        shutil.rmtree(stage, ignore_errors=True)
        raise ValueError(f"BearSSL revision mismatch: {head}")
    shutil.rmtree(stage / ".git", ignore_errors=True)
    dig = bearssl_digest(stage)
    if dig is None:
        shutil.rmtree(stage, ignore_errors=True)
        raise ValueError("BearSSL checkout missing required source files")
    prepare.write_json(stage / ".bearssl-verified.json", {"commit": BEARSSL_SHA, "digest": dig})
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    stage.rename(cache_dir)
    return cache_dir


def stage_libpthread(xnu_dir, libpthread_src, sdk_path):
    target = xnu_dir / "bsd/pthread/sweet_libpthread"
    if target.exists():
        raise ValueError(f"refusing to overwrite existing {target}")
    for directory in ("kern", "private", "include"):
        shutil.copytree(libpthread_src / directory, target / directory)

    def replace(filename, old, new, count):
        path = target / "kern" / filename
        text = path.read_text()
        if text.count(old) != count:
            raise ValueError(f"libpthread source changed: {filename}: {old!r} ({text.count(old)} != {count})")
        path.write_text(text.replace(old, new))

    replace("kern_trace.h", "vm_kernel_unslide_or_perm_external(ptr,", "vm_kernel_unslide_or_perm_external((vm_offset_t)ptr,", 1)
    for callback, count in (("psynch_wait_update_owner", 4), ("psynch_wait_complete", 1), ("psynch_wait_wakeup", 2)):
        replace("kern_synch.c", f"pthread_kern->{callback}(kwq,", f"pthread_kern->{callback}((uintptr_t)kwq,", count)
    replace("kern_support.c", "*kevent_list_out = NULL;", "*kevent_list_out = 0;", 1)
    replace("kern_support.c", "user_addr_t kevent_list = NULL;", "user_addr_t kevent_list = 0;", 2)
    replace("kern_support.c", "workq_kevent(p, &th_addrs, NULL,", "workq_kevent(p, &th_addrs, 0,", 1)
    replace(
        "kern_support.c",
        'panic(__func__ ": thread_set_wq_state failed: %d", error);',
        'panic("%s: thread_set_wq_state failed: %d", __func__, error);',
        4,
    )
    shutil.copy2(Path(sdk_path) / "usr/include/TargetConditionals.h", target / "TargetConditionals.h")


def stage_bearssl(xnu_dir, bearssl_src):
    target = xnu_dir / "libkern/crypto/sweet_bearssl"
    if target.exists():
        raise ValueError(f"refusing to overwrite existing {target}")
    shutil.copytree(bearssl_src / "inc", target / "inc")
    (target / "src/symcipher").mkdir(parents=True)
    for filename in ("inner.h", "config.h"):
        shutil.copy2(bearssl_src / "src" / filename, target / "src" / filename)
    header = target / "src/inner.h"
    text = header.read_text()
    inc_limits = chr(35) + "include <limits.h>"
    if text.count(inc_limits) != 1:
        raise ValueError("unexpected BearSSL inner.h limits include")
    h = chr(35)
    header.write_text(
        text.replace(
            inc_limits,
            f"{h}if defined(KERNEL)\n{h}include <machine/limits.h>\n{h}else\n{h}include <limits.h>\n{h}endif",
        )
    )
    for name in ("aes_ct", "aes_ct_enc", "aes_ct_dec", "aes_ct_cbcenc", "aes_ct_cbcdec"):
        shutil.copy2(bearssl_src / "src/symcipher" / (name + ".c"), target / "src/symcipher" / (name + ".c"))
    for rel in (
        "hash/md5.c",
        "codec/dec32le.c",
        "codec/enc32le.c",
        "hash/sha1.c",
        "codec/dec32be.c",
        "codec/enc32be.c",
        "hash/sha2big.c",
        "codec/dec64be.c",
        "codec/enc64be.c",
    ):
        (target / "src" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bearssl_src / "src" / rel, target / "src" / rel)
    shutil.copy2(bearssl_src / "LICENSE.txt", target / "LICENSE.txt")


def stage_hfs(xnu_dir, hfs_src, sdk_path):
    target = xnu_dir / "bsd/sweet_hfs"
    if target.exists():
        raise ValueError(f"refusing to overwrite existing {target}")
    for directory in ("core", "hfs_encodings"):
        shutil.copytree(hfs_src / directory, target / directory)
    path = target / "core/hfs_iokit.h"
    text = path.read_text()
    h = chr(35)
    include = f"{h}include <AppleKeyStore/AppleKeyStoreFSServices.h>\n"
    first = "int hfs_unwrap_key("
    end = "__END_DECLS"
    if text.count(include) != 1 or text.count(first) != 1 or text.count(end) != 1:
        raise ValueError(f"HFS source changed: {path}")
    text = text.replace(include, f"{h}if CONFIG_PROTECT\n" + include + f"{h}endif\n")
    start_idx, end_idx = text.index(first), text.index(end)
    text = text[:start_idx] + f"{h}if CONFIG_PROTECT\n" + text[start_idx:end_idx].rstrip("\n") + f"\n{h}endif\n\n" + text[end_idx:]
    path.write_text(text)
    shutil.copy2(Path(sdk_path) / "usr/include/TargetConditionals.h", target / "TargetConditionals.h")


def find_single(root, filename):
    matches = sorted(root.rglob(filename))
    if not matches:
        raise ValueError(f"expected installed file missing: {filename}")
    return matches[0]


def sanitize_profile(name):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise ValueError(f"invalid profile name: {name}")
    return name


def build_toolchain(profile, developer_dir_arg, clean=False):
    profile = sanitize_profile(profile)
    developer_dir = resolve_developer_dir(developer_dir_arg)
    env = toolchain_env(developer_dir)
    xb_env = xcodebuild_env(env)
    sdk_path = capture_env(["xcrun", "--sdk", "macosx", "--show-sdk-path"], env)
    xcode_ver = capture_env(["xcodebuild", "-version"], env)
    clang_ver = capture_env([env["CC"], "--version"], env).splitlines()[0]
    iig_path = Path(capture_env(["xcrun", "--find", "iig"], env)).resolve()

    work = workspace.output_root(prepare.ROOT) / "xnu-toolchain" / profile
    if clean and work.exists():
        shutil.rmtree(work)
    fakeroot = work / "fakeroot"
    build_dir = work / "build"
    src_dir = work / "src"
    log_dir = work / "logs"
    for directory in (fakeroot, build_dir, src_dir, log_dir):
        directory.mkdir(parents=True, exist_ok=True)

    component_receipts = {}
    roots = {}
    for name in (
        "bootstrap_cmds",
        "dtrace",
        "AvailabilityVersions",
        "xnu",
        "Libsystem",
        "libplatform",
        "libdispatch",
        "darwin-xnu-build",
    ):
        root, rec = sources.source_root(name)
        roots[name] = root
        component_receipts[name] = rec

    if not list(fakeroot.rglob("mig")):
        bs_src = src_dir / "bootstrap_cmds"
        copy_clean(roots["bootstrap_cmds"], bs_src)
        install_mig = bs_src / "xcodescripts/install-mig.sh"
        install_mig.write_text(install_mig.read_text().replace("-o root -g wheel", ""))
        run_logged(
            [
                "xcodebuild",
                "install",
                "-sdk",
                "macosx",
                "-project",
                "mig.xcodeproj",
                "ARCHS=arm64 x86_64",
                "CODE_SIGN_IDENTITY=-",
                f"OBJROOT={build_dir / 'bootstrap_cmds.obj'}",
                f"SYMROOT={build_dir / 'bootstrap_cmds.sym'}",
                f"DSTROOT={fakeroot}",
                f"RC_ProjectNameAndSourceVersion={BOOTSTRAP_CMDS_VER}",
            ],
            bs_src,
            xb_env,
            log_dir / "01-bootstrap_cmds.log",
        )

    if not (fakeroot / "usr/local/bin/ctfmerge").is_file():
        dt_src = src_dir / "dtrace"
        copy_clean(roots["dtrace"], dt_src)
        run_logged(
            [
                "xcodebuild",
                "install",
                "-sdk",
                "macosx",
                "-target",
                "ctfconvert",
                "-target",
                "ctfdump",
                "-target",
                "ctfmerge",
                "ARCHS=arm64 x86_64",
                "CODE_SIGN_IDENTITY=-",
                f"OBJROOT={build_dir / 'dtrace.obj'}",
                f"SYMROOT={build_dir / 'dtrace.sym'}",
                f"DSTROOT={fakeroot}",
            ],
            dt_src,
            xb_env,
            log_dir / "02-dtrace.log",
        )

    if not list(fakeroot.rglob("availability.pl")):
        av_src = src_dir / "AvailabilityVersions"
        copy_clean(roots["AvailabilityVersions"], av_src)
        run_logged(
            [
                "make",
                "install",
                "-j8",
                f"OBJROOT={build_dir / 'AvailabilityVersions.obj'}",
                f"SYMROOT={build_dir / 'AvailabilityVersions.sym'}",
                f"DSTROOT={fakeroot}",
            ],
            av_src,
            env,
            log_dir / "03-availabilityversions.log",
        )

    xnu_hdrs_src = src_dir / "xnu-hdrs"
    hdrs_stamp = fakeroot / ".xnu_headers_installed"
    if not hdrs_stamp.is_file():
        copy_clean(roots["xnu"], xnu_hdrs_src)
        init_git_repo(xnu_hdrs_src, env)
        patch_xnu_build_wiring(xnu_hdrs_src)
        for rel in (
            "patches/TrustCache.patch",
            "patches/15.0/entitlements.patch",
            "patches/15.0/disable_bti.patch",
            "patches/15.0/remove_tightbeam.patch",
        ):
            p = roots["darwin-xnu-build"] / rel
            if p.is_file():
                apply_patch_if_clean(xnu_hdrs_src, p, env, log_dir, required=False)
        mem_bytes, phys_cpu, log_cpu = hw_overrides()
        run_logged(
            [
                "make",
                "installhdrs",
                "SDKROOT=macosx",
                "ARCH_CONFIGS=X86_64 ARM64",
                "BOUND_CHECKS=0",
                "BOUND_CHECKS_SOFT=0",
                "KDKROOT=",
                f"OBJROOT={build_dir / 'xnu-hdrs.obj'}",
                f"SYMROOT={build_dir / 'xnu-hdrs.sym'}",
                f"DSTROOT={fakeroot}",
                f"FAKEROOT_DIR={fakeroot}",
                f"TIGHTBEAMC={TIGHTBEAMC}",
                f"RC_DARWIN_KERNEL_VERSION={RC_DARWIN_KERNEL_VERSION}",
                f"MEMORY_SIZE={mem_bytes}",
                f"SYSCTL_HW_PHYSICALCPU={phys_cpu}",
                f"SYSCTL_HW_LOGICALCPU={log_cpu}",
                "KERNEL_BUILDS_IN_PARALLEL=1",
            ],
            xnu_hdrs_src,
            env,
            log_dir / "04-xnu-installhdrs.log",
        )
        hdrs_stamp.write_text("ok\n")

    if not (fakeroot / "System/Library/Frameworks/System.framework").is_dir():
        ls_src = src_dir / "Libsystem"
        copy_clean(roots["Libsystem"], ls_src)
        ls_xcconfig = ls_src / "Libsystem.xcconfig"
        ls_xcconfig.write_text(re.sub(r"^#include.*BSD\.xcconfig.*$", "", ls_xcconfig.read_text(), flags=re.M))
        run_logged(
            [
                "xcodebuild",
                "installhdrs",
                "-sdk",
                "macosx",
                "ARCHS=arm64 arm64e",
                "VALID_ARCHS=arm64 arm64e",
                f"OBJROOT={build_dir / 'Libsystem.obj'}",
                f"SYMROOT={build_dir / 'Libsystem.sym'}",
                f"DSTROOT={fakeroot}",
                f"FAKEROOT_DIR={fakeroot}",
            ],
            ls_src,
            xb_env,
            log_dir / "05-libsystem-headers.log",
        )

    if not (fakeroot / "usr/include/os/proc.h").is_file():
        run_logged(
            [
                "xcodebuild",
                "installhdrs",
                "-sdk",
                "macosx",
                "TARGET_CONFIGS=DEVELOPMENT ARM64 VMAPPLE",
                "ARCHS=arm64 arm64e",
                "VALID_ARCHS=arm64 arm64e",
                f"OBJROOT={build_dir / 'libsyscall.obj'}",
                f"SYMROOT={build_dir / 'libsyscall.sym'}",
                f"DSTROOT={fakeroot}",
                f"FAKEROOT_DIR={fakeroot}",
            ],
            xnu_hdrs_src / "libsyscall",
            xb_env,
            log_dir / "06-libsyscall-headers.log",
        )

    if not (fakeroot / "usr/local/include/_simple.h").is_file():
        lp_src = roots["libplatform"]
        run_logged(["ditto", str(lp_src / "include"), str(fakeroot / "usr/local/include")], lp_src, env, log_dir / "07-libplatform-inc.log")
        run_logged(["ditto", str(lp_src / "private"), str(fakeroot / "usr/local/include")], lp_src, env, log_dir / "07-libplatform-priv.log")

    firehose_dst = fakeroot / "usr/local/lib/kernel/libfirehose_kernel.a"
    if not firehose_dst.is_file():
        ld_src = src_dir / "libdispatch"
        copy_clean(roots["libdispatch"], ld_src)
        shutil.copy2(Path(sdk_path) / "usr/include/TargetConditionals.h", ld_src / "TargetConditionals.h")
        xcconfig = ld_src / "xcodeconfig/libfirehose_kernel.xcconfig"
        text = xcconfig.read_text()
        text = text.replace(
            "$(SDKROOT)/System/Library/Frameworks/Kernel.framework/",
            "$(FAKEROOT_DIR)/System/Library/Frameworks/Kernel.framework/",
        )
        text = text.replace("$(SDKROOT)/usr/local/include", "$(FAKEROOT_DIR)/usr/local/include")
        xcconfig.write_text(text)
        run_logged(
            [
                "xcodebuild",
                "install",
                "-target",
                "libfirehose_kernel",
                "-sdk",
                "macosx",
                "ARCHS=x86_64 arm64e arm64",
                "VALID_ARCHS=x86_64 arm64e arm64",
                f"OBJROOT={build_dir / 'libfirehose_kernel.obj'}",
                f"SYMROOT={build_dir / 'libfirehose_kernel.sym'}",
                f"DSTROOT={fakeroot}",
                f"FAKEROOT_DIR={fakeroot}",
            ],
            ld_src,
            xb_env,
            log_dir / "08-libfirehose_kernel.log",
        )
        built_lib = fakeroot / "usr/local/lib/kernel/liblibfirehose_kernel.a"
        if not built_lib.is_file():
            raise ValueError("liblibfirehose_kernel.a not produced")
        built_lib.replace(firehose_dst)

    lipo_info = capture_env(["lipo", "-info", str(firehose_dst)], env)
    if "arm64" not in lipo_info.split():
        raise ValueError(f"libfirehose_kernel.a missing plain arm64 slice: {lipo_info}")

    mig_bin = find_single(fakeroot, "mig")
    migcom_bin = find_single(fakeroot, "migcom")
    avail_pl = find_single(fakeroot, "availability.pl")
    ctfconvert = fakeroot / "usr/local/bin/ctfconvert"
    ctfmerge = fakeroot / "usr/local/bin/ctfmerge"
    ctfdump = fakeroot / "usr/local/bin/ctfdump"

    receipt = {
        "schema_version": 1,
        "stage": "native-xnu-11417-toolchain",
        "profile": profile,
        "host_os": platform.platform(),
        "zero_vm": True,
        "zero_kdk": True,
        "xcode_version": xcode_ver,
        "compiler": clang_ver,
        "sdk_name": Path(sdk_path).name,
        "iig_sha256": prepare.digest(iig_path.read_bytes()),
        "libfirehose_kernel_sha256": prepare.digest(firehose_dst.read_bytes()),
        "libfirehose_kernel_archs": lipo_info.split(":")[-1].strip(),
        "bootstrap_tools": {
            "mig": prepare.digest(mig_bin.read_bytes()),
            "migcom": prepare.digest(migcom_bin.read_bytes()),
            "availability_pl": prepare.digest(avail_pl.read_bytes()),
            "ctfconvert": prepare.digest(ctfconvert.read_bytes()),
            "ctfmerge": prepare.digest(ctfmerge.read_bytes()),
            "ctfdump": prepare.digest(ctfdump.read_bytes()),
        },
        "sources": component_receipts,
    }
    prepare.write_json(work / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))
    return 0


def inspect_kernel_macho(path):
    data = path.read_bytes()
    if len(data) < 32:
        raise ValueError("truncated kernel Mach-O")
    magic, cpu, subtype, filetype, ncmds, sizeofcmds, _, _ = struct.unpack_from("<8I", data, 0)
    if magic != 0xFEEDFACF or cpu != 0x0100000C:
        raise ValueError(f"expected arm64 Mach-O64, got magic={hex(magic)} cpu={hex(cpu)}")
    if subtype != 0:
        raise ValueError(f"expected plain arm64 subtype 0 (no PAC/arm64e), got {hex(subtype)}")
    offset = 32
    segments = []
    entry = None
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack_from("<II", data, offset)
        if cmd == 0x19:
            name = data[offset + 8:offset + 24].rstrip(b"\0").decode("ascii", errors="replace")
            vmaddr, vmsize, fileoff, filesize, _, initprot, nsects, _ = struct.unpack_from("<4Q4I", data, offset + 24)
            segments.append({
                "name": name,
                "vmaddr": hex(vmaddr),
                "vmsize": vmsize,
                "fileoff": fileoff,
                "filesize": filesize,
                "initprot": initprot,
                "nsects": nsects,
            })
        elif cmd == 5:
            flavor, count = struct.unpack_from("<2I", data, offset + 8)
            if flavor == 6 and count >= 68:
                entry = struct.unpack_from("<Q", data, offset + 16 + 32 * 8)[0]
        offset += cmdsize
    if entry is None:
        raise ValueError("kernel Mach-O missing LC_UNIXTHREAD entry")
    if b"Darwin Kernel Version 24.6.0" not in data:
        raise ValueError("kernel binary missing Darwin Kernel Version 24.6.0 banner")
    return {
        "architecture": "arm64",
        "cpusubtype": subtype,
        "filetype": filetype,
        "entry_va": hex(entry),
        "segment_count": len(segments),
        "segments": segments,
        "bytes": len(data),
        "sha256": prepare.digest(data),
    }


def build_kernel(profile, toolchain_profile, developer_dir_arg, jobs, clean=False, patch_set="p0-ram"):
    profile = sanitize_profile(profile)
    toolchain_profile = sanitize_profile(toolchain_profile)
    developer_dir = resolve_developer_dir(developer_dir_arg)
    env = toolchain_env(developer_dir)
    sdk_path = capture_env(["xcrun", "--sdk", "macosx", "--show-sdk-path"], env)
    xcode_ver = capture_env(["xcodebuild", "-version"], env)
    clang_ver = capture_env([env["CC"], "--version"], env).splitlines()[0]

    tc_work = workspace.output_root(prepare.ROOT) / "xnu-toolchain" / toolchain_profile
    fakeroot = tc_work / "fakeroot"
    if not (fakeroot / "usr/local/lib/kernel/libfirehose_kernel.a").is_file():
        raise ValueError(f"toolchain not built for profile {toolchain_profile}; run 'toolchain' first")

    work = workspace.output_root(prepare.ROOT) / "xnu-kernel" / profile
    if clean and work.exists():
        shutil.rmtree(work)
    xnu_src = work / "src/xnu"
    obj_dir = work / "build/xnu.obj"
    sym_dir = work / "build/xnu.sym"
    dst_dir = work / "dst"
    log_dir = work / "logs"
    for directory in (work / "src", work / "build", dst_dir, log_dir):
        directory.mkdir(parents=True, exist_ok=True)

    roots = {}
    source_receipts = {}
    for name in ("xnu", "libpthread", "hfs", "darwin-xnu-build"):
        root, rec = sources.source_root(name)
        roots[name] = root
        source_receipts[name] = rec

    bearssl_dir = ensure_bearssl_cache(env)
    upstream_rels = (
        "patches/TrustCache.patch",
        "patches/15.0/entitlements.patch",
        "patches/15.0/disable_bti.patch",
        "patches/15.0/skywalk.patch",
    )
    patch_dirs = [prepare.ROOT / "patches/p0-ram"]
    if patch_set == "p1-mindone":
        patch_dirs.append(prepare.ROOT / "patches/p1-mindone")
    elif patch_set != "p0-ram":
        raise ValueError(f"unsupported patch_set: {patch_set}")
    expected_patches = [
        {
            "dir": "darwin-xnu-build",
            "name": rel,
            "sha256": prepare.digest((roots["darwin-xnu-build"] / rel).read_bytes()),
        }
        for rel in upstream_rels
    ]
    for pdir in patch_dirs:
        for patch_file in sorted(pdir.glob("*.patch")):
            expected_patches.append({
                "dir": pdir.name,
                "name": patch_file.name,
                "sha256": prepare.digest(patch_file.read_bytes()),
            })
    marker = work / ".patched"
    need_patch = True
    if marker.is_file() and xnu_src.is_dir():
        try:
            prev = prepare.read_json(marker)
            if prev.get("patch_set") == patch_set and prev.get("patches") == expected_patches:
                need_patch = False
        except (ValueError, KeyError, OSError):
            need_patch = True
    if need_patch:
        if obj_dir.exists():
            shutil.rmtree(obj_dir)
        copy_clean(roots["xnu"], xnu_src)
        init_git_repo(xnu_src, env)
        patch_xnu_build_wiring(xnu_src)
        stage_libpthread(xnu_src, roots["libpthread"], sdk_path)
        stage_bearssl(xnu_src, bearssl_dir)
        if patch_set == "p1-mindone":
            stage_hfs(xnu_src, roots["hfs"], sdk_path)
        for rel in upstream_rels:
            up_patch = roots["darwin-xnu-build"] / rel
            apply_patch_if_clean(xnu_src, up_patch, env, log_dir, required=True)
        for pdir in patch_dirs:
            for patch_file in sorted(pdir.glob("*.patch")):
                apply_patch_if_clean(xnu_src, patch_file, env, log_dir, required=True)
        prepare.write_json(marker, {"patch_set": patch_set, "patches": expected_patches})
    applied_patches = expected_patches

    mem_bytes, phys_cpu, log_cpu = hw_overrides()
    shim_bin = work / "bin"
    shim_bin.mkdir(parents=True, exist_ok=True)
    py_link = shim_bin / "python"
    if not py_link.exists():
        py_link.symlink_to(sys.executable)
    env["PATH"] = str(shim_bin) + ":" + env["PATH"]
    env["BUILD_DATE"] = DEFAULT_BUILD_DATE

    run_logged(
        [
            "make",
            "install",
            f"-j{jobs}",
            "VERBOSE=YES",
            f"CTFCONVERT={fakeroot / 'usr/local/bin/ctfconvert'}",
            f"CTFMERGE={fakeroot / 'usr/local/bin/ctfmerge'}",
            f"CTFDUMP={fakeroot / 'usr/local/bin/ctfdump'}",
            "SDKROOT=macosx",
            "TARGET_CONFIGS=DEVELOPMENT ARM64 SWEET",
            "CONCISE=0",
            "LOGCOLORS=n",
            "BUILD_WERROR=0",
            "BUILD_LTO=0",
            "BOUND_CHECKS=0",
            "BOUND_CHECKS_SOFT=0",
            "KDKROOT=",
            f"TIGHTBEAMC={TIGHTBEAMC}",
            f"RC_DARWIN_KERNEL_VERSION={RC_DARWIN_KERNEL_VERSION}",
            f"SRCROOT={xnu_src}",
            f"OBJROOT={obj_dir}",
            f"SYMROOT={sym_dir}",
            f"DSTROOT={dst_dir}",
            f"FAKEROOT_DIR={fakeroot}",
            f"MEMORY_SIZE={mem_bytes}",
            f"SYSCTL_HW_PHYSICALCPU={phys_cpu}",
            f"SYSCTL_HW_LOGICALCPU={log_cpu}",
            "KERNEL_BUILDS_IN_PARALLEL=1",
        ],
        xnu_src,
        env,
        log_dir / "xnu-build.log",
    )

    kernel_bin = dst_dir / "System/Library/Kernels/kernel.development.sweet"
    if not kernel_bin.is_file():
        raise ValueError(f"kernel binary missing after build: {kernel_bin}")
    macho = inspect_kernel_macho(kernel_bin)
    unstripped = obj_dir / "DEVELOPMENT_ARM64_SWEET/kernel.development.sweet.unstripped"
    receipt = {
        "schema_version": 1,
        "stage": "native-xnu-11417-kernel",
        "profile": profile,
        "patch_set": patch_set,
        "toolchain_profile": toolchain_profile,
        "zero_vm": True,
        "zero_kdk": True,
        "xcode_version": xcode_ver,
        "compiler": clang_ver,
        "sdk_name": Path(sdk_path).name,
        "applied_patch_count": len(applied_patches),
        "applied_patches": applied_patches,
        "kernel": macho,
        "unstripped_sha256": prepare.digest(unstripped.read_bytes()) if unstripped.is_file() else None,
        "sources": source_receipts,
    }
    prepare.write_json(work / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    tc = sub.add_parser("toolchain")
    tc.add_argument("--profile", default="xcode27")
    tc.add_argument("--developer-dir")
    tc.add_argument("--clean", action="store_true")

    kn = sub.add_parser("kernel")
    kn.add_argument("--profile", default="p0-ram")
    kn.add_argument("--toolchain-profile", default="xcode27")
    kn.add_argument("--developer-dir")
    kn.add_argument("--jobs", type=int, default=6)
    kn.add_argument("--patch-set", default="p0-ram", choices=["p0-ram", "p1-mindone"])
    kn.add_argument("--clean", action="store_true")

    args = parser.parse_args()
    if args.command == "toolchain":
        return build_toolchain(args.profile, args.developer_dir, clean=args.clean)
    return build_kernel(
        args.profile,
        args.toolchain_profile,
        args.developer_dir,
        args.jobs,
        clean=args.clean,
        patch_set=args.patch_set,
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
