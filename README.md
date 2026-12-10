<div align="center">

# xnu-mindone

**Experimental plain-`arm64` XNU / Darwin (iOS 16 &amp; iPadOS 18) bring-up patches and clean-room tooling for the iKKO MindOne.**

<p>
  <img alt="XNU" src="https://img.shields.io/badge/XNU-8796%20%7C%2011417-2d4a6b?style=flat-square&labelColor=18181b">
  <img alt="Target" src="https://img.shields.io/badge/target-MT6789%20%2F%20Mali--G57%20MC2-27272a?style=flat-square&labelColor=18181b">
  <img alt="Host" src="https://img.shields.io/badge/host-macOS%20Xcode%20(zero--KDK)-27272a?style=flat-square&labelColor=18181b">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT%20%2F%20APSL--2.0-27272a?style=flat-square&labelColor=18181b"></a>
</p>

<p>
  <a href="#status">Hardware Status</a>
  &nbsp;&middot;&nbsp;
  <a href="ios16/README.md">iOS 16 Track</a>
  &nbsp;&middot;&nbsp;
  <a href="ipados18/README.md">iPadOS 18 Track</a>
  &nbsp;&middot;&nbsp;
  <a href="#license--architectural-boundaries">License Boundaries</a>
  &nbsp;&middot;&nbsp;
  <a href="#credits--upstream-projects">Credits</a>
</p>

</div>

> [!IMPORTANT]
> **No proprietary files included.** This repository holds only original scripts, clean-room
> tooling, display shims, tests, and source patches. It never redistributes Apple IPSW, DMG, AEA,
> `dyld_shared_cache`, `DeviceTree.im4p`, `Assets.car`, rootfs images, KDK/SDK files, or MediaTek
> vendor firmware blobs. Supply your own lawfully obtained copies locally outside version control.

## Layout

| Track | Kernel &amp; OS target | Entry guide |
|---|---|---|
| [`ios16/`](ios16/) | Plain-`arm64` `xnu-8796.141.3` (Darwin 22.6.0) + iOS 16.7.x (`iPhone10,3` / `D22AP`) | [ios16/README.md](ios16/README.md) |
| [`ipados18/`](ipados18/) | Standalone plain-`arm64` `xnu-11417.140.69` (Darwin 24.6.0) + iPadOS 18.7.12 (`22H390`, `iPad7,11` / `J171AP`) | [ipados18/README.md](ipados18/README.md) |

## Status

| Area | `ios16/` (`xnu-8796.141.3`) | `ipados18/` (`xnu-11417.140.69`) |
|---|---|---|
| **Host XNU build** | Working on macOS with Xcode (no VM, no KDK) | Working on macOS with Xcode (no VM, no KDK) |
| **QEMU verification** | Passes `cortex-a55` / `cortex-a76` to PID 1 | Passes 4-case matrix (`cortex-a55` / `cortex-a76`, 4 GiB and 7 GiB highmem) to PID 1 |
| **Real MindOne boot** | Boots to iOS 16 SpringBoard on UFS LUN 2 HFS+ root | Boots to live iPadOS 18.7.12 (`22H390`) SpringBoard GUI on UFS LUN 2 HFS+ root (`HS-G3/3 x2` + IRQ 169, 8-core SMP, Settings launches cleanly) |
| **Display &amp; UI** | Native 1080x1240 `@2x` (`540x620 pt`) OVL0/DSI0 zero-copy `<4 GiB` scanout pool, `SwapWait`, `MindOneDisplay.dylib` | Native 1080x1240 `@2x` (`540x620 pt`) 91 Hz zero-copy `<4 GiB` OVL0/DSI0 scanout pool + `SwapWait`, iOS 18 12-byte `IOSurface` wire ABI, `MindOneDisplay18.dylib` |
| **Touch &amp; buttons** | CST66xx capacitive touch (`I2C0@0x58`), PMIC keys, Hall sensor | CST66xx touch, PMIC keys, Hall sensor active on `xnu-11417` (`p1-mindone` patches) |
| **GPU (Metal)** | Mali-G57 MC2 `VivaGPUAccelerator` + separate userspace `VivaMTLDriver.bundle` (`viva-gpu`) | Mali-G57 MC2 Metal 3.2 / `Apple3` `VivaMTLDriver.bundle` (opaque-pointer LLVM, limits parser, residency/log-state and `_MTL*` SPI overrides) live on hardware (0 GPU/MMU faults) |
| **Wi-Fi** | MT6631 CONNSYS SOC2_2 (`viva_wifi` / `viva_wlan` / `viva_wpa`, 1SS TX STA record fix; user-supplied firmware) | Ported with 1SS TX STA record fix |
| **Audio** | `VivaAudio` kernel driver (MT6789 AFE + MT6366 + AW87391/AW87339) paired with upstream `ios-viva` `VivaAudio.driver` | Not yet ported to `xnu-11417` |
| **Physical keyboard** | Kumi USB HID host support (`viva_usb_host`) + dynamic software keyboard toggle | USB host + HID kernel patches ported; floating keyboard fallback in `MindOneDisplay18.m` |
| **Apps &amp; rootfs** | `MindOneDemo.app`, `lsreg`, and `install_ipa.py` for plain-`arm64` IPA signing/install | Offline HFS+ rootfs pipeline (`rootfs_prepare.py`) ready for user-supplied `22H390` IPSW |

## Requirements

- **Host:** macOS (Apple Silicon recommended) with Xcode, Command Line Tools, and Python 3.12+.
- **Optional Homebrew tools:** `qemu` (`qemu-system-aarch64`), `llvm` / `meson` / `ninja` (for
  `viva-gpu` / Mesa Panfrost), and `blacktop/ipsw` (for unpacking local IPSW/AEA archives).
- **Local user-supplied inputs (outside Git):** target Apple IPSW (`iPhone10,3` iOS 16.7.x or
  `iPad7,11` iPadOS 18.7.12 `22H390`), MT6789 CONNSYS Wi-Fi firmware extracted from your own phone,
  and a compatible ARM64 chainloader that boots `SWEETXNU` payloads with `boot_args`.

## Quick start

Upstream open-source archives are fetched and verified by commit SHA and SHA-256 from
`upstream.lock.json` into gitignored `.cache/` directories; outputs stay in gitignored `out/`.

<details>
<summary><strong>Build commands: iOS 16 (<code>ios16/</code>, XNU 8796)</strong></summary>

```bash
cd ios16

python3 prepare.py doctor
python3 prepare.py public-check
python3 -m unittest discover -s . -p 'test_*.py' -v

python3 prepare.py fetch
python3 prepare.py build-init
python3 sources.py fetch
python3 sources.py verify
python3 sources.py probe-iig
python3 sources.py build-core

python3 xnu_build.py toolchain
python3 xnu_build.py kernel
python3 viva_gpu_build.py
```

See [`ios16/README.md`](ios16/README.md) for ADT generation (`mkadt_mindone.py`), offline rootfs
staging (`rootfs_prepare.py`), USB bring-up (`bringup_wave2b.py`), and IPA installation
(`install_ipa.py`).

</details>

<details>
<summary><strong>Build commands: iPadOS 18 (<code>ipados18/</code>, XNU 11417 + QEMU matrix)</strong></summary>

```bash
cd ipados18

python3 prepare.py doctor
python3 prepare.py public-check
python3 -m unittest discover -s tests -v

python3 sources.py fetch
python3 sources.py probe-iig
python3 sources.py build-core
python3 prepare.py build-init

python3 xnu_build.py toolchain --profile xcode27
python3 xnu_build.py kernel --profile p0-ram --toolchain-profile xcode27 --patch-set p0-ram --jobs 6
python3 qemu_test.py --kernel out/xnu-kernel/p0-ram/dst/System/Library/Kernels/kernel.development.sweet \
  --init out/ram-init/init.macho --matrix --secs 60
```

See [`ipados18/README.md`](ipados18/README.md) for `p1-mindone` kernel builds, Metal 3.2
`gpu/viva_gpu_build.py`, `ipsw_p0.py`, `mkadt_ipados18.py`, `pack_sweetxnu_v2.py`, and
`rootfs_prepare.py`.

</details>

## License &amp; architectural boundaries

- Original build scripts, ADT/geometry tools, display adaptation shims, demo sources, and tests are
  licensed under the **MIT License** ([`LICENSE`](LICENSE)).
- Kernel patches under `ios16/patches/` and `ipados18/patches/` modify or extend **APSL-2.0** Apple
  Open Source components (`xnu`, `hfs`, `libpthread`, `IOHIDFamily` headers), which retain their
  original licenses and copyright notices.
- **GPU userspace boundary (GPLv3 + Section 7(b)):** `viva-gpu` (`VivaMTLDriver.bundle`) is licensed
  under **GNU GPL v3.0 or later with the Section 7(b) additional attribution term** (`viva-gpu by
  Nicola Leone Ciardi - https://github.com/Nik300/viva-gpu`). It builds and installs strictly as a
  separate userspace Metal plug-in bundle communicating with the kernel only over the MIT-licensed
  IOKit UAPI header (`viva_gpu_uapi.h`). No GPLv3 code is compiled or statically linked into
  APSL-2.0 XNU. Third-party `moraea-glass*` shaders are stripped at staging time and rejected by
  automated checks. The five patches in [`ipados18/gpu/patches/`](ipados18/gpu/patches/) produce a
  clearly marked modified version of `viva-gpu` for iPadOS 18 / MT6789.

Full third-party notices and per-component license details are in [`NOTICE`](NOTICE).

## Credits &amp; upstream projects

- **dipa-studio / `ios-sweet`** ([`dipa-studio/ios-sweet`](https://github.com/dipa-studio/ios-sweet), MIT): Foundational plain-`arm64` XNU `SWEET` port, early console, `sweet-init.S`, `mkinit.py`, and `pthread`/`HFS`/`mockfs`/`AMFI` bring-up patches.
- **Nik300 / dipa-studio / `ios-viva`** ([`Nik300/ios-viva`](https://github.com/Nik300/ios-viva) / [`dipa-studio/ios-viva`](https://github.com/dipa-studio/ios-viva), branch `viva`, MIT; XNU patches extend APSL-2.0 XNU): MT6781 XNU driver stack, `viva-link`, `VivaAudio` userspace driver, and Wi-Fi/USB/PMIC/GPU kernel framework adapted here to `MT6789`.
- **Nicola Leone Ciardi / `viva-gpu`**: `viva-gpu by Nicola Leone Ciardi - https://github.com/Nik300/viva-gpu` (mirrored at [`dipa-studio/viva-gpu`](https://github.com/dipa-studio/viva-gpu), GPL-3.0-or-later with Section 7(b) attribution term), plus its MIT/BSD/Apache components: **Mesa 3D** (Gallium Panfrost and Valhall compiler), **libdrm** UAPI headers, and **Arm Ltd.** Valhall ISA XML description.
- **yechenan / `data-a-live`** ([`yechenan/data-a-live`](https://github.com/yechenan/data-a-live), APSL-2.0 / MIT): `xnu/patches/0333-iokitcpp-kernel-content.patch` for modern Xcode `iig` compatibility on XNU 8796.
- **blacktop &amp; pwn0sec / `darwin-xnu-build`** ([`blacktop/darwin-xnu-build`](https://github.com/blacktop/darwin-xnu-build) / [`pwn0sec/darwin-xnu-build`](https://github.com/pwn0sec/darwin-xnu-build), MIT): Host XNU bootstrap and toolchain reference.
- **Apple Open Source** ([`apple-oss-distributions`](https://github.com/apple-oss-distributions), APSL-2.0): `xnu` (`8796.141.3`, `11417.140.69`), `hfs`, `libpthread`, `libdispatch`, `Libsystem`, `libplatform`, `bootstrap_cmds`, `dtrace`, `AvailabilityVersions`, `distribution-macOS`, and `IOHIDFamily` headers.
- **Thomas Pornin / BearSSL** ([`bearssl.org`](https://www.bearssl.org/), MIT): Portable bitslice AES, SHA, and MD5 primitives for in-kernel crypto without `corecrypto`.
- **Sebastiano Vigna / SplitMix64** (public domain): Per-CPU non-cryptographic allocator PRNG reference.
- **Research references (reference-only, not redistributed):** [`squeeeezy/HelioDarwin`](https://github.com/squeeeezy/HelioDarwin), [`MakrSas/ios-topaz`](https://github.com/MakrSas/ios-topaz), [`joranv1/ios-sailfish`](https://github.com/joranv1/ios-sailfish), and [`UniXNU/UniXNU`](https://github.com/UniXNU/UniXNU).
