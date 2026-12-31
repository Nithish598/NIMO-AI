# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/eye_tracking_mode.py — 3D Head-Compensated, Sub-Pixel Binocular Iris Eye Tracking Mode.

Strictly independent from Hand Tracking and Face Tracking (never modifies or loads them).
Uses MediaPipe FaceLandmarker with:
  1. Full 478-point iris landmarks (468-477) + eyelid contours + blink blendshapes.
  2. `output_facial_transformation_matrixes=True` for true 3D head yaw/pitch/roll/translation
     compensation relative to the calibrated neutral head pose (so head movement alone does
     NOT drive unwanted cursor movement!).
  3. Fast sub-pixel dark-pupil / iris ROI centroid refinement directly inside full-resolution
     tiny eye bounding boxes (with contrast/glare gating so dim/glasses frames safely fall back
     to MediaPipe's refined iris centroid).
  4. Confidence-weighted binocular fusion with cross-eye outlier/occlusion rejection and
     natural blink guard + 2-frame post-blink stabilization ramp.
  5. Shared Adaptive Display Calibration (`core.display_calibration`):
     - Never hardcodes 1920x1080 or fixed pixel targets.
     - Fast 9-point guided serpentine calibration across all 9 screen zones (default).
     - Optional 4-point corner refinement merged onto existing anchor points.
     - Optional 16-point full grid.
     - Display fingerprint change detection (`needs_recalibration`) across resolution, DPI,
       orientation, and multi-monitor topology changes.
     - Atomic persistence via `DisplayCalibrationStore` (schema v3; safely migrates legacy v2).
"""
from __future__ import annotations

import collections
import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np

from core.camera_tracking_manager import (
    BaseTrackingMode,
    BilateralBlinkDesktopDetector,
    is_desktop_icon_at,
    trigger_show_desktop,
)
from core.display_calibration import (
    EYE_CAL_SCHEMA_VERSION,
    PROFILE_EYE,
    DisplayFingerprint,
    build_normalized_calibration_grid,
    detect_display_configuration,
    display_change_requires_recalibration,
    display_fp_to_bounds_dict,
    get_display_calibration_store,
    grade_calibration_quality,
)
from core.face_tracking_mode import ensure_face_model
from core.precision_cursor_filter import (
    AdaptivePrecisionCursorEngine,
    OneEuroFilter1D,
    PrecisionDwellController,
    PrecisionFilterProfile,
)

# MediaPipe 478-point landmark indices for both eyes & irises
_R_IRIS_CENTER = 468
_R_IRIS_RING = (469, 470, 471, 472)
_R_CORNER_A = 33
_R_CORNER_B = 133
_R_UPPER = (160, 159, 158)
_R_LOWER = (144, 145, 153)
_R_EAR = (33, 160, 158, 133, 153, 144)

_L_IRIS_CENTER = 473
_L_IRIS_RING = (474, 475, 476, 477)
_L_CORNER_A = 362
_L_CORNER_B = 263
_L_UPPER = (385, 386, 387)
_L_LOWER = (380, 374, 373)
_L_EAR = (362, 385, 387, 263, 373, 380)

_CAL_SCHEMA_VERSION = EYE_CAL_SCHEMA_VERSION
_DEFAULT_CAL_FILE = Path(__file__).resolve().parent.parent / "config" / "eye_gaze_calibration.json"


# ── Dynamic Windows Display Metrics (Delegates to Shared DisplayCalibration) ─

def get_eye_display_bounds(multi_monitor: bool = False, use_work_area: bool = False) -> dict[str, Any]:
    """Query actual physical Windows display bounds & Per-Monitor DPI dynamically."""
    fp = detect_display_configuration(multi_monitor=multi_monitor, use_work_area=use_work_area)
    return display_fp_to_bounds_dict(fp)


def load_eye_config() -> dict[str, Any]:
    try:
        from memory.config_manager import get_eye_tracking_config
        return get_eye_tracking_config()
    except Exception:
        return {
            "min_cutoff": 0.25,
            "beta": 1.80,
            "d_cutoff": 1.0,
            "smoothing_strength": 0.24,
            "deadzone_enter_px": 4.8,
            "deadzone_exit_px": 9.5,
            "dwell_time_s": 0.75,
            "dwell_radius_px": 34.0,
            "dwell_rearm_px": 50.0,
            "dwell_cooldown_s": 0.65,
            "ear_blink_threshold": 0.16,
            "blendshape_blink_threshold": 0.56,
            "blink_freeze_s": 0.14,
            "calibration_points": 9,
            "calibration_samples": 12,
            "multi_monitor": False,
            "use_work_area": False,
            "auto_calibrate_if_missing": True,
            "use_subpixel_refinement": True,
            "head_compensation_strength": 1.0,
            "gaze_gain_x": 1.0,
            "gaze_gain_y": 1.0,
            "neutral_samples": 12,
        }


# ── Pure Binocular Iris, Sub-Pixel ROI & 3D Head-Pose Extraction ─────────────

def _pt2(lm, idx: int) -> tuple[float, float]:
    return float(lm[idx].x), float(lm[idx].y)


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def compute_ear(lm, indices: tuple[int, int, int, int, int, int]) -> float:
    p1, p2, p3, p4, p5, p6 = (_pt2(lm, i) for i in indices)
    horiz = _dist(p1, p4)
    if horiz < 1e-5:
        return 0.0
    return (_dist(p2, p6) + _dist(p3, p5)) / (2.0 * horiz)


def extract_head_pose_3d_from_matrix(mat_4x4: Any) -> Optional[dict[str, float]]:
    """Extract true 3D Euler head angles (radians) & translation from MediaPipe 4x4 matrix."""
    if mat_4x4 is None:
        return None
    try:
        m = np.asarray(mat_4x4, dtype=np.float64)
        if m.shape != (4, 4):
            return None
        R = m[:3, :3]
        # Guard against degenerate/unscaled matrices
        sy = math.sqrt(R[0, 0] * R[0, 0] + R[1, 0] * R[1, 0])
        if sy < 1e-5:
            pitch = math.atan2(-R[1, 2], R[1, 1])
            yaw = math.atan2(-R[2, 0], sy)
            roll = 0.0
        else:
            pitch = math.atan2(R[2, 1], R[2, 2])
            yaw = math.atan2(-R[2, 0], sy)
            roll = math.atan2(R[1, 0], R[0, 0])
        tx, ty, tz = float(m[0, 3]), float(m[1, 3]), float(m[2, 3])
        return {
            "yaw": float(yaw),
            "pitch": float(pitch),
            "roll": float(roll),
            "tx": tx,
            "ty": ty,
            "tz": tz,
            "source": "matrix_3d",
        }
    except Exception:
        return None


def _extract_head_guard_pose(lm, matrix_4x4: Any = None) -> dict[str, float]:
    """Extract 3D head pose for head-movement compensation & 'HOLD HEAD STILL' monitoring.

    Uses MediaPipe's 3D facial transformation matrix when available, with normalized
    landmark geometry fallback. NEVER steers cursor directly!
    """
    r_outer = _pt2(lm, 33)
    l_outer = _pt2(lm, 263)
    fore = _pt2(lm, 10)
    chin = _pt2(lm, 152)
    nose = _pt2(lm, 4)

    face_w = max(0.05, abs(l_outer[0] - r_outer[0]))
    face_h = max(0.05, abs(chin[1] - fore[1]))
    eye_mx = 0.5 * (r_outer[0] + l_outer[0])
    eye_my = 0.5 * (r_outer[1] + l_outer[1])
    iod = max(0.04, _dist(r_outer, l_outer))

    m3d = extract_head_pose_3d_from_matrix(matrix_4x4)
    if m3d is not None:
        return {
            "yaw": m3d["yaw"],
            "pitch": m3d["pitch"],
            "roll": m3d["roll"],
            "tx": m3d["tx"],
            "ty": m3d["ty"],
            "tz": m3d["tz"],
            "iod": float(iod),
            "center_x": float(eye_mx),
            "center_y": float(eye_my),
            "source": "matrix_3d",
        }

    # Geometric fallback when transformation matrix is unavailable
    yaw_geo = (nose[0] - eye_mx) / face_w
    pitch_geo = (nose[1] - eye_my) / face_h
    roll_geo = math.atan2(l_outer[1] - r_outer[1], l_outer[0] - r_outer[0])
    return {
        "yaw": float(yaw_geo),
        "pitch": float(pitch_geo),
        "roll": float(roll_geo),
        "tx": float(eye_mx - 0.5),
        "ty": float(eye_my - 0.5),
        "tz": float(-1.0 / iod),
        "iod": float(iod),
        "center_x": float(eye_mx),
        "center_y": float(eye_my),
        "source": "landmarks_2d",
    }


def _refine_iris_subpixel_roi(
    frame_bgr: Optional[np.ndarray],
    iris_norm_xy: tuple[float, float],
    ring_norm_pts: list[tuple[float, float]],
    eye_poly_norm: list[tuple[float, float]],
) -> tuple[float, float, float, bool]:
    """Fast sub-pixel dark-pupil/iris centroid refinement inside full-res eye ROI (<0.5 ms CPU).

    Returns `(refined_x_norm, refined_y_norm, roi_quality_0_1, used_roi)`.
    Safely falls back to MediaPipe's landmark when lighting is poor, eye is tiny,
    or specular glare washes out contrast.
    """
    ix, iy = iris_norm_xy
    if frame_bgr is None or frame_bgr.size == 0:
        return ix, iy, 0.70, False

    fh, fw = frame_bgr.shape[:2]
    px = ix * fw
    py = iy * fh
    r_px = max(
        3.0,
        0.5 * (
            _dist((ring_norm_pts[0][0] * fw, ring_norm_pts[0][1] * fh),
                  (ring_norm_pts[2][0] * fw, ring_norm_pts[2][1] * fh))
            + _dist((ring_norm_pts[1][0] * fw, ring_norm_pts[1][1] * fh),
                    (ring_norm_pts[3][0] * fw, ring_norm_pts[3][1] * fh))
        ) * 0.5,
    )
    if r_px < 4.5 or r_px > 65.0:
        return ix, iy, 0.55, False

    # Tight ROI around iris + small margin
    pad = max(6, int(math.ceil(r_px * 1.65)))
    x1 = max(0, int(math.floor(px - pad)))
    y1 = max(0, int(math.floor(py - pad)))
    x2 = min(fw, int(math.ceil(px + pad)))
    y2 = min(fh, int(math.ceil(py + pad)))
    if (x2 - x1) < 10 or (y2 - y1) < 8:
        return ix, iy, 0.55, False

    roi = frame_bgr[y1:y2, x1:x2]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
    rh, rw = gray.shape[:2]

    # Sharpness & contrast check (avoids noisy dark rooms or heavy glare)
    contrast = float(np.std(gray))
    if contrast < 14.0:
        return ix, iy, 0.45, False

    # Build inner eye polygon mask shrunk away from lashes/eyelid corners
    poly_px = np.array([[p[0] * fw - x1, p[1] * fh - y1] for p in eye_poly_norm], dtype=np.float32)
    mask = np.zeros((rh, rw), dtype=np.uint8)
    cv2.fillConvexPoly(mask, np.round(poly_px).astype(np.int32), 255)
    # Circular aperture centered on MediaPipe iris prevents pulling toward dark eye corners
    cx_r = px - x1
    cy_r = py - y1
    ap_mask = np.zeros((rh, rw), dtype=np.uint8)
    cv2.circle(ap_mask, (int(round(cx_r)), int(round(cy_r))), max(4, int(round(r_px * 1.15))), 255, -1)
    comb_mask = cv2.bitwise_and(mask, ap_mask)
    if int(cv2.countNonZero(comb_mask)) < 20:
        return ix, iy, 0.60, False

    vals = gray[comb_mask > 0]
    p_dark = float(np.percentile(vals, 22))
    p_bright = float(np.percentile(vals, 85))
    dyn_range = p_bright - p_dark
    if dyn_range < 18.0:
        return ix, iy, 0.55, False

    # Gentle Gaussian blur suppresses single-pixel webcam sensor noise
    blur = cv2.GaussianBlur(gray, (3, 3), 0.7)
    # Darkness weights (brighter sclera/glare -> 0, dark pupil/iris core -> high weight)
    inv = np.clip((p_bright - blur.astype(np.float32)) / max(1.0, dyn_range), 0.0, 1.0)
    # Suppress mid-tones so dark pupil core dominates smoothly
    weights = np.where((comb_mask > 0) & (blur <= (p_dark + 0.35 * dyn_range)), inv * inv, 0.0)
    wsum = float(weights.sum())
    if wsum < 1e-4:
        return ix, iy, 0.65, False

    yy, xx = np.mgrid[0:rh, 0:rw]
    sub_x = float((weights * xx).sum() / wsum)
    sub_y = float((weights * yy).sum() / wsum)

    # Reject anomalous pulls (e.g. thick glasses frame shadow or lash shadow > 0.45*r_px)
    shift = math.hypot(sub_x - cx_r, sub_y - cy_r)
    if shift > max(2.8, r_px * 0.45):
        return ix, iy, 0.68, False

    # Blend conservatively: 0.62 MediaPipe semantic iris + 0.38 sub-pixel dark centroid
    blend_w = min(0.42, 0.25 + 0.17 * min(1.0, dyn_range / 70.0))
    ref_px = (1.0 - blend_w) * px + blend_w * (x1 + sub_x)
    ref_py = (1.0 - blend_w) * py + blend_w * (y1 + sub_y)
    roi_q = min(1.0, 0.62 + 0.38 * min(1.0, dyn_range / 75.0))
    return float(ref_px / fw), float(ref_py / fh), float(roi_q), True


def _extract_single_eye(
    lm,
    corner_a: int,
    corner_b: int,
    iris_center: int,
    iris_ring: tuple[int, int, int, int],
    upper_ids: tuple[int, int, int],
    lower_ids: tuple[int, int, int],
    ear_ids: tuple[int, int, int, int, int, int],
    *,
    frame_bgr: Optional[np.ndarray] = None,
    use_subpixel: bool = True,
) -> Optional[dict[str, float]]:
    """Compute rigid corner-anchored, ew-normalized iris & eyelid features for one eye."""
    p_a = _pt2(lm, corner_a)
    p_b = _pt2(lm, corner_b)
    left_pt, right_pt = (p_a, p_b) if p_a[0] <= p_b[0] else (p_b, p_a)
    dx = right_pt[0] - left_pt[0]
    dy = right_pt[1] - left_pt[1]
    ew = math.hypot(dx, dy)
    if ew < 0.010:
        return None

    # Rigid eye-local basis: +u = RIGHT, +v = DOWN (roll- and distance-invariant)
    ux, uy = dx / ew, dy / ew
    vx, vy = -uy, ux

    mid_x = 0.5 * (left_pt[0] + right_pt[0])
    mid_y = 0.5 * (left_pt[1] + right_pt[1])

    # Refine iris centroid using 468/473 + 4-point ring
    pc = _pt2(lm, iris_center)
    ring_pts = [_pt2(lm, i) for i in iris_ring]
    rc_x = sum(p[0] for p in ring_pts) / len(ring_pts)
    rc_y = sum(p[1] for p in ring_pts) / len(ring_pts)
    ir_x = 0.65 * pc[0] + 0.35 * rc_x
    ir_y = 0.65 * pc[1] + 0.35 * rc_y

    # Optional full-res sub-pixel dark-pupil/iris ROI refinement
    roi_q = 0.78
    used_roi = False
    if use_subpixel and frame_bgr is not None:
        eye_poly = [_pt2(lm, i) for i in ear_ids]
        ir_x, ir_y, roi_q, used_roi = _refine_iris_subpixel_roi(
            frame_bgr, (ir_x, ir_y), ring_pts, eye_poly
        )

    # Iris radius sanity check (rejects collapsed/warped landmarks during occlusion)
    r_h = 0.5 * _dist(ring_pts[0], ring_pts[2])
    r_v = 0.5 * _dist(ring_pts[1], ring_pts[3])
    r_mean = 0.5 * (r_h + r_v)
    r_ratio = r_mean / ew
    iris_ok = 0.14 <= r_ratio <= 0.38

    # Normalized iris offset relative to skull-locked corner midpoint
    rel_x = ir_x - mid_x
    rel_y = ir_y - mid_y
    rx = (rel_x * ux + rel_y * uy) / ew
    ry = (rel_x * vx + rel_y * vy) / ew
    if abs(rx) > 0.55 or abs(ry) > 0.55:
        return None

    # Skull-referenced upper & lower lid midpoints (vertical eyeball-only SNR cue)
    up_x = sum(float(lm[i].x) for i in upper_ids) / len(upper_ids)
    up_y = sum(float(lm[i].y) for i in upper_ids) / len(upper_ids)
    lo_x = sum(float(lm[i].x) for i in lower_ids) / len(lower_ids)
    lo_y = sum(float(lm[i].y) for i in lower_ids) / len(lower_ids)
    lid_up_v = ((up_x - mid_x) * vx + (up_y - mid_y) * vy) / ew
    lid_lo_v = ((lo_x - mid_x) * vx + (lo_y - mid_y) * vy) / ew
    lid_mid_v = 0.5 * (lid_up_v + lid_lo_v)

    ear = compute_ear(lm, ear_ids)
    w_ear = max(0.0, min(1.0, (ear - 0.13) / 0.14))
    w_size = max(0.25, min(1.0, (ew - 0.011) / 0.025))
    w_ring = 1.0 if iris_ok else 0.35
    w_roi = 0.85 + 0.15 * roi_q
    weight = w_ear * w_size * w_ring * w_roi

    return {
        "rx": float(rx),
        "ry": float(ry),
        "lid_up_v": float(lid_up_v),
        "lid_mid_v": float(lid_mid_v),
        "ear": float(ear),
        "ew": float(ew),
        "r_ratio": float(r_ratio),
        "weight": float(weight),
        "iris_ok": 1.0 if iris_ok else 0.0,
        "roi_q": float(roi_q),
        "used_roi": 1.0 if used_roi else 0.0,
    }


def compensate_head_pose_on_iris(
    gx: float,
    gy: float,
    lid_y: float,
    head_yaw: float,
    head_pitch: float,
    head_roll: float,
    neutral_head: Optional[dict[str, float]],
    *,
    strength: float = 1.0,
    comp_coeffs: Optional[dict[str, float]] = None,
) -> tuple[float, float, float]:
    """Compensate residual perspective & corneal-offset shift caused by head movement.

    Strictly keeps eye-in-socket `(gx, gy)` as the primary gaze signal! When the head
    rotates left/right (`dyaw`) or up/down (`dpitch`), 2D projected corner midpoints shift
    slightly relative to the corneal center; subtracting that small geometric residual
    keeps the cursor locked on target when the head moves alone.
    """
    if not neutral_head or strength <= 0.0:
        return float(gx), float(gy), float(lid_y)

    y0 = float(neutral_head.get("yaw", 0.0))
    p0 = float(neutral_head.get("pitch", 0.0))
    dyaw = max(-0.55, min(0.55, float(head_yaw) - y0))
    dpitch = max(-0.45, min(0.45, float(head_pitch) - p0))

    # Physical defaults calibrated for human eye-socket projection (radians -> ew units).
    # Overridden cleanly by learned `comp_coeffs` when available.
    c = comp_coeffs or {}
    ky = float(c.get("ky_yaw", 0.095))      # head yaw right shifts apparent rx slightly left
    kp = float(c.get("kp_pitch", 0.070))    # head pitch down shifts apparent ry slightly up
    kl = float(c.get("kl_pitch", 0.035))    # mild eyelid-contour pitch foreshortening
    # Note: in our normalized corner frame (+u right, +v down), rotating the head slightly
    # changes cos(dyaw)/cos(dpitch) foreshortening of the eye socket as well.
    cos_y = max(0.75, math.cos(dyaw))
    cos_p = max(0.78, math.cos(dpitch))
    s = max(0.0, min(1.5, float(strength)))

    rx = float(gx) - 0.5
    ry = float(gy) - 0.5
    rx_comp = (rx / (cos_y if s > 0 else 1.0)) + s * ky * dyaw
    ry_comp = (ry / (cos_p if s > 0 else 1.0)) + s * kp * dpitch
    lid_comp = float(lid_y) + s * kl * dpitch
    return float(0.5 + rx_comp), float(0.5 + ry_comp), float(lid_comp)


def extract_eye_gaze_features(
    lm,
    *,
    frame_bgr: Optional[np.ndarray] = None,
    matrix_4x4: Any = None,
    use_subpixel: bool = True,
) -> dict[str, Any]:
    """Extract confidence-weighted binocular iris + eyelid + 3D head pose features."""
    if lm is None or len(lm) < 478:
        return {"valid": False, "reason": "no_iris_landmarks"}

    r_eye = _extract_single_eye(
        lm, _R_CORNER_A, _R_CORNER_B, _R_IRIS_CENTER, _R_IRIS_RING, _R_UPPER, _R_LOWER, _R_EAR,
        frame_bgr=frame_bgr, use_subpixel=use_subpixel,
    )
    l_eye = _extract_single_eye(
        lm, _L_CORNER_A, _L_CORNER_B, _L_IRIS_CENTER, _L_IRIS_RING, _L_UPPER, _L_LOWER, _L_EAR,
        frame_bgr=frame_bgr, use_subpixel=use_subpixel,
    )

    if r_eye is None and l_eye is None:
        return {"valid": False, "reason": "eyes_too_small_or_invalid"}

    disagree = False
    if r_eye is not None and l_eye is not None:
        wr, wl = max(0.01, r_eye["weight"]), max(0.01, l_eye["weight"])
        # Cross-eye agreement guard: if one eye glitches/occludes, trust the higher-confidence eye
        if abs(r_eye["rx"] - l_eye["rx"]) > 0.14 or abs(r_eye["ry"] - l_eye["ry"]) > 0.12:
            disagree = True
            pick = r_eye if r_eye["weight"] >= l_eye["weight"] else l_eye
            rx, ry, lid_up, lid_mid = pick["rx"], pick["ry"], pick["lid_up_v"], pick["lid_mid_v"]
            eye_conf = min(0.70, pick["weight"])
        else:
            wsum = wr + wl
            rx = (wr * r_eye["rx"] + wl * l_eye["rx"]) / wsum
            ry = (wr * r_eye["ry"] + wl * l_eye["ry"]) / wsum
            lid_up = (wr * r_eye["lid_up_v"] + wl * l_eye["lid_up_v"]) / wsum
            lid_mid = (wr * r_eye["lid_mid_v"] + wl * l_eye["lid_mid_v"]) / wsum
            eye_conf = min(1.0, 0.56 * (r_eye["weight"] + l_eye["weight"]))
        ew_mean = 0.5 * (r_eye["ew"] + l_eye["ew"])
        ear_mean = 0.5 * (r_eye["ear"] + l_eye["ear"])
        r_ear, l_ear = r_eye["ear"], l_eye["ear"]
        used_subpixel = bool(r_eye["used_roi"] > 0.5 or l_eye["used_roi"] > 0.5)
        both_eyes = True
    else:
        pick = r_eye if r_eye is not None else l_eye
        assert pick is not None
        rx, ry, lid_up, lid_mid = pick["rx"], pick["ry"], pick["lid_up_v"], pick["lid_mid_v"]
        ew_mean = pick["ew"]
        ear_mean = pick["ear"]
        r_ear = r_eye["ear"] if r_eye is not None else 0.0
        l_ear = l_eye["ear"] if l_eye is not None else 0.0
        eye_conf = min(0.65, pick["weight"] * 0.78)
        used_subpixel = bool(pick["used_roi"] > 0.5)
        both_eyes = False

    head = _extract_head_guard_pose(lm, matrix_4x4=matrix_4x4)
    return {
        "valid": True,
        "both_eyes": both_eyes,
        "disagree": disagree,
        "used_subpixel": used_subpixel,
        "gx": float(0.5 + rx),
        "gy": float(0.5 + ry),
        "lid_y": float(lid_up),
        "lid_mid_y": float(lid_mid),
        "r_rx": float(r_eye["rx"]) if r_eye is not None else float(rx),
        "l_rx": float(l_eye["rx"]) if l_eye is not None else float(rx),
        "r_ry": float(r_eye["ry"]) if r_eye is not None else float(ry),
        "l_ry": float(l_eye["ry"]) if l_eye is not None else float(ry),
        "ew": float(ew_mean),
        "r_ear": float(r_ear),
        "l_ear": float(l_ear),
        "ear_mean": float(ear_mean),
        "eye_conf": float(max(0.0, min(1.0, eye_conf))),
        "iod": float(head["iod"]),
        "head_yaw": float(head["yaw"]),
        "head_pitch": float(head["pitch"]),
        "head_roll": float(head["roll"]),
        "head_tx": float(head["tx"]),
        "head_ty": float(head["ty"]),
        "head_tz": float(head["tz"]),
        "head_cx": float(head["center_x"]),
        "head_cy": float(head["center_y"]),
        "head_source": str(head.get("source", "landmarks_2d")),
    }


# ── Pure-Iris Personalized Calibration Model (LOPO-CV Selection) ───────────────

def _design_features(gx: np.ndarray, gy: np.ndarray, lid_y: np.ndarray, kind: str) -> np.ndarray:
    """Build pure EYE-ONLY feature matrix (NO head yaw/pitch/translation inputs!)."""
    if kind == "affine_pure_iris":
        return np.column_stack([gx, gy])
    if kind == "affine_iris_lid":
        return np.column_stack([gx, gy, lid_y])
    if kind == "poly2_pure_iris":
        return np.column_stack([gx, gy, gx * gx, gy * gy, gx * gy])
    return np.column_stack([gx, gy, lid_y, gx * gx, gy * gy, gx * gy, gx * lid_y])


def _fit_ridge(X: np.ndarray, Y: np.ndarray, lam: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mu = X.mean(axis=0)
    sd = np.maximum(X.std(axis=0), 1e-5)
    Xs = (X - mu) / sd
    n, d = Xs.shape
    Xd = np.column_stack([np.ones(n, dtype=np.float64), Xs])
    reg = np.eye(d + 1, dtype=np.float64) * float(lam)
    reg[0, 0] = 0.0
    W = np.linalg.solve(Xd.T @ Xd + reg, Xd.T @ Y)
    return mu, sd, W


def _eval_ridge(mu: np.ndarray, sd: np.ndarray, W: np.ndarray, X: np.ndarray) -> np.ndarray:
    Xs = (X - mu) / sd
    Xd = np.column_stack([np.ones(Xs.shape[0], dtype=np.float64), Xs])
    return Xd @ W


def fit_best_gaze_model(
    samples_eye: np.ndarray,
    targets_uv: np.ndarray,
    screen_w: int,
    screen_h: int,
    *,
    display_fp: Optional[DisplayFingerprint] = None,
) -> dict[str, Any]:
    """Evaluate Affine, Pure-Iris Poly2, and Iris+Lid Poly2 via Leave-One-Point-Out CV."""
    n = int(samples_eye.shape[0])
    if n < 6:
        return {"ok": False, "reason": f"Need at least 6 calibration points (got {n})."}

    gx = samples_eye[:, 0]
    gy = samples_eye[:, 1]
    lid = samples_eye[:, 2]

    def _pearson(a: np.ndarray, b: np.ndarray) -> float:
        sa, sb = float(np.std(a)), float(np.std(b))
        if sa < 1e-6 or sb < 1e-6:
            return 0.0
        return float(np.corrcoef(a, b)[0, 1])

    rx_corr = _pearson(gx, targets_uv[:, 0])
    ry_corr = _pearson(gy, targets_uv[:, 1])
    if rx_corr < 0.50:
        return {
            "ok": False,
            "reason": f"Horizontal iris tracking is inverted or too noisy (r={rx_corr:.2f}). Keep head steady and check lighting.",
        }
    if ry_corr < 0.35:
        return {
            "ok": False,
            "reason": f"Vertical iris tracking is inverted or too noisy (r={ry_corr:.2f}). Keep head steady and open both eyes clearly.",
        }

    gx_c0, gy_c0, lid_c0 = float(np.median(gx)), float(np.median(gy)), float(np.median(lid))
    gxc = gx - gx_c0
    gyc = gy - gy_c0
    lidc = lid - lid_c0

    candidates = [
        ("affine_pure_iris", (1e-4, 1e-3, 1e-2, 5e-2)),
        ("affine_iris_lid", (1e-4, 1e-3, 1e-2, 5e-2, 0.2)),
        ("poly2_pure_iris", (5e-3, 2e-2, 8e-2, 0.3, 1.0)),
        ("poly2_iris_lid", (5e-3, 2e-2, 8e-2, 0.3, 1.0)),
    ]

    scale_px = np.array([float(screen_w), float(screen_h)], dtype=np.float64)
    best: Optional[dict[str, Any]] = None

    for kind, lambdas in candidates:
        X = _design_features(gxc, gyc, lidc, kind)
        for lam in lambdas:
            cv_errs = []
            for i in range(n):
                mask = np.ones(n, dtype=bool)
                mask[i] = False
                mu_i, sd_i, W_i = _fit_ridge(X[mask], targets_uv[mask], lam)
                pred_i = np.clip(_eval_ridge(mu_i, sd_i, W_i, X[i : i + 1])[0], -0.15, 1.15)
                err_px = float(np.linalg.norm((pred_i - targets_uv[i]) * scale_px))
                cv_errs.append(err_px)
            lopo_rms = float(math.sqrt(sum(e * e for e in cv_errs) / len(cv_errs)))

            mu, sd, W = _fit_ridge(X, targets_uv, lam)
            preds = _eval_ridge(mu, sd, W, X)
            train_errs = np.linalg.norm((np.clip(preds, 0.0, 1.0) - targets_uv) * scale_px, axis=1)

            left_m = targets_uv[:, 0] <= 0.25
            right_m = targets_uv[:, 0] >= 0.75
            top_m = targets_uv[:, 1] <= 0.25
            bot_m = targets_uv[:, 1] >= 0.75
            if not (left_m.any() and right_m.any() and top_m.any() and bot_m.any()):
                continue
            dx_mono = float(preds[right_m, 0].mean() - preds[left_m, 0].mean())
            dy_mono = float(preds[bot_m, 1].mean() - preds[top_m, 1].mean())
            if dx_mono < 0.40 or dy_mono < 0.40:
                continue

            x_span = float(np.percentile(preds[:, 0], 98) - np.percentile(preds[:, 0], 2))
            y_span = float(np.percentile(preds[:, 1], 98) - np.percentile(preds[:, 1], 2))
            cov_pen = max(0.0, (0.85 - x_span)) * screen_w * 0.6 + max(0.0, (0.85 - y_span)) * screen_h * 0.6
            score = lopo_rms + cov_pen

            if best is None or score < best["_score"]:
                corner_mask = (
                    ((targets_uv[:, 0] <= 0.15) | (targets_uv[:, 0] >= 0.85))
                    & ((targets_uv[:, 1] <= 0.15) | (targets_uv[:, 1] >= 0.85))
                )
                c_err = float(train_errs[corner_mask].max()) if corner_mask.any() else float(train_errs.max())
                mean_err = float(train_errs.mean())
                worst_idx = int(np.argmax(cv_errs))
                best = {
                    "_score": score,
                    "_lopo_errs": list(cv_errs),
                    "ok": True,
                    "kind": kind,
                    "lam": float(lam),
                    "center": [gx_c0, gy_c0, lid_c0],
                    "mean": mu.tolist(),
                    "std": sd.tolist(),
                    "weights_u": W[:, 0].tolist(),
                    "weights_v": W[:, 1].tolist(),
                    "lopo_rms_px": round(lopo_rms, 1),
                    "mean_err_px": round(mean_err, 1),
                    "median_err_px": round(float(np.median(train_errs)), 1),
                    "p95_err_px": round(float(np.percentile(train_errs, 95)), 1),
                    "corner_max_err_px": round(c_err, 1),
                    "worst_point_idx": worst_idx,
                    "worst_point_err_px": round(float(cv_errs[worst_idx]), 1),
                    "x_span_norm": round(x_span, 3),
                    "y_span_norm": round(y_span, 3),
                    "mono_dx": round(dx_mono, 3),
                    "mono_dy": round(dy_mono, 3),
                    "num_points": n,
                    "quality": grade_calibration_quality(mean_err, display_fp),
                }

    if best is None:
        return {
            "ok": False,
            "reason": "Calibration could not separate left/right or up/down eye gaze. Keep head still and follow every dot.",
        }
    best.pop("_score", None)
    best.pop("_lopo_errs", None)

    # Single-point robust outlier refit: if n>=9 and one corrupted sample blows up LOPO RMS,
    # check whether dropping a single point cuts LOPO RMS by >=30% with lower mean error.
    if n >= 9 and float(best["lopo_rms_px"]) > 260.0:
        best_drop: Optional[tuple[int, dict[str, Any]]] = None
        for drop_i in range(n):
            keep_mask = np.ones(n, dtype=bool)
            keep_mask[drop_i] = False
            sub_m = fit_best_gaze_model(
                samples_eye[keep_mask],
                targets_uv[keep_mask],
                screen_w,
                screen_h,
                display_fp=display_fp,
            )
            if not sub_m.get("ok"):
                continue
            if (
                float(sub_m["lopo_rms_px"]) <= float(best["lopo_rms_px"]) * 0.70
                and float(sub_m["mean_err_px"]) < float(best["mean_err_px"])
                and float(sub_m.get("x_span_norm", 0.0)) >= 0.72
                and float(sub_m.get("y_span_norm", 0.0)) >= 0.72
            ):
                if best_drop is None or float(sub_m["lopo_rms_px"]) < float(best_drop[1]["lopo_rms_px"]):
                    best_drop = (drop_i, sub_m)
        if best_drop is not None:
            drop_i, sub_m = best_drop
            sub_m["dropped_outlier_index"] = int(drop_i)
            return sub_m

    X_all = _design_features(gxc, gyc, lidc, best["kind"])
    mu_a = np.asarray(best["mean"], dtype=np.float64)
    sd_a = np.asarray(best["std"], dtype=np.float64)
    W_a = np.column_stack([best["weights_u"], best["weights_v"]])
    preds_all = _eval_ridge(mu_a, sd_a, W_a, X_all)

    u_lo_p, u_hi_p = float(np.min(preds_all[:, 0])), float(np.max(preds_all[:, 0]))
    v_lo_p, v_hi_p = float(np.min(preds_all[:, 1])), float(np.max(preds_all[:, 1]))
    u_lo_t, u_hi_t = float(np.min(targets_uv[:, 0])), float(np.max(targets_uv[:, 0]))
    v_lo_t, v_hi_t = float(np.min(targets_uv[:, 1])), float(np.max(targets_uv[:, 1]))

    def _safe_span_map(p_lo: float, p_hi: float, t_lo: float, t_hi: float) -> list[float]:
        sp_p = p_hi - p_lo
        sp_t = t_hi - t_lo
        if sp_p < 0.35 or sp_t < 0.35:
            return [1.0, 0.0]
        gain = max(0.85, min(1.28, sp_t / sp_p))
        offset = (0.5 * (t_lo + t_hi)) - gain * (0.5 * (p_lo + p_hi))
        return [round(float(gain), 5), round(float(offset), 5)]

    best["post_u"] = _safe_span_map(u_lo_p, u_hi_p, u_lo_t, u_hi_t)
    best["post_v"] = _safe_span_map(v_lo_p, v_hi_p, v_lo_t, v_hi_t)

    u_fin = np.clip(preds_all[:, 0] * best["post_u"][0] + best["post_u"][1], 0.0, 1.0)
    v_fin = np.clip(preds_all[:, 1] * best["post_v"][0] + best["post_v"][1], 0.0, 1.0)
    best["x_span_norm"] = round(float(u_fin.max() - u_fin.min()), 3)
    best["y_span_norm"] = round(float(v_fin.max() - v_fin.min()), 3)

    if best["x_span_norm"] < 0.72 or best["y_span_norm"] < 0.72:
        best["ok"] = False
        best["reason"] = (
            f"Eye range too narrow ({int(best['x_span_norm']*100)}% W, {int(best['y_span_norm']*100)}% H). "
            "Move closer, brighten lighting, keep head steady, and recalibrate."
        )
    return best


def predict_gaze_uv(model: dict[str, Any], gx: float, gy: float, lid_y: float) -> tuple[float, float]:
    c0, c1, c2 = model["center"]
    X = _design_features(
        np.array([gx - c0], dtype=np.float64),
        np.array([gy - c1], dtype=np.float64),
        np.array([lid_y - c2], dtype=np.float64),
        str(model["kind"]),
    )
    mu = np.asarray(model["mean"], dtype=np.float64)
    sd = np.asarray(model["std"], dtype=np.float64)
    W = np.column_stack([model["weights_u"], model["weights_v"]])
    pred = _eval_ridge(mu, sd, W, X)[0]
    pu_g, pu_o = model.get("post_u", (1.0, 0.0))
    pv_g, pv_o = model.get("post_v", (1.0, 0.0))
    u = float(pred[0]) * float(pu_g) + float(pu_o)
    v = float(pred[1]) * float(pv_g) + float(pv_o)
    return max(0.0, min(1.0, u)), max(0.0, min(1.0, v))


# ── Calibration Grid & Persistence (Delegates to Shared DisplayCalibration) ──

def build_calibration_grid(num_points: int = 9, mode: str = "standard") -> list[tuple[str, float, float]]:
    """Build normalized proportional calibration targets (9-pt default, 4-pt refine, 16-pt full)."""
    return build_normalized_calibration_grid(num_points=num_points, mode=mode)


def save_gaze_calibration(profile: dict[str, Any], path: Path = _DEFAULT_CAL_FILE) -> bool:
    store = get_display_calibration_store()
    disp_raw = profile.get("display")
    disp_fp = DisplayFingerprint.from_dict(disp_raw) if isinstance(disp_raw, dict) else None
    return store.save_profile(PROFILE_EYE, profile, display_fp=disp_fp, path=path)


def load_gaze_calibration(path: Path = _DEFAULT_CAL_FILE) -> Optional[dict[str, Any]]:
    return get_display_calibration_store().load_profile(PROFILE_EYE, path=path)


class EyeGazeCalibrator:
    """Thread-safe adaptive 9-point (default), 16-point, or 4-point corner-refinement calibrator."""

    def __init__(
        self,
        num_points: int = 9,
        samples_per_point: int = 12,
        settle_s: float = 0.60,
        point_timeout_s: float = 3.5,
    ) -> None:
        self._lock = threading.Lock()
        self._num_points = 16 if int(num_points) >= 16 else 9
        self._cal_mode: str = "standard"
        self._samples_per_point = max(8, int(samples_per_point))
        self._settle_s = float(settle_s)
        self._point_timeout_s = float(point_timeout_s)
        self._points: list[tuple[str, float, float]] = build_calibration_grid(self._num_points, mode="standard")

        self._active: bool = False
        self._result_until: float = 0.0
        self._result_summary: dict[str, Any] = {}
        self._step_idx: int = 0
        self._step_start_t: float = 0.0
        self._buf: list[tuple[float, float, float]] = []
        self._ear_buf: list[float] = []
        self._head_buf: list[tuple[float, float, float]] = []
        self._center_head_samples: list[tuple[float, float, float]] = []
        self._head_ref: Optional[tuple[float, float]] = None
        self._head_comp_strength: float = 1.0
        self._prev_gaze_xy: Optional[tuple[float, float]] = None
        self._fixation_streak: int = 0
        self._recheck_done: bool = False
        self._recheck_replace_idx: Optional[int] = None
        self._captured_uv: list[tuple[float, float]] = []
        self._eye_means: list[tuple[float, float, float]] = []
        self._target_uvs: list[tuple[float, float]] = []
        self._base_anchors: Optional[tuple[list[tuple[float, float, float]], list[tuple[float, float]]]] = None
        self._stability_label: str = "SETTLING"
        self._head_ok: bool = True
        self._display_fp: DisplayFingerprint = detect_display_configuration()

    def configure(self, num_points: int = 9, samples_per_point: int = 12) -> None:
        with self._lock:
            np_clean = 16 if int(num_points) >= 16 else 9
            if np_clean != self._num_points and self._cal_mode == "standard":
                self._num_points = np_clean
                self._points = build_calibration_grid(np_clean, mode="standard")
            self._samples_per_point = max(8, int(samples_per_point))

    def start(
        self,
        display_metrics: dict[str, Any] | DisplayFingerprint,
        *,
        mode: str = "standard",
        existing_anchors: Optional[tuple[list[tuple[float, float, float]], list[tuple[float, float]]]] = None,
        head_comp_strength: float = 1.0,
        now: Optional[float] = None,
    ) -> None:
        t = time.monotonic() if now is None else float(now)
        fp = (
            display_metrics
            if isinstance(display_metrics, DisplayFingerprint)
            else DisplayFingerprint.from_dict(display_metrics)
        )
        with self._lock:
            self._cal_mode = "corner_refine" if mode == "corner_refine" else "standard"
            self._points = build_calibration_grid(self._num_points, mode=self._cal_mode)
            self._base_anchors = existing_anchors if self._cal_mode == "corner_refine" else None
            self._display_fp = fp
            self._head_comp_strength = float(head_comp_strength)
            self._active = True
            self._result_until = 0.0
            self._result_summary = {}
            self._step_idx = 0
            self._step_start_t = t
            self._buf.clear()
            self._ear_buf.clear()
            self._head_buf.clear()
            self._center_head_samples.clear()
            self._head_ref = None
            self._prev_gaze_xy = None
            self._fixation_streak = 0
            self._recheck_done = False
            self._recheck_replace_idx = None
            self._captured_uv.clear()
            self._eye_means.clear()
            self._target_uvs.clear()
            self._stability_label = "SETTLING"
            self._head_ok = True

    def cancel(self) -> None:
        with self._lock:
            self._active = False
            self._result_until = 0.0
            self._buf.clear()

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active or (time.monotonic() < self._result_until)

    @property
    def is_collecting(self) -> bool:
        with self._lock:
            return self._active

    def get_ui_state(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            fp = self._display_fp
            rect = (fp.active_left, fp.active_top, fp.active_width, fp.active_height)
            mode_label = "4-POINT CORNER REFINEMENT" if self._cal_mode == "corner_refine" else f"{len(self._points)}-POINT GUIDED"
            if not self._active and now < self._result_until:
                return {
                    "active": True,
                    "phase": "RESULT",
                    "cal_mode": self._cal_mode,
                    "mode_label": mode_label,
                    "result": dict(self._result_summary),
                    "total_steps": len(self._points),
                    "completed_uvs": list(self._captured_uv),
                    "all_points": [(u, v) for _, u, v in self._points],
                    "monitor_rect": rect,
                    "display_label": fp.label,
                }
            if not self._active:
                return {"active": False}
            idx = min(self._step_idx, len(self._points) - 1)
            lbl, tu, tv = self._points[idx]
            return {
                "active": True,
                "phase": "COLLECTING",
                "cal_mode": self._cal_mode,
                "mode_label": mode_label,
                "step_index": idx,
                "total_steps": len(self._points),
                "target_name": lbl,
                "target_uv": (tu, tv),
                "step_progress": min(1.0, len(self._buf) / float(self._samples_per_point)),
                "overall_progress": (idx + min(1.0, len(self._buf) / float(self._samples_per_point))) / float(len(self._points)),
                "stability": self._stability_label,
                "head_ok": self._head_ok,
                "completed_uvs": list(self._captured_uv),
                "all_points": [(u, v) for _, u, v in self._points],
                "monitor_rect": rect,
                "display_label": fp.label,
            }

    @staticmethod
    def _trimmed_point_estimate(buf: list[tuple[float, float, float]]) -> tuple[np.ndarray, float, float]:
        arr = np.asarray(buf, dtype=np.float64)
        med = np.median(arr, axis=0)
        mad_x = float(np.median(np.abs(arr[:, 0] - med[0])))
        mad_y = float(np.median(np.abs(arr[:, 1] - med[1])))
        tol_x = max(0.012, 2.5 * mad_x)
        tol_y = max(0.012, 2.5 * mad_y)
        keep = (np.abs(arr[:, 0] - med[0]) <= tol_x) & (np.abs(arr[:, 1] - med[1]) <= tol_y)
        inl = arr[keep] if keep.sum() >= 4 else arr
        est = np.median(inl, axis=0)
        return est, float(np.std(inl[:, 0])), float(np.std(inl[:, 1]))

    def feed_sample(
        self,
        feat: dict[str, Any],
        is_blinking: bool,
        now: float,
    ) -> Optional[dict[str, Any]]:
        """Feed one live frame into calibration. Returns finished profile dict when complete."""
        with self._lock:
            if not self._active:
                return None

            elapsed = now - self._step_start_t
            req_settle = self._settle_s * 1.4 if (self._step_idx == 0 and self._settle_s > 0.0) else self._settle_s
            if elapsed < req_settle:
                self._stability_label = "SETTLING"
                return None

            if not feat.get("valid"):
                self._stability_label = "NO EYES"
                self._prev_gaze_xy = None
                self._fixation_streak = 0
                return None

            if is_blinking:
                self._stability_label = "BLINK"
                self._fixation_streak = 0
                return None

            if float(feat.get("eye_conf", 0.0)) < 0.45:
                self._stability_label = "LOW CONF"
                self._fixation_streak = 0
                return None

            # Head-still guard using 3D yaw/pitch (tighter so head tilt doesn't corrupt iris slope)
            hy, hp = float(feat["head_yaw"]), float(feat["head_pitch"])
            if self._head_ref is not None:
                drift = math.hypot(hy - self._head_ref[0], hp - self._head_ref[1])
                tol = 0.09 if feat.get("head_source") == "matrix_3d" else 0.075
                self._head_ok = drift <= tol
                if not self._head_ok and elapsed < (self._point_timeout_s * 0.85):
                    self._stability_label = "HOLD HEAD STILL"
                    return None
            else:
                self._head_ok = True

            gx_raw, gy_raw, lid_raw = float(feat["gx"]), float(feat["gy"]), float(feat["lid_y"])
            if self._head_ref is not None:
                gx_s, gy_s, lid_s = compensate_head_pose_on_iris(
                    gx_raw,
                    gy_raw,
                    lid_raw,
                    hy,
                    hp,
                    float(feat.get("head_roll", 0.0)),
                    {"yaw": self._head_ref[0], "pitch": self._head_ref[1]},
                    strength=self._head_comp_strength,
                )
            else:
                gx_s, gy_s, lid_s = gx_raw, gy_raw, lid_raw

            # Saccade fixation gate: require 2 steady frames before collecting samples for a new dot
            if self._settle_s > 0.0 and len(self._buf) == 0 and elapsed < (self._point_timeout_s * 0.72):
                if self._prev_gaze_xy is not None:
                    dvx = abs(gx_s - self._prev_gaze_xy[0])
                    dvy = abs(gy_s - self._prev_gaze_xy[1])
                    if dvx <= 0.009 and dvy <= 0.009:
                        self._fixation_streak += 1
                    else:
                        self._fixation_streak = 0
                else:
                    self._fixation_streak = 0
                self._prev_gaze_xy = (gx_s, gy_s)
                if self._fixation_streak < 2:
                    self._stability_label = "FOCUS ON DOT"
                    return None
            else:
                self._prev_gaze_xy = (gx_s, gy_s)

            self._stability_label = "STABLE"
            self._buf.append((gx_s, gy_s, lid_s))
            self._ear_buf.append(float(feat["ear_mean"]))
            h_sample = (hy, hp, float(feat["iod"]))
            self._head_buf.append(h_sample)
            if self._step_idx == 0 and self._cal_mode == "standard":
                self._center_head_samples.append(h_sample)

            if len(self._buf) < self._samples_per_point and elapsed < self._point_timeout_s:
                return None

            if len(self._buf) < 6:
                if elapsed < self._point_timeout_s * 1.8:
                    return None
                self._active = False
                self._result_summary = {
                    "ok": False,
                    "message": "Eyes not clearly visible. Check lighting & distance — previous calibration preserved.",
                }
                self._result_until = now + 2.2
                return dict(self._result_summary)

            est, std_x, std_y = self._trimmed_point_estimate(self._buf)
            if (std_x > 0.032 or std_y > 0.032) and elapsed < self._point_timeout_s:
                self._stability_label = "HOLD STEADY"
                self._buf = self._buf[len(self._buf) // 2 :]
                return None

            _, tu, tv = self._points[self._step_idx]
            if self._recheck_replace_idx is not None and 0 <= self._recheck_replace_idx < len(self._eye_means):
                r_idx = self._recheck_replace_idx
                self._eye_means[r_idx] = (float(est[0]), float(est[1]), float(est[2]))
                self._target_uvs[r_idx] = (tu, tv)
                self._recheck_replace_idx = None
            else:
                self._eye_means.append((float(est[0]), float(est[1]), float(est[2])))
                self._target_uvs.append((tu, tv))
                self._captured_uv.append((tu, tv))

            if self._head_ref is None and len(self._head_buf) >= 4:
                ha = np.median(np.asarray(self._head_buf, dtype=np.float64), axis=0)
                self._head_ref = (float(ha[0]), float(ha[1]))

            self._buf.clear()
            self._prev_gaze_xy = None
            self._fixation_streak = 0
            self._step_idx += 1
            self._step_start_t = now
            self._stability_label = "SETTLING"

            if self._step_idx < len(self._points):
                return None

            # Merge corner refinement anchors onto existing calibration anchors cleanly
            merged_eye = list(self._eye_means)
            merged_uv = list(self._target_uvs)
            if self._cal_mode == "corner_refine" and self._base_anchors is not None:
                base_e, base_u = self._base_anchors
                kept_e, kept_u = [], []
                for be, bu in zip(base_e, base_u):
                    # Replace old matching corner anchor if within 8% distance
                    if any(math.hypot(bu[0] - nu[0], bu[1] - nu[1]) <= 0.08 for nu in self._target_uvs):
                        continue
                    kept_e.append(be)
                    kept_u.append(bu)
                merged_eye = kept_e + self._eye_means
                merged_uv = kept_u + self._target_uvs

            fp = self._display_fp
            eye_arr = np.asarray(merged_eye, dtype=np.float64)
            tgt_arr = np.asarray(merged_uv, dtype=np.float64)
            model = fit_best_gaze_model(eye_arr, tgt_arr, fp.active_width, fp.active_height, display_fp=fp)

            # One automatic re-check for the single worst outlier point in live standard calibration
            if (
                self._cal_mode == "standard"
                and self._settle_s > 0.0
                and not self._recheck_done
                and model.get("ok")
                and float(model.get("worst_point_err_px", 0.0)) > 200.0
                and float(model.get("lopo_rms_px", 0.0)) > 180.0
            ):
                w_idx = int(model.get("worst_point_idx", -1))
                if 0 <= w_idx < len(self._points):
                    w_lbl, wu, wv = self._points[w_idx]
                    self._recheck_done = True
                    self._recheck_replace_idx = w_idx
                    self._points.append((f"RE-CHECK {w_lbl}", wu, wv))
                    self._stability_label = "RE-CHECKING DOT"
                    return None

            self._active = False

            if not model.get("ok"):
                self._result_summary = {
                    "ok": False,
                    "message": str(model.get("reason") or "Calibration failed — previous valid profile preserved."),
                }
                self._result_until = now + 2.4
                return dict(self._result_summary)

            nh_src = self._center_head_samples if self._center_head_samples else self._head_buf
            h_med = np.median(np.asarray(nh_src, dtype=np.float64), axis=0) if nh_src else np.array([0.0, 0.0, 0.14])
            base_ear = float(np.median(self._ear_buf)) if self._ear_buf else 0.30
            quality = str(model.get("quality") or grade_calibration_quality(model["mean_err_px"], fp))
            profile = {
                "ok": True,
                "model": model,
                "display": fp.to_dict(),
                "anchors": {
                    "eye_means": [[round(v, 6) for v in pt] for pt in merged_eye],
                    "target_uvs": [[round(v, 5) for v in pt] for pt in merged_uv],
                },
                "base_ear": round(base_ear, 4),
                "neutral_head": {
                    "yaw": round(float(h_med[0]), 4),
                    "pitch": round(float(h_med[1]), 4),
                    "iod": round(max(0.04, float(h_med[2])), 4),
                },
                "samples_per_point": self._samples_per_point,
                "num_points": len(merged_uv),
                "cal_mode": self._cal_mode,
                "quality": quality,
            }
            self._result_summary = {
                "ok": True,
                "quality": quality,
                "model_kind": model["kind"],
                "lopo_rms_px": model["lopo_rms_px"],
                "mean_err_px": model["mean_err_px"],
                "x_span_pct": int(round(model["x_span_norm"] * 100)),
                "y_span_pct": int(round(model["y_span_norm"] * 100)),
                "message": (
                    f"{quality} ({model['mean_err_px']} px avg) • "
                    f"Reach {int(round(model['x_span_norm']*100))}%×{int(round(model['y_span_norm']*100))}% • "
                    f"{fp.label}"
                ),
            }
            self._result_until = now + 1.8
            return profile


# ── Independent 3D Head-Compensated Binocular Iris Eye Tracking Mode ─────────

class EyeTrackingMode(BaseTrackingMode):
    """3D head-compensated binocular iris Eye Tracking with shared adaptive display calibration."""

    mode_name = "eye"

    def __init__(self, player: Any = None, calibration_path: Path = _DEFAULT_CAL_FILE) -> None:
        self._player = player
        self._cal_path = Path(calibration_path)
        self._store = get_display_calibration_store()
        self._landmarker = None
        self._mp = None
        self._cfg: dict[str, Any] = load_eye_config()
        self._display_fp: DisplayFingerprint = detect_display_configuration(
            multi_monitor=bool(self._cfg.get("multi_monitor", False)),
            use_work_area=bool(self._cfg.get("use_work_area", False)),
        )
        self._stabilizer = AdaptivePrecisionCursorEngine(self._build_profile(self._cfg, self._display_fp))

        self._iris_fx = OneEuroFilter1D(min_cutoff=0.85, beta=2.1, d_cutoff=1.2)
        self._iris_fy = OneEuroFilter1D(min_cutoff=0.85, beta=2.1, d_cutoff=1.2)
        self._lid_fy = OneEuroFilter1D(min_cutoff=0.70, beta=1.4, d_cutoff=1.0)
        self._mp_rgb: Optional[np.ndarray] = None

        self._dwell = PrecisionDwellController(
            dwell_time_s=self._cfg.get("dwell_time_s", 0.75),
            settle_s=0.10,
            radius_px=self._cfg.get("dwell_radius_px", 34.0),
            rearm_px=self._cfg.get("dwell_rearm_px", 50.0),
            cooldown_s=self._cfg.get("dwell_cooldown_s", 0.65),
            max_vel_norm=0.70,
        )

        self.calibrator = EyeGazeCalibrator(
            num_points=int(self._cfg.get("calibration_points", 9)),
            samples_per_point=int(self._cfg.get("calibration_samples", 12)),
        )
        self._profile_data: Optional[dict[str, Any]] = None
        self._calibrated: bool = False
        self._needs_recalibration: bool = False
        self._recal_reason: str = ""
        self._cal_quality: str = ""
        self._had_cal_overlay_open: bool = False
        self._pending_open_cal_overlay: bool = False

        self._desktop_blink = BilateralBlinkDesktopDetector(hold_s=0.20, cooldown_s=2.5)
        self._blink_freeze_until: float = 0.0
        self._post_blink_ramp: int = 0
        self._blink_count: int = 0
        self._in_blink: bool = False

        self._last_seen_eyes: float = 0.0
        self._last_cursor_xy: Optional[tuple[int, int]] = None
        self._last_filt_uv: tuple[float, float] = (0.5, 0.5)
        self._last_disp_check_t: float = 0.0
        self._dwell_lock_active: bool = False
        self._dwell_anchor_checked: Optional[tuple[int, int]] = None
        self._dwell_is_desktop_icon: bool = False
        self._low_conf_streak: int = 0
        self._visibility_warning: str = ""
        self._gaze_fps: float = 0.0
        self._last_gaze_t: float = 0.0
        self._lat_hist: collections.deque[float] = collections.deque(maxlen=120)

    @staticmethod
    def _build_profile(cfg: dict[str, Any], fp: Optional[DisplayFingerprint] = None) -> PrecisionFilterProfile:
        """Display-proportional cursor stabilization (rock-steady fixation + crisp eye saccades)."""
        diag = fp.diag_px if fp is not None else 2202.9
        prop_step = max(140.0, min(320.0, 0.14 * diag))
        return PrecisionFilterProfile(
            min_cutoff=float(cfg.get("min_cutoff", 0.25)),
            beta=float(cfg.get("beta", 1.80)),
            d_cutoff=float(cfg.get("d_cutoff", 1.0)),
            smoothing_strength=float(cfg.get("smoothing_strength", 0.24)),
            deadzone_enter_px=float(cfg.get("deadzone_enter_px", 4.8)),
            deadzone_exit_px=float(cfg.get("deadzone_exit_px", 9.5)),
            outlier_jump_norm=0.40,
            max_jump_norm=0.92,
            precision_vel_norm=0.14,
            precision_min_gain=0.35,
            max_step_px=prop_step,
            min_confidence=0.38,
            still_frames_to_lock=2,
        )

    def _emit_cal_overlay(self, show: bool) -> None:
        if self._player is None:
            return
        try:
            if show and hasattr(self._player, "start_eye_calibration"):
                self._player.start_eye_calibration()
                self._had_cal_overlay_open = True
            elif (not show) and hasattr(self._player, "stop_eye_calibration"):
                self._player.stop_eye_calibration()
                self._had_cal_overlay_open = False
        except Exception:
            pass

    def _refresh_display_state(self, check_calibration: bool = True) -> None:
        self._display_fp = detect_display_configuration(
            multi_monitor=bool(self._cfg.get("multi_monitor", False)),
            use_work_area=bool(self._cfg.get("use_work_area", False)),
        )
        if check_calibration and self._profile_data is not None:
            changed, reason = display_change_requires_recalibration(
                self._profile_data.get("display"), self._display_fp
            )
            self._needs_recalibration = changed
            self._recal_reason = reason if changed else ""
            if changed:
                self._visibility_warning = "DISPLAY CHANGED — RECALIBRATE"

    def initialize(self, display_metrics: dict[str, Any]) -> None:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        self._mp = mp
        self.reload_config()
        self._refresh_display_state(check_calibration=False)

        model_path = ensure_face_model()
        options = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model_path), cpu_num_threads=2),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            min_face_detection_confidence=0.50,
            min_face_presence_confidence=0.50,
            min_tracking_confidence=0.50,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(options)

        changed, reason, saved = self._store.needs_recalibration(
            PROFILE_EYE, self._display_fp, path=self._cal_path
        )
        if saved is not None:
            self._profile_data = saved
            self._calibrated = True
            self._needs_recalibration = changed
            self._recal_reason = reason if changed else ""
            m = saved["model"]
            self._cal_quality = str(
                saved.get("quality") or m.get("quality") or grade_calibration_quality(m.get("mean_err_px", 999), self._display_fp)
            )
            self._desktop_blink.set_baseline(float(saved.get("base_ear", 0.30)))
            print(
                f"[EyeTracking] Loaded calibration ({m.get('kind')}, quality={self._cal_quality}, "
                f"err={m.get('mean_err_px')}px, display_ok={not changed})"
                + (f" — recalibration recommended: {reason}" if changed else "")
            )
            if changed and bool(self._cfg.get("auto_calibrate_if_missing", True)):
                self.calibrator.start(
                    self._display_fp,
                    mode="standard",
                    head_comp_strength=float(self._cfg.get("head_compensation_strength", 1.0)),
                )
                self._pending_open_cal_overlay = True
        elif bool(self._cfg.get("auto_calibrate_if_missing", True)):
            self.calibrator.start(
                self._display_fp,
                mode="standard",
                head_comp_strength=float(self._cfg.get("head_compensation_strength", 1.0)),
            )
            self._pending_open_cal_overlay = True

    def reload_config(self) -> None:
        cfg = load_eye_config()
        self._cfg = cfg
        self._refresh_display_state(check_calibration=True)
        prof = self._build_profile(cfg, self._display_fp)
        self._stabilizer.configure(
            min_cutoff=prof.min_cutoff,
            beta=prof.beta,
            d_cutoff=prof.d_cutoff,
            smoothing_strength=prof.smoothing_strength,
            deadzone_enter_px=prof.deadzone_enter_px,
            deadzone_exit_px=prof.deadzone_exit_px,
            max_step_px=prof.max_step_px,
        )
        self._dwell.configure(
            dwell_time_s=cfg.get("dwell_time_s", 0.75),
            radius_px=cfg.get("dwell_radius_px", 34.0),
            rearm_px=cfg.get("dwell_rearm_px", 50.0),
            cooldown_s=cfg.get("dwell_cooldown_s", 0.65),
        )
        self.calibrator.configure(
            num_points=int(cfg.get("calibration_points", 9)),
            samples_per_point=int(cfg.get("calibration_samples", 12)),
        )

    def _reset_eye_filters(self) -> None:
        self._iris_fx.reset()
        self._iris_fy.reset()
        self._lid_fy.reset()

    def recalibrate(self) -> str:
        """Start guided 9-point (or 16-point) adaptive calibration preserving previous valid profile on cancel."""
        self._refresh_display_state(check_calibration=False)
        self.calibrator.start(
            self._display_fp,
            mode="standard",
            head_comp_strength=float(self._cfg.get("head_compensation_strength", 1.0)),
        )
        self._reset_eye_filters()
        self._dwell.reset_countdown(clear_rearm=True)
        self._dwell_lock_active = False
        self._pending_open_cal_overlay = True
        self._emit_cal_overlay(True)
        n_pts = 16 if int(self._cfg.get("calibration_points", 9)) >= 16 else 9
        return (
            f"Guided {n_pts}-point eye calibration started for {self._display_fp.label}. "
            "Keep your head still and look smoothly at each glowing dot until it fills "
            "(press Esc to cancel and keep previous calibration)."
        )

    def refine_corners(self) -> str:
        """Optional 4-point corner refinement merged onto existing calibration anchors."""
        self._refresh_display_state(check_calibration=False)
        anchors = None
        if isinstance(self._profile_data, dict):
            anc = self._profile_data.get("anchors")
            if isinstance(anc, dict) and anc.get("eye_means") and anc.get("target_uvs"):
                anchors = (
                    [tuple(float(v) for v in pt) for pt in anc["eye_means"]],
                    [tuple(float(v) for v in pt) for pt in anc["target_uvs"]],
                )
        if anchors is None:
            return self.recalibrate()
        self.calibrator.start(
            self._display_fp,
            mode="corner_refine",
            existing_anchors=anchors,
            head_comp_strength=float(self._cfg.get("head_compensation_strength", 1.0)),
        )
        self._reset_eye_filters()
        self._dwell.reset_countdown(clear_rearm=True)
        self._dwell_lock_active = False
        self._pending_open_cal_overlay = True
        self._emit_cal_overlay(True)
        return (
            f"4-point corner refinement started for {self._display_fp.label}. "
            "Keep your head still and look at each corner dot."
        )

    def skip_calibration(self) -> None:
        self.calibrator.cancel()
        self._pending_open_cal_overlay = False
        self._emit_cal_overlay(False)

    def on_pause_changed(self, paused: bool) -> None:
        self._reset_eye_filters()
        self._dwell.reset_countdown(clear_rearm=True)
        self._stabilizer.reset(preserve_output=True)
        self._dwell_lock_active = False
        self._desktop_blink.reset()

    def record_perf(self, _cap_fps: float, _inf_fps: float, latency_ms: float) -> None:
        self._lat_hist.append(float(latency_ms))

    def _get_blink_scores(self, res) -> tuple[float, float]:
        bl, br = 0.0, 0.0
        if res.face_blendshapes and res.face_blendshapes[0]:
            for bs in res.face_blendshapes[0]:
                name = getattr(bs, "category_name", "")
                if name == "eyeBlinkLeft":
                    bl = float(getattr(bs, "score", 0.0))
                elif name == "eyeBlinkRight":
                    br = float(getattr(bs, "score", 0.0))
        return bl, br

    def _predict_uv(self, gx: float, gy: float, lid_y: float) -> tuple[float, float]:
        model = self._profile_data["model"] if isinstance(self._profile_data, dict) else None
        if model is None:
            return 0.5, 0.5
        u, v = predict_gaze_uv(model, gx, gy, lid_y)
        gain_x = float(self._cfg.get("gaze_gain_x", 1.0))
        gain_y = float(self._cfg.get("gaze_gain_y", 1.0))
        if abs(gain_x - 1.0) > 1e-3:
            u = 0.5 + (u - 0.5) * gain_x
        if abs(gain_y - 1.0) > 1e-3:
            v = 0.5 + (v - 0.5) * gain_y
        return max(0.0, min(1.0, u)), max(0.0, min(1.0, v))

    def process_frame(
        self,
        frame_bgr: np.ndarray,
        now: float,
        ts_ms: int,
        *,
        paused: bool,
        display_metrics: dict[str, Any],
        input_agent: Any,
        draw_overlay: bool,
    ) -> dict[str, Any]:
        cfg = self._cfg

        # Periodic dynamic display check (detects resolution/DPI/orientation changes cleanly)
        if (now - self._last_disp_check_t) >= 4.0:
            self._last_disp_check_t = now
            self._refresh_display_state(check_calibration=True)

        fp = self._display_fp
        sw = fp.active_width
        sh = fp.active_height
        sleft = fp.active_left
        stop = fp.active_top
        dpi_scale = fp.scale

        if self._pending_open_cal_overlay and self.calibrator.is_collecting:
            self._pending_open_cal_overlay = False
            self._emit_cal_overlay(True)

        luma = float(frame_bgr[::12, ::12].mean()) if frame_bgr.size else 128.0

        # Downscale high-res frames (e.g. 1280x720) to <=640w ONLY for fast MediaPipe inference;
        # sub-pixel eye ROI refinement reads directly from full-res `frame_bgr`!
        h_f, w_f = frame_bgr.shape[:2]
        if w_f > 640:
            inf_w = 640
            inf_h = max(240, int(round(h_f * (640.0 / w_f))))
            if self._mp_rgb is None or self._mp_rgb.shape != (inf_h, inf_w, 3):
                self._mp_rgb = np.empty((inf_h, inf_w, 3), dtype=np.uint8)
            small_bgr = cv2.resize(frame_bgr, (inf_w, inf_h), interpolation=cv2.INTER_AREA)
            cv2.cvtColor(small_bgr, cv2.COLOR_BGR2RGB, dst=self._mp_rgb)
        else:
            if self._mp_rgb is None or self._mp_rgb.shape != (h_f, w_f, 3):
                self._mp_rgb = np.empty((h_f, w_f, 3), dtype=np.uint8)
            cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB, dst=self._mp_rgb)

        mp_img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=self._mp_rgb)
        res = self._landmarker.detect_for_video(mp_img, ts_ms)

        lm = None
        both_eyes = False
        conf = 0.0
        dz_status = "PAUSED" if paused else "IDLE"
        stab_status = "PAUSED" if paused else "NO_EYES"
        d_status = "IDLE"
        d_prog = 0.0
        d_rem = float(self._dwell.dwell_time_s)
        d_visible = False
        c_status = "PAUSED" if paused else "IDLE"
        cursor_status = "PAUSED" if paused else "NO_EYES"
        precision_active = False
        cursor_active = False
        vel = 0.0
        ear_mean = 0.0
        is_blinking = False
        used_subpixel = False
        head_source = "none"
        filt_u, filt_v = self._last_filt_uv
        sx, sy = self._last_cursor_xy or (sleft + sw // 2, stop + sh // 2)
        cal_ui = self.calibrator.get_ui_state()
        cal_status = "CALIBRATED" if self._calibrated else "UNCALIBRATED"
        if luma < 32.0:
            self._visibility_warning = "LOW LIGHTING"
        elif self._needs_recalibration:
            self._visibility_warning = "DISPLAY CHANGED — RECALIBRATE"
        else:
            self._visibility_warning = ""

        if not res.face_landmarks:
            self._dwell.reset_countdown()
            self._dwell_lock_active = False
            self._low_conf_streak += 1
            if (now - self._last_seen_eyes) > 0.30:
                self._stabilizer.reset(preserve_output=True)
                self._reset_eye_filters()
            if self.calibrator.is_collecting:
                self.calibrator.feed_sample({"valid": False}, False, now)
                cal_ui = self.calibrator.get_ui_state()
                cal_status = "CALIBRATING"
                cursor_status = "NO FACE / EYES"
        else:
            lm = res.face_landmarks[0]
            mat4 = (
                res.facial_transformation_matrixes[0]
                if getattr(res, "facial_transformation_matrixes", None)
                else None
            )
            feat = extract_eye_gaze_features(
                lm,
                frame_bgr=frame_bgr,
                matrix_4x4=mat4,
                use_subpixel=bool(cfg.get("use_subpixel_refinement", True)),
            )
            if not feat.get("valid"):
                self._dwell.reset_countdown()
                self._dwell_lock_active = False
                self._low_conf_streak += 1
                self._visibility_warning = self._visibility_warning or "MOVE CLOSER"
                if self.calibrator.is_collecting:
                    self.calibrator.feed_sample(feat, False, now)
                    cal_ui = self.calibrator.get_ui_state()
                    cal_status = "CALIBRATING"
            else:
                self._last_seen_eyes = now
                both_eyes = bool(feat["both_eyes"])
                used_subpixel = bool(feat.get("used_subpixel", False))
                head_source = str(feat.get("head_source", "landmarks_2d"))
                ear_mean = float(feat["ear_mean"])
                bl, br = self._get_blink_scores(res)
                ear_thr = float(cfg.get("ear_blink_threshold", 0.16))
                bs_thr = float(cfg.get("blendshape_blink_threshold", 0.56))

                base_ear = float((self._profile_data or {}).get("base_ear", 0.0))
                eff_ear_thr = max(0.11, min(0.19, base_ear * 0.56)) if base_ear >= 0.18 else ear_thr
                blink_now = (
                    (ear_mean < eff_ear_thr)
                    or (min(bl, br) >= bs_thr)
                    or ((0.5 * (bl + br)) >= max(0.46, bs_thr - 0.04))
                )
                if blink_now:
                    if not self._in_blink:
                        self._in_blink = True
                        self._blink_count += 1
                    self._blink_freeze_until = now + float(cfg.get("blink_freeze_s", 0.14))
                    self._post_blink_ramp = 2
                else:
                    self._in_blink = False

                is_blinking = blink_now or (now < self._blink_freeze_until)
                conf = float(feat["eye_conf"]) * (0.15 if is_blinking else 1.0)
                if conf < 0.42:
                    self._low_conf_streak += 1
                else:
                    self._low_conf_streak = 0

                if float(feat["ew"]) < 0.018:
                    self._visibility_warning = "MOVE CLOSER"

                if self._calibrated and isinstance(self._profile_data, dict) and not self.calibrator.is_collecting:
                    nh = self._profile_data.get("neutral_head") or {}
                    ref_iod = float(nh.get("iod", 0.0))
                    if ref_iod > 0.04 and abs(feat["iod"] - ref_iod) / ref_iod > 0.35:
                        self._visibility_warning = "RECALIBRATE (DISTANCE)"

                # ── Mode A: Guided 9-pt / 16-pt / 4-pt Corner Refinement ───────
                if self.calibrator.is_collecting:
                    self._dwell.reset_countdown()
                    self._dwell_lock_active = False
                    fin = self.calibrator.feed_sample(feat, is_blinking, now)
                    cal_ui = self.calibrator.get_ui_state()
                    cal_status = f"CAL {cal_ui.get('step_index',0)+1}/{cal_ui.get('total_steps',9)}"
                    cursor_status = str(cal_ui.get("stability", "CALIBRATING"))
                    stab_status = "CALIBRATING"
                    if fin is not None:
                        if fin.get("ok"):
                            self._profile_data = fin
                            self._calibrated = True
                            self._needs_recalibration = False
                            self._recal_reason = ""
                            self._cal_quality = str(fin.get("quality", ""))
                            self._desktop_blink.set_baseline(float(fin.get("base_ear", 0.30)))
                            saved_ok = save_gaze_calibration(fin, self._cal_path)
                            m = fin["model"]
                            print(
                                f"[EyeTracking] Calibration {'saved' if saved_ok else 'active (unsaved)'}: "
                                f"mode={fin.get('cal_mode')} quality={self._cal_quality} model={m['kind']} "
                                f"lopo_rms={m['lopo_rms_px']}px mean={m['mean_err_px']}px "
                                f"reach={int(round(m['x_span_norm']*100))}%x{int(round(m['y_span_norm']*100))}%"
                            )
                            self._reset_eye_filters()
                            self._stabilizer.reset(preserve_output=True)
                            self._dwell.reset_countdown(clear_rearm=True)
                        else:
                            print(f"[EyeTracking] Calibration rejected: {fin.get('message')}")
                        cal_ui = self.calibrator.get_ui_state()

                elif self._had_cal_overlay_open and not cal_ui.get("active", False):
                    self._emit_cal_overlay(False)

                # ── Mode B: Blink Guard (freezes cursor + bilateral Show Desktop) ─
                elif is_blinking:
                    self._dwell.reset_countdown()
                    self._dwell_lock_active = True
                    cursor_active = self._calibrated and (not paused) and (self._last_cursor_xy is not None)
                    if self._calibrated and not paused and self._desktop_blink.update(bl, br, now, ear_mean=ear_mean):
                        trigger_show_desktop()
                        dz_status = "SHOW_DESKTOP"
                        stab_status = "SHOW_DESKTOP"
                        c_status = "DESKTOP_BLINK"
                        cursor_status = "SHOW DESKTOP"
                    else:
                        dz_status = "BLINK_GUARD"
                        stab_status = "BLINKING"
                        c_status = "BLINK_SUPPRESSED"
                        cursor_status = "BLINK GUARD"

                # ── Mode C: Live 3D Head-Compensated Binocular Iris Control ────
                elif not paused and self._calibrated:
                    if self._desktop_blink.update(bl, br, now, ear_mean=ear_mean):
                        trigger_show_desktop()
                        self._dwell.reset_countdown()
                        self._dwell_lock_active = True
                        cursor_active = self._last_cursor_xy is not None
                        dz_status = "SHOW_DESKTOP"
                        stab_status = "SHOW_DESKTOP"
                        c_status = "DESKTOP_BLINK"
                        cursor_status = "SHOW DESKTOP"
                    elif self._post_blink_ramp > 0:
                        # 2-frame post-blink stabilization suppresses eyelid-reopening vertical spike
                        self._post_blink_ramp -= 1
                        dz_status = "POST_BLINK"
                        stab_status = "STABILIZING"
                        cursor_status = "STABILIZING"
                        cursor_active = self._last_cursor_xy is not None
                    else:
                        nh = (self._profile_data or {}).get("neutral_head") if isinstance(self._profile_data, dict) else None
                        gx_c, gy_c, lid_c = compensate_head_pose_on_iris(
                            feat["gx"],
                            feat["gy"],
                            feat["lid_y"],
                            feat["head_yaw"],
                            feat["head_pitch"],
                            feat["head_roll"],
                            nh,
                            strength=float(cfg.get("head_compensation_strength", 1.0)),
                        )
                        ir_x = self._iris_fx.filter(gx_c, now)
                        ir_y = self._iris_fy.filter(gy_c, now)
                        lid_f = self._lid_fy.filter(lid_c, now)
                        raw_u, raw_v = self._predict_uv(ir_x, ir_y, lid_f)

                        if self._last_gaze_t > 0.0:
                            dt_g = max(1e-3, now - self._last_gaze_t)
                            self._gaze_fps = self._gaze_fps * 0.85 + (1.0 / dt_g) * 0.15
                        self._last_gaze_t = now

                        stab_res = self._stabilizer.update(
                            raw_u,
                            raw_v,
                            sw,
                            sh,
                            now=now,
                            confidence=conf,
                            scale_factor=max(0.5, float(feat["ew"]) / 0.045),
                            dpi_scale=dpi_scale,
                            dwell_lock=self._dwell_lock_active,
                            screen_left=sleft,
                            screen_top=stop,
                        )
                        sx, sy = stab_res["screen_xy"]
                        filt_u, filt_v = stab_res["filtered_norm_xy"]
                        self._last_filt_uv = (filt_u, filt_v)
                        vel = stab_res["velocity"]
                        dz_status = stab_res["deadzone_status"]
                        precision_active = bool(stab_res["precision_active"])
                        cursor_status = (
                            self._visibility_warning
                            if self._visibility_warning
                            else ("IRIS PRECISION" if precision_active else "IRIS ACTIVE")
                        )
                        self._last_cursor_xy = (sx, sy)
                        cursor_active = True

                        pre_anchor = self._dwell.anchor_xy
                        d_res = self._dwell.update(sx, sy, vel, now=now, suppressed=is_blinking)
                        d_prog = d_res["progress"]
                        d_rem = d_res["remaining_s"]
                        stab_status = d_res["stability_status"]
                        d_status = d_res["dwell_status"]
                        c_status = d_res["click_status"]
                        d_visible = bool(d_res["visible"])
                        self._dwell_lock_active = bool(d_res["dwell_lock"]) or (d_status == "DWELLING" and d_prog >= 0.12)

                        if d_res["should_click"]:
                            click_x, click_y = pre_anchor if pre_anchor is not None else (sx, sy)
                            if self._dwell_anchor_checked == (click_x, click_y):
                                is_desktop_app = self._dwell_is_desktop_icon
                            else:
                                is_desktop_app = is_desktop_icon_at(click_x, click_y)
                            self._dwell_anchor_checked = None
                            self._dwell_is_desktop_icon = False
                            if input_agent.tracking_click("left", x=click_x, y=click_y, double=is_desktop_app):
                                c_status = "DESKTOP_2X" if is_desktop_app else "CLICK_EXECUTED"
                            else:
                                c_status = "CANCELLED"
                        elif d_status == "DWELLING":
                            cur_anc = self._dwell.anchor_xy
                            if cur_anc is not None and cur_anc != self._dwell_anchor_checked:
                                self._dwell_anchor_checked = cur_anc
                                self._dwell_is_desktop_icon = is_desktop_icon_at(cur_anc[0], cur_anc[1])
                            if self._dwell_is_desktop_icon:
                                cursor_status = "DESKTOP 2x"
                        elif d_status in ("IDLE", "MOVING"):
                            self._dwell_anchor_checked = None
                            self._dwell_is_desktop_icon = False
                elif not self._calibrated:
                    cursor_status = "SAY RECALIBRATE"

        if self._had_cal_overlay_open and not cal_ui.get("active", False):
            self._emit_cal_overlay(False)

        annotated = None
        if draw_overlay:
            annotated = self._draw_lightweight_overlay(
                frame_bgr, lm,
                conf=conf, ear=ear_mean, blinking=is_blinking,
                cal_status=cal_status, dz_status=dz_status,
                d_prog=d_prog, paused=paused, warning=self._visibility_warning,
                head_source=head_source, used_subpixel=used_subpixel,
            )

        return {
            "eyes_detected": lm is not None and both_eyes,
            "target_detected": lm is not None,
            "filtered_norm_xy": (filt_u, filt_v),
            "screen_xy": (sx, sy),
            "cursor_target_xy": (sx, sy) if cursor_active else None,
            "cursor_dwell_lock": self._dwell_lock_active,
            "cursor_vel": round(vel, 3),
            "confidence": round(conf, 3),
            "deadzone_status": dz_status,
            "stability_status": stab_status,
            "precision_active": precision_active,
            "dwell_status": d_status,
            "dwell_progress": round(d_prog, 3),
            "dwell_remaining_s": round(d_rem, 3),
            "dwell_visible": d_visible,
            "click_status": c_status,
            "gesture": "EYE_BLINK" if is_blinking else ("IRIS_TRACKING" if lm is not None else "NO_EYES"),
            "cursor_status": cursor_status,
            "calibrated": self._calibrated,
            "calibration_status": cal_status,
            "calibration_quality": self._cal_quality,
            "needs_recalibration": self._needs_recalibration,
            "recal_reason": self._recal_reason,
            "display_resolution": f"{sw}x{sh}",
            "display_dpi_scale": dpi_scale,
            "gaze_fps": round(self._gaze_fps, 1),
            "subpixel_active": used_subpixel,
            "head_pose_source": head_source,
            "calibration_ui": cal_ui,
            "ear_mean": round(ear_mean, 3),
            "blink_count": self._blink_count,
            "visibility_warning": self._visibility_warning,
            "annotated_frame": annotated,
        }

    @staticmethod
    def _draw_lightweight_overlay(
        frame_bgr: np.ndarray,
        lm,
        *,
        conf: float,
        ear: float,
        blinking: bool,
        cal_status: str,
        dz_status: str,
        d_prog: float,
        paused: bool,
        warning: str = "",
        head_source: str = "none",
        used_subpixel: bool = False,
    ) -> np.ndarray:
        vis = frame_bgr.copy()
        h, w = vis.shape[:2]
        if lm is not None and len(lm) >= 478:
            col = (0, 140, 255) if blinking else (80, 255, 190)
            for iris_i, ring in ((_R_IRIS_CENTER, _R_IRIS_RING), (_L_IRIS_CENTER, _L_IRIS_RING)):
                pt = (int(lm[iris_i].x * w), int(lm[iris_i].y * h))
                cv2.circle(vis, pt, 3, col, -1, cv2.LINE_AA)
                r_pts = [(int(lm[i].x * w), int(lm[i].y * h)) for i in ring]
                cv2.polylines(vis, [np.array(r_pts, dtype=np.int32)], True, (0, 230, 255), 1, cv2.LINE_AA)
            for ear_set in (_R_EAR, _L_EAR):
                pts = [(int(lm[i].x * w), int(lm[i].y * h)) for i in ear_set]
                cv2.polylines(vis, [np.array(pts, dtype=np.int32)], True, (110, 200, 255), 1, cv2.LINE_AA)

        cv2.rectangle(vis, (6, 6), (485, 58 if warning else 50), (10, 14, 22), -1)
        flags = ("3D" if head_source == "matrix_3d" else "2D") + ("+ROI" if used_subpixel else "")
        tag = "IRIS EYE [PAUSED]" if paused else f"IRIS EYE [{flags}] | {cal_status}"
        sub = f"Conf:{conf:.2f} | EAR:{ear:.2f} | {dz_status} | Dwell:{int(d_prog*100)}%"
        if warning:
            sub += f" | {warning}"
        cv2.putText(vis, tag, (12, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (110, 255, 220), 1, cv2.LINE_AA)
        cv2.putText(vis, sub, (12, 43), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 200, 120) if warning else (200, 230, 255), 1, cv2.LINE_AA)
        return vis

    def close(self) -> None:
        self._emit_cal_overlay(False)
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None
        self._mp = None
