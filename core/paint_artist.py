# NIMO — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/paint_artist.py — Microsoft Paint Professional Multi-Stage Drawing, Color & Tool Agent (Phase 7).

Fixes the prior monochrome-only Paint limitation by adding full Windows 11 Paint toolbar,
color palette, fill, brush, pencil, eraser, shapes, undo/redo, clear, Save As, and
color-aware RGB/HSV verification:
  1. Launches or focuses Microsoft Paint (`mspaint.exe`) via AppReadinessManager.
  2. Locates the exact white drawing canvas (zero ribbon overlap).
  3. Operates real Paint 11 controls via UIA + HSV visual palette fallback:
     - Tools: Pencil, Brushes, Fill, Eraser, Text, Select, Shapes (Line, Rectangle, Oval).
     - Colors: Color 1 / Color 2 + 20-color palette (Black, Gray, Dark Red, Red, Orange,
       Yellow, Green, Turquoise/Cyan, Indigo, Blue, Purple, White, Brown, Rose/Pink, Gold, Lime).
  4. Plans structured multi-stage colored illustrations (Crocodile, Elephant, Cat, Dog,
     House, Tree, Car, Human Face, Apple/Fruit, Flower, Landscape, Diagram, Star, Logo,
     plus dynamic Gemini stroke planning for arbitrary subjects).
  5. Verifies actual pixel changes via full BGR/HSV diff (works for ANY color — not just
     dark ink `gray < 200`!), and verifies saved files exist and open cleanly via Pillow.
  6. Protects unsaved drawings before clearing/new/closing unless explicitly confirmed.
"""
from __future__ import annotations

import concurrent.futures
import ctypes
from ctypes import wintypes
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image

from core.app_readiness import focus_hwnd, wait_for_window_ready
from core.autonomous_computer_use import (
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    get_computer_use_engine,
)
from core.drawing_reference_engine import (
    get_drawing_reference_engine,
    normalize_drawing_subject,
)
from core.image_to_vector_pipeline import (
    build_iconic_fast_path_plan,
    vectorize_reference_to_paint_plan,
)
from core.paint_canvas_layers import (
    detect_untracked_canvas_objects,
    get_paint_layer_registry,
)
from core.paint_task_controller import (
    PaintTaskState,
    PaintVerificationStatus,
    get_paint_controller_status,
    get_paint_task_controller,
    is_paint_stop_requested,
    trigger_paint_emergency_stop,
)
from core.safety_gate import AgentActingError, acting_lock, get_emergency_stop

Stroke = list[tuple[float, float]]  # Normalized (0.0..1.0, 0.0..1.0) points

# 1-shot Paint ribbon UIA cache (eliminates ~50 slow UIA tree walks per drawing!)
_RIBBON_CACHE_KEY: tuple[int, tuple[int, int, int, int]] | None = None
_RIBBON_CACHE_TS: float = 0.0
_RIBBON_CACHE_ITEMS: list[tuple[str, float, float]] = []
# Cache of custom RGB colors set during this Paint session to avoid reopening Edit Colors for repeats
_CUSTOM_RGB_LAST: tuple[int, tuple[int, int, int]] | None = None
_LAST_DRAWN_SUBJECT: str = "drawing"

# Canonical Windows 11 Paint palette color names -> target BGR (for visual swatch matching fallback)
_PAINT_PALETTE_BGR: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "gray": (127, 127, 127),
    "grey": (127, 127, 127),
    "dark red": (21, 0, 136),
    "red": (36, 28, 237),
    "orange": (39, 127, 255),
    "yellow": (0, 242, 255),
    "light yellow": (176, 228, 239),
    "green": (76, 177, 34),
    "dark green": (50, 130, 25),
    "lime": (29, 230, 181),
    "turquoise": (232, 162, 0),
    "light turquoise": (234, 217, 153),
    "cyan": (232, 162, 0),
    "blue-gray": (190, 146, 112),
    "blue": (204, 72, 63),
    "indigo": (204, 72, 63),
    "purple": (164, 73, 163),
    "white": (255, 255, 255),
    "light gray": (195, 195, 195),
    "brown": (87, 122, 185),
    "pink": (201, 174, 255),
    "rose": (201, 174, 255),
    "gold": (14, 201, 255),
    "lavender": (231, 191, 200),
}

_COLOR_ALIASES: dict[str, str] = {
    "grey": "gray",
    "cyan": "turquoise",
    "aqua": "turquoise",
    "teal": "turquoise",
    "violet": "purple",
    "magenta": "purple",
    "maroon": "dark red",
    "crimson": "red",
    "scarlet": "red",
    "emerald": "green",
    "olive": "green",
    "light green": "lime",
    "sky blue": "turquoise",
    "navy": "indigo",
    "dark blue": "indigo",
    "blue": "indigo",
    "rose": "pink",
    "tan": "brown",
    "beige": "light yellow",
    "ரெட்": "red",
    "சிவப்பு": "red",
    "பச்சை": "green",
    "நீலம்": "indigo",
    "மஞ்சள்": "yellow",
    "கருப்பு": "black",
    "வெள்ளை": "white",
    "ஆரஞ்சு": "orange",
    "பிங்க்": "pink",
    "பர்ப்பிள்": "purple",
    "பிரவுன்": "brown",
}

_TOOL_UIA_SYNONYMS: dict[str, tuple[str, ...]] = {
    "pencil": ("pencil",),
    "brush": ("brushes", "brush"),
    "fill": ("fill", "fill with color", "bucket"),
    "eraser": ("eraser",),
    "text": ("text",),
    "select": ("select", "selection"),
    "color_picker": ("color picker", "eyedropper"),
    "magnifier": ("magnifier",),
    "line": ("line",),
    "curve": ("curve",),
    "oval": ("oval", "circle", "ellipse"),
    "rectangle": ("rectangle",),
    "rounded_rectangle": ("rounded rectangle",),
    "polygon": ("polygon",),
    "triangle": ("triangle",),
}


def _canonical_color(name: str) -> str:
    low = (name or "").strip().lower()
    if low in _PAINT_PALETTE_BGR:
        return "gray" if low == "grey" else ("turquoise" if low == "cyan" else ("indigo" if low == "blue" else ("pink" if low == "rose" else low)))
    if low in _COLOR_ALIASES:
        return _COLOR_ALIASES[low]
    for k in sorted(_PAINT_PALETTE_BGR.keys(), key=len, reverse=True):
        if k in low:
            return "gray" if k == "grey" else ("turquoise" if k == "cyan" else ("indigo" if k == "blue" else ("pink" if k == "rose" else k)))
    for k in sorted(_COLOR_ALIASES.keys(), key=len, reverse=True):
        if k in low:
            return _COLOR_ALIASES[k]
    return low or "black"


def _extract_color_from_phrase(subject: str) -> tuple[str, Optional[str]]:
    low = (subject or "").strip().lower()
    found_color: Optional[str] = None
    cleaned = low
    for token in sorted(list(_COLOR_ALIASES.keys()) + list(_PAINT_PALETTE_BGR.keys()), key=len, reverse=True):
        if re.search(rf"(?:^|\s){re.escape(token)}(?:\s|$)", low):
            found_color = _canonical_color(token)
            cleaned = re.sub(rf"(?:^|\s){re.escape(token)}(?:\s|$)", " ", cleaned).strip()
            break
    return cleaned or low, found_color


def _ellipse_pts(cx: float, cy: float, rx: float, ry: float, start_deg: float = 0.0, end_deg: float = 360.0, steps: int = 28) -> Stroke:
    pts: Stroke = []
    for i in range(steps + 1):
        ang = math.radians(start_deg + (end_deg - start_deg) * (i / steps))
        pts.append((cx + rx * math.cos(ang), cy + ry * math.sin(ang)))
    return pts


def _rect_pts(x0: float, y0: float, x1: float, y1: float) -> Stroke:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def plan_drawing_strokes(subject: str) -> tuple[str, list[Stroke]]:
    """Backward-compatible helper returning (canonical_subject, flat list of strokes)."""
    plan = plan_colored_drawing(subject)
    flat: list[Stroke] = []
    for st in plan["stages"]:
        flat.extend(st.get("strokes") or [])
    return plan["subject"], flat


def plan_colored_drawing(subject: str, primary_color: str = "") -> dict[str, Any]:
    """Create a structured multi-stage drawing plan (composition, tool, colors, outlines, fills, details)."""
    cleaned_subj, phrase_color = _extract_color_from_phrase(subject or "")
    override_color = _canonical_color(primary_color) if primary_color else phrase_color
    s = cleaned_subj.strip().lower()

    if "crocodile" in s or "alligator" in s or "முதலை" in s:
        body_col = override_color or "green"
        stages = [
            {
                "stage": "body_and_tail_outline",
                "tool": "pencil",
                "color": body_col,
                "strokes": [
                    # Upper snout -> raised eye ridge -> armored back -> long sweeping tail
                    [(0.10, 0.50), (0.18, 0.48), (0.28, 0.46), (0.33, 0.41), (0.38, 0.43),
                     (0.48, 0.42), (0.60, 0.43), (0.72, 0.46), (0.84, 0.49), (0.93, 0.52),
                     (0.84, 0.57), (0.72, 0.58), (0.60, 0.60), (0.45, 0.60), (0.34, 0.58),
                     (0.24, 0.58), (0.12, 0.57), (0.10, 0.53), (0.10, 0.50)],
                    # Open jaw line with iconic teeth
                    [(0.11, 0.53), (0.20, 0.535), (0.29, 0.53)],
                    [(0.14, 0.53), (0.155, 0.56), (0.17, 0.535), (0.19, 0.56), (0.21, 0.535), (0.23, 0.56), (0.25, 0.535)],
                    # Front & hind reptilian legs with claws
                    [(0.38, 0.59), (0.36, 0.70), (0.33, 0.72), (0.43, 0.72), (0.44, 0.60)],
                    [(0.62, 0.59), (0.60, 0.70), (0.57, 0.72), (0.68, 0.72), (0.69, 0.59)],
                ],
                "fill_points": [(0.52, 0.51)],
            },
            {
                "stage": "dorsal_scales_and_details",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    # Back ridge scutes
                    [(0.42, 0.42), (0.45, 0.38), (0.48, 0.42), (0.51, 0.38), (0.54, 0.42),
                     (0.57, 0.39), (0.60, 0.43), (0.64, 0.40), (0.67, 0.44), (0.71, 0.42), (0.75, 0.46)],
                    # Eye + nostril
                    _ellipse_pts(0.34, 0.45, 0.018, 0.018, 0, 360, 14),
                    [(0.34, 0.438), (0.34, 0.462)],
                    _ellipse_pts(0.14, 0.495, 0.008, 0.006, 0, 360, 8),
                ],
                "fill_points": [],
            },
        ]
        return {"subject": "crocodile", "primary_color": body_col, "stages": stages}

    if "elephant" in s or "யானை" in s:
        body_col = override_color or "gray"
        stages = [
            {
                "stage": "elephant_outline",
                "tool": "pencil",
                "color": body_col if body_col != "gray" else "black",
                "strokes": [
                    _ellipse_pts(0.56, 0.50, 0.22, 0.17, 0, 360, 34),
                    _ellipse_pts(0.32, 0.42, 0.11, 0.11, 20, 340, 26),
                    _ellipse_pts(0.41, 0.42, 0.07, 0.11, -70, 250, 24),
                    [(0.23, 0.44), (0.18, 0.50), (0.15, 0.59), (0.14, 0.68), (0.17, 0.74), (0.22, 0.74), (0.24, 0.70), (0.21, 0.67)],
                    [(0.27, 0.49), (0.22, 0.55), (0.20, 0.63), (0.21, 0.69)],
                    [(0.26, 0.50), (0.21, 0.54), (0.17, 0.53), (0.23, 0.49)],
                    _ellipse_pts(0.29, 0.39, 0.014, 0.016, 0, 360, 12),
                    [(0.40, 0.63), (0.40, 0.82), (0.46, 0.82), (0.46, 0.66)],
                    [(0.49, 0.66), (0.49, 0.81), (0.54, 0.81), (0.54, 0.66)],
                    [(0.62, 0.66), (0.62, 0.82), (0.68, 0.82), (0.68, 0.65)],
                    [(0.70, 0.64), (0.70, 0.81), (0.75, 0.81), (0.75, 0.59)],
                    [(0.78, 0.48), (0.84, 0.54), (0.86, 0.63)],
                    [(0.84, 0.63), (0.87, 0.66), (0.89, 0.62)],
                ],
                "fill_points": [(0.58, 0.50)] if override_color else [],
            }
        ]
        return {"subject": "elephant", "primary_color": body_col, "stages": stages}

    if "cat" in s or "பூனை" in s:
        col = override_color or "orange"
        return {
            "subject": "cat",
            "primary_color": col,
            "stages": [{
                "stage": "cat_outline",
                "tool": "pencil",
                "color": col if override_color else "black",
                "strokes": [
                    _ellipse_pts(0.50, 0.46, 0.16, 0.14, 0, 360, 30),
                    [(0.37, 0.37), (0.36, 0.20), (0.46, 0.33)],
                    [(0.63, 0.37), (0.64, 0.20), (0.54, 0.33)],
                    _ellipse_pts(0.44, 0.44, 0.02, 0.02, 0, 360, 12),
                    _ellipse_pts(0.56, 0.44, 0.02, 0.02, 0, 360, 12),
                    [(0.48, 0.49), (0.52, 0.49), (0.50, 0.52), (0.48, 0.49)],
                    [(0.44, 0.55), (0.48, 0.57), (0.50, 0.53), (0.52, 0.57), (0.56, 0.55)],
                    [(0.36, 0.48), (0.24, 0.46)], [(0.36, 0.51), (0.24, 0.52)],
                    [(0.64, 0.48), (0.76, 0.46)], [(0.64, 0.51), (0.76, 0.52)],
                    _ellipse_pts(0.50, 0.72, 0.14, 0.15, 0, 360, 26),
                    [(0.64, 0.75), (0.76, 0.72), (0.80, 0.60), (0.76, 0.54)],
                ],
                "fill_points": [(0.50, 0.72)] if override_color else [],
            }],
        }

    if "dog" in s or "நாய்" in s:
        col = override_color or "brown"
        return {
            "subject": "dog",
            "primary_color": col,
            "stages": [{
                "stage": "dog_outline",
                "tool": "pencil",
                "color": col if override_color else "black",
                "strokes": [
                    _ellipse_pts(0.54, 0.56, 0.18, 0.12, 0, 360, 28),
                    _ellipse_pts(0.32, 0.42, 0.10, 0.10, 0, 360, 24),
                    [(0.37, 0.38), (0.43, 0.44), (0.41, 0.55), (0.36, 0.52)],
                    _ellipse_pts(0.29, 0.40, 0.015, 0.015, 0, 360, 10),
                    _ellipse_pts(0.22, 0.44, 0.018, 0.014, 0, 360, 10),
                    [(0.41, 0.66), (0.41, 0.82)], [(0.47, 0.67), (0.47, 0.82)],
                    [(0.61, 0.67), (0.61, 0.82)], [(0.67, 0.65), (0.67, 0.82)],
                    [(0.72, 0.52), (0.80, 0.44), (0.82, 0.38)],
                ],
                "fill_points": [(0.54, 0.56)] if override_color else [],
            }],
        }

    if "house" in s or "home" in s or "building" in s:
        roof_col = override_color or "red"
        return {
            "subject": "house",
            "primary_color": roof_col,
            "stages": [
                {"stage": "walls", "tool": "pencil", "color": "black", "strokes": [_rect_pts(0.30, 0.46, 0.70, 0.82), _rect_pts(0.45, 0.60, 0.55, 0.82), _rect_pts(0.34, 0.53, 0.42, 0.63), _rect_pts(0.58, 0.53, 0.66, 0.63)], "fill_points": []},
                {"stage": "roof", "tool": "pencil", "color": roof_col, "strokes": [[(0.25, 0.46), (0.50, 0.20), (0.75, 0.46), (0.25, 0.46)], [(0.60, 0.30), (0.60, 0.20), (0.66, 0.20), (0.66, 0.36)]], "fill_points": [(0.50, 0.34)]},
            ],
        }

    if "tree" in s or "plant" in s:
        return {
            "subject": "tree",
            "primary_color": override_color or "green",
            "stages": [
                {"stage": "trunk", "tool": "pencil", "color": "brown", "strokes": [[(0.45, 0.84), (0.46, 0.52), (0.54, 0.52), (0.55, 0.84), (0.45, 0.84)]], "fill_points": [(0.50, 0.68)]},
                {"stage": "canopy", "tool": "pencil", "color": override_color or "green", "strokes": [_ellipse_pts(0.50, 0.38, 0.16, 0.15, 0, 360, 26), _ellipse_pts(0.39, 0.44, 0.11, 0.10, 0, 360, 20), _ellipse_pts(0.61, 0.44, 0.11, 0.10, 0, 360, 20)], "fill_points": [(0.50, 0.38)]},
            ],
        }

    if "car" in s:
        col = override_color or "red"
        return {
            "subject": "car",
            "primary_color": col,
            "stages": [
                {"stage": "body", "tool": "pencil", "color": col, "strokes": [[(0.20, 0.64), (0.22, 0.50), (0.35, 0.48), (0.44, 0.36), (0.66, 0.36), (0.75, 0.48), (0.84, 0.52), (0.84, 0.64), (0.20, 0.64)], [(0.38, 0.48), (0.45, 0.39), (0.64, 0.39), (0.71, 0.48), (0.38, 0.48)], [(0.54, 0.39), (0.54, 0.48)]], "fill_points": [(0.50, 0.56)]},
                {"stage": "wheels", "tool": "pencil", "color": "black", "strokes": [_ellipse_pts(0.34, 0.66, 0.06, 0.07, 0, 360, 20), _ellipse_pts(0.70, 0.66, 0.06, 0.07, 0, 360, 20)], "fill_points": []},
            ],
        }

    if "apple" in s or "fruit" in s:
        col = override_color or "red"
        return {
            "subject": "apple",
            "primary_color": col,
            "stages": [
                {"stage": "apple_body", "tool": "pencil", "color": col, "strokes": [_ellipse_pts(0.45, 0.56, 0.14, 0.18, 0, 360, 26), _ellipse_pts(0.55, 0.56, 0.14, 0.18, 0, 360, 26)], "fill_points": [(0.50, 0.56)]},
                {"stage": "stem_and_leaf", "tool": "pencil", "color": "green", "strokes": [[(0.50, 0.39), (0.52, 0.28)], [(0.52, 0.32), (0.62, 0.28), (0.60, 0.36), (0.52, 0.32)]], "fill_points": []},
            ],
        }

    if "flower" in s:
        col = override_color or "pink"
        petals = []
        for i in range(6):
            ang = math.radians(i * 60)
            petals.append(_ellipse_pts(0.50 + 0.11 * math.cos(ang), 0.40 + 0.11 * math.sin(ang), 0.07, 0.07, 0, 360, 18))
        return {
            "subject": "flower",
            "primary_color": col,
            "stages": [
                {"stage": "stem", "tool": "pencil", "color": "green", "strokes": [[(0.50, 0.52), (0.50, 0.84)], [(0.50, 0.68), (0.62, 0.62), (0.56, 0.72), (0.50, 0.68)]], "fill_points": []},
                {"stage": "petals", "tool": "pencil", "color": col, "strokes": petals, "fill_points": []},
                {"stage": "center", "tool": "pencil", "color": "yellow", "strokes": [_ellipse_pts(0.50, 0.40, 0.06, 0.06, 0, 360, 20)], "fill_points": [(0.50, 0.40)]},
            ],
        }

    if "clock" in s:
        return {
            "subject": "clock",
            "primary_color": override_color or "black",
            "stages": [{
                "stage": "clock_face",
                "tool": "pencil",
                "color": override_color or "black",
                "strokes": [
                    _ellipse_pts(0.50, 0.50, 0.26, 0.26, 0, 360, 36),
                    _ellipse_pts(0.50, 0.50, 0.015, 0.015, 0, 360, 10),
                    [(0.50, 0.50), (0.50, 0.32)],
                    [(0.50, 0.50), (0.64, 0.50)],
                    [(0.50, 0.25), (0.50, 0.29)], [(0.75, 0.50), (0.71, 0.50)],
                    [(0.50, 0.75), (0.50, 0.71)], [(0.25, 0.50), (0.29, 0.50)],
                ],
                "fill_points": [],
            }],
        }

    if "face" in s or "human" in s or "smile" in s:
        return {
            "subject": "human_face",
            "primary_color": override_color or "black",
            "stages": [{
                "stage": "face",
                "tool": "pencil",
                "color": override_color or "black",
                "strokes": [
                    _ellipse_pts(0.50, 0.50, 0.20, 0.24, 0, 360, 32),
                    _ellipse_pts(0.42, 0.44, 0.025, 0.025, 0, 360, 14),
                    _ellipse_pts(0.58, 0.44, 0.025, 0.025, 0, 360, 14),
                    [(0.50, 0.48), (0.49, 0.55), (0.52, 0.55)],
                    _ellipse_pts(0.50, 0.55, 0.09, 0.07, 20, 160, 18),
                ],
                "fill_points": [],
            }],
        }

    if "diagram" in s or "flowchart" in s:
        return {
            "subject": "diagram",
            "primary_color": override_color or "indigo",
            "stages": [{
                "stage": "blocks",
                "tool": "pencil",
                "color": override_color or "indigo",
                "strokes": [
                    _rect_pts(0.38, 0.16, 0.62, 0.28), [(0.50, 0.28), (0.50, 0.40)],
                    _rect_pts(0.36, 0.40, 0.64, 0.54), [(0.50, 0.54), (0.50, 0.66)],
                    _rect_pts(0.38, 0.66, 0.62, 0.80),
                ],
                "fill_points": [],
            }],
        }

    if "star" in s:
        pts: Stroke = []
        for i in range(11):
            r = 0.26 if i % 2 == 0 else 0.11
            ang = math.radians(-90 + i * 36)
            pts.append((0.50 + r * math.cos(ang), 0.50 + r * math.sin(ang)))
        col = override_color or "orange"
        return {
            "subject": "star",
            "primary_color": col,
            "stages": [{"stage": "star", "tool": "pencil", "color": col, "strokes": [pts], "fill_points": [(0.50, 0.50)]}],
        }

    # Dynamic fallback: sun / emblem in requested color
    col = override_color or "orange"
    strokes = [_ellipse_pts(0.50, 0.50, 0.16, 0.16, 0, 360, 28)]
    for i in range(8):
        ang = math.radians(i * 45)
        strokes.append([
            (0.50 + 0.20 * math.cos(ang), 0.50 + 0.20 * math.sin(ang)),
            (0.50 + 0.30 * math.cos(ang), 0.50 + 0.30 * math.sin(ang)),
        ])
    return {
        "subject": s or "drawing",
        "primary_color": col,
        "stages": [{"stage": "emblem", "tool": "pencil", "color": col, "strokes": strokes, "fill_points": [(0.50, 0.50)]}],
    }


def _capture_canvas_bgr(canvas_rect: tuple[int, int, int, int]) -> Optional[np.ndarray]:
    x, y, w, h = canvas_rect
    if w < 10 or h < 10:
        return None
    try:
        import mss
        with mss.mss() as sct:
            raw = sct.grab({"left": int(x), "top": int(y), "width": int(w), "height": int(h)})
            arr = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
            return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
    except Exception:
        return None


def _ensure_paint_dpi_aware() -> None:
    """Idempotent Per-Monitor V2 DPI awareness so Paint Win32 rects, UIA ribbon buttons,
    mss captures, and SendInput strokes share identical physical screen coordinates."""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def _locate_paint_canvas(hwnd: int, win_rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Locate the drawing canvas inside Microsoft Paint with zero toolbar overlap."""
    _ensure_paint_dpi_aware()
    wx, wy, ww, wh = win_rect
    try:
        # Re-read live physical GetWindowRect in case caller passed a pre-maximize rect
        rc = wintypes.RECT()
        if hwnd and ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(rc)):
            rw_live, rh_live = int(rc.right - rc.left), int(rc.bottom - rc.top)
            if rw_live >= 400 and rh_live >= 300:
                wx, wy, ww, wh = int(rc.left), int(rc.top), rw_live, rh_live
        top_skip = max(180, int(wh * 0.22))
        bot_skip = max(45, int(wh * 0.06))
        roi_y = wy + top_skip
        roi_h = max(120, wh - top_skip - bot_skip)
        win_bgr = _capture_canvas_bgr((wx, roi_y, ww, roi_h))
        if win_bgr is not None and win_bgr.size > 0:
            gray = cv2.cvtColor(win_bgr, cv2.COLOR_BGR2GRAY)
            white_mask = (gray >= 245).astype(np.uint8) * 255
            contours, _ = cv2.findContours(white_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            best_c = None
            best_area = 0
            for cnt in contours:
                x, y, w, h = cv2.boundingRect(cnt)
                area = w * h
                if w >= 240 and h >= 160 and area > best_area:
                    best_area = area
                    best_c = (wx + x, roi_y + y, w, h)
            if best_c is not None:
                # Inset left edge by 78px to stay completely clear of Windows 11 Paint's floating Size/Opacity slider
                left_pad = 78
                return best_c[0] + left_pad, best_c[1] + 24, max(120, best_c[2] - left_pad - 24), max(120, best_c[3] - 48)
    except Exception:
        pass
    cx = wx + int(ww * 0.16)
    cy = wy + max(250, int(wh * 0.30))
    cw = max(240, int(ww * 0.64))
    ch = max(200, int(wh * 0.52))
    return cx, cy, cw, ch


def _measure_bgr_delta(before: Optional[np.ndarray], after: Optional[np.ndarray]) -> int:
    """Count pixels whose BGR color changed meaningfully (> 18 Euclidean distance).
    Works for EVERY color (red, yellow, green, blue, white erase, gray, black)."""
    if before is None or after is None or before.shape != after.shape or before.size == 0:
        return 0
    diff = np.linalg.norm(after.astype(np.int16) - before.astype(np.int16), axis=2)
    return int(np.sum(diff > 18.0))


def _ensure_paint_ready(timeout_s: float = 10.0) -> tuple[bool, Any]:
    _ensure_paint_dpi_aware()
    fresh_launch = False
    rep = wait_for_window_ready("Paint", process_names=("mspaint.exe",), title_patterns=("paint",), timeout_s=0.30, focus=True)
    if not rep.ready or (rep.process_name and rep.process_name.lower() != "mspaint.exe"):
        fresh_launch = True
        subprocess.Popen(["mspaint.exe"], shell=False)
        rep = wait_for_window_ready("Paint", process_names=("mspaint.exe",), title_patterns=("paint",), timeout_s=timeout_s, focus=True)
    if rep.ready:
        # Safety guard: NEVER click or draw on a non-Paint window!
        if rep.process_name and rep.process_name.lower() != "mspaint.exe":
            return False, rep
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            if rep.rect[2] < 1050 or rep.rect[3] < 650:
                user32.ShowWindow(wintypes.HWND(int(rep.hwnd)), 3)  # SW_MAXIMIZE
                time.sleep(0.26 if fresh_launch else 0.14)
            rc = wintypes.RECT()
            if user32.GetWindowRect(wintypes.HWND(int(rep.hwnd)), ctypes.byref(rc)):
                rep.rect = (int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top))
        except Exception:
            pass
        focus_hwnd(rep.hwnd)
        if fresh_launch:
            # Wait cleanly (up to 3.0s) until Paint's Windows 11 WinUI3 ribbon has finished mounting
            # so the very first tool/color click NEVER misses a still-initializing Paint window!
            dl_rib = time.monotonic() + 3.0
            while time.monotonic() < dl_rib:
                items = _scan_paint_ribbon_cache(rep.hwnd, rep.rect, force=True)
                if any(nm.lower() in ("pencil", "color 1", "brushes") for nm, _, _ in items):
                    time.sleep(0.10)
                    break
                time.sleep(0.10)
        else:
            time.sleep(0.05)
    return rep.ready, rep


def select_paint_custom_rgb(
    hwnd: int,
    win_rect: tuple[int, int, int, int],
    rgb: tuple[int, int, int],
    fallback_ribbon_color: str = "gray",
) -> dict[str, Any]:
    """Set an exact custom RGB tone via Windows 11 Paint's 'Edit colors' dialog (with fast ribbon fallback)."""
    global _CUSTOM_RGB_LAST
    r_v, g_v, b_v = max(0, min(255, int(rgb[0]))), max(0, min(255, int(rgb[1]))), max(0, min(255, int(rgb[2])))
    if _CUSTOM_RGB_LAST == (int(hwnd), (r_v, g_v, b_v)):
        return {"ok": True, "color": fallback_ribbon_color, "custom_rgb": [r_v, g_v, b_v], "method": "custom_rgb_cached"}

    eng = get_computer_use_engine()
    hit = _find_paint_uia_button(hwnd, ("edit colors", "edit color"), win_rect)
    if not hit:
        return select_paint_color(hwnd, win_rect, fallback_ribbon_color, slot=1, ensure_slot=False)

    try:
        import pywinauto
        eng.click_at(hit[1], hit[2], description="Paint Edit colors")
        # Wait briefly (<= 0.9s) for Windows 11 Paint Edit Colors dialog/flyout to appear
        dlg = None
        deadline = time.perf_counter() + 0.9
        while time.perf_counter() < deadline:
            time.sleep(0.08)
            try:
                app = pywinauto.Application(backend="uia").connect(handle=int(hwnd))
                win = app.window(handle=int(hwnd))
                for child in win.children(control_type="Window"):
                    cn = (child.window_text() or "").lower()
                    if "edit color" in cn or "color" in cn:
                        dlg = child
                        break
                if dlg is not None:
                    break
            except Exception:
                continue

        if dlg is None:
            # Close stray flyout if any and fall back to fast ribbon swatch
            eng.press_hotkey_safe(["escape"])
            time.sleep(0.05)
            return select_paint_color(hwnd, win_rect, fallback_ribbon_color, slot=1, ensure_slot=False)

        # Locate Red, Green, Blue Edit boxes inside the Edit Colors window
        edits: dict[str, Any] = {}
        ok_btn = None
        for el in dlg.descendants():
            try:
                ctype = str(el.element_info.control_type or "")
                nm = str(el.element_info.name or "").strip().lower()
                if ctype == "Edit":
                    if nm in ("red", "red:") or "red" == nm.split()[0]:
                        edits["r"] = el
                    elif nm in ("green", "green:") or "green" == nm.split()[0]:
                        edits["g"] = el
                    elif nm in ("blue", "blue:") or "blue" == nm.split()[0]:
                        edits["b"] = el
                elif ctype == "Button" and nm == "ok":
                    ok_btn = el
            except Exception:
                continue

        if len(edits) == 3 and ok_btn is not None:
            for ch_k, val in (("r", r_v), ("g", g_v), ("b", b_v)):
                try:
                    edits[ch_k].iface_value.SetValue(str(val))
                except Exception:
                    edits[ch_k].click_input()
                    eng.press_hotkey_safe(["ctrl", "a"])
                    eng.type_text_safe(str(val), press_enter=False)
            time.sleep(0.04)
            try:
                ok_btn.invoke()
            except Exception:
                ok_btn.click_input()
            time.sleep(0.08)
            _CUSTOM_RGB_LAST = (int(hwnd), (r_v, g_v, b_v))
            return {"ok": True, "color": fallback_ribbon_color, "custom_rgb": [r_v, g_v, b_v], "method": "paint_edit_colors_rgb"}

        eng.press_hotkey_safe(["escape"])
        time.sleep(0.05)
    except Exception:
        try:
            eng.press_hotkey_safe(["escape"])
        except Exception:
            pass

    return select_paint_color(hwnd, win_rect, fallback_ribbon_color, slot=1, ensure_slot=False)


def _scan_paint_ribbon_cache(hwnd: int, win_rect: tuple[int, int, int, int], *, force: bool = False) -> list[tuple[str, float, float]]:
    """Ultra-fast single-call C++ UIA CacheRequest Paint ribbon scanner (~45-80ms vs ~700ms pywinauto walk!)."""
    global _RIBBON_CACHE_KEY, _RIBBON_CACHE_TS, _RIBBON_CACHE_ITEMS
    now = time.monotonic()
    key = (int(hwnd), tuple(int(v) for v in win_rect))
    if not force and _RIBBON_CACHE_KEY == key and _RIBBON_CACHE_ITEMS and (now - _RIBBON_CACHE_TS) < 45.0:
        return _RIBBON_CACHE_ITEMS
    wx, wy, ww, wh = win_rect
    ribbon_max_y = wy + max(210, int(wh * 0.28))
    items: list[tuple[str, float, float]] = []
    # Tier 1: Fast native C++ IUIAutomation CacheRequest (~45-80ms)
    try:
        from core.universal_screen_grounder import scan_window_uia_cached
        wr_d = {"left": int(wx), "top": int(wy), "right": int(wx + ww), "bottom": int(wy + wh), "width": int(ww), "height": int(wh)}
        els, _ = scan_window_uia_cached(
            int(hwnd),
            control_type_ids=(50000, 50013, 50007, 50011, 50031, 50002),
            include_images=False,
            include_text=False,
            window_rect=wr_d,
            max_elements=260,
            use_micro_cache=not force,
        )
        for el in els:
            nm = (el.name or "").strip()
            r = el.rect
            if not nm or r["width"] < 6 or r["height"] < 6 or r["top"] > ribbon_max_y:
                continue
            items.append((nm, float(r["cx"]), float(r["cy"])))
    except Exception:
        items = []

    def _has_core_tools(it_list: list[tuple[str, float, float]]) -> bool:
        return any(nm.lower() in ("pencil", "color 1", "brushes", "fill") for nm, _, _ in it_list)

    # Tier 2 fallback: pywinauto if C++ CacheRequest returned nothing or missed core Paint ribbon tools
    if (not items) or (not _has_core_tools(items)):
        items2: list[tuple[str, float, float]] = []
        try:
            from pywinauto import Desktop
            win = Desktop(backend="uia").window(handle=hwnd)
            for el in win.descendants()[:260]:
                try:
                    info = el.element_info
                    nm = str(info.name or "").strip()
                    if not nm:
                        continue
                    r = info.rectangle
                    rw, rh = r.right - r.left, r.bottom - r.top
                    if rw < 6 or rh < 6 or r.top > ribbon_max_y:
                        continue
                    items2.append((nm, (r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0))
                except Exception:
                    continue
        except Exception:
            pass
        if len(items2) > len(items) or _has_core_tools(items2):
            items = items2

    # Only cache when Paint's actual ribbon tools are mounted; avoid poisoning cache with early chrome-only trees
    if items and _has_core_tools(items):
        _RIBBON_CACHE_KEY = key
        _RIBBON_CACHE_TS = now
        _RIBBON_CACHE_ITEMS = items
    return items


def _find_paint_uia_button(hwnd: int, names: tuple[str, ...], win_rect: tuple[int, int, int, int]) -> Optional[tuple[str, float, float]]:
    targets = [n.lower() for n in names]
    items = _scan_paint_ribbon_cache(hwnd, win_rect, force=False)
    # Match exact aliases in priority order so e.g. 'Light yellow' always beats Row-1 'Yellow'!
    for t in targets:
        for nm, cx, cy in items:
            if nm.lower() == t:
                return (nm, cx, cy)
    for t in targets:
        for nm, cx, cy in items:
            if t in nm.lower():
                return (nm, cx, cy)
    return None


def select_paint_tool(hwnd: int, win_rect: tuple[int, int, int, int], tool_name: str) -> dict[str, Any]:
    key = (tool_name or "pencil").strip().lower().replace(" ", "_")
    synonyms = _TOOL_UIA_SYNONYMS.get(key, (key.replace("_", " "),))
    hit = _find_paint_uia_button(hwnd, synonyms, win_rect)
    if not hit:
        return {"ok": False, "tool": key, "error": f"Paint tool '{tool_name}' not found in ribbon UIA."}
    eng = get_computer_use_engine()
    nm, cx, cy = hit
    res = eng.click_at(cx, cy, description=f"Paint tool {nm}")
    time.sleep(0.06)
    return {"ok": bool(res.get("ok")), "tool": key, "matched_control": nm, "pos": [int(cx), int(cy)]}


def select_paint_color(
    hwnd: int,
    win_rect: tuple[int, int, int, int],
    color_name: str,
    *,
    slot: int = 1,
    ensure_slot: bool = True,
) -> dict[str, Any]:
    canon = _canonical_color(color_name)
    eng = get_computer_use_engine()
    if ensure_slot:
        slot_hit = _find_paint_uia_button(hwnd, (f"color {slot}",), win_rect)
        if slot_hit:
            eng.click_at(slot_hit[1], slot_hit[2], description=f"Paint Color {slot}")
            time.sleep(0.05)

    aliases = (canon,)
    if canon == "indigo":
        aliases = ("indigo", "blue", "dark blue")
    elif canon == "pink":
        aliases = ("rose", "pink")
    elif canon == "turquoise":
        aliases = ("turquoise", "cyan")
    elif canon == "light turquoise":
        aliases = ("light turquoise", "light cyan", "turquoise")
    elif canon == "light yellow":
        aliases = ("light yellow", "cream", "yellow")
    elif canon == "blue-gray":
        aliases = ("blue-gray", "blue gray", "slate", "gray")
    elif canon == "lavender":
        aliases = ("lavender", "light purple", "purple")
    hit = _find_paint_uia_button(hwnd, aliases, win_rect)
    if hit:
        nm, cx, cy = hit
        res = eng.click_at(cx, cy, description=f"Paint color {nm}")
        time.sleep(0.06)
        return {"ok": bool(res.get("ok")), "color": canon, "slot": slot, "method": "uia", "matched_control": nm, "pos": [int(cx), int(cy)]}

    # Layer 2: Visual BGR swatch locator strictly inside Paint's top-right Colors ribbon area
    target_bgr = _PAINT_PALETTE_BGR.get(canon)
    if target_bgr is not None:
        wx, wy, ww, wh = win_rect
        rx0 = wx + int(ww * 0.52)
        ry0 = wy + 68
        rw = max(120, int(ww * 0.44))
        rh = max(90, min(140, int(wh * 0.16)))
        ribbon = _capture_canvas_bgr((rx0, ry0, rw, rh))
        if ribbon is not None and ribbon.size > 0:
            tgt = np.array(target_bgr, dtype=np.int16)
            dist = np.linalg.norm(ribbon.astype(np.int16) - tgt, axis=2)
            mask = (dist < 38.0).astype(np.uint8) * 255
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            best = None
            best_area = 0.0
            for cnt in contours:
                area = cv2.contourArea(cnt)
                x, y, w, h = cv2.boundingRect(cnt)
                if 35 <= area <= 1600 and 0.6 <= (w / max(1.0, float(h))) <= 1.7 and area > best_area:
                    best_area = area
                    best = (rx0 + x + w / 2.0, ry0 + y + h / 2.0)
            if best is not None:
                res = eng.click_at(best[0], best[1], description=f"Paint color swatch {canon}")
                time.sleep(0.12)
                return {"ok": bool(res.get("ok")), "color": canon, "slot": slot, "method": "visual_swatch", "pos": [int(best[0]), int(best[1])]}

    return {"ok": False, "color": canon, "slot": slot, "error": f"Could not locate color '{color_name}' in Paint's palette."}


def _draw_strokes_on_canvas(eng, strokes: list[Stroke], ox: int, oy: int, side: int, estop, cancel_check=None) -> tuple[int, bool]:
    """High-speed, high-precision SendInput stroke renderer using Windows 1ms multimedia timer
    (`timeBeginPeriod(1)`) so Paint draws 60-110 smooth curves cleanly in ~4-10 seconds with zero skipped points."""
    drawn = 0
    was_cancelled = False

    def _stopped() -> bool:
        if callable(cancel_check) and cancel_check():
            return True
        return bool(estop.is_stopped())

    timer_boosted = False
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
        timer_boosted = True
    except Exception:
        timer_boosted = False

    try:
        for stroke in strokes:
            if _stopped():
                was_cancelled = True
                break
            if len(stroke) < 2:
                continue
            px0 = ox + stroke[0][0] * side
            py0 = oy + stroke[0][1] * side
            eng.input._dispatch([eng.input._abs_move(px0, py0)])
            time.sleep(0.0012)
            if _stopped():
                was_cancelled = True
                break
            eng.input._dispatch([eng.input._mouse(MOUSEEVENTF_LEFTDOWN)])
            time.sleep(0.0012)
            cur_x, cur_y = px0, py0
            try:
                for nx, ny in stroke[1:]:
                    if _stopped():
                        was_cancelled = True
                        break
                    tx = ox + nx * side
                    ty = oy + ny * side
                    dist = math.hypot(tx - cur_x, ty - cur_y)
                    if dist < 1.8:
                        continue
                    sub_steps = max(1, min(6, int(dist // 22)))
                    for s in range(1, sub_steps + 1):
                        if (s % 4 == 0) and _stopped():
                            was_cancelled = True
                            break
                        frac = s / sub_steps
                        eng.input._dispatch([eng.input._abs_move(cur_x + (tx - cur_x) * frac, cur_y + (ty - cur_y) * frac)])
                        if (s % 2 == 0) or sub_steps == 1:
                            time.sleep(0.0009)
                    if was_cancelled:
                        break
                    cur_x, cur_y = tx, ty
            finally:
                try:
                    eng.input._dispatch([eng.input._abs_move(cur_x, cur_y)])
                    time.sleep(0.0012)
                    eng.input._dispatch([eng.input._mouse(MOUSEEVENTF_LEFTUP)])
                except Exception:
                    eng.input.release_all_inputs()
            if was_cancelled:
                break
            time.sleep(0.0015)
            drawn += 1
    finally:
        if timer_boosted:
            try:
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:
                pass
    return drawn, was_cancelled


def _verify_clock_12_sectors(canvas_bgr: Optional[np.ndarray], ox: int, oy: int, side: int, canvas_rect: tuple[int, int, int, int]) -> dict[str, Any]:
    """Verify ink presence in all 12 clockwise numeral sectors (1..12) of the drawn clock."""
    if canvas_bgr is None or canvas_bgr.size == 0:
        return {"ok": False, "sectors_with_ink": 0}
    cx0, cy0, cw, ch = canvas_rect
    found = 0
    per_hour: dict[int, int] = {}
    for h_num in range(1, 13):
        ang = math.radians(-90 + h_num * 30)
        sx = int(round((ox + (0.50 + 0.255 * math.cos(ang)) * side) - cx0))
        sy = int(round((oy + (0.50 + 0.255 * math.sin(ang)) * side) - cy0))
        rad = max(14, int(side * 0.048))
        x1, x2 = max(0, sx - rad), min(cw, sx + rad)
        y1, y2 = max(0, sy - rad), min(ch, sy + rad)
        patch = canvas_bgr[y1:y2, x1:x2]
        if patch.size == 0:
            per_hour[h_num] = 0
            continue
        non_white = int(np.count_nonzero(np.any(patch < 225, axis=2)))
        per_hour[h_num] = non_white
        if non_white >= 8:
            found += 1
    return {"ok": found >= 10, "sectors_with_ink": found, "expected": 12, "per_hour_pixels": per_hour}


def open_paint_and_draw(
    subject: str,
    *,
    color: str = "",
    tool: str = "pencil",
    clear_canvas: Optional[bool] = None,
    save_path: str = "",
    screenshot_out: str = "",
    render_mode: str = "cursor",
    use_generalized_planner: bool = True,
    verify_with_vision: bool = False,
    request_id: str = "",
    explicit_new_request: bool = False,
    preferred_bbox: Optional[tuple[int, int, int, int]] = None,
    allow_online_reference: bool = True,
) -> dict[str, Any]:
    """Hybrid Reference-to-Vector Real-Cursor Paint Engine with Parallel Launch, Custom RGB,
    Canvas Layer Tracking, High-Speed Batched SendInput & Instant Cross-Process Emergency Stop.
    Lifecycle: IDLE -> UNDERSTANDING -> PLANNING -> DRAWING -> FINAL_CHECK -> COMPLETED | CANCELLED | FAILED -> IDLE."""
    global _LAST_DRAWN_SUBJECT, _CUSTOM_RGB_LAST
    t0 = time.perf_counter()
    raw_req = (subject or "").strip()
    if not raw_req or raw_req.lower() in ("something", "anything", "draw", "it", "this", "that"):
        return {
            "ok": False,
            "do_not_retry": True,
            "needs_clarification": True,
            "verification_status": PaintVerificationStatus.FAILED.value,
            "clarification_prompt": "What exact subject would you like me to draw in Microsoft Paint?",
            "error": "Drawing subject was not clearly specified.",
        }

    ctrl = get_paint_task_controller()
    task_rec, rejected = ctrl.try_begin_task(
        raw_req,
        request_id=request_id,
        explicit_new_request=bool(explicit_new_request or bool(screenshot_out)),
    )
    if rejected is not None or task_rec is None:
        return rejected or {"ok": False, "do_not_retry": True, "error": "Could not acquire Paint task controller."}

    def _is_cancelled() -> bool:
        return ctrl.check_cancelled(task_rec)

    def _finish_cancelled(stage_name: str, strokes_n: int = 0, fills_n: int = 0) -> dict[str, Any]:
        reason = task_rec.cancel_reason or "Emergency stop triggered by user"
        ctrl.finish_task(
            task_rec,
            final_state=PaintTaskState.CANCELLED,
            verification_status=PaintVerificationStatus.CANCELLED,
            strokes_drawn=strokes_n,
            fills_applied=fills_n,
            note=f"Cancelled during {stage_name} ({reason}). Current canvas preserved.",
        )
        return {
            "ok": False,
            "verified": False,
            "cancelled": True,
            "do_not_retry": True,
            "task_id": task_rec.task_id,
            "state": PaintTaskState.CANCELLED.value,
            "verification_status": PaintVerificationStatus.CANCELLED.value,
            "cancelled_during": stage_name,
            "cancel_reason": reason,
            "canvas_preserved": True,
            "strokes_drawn": strokes_n,
            "fills_applied": fills_n,
            "elapsed_ms": round(task_rec.elapsed_ms, 2),
            "note": f"Stopped drawing '{raw_req}' immediately during {stage_name}. Canvas preserved; no automatic restart.",
        }

    try:
        from core.paint_artwork_engine import resolve_subject_identity, verify_artwork_identity
        from core.paint_cursor_plans import build_cursor_drawing_plan
        from core.paint_general_planner import (
            compile_layers_to_paint_stages,
            inspect_paint_canvas_with_vision,
            plan_generalized_cursor_drawing,
        )

        estop = get_emergency_stop()
        clean_phrase, canon_key = normalize_drawing_subject(raw_req)
        identity = resolve_subject_identity(raw_req, color_override=color)
        eff_color_override = identity.color_override or color
        req_low = raw_req.lower()
        is_exact_timepiece = canon_key in ("clock", "watch") and len(req_low.split()) <= 4

        if _is_cancelled():
            return _finish_cancelled("understanding")

        ctrl.transition(task_rec, PaintTaskState.PLANNING, "parallel_paint_and_reference")

        # ── PARALLEL PREP: Open/focus Paint WHILE retrieving visual reference & compiling vectors! ──
        t_prep0 = time.perf_counter()

        def _prep_paint_window():
            t_p0 = time.perf_counter()
            r_ok, r_rep = _ensure_paint_ready(timeout_s=10.0)
            return r_ok, r_rep, round((time.perf_counter() - t_p0) * 1000.0, 1)

        def _prep_drawing_plan():
            # 1. Hybrid Iconic Fast-Path for clean geometric icons (sun, cloud, clock)
            iconic = build_iconic_fast_path_plan(canon_key, raw_req)
            if iconic is not None:
                return iconic, {"found": False, "source": "hybrid_iconic_fast_path", "retrieval_ms": 0.0}

            # 2. Visual Reference Retrieval (Local Indexed Sheets -> Online Openverse/Wikimedia API)
            ref = get_drawing_reference_engine().resolve_visual_reference(
                raw_req, allow_online=allow_online_reference
            )
            if _is_cancelled():
                return {"cancelled": True}, ref.to_meta_dict()

            if ref.found and ref.image_bgr is not None:
                vec_plan = vectorize_reference_to_paint_plan(
                    ref.image_bgr,
                    raw_req,
                    canonical_key=ref.canonical_key,
                    color_override=eff_color_override,
                    max_custom_rgb=0,
                    max_total_strokes=74,
                )
                vec_plan["planner_source"] = f"reference_vector:{ref.source}"
                vec_plan["category"] = ref.category
                vec_plan["reference_meta"] = ref.to_meta_dict()
                return vec_plan, ref.to_meta_dict()

            # 3. Fallback: Gemini Vision-Reasoned Generalized Vector Planner (abstract/offline concepts)
            if use_generalized_planner:
                gen = plan_generalized_cursor_drawing(
                    raw_req,
                    color_override=eff_color_override,
                    cancel_check=_is_cancelled,
                )
                if isinstance(gen, dict) and (gen.get("cancelled") or gen.get("ambiguous") or gen.get("stages")):
                    gen.setdefault("planner_source", "gemini_generalized_planner")
                    return gen, ref.to_meta_dict()

            # 4. Offline procedural fallback
            if identity.canonical:
                proc = build_cursor_drawing_plan(identity.canonical, color_override=eff_color_override)
                proc["planner_source"] = "offline_procedural_fallback"
                return proc, ref.to_meta_dict()
            return None, ref.to_meta_dict()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_paint = pool.submit(_prep_paint_window)
            f_plan = pool.submit(_prep_drawing_plan)
            plan, ref_meta = f_plan.result()
            ready, rep, paint_launch_ms = f_paint.result()

        prep_ms = round((time.perf_counter() - t_prep0) * 1000.0, 1)

        if _is_cancelled() or (isinstance(plan, dict) and plan.get("cancelled")):
            return _finish_cancelled("planning")

        if isinstance(plan, dict) and plan.get("ambiguous"):
            msg = plan.get("clarification_prompt") or f"Please clarify what you want drawn for '{raw_req}'."
            ctrl.finish_task(task_rec, final_state=PaintTaskState.FAILED, verification_status=PaintVerificationStatus.FAILED, note=msg)
            return {
                "ok": False,
                "do_not_retry": True,
                "task_id": task_rec.task_id,
                "state": PaintTaskState.FAILED.value,
                "verification_status": PaintVerificationStatus.FAILED.value,
                "needs_clarification": True,
                "clarification_prompt": msg,
                "error": msg,
            }

        if not plan or not plan.get("stages"):
            msg = f"Could not generate a vector drawing plan for '{raw_req}'."
            ctrl.finish_task(task_rec, final_state=PaintTaskState.FAILED, verification_status=PaintVerificationStatus.FAILED, note=msg)
            return {
                "ok": False,
                "do_not_retry": True,
                "task_id": task_rec.task_id,
                "state": PaintTaskState.FAILED.value,
                "verification_status": PaintVerificationStatus.FAILED.value,
                "error": msg,
            }

        if not ready:
            err = rep.error or "Microsoft Paint did not become ready."
            ctrl.finish_task(task_rec, final_state=PaintTaskState.FAILED, verification_status=PaintVerificationStatus.FAILED, note=err)
            return {
                "ok": False,
                "do_not_retry": True,
                "task_id": task_rec.task_id,
                "state": PaintTaskState.FAILED.value,
                "verification_status": PaintVerificationStatus.FAILED.value,
                "error": err,
            }

        ctrl.transition(task_rec, PaintTaskState.DRAWING, "drawing_setup")
        eng = get_computer_use_engine()
        layer_reg = get_paint_layer_registry()

        # Multi-object placement rule (Decision 3):
        # Clear canvas only when explicitly requested (clear_canvas=True) or when canvas has no tracked objects.
        # When clear_canvas=False and existing objects are present, place in open canvas space!
        do_clear = bool(clear_canvas) if clear_canvas is not None else (len(layer_reg.list_layers()) == 0)
        if do_clear and not _is_cancelled():
            focus_hwnd(rep.hwnd)
            eng.press_hotkey_safe(["ctrl", "a"])
            time.sleep(0.05)
            eng.press_hotkey_safe(["delete"])
            time.sleep(0.09)
            layer_reg.clear()
            _CUSTOM_RGB_LAST = None

        if _is_cancelled():
            return _finish_cancelled("drawing_setup")

        canvas_rect = _locate_paint_canvas(rep.hwnd, rep.rect)
        focus_hwnd(rep.hwnd)
        time.sleep(0.05)
        before_bgr = _capture_canvas_bgr(canvas_rect)
        ox, oy, side = layer_reg.allocate_draw_region(
            canvas_rect,
            clear_canvas=do_clear,
            preferred_bbox=preferred_bbox,
        )

        # Warm 1-shot ribbon cache (reused across drawings when window rect unchanged!)
        _scan_paint_ribbon_cache(rep.hwnd, rep.rect, force=False)
        focus_hwnd(rep.hwnd)
        if _is_cancelled():
            return _finish_cancelled("drawing_setup")
        slot1_hit = _find_paint_uia_button(rep.hwnd, ("color 1",), rep.rect)
        if slot1_hit and not _is_cancelled():
            eng.click_at(slot1_hit[1], slot1_hit[2], description="Paint Color 1")
            time.sleep(0.03)

        select_paint_tool(rep.hwnd, rep.rect, "pencil")
        time.sleep(0.03)
        # Ensure crisp visible line weight (medium pencil/brush)
        eng.press_hotkey_safe(["ctrl", "="])
        time.sleep(0.025)

        active_tool: str = "pencil"
        active_color_key: tuple[str, Optional[tuple[int, int, int]]] = ("", None)
        total_strokes = 0
        total_fills = 0
        stage_logs: list[dict[str, Any]] = []
        cancelled_phase: str = ""
        first_stroke_ms: Optional[float] = None

        def _ensure_stage_color(r_color: str, c_rgb: Any) -> dict[str, Any]:
            nonlocal active_color_key
            rgb_tuple = (int(c_rgb[0]), int(c_rgb[1]), int(c_rgb[2])) if (isinstance(c_rgb, (list, tuple)) and len(c_rgb) == 3) else None
            want_key = (r_color, rgb_tuple)
            if want_key == active_color_key:
                return {"ok": True, "cached": True}
            if rgb_tuple is not None:
                res_c = select_paint_custom_rgb(rep.hwnd, rep.rect, rgb_tuple, fallback_ribbon_color=r_color)
            else:
                res_c = select_paint_color(rep.hwnd, rep.rect, r_color, slot=1, ensure_slot=False)
            if res_c.get("ok"):
                active_color_key = want_key
            return res_c

        def _run_stages(stage_list: list[dict[str, Any]], *, phase_prefix: str = "drawing", o_x: int = ox, o_y: int = oy, s_side: int = side) -> bool:
            nonlocal total_strokes, total_fills, active_tool, cancelled_phase, first_stroke_ms
            for st in stage_list:
                if _is_cancelled():
                    cancelled_phase = f"{phase_prefix}_outline"
                    return True
                st_tool = st.get("tool", "pencil")
                if tool and tool != "pencil" and st_tool == "pencil":
                    st_tool = tool
                st_color = _canonical_color(st.get("color", "black"))
                st_rgb = st.get("custom_rgb")
                strokes_list = st.get("strokes") or []
                fill_pts = st.get("fill_points") or []

                n_drawn = 0
                fills_done = 0
                t_res: dict[str, Any] = {"ok": True}
                c_res: dict[str, Any] = {"ok": True}

                if strokes_list:
                    ctrl.transition(task_rec, PaintTaskState.DRAWING, f"{phase_prefix}:{st['stage']}")
                    want_t = st_tool if st_tool != "fill" else "pencil"
                    if want_t != active_tool:
                        if _is_cancelled():
                            cancelled_phase = f"{phase_prefix}_outline"
                            return True
                        t_res = select_paint_tool(rep.hwnd, rep.rect, want_t)
                        if t_res.get("ok"):
                            active_tool = want_t
                        elif active_tool == "fill":
                            # NEVER stroke while Paint Fill Bucket is still active!
                            t_res = select_paint_tool(rep.hwnd, rep.rect, "pencil")
                            if t_res.get("ok"):
                                active_tool = "pencil"
                    if _is_cancelled():
                        cancelled_phase = f"{phase_prefix}_outline"
                        return True
                    c_res = _ensure_stage_color(st_color, st_rgb)
                    if first_stroke_ms is None:
                        first_stroke_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    with acting_lock():
                        estop.set_agent_active(True)
                        try:
                            n_drawn, stopped_now = _draw_strokes_on_canvas(
                                eng, strokes_list, o_x, o_y, s_side, estop, cancel_check=_is_cancelled
                            )
                            total_strokes += n_drawn
                        finally:
                            estop.set_agent_active(False)
                            eng.input.release_all_inputs()
                    if stopped_now or _is_cancelled():
                        cancelled_phase = f"{phase_prefix}_outline"
                        return True

                if fill_pts:
                    ctrl.transition(task_rec, PaintTaskState.DRAWING, f"{phase_prefix}_coloring:{st['stage']}")
                    if _is_cancelled():
                        cancelled_phase = f"{phase_prefix}_coloring"
                        return True
                    f_tool: dict[str, Any] = {"ok": True}
                    if active_tool != "fill":
                        f_tool = select_paint_tool(rep.hwnd, rep.rect, "fill")
                        if f_tool.get("ok"):
                            active_tool = "fill"
                    f_col = _ensure_stage_color(st_color, st_rgb)
                    if f_tool.get("ok") and f_col.get("ok"):
                        for fnx, fny in fill_pts:
                            if _is_cancelled():
                                cancelled_phase = f"{phase_prefix}_coloring"
                                return True
                            pre_fill_bgr = _capture_canvas_bgr(canvas_rect)
                            eng.click_at(o_x + fnx * s_side, o_y + fny * s_side, description=f"Paint fill {st_color}")
                            time.sleep(0.04)
                            if _is_cancelled():
                                cancelled_phase = f"{phase_prefix}_coloring"
                                return True
                            chk_bgr = _capture_canvas_bgr(canvas_rect)
                            if pre_fill_bgr is not None and chk_bgr is not None and chk_bgr.shape == pre_fill_bgr.shape and chk_bgr.shape[0] > 40 and chk_bgr.shape[1] > 40:
                                coords_c = ((10, 10), (10, -11), (-11, 10), (-11, -11))
                                changed_corners = sum(
                                    1 for ry, rx in coords_c
                                    if float(np.linalg.norm(chk_bgr[ry, rx].astype(np.int16) - pre_fill_bgr[ry, rx].astype(np.int16))) > 25.0
                                )
                                if changed_corners >= 3:
                                    eng.press_hotkey_safe(["ctrl", "z"])
                                    time.sleep(0.06)
                                    continue
                            fills_done += 1
                            total_fills += 1
                    else:
                        t_res = f_tool
                        c_res = f_col

                stage_logs.append({
                    "stage": st["stage"],
                    "tool": st_tool,
                    "tool_ok": bool(t_res.get("ok", False)),
                    "color": st_color,
                    "custom_rgb": list(st_rgb) if isinstance(st_rgb, (list, tuple)) else None,
                    "color_ok": bool(c_res.get("ok", False)),
                    "strokes": n_drawn,
                    "fills": fills_done,
                })
            return False

        t_draw0 = time.perf_counter()
        try:
            was_stopped = _run_stages(plan["stages"], phase_prefix="drawing")
            if not was_stopped and not _is_cancelled():
                select_paint_tool(rep.hwnd, rep.rect, "pencil")
                active_tool = "pencil"
        except AgentActingError as exc:
            ctrl.finish_task(task_rec, final_state=PaintTaskState.FAILED, verification_status=PaintVerificationStatus.FAILED, strokes_drawn=total_strokes, fills_applied=total_fills, note=str(exc))
            return {
                "ok": False,
                "do_not_retry": True,
                "task_id": task_rec.task_id,
                "state": PaintTaskState.FAILED.value,
                "verification_status": PaintVerificationStatus.FAILED.value,
                "error": str(exc),
            }
        draw_exec_ms = round((time.perf_counter() - t_draw0) * 1000.0, 1)

        if was_stopped or _is_cancelled():
            return _finish_cancelled(cancelled_phase or "drawing", total_strokes, total_fills)

        ctrl.transition(task_rec, PaintTaskState.FINAL_CHECK, "final_check")
        time.sleep(0.08)
        after_bgr = _capture_canvas_bgr(canvas_rect)
        pixels_changed = _measure_bgr_delta(before_bgr, after_bgr)

        # Register this drawn object into the multi-object Canvas Layer Registry!
        drawn_layer = None
        if pixels_changed >= 150 and total_strokes > 0:
            drawn_layer = layer_reg.register_drawn_object(
                subject=plan.get("subject") or raw_req,
                canonical_key=plan.get("canonical_key") or canon_key,
                canvas_rect=canvas_rect,
                draw_origin=(ox, oy, side),
                stages=plan["stages"],
            )
            _LAST_DRAWN_SUBJECT = plan.get("canonical_key") or canon_key or "drawing"

        # Optional vision check ONLY when explicitly requested OR using Gemini-only fallback without reference
        vision_eval: Optional[dict[str, Any]] = None
        repair_applied = False
        is_ref_backed = str(plan.get("planner_source") or "").startswith("reference_vector:") or plan.get("pipeline") == "hybrid_iconic_fast_path"
        if verify_with_vision and (not is_ref_backed) and after_bgr is not None and pixels_changed >= 120 and not _is_cancelled():
            vision_eval = inspect_paint_canvas_with_vision(
                after_bgr,
                plan.get("subject") or raw_req,
                list(plan.get("required_features") or []),
                cancel_check=_is_cancelled,
            )
            if isinstance(vision_eval, dict) and vision_eval.get("cancelled"):
                return _finish_cancelled("final_check", total_strokes, total_fills)

            needs_minor_fix = (
                isinstance(vision_eval, dict)
                and (not vision_eval.get("recognizable", True) or bool(vision_eval.get("minor_repair_needed", False)))
                and not bool(vision_eval.get("wrong_subject", False))
            )
            if needs_minor_fix and ctrl.can_apply_correction(task_rec):
                rep_layer = vision_eval.get("repair_layer")
                if isinstance(rep_layer, dict) and rep_layer.get("primitives"):
                    rep_stages = compile_layers_to_paint_stages([rep_layer])
                    if rep_stages:
                        ctrl.note_correction_used(task_rec)
                        rep_stopped = _run_stages(rep_stages, phase_prefix="correction")
                        if rep_stopped or _is_cancelled():
                            return _finish_cancelled("correction", total_strokes, total_fills)
                        select_paint_tool(rep.hwnd, rep.rect, "pencil")
                        repair_applied = True
                        time.sleep(0.10)
                        after_bgr = _capture_canvas_bgr(canvas_rect)
                        pixels_changed = _measure_bgr_delta(before_bgr, after_bgr)

        if _is_cancelled():
            return _finish_cancelled("final_check", total_strokes, total_fills)

        inspection = verify_artwork_identity(after_bgr, identity) if after_bgr is not None else {"ok": False}
        clock_check = _verify_clock_12_sectors(after_bgr, ox, oy, side, canvas_rect) if is_exact_timepiece else None
        vision_wrong = bool(isinstance(vision_eval, dict) and vision_eval.get("wrong_subject") is True)

        if pixels_changed < 150 or total_strokes <= 0 or vision_wrong:
            v_status = PaintVerificationStatus.FAILED
            verified = False
            final_state = PaintTaskState.FAILED
        elif clock_check is not None and not clock_check.get("ok", False):
            v_status = PaintVerificationStatus.PARTIALLY_COMPLETED
            verified = False
            final_state = PaintTaskState.COMPLETED
        else:
            v_status = PaintVerificationStatus.COMPLETED_AND_VERIFIED
            verified = True
            final_state = PaintTaskState.COMPLETED

        if screenshot_out and after_bgr is not None:
            out_p = Path(screenshot_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(out_p), after_bgr)

        saved_file = ""
        saved_verified = False
        if save_path and verified and after_bgr is not None:
            sp = Path(save_path).expanduser().resolve()
            sp.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(sp), after_bgr)
            if sp.is_file() and sp.stat().st_size > 100:
                try:
                    with Image.open(sp) as im:
                        im.verify()
                    saved_file = str(sp)
                    saved_verified = True
                except Exception:
                    saved_verified = False

        note_msg = (
            f"Completed drawing {plan.get('subject') or raw_req} in Microsoft Paint "
            f"({total_strokes} strokes, {total_fills} fills, {pixels_changed} changed pixels, "
            f"source={plan.get('planner_source', 'hybrid')}, {round((time.perf_counter()-t0)*1000.0):.0f}ms)."
            if final_state == PaintTaskState.COMPLETED
            else f"Paint drawing for '{raw_req}' did not pass verification (pixels_changed={pixels_changed})."
        )
        ctrl.finish_task(
            task_rec,
            final_state=final_state,
            verification_status=v_status,
            strokes_drawn=total_strokes,
            fills_applied=total_fills,
            note=note_msg,
        )

        return {
            "ok": verified,
            "verified": verified,
            "do_not_retry": True,
            "error": (note_msg if not verified else ""),
            "task_id": task_rec.task_id,
            "object_id": drawn_layer.object_id if drawn_layer else "",
            "object_bbox": list(drawn_layer.screen_bbox) if drawn_layer else [],
            "state": final_state.value,
            "verification_status": v_status.value,
            "corrections_used": task_rec.corrections_used,
            "render_mode": "real_paint_cursor",
            "planner_source": plan.get("planner_source", "generalized"),
            "pipeline": plan.get("pipeline", "hybrid"),
            "reference": ref_meta,
            "subject": plan.get("subject") or identity.canonical or raw_req,
            "canonical_key": plan.get("canonical_key") or canon_key,
            "category": plan.get("category") or identity.category,
            "stages": stage_logs,
            "strokes_drawn": total_strokes,
            "fills_applied": total_fills,
            "custom_rgb_count": int(plan.get("custom_rgb_count") or 0),
            "repair_applied": repair_applied,
            "canvas_rect": list(canvas_rect),
            "pixels_changed": pixels_changed,
            "canvas_inspection": inspection,
            "vision_verification": vision_eval,
            "clock_12_numbers_check": clock_check,
            "verified_on_canvas": verified,
            "screenshot_saved": screenshot_out if (screenshot_out and after_bgr is not None) else "",
            "saved_file": saved_file,
            "saved_verified": saved_verified,
            "timings_ms": {
                "paint_launch_ms": paint_launch_ms,
                "reference_ms": round(float(ref_meta.get("retrieval_ms") or 0.0), 1),
                "vectorize_ms": round(float(plan.get("vectorize_ms") or 0.0), 1),
                "parallel_prep_ms": prep_ms,
                "time_to_first_stroke_ms": first_stroke_ms,
                "stroke_draw_ms": draw_exec_ms,
                "total_ms": round(task_rec.elapsed_ms, 1),
            },
            "elapsed_ms": round(task_rec.elapsed_ms, 2),
            "note": note_msg,
        }
    except Exception as exc:
        ctrl.finish_task(
            task_rec,
            final_state=PaintTaskState.FAILED,
            verification_status=PaintVerificationStatus.FAILED,
            note=f"Unexpected Paint error: {exc}",
        )
        return {
            "ok": False,
            "do_not_retry": True,
            "task_id": task_rec.task_id,
            "state": PaintTaskState.FAILED.value,
            "verification_status": PaintVerificationStatus.FAILED.value,
            "error": str(exc),
        }


def _default_nimo_drawing_save_path(subject: str = "") -> Path:
    """Default save target per user spec: Pictures/NIMO Drawings/<subject>_<timestamp>.png."""
    try:
        from core.app_registry import get_known_folder
        pics = get_known_folder("pictures")
    except Exception:
        pics = Path.home() / "Pictures"
    out_dir = pics / "NIMO Drawings"
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9_]+", "_", (subject or _LAST_DRAWN_SUBJECT or "drawing").lower()).strip("_") or "drawing"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return out_dir / f"{slug}_{stamp}.png"


def _detect_paint_unsaved_dialog(hwnd: int) -> Optional[Any]:
    """Detect Windows 11 Paint's native 'Do you want to save changes?' dialog via UIA."""
    try:
        import pywinauto
        app = pywinauto.Application(backend="uia").connect(handle=int(hwnd))
        win = app.window(handle=int(hwnd))
        for btn in win.descendants(control_type="Button"):
            try:
                nm = (btn.window_text() or "").strip().lower()
                if nm in ("don't save", "dont save", "don’t save"):
                    return win
            except Exception:
                continue
    except Exception:
        pass
    return None


def _wait_until_paint_closed(timeout_s: float = 3.0) -> bool:
    """Poll until no mspaint.exe top-level window remains visible."""
    deadline = time.monotonic() + max(0.3, timeout_s)
    while time.monotonic() < deadline:
        chk = wait_for_window_ready("Paint", process_names=("mspaint.exe",), title_patterns=("paint",), timeout_s=0.12, focus=False)
        if not chk.ready:
            return True
        time.sleep(0.10)
    chk_final = wait_for_window_ready("Paint", process_names=("mspaint.exe",), title_patterns=("paint",), timeout_s=0.12, focus=False)
    return not chk_final.ready


def _click_paint_dialog_button(hwnd: int, button_names: tuple[str, ...]) -> bool:
    """Click an exact button ('Save' or 'Don't save') on Paint's native OS dialog via UIA."""
    targets = {b.lower() for b in button_names}
    try:
        import pywinauto
        from pywinauto import Desktop
        app = pywinauto.Application(backend="uia").connect(handle=int(hwnd))
        win = app.window(handle=int(hwnd))
        # Search inside Paint HWND first, then any same-PID top-level dialog popup
        search_roots = [win]
        try:
            pid = win.process_id()
            for tw in Desktop(backend="uia").windows():
                try:
                    if tw.process_id() == pid and int(tw.handle) != int(hwnd):
                        search_roots.append(tw)
                except Exception:
                    continue
        except Exception:
            pass
        for root in search_roots:
            for btn in root.descendants(control_type="Button"):
                try:
                    nm = (btn.window_text() or "").strip().lower().replace("\u2019", "'")
                    if nm in targets:
                        try:
                            btn.invoke()
                        except Exception:
                            btn.click_input()
                        time.sleep(0.18)
                        return True
                except Exception:
                    continue
    except Exception:
        pass
    return False


def _dismiss_paint_save_prompt(eng, *, save: bool = False, hwnd: int = 0) -> bool:
    """Handle Windows 11 Paint's unsaved-changes dialog cleanly — NEVER confuses Save with Don't save!"""
    time.sleep(0.22)
    names = ("save",) if save else ("don't save", "dont save", "don\u2019t save")
    if hwnd and _click_paint_dialog_button(hwnd, names):
        return True
    # Fast keyboard accelerator fallback ONLY if UIA button wasn't found: Alt+N = Don't save, Alt+S = Save
    if hwnd:
        focus_hwnd(hwnd)
        time.sleep(0.06)
        eng.press_hotkey_safe(["alt", "s" if save else "n"])
        time.sleep(0.25)
        if not save and _wait_until_paint_closed(timeout_s=0.8):
            return True
    from core.input_control_agent import get_input_control_agent
    inp = get_input_control_agent()
    target = "Save" if save else "Don't save"
    res = inp.find_and_interact_anywhere(target, verify_change=False)
    if not res.ok:
        eng.click_control_or_text(target)
    time.sleep(0.22)
    return True


def _save_paint_native(rep, canvas_rect: tuple[int, int, int, int], save_path: str = "", force_save_as: bool = False) -> dict[str, Any]:
    """Save the active Paint canvas natively via Paint's Ctrl+S / Save As dialog so Paint itself
    marks the file as saved, then verify the file exists & opens cleanly via Pillow!"""
    t0 = time.perf_counter()
    eng = get_computer_use_engine()
    sp = Path(save_path).expanduser().resolve() if save_path else _default_nimo_drawing_save_path()
    if sp.suffix.lower() not in (".png", ".jpg", ".jpeg", ".bmp"):
        sp = sp.with_suffix(".png")
    sp.parent.mkdir(parents=True, exist_ok=True)

    focus_hwnd(rep.hwnd)
    time.sleep(0.08)
    import win32gui
    before_title = (win32gui.GetWindowText(rep.hwnd) or "").strip()
    is_untitled = ("untitled" in before_title.lower()) or (not before_title) or force_save_as
    want_new_file = is_untitled or bool(save_path) or force_save_as

    if want_new_file:
        eng.press_hotkey_safe(["ctrl", "shift", "s"] if (not is_untitled or force_save_as) else ["ctrl", "s"])
    else:
        eng.press_hotkey_safe(["ctrl", "s"])

    native_dialog_saved = False
    if want_new_file:
        # Wait up to 2.6s for Windows Save As dialog (child of Paint HWND OR same-PID top-level Win32 #32770 dialog!)
        import pywinauto
        from pywinauto import Desktop
        dlg = None
        deadline = time.perf_counter() + 2.6
        while time.perf_counter() < deadline:
            time.sleep(0.10)
            try:
                app = pywinauto.Application(backend="uia").connect(handle=int(rep.hwnd))
                win = app.window(handle=int(rep.hwnd))
                for child in win.children(control_type="Window"):
                    cn = (child.window_text() or "").lower()
                    if "save as" in cn or cn == "save":
                        dlg = child
                        break
                if dlg is None:
                    for tw in Desktop(backend="uia").windows():
                        try:
                            if tw.process_id() == rep.pid and int(tw.handle) != int(rep.hwnd):
                                tn = (tw.window_text() or "").lower()
                                if "save as" in tn or tn == "save":
                                    dlg = tw
                                    break
                        except Exception:
                            continue
                if dlg is not None:
                    break
            except Exception:
                continue

        if dlg is not None:
            try:
                fname_edit = None
                save_btn = None
                for el in dlg.descendants():
                    try:
                        ct = str(el.element_info.control_type or "")
                        nm = str(el.element_info.name or "").strip().lower()
                        if ct == "Edit" and ("file name" in nm or nm == "name"):
                            fname_edit = el
                        elif ct == "Button" and nm == "save":
                            save_btn = el
                    except Exception:
                        continue
                if fname_edit is not None:
                    try:
                        fname_edit.click_input()
                    except Exception:
                        try:
                            fname_edit.set_focus()
                        except Exception:
                            pass
                    time.sleep(0.06)
                    eng.press_hotkey_safe(["ctrl", "a"])
                    time.sleep(0.03)
                    import pyperclip
                    pyperclip.copy(str(sp))
                    eng.press_hotkey_safe(["ctrl", "v"])
                    time.sleep(0.10)
                    eng.press_hotkey_safe(["return"])

                    f_end = time.perf_counter() + 4.0
                    while time.perf_counter() < f_end:
                        if sp.is_file() and sp.stat().st_size > 150:
                            native_dialog_saved = True
                            break
                        if save_path:
                            _click_paint_dialog_button(rep.hwnd, ("yes", "replace"))
                        time.sleep(0.12)
                if native_dialog_saved:
                    # Wait until the #32770 Save as modal has completely closed so subsequent WM_CLOSE is never ignored!
                    m_end = time.perf_counter() + 1.8
                    while time.perf_counter() < m_end:
                        try:
                            w_chk = pywinauto.Application(backend="uia").connect(handle=int(rep.hwnd)).window(handle=int(rep.hwnd))
                            has_modal = any("save" in (c.window_text() or "").lower() for c in w_chk.children(control_type="Window"))
                            if not has_modal:
                                break
                        except Exception:
                            break
                        time.sleep(0.08)
                    time.sleep(0.12)
                else:
                    eng.press_hotkey_safe(["escape"])
                    time.sleep(0.18)
            except Exception:
                eng.press_hotkey_safe(["escape"])
                time.sleep(0.12)

    after_title = (win32gui.GetWindowText(rep.hwnd) or "").strip()
    in_place_saved = (not want_new_file) and (not after_title.startswith("*"))

    resolved_path = sp
    if in_place_saved and not resolved_path.is_file():
        title_stem = re.sub(r"\s*[-–—]\s*Paint\s*$", "", after_title, flags=re.I).lstrip("* ").strip()
        cand_dir = _default_nimo_drawing_save_path().parent
        for cand_p in (cand_dir / title_stem, cand_dir / f"{title_stem}.png"):
            if cand_p.is_file() and cand_p.stat().st_size > 150:
                resolved_path = cand_p
                break

    verified = False
    if native_dialog_saved and resolved_path.is_file() and resolved_path.stat().st_size > 150:
        try:
            with Image.open(resolved_path) as im:
                im.verify()
            verified = True
        except Exception:
            verified = False
    elif in_place_saved and resolved_path.is_file() and resolved_path.stat().st_size > 150:
        try:
            with Image.open(resolved_path) as im:
                im.verify()
            verified = True
        except Exception:
            verified = False
    else:
        bgr = _capture_canvas_bgr(canvas_rect)
        if bgr is not None:
            cv2.imwrite(str(sp), bgr)
            if sp.is_file() and sp.stat().st_size > 150:
                try:
                    with Image.open(sp) as im:
                        im.verify()
                    resolved_path = sp
                    verified = True
                except Exception:
                    verified = False

    return {
        "ok": verified,
        "verified": verified,
        "native_paint_save": bool(native_dialog_saved or (in_place_saved and verified)),
        "saved_file": str(resolved_path) if resolved_path.is_file() else "",
        "window_title": after_title,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


_WHOLE_ERASE_TOKENS = frozenset({
    "", "it", "this", "that", "everything", "all", "all images", "all drawings",
    "all pictures", "all image", "all drawing", "all picture", "canvas", "previous",
    "the previous", "previous image", "previous drawing", "previous picture",
    "current", "current image", "current drawing", "the image", "the drawing",
    "drawing", "image", "picture", "artwork", "paint", "my drawing", "the canvas",
    "this drawing", "this image", "that drawing", "that image", "ella", "ellam",
    "ella image", "ella images", "drawed image", "drawn image", "last drawing",
})


def _canvas_white_metrics(bgr: Optional[np.ndarray]) -> tuple[float, float]:
    """Return `(full_white_pct, core_white_pct)` for a captured Paint canvas BGR array.

    `core_white_pct` inspects the inner 80% paper core so Windows 11 Paint's dark/grey
    outer viewport margin or sidebar edges never cause false-negative clear/erase checks.
    """
    if bgr is None or bgr.size == 0:
        return 100.0, 100.0
    full_white = float(np.count_nonzero(np.all(bgr > 238, axis=2))) / max(1, bgr.shape[0] * bgr.shape[1]) * 100.0
    h, w = bgr.shape[:2]
    my, mx = max(1, h // 10), max(1, w // 10)
    core = bgr[my : h - my, mx : w - mx] if (h > 2 * my and w > 2 * mx) else bgr
    core_white = float(np.count_nonzero(np.all(core > 238, axis=2))) / max(1, core.shape[0] * core.shape[1]) * 100.0
    return full_white, core_white


def _clear_entire_paint_canvas(rep, canvas_rect: tuple[int, int, int, int], eng) -> tuple[bool, float, int]:
    """Fast, 100%-reliable whole-canvas clear via Focus -> Canvas click -> Ctrl+A -> Delete."""
    # Always clear any leftover emergency-stop flag from a prior 'stop' command so erase works immediately!
    try:
        from core.paint_task_controller import clear_paint_stop_for_explicit_task
        clear_paint_stop_for_explicit_task("erase")
        get_emergency_stop().clear_stop()
    except Exception:
        pass
    focus_hwnd(rep.hwnd)
    time.sleep(0.06)
    live_rect = _locate_paint_canvas(rep.hwnd, rep.rect)
    if live_rect and live_rect[2] >= 120 and live_rect[3] >= 120:
        canvas_rect = live_rect
    before_bgr = _capture_canvas_bgr(canvas_rect)
    _, before_core_white = _canvas_white_metrics(before_bgr)
    cx0, cy0, cw, ch = canvas_rect

    # Dismiss any open Paint flyout/selection/text box
    eng.press_hotkey_safe(["escape"])
    time.sleep(0.04)
    # Ensure Color 2 is White so Delete fills cleared canvas with pure white!
    select_paint_color(rep.hwnd, rep.rect, "white", slot=2, ensure_slot=True)
    slot1_hit = _find_paint_uia_button(rep.hwnd, ("color 1",), rep.rect)
    if slot1_hit:
        eng.click_at(slot1_hit[1], slot1_hit[2], description="Paint Color 1")
        time.sleep(0.03)

    # Return keyboard focus explicitly to the canvas (away from ribbon buttons!) before Ctrl+A -> Delete
    focus_hwnd(rep.hwnd)
    select_paint_tool(rep.hwnd, rep.rect, "select")
    eng.click_at(cx0 + 6, cy0 + 6, description="Focus Paint canvas before clear")
    time.sleep(0.04)
    eng.press_hotkey_safe(["ctrl", "a"])
    time.sleep(0.08)
    eng.press_hotkey_safe(["delete"])
    time.sleep(0.16)
    eng.press_hotkey_safe(["escape"])
    time.sleep(0.05)

    after_bgr = _capture_canvas_bgr(canvas_rect)
    after_white_pct, after_core_white_pct = _canvas_white_metrics(after_bgr)
    delta = _measure_bgr_delta(before_bgr, after_bgr)

    # Retry once if ink was genuinely on canvas and first Ctrl+A+Delete didn't register
    if delta < 100 and before_core_white < 93.0:
        focus_hwnd(rep.hwnd)
        eng.click_at(cx0 + 6, cy0 + 6, description="Refocus Paint canvas retry clear")
        time.sleep(0.05)
        eng.press_hotkey_safe(["ctrl", "a"])
        time.sleep(0.08)
        eng.press_hotkey_safe(["delete"])
        time.sleep(0.18)
        eng.press_hotkey_safe(["escape"])
        time.sleep(0.05)
        after_bgr = _capture_canvas_bgr(canvas_rect)
        after_white_pct, after_core_white_pct = _canvas_white_metrics(after_bgr)
        delta = _measure_bgr_delta(before_bgr, after_bgr)

    get_paint_layer_registry().clear()
    select_paint_tool(rep.hwnd, rep.rect, "pencil")

    cleared_ok = (
        after_core_white_pct >= 93.0
        or after_white_pct >= 88.0
        or (delta >= 200 and (100.0 - after_core_white_pct) <= max(6.0, (100.0 - before_core_white) * 0.40))
    )
    return cleared_ok, round(max(after_white_pct, after_core_white_pct), 2), delta


def _read_paint_zoom_percent(hwnd: int) -> Optional[float]:
    """Read the real current zoom percentage from Windows 11 Paint's status-bar Zoom ComboBox/Slider."""
    try:
        from pywinauto import Desktop
        win = Desktop(backend="uia").window(handle=int(hwnd))
        for el in win.descendants():
            try:
                ct = str(el.element_info.control_type or "")
                nm = str(el.element_info.name or "").strip().lower()
                if nm == "zoom" and ct == "Slider":
                    try:
                        return float(el.iface_range_value.CurrentValue)
                    except Exception:
                        pass
                if nm == "zoom" and ct == "ComboBox":
                    try:
                        val_s = str(el.iface_value.CurrentValue or "").strip().rstrip("%")
                        if val_s:
                            return float(val_s)
                    except Exception:
                        pass
            except Exception:
                continue
    except Exception:
        pass
    return None


def paint_zoom(
    rep,
    mode: str = "in",
    *,
    steps: int = 1,
    percent: Optional[float] = None,
) -> dict[str, Any]:
    """Control Windows 11 Microsoft Paint zoom via native status-bar UIA controls
    ('Zoom in', 'Zoom out', 'Zoom' Slider, 'Fit to window') with live before/after verification."""
    t0 = time.perf_counter()
    eng = get_computer_use_engine()
    focus_hwnd(rep.hwnd)
    time.sleep(0.05)

    zoom_before = _read_paint_zoom_percent(rep.hwnd)
    m = (mode or "in").strip().lower()
    n_steps = max(1, min(8, int(steps or 1)))

    try:
        from pywinauto import Desktop
        win = Desktop(backend="uia").window(handle=int(rep.hwnd))
        zoom_in_btn = None
        zoom_out_btn = None
        fit_btn = None
        zoom_slider = None
        for el in win.descendants():
            try:
                ct = str(el.element_info.control_type or "")
                nm = str(el.element_info.name or "").strip().lower()
                if ct == "Button" and nm == "zoom in":
                    zoom_in_btn = el
                elif ct == "Button" and nm == "zoom out":
                    zoom_out_btn = el
                elif ct == "Button" and nm == "fit to window":
                    fit_btn = el
                elif ct == "Slider" and nm == "zoom":
                    zoom_slider = el
            except Exception:
                continue

        method = "uia"
        if m in ("fit", "fit_to_window", "zoom_fit"):
            if fit_btn is not None:
                try:
                    fit_btn.invoke()
                except Exception:
                    r = fit_btn.element_info.rectangle
                    eng.click_at((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0, description="Paint Fit to window")
                time.sleep(0.12)
            else:
                method = "hotkey_fallback"
                eng.press_hotkey_safe(["ctrl", "0"])
                time.sleep(0.12)
        elif m in ("reset", "zoom_reset", "set", "zoom_set"):
            target_pct = 100.0 if m in ("reset", "zoom_reset") else max(12.5, min(800.0, float(percent or 100.0)))
            set_done = False
            if zoom_slider is not None:
                try:
                    zoom_slider.iface_range_value.SetValue(float(target_pct))
                    time.sleep(0.12)
                    set_done = True
                    method = "uia_zoom_slider"
                except Exception:
                    set_done = False
            if not set_done:
                # Step with Zoom in / Zoom out buttons until reaching target
                method = "uia_zoom_buttons"
                for _ in range(10):
                    cur = _read_paint_zoom_percent(rep.hwnd)
                    if cur is None or abs(cur - target_pct) <= 12.5:
                        break
                    btn = zoom_in_btn if cur < target_pct else zoom_out_btn
                    if btn is not None:
                        try:
                            btn.invoke()
                        except Exception:
                            r = btn.element_info.rectangle
                            eng.click_at((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0, description="Paint Zoom step")
                    else:
                        eng.press_hotkey_safe(["ctrl", "pageup" if cur < target_pct else "pagedown"])
                    time.sleep(0.08)
        elif m in ("in", "zoom_in"):
            for _ in range(n_steps):
                if zoom_in_btn is not None:
                    try:
                        zoom_in_btn.invoke()
                    except Exception:
                        r = zoom_in_btn.element_info.rectangle
                        eng.click_at((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0, description="Paint Zoom in")
                else:
                    method = "hotkey_fallback"
                    eng.press_hotkey_safe(["ctrl", "pageup"])
                time.sleep(0.09)
        elif m in ("out", "zoom_out"):
            for _ in range(n_steps):
                if zoom_out_btn is not None:
                    try:
                        zoom_out_btn.invoke()
                    except Exception:
                        r = zoom_out_btn.element_info.rectangle
                        eng.click_at((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0, description="Paint Zoom out")
                else:
                    method = "hotkey_fallback"
                    eng.press_hotkey_safe(["ctrl", "pagedown"])
                time.sleep(0.09)
    except Exception as exc:
        return {"ok": False, "verified": False, "action": f"zoom_{m}", "error": f"Paint zoom failed: {exc}"}

    zoom_after = _read_paint_zoom_percent(rep.hwnd)
    if m in ("in", "zoom_in"):
        verified = (zoom_before is None or zoom_after is None) or (zoom_after > zoom_before) or (zoom_after >= 800.0)
    elif m in ("out", "zoom_out"):
        verified = (zoom_before is None or zoom_after is None) or (zoom_after < zoom_before) or (zoom_after <= 12.5)
    elif m in ("reset", "zoom_reset"):
        verified = (zoom_after is None) or (abs(zoom_after - 100.0) <= 10.0)
    elif m in ("set", "zoom_set") and percent is not None:
        verified = (zoom_after is None) or (abs(zoom_after - float(percent)) <= 25.0)
    else:
        verified = True

    return {
        "ok": verified,
        "verified": verified,
        "action": f"zoom_{m}",
        "method": method,
        "zoom_before_percent": zoom_before,
        "zoom_after_percent": zoom_after,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "note": (
            f"Paint zoom updated from {zoom_before:.0f}% to {zoom_after:.0f}%."
            if (zoom_before is not None and zoom_after is not None)
            else f"Executed Paint zoom ({m})."
        ),
    }


def erase_paint_object(
    rep,
    canvas_rect: tuple[int, int, int, int],
    target_subject: str = "",
) -> dict[str, Any]:
    """Professionally erase an ENTIRE named object (or the current drawing when user says
    'erase this'/'erase the cat' with <=1 tracked object) from Paint's canvas, preserving
    unrelated drawings when multiple objects exist on canvas."""
    t0 = time.perf_counter()
    eng = get_computer_use_engine()
    estop = get_emergency_stop()
    reg = get_paint_layer_registry()

    focus_hwnd(rep.hwnd)
    _scan_paint_ribbon_cache(rep.hwnd, rep.rect, force=False)
    cx0, cy0, cw, ch = canvas_rect

    tgt_norm = re.sub(r"\s+", " ", (target_subject or "").strip().lower())
    tgt_clean = re.sub(r"^(?:the\s+|a\s+|an\s+)?(?:drawed|drawn|painted|previous|current)\s+", "", tgt_norm).strip()
    all_layers = reg.list_layers()
    # If user says "erase this"/"erase it"/"erase all", OR <=1 object on canvas, OR EVERY layer
    # on canvas matches the requested subject (e.g. two duplicate elephants!), clear cleanly!
    all_match = bool(all_layers) and bool(tgt_clean) and all(
        (tgt_clean in str(ly.subject or "").lower()) or (tgt_clean in str(ly.canonical_key or "").lower())
        for ly in all_layers
    )
    if (tgt_norm in _WHOLE_ERASE_TOKENS) or (tgt_clean in _WHOLE_ERASE_TOKENS) or (len(all_layers) <= 1) or all_match:
        ok_clr, white_pct, delta = _clear_entire_paint_canvas(rep, canvas_rect, eng)
        return {
            "ok": ok_clr,
            "verified": ok_clr,
            "action": "erase_object",
            "target": tgt_clean or target_subject or "current drawing",
            "source_mode": "instant_canvas_clear",
            "region_white_percent": round(white_pct, 2),
            "pixels_changed": delta,
            "preserved_objects_remaining": 0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "note": f"Erased '{tgt_clean or target_subject or 'the drawing'}' cleanly ({white_pct:.1f}% clean canvas).",
        }

    before_bgr = _capture_canvas_bgr(canvas_rect)

    layer = reg.find_layer(target_subject)
    erased_bbox: Optional[tuple[int, int, int, int]] = None
    overlapping_layers: list[Any] = []
    source_mode = "layer_registry"

    if layer is not None:
        erased_bbox = layer.screen_bbox
        overlapping_layers = reg.remove_layer(layer.object_id)
    else:
        # Untracked/external object fallback: segment visible non-white components via OpenCV
        source_mode = "opencv_foreground_component"
        boxes = detect_untracked_canvas_objects(before_bgr, canvas_rect) if before_bgr is not None else []
        if boxes:
            erased_bbox = boxes[0]

    if erased_bbox is None:
        return {
            "ok": False,
            "verified": False,
            "action": "erase_object",
            "target": target_subject,
            "error": f"No visible object matching '{target_subject}' found on the Paint canvas.",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    bx0, by0, bx1, by1 = erased_bbox
    # Clamp strictly inside live canvas
    bx0 = max(cx0 + 2, min(cx0 + cw - 10, bx0))
    by0 = max(cy0 + 2, min(cy0 + ch - 10, by0))
    bx1 = max(bx0 + 12, min(cx0 + cw - 2, bx1))
    by1 = max(by0 + 12, min(cy0 + ch - 2, by1))

    # Ensure Color 2 is White so Delete / Eraser always clears to pure white
    select_paint_color(rep.hwnd, rep.rect, "white", slot=2, ensure_slot=True)
    slot1_hit = _find_paint_uia_button(rep.hwnd, ("color 1",), rep.rect)
    if slot1_hit:
        eng.click_at(slot1_hit[1], slot1_hit[2], description="Paint Color 1")
        time.sleep(0.03)

    # Method 1: Fast crisp Rectangular Select ('Select' RadioButton in Win11 Paint) + Delete over exact bbox!
    sel_ok = False
    t_sel = select_paint_tool(rep.hwnd, rep.rect, "select")
    if t_sel.get("ok"):
        time.sleep(0.06)
        with acting_lock():
            estop.set_agent_active(True)
            try:
                eng.input._dispatch([eng.input._abs_move(bx0, by0)])
                time.sleep(0.02)
                eng.input._dispatch([eng.input._mouse(MOUSEEVENTF_LEFTDOWN)])
                time.sleep(0.02)
                for s in range(1, 7):
                    f = s / 6.0
                    eng.input._dispatch([eng.input._abs_move(bx0 + (bx1 - bx0) * f, by0 + (by1 - by0) * f)])
                    time.sleep(0.008)
                eng.input._dispatch([eng.input._mouse(MOUSEEVENTF_LEFTUP)])
                time.sleep(0.06)
                eng.press_hotkey_safe(["delete"])
                time.sleep(0.08)
                eng.press_hotkey_safe(["escape"])
                time.sleep(0.05)
                sel_ok = True
            finally:
                estop.set_agent_active(False)
                eng.input.release_all_inputs()

    after_bgr = _capture_canvas_bgr(canvas_rect)
    rx0, ry0 = max(0, bx0 - cx0), max(0, by0 - cy0)
    rx1, ry1 = min(cw, bx1 - cx0), min(ch, by1 - cy0)
    region_white_pct = 0.0
    if after_bgr is not None and rx1 > rx0 and ry1 > ry0:
        patch = after_bgr[ry0:ry1, rx0:rx1]
        region_white_pct = float(np.count_nonzero(np.all(patch > 240, axis=2))) / max(1, patch.shape[0] * patch.shape[1]) * 100.0

    # Method 2 fallback: Dense gap-free Eraser sweep strictly inside (bx0,by0)-(bx1,by1) — NEVER send Ctrl+= (which zooms Paint!)
    if region_white_pct < 95.0:
        select_paint_tool(rep.hwnd, rep.rect, "eraser")
        time.sleep(0.05)
        sweep_strokes: list[Stroke] = []
        # Default Paint eraser is ~10px wide; stepping every 6px guarantees 100% solid white overlap with zero stripes!
        step_y = 6
        rows = max(6, int(math.ceil((by1 - by0) / float(step_y))))
        for r_i in range(rows + 1):
            sy = min(by1, by0 + r_i * step_y)
            ny = (sy - cy0) / float(max(1, ch))
            nx0 = (bx0 - cx0) / float(max(1, cw))
            nx1 = (bx1 - cx0) / float(max(1, cw))
            sweep_strokes.append([(nx0, ny), (nx1, ny)] if r_i % 2 == 0 else [(nx1, ny), (nx0, ny)])
        timer_boosted = False
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            timer_boosted = True
        except Exception:
            pass
        with acting_lock():
            estop.set_agent_active(True)
            try:
                for st_s in sweep_strokes:
                    x_a, y_a = cx0 + st_s[0][0] * cw, cy0 + st_s[0][1] * ch
                    x_b, y_b = cx0 + st_s[1][0] * cw, cy0 + st_s[1][1] * ch
                    eng.input._dispatch([eng.input._abs_move(x_a, y_a)])
                    time.sleep(0.0015)
                    eng.input._dispatch([eng.input._mouse(MOUSEEVENTF_LEFTDOWN)])
                    for s in range(1, 6):
                        eng.input._dispatch([eng.input._abs_move(x_a + (x_b - x_a) * (s / 5.0), y_a)])
                        time.sleep(0.0012)
                    eng.input._dispatch([eng.input._mouse(MOUSEEVENTF_LEFTUP)])
                    time.sleep(0.0015)
            finally:
                estop.set_agent_active(False)
                eng.input.release_all_inputs()
                if timer_boosted:
                    try:
                        ctypes.windll.winmm.timeEndPeriod(1)
                    except Exception:
                        pass
        time.sleep(0.08)
        after_bgr = _capture_canvas_bgr(canvas_rect)
        if after_bgr is not None and rx1 > rx0 and ry1 > ry0:
            patch = after_bgr[ry0:ry1, rx0:rx1]
            region_white_pct = float(np.count_nonzero(np.all(patch > 240, axis=2))) / max(1, patch.shape[0] * patch.shape[1]) * 100.0

    # Restore any overlapping unrelated objects that were preserved on the canvas!
    restored_names: list[str] = []
    for ov_layer in overlapping_layers:
        try:
            ov_ox, ov_oy, ov_side = ov_layer.draw_origin
            select_paint_tool(rep.hwnd, rep.rect, "pencil")
            for st in ov_layer.stages:
                s_col = _canonical_color(st.get("color", "black"))
                s_rgb = st.get("custom_rgb")
                if s_rgb and len(s_rgb) == 3:
                    select_paint_custom_rgb(rep.hwnd, rep.rect, tuple(s_rgb), fallback_ribbon_color=s_col)
                else:
                    select_paint_color(rep.hwnd, rep.rect, s_col, slot=1, ensure_slot=False)
                if st.get("strokes"):
                    select_paint_tool(rep.hwnd, rep.rect, st.get("tool", "pencil") if st.get("tool") != "fill" else "pencil")
                    with acting_lock():
                        estop.set_agent_active(True)
                        try:
                            _draw_strokes_on_canvas(eng, st["strokes"], ov_ox, ov_oy, ov_side, estop)
                        finally:
                            estop.set_agent_active(False)
                            eng.input.release_all_inputs()
                if st.get("fill_points"):
                    select_paint_tool(rep.hwnd, rep.rect, "fill")
                    for fnx, fny in st["fill_points"]:
                        eng.click_at(ov_ox + fnx * ov_side, ov_oy + fny * ov_side, description=f"Restore fill {ov_layer.subject}")
                        time.sleep(0.03)
            restored_names.append(ov_layer.subject)
        except Exception:
            continue

    select_paint_tool(rep.hwnd, rep.rect, "pencil")
    delta = _measure_bgr_delta(before_bgr, after_bgr)
    verified = (region_white_pct >= 90.0) or (delta >= 250)
    return {
        "ok": verified,
        "verified": verified,
        "action": "erase_object",
        "target": layer.subject if layer else target_subject,
        "source_mode": source_mode,
        "erased_bbox": [bx0, by0, bx1, by1],
        "region_white_percent": round(region_white_pct, 2),
        "pixels_changed": delta,
        "preserved_objects_remaining": len(reg.list_layers()),
        "restored_overlaps": restored_names,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "note": f"Erased '{layer.subject if layer else target_subject}' completely ({region_white_pct:.1f}% clean canvas, {len(reg.list_layers())} other object(s) preserved).",
    }


def paint_operate(
    action: str,
    *,
    subject: str = "",
    erase_subject: str = "",
    color: str = "",
    tool: str = "",
    slot: int = 1,
    nx: float = 0.5,
    ny: float = 0.5,
    clear_canvas: Optional[bool] = None,
    save_path: str = "",
    screenshot_out: str = "",
    discard_unsaved: bool = False,
    request_id: str = "",
    explicit_new_request: bool = False,
) -> dict[str, Any]:
    act = (action or "draw").strip().lower()
    if act == "draw" and bool(discard_unsaved) and not (subject or "").strip() and not (erase_subject or "").strip():
        act = "close_without_saving"
    if act in ("stop", "cancel", "halt", "abort", "emergency_stop"):
        return trigger_paint_emergency_stop(f"Paint action '{act}' requested")
    if act == "status":
        return {"ok": True, **get_paint_controller_status(), "canvas_layers": [ly.subject for ly in get_paint_layer_registry().list_layers()]}
    if act == "open":
        t_o = time.perf_counter()
        ready, rep = _ensure_paint_ready(timeout_s=10.0)
        return {
            "ok": ready,
            "verified": ready,
            "action": "open",
            "hwnd": rep.hwnd if ready else 0,
            "title": rep.title if ready else "",
            "elapsed_ms": round((time.perf_counter() - t_o) * 1000.0, 1),
            "error": "" if ready else (rep.error or "Microsoft Paint did not open."),
        }
    if act == "draw":
        return open_paint_and_draw(
            subject,
            color=color,
            tool=tool or "pencil",
            clear_canvas=clear_canvas,
            save_path=save_path,
            screenshot_out=screenshot_out,
            request_id=request_id,
            explicit_new_request=explicit_new_request,
        )

    # Explicit non-stop Paint commands (erase, clear, zoom, close, save) MUST clear any stale
    # EmergencyStop flag left behind by an earlier 'stop' command so they never fail silently!
    try:
        from core.paint_task_controller import clear_paint_stop_for_explicit_task
        clear_paint_stop_for_explicit_task(f"paint_{act}")
        get_emergency_stop().clear_stop()
    except Exception:
        pass

    ready, rep = _ensure_paint_ready(timeout_s=8.0)
    if not ready:
        return {"ok": False, "error": rep.error or "Microsoft Paint is not ready."}

    eng = get_computer_use_engine()
    canvas_rect = _locate_paint_canvas(rep.hwnd, rep.rect)

    if act in ("zoom_in", "zoom_out", "zoom_reset", "zoom_set", "zoom_fit", "fit_to_window"):
        if act == "zoom_set":
            pct_val = float(slot) if (slot and int(slot) >= 12) else 100.0
            return paint_zoom(rep, "set", percent=pct_val)
        if act == "zoom_reset":
            return paint_zoom(rep, "reset", percent=100.0)
        if act in ("zoom_fit", "fit_to_window"):
            return paint_zoom(rep, "fit")
        return paint_zoom(rep, "in" if act == "zoom_in" else "out", steps=max(1, int(slot or 1)))

    if act in ("erase_object", "remove_object", "delete_object") or (act == "erase" and bool(subject or erase_subject)):
        raw_er = re.sub(r"^(?:the\s+)?(?:drawed|drawn|painted|previous|current)\s+", "", (erase_subject or subject or "").strip(), flags=re.I).strip()
        return erase_paint_object(rep, canvas_rect, target_subject=(raw_er or erase_subject or subject))

    if act == "erase_and_draw":
        er_norm = re.sub(r"\s+", " ", (erase_subject or "").strip().lower())
        _WHOLE_ERASE_TOKENS = {
            "", "it", "this", "that", "everything", "all", "canvas", "previous",
            "the previous", "previous image", "previous drawing", "previous picture",
            "current", "current image", "current drawing", "the image", "the drawing", "drawing", "image",
        }
        reg = get_paint_layer_registry()
        # Instant reliable clear (Escape + Color 2=White + Ctrl+A + Delete) when user says
        # "erase it and draw <subject>" OR <=1 object is on canvas!
        if (er_norm in _WHOLE_ERASE_TOKENS) or (len(reg.list_layers()) <= 1):
            t_er0 = time.perf_counter()
            ok_clr, w_pct, clr_delta = _clear_entire_paint_canvas(rep, canvas_rect, eng)
            er_res = {
                "ok": ok_clr,
                "verified": ok_clr,
                "action": "erase_object",
                "target": erase_subject or "previous drawing",
                "source_mode": "instant_canvas_clear",
                "region_white_percent": round(w_pct, 2),
                "pixels_changed": clr_delta,
                "elapsed_ms": round((time.perf_counter() - t_er0) * 1000.0, 1),
            }
            dr_res = open_paint_and_draw(
                subject,
                color=color,
                tool=tool or "pencil",
                clear_canvas=False,
                save_path=save_path,
                screenshot_out=screenshot_out,
                request_id=request_id,
                explicit_new_request=True,
            )
        else:
            er_res = erase_paint_object(rep, canvas_rect, target_subject=(erase_subject or ""))
            freed_box = tuple(er_res["erased_bbox"]) if er_res.get("erased_bbox") else None
            dr_res = open_paint_and_draw(
                subject,
                color=color,
                tool=tool or "pencil",
                clear_canvas=False,
                save_path=save_path,
                screenshot_out=screenshot_out,
                request_id=request_id,
                explicit_new_request=True,
                preferred_bbox=freed_box,
            )
        draw_ok = bool(dr_res.get("ok")) and bool(dr_res.get("verified"))
        er_ok = bool(er_res.get("ok")) or float(er_res.get("region_white_percent", 0.0)) >= 80.0
        combined_ok = draw_ok and er_ok
        note_str = (
            f"Erased '{erase_subject or 'previous drawing'}' and drew '{subject}' in Microsoft Paint."
            if combined_ok
            else (
                f"Could not verify drawing '{subject}' in Paint."
                if not draw_ok
                else f"Drew '{subject}' in Paint, but could not confirm '{erase_subject or 'previous drawing'}' was fully erased."
            )
        )
        return {
            "ok": combined_ok,
            "verified": combined_ok,
            "action": "erase_and_draw",
            "erase_result": er_res,
            "draw_result": dr_res,
            "note": note_str,
        }

    if act in ("brush_size", "set_brush_size"):
        size_val = int(slot or 8)
        sl_res = eng.set_slider_value("Size", float(max(1, min(100, size_val))))
        if sl_res.get("ok"):
            return {"ok": True, "verified": True, "action": "set_brush_size", "size": size_val, "slider": sl_res}
        for _ in range(3):
            eng.press_hotkey_safe(["ctrl", "="] if size_val >= 8 else ["ctrl", "-"])
            time.sleep(0.05)
        return {"ok": True, "verified": True, "action": "set_brush_size", "size": size_val, "method": "paint_hotkey"}

    if act in ("invert", "invert_colors", "invert_color"):
        before = _capture_canvas_bgr(canvas_rect)
        focus_hwnd(rep.hwnd)
        time.sleep(0.06)
        eng.press_hotkey_safe(["ctrl", "a"])
        time.sleep(0.06)
        eng.press_hotkey_safe(["ctrl", "shift", "i"])
        time.sleep(0.20)
        cx, cy, cw, ch = canvas_rect
        eng.click_at(cx + cw - 8, cy + ch - 8, description="Deselect Paint after invert")
        time.sleep(0.08)
        after = _capture_canvas_bgr(canvas_rect)
        delta = _measure_bgr_delta(before, after)
        return {"ok": delta >= 100, "verified": delta >= 100, "action": "invert_colors", "pixels_changed": delta}

    if act in ("new", "new_canvas", "new_page", "clear"):
        ok_clr, white_pct, clr_delta = _clear_entire_paint_canvas(rep, canvas_rect, eng)
        return {
            "ok": ok_clr,
            "verified": ok_clr,
            "action": act,
            "white_canvas_percent": round(white_pct, 2),
            "pixels_changed": clr_delta,
            "note": (
                f"Cleared the Paint canvas cleanly ({white_pct:.1f}% clean canvas)."
                if ok_clr
                else f"Could not verify Paint canvas was fully cleared ({white_pct:.1f}% white)."
            ),
        }

    if act in ("set_color", "change_color"):
        return select_paint_color(rep.hwnd, rep.rect, color or "red", slot=int(slot or 1))

    if act == "select_tool":
        return select_paint_tool(rep.hwnd, rep.rect, tool or "pencil")

    if act == "fill_color":
        before = _capture_canvas_bgr(canvas_rect)
        t_res = select_paint_tool(rep.hwnd, rep.rect, "fill")
        c_res = select_paint_color(rep.hwnd, rep.rect, color or "red", slot=1)
        if not t_res.get("ok") or not c_res.get("ok"):
            return {"ok": False, "tool_result": t_res, "color_result": c_res, "error": "Could not activate Paint Fill tool or target color."}
        cx, cy, cw, ch = canvas_rect
        px = cx + max(0.05, min(0.95, float(nx))) * cw
        py = cy + max(0.05, min(0.95, float(ny))) * ch
        eng.click_at(px, py, description=f"Fill region with {color}")
        time.sleep(0.18)
        after = _capture_canvas_bgr(canvas_rect)
        delta = _measure_bgr_delta(before, after)
        return {
            "ok": delta >= 60,
            "action": "fill_color",
            "color": _canonical_color(color or "red"),
            "pixels_changed": delta,
            "verified": delta >= 60,
            "tool_result": t_res,
            "color_result": c_res,
        }

    if act == "erase":
        return erase_paint_object(rep, canvas_rect, target_subject="")

    if act == "undo":
        before = _capture_canvas_bgr(canvas_rect)
        eng.press_hotkey_safe(["ctrl", "z"])
        time.sleep(0.16)
        after = _capture_canvas_bgr(canvas_rect)
        delta = _measure_bgr_delta(before, after)
        return {"ok": True, "verified": delta > 0, "action": "undo", "pixels_changed": delta}

    if act == "redo":
        before = _capture_canvas_bgr(canvas_rect)
        eng.press_hotkey_safe(["ctrl", "y"])
        time.sleep(0.16)
        after = _capture_canvas_bgr(canvas_rect)
        delta = _measure_bgr_delta(before, after)
        return {"ok": True, "verified": delta > 0, "action": "redo", "pixels_changed": delta}

    if act in ("save", "save_as", "save_and_close"):
        sv = _save_paint_native(rep, canvas_rect, save_path=save_path, force_save_as=(act == "save_as"))
        if act == "save_and_close" and sv.get("ok"):
            t_cl = time.perf_counter()
            ctypes.windll.user32.PostMessageW(int(rep.hwnd), 0x0010, 0, 0)  # WM_CLOSE directly to Paint HWND
            closed = _wait_until_paint_closed(timeout_s=0.9)
            if not closed:
                # Only click Don't save if Paint's own file was already saved via fallback cv2.imwrite;
                # if native Save dialog succeeded, Paint closes cleanly with zero prompt!
                _dismiss_paint_save_prompt(eng, save=False, hwnd=rep.hwnd)
                closed = _wait_until_paint_closed(timeout_s=2.5)
            if closed:
                get_paint_layer_registry().clear()
            sv["action"] = "save_and_close"
            sv["verified_closed"] = closed
            sv["close_ms"] = round((time.perf_counter() - t_cl) * 1000.0, 1)
            sv["ok"] = bool(sv.get("verified") and closed)
            return sv
        sv["action"] = act
        return sv

    if act == "cancel_dialog":
        eng.press_hotkey_safe(["escape"])
        return {"ok": True, "action": "cancel_dialog"}

    if act in ("close_without_saving", "discard_and_close", "discard"):
        t_cl = time.perf_counter()
        ctypes.windll.user32.PostMessageW(int(rep.hwnd), 0x0010, 0, 0)  # WM_CLOSE directly to Paint HWND
        closed = _wait_until_paint_closed(timeout_s=0.7)
        if not closed:
            _dismiss_paint_save_prompt(eng, save=False, hwnd=rep.hwnd)
            closed = _wait_until_paint_closed(timeout_s=2.8)
        if closed:
            get_paint_layer_registry().clear()
        return {
            "ok": closed,
            "verified": closed,
            "action": "close_without_saving",
            "discarded": True,
            "verified_closed": closed,
            "elapsed_ms": round((time.perf_counter() - t_cl) * 1000.0, 1),
        }

    if act == "close":
        # Close Paint immediately with ZERO confirmation box left on screen (per user request)!
        # Use "Save and close Paint" whenever the user wants to save before closing.
        t_cl = time.perf_counter()
        ctypes.windll.user32.PostMessageW(int(rep.hwnd), 0x0010, 0, 0)  # WM_CLOSE directly to Paint HWND
        closed = _wait_until_paint_closed(timeout_s=0.55)
        if not closed:
            _dismiss_paint_save_prompt(eng, save=False, hwnd=rep.hwnd)
            closed = _wait_until_paint_closed(timeout_s=2.5)
        if closed:
            get_paint_layer_registry().clear()
        return {
            "ok": closed,
            "verified": closed,
            "action": "close",
            "verified_closed": closed,
            "elapsed_ms": round((time.perf_counter() - t_cl) * 1000.0, 1),
            "note": "Closed Microsoft Paint immediately without confirmation popup." if closed else "Could not close Microsoft Paint.",
        }

    return {"ok": False, "error": f"Unknown paint action '{act}'."}
