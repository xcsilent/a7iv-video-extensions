#!/usr/bin/env python3
"""Build the A7 IV Color Lab static catalog with two clear sections:
  1. Author-converted filters (`group: "author"`):
     - 10 official Fujifilm GFX ETERNA 55 65^3 F-Log2 film simulation LUTs (from tmp/F-Log2.zip,
       excluding technical WDR-709 / FLog2-709) converted via tools/clk/convert_flog2_cube.py.
  2. Third-party community filters (`group: "community"`, sub-tabbed by repository author):
     - Hearts-Ace (#m4 library): third_party/sony-a7r5-custom-firmware/m4-filters (166 filters)
     - Erlla (M4 Color Lab): third_party/sony-a7m4-custom-firmware origin/gh-pages:filters (32 filters)

Outputs under `a7iv-video-extensions/site/`:
  - downloads/clk/author/fuji/<slug>.clk          (Author-converted ILCE-7M4 .clk v1)
  - downloads/cube/author/fuji/<slug>.cube        (Author-converted 17^3 S-Log3/S-Gamut3.Cine -> Rec.709)
  - downloads/clk/hearts-ace/<brand>/<slug>.clk   (Community Hearts-Ace ILCE-7M4 .clk v1)
  - downloads/cube/hearts-ace/<brand>/<slug>.cube (Community Hearts-Ace 17^3 S-Log3/S-Gamut3.Cine -> Rec.709)
  - downloads/clk/erlla/<brand>/<slug>.clk        (Community Erlla ILCE-7M4 .clk v1)
  - downloads/cube/erlla/<brand>/<slug>.cube      (Community Erlla 17^3 S-Log3/S-Gamut3.Cine -> Rec.709)
  - assets/previews/_base_st.webp + <id>.webp     (Unified before/after previews on user's reference photo)
  - py/clk/*.py                                   (Pure-Python tools/clk modules for Pyodide converter)
  - manifest.json                                 (Complete catalog metadata, groups, sources, 24-patch swatches)

Usage:
  python -B a7iv-video-extensions/site/scripts/build_catalog.py [--ref-photo path/to/photo.jpg] [--flog2-zip tmp/F-Log2.zip]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
import warnings
import zipfile

import numpy as np
from PIL import Image, ImageOps

SITE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SITE_DIR.parent
WORKSPACE_ROOT = REPO_ROOT.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from tools.clk.camdev_sim import (  # noqa: E402
    default_daylight_illum,
    linear_srgb_to_camera_linear,
    simulate_clk_on_linear_srgb,
    simulate_clk_on_st_srgb,
    st_srgb_to_camera_linear,
)
from tools.clk.clk_convert import (  # noqa: E402
    _safe_stem,
    convert_erlla_json,
)
from tools.clk.clk_format import (  # noqa: E402
    ClkRecipe,
    FLAG_ENABLE_CC1,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_HAS_SLIDERS,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
)
from tools.clk.convert_flog2_cube import (  # noqa: E402
    export_slog3_cube,
    fit_flog2_to_clk,
    parse_cube_text,
)
from tools.clk.rom_tables import (  # noqa: E402
    DEVGMA_ST_STILL_COL6_Y129,
    DEVLMX_ST_STILL_3X16X6,
)

DEFAULT_HEARTS_ACE_REPO = WORKSPACE_ROOT / "third_party" / "sony-a7r5-custom-firmware"
DEFAULT_ERLLA_REPO = WORKSPACE_ROOT / "third_party" / "sony-a7m4-custom-firmware"
DEFAULT_FLOG2_ZIP = WORKSPACE_ROOT / "tmp" / "F-Log2.zip"
DEFAULT_REF_PHOTO = SITE_DIR / "assets" / "reference_st.jpg"

AUTHOR_REPO_URL = "https://github.com/xcsilent/a7iv-video-extensions"
HEARTS_ACE_SITE_URL = "https://hearts-ace.github.io/sony-a7r5-custom-firmware/#m4"
HEARTS_ACE_REPO_URL = "https://github.com/Hearts-Ace/sony-a7r5-custom-firmware"
ERLLA_SITE_URL = "https://erlla.github.io/sony-a7m4-custom-firmware/"
ERLLA_REPO_URL = "https://github.com/erlla/sony-a7m4-custom-firmware"

# Canonical brand / category taxonomy
BRAND_META: dict[str, dict[str, str]] = {
    "fuji-flog2": {"label": "富士数码 · 官方 F-Log2", "short": "FUJI F-Log2"},
    "fuji": {"label": "富士数码 FUJIFILM", "short": "FUJIFILM"},
    "fuji-film": {"label": "富士胶片 Fuji Film", "short": "FUJI FILM"},
    "ricoh": {"label": "理光 RICOH", "short": "RICOH"},
    "kodak": {"label": "柯达 KODAK", "short": "KODAK"},
    "kodachrome": {"label": "柯达克罗姆 Kodachrome", "short": "KODACHROME"},
    "leica": {"label": "徕卡 LEICA", "short": "LEICA"},
    "canon": {"label": "佳能 CANON", "short": "CANON"},
    "nikon": {"label": "尼康 NIKON", "short": "NIKON"},
    "other": {"label": "其他风格 Other", "short": "OTHER"},
}

HEARTS_ACE_DIR_TO_BRAND: dict[str, tuple[str, str, str]] = {
    "富士数码-gfx100s2": ("fuji", "富士 GFX100S II", "fuji_gfx100s2"),
    "富士数码-xe5": ("fuji", "富士 X-E5", "fuji_xe5"),
    "Fuji Negative": ("fuji-film", "富士负片", "fuji_neg"),
    "Fuji Positive": ("fuji-film", "富士正片", "fuji_pos"),
    "理光": ("ricoh", "理光 GR", "ricoh"),
    "Kodak": ("kodak", "柯达胶片", "kodak"),
    "Kodachrome": ("kodachrome", "柯达克罗姆", "kodachrome"),
    "Leica": ("leica", "徕卡", "leica"),
    "Canon": ("canon", "佳能", "canon"),
    "Nikon": ("nikon", "尼康", "nikon"),
    "Other": ("other", "其他", "other"),
}

ERLLA_DIR_TO_BRAND: dict[str, tuple[str, str]] = {
    "fuji": ("fuji", "富士胶片模拟"),
    "ricoh": ("ricoh", "理光 GR"),
    "kodak": ("kodak", "柯达胶片"),
    "leica": ("leica", "徕卡"),
}

# Curated order, web display name, in-camera .clk name (<=24B UTF-8), HD icon badge, ASCII fallback & description
AUTHOR_FLOG2_EXCLUDE = {"WDR-709", "FLog2-709"}
AUTHOR_FLOG2_META: dict[str, tuple[int, str, str, str, str, str]] = {
    "PROVIA":         (1,  "富士官方 PROVIA / 标准",     "富士标准 PROVIA", "标准", "PV",  "富士官方 65³ F-Log2 转换 · 均衡自然的标准胶片模拟，适合日常与纪实"),
    "Velvia":         (2,  "富士官方 Velvia / 鲜艳",     "富士鲜艳 Velvia", "鲜艳", "VE",  "富士官方 65³ F-Log2 转换 · 高饱和浓郁色彩，适合风光与自然景物"),
    "ASTIA":          (3,  "富士官方 ASTIA / 柔和",      "富士柔和 ASTIA",  "柔和", "AS",  "富士官方 65³ F-Log2 转换 · 柔和肤色过渡与通透层次，适合人像与街拍"),
    "CLASSIC-CHROME": (4,  "富士官方 CLASSIC CHROME",   "经典正片 CC",     "正片", "CC",  "富士官方 65³ F-Log2 转换 · 经典正片，低饱和强暗部质感，适合纪实街拍"),
    "CLASSIC-Neg.":   (5,  "富士官方 CLASSIC Neg.",     "经典负片 NC",     "负片", "NC",  "富士官方 65³ F-Log2 转换 · 经典负片，高反差复古胶片色调"),
    "REALA-ACE":      (6,  "富士官方 REALA ACE",        "富士 REALA ACE",  "RA",   "RA",  "富士官方 65³ F-Log2 转换 · 忠实色彩还原与立体高光滚降"),
    "PRO-Neg.Std":    (7,  "富士官方 PRO Neg. Std",     "专业负片 Std",    "NS",   "NS",  "富士官方 65³ F-Log2 转换 · 柔和平顺影棚人像负片，宽容度高"),
    "ETERNA":         (8,  "富士官方 ETERNA / 电影",     "富士电影 ETERNA", "电影", "ET",  "富士官方 65³ F-Log2 转换 · 低饱和宽动态电影胶片色调，高光柔和"),
    "ETERNA-BB":      (9,  "富士官方 ETERNA 漂白效果",   "电影漂白 EBB",    "漂白", "EBB", "富士官方 65³ F-Log2 转换 · 高反差低饱和留银冲洗电影感"),
    "ACROS":          (10, "富士官方 ACROS 黑白",       "富士黑白 ACROS",  "黑白", "AC",  "富士官方 65³ F-Log2 转换 · 细腻阶调与深邃暗部的经典黑白胶片"),
}

# Curated localized in-camera display names (<=24B UTF-8) & HD icon badges (CJK where natural, ASCII for film stocks)
# Keyed by lowercase canonical filter name -> (web_cn_prefix_or_full, clk_name_24b, icon_label, fallback_ascii)
COMMUNITY_LOCALIZE_EXACT: dict[str, tuple[str, str, str, str]] = {
    # Canon Picture Styles (official Chinese names)
    "canon standard":          ("佳能标准 · Canon Standard",         "佳能标准",     "标准", "CST"),
    "canon portrait":          ("佳能人像 · Canon Portrait",         "佳能人像",     "人像", "CP"),
    "canon portrait snapshot": ("佳能抓拍人像 · Portrait Snapshot",  "佳能抓拍人像", "抓拍", "CPS"),
    "canon portrait studio":   ("佳能影棚人像 · Portrait Studio",    "佳能影棚人像", "影棚", "CPT"),
    "canon landscape":         ("佳能风光 · Canon Landscape",        "佳能风光",     "风光", "CLS"),
    "canon fine detail":       ("佳能精致细节 · Canon Fine Detail",  "佳能精致细节", "细节", "CFD"),
    "canon neutral":           ("佳能中性 · Canon Neutral",          "佳能中性",     "中性", "CNT"),
    "canon faithful":          ("佳能可靠设置 · Canon Faithful",     "佳能可靠设置", "可靠", "CFA"),
    "canon clear":             ("佳能清透 · Canon Clear",            "佳能清透",     "清透", "CLR"),
    "canon autumn hues":       ("佳能秋韵 · Canon Autumn Hues",      "佳能秋韵",     "秋韵", "CAH"),
    "canon emerald":           ("佳能翡翠 · Canon Emerald",          "佳能翡翠",     "翡翠", "CEM"),
    "canon nostalgia":         ("佳能怀旧 · Canon Nostalgia",        "佳能怀旧",     "怀旧", "CNS"),
    "canon twilight":          ("佳能暮光 · Canon Twilight",         "佳能暮光",     "暮光", "CTW"),

    # Nikon Picture Controls (official Chinese names)
    "nikon standard":          ("尼康标准 · Nikon Standard",         "尼康标准",     "标准", "NST"),
    "nikon neutral":           ("尼康自然 · Nikon Neutral",          "尼康自然",     "自然", "NNT"),
    "nikon vivid":             ("尼康鲜艳 · Nikon Vivid",            "尼康鲜艳",     "鲜艳", "NVV"),
    "nikon portrait":          ("尼康人像 · Nikon Portrait",         "尼康人像",     "人像", "NPT"),
    "nikon rich tone portrait":("尼康丰润人像 · Rich Tone Portrait", "尼康丰润人像", "丰润", "NRP"),
    "nikon landscape":         ("尼康风景 · Nikon Landscape",        "尼康风景",     "风景", "NLS"),
    "nikon flat":              ("尼康平面 · Nikon Flat",             "尼康平面",     "平面", "NFL"),
    "nikon flexible color":    ("尼康灵活颜色 · Flexible Color",     "尼康灵活颜色", "灵活", "NFC"),
    "nikon dream":             ("尼康梦幻 · Nikon Dream",            "尼康梦幻",     "梦幻", "NDR"),
    "nikon morning":           ("尼康清晨 · Nikon Morning",          "尼康清晨",     "清晨", "NMN"),
    "nikon pop":               ("尼康流行 · Nikon Pop",              "尼康流行",     "流行", "NPP"),
    "nikon sunday":            ("尼康星期天 · Nikon Sunday",         "尼康星期天",   "周日", "NSN"),
    "nikon somber":            ("尼康阴郁 · Nikon Somber",           "尼康阴郁",     "阴郁", "NSB"),
    "nikon dramatic":          ("尼康戏剧 · Nikon Dramatic",         "尼康戏剧",     "戏剧", "NDM"),
    "nikon silence":           ("尼康静默 · Nikon Silence",          "尼康静默",     "静默", "NSL"),
    "nikon bleached":          ("尼康漂白 · Nikon Bleached",         "尼康漂白",     "漂白", "NBL"),
    "nikon melanchonic":       ("尼康忧郁 · Nikon Melancholic",      "尼康忧郁",     "忧郁", "NML"),
    "nikon pure":              ("尼康纯净 · Nikon Pure",             "尼康纯净",     "纯净", "NPR"),
    "nikon denim":             ("尼康牛仔 · Nikon Denim",            "尼康牛仔",     "牛仔", "NDN"),
    "nikon toy":               ("尼康玩具 · Nikon Toy",              "尼康玩具",     "玩具", "NTY"),
    "nikon blue":              ("尼康蓝调 · Nikon Blue",             "尼康蓝调",     "蓝调", "NBU"),
    "nikon red":               ("尼康红调 · Nikon Red",              "尼康红调",     "红调", "NRD"),
    "nikon pink":              ("尼康粉调 · Nikon Pink",             "尼康粉调",     "粉调", "NPK"),
    "nikon charcoal":          ("尼康炭黑 · Nikon Charcoal",         "尼康炭黑",     "炭黑", "NCH"),
    "nikon graphite":          ("尼康石墨 · Nikon Graphite",         "尼康石墨",     "石墨", "NGR"),
    "nikon carbon":            ("尼康碳素 · Nikon Carbon",           "尼康碳素",     "碳素", "NCB"),

    # Ricoh GR Image Controls (official Chinese names)
    "ricoh standard":                 ("理光标准 · Ricoh Standard",            "理光标准",       "标准", "RST"),
    "ricoh vivid":                    ("理光鲜艳 · Ricoh Vivid",               "理光鲜艳",       "鲜艳", "RVV"),
    "ricoh positive film":            ("理光正片 · Ricoh Positive Film",       "理光正片",       "正片", "RP"),
    "理光正片":                       ("理光正片 · Ricoh Positive Film",       "理光正片",       "正片", "RP"),
    "ricoh negative film":            ("理光负片 · Ricoh Negative Film",       "理光负片",       "负片", "RN"),
    "理光负片":                       ("理光负片 · Ricoh Negative Film",       "理光负片",       "负片", "RN"),
    "ricoh retro":                    ("理光复古 · Ricoh Retro",               "理光复古",       "复古", "RRT"),
    "ricoh bleach bypass":            ("理光漂白 · Ricoh Bleach Bypass",       "理光漂白",       "漂白", "RBB"),
    "ricoh bleach bypass cold":       ("理光冷调漂白 · Bleach Bypass Cold",    "理光冷调漂白",   "冷漂", "RBC"),
    "ricoh bleach bypass warm":       ("理光暖调漂白 · Bleach Bypass Warm",    "理光暖调漂白",   "暖漂", "RBW"),
    "ricoh cinema green":             ("理光影院绿 · Ricoh Cinema Green",      "理光影院绿",     "影绿", "RCG"),
    "ricoh cinema yellow":            ("理光影院黄 · Ricoh Cinema Yellow",     "理光影院黄",     "影黄", "RCY"),
    "ricoh cross processing blue":    ("理光负冲蓝 · Cross Processing Blue",   "理光负冲蓝",     "冲蓝", "RCB"),
    "ricoh cross processing magenta": ("理光负冲红 · Cross Processing Magenta","理光负冲红",     "冲红", "RCM"),
    "ricoh cross processing yellow":  ("理光负冲黄 · Cross Processing Yellow", "理光负冲黄",     "冲黄", "RCY"),
    "ricoh hard monotone":            ("理光高对比黑白 · Hard Monotone",       "理光高对比黑白", "硬黑", "RHM"),
    "gr3x_neg":                       ("理光 GR3X 负片 · GR3X_NEG",            "理光GR3X负片",   "负片", "GRN"),
    "gr3x_posi":                      ("理光 GR3X 正片 · GR3X_POSI",           "理光GR3X正片",   "正片", "GRP"),

    # Leica Looks
    "ll standard":       ("徕卡标准 · LL Standard",          "徕卡标准",     "标准", "LST"),
    "ll vivid":          ("徕卡鲜艳 · LL Vivid",             "徕卡鲜艳",     "鲜艳", "LVV"),
    "ll natural":        ("徕卡自然 · LL Natural",           "徕卡自然",     "自然", "LNT"),
    "ll classic":        ("徕卡经典 · LL Classic",           "徕卡经典",     "经典", "LCL"),
    "ll contemporary":   ("徕卡当代 · LL Contemporary",      "徕卡当代",     "当代", "LCN"),
    "ll chrome":         ("徕卡正片 · LL Chrome",            "徕卡正片",     "正片", "LCH"),
    "ll cine":           ("徕卡电影 · LL Cine",              "徕卡电影",     "电影", "LCI"),
    "ll eternal":        ("徕卡永恒 · LL Eternal",           "徕卡永恒",     "永恒", "LET"),
    "ll pure":           ("徕卡纯净 · LL Pure",              "徕卡纯净",     "纯净", "LPR"),
    "ll bleach":         ("徕卡漂白 · LL Bleach",            "徕卡漂白",     "漂白", "LBL"),
    "ll blue":           ("徕卡蓝调 · LL Blue",              "徕卡蓝调",     "蓝调", "LBU"),
    "ll brass":          ("徕卡黄铜 · LL Brass",             "徕卡黄铜",     "黄铜", "LBR"),
    "ll teal":           ("徕卡青调 · LL Teal",              "徕卡青调",     "青调", "LTL"),
    "ll gw":             ("徕卡黑白 GW · LL GW",             "徕卡黑白 GW",  "GW",   "GW"),
    "ll mc":             ("徕卡 MC · LL MC",                 "徕卡 MC",      "MC",   "MC"),
    "leica m9 standard": ("徕卡 M9 标准 · Leica M9 Standard","徕卡 M9 标准", "M9",   "M9"),
    "leica m9 embedded": ("徕卡 M9 内置 · Leica M9 Embedded","徕卡 M9 内置", "M9",   "M9"),
    "leica m10r standard":("徕卡 M10R 标准 · M10r Standard", "徕卡 M10R 标准","M10",  "M10"),

    # Other recognizable Chinese-friendly looks
    "kodak_5219_cranegreen": ("柯达 5219 鹤绿 · Kodak 5219 CraneGreen", "柯达 5219 鹤绿", "鹤绿", "521"),
    "kodak_soft_cool":       ("柯达柔和冷调 · Kodak SOFT Cool",         "柯达柔和冷调",   "冷调", "KSC"),
}

# Fujifilm digital film simulations (shared across GFX100S II, X-E5, Erlla)
FUJI_SIM_LOCALIZE: dict[str, tuple[str, str, str, str]] = {
    "provia":               ("富士标准 PROVIA",       "富士标准", "标准", "PV"),
    "velvia":               ("富士鲜艳 Velvia",       "富士鲜艳", "鲜艳", "VE"),
    "astia":                ("富士柔和 ASTIA",        "富士柔和", "柔和", "AS"),
    "classic chrome":       ("经典正片 CLASSIC CHROME","经典正片","正片", "CC"),
    "classic neg.":         ("经典负片 CLASSIC Neg.",  "经典负片","负片", "NC"),
    "nostalgic neg.":       ("怀旧负片 NOSTALGIC Neg.","怀旧负片","怀旧", "NN"),
    "reala ace":            ("富士 REALA ACE",        "REALA ACE","RA",  "RA"),
    "pro neg. hi":          ("专业负片 PRO Neg. Hi",  "专业负片Hi","NH",  "NH"),
    "pro neg. std":         ("专业负片 PRO Neg. Std", "专业负片Std","NS", "NS"),
    "eterna":               ("富士电影 ETERNA",       "富士电影", "电影", "ET"),
    "eterna bleach bypass": ("电影漂白 ETERNA BB",    "电影漂白", "漂白", "EBB"),
    "acros":                ("富士黑白 ACROS",        "富士黑白", "黑白", "AC"),
}


def _ascii_slug(text: str, fallback: str = "look") -> str:
    """Return a strict lowercase ASCII filename slug safe for Sony A7 IV SD card recognition."""
    cleaned = re.sub(r"[^0-9A-Za-z_\-]+", "_", (text or "")).strip("_-").lower()
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned or fallback


def _assert_camera_ascii_filename(path: Path) -> None:
    if not path.name.isascii() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", path.name):
        raise ValueError(f"Non-ASCII or unsafe camera filename rejected: {path}")


def _resolve_community_display_and_icon(
    raw_name: str,
    short_name: str,
    brand: str,
    sub_series: str,
) -> tuple[str, str, str, str]:
    """Resolve (web_display_name, clk_internal_name_24b, icon_label, fallback_ascii).

    Uses natural Chinese names & HD Chinese box icons when appropriate (Canon, Nikon, Ricoh,
    Leica Looks, Fujifilm digital simulations), while keeping classic physical film stocks
    (Portra, Gold, Ektar, Kodachrome, Pro400H, 5219, etc.) in crisp photography-standard English.
    """
    key = raw_name.strip().lower()
    if key in COMMUNITY_LOCALIZE_EXACT:
        return COMMUNITY_LOCALIZE_EXACT[key]

    if brand == "fuji" and key in FUJI_SIM_LOCALIZE:
        web_base, clk_base, icon_lbl, fb = FUJI_SIM_LOCALIZE[key]
        if "GFX100S" in sub_series:
            return (f"{web_base} (GFX)", f"{clk_base} GFX", icon_lbl, fb)
        if "X-E5" in sub_series:
            return (f"{web_base} (XE5)", f"{clk_base} XE5", icon_lbl, fb)
        return (web_base, f"{clk_base} {fb}" if clk_base != fb else clk_base, icon_lbl, fb)

    # Physical film stocks & English-native presets: tidy redundant 'Elite ' prefix for 24B in-camera name
    clk_clean = re.sub(r"^Elite\s+", "", raw_name.strip(), flags=re.IGNORECASE)
    clk_clean = re.sub(r"\s*\(linear\)\s*$", " L", clk_clean, flags=re.IGNORECASE)
    clk_clean = clk_clean.replace("_", " ").strip()
    if len(clk_clean.encode("utf-8")) > 24:
        clk_clean = re.sub(r"^(Kodak|Fuji|Fujifilm)\s+", "", clk_clean, flags=re.IGNORECASE).strip()
    if len(clk_clean.encode("utf-8")) > 24:
        raise ValueError(f"clk_name exceeds 24 UTF-8 bytes ({len(clk_clean.encode('utf-8'))}B): {clk_clean!r}")

    # Crisp 2-3 char ASCII badge for film stocks
    sn_up = re.sub(r"[^0-9A-Za-z]+", "", short_name.upper())
    if re.search(r"portra\s*400", key):
        icon_ascii = "P4"
    elif re.search(r"portra\s*160", key):
        icon_ascii = "P16"
    elif re.search(r"portra\s*800", key):
        icon_ascii = "P8"
    elif re.search(r"gold\s*200", key):
        icon_ascii = "G20"
    elif re.search(r"ektar\s*100", key):
        icon_ascii = "EK1"
    elif re.search(r"ektachrome\s*e?100", key):
        icon_ascii = "E10"
    elif re.search(r"kodachrome\s*25", key):
        icon_ascii = "K25"
    elif re.search(r"kodachrome\s*64", key):
        icon_ascii = "K64"
    elif re.search(r"pro\s*160ns", key):
        icon_ascii = "160"
    elif re.search(r"pro\s*400h", key):
        icon_ascii = "400"
    elif re.search(r"superia\s*400", key):
        icon_ascii = "S4"
    elif re.search(r"provia\s*100", key):
        icon_ascii = "RDP"
    elif re.search(r"velvia\s*100", key):
        icon_ascii = "RVP"
    elif re.search(r"5207", key):
        icon_ascii = "520"
    elif re.search(r"5219", key):
        icon_ascii = "521"
    elif re.search(r"c200", key):
        icon_ascii = "C2"
    elif re.search(r"1996", key):
        icon_ascii = "96"
    elif 1 <= len(sn_up) <= 3:
        icon_ascii = sn_up
    else:
        icon_ascii = sn_up[:3] if sn_up else "CL"

    return (raw_name.strip(), clk_clean, icon_ascii, icon_ascii)

COLORCHECKER_24_SRGB = np.array([
    [115, 82, 68],   [194, 150, 130], [98, 122, 157],  [87, 108, 67],
    [133, 128, 177], [103, 189, 170], [214, 126, 44],  [80, 91, 166],
    [193, 90, 99],   [94, 60, 108],   [157, 188, 64],  [224, 163, 46],
    [56, 61, 150],   [70, 148, 73],   [175, 54, 60],   [231, 199, 31],
    [187, 86, 149],  [8, 133, 161],   [243, 243, 242], [200, 200, 200],
    [160, 160, 160], [122, 122, 121], [85, 85, 85],    [52, 52, 52],
], dtype=np.float64) / 255.0


def _rgb_to_xyz_matrix(
    r_xy: tuple[float, float],
    g_xy: tuple[float, float],
    b_xy: tuple[float, float],
    w_xy: tuple[float, float],
) -> np.ndarray:
    def xy_to_XYZ(x: float, y: float) -> np.ndarray:
        return np.array([x / y, 1.0, (1.0 - x - y) / y], dtype=np.float64)

    P = np.column_stack([xy_to_XYZ(*r_xy), xy_to_XYZ(*g_xy), xy_to_XYZ(*b_xy)])
    W = xy_to_XYZ(*w_xy)
    S = np.linalg.solve(P, W)
    return P * S[None, :]


# Exact Sony S-Gamut3.Cine (D65) -> Linear Rec.709 / sRGB (D65)
_M_SG3C_TO_XYZ = _rgb_to_xyz_matrix(
    (0.766, 0.275), (0.225, 0.800), (0.089, -0.087), (0.3127, 0.3290)
)
_M_SRGB_TO_XYZ = _rgb_to_xyz_matrix(
    (0.640, 0.330), (0.300, 0.600), (0.150, 0.060), (0.3127, 0.3290)
)
M_SG3C_TO_LINEAR_SRGB = np.linalg.inv(_M_SRGB_TO_XYZ) @ _M_SG3C_TO_XYZ


def slog3_to_linear(x: np.ndarray) -> np.ndarray:
    code = np.asarray(x, dtype=np.float64) * 1023.0
    lin_hi = np.power(10.0, (code - 420.0) / 261.5) * (0.18 + 0.01) - 0.01
    lin_lo = (code - 95.0) * 0.01125000 / (171.2102946929 - 95.0)
    return np.where(code >= 171.2102946929, lin_hi, lin_lo)


# Precompute 17^3 S-Log3 / S-Gamut3.Cine -> Linear sRGB grid once for speed
_AXIS_17 = np.linspace(0.0, 1.0, 17, dtype=np.float64)
_B17, _G17, _R17 = np.meshgrid(_AXIS_17, _AXIS_17, _AXIS_17, indexing="ij")
_GRID_17_LIN_SRGB = np.maximum(
    slog3_to_linear(np.stack([_R17, _G17, _B17], axis=-1).reshape(-1, 3)) @ M_SG3C_TO_LINEAR_SRGB.T,
    0.0,
)
_GRID_17_X_CAM_DAY = linear_srgb_to_camera_linear(_GRID_17_LIN_SRGB, illum=1)
_SWATCHES_24_X_CAM_DAY = st_srgb_to_camera_linear(COLORCHECKER_24_SRGB, illum=1)


def export_slog3_cube_17(recipe: ClkRecipe, out_path: Path, title: str) -> None:
    """Export a 17^3 .cube 3D-LUT matching A7 IV native VFX MLUT (S-Log3/S-Gamut3.Cine -> Rec.709)."""
    day_illum = default_daylight_illum(recipe.flags)
    pre_x = _GRID_17_X_CAM_DAY if day_illum == 1 else None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        rgb_out = np.clip(
            simulate_clk_on_linear_srgb(_GRID_17_LIN_SRGB, recipe, illum=day_illum, pre_x_cam=pre_x),
            0.0,
            1.0,
        )

    if recipe.flags & FLAG_MONOCHROME:
        luma = 0.2126 * rgb_out[:, 0] + 0.7152 * rgb_out[:, 1] + 0.0722 * rgb_out[:, 2]
        rgb_out = np.stack([luma, luma, luma], axis=-1)

    safe_title = re.sub(r'["\r\n]+', " ", title).strip()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Generated by A7 IV Color Lab (xcsilent/a7iv-video-extensions)",
        "# Input: Sony S-Log3 / S-Gamut3.Cine -> Output: Rec.709 / sRGB (17^3 native VFX MLUT)",
        f'TITLE "{safe_title}"',
        "LUT_3D_SIZE 17",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        "",
    ]
    body = [f"{rv:.6f} {gv:.6f} {bv:.6f}" for rv, gv, bv in rgb_out]
    out_path.write_text("\n".join(lines + body) + "\n", encoding="utf-8")


def simulate_swatches_hex(recipe: ClkRecipe) -> list[str]:
    day_illum = default_daylight_illum(recipe.flags)
    pre_x = _SWATCHES_24_X_CAM_DAY if day_illum == 1 else None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        out = np.clip(
            simulate_clk_on_st_srgb(COLORCHECKER_24_SRGB, recipe, illum=day_illum, pre_x_cam=pre_x),
            0.0,
            1.0,
        )
    if recipe.flags & FLAG_MONOCHROME:
        luma = 0.2126 * out[:, 0] + 0.7152 * out[:, 1] + 0.0722 * out[:, 2]
        out = np.stack([luma, luma, luma], axis=-1)
    rgb_u8 = np.round(out * 255.0).astype(np.uint8)
    return [f"#{r:02x}{g:02x}{b:02x}" for r, g, b in rgb_u8]


def _flags_list(flags: int) -> list[str]:
    names: list[str] = []
    if flags & FLAG_ENABLE_DEVGMA:
        names.append("DevGma")
    if flags & FLAG_ENABLE_DEVLMX:
        names.append("DevLmx3" if (flags & FLAG_LMX_3ILLUM) else "DevLmx")
    if flags & FLAG_ENABLE_DEVLUT:
        names.append("DevLut5x9x9")
    if flags & FLAG_ENABLE_CC1:
        names.append("CC1")
    if flags & FLAG_MONOCHROME:
        names.append("Mono")
    if flags & FLAG_HAS_SLIDERS:
        names.append("Sliders")
    return names


def _render_preview_webp(
    base_rgb_f64: np.ndarray,
    recipe: ClkRecipe,
    out_path: Path,
    *,
    base_x_cam_day: np.ndarray | None = None,
) -> None:
    day_illum = default_daylight_illum(recipe.flags)
    pre_x = base_x_cam_day if (day_illum == 1 and base_x_cam_day is not None) else None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        out = np.clip(
            simulate_clk_on_st_srgb(base_rgb_f64, recipe, illum=day_illum, pre_x_cam=pre_x),
            0.0,
            1.0,
        )
    if recipe.flags & FLAG_MONOCHROME:
        luma = 0.2126 * out[..., 0] + 0.7152 * out[..., 1] + 0.0722 * out[..., 2]
        out = np.stack([luma, luma, luma], axis=-1)
    out_im = Image.fromarray(np.round(out * 255.0).astype(np.uint8), mode="RGB")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_im.save(out_path, format="WEBP", quality=82, method=4)


def _copy_py_toolchain(site_dir: Path) -> None:
    py_dst = site_dir / "py" / "clk"
    py_dst.mkdir(parents=True, exist_ok=True)
    clk_src = WORKSPACE_ROOT / "tools" / "clk"
    modules = [
        "__init__.py",
        "clk_icon.py",
        "clk_format.py",
        "rom_tables.py",
        "camdev_sim.py",
        "clk_fit.py",
        "clk_convert.py",
        "clk_profile_import.py",
    ]
    for mod in modules:
        src = clk_src / mod
        if not src.exists():
            raise FileNotFoundError(f"Missing required CLK module: {src}")
        shutil.copy2(src, py_dst / mod)


def _build_author_flog2_entries(
    flog2_zip: Path,
    base_rgb_f64: np.ndarray,
    base_preview_rel: str,
    base_x_cam_day: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    if not flog2_zip.exists():
        print(f"Note: F-Log2 source zip not found ({flog2_zip}); skipping author F-Log2 entries.")
        return []

    raw_items: list[tuple[int, str, str, Any]] = []
    with zipfile.ZipFile(flog2_zip) as zf:
        for member in sorted(zf.namelist()):
            if not member.lower().endswith(".cube"):
                continue
            fname = Path(member).name
            look = re.sub(r"^FLog2_to_", "", Path(fname).stem)
            look = re.sub(r"_65grid_V\.\d+\.\d+$", "", look)
            if look in AUTHOR_FLOG2_EXCLUDE:
                continue
            order = AUTHOR_FLOG2_META.get(look, (99, f"富士官方 {look}", f"Fuji {look}", "CL", "CL", ""))[0]
            lut = parse_cube_text(zf.read(member).decode("utf-8", "replace"), Path(fname).stem)
            raw_items.append((order, look, fname, lut))

    raw_items.sort(key=lambda x: (x[0], x[1]))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    entries: list[dict[str, Any]] = []

    for _, look, fname, lut in raw_items:
        _, display_name, clk_name, icon_label, icon_fb, desc = AUTHOR_FLOG2_META.get(
            look,
            (99, f"富士官方 {look}", f"Fuji {look}", "CL", "CL", f"富士官方 65³ F-Log2 转换 · {look}"),
        )
        slug = _ascii_slug(look, fallback="fuji_look")
        recipe, metrics = fit_flog2_to_clk(lut, clk_name)
        recipe.with_default_icon(label=icon_label, fallback_ascii=icon_fb)

        clk_rel = f"downloads/clk/author/fuji/fuji_{slug}.clk"
        clk_out = SITE_DIR / clk_rel
        _assert_camera_ascii_filename(clk_out)
        clk_out.parent.mkdir(parents=True, exist_ok=True)
        recipe.save(clk_out)

        cube_rel = f"downloads/cube/author/fuji/slog3_sg3c_to_{slug}_17.cube"
        cube_out = SITE_DIR / cube_rel
        _assert_camera_ascii_filename(cube_out)
        export_slog3_cube(lut, cube_out, 17, f"SLog3_SG3C_to_{look}_17", fname)

        entry_id = f"author-flog2-{slug}"
        prev_rel = f"assets/previews/{entry_id}.webp"
        _render_preview_webp(base_rgb_f64, recipe, SITE_DIR / prev_rel, base_x_cam_day=base_x_cam_day)
        previews = [
            {"path": base_preview_rel, "role": "camera", "label": "原图 (Sony ST)"},
            {"path": prev_rel, "role": "reference", "label": f"滤镜效果 ({display_name})"},
        ]

        de_mean = round(float(metrics["de2000_mean"]), 2)
        de_p95 = round(float(metrics["de2000_p95"]), 2)
        print(f"  [Author F-Log2] {display_name:24s} -> clk={clk_name:14s} icon={icon_label:4s} dE00={de_mean:.2f}, P95={de_p95:.2f}")

        entries.append({
            "id": entry_id,
            "name": display_name,
            "short_name": look,
            "clk_name": clk_name,
            "icon_label": icon_label,
            "clk_filename": clk_out.name,
            "group": "author",
            "group_label": "作者转换",
            "brand": "fuji-flog2",
            "brand_label": BRAND_META["fuji-flog2"]["label"],
            "brand_short": BRAND_META["fuji-flog2"]["short"],
            "sub_series": "官方 F-Log2",
            "description": desc,
            "delta_e_mean": de_mean,
            "delta_e_p95": de_p95,
            "updated_at": today,
            "source_id": "author",
            "source_label": "作者转换",
            "source_url": AUTHOR_REPO_URL,
            "source_repo_url": AUTHOR_REPO_URL,
            "source_note": f"作者基于富士官方 65³ {fname}（F-Log2 / F-Gamut）精确转换：.clk 保留 α7 IV 三光源矩阵与高光滚降；.cube 直接由官方 65³ 色彩表重采样至 S-Log3 / S-Gamut3.Cine。",
            "clk_path": clk_rel,
            "clk_bytes": clk_out.stat().st_size,
            "clk_flags": _flags_list(recipe.flags),
            "cube_path": cube_rel,
            "cube_size": 17,
            "cube_bytes": cube_out.stat().st_size,
            "swatches": simulate_swatches_hex(recipe),
            "thumb": prev_rel,
            "previews": previews,
        })

    return entries


def _load_erlla_metrics(erlla_repo: Path) -> tuple[dict[str, tuple[float | None, float | None]], str]:
    """Load optional CIEDE2000 metrics from Erlla's docs/custom-lut-training/results.json."""
    metrics_map: dict[str, tuple[float | None, float | None]] = {}
    updated = "2026-12-26"
    results_path = erlla_repo / "docs" / "custom-lut-training" / "results.json"
    if not results_path.exists():
        return metrics_map, updated
    try:
        data = json.loads(results_path.read_text(encoding="utf-8"))
        if isinstance(data.get("updated"), str):
            updated = data["updated"]
        for item in data.get("filters", []):
            ch = item.get("chart140") or {}
            mean_v = round(float(ch["mean"]), 2) if isinstance(ch.get("mean"), (int, float)) else None
            p95_v = round(float(ch["P95"]), 2) if isinstance(ch.get("P95"), (int, float)) else None
            if mean_v is None and p95_v is None:
                continue
            for key_field in ("name", "film"):
                raw_k = str(item.get(key_field) or "").strip().lower()
                if raw_k:
                    metrics_map[raw_k] = (mean_v, p95_v)
                    metrics_map[re.sub(r"[^a-z0-9]+", "", raw_k)] = (mean_v, p95_v)
    except Exception:
        pass
    return metrics_map, updated


def _build_erlla_entries(
    erlla_repo: Path,
    base_rgb_f64: np.ndarray,
    base_preview_rel: str,
    base_x_cam_day: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    if not erlla_repo.exists():
        print(f"Note: Erlla repo not found ({erlla_repo}); skipping Erlla entries.")
        return []

    try:
        ls_out = subprocess.check_output(
            ["git", "-C", str(erlla_repo), "ls-tree", "-r", "--name-only", "origin/gh-pages", "filters"],
            text=True,
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"Note: Could not read Erlla origin/gh-pages filters ({exc}); skipping Erlla entries.")
        return []

    json_members = sorted(l.strip() for l in ls_out.splitlines() if l.strip().lower().endswith(".json"))
    if not json_members:
        return []

    metrics_map, default_updated = _load_erlla_metrics(erlla_repo)
    try:
        gh_date = subprocess.check_output(
            ["git", "-C", str(erlla_repo), "log", "-1", "--format=%cs", "origin/gh-pages"],
            text=True,
            encoding="utf-8",
        ).strip()
        if gh_date:
            default_updated = gh_date
    except Exception:
        pass

    entries: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for member in json_members:
        parts = member.split("/")
        cat_dir = parts[1] if len(parts) >= 3 else "other"
        stem = Path(member).stem
        brand, sub_series = ERLLA_DIR_TO_BRAND.get(cat_dir.lower(), ("other", cat_dir))

        raw_text = subprocess.check_output(
            ["git", "-C", str(erlla_repo), "show", f"origin/gh-pages:{member}"],
            text=True,
            encoding="utf-8",
        )
        doc = json.loads(raw_text)
        raw_display_name = str(doc.get("name") or stem).strip()
        short_name = stem
        display_name, clk_name, icon_label, icon_fb = _resolve_community_display_and_icon(
            raw_display_name, short_name, brand, sub_series
        )

        recipe = convert_erlla_json(doc, name=clk_name)
        recipe.with_default_icon(label=icon_label, fallback_ascii=icon_fb)

        safe_file = _ascii_slug(stem, fallback=f"erlla_{brand}")
        rel_key = f"{brand}/erlla_{safe_file}"
        if rel_key in seen_paths:
            rel_key = f"{rel_key}_{len(seen_paths)}"
        seen_paths.add(rel_key)

        clk_rel = f"downloads/clk/erlla/{rel_key}.clk"
        clk_out = SITE_DIR / clk_rel
        _assert_camera_ascii_filename(clk_out)
        clk_out.parent.mkdir(parents=True, exist_ok=True)
        recipe.save(clk_out)

        cube_rel = f"downloads/cube/erlla/{rel_key}.cube"
        cube_out = SITE_DIR / cube_rel
        _assert_camera_ascii_filename(cube_out)
        export_slog3_cube_17(recipe, cube_out, title=f"{raw_display_name} (Erlla M4 SLog3)")

        entry_id = f"erlla-{rel_key.replace('/', '-')}"
        prev_rel = f"assets/previews/{entry_id}.webp"
        _render_preview_webp(base_rgb_f64, recipe, SITE_DIR / prev_rel, base_x_cam_day=base_x_cam_day)
        previews = [
            {"path": base_preview_rel, "role": "camera", "label": "原图 (Sony ST)"},
            {"path": prev_rel, "role": "reference", "label": f"滤镜效果 ({display_name})"},
        ]

        norm_name = re.sub(r"[^a-z0-9]+", "", raw_display_name.lower())
        norm_stem = re.sub(r"[^a-z0-9]+", "", stem.lower())
        de_mean, de_p95 = (
            metrics_map.get(raw_display_name.lower())
            or metrics_map.get(norm_name)
            or metrics_map.get(norm_stem)
            or (None, None)
        )

        raw_desc = str(doc.get("description") or "").strip()
        if not raw_desc or raw_desc.lower().startswith("shared color parameters"):
            desc = f"{sub_series} · Erlla M4 原生参数配方"
        else:
            desc = f"{sub_series} · {raw_desc}"

        entries.append({
            "id": entry_id,
            "name": display_name,
            "short_name": short_name,
            "clk_name": clk_name,
            "icon_label": icon_label,
            "clk_filename": clk_out.name,
            "group": "community",
            "group_label": "第三方社区",
            "brand": brand,
            "brand_label": BRAND_META[brand]["label"],
            "brand_short": BRAND_META[brand]["short"],
            "sub_series": sub_series,
            "description": desc,
            "delta_e_mean": de_mean,
            "delta_e_p95": de_p95,
            "updated_at": default_updated,
            "source_id": "erlla-m4",
            "source_label": "Erlla (M4 Color Lab)",
            "source_url": ERLLA_SITE_URL,
            "source_repo_url": ERLLA_REPO_URL,
            "source_note": f"源自 Erlla (M4 Color Lab) 开源社区（{member}），已转换为 α7 IV 机内 .clk 与 17³ S-Log3 .cube",
            "clk_path": clk_rel,
            "clk_bytes": clk_out.stat().st_size,
            "clk_flags": _flags_list(recipe.flags),
            "cube_path": cube_rel,
            "cube_size": 17,
            "cube_bytes": cube_out.stat().st_size,
            "swatches": simulate_swatches_hex(recipe),
            "thumb": prev_rel,
            "previews": previews,
        })

    print(f"  [Community Erlla] Converted {len(entries)} filters from origin/gh-pages")
    return entries


def build_catalog(
    hearts_ace_repo: Path,
    erlla_repo: Path = DEFAULT_ERLLA_REPO,
    flog2_zip: Path = DEFAULT_FLOG2_ZIP,
    ref_photo: Path = DEFAULT_REF_PHOTO,
    preview_width: int = 840,
) -> dict[str, Any]:
    clk_dir = SITE_DIR / "downloads" / "clk"
    cube_dir = SITE_DIR / "downloads" / "cube"
    prev_dir = SITE_DIR / "assets" / "previews"

    # Clean previous generated downloads and previews to avoid stale files
    if clk_dir.exists():
        shutil.rmtree(clk_dir)
    if cube_dir.exists():
        shutil.rmtree(cube_dir)
    if prev_dir.exists():
        shutil.rmtree(prev_dir)
    clk_dir.mkdir(parents=True, exist_ok=True)
    cube_dir.mkdir(parents=True, exist_ok=True)
    prev_dir.mkdir(parents=True, exist_ok=True)

    if not ref_photo.exists():
        raise FileNotFoundError(f"Reference photo not found: {ref_photo}")

    # Prepare unified Sony ST reference photo
    base_im = ImageOps.exif_transpose(Image.open(ref_photo)).convert("RGB")
    base_im.thumbnail((preview_width, preview_width), Image.Resampling.LANCZOS)
    base_preview_rel = "assets/previews/_base_st.webp"
    base_im.save(SITE_DIR / base_preview_rel, format="WEBP", quality=86, method=4)
    base_rgb_f64 = np.asarray(base_im, dtype=np.float64) / 255.0
    base_x_cam_day = st_srgb_to_camera_linear(base_rgb_f64, illum=1)
    print(f"Using reference photo: {ref_photo} -> {base_im.size}")

    # 1. Sync latest tools/clk/*.py into site/py/clk/ for Pyodide in-browser converter
    # (Retains full support for Erlla .json, R5CUST4 .bin, DCP, XML, XMP, and CUBE)
    _copy_py_toolchain(SITE_DIR)

    # 2. Baseline ST ColorChecker swatches
    st_recipe = ClkRecipe(
        name="Sony ST",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM,
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16),
    )
    baseline_swatches = simulate_swatches_hex(st_recipe)

    entries: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Section 1: Author-converted filters (Fujifilm Official F-Log2)
    # ------------------------------------------------------------------
    author_entries = _build_author_flog2_entries(flog2_zip, base_rgb_f64, base_preview_rel, base_x_cam_day=base_x_cam_day)
    entries.extend(author_entries)

    # ------------------------------------------------------------------
    # Section 2: Third-party community — Hearts-Ace (#m4) library
    # ------------------------------------------------------------------
    m4_root = hearts_ace_repo / "m4-filters"
    if not m4_root.exists():
        raise FileNotFoundError(f"Hearts-Ace m4-filters directory not found: {m4_root}")

    ha_jsons = sorted(
        p for p in m4_root.rglob("*.json")
        if not p.name.endswith(".meta.json")
    )

    community_entries: list[dict[str, Any]] = []
    seen_ha_paths: set[str] = set()
    for jf in ha_jsons:
        cat_dir = jf.parent.name
        brand, sub_series, ascii_cat = HEARTS_ACE_DIR_TO_BRAND.get(
            cat_dir, ("other", cat_dir, _ascii_slug(cat_dir, fallback="other"))
        )

        meta_path = jf.with_name(f"{jf.stem}.meta.json")
        meta: dict[str, Any] = {}
        if meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))

        doc = json.loads(jf.read_text(encoding="utf-8"))
        raw_display_name = str(meta.get("name") or doc.get("name") or jf.stem).strip()
        short_name = str(meta.get("short_name") or jf.stem).strip()
        display_name, clk_name, icon_label, icon_fb = _resolve_community_display_and_icon(
            raw_display_name, short_name, brand, sub_series
        )

        recipe = convert_erlla_json(doc, name=clk_name)
        recipe.with_default_icon(label=icon_label, fallback_ascii=icon_fb)

        safe_cat = _ascii_slug(ascii_cat, fallback=brand)
        safe_file = _ascii_slug(jf.stem, fallback=_ascii_slug(short_name, fallback="look"))
        rel_key = f"{brand}/{safe_cat}_{safe_file}"
        if rel_key in seen_ha_paths:
            rel_key = f"{rel_key}_{len(seen_ha_paths)}"
        seen_ha_paths.add(rel_key)

        clk_rel = f"downloads/clk/hearts-ace/{rel_key}.clk"
        clk_out = SITE_DIR / clk_rel
        _assert_camera_ascii_filename(clk_out)
        clk_out.parent.mkdir(parents=True, exist_ok=True)
        recipe.save(clk_out)

        cube_rel = f"downloads/cube/hearts-ace/{rel_key}.cube"
        cube_out = SITE_DIR / cube_rel
        _assert_camera_ascii_filename(cube_out)
        export_slog3_cube_17(recipe, cube_out, title=f"{raw_display_name} (Hearts-Ace M4 SLog3)")

        entry_id = f"ha-{rel_key.replace('/', '-')}"
        prev_rel = f"assets/previews/{entry_id}.webp"
        _render_preview_webp(base_rgb_f64, recipe, SITE_DIR / prev_rel, base_x_cam_day=base_x_cam_day)
        previews = [
            {"path": base_preview_rel, "role": "camera", "label": "原图 (Sony ST)"},
            {"path": prev_rel, "role": "reference", "label": f"滤镜效果 ({display_name})"},
        ]

        te = meta.get("training_error") or {}
        de_mean = round(float(te["mean"]), 2) if isinstance(te.get("mean"), (int, float)) else None
        de_p95 = round(float(te["p95"]), 2) if isinstance(te.get("p95"), (int, float)) else None
        updated_at = str(meta.get("updated") or "2026-12-19")
        desc = str(meta.get("description") or f"{sub_series} · {short_name}").strip()

        community_entries.append({
            "id": entry_id,
            "name": display_name,
            "short_name": short_name,
            "clk_name": clk_name,
            "icon_label": icon_label,
            "clk_filename": clk_out.name,
            "group": "community",
            "group_label": "第三方社区",
            "brand": brand,
            "brand_label": BRAND_META[brand]["label"],
            "brand_short": BRAND_META[brand]["short"],
            "sub_series": sub_series,
            "description": desc,
            "delta_e_mean": de_mean,
            "delta_e_p95": de_p95,
            "updated_at": updated_at,
            "source_id": "hearts-ace-m4",
            "source_label": "Hearts-Ace (#m4)",
            "source_url": HEARTS_ACE_SITE_URL,
            "source_repo_url": HEARTS_ACE_REPO_URL,
            "source_note": f"源自 Hearts-Ace (#m4) 第三方开源社区（{cat_dir}/{jf.name}），已转换为 α7 IV 机内 .clk 与 17³ S-Log3 .cube",
            "clk_path": clk_rel,
            "clk_bytes": clk_out.stat().st_size,
            "clk_flags": _flags_list(recipe.flags),
            "cube_path": cube_rel,
            "cube_size": 17,
            "cube_bytes": cube_out.stat().st_size,
            "swatches": simulate_swatches_hex(recipe),
            "thumb": prev_rel,
            "previews": previews,
        })

    ha_count = len(community_entries)
    erlla_entries = _build_erlla_entries(erlla_repo, base_rgb_f64, base_preview_rel, base_x_cam_day=base_x_cam_day)
    erlla_count = len(erlla_entries)
    community_entries.extend(erlla_entries)
    entries.extend(community_entries)

    by_brand: dict[str, int] = {}
    for b in BRAND_META:
        c = sum(1 for e in entries if e["brand"] == b)
        if c > 0:
            by_brand[b] = c

    manifest = {
        "schema_version": 3,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "project": {
            "name": "A7 IV Color Lab",
            "repo": AUTHOR_REPO_URL,
            "clk_sd_path": "/PRIVATE/SONY/PRO/CLK/",
            "cube_sd_path": "/PRIVATE/SONY/PRO/LUT/",
        },
        "groups": [
            {
                "id": "author",
                "label": "作者转换",
                "short_label": "作者转换",
                "description": "由本项目作者亲自转换并校验色差的滤镜",
                "count": len(author_entries),
            },
            {
                "id": "community",
                "label": "第三方社区",
                "short_label": "第三方社区",
                "description": "整理自 Hearts-Ace (#m4) 与 Erlla (M4 Color Lab) 开源社区的滤镜库",
                "count": len(community_entries),
            },
        ],
        "brands": [
            {"id": b, "label": BRAND_META[b]["label"], "count": by_brand[b]}
            for b in by_brand
        ],
        "sources": [
            {
                "id": "author",
                "group": "author",
                "name": "作者转换",
                "short_name": "作者转换",
                "site_url": AUTHOR_REPO_URL,
                "repo_url": AUTHOR_REPO_URL,
                "description": "本项目作者转换的机内 .clk 与视频 17³ S-Log3 .cube 滤镜",
                "count": len(author_entries),
            },
            {
                "id": "hearts-ace-m4",
                "group": "community",
                "name": "Hearts-Ace (#m4)",
                "short_name": "Hearts-Ace",
                "site_url": HEARTS_ACE_SITE_URL,
                "repo_url": HEARTS_ACE_REPO_URL,
                "description": "Sony α7R V / α7 IV 第三方开源社区滤镜库",
                "count": ha_count,
            },
            {
                "id": "erlla-m4",
                "group": "community",
                "name": "Erlla (M4 Color Lab)",
                "short_name": "Erlla",
                "site_url": ERLLA_SITE_URL,
                "repo_url": ERLLA_REPO_URL,
                "description": "Sony α7 IV 原生参数开源滤镜库",
                "count": erlla_count,
            },
        ],
        "reference_photo": base_preview_rel,
        "baseline_swatches": baseline_swatches,
        "counts": {
            "total": len(entries),
            "by_group": {
                "author": len(author_entries),
                "community": len(community_entries),
            },
            "by_brand": by_brand,
            "by_source": {
                "author": len(author_entries),
                "hearts-ace-m4": ha_count,
                "erlla-m4": erlla_count,
            },
        },
        "filters": entries,
    }

    manifest_path = SITE_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"Built complete catalog: {len(entries)} filters "
        f"(Author={len(author_entries)}, Hearts-Ace={ha_count}, Erlla={erlla_count}) -> {manifest_path}"
    )
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Build A7 IV Color Lab catalog (Author + Community)")
    ap.add_argument("--hearts-ace-repo", type=Path, default=DEFAULT_HEARTS_ACE_REPO)
    ap.add_argument("--erlla-repo", type=Path, default=DEFAULT_ERLLA_REPO)
    ap.add_argument("--flog2-zip", type=Path, default=DEFAULT_FLOG2_ZIP, help="Path to Fujifilm official F-Log2.zip")
    ap.add_argument("--ref-photo", type=Path, default=DEFAULT_REF_PHOTO, help="Sony ST reference photo for all filter previews")
    ap.add_argument("--preview-width", type=int, default=840, help="Max width (px) for rendered WebP preview images")
    args = ap.parse_args()
    build_catalog(
        args.hearts_ace_repo,
        erlla_repo=args.erlla_repo,
        flog2_zip=args.flog2_zip,
        ref_photo=args.ref_photo,
        preview_width=args.preview_width,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
