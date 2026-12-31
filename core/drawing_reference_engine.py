"""
core/drawing_reference_engine.py — Universal Visual Reference Knowledge Bank & Online API Retrieval.

Supports:
  1. Indexed Local Visual Reference Sheets (`NIMO/memory/drawing_references/`):
     Automatically crops and indexes all 120+ categorized illustrations from the uploaded
     reference sheets (Humans & Families, Animals, Birds, Insects, Sea Animals, Reptiles &
     Amphibians, Fruits, Vegetables, Flowers, Plants & Trees, Places, Landscapes, Vehicles,
     Furniture/Objects, Electronics, Daily Essentials, Professions, Weather, Body Parts, Shapes)
     with clean label/border removal. Extensible at runtime via `register_custom_reference()`.
  2. Live Supported Internet Visual Reference APIs (NEVER scrapes Google Images):
     - Openverse API (`https://api.openverse.org/v1/images/`)
     - Wikimedia Commons API (`https://commons.wikimedia.org/w/api.php`)
     Respects image licenses & attribution metadata, scores candidates for clean foreground
     isolability, and caches retrieved references locally for instant future reuse.
  3. Graceful offline / abstract fallback flag so NIMO falls back seamlessly to
     Gemini Vision-Reasoned declarative vector planning when no suitable reference image exists.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
import requests

_NIMO_ROOT = Path(__file__).resolve().parent.parent

def _to_repo_rel(p: Path) -> str:
    try:
        return p.resolve().relative_to(_NIMO_ROOT.resolve()).as_posix()
    except Exception:
        return str(p)

def _resolve_ref_path(raw: str) -> Path:
    p = Path(str(raw or ''))
    return p if p.is_absolute() else (_NIMO_ROOT / p)
_REF_ROOT = _NIMO_ROOT / "memory" / "drawing_references"
_SHEETS_DIR = _REF_ROOT / "sheets"
_EXTRACTED_DIR = _REF_ROOT / "extracted"
_ONLINE_CACHE_DIR = _REF_ROOT / "online_cache"
_INDEX_PATH = _REF_ROOT / "index.json"
_INDEX_SCHEMA_VERSION = 2

_USER_AGENT = "NimoCompanion/2.1 (Personal AI Drawing Reference Engine; contact=local)"

# Canonical aliases so natural voice phrasings resolve accurately without false positives
_SUBJECT_ALIASES: dict[str, str] = {
    "airplane": "aeroplane",
    "plane": "aeroplane",
    "jet": "aeroplane",
    "aircraft": "aeroplane",
    "honeybee": "bee",
    "honey bee": "bee",
    "bumblebee": "bee",
    "sports car": "sports_car",
    "racing car": "sports_car",
    "race car": "sports_car",
    "supercar": "sports_car",
    "car": "car",
    "motorbike": "bike",
    "motorcycle": "bike",
    "father mother and child": "family",
    "father, mother and child": "family",
    "father mother child": "family",
    "parents and child": "family",
    "human family": "family",
    "family": "family",
    "man": "father",
    "male": "father",
    "gentleman": "father",
    "woman": "mother",
    "female": "mother",
    "lady": "mother",
    "human": "human_face",
    "person": "human_face",
    "humans": "family",
    "people": "family",
    "boy": "boy_child",
    "girl": "girl_child",
    "child": "boy_child",
    "graphes": "grapes",
    "grape": "grapes",
    "college": "school",
    "university": "school",
    "school building": "school",
    "college building": "school",
    "school bag": "bag",
    "backpack": "bag",
    "handbag": "bag",
    "croc": "crocodile",
    "gator": "crocodile",
    "planet earth": "earth",
    "globe": "earth",
    "world": "earth",
    "crescent moon": "moon",
    "full moon": "moon",
    "ballpoint pen": "pen",
    "fountain pen": "pen",
    "wooden pencil": "pencil",
    "eggplant": "brinjal",
    "aubergine": "brinjal",
    "cellphone": "mobile",
    "smartphone": "mobile",
    "mobile phone": "mobile",
    "phone": "mobile",
    "television": "tv",
    "desktop computer": "computer",
    "pc": "computer",
    "headphone": "headphones",
    "bottle": "water_bottle",
    "cup": "mug",
    "coffee mug": "mug",
    "eyeglasses": "glasses",
    "spectacles": "glasses",
    "wristwatch": "watch",
    "snowflake": "snow",
    "sea turtle": "sea_turtle",
    "tortoise": "turtle",
    "alligator": "crocodile",
    "cruise ship": "ship",
    "boat": "ship",
    "rose flower": "rose",
    "lotus flower": "lotus",
    "sunflower flower": "sunflower",
    "water fall": "waterfall",
    "mountains": "mountain",
    "clouds": "cloud",
    "trees": "tree",
    "grapes bunch": "grapes",
    "alarm clock": "clock",
    "wall clock": "clock",
    "policeman": "police",
    "police officer": "police",
    "fireman": "firefighter",
    "cook": "chef",
    "home": "house",
    "cottage": "house",
    # Tamil / Tanglish common subjects
    "யானை": "elephant",
    "நாய்": "dog",
    "சிங்கம்": "lion",
    "புலி": "tiger",
    "பூனை": "cat",
    "குதிரை": "horse",
    "மயில்": "peacock",
    "கிளி": "parrot",
    "கழுகு": "eagle",
    "ஆப்பிள்": "apple",
    "மாம்பழம்": "mango",
    "ரோஜா": "rose",
    "தாமரை": "lotus",
    "சூரியகாந்தி": "sunflower",
    "வண்ணத்துப்பூச்சி": "butterfly",
    "தேனீ": "bee",
    "மேகம்": "cloud",
    "சூரியன்": "sun",
    "மலை": "mountain",
    "அருவி": "waterfall",
    "கார்": "car",
    "விமானம்": "aeroplane",
    "சைக்கிள்": "bicycle",
    "டால்பின்": "dolphin",
    "கம்ப்யூட்டர்": "computer",
    "வீடு": "house",
    "முதலை": "crocodile",
}

# Exact Sheet 2 (30 crisp vector-outline cards, 5 rows x 6 cols)
_SHEET2_LAYOUT: list[list[tuple[str, str]]] = [
    [("elephant", "animals"), ("dog", "animals"), ("lion", "animals"), ("tiger", "animals"), ("cow", "animals"), ("cat", "animals")],
    [("apple", "fruits"), ("mango", "fruits"), ("banana", "fruits"), ("orange", "fruits"), ("grapes", "fruits"), ("watermelon", "fruits")],
    [("peacock", "birds"), ("parrot", "birds"), ("eagle", "birds"), ("sparrow", "birds"), ("pigeon", "birds"), ("duck", "birds")],
    [("car", "vehicles"), ("bike", "vehicles"), ("aeroplane", "vehicles"), ("bus", "vehicles"), ("train", "vehicles"), ("ship", "vehicles")],
    [("tree", "plants"), ("house", "buildings"), ("mountain", "landscapes"), ("waterfall", "landscapes"), ("computer", "electronics"), ("clock", "objects")],
]

# Exact Sheet 1 (30 rich pro-illustration cards, 5 rows x 6 cols; adds sports_car, peacock_open, horse, crow, truck, beach)
_SHEET1_LAYOUT: list[list[tuple[str, str]]] = [
    [("elephant", "animals"), ("dog", "animals"), ("lion", "animals"), ("tiger", "animals"), ("cat", "animals"), ("horse", "animals")],
    [("peacock", "birds"), ("parrot", "birds"), ("eagle", "birds"), ("pigeon", "birds"), ("crow", "birds"), ("sparrow", "birds")],
    [("apple", "fruits"), ("mango", "fruits"), ("banana", "fruits"), ("orange", "fruits"), ("grapes", "fruits"), ("watermelon", "fruits")],
    [("sports_car", "vehicles"), ("bike", "vehicles"), ("aeroplane", "vehicles"), ("bus", "vehicles"), ("truck", "vehicles"), ("train", "vehicles")],
    [("tree", "plants"), ("mountain", "landscapes"), ("waterfall", "landscapes"), ("beach", "landscapes"), ("house", "buildings"), ("clock", "objects")],
]
_SHEET1_ROW_BOUNDS = [(114, 314), (320, 508), (514, 696), (702, 846), (852, 1018)]
_SHEET1_COL_BOUNDS = [(8, 261), (265, 512), (516, 766), (769, 1026), (1029, 1276), (1278, 1527)]

# Exact Sheet 3 ("Everything in Our World" — 19 category boxes, 112 illustrated concepts!)
# Format: (x0, y0, x1, y1, category, [(name, col_weight), ...])
_SHEET3_BOXES: list[tuple[int, int, int, int, str, list[str]]] = [
    # Row 1: y = 114..307
    (8, 114, 500, 307, "humans", ["father", "mother", "boy_child", "girl_child", "family"]),
    (506, 114, 1030, 307, "animals", ["elephant", "lion", "tiger", "leopard", "cow", "horse"]),
    (1036, 114, 1528, 307, "birds", ["pigeon", "peacock", "eagle", "parrot", "sparrow", "owl"]),
    # Row 2: y = 310..455
    (8, 310, 500, 455, "insects", ["ant", "bee", "butterfly", "mosquito", "ladybug", "dragonfly"]),
    (506, 310, 1030, 455, "sea_animals", ["dolphin", "shark", "whale", "octopus", "fish", "sea_turtle"]),
    (1036, 310, 1528, 455, "reptiles", ["snake", "lizard", "crocodile", "frog", "turtle", "chameleon"]),
    # Row 3: y = 460..620
    (8, 460, 500, 620, "fruits", ["apple", "banana", "mango", "orange", "grapes", "watermelon"]),
    (506, 460, 1030, 620, "vegetables", ["carrot", "potato", "tomato", "brinjal", "cabbage", "onion"]),
    (1036, 460, 1528, 620, "plants_flowers", ["rose", "sunflower", "lotus", "tree", "cactus", "bamboo"]),
    # Row 4: y = 622..758
    (8, 622, 500, 758, "places", ["house", "school", "hospital", "temple", "mosque", "church"]),
    (506, 622, 1030, 758, "landscapes", ["mountain", "beach", "forest", "river", "waterfall", "desert"]),
    (1036, 622, 1528, 758, "vehicles", ["car", "bike", "bus", "truck", "train", "aeroplane"]),
    # Row 5: y = 760..887
    (8, 760, 500, 887, "furniture", ["chair", "table", "bed", "sofa", "cupboard", "lamp"]),
    (506, 760, 1030, 887, "electronics", ["laptop", "mobile", "tv", "computer", "camera", "headphones"]),
    (1036, 760, 1528, 887, "daily_essentials", ["water_bottle", "mug", "bag", "umbrella", "watch", "glasses"]),
    # Row 6: y = 890..1020 (4 category boxes)
    (8, 890, 434, 1020, "professions", ["doctor", "teacher", "police", "firefighter", "soldier", "chef"]),
    (440, 890, 804, 1020, "weather", ["sun", "cloud", "rain", "snow", "rainbow"]),
    (810, 890, 1184, 1020, "body_parts", ["eye", "ear", "nose", "mouth", "hand", "foot"]),
    (1190, 890, 1528, 1020, "shapes", ["circle", "square", "triangle", "rectangle", "star", "heart"]),
]

# Preferred sheet order per specific subject where one sheet has a clearly more iconic / fully colored composition
_PREFER_SHEET1_SUBJECTS = frozenset({"sports_car", "horse", "crow", "truck", "beach"})


@dataclass
class ReferenceResult:
    found: bool
    subject: str
    canonical_key: str
    category: str = "general"
    image_path: str = ""
    image_bgr: Optional[np.ndarray] = None
    has_alpha: bool = False
    source: str = "none"  # "local_sheet" | "online_cache" | "openverse" | "wikimedia" | "user_upload" | "none"
    license_info: str = ""
    source_url: str = ""
    retrieval_ms: float = 0.0
    note: str = ""

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "found": self.found,
            "subject": self.subject,
            "canonical_key": self.canonical_key,
            "category": self.category,
            "image_path": self.image_path,
            "source": self.source,
            "license_info": self.license_info,
            "source_url": self.source_url,
            "retrieval_ms": round(self.retrieval_ms, 1),
            "note": self.note,
        }


def normalize_drawing_subject(raw: str) -> tuple[str, str]:
    """Normalize a natural-language drawing request into (clean_phrase, canonical_key)."""
    s = (raw or "").strip().lower()
    s = re.sub(r"^(?:please\s+)?(?:open\s+(?:ms\s+)?paint\s+and\s+)?(?:draw|paint|sketch|create|make)\s+", "", s)
    s = re.sub(r"\s+in\s+(?:ms\s+|microsoft\s+)?paint\s*$", "", s)
    s = re.sub(r"^(?:me\s+)?(?:a\s+|an\s+|the\s+)", "", s)
    s = re.sub(r"^(?:realistic|professional|detailed|beautiful|cute|simple|colored|coloured|colorful|colourful)\s+", "", s)
    s = re.sub(r"[.!?;:]+$", "", s).strip()
    s = re.sub(r"\s+", " ", s)

    if s in _SUBJECT_ALIASES:
        return s, _SUBJECT_ALIASES[s]
    s_nopunct = re.sub(r"[,&]+", " ", s)
    s_nopunct = re.sub(r"\s+", " ", s_nopunct).strip()
    if s_nopunct in _SUBJECT_ALIASES:
        return s, _SUBJECT_ALIASES[s_nopunct]
    # Preserve multi-word exact phrase as key (e.g. "human face" -> "human_face")
    key = re.sub(r"[^a-z0-9\u0B80-\u0BFF]+", "_", s_nopunct).strip("_")
    return s, key or "subject"


def _trim_sheet_card_white_and_badge(crop: np.ndarray, *, strip_top_frac: float, strip_bottom_frac: float, strip_tl_badge: bool = False) -> np.ndarray:
    """Cleanly remove card headers, bottom text labels, thin card borders, and corner numbers,
    then add an 8px white safety margin so no subject outline ever touches the crop border."""
    h, w = crop.shape[:2]
    y0 = max(4, int(round(h * strip_top_frac)))
    y1 = max(y0 + 16, int(round(h * (1.0 - strip_bottom_frac))))
    x0 = max(5, int(round(w * 0.035)))
    x1 = max(x0 + 16, int(round(w * 0.965)))
    sub = crop[y0:y1, x0:x1].copy()
    if strip_tl_badge and sub.shape[0] > 40 and sub.shape[1] > 40:
        bh = min(34, int(sub.shape[0] * 0.19))
        bw = min(44, int(sub.shape[1] * 0.19))
        corner = sub[:bh, :bw]
        if float(corner.mean()) < 238.0:
            sub[:bh, :bw] = 255
    return cv2.copyMakeBorder(sub, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=(255, 255, 255))


def _trim_sheet2_card(raw_card: np.ndarray) -> np.ndarray:
    """Precision crop for Sheet 2 cards: dynamically locates the top edge of the light-blue bottom
    label pill so paws, hooves, wheels, and closed bottom outlines are NEVER sawed off."""
    ch, cw = raw_card.shape[:2]
    # Locate light-blue label pill in bottom 32% of card (B - R > 12 and B > 180)
    y_start = int(ch * 0.68)
    mid = raw_card[y_start:, cw // 4 : (3 * cw) // 4]
    if mid.size > 0:
        is_blue = ((mid[:, :, 0].astype(np.int16) - mid[:, :, 2].astype(np.int16)) > 12) & (mid[:, :, 0] > 180)
        pill_rows = np.where(is_blue.mean(axis=1) > 0.32)[0]
        bot_y = (y_start + int(pill_rows[0]) - 2) if pill_rows.size else int(ch * 0.83)
    else:
        bot_y = int(ch * 0.83)
    bot_y = max(int(ch * 0.65), min(ch - 3, bot_y))
    sub = raw_card[2:bot_y, 2 : max(18, cw - 2)].copy()
    # Erase only Sheet 2's small dark rounded number pill in top-left corner
    if sub.shape[0] > 44 and sub.shape[1] > 52:
        bh = min(36, int(sub.shape[0] * 0.21))
        bw = min(46, int(sub.shape[1] * 0.20))
        corner_gray = cv2.cvtColor(sub[:bh, :bw], cv2.COLOR_BGR2GRAY)
        if float((corner_gray < 140).mean()) > 0.12:
            sub[:bh, :bw] = 255
    return cv2.copyMakeBorder(sub, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=(255, 255, 255))


def _trim_sheet1_card(raw_card: np.ndarray) -> np.ndarray:
    """Precision crop for Sheet 1 cards: dynamically locates the bottom edge of the colored top
    title strip so animal heads, ears, and clock bells are NEVER sliced off."""
    ch, cw = raw_card.shape[:2]
    hsv = cv2.cvtColor(raw_card, cv2.COLOR_BGR2HSV)
    m_w = max(8, min(22, cw // 10))
    margins = np.concatenate([hsv[:, 5 : 5 + m_w, :], hsv[:, max(6, cw - 5 - m_w) : cw - 5, :]], axis=1)
    white_m = ((margins[:, :, 1] < 18) & (margins[:, :, 2] > 236)).mean(axis=1)
    hi_row = min(ch - 20, max(24, int(ch * 0.34)))
    hits = np.where(white_m[18:hi_row] > 0.65)[0]
    top_y = (18 + int(hits[0]) + 1) if hits.size else int(ch * 0.22)
    top_y = max(16, min(int(ch * 0.32), top_y))
    sub = raw_card[top_y : max(top_y + 20, ch - 4), 4 : max(20, cw - 4)].copy()
    return cv2.copyMakeBorder(sub, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=(255, 255, 255))


def _dp_valley_cuts(col_ink: np.ndarray, n: int, *, min_w_frac: float = 0.52, max_w_frac: float = 1.75) -> list[int]:
    """Dynamic-programming optimal N-cut valley splitter for tightly packed horizontal rows."""
    iw = len(col_ink)
    if n <= 1 or iw < n * 10:
        return [int(round(i * iw / max(1, n))) for i in range(n + 1)]
    step = iw / float(n)
    min_w = max(16, int(step * min_w_frac))
    max_w = max(min_w + 10, int(step * max_w_frac))
    sm = np.convolve(col_ink.astype(np.float64), [0.2, 0.6, 0.2], mode="same")
    inf = 1e18
    dp = np.full((n + 1, iw + 1), inf, dtype=np.float64)
    prev = np.full((n + 1, iw + 1), -1, dtype=np.int32)
    dp[0, 0] = 0.0
    for k in range(1, n + 1):
        xs = [iw] if k == n else range(k * min_w, min(iw - (n - k) * min_w, k * max_w) + 1)
        for x in xs:
            cut_cost = 0.0 if k == n else (float(sm[x]) * 100.0 + float(col_ink[x]) * 200.0)
            lo = max(0, x - max_w)
            hi = min(iw, x - min_w)
            if lo > hi:
                continue
            best_c = inf
            best_p = -1
            for p in range(lo, hi + 1):
                if dp[k - 1, p] >= inf * 0.5:
                    continue
                w = x - p
                reg = 0.002 * ((w - step) / step) ** 2
                c = dp[k - 1, p] + cut_cost + reg
                if c < best_c:
                    best_c = c
                    best_p = p
            dp[k, x] = best_c
            prev[k, x] = best_p
    if prev[n, iw] < 0:
        return [int(round(i * iw / float(n))) for i in range(n + 1)]
    cuts = [iw]
    cur = iw
    for k in range(n, 0, -1):
        cur = int(prev[k, cur])
        cuts.append(cur)
    cuts.reverse()
    return cuts


def _clean_edge_neighbor_fragments(crop: np.ndarray) -> np.ndarray:
    """Remove tiny disconnected neighbor fragments touching the far-left or far-right cut edge."""
    if crop is None or crop.size == 0:
        return crop
    h, w = crop.shape[:2]
    if h < 20 or w < 20:
        return crop
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = ((g < 224) | (hsv[:, :, 1] > 28)).astype(np.uint8) * 255
    n_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n_lbl <= 2:
        return crop
    areas = [int(stats[i, cv2.CC_STAT_AREA]) for i in range(1, n_lbl)]
    max_a = max(areas) if areas else 0
    out = crop.copy()
    for i in range(1, n_lbl):
        x, y, cw, ch, a = [int(v) for v in stats[i]]
        touches_side = (x <= 1) or (x + cw >= w - 1)
        near_center = (x <= w * 0.45) and (x + cw >= w * 0.55)
        if touches_side and (not near_center) and a < max(260, int(max_a * 0.14)):
            cm = (lbls == i).astype(np.uint8) * 255
            cm = cv2.dilate(cm, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
            out[cm > 0] = 255
    return out


def _slice_sheet3_box_items(box_img: np.ndarray, item_names: list[str]) -> list[tuple[str, np.ndarray]]:
    """Precision 2D Connected-Component extractor for Sheet 3 category boxes.
    Cleanly separates horizontally-overlapping illustrations (such as Crocodile's long snout
    extending over Frog's leg and its tail curling under Lizard's head) with ZERO clipping
    and ZERO neighbor fragments, falling back to DP valley cutting for touching panoramas."""
    bh, bw = box_img.shape[:2]
    n = len(item_names)
    if n <= 0:
        return []

    # 1. Detect exact art band: below top colored category banner, above bottom black text labels
    hsv_box = cv2.cvtColor(box_img, cv2.COLOR_BGR2HSV)
    wf = ((hsv_box[:, 18 : max(24, bw - 18), 1] < 24) & (hsv_box[:, 18 : max(24, bw - 18), 2] > 234)).mean(axis=1)
    ct = np.where(wf[22 : max(26, int(bh * 0.36))] > 0.25)[0]
    top_y = (22 + int(ct[0]) + 3) if ct.size else max(28, int(round(bh * 0.265)))

    g_box = cv2.cvtColor(box_img[:, 12 : max(24, bw - 12)], cv2.COLOR_BGR2GRAY)
    dark_row = (g_box < 130).mean(axis=1)
    lbl_start = int(bh * 0.74)
    lbl_zone = dark_row[lbl_start : max(lbl_start + 2, bh - 6)]
    tp = np.where(lbl_zone > 0.02)[0]
    bot_y = max(top_y + 32, lbl_start + int(tp[0]) - 2) if tp.size else max(top_y + 24, int(round(bh * 0.805)))
    bot_y = min(bh - 10, bot_y)

    inner = box_img[top_y:bot_y, 8 : max(24, bw - 8)]
    ih, iw = inner.shape[:2]

    # Family box has asymmetric proportions (4 portraits + 1 wide group portrait on right)
    if item_names == ["father", "mother", "boy_child", "girl_child", "family"]:
        fracs = [0.0, 0.165, 0.342, 0.502, 0.652, 1.0]
        out: list[tuple[str, np.ndarray]] = []
        for idx, nm in enumerate(item_names):
            x0 = int(round(iw * fracs[idx]))
            x1 = int(round(iw * fracs[idx + 1]))
            crop = _clean_edge_neighbor_fragments(inner[:, x0 : max(x0 + 12, x1)].copy())
            padded = cv2.copyMakeBorder(crop, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=(255, 255, 255))
            out.append((nm, padded))
        return out

    # 2. Primary path: 2D Connected-Component isolation (handles horizontally overlapping tails/snouts!)
    ig = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)
    ihsv = cv2.cvtColor(inner, cv2.COLOR_BGR2HSV)
    bg_med = np.median(inner.reshape(-1, 3), axis=0).astype(np.float32)
    dist_bg = np.linalg.norm(inner.astype(np.float32) - bg_med[None, None, :], axis=2)
    fg_cc = ((dist_bg > 26.0) & ((ig < 220) | (ihsv[:, :, 1] > 28))).astype(np.uint8) * 255
    fg_cc[:3, :] = 0

    n_lbl, lbls, stats, cents = cv2.connectedComponentsWithStats(fg_cc, connectivity=8)
    major: list[tuple[float, int, int, int, int, int, int]] = []
    satellites: list[tuple[float, int, int, int, int, int, int]] = []
    for li in range(1, n_lbl):
        x, y, w, h, a = [int(v) for v in stats[li]]
        if w > iw * 0.55 and h < 12:
            continue  # Ignore top header bleed strip
        if a >= 460:
            major.append((float(cents[li][0]), x, y, w, h, a, li))
        elif a >= 45 and y > 2:
            satellites.append((float(cents[li][0]), x, y, w, h, a, li))
    major.sort(key=lambda t: t[0])

    if len(major) == n:
        # Attach small satellite components (e.g., flag, keyboard/mouse, floating leaf/wing) to nearest major item
        attached: dict[int, list[int]] = {m[6]: [m[6]] for m in major}
        for s_cx, sx, sy, sw, sh, sa, s_li in satellites:
            # Skip tiny specks right at left/right card border
            if sx <= 2 or (sx + sw) >= iw - 2:
                continue
            nearest = min(major, key=lambda m: abs(m[0] - s_cx))
            if abs(nearest[0] - s_cx) <= (iw / float(n)) * 0.65:
                attached[nearest[6]].append(s_li)

        out = []
        k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        for idx, nm in enumerate(item_names):
            _, x, y, w, h, _, li = major[idx]
            grp_ids = set(attached[li])
            cm = np.isin(lbls, list(grp_ids)).astype(np.uint8) * 255
            ys_m, xs_m = np.where(cm > 0)
            yA, yB = max(0, int(ys_m.min()) - 2), min(ih, int(ys_m.max()) + 3)
            xA, xB = max(0, int(xs_m.min()) - 2), min(iw, int(xs_m.max()) + 3)
            cm_dil = cv2.dilate(cm, k5, iterations=1)
            other = ((fg_cc > 0) & (~np.isin(lbls, list(grp_ids)))).astype(np.uint8) * 255
            keep = cv2.bitwise_and(cm_dil, cv2.bitwise_not(other))
            sub = inner[yA:yB, xA:xB].copy()
            sub[keep[yA:yB, xA:xB] == 0] = 255
            padded = cv2.copyMakeBorder(sub, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=(255, 255, 255))
            out.append((nm, padded))
        return out

    # 3. Fallback for touching rows / continuous panoramas: DP optimal valley cutting + edge-fragment cleanup
    ink_f = (fg_cc > 0).astype(np.float32)
    col_ink = ink_f[:-4, :].mean(axis=0) if ink_f.shape[0] > 12 else ink_f.mean(axis=0)
    cuts = _dp_valley_cuts(col_ink, n)
    out = []
    for idx, nm in enumerate(item_names):
        x0, x1 = cuts[idx], cuts[idx + 1]
        crop = _clean_edge_neighbor_fragments(inner[:, x0 : max(x0 + 12, x1)].copy())
        padded = cv2.copyMakeBorder(crop, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        out.append((nm, padded))
    return out


class DrawingReferenceEngine:
    """Extensible local reference sheet knowledge bank + live Openverse / Wikimedia Commons retriever."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._index: dict[str, dict[str, Any]] = {}
        self._loaded = False

    def ensure_indexed(self, *, force: bool = False) -> dict[str, dict[str, Any]]:
        with self._lock:
            if self._loaded and not force and self._index:
                return self._index
            _REF_ROOT.mkdir(parents=True, exist_ok=True)
            _EXTRACTED_DIR.mkdir(parents=True, exist_ok=True)
            _ONLINE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

            if not force and _INDEX_PATH.is_file():
                try:
                    data = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
                    if (
                        isinstance(data, dict)
                        and int(data.get("__schema_version__") or 0) >= _INDEX_SCHEMA_VERSION
                        and len(data) >= 80
                    ):
                        self._index = {k: v for k, v in data.items() if not k.startswith("__")}
                        self._loaded = True
                        return self._index
                except Exception:
                    pass

            self._build_index_from_sheets()
            self._loaded = True
            return self._index

    def _build_index_from_sheets(self) -> None:
        idx: dict[str, dict[str, Any]] = {}

        def _register(key: str, category: str, crop: np.ndarray, sheet_tag: str, priority: int) -> None:
            if crop is None or crop.size == 0 or crop.shape[0] < 24 or crop.shape[1] < 24:
                return
            out_file = _EXTRACTED_DIR / f"{sheet_tag}_{key}.png"
            cv2.imwrite(str(out_file), crop)
            existing = idx.get(key)
            entry = {
                "canonical_key": key,
                "category": category,
                "image_path": _to_repo_rel(out_file),
                "source": "local_sheet",
                "sheet": sheet_tag,
                "priority": priority,
                "width": int(crop.shape[1]),
                "height": int(crop.shape[0]),
            }
            # Keep all variants while promoting the highest-priority clean reference as primary
            if existing is None:
                entry["variants"] = [str(out_file)]
                idx[key] = entry
            else:
                variants = list(existing.get("variants") or [])
                rel_out = _to_repo_rel(out_file)
                if rel_out not in variants:
                    variants.append(rel_out)
                if priority > int(existing.get("priority", 0)):
                    entry["variants"] = variants
                    idx[key] = entry
                else:
                    existing["variants"] = variants

        # 1. Index Sheet 2 (30 crisp vector-outline cards — highest clarity for Paint!)
        s2_path = _SHEETS_DIR / "sheet2_30_clean_vector.jpg"
        if s2_path.is_file():
            img2 = cv2.imread(str(s2_path))
            gray2 = cv2.cvtColor(img2, cv2.COLOR_BGR2GRAY)
            edges2 = (gray2 < 120).astype(np.uint8) * 255
            cnts, _ = cv2.findContours(edges2, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            boxes2 = []
            for c in cnts:
                x, y, w, h = cv2.boundingRect(c)
                if 180 <= w <= 300 and 140 <= h <= 240:
                    boxes2.append((x, y, w, h))
            boxes2.sort(key=lambda b: (b[1] // 120, b[0]))
            if len(boxes2) == 30:
                for i, (x, y, w, h) in enumerate(boxes2):
                    r, col = divmod(i, 6)
                    nm, cat = _SHEET2_LAYOUT[r][col]
                    raw_card = img2[y + 5 : y + h - 5, x + 5 : x + w - 5]
                    clean = _trim_sheet2_card(raw_card)
                    prio = 85 if nm in _PREFER_SHEET1_SUBJECTS else 100
                    _register(nm, cat, clean, "sheet2", prio)

        # 2. Index Sheet 1 (30 rich pro-illustration cards — excels for Peacock open fan, Sports Car, Horse, Beach, Truck, Crow)
        s1_path = _SHEETS_DIR / "sheet1_30_pro_categories.jpg"
        if s1_path.is_file():
            img1 = cv2.imread(str(s1_path))
            for r, (y0, y1) in enumerate(_SHEET1_ROW_BOUNDS):
                for c, (x0, x1) in enumerate(_SHEET1_COL_BOUNDS):
                    nm, cat = _SHEET1_LAYOUT[r][c]
                    raw_card = img1[y0 + 3 : y1 - 3, x0 + 4 : x1 - 4]
                    clean = _trim_sheet1_card(raw_card)
                    prio = 105 if nm in _PREFER_SHEET1_SUBJECTS else 80
                    _register(nm, cat, clean, "sheet1", prio)

        # 3. Index Sheet 3 ("Everything in Our World" — 112 concepts across 19 categories!)
        s3_path = _SHEETS_DIR / "sheet3_everything_in_our_world.jpg"
        if s3_path.is_file():
            img3 = cv2.imread(str(s3_path))
            for (x0, y0, x1, y1, cat, items) in _SHEET3_BOXES:
                box_img = img3[y0:y1, x0:x1]
                for nm, item_crop in _slice_sheet3_box_items(box_img, items):
                    prio = 70
                    _register(nm, cat, item_crop, "sheet3", prio)
                    # Extract clean centered head+face portrait for "human_face" from Sheet 3's Father card
                    if nm == "father" and item_crop.shape[0] > 40 and item_crop.shape[1] > 30:
                        fh, fw = item_crop.shape[:2]
                        face_crop = item_crop[: int(fh * 0.72), int(fw * 0.06) : int(fw * 0.94)].copy()
                        _register("human_face", "humans", face_crop, "sheet3", 90)

        # Preserve any previously cached online or user-uploaded references (preferring higher-priority high-res uploads/SVGs)
        if _INDEX_PATH.is_file():
            try:
                old = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
                if isinstance(old, dict):
                    for k, v in old.items():
                        if k.startswith("__") or not isinstance(v, dict):
                            continue
                        if not _resolve_ref_path(str(v.get("image_path") or "")).is_file():
                            continue
                        if k not in idx:
                            idx[k] = v
                        elif str(v.get("source") or "") in ("user_upload", "wikimedia", "openverse") and int(v.get("priority") or 0) > int(idx[k].get("priority") or 0):
                            variants = list(idx[k].get("variants") or [])
                            if str(v.get("image_path")) not in variants:
                                variants.insert(0, str(v.get("image_path")))
                            v_copy = dict(v)
                            v_copy["variants"] = variants
                            idx[k] = v_copy
            except Exception:
                pass

        self._index = idx
        self._save_index()

    def _save_index(self) -> None:
        try:
            _INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
            payload: dict[str, Any] = {"__schema_version__": _INDEX_SCHEMA_VERSION}
            payload.update(self._index)
            _INDEX_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def list_indexed_concepts(self) -> list[str]:
        idx = self.ensure_indexed()
        return sorted(idx.keys())

    def register_custom_reference(
        self,
        subject: str,
        image_path: str,
        *,
        category: str = "custom",
        source: str = "user_upload",
        license_info: str = "",
        source_url: str = "",
    ) -> dict[str, Any]:
        """Add a new reference image dynamically to NIMO's reusable knowledge bank."""
        _, key = normalize_drawing_subject(subject)
        p = Path(image_path)
        if not p.is_file():
            return {"ok": False, "error": f"Reference image not found: {image_path}"}
        img = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
        if img is None:
            return {"ok": False, "error": f"Could not decode image: {image_path}"}
        self.ensure_indexed()
        with self._lock:
            self._index[key] = {
                "canonical_key": key,
                "category": category,
                "image_path": _to_repo_rel(p),
                "source": source,
                "license_info": license_info,
                "source_url": source_url,
                "priority": 95 if source == "user_upload" else 65,
                "width": int(img.shape[1]),
                "height": int(img.shape[0]),
            }
            self._save_index()
        return {"ok": True, "canonical_key": key, "image_path": str(p.resolve())}

    def find_local_reference(self, subject: str) -> Optional[ReferenceResult]:
        t0 = time.perf_counter()
        idx = self.ensure_indexed()
        clean_phrase, key = normalize_drawing_subject(subject)

        # 1. Exact canonical key match
        hit = idx.get(key)
        # 2. Try singular/plural normalization (e.g. "butterflies" -> "butterfly", "elephants" -> "elephant")
        if hit is None:
            cand_keys = []
            if key.endswith("ies") and len(key) > 4:
                cand_keys.append(key[:-3] + "y")
            if key.endswith("es") and len(key) > 3:
                cand_keys.append(key[:-2])
            if key.endswith("s") and len(key) > 3:
                cand_keys.append(key[:-1])
            for ck in cand_keys:
                if ck in idx:
                    hit = idx[ck]
                    break
        # 3. Handle color-prefixed known concepts cleanly (e.g. "red rose" -> "rose", "blue butterfly" -> "butterfly")
        if hit is None and "_" in key:
            _COLOR_WORDS = {"red", "blue", "green", "yellow", "orange", "purple", "pink", "black", "white", "brown", "grey", "gray", "golden", "gold", "silver", "dark", "light", "bright", "big", "small", "little", "baby", "realistic", "cartoon", "beautiful"}
            toks = [t for t in key.split("_") if t not in _COLOR_WORDS]
            stripped_key = "_".join(toks)
            if stripped_key in _SUBJECT_ALIASES:
                stripped_key = _SUBJECT_ALIASES[stripped_key]
            if stripped_key and stripped_key in idx:
                hit = idx[stripped_key]

        if hit is None:
            return None

        img_p = _resolve_ref_path(str(hit.get("image_path") or ""))
        if not img_p.is_file():
            return None
        img = cv2.imread(str(img_p), cv2.IMREAD_UNCHANGED)
        if img is None:
            return None
        has_alpha = (img.ndim == 3 and img.shape[2] == 4)
        return ReferenceResult(
            found=True,
            subject=subject,
            canonical_key=str(hit.get("canonical_key") or key),
            category=str(hit.get("category") or "general"),
            image_path=str(img_p),
            image_bgr=img,
            has_alpha=has_alpha,
            source=str(hit.get("source") or "local_sheet"),
            license_info=str(hit.get("license_info") or "User-provided reference sheet"),
            source_url=str(hit.get("source_url") or ""),
            retrieval_ms=(time.perf_counter() - t0) * 1000.0,
            note=f"Matched indexed local reference '{hit.get('canonical_key')}' ({hit.get('source')}).",
        )

    @staticmethod
    def _score_candidate_image(img: np.ndarray) -> float:
        """Score a downloaded reference image for clean foreground-background separation & drawing clarity."""
        if img is None or img.size == 0:
            return -1.0
        h, w = img.shape[:2]
        if w < 120 or h < 120:
            return -1.0
        aspect = w / float(max(1, h))
        if aspect < 0.35 or aspect > 2.8:
            return 0.1

        score = 0.45
        # Transparent PNG (e.g. Wikimedia SVG render!) is gold standard for exact foreground isolation
        if img.ndim == 3 and img.shape[2] == 4:
            alpha = img[:, :, 3]
            fg_ratio = float((alpha > 30).mean())
            if 0.08 <= fg_ratio <= 0.88:
                return 0.98
            return 0.35

        bgr = img[:, :, :3] if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        # Check border uniformity (clean studio/white/illustration background scores high!)
        border = np.concatenate([bgr[0, :], bgr[-1, :], bgr[:, 0], bgr[:, -1]], axis=0)
        border_std = float(border.std())
        border_mean = float(border.mean())
        if border_std < 18.0 and border_mean > 220.0:
            score += 0.42  # Crisp white studio/illustration background
        elif border_std < 28.0:
            score += 0.25  # Uniform solid background
        # Check healthy edge/detail density in center
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 60, 150)
        edge_dens = float((edges > 0).mean())
        if 0.015 <= edge_dens <= 0.28:
            score += 0.12
        return min(1.0, score)

    def _download_and_decode(self, url: str, timeout_s: float = 5.0) -> Optional[np.ndarray]:
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": _USER_AGENT},
                timeout=timeout_s,
            )
            if resp.status_code != 200 or len(resp.content) < 1500 or len(resp.content) > 6_000_000:
                return None
            arr = np.frombuffer(resp.content, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
            return img
        except Exception:
            return None

    @staticmethod
    def _candidate_matches_subject(title: str, query: str) -> bool:
        """Verify an online candidate's title/filename genuinely matches the requested subject
        and reject unrelated icons, maps, road signs, flags, logos, and multi-panel textbook diagrams."""
        tl = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
        if not tl:
            return False
        _BAD_WORDS = (
            "radar", "flag of", "coat of arms", "locator map", "map of", "traffic sign",
            "road sign", "prohibited", "no ", "warning sign", "pictogram", "button",
            "arrow", "graph", "chart", "diagram", "logo", "emblem", "seal of", "stamp",
            "coin", "banknote", "signpost", "mutcd", "vienna convention", "iso 7010",
            "evolution", "numbers", "growth", "figures", "illustrating", "anatomy",
            "parts of", "labelled", "labeled", "timeline", "comparison", "plate ",
            "psm ", "schema", "blueprint", "cross section", "cutaway", "exploded",
            "stages", "sequence", "collection", "set of", "mul", "skeleton", "skull",
            "embryo", "fetus", "muscle", "nerve", "medical", "surgical", "x ray",
            "back view", "side view diagram", "strutting", "100 cm", "faces",
        )
        if any(b in tl for b in _BAD_WORDS):
            return False

        q_words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) >= 3 and w not in ("the", "and", "for", "with", "realistic", "drawing", "illustration")]
        if not q_words:
            return True

        # Synonym expansion for natural subject matching
        _SYNS: dict[str, tuple[str, ...]] = {
            "bicycle": ("bicycle", "bike", "cycle", "velo"),
            "face": ("face", "portrait", "head", "visage"),
            "human": ("human", "person", "woman", "man", "girl", "boy", "face", "portrait"),
            "guitar": ("guitar", "acoustic"),
            "car": ("car", "automobile", "sedan", "coupe"),
        }
        # Require the head noun (or synonym) to appear in the title/filename
        head = q_words[-1]
        head_alts = _SYNS.get(head, (head,))
        if not any(re.search(rf"\b{re.escape(alt)}", tl) for alt in head_alts):
            return False
        return True

    def _query_wikimedia_commons(self, query: str, timeout_s: float = 3.2, *, deadline: Optional[float] = None) -> list[dict[str, str]]:
        """Query official Wikimedia Commons MediaWiki API (bounded wall-clock deadline to eliminate 20-50s stalls!)."""
        out: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        ex = "-diagram -evolution -numbers -growth -anatomy -parts -labelled -labeled -sign -map -flag -mul -skull -skeleton"
        queries = (
            f'intitle:"{query}" svg {ex}',
            f'intitle:"{query}" (clipart OR cartoon OR openclipart OR twemoji OR openmoji OR noto) {ex}',
            f'intitle:"{query}" (illustration OR drawing OR vector) {ex}',
            f'intitle:"{query}" {ex}',
        )
        hard_dl = deadline if deadline is not None else (time.perf_counter() + max(1.5, timeout_s))
        for search_q in queries:
            rem = hard_dl - time.perf_counter()
            if rem <= 0.35:
                break
            try:
                params = {
                    "action": "query",
                    "generator": "search",
                    "gsrnamespace": "6",
                    "gsrsearch": search_q,
                    "gsrlimit": "12",
                    "prop": "imageinfo",
                    "iiprop": "url|mime|extmetadata",
                    "iiurlwidth": "640",
                    "format": "json",
                }
                r = requests.get(
                    "https://commons.wikimedia.org/w/api.php",
                    params=params,
                    headers={"User-Agent": _USER_AGENT},
                    timeout=min(2.2, rem),
                )
                if r.status_code != 200:
                    continue
                pages = (r.json().get("query") or {}).get("pages") or {}
                for pg in pages.values():
                    title = str(pg.get("title") or "")
                    if not self._candidate_matches_subject(title, query):
                        continue
                    infos = pg.get("imageinfo") or []
                    if not infos:
                        continue
                    ii = infos[0]
                    mime = str(ii.get("mime") or "").lower()
                    if not any(m in mime for m in ("image/png", "image/jpeg", "image/svg", "image/webp")):
                        continue
                    # Always prefer thumburl (640px PNG render — works cleanly for SVGs too!)
                    dl_url = str(ii.get("thumburl") or ii.get("url") or "").strip()
                    if not dl_url or dl_url.lower().endswith(".svg") or dl_url in seen_urls:
                        continue
                    seen_urls.add(dl_url)
                    meta = ii.get("extmetadata") or {}
                    lic = str((meta.get("LicenseShortName") or {}).get("value") or "Wikimedia Commons").strip()
                    out.append({
                        "url": dl_url,
                        "source_url": str(ii.get("descriptionurl") or dl_url),
                        "license": lic,
                        "provider": "wikimedia",
                        "title": title,
                    })
                if len(out) >= 6:
                    break
            except Exception:
                continue
        return out

    def _query_openverse(self, query: str, timeout_s: float = 3.0, *, deadline: Optional[float] = None) -> list[dict[str, str]]:
        """Query official Openverse open-licensed image API (bounded wall-clock deadline!)."""
        out: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        hard_dl = deadline if deadline is not None else (time.perf_counter() + max(1.5, timeout_s))
        for q_try in (f"{query} illustration", f"{query} drawing", query):
            rem = hard_dl - time.perf_counter()
            if rem <= 0.35:
                break
            try:
                params = {
                    "q": q_try,
                    "page_size": "10",
                    "mature": "false",
                }
                r = requests.get(
                    "https://api.openverse.org/v1/images/",
                    params=params,
                    headers={"User-Agent": _USER_AGENT},
                    timeout=min(2.0, rem),
                )
                if r.status_code != 200:
                    continue
                for item in (r.json().get("results") or [])[:10]:
                    title = str(item.get("title") or "")
                    if not self._candidate_matches_subject(title, query):
                        continue
                    dl_url = str(item.get("thumbnail") or item.get("url") or "").strip()
                    if not dl_url or dl_url in seen_urls:
                        continue
                    seen_urls.add(dl_url)
                    lic = f"{item.get('license', 'CC')} {item.get('license_version', '')}".strip()
                    out.append({
                        "url": dl_url,
                        "source_url": str(item.get("foreign_landing_url") or item.get("url") or dl_url),
                        "license": f"Openverse ({lic})",
                        "provider": "openverse",
                        "title": title,
                    })
                if len(out) >= 5:
                    break
            except Exception:
                continue
        return out

    def search_online_reference(self, subject: str, *, timeout_s: float = 7.0) -> Optional[ReferenceResult]:
        """Retrieve a clean, licensed visual reference from Openverse / Wikimedia Commons and cache locally."""
        t0 = time.perf_counter()
        clean_phrase, key = normalize_drawing_subject(subject)
        _ONLINE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_png = _ONLINE_CACHE_DIR / f"{key}.png"
        cache_meta = _ONLINE_CACHE_DIR / f"{key}.json"

        # 1. Instant online cache hit
        if cache_png.is_file():
            img = cv2.imread(str(cache_png), cv2.IMREAD_UNCHANGED)
            if img is not None:
                meta = {}
                if cache_meta.is_file():
                    try:
                        meta = json.loads(cache_meta.read_text(encoding="utf-8"))
                    except Exception:
                        meta = {}
                return ReferenceResult(
                    found=True,
                    subject=subject,
                    canonical_key=key,
                    category=str(meta.get("category") or "online_reference"),
                    image_path=str(cache_png),
                    image_bgr=img,
                    has_alpha=(img.ndim == 3 and img.shape[2] == 4),
                    source="online_cache",
                    license_info=str(meta.get("license") or "Cached licensed API reference"),
                    source_url=str(meta.get("source_url") or ""),
                    retrieval_ms=(time.perf_counter() - t0) * 1000.0,
                    note=f"Loaded cached online reference for '{clean_phrase}'.",
                )

        # 2. Query Wikimedia Commons (great SVG->PNG illustrations) + Openverse API under strict total budget
        overall_deadline = t0 + min(4.8, max(2.8, float(timeout_s)))
        candidates = self._query_wikimedia_commons(clean_phrase, timeout_s=2.4, deadline=min(overall_deadline - 1.2, t0 + 2.4))
        if len(candidates) < 3 and time.perf_counter() < overall_deadline - 1.0:
            candidates.extend(self._query_openverse(clean_phrase, timeout_s=2.0, deadline=min(overall_deadline - 0.9, time.perf_counter() + 2.0)))

        best_score = 0.0
        best_img: Optional[np.ndarray] = None
        best_cand: Optional[dict[str, str]] = None

        for cand in candidates[:4]:
            rem = overall_deadline - time.perf_counter()
            if rem <= 0.35:
                break
            img = self._download_and_decode(cand["url"], timeout_s=min(2.0, rem))
            if img is None:
                continue
            sc = self._score_candidate_image(img)
            # Prefer clean illustrations/vectors slightly over busy photos
            tl = (cand.get("title") or "").lower()
            if any(k in tl for k in ("svg", "illustration", "drawing", "clipart", "vector", "sketch", "icon")):
                sc = min(1.0, sc + 0.08)
            if sc > best_score:
                best_score = sc
                best_img = img
                best_cand = cand
                if best_score >= 0.92:
                    break

        if best_img is None or best_cand is None or best_score < 0.42:
            return None

        # Downscale oversized downloads cleanly to max 640px for fast CV vectorization
        h, w = best_img.shape[:2]
        if max(h, w) > 640:
            scale = 640.0 / float(max(h, w))
            best_img = cv2.resize(best_img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)

        cv2.imwrite(str(cache_png), best_img)
        meta_out = {
            "subject": subject,
            "canonical_key": key,
            "provider": best_cand["provider"],
            "license": best_cand["license"],
            "source_url": best_cand["source_url"],
            "score": round(best_score, 3),
            "cached_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        cache_meta.write_text(json.dumps(meta_out, indent=2, ensure_ascii=False), encoding="utf-8")
        # Also register into extensible knowledge bank index
        self.register_custom_reference(
            subject,
            str(cache_png),
            category="online_reference",
            source=best_cand["provider"],
            license_info=best_cand["license"],
            source_url=best_cand["source_url"],
        )

        return ReferenceResult(
            found=True,
            subject=subject,
            canonical_key=key,
            category="online_reference",
            image_path=str(cache_png),
            image_bgr=best_img,
            has_alpha=(best_img.ndim == 3 and best_img.shape[2] == 4),
            source=best_cand["provider"],
            license_info=best_cand["license"],
            source_url=best_cand["source_url"],
            retrieval_ms=(time.perf_counter() - t0) * 1000.0,
            note=f"Retrieved licensed reference via {best_cand['provider']} (score={best_score:.2f}).",
        )

    def resolve_visual_reference(self, subject: str, *, allow_online: bool = True) -> ReferenceResult:
        """Primary entry point: Local Indexed Reference Bank -> Online Openverse/Wikimedia API -> fallback."""
        t0 = time.perf_counter()
        _, key = normalize_drawing_subject(subject)
        local = self.find_local_reference(subject)
        if local is not None and local.found:
            return local
        if allow_online:
            online = self.search_online_reference(subject)
            if online is not None and online.found:
                return online
        return ReferenceResult(
            found=False,
            subject=subject,
            canonical_key=key,
            source="none",
            retrieval_ms=(time.perf_counter() - t0) * 1000.0,
            note="No local or online reference retrieved; falling back to Gemini visual-reasoning planner.",
        )


_ref_engine: Optional[DrawingReferenceEngine] = None


def get_drawing_reference_engine() -> DrawingReferenceEngine:
    global _ref_engine
    if _ref_engine is None:
        _ref_engine = DrawingReferenceEngine()
    return _ref_engine
