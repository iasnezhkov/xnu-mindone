# iPadOS 18.7 (`iPad7,11` / `J171AP`) on iKKO MindOne (MT6789)

Standalone plain-`arm64` (`cpusubtype == 0`, no PAC) bring-up port of **XNU `xnu-11417.140.69`** (Darwin 24.6.0, `macos-156`) and **iPadOS 18.7.12 (`22H390`, `iPad7,11`)** for the iKKO MindOne (`MT6789` / Helio G99, 1080x1240 square AMOLED, Mali-G57 MC2 `0x9093`).

Kept isolated from [`../ios16/`](../ios16/) (iOS 16.7.x / `xnu-8796.141.3`), sharing only read-only board/ADT definitions (`../ios16/board.json`, `../ios16/mkadt_mindone.py`) and optional local build caches.

## Status

Active bring-up — live SpringBoard GUI on MindOne hardware:
- Host Xcode build of `xnu-11417.140.69` (`p0-ram` and `p1-mindone`), freestanding `bootcore`, `init.macho`, `MindOneDisplay18.dylib`, and Metal 3.2/`Apple3` `VivaMTLDriver.bundle` all build cleanly on macOS.
- 4-case QEMU matrix (`cortex-a55`, `cortex-a76`, 4 GiB and 7 GiB highmem) boots `xnu-11417.140.69` to PID 1.
- Bare-metal MindOne boots iPadOS 18.7.12 (`22H390`) on UFS HS-G3/3 x2 (IRQ 169, 8-slot QD) to live SpringBoard GUI with Mali-G57 MC2 Metal 3.2 GPU acceleration (0 GPU/MMU faults), 91 Hz zero-copy `<4 GiB` OVL0/DSI0 scanout + `SwapWait`, CST66xx touch, and native apps (Settings) launching cleanly. Display polish (wallpaper/layout) and audio remain WIP.

## Components

- `upstream.lock.json` + `sources.py`: SHA-256 locked `macos-156` Apple OSS sources (`xnu-11417.140.69`, `libpthread-536`, `libdispatch-1521.140.2`, `hfs-683.120.3`, `dtrace-411`, `bootstrap_cmds-138`, `AvailabilityVersions-151`, `Libsystem-1351`, `libplatform-349.140.6`), `pwn0sec/darwin-xnu-build`, `dipa-studio/ios-sweet`, `dipa-studio/ios-viva`, `dipa-studio/viva-gpu`, BearSSL, and `iPad_10.2_18.7.12_22H390_Restore.ipsw` metadata (fallback `22H384`, user-supplied).
- `xnu_build.py`: Zero-VM, zero-KDK Xcode host build for `xnu-11417.140.69` toolchain (`libfirehose_kernel.a`, `mig`, `ctf*`) and `DEVELOPMENT ARM64 SWEET` kernels (`p0-ram` and `p1-mindone`).
- `patches/p0-ram/`: 7 modular `xnu-11417.140.69` bring-up patches (plain-`arm64` `SWEET` machine config with `BTI_BUILD=0`, `MASTER.arm64.sweet`, `amcc_rorgn` stubs, `libTightbeam.exports` strip, `fbcon` + early console, HMAC-SHA256 PRNG, graceful NULL trust cache, `SweetPlatformExpert`, `SweetCPU` 11417 API, `libpthread-536`, BearSSL AES-CBC + SHA-256/384/512, `mockfs`, `sweet_amfi` v7, high-PA `ptoa(pp)` cache flush).
- `patches/p1-mindone/`: 9 MindOne MT6789 hardware + iPadOS 18.7 userclient patches (`hfs-683.120.3`, `mach_port_is_connection_for_service` fix, 8-core PSCI SMP, UFS HS-G3/3 x2 + IRQ 169 + 8-slot QD, USB/GIC/I2C/Keypad/RTC/Wi-Fi/Kumi-HID, MT6789 Mali GPU, iOS 18 `sandbox_get_container_expected` op `0x43`, `OSKext` non-panic `driverkitd` handling, 72 MiB `<4 GiB` zero-copy scanout pool + A76 cpufreq governor, iOS 18 `IOSurface` `0x28`/`0xc68` + 12-byte value wire ABI + `IOMobileFramebuffer` `0x514` (`+0x98`/`+0x9c`) `SwapWait` + 90.49 Hz critical vsync, `MindOneDisplay18.dylib` injection into `.app/` and `InputUI`, 1SS Wi-Fi TX fix, `vivahold` probe mode, and ramoops panic flush).
- `qemu_test.py`: 4-run QEMU bring-up matrix (`cortex-a55`, `cortex-a76`, `cortex-a55 --highmem`, `cortex-a76 --highmem`) using the exact 1152-byte `xnu-11417` `boot_args` ABI (`BOOT_LINE_LENGTH=1024`).
- `ipsw_p0.py`: Automated `22H390` AEA1 decryption, `plain_arm64` verification (`launchd`, `dyld`, `SpringBoard`), `DeviceTree.j171ap.json`, `Assets.car` scale audit, and DSC SPI extraction (for a user-supplied IPSW).
- `native/MindOneDisplay18.m`: Zero-UIKit-link plain-`arm64` runtime adaptation for 1080x1240 `@2x` (`540x620 pt`), compact iPadOS 18 status bar, Dock (4-5 icons, no recents), and floating keyboard fallback when Kumi is detached.
- `gpu/`: 5 patches on top of `viva-gpu` (GPL-3.0-or-later + Section 7(b) attribution; modified build for iPadOS 18 / MT6789) adding opaque-pointer LLVM, `Apple3` limits parsing, CoreAnimation debug option scanning, Metal 3.2 residency/log-state stubs, and iOS 18 `_MTL*` superclass SPI overrides for `VivaMTLDriver.bundle`.
- `mkadt_ipados18.py`: `J171AP` / `iPad7,11` ADT generator (`chip-id 0x8010`, `board-id 0x1c`, `@2x` scale, `2266` primary + `2160` A/B fallback, 11 `lt4g` lowmem windows = 2773 MiB).
- `pack_sweetxnu_v2.py`: `SWEETXNU` v2 (`1024`-byte cmdline -> 1152-byte `XnuBootArgsV2`) payload and boot image packer.
- `rootfs_prepare.py`: Offline HFS+ rootfs pipeline (decrypt user-supplied AEA1 OS + System/App Cryptexes, merge, install `VivaMTLDriver.bundle` + GPLv3 §7(b) `NOTICE`, `MindOneDisplay18.dylib`, and square-display defaults).

## Reproduction

From the repository root (or inside `ipados18/`):

```bash
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/sources.py fetch
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/sources.py probe-iig
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/sources.py build-core
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/prepare.py build-init
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/xnu_build.py toolchain --profile xcode27
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/xnu_build.py kernel --profile p0-ram --toolchain-profile xcode27 --patch-set p0-ram --jobs 6
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/qemu_test.py --kernel ipados18/out/xnu-kernel/p0-ram/dst/System/Library/Kernels/kernel.development.sweet --init ipados18/out/ram-init/init.macho --matrix --secs 60
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s ipados18/tests -v
PYTHONDONTWRITEBYTECODE=1 python3 ipados18/prepare.py public-check
```
