"""
core/paint_general_planner.py — PHASE 3: Generalized Visual-Reasoning & Real-Cursor Paint Planner.

Replaces fixed hardcoded-whitelist drawing limits with a scalable generalized system:
  1. Visual Decomposition via Gemini (`gemini-2.5-flash` structured JSON) for ANY subject:
     animals, birds, reptiles, fish, amphibians, insects, individual humans (man/woman/girl/boy),
     families & groups of people, plants/trees/flowers, fruits/vegetables, buildings/architecture,
     vehicles/ships/machines, solar systems/galaxies/planets, scientific & everyday objects, landscapes.
  2. Smooth Catmull-Rom spline + polygon + ellipse + star + vector-digit Geometry Compiler
     with exact ray-casting point-in-polygon interior fill-point calculation so every closed shape
     fills cleanly with Microsoft Paint's real Fill bucket and real mouse cursor.
  3. Real Post-Draw Visual Self-Inspection (`inspect_paint_canvas_with_vision`) on the actual
     drawn Paint canvas PNG with targeted single-pass real-cursor repair when features are missing.
  4. Honest ambiguity detection & zero elephant fallback.
"""
from __future__ import annotations

import io
import json
import math
import re
import time
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image

from core.paint_cursor_plans import _VECTOR_DIGITS, _vector_number_strokes

Stroke = list[tuple[float, float]]

_ALLOWED_PAINT_COLORS: set[str] = {
    "black", "gray", "light gray", "dark red", "red", "orange",
    "yellow", "gold", "green", "lime", "turquoise", "indigo",
    "purple", "pink", "brown", "white",
}

_COLOR_NORM_MAP: dict[str, str] = {
    "grey": "gray",
    "silver": "light gray",
    "blue": "indigo",
    "dark blue": "indigo",
    "navy": "indigo",
    "sky blue": "turquoise",
    "light blue": "turquoise",
    "cyan": "turquoise",
    "aqua": "turquoise",
    "teal": "turquoise",
    "dark green": "green",
    "light green": "lime",
    "olive": "green",
    "violet": "purple",
    "magenta": "purple",
    "lavender": "purple",
    "rose": "pink",
    "peach": "pink",
    "skin": "orange",
    "tan": "brown",
    "beige": "yellow",
    "cream": "yellow",
    "maroon": "dark red",
    "crimson": "red",
    "dark brown": "brown",
}


def _norm_paint_color(col: str, default: str = "black") -> str:
    low = (col or "").strip().lower()
    if low in _ALLOWED_PAINT_COLORS:
        return low
    if low in _COLOR_NORM_MAP:
        return _COLOR_NORM_MAP[low]
    for k, v in _COLOR_NORM_MAP.items():
        if k in low:
            return v
    for c in _ALLOWED_PAINT_COLORS:
        if c in low:
            return c
    return default


def _clamp01(v: float) -> float:
    return max(0.05, min(0.95, float(v)))


def _catmull_rom_chain(pts: Stroke, closed: bool = False, samples_per_seg: int = 5) -> Stroke:
    """Smooth an arbitrary list of control points with centripetal Catmull-Rom spline interpolation."""
    if len(pts) < 3:
        return list(pts)
    clean: Stroke = []
    for p in pts:
        if not clean or math.hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > 1e-4:
            clean.append(p)
    if len(clean) < 3:
        return clean

    if closed:
        if math.hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) < 1e-3:
            clean = clean[:-1]
        if len(clean) < 3:
            return clean + [clean[0]]
        n = len(clean)
        ext = [clean[-1]] + clean + [clean[0], clean[1]]
        seg_count = n
    else:
        ext = [clean[0]] + clean + [clean[-1]]
        seg_count = len(clean) - 1

    out: Stroke = []
    for i in range(seg_count):
        p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
        for s in range(samples_per_seg):
            t = s / float(samples_per_seg)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            out.append((_clamp01(x), _clamp01(y)))
    out.append(out[0] if closed else clean[-1])
    return out


def _point_in_polygon(px: float, py: float, poly: Stroke) -> bool:
    """Exact ray-casting point-in-polygon test."""
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        j = i
    return inside


def _min_edge_distance(px: float, py: float, poly: Stroke) -> float:
    """Minimum distance from (px, py) to any polygon boundary segment (avoids clicking on outlines!)."""
    best = 1e9
    for i in range(len(poly) - 1):
        ax, ay = poly[i]
        bx, by = poly[i + 1]
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        if l2 < 1e-10:
            d = math.hypot(px - ax, py - ay)
        else:
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
            d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
        if d < best:
            best = d
    return best


def _find_safe_interior_point(poly: Stroke) -> Optional[tuple[float, float]]:
    """Find a guaranteed safe interior point well away from polygon outlines for Paint's Fill bucket."""
    if len(poly) < 4:
        return None
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    if w < 0.025 or h < 0.025:
        return None  # Too tiny for Paint bucket fill (risk of clicking outline)

    cx = sum(xs[:-1]) / max(1, len(xs) - 1)
    cy = sum(ys[:-1]) / max(1, len(ys) - 1)
    best_pt: Optional[tuple[float, float]] = None
    best_d = 0.0
    if _point_in_polygon(cx, cy, poly):
        d = _min_edge_distance(cx, cy, poly)
        if d >= 0.012:
            return (cx, cy)
        best_pt, best_d = (cx, cy), d

    # 7x7 interior grid search for concave shapes (crescents, dresses, arches, sails, animals)
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    for gx in range(1, 8):
        for gy in range(1, 8):
            px = x0 + (x1 - x0) * (gx / 8.0)
            py = y0 + (y1 - y0) * (gy / 8.0)
            if _point_in_polygon(px, py, poly):
                d = _min_edge_distance(px, py, poly)
                if d > best_d:
                    best_d = d
                    best_pt = (px, py)
    return best_pt if (best_pt is not None and best_d >= 0.009) else None


def _compile_primitive(prim: dict[str, Any]) -> tuple[list[Stroke], Optional[tuple[float, float]], str, Optional[str]]:
    """Compile a single declarative geometric primitive into:
      (strokes, optional_fill_point, outline_color, optional_fill_color).
    """
    ptype = str(prim.get("type") or "").strip().lower()
    out_col = _norm_paint_color(str(prim.get("outline_color") or prim.get("color") or "black"), default="black")
    raw_fill = str(prim.get("fill_color") or prim.get("fill") or "").strip()
    fill_col = _norm_paint_color(raw_fill, default="") if raw_fill and raw_fill.lower() not in ("none", "null", "false") else None
    if fill_col == "":
        fill_col = None

    if ptype == "ellipse":
        cx = _clamp01(float(prim.get("cx", 0.5)))
        cy = _clamp01(float(prim.get("cy", 0.5)))
        rx = max(0.008, min(0.42, float(prim.get("rx", 0.1))))
        ry = max(0.008, min(0.42, float(prim.get("ry", rx))))
        sd = float(prim.get("start_deg", 0.0))
        ed = float(prim.get("end_deg", 360.0))
        full = abs(ed - sd) >= 355.0
        steps = max(14, min(44, int(round(max(rx, ry) * 120))))
        pts: Stroke = []
        for i in range(steps + 1):
            ang = math.radians(sd + (ed - sd) * (i / float(steps)))
            pts.append((_clamp01(cx + rx * math.cos(ang)), _clamp01(cy + ry * math.sin(ang))))
        if full:
            pts.append(pts[0])
        fpt = (cx, cy) if (full and fill_col and rx >= 0.016 and ry >= 0.016) else None
        return [pts], fpt, out_col, fill_col

    if ptype == "rect":
        x0 = _clamp01(float(prim.get("x0", 0.3)))
        y0 = _clamp01(float(prim.get("y0", 0.3)))
        x1 = _clamp01(float(prim.get("x1", 0.7)))
        y1 = _clamp01(float(prim.get("y1", 0.7)))
        if abs(x1 - x0) < 0.008 or abs(y1 - y0) < 0.008:
            return [], None, out_col, None
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
        fpt = ((x0 + x1) / 2.0, (y0 + y1) / 2.0) if (fill_col and abs(x1 - x0) >= 0.024 and abs(y1 - y0) >= 0.024) else None
        return [pts], fpt, out_col, fill_col

    if ptype == "line":
        x0 = _clamp01(float(prim.get("x0", 0.2)))
        y0 = _clamp01(float(prim.get("y0", 0.5)))
        x1 = _clamp01(float(prim.get("x1", 0.8)))
        y1 = _clamp01(float(prim.get("y1", 0.5)))
        return [[(x0, y0), (x1, y1)]], None, out_col, None

    if ptype == "star":
        cx = _clamp01(float(prim.get("cx", 0.5)))
        cy = _clamp01(float(prim.get("cy", 0.5)))
        ro = max(0.012, min(0.35, float(prim.get("r_outer", 0.06))))
        ri = max(0.005, min(ro * 0.8, float(prim.get("r_inner", ro * 0.45))))
        npts = max(4, min(12, int(prim.get("points", 5))))
        pts = []
        for i in range(npts * 2 + 1):
            r = ro if i % 2 == 0 else ri
            ang = math.radians(-90.0 + i * (180.0 / npts))
            pts.append((_clamp01(cx + r * math.cos(ang)), _clamp01(cy + r * math.sin(ang))))
        pts.append(pts[0])
        fpt = (cx, cy) if (fill_col and ro >= 0.025) else None
        return [pts], fpt, out_col, fill_col

    if ptype in ("polygon", "curve", "polyline", "bezier", "spline", "path"):
        raw_pts = prim.get("points") or []
        parsed: Stroke = []
        for p in raw_pts:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                parsed.append((_clamp01(float(p[0])), _clamp01(float(p[1]))))
        if len(parsed) < 2:
            return [], None, out_col, None
        want_close = bool(prim.get("close", ptype == "polygon" or bool(fill_col)))
        if ptype in ("curve", "bezier", "spline") and len(parsed) >= 3:
            pts = _catmull_rom_chain(parsed, closed=want_close, samples_per_seg=4)
        else:
            pts = list(parsed)
            if want_close and pts[0] != pts[-1]:
                pts.append(pts[0])
        fpt = _find_safe_interior_point(pts) if (want_close and fill_col) else None
        return [pts], fpt, out_col, fill_col

    if ptype == "digits":
        txt = re.sub(r"[^0-9]", "", str(prim.get("text") or ""))
        if not txt:
            return [], None, out_col, None
        cx = _clamp01(float(prim.get("cx", 0.5)))
        cy = _clamp01(float(prim.get("cy", 0.5)))
        h = max(0.025, min(0.14, float(prim.get("h", 0.05))))
        return _vector_number_strokes(txt, cx, cy, h=h), None, out_col, None

    return [], None, out_col, None


def compile_layers_to_paint_stages(layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compile generalized semantic layers into ordered real-cursor Paint stages:
    each filled primitive draws its own closed contour and fills its interior IMMEDIATELY
    before subsequent foreground primitives overlap it (prevents overlapping lines from
    splitting/leaking fill regions!); unfilled detail strokes are grouped cleanly by color."""
    stages: list[dict[str, Any]] = []
    for idx, layer in enumerate(layers[:10]):
        if not isinstance(layer, dict):
            continue
        lname = str(layer.get("stage") or layer.get("name") or f"layer_{idx + 1}").strip()
        prims = layer.get("primitives") or []
        if not isinstance(prims, list):
            continue

        unfilled_by_color: dict[str, list[Stroke]] = {}

        for pidx, pr in enumerate(prims[:24]):
            if not isinstance(pr, dict):
                continue
            try:
                st_list, fpt, ocol, fcol = _compile_primitive(pr)
            except Exception:
                continue
            if not st_list:
                continue
            if fpt is not None and fcol:
                # Draw this shape's closed outline first, then immediately fill its interior
                stages.append({
                    "stage": f"{lname}_p{pidx}_outline_{ocol}",
                    "tool": "pencil",
                    "color": ocol,
                    "strokes": st_list,
                    "fill_points": [],
                })
                stages.append({
                    "stage": f"{lname}_p{pidx}_fill_{fcol}",
                    "tool": "fill",
                    "color": fcol,
                    "strokes": [],
                    "fill_points": [fpt],
                })
            else:
                unfilled_by_color.setdefault(ocol, []).extend(st_list)

        for col_k in sorted(unfilled_by_color.keys(), key=lambda c: (0 if c == "black" else 1, c)):
            stages.append({
                "stage": f"{lname}_detail_{col_k}",
                "tool": "pencil",
                "color": col_k,
                "strokes": unfilled_by_color[col_k],
                "fill_points": [],
            })
    return stages


def _extract_json_block(text: str) -> Optional[dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    # Strip markdown code fence if present
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    cand = m.group(1) if m else raw
    s = cand.find("{")
    e = cand.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        obj = json.loads(cand[s : e + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


_PLANNER_PROMPT = """You are an expert technical illustrator and visual-reasoning planner for Microsoft Paint.
You will be given ANY subject requested by the user (animals, birds, fish, reptiles, insects, humans, men/women/children, families/groups, fruits, vegetables, flowers, plants/trees, buildings/architecture, vehicles/ships/bicycles, everyday objects, machines, scientific objects, solar systems, planets, galaxies, landscapes, or completely unfamiliar objects).

Design an ACCURATE, UNMISTAKABLY RECOGNIZABLE, WELL-PROPORTIONED, MULTI-STAGE REAL-CURSOR PAINT DRAWING PLAN in normalized square coordinates [0.08..0.92] where (0.0,0.0) is top-left and (1.0,1.0) is bottom-right.

STRICT IDENTITY, SILHOUETTE & SHADING RULES:
1. EXACT SUBJECT IDENTITY: NEVER substitute a visually similar or unrelated object!
   - NEVER draw a yellow lemon, round orange, or plain circle when asked for an APPLE!
   - NEVER distort an elephant's silhouette or omit its long trunk, large ears, four sturdy legs, or tusks!
2. If the subject is genuinely empty or unintelligible (e.g. "something", "anything"), set `"ambiguous": true` and provide `"clarification_prompt"`.
3. SILHOUETTE, ANATOMY & MULTI-TONE SHADING:
   - Prefer smooth organic `"curve"` contours (`"close": true`) over crude rectangles/circles for fruits, animals, flowers, and people!
   - Layer clean shading: base colored silhouette -> subtle darker shading crescent -> crisp `white` specular highlight -> fine structural/facial details drawn LAST on top of fills!
   - High-precision examples of expected visual accuracy (generalize this same rigor to ANY unfamiliar subject):
     * Apple: classic heart-lobed rounded apple silhouette with a CLEAR concave **top center indentation/dip** (`curve` closed with dip at top center and gentle narrow base, filled `red`), subtle `dark red` lower-right crescent shadow, bright `white` curved specular highlight on upper-left, dark `brown` woody stem rising directly from the top indentation, and a pointed `green` leaf with center vein! (MUST look unmistakably like a red apple — NEVER a lemon, orange, or plain circle!)
     * Elephant: unmistakable side-profile elephant silhouette — large heavy `gray` rounded back/body, distinct domed `gray` head on left, **long gracefully curved `gray` trunk** sweeping down and curling forward at the tip, **two visible large fan-shaped ears** (near ear overlapping head-shoulder + far ear peeking behind head), **curved `white` ivory tusk** extending from mouth, **four thick pillar legs** with toenail ticks, clear `black` eye with tiny white highlight, and a thin rear tail with tuft!
     * Mango: asymmetric curved tropical mango silhouette (`gold`/`yellow` body, `orange`/`red` shoulder blush, `white` highlight, `brown` stem, `green` leaf).
     * Bicycle / cycle: two equal circular spoked wheels (`ellipse` outer tire + inner rim + hub + spokes), accurate triangular diamond frame, handlebars, saddle, chainring + pedals.
     * Human / Family: realistic head/neck/torso/arms/hands/legs/shoes proportions and clothing.
4. Use ONLY these exact Paint palette colors:
   black, gray, light gray, dark red, red, orange, yellow, gold, green, lime, turquoise, indigo, purple, pink, brown, white.
5. Keep drawings clean, crisp, and drawable by a real mouse cursor in 16–38 total strokes across 3–6 ordered layers (back-to-front: main silhouette -> major anatomical/structural parts -> shading & highlights -> fine facial/vein/detail strokes LAST!).
6. Closed shapes that should be colored with Paint's Fill bucket MUST use `"type": "ellipse"`, `"rect"`, `"star"`, `"polygon"`, or `"curve"` with `"close": true` AND `"fill_color": "<color>"`. Always use `"outline_color": "black"` (or dark contrast) on closed silhouettes so Paint fills NEVER bleed!
7. Avoid overlapping two filled shapes at their exact centers if one would block the other's fill; layer back-to-front cleanly so every closed contour fills properly.
8. Keep the canvas background CLEAN WHITE by default — NEVER draw a full-canvas yellow/gold/brown background box!

Return ONLY valid JSON matching this exact schema (no commentary):
{
  "subject_identity": "<exact canonical subject>",
  "category": "<animal|bird|reptile|fish|amphibian|insect|human|family|building|plant|flower|fruit|vegetable|vehicle|space|science|landscape|machine|object|abstract>",
  "primary_color": "<main Paint palette color>",
  "distinctive_features": ["<feature 1>", "<feature 2>", "<feature 3>", "<feature 4>"],
  "ambiguous": false,
  "clarification_prompt": "",
  "layers": [
    {
      "stage": "<short_stage_name>",
      "primitives": [
        {"type": "ellipse", "cx": 0.5, "cy": 0.5, "rx": 0.2, "ry": 0.14, "outline_color": "black", "fill_color": "brown"},
        {"type": "curve", "points": [[0.2,0.4],[0.3,0.3],[0.4,0.4]], "close": true, "outline_color": "black", "fill_color": "red"},
        {"type": "polygon", "points": [[0.2,0.7],[0.5,0.2],[0.8,0.7]], "close": true, "outline_color": "black", "fill_color": "indigo"},
        {"type": "rect", "x0": 0.3, "y0": 0.5, "x1": 0.7, "y1": 0.8, "outline_color": "black", "fill_color": "yellow"},
        {"type": "line", "x0": 0.2, "y0": 0.85, "x1": 0.8, "y1": 0.85, "outline_color": "black"},
        {"type": "star", "cx": 0.8, "cy": 0.2, "r_outer": 0.05, "r_inner": 0.02, "points": 5, "outline_color": "black", "fill_color": "yellow"}
      ]
    }
  ]
}"""


def plan_generalized_cursor_drawing(
    subject_request: str,
    *,
    color_override: str = "",
    timeout_ms: int = 18_000,
    cancel_check: Any = None,
) -> Optional[dict[str, Any]]:
    """Use Gemini visual reasoning to synthesize a subject-specific real-cursor Paint drawing plan
    for ANY arbitrary subject (zero hardcoded-template whitelist!). Checks `cancel_check()`."""
    raw = (subject_request or "").strip()
    if not raw:
        return {
            "ambiguous": True,
            "clarification_prompt": "What would you like me to draw in Microsoft Paint?",
        }
    if callable(cancel_check) and cancel_check():
        return {"cancelled": True}

    t0 = time.perf_counter()
    # Disambiguate concise everyday nouns for crisp identity (NOT a whitelist — any subject passes through!)
    _SUBJECT_CLARIFICATIONS = {
        "apple": "a ripe red apple fruit (distinctive heart-lobed rounded apple silhouette with a clear top center indentation/dip, rich red body, subtle dark red shading, white highlight, dark brown stem emerging from the top dip, and a green leaf — NOT a lemon, orange, or plain circle)",
        "an apple": "a ripe red apple fruit (distinctive heart-lobed rounded apple silhouette with a clear top center indentation/dip, rich red body, subtle dark red shading, white highlight, dark brown stem emerging from the top dip, and a green leaf — NOT a lemon, orange, or plain circle)",
        "ஆப்பிள்": "a ripe red apple fruit (distinctive heart-lobed rounded apple silhouette with a clear top center indentation/dip, rich red body, subtle dark red shading, white highlight, dark brown stem emerging from the top dip, and a green leaf — NOT a lemon, orange, or plain circle)",
        "elephant": "a realistic side-profile gray elephant (large heavy rounded gray body, domed gray head, long gracefully curved trunk, white curved ivory tusk, two large fan ears, four thick pillar legs, eye, and tufted tail)",
        "an elephant": "a realistic side-profile gray elephant (large heavy rounded gray body, domed gray head, long gracefully curved trunk, white curved ivory tusk, two large fan ears, four thick pillar legs, eye, and tufted tail)",
        "யானை": "a realistic side-profile gray elephant (large heavy rounded gray body, domed gray head, long gracefully curved trunk, white curved ivory tusk, two large fan ears, four thick pillar legs, eye, and tufted tail)",
        "cycle": "a bicycle (two-wheeled cycle with two equal circular spoked wheels, triangular diamond frame, handlebars, saddle, chainring, and pedals)",
        "a cycle": "a bicycle (two-wheeled cycle with two equal circular spoked wheels, triangular diamond frame, handlebars, saddle, chainring, and pedals)",
        "சைக்கிள்": "a bicycle (two-wheeled cycle with two equal circular spoked wheels, triangular diamond frame, handlebars, saddle, chainring, and pedals)",
        "mango": "a ripe tropical mango fruit (asymmetric curved mango teardrop silhouette with golden-yellow body, orange-red blush shading, white highlight, brown stem, and green leaf — NOT an apple or orange)",
        "a mango": "a ripe tropical mango fruit (asymmetric curved mango teardrop silhouette with golden-yellow body, orange-red blush shading, white highlight, brown stem, and green leaf — NOT an apple or orange)",
        "மாம்பழம்": "a ripe tropical mango fruit (asymmetric curved mango teardrop silhouette with golden-yellow body, orange-red blush shading, white highlight, brown stem, and green leaf — NOT an apple or orange)",
    }
    expanded_req = _SUBJECT_CLARIFICATIONS.get(raw.lower(), raw)

    try:
        from core import gemini
        user_msg = (
            f"Requested subject to draw in Microsoft Paint: {expanded_req!r}\n"
            + (f"User requested primary color override: {color_override!r}\n" if color_override else "")
            + "Generate the complete, recognizable, well-proportioned JSON drawing plan now."
        )
        resp = gemini.call([_PLANNER_PROMPT, user_msg], tier=gemini.FAST, timeout_ms=timeout_ms)
        if callable(cancel_check) and cancel_check():
            return {"cancelled": True}
        if resp is None or not getattr(resp, "text", None):
            return None
        data = _extract_json_block(resp.text)
        if not data:
            return None

        if bool(data.get("ambiguous", False)):
            return {
                "ambiguous": True,
                "clarification_prompt": str(data.get("clarification_prompt") or f"Could you clarify what you want me to draw for '{raw}'?"),
            }

        layers = data.get("layers") or []
        stages = compile_layers_to_paint_stages(layers)
        total_strokes = sum(len(st.get("strokes") or []) for st in stages)
        if not stages or total_strokes < 3:
            return None

        canon = str(data.get("subject_identity") or raw).strip().lower()
        return {
            "subject": canon,
            "category": str(data.get("category") or "general").strip().lower(),
            "primary_color": _norm_paint_color(color_override or str(data.get("primary_color") or "black"), default="black"),
            "required_features": [str(f) for f in (data.get("distinctive_features") or [])[:8]],
            "stages": stages,
            "planner_source": "generalized_gemini_visual_planner",
            "plan_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    except Exception:
        return None


def inspect_paint_canvas_with_vision(
    canvas_bgr: np.ndarray,
    requested_subject: str,
    required_features: list[str],
    *,
    timeout_ms: int = 10_000,
    cancel_check: Any = None,
) -> Optional[dict[str, Any]]:
    """Finite single-pass independent visual verification of the actual Microsoft Paint canvas.
    Verifies subject identity, silhouette, distinctive features, colors, and proportions.
    Returns at most ONE small additive repair_layer (NEVER erases/restarts a completed drawing!)."""
    if canvas_bgr is None or canvas_bgr.size == 0:
        return None
    if callable(cancel_check) and cancel_check():
        return {"cancelled": True}
    try:
        from google.genai import types as gtypes
        from core import gemini

        rgb = cv2.cvtColor(canvas_bgr, cv2.COLOR_BGR2RGB)
        im = Image.fromarray(rgb)
        im.thumbnail((640, 480))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        prompt = (
            f"This is an actual Microsoft Paint drawing created with real cursor strokes for: {requested_subject!r}.\n"
            f"Expected distinctive features: {required_features}.\n"
            "Inspect independently and honestly (finite check — NEVER ask to erase or redraw from scratch!). Reply ONLY with JSON:\n"
            "{\n"
            '  "recognizable": true/false,\n'
            '  "confidence": 0.0-1.0,\n'
            '  "observed_subject": "<what the drawing actually looks like>",\n'
            '  "colors_appropriate": true/false,\n'
            '  "missing_features": ["<missing feature if any>"],\n'
            '  "wrong_subject": false,\n'
            '  "minor_repair_needed": false,\n'
            '  "repair_layer": null or {"stage": "repair_details", "primitives": [...]}\n'
            "}\n"
            "If the drawing clearly shows the requested subject, set recognizable=true and repair_layer=null. "
            "Only provide a small additive repair_layer (1-5 primitives in [0.08..0.92]) for a clearly missing detail."
        )
        resp = gemini.call(
            [gtypes.Part.from_bytes(data=png_bytes, mime_type="image/png"), prompt],
            tier=gemini.FAST,
            timeout_ms=timeout_ms,
        )
        if callable(cancel_check) and cancel_check():
            return {"cancelled": True}
        if resp is None or not getattr(resp, "text", None):
            return None
        return _extract_json_block(resp.text)
    except Exception:
        return None
