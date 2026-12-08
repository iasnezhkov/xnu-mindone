# xnu-mindone

Experimental plain-`arm64` XNU / Darwin (iOS 16 and iPadOS 18) bring-up patches and clean-room host tooling for the iKKO MindOne (`MT6789` / Helio G99, 1080x1240 square AMOLED, Mali-G57 MC2 `0x9093`).

This repository contains patches, device-tree builders, display adaptation shims, build scripts, and unit tests. It does **not** contain or redistribute any Apple proprietary software, IPSW archives, root filesystems, KDK/SDK files, or MediaTek vendor firmware blobs.

## Layout

- [`ios16/`](ios16/): Plain-`arm64` `xnu-8796.141.3` (Darwin 22.6.0) + iOS 16.7.x (`iPhone10,3` / `D22AP`) port for MindOne.
- [`ipados18/`](ipados18/): Standalone plain-`arm64` `xnu-11417.140.69` (Darwin 24.6.0) + iPadOS 18.7.12 (`22H390`, `iPad7,11` / `J171AP`) bring-up track.

## Status

| Area | `ios16/` (`xnu-8796.141.3`) | `ipados18/` (`xnu-11417.140.69`) |
|---|---|---|
| Host XNU build | Working on macOS with Xcode (no VM, no KDK) | Working on macOS with Xcode (no VM, no KDK) |
| QEMU verification | Passes `cortex-a55` / `cortex-a76` to PID 1 | Passes 4-case matrix (`cortex-a55` / `cortex-a76`, 4 GiB and 7 GiB highmem) to PID 1 |
| Real MindOne boot | Boots to iOS 16 SpringBoard on UFS LUN 2 HFS+ root | Boots to live iPadOS 18.7.12 (`22H390`) SpringBoard GUI on UFS LUN 2 HFS+ root (`HS-G3/3 x2` + IRQ 169, 8-core SMP, Settings launches cleanly) |
| Display & UI | Native 1080x1240 `@2x` (`540x620 pt`) OVL0/DSI0 zero-copy `<4 GiB` scanout pool, `SwapWait`, `MindOneDisplay.dylib` | Native 1080x1240 `@2x` (`540x620 pt`) 91 Hz zero-copy `<4 GiB` OVL0/DSI0 scanout pool + `SwapWait`, iOS 18 12-byte `IOSurface` value wire ABI, `MindOneDisplay18.dylib` |
| Touch & buttons | CST66xx capacitive touch (`I2C0@0x58`), PMIC keys, Hall sensor | CST66xx touch, PMIC keys, Hall sensor active on `xnu-11417` (`p1-mindone` patches) |
| GPU (Metal) | Mali-G57 MC2 `VivaGPUAccelerator` + separate userspace `VivaMTLDriver.bundle` (`viva-gpu`) | Mali-G57 MC2 Metal 3.2 / `Apple3` `VivaMTLDriver.bundle` (opaque-pointer LLVM, limits parser, residency/log-state and `_MTL*` SPI overrides) live on hardware (0 GPU/MMU faults) |
| Wi-Fi | MT6631 CONNSYS SOC2_2 (`viva_wifi` / `viva_wlan` / `viva_wpa`, 1SS TX STA record fix; user-supplied firmware) | Ported with 1SS TX STA record fix |
| Audio | `VivaAudio` kernel driver (MT6789 AFE + MT6366 + AW87391/AW87339) paired with upstream `ios-viva` `VivaAudio.driver` | Not yet ported to `xnu-11417` |
| Physical keyboard | Kumi USB HID host support (`viva_usb_host`) + dynamic software keyboard toggle | USB host + HID kernel patches ported; floating keyboard fallback in `MindOneDisplay18.m` |
| Apps | `MindOneDemo.app`, `lsreg`, and `install_ipa.py` for plain-`arm64` IPA signing/install | Offline HFS+ rootfs pipeline (`rootfs_prepare.py`) ready for user-supplied `22H390` IPSW |

## Requirements

- macOS host (Apple Silicon recommended) with Xcode and Command Line Tools
- Python 3.12+
- Homebrew tools for optional steps: `qemu` (`qemu-system-aarch64`), `llvm` / `meson` / `ninja` (for building `viva-gpu` / Mesa Panfrost), and `blacktop/ipsw` (for unpacking user-supplied IPSW/AEA images)
- User-supplied local inputs (never committed or distributed here):
  - Apple IPSW archive for the target OS (`iPhone10,3` iOS 16.7.x for `ios16/`, `iPad7,11` iPadOS 18.7.12 `22H390` for `ipados18/`)
  - MediaTek MT6789 CONNSYS Wi-Fi firmware binaries extracted from your own device for Wi-Fi bring-up
  - A compatible ARM64 chainloader capable of loading `SWEETXNU` payloads and passing `boot_args` (maintained separately)

## Quick Start

All upstream open-source archives are fetched and verified by commit SHA and SHA-256 digest from `upstream.lock.json` into gitignored `.cache/` directories. Build products stay in gitignored `out/` directories.

### iOS 16 (`ios16/`)

```bash
cd ios16

# Verify host tools and source hygiene
python3 prepare.py doctor
python3 prepare.py public-check
python3 -m unittest discover -s . -p 'test_*.py' -v

# Fetch SHA-256 locked upstream sources and build the freestanding bootcore + RAM init
python3 prepare.py fetch
python3 prepare.py build-init
python3 sources.py fetch
python3 sources.py verify
python3 sources.py probe-iig
python3 sources.py build-core

# Build XNU 8796 toolchain + kernel (plain arm64, zero-KDK)
python3 xnu_build.py toolchain
python3 xnu_build.py kernel

# Build separate GPLv3 userspace Metal plug-in bundle (VivaMTLDriver.bundle)
python3 viva_gpu_build.py
```

See [`ios16/README.md`](ios16/README.md) for ADT generation (`mkadt_mindone.py`), offline rootfs staging (`rootfs_prepare.py`), USB bring-up (`bringup_wave2b.py`), and IPA installation (`install_ipa.py`).

### iPadOS 18 (`ipados18/`)

```bash
cd ipados18

# Verify host tools, unit tests, and source hygiene
python3 prepare.py doctor
python3 prepare.py public-check
python3 -m unittest discover -s tests -v

# Fetch SHA-256 locked macos-156 / xnu-11417 sources and build RAM init
python3 sources.py fetch
python3 sources.py probe-iig
python3 sources.py build-core
python3 prepare.py build-init

# Build XNU 11417 toolchain + P0 RAM kernel and run 4-case QEMU matrix
python3 xnu_build.py toolchain --profile xcode27
python3 xnu_build.py kernel --profile p0-ram --toolchain-profile xcode27 --patch-set p0-ram --jobs 6
python3 qemu_test.py --kernel out/xnu-kernel/p0-ram/dst/System/Library/Kernels/kernel.development.sweet \
  --init out/ram-init/init.macho --matrix --secs 60
```

See [`ipados18/README.md`](ipados18/README.md) for `p1-mindone` kernel builds, Metal 3.2 `gpu/viva_gpu_build.py`, `ipsw_p0.py`, `mkadt_ipados18.py`, `pack_sweetxnu_v2.py`, and `rootfs_prepare.py`.

## Proprietary Inputs Disclaimer

This repository contains **only** original scripts, clean-room tooling, and source patches. No Apple proprietary binaries or assets (IPSW, DMG, AEA, kernelcache, `dyld_shared_cache`, `DeviceTree.im4p`, `Assets.car`, rootfs images, KDK, or Xcode SDK files) and no MediaTek proprietary firmware blobs are included or redistributed. Users must supply their own lawfully obtained copies locally outside version control.

## License & Architectural Boundaries

- Original build scripts, ADT/geometry tools, display adaptation shims, demo sources, and tests in this repository are licensed under the **MIT License** ([`LICENSE`](LICENSE)).
- Kernel patches under `ios16/patches/` and `ipados18/patches/` modify or extend **APSL-2.0** Apple Open Source components (`xnu`, `hfs`, `libpthread`, `IOHIDFamily` headers). Those components keep their original licenses and copyright notices.
- **GPU userspace boundary (GPLv3 + Section 7(b))**: `viva-gpu` (`VivaMTLDriver.bundle`) is licensed under **GNU GPL v3.0 or later with the Section 7(b) additional attribution term** (`viva-gpu by Nicola Leone Ciardi - https://github.com/Nik300/viva-gpu`). It is built and installed strictly as a separate userspace Metal plug-in bundle that talks to the kernel only over the MIT-licensed IOKit UAPI header (`viva_gpu_uapi.h`). No GPLv3 code from `viva-gpu` is compiled or statically linked into APSL-2.0 XNU. Third-party `moraea-glass*` shaders are stripped at staging time and rejected by automated checks. The five patches in [`ipados18/gpu/patches/`](ipados18/gpu/patches/) apply to `viva-gpu` to adapt it for iPadOS 18 / MT6789 and produce a modified version of `viva-gpu` (clearly marked as modified, not the original upstream release).

Full third-party notices and per-component license details are in [`NOTICE`](NOTICE).

## Credits & Upstream Projects

This port builds directly on the work of the Darwin/XNU research community and upstream open-source projects:

- **dipa-studio / `ios-sweet`** ([`dipa-studio/ios-sweet`](https://github.com/dipa-studio/ios-sweet), MIT): Foundational plain-`arm64` XNU `SWEET` port, early console, `sweet-init.S`, `mkinit.py`, and built-in `pthread`/`HFS`/`mockfs`/`AMFI` bring-up patches.
- **Nik300 / dipa-studio / `ios-viva`** ([`Nik300/ios-viva`](https://github.com/Nik300/ios-viva) / [`dipa-studio/ios-viva`](https://github.com/dipa-studio/ios-viva), branch `viva`, MIT; XNU patches extend APSL-2.0 XNU): MediaTek Helio G96 (`MT6781`) XNU driver stack, `viva-link`, `VivaAudio` userspace driver, and Wi-Fi/USB/PMIC/GPU kernel framework adapted here to `MT6789`.
- **Nicola Leone Ciardi / `viva-gpu`**: `viva-gpu by Nicola Leone Ciardi - https://github.com/Nik300/viva-gpu` (also mirrored at [`dipa-studio/viva-gpu`](https://github.com/dipa-studio/viva-gpu), GPL-3.0-or-later with Section 7(b) additional attribution term). Userspace Mali-G57 Panfrost/Metal plug-in driver (`VivaMTLDriver.bundle`), together with its third-party MIT/BSD/Apache components: **Mesa 3D** (Gallium Panfrost and Valhall compiler), **libdrm** UAPI headers, and **Arm Ltd.** Valhall ISA XML description.
- **yechenan / `data-a-live`** ([`yechenan/data-a-live`](https://github.com/yechenan/data-a-live), APSL-2.0 / MIT): `xnu/patches/0333-iokitcpp-kernel-content.patch` enabling modern Xcode `iig` compatibility for XNU 8796 builds.
- **blacktop & pwn0sec / `darwin-xnu-build`** ([`blacktop/darwin-xnu-build`](https://github.com/blacktop/darwin-xnu-build) / [`pwn0sec/darwin-xnu-build`](https://github.com/pwn0sec/darwin-xnu-build), MIT): Host XNU bootstrap and toolchain reference.
- **Apple Open Source** ([`apple-oss-distributions`](https://github.com/apple-oss-distributions), APSL-2.0): `xnu` (`8796.141.3`, `11417.140.69`), `hfs`, `libpthread`, `libdispatch`, `Libsystem`, `libplatform`, `bootstrap_cmds`, `dtrace`, `AvailabilityVersions`, `distribution-macOS`, and `IOHIDFamily` headers.
- **Thomas Pornin / BearSSL** ([`bearssl.org`](https://www.bearssl.org/), MIT): Portable bitslice AES, SHA, and MD5 primitives used for in-kernel crypto without `corecrypto`.
- **Sebastiano Vigna / SplitMix64** (public domain): Per-CPU non-cryptographic allocator PRNG reference.
- **Research references (reference-only, not redistributed)**: [`squeeeezy/HelioDarwin`](https://github.com/squeeeezy/HelioDarwin), [`MakrSas/ios-topaz`](https://github.com/MakrSas/ios-topaz), [`joranv1/ios-sailfish`](https://github.com/joranv1/ios-sailfish), and [`UniXNU/UniXNU`](https://github.com/UniXNU/UniXNU).
