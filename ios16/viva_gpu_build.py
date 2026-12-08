import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import prepare
import sources
import workspace


MINDONE_GPU_ID = 0x90930010
MOCK_GPU_PROD_ID = MINDONE_GPU_ID >> 16
MOCK_GPU_REV = MINDONE_GPU_ID & 0xFFFF


def run_logged(command, cwd, env, log_path, timeout=3600):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log_file:
        log_file.write("$ " + " ".join(str(part) for part in command) + "\n")
        log_file.flush()
        res = subprocess.run(
            command,
            cwd=str(cwd),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
    if res.returncode != 0:
        tail = "\n".join(log_path.read_text(errors="replace").splitlines()[-60:])
        raise ValueError(f"command failed ({res.returncode}): {log_path.name}\n{tail}")


def brew_prefix(formula=None):
    cmd = ["brew", "--prefix"] + ([formula] if formula else [])
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if res.returncode != 0:
        raise ValueError(f"brew --prefix failed for {formula or 'root'}")
    return res.stdout.strip()


def stage_viva_gpu(work_dir, clean=False):
    src_root, src_rec = sources.source_root("viva-gpu")
    repo_dir = work_dir / "repo"
    if clean and repo_dir.exists():
        shutil.rmtree(repo_dir)
    if not repo_dir.exists():
        shutil.copytree(src_root, repo_dir, symlinks=True)
    glass_dir = repo_dir / "shim/tests/glass"
    if glass_dir.exists():
        shutil.rmtree(glass_dir)
    stray = [p.relative_to(repo_dir).as_posix() for p in repo_dir.rglob("*moraea-glass*")]
    if stray:
        raise ValueError(f"excluded moraea-glass files remain: {stray}")
    notice = repo_dir / "NOTICE"
    license_file = repo_dir / "LICENSE"
    if not notice.is_file() or not license_file.is_file():
        raise ValueError("viva-gpu NOTICE or LICENSE missing")
    return repo_dir, src_rec, prepare.digest(notice.read_bytes())


def build_and_verify(jobs, clean=False, skip_ios=False):
    if not 0 < MOCK_GPU_PROD_ID <= 0xFFFF:
        raise ValueError(f"invalid 16-bit Panfrost GPU_PROD_ID: {MOCK_GPU_PROD_ID:#x}")

    work_dir = workspace.output_root(prepare.ROOT) / "viva-gpu-work"
    log_dir = work_dir / "logs"
    work_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    repo_dir, src_rec, notice_sha = stage_viva_gpu(work_dir, clean=clean)
    bprefix = brew_prefix()
    llvm_prefix = brew_prefix("llvm")

    env = dict(os.environ)
    env["JOBS"] = str(jobs)
    env["BREW_PREFIX"] = bprefix
    env["LLVM_PREFIX"] = llvm_prefix
    if shutil.which("ccache"):
        env["VIVA_CCACHE"] = "ccache"
        env["CCACHE_DIR"] = str(work_dir / ".ccache")
        env["CCACHE_MAXSIZE"] = "2G"

    mesa_already_staged = (
        (repo_dir / "mesa/src/.git").is_dir()
        and (repo_dir / "mesa/out/macos/lib/libmesa_viva.a").is_file()
        and (repo_dir / "libdrm-xnu/out/libdrm-xnu.a").is_file()
    )
    if mesa_already_staged and not clean:
        mesa_cmd = [
            "bash",
            "mesa/build.sh",
            "fn",
            "check_host",
            "build_libdrm_xnu",
            "configure_macos",
            "build_macos",
            "package_macos",
            "smoke_macos",
        ]
    else:
        mesa_cmd = ["bash", "mesa/build.sh", "macos"]
    run_logged(mesa_cmd, repo_dir, env, log_dir / "01-mesa-macos.log", timeout=3600)
    run_logged(["make", "-C", "vgpu", "test"], repo_dir, env, log_dir / "02-vgpu-test.log", timeout=300)
    run_logged(["make", "-C", "driver", "all", "metal"], repo_dir, env, log_dir / "03-driver-macos.log", timeout=600)
    run_logged(["make", "-C", "driver", "test"], repo_dir, env, log_dir / "04-driver-tests-build.log", timeout=600)

    suite_results = {}
    all_passed = True
    for suite in ("phase1", "phase3", "translate", "uploads", "compute", "ca"):
        bin_path = repo_dir / "driver/out/macos" / suite
        log_path = log_dir / f"05-llvmpipe-{suite}.log"
        res = subprocess.run(
            [str(bin_path)],
            cwd=str(repo_dir / "driver"),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        combined = res.stdout + res.stderr
        log_path.write_text(combined, encoding="utf-8")
        if res.returncode != 0:
            all_passed = False
        suite_results[suite] = {
            "exit_code": res.returncode,
            "tail": combined.splitlines()[-5:],
        }

    airnir = repo_dir / "driver/out/macos/airnir"
    corpus = repo_dir / "shim/tests/corpus/apps.metal"
    airnir_llvmpipe = subprocess.run(
        [str(airnir), str(corpus)],
        cwd=str(repo_dir / "driver"),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    (log_dir / "06-airnir-llvmpipe.log").write_text(airnir_llvmpipe.stdout + airnir_llvmpipe.stderr, encoding="utf-8")
    if airnir_llvmpipe.returncode != 0:
        all_passed = False

    pan_env = dict(env)
    pan_env["VMG_DRIVER"] = "panfrost"
    pan_env["VGPU_BACKEND"] = "mock"
    pan_env["VGPU_MOCK_GPU_ID"] = f"{MOCK_GPU_PROD_ID:#x}"
    airnir_pan = subprocess.run(
        [str(airnir), str(corpus)],
        cwd=str(repo_dir / "driver"),
        env=pan_env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    (log_dir / "07-airnir-panfrost-mock.log").write_text(airnir_pan.stdout + airnir_pan.stderr, encoding="utf-8")
    if airnir_pan.returncode != 0:
        all_passed = False

    trace_env = dict(pan_env)
    trace_env["PAN_MESA_DEBUG"] = "trace"
    trace_env["PANDECODE_DUMP_FILE"] = "stderr"
    pan_trace = subprocess.run(
        [str(repo_dir / "driver/out/macos/test_vmg"), "panfrost"],
        cwd=str(repo_dir / "driver"),
        env=trace_env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    trace_text = pan_trace.stdout + pan_trace.stderr
    (log_dir / "08-pandecode-test-vmg.log").write_text(trace_text, encoding="utf-8")
    has_malloc_vertex = "Type: Malloc vertex" in trace_text
    has_tiler = "Tiler Job Payload:" in trace_text
    has_fragment = "Fragment Job Payload:" in trace_text
    has_valhall_isa = bool(re.search(r"\b(LD_VAR_IMM|BLEND|FMA|ST_CVT|NOP)\.", trace_text))
    has_valhall_descriptors = has_malloc_vertex and has_tiler and has_fragment and has_valhall_isa
    if pan_trace.returncode != 0 or not has_valhall_descriptors:
        all_passed = False

    ios_bundle = None
    if not skip_ios:
        run_logged(["bash", "ios/build.sh", "mesa"], repo_dir, env, log_dir / "09-mesa-ios.log", timeout=3600)
        run_logged(["bash", "ios/build.sh", "driver"], repo_dir, env, log_dir / "10-driver-ios.log", timeout=900)
        bundle_bin = repo_dir / "ios/out/VivaMTLDriver.bundle/VivaMTLDriver"
        if not bundle_bin.is_file():
            raise ValueError("VivaMTLDriver.bundle binary missing")
        lipo = subprocess.run(["lipo", "-info", str(bundle_bin)], capture_output=True, text=True, check=True, timeout=30)
        ios_bundle = {
            "binary_sha256": prepare.digest(bundle_bin.read_bytes()),
            "bytes": bundle_bin.stat().st_size,
            "lipo": lipo.stdout.strip().split(":")[-1].strip(),
            "info_plist_present": (repo_dir / "ios/out/VivaMTLDriver.bundle/Info.plist").is_file(),
            "code_signature_present": (repo_dir / "ios/out/VivaMTLDriver.bundle/_CodeSignature/CodeResources").is_file(),
        }
        if not (ios_bundle["info_plist_present"] and ios_bundle["code_signature_present"] and ios_bundle["lipo"] == "arm64"):
            all_passed = False

    receipt = {
        "schema_version": 1,
        "stage": "viva-gpu-metal-panfrost-mock-and-ios-bundle",
        "hardware_tested": False,
        "target_gpu_id": f"{MINDONE_GPU_ID:#010x}",
        "mock_gpu_prod_id": f"{MOCK_GPU_PROD_ID:#06x}",
        "target_gpu_revision": f"{MOCK_GPU_REV:#06x}",
        "mock_gpu_revision": "0x0000",
        "mesa_revision_quirk_delta": "none for 0x9093; r0p1 hardware errata belong to kernel VivaGPU.cpp",
        "moraea_glass_excluded": True,
        "gpl3_section_7b_notice_sha256": notice_sha,
        "source": src_rec,
        "vgpu_test_passed": True,
        "llvmpipe_suites": suite_results,
        "airnir_llvmpipe": {
            "exit_code": airnir_llvmpipe.returncode,
            "tail": (airnir_llvmpipe.stdout + airnir_llvmpipe.stderr).splitlines()[-3:],
        },
        "airnir_panfrost_mock": {
            "exit_code": airnir_pan.returncode,
            "tail": (airnir_pan.stdout + airnir_pan.stderr).splitlines()[-3:],
        },
        "pandecode_test_vmg": {
            "exit_code": pan_trace.returncode,
            "lines": len(trace_text.splitlines()),
            "has_malloc_vertex": has_malloc_vertex,
            "has_tiler": has_tiler,
            "has_fragment": has_fragment,
            "has_valhall_isa": has_valhall_isa,
            "has_valhall_descriptors": has_valhall_descriptors,
        },
        "ios_bundle": ios_bundle,
        "all_passed": all_passed,
    }
    prepare.write_json(work_dir / "receipt.json", receipt)
    print(json.dumps(receipt, indent=2))
    return 0 if all_passed else 2


def main():
    if sys.version_info < (3, 12):
        raise ValueError("viva_gpu_build requires Python 3.12 or newer")
    parser = argparse.ArgumentParser(description="Build Nik300/viva-gpu Mesa 26.2.6 + VivaMTLDriver.bundle and run macOS mock/pandecode.")
    parser.add_argument("--jobs", type=int, default=max(1, min(6, os.cpu_count() or 4)))
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--skip-ios", action="store_true")
    args = parser.parse_args()
    return build_and_verify(args.jobs, clean=args.clean, skip_ios=args.skip_ios)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
