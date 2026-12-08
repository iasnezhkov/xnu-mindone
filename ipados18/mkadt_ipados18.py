# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys

import mindone_display18_geometry as geom
import prepare
import workspace

ROOT = Path(__file__).resolve().parent

J171AP_PRODUCT_STR_DEFAULTS = {
    "product-name": "iPad (7th generation)",
    "product-description": "iPad (7th generation)",
    "artwork-device-idiom": "pad",
    "graphics-featureset-class": "APPLE3",
    "graphics-featureset-fallbacks": "APPLE3v1:APPLE2:APPLE1:GLES2,0",
    "app-macho-architecture": "arm64",
    "compatible-device-fallback": "iPad7,5",
    "chrome-identifier": "com.apple.dt.devicekit.chrome.tablet",
    "partition-style": "iOS",
    "wifi-chipset": "4355",
}

J171AP_PRODUCT_U32_DEFAULTS = {
    "activation-protocol-version": 2,
    "device-perf-memory-class": 4,
    "display-mirroring": 1,
    "exclaves-enabled": 0,
    "has-exclaves": 0,
    "medusa-overlay-app-capability": 1,
    "peek-ui-width": 346,
    "thin-bezel": 1,
    "ui-background-quality": 100,
    "ui-weather-quality": 100,
}


def ios16_sibling_root():
    for name in ("ios16", "ios-mindone"):
        cand = ROOT.parent / name
        if cand.is_dir():
            return cand
    return ROOT.parent / "ios16"


def load_ios_mkadt():
    mod_path = ios16_sibling_root() / "mkadt_mindone.py"
    spec = importlib.util.spec_from_file_location("_mindone_mkadt_ro", str(mod_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_j171ap_product_props(dtree_json_path):
    if dtree_json_path is None:
        return {}
    raw = json.loads(Path(dtree_json_path).read_text(encoding="utf-8"))
    children = raw.get("device-tree", {}).get("children", [])
    for child in children:
        if isinstance(child, dict) and "product" in child and isinstance(child["product"], dict):
            return {k: v for k, v in child["product"].items() if k != "children"}
    return {}


def set_prop(node, key, val, slot=None):
    raw = bytes(val)
    for idx, (existing_key, _, _) in enumerate(node.props):
        if existing_key == key:
            node.props[idx] = (key, raw, slot)
            return node
    node.props.append((key, raw, slot))
    return node


def find_child(node, name):
    return next((c for c in node.children if c.name == name), None)


def next_phandle(root):
    highest = 0

    def walk(node):
        nonlocal highest
        for key, val, _ in node.props:
            if key == "AAPL,phandle" and len(val) == 4:
                val_u32 = struct.unpack("<I", val)[0]
                if val_u32 > highest:
                    highest = val_u32
        for kid in node.children:
            walk(kid)

    walk(root)
    return highest + 1


def assert_no_duplicate_props(root):
    def walk(node, path):
        seen = set()
        for key, _, _ in node.props:
            if key in seen:
                raise ValueError(f"duplicate ADT property {path}/{key}")
            seen.add(key)
        for kid in node.children:
            walk(kid, f"{path}/{kid.name}" if path != "/" else f"/{kid.name}")

    walk(root, "/")


def build_ipados18_tree(
    reserved_txt_path,
    videolfb_hex_path,
    board_path=None,
    lowmem="lt4g",
    subtype=geom.PRIMARY_SUBTYPE,
    corner_px=0,
    j171ap_dtree_json=None,
    seed=None,
    with_haptics=False,
):
    if subtype not in geom.ALLOWED_SUBTYPES:
        raise ValueError(f"unsupported iPadOS 18 subtype {subtype}; expected one of {geom.ALLOWED_SUBTYPES}")
    ios = load_ios_mkadt()
    if board_path is not None:
        ios.validate_board_json(json.loads(Path(board_path).read_text(encoding="utf-8")))
    rsv_raw = Path(reserved_txt_path).read_bytes()
    lfb_raw = Path(videolfb_hex_path).read_bytes()
    rsv_entries = ios.parse_reserved_memory_txt(rsv_raw.decode("utf-8"))
    reserved = [(r["pa"], r["len"]) for r in rsv_entries]
    fb_carve = next((r["pa"], r["len"]) for r in rsv_entries if "framebuffer" in r["name"])
    lfb = ios.parse_videolfb(ios.parse_videolfb_hex(lfb_raw.decode("utf-8")))
    seed_bytes = seed if seed is not None else hashlib.sha512(b"mindone-ipados18-deterministic-seed").digest()

    root, windows = ios.build_tree(
        profile="ufs-full",
        policy=lowmem,
        reserved=reserved,
        lfb=lfb,
        fb_carve=fb_carve,
        seed=seed_bytes,
        corner_px=corner_px,
        subtype=subtype,
        with_ramdisk_slot=False,
        d22ap_product_props=None,
    )

    set_prop(root, "compatible", ios.cstr("J171AP", "iPad7,11", "ikko,mindone", "xiaomi,sweet", "mediatek,mt6789", "AppleARM"))
    set_prop(root, "model", ios.cstr("iPad7,11"))
    set_prop(root, "target-type", ios.cstr("J171"))
    set_prop(root, "target-sub-type", ios.cstr("J171AP"))

    chosen = find_child(root, "chosen")
    set_prop(chosen, "chip-id", ios.u32(0x8010))
    set_prop(chosen, "board-id", ios.u32(0x1C))
    set_prop(chosen, "display-scale", ios.u32(geom.DISPLAY_SCALE))

    ph = next_phandle(root)
    arm_io = find_child(root, "arm-io")
    if arm_io is not None:
        gpio = find_child(arm_io, "gpio")
        if gpio is not None:
            set_prop(gpio, "mode-pins", ios.u32(169, 171, 172, 173, 175, 176))
        afe = find_child(arm_io, "afe")
        if afe is not None:
            set_prop(afe, "reg", ios.io_reg(0x11210000, 0x2000) + ios.io_reg(0x11212000, 0xD000))
            set_prop(afe, "interrupts", ios.spi(234, ios.IRQ_LEVEL_HIGH))
            set_prop(afe, "sram-bytes", ios.u32(0x9C00))
            set_prop(afe, "amp-bus", ios.u32(2))
            set_prop(afe, "spk-amp", ios.u32(0x58, 0xFFFFFFFF))
        i2c2 = find_child(arm_io, "i2c2")
        if i2c2 is not None:
            set_prop(i2c2, "clock-frequency", ios.u32(400000))
        for bus_name in ("i2c5", "i2c6"):
            bus = find_child(arm_io, bus_name)
            if bus is not None and find_child(bus, "charger") is None:
                chg = bus.add("charger")
                set_prop(chg, "AAPL,phandle", ios.u32(ph))
                ph += 1
                set_prop(chg, "compatible", ios.cstr("eta,eta6965"))
                set_prop(chg, "i2c-address", ios.u32(0x6B))
        i2c7 = find_child(arm_io, "i2c7")
        if i2c7 is not None:
            set_prop(i2c7, "clock-frequency", ios.u32(400000))
            hap = find_child(i2c7, "haptic")
            if hap is not None:
                set_prop(hap, "reset-gpio", ios.u32(156))
                set_prop(hap, "irq-gpio", ios.u32(8))
                set_prop(hap, "f0-pre", ios.u32(1758))
                set_prop(hap, "cont-drv1-lvl", ios.u32(0x7F))
                set_prop(hap, "cont-brk-time", ios.u32(0x06))
                set_prop(hap, "cont-brk-gain", ios.u32(0x08))
                set_prop(hap, "d2s-gain", ios.u32(0x05))
        if find_child(arm_io, "battery") is None:
            bat = arm_io.add("battery")
            set_prop(bat, "AAPL,phandle", ios.u32(ph))
            ph += 1
            set_prop(bat, "compatible", ios.cstr("ikko,mindone-battery"))
            set_prop(bat, "charger-buses", ios.u32(5, 6))
            set_prop(bat, "charger-addr", ios.u32(0x6B))
            set_prop(bat, "design-mah", ios.u32(2200))
            set_prop(bat, "r-fg-mohm", ios.u32(10))
            set_prop(bat, "car-tune", ios.u32(101))

    prod = find_child(root, "product")
    if j171ap_dtree_json is None:
        default_dtree = workspace.output_root(ROOT) / "p0-22H390/dtree/DeviceTree.j171ap.json"
        if default_dtree.is_file():
            j171ap_dtree_json = default_dtree
    j171_props = load_j171ap_product_props(j171ap_dtree_json)
    for key, fallback in J171AP_PRODUCT_STR_DEFAULTS.items():
        val = j171_props.get(key, fallback)
        set_prop(prod, key, ios.cstr(str(val)))
    for key, fallback in J171AP_PRODUCT_U32_DEFAULTS.items():
        val = j171_props.get(key, fallback)
        if isinstance(val, int):
            set_prop(prod, key, ios.u32(val))
        else:
            set_prop(prod, key, ios.u32(fallback))
    set_prop(prod, "artwork-display-gamut", ios.cstr("sRGB"))
    set_prop(prod, "artwork-scale-factor", ios.u32(geom.DISPLAY_SCALE))
    set_prop(prod, "artwork-device-subtype", ios.u32(subtype))
    set_prop(prod, "display-corner-radius", ios.u32(corner_px, 2) if corner_px else ios.u32(0, 1))
    if with_haptics:
        set_prop(prod, "haptics", ios.u32(1))
        if find_child(prod, "haptics") is None:
            phap = prod.add("haptics")
            set_prop(phap, "AAPL,phandle", ios.u32(ph))
            ph += 1
            set_prop(phap, "closed-loop", ios.u32(1))
            set_prop(phap, "supports-3rd-party-haptics", ios.u32(1))
    buttons = find_child(root, "buttons")
    if buttons is not None:
        set_prop(buttons, "home-button-type", ios.u32(2))

    assert_no_duplicate_props(root)
    ios.audit_tree_denylist(root)
    blob, slots = ios.serialize(root)
    parsed, end_off = ios.parse(blob)
    if end_off != len(blob):
        raise ValueError(f"ADT round-trip length mismatch: {end_off} != {len(blob)}")

    return blob, {
        "schema": "mindone-ipados18-adt-receipt/1",
        "model": "iPad7,11",
        "board": "J171AP",
        "chip_id": "0x8010",
        "board_id": "0x1c",
        "display_scale": geom.DISPLAY_SCALE,
        "subtype": subtype,
        "corner_px": corner_px,
        "lowmem_policy": lowmem,
        "lowmem_count": len(windows),
        "lowmem_total_mib": sum(ln for _, ln in windows) // (1024 * 1024),
        "adt_bytes": len(blob),
        "adt_sha256": hashlib.sha256(blob).hexdigest(),
        "slot_count": len(slots),
        "j171ap_product_props_loaded": bool(j171_props),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Generate iPadOS 18.7 (iPad7,11 / J171AP) ADT for iKKO MindOne."
    )
    parser.add_argument("--reserved-txt", required=True)
    parser.add_argument("--videolfb-hex", required=True)
    parser.add_argument("--board", default=str(ios16_sibling_root() / "board.json"))
    parser.add_argument("--lowmem", choices=["none", "lt4g", "below_rk1"], default="lt4g")
    parser.add_argument("--subtype", type=int, default=geom.PRIMARY_SUBTYPE)
    parser.add_argument("--corner-px", type=int, default=0)
    parser.add_argument("--j171ap-dtree-json")
    parser.add_argument("--with-haptics", action="store_true")
    parser.add_argument("--out-dir", default=str(workspace.output_root(ROOT) / "exp_boot"))
    args = parser.parse_args()

    blob, receipt = build_ipados18_tree(
        reserved_txt_path=args.reserved_txt,
        videolfb_hex_path=args.videolfb_hex,
        board_path=args.board,
        lowmem=args.lowmem,
        subtype=args.subtype,
        corner_px=args.corner_px,
        j171ap_dtree_json=args.j171ap_dtree_json,
        with_haptics=args.with_haptics,
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    adt_path = out_dir / f"device-tree.mindone.ipados18.{args.subtype}.{args.lowmem}.adt"
    adt_path.write_bytes(blob)
    receipt["adt_path"] = str(adt_path)
    prepare.write_json(out_dir / f"receipt.ipados18.{args.subtype}.{args.lowmem}.json", receipt)
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as error:
        print("error: " + str(error), file=sys.stderr)
        sys.exit(1)
