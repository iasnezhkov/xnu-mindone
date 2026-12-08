# iOS 16 (`xnu-8796.141.3`) on iKKO MindOne (MT6789)

Plain-`arm64` (`cpusubtype == 0`, no PAC) port of **XNU `xnu-8796.141.3`** (Darwin 22.6.0, `macos-135`) and **iOS 16.7.x** (`iPhone10,3` / `D22AP` userland, user-supplied IPSW) for the iKKO MindOne (`MT6789` / Helio G99, 1080x1240 square AMOLED, Mali-G57 MC2 `0x9093`).

## Components

- `upstream.lock.json`, `sources.py`, `prepare.py`, `workspace.py`: SHA-256 locked `macos-135` Apple OSS sources, `dipa-studio/ios-sweet`, `Nik300/ios-viva`, `Nik300/viva-gpu`, `yechenan/data-a-live`, `blacktop/darwin-xnu-build`, and BearSSL. Optional external APFS SSD workspace support via `workspace.py`.
- `xnu_build.py`: Zero-VM, zero-KDK Xcode host build for the `xnu-8796.141.3` bootstrap toolchain (`mig`, `ctf*`, `libfirehose_kernel.a`) and plain-`arm64` `DEVELOPMENT ARM64 SWEET` kernels combining `ios-sweet`, `ios-viva`, `data-a-live` patch `0333`, and the 22 MindOne patches in `patches/`.
- `patches/01..22`: MindOne MT6789 kernel drivers and fixes:
  - UFS LUN 2 (`0x11270000`, HS-G3, IRQ 169, 8-slot QD) and read-write HFS+ root
  - USB MUSB + TPHY v2 (`viva-link` ECM debug/control and host-mode DRD)
  - GICv3, EINT, GPIO, PWRAP, MT6366 PMIC, and RTC (`IORTC`)
  - CST66xx capacitive touch (`I2C0@0x58`), PMIC keys, and Hall sensor
  - Mali-G57 MC2 (`VivaGPUAccelerator`) speaking over the MIT-licensed IOKit UAPI header (`viva_gpu_uapi.h`)
  - Native 1080x1240 `@2x` (`540x620 pt`) AMOLED display (`SD5302H`), OVL0/DSI0 zero-copy `<4 GiB` scanout pool, `SwapWait`, and critical vsync timer
  - 8-core PSCI SMP (6x Cortex-A55 + 2x Cortex-A76) and MT6789 CPUFreq/DVFS governor
  - MT6631 CONNSYS SOC2_2 Wi-Fi (`viva_wifi` / `viva_wlan` / `viva_wpa`, 1SS TX STA record fix)
  - Physical Kumi USB HID keyboard support (`viva_usb_host`) and dynamic software keyboard toggle
  - Speaker audio (`VivaAudio`: MT6789 AFE + MT6366 + AW87391/AW87339; pairs with upstream `ios-viva` userspace `VivaAudio.driver`)
- `viva_gpu_build.py`: Builds `Nik300/viva-gpu` (Mesa Panfrost + `VivaMTLDriver.bundle`, GPL-3.0-or-later with Section 7(b) attribution) as a separate userspace Metal plug-in bundle with `moraea-glass*` stripped and verified absent.
- `board.json` + `mkadt_mindone.py` + `mindone_display_geometry.py`: Verified MindOne hardware map, `D22AP` ADT generator (11 `<4 GiB` lowmem windows), and square-display geometry calculator.
- `native/`: Freestanding ARM64 `bootcore.c` (`boot_args` ABI probe + host ASan/UBSan tests) and zero-UIKit-link `MindOneDisplay.m` runtime UI layout/wallpaper adaptation dylib.
- `rootfs_prepare.py`: Offline HFS+ rootfs pipeline for a user-supplied iOS 16 IPSW (verifies plain-`arm64`, installs `VivaMTLDriver.bundle` + GPLv3 §7(b) `NOTICE` + `MindOneDisplay.dylib`).
- `bringup_wave2b.py`, `install_ipa.py`, `demo/`: USB bring-up staging helper (including `launchd.plist` daemon registration), plain-`arm64` IPA signer/installer, `MindOneDemo.app`, `lsreg`, and `seed_logd`.
- `qemu_xnu.py`: Host QEMU verification on `cortex-a55` and `cortex-a76`.

## Build and Test

Use Python 3.12+ on macOS with Xcode Command Line Tools. From this directory (`ios16/`):

```bash
python3 prepare.py doctor
python3 prepare.py public-check
python3 -m unittest discover -s . -p 'test_*.py' -v

python3 prepare.py fetch
python3 prepare.py build-init
python3 prepare.py verify-init out/ram-init/init.macho

python3 sources.py fetch
python3 sources.py verify
python3 sources.py probe-iig
python3 sources.py build-core

python3 xnu_build.py toolchain
python3 xnu_build.py kernel
python3 viva_gpu_build.py
```

Optional external SSD storage for heavy caches and build outputs:

```bash
python3 workspace.py configure "$IOS_WORKSPACE"
python3 workspace.py require
```

## Sources and Licensing

Original host code and MindOne tooling are MIT-licensed (`LICENSE`). Upstream Apple OSS packages (`xnu-8796.141.3`, `hfs`, `libpthread`, etc.) remain under APSL-2.0, `ios-sweet` and `ios-viva` under MIT, BearSSL under MIT, and `viva-gpu` under GPL-3.0-or-later with Section 7(b) attribution (`viva-gpu by Nicola Leone Ciardi - https://github.com/Nik300/viva-gpu`). See `NOTICE` and the repository root `NOTICE` for full third-party terms.

Proprietary Apple IPSW/KDK/Xcode inputs and MediaTek Wi-Fi firmware binaries are user-supplied locally and are never committed or exported.
