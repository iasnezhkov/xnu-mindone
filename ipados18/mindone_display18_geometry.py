# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

PANEL_WIDTH_PX = 1080
PANEL_HEIGHT_PX = 1240
DISPLAY_SCALE = 2
LOGICAL_WIDTH_PT = PANEL_WIDTH_PX // DISPLAY_SCALE
LOGICAL_HEIGHT_PT = PANEL_HEIGHT_PX // DISPLAY_SCALE
STATUS_BAR_HEIGHT_PT = 24.0
SAFE_AREA_TOP_PT = 24.0
SAFE_AREA_BOTTOM_PT = 21.0
HOME_INDICATOR_MIN_WIDTH_PT = 160.0
HOME_INDICATOR_MAX_WIDTH_PT = 180.0
HOME_INDICATOR_HEIGHT_PT = 5.0
PRIMARY_SUBTYPE = 2266
FALLBACK_SUBTYPE = 2160
ALLOWED_SUBTYPES = (PRIMARY_SUBTYPE, FALLBACK_SUBTYPE)
DYNAMIC_TYPE_DEFAULT = "UICTContentSizeCategoryXL"

HOME_GRID_PROFILES = {
    "4x4": {
        "columns": 4,
        "rows": 4,
        "icon_pt": 76.0,
        "insets": {"top": 36.0, "left": 36.0, "bottom": 124.0, "right": 36.0},
    },
    "5x4": {
        "columns": 5,
        "rows": 4,
        "icon_pt": 72.0,
        "insets": {"top": 34.0, "left": 22.0, "bottom": 118.0, "right": 22.0},
    },
}

DOCK_CONFIG = {
    "min_icons": 4,
    "max_icons": 5,
    "icon_pt": 68.0,
    "corner_radius_pt": 24.0,
    "recents_enabled": False,
}

CC18_GRID = {
    "columns": 4,
    "rows": 5,
    "item_edge_pt": 86.0,
    "item_spacing_pt": 16.0,
}

KEYBOARD_REFERENCE_PORTRAIT_PT = (430.0, 932.0)
KEYBOARD_REFERENCE_LANDSCAPE_PT = (932.0, 430.0)


def home_grid_fit(profile_name):
    cfg = HOME_GRID_PROFILES[profile_name]
    ins = cfg["insets"]
    avail_w = LOGICAL_WIDTH_PT - ins["left"] - ins["right"]
    avail_h = LOGICAL_HEIGHT_PT - ins["top"] - ins["bottom"]
    used_w = cfg["columns"] * cfg["icon_pt"]
    used_h = cfg["rows"] * cfg["icon_pt"]
    return {
        "profile": profile_name,
        "avail_w": avail_w,
        "avail_h": avail_h,
        "used_w": used_w,
        "used_h": used_h,
        "h_gap": (avail_w - used_w) / max(1, cfg["columns"] - 1),
        "v_gap": (avail_h - used_h) / max(1, cfg["rows"] - 1),
        "fits": used_w <= avail_w and used_h <= avail_h,
    }


def cc18_grid_fit():
    cols = CC18_GRID["columns"]
    rows = CC18_GRID["rows"]
    edge = CC18_GRID["item_edge_pt"]
    gap = CC18_GRID["item_spacing_pt"]
    total_w = cols * edge + (cols - 1) * gap
    total_h = rows * edge + (rows - 1) * gap
    margin_x = (LOGICAL_WIDTH_PT - total_w) / 2.0
    margin_y = (LOGICAL_HEIGHT_PT - SAFE_AREA_TOP_PT - SAFE_AREA_BOTTOM_PT - total_h) / 2.0
    return {
        "total_w": total_w,
        "total_h": total_h,
        "margin_x": margin_x,
        "margin_y": margin_y,
        "fits": total_w <= LOGICAL_WIDTH_PT and total_h <= (LOGICAL_HEIGHT_PT - SAFE_AREA_TOP_PT - SAFE_AREA_BOTTOM_PT),
    }


def usable_height_without_kb_bar():
    usable = LOGICAL_HEIGHT_PT - SAFE_AREA_TOP_PT - SAFE_AREA_BOTTOM_PT - 44.0
    return {
        "usable_pt": usable,
        "ratio": usable / float(LOGICAL_HEIGHT_PT),
    }
