import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import prepare
import sources
import workspace


DEFAULT_CMDLINE = "debug=0xc serial=3 cpus=1 keepsyms=1 rd=md0 wdt=-1"
HEARTBEAT_START = "*** SWEET userspace: init running as PID 1 ***"
HEARTBEAT_ALIVE = "SWEET init: still alive"


def resolve_llvm_bin():
    found = shutil.which("llvm-nm")
    if found:
        return str(Path(found).parent)
    brew = shutil.which("brew")
    if brew:
        res = subprocess.run([brew, "--prefix", "llvm"], capture_output=True, text=True, timeout=15)
        if res.returncode == 0:
            candidate = Path(res.stdout.strip()) / "bin"
            if (candidate / "llvm-nm").is_file():
                return str(candidate)
    raise ValueError("llvm-nm not found in PATH or Homebrew llvm prefix")


def run_cmd(command, env, cwd=None, timeout=180):
    res = subprocess.run(command, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise ValueError(
            f"command failed ({res.returncode}): {' '.join(str(c) for c in command)}\n"
            + res.stdout
            + res.stderr
        )
    return res.stdout, res.stderr


def boot_qemu_matrix(kernel_path, unstripped_path, ramdisk_path, cpus, secs, highmem, cmdline):
    viva_root, viva_rec = sources.source_root("ios-viva")
    tools = viva_root / "tools"
    llvm_bin = resolve_llvm_bin()

    out_root = workspace.output_root(prepare.ROOT) / "qemu-xnu"
    out_root.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["PATH"] = llvm_bin + ":" + env.get("PATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPYCACHEPREFIX"] = str(out_root / ".pycache")

    adt_name = "qemu-highmem.adt" if highmem else "qemu.adt"
    adt_path = out_root / adt_name
    mkadt_cmd = [sys.executable, "-B", str(tools / "mkadt.py"), str(adt_path), "--qemu"]
    if highmem:
        mkadt_cmd.append("--highmem")
    run_cmd(mkadt_cmd, env, cwd=out_root, timeout=60)

    payload_name = "payload-highmem.bin" if highmem else "payload.bin"
    payload_path = out_root / payload_name
    mkpayload_cmd = [
        sys.executable,
        "-B",
        str(tools / "mkpayload.py"),
        str(kernel_path),
        str(adt_path),
        str(payload_path),
        "--cmdline",
        cmdline,
        "--ramdisk",
        str(ramdisk_path),
    ]
    mk_out, _ = run_cmd(mkpayload_cmd, env, cwd=out_root, timeout=60)

    runs = {}
    all_passed = True
    for cpu in cpus:
        tag = f"{cpu}{'-highmem' if highmem else ''}"
        run_dir = out_root / tag
        if run_dir.exists():
            shutil.rmtree(run_dir)
        run_dir.mkdir(parents=True)
        qemu_cmd = [
            sys.executable,
            "-B",
            str(tools / "qemu-sweet.py"),
            str(payload_path),
            str(run_dir),
            "--cpu",
            cpu,
            "--secs",
            str(secs),
            "--kernel",
            str(unstripped_path),
            "--fail-on-panic",
        ]
        res = subprocess.run(
            qemu_cmd,
            cwd=str(out_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=max(120, int(secs) + 90),
        )
        fb_txt = (run_dir / "fb.txt").read_text(errors="replace") if (run_dir / "fb.txt").is_file() else ""
        result_json = (
            json.loads((run_dir / "result.json").read_text())
            if (run_dir / "result.json").is_file()
            else {"status": "missing_result"}
        )
        has_pid1 = HEARTBEAT_START in fb_txt
        has_alive = HEARTBEAT_ALIVE in fb_txt
        has_panic = "panic(cpu " in fb_txt or "SWEET EARLY PANIC:" in fb_txt or result_json.get("status") == "panic"
        passed = res.returncode == 0 and has_pid1 and has_alive and not has_panic
        if not passed:
            all_passed = False
        runs[tag] = {
            "cpu": cpu,
            "highmem": highmem,
            "exit_code": res.returncode,
            "result": result_json,
            "pid1_banner": has_pid1,
            "alive_heartbeat": has_alive,
            "panic_observed": has_panic,
            "passed": passed,
            "fb_lines": len(fb_txt.splitlines()),
            "fb_sha256": prepare.digest(fb_txt.encode("utf-8")),
            "stderr_tail": res.stderr.splitlines()[-10:],
        }

    _, viva_after = sources.source_root("ios-viva")
    if viva_after != viva_rec:
        raise ValueError("ios-viva source tree changed during qemu_xnu run")

    receipt = {
        "schema_version": 1,
        "stage": "qemu-xnu-8796-ram-init-smoke",
        "hardware_tested": False,
        "highmem": highmem,
        "cmdline": cmdline,
        "kernel_sha256": prepare.digest(kernel_path.read_bytes()),
        "unstripped_sha256": prepare.digest(unstripped_path.read_bytes()),
        "ramdisk_sha256": prepare.digest(ramdisk_path.read_bytes()),
        "adt_sha256": prepare.digest(adt_path.read_bytes()),
        "payload_sha256": prepare.digest(payload_path.read_bytes()),
        "mkpayload_summary": mk_out.strip().splitlines(),
        "ios_viva": viva_rec,
        "runs": runs,
        "all_passed": all_passed,
    }
    receipt_name = "receipt-highmem.json" if highmem else "receipt.json"
    prepare.write_json(out_root / receipt_name, receipt)
    print(json.dumps(receipt, indent=2))
    return 0 if all_passed else 2


def main():
    if sys.version_info < (3, 12):
        raise ValueError("qemu_xnu requires Python 3.12 or newer")
    parser = argparse.ArgumentParser(description="Boot plain-arm64 XNU 8796 + RAM init.macho in QEMU AArch64.")
    parser.add_argument("--kernel-profile", default="base-ram")
    parser.add_argument("--kernel")
    parser.add_argument("--unstripped")
    parser.add_argument("--ramdisk")
    parser.add_argument("--cpu", action="append", dest="cpus")
    parser.add_argument("--secs", type=float, default=50.0)
    parser.add_argument("--highmem", action="store_true")
    parser.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    args = parser.parse_args()

    out_root = workspace.output_root(prepare.ROOT)
    k_dir = out_root / "xnu-kernel" / args.kernel_profile
    kernel_path = Path(args.kernel) if args.kernel else k_dir / "kernel.development.mindone"
    unstripped_path = Path(args.unstripped) if args.unstripped else k_dir / "kernel.development.mindone.unstripped"
    if not unstripped_path.is_file():
        unstripped_path = kernel_path
    ramdisk_path = Path(args.ramdisk) if args.ramdisk else out_root / "ram-init/init.macho"
    if not kernel_path.is_file():
        raise ValueError(f"kernel not found: {kernel_path}")
    if not ramdisk_path.is_file():
        prepare.build_init()
    cpus = args.cpus or ["cortex-a55", "cortex-a76"]
    return boot_qemu_matrix(kernel_path, unstripped_path, ramdisk_path, cpus, args.secs, args.highmem, args.cmdline)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
