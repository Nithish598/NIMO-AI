"""
core/paint_cursor_plans.py — PHASE 4 Real-Cursor Multi-Stage Vector Drawing Plans for Microsoft Paint.

Constructs anatomically accurate, detailed, recognizable multi-stage drawing plans
executed strictly with the REAL Windows mouse cursor and Microsoft Paint tools
(Pencil/Brush outlines, closed contours for real Paint Fill bucket coloring,
textures, shading strokes, facial details, and crisp vector clock numerals 1..12).

NEVER falls back to an elephant for any other subject!
"""
from __future__ import annotations

import math
from typing import Any, Optional

Stroke = list[tuple[float, float]]  # Normalized (0.0..1.0, 0.0..1.0) inside Paint's centered square drawing zone


def _ellipse(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    start_deg: float = 0.0,
    end_deg: float = 360.0,
    steps: int = 32,
    close: bool = False,
) -> Stroke:
    pts: Stroke = []
    for i in range(steps + 1):
        ang = math.radians(start_deg + (end_deg - start_deg) * (i / steps))
        pts.append((cx + rx * math.cos(ang), cy + ry * math.sin(ang)))
    if close and pts:
        pts.append(pts[0])
    return pts


def _poly(pts: Stroke, close: bool = True) -> Stroke:
    if close and len(pts) >= 2 and pts[0] != pts[-1]:
        return list(pts) + [pts[0]]
    return list(pts)


def _rect(x0: float, y0: float, x1: float, y1: float) -> Stroke:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


# Crisp single-stroke vector digits (normalized in [0..1] x [0..1] glyph box) for real-cursor clock numbers 1..12
_VECTOR_DIGITS: dict[str, list[Stroke]] = {
    "0": [[(0.25, 0.05), (0.75, 0.05), (0.85, 0.25), (0.85, 0.75), (0.75, 0.95), (0.25, 0.95), (0.15, 0.75), (0.15, 0.25), (0.25, 0.05)]],
    "1": [[(0.32, 0.22), (0.52, 0.05), (0.52, 0.95)], [(0.28, 0.95), (0.76, 0.95)]],
    "2": [[(0.18, 0.25), (0.32, 0.06), (0.72, 0.06), (0.84, 0.24), (0.80, 0.44), (0.18, 0.95), (0.86, 0.95)]],
    "3": [[(0.18, 0.14), (0.45, 0.05), (0.76, 0.14), (0.82, 0.32), (0.64, 0.48), (0.42, 0.48)],
          [(0.64, 0.48), (0.84, 0.64), (0.80, 0.86), (0.52, 0.96), (0.18, 0.86)]],
    "4": [[(0.72, 0.95), (0.72, 0.05), (0.16, 0.66), (0.88, 0.66)]],
    "5": [[(0.82, 0.06), (0.22, 0.06), (0.20, 0.45), (0.66, 0.44), (0.84, 0.62), (0.80, 0.86), (0.52, 0.96), (0.18, 0.86)]],
    "6": [[(0.76, 0.12), (0.45, 0.05), (0.20, 0.28), (0.18, 0.74), (0.36, 0.95), (0.72, 0.95), (0.84, 0.72), (0.72, 0.50), (0.22, 0.50)]],
    "7": [[(0.16, 0.06), (0.86, 0.06), (0.40, 0.95)]],
    "8": [[(0.50, 0.48), (0.24, 0.34), (0.24, 0.14), (0.50, 0.05), (0.76, 0.14), (0.76, 0.34), (0.50, 0.48),
           (0.20, 0.66), (0.22, 0.88), (0.50, 0.96), (0.78, 0.88), (0.80, 0.66), (0.50, 0.48)]],
    "9": [[(0.80, 0.48), (0.28, 0.48), (0.18, 0.28), (0.30, 0.06), (0.70, 0.06), (0.82, 0.26), (0.82, 0.76), (0.64, 0.95), (0.26, 0.92)]],
}


def _vector_number_strokes(num_str: str, cx: float, cy: float, h: float = 0.052) -> list[Stroke]:
    w = h * 0.62
    gap = w * 0.28
    total_w = len(num_str) * w + max(0, len(num_str) - 1) * gap
    x0 = cx - total_w / 2.0
    y0 = cy - h / 2.0
    out: list[Stroke] = []
    for idx, ch in enumerate(num_str):
        gx = x0 + idx * (w + gap)
        for glyph_stroke in _VECTOR_DIGITS.get(ch, []):
            out.append([(gx + px * w, y0 + py * h) for px, py in glyph_stroke])
    return out


def build_cursor_drawing_plan(canonical_subject: str, color_override: Optional[str] = None) -> dict[str, Any]:
    """Build a detailed, recognizable multi-stage real-cursor Paint drawing plan for `canonical_subject`.

    Every stage specifies:
      - stage: descriptive stage name
      - tool: 'pencil' | 'brush'
      - color: canonical Paint palette color
      - strokes: list of normalized polylines
      - fill_points: optional list of (nx, ny) interior points for real Paint Fill bucket coloring
    """
    c = (canonical_subject or "").strip().lower()
    col = (color_override or "").strip().lower() or None

    # ── 1. DOG (Distinctive Golden/Brown Canine — Smooth Curved Floppy Ears, Snout, Collar, 4 Filled Paws, Wagging Tail!) ──
    if c == "dog":
        coat = col or "brown"
        outline_col = "black"
        stages = [
            {
                "stage": "dog_body_and_head_outline",
                "tool": "pencil",
                "color": outline_col,
                "strokes": [
                    # Smooth rounded canine torso (closed ellipse-like curve)
                    _ellipse(0.56, 0.56, 0.20, 0.125, 0, 360, 36, close=True),
                    # Smooth canine head dome + protruding muzzle/snout (NOT a trunk!)
                    _poly([
                        (0.24, 0.34), (0.28, 0.28), (0.34, 0.26), (0.40, 0.28), (0.44, 0.34),
                        (0.45, 0.41), (0.43, 0.48), (0.36, 0.51), (0.26, 0.50), (0.17, 0.49),
                        (0.14, 0.45), (0.14, 0.40), (0.18, 0.37), (0.22, 0.36),
                    ]),
                    # Far-side ear + signature hanging floppy dog ear (both closed!)
                    _poly([(0.26, 0.30), (0.23, 0.23), (0.31, 0.26)]),
                    _poly([
                        (0.36, 0.31), (0.43, 0.32), (0.47, 0.40), (0.47, 0.52),
                        (0.42, 0.55), (0.37, 0.52), (0.36, 0.42),
                    ]),
                    # Four distinct canine legs + rounded paws (all closed & attached cleanly to body!)
                    _poly([(0.39, 0.62), (0.38, 0.81), (0.34, 0.84), (0.44, 0.84), (0.45, 0.64)]),
                    _poly([(0.47, 0.65), (0.47, 0.81), (0.44, 0.84), (0.52, 0.84), (0.52, 0.66)]),
                    _poly([(0.61, 0.66), (0.60, 0.81), (0.56, 0.84), (0.66, 0.84), (0.67, 0.65)]),
                    _poly([(0.69, 0.62), (0.70, 0.81), (0.67, 0.84), (0.75, 0.84), (0.75, 0.60)]),
                    # Curled upbeat wagging dog tail
                    _poly([(0.75, 0.52), (0.83, 0.44), (0.87, 0.34), (0.82, 0.33), (0.78, 0.42), (0.74, 0.48)]),
                ],
                "fill_points": [],
            },
            {
                "stage": "dog_coat_fill_coloring",
                "tool": "fill",
                "color": coat,
                "strokes": [],
                "fill_points": [
                    (0.56, 0.56),  # Torso
                    (0.28, 0.38),  # Head
                    (0.27, 0.27),  # Far ear
                    (0.41, 0.43),  # Floppy ear upper
                    (0.44, 0.51),  # Floppy ear lower tip
                    (0.41, 0.74),  # Front leg 1
                    (0.49, 0.74),  # Front leg 2
                    (0.63, 0.74),  # Rear leg 1
                    (0.72, 0.74),  # Rear leg 2
                    (0.81, 0.41),  # Wagging tail
                ],
            },
            {
                "stage": "dog_collar_and_tongue",
                "tool": "pencil",
                "color": "red",
                "strokes": [
                    # Red dog collar around neck
                    _poly([(0.34, 0.49), (0.42, 0.46), (0.43, 0.50), (0.35, 0.53)]),
                    # Cute happy pink/red dog tongue below muzzle
                    _poly([(0.20, 0.49), (0.24, 0.49), (0.24, 0.55), (0.20, 0.55)]),
                ],
                "fill_points": [(0.38, 0.495), (0.22, 0.52)],
            },
            {
                "stage": "dog_face_details_and_fur_texture",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    # Wet black canine nose on tip of muzzle
                    _ellipse(0.16, 0.41, 0.020, 0.016, 0, 360, 16, close=True),
                    # Bright expressive eye + eyebrow
                    _ellipse(0.28, 0.36, 0.017, 0.020, 0, 360, 16, close=True),
                    [(0.25, 0.32), (0.28, 0.31), (0.31, 0.325)],
                    # Friendly canine smile line
                    [(0.16, 0.46), (0.21, 0.48), (0.26, 0.46)],
                    # Paw toe separations
                    [(0.36, 0.84), (0.36, 0.81)], [(0.40, 0.84), (0.40, 0.81)],
                    [(0.60, 0.84), (0.60, 0.81)], [(0.64, 0.84), (0.64, 0.81)],
                    # Subtle chest & back fur texture tufts
                    [(0.38, 0.56), (0.41, 0.58), (0.39, 0.60)],
                    [(0.52, 0.52), (0.56, 0.51), (0.60, 0.52)],
                    [(0.56, 0.60), (0.62, 0.59)],
                ],
                "fill_points": [],
            },
            {
                "stage": "dog_collar_tag_gold",
                "tool": "pencil",
                "color": "yellow",
                "strokes": [_ellipse(0.35, 0.54, 0.016, 0.016, 0, 360, 14, close=True)],
                "fill_points": [(0.35, 0.54)],
            },
        ]
        return {
            "subject": "dog",
            "category": "animal",
            "primary_color": coat,
            "required_features": ["floppy_ears", "canine_snout", "dog_collar", "four_paws", "wagging_tail"],
            "stages": stages,
        }

    # ── 2. ELEPHANT (Domed Body, Huge Fan Ear, S-Curved Trunk, Ivory Tusks, Pillar Legs) ──
    if c == "elephant":
        body_col = col or "gray"
        stages = [
            {
                "stage": "elephant_body_head_trunk_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    # Massive domed torso (closed)
                    _ellipse(0.58, 0.50, 0.22, 0.17, 0, 360, 36, close=True),
                    # Domed head (closed)
                    _ellipse(0.34, 0.42, 0.11, 0.11, 0, 360, 28, close=True),
                    # Huge scalloped fan-shaped elephant ear (closed)
                    _poly([
                        (0.39, 0.32), (0.48, 0.30), (0.53, 0.39), (0.51, 0.52),
                        (0.43, 0.56), (0.38, 0.49), (0.38, 0.38),
                    ]),
                    # Iconic S-curved elephant trunk (closed contour for fill)
                    _poly([
                        (0.24, 0.43), (0.18, 0.51), (0.15, 0.62), (0.16, 0.72),
                        (0.21, 0.76), (0.26, 0.72), (0.24, 0.67), (0.21, 0.69),
                        (0.20, 0.61), (0.24, 0.52), (0.28, 0.48),
                    ]),
                    # Four thick pillar legs (closed)
                    _poly([(0.40, 0.62), (0.40, 0.83), (0.48, 0.83), (0.48, 0.65)]),
                    _poly([(0.50, 0.65), (0.50, 0.82), (0.57, 0.82), (0.57, 0.66)]),
                    _poly([(0.63, 0.65), (0.63, 0.83), (0.71, 0.83), (0.71, 0.64)]),
                    _poly([(0.72, 0.62), (0.72, 0.82), (0.78, 0.82), (0.78, 0.57)]),
                    # Tail + tuft
                    [(0.80, 0.49), (0.86, 0.56), (0.88, 0.65)],
                    [(0.86, 0.65), (0.89, 0.69), (0.91, 0.64)],
                ],
                "fill_points": [],
            },
            {
                "stage": "elephant_fill_coloring",
                "tool": "fill",
                "color": body_col,
                "strokes": [],
                "fill_points": [
                    (0.64, 0.50),  # Body interior (away from ear overlap)
                    (0.31, 0.40),  # Head interior
                    (0.47, 0.42),  # Huge fan ear right lobe
                    (0.41, 0.42),  # Huge fan ear center
                    (0.185, 0.62), # Inside trunk shaft
                    (0.44, 0.75),  # Front leg 1
                    (0.535, 0.75), # Front leg 2
                    (0.67, 0.75),  # Rear leg 1
                    (0.75, 0.75),  # Rear leg 2
                ],
            },
            {
                "stage": "elephant_tusks_eye_and_wrinkles",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    # Curved ivory tusk
                    _poly([(0.27, 0.49), (0.20, 0.55), (0.14, 0.54), (0.22, 0.48)]),
                    # Eye
                    _ellipse(0.30, 0.39, 0.014, 0.016, 0, 360, 14, close=True),
                    # Trunk horizontal crease lines
                    [(0.18, 0.54), (0.22, 0.55)],
                    [(0.16, 0.60), (0.20, 0.61)],
                    [(0.16, 0.66), (0.20, 0.66)],
                    # Toenails on pillar feet
                    [(0.41, 0.83), (0.42, 0.80), (0.44, 0.83)],
                    [(0.64, 0.83), (0.65, 0.80), (0.67, 0.83)],
                ],
                "fill_points": [],
            },
        ]
        return {
            "subject": "elephant",
            "category": "animal",
            "primary_color": body_col,
            "required_features": ["curved_trunk", "ivory_tusk", "large_fan_ear", "pillar_legs"],
            "stages": stages,
        }

    # ── 3. CAT (Pointed Triangular Ears, Whiskers, Almond Eyes, Seated Feline Body, Curved Tail) ──
    if c == "cat":
        coat = col or "orange"
        stages = [
            {
                "stage": "cat_silhouette_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.50, 0.41, 0.15, 0.13, 0, 360, 32, close=True),
                    # Pointed triangular ears
                    _poly([(0.37, 0.34), (0.35, 0.17), (0.46, 0.29)]),
                    _poly([(0.63, 0.34), (0.65, 0.17), (0.54, 0.29)]),
                    # Sleek seated body + paws
                    _ellipse(0.50, 0.68, 0.15, 0.17, 0, 360, 32, close=True),
                    _ellipse(0.43, 0.83, 0.045, 0.025, 0, 360, 16, close=True),
                    _ellipse(0.57, 0.83, 0.045, 0.025, 0, 360, 16, close=True),
                    # Graceful sweeping S-curve tail
                    _poly([(0.64, 0.76), (0.76, 0.74), (0.83, 0.63), (0.81, 0.50), (0.76, 0.52), (0.78, 0.63), (0.72, 0.71), (0.63, 0.72)]),
                ],
                "fill_points": [],
            },
            {
                "stage": "cat_coat_fill",
                "tool": "fill",
                "color": coat,
                "strokes": [],
                "fill_points": [(0.50, 0.41), (0.50, 0.68), (0.39, 0.27), (0.61, 0.27), (0.79, 0.62), (0.42, 0.83), (0.58, 0.83)],
            },
            {
                "stage": "cat_inner_ears_and_nose_pink",
                "tool": "pencil",
                "color": "pink",
                "strokes": [
                    _poly([(0.38, 0.31), (0.37, 0.22), (0.44, 0.29)]),
                    _poly([(0.62, 0.31), (0.63, 0.22), (0.56, 0.29)]),
                    _poly([(0.48, 0.44), (0.52, 0.44), (0.50, 0.47)]),
                ],
                "fill_points": [(0.39, 0.28), (0.61, 0.28), (0.50, 0.45)],
            },
            {
                "stage": "cat_eyes_whiskers_and_stripes",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.43, 0.39, 0.024, 0.026, 0, 360, 16, close=True),
                    [(0.43, 0.37), (0.43, 0.41)],
                    _ellipse(0.57, 0.39, 0.024, 0.026, 0, 360, 16, close=True),
                    [(0.57, 0.37), (0.57, 0.41)],
                    # Cat 'w' mouth
                    [(0.45, 0.49), (0.48, 0.51), (0.50, 0.47), (0.52, 0.51), (0.55, 0.49)],
                    # 6 crisp whiskers
                    [(0.37, 0.43), (0.23, 0.40)], [(0.37, 0.46), (0.22, 0.46)], [(0.37, 0.49), (0.24, 0.52)],
                    [(0.63, 0.43), (0.77, 0.40)], [(0.63, 0.46), (0.78, 0.46)], [(0.63, 0.49), (0.76, 0.52)],
                    # Tabby forehead M-stripes
                    [(0.47, 0.30), (0.47, 0.34)], [(0.50, 0.29), (0.50, 0.34)], [(0.53, 0.30), (0.53, 0.34)],
                ],
                "fill_points": [],
            },
        ]
        return {"subject": "cat", "category": "animal", "primary_color": coat, "required_features": ["pointed_ears", "whiskers", "feline_tail"], "stages": stages}

    # ── 4. LION / TIGER / HORSE / COW / CROCODILE ────────────────────────────
    if c == "lion":
        mane_col = col or "brown"
        mane_pts: Stroke = []
        for i in range(25):
            r = 0.20 if i % 2 == 0 else 0.15
            ang = math.radians(i * 15)
            mane_pts.append((0.36 + r * math.cos(ang), 0.42 + r * math.sin(ang)))
        stages = [
            {
                "stage": "lion_mane_and_body",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _poly(mane_pts),
                    _ellipse(0.36, 0.42, 0.11, 0.11, 0, 360, 26, close=True),
                    _ellipse(0.60, 0.56, 0.19, 0.13, 0, 360, 28, close=True),
                    _poly([(0.44, 0.65), (0.44, 0.83), (0.51, 0.83), (0.51, 0.67)]),
                    _poly([(0.66, 0.65), (0.66, 0.83), (0.73, 0.83), (0.73, 0.64)]),
                    [(0.79, 0.54), (0.87, 0.49), (0.90, 0.42)],
                    _ellipse(0.90, 0.40, 0.03, 0.03, 0, 360, 14, close=True),
                ],
                "fill_points": [],
            },
            {"stage": "lion_mane_fill", "tool": "fill", "color": mane_col, "strokes": [], "fill_points": [(0.22, 0.42), (0.90, 0.40)]},
            {"stage": "lion_body_fill", "tool": "fill", "color": "orange", "strokes": [], "fill_points": [(0.36, 0.42), (0.60, 0.56), (0.47, 0.74), (0.69, 0.74)]},
            {
                "stage": "lion_face_details",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.32, 0.40, 0.015, 0.015, 0, 360, 12, close=True),
                    _ellipse(0.40, 0.40, 0.015, 0.015, 0, 360, 12, close=True),
                    _poly([(0.34, 0.44), (0.38, 0.44), (0.36, 0.47)]),
                    [(0.32, 0.49), (0.36, 0.47), (0.40, 0.49)],
                ],
                "fill_points": [],
            },
        ]
        return {"subject": "lion", "category": "animal", "primary_color": "orange", "required_features": ["fluffy_mane", "tufted_tail"], "stages": stages}

    if c == "tiger":
        coat = col or "orange"
        stages = [
            {
                "stage": "tiger_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.56, 0.54, 0.20, 0.13, 0, 360, 30, close=True),
                    _ellipse(0.31, 0.42, 0.11, 0.10, 0, 360, 26, close=True),
                    _poly([(0.24, 0.34), (0.22, 0.25), (0.30, 0.32)]),
                    _poly([(0.38, 0.34), (0.40, 0.25), (0.32, 0.32)]),
                    _poly([(0.40, 0.63), (0.39, 0.83), (0.46, 0.83), (0.47, 0.65)]),
                    _poly([(0.65, 0.64), (0.64, 0.83), (0.71, 0.83), (0.72, 0.63)]),
                    [(0.76, 0.52), (0.85, 0.47), (0.89, 0.55)],
                ],
                "fill_points": [],
            },
            {"stage": "tiger_fill", "tool": "fill", "color": coat, "strokes": [], "fill_points": [(0.56, 0.54), (0.31, 0.42), (0.43, 0.73), (0.68, 0.73)]},
            {
                "stage": "tiger_stripes_and_face",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    [(0.48, 0.42), (0.46, 0.52)], [(0.54, 0.41), (0.53, 0.53)],
                    [(0.60, 0.42), (0.59, 0.54)], [(0.66, 0.44), (0.65, 0.53)],
                    [(0.27, 0.40), (0.28, 0.40)], [(0.35, 0.40), (0.36, 0.40)],
                    _ellipse(0.28, 0.40, 0.014, 0.014, 0, 360, 12, close=True),
                    _ellipse(0.35, 0.40, 0.014, 0.014, 0, 360, 12, close=True),
                    [(0.23, 0.45), (0.16, 0.44)], [(0.23, 0.47), (0.16, 0.48)],
                    [(0.39, 0.45), (0.46, 0.44)], [(0.39, 0.47), (0.46, 0.48)],
                ],
                "fill_points": [],
            },
        ]
        return {"subject": "tiger", "category": "animal", "primary_color": coat, "required_features": ["tiger_stripes", "feline_head"], "stages": stages}

    if c == "horse":
        coat = col or "brown"
        stages = [
            {
                "stage": "horse_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.56, 0.55, 0.19, 0.12, 0, 360, 30, close=True),
                    # Arched neck & long equine muzzle
                    _poly([(0.38, 0.52), (0.31, 0.34), (0.22, 0.36), (0.16, 0.43), (0.20, 0.47), (0.30, 0.43), (0.36, 0.58)]),
                    _poly([(0.30, 0.34), (0.28, 0.25), (0.34, 0.32)]),
                    # Slender equine legs + hooves
                    _poly([(0.41, 0.64), (0.40, 0.85), (0.45, 0.85), (0.46, 0.65)]),
                    _poly([(0.48, 0.65), (0.48, 0.85), (0.52, 0.85), (0.53, 0.66)]),
                    _poly([(0.65, 0.65), (0.65, 0.85), (0.69, 0.85), (0.70, 0.64)]),
                    _poly([(0.71, 0.62), (0.72, 0.85), (0.76, 0.85), (0.75, 0.59)]),
                    # Flowing mane & tail
                    [(0.34, 0.32), (0.39, 0.38), (0.42, 0.44), (0.44, 0.47)],
                    [(0.75, 0.51), (0.83, 0.57), (0.86, 0.72)],
                    [(0.76, 0.53), (0.81, 0.61), (0.82, 0.73)],
                ],
                "fill_points": [],
            },
            {"stage": "horse_fill", "tool": "fill", "color": coat, "strokes": [], "fill_points": [(0.56, 0.55), (0.31, 0.41), (0.43, 0.75), (0.67, 0.75)]},
            {"stage": "horse_details", "tool": "pencil", "color": "black", "strokes": [_ellipse(0.26, 0.37, 0.013, 0.013, 0, 360, 12, close=True)], "fill_points": []},
        ]
        return {"subject": "horse", "category": "animal", "primary_color": coat, "required_features": ["equine_neck", "mane", "slender_legs"], "stages": stages}

    if c == "cow":
        stages = [
            {
                "stage": "cow_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.56, 0.54, 0.20, 0.14, 0, 360, 30, close=True),
                    _ellipse(0.29, 0.44, 0.10, 0.09, 0, 360, 24, close=True),
                    # Curved horns
                    [(0.26, 0.36), (0.22, 0.27), (0.28, 0.34)],
                    [(0.32, 0.36), (0.36, 0.27), (0.34, 0.35)],
                    # Broad muzzle + legs + spots
                    _ellipse(0.21, 0.49, 0.055, 0.04, 0, 360, 18, close=True),
                    _poly([(0.41, 0.65), (0.41, 0.84), (0.46, 0.84), (0.46, 0.66)]),
                    _poly([(0.66, 0.65), (0.66, 0.84), (0.71, 0.84), (0.71, 0.64)]),
                    _ellipse(0.52, 0.50, 0.055, 0.045, 0, 360, 16, close=True),
                    _ellipse(0.65, 0.56, 0.05, 0.04, 0, 360, 16, close=True),
                    [(0.76, 0.52), (0.83, 0.62), (0.82, 0.70)],
                ],
                "fill_points": [],
            },
            {"stage": "cow_spots_fill", "tool": "fill", "color": col or "black", "strokes": [], "fill_points": [(0.52, 0.50), (0.65, 0.56)]},
            {"stage": "cow_muzzle_pink", "tool": "fill", "color": "pink", "strokes": [], "fill_points": [(0.21, 0.49)]},
        ]
        return {"subject": "cow", "category": "animal", "primary_color": col or "white", "required_features": ["horns", "cow_spots", "broad_muzzle"], "stages": stages}

    if c == "crocodile":
        body_col = col or "green"
        stages = [
            {
                "stage": "crocodile_body_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _poly([
                        (0.10, 0.50), (0.20, 0.47), (0.30, 0.46), (0.35, 0.41), (0.40, 0.43),
                        (0.52, 0.42), (0.66, 0.44), (0.80, 0.48), (0.93, 0.52),
                        (0.80, 0.58), (0.64, 0.60), (0.46, 0.60), (0.32, 0.58), (0.12, 0.57), (0.10, 0.53),
                    ]),
                    _poly([(0.38, 0.59), (0.35, 0.71), (0.43, 0.72), (0.45, 0.60)]),
                    _poly([(0.62, 0.59), (0.60, 0.71), (0.69, 0.72), (0.70, 0.59)]),
                ],
                "fill_points": [],
            },
            {"stage": "crocodile_fill", "tool": "fill", "color": body_col, "strokes": [], "fill_points": [(0.52, 0.51), (0.40, 0.66), (0.65, 0.66)]},
            {
                "stage": "crocodile_teeth_scutes_eye",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    [(0.11, 0.53), (0.28, 0.53)],
                    [(0.14, 0.53), (0.155, 0.56), (0.175, 0.53), (0.195, 0.56), (0.215, 0.53), (0.24, 0.56), (0.26, 0.53)],
                    [(0.42, 0.42), (0.45, 0.38), (0.48, 0.42), (0.52, 0.38), (0.56, 0.42), (0.60, 0.39), (0.64, 0.44), (0.69, 0.41), (0.74, 0.46)],
                    _ellipse(0.35, 0.45, 0.018, 0.018, 0, 360, 14, close=True),
                    [(0.35, 0.435), (0.35, 0.465)],
                ],
                "fill_points": [],
            },
        ]
        return {"subject": "crocodile", "category": "animal", "primary_color": body_col, "required_features": ["toothed_snout", "dorsal_scutes", "long_tail"], "stages": stages}

    # ── 5. HOUSE (Pitched Roof, Chimney, Walls, Door, Mullioned Windows, Path & Sun) ──
    if c == "house":
        roof_col = col or "red"
        stages = [
            {
                "stage": "house_structure",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _rect(0.28, 0.46, 0.72, 0.82),                           # Main wall
                    _poly([(0.22, 0.46), (0.50, 0.20), (0.78, 0.46)]),       # Pitched roof
                    _poly([(0.61, 0.30), (0.61, 0.18), (0.68, 0.18), (0.68, 0.36)]),  # Chimney
                    _rect(0.45, 0.60, 0.55, 0.82),                           # Front door
                    _rect(0.33, 0.53, 0.42, 0.64),                           # Left window
                    _rect(0.58, 0.53, 0.67, 0.64),                           # Right window
                    # Window mullions + doorknob
                    [(0.375, 0.53), (0.375, 0.64)], [(0.33, 0.585), (0.42, 0.585)],
                    [(0.625, 0.53), (0.625, 0.64)], [(0.58, 0.585), (0.67, 0.585)],
                    _ellipse(0.53, 0.72, 0.01, 0.01, 0, 360, 10, close=True),
                    # Ground & garden path
                    [(0.10, 0.82), (0.90, 0.82)],
                    [(0.45, 0.82), (0.40, 0.92)], [(0.55, 0.82), (0.60, 0.92)],
                ],
                "fill_points": [],
            },
            {"stage": "house_roof_fill", "tool": "fill", "color": roof_col, "strokes": [], "fill_points": [(0.50, 0.34)]},
            {"stage": "house_chimney_fill", "tool": "fill", "color": "gray", "strokes": [], "fill_points": [(0.645, 0.24)]},
            {"stage": "house_wall_fill", "tool": "fill", "color": "yellow", "strokes": [], "fill_points": [(0.31, 0.74)]},
            {"stage": "house_door_fill", "tool": "fill", "color": "brown", "strokes": [], "fill_points": [(0.50, 0.72)]},
            {"stage": "house_windows_fill", "tool": "fill", "color": "turquoise", "strokes": [], "fill_points": [
                (0.35, 0.555), (0.395, 0.555), (0.35, 0.615), (0.395, 0.615),
                (0.60, 0.555), (0.645, 0.555), (0.60, 0.615), (0.645, 0.615),
            ]},
        ]
        return {"subject": "house", "category": "building", "primary_color": roof_col, "required_features": ["pitched_roof", "door", "windows", "chimney"], "stages": stages}

    # ── 6. FLOWER (Symmetrical 8-Petal Blossom, Shaded Center, Curved Stem & Veined Leaves) ──
    if c == "flower":
        petal_col = col or "pink"
        petals: list[Stroke] = []
        petal_fills: list[tuple[float, float]] = []
        for i in range(8):
            ang = math.radians(i * 45)
            px = 0.50 + 0.145 * math.cos(ang)
            py = 0.38 + 0.145 * math.sin(ang)
            petals.append(_ellipse(px, py, 0.056, 0.056, 0, 360, 22, close=True))
            petal_fills.append((0.50 + 0.155 * math.cos(ang), 0.38 + 0.155 * math.sin(ang)))
        stages = [
            {
                "stage": "flower_stem_and_leaves",
                "tool": "pencil",
                "color": "green",
                "strokes": [
                    [(0.50, 0.52), (0.49, 0.68), (0.50, 0.88)],
                    [(0.51, 0.52), (0.50, 0.68), (0.51, 0.88)],
                    _poly([(0.50, 0.70), (0.62, 0.62), (0.68, 0.66), (0.60, 0.74)]),
                    _poly([(0.49, 0.75), (0.37, 0.68), (0.32, 0.72), (0.40, 0.79)]),
                ],
                "fill_points": [(0.60, 0.68), (0.40, 0.73)],
            },
            {"stage": "flower_petals_outline", "tool": "pencil", "color": "black", "strokes": petals, "fill_points": []},
            {"stage": "flower_petals_fill", "tool": "fill", "color": petal_col, "strokes": [], "fill_points": petal_fills},
            {
                "stage": "flower_center_disc",
                "tool": "pencil",
                "color": "black",
                "strokes": [_ellipse(0.50, 0.38, 0.082, 0.082, 0, 360, 26, close=True)],
                "fill_points": [],
            },
            {"stage": "flower_center_fill", "tool": "fill", "color": "yellow", "strokes": [], "fill_points": [(0.50, 0.38)]},
        ]
        return {"subject": "flower", "category": "plant", "primary_color": petal_col, "required_features": ["symmetrical_petals", "center_disc", "stem_and_leaves"], "stages": stages}

    # ── 7. CLOCK (Complete Analog Wall Clock — ALL 12 NUMBERS 1..12 IN EXACT ORDER + HANDS!) ──
    if c in ("clock", "watch"):
        bezel_col = col or "indigo"
        num_strokes: list[Stroke] = []
        tick_strokes: list[Stroke] = []
        for h_num in range(1, 13):
            ang = math.radians(-90 + h_num * 30)
            # Crisp radial hour tick near rim
            tx0, ty0 = 0.50 + 0.315 * math.cos(ang), 0.50 + 0.315 * math.sin(ang)
            tx1, ty1 = 0.50 + 0.345 * math.cos(ang), 0.50 + 0.345 * math.sin(ang)
            tick_strokes.append([(tx0, ty0), (tx1, ty1)])
            # Exact clockwise numeral position inside rim
            nx = 0.50 + 0.255 * math.cos(ang)
            ny = 0.50 + 0.255 * math.sin(ang)
            num_strokes.extend(_vector_number_strokes(str(h_num), nx, ny, h=0.056))
        stages = [
            {
                "stage": "clock_bezel_and_dial",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.50, 0.50, 0.39, 0.39, 0, 360, 48, close=True),
                    _ellipse(0.50, 0.50, 0.355, 0.355, 0, 360, 44, close=True),
                    *tick_strokes,
                ],
                "fill_points": [],
            },
            {"stage": "clock_bezel_color", "tool": "fill", "color": bezel_col, "strokes": [], "fill_points": [(0.50, 0.125)]},
            {
                "stage": "clock_12_numbers_in_order",
                "tool": "pencil",
                "color": "black",
                "strokes": num_strokes,
                "fill_points": [],
            },
            {
                "stage": "clock_hour_and_minute_hands",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    # Short thick hour hand pointing to 10 o'clock (-150 deg)
                    [(0.50, 0.50), (0.37, 0.425)],
                    [(0.50, 0.506), (0.37, 0.431)],
                    # Long crisp minute hand pointing to 2 o'clock (-30 deg)
                    [(0.50, 0.50), (0.69, 0.39)],
                    [(0.50, 0.504), (0.69, 0.394)],
                ],
                "fill_points": [],
            },
            {
                "stage": "clock_second_hand_and_center_pin",
                "tool": "pencil",
                "color": "red",
                "strokes": [
                    [(0.50, 0.50), (0.50, 0.72)],
                    _ellipse(0.50, 0.50, 0.018, 0.018, 0, 360, 14, close=True),
                ],
                "fill_points": [(0.50, 0.50)],
            },
        ]
        if c == "watch":
            stages[0]["strokes"].extend([
                _rect(0.41, 0.04, 0.59, 0.14),
                _rect(0.41, 0.86, 0.59, 0.96),
            ])
        return {
            "subject": c,
            "category": "timepiece",
            "primary_color": bezel_col,
            "required_features": ["circular_dial", "numbers_1_to_12_in_order", "hour_hand", "minute_hand", "center_pin"],
            "stages": stages,
        }

    # ── 8. TREE / PLANT / APPLE / MANGO / ORANGE / CAR / BIRD / BUTTERFLY / HUMAN / LANDSCAPE / STAR ──
    if c == "tree":
        leaf_col = col or "green"
        stages = [
            {
                "stage": "tree_trunk",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _poly([(0.44, 0.86), (0.46, 0.52), (0.54, 0.52), (0.56, 0.86)]),
                    _ellipse(0.50, 0.36, 0.19, 0.16, 0, 360, 32, close=True),
                    _ellipse(0.36, 0.44, 0.13, 0.11, 0, 360, 24, close=True),
                    _ellipse(0.64, 0.44, 0.13, 0.11, 0, 360, 24, close=True),
                ],
                "fill_points": [],
            },
            {"stage": "tree_trunk_fill", "tool": "fill", "color": "brown", "strokes": [], "fill_points": [(0.50, 0.72)]},
            {"stage": "tree_canopy_fill", "tool": "fill", "color": leaf_col, "strokes": [], "fill_points": [(0.50, 0.35), (0.33, 0.44), (0.67, 0.44)]},
        ]
        return {"subject": "tree", "category": "plant", "primary_color": leaf_col, "required_features": ["trunk", "leafy_canopy"], "stages": stages}

    if c == "plant":
        leaf_col = col or "green"
        stages = [
            {
                "stage": "potted_plant_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _poly([(0.34, 0.58), (0.66, 0.58), (0.61, 0.86), (0.39, 0.86)]),
                    _rect(0.31, 0.53, 0.69, 0.59),
                    _poly([(0.50, 0.53), (0.45, 0.28), (0.50, 0.18), (0.55, 0.28)]),
                    _poly([(0.48, 0.53), (0.30, 0.36), (0.28, 0.26), (0.42, 0.36)]),
                    _poly([(0.52, 0.53), (0.70, 0.36), (0.72, 0.26), (0.58, 0.36)]),
                ],
                "fill_points": [],
            },
            {"stage": "pot_fill", "tool": "fill", "color": "orange", "strokes": [], "fill_points": [(0.50, 0.72), (0.50, 0.56)]},
            {"stage": "leaves_fill", "tool": "fill", "color": leaf_col, "strokes": [], "fill_points": [(0.50, 0.32), (0.35, 0.35), (0.65, 0.35)]},
        ]
        return {"subject": "plant", "category": "plant", "primary_color": leaf_col, "required_features": ["pot", "leaves"], "stages": stages}

    if c in ("apple", "mango", "orange"):
        fruit_col = col or ("red" if c == "apple" else ("yellow" if c == "mango" else "orange"))
        body_stroke = (
            _poly([(0.50, 0.36), (0.64, 0.34), (0.72, 0.50), (0.68, 0.72), (0.56, 0.80), (0.50, 0.76), (0.44, 0.80), (0.32, 0.72), (0.28, 0.50), (0.36, 0.34)])
            if c == "apple"
            else (_poly([(0.46, 0.26), (0.64, 0.32), (0.72, 0.52), (0.66, 0.74), (0.48, 0.84), (0.34, 0.76), (0.30, 0.54), (0.34, 0.36)]) if c == "mango"
                  else _ellipse(0.50, 0.56, 0.22, 0.22, 0, 360, 34, close=True))
        )
        stages = [
            {
                "stage": f"{c}_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    body_stroke,
                    [(0.50, 0.36), (0.52, 0.22)],
                    _poly([(0.52, 0.28), (0.66, 0.20), (0.68, 0.30), (0.54, 0.32)]),
                ],
                "fill_points": [],
            },
            {"stage": f"{c}_fill", "tool": "fill", "color": fruit_col, "strokes": [], "fill_points": [(0.50, 0.56)]},
            {"stage": f"{c}_leaf_fill", "tool": "fill", "color": "green", "strokes": [], "fill_points": [(0.60, 0.27)]},
        ]
        return {"subject": c, "category": "fruit", "primary_color": fruit_col, "required_features": [f"{c}_silhouette", "stem", "leaf"], "stages": stages}

    if c == "car":
        car_col = col or "red"
        stages = [
            {
                "stage": "car_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _poly([(0.16, 0.66), (0.18, 0.52), (0.32, 0.48), (0.42, 0.34), (0.66, 0.34), (0.76, 0.48), (0.86, 0.52), (0.86, 0.66)]),
                    _poly([(0.36, 0.48), (0.44, 0.37), (0.64, 0.37), (0.72, 0.48)]),
                    [(0.54, 0.37), (0.54, 0.48)],
                    _ellipse(0.32, 0.68, 0.075, 0.075, 0, 360, 22, close=True),
                    _ellipse(0.32, 0.68, 0.035, 0.035, 0, 360, 14, close=True),
                    _ellipse(0.70, 0.68, 0.075, 0.075, 0, 360, 22, close=True),
                    _ellipse(0.70, 0.68, 0.035, 0.035, 0, 360, 14, close=True),
                ],
                "fill_points": [],
            },
            {"stage": "car_body_fill", "tool": "fill", "color": car_col, "strokes": [], "fill_points": [(0.50, 0.57)]},
            {"stage": "car_windows_fill", "tool": "fill", "color": "turquoise", "strokes": [], "fill_points": [(0.45, 0.43), (0.62, 0.43)]},
        ]
        return {"subject": "car", "category": "vehicle", "primary_color": car_col, "required_features": ["car_body", "windows", "wheels"], "stages": stages}

    if c == "bird":
        bcol = col or "turquoise"
        stages = [
            {
                "stage": "bird_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.52, 0.54, 0.17, 0.12, 0, 360, 30, close=True),
                    _ellipse(0.35, 0.40, 0.085, 0.085, 0, 360, 22, close=True),
                    _poly([(0.27, 0.39), (0.17, 0.42), (0.28, 0.44)]),
                    _poly([(0.68, 0.52), (0.85, 0.46), (0.82, 0.58), (0.67, 0.58)]),
                    _poly([(0.44, 0.52), (0.58, 0.44), (0.62, 0.56), (0.46, 0.58)]),
                    [(0.48, 0.66), (0.46, 0.78)], [(0.56, 0.66), (0.58, 0.78)],
                    [(0.34, 0.78), (0.72, 0.78)],
                ],
                "fill_points": [],
            },
            {"stage": "bird_fill", "tool": "fill", "color": bcol, "strokes": [], "fill_points": [(0.52, 0.60), (0.35, 0.40)]},
            {"stage": "bird_beak_fill", "tool": "fill", "color": "orange", "strokes": [], "fill_points": [(0.23, 0.42)]},
            {"stage": "bird_eye", "tool": "pencil", "color": "black", "strokes": [_ellipse(0.33, 0.38, 0.013, 0.013, 0, 360, 10, close=True)], "fill_points": []},
        ]
        return {"subject": "bird", "category": "bird", "primary_color": bcol, "required_features": ["beak", "wing", "tail_feathers"], "stages": stages}

    if c == "butterfly":
        wcol = col or "purple"
        stages = [
            {
                "stage": "butterfly_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.50, 0.52, 0.032, 0.20, 0, 360, 22, close=True),
                    _ellipse(0.32, 0.40, 0.16, 0.14, 0, 360, 28, close=True),
                    _ellipse(0.68, 0.40, 0.16, 0.14, 0, 360, 28, close=True),
                    _ellipse(0.35, 0.62, 0.12, 0.11, 0, 360, 24, close=True),
                    _ellipse(0.65, 0.62, 0.12, 0.11, 0, 360, 24, close=True),
                    [(0.49, 0.32), (0.43, 0.20), (0.40, 0.22)],
                    [(0.51, 0.32), (0.57, 0.20), (0.60, 0.22)],
                ],
                "fill_points": [],
            },
            {"stage": "butterfly_wings_fill", "tool": "fill", "color": wcol, "strokes": [], "fill_points": [(0.28, 0.40), (0.72, 0.40), (0.33, 0.62), (0.67, 0.62)]},
        ]
        return {"subject": "butterfly", "category": "insect", "primary_color": wcol, "required_features": ["symmetrical_wings", "antennae", "body"], "stages": stages}

    if c in ("human", "face"):
        stages = [
            {
                "stage": "human_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.50, 0.36, 0.14, 0.16, 0, 360, 30, close=True),
                    _ellipse(0.44, 0.34, 0.018, 0.018, 0, 360, 12, close=True),
                    _ellipse(0.56, 0.34, 0.018, 0.018, 0, 360, 12, close=True),
                    [(0.50, 0.36), (0.49, 0.41), (0.52, 0.41)],
                    _ellipse(0.50, 0.41, 0.06, 0.045, 20, 160, 16),
                    # Hair arc + neck + shoulders
                    _ellipse(0.50, 0.33, 0.15, 0.14, 185, 355, 22),
                    [(0.46, 0.52), (0.46, 0.58)], [(0.54, 0.52), (0.54, 0.58)],
                    _poly([(0.30, 0.84), (0.33, 0.62), (0.46, 0.58), (0.54, 0.58), (0.67, 0.62), (0.70, 0.84)]),
                ],
                "fill_points": [],
            },
            {"stage": "human_shirt_fill", "tool": "fill", "color": col or "indigo", "strokes": [], "fill_points": [(0.50, 0.72)]},
        ]
        return {"subject": c, "category": "human", "primary_color": col or "indigo", "required_features": ["head", "eyes", "smile", "shoulders"], "stages": stages}

    if c == "landscape":
        stages = [
            {
                "stage": "landscape_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    [(0.10, 0.68), (0.90, 0.68)],
                    _poly([(0.12, 0.68), (0.34, 0.30), (0.56, 0.68)]),
                    _poly([(0.44, 0.68), (0.68, 0.24), (0.88, 0.68)]),
                    _ellipse(0.24, 0.22, 0.07, 0.07, 0, 360, 22, close=True),
                ],
                "fill_points": [],
            },
            {"stage": "sun_fill", "tool": "fill", "color": "yellow", "strokes": [], "fill_points": [(0.24, 0.22)]},
            {"stage": "mountain_fill", "tool": "fill", "color": col or "green", "strokes": [], "fill_points": [(0.34, 0.52), (0.68, 0.48)]},
        ]
        return {"subject": "landscape", "category": "scenery", "primary_color": col or "green", "required_features": ["mountains", "sun", "horizon"], "stages": stages}

    if c == "star":
        pts: Stroke = []
        for i in range(11):
            r = 0.30 if i % 2 == 0 else 0.13
            ang = math.radians(-90 + i * 36)
            pts.append((0.50 + r * math.cos(ang), 0.50 + r * math.sin(ang)))
        scol = col or "yellow"
        return {
            "subject": "star",
            "category": "shape",
            "primary_color": scol,
            "required_features": ["five_pointed_star"],
            "stages": [
                {"stage": "star_outline", "tool": "pencil", "color": "black", "strokes": [_poly(pts)], "fill_points": []},
                {"stage": "star_fill", "tool": "fill", "color": scol, "strokes": [], "fill_points": [(0.50, 0.50)]},
            ],
        }

    # Dynamic arbitrary subject: structured geometric emblem/diagram — NEVER an elephant!
    scol = col or "indigo"
    return {
        "subject": c or "custom",
        "category": "custom",
        "primary_color": scol,
        "required_features": ["custom_outline"],
        "stages": [
            {
                "stage": "custom_outline",
                "tool": "pencil",
                "color": "black",
                "strokes": [
                    _ellipse(0.50, 0.50, 0.26, 0.26, 0, 360, 36, close=True),
                    _rect(0.36, 0.36, 0.64, 0.64),
                ],
                "fill_points": [],
            },
            {"stage": "custom_fill", "tool": "fill", "color": scol, "strokes": [], "fill_points": [(0.50, 0.50)]},
        ],
    }
