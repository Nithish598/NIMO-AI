# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/hand_tracking_mode.py — Restored Original Working Minority Hand Gesture Engine (+ 0.5s Dwell).

Restores the exact proven, crisp, repeatable hand-gesture algorithm from ULTRON's original
`actions/gesture_control.py` backup (`hand_face_eye_tracking_20261228_233728`), keeping ONLY:
  - Centralized `InputControlAgent` routing (`move_tracking_cursor`, `tracking_click`, `tracking_scroll`)
  - Centralized single-owner `CameraTrackingManager` (`CAP_DSHOW` + `MJPG 640x480 @ 30 FPS`, zero MSMF stall)
  - Strict Hand / Face / Eye mode isolation (Face & Eye modes completely untouched)
  - Configurable `0.50s` single-fire dwell click (down from original `1.0s`)
  - Direct 1:1 cursor updates (no extra 60 Hz damping lag loop fighting OneEuro!)
"""
from __future__ import annotations

import collections
import math
import platform
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import numpy as np

from core.camera_tracking_manager import (
    BaseTrackingMode,
    _get_thread_uia,
    _is_desktop_surface_point,
    is_desktop_icon_at as _is_desktop_icon_at,
)
from core.precision_cursor_filter import OneEuroFilter1D, PrecisionDwellController

_OS = platform.system()
_WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if _OS == "Windows" else {}

_BASE_DIR = Path(__file__).resolve().parent.parent
_HAND_MODEL_PATH = _BASE_DIR / "config" / "models" / "hand_landmarker.task"
_DIAG_LOG_PATH = _BASE_DIR / "memory" / "hand_tracking_diag.log"
_HAND_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
)

_HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20), (0, 17),
)

_GESTURE_LABELS = {
    "NONE":                    ("HAND STANDBY",     "No hand in frame"),
    "TRACKING":                ("POSE STANDBY",     "Show index finger to move cursor"),
    "CURSOR_MOVE":             ("PALM CURSOR",      "Move whole hand | Hold still 0.5s to click"),
    "DWELL_CLICK":             ("CLICKED",          "0.5s dwell click executed"),
    "DESKTOP_DOUBLE_CLICK":    ("DESKTOP 2x CLICK", "Opened desktop app (double-click)"),
    "TWO_FINGER_DOUBLE_CLICK": ("DOUBLE CLICK",     "Two-finger double-click (300ms hold)"),
    "TWO_FINGER_SCROLL":       ("SCROLLING",        "Two-finger + thumb scroll"),
    "OPEN_PALM":               ("OPEN PALM",        "Show Desktop"),
    "CLOSED_FIST":             ("CLOSED FIST",      "Lock Windows"),
    "THUMB_UP":                ("THUMB UP",         "Volume +"),
    "THUMB_DOWN":              ("THUMB DOWN",       "Volume -"),
    "SWIPE_RIGHT":             ("SWIPE RIGHT",      "Next Track"),
    "SWIPE_LEFT":              ("SWIPE LEFT",       "Previous Track"),
}

_HOLD_FRAMES = {
    "OPEN_PALM":               10,
    "CLOSED_FIST":             24,
    "THUMB_UP":                5,
    "THUMB_DOWN":              5,
    "TWO_FINGER_DOUBLE_CLICK": 2,
}
_HOLD_SECONDS = {"TWO_FINGER_DOUBLE_CLICK": 0.30}
_DISCRETE_ONCE = {"OPEN_PALM", "CLOSED_FIST", "TWO_FINGER_DOUBLE_CLICK"}


def ensure_hand_model() -> Path:
    if _HAND_MODEL_PATH.exists() and _HAND_MODEL_PATH.stat().st_size > 1_000_000:
        return _HAND_MODEL_PATH
    _HAND_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(_HAND_MODEL_URL, _HAND_MODEL_PATH)
    return _HAND_MODEL_PATH


def load_hand_config() -> dict[str, Any]:
    try:
        from memory.config_manager import get_gesture_config
        return get_gesture_config()
    except Exception:
        return {
            "cursor_speed": 1.15,
            "smoothing_strength": 0.44,
            "min_cutoff": 0.30,
            "beta": 1.8,
            "d_cutoff": 1.0,
            "deadzone_enter_px": 5.0,
            "deadzone_exit_px": 9.5,
            "outlier_jump_norm": 0.14,
            "max_jump_norm": 0.35,
            "roi_x_min": 0.19,
            "roi_x_max": 0.78,
            "roi_y_min": 0.24,
            "roi_y_max": 0.78,
            "dwell_time_s": 0.50,
            "dwell_settle_s": 0.08,
            "dwell_radius_px": 26.0,
            "dwell_rearm_px": 42.0,
            "dwell_cooldown_s": 0.55,
            "scroll_speed": 42.0,
            "gesture_cooldown": 1.2,
            "mirror_horizontal": True,
            "debug_overlay": True,
            "camera_index": 0,
        }


# ── Exact Original Working CursorStabilizer ──────────────────────────────────

class OriginalCursorStabilizer:
    """Exact proven 4-stage stabilizer from ULTRON's original Minority gesture_control.py."""

    def __init__(self, cfg: Optional[dict[str, Any]] = None) -> None:
        c = cfg or load_hand_config()
        self._fx = OneEuroFilter1D(c.get("min_cutoff", 0.30), c.get("beta", 1.8), c.get("d_cutoff", 1.0))
        self._fy = OneEuroFilter1D(c.get("min_cutoff", 0.30), c.get("beta", 1.8), c.get("d_cutoff", 1.0))
        self._prev_raw: Optional[tuple[float, float]] = None
        self._pending_outlier: Optional[tuple[float, float]] = None
        self._ema_xy: Optional[tuple[float, float]] = None
        self._last_t: Optional[float] = None
        self._locked: bool = False
        self._lock_px: Optional[tuple[int, int]] = None
        self._last_cand_px: Optional[tuple[int, int]] = None
        self._still_frames: int = 0

    def configure(self, cfg: dict[str, Any]) -> None:
        self._fx.configure(
            float(cfg.get("min_cutoff", 0.30)),
            float(cfg.get("beta", 1.8)),
            float(cfg.get("d_cutoff", 1.0)),
        )
        self._fy.configure(
            float(cfg.get("min_cutoff", 0.30)),
            float(cfg.get("beta", 1.8)),
            float(cfg.get("d_cutoff", 1.0)),
        )

    def reset(self) -> None:
        self._fx.reset()
        self._fy.reset()
        self._prev_raw = None
        self._pending_outlier = None
        self._ema_xy = None
        self._last_t = None
        self._locked = False
        self._lock_px = None
        self._last_cand_px = None
        self._still_frames = 0

    def update(
        self,
        raw_u: float,
        raw_v: float,
        screen_w: int,
        screen_h: int,
        cfg: dict[str, Any],
        now: float,
        *,
        screen_left: int = 0,
        screen_top: int = 0,
    ) -> dict[str, Any]:
        outlier_thr = float(cfg.get("outlier_jump_norm", 0.14))
        max_jump = float(cfg.get("max_jump_norm", 0.35))
        smooth_str = max(0.0, min(1.0, float(cfg.get("smoothing_strength", 0.44))))
        enter_px = max(0.5, float(cfg.get("deadzone_enter_px", 5.0)))
        exit_px = max(enter_px + 0.5, float(cfg.get("deadzone_exit_px", 9.5)))

        dt = 0.033 if self._last_t is None else max(1e-3, min(0.25, now - self._last_t))
        self._last_t = now

        # Stage 1: Single-frame spike guard (never freezes continuous rapid motion)
        outlier_rejected = False
        u, v = float(raw_u), float(raw_v)
        if self._prev_raw is not None:
            jump = math.hypot(u - self._prev_raw[0], v - self._prev_raw[1])
            if jump > outlier_thr:
                if self._pending_outlier is None:
                    self._pending_outlier = (u, v)
                    u, v = self._prev_raw
                    outlier_rejected = True
                else:
                    self._pending_outlier = None
                    if jump > max_jump and jump > 1e-6:
                        scale = max_jump / jump
                        u = max(0.0, min(1.0, self._prev_raw[0] + (u - self._prev_raw[0]) * scale))
                        v = max(0.0, min(1.0, self._prev_raw[1] + (v - self._prev_raw[1]) * scale))
            else:
                self._pending_outlier = None
        self._prev_raw = (u, v)

        # Stage 2: Exact original adaptive One Euro Filter
        oe_u = self._fx.filter(u, now)
        oe_v = self._fy.filter(v, now)

        # Stage 3: Light velocity-adaptive EMA (bypassed when smoothing_strength <= 0.01)
        if self._ema_xy is None or smooth_str <= 0.01:
            vel = 0.0 if self._ema_xy is None else math.hypot(oe_u - self._ema_xy[0], oe_v - self._ema_xy[1]) / dt
            self._ema_xy = (oe_u, oe_v)
        else:
            vel = math.hypot(oe_u - self._ema_xy[0], oe_v - self._ema_xy[1]) / dt
            alpha_min = max(0.35, 1.0 - smooth_str * 0.55)
            alpha = min(1.0, alpha_min + (1.0 - alpha_min) * min(1.0, vel / 0.22))
            self._ema_xy = (
                alpha * oe_u + (1.0 - alpha) * self._ema_xy[0],
                alpha * oe_v + (1.0 - alpha) * self._ema_xy[1],
            )

        filt_u = max(0.0, min(1.0, self._ema_xy[0]))
        filt_v = max(0.0, min(1.0, self._ema_xy[1]))
        cand_sx = max(screen_left, min(screen_left + screen_w - 1, screen_left + int(round(filt_u * max(1, screen_w - 1)))))
        cand_sy = max(screen_top, min(screen_top + screen_h - 1, screen_top + int(round(filt_v * max(1, screen_h - 1)))))

        # Stage 4: Micro-jitter-only Hysteretic Dead-Zone
        if self._lock_px is None:
            self._lock_px = (cand_sx, cand_sy)
            self._last_cand_px = (cand_sx, cand_sy)
            self._locked = False
            self._still_frames = 0
            dz_status = "ACTIVE"
        elif self._locked:
            dist_lock = math.hypot(cand_sx - self._lock_px[0], cand_sy - self._lock_px[1])
            if dist_lock > exit_px or vel > 0.115:
                self._locked = False
                self._still_frames = 0
                self._lock_px = (cand_sx, cand_sy)
                dz_status = "ACTIVE"
            else:
                dz_status = "OUTLIER" if outlier_rejected else "LOCKED"
        else:
            step_px = (
                math.hypot(cand_sx - self._last_cand_px[0], cand_sy - self._last_cand_px[1])
                if self._last_cand_px is not None
                else 999.0
            )
            if step_px < enter_px and vel < 0.080:
                self._still_frames += 1
            else:
                self._still_frames = 0

            if self._still_frames >= 3:
                self._locked = True
                dz_status = "LOCKED"
            else:
                self._lock_px = (cand_sx, cand_sy)
                dz_status = "OUTLIER" if outlier_rejected else "ACTIVE"

        self._last_cand_px = (cand_sx, cand_sy)
        out_sx, out_sy = self._lock_px
        return {
            "screen_xy": (out_sx, out_sy),
            "filtered_norm_xy": (filt_u, filt_v),
            "velocity": vel,
            "deadzone_status": dz_status,
            "locked": self._locked,
        }


# Backward-compatible aliases
ComfortableDirectCursorEngine = OriginalCursorStabilizer
AirTrackpadCursorEngine = OriginalCursorStabilizer


# ── Exact Original Working Landmark Geometry & Gesture Classification ────────

def _dist2d(a, b) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def _dist3d(a, b) -> float:
    az = float(getattr(a, "z", 0.0)) * 0.5
    bz = float(getattr(b, "z", 0.0)) * 0.5
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (az - bz) ** 2)


def _joint_angle_deg(a, b, c) -> float:
    v1x, v1y, v1z = a.x - b.x, a.y - b.y, float(getattr(a, "z", 0.0)) * 0.5 - float(getattr(b, "z", 0.0)) * 0.5
    v2x, v2y, v2z = c.x - b.x, c.y - b.y, float(getattr(c, "z", 0.0)) * 0.5 - float(getattr(b, "z", 0.0)) * 0.5
    n1 = math.sqrt(v1x * v1x + v1y * v1y + v1z * v1z)
    n2 = math.sqrt(v2x * v2x + v2y * v2y + v2z * v2z)
    if n1 < 1e-6 or n2 < 1e-6:
        return 0.0
    cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y + v1z * v2z) / (n1 * n2)))
    return math.degrees(math.acos(cos_a))


def compute_finger_states(lm) -> dict[str, Any]:
    """Exact original working Minority finger-state classifier & rigid 5-point palm center."""
    wrist = lm[0]
    hand_scale = max(1e-4, _dist3d(wrist, lm[9]))
    palm_size = max(1e-4, _dist2d(wrist, lm[9]))

    def _is_extended(mcp_i: int, pip_i: int, tip_i: int) -> bool:
        if _dist3d(lm[tip_i], lm[mcp_i]) <= hand_scale * 0.42:
            return False
        wrist_ratio = _dist3d(lm[tip_i], wrist) > _dist3d(lm[pip_i], wrist) * 1.06
        mcp_ratio = _dist3d(lm[tip_i], lm[mcp_i]) > _dist3d(lm[pip_i], lm[mcp_i]) * 1.04
        straight = _joint_angle_deg(lm[mcp_i], lm[pip_i], lm[tip_i]) > 120.0
        return (wrist_ratio and mcp_ratio) or (
            straight and _dist3d(lm[tip_i], wrist) > _dist3d(lm[mcp_i], wrist) * 1.12
        )

    index_ext = _is_extended(5, 6, 8)
    middle_up = _is_extended(9, 10, 12)
    ring_up = _is_extended(13, 14, 16)
    pinky_up = _is_extended(17, 18, 20)

    index_pointing = (
        not middle_up and not ring_up and not pinky_up
        and _dist3d(lm[8], wrist) > _dist3d(lm[12], wrist) * 1.08
        and _dist3d(lm[8], lm[5]) > hand_scale * 0.35
    )
    index_up = index_ext or index_pointing
    middle_scroll_ok = (
        middle_up
        and _dist3d(lm[12], lm[9]) > hand_scale * 0.55
        and _dist3d(lm[12], wrist) > _dist3d(lm[10], wrist) * 1.08
    )

    thumb_angle = _joint_angle_deg(lm[1], lm[2], lm[4])
    thumb_out = (
        (_dist3d(lm[4], lm[17]) > _dist3d(lm[3], lm[17]) * 1.06
         and _dist3d(lm[4], lm[9]) > hand_scale * 0.52)
        or (thumb_angle > 142.0 and _dist3d(lm[4], lm[5]) > hand_scale * 0.42)
    )
    thumb_dx = lm[4].x - lm[2].x
    thumb_dy = lm[4].y - lm[2].y
    thumb_vertical = abs(thumb_dy) > abs(thumb_dx) * 1.10 and abs(thumb_dy) > hand_scale * 0.34
    thumb_up = thumb_out and thumb_vertical and thumb_dy < 0
    thumb_down = thumb_out and thumb_vertical and thumb_dy > 0
    thumb_folded = not thumb_out and not thumb_up and not thumb_down

    cursor_pose = (
        index_up
        and not middle_scroll_ok
        and not ring_up
        and not pinky_up
    )

    # Exact original rigid multi-landmark palm center (wrist 0 + MCP knuckles 5, 9, 13, 17)
    palm_x = (lm[0].x + lm[5].x + lm[9].x + lm[13].x + lm[17].x) / 5.0
    palm_y = (lm[0].y + lm[5].y + lm[9].y + lm[13].y + lm[17].y) / 5.0

    closed_fist_tight = (
        not index_up and not middle_up and not ring_up and not pinky_up
        and not thumb_up and not thumb_down and not thumb_out
        and _dist2d(lm[8], lm[5]) < palm_size * 0.65
        and _dist2d(lm[12], lm[9]) < palm_size * 0.65
        and _dist2d(lm[16], lm[13]) < palm_size * 0.65
        and _dist2d(lm[20], lm[17]) < palm_size * 0.65
        and _dist2d(lm[8], wrist) < _dist2d(lm[6], wrist) * 1.08
    )

    return {
        "palm_size": float(palm_size),
        "index_up": index_up,
        "middle_up": middle_up,
        "middle_scroll_ok": middle_scroll_ok,
        "ring_up": ring_up,
        "pinky_up": pinky_up,
        "thumb_out": thumb_out,
        "thumb_up": thumb_up,
        "thumb_down": thumb_down,
        "thumb_folded": thumb_folded,
        "cursor_pose": cursor_pose,
        "closed_fist_tight": closed_fist_tight,
        "palm_x": float(palm_x),
        "palm_y": float(palm_y),
        "palm_xy": (float(palm_x), float(palm_y)),
        "anchor_xy": (float(palm_x), float(palm_y)),
        "index_tip": (float(lm[8].x), float(lm[8].y)),
        "scroll_y": (lm[8].y + lm[12].y) * 0.5,
    }


def classify_static_gesture(states: dict[str, Any]) -> str:
    """Exact original discrete pose & whole-hand palm cursor classifier."""
    i, m, r, p = states["index_up"], states["middle_up"], states["ring_up"], states["pinky_up"]

    if i and m and r and p and states["thumb_out"]:
        return "OPEN_PALM"

    if not m and not r and not p:
        if states["thumb_up"] and not i:
            return "THUMB_UP"
        if states["thumb_down"] and not i:
            return "THUMB_DOWN"
        if states.get("closed_fist_tight", False):
            return "CLOSED_FIST"

    if i and states.get("middle_scroll_ok", m) and not r and not p:
        if states.get("thumb_folded", not states["thumb_out"]):
            return "TWO_FINGER_DOUBLE_CLICK"
        return "TWO_FINGER_SCROLL"

    if states.get("cursor_pose", False):
        return "CURSOR_MOVE"

    return "TRACKING"


def detect_dynamic_swipe(history: collections.deque, states: dict[str, Any], now: float) -> str:
    ext_count = sum((states["index_up"], states["middle_up"], states["ring_up"], states["pinky_up"]))
    if ext_count < 3:
        history.clear()
        return "NONE"
    history.append((states["palm_x"], states["palm_y"], now))
    if len(history) < 4:
        return "NONE"
    old_x, old_y, old_t = history[0]
    cur_x, cur_y, cur_t = history[-1]
    dt = cur_t - old_t
    if 0.08 <= dt <= 0.38:
        dx = cur_x - old_x
        dy = cur_y - old_y
        speed = dx / dt
        if abs(dx) >= 0.18 and abs(dx) > abs(dy) * 1.7:
            if speed > 0.65:
                history.clear()
                return "SWIPE_RIGHT"
            if speed < -0.65:
                history.clear()
                return "SWIPE_LEFT"
    return "NONE"


def normalize_to_roi(nx: float, ny: float, cfg: dict[str, Any]) -> tuple[float, float]:
    """Exact original fixed ROI coordinate mapping (100% repeatable muscle memory)."""
    x_min = float(cfg.get("roi_x_min", 0.19))
    x_max = max(x_min + 0.15, float(cfg.get("roi_x_max", 0.78)))
    y_min = float(cfg.get("roi_y_min", 0.24))
    y_max = max(y_min + 0.15, float(cfg.get("roi_y_max", 0.78)))
    speed = float(cfg.get("cursor_speed", 1.15))
    if not bool(cfg.get("mirror_horizontal", True)):
        nx = 1.0 - nx
    u = (nx - x_min) / (x_max - x_min)
    v = (ny - y_min) / (y_max - y_min)
    u = 0.5 + (u - 0.5) * speed
    v = 0.5 + (v - 0.5) * speed
    return max(0.0, min(1.0, u)), max(0.0, min(1.0, v))


def roi_to_cam_xy(u: float, v: float, cfg: dict[str, Any]) -> tuple[float, float]:
    x_min = float(cfg.get("roi_x_min", 0.19))
    x_max = max(x_min + 0.15, float(cfg.get("roi_x_max", 0.78)))
    y_min = float(cfg.get("roi_y_min", 0.24))
    y_max = max(y_min + 0.15, float(cfg.get("roi_y_max", 0.78)))
    speed = max(0.1, float(cfg.get("cursor_speed", 1.15)))
    cu = 0.5 + (u - 0.5) / speed
    cv = 0.5 + (v - 0.5) / speed
    return max(0.0, min(1.0, x_min + cu * (x_max - x_min))), max(0.0, min(1.0, y_min + cv * (y_max - y_min)))


# ── Preserved System Gesture Actions ─────────────────────────────────────────

def _action_show_desktop() -> None:
    try:
        from actions.computer_control import _hotkey
        if _OS == "Windows":
            _hotkey("win", "d")
            return
    except Exception:
        pass
    try:
        import pyautogui
        pyautogui.hotkey("win", "d")
    except Exception:
        pass


def _action_lock_workstation() -> None:
    if _OS == "Windows":
        try:
            subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"], **_WIN_HIDE)
        except Exception:
            pass


def _action_volume_up() -> None:
    try:
        from actions.computer_settings import volume_up
        volume_up()
    except Exception:
        pass


def _action_volume_down() -> None:
    try:
        from actions.computer_settings import volume_down
        volume_down()
    except Exception:
        pass


def _action_next_track() -> None:
    try:
        from actions.media_controller import media_next
        media_next()
    except Exception:
        pass


def _action_prev_track() -> None:
    try:
        from actions.media_controller import media_prev
        media_prev()
    except Exception:
        pass


class _SpatialActionGate:
    """Exact original hold verification, release debounce, and cooldowns."""

    def __init__(self, base_cooldown: float = 1.2, on_fire: Optional[Callable[[str], None]] = None) -> None:
        self.base_cooldown = float(base_cooldown)
        self._on_fire = on_fire
        self._last_fire: dict[str, float] = {}
        self._hold_name: str = ""
        self._hold_count: int = 0
        self._hold_start_t: float = 0.0
        self._armed: dict[str, bool] = {k: True for k in _DISCRETE_ONCE}
        self._release_frames: dict[str, int] = {"TWO_FINGER_DOUBLE_CLICK": 0}

    def reset_hold(self, hard: bool = False) -> None:
        self._hold_name = ""
        self._hold_count = 0
        self._hold_start_t = 0.0
        for k in self._armed:
            if k == "TWO_FINGER_DOUBLE_CLICK":
                if hard:
                    self._armed[k] = True
                    self._release_frames[k] = 0
                elif not self._armed[k]:
                    self._release_frames[k] = self._release_frames.get(k, 0) + 1
                    if self._release_frames[k] >= 3:
                        self._armed[k] = True
                        self._release_frames[k] = 0
            else:
                self._armed[k] = True

    def _cooldown_for(self, gesture: str) -> float:
        if gesture == "CLOSED_FIST":
            return max(10.0, self.base_cooldown)
        if gesture == "TWO_FINGER_DOUBLE_CLICK":
            return max(0.85, self.base_cooldown)
        if gesture in ("THUMB_UP", "THUMB_DOWN"):
            return 0.45
        if gesture in ("SWIPE_LEFT", "SWIPE_RIGHT"):
            return max(0.9, self.base_cooldown)
        return max(2.0, self.base_cooldown)

    def try_dynamic(self, gesture: str, now: float, input_agent: Any) -> bool:
        if now - self._last_fire.get(gesture, 0.0) < self._cooldown_for(gesture):
            return False
        self._last_fire[gesture] = now
        self._dispatch(gesture, input_agent)
        return True

    def process_static(self, gesture: str, now: float, input_agent: Any) -> bool:
        for k in self._armed:
            if gesture != k:
                if k == "TWO_FINGER_DOUBLE_CLICK":
                    if not self._armed[k]:
                        self._release_frames[k] = self._release_frames.get(k, 0) + 1
                        if self._release_frames[k] >= 3:
                            self._armed[k] = True
                            self._release_frames[k] = 0
                else:
                    self._armed[k] = True
            elif k in self._release_frames:
                self._release_frames[k] = 0

        if gesture not in _HOLD_FRAMES:
            self._hold_name = ""
            self._hold_count = 0
            self._hold_start_t = 0.0
            return False

        if gesture == self._hold_name:
            self._hold_count += 1
        else:
            self._hold_name = gesture
            self._hold_count = 1
            self._hold_start_t = now

        if self._hold_count < _HOLD_FRAMES[gesture]:
            return False
        min_dur = _HOLD_SECONDS.get(gesture, 0.0)
        if min_dur > 0.0 and (now - self._hold_start_t) < min_dur:
            return False
        if gesture in _DISCRETE_ONCE and not self._armed.get(gesture, True):
            return False
        if now - self._last_fire.get(gesture, 0.0) < self._cooldown_for(gesture):
            return False

        self._last_fire[gesture] = now
        if gesture in _DISCRETE_ONCE:
            self._armed[gesture] = False
            if gesture in self._release_frames:
                self._release_frames[gesture] = 0
        self._dispatch(gesture, input_agent)
        return True

    def _dispatch(self, gesture: str, input_agent: Any) -> None:
        if self._on_fire:
            try:
                self._on_fire(gesture)
            except Exception:
                pass
        if gesture == "OPEN_PALM":
            _action_show_desktop()
        elif gesture == "CLOSED_FIST":
            _action_lock_workstation()
        elif gesture == "TWO_FINGER_DOUBLE_CLICK":
            input_agent.tracking_click("left", double=True)
        elif gesture == "THUMB_UP":
            _action_volume_up()
        elif gesture == "THUMB_DOWN":
            _action_volume_down()
        elif gesture == "SWIPE_RIGHT":
            _action_next_track()
        elif gesture == "SWIPE_LEFT":
            _action_prev_track()


class _HandDiagLogger:
    """Zero-stall background transition logger -> memory/hand_tracking_diag.log (512 KB cap)."""

    def __init__(self, path: Path = _DIAG_LOG_PATH) -> None:
        self._path = path
        self._buf: collections.deque[str] = collections.deque(maxlen=256)
        self._buf_lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._wake_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_key: Optional[tuple] = None
        self._last_write: float = 0.0
        self._perf: tuple[float, float, float] = (0.0, 0.0, 0.0)

    def _ensure_writer(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop_ev.clear()
            self._thread = threading.Thread(target=self._writer_loop, name="HandDiagWriter", daemon=True)
            self._thread.start()

    def _writer_loop(self) -> None:
        while not self._stop_ev.is_set():
            self._wake_ev.wait(timeout=0.5)
            self._wake_ev.clear()
            self.flush()
        self.flush()

    def flush(self) -> None:
        with self._buf_lock:
            if not self._buf:
                return
            chunk = "".join(self._buf)
            self._buf.clear()
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if self._path.exists() and self._path.stat().st_size > 524_288:
                raw = self._path.read_text(encoding="utf-8", errors="ignore")
                self._path.write_text(raw[-131_072:], encoding="utf-8")
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(chunk)
        except Exception:
            pass

    def close(self) -> None:
        self._stop_ev.set()
        self._wake_ev.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None
        self.flush()

    def set_perf(self, cap_fps: float, inf_fps: float, lat_ms: float) -> None:
        self._perf = (float(cap_fps), float(inf_fps), float(lat_ms))

    def log(
        self,
        now: float,
        *,
        det: bool,
        gesture: str,
        conf: float,
        palm: tuple[float, float],
        cur: tuple[int, int],
        dwell_status: str,
        extra: str = "",
    ) -> None:
        key = (det, gesture, dwell_status if dwell_status in ("CLICKED", "REARM_WAIT") else "NORM")
        if key == self._last_key and (now - self._last_write) < 2.0:
            return
        self._last_key = key
        self._last_write = now
        cap_fps, inf_fps, lat_ms = self._perf
        ts_str = time.strftime("%H:%M:%S")
        line = (
            f"{ts_str} det={int(det)} g={gesture} c={conf:.2f} "
            f"palm=({palm[0]:.3f},{palm[1]:.3f}) cur=({cur[0]},{cur[1]}) "
            f"dw={dwell_status} cap={cap_fps:.1f} inf={inf_fps:.1f} lat={lat_ms:.1f}ms"
            + (f" {extra}" if extra else "")
            + "\n"
        )
        self._ensure_writer()
        with self._buf_lock:
            self._buf.append(line)
        self._wake_ev.set()


class HandTrackingMode(BaseTrackingMode):
    """Restored original working Minority Hand Gesture Engine (direct 1:1 cursor + 0.5s dwell)."""

    mode_name = "hand"

    def __init__(self, player: Any = None, on_gesture: Optional[Callable[[str], None]] = None) -> None:
        self._player = player
        self._on_gesture = on_gesture
        self._landmarker = None
        self._mp = None
        self._cfg: dict[str, Any] = load_hand_config()
        self._stabilizer = OriginalCursorStabilizer(self._cfg)
        self._dwell = PrecisionDwellController(
            dwell_time_s=self._cfg.get("dwell_time_s", 0.50),
            settle_s=self._cfg.get("dwell_settle_s", 0.08),
            radius_px=self._cfg.get("dwell_radius_px", 26.0),
            rearm_px=self._cfg.get("dwell_rearm_px", 42.0),
            cooldown_s=self._cfg.get("dwell_cooldown_s", 0.55),
            max_vel_norm=1.25,
        )
        self._gate = _SpatialActionGate(self._cfg.get("gesture_cooldown", 1.2), on_fire=self._notify_gesture)
        self._diag = _HandDiagLogger()
        self._swipe_hist: collections.deque = collections.deque(maxlen=10)
        self._last_seen_hand: float = 0.0
        self._last_cursor_move_t: float = 0.0
        self._exit_pose_name: str = ""
        self._exit_pose_count: int = 0
        self._last_cursor_xy: Optional[tuple[int, int]] = None
        self._last_filt_uv: tuple[float, float] = (0.5, 0.5)
        self._suppress_until: float = 0.0
        self._last_scroll_y: Optional[float] = None
        self._scroll_accum: float = 0.0
        self._prev_palm: Optional[tuple[float, float, float]] = None
        self._last_ui_mode: str = ""
        self._last_hud_pub_t: float = 0.0
        self._last_hud_key: tuple[str, str] = ("", "")
        self._mp_rgb: Optional[np.ndarray] = None
        self._idle_frame_skip: int = 0
        self._dwell_anchor_checked: Optional[tuple[int, int]] = None
        self._dwell_is_desktop_icon: bool = False
        self._last_action_name: str = "NONE"
        self._last_action_detail: str = ""
        self._last_action_time: float = 0.0
        self._ws_cal_msg: str = "Original fixed ROI active (0.16..0.84 x 0.16..0.80)."

    def record_perf(self, cap_fps: float, inf_fps: float, lat_ms: float) -> None:
        self._diag.set_perf(cap_fps, inf_fps, lat_ms)

    def _notify_gesture(self, gesture: str) -> None:
        self._last_action_time = time.time()
        lbl, det = _GESTURE_LABELS.get(gesture, (gesture, ""))
        self._last_action_name = lbl
        self._last_action_detail = det
        if self._on_gesture:
            try:
                self._on_gesture(gesture)
            except Exception:
                pass

    def _publish_hud(self, gesture: str, detail: str = "", *, force: bool = False) -> None:
        lbl, def_det = _GESTURE_LABELS.get(gesture, (gesture, ""))
        fin = detail or def_det
        self._last_action_name = lbl
        self._last_action_detail = fin
        key = (lbl, fin)
        now_t = time.monotonic()
        # Prevent full-screen 1920x1080 PyQt6 HudCanvas repaints from starving the GUI thread
        if not force and key == self._last_hud_key:
            return
        if not force and (now_t - self._last_hud_pub_t) < 0.14 and gesture == "CURSOR_MOVE":
            return
        self._last_hud_key = key
        self._last_hud_pub_t = now_t
        if self._player is not None:
            try:
                if hasattr(self._player, "set_gesture_status"):
                    self._player.set_gesture_status(lbl, fin, active=True)
            except Exception:
                pass

    def initialize(self, display_metrics: dict[str, Any]) -> None:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        self._mp = mp
        model_path = ensure_hand_model()
        # Strict detection against false ghosts, relaxed tracking/presence so top-edge Close/Max/Min
        # doesn't drop to det=0 and trigger heavy full-frame palm re-detection every other frame.
        self._landmarker = vision.HandLandmarker.create_from_options(
            vision.HandLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=str(model_path), cpu_num_threads=2),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=1,
                min_hand_detection_confidence=0.55,
                min_hand_presence_confidence=0.36,
                min_tracking_confidence=0.34,
            )
        )
        self.reload_config()

    def reload_config(self) -> None:
        cfg = load_hand_config()
        self._cfg = cfg
        self._stabilizer.configure(cfg)
        self._dwell.configure(
            dwell_time_s=cfg.get("dwell_time_s", 0.50),
            settle_s=cfg.get("dwell_settle_s", 0.08),
            radius_px=cfg.get("dwell_radius_px", 26.0),
            rearm_px=cfg.get("dwell_rearm_px", 42.0),
            cooldown_s=cfg.get("dwell_cooldown_s", 0.55),
            max_vel_norm=1.25,
        )
        self._gate.base_cooldown = float(cfg.get("gesture_cooldown", 1.2))

    # Compatibility hooks kept for ui.py GestureCalibrationOverlay & actions/camera_tracking.py
    def start_workspace_calibration(self, duration_s: float = 4.5) -> str:
        self._stabilizer.reset()
        self._dwell.reset_countdown(clear_rearm=True)
        self._ws_cal_msg = "Original fixed ROI active (0.16..0.84 x 0.16..0.80) — stabilizer reset."
        return self._ws_cal_msg

    def get_workspace_calibration_status(self) -> dict[str, Any]:
        return {
            "active": False,
            "samples": 0,
            "remaining_s": 0.0,
            "calibrated": True,
            "message": self._ws_cal_msg,
        }

    def reset_workspace_calibration(self) -> str:
        try:
            from memory.config_manager import reset_gesture_calibration
            reset_gesture_calibration()
        except Exception:
            pass
        self._stabilizer.reset()
        self.reload_config()
        self._ws_cal_msg = "Reset to original Minority gesture defaults (0.5s dwell)."
        return self._ws_cal_msg

    def recalibrate(self) -> str:
        return self.start_workspace_calibration(4.5)

    def on_pause_changed(self, paused: bool) -> None:
        self._dwell.reset_countdown(clear_rearm=True)
        self._stabilizer.reset()
        self._last_scroll_y = None
        self._scroll_accum = 0.0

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
        sw = int(display_metrics["width"])
        sh = int(display_metrics["height"])
        sleft = int(display_metrics.get("left", 0))
        stop = int(display_metrics.get("top", 0))

        # Adaptive idle throttling: full 30 Hz when hand is visible (zero cursor lag),
        # 15 Hz standby after >0.5s with no hand to keep i5-8350U cool and responsive.
        if (now - self._last_seen_hand) > 0.50 and self._last_seen_hand > 0.0 and not paused:
            self._idle_frame_skip += 1
            if (self._idle_frame_skip & 1) == 1:
                annotated = None
                if draw_overlay:
                    annotated = self._draw_lightweight_overlay(
                        frame_bgr, None, cfg,
                        conf=0.0, mode_label="NONE", dz_status="IDLE",
                        d_prog=0.0, d_status="IDLE",
                        palm_xy=(0.0, 0.0), filt_cam_xy=roi_to_cam_xy(self._last_filt_uv[0], self._last_filt_uv[1], cfg),
                        paused=paused,
                    )
                return {
                    "hand_detected": False,
                    "target_detected": False,
                    "palm_xy": (0.0, 0.0),
                    "raw_index_xy": (0.0, 0.0),
                    "filtered_norm_xy": self._last_filt_uv,
                    "filtered_cam_xy": roi_to_cam_xy(self._last_filt_uv[0], self._last_filt_uv[1], cfg),
                    "screen_xy": self._last_cursor_xy or (sleft + sw // 2, stop + sh // 2),
                    "cursor_target_xy": None,
                    "cursor_dwell_lock": False,
                    "cursor_vel": 0.0,
                    "confidence": 0.0,
                    "deadzone_status": "IDLE",
                    "stability_status": "NO_HAND",
                    "precision_active": False,
                    "dwell_status": "IDLE",
                    "dwell_progress": 0.0,
                    "dwell_remaining_s": float(self._dwell.dwell_time_s),
                    "dwell_visible": False,
                    "click_status": "IDLE",
                    "gesture": "NONE",
                    "cursor_status": "NO_HAND",
                    "calibrated": True,
                    "calibration_status": f"Original ROI | 60 Hz Smooth | Dwell {self._dwell.dwell_time_s:.2f}s",
                    "annotated_frame": annotated,
                }
        else:
            self._idle_frame_skip = 0

        # Reusable full-res RGB buffer (avoids cv2.resize overhead & per-frame numpy allocs)
        h_f, w_f = frame_bgr.shape[:2]
        if self._mp_rgb is None or self._mp_rgb.shape != (h_f, w_f, 3):
            self._mp_rgb = np.empty((h_f, w_f, 3), dtype=np.uint8)
        cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB, dst=self._mp_rgb)
        mp_img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=self._mp_rgb)
        res = self._landmarker.detect_for_video(mp_img, ts_ms)

        lm = None
        mode_label = "NONE"
        dz_status = "PAUSED" if paused else "IDLE"
        stab_status = "PAUSED" if paused else "NO_HAND"
        d_status = "IDLE"
        d_prog = 0.0
        d_rem = float(self._dwell.dwell_time_s)
        d_visible = False
        c_status = "PAUSED" if paused else "IDLE"
        vel = 0.0
        conf = 0.0
        ix, iy = 0.0, 0.0
        px, py = 0.0, 0.0
        cursor_status = "PAUSED" if paused else "NO_HAND"
        cursor_active = False
        cursor_target_xy: Optional[tuple[int, int]] = None
        precision_active = False
        dwell_lock_active = False
        filt_u, filt_v = self._last_filt_uv
        sx, sy = self._last_cursor_xy or (sleft + sw // 2, stop + sh // 2)

        if not res.hand_landmarks:
            lost_s = now - self._last_seen_hand
            hand_lost_long = lost_s > 0.45
            if lost_s <= 0.24 and self._last_cursor_xy is not None and not paused:
                # Hold steady through brief top-right dropouts without resetting dwell or jumping
                # (never fires clicks while det=0).
                cursor_target_xy = self._last_cursor_xy
                cursor_active = True
                precision_active = True
                dz_status = "HOLD"
                stab_status = "HOLD"
                cursor_status = "HOLD (DROP)"
            else:
                self._dwell.reset_countdown()
                if hand_lost_long:
                    self._stabilizer.reset()
                    self._exit_pose_name = ""
                    self._exit_pose_count = 0
                self._swipe_hist.clear()
                self._gate.reset_hold(hard=hand_lost_long)
                self._last_scroll_y = None
                self._scroll_accum = 0.0
                if hand_lost_long and self._last_ui_mode != "NONE":
                    self._publish_hud("NONE", "No hand in frame", force=True)
                    self._last_ui_mode = "NONE"
            self._diag.log(now, det=False, gesture=mode_label, conf=0.0, palm=(0.0, 0.0), cur=(sx, sy), dwell_status=d_status)
        else:
            self._last_seen_hand = now
            lm = res.hand_landmarks[0]
            if res.handedness and res.handedness[0]:
                conf = float(res.handedness[0][0].score)
            states = compute_finger_states(lm)
            ix, iy = states["index_tip"]
            px, py = states["palm_xy"]

            if paused:
                self._dwell.reset_countdown()
                mode_label = "PAUSED"
            else:
                # 1. Dynamic swipe gestures (multi-finger wave only)
                dyn = detect_dynamic_swipe(self._swipe_hist, states, now)
                if dyn != "NONE" and now >= self._suppress_until:
                    self._dwell.reset_countdown()
                    self._stabilizer.reset()
                    self._last_scroll_y = None
                    self._scroll_accum = 0.0
                    dz_status = "PAUSED"
                    stab_status = "SWIPE"
                    c_status = "PAUSED"
                    cursor_status = f"PAUSED ({dyn})"
                    if self._gate.try_dynamic(dyn, now, input_agent):
                        self._suppress_until = now + 0.35
                        self._publish_hud(dyn)
                        self._last_ui_mode = dyn
                    mode_label = dyn
                else:
                    static_g = classify_static_gesture(states)
                    if now < self._suppress_until and static_g in _HOLD_FRAMES:
                        static_g = "TRACKING"

                    # Exit-debounce out of CURSOR_MOVE: require 4 consecutive frames (~130 ms) of an
                    # alternate pose (and decent confidence) before pausing/resetting cursor or dwell.
                    # Stops 1-3 frame TWO_FINGER_*/OPEN_PALM/TRACKING flickers from causing stuck-move-stuck
                    # or aborting Close / Maximize / Minimize clicks!
                    if (now - self._last_cursor_move_t) <= 0.18 and self._last_cursor_move_t > 0.0:
                        if static_g == "CURSOR_MOVE":
                            self._exit_pose_name = ""
                            self._exit_pose_count = 0
                        else:
                            if conf < 0.72:
                                self._exit_pose_count = 0
                                static_g = "CURSOR_MOVE"
                            else:
                                if static_g == self._exit_pose_name:
                                    self._exit_pose_count += 1
                                else:
                                    self._exit_pose_name = static_g
                                    self._exit_pose_count = 1
                                if self._exit_pose_count < 4:
                                    static_g = "CURSOR_MOVE"
                                else:
                                    self._exit_pose_name = ""
                                    self._exit_pose_count = 0
                                    # Commit exit cleanly so next frame doesn't bounce back to CURSOR_MOVE!
                                    self._last_cursor_move_t = 0.0
                    else:
                        self._exit_pose_name = ""
                        self._exit_pose_count = 0

                    # 2. Two-finger vertical scroll (index + middle + thumb out)
                    if static_g == "TWO_FINGER_SCROLL":
                        self._dwell.reset_countdown()
                        self._stabilizer.reset()
                        self._gate.reset_hold()
                        dz_status = "PAUSED"
                        stab_status = "SCROLLING"
                        c_status = "PAUSED"
                        cursor_status = "PAUSED (SCROLL)"
                        sy_cur = states["scroll_y"]
                        if self._last_scroll_y is not None:
                            dy = sy_cur - self._last_scroll_y
                            self._last_scroll_y = sy_cur
                            if abs(dy) > 0.0025:
                                self._scroll_accum += -dy * float(cfg.get("scroll_speed", 42.0))
                                steps = int(self._scroll_accum)
                                if steps != 0:
                                    self._scroll_accum -= steps
                                    input_agent.tracking_scroll(steps)
                                    direction = "Scroll Up" if steps > 0 else "Scroll Down"
                                    if self._last_ui_mode != direction:
                                        self._publish_hud("TWO_FINGER_SCROLL", direction)
                                        self._last_ui_mode = direction
                        else:
                            self._last_scroll_y = sy_cur
                            self._scroll_accum = 0.0
                            if self._last_ui_mode != "TWO_FINGER_SCROLL":
                                self._publish_hud("TWO_FINGER_SCROLL", "Two-finger scroll")
                                self._last_ui_mode = "TWO_FINGER_SCROLL"
                        mode_label = "TWO_FINGER_SCROLL"

                    # 3. Discrete static gestures (Open Palm, Closed Fist, Thumb Up/Down, Two-Finger 2x Click)
                    elif static_g in _HOLD_FRAMES:
                        self._dwell.reset_countdown()
                        self._stabilizer.reset()
                        self._last_scroll_y = None
                        self._scroll_accum = 0.0
                        dz_status = "PAUSED"
                        stab_status = static_g
                        palm_speed = 0.0
                        if self._prev_palm is not None:
                            dt_p = max(1e-3, now - self._prev_palm[2])
                            palm_speed = math.hypot(px - self._prev_palm[0], py - self._prev_palm[1]) / dt_p
                        self._prev_palm = (px, py, now)

                        if (static_g == "OPEN_PALM" and palm_speed > 0.28) or (static_g == "CLOSED_FIST" and conf < 0.70):
                            self._gate.reset_hold()
                            fired = False
                        else:
                            fired = self._gate.process_static(static_g, now, input_agent)
                        if static_g == "TWO_FINGER_DOUBLE_CLICK":
                            c_status = "DOUBLE_CLICK" if fired else (
                                "RELEASE_TO_REARM" if not self._gate._armed.get(static_g, True) else "HOLD_300MS"
                            )
                            cursor_status = "PAUSED (2x CLICK)"
                        else:
                            c_status = "PAUSED"
                            cursor_status = f"PAUSED ({static_g})"
                        mode_label = static_g
                        if not fired and static_g != self._last_ui_mode:
                            self._publish_hud(static_g)
                            self._last_ui_mode = static_g

                    # 4. Exact original whole-hand palm-center cursor (index shown alone) + 0.5s Dwell-Click + 60 Hz glide
                    elif static_g == "CURSOR_MOVE":
                        self._last_cursor_move_t = now
                        self._last_scroll_y = None
                        self._scroll_accum = 0.0
                        self._gate.reset_hold()
                        cursor_status = "ACTIVE (PALM)"

                        raw_u, raw_v = normalize_to_roi(px, py, cfg)
                        stab_res = self._stabilizer.update(
                            raw_u, raw_v, sw, sh, cfg, now,
                            screen_left=sleft, screen_top=stop,
                        )
                        sx, sy = stab_res["screen_xy"]
                        filt_u, filt_v = stab_res["filtered_norm_xy"]
                        self._last_filt_uv = (filt_u, filt_v)
                        vel = stab_res["velocity"]
                        dz_status = stab_res["deadzone_status"]
                        self._last_cursor_xy = (sx, sy)

                        pre_anchor = self._dwell.anchor_xy
                        d_res = self._dwell.update(sx, sy, vel, now=now)
                        d_prog = d_res["progress"]
                        d_rem = d_res["remaining_s"]
                        stab_status = d_res["stability_status"]
                        d_status = d_res["dwell_status"]
                        c_status = d_res["click_status"]
                        d_visible = bool(d_res["visible"])
                        dwell_lock_active = bool(d_res.get("dwell_lock", False)) or (
                            d_status == "DWELLING" and d_prog >= 0.22
                        )
                        precision_active = (vel < 0.14) or dwell_lock_active
                        # Pin 60 Hz target dead-still to the dwell anchor during final click fill
                        # so Close / Maximize / Minimize NEVER shakes while clicking.
                        cursor_target_xy = (
                            pre_anchor if (dwell_lock_active and pre_anchor is not None) else (sx, sy)
                        )
                        cursor_active = True

                        if d_res["should_click"]:
                            click_x, click_y = pre_anchor if pre_anchor is not None else (sx, sy)
                            cursor_target_xy = (click_x, click_y)
                            dwell_lock_active = True
                            if self._dwell_anchor_checked == (click_x, click_y):
                                is_desktop_app = self._dwell_is_desktop_icon
                            else:
                                is_desktop_app = _is_desktop_icon_at(click_x, click_y)
                            self._dwell_anchor_checked = None
                            self._dwell_is_desktop_icon = False
                            if input_agent.tracking_click("left", x=click_x, y=click_y, double=is_desktop_app):
                                if is_desktop_app:
                                    self._notify_gesture("DESKTOP_DOUBLE_CLICK")
                                    self._publish_hud("DESKTOP_DOUBLE_CLICK", f"Desktop 2x ({click_x}, {click_y})", force=True)
                                    self._last_ui_mode = "DESKTOP_DOUBLE_CLICK"
                                    mode_label = "DESKTOP_DOUBLE_CLICK"
                                    c_status = "DESKTOP_2X"
                                else:
                                    self._notify_gesture("DWELL_CLICK")
                                    self._publish_hud("DWELL_CLICK", f"Clicked ({click_x}, {click_y})", force=True)
                                    self._last_ui_mode = "DWELL_CLICK"
                                    mode_label = "DWELL_CLICK"
                            else:
                                c_status = "CANCELLED"
                                mode_label = "CURSOR_MOVE"
                        else:
                            mode_label = "CURSOR_MOVE"
                            if d_status == "DWELLING":
                                cur_anc = self._dwell.anchor_xy
                                if cur_anc is not None and cur_anc != self._dwell_anchor_checked:
                                    self._dwell_anchor_checked = cur_anc
                                    self._dwell_is_desktop_icon = _is_desktop_icon_at(cur_anc[0], cur_anc[1])
                                bucket = int(d_prog * 5) * 20
                                tag_2x = " | 2x APP" if self._dwell_is_desktop_icon else ""
                                mode_key = f"DWELL_{bucket}_{int(self._dwell_is_desktop_icon)}"
                                if self._last_ui_mode != mode_key:
                                    self._publish_hud("CURSOR_MOVE", f"Dwell {bucket}% ({d_rem:.1f}s){tag_2x} | {dz_status}")
                                    self._last_ui_mode = mode_key
                            else:
                                if d_status in ("IDLE", "MOVING"):
                                    self._dwell_anchor_checked = None
                                    self._dwell_is_desktop_icon = False
                                if self._last_ui_mode != "CURSOR_MOVE":
                                    self._publish_hud("CURSOR_MOVE", f"Palm cursor {dz_status}")
                                    self._last_ui_mode = "CURSOR_MOVE"

                    # 5. Non-cursor standby -> grace window stops 1-frame pose-flicker resets/teleports
                    else:
                        gap_s = now - self._last_cursor_move_t
                        self._gate.reset_hold()
                        self._last_scroll_y = None
                        self._scroll_accum = 0.0
                        if gap_s <= 0.10 and self._last_cursor_xy is not None:
                            # Hold steady through 1-3 frame pose blips (zero teleport storm!)
                            cursor_target_xy = self._last_cursor_xy
                            cursor_active = True
                            precision_active = True
                            cursor_status = "HOLD (BLIP)"
                            dz_status = "HOLD"
                            stab_status = "HOLD"
                            mode_label = "CURSOR_MOVE"
                        else:
                            self._dwell.reset_countdown()
                            if gap_s > 0.35:
                                self._stabilizer.reset()
                            cursor_status = "DISABLED (SHOW INDEX)"
                            dz_status = "DISABLED"
                            stab_status = "POSE_REQUIRED"
                            c_status = "DISABLED"
                            mode_label = "TRACKING"
                            if self._last_ui_mode != "TRACKING":
                                self._publish_hud("TRACKING", "Show index finger to move cursor")
                                self._last_ui_mode = "TRACKING"

            self._diag.log(
                now, det=True, gesture=mode_label, conf=conf,
                palm=(px, py), cur=(sx, sy), dwell_status=d_status,
                extra=f"dz={dz_status} v={vel:.2f}",
            )

        filt_cam_xy = roi_to_cam_xy(filt_u, filt_v, cfg)
        annotated = None
        if draw_overlay:
            annotated = self._draw_lightweight_overlay(
                frame_bgr, lm, cfg,
                conf=conf, mode_label=mode_label, dz_status=dz_status,
                d_prog=d_prog, d_status=d_status,
                palm_xy=(px, py), filt_cam_xy=filt_cam_xy, paused=paused,
            )

        # Feed CameraTrackingManager's 60 Hz critically-damped cursor loop for true smooth 60 FPS
        # glide, anti-shake aiming/dwell lock on Close/Max/Min, and zero teleport jumps!
        return {
            "hand_detected": lm is not None,
            "target_detected": lm is not None,
            "palm_xy": (px, py),
            "raw_index_xy": (ix, iy),
            "filtered_norm_xy": (filt_u, filt_v),
            "filtered_cam_xy": filt_cam_xy,
            "screen_xy": (sx, sy),
            "cursor_target_xy": cursor_target_xy if (cursor_active and not paused) else None,
            "cursor_dwell_lock": bool(dwell_lock_active and not paused),
            "cursor_vel": round(vel, 3),
            "confidence": round(conf, 3),
            "deadzone_status": dz_status,
            "stability_status": stab_status,
            "precision_active": bool(precision_active),
            "dwell_status": d_status,
            "dwell_progress": round(d_prog, 3),
            "dwell_remaining_s": round(d_rem, 3),
            "dwell_visible": d_visible,
            "click_status": c_status,
            "gesture": mode_label,
            "cursor_status": cursor_status,
            "calibrated": True,
            "calibration_status": f"Original ROI | 60 Hz Smooth | Dwell {self._dwell.dwell_time_s:.2f}s",
            "annotated_frame": annotated,
        }

    @staticmethod
    def _draw_lightweight_overlay(
        frame_bgr: np.ndarray,
        lm,
        cfg: dict[str, Any],
        *,
        conf: float,
        mode_label: str,
        dz_status: str,
        d_prog: float,
        d_status: str,
        palm_xy: tuple[float, float],
        filt_cam_xy: tuple[float, float],
        paused: bool,
    ) -> np.ndarray:
        """Exact original minimal ROI + palm/index/crosshair HUD overlay."""
        vis = frame_bgr.copy()
        h, w = vis.shape[:2]
        rx0, ry0 = int(cfg["roi_x_min"] * w), int(cfg["roi_y_min"] * h)
        rx1, ry1 = int(cfg["roi_x_max"] * w), int(cfg["roi_y_max"] * h)
        cv2.rectangle(vis, (rx0, ry0), (rx1, ry1), (255, 190, 40), 1, cv2.LINE_AA)

        if lm is not None:
            pts = [(int(p.x * w), int(p.y * h)) for p in lm]
            for a, b in _HAND_CONNECTIONS:
                cv2.line(vis, pts[a], pts[b], (0, 175, 230), 1, cv2.LINE_AA)
            cv2.circle(vis, (int(palm_xy[0] * w), int(palm_xy[1] * h)), 7, (255, 220, 40), 2, cv2.LINE_AA)
            cv2.circle(vis, pts[8], 5, (40, 120, 255), 2, cv2.LINE_AA)
            fx_px = (int(filt_cam_xy[0] * w), int(filt_cam_xy[1] * h))
            cv2.drawMarker(vis, fx_px, (60, 255, 150), cv2.MARKER_CROSS, 16, 2, cv2.LINE_AA)
            if d_status == "CLICKED":
                cv2.circle(vis, fx_px, 22, (60, 255, 150), 3, cv2.LINE_AA)
            elif d_prog > 0.0:
                cv2.ellipse(vis, fx_px, (20, 20), -90, 0, int(d_prog * 360), (60, 255, 180), 3, cv2.LINE_AA)

        cv2.rectangle(vis, (6, 6), (390, 52), (10, 14, 22), -1)
        tag = "HAND [PAUSED]" if paused else f"HAND | {mode_label}"
        sub = f"Conf:{conf:.2f} | {dz_status} | Dwell:{int(d_prog * 100)}%"
        cv2.putText(vis, tag, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (80, 245, 175), 1, cv2.LINE_AA)
        cv2.putText(vis, sub, (12, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (200, 230, 255), 1, cv2.LINE_AA)
        return vis

    def close(self) -> None:
        self._diag.close()
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None
        self._mp = None
