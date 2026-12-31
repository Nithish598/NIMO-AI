# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/eye_tracking_mode.py — Strictly Independent, Genuine Iris-Based Eye Tracking Mode.

Runs ONLY MediaPipe FaceLandmarker with iris landmarks (468-477) + eyelid contours + blink blendshapes.
Never loads hand tracking or face-pose cursor controllers. Does NOT use head movement as the primary
cursor-control signal.

Architecture:
  1. Pure Local Eye-Socket Iris Geometry:
     - Tracks BOTH eyes independently with refined iris center (468/473 + ring 469-472 / 474-477).
     - Normalizes iris position in each eye's rigid corner-anchored, inter-corner-width (ew) frame
       (invariant to horizontal mirroring, 2D head translation, distance/scale, and in-plane roll).
     - Combines rigid-normalized vertical iris displacement with softly gated upper-eyelid vertical
       position (high vertical eyeball-only SNR with zero head movement required).
     - Confidence-weighted binocular fusion with iris-radius sanity check and cross-eye outlier rejection.
  2. Personalized Fullscreen 16-Point (or 9-Point) Calibration + LOPO-CV Model Selection:
     - Covers all 4 corners, all 4 edges, center, and intermediate points in a serpentine sweep.
     - Collects multiple stable samples per dot with saccade settle skip, MAD outlier rejection,
       blink exclusion, and head-drift guard ("HOLD HEAD STILL").
     - Automatically evaluates Ridge Affine vs Ridge Quadratic Polynomial vs Pure-Iris Quadratic
       via Leave-One-Point-Out Cross-Validation (LOPO-CV) and verifies monotonicity & corner coverage.
     - Persists validated profile atomically to `config/eye_gaze_calibration.json` and restores on restart.
     - Preserves the previous valid calibration if a new calibration is cancelled or fails validation.
  3. Stability, Precision Dwell & Safety:
     - Evaluated AdaptivePrecisionCursorEngine (3-sample micro-median + One Euro + slow-aim vernier
       damping + DPI-aware hysteretic deadzone + early dwell-anchor pin for Close/Min/Max/Restore/tabs).
     - Natural blink guard + tracking-loss hold/recovery (cancels dwell immediately during loss).
     - Preserves calibrated deliberate bilateral blink (~0.20s) -> Show Desktop (Win+D)
       and desktop-only automatic double-click via shared `is_desktop_icon_at`.
"""
from __future__ import annotations

import collections
import ctypes
import json
import math
import os
import platform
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

_CAL_SCHEMA_VERSION = 2
_DEFAULT_CAL_FILE = Path(__file__).resolve().parent.parent / "config" / "eye_gaze_calibration.json"


# ── Dynamic Windows Display Metrics (Multi-Monitor + DPI Aware) ──────────────

def get_eye_display_bounds(multi_monitor: bool = False) -> dict[str, Any]:
    """Query actual physical Windows display bounds & DPI dynamically (never hardcoded)."""
    left, top, w, h, dpi = 0, 0, 1920, 1080, 96
    if platform.system() == "Windows":
        try:
            u32 = ctypes.windll.user32
            try:
                u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except Exception:
                try:
                    ctypes.windll.shcore.SetProcessDpiAwareness(2)
                except Exception:
                    pass
            if multi_monitor:
                left = int(u32.GetSystemMetrics(76))   # SM_XVIRTUALSCREEN
                top = int(u32.GetSystemMetrics(77))    # SM_YVIRTUALSCREEN
                w = int(u32.GetSystemMetrics(78))      # SM_CXVIRTUALSCREEN
                h = int(u32.GetSystemMetrics(79))      # SM_CYVIRTUALSCREEN
            else:
                left, top = 0, 0
                w = int(u32.GetSystemMetrics(0))
                h = int(u32.GetSystemMetrics(1))
            try:
                dpi = int(u32.GetDpiForSystem()) or 96
            except Exception:
                dpi = 96
        except Exception:
            pass
    scale = max(1.0, round(dpi / 96.0, 2))
    return {
        "left": left,
        "top": top,
        "width": max(320, int(w) or 1920),
        "height": max(240, int(h) or 1080),
        "dpi": dpi,
        "scale": scale,
    }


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
            "calibration_points": 16,
            "calibration_samples": 14,
            "multi_monitor": False,
            "auto_calibrate_if_missing": True,
            "gaze_gain_x": 1.0,
            "gaze_gain_y": 1.0,
            "neutral_samples": 12,
        }


# ── Pure Binocular Iris & Eyelid Feature Extraction ──────────────────────────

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


def _extract_single_eye(
    lm,
    corner_a: int,
    corner_b: int,
    iris_center: int,
    iris_ring: tuple[int, int, int, int],
    upper_ids: tuple[int, int, int],
    lower_ids: tuple[int, int, int],
    ear_ids: tuple[int, int, int, int, int, int],
) -> Optional[dict[str, float]]:
    """Compute rigid corner-anchored, ew-normalized iris & eyelid features for one eye."""
    p_a = _pt2(lm, corner_a)
    p_b = _pt2(lm, corner_b)
    # Always sort horizontally so mirrored preview & screen X share exact positive direction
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

    # Refine iris centroid using 468/473 + 4-point ring (lowers 1-px webcam quantization noise)
    pc = _pt2(lm, iris_center)
    ring_pts = [_pt2(lm, i) for i in iris_ring]
    rc_x = sum(p[0] for p in ring_pts) / len(ring_pts)
    rc_y = sum(p[1] for p in ring_pts) / len(ring_pts)
    ir_x = 0.65 * pc[0] + 0.35 * rc_x
    ir_y = 0.65 * pc[1] + 0.35 * rc_y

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

    # Skull-referenced upper & lower lid midpoints (enhances eye-only vertical SNR)
    up_x = sum(float(lm[i].x) for i in upper_ids) / len(upper_ids)
    up_y = sum(float(lm[i].y) for i in upper_ids) / len(upper_ids)
    lo_x = sum(float(lm[i].x) for i in lower_ids) / len(lower_ids)
    lo_y = sum(float(lm[i].y) for i in lower_ids) / len(lower_ids)
    lid_up_v = ((up_x - mid_x) * vx + (up_y - mid_y) * vy) / ew
    lid_lo_v = ((lo_x - mid_x) * vx + (lo_y - mid_y) * vy) / ew
    lid_mid_v = 0.5 * (lid_up_v + lid_lo_v)

    ear = compute_ear(lm, ear_ids)
    # Confidence weight (zero when nearly closed, penalized if far or iris ring distorted)
    w_ear = max(0.0, min(1.0, (ear - 0.13) / 0.14))
    w_size = max(0.25, min(1.0, (ew - 0.011) / 0.025))
    w_ring = 1.0 if iris_ok else 0.35
    weight = w_ear * w_size * w_ring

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
    }


def _extract_head_guard_pose(lm) -> dict[str, float]:
    """Extract coarse head pose ONLY for calibration 'HOLD HEAD STILL' check & distance drift warning.

    NEVER fed into gaze regression or cursor steering!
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
    # Nose offset normalized by face size (head-only drift monitor)
    yaw = (nose[0] - eye_mx) / face_w
    pitch = (nose[1] - eye_my) / face_h
    roll = math.atan2(l_outer[1] - r_outer[1], l_outer[0] - r_outer[0])
    return {
        "yaw": float(yaw),
        "pitch": float(pitch),
        "roll": float(roll),
        "iod": float(iod),
        "center_x": float(eye_mx),
        "center_y": float(eye_my),
    }


def extract_eye_gaze_features(lm) -> dict[str, Any]:
    """Extract confidence-weighted pure binocular iris + eyelid features (head-independent!)."""
    if lm is None or len(lm) < 478:
        return {"valid": False, "reason": "no_iris_landmarks"}

    r_eye = _extract_single_eye(
        lm, _R_CORNER_A, _R_CORNER_B, _R_IRIS_CENTER, _R_IRIS_RING, _R_UPPER, _R_LOWER, _R_EAR
    )
    l_eye = _extract_single_eye(
        lm, _L_CORNER_A, _L_CORNER_B, _L_IRIS_CENTER, _L_IRIS_RING, _L_UPPER, _L_LOWER, _L_EAR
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
            eye_conf = min(0.68, pick["weight"])
        else:
            wsum = wr + wl
            rx = (wr * r_eye["rx"] + wl * l_eye["rx"]) / wsum
            ry = (wr * r_eye["ry"] + wl * l_eye["ry"]) / wsum
            lid_up = (wr * r_eye["lid_up_v"] + wl * l_eye["lid_up_v"]) / wsum
            lid_mid = (wr * r_eye["lid_mid_v"] + wl * l_eye["lid_mid_v"]) / wsum
            eye_conf = min(1.0, 0.55 * (r_eye["weight"] + l_eye["weight"]))
        ew_mean = 0.5 * (r_eye["ew"] + l_eye["ew"])
        ear_mean = 0.5 * (r_eye["ear"] + l_eye["ear"])
        r_ear, l_ear = r_eye["ear"], l_eye["ear"]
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
        both_eyes = False

    head = _extract_head_guard_pose(lm)
    return {
        "valid": True,
        "both_eyes": both_eyes,
        "disagree": disagree,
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
        "head_cx": float(head["center_x"]),
        "head_cy": float(head["center_y"]),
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
    # Default: poly2_iris_lid (quadratic iris + softly regularized upper-lid vertical cue)
    return np.column_stack([gx, gy, lid_y, gx * gx, gy * gy, gx * gy, gx * lid_y])


def _fit_ridge(X: np.ndarray, Y: np.ndarray, lam: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Standardized ridge regression (never penalizes intercept)."""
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
) -> dict[str, Any]:
    """Evaluate Affine, Pure-Iris Poly2, and Iris+Lid Poly2 via Leave-One-Point-Out CV.

    `samples_eye`: shape `(N, 3)` with columns `[gx, gy, lid_y]`.
    `targets_uv`: shape `(N, 2)` with columns `[u, v]` in `[0, 1]`.
    Returns model dict with `ok`, metrics, and weights (rejects inverted or collapsed fits!).
    """
    n = int(samples_eye.shape[0])
    if n < 6:
        return {"ok": False, "reason": f"Need at least 6 calibration points (got {n})."}

    gx = samples_eye[:, 0]
    gy = samples_eye[:, 1]
    lid = samples_eye[:, 2]

    # Strict physical sign & correlation check: reject inverted, mirrored, or random gaze!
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

    # Center coordinates around sample median to make quadratic terms well-conditioned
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
            # Leave-One-Point-Out CV
            cv_errs = []
            for i in range(n):
                mask = np.ones(n, dtype=bool)
                mask[i] = False
                mu_i, sd_i, W_i = _fit_ridge(X[mask], targets_uv[mask], lam)
                pred_i = np.clip(_eval_ridge(mu_i, sd_i, W_i, X[i : i + 1])[0], -0.15, 1.15)
                err_px = float(np.linalg.norm((pred_i - targets_uv[i]) * scale_px))
                cv_errs.append(err_px)
            lopo_rms = float(math.sqrt(sum(e * e for e in cv_errs) / len(cv_errs)))

            # Refit on all points
            mu, sd, W = _fit_ridge(X, targets_uv, lam)
            preds = _eval_ridge(mu, sd, W, X)
            train_errs = np.linalg.norm((np.clip(preds, 0.0, 1.0) - targets_uv) * scale_px, axis=1)

            # Check monotonicity (left->right, top->bottom) so inverted models are strictly rejected!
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

            # Corner coverage check
            x_span = float(np.percentile(preds[:, 0], 98) - np.percentile(preds[:, 0], 2))
            y_span = float(np.percentile(preds[:, 1], 98) - np.percentile(preds[:, 1], 2))

            # Penalize severe ridge shrinkage so extreme corners remain reachable
            cov_pen = max(0.0, (0.85 - x_span)) * screen_w * 0.6 + max(0.0, (0.85 - y_span)) * screen_h * 0.6
            score = lopo_rms + cov_pen

            if best is None or score < best["_score"]:
                corner_mask = (
                    ((targets_uv[:, 0] <= 0.15) | (targets_uv[:, 0] >= 0.85))
                    & ((targets_uv[:, 1] <= 0.15) | (targets_uv[:, 1] >= 0.85))
                )
                c_err = float(train_errs[corner_mask].max()) if corner_mask.any() else float(train_errs.max())
                best = {
                    "_score": score,
                    "ok": True,
                    "kind": kind,
                    "lam": float(lam),
                    "center": [gx_c0, gy_c0, lid_c0],
                    "mean": mu.tolist(),
                    "std": sd.tolist(),
                    "weights_u": W[:, 0].tolist(),
                    "weights_v": W[:, 1].tolist(),
                    "lopo_rms_px": round(lopo_rms, 1),
                    "mean_err_px": round(float(train_errs.mean()), 1),
                    "median_err_px": round(float(np.median(train_errs)), 1),
                    "p95_err_px": round(float(np.percentile(train_errs, 95)), 1),
                    "corner_max_err_px": round(c_err, 1),
                    "x_span_norm": round(x_span, 3),
                    "y_span_norm": round(y_span, 3),
                    "mono_dx": round(dx_mono, 3),
                    "mono_dy": round(dy_mono, 3),
                    "num_points": n,
                }

    if best is None:
        return {
            "ok": False,
            "reason": "Calibration could not separate left/right or up/down eye gaze. Keep head still and follow every dot.",
        }
    best.pop("_score", None)

    # Mild calibrated edge-compensation stretch ONLY if LOPO-CV model slightly shrinks edges
    # (maps learned [p_lo, p_hi] back to observed target [t_lo, t_hi] cleanly)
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
        # Clamp stretch gain so we NEVER blow up noisy data (max 1.28x gentle edge restoration)
        gain = max(0.85, min(1.28, sp_t / sp_p))
        offset = (0.5 * (t_lo + t_hi)) - gain * (0.5 * (p_lo + p_hi))
        return [round(float(gain), 5), round(float(offset), 5)]

    best["post_u"] = _safe_span_map(u_lo_p, u_hi_p, u_lo_t, u_hi_t)
    best["post_v"] = _safe_span_map(v_lo_p, v_hi_p, v_lo_t, v_hi_t)

    # Recompute final coverage with post-stretch applied
    u_fin = np.clip(preds_all[:, 0] * best["post_u"][0] + best["post_u"][1], 0.0, 1.0)
    v_fin = np.clip(preds_all[:, 1] * best["post_v"][0] + best["post_v"][1], 0.0, 1.0)
    best["x_span_norm"] = round(float(u_fin.max() - u_fin.min()), 3)
    best["y_span_norm"] = round(float(v_fin.max() - v_fin.min()), 3)

    # Require reasonable full-screen reach & avoid accepting total garbage
    if best["x_span_norm"] < 0.72 or best["y_span_norm"] < 0.72:
        best["ok"] = False
        best["reason"] = (
            f"Eye range too narrow ({int(best['x_span_norm']*100)}% W, {int(best['y_span_norm']*100)}% H). "
            "Move closer, brighten lighting, keep head steady, and recalibrate."
        )
    return best


def predict_gaze_uv(model: dict[str, Any], gx: float, gy: float, lid_y: float) -> tuple[float, float]:
    """Predict unclamped-then-clamped screen UV `[0, 1]` from pure eye features."""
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


# ── Calibration Grid & Atomic Persistence ────────────────────────────────────

def build_calibration_grid(num_points: int = 16) -> list[tuple[str, float, float]]:
    """Build serpentine fullscreen calibration targets covering all 4 corners, edges & center."""
    if int(num_points) <= 9:
        us = (0.03, 0.50, 0.97)
        vs = (0.04, 0.50, 0.96)
        row_names = ("TOP", "MID", "BOTTOM")
        col_names = ("LEFT", "CENTER", "RIGHT")
    else:
        us = (0.03, 0.34, 0.66, 0.97)
        vs = (0.04, 0.35, 0.65, 0.96)
        row_names = ("TOP", "UPPER", "LOWER", "BOTTOM")
        col_names = ("LEFT", "EDGE-L", "EDGE-R", "RIGHT")

    pts: list[tuple[str, float, float]] = []
    for r, v in enumerate(vs):
        cols = list(enumerate(us))
        if r % 2 == 1:
            cols.reverse()
        for c, u in cols:
            if (r == 0 or r == len(vs) - 1) and (c == 0 or c == len(us) - 1):
                lbl = f"{row_names[r]}-{col_names[c]}"
            elif r == 0 or r == len(vs) - 1:
                lbl = f"{row_names[r]}-EDGE"
            elif c == 0 or c == len(us) - 1:
                lbl = f"{col_names[c]}-EDGE"
            elif len(us) == 3 and r == 1 and c == 1:
                lbl = "CENTER"
            else:
                lbl = f"{row_names[r]}-INNER"
            pts.append((lbl, float(u), float(v)))
    return pts


def save_gaze_calibration(profile: dict[str, Any], path: Path = _DEFAULT_CAL_FILE) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(profile)
        payload["schema_version"] = _CAL_SCHEMA_VERSION
        payload["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception as exc:
        print(f"[EyeTracking] Failed to save calibration: {exc}")
        return False


def load_gaze_calibration(path: Path = _DEFAULT_CAL_FILE) -> Optional[dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or int(data.get("schema_version", 0)) != _CAL_SCHEMA_VERSION:
            return None
        model = data.get("model")
        if not isinstance(model, dict) or not model.get("ok"):
            return None
        for req in ("kind", "center", "mean", "std", "weights_u", "weights_v"):
            if req not in model:
                return None
        return data
    except Exception:
        return None


class EyeGazeCalibrator:
    """Thread-safe fullscreen 16-point / 9-point gaze calibration state machine."""

    def __init__(
        self,
        num_points: int = 16,
        samples_per_point: int = 14,
        settle_s: float = 0.28,
        point_timeout_s: float = 3.8,
    ) -> None:
        self._lock = threading.Lock()
        self._num_points = 9 if int(num_points) <= 9 else 16
        self._samples_per_point = max(8, int(samples_per_point))
        self._settle_s = float(settle_s)
        self._point_timeout_s = float(point_timeout_s)
        self._points: list[tuple[str, float, float]] = build_calibration_grid(self._num_points)

        self._active: bool = False
        self._result_until: float = 0.0
        self._result_summary: dict[str, Any] = {}
        self._step_idx: int = 0
        self._step_start_t: float = 0.0
        self._buf: list[tuple[float, float, float]] = []
        self._ear_buf: list[float] = []
        self._head_buf: list[tuple[float, float, float]] = []
        self._head_ref: Optional[tuple[float, float]] = None
        self._captured_uv: list[tuple[float, float]] = []
        self._eye_means: list[tuple[float, float, float]] = []
        self._target_uvs: list[tuple[float, float]] = []
        self._stability_label: str = "SETTLING"
        self._head_ok: bool = True
        self._screen_w: int = 1920
        self._screen_h: int = 1080
        self._screen_left: int = 0
        self._screen_top: int = 0
        self._dpi_scale: float = 1.0

    def configure(self, num_points: int = 16, samples_per_point: int = 14) -> None:
        with self._lock:
            np_clean = 9 if int(num_points) <= 9 else 16
            if np_clean != self._num_points:
                self._num_points = np_clean
                self._points = build_calibration_grid(np_clean)
            self._samples_per_point = max(8, int(samples_per_point))

    def start(self, display_metrics: dict[str, Any], now: Optional[float] = None) -> None:
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            self._points = build_calibration_grid(self._num_points)
            self._screen_w = int(display_metrics["width"])
            self._screen_h = int(display_metrics["height"])
            self._screen_left = int(display_metrics.get("left", 0))
            self._screen_top = int(display_metrics.get("top", 0))
            self._dpi_scale = float(display_metrics.get("scale", 1.0))
            self._active = True
            self._result_until = 0.0
            self._result_summary = {}
            self._step_idx = 0
            self._step_start_t = t
            self._buf.clear()
            self._ear_buf.clear()
            self._head_buf.clear()
            self._head_ref = None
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
            if not self._active and now < self._result_until:
                return {
                    "active": True,
                    "phase": "RESULT",
                    "result": dict(self._result_summary),
                    "total_steps": len(self._points),
                    "completed_uvs": list(self._captured_uv),
                    "all_points": [(u, v) for _, u, v in self._points],
                    "monitor_rect": (self._screen_left, self._screen_top, self._screen_w, self._screen_h),
                }
            if not self._active:
                return {"active": False}
            idx = min(self._step_idx, len(self._points) - 1)
            lbl, tu, tv = self._points[idx]
            return {
                "active": True,
                "phase": "COLLECTING",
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
                "monitor_rect": (self._screen_left, self._screen_top, self._screen_w, self._screen_h),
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
        std_x = float(np.std(inl[:, 0]))
        std_y = float(np.std(inl[:, 1]))
        return est, std_x, std_y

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
            if elapsed < self._settle_s:
                self._stability_label = "SETTLING"
                return None

            if not feat.get("valid"):
                self._stability_label = "NO EYES"
                return None

            if is_blinking:
                self._stability_label = "BLINK"
                return None

            if float(feat.get("eye_conf", 0.0)) < 0.45:
                self._stability_label = "LOW CONF"
                return None

            # Head-still check (gentle, so micro-breathing is allowed, but turning head warns!)
            hy, hp = float(feat["head_yaw"]), float(feat["head_pitch"])
            if self._head_ref is not None:
                drift = math.hypot(hy - self._head_ref[0], hp - self._head_ref[1])
                self._head_ok = drift <= 0.11
                if not self._head_ok and elapsed < (self._point_timeout_s * 0.85):
                    self._stability_label = "HOLD HEAD STILL"
                    return None
            else:
                self._head_ok = True

            self._stability_label = "STABLE"
            self._buf.append((float(feat["gx"]), float(feat["gy"]), float(feat["lid_y"])))
            self._ear_buf.append(float(feat["ear_mean"]))
            self._head_buf.append((hy, hp, float(feat["iod"])))

            if len(self._buf) < self._samples_per_point and elapsed < self._point_timeout_s:
                return None

            if len(self._buf) < 6:
                # Timeout with almost no usable samples -> keep waiting gently up to 2x timeout
                if elapsed < self._point_timeout_s * 1.8:
                    return None
                # Calibration aborted due to poor visibility — preserve previous profile!
                self._active = False
                self._result_summary = {
                    "ok": False,
                    "message": "Eyes not clearly visible. Check lighting & distance — previous calibration preserved.",
                }
                self._result_until = now + 2.2
                return dict(self._result_summary)

            est, std_x, std_y = self._trimmed_point_estimate(self._buf)
            # Reject jittery samples before timeout (let user lock eyes on the dot)
            if (std_x > 0.032 or std_y > 0.032) and elapsed < self._point_timeout_s:
                self._stability_label = "HOLD STEADY"
                self._buf = self._buf[len(self._buf) // 2 :]
                return None

            # Commit stable point
            _, tu, tv = self._points[self._step_idx]
            self._eye_means.append((float(est[0]), float(est[1]), float(est[2])))
            self._target_uvs.append((tu, tv))
            self._captured_uv.append((tu, tv))

            if self._head_ref is None and len(self._head_buf) >= 4:
                ha = np.median(np.asarray(self._head_buf, dtype=np.float64), axis=0)
                self._head_ref = (float(ha[0]), float(ha[1]))

            self._buf.clear()
            self._step_idx += 1
            self._step_start_t = now
            self._stability_label = "SETTLING"

            if self._step_idx < len(self._points):
                return None

            # All points captured -> evaluate affine vs quadratic ridge models via LOPO-CV!
            eye_arr = np.asarray(self._eye_means, dtype=np.float64)
            tgt_arr = np.asarray(self._target_uvs, dtype=np.float64)
            model = fit_best_gaze_model(eye_arr, tgt_arr, self._screen_w, self._screen_h)
            self._active = False

            if not model.get("ok"):
                self._result_summary = {
                    "ok": False,
                    "message": str(model.get("reason") or "Calibration failed — previous valid profile preserved."),
                }
                self._result_until = now + 2.4
                return dict(self._result_summary)

            h_med = np.median(np.asarray(self._head_buf, dtype=np.float64), axis=0) if self._head_buf else np.array([0.0, 0.0, 0.14])
            base_ear = float(np.median(self._ear_buf)) if self._ear_buf else 0.30
            profile = {
                "ok": True,
                "model": model,
                "display": {
                    "left": self._screen_left,
                    "top": self._screen_top,
                    "width": self._screen_w,
                    "height": self._screen_h,
                    "dpi_scale": self._dpi_scale,
                },
                "base_ear": round(base_ear, 4),
                "neutral_head": {
                    "yaw": round(float(h_med[0]), 4),
                    "pitch": round(float(h_med[1]), 4),
                    "iod": round(max(0.04, float(h_med[2])), 4),
                },
                "samples_per_point": self._samples_per_point,
                "num_points": len(self._points),
            }
            self._result_summary = {
                "ok": True,
                "model_kind": model["kind"],
                "lopo_rms_px": model["lopo_rms_px"],
                "mean_err_px": model["mean_err_px"],
                "x_span_pct": int(round(model["x_span_norm"] * 100)),
                "y_span_pct": int(round(model["y_span_norm"] * 100)),
                "message": (
                    f"Saved ({model['kind']}) • Avg err {model['mean_err_px']} px • "
                    f"Reach {int(round(model['x_span_norm']*100))}%×{int(round(model['y_span_norm']*100))}%"
                ),
            }
            self._result_until = now + 1.6
            return profile


# ── Independent Iris-Based Eye Tracking Mode ─────────────────────────────────

class EyeTrackingMode(BaseTrackingMode):
    """Genuine iris-based Eye Tracking with fullscreen 16-pt calibration & persistent profiles."""

    mode_name = "eye"

    def __init__(self, player: Any = None, calibration_path: Path = _DEFAULT_CAL_FILE) -> None:
        self._player = player
        self._cal_path = Path(calibration_path)
        self._landmarker = None
        self._mp = None
        self._cfg: dict[str, Any] = load_eye_config()
        self._stabilizer = AdaptivePrecisionCursorEngine(self._build_profile(self._cfg))

        # Pre-filter raw iris features gently (removes 1-px webcam quantization before poly2 mapping)
        self._iris_fx = OneEuroFilter1D(min_cutoff=0.90, beta=2.2, d_cutoff=1.2)
        self._iris_fy = OneEuroFilter1D(min_cutoff=0.90, beta=2.2, d_cutoff=1.2)
        self._lid_fy = OneEuroFilter1D(min_cutoff=0.75, beta=1.5, d_cutoff=1.0)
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
            num_points=int(self._cfg.get("calibration_points", 16)),
            samples_per_point=int(self._cfg.get("calibration_samples", 14)),
        )
        self._profile_data: Optional[dict[str, Any]] = None
        self._calibrated: bool = False
        self._had_cal_overlay_open: bool = False
        self._pending_open_cal_overlay: bool = False
        self._last_cal_warning: str = ""

        # Preserved features: blink-to-desktop & desktop-only double-click
        self._desktop_blink = BilateralBlinkDesktopDetector(hold_s=0.20, cooldown_s=2.5)
        self._blink_freeze_until: float = 0.0
        self._blink_count: int = 0
        self._in_blink: bool = False

        # Tracking loss & visibility monitoring
        self._last_seen_eyes: float = 0.0
        self._last_cursor_xy: Optional[tuple[int, int]] = None
        self._last_filt_uv: tuple[float, float] = (0.5, 0.5)
        self._dwell_lock_active: bool = False
        self._dwell_anchor_checked: Optional[tuple[int, int]] = None
        self._dwell_is_desktop_icon: bool = False
        self._low_conf_streak: int = 0
        self._visibility_warning: str = ""
        self._display_bounds: dict[str, Any] = get_eye_display_bounds(bool(self._cfg.get("multi_monitor", False)))
        self._lat_hist: collections.deque[float] = collections.deque(maxlen=120)

    @staticmethod
    def _build_profile(cfg: dict[str, Any]) -> PrecisionFilterProfile:
        """Tuned for rock-steady fixation + instant intentional eye saccades."""
        return PrecisionFilterProfile(
            min_cutoff=float(cfg.get("min_cutoff", 0.25)),
            beta=float(cfg.get("beta", 1.80)),
            d_cutoff=float(cfg.get("d_cutoff", 1.0)),
            smoothing_strength=float(cfg.get("smoothing_strength", 0.24)),
            deadzone_enter_px=float(cfg.get("deadzone_enter_px", 4.8)),
            deadzone_exit_px=float(cfg.get("deadzone_exit_px", 9.5)),
            outlier_jump_norm=0.42,    # allow genuine eye saccades (25-40% screen) immediately
            max_jump_norm=0.95,        # only reject impossible single-frame teleport glitches
            precision_vel_norm=0.14,
            precision_min_gain=0.35,
            max_step_px=380.0,         # fast crisp saccade catchup while 60 Hz loop glides smoothly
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

    def initialize(self, display_metrics: dict[str, Any]) -> None:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        self._mp = mp
        self.reload_config()
        self._display_bounds = get_eye_display_bounds(bool(self._cfg.get("multi_monitor", False)))

        model_path = ensure_face_model()
        options = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model_path), cpu_num_threads=2),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            min_face_detection_confidence=0.50,
            min_face_presence_confidence=0.50,
            min_tracking_confidence=0.50,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=False,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(options)

        # Auto-restore previously validated calibration profile when available & compatible
        saved = load_gaze_calibration(self._cal_path)
        if saved is not None:
            self._profile_data = saved
            self._calibrated = True
            self._desktop_blink.set_baseline(float(saved.get("base_ear", 0.30)))
            m = saved["model"]
            print(
                f"[EyeTracking] Restored saved calibration ({m.get('kind')}, "
                f"err={m.get('mean_err_px')}px, reach={int(round(m.get('x_span_norm',0)*100))}%x"
                f"{int(round(m.get('y_span_norm',0)*100))}%)"
            )
        elif bool(self._cfg.get("auto_calibrate_if_missing", True)):
            # Defer overlay emit until first process_frame() so CameraTrackingManager.is_running("eye") is True
            self.calibrator.start(self._display_bounds)
            self._pending_open_cal_overlay = True

    def reload_config(self) -> None:
        cfg = load_eye_config()
        self._cfg = cfg
        self._display_bounds = get_eye_display_bounds(bool(cfg.get("multi_monitor", False)))
        self._stabilizer.configure(
            min_cutoff=cfg.get("min_cutoff", 0.25),
            beta=cfg.get("beta", 1.80),
            d_cutoff=cfg.get("d_cutoff", 1.0),
            smoothing_strength=cfg.get("smoothing_strength", 0.24),
            deadzone_enter_px=cfg.get("deadzone_enter_px", 4.8),
            deadzone_exit_px=cfg.get("deadzone_exit_px", 9.5),
        )
        self._dwell.configure(
            dwell_time_s=cfg.get("dwell_time_s", 0.75),
            radius_px=cfg.get("dwell_radius_px", 34.0),
            rearm_px=cfg.get("dwell_rearm_px", 50.0),
            cooldown_s=cfg.get("dwell_cooldown_s", 0.65),
        )
        self.calibrator.configure(
            num_points=int(cfg.get("calibration_points", 16)),
            samples_per_point=int(cfg.get("calibration_samples", 14)),
        )

    def _reset_eye_filters(self) -> None:
        self._iris_fx.reset()
        self._iris_fy.reset()
        self._lid_fy.reset()

    def recalibrate(self) -> str:
        """Start fullscreen 16-point (or 9-point) iris calibration.

        Preserves the previous valid saved calibration if cancelled or validation fails!
        """
        self._display_bounds = get_eye_display_bounds(bool(self._cfg.get("multi_monitor", False)))
        self.calibrator.start(self._display_bounds)
        self._reset_eye_filters()
        self._dwell.reset_countdown(clear_rearm=True)
        self._dwell_lock_active = False
        self._pending_open_cal_overlay = True
        self._emit_cal_overlay(True)
        n_pts = int(self._cfg.get("calibration_points", 16))
        n_pts = 9 if n_pts <= 9 else 16
        return (
            f"Fullscreen {n_pts}-point iris calibration started. Keep your head still and "
            "look smoothly at each glowing dot until it fills (press Esc to cancel and keep previous calibration)."
        )

    def skip_calibration(self) -> None:
        """Cancel active calibration cleanly while preserving any previous valid calibration."""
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
        return predict_gaze_uv(model, gx, gy, lid_y)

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
        # Use dynamic eye display bounds (supports multi-monitor + live DPI scaling)
        bm = self._display_bounds
        sw = int(bm["width"])
        sh = int(bm["height"])
        sleft = int(bm.get("left", 0))
        stop = int(bm.get("top", 0))
        dpi_scale = float(bm.get("scale", 1.0))

        # Ensure calibration overlay launches once camera loop is live
        if self._pending_open_cal_overlay and self.calibrator.is_collecting:
            self._pending_open_cal_overlay = False
            self._emit_cal_overlay(True)

        # Quick low-light check (sampled cheaply on 1/8th stride)
        luma = float(frame_bgr[::8, ::8].mean()) if frame_bgr.size else 128.0

        h_f, w_f = frame_bgr.shape[:2]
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
        filt_u, filt_v = self._last_filt_uv
        sx, sy = self._last_cursor_xy or (sleft + sw // 2, stop + sh // 2)
        cal_ui = self.calibrator.get_ui_state()
        cal_status = "CALIBRATED" if self._calibrated else "UNCALIBRATED"
        if luma < 32.0:
            self._visibility_warning = "LOW LIGHTING"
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
            feat = extract_eye_gaze_features(lm)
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
                ear_mean = float(feat["ear_mean"])
                bl, br = self._get_blink_scores(res)
                ear_thr = float(cfg.get("ear_blink_threshold", 0.16))
                bs_thr = float(cfg.get("blendshape_blink_threshold", 0.56))

                # Bilateral blink check: rejects genuine blinks without false-freezing on downward gaze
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

                # Detect noticeable seating/distance shift vs saved calibration
                if self._calibrated and isinstance(self._profile_data, dict) and not self.calibrator.is_collecting:
                    nh = self._profile_data.get("neutral_head") or {}
                    ref_iod = float(nh.get("iod", 0.0))
                    if ref_iod > 0.04 and abs(feat["iod"] - ref_iod) / ref_iod > 0.35:
                        self._visibility_warning = "RECALIBRATE (DISTANCE)"

                # ── Mode A: Fullscreen 16-pt / 9-pt Calibration ────────────────
                if self.calibrator.is_collecting:
                    self._dwell.reset_countdown()
                    self._dwell_lock_active = False
                    fin = self.calibrator.feed_sample(feat, is_blinking, now)
                    cal_ui = self.calibrator.get_ui_state()
                    cal_status = f"CAL {cal_ui.get('step_index',0)+1}/{cal_ui.get('total_steps',16)}"
                    cursor_status = str(cal_ui.get("stability", "CALIBRATING"))
                    stab_status = "CALIBRATING"
                    if fin is not None:
                        if fin.get("ok"):
                            self._profile_data = fin
                            self._calibrated = True
                            self._desktop_blink.set_baseline(float(fin.get("base_ear", 0.30)))
                            saved_ok = save_gaze_calibration(fin, self._cal_path)
                            m = fin["model"]
                            print(
                                f"[EyeTracking] Calibration {'saved' if saved_ok else 'active (unsaved)'}: "
                                f"model={m['kind']} lopo_rms={m['lopo_rms_px']}px mean={m['mean_err_px']}px "
                                f"reach={int(round(m['x_span_norm']*100))}%x{int(round(m['y_span_norm']*100))}%"
                            )
                            self._reset_eye_filters()
                            self._stabilizer.reset(preserve_output=True)
                            self._dwell.reset_countdown(clear_rearm=True)
                        else:
                            print(f"[EyeTracking] Calibration rejected: {fin.get('message')}")
                        cal_ui = self.calibrator.get_ui_state()

                # Close overlay gracefully once brief result card finishes
                elif self._had_cal_overlay_open and not cal_ui.get("active", False):
                    self._emit_cal_overlay(False)

                # ── Mode B: Blink Guard (pins cursor cleanly + bilateral Show Desktop) ─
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

                # ── Mode C: Live Pure-Iris Gaze Cursor Control ─────────────────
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
                    else:
                        ir_x = self._iris_fx.filter(feat["gx"], now)
                        ir_y = self._iris_fy.filter(feat["gy"], now)
                        lid_f = self._lid_fy.filter(feat["lid_y"], now)
                        raw_u, raw_v = self._predict_uv(ir_x, ir_y, lid_f)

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

                        # Early dwell-anchor lock for Close/Min/Max/Restore/tab stability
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

        # Hide overlay safely if user dismissed via Esc and calibration finished
        if self._had_cal_overlay_open and not cal_ui.get("active", False):
            self._emit_cal_overlay(False)

        annotated = None
        if draw_overlay:
            annotated = self._draw_lightweight_overlay(
                frame_bgr, lm,
                conf=conf, ear=ear_mean, blinking=is_blinking,
                cal_status=cal_status, dz_status=dz_status,
                d_prog=d_prog, paused=paused, warning=self._visibility_warning,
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

        cv2.rectangle(vis, (6, 6), (455, 56 if warning else 50), (10, 14, 22), -1)
        tag = "IRIS EYE [PAUSED]" if paused else f"IRIS EYE | {cal_status}"
        sub = f"Conf:{conf:.2f} | EAR:{ear:.2f} | {dz_status} | Dwell:{int(d_prog*100)}%"
        if warning:
            sub += f" | {warning}"
        cv2.putText(vis, tag, (12, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (110, 255, 220), 1, cv2.LINE_AA)
        cv2.putText(vis, sub, (12, 43), cv2.FONT_HERSHEY_SIMPLEX, 0.39, (255, 200, 120) if warning else (200, 230, 255), 1, cv2.LINE_AA)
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
