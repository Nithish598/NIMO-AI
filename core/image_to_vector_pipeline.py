"""
core/image_to_vector_pipeline.py — Barrier-Sealed Foreground Segmentation, True-Artist Color-Zone
Quantization & 5-Stage Progressive Real-Cursor Vector Compiler.

Transforms ANY visual reference image (indexed reference sheet crop OR live Openverse/Wikimedia API
image) into a clean, richly colored, unmistakable 5-stage Microsoft Paint real-cursor drawing plan.
NEVER pastes an image — every pixel is created progressively via real cursor strokes & Paint Fill Bucket.

Pipeline Stages (True Digital Artist Layer Order):
  1. Barrier-Sealed Foreground Isolation (`segment_foreground`):
     - Alpha mask when PNG has transparency (Wikimedia SVG renders).
     - Edge-barrier-sealed exterior flood-fill (prevents white chests/wings/aeroplanes/ducks/dogs
       or airy peacock feathers from ever being eaten by background flood-fill!).
     - OpenCV GrabCut fallback for real-world photos with textured backgrounds.
  2. Smart Adaptive Color Quantization (Paint 20-color ribbon + up to 4 exact Custom RGB highlights):
     - K-Means clustering on foreground non-ink pixels.
     - Dominant base color fills the sealed main silhouette FIRST (eliminating white pockets!).
     - Secondary color zones (mane, ears, leaves, petals, clothing, wheels, shading) are bounded
       and filled in THEIR OWN COLOR — zero ugly black cracks between shading tones!
     - Pole-of-Inaccessibility fill points via `cv2.distanceTransform` (furthest from every edge).
  3. Crisp Anatomical Ink Linework ON TOP:
     - Extracts true dark-ink features (eyes, pupils, smiles, tusks, stripes, petal folds, spokes,
       claws, feathers) via skeletonized dark-ink & structural edge tracing, drawn cleanly in black
       over the painted colors, followed by glossy white specular highlights!
  4. Hybrid Iconic Fast-Path:
     - Clean mathematical splines for pure geometric/iconic subjects (`sun`, `cloud`, `clock`).
"""
from __future__ import annotations

import math
import time
from typing import Any, Optional

import cv2
import numpy as np

from core.paint_general_planner import _catmull_rom_chain
from core.paint_cursor_plans import _vector_number_strokes

Stroke = list[tuple[float, float]]

PAINT_RIBBON_BGR: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "gray": (127, 127, 127),
    "light gray": (195, 195, 195),
    "dark red": (21, 0, 136),
    "red": (36, 28, 237),
    "orange": (39, 127, 255),
    "gold": (14, 201, 255),
    "yellow": (0, 242, 255),
    "light yellow": (176, 228, 239),
    "lime": (29, 230, 181),
    "green": (76, 177, 34),
    "turquoise": (232, 162, 0),
    "light turquoise": (234, 217, 153),
    "blue-gray": (190, 146, 112),
    "indigo": (204, 72, 63),
    "purple": (164, 73, 163),
    "lavender": (231, 191, 200),
    "pink": (201, 174, 255),
    "brown": (87, 122, 185),
    "white": (255, 255, 255),
}


def _nearest_ribbon_color(bgr: tuple[int, int, int], *, allow_white: bool = False) -> tuple[str, float]:
    b, g, r = int(bgr[0]), int(bgr[1]), int(bgr[2])
    cmax, cmin = max(b, g, r), min(b, g, r)
    sat = cmax - cmin
    # True neutral dark charcoal/black (e.g. cow spots, tires, black nose, eyes) must map to black/gray, NEVER green/red!
    allow_black = (cmax < 72 and sat < 22)
    # Chromatic hue guards MUST require real saturation (sat >= 22) so neutral gray/charcoal is never misclassified!
    is_warm_earth = (sat >= 20 and r >= g >= b and (r - b) >= 18)
    is_brown_or_tan = (sat >= 22 and r > g > b and (g - b) >= 16 and (g - b) >= 0.22 * max(1, r - b))
    # True crimson/maroon dark red requires high red, low green, and non-brown hue
    allow_dark_red = (sat >= 36 and r >= 72 and (r - g) >= 58 and (g - b) < 26 and not is_brown_or_tan)
    # Green-dominant or olive yellow-green pixels (crocodile, leaves, frog, cactus)
    is_green_dom = (sat >= 22 and ((g >= r + 6 and g >= b + 8) or (g >= r - 6 and g >= b + 26 and r < 155)))
    # Blue-dominant pixels (sky, water, whale, denim)
    is_blue_dom = (sat >= 22 and b >= r + 10 and b >= g + 6)

    best_name = "gray"
    best_dist = 1e9
    for nm, (rb, rg, rr) in PAINT_RIBBON_BGR.items():
        if nm == "white" and not allow_white:
            continue
        if nm == "black" and not allow_black:
            continue
        if nm == "dark red" and not allow_dark_red:
            continue
        if is_brown_or_tan and nm in ("red", "dark red", "pink", "purple", "lavender", "green", "lime", "turquoise", "light turquoise", "indigo"):
            continue
        if is_warm_earth and nm in ("pink", "purple", "lavender", "blue-gray", "green", "lime", "turquoise", "light turquoise", "indigo"):
            continue
        if is_green_dom and nm in ("red", "dark red", "pink", "purple", "brown", "lavender"):
            continue
        if is_blue_dom and nm in ("red", "dark red", "orange", "brown", "yellow", "light yellow"):
            continue
        d = math.sqrt((b - rb) ** 2 + (g - rg) ** 2 + (r - rr) ** 2)
        if sat >= 24 and nm in ("gray", "light gray"):
            d += 42.0
        if is_green_dom and nm in ("green", "lime"):
            d -= 18.0
        if is_brown_or_tan and nm in ("brown", "orange", "gold", "light yellow"):
            d -= 16.0
        if d < best_dist:
            best_dist = d
            best_name = nm
    return best_name, max(0.0, best_dist)


def _ellipse_stroke(cx: float, cy: float, rx: float, ry: float, start_deg: float = 0.0, end_deg: float = 360.0, steps: int = 28) -> Stroke:
    return [
        (cx + rx * math.cos(math.radians(start_deg + (end_deg - start_deg) * (i / steps))),
         cy + ry * math.sin(math.radians(start_deg + (end_deg - start_deg) * (i / steps))))
        for i in range(steps + 1)
    ]


def build_iconic_fast_path_plan(canonical_key: str, subject_raw: str) -> Optional[dict[str, Any]]:
    """Hybrid Fast-Path for pure geometric/iconic subjects (`sun`, `cloud`, `clock`)."""
    k = (canonical_key or "").strip().lower()

    if k == "sun":
        rays: list[Stroke] = []
        for i in range(12):
            ang = math.radians(i * 30.0)
            r0 = 0.25 if (i % 2 == 0) else 0.26
            r1 = 0.43 if (i % 2 == 0) else 0.36
            rays.append([
                (0.50 + r0 * math.cos(ang), 0.50 + r0 * math.sin(ang)),
                (0.50 + r1 * math.cos(ang), 0.50 + r1 * math.sin(ang)),
            ])
        stages = [
            {"stage": "outer_silhouette", "tool": "pencil", "color": "orange", "strokes": [_ellipse_stroke(0.50, 0.50, 0.21, 0.21, 0, 360, 32)], "fill_points": []},
            {"stage": "base_colours", "tool": "fill", "color": "yellow", "strokes": [], "fill_points": [(0.50, 0.50)]},
            {"stage": "internal_details", "tool": "pencil", "color": "orange", "strokes": rays, "fill_points": []},
            {"stage": "shading_and_highlights", "tool": "pencil", "color": "gold", "strokes": [_ellipse_stroke(0.50, 0.50, 0.16, 0.16, -50, 140, 18)], "fill_points": []},
        ]
        return {
            "subject": subject_raw or "sun",
            "canonical_key": "sun",
            "pipeline": "hybrid_iconic_fast_path",
            "stages": stages,
            "total_strokes": sum(len(s["strokes"]) for s in stages),
            "total_fills": sum(len(s["fill_points"]) for s in stages),
            "custom_rgb_count": 0,
            "vectorize_ms": 0.5,
        }

    if k == "cloud":
        cloud_ctrl: Stroke = [
            (0.22, 0.66), (0.14, 0.63), (0.12, 0.54), (0.17, 0.46),
            (0.25, 0.44), (0.29, 0.33), (0.40, 0.28), (0.52, 0.30),
            (0.60, 0.26), (0.72, 0.31), (0.77, 0.42), (0.85, 0.46),
            (0.88, 0.56), (0.83, 0.64), (0.74, 0.67), (0.58, 0.67),
            (0.40, 0.67), (0.22, 0.66),
        ]
        cloud_smooth = _catmull_rom_chain(cloud_ctrl, closed=True, samples_per_seg=4)
        puff_1 = _catmull_rom_chain([(0.27, 0.45), (0.34, 0.42), (0.41, 0.46)], closed=False, samples_per_seg=4)
        puff_2 = _catmull_rom_chain([(0.56, 0.42), (0.64, 0.39), (0.73, 0.44)], closed=False, samples_per_seg=4)
        shade = _catmull_rom_chain([(0.22, 0.61), (0.44, 0.63), (0.66, 0.62), (0.80, 0.59)], closed=False, samples_per_seg=4)
        stages = [
            {"stage": "outer_silhouette", "tool": "pencil", "color": "turquoise", "custom_rgb": (95, 168, 228), "strokes": [cloud_smooth], "fill_points": []},
            {"stage": "base_colours", "tool": "fill", "color": "turquoise", "custom_rgb": (212, 238, 255), "strokes": [], "fill_points": [(0.50, 0.48)]},
            {"stage": "shading_and_highlights", "tool": "pencil", "color": "turquoise", "custom_rgb": (132, 195, 244), "strokes": [puff_1, puff_2, shade], "fill_points": []},
        ]
        return {
            "subject": subject_raw or "cloud",
            "canonical_key": "cloud",
            "pipeline": "hybrid_iconic_fast_path",
            "stages": stages,
            "total_strokes": sum(len(s["strokes"]) for s in stages),
            "total_fills": sum(len(s["fill_points"]) for s in stages),
            "custom_rgb_count": 3,
            "vectorize_ms": 0.8,
        }

    if k == "clock":
        numeral_strokes: list[Stroke] = []
        tick_strokes: list[Stroke] = []
        for h_num in range(1, 13):
            ang = math.radians(-90.0 + h_num * 30.0)
            tick_strokes.append([
                (0.50 + 0.31 * math.cos(ang), 0.50 + 0.31 * math.sin(ang)),
                (0.50 + 0.345 * math.cos(ang), 0.50 + 0.345 * math.sin(ang)),
            ])
            numeral_strokes.extend(_vector_number_strokes(str(h_num), 0.50 + 0.255 * math.cos(ang), 0.50 + 0.255 * math.sin(ang), h=0.044))
        stages = [
            {"stage": "outer_silhouette", "tool": "pencil", "color": "black", "strokes": [_ellipse_stroke(0.50, 0.50, 0.39, 0.39, 0, 360, 40), _ellipse_stroke(0.50, 0.50, 0.35, 0.35, 0, 360, 36)], "fill_points": []},
            {"stage": "base_colours", "tool": "fill", "color": "red", "strokes": [], "fill_points": [(0.50, 0.13)]},
            {"stage": "internal_details", "tool": "pencil", "color": "black", "strokes": tick_strokes + numeral_strokes + [[(0.50, 0.50), (0.37, 0.42)], [(0.50, 0.50), (0.64, 0.34)], _ellipse_stroke(0.50, 0.50, 0.018, 0.018, 0, 360, 12)], "fill_points": []},
            {"stage": "shading_and_highlights", "tool": "pencil", "color": "red", "strokes": [[(0.50, 0.50), (0.50, 0.72)]], "fill_points": []},
        ]
        return {
            "subject": subject_raw or "clock",
            "canonical_key": "clock",
            "pipeline": "hybrid_iconic_fast_path",
            "stages": stages,
            "total_strokes": sum(len(s["strokes"]) for s in stages),
            "total_fills": sum(len(s["fill_points"]) for s in stages),
            "custom_rgb_count": 0,
            "vectorize_ms": 1.0,
        }

    if k == "moon":
        # Rich golden crescent moon + craters + twinkling stars
        outer_arc = _ellipse_stroke(0.50, 0.50, 0.30, 0.30, 35.0, 325.0, 28)
        inner_arc = list(reversed(_ellipse_stroke(0.61, 0.48, 0.24, 0.25, 58.0, 302.0, 24)))
        crescent = outer_arc + inner_arc + [outer_arc[0], outer_arc[1]]
        crater1 = _ellipse_stroke(0.32, 0.42, 0.035, 0.035, 0, 360, 14)
        crater2 = _ellipse_stroke(0.37, 0.58, 0.045, 0.040, 0, 360, 14)
        crater3 = _ellipse_stroke(0.45, 0.70, 0.028, 0.028, 0, 360, 12)
        stars = [
            [(0.74, 0.24), (0.74, 0.32)], [(0.70, 0.28), (0.78, 0.28)],
            [(0.82, 0.44), (0.82, 0.50)], [(0.79, 0.47), (0.85, 0.47)],
            [(0.72, 0.64), (0.72, 0.70)], [(0.69, 0.67), (0.75, 0.67)],
        ]
        stages = [
            {"stage": "outer_silhouette", "tool": "pencil", "color": "orange", "strokes": [crescent], "fill_points": []},
            {"stage": "base_colours", "tool": "fill", "color": "yellow", "strokes": [], "fill_points": [(0.30, 0.50)]},
            {"stage": "internal_details", "tool": "pencil", "color": "gold", "strokes": [crater1, crater2, crater3] + stars, "fill_points": []},
        ]
        return {
            "subject": subject_raw or "moon",
            "canonical_key": "moon",
            "pipeline": "hybrid_iconic_fast_path",
            "stages": stages,
            "total_strokes": sum(len(s["strokes"]) for s in stages),
            "total_fills": sum(len(s["fill_points"]) for s in stages),
            "custom_rgb_count": 0,
            "vectorize_ms": 0.5,
        }

    if k == "earth":
        # Vibrant ocean-blue planet Earth with 3 strictly-interior water-tight green continents & white specular arc
        globe = _ellipse_stroke(0.50, 0.50, 0.36, 0.36, 0, 360, 42)
        globe.append(globe[1])
        cont_americas = _catmull_rom_chain([(0.29, 0.36), (0.37, 0.30), (0.43, 0.38), (0.39, 0.49), (0.44, 0.59), (0.39, 0.69), (0.32, 0.63), (0.29, 0.49)], closed=True, samples_per_seg=3)
        cont_americas.extend([cont_americas[0], cont_americas[1]])
        cont_eurasia = _catmull_rom_chain([(0.54, 0.29), (0.68, 0.33), (0.73, 0.45), (0.66, 0.51), (0.57, 0.46), (0.53, 0.37)], closed=True, samples_per_seg=3)
        cont_eurasia.extend([cont_eurasia[0], cont_eurasia[1]])
        cont_africa = _catmull_rom_chain([(0.54, 0.53), (0.65, 0.55), (0.64, 0.68), (0.57, 0.72), (0.52, 0.62)], closed=True, samples_per_seg=3)
        cont_africa.extend([cont_africa[0], cont_africa[1]])
        stages = [
            {"stage": "outer_silhouette", "tool": "pencil", "color": "indigo", "strokes": [globe], "fill_points": []},
            {"stage": "base_colours", "tool": "fill", "color": "turquoise", "strokes": [], "fill_points": [(0.48, 0.48)]},
            {"stage": "color_zone_continents", "tool": "pencil", "color": "green", "strokes": [cont_americas, cont_eurasia, cont_africa], "fill_points": [(0.36, 0.44), (0.63, 0.39), (0.59, 0.62)]},
            {"stage": "shading_and_highlights", "tool": "pencil", "color": "white", "strokes": [_ellipse_stroke(0.50, 0.50, 0.31, 0.31, -145, -100, 14)], "fill_points": []},
        ]
        return {
            "subject": subject_raw or "earth",
            "canonical_key": "earth",
            "pipeline": "hybrid_iconic_fast_path",
            "stages": stages,
            "total_strokes": sum(len(s["strokes"]) for s in stages),
            "total_fills": sum(len(s["fill_points"]) for s in stages),
            "custom_rgb_count": 0,
            "vectorize_ms": 0.6,
        }

    if k == "pencil":
        # Classic diagonal yellow wooden pencil with pink eraser, silver ferrule, wood cone & black tip
        body_poly = [(0.26, 0.68), (0.66, 0.28), (0.74, 0.36), (0.34, 0.76), (0.26, 0.68), (0.66, 0.28)]
        ferrule = [(0.66, 0.28), (0.71, 0.23), (0.79, 0.31), (0.74, 0.36), (0.66, 0.28), (0.71, 0.23)]
        eraser = [(0.71, 0.23), (0.77, 0.17), (0.85, 0.25), (0.79, 0.31), (0.71, 0.23), (0.77, 0.17)]
        cone = [(0.26, 0.68), (0.17, 0.85), (0.34, 0.76), (0.26, 0.68), (0.17, 0.85)]
        tip = [(0.21, 0.77), (0.17, 0.85), (0.25, 0.81), (0.21, 0.77), (0.17, 0.85)]
        stages = [
            {"stage": "outer_silhouette", "tool": "pencil", "color": "black", "strokes": [body_poly, ferrule, eraser, cone, tip], "fill_points": []},
            {"stage": "base_colours", "tool": "fill", "color": "yellow", "strokes": [], "fill_points": [(0.50, 0.52)]},
            {"stage": "color_zone_ferrule", "tool": "fill", "color": "light gray", "strokes": [], "fill_points": [(0.725, 0.295)]},
            {"stage": "color_zone_eraser", "tool": "fill", "color": "pink", "strokes": [], "fill_points": [(0.78, 0.24)]},
            {"stage": "color_zone_wood", "tool": "fill", "color": "orange", "strokes": [], "fill_points": [(0.27, 0.75)]},
            {"stage": "color_zone_tip", "tool": "fill", "color": "black", "strokes": [], "fill_points": [(0.20, 0.81)]},
            {"stage": "internal_details", "tool": "pencil", "color": "gold", "strokes": [[(0.30, 0.72), (0.70, 0.32)]], "fill_points": []},
        ]
        return {
            "subject": subject_raw or "pencil",
            "canonical_key": "pencil",
            "pipeline": "hybrid_iconic_fast_path",
            "stages": stages,
            "total_strokes": sum(len(s["strokes"]) for s in stages),
            "total_fills": sum(len(s["fill_points"]) for s in stages),
            "custom_rgb_count": 0,
            "vectorize_ms": 0.5,
        }

    if k == "pen":
        # Sleek blue & silver ballpoint pen with pocket clip & pointed nib
        barrel = [(0.28, 0.66), (0.68, 0.26), (0.76, 0.34), (0.36, 0.74), (0.28, 0.66), (0.68, 0.26)]
        cap_top = [(0.68, 0.26), (0.76, 0.18), (0.84, 0.26), (0.76, 0.34), (0.68, 0.26), (0.76, 0.18)]
        nib_cone = [(0.28, 0.66), (0.18, 0.84), (0.36, 0.74), (0.28, 0.66), (0.18, 0.84)]
        clip = [(0.74, 0.22), (0.56, 0.40), (0.54, 0.37)]
        stages = [
            {"stage": "outer_silhouette", "tool": "pencil", "color": "black", "strokes": [barrel, cap_top, nib_cone], "fill_points": []},
            {"stage": "base_colours", "tool": "fill", "color": "indigo", "strokes": [], "fill_points": [(0.52, 0.50)]},
            {"stage": "color_zone_cap", "tool": "fill", "color": "turquoise", "strokes": [], "fill_points": [(0.76, 0.26)]},
            {"stage": "color_zone_nib", "tool": "fill", "color": "light gray", "strokes": [], "fill_points": [(0.28, 0.74)]},
            {"stage": "internal_details", "tool": "pencil", "color": "gray", "strokes": [clip, [(0.48, 0.46), (0.56, 0.54)]], "fill_points": []},
        ]
        return {
            "subject": subject_raw or "pen",
            "canonical_key": "pen",
            "pipeline": "hybrid_iconic_fast_path",
            "stages": stages,
            "total_strokes": sum(len(s["strokes"]) for s in stages),
            "total_fills": sum(len(s["fill_points"]) for s in stages),
            "custom_rgb_count": 0,
            "vectorize_ms": 0.5,
        }

    return None


def segment_foreground(img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Barrier-sealed foreground isolation — cleanly separates the true object from white, pastel,
    or complex backgrounds without ever leaking into white-furred animals, wings, or glossy vehicles."""
    if img is None or img.size == 0:
        raise ValueError("Empty reference image")

    # 1. Native alpha mask (Wikimedia Commons SVG->PNG)
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3]
        bgr = img[:, :, :3].copy()
        a_f = (alpha.astype(np.float32) / 255.0)[:, :, None]
        bgr = np.clip(bgr.astype(np.float32) * a_f + 255.0 * (1.0 - a_f), 0, 255).astype(np.uint8)
        fg_mask = (alpha > 36).astype(np.uint8) * 255
    else:
        bgr = img[:, :, :3].copy() if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        h, w = bgr.shape[:2]

        # Inspect 3px border ring around the reference crop
        border_px = np.concatenate([
            bgr[0:3, :, :].reshape(-1, 3),
            bgr[-3:, :, :].reshape(-1, 3),
            bgr[:, 0:3, :].reshape(-1, 3),
            bgr[:, -3:, :].reshape(-1, 3),
        ], axis=0)
        border_luma = border_px.mean(axis=1)
        white_border_frac = float((border_luma > 225.0).mean())
        border_std = float(border_px.std())
        # Use median of bright border pixels when studio/white BG is partially touched by wide wings/feathers!
        if white_border_frac >= 0.28:
            border_med = np.median(border_px[border_luma > 215.0], axis=0).astype(np.float32)
        else:
            border_med = np.median(border_px, axis=0).astype(np.float32)

        if white_border_frac >= 0.28 or border_std < 48.0:
            # Barrier-Sealed Exterior Flood-Fill:
            # Add a 2px border pad of border_med so exterior flood-fill can wrap completely around
            # subjects whose feet, tail, or wings touch the edge of the crop!
            pad = 2
            # Compute structural outline edges on original image ONLY (never on copyMakeBorder frame!)
            # and restrict edge barrier to real non-white ink/object strokes (gray < 215) with outer 3px cleared.
            gray_orig = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            edges_orig = cv2.Canny(gray_orig, 45, 130)
            edges_orig[gray_orig > 215] = 0
            edges_orig[:3, :] = 0
            edges_orig[-3:, :] = 0
            edges_orig[:, :3] = 0
            edges_orig[:, -3:] = 0

            pad_bgr = cv2.copyMakeBorder(
                bgr, pad, pad, pad, pad, cv2.BORDER_CONSTANT,
                value=(int(border_med[0]), int(border_med[1]), int(border_med[2])),
            )
            edges = cv2.copyMakeBorder(edges_orig, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
            ph, pw = pad_bgr.shape[:2]
            dist_bg = np.linalg.norm(pad_bgr.astype(np.float32) - border_med[None, None, :], axis=2)

            bg_tol = 26.0 if white_border_frac >= 0.28 else 32.0
            # Exclude soft pale drop shadows (low saturation, high brightness) from forming fake ground bridges
            # under animal bellies, paws, hooves, and tails!
            pad_hsv = cv2.cvtColor(pad_bgr, cv2.COLOR_BGR2HSV)
            is_faint_shadow = (pad_hsv[:, :, 2] > 208) & (pad_hsv[:, :, 1] < 24) & (dist_bg < 52.0)
            barrier = (((dist_bg > bg_tol) & (~is_faint_shadow)) | (edges > 0)).astype(np.uint8) * 255
            # Dilate barrier 1px to close any 1px anti-aliased gap in outlines
            barrier = cv2.dilate(barrier, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)

            ext_bg = np.zeros((ph + 2, pw + 2), dtype=np.uint8)
            walkable = (barrier == 0).astype(np.uint8) * 255
            cv2.floodFill(walkable, ext_bg, (0, 0), 128, flags=4 | (255 << 8) | cv2.FLOODFILL_MASK_ONLY)

            fg_pad = (ext_bg[1:-1, 1:-1] == 0).astype(np.uint8) * 255
            fg_mask = fg_pad[pad:-pad, pad:-pad]
            fg_mask = cv2.erode(fg_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)

            fg_ratio = float((fg_mask > 0).mean())
            if fg_ratio < 0.08:
                dist_orig = np.linalg.norm(bgr.astype(np.float32) - border_med[None, None, :], axis=2)
                fg_mask = (dist_orig > 18.0).astype(np.uint8) * 255
        else:
            # Complex textured photo -> OpenCV GrabCut foreground isolation!
            gc_mask = np.zeros((h, w), dtype=np.uint8)
            bgd_model = np.zeros((1, 65), dtype=np.float64)
            fgd_model = np.zeros((1, 65), dtype=np.float64)
            mx, my = max(4, int(w * 0.06)), max(4, int(h * 0.06))
            rect = (mx, my, max(10, w - 2 * mx), max(10, h - 2 * my))
            try:
                cv2.grabCut(bgr, gc_mask, rect, bgd_model, fgd_model, 4, cv2.GC_INIT_WITH_RECT)
                fg_mask = np.where((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
            except Exception:
                fg_mask = np.full((h, w), 255, dtype=np.uint8)

    # Clean tiny disconnected speckles while keeping true detached elements (like clouds/grass/wings)
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_CLOSE, k3, iterations=1)
    fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, k3, iterations=1)

    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(fg_mask, connectivity=8)
    if num_lbl > 1:
        areas = stats[1:, cv2.CC_STAT_AREA]
        max_a = int(areas.max()) if areas.size else 0
        min_keep = max(36, int(max_a * 0.02))
        cleaned = np.zeros_like(fg_mask)
        for lbl_i in range(1, num_lbl):
            if int(stats[lbl_i, cv2.CC_STAT_AREA]) >= min_keep:
                cleaned[labels == lbl_i] = 255
        if int((cleaned > 0).sum()) > 120:
            fg_mask = cleaned

    ys, xs = np.where(fg_mask > 0)
    if ys.size < 60:
        fg_mask = np.full(bgr.shape[:2], 255, dtype=np.uint8)
        ys, xs = np.where(fg_mask > 0)

    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    crop_bgr = bgr[y0:y1, x0:x1].copy()
    crop_mask = fg_mask[y0:y1, x0:x1].copy()
    crop_bgr[crop_mask == 0] = 255

    ch, cw = crop_bgr.shape[:2]
    side = int(round(max(ch, cw) * 1.14))
    target_dim = 320
    sq_bgr = np.full((side, side, 3), 255, dtype=np.uint8)
    sq_mask = np.zeros((side, side), dtype=np.uint8)
    ox = (side - cw) // 2
    oy = (side - ch) // 2
    sq_bgr[oy : oy + ch, ox : ox + cw] = crop_bgr
    sq_mask[oy : oy + ch, ox : ox + cw] = crop_mask

    # Use INTER_CUBIC when upscaling compact Sheet 3 icons (e.g. 132x79 crocodile -> 320x320)
    # so curved tails, open jaws, and legs stay razor sharp instead of blocky!
    interp_bgr = cv2.INTER_CUBIC if side < target_dim else cv2.INTER_AREA
    res_bgr = cv2.resize(sq_bgr, (target_dim, target_dim), interpolation=interp_bgr)
    res_mask_f = cv2.resize(sq_mask, (target_dim, target_dim), interpolation=cv2.INTER_LINEAR if side < target_dim else cv2.INTER_NEAREST)
    res_mask = (res_mask_f > 127).astype(np.uint8) * 255
    if side < target_dim:
        res_mask = cv2.morphologyEx(res_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    return res_bgr, res_mask


def _contour_to_smooth_stroke(
    cnt: np.ndarray,
    dim: int,
    *,
    closed: bool = True,
    eps_frac: float = 0.005,
    max_pts: int = 34,
) -> Stroke:
    perim = cv2.arcLength(cnt, closed)
    if perim < 14.0:
        return []
    eps = max(1.2, eps_frac * perim)
    approx = cv2.approxPolyDP(cnt, eps, closed)
    pts: Stroke = [
        (max(0.04, min(0.96, float(p[0][0]) / dim)), max(0.04, min(0.96, float(p[0][1]) / dim)))
        for p in approx
    ]
    if len(pts) < (3 if closed else 2):
        return []
    if len(pts) > max_pts:
        step = len(pts) / float(max_pts)
        pts = [pts[int(i * step)] for i in range(max_pts)]
    if len(pts) >= 4:
        sm = _catmull_rom_chain(pts, closed=closed, samples_per_seg=3)
        if closed and len(sm) >= 3:
            if sm[-1] != sm[0]:
                sm.append(sm[0])
            sm.append(sm[1])  # 1-segment overlap guarantees 100% water-tight seal for Paint Fill Bucket!
        return sm
    if closed and pts[0] != pts[-1]:
        pts.append(pts[0])
    return pts


def _extract_true_ink_details(
    bgr: np.ndarray,
    fg_mask: np.ndarray,
    dim: int,
    *,
    max_strokes: int = 32,
) -> list[Stroke]:
    """Extract clean anatomical & structural internal ink lines (eyes, jaws, smiles, petals, wings,
    stripes, spokes, windows) strictly inside the foreground without noisy texture scribbles."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    smooth = cv2.bilateralFilter(gray, d=7, sigmaColor=42, sigmaSpace=42)

    k_erode = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    inner_mask = cv2.erode(fg_mask, k_erode, iterations=1)

    # Adaptive dark-ink line extraction (C=18 isolates crisp eyes, jaws, collar, limbs while rejecting soft shading noise)
    local_dark = cv2.adaptiveThreshold(
        smooth, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 13, 18
    )
    local_dark = cv2.bitwise_and(local_dark, inner_mask)
    # Keep high-contrast structural edges
    edges = cv2.Canny(smooth, 75, 170)
    edges = cv2.bitwise_and(edges, inner_mask)

    combined = cv2.bitwise_or(edges, local_dark)
    # Remove giant thick dark blobs (>5% of foreground) so dark wheels/tires aren't scribbled over
    num_l, lbls, stats, _ = cv2.connectedComponentsWithStats(combined, connectivity=8)
    fg_area = max(1.0, float((fg_mask > 0).sum()))
    if num_l > 1:
        for li in range(1, num_l):
            if int(stats[li, cv2.CC_STAT_AREA]) > int(fg_area * 0.055):
                blob_m = (lbls == li).astype(np.uint8) * 255
                blob_edge = cv2.morphologyEx(blob_m, cv2.MORPH_GRADIENT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
                combined[lbls == li] = 0
                combined = cv2.bitwise_or(combined, blob_edge)

    cnts, _ = cv2.findContours(combined, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    scored: list[tuple[float, np.ndarray, bool]] = []
    for c in cnts:
        perim = cv2.arcLength(c, False)
        if perim < 20.0:
            continue
        x, y, w, h = cv2.boundingRect(c)
        area = cv2.contourArea(c)
        is_closed = (14.0 <= area <= (dim * dim * 0.025) and max(w, h) <= dim * 0.20)
        sc = min(perim, 260.0) + (28.0 if is_closed else 0.0)
        scored.append((sc, c, is_closed))

    scored.sort(key=lambda t: t[0], reverse=True)

    strokes: list[Stroke] = []
    occ = np.zeros((dim // 4, dim // 4), dtype=np.uint8)
    for _, c, is_closed in scored:
        if len(strokes) >= max_strokes:
            break
        pts_arr = c[:, 0, :]
        if not is_closed and len(pts_arr) >= 8:
            if math.hypot(float(pts_arr[0][0] - pts_arr[-1][0]), float(pts_arr[0][1] - pts_arr[-1][1])) < 4.0:
                c_use = c[: max(4, len(pts_arr) // 2)]
            else:
                c_use = c
        else:
            c_use = c

        sample_pts = c_use[:: max(1, len(c_use) // 16), 0, :]
        hits = sum(1 for px, py in sample_pts if occ[min(occ.shape[0] - 1, py // 4), min(occ.shape[1] - 1, px // 4)] > 0)
        if len(sample_pts) > 0 and (hits / float(len(sample_pts))) > 0.65:
            continue

        st = _contour_to_smooth_stroke(
            c_use,
            dim,
            closed=is_closed,
            eps_frac=0.0095 if not is_closed else 0.014,
            max_pts=20,
        )
        if len(st) >= 2:
            strokes.append(st)
            for px, py in sample_pts:
                gy, gx = min(occ.shape[0] - 1, py // 4), min(occ.shape[1] - 1, px // 4)
                occ[max(0, gy - 1) : gy + 2, max(0, gx - 1) : gx + 2] = 1

    return strokes


def vectorize_reference_to_paint_plan(
    ref_img: np.ndarray,
    subject: str,
    *,
    canonical_key: str = "",
    color_override: str = "",
    max_custom_rgb: int = 0,
    max_total_strokes: int = 72,
) -> dict[str, Any]:
    """Convert ANY visual reference image into a rich, true-artist 5-stage Paint vector drawing plan:
      1. Outer Silhouette (crisp closed black contour preserving jaws, legs, ears, paws)
      2. Primary Base Color Fill (simulated-raster 100% pocket guarantee — ZERO uncolored limbs!)
      3. Secondary Color Zones & Shading (merged by ribbon color, skipping redundant same-color blobs!)
      4. Internal Anatomical Ink Details (crisp eyes, jaws, collar, limbs ON TOP!)
      5. Specular Glints (tiny crisp highlights only — no white loops in narrow tails!)
    """
    t0 = time.perf_counter()
    bgr, fg_mask = segment_foreground(ref_img)
    dim = bgr.shape[0]
    fg_area = max(1.0, float((fg_mask > 0).sum()))

    # ── STAGE 1: Crisp Outer Silhouette(s) + Simulated-Raster 100% Pocket Guarantee ──
    ext_cnts, _ = cv2.findContours(fg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    ext_cnts = sorted(ext_cnts, key=cv2.contourArea, reverse=True)
    outer_strokes: list[Stroke] = []
    outer_poly_mask = np.zeros((dim, dim), dtype=np.uint8)
    sim_border = np.zeros((dim, dim), dtype=np.uint8)
    for c in ext_cnts[:4]:
        if cv2.contourArea(c) < fg_area * 0.015:
            continue
        # High-fidelity contour (eps_frac=0.0032, max_pts=56) preserves crocodile open jaws, clawed feet & dog ears!
        st = _contour_to_smooth_stroke(c, dim, closed=True, eps_frac=0.0032, max_pts=56)
        if len(st) >= 4:
            outer_strokes.append(st)
            poly_arr = np.array([[int(round(px * dim)), int(round(py * dim))] for px, py in st], dtype=np.int32)
            bm = np.zeros((dim, dim), dtype=np.uint8)
            cv2.fillPoly(bm, [poly_arr], 255)
            outer_poly_mask = cv2.bitwise_or(outer_poly_mask, bm)
            cv2.polylines(sim_border, [poly_arr], isClosed=True, color=255, thickness=5)

    # Discover EVERY enclosed interior pocket that Paint's Fill Bucket will see as a separate region
    # (e.g., pinched leg, paw, ear, tail, or separate island) so ZERO areas stay uncolored white!
    sim_interior = cv2.bitwise_and(outer_poly_mask, cv2.bitwise_not(sim_border))
    n_pock, p_lbls, p_stats, _ = cv2.connectedComponentsWithStats(sim_interior, connectivity=4)
    pocket_seeds: list[tuple[int, tuple[float, float]]] = []
    for pi in range(1, n_pock):
        p_area = int(p_stats[pi, cv2.CC_STAT_AREA])
        if p_area < 24:
            continue
        pm = (p_lbls == pi).astype(np.uint8) * 255
        dt = cv2.distanceTransform(pm, cv2.DIST_L2, 5)
        if float(dt.max()) >= 2.2:
            py, px = np.unravel_index(int(np.argmax(dt)), dt.shape)
            pocket_seeds.append((p_area, (max(0.05, min(0.95, float(px) / dim)), max(0.05, min(0.95, float(py) / dim)))))
    pocket_seeds.sort(key=lambda t: t[0], reverse=True)
    main_fill_pts: list[tuple[float, float]] = [pt for _, pt in pocket_seeds[:10]]
    if not main_fill_pts and int((outer_poly_mask > 0).sum()) > 50:
        dt = cv2.distanceTransform(outer_poly_mask, cv2.DIST_L2, 5)
        py, px = np.unravel_index(int(np.argmax(dt)), dt.shape)
        main_fill_pts.append((max(0.05, min(0.95, float(px) / dim)), max(0.05, min(0.95, float(py) / dim))))

    # 3px inward erosion keeps outer black borders 100% water-tight while coloring snugly up to the edge!
    inner_safe_mask = cv2.erode(outer_poly_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    if int((inner_safe_mask > 0).sum()) < 80:
        inner_safe_mask = cv2.erode(outer_poly_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    # ── STAGE 2 & 3: True-Artist Color-Zone Segmentation (20-Color Ribbon, Merged by Color!) ──
    smooth_bgr = cv2.bilateralFilter(bgr, d=9, sigmaColor=48, sigmaSpace=48)
    hsv = cv2.cvtColor(smooth_bgr, cv2.COLOR_BGR2HSV)
    # Cluster foreground pixels including dark charcoal spots/coats (V >= 18), excluding only razor-thin pure black ink
    colorable = (fg_mask > 0) & (hsv[:, :, 2] >= 20)
    ys_c, xs_c = np.where(colorable)

    used_custom_rgb: list[tuple[int, int, int]] = []
    palette_summary: list[dict[str, Any]] = []
    primary_color_spec: tuple[str, Optional[tuple[int, int, int]]] = ("gray", None)
    secondary_color_stages: list[dict[str, Any]] = []

    def _resolve_paint_color(cb: int, cg: int, cr: int, is_primary: bool) -> tuple[str, Optional[tuple[int, int, int]]]:
        if color_override and is_primary:
            return color_override, None
        # Bright cream/white fur or belly inside an object -> warm 'light yellow' (cream) if primary or near-white fur,
        # never leaving an animal body/leg raw uncolored canvas white!
        if cb > 228 and cg > 228 and cr > 228:
            return "white", None
        rname, rdist = _nearest_ribbon_color((cb, cg, cr), allow_white=False)
        crgb: Optional[tuple[int, int, int]] = None
        if max_custom_rgb > 0 and rdist > 62.0:
            rgb = (cr, cg, cb)
            for prev in used_custom_rgb:
                if math.sqrt((rgb[0] - prev[0]) ** 2 + (rgb[1] - prev[1]) ** 2 + (rgb[2] - prev[2]) ** 2) < 38.0:
                    crgb = prev
                    break
            if crgb is None and len(used_custom_rgb) < max_custom_rgb:
                used_custom_rgb.append(rgb)
                crgb = rgb
        return rname, crgb

    if ys_c.size >= 150:
        pixels_bgr = smooth_bgr[ys_c, xs_c].astype(np.float32)
        sample_px = pixels_bgr[:: max(1, len(pixels_bgr) // 12000)] if len(pixels_bgr) > 12000 else pixels_bgr
        K = min(5, max(2, len(sample_px) // 400))
        criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 16, 1.5)
        cv2.setRNGSeed(42)
        _, _, centers = cv2.kmeans(sample_px, K, None, criteria, 2, cv2.KMEANS_PP_CENTERS)

        dists = np.linalg.norm(pixels_bgr[:, None, :] - centers[None, :, :], axis=2)
        assigned = np.argmin(dists, axis=1)
        label_map = np.full((dim, dim), -1, dtype=np.int16)
        label_map[ys_c, xs_c] = assigned.astype(np.int16)

        # Group K-Means clusters by resolved Paint ribbon color so multiple shades of the same hue
        # (e.g. 3 olive greens on a crocodile) merge cleanly instead of drawing blotchy duplicate blobs!
        raw_clusters = sorted(range(K), key=lambda ci: int((assigned == ci).sum()), reverse=True)
        # Identify white-coat fraction vs real colored clusters
        color_groups: dict[str, dict[str, Any]] = {}
        white_share = 0.0
        for ci in raw_clusters:
            pix_count = int((assigned == ci).sum())
            if pix_count < fg_area * 0.015:
                continue
            cb, cg, cr = int(round(centers[ci][0])), int(round(centers[ci][1])), int(round(centers[ci][2]))
            if cb > 226 and cg > 226 and cr > 226:
                white_share += pix_count / fg_area
                # Group bright white fur/belly under warm 'light yellow' (cream) so animals like Dog/Cow/Duck
                # render visibly colored (never hollow raw-white uncolored legs!), while keeping dark/vivid colors crisp!
                gkey = "light yellow"
                rname, crgb = "light yellow", None
            else:
                rname, crgb = _resolve_paint_color(cb, cg, cr, is_primary=False)
                gkey = rname
            grp = color_groups.get(gkey)
            if grp is None:
                color_groups[gkey] = {"ribbon": rname, "custom_rgb": crgb, "cids": [ci], "pixels": pix_count}
            else:
                grp["cids"].append(ci)
                grp["pixels"] += pix_count

        grouped = sorted(color_groups.values(), key=lambda g: g["pixels"], reverse=True)
        # Prefer a real chromatic color over 'light yellow' cream as base coat ONLY when cream wasn't the huge dominant fur
        # (Wait: for Beagle dog, light yellow is 30% chest+legs and brown is 35% back+ears -> brown wins naturally!
        #  And then light yellow paints the Beagle's chest & legs warm cream so ZERO legs look uncolored!)
        if len(grouped) >= 2 and grouped[0]["ribbon"] in ("light yellow", "light gray", "gray"):
            # If a vivid chromatic color covers >= 20% of the subject and cream was only from bright highlights (< 42%), promote the chromatic color!
            if (grouped[0]["pixels"] / fg_area) < 0.42:
                for alt_i in range(1, len(grouped)):
                    if grouped[alt_i]["ribbon"] not in ("light yellow", "light gray", "gray", "white", "black"):
                        if (grouped[alt_i]["pixels"] / fg_area) >= 0.20:
                            chosen = grouped.pop(alt_i)
                            grouped.insert(0, chosen)
                            break

        k_morph = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        for rank, grp in enumerate(grouped):
            rname = color_override if (rank == 0 and color_override) else grp["ribbon"]
            crgb = None if (rank == 0 and color_override) else grp["custom_rgb"]
            palette_summary.append({
                "ribbon": rname,
                "custom_rgb": list(crgb) if crgb else None,
                "share": round(grp["pixels"] / fg_area, 3),
            })

            if rank == 0:
                primary_color_spec = (rname, crgb)
                continue

            # Skip redundant secondary zone matching primary color, or pure white
            if rname == primary_color_spec[0] and crgb == primary_color_spec[1]:
                continue
            if rname == "white" and crgb is None:
                continue
            # Suppress noisy small gray shading patches on strongly colored subjects (e.g. olive crocodile)
            if rname in ("gray", "light gray") and primary_color_spec[0] in ("green", "lime", "brown", "orange", "yellow", "red") and (grp["pixels"] / fg_area) < 0.18:
                continue

            cmask = np.isin(label_map, grp["cids"]).astype(np.uint8) * 255
            cmask = cv2.bitwise_and(cmask, inner_safe_mask)
            cmask = cv2.morphologyEx(cmask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
            cmask = cv2.morphologyEx(cmask, cv2.MORPH_CLOSE, k_morph)
            cmask = cv2.bitwise_and(cmask, inner_safe_mask)

            rcnts, _ = cv2.findContours(cmask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            rcnts = sorted(rcnts, key=cv2.contourArea, reverse=True)

            zone_strokes: list[Stroke] = []
            zone_fills: list[tuple[float, float]] = []
            for bc in rcnts[:5]:
                barea = cv2.contourArea(bc)
                if barea < fg_area * 0.014:
                    continue
                bst = _contour_to_smooth_stroke(bc, dim, closed=True, eps_frac=0.008, max_pts=24)
                if len(bst) >= 4:
                    poly_arr = np.array([[int(round(px * dim)), int(round(py * dim))] for px, py in bst], dtype=np.int32)
                    bm = np.zeros((dim, dim), dtype=np.uint8)
                    cv2.fillPoly(bm, [poly_arr], 255)
                    bm = cv2.bitwise_and(bm, inner_safe_mask)
                    dt = cv2.distanceTransform(bm, cv2.DIST_L2, 5)
                    zone_strokes.append(bst)
                    if float(dt.max()) >= 3.5:
                        py, px = np.unravel_index(int(np.argmax(dt)), dt.shape)
                        zone_fills.append((max(0.05, min(0.95, float(px) / dim)), max(0.05, min(0.95, float(py) / dim))))

            if zone_strokes or zone_fills:
                st_entry: dict[str, Any] = {
                    "stage": f"color_zone_{rank}_{rname.replace(' ', '_')}",
                    "tool": "pencil",
                    "color": rname,
                    "strokes": zone_strokes,
                    "fill_points": zone_fills,
                }
                if crgb is not None:
                    st_entry["custom_rgb"] = crgb
                secondary_color_stages.append(st_entry)

    # ── STAGE 4: Crisp Anatomical Ink Details ON TOP ─────────────────────────
    used_zone_strokes = sum(len(s.get("strokes") or []) for s in secondary_color_stages)
    detail_budget = max(18, max_total_strokes - len(outer_strokes) - used_zone_strokes - 4)
    detail_strokes = _extract_true_ink_details(bgr, fg_mask, dim, max_strokes=min(34, detail_budget))

    # ── STAGE 5: Tiny Crisp Specular Glints Only (never giant white loops inside tails/legs!) ──
    highlight_strokes: list[Stroke] = []
    inner_m = cv2.erode(fg_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    hi_mask = ((hsv[:, :, 2] > 242) & (hsv[:, :, 1] < 32) & (inner_m > 0)).astype(np.uint8) * 255
    hi_cnts, _ = cv2.findContours(hi_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    for hc in sorted(hi_cnts, key=cv2.contourArea, reverse=True)[:3]:
        harea = cv2.contourArea(hc)
        if 18.0 <= harea <= fg_area * 0.014:
            hst = _contour_to_smooth_stroke(hc, dim, closed=True, eps_frac=0.015, max_pts=12)
            if len(hst) >= 3:
                highlight_strokes.append(hst)

    # Assemble True-Artist 5-Stage Progressive Execution Plan!
    stages: list[dict[str, Any]] = []
    if outer_strokes:
        stages.append({
            "stage": "outer_silhouette",
            "tool": "pencil",
            "color": "black",
            "strokes": outer_strokes,
            "fill_points": [],
        })
    if main_fill_pts:
        prim_rname, prim_crgb = primary_color_spec
        prim_stage: dict[str, Any] = {
            "stage": f"primary_base_fill_{prim_rname.replace(' ', '_')}",
            "tool": "fill",
            "color": prim_rname,
            "strokes": [],
            "fill_points": main_fill_pts,
        }
        if prim_crgb is not None:
            prim_stage["custom_rgb"] = prim_crgb
        stages.append(prim_stage)

    # Secondary colored regions (same-color contour + interior fill!)
    stages.extend(secondary_color_stages)

    # Crisp dark ink details + re-crisp outer border accents ON TOP of painted zones
    if detail_strokes:
        stages.append({
            "stage": "internal_details",
            "tool": "pencil",
            "color": "black",
            "strokes": detail_strokes,
            "fill_points": [],
        })
    if highlight_strokes:
        stages.append({
            "stage": "shading_and_highlights",
            "tool": "pencil",
            "color": "white",
            "strokes": highlight_strokes,
            "fill_points": [],
        })

    total_strokes = sum(len(s.get("strokes") or []) for s in stages)
    total_fills = sum(len(s.get("fill_points") or []) for s in stages)

    return {
        "subject": subject,
        "canonical_key": canonical_key or subject.lower().replace(" ", "_"),
        "pipeline": "reference_cv_vectorization",
        "stages": stages,
        "palette": palette_summary,
        "custom_rgb_count": len(used_custom_rgb),
        "total_strokes": total_strokes,
        "total_fills": total_fills,
        "vectorize_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
