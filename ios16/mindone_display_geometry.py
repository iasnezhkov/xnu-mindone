#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

PANEL_PX = (1080, 1240)
PANEL_MM = (67.06, 77.00)
PANEL_UM = (67060, 77000)
STRIDE = 4352
DOT_PITCH = 409
REFRESH_MODES_HZ = (60, 96)
TOUCH_MAX = (1080, 1240)
TOUCH_CONTACTS = 5
TOUCH_EDGE_PX = 48
BARS = {"status": 20.0, "nav": 44.0, "tab": 49.0, "keys": 216.0, "quicktype": 44.0}
HOME = {"height": 5.0, "gap": 8.0, "clearance": 8.0}
REF = {
    "iPhone8": 2 * 25.4 / 326,
    "iPhoneX": 3 * 25.4 / 458,
    "iPhone12mini": 1080 / 375 * 25.4 / 476,
    "iPhone14ProMax": 3 * 25.4 / 460,
}
BODY = (
    ("UICTContentSizeCategoryL", 17),
    ("UICTContentSizeCategoryXL", 19),
    ("UICTContentSizeCategoryXXL", 21),
    ("UICTContentSizeCategoryXXXL", 23),
)
KB_FAMILIES = (
    (768, "Wildcat-Portrait"),
    (414, "iPhone-PortraitTruffle"),
    (375, "iPhone-PortraitChoco"),
    (320, "iPhone-Portrait"),
)
KB_DERIVED = ((320, 693), (360, 780), (390, 844), (393, 852), (428, 926), (430, 932))
KB_DAT = {
    "iPhone-PortraitTruffle": (414.0, 226.0),
    "iPhone-PortraitChoco": (375.0, 216.0),
    "iPhone-Portrait": (320.0, 216.0),
}
KB_DERIVED_TARGET_PORTRAIT = (430.0, 932.0)
KB_DERIVED_TARGET_LANDSCAPE = (932.0, 430.0)
CC_UNITS = 21
CC_CANDIDATES = (
    ("stock", 4, 72, 15, True),
    ("wide-gutter", 4, 72, 24, True),
    ("parity", 4, 96, 20, True),
    ("fit4", 4, 78, 16, True),
    ("fit5", 5, 84, 16, False),
)
CC_PREFERENCE_OBJC = ("fit4",)
CC_PREFERENCE_ALL = ("fit5", "fit4")
GRID_PROFILES = (
    ("phone4x4", 4, 4, 76, 44, 4),
    ("dense5x4", 5, 4, 76, 26, 5),
    ("compact5x5", 5, 5, 60, 26, 5),
)
CLASSIC = (
    ("375x667", 3, 375, 667),
    ("375x812", 5, 375, 812),
    ("320x568", None, 320, 568),
    ("414x736", None, 414, 736),
)
SUBTYPES = (568, 569, 570, 1792, 2224, 2340, 2360, 2387, 2388, 2436, 2532, 2556, 2688, 2732, 2778, 2796)
ISLAND_SUBTYPES = (2556, 2796)
DEFAULT_SUBTYPE = 2436


def r(x, n=3):
    return round(x, n)


def px_per_mm():
    return PANEL_PX[0] / PANEL_MM[0], PANEL_PX[1] / PANEL_MM[1]


def mm_per_pt(scale):
    ax, ay = px_per_mm()
    return scale / ((ax + ay) / 2)


def bottom_inset():
    return HOME["gap"] + HOME["height"] + HOME["clearance"]


def fixed_16_16_mm(mm_hundredths):
    return (mm_hundredths * 65536) // 100


def panel_block():
    ax, ay = px_per_mm()
    diag_mm = math.hypot(*PANEL_MM)
    return {
        "px": list(PANEL_PX),
        "mm": list(PANEL_MM),
        "um": list(PANEL_UM),
        "stride_bytes": STRIDE,
        "stride_px": STRIDE // 4,
        "stride_aligned_64": STRIDE % 64 == 0 and STRIDE >= PANEL_PX[0] * 4,
        "refresh_modes_hz": list(REFRESH_MODES_HZ),
        "ppi_x": r(ax * 25.4, 2),
        "ppi_y": r(ay * 25.4, 2),
        "ppi_diag": r(math.hypot(*PANEL_PX) / (diag_mm / 25.4), 2),
        "diag_in": r(diag_mm / 25.4),
        "aspect": r(PANEL_PX[0] / PANEL_PX[1], 4),
    }


def scale_block():
    out = []
    b = bottom_inset()
    for name, scale, render in (("2x", 2.0, 2.0), ("3x", 3.0, 3.0), ("native2.5", 2.5, 3.0)):
        w, h = PANEL_PX[0] / scale, PANEL_PX[1] / scale
        k = mm_per_pt(scale)
        browse = h - BARS["status"] - BARS["nav"] - BARS["tab"] - b
        typing = h - BARS["status"] - BARS["nav"] - BARS["keys"] - BARS["quicktype"] - b
        out.append({
            "mode": name,
            "points": [r(w, 2), r(h, 2)],
            "integral": w.is_integer() and h.is_integer(),
            "render_px": [round(w * render), round(h * render)],
            "needs_scaler": render != scale,
            "mm_per_pt": r(k, 4),
            "vs_iphone8": r(k / REF["iPhone8"]),
            "target44_mm": r(44 * k, 2),
            "body17_mm": r(17 * k, 2),
            "browse_pt": r(browse, 1),
            "browse_pct": r(100 * browse / h, 1),
            "typing_pt": r(typing, 1),
            "typing_pct": r(100 * typing / h, 1),
        })
    return out


def type_block():
    k = mm_per_pt(2.0)
    target = 17 * REF["iPhone8"]
    rows = [
        {"category": c, "body_pt": p, "body_mm": r(p * k, 2), "vs_iphone8_body": r(p * k / target)}
        for c, p in BODY
    ]
    return {
        "iphone8_body_mm": r(target, 2),
        "categories": rows,
        "recommended": "UICTContentSizeCategoryXL",
        "parity": "UICTContentSizeCategoryXXL",
    }


def status_block(w):
    split = "_UIStatusBarVisualProvider_DynamicSplit"
    return {
        "shape": None,
        "provider": "_UIStatusBarVisualProvider_LegacyPhone",
        "height": BARS["status"],
        "fallback_a": {
            "provider": split if w > 393 else split + "Medium",
            "height": 53.67,
            "safe_top": 54.0,
            "cost_pt": r(53.67 - BARS["status"], 2),
        },
        "rejected": {
            "provider": "_UIStatusBarVisualProvider_Split",
            "reason": "origin.y 0 and width absent from table",
        },
    }


def safe_block(w, h):
    b = bottom_inset()
    return {
        "portrait": {"top": BARS["status"], "left": 0.0, "bottom": b, "right": 0.0},
        "landscape": {"top": 0.0, "left": 0.0, "bottom": b, "right": 0.0},
        "periphery": {"top": 0.0, "left": 0.0, "bottom": 0.0, "right": 0.0},
        "home_indicator": {
            "width_parity": r(134 * REF["iPhoneX"] / mm_per_pt(2.0), 1),
            "height": HOME["height"],
            "bottom_gap": HOME["gap"],
        },
        "layout_margin": 20.0,
        "control_center_zone_x": [r(w * 2 / 3, 1), w],
    }


def keyboard_block(w, h):
    minor = min(w, h)
    family = next(n for t, n in KB_FAMILIES if minor >= t)
    dat_w, dat_h = KB_DAT.get(family, (minor, BARS["keys"]))
    derived = any(abs(w - a) < 0.5 and abs(h - b) < 0.5 for a, b in KB_DERIVED)
    k = mm_per_pt(2.0)
    return {
        "family": family,
        "derived_match": derived,
        "reference_size_map": {
            "portrait": list(KB_DERIVED_TARGET_PORTRAIT),
            "landscape": list(KB_DERIVED_TARGET_LANDSCAPE),
        },
        "unhooked": {
            "width": dat_w,
            "height": dat_h,
            "pillar_each": r((w - dat_w) / 2, 1),
            "height_pct": r(100 * dat_h / h, 1),
        },
        "hooked_portrait": {
            "width": w,
            "height": BARS["keys"],
            "sx": r(w / dat_w, 4),
            "sy": r(BARS["keys"] / dat_h, 4),
            "row_mm": r(BARS["keys"] / 4 * k, 2),
            "key_pitch_mm": r(w / 10 * k, 2),
        },
        "hooked_landscape": {"width": h, "height": 162.0},
        "bottom_band_max": bottom_inset(),
        "process_scope": "SpringBoard and all UIKit app processes via MindOneDisplay.dylib",
    }


def cc_block(w, h):
    k = mm_per_pt(2.0)
    header, bottom = 48.0, 24.0
    avail = h - header - bottom
    rows_out = []
    for name, n, i, g, objc_only in CC_CANDIDATES:
        m = (w - n * i - (n - 1) * g) / 2
        rows = math.ceil(CC_UNITS / n)
        grid_h = rows * i + (rows - 1) * g
        rows_out.append({
            "name": name,
            "columns": n,
            "item": i,
            "gutter": g,
            "margin": r(m, 1),
            "grid_w": n * i + (n - 1) * g,
            "rows": rows,
            "grid_h": grid_h,
            "objc_hookable": objc_only,
            "fits": grid_h <= avail and m >= 24,
            "item_mm": r(i * k, 2),
            "gutter_mm": r(g * k, 2),
            "margin_mm": r(m * k, 2),
        })
    pick_objc = next(c for p in CC_PREFERENCE_OBJC for c in rows_out if c["name"] == p and c["fits"])
    pick_all = next(c for p in CC_PREFERENCE_ALL for c in rows_out if c["name"] == p and c["fits"])
    return {
        "header": header,
        "bottom": bottom,
        "available_h": avail,
        "candidates": rows_out,
        "recommended": pick_objc["name"],
        "recommended_5col": pick_all["name"],
        "fallback": "fit4",
    }


def grid_block(w, h):
    k = mm_per_pt(2.0)
    dots, label, top = 28.0, 20.0, 12.0
    out = []
    for name, cols, rows, icon, side, dock in GRID_PROFILES:
        dock_area = icon + 34.0
        area = h - BARS["status"] - dots - dock_area
        cell = icon + label
        hgap = (w - 2 * side - cols * icon) / (cols - 1)
        vgap = (area - 2 * top - rows * cell) / (rows - 1)
        out.append({
            "name": name,
            "columns": cols,
            "rows": rows,
            "icon": icon,
            "icon_mm": r(icon * k, 2),
            "side_inset": side,
            "h_gap": r(hgap, 2),
            "v_gap": r(vgap, 2),
            "top_inset": top,
            "dock_columns": dock,
            "dock_area": dock_area,
            "grid_area": area,
            "icon_scale_vs_60": r(icon / 60, 4),
            "fits": vgap >= 8 and hgap >= 16,
        })
    return {"profiles": out, "recommended": "phone4x4", "optional": "dense5x4"}


def classic_block(w, h):
    out = []
    for name, enum, cw, ch in CLASSIC:
        s = min(w / cw, h / ch)
        fw, fh = cw * s, ch * s
        out.append({
            "size": name,
            "enum": enum,
            "scale": r(s, 6),
            "fit_pt": [r(fw), r(fh)],
            "fit_px": [r(fw * 2, 2), r(fh * 2, 2)],
            "pillar_pt": r((w - fw) / 2),
            "pillar_px_each": r(w - fw, 2),
            "area_pct": r(100 * fw * fh / (w * h), 2),
            "upscale": s > 1,
        })
    return {"modes": out, "native_rule": "usesSplashBoard gives 0", "legacy_mode": 3}


def mg_block(scale):
    w, h = PANEL_PX
    key = (w << 40) | (h << 24) | (scale << 16) | DOT_PITCH
    return {
        "main-screen-width": w,
        "main-screen-height": h,
        "main-screen-scale": scale,
        "main-screen-pitch": DOT_PITCH,
        "screen_class_key": hex(key),
        "screen_class": -1,
    }


def adt_block(subtype, corner_px):
    if subtype not in SUBTYPES:
        raise ValueError(f"artwork-device-subtype {subtype} not in whitelist")
    if subtype in ISLAND_SUBTYPES:
        raise ValueError(f"artwork-device-subtype {subtype} enables island paths")
    if corner_px < 0 or corner_px > 200:
        raise ValueError(f"corner-radius-px {corner_px} out of range 0..200")
    corner = [corner_px, 2] if corner_px else [0, 1]
    return {
        "/arm-io/disp0/canvas-width": PANEL_PX[0],
        "/arm-io/disp0/canvas-height": PANEL_PX[1],
        "/chosen/display-scale": 2,
        "/product/artwork-scale-factor": 2,
        "/product/artwork-device-subtype": subtype,
        "/product/display-corner-radius": corner,
        "corner_radius_pt": corner[0] / corner[1],
        "corner_radius_source": "measured" if corner_px else "unmeasured",
        "boot-args": "sweetfb_native=1",
    }


def kernel_block():
    return {
        "SweetFramebuffer": {
            "width": PANEL_PX[0],
            "height": PANEL_PX[1],
            "stride": STRIDE,
            "format": "BGRA8888",
            "fDotPitch": DOT_PITCH,
            "scale": 2,
            "subtype": DEFAULT_SUBTYPE,
        },
        "SweetHID": {
            "SurfaceWidth_mm": PANEL_MM[0],
            "SurfaceHeight_mm": PANEL_MM[1],
            "SurfaceWidth_16_16": fixed_16_16_mm(round(PANEL_MM[0] * 100)),
            "SurfaceHeight_16_16": fixed_16_16_mm(round(PANEL_MM[1] * 100)),
            "x_range": TOUCH_MAX[0],
            "y_range": TOUCH_MAX[1],
            "edge_px": TOUCH_EDGE_PX,
            "divisor": 1,
            "contacts": TOUCH_CONTACTS,
        },
    }


def check(doc):
    p = doc["panel"]
    cc = doc["control_center"]
    pick = next(c for c in cc["candidates"] if c["name"] == cc["recommended"])
    grid = doc["home_screen"]
    kb = doc["keyboard"]
    sa = doc["safe_area"]
    adt = doc["adt"]
    errors = [
        m
        for ok, m in (
            (p["stride_aligned_64"], "stride"),
            (abs(p["ppi_diag"] - DOT_PITCH) < 0.5, "ppi"),
            (doc["points"] == [540.0, 620.0], "points"),
            (doc["status_bar"]["shape"] is None, "notchless shape"),
            (sa["portrait"]["top"] == 20.0 and sa["portrait"]["bottom"] == 21.0, "safe_area"),
            (tuple(kb["reference_size_map"]["portrait"]) in KB_DERIVED, "keyboard derived target"),
            (abs(2 * pick["margin"] + pick["grid_w"] - doc["points"][0]) < 1e-6, "cc symmetry"),
            (pick["fits"] and pick["objc_hookable"], "cc fit"),
            (all(x["fits"] for x in grid["profiles"] if x["name"] == grid["recommended"]), "grid"),
            (kb["hooked_portrait"]["height"] / doc["points"][1] < 0.4, "keyboard height"),
            (adt["/product/artwork-device-subtype"] not in ISLAND_SUBTYPES, "island subtype"),
        )
        if not ok
    ]
    if errors:
        raise ValueError("geometry check failed: " + ", ".join(errors))


def build_geometry(subtype=DEFAULT_SUBTYPE, corner_radius_px=0):
    w, h = PANEL_PX[0] / 2, PANEL_PX[1] / 2
    doc = {
        "schema": 1,
        "device": "iKKO MindOne",
        "points": [w, h],
        "panel": panel_block(),
        "scale": scale_block(),
        "dynamic_type": type_block(),
        "status_bar": status_block(w),
        "safe_area": safe_block(w, h),
        "keyboard": keyboard_block(w, h),
        "control_center": cc_block(w, h),
        "home_screen": grid_block(w, h),
        "classic": classic_block(w, h),
        "mobilegestalt": mg_block(2),
        "adt": adt_block(subtype, corner_radius_px),
        "kernel": kernel_block(),
    }
    check(doc)
    return doc


def geometry(args):
    try:
        doc = build_geometry(args.subtype, args.corner_radius_px)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    payload = json.dumps(doc, indent=2) + "\n"
    if args.out == "-":
        sys.stdout.write(payload)
    else:
        Path(args.out).write_text(payload)


def car_audit(args):
    root = Path(args.rootfs)
    report = {"files": 0, "renditions": 0, "subtypes": {}}
    names = {}
    for car in sorted(root.rglob("*.car")):
        if car.is_symlink() or not car.is_file():
            continue
        res = subprocess.run(["xcrun", "assetutil", "--info", str(car)], capture_output=True, text=True)
        if res.returncode != 0:
            continue
        try:
            items = json.loads(res.stdout)
        except json.JSONDecodeError:
            continue
        if not isinstance(items, list):
            continue
        report["files"] += 1
        for it in items:
            if not isinstance(it, dict) or not it.get("Name"):
                continue
            report["renditions"] += 1
            e = names.setdefault(f"{car.relative_to(root)}:{it['Name']}", {"scales": set(), "vector": False})
            kind = str(it.get("AssetType", ""))
            if any(t in kind for t in ("Vector", "Glyph", "Symbol")):
                e["vector"] = True
            if it.get("Scale"):
                e["scales"].add(int(it["Scale"]))
            sub = it.get("DeviceSubtype", it.get("Subtype"))
            if sub:
                report["subtypes"][str(sub)] = report["subtypes"].get(str(sub), 0) + 1
    report["names"] = len(names)
    report["with_2x"] = sum(1 for v in names.values() if 2 in v["scales"])
    report["vector"] = sum(1 for v in names.values() if v["vector"])
    report["only_3x_raster"] = sorted(
        k for k, v in names.items() if not v["vector"] and 3 in v["scales"] and 2 not in v["scales"]
    )
    Path(args.out).write_text(json.dumps(report, indent=2) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mindone-display-geometry")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("geometry")
    g.add_argument("--out", default="mindone-display.json")
    g.add_argument("--subtype", type=int, default=DEFAULT_SUBTYPE)
    g.add_argument("--corner-radius-px", type=int, default=0)
    c = sub.add_parser("car")
    c.add_argument("--rootfs", required=True)
    c.add_argument("--out", default="car-report.json")
    args = ap.parse_args(argv)
    if args.cmd == "car":
        car_audit(args)
    else:
        geometry(args)


if __name__ == "__main__":
    main()
