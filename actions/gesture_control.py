"""
actions/gesture_control.py — Project Minority: Stabilized Index-Finger Cursor & 1s Dwell-Click Engine.

Modules integrated into the existing Ultron runtime:
  1. CursorStabilizer:
     - Outlier & sudden-jump rejection (1-frame spike confirmation + max-step guard)
     - Normalized One Euro Filter (min_cutoff, beta, d_cutoff)
     - Velocity-based adaptive EMA smoothing (smoothing_strength)
     - Hysteretic Dead-Zone (separate enter/exit pixel thresholds to eliminate stationary shake)
  2. Hand Tracking & ROI Mapping:
     - MediaPipe HandLandmarker (RunningMode.VIDEO) tracking index tip (landmark 8)
     - Ergonomic ROI mapping to full screen resolution [0, W-1] x [0, H-1]
     - Graceful handling of temporary hand-loss dropouts
  3. Dwell-Click System (Exactly 1.0s default):
     - Driven by stabilized cursor output + separate stability detector
     - 1000ms countdown with floating circular progress indicator
     - Single click per dwell cycle; requires moving away (> dwell_rearm_px) before re-arming
     - Prevents clicks during tracking loss, rapid movement, or non-cursor gestures
  4. Spatial Gestures (Preserved & Conflict-Free):
     - Two Fingers (Up)   -> Smooth vertical scroll
     - Open Palm          -> Show desktop
     - Closed Fist        -> Lock Windows (strict tight fist + hold + cooldown)
     - Thumb Up / Down    -> Volume Up / Down
     - Swipe Right / Left -> Next / Previous track

Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

import collections
import ctypes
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

try:
    import pyautogui
    pyautogui.FAILSAFE = False
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

_OS = platform.system()
_WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if _OS == "Windows" else {}

_BASE_DIR = Path(__file__).resolve().parent.parent
_HAND_MODEL_PATH = _BASE_DIR / "config" / "models" / "hand_landmarker.task"
_HAND_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
)
_DEBUG_WIN_NAME = "ULTRON // MINORITY DEBUG"

_HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20), (0, 17),
)

# Gesture Engine Daemon State
_ENGINE_LOCK = threading.Lock()
_GESTURE_RUNNING = False
_GESTURE_THREAD: Optional[threading.Thread] = None
_LAST_GESTURE_NAME = "NONE"
_LAST_GESTURE_DETAIL = ""
_LAST_GESTURE_TIME = 0.0
_CAMERA_INDEX = 0
_CFG_DIRTY = threading.Event()

# Shared camera frames (prevents camera lock conflicts with screen_processor / ui preview)
_FRAME_LOCK = threading.Lock()
_LATEST_RAW_FRAME: Optional[np.ndarray] = None
_LATEST_ANNOTATED_FRAME: Optional[np.ndarray] = None
_LATEST_FRAME_TS = 0.0

# Live debug telemetry snapshot (Module 7)
_TELEMETRY_LOCK = threading.Lock()
_DEBUG_TELEMETRY: dict[str, Any] = {
    "hand_detected": False,
    "raw_index_xy": (0.0, 0.0),
    "filtered_norm_xy": (0.5, 0.5),
    "filtered_cam_xy": (0.5, 0.5),
    "screen_xy": (0, 0),
    "cursor_vel": 0.0,
    "confidence": 0.0,
    "deadzone_status": "IDLE",
    "stability_status": "IDLE",
    "dwell_status": "IDLE",
    "dwell_progress": 0.0,
    "dwell_remaining_s": 1.0,
    "click_status": "READY",
    "gesture": "NONE",
    "fps": 0.0,
}

# UI & external hooks
_PLAYER_REF: Any = None
_ON_GESTURE_CALLBACK: Optional[Callable[[str], None]] = None


def set_gesture_callback(cb: Optional[Callable[[str], None]]) -> None:
    """Register a callback invoked when a discrete gesture or click occurs."""
    global _ON_GESTURE_CALLBACK
    _ON_GESTURE_CALLBACK = cb


def set_player(player: Any) -> None:
    """Attach the JarvisUI instance so live gesture & dwell telemetry renders on the HUD."""
    global _PLAYER_REF
    _PLAYER_REF = player


def notify_config_updated() -> None:
    """Wake the active tracking loop to reload calibration settings immediately."""
    _CFG_DIRTY.set()


def is_gesture_running() -> bool:
    """Return True while the Minority gesture tracking thread is active."""
    return bool(_GESTURE_RUNNING and _GESTURE_THREAD and _GESTURE_THREAD.is_alive())


def get_latest_frame(max_age_s: float = 1.0, annotated: bool = False) -> Optional[np.ndarray]:
    """Return a copy of the newest webcam frame captured by the gesture loop, or None."""
    with _FRAME_LOCK:
        if _LATEST_FRAME_TS <= 0 or (time.monotonic() - _LATEST_FRAME_TS) > max_age_s:
            return None
        src = _LATEST_ANNOTATED_FRAME if annotated else _LATEST_RAW_FRAME
        return None if src is None else src.copy()


def get_debug_telemetry() -> dict[str, Any]:
    """Return a snapshot of all live stabilization, dead-zone, dwell, and FPS telemetry."""
    with _TELEMETRY_LOCK:
        return dict(_DEBUG_TELEMETRY)


def _update_telemetry(**fields: Any) -> None:
    with _TELEMETRY_LOCK:
        _DEBUG_TELEMETRY.update(fields)


def _load_gesture_cfg() -> dict:
    try:
        from memory.config_manager import get_gesture_config
        return get_gesture_config()
    except Exception:
        return {
            "cursor_speed": 1.15,
            "smoothing_strength": 0.25,
            "min_cutoff": 0.85,
            "beta": 20.0,
            "d_cutoff": 0.7,
            "deadzone_enter_px": 3.0,
            "deadzone_exit_px": 6.0,
            "outlier_jump_norm": 0.065,
            "max_jump_norm": 0.35,
            "roi_x_min": 0.16,
            "roi_x_max": 0.84,
            "roi_y_min": 0.16,
            "roi_y_max": 0.80,
            "dwell_time_s": 1.0,
            "dwell_settle_s": 0.10,
            "dwell_radius_px": 26.0,
            "dwell_rearm_px": 42.0,
            "dwell_cooldown_s": 0.55,
            "scroll_speed": 42.0,
            "gesture_cooldown": 1.2,
            "debug_overlay": True,
            "camera_index": 0,
        }


def _ensure_hand_model() -> Path:
    """Ensure the MediaPipe HandLandmarker .task asset is available locally."""
    if _HAND_MODEL_PATH.exists() and _HAND_MODEL_PATH.stat().st_size > 1_000_000:
        return _HAND_MODEL_PATH
    _HAND_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    print("[Minority] Downloading MediaPipe hand_landmarker.task...")
    urllib.request.urlretrieve(_HAND_MODEL_URL, _HAND_MODEL_PATH)
    return _HAND_MODEL_PATH


# ── Module 1 & 3: Adaptive One Euro + EMA + Outlier + Hysteretic Dead-Zone ───

class OneEuroFilter:
    """Adaptive low-pass filter removing rest jitter while preserving fast-motion response."""

    def __init__(self, min_cutoff: float = 0.55, beta: float = 6.5, d_cutoff: float = 1.0) -> None:
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self._x_prev: Optional[float] = None
        self._dx_prev: float = 0.0
        self._t_prev: Optional[float] = None

    def configure(self, min_cutoff: float, beta: float, d_cutoff: float) -> None:
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)

    def reset(self) -> None:
        self._x_prev = None
        self._dx_prev = 0.0
        self._t_prev = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(1e-4, cutoff))
        return 1.0 / (1.0 + tau / max(1e-4, dt))

    def filter(self, x: float, t: Optional[float] = None) -> float:
        now = time.monotonic() if t is None else float(t)
        if self._x_prev is None or self._t_prev is None:
            self._x_prev = float(x)
            self._dx_prev = 0.0
            self._t_prev = now
            return self._x_prev

        dt = max(1e-3, min(0.25, now - self._t_prev))
        self._t_prev = now

        dx = (x - self._x_prev) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        dx_hat = a_d * dx + (1.0 - a_d) * self._dx_prev
        self._dx_prev = dx_hat

        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a = self._alpha(cutoff, dt)
        x_hat = a * x + (1.0 - a) * self._x_prev
        self._x_prev = x_hat
        return x_hat


class CursorStabilizer:
    """Four-stage cursor stabilizer: outlier guard -> One Euro -> adaptive EMA -> hysteretic dead-zone."""

    def __init__(self, cfg: Optional[dict] = None) -> None:
        c = cfg or _load_gesture_cfg()
        self._fx = OneEuroFilter(c["min_cutoff"], c["beta"], c["d_cutoff"])
        self._fy = OneEuroFilter(c["min_cutoff"], c["beta"], c["d_cutoff"])
        self._prev_raw: Optional[tuple[float, float]] = None
        self._pending_outlier: Optional[tuple[float, float]] = None
        self._ema_xy: Optional[tuple[float, float]] = None
        self._last_t: Optional[float] = None
        self._locked: bool = False
        self._lock_px: Optional[tuple[int, int]] = None
        self._last_cand_px: Optional[tuple[int, int]] = None
        self._still_frames: int = 0

    def configure(self, cfg: dict) -> None:
        self._fx.configure(cfg["min_cutoff"], cfg["beta"], cfg["d_cutoff"])
        self._fy.configure(cfg["min_cutoff"], cfg["beta"], cfg["d_cutoff"])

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
        cfg: dict,
        now: float,
    ) -> dict[str, Any]:
        """Process normalized ROI coords and return stabilized screen coords + diagnostics."""
        outlier_thr = float(cfg.get("outlier_jump_norm", 0.065))
        max_jump = float(cfg.get("max_jump_norm", 0.35))
        smooth_str = max(0.0, min(1.0, float(cfg.get("smoothing_strength", 0.25))))
        enter_px = max(0.5, float(cfg.get("deadzone_enter_px", 3.0)))
        exit_px = max(enter_px + 0.5, float(cfg.get("deadzone_exit_px", 6.0)))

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
                    # Confirmed fast intentional motion: accept immediately without sticking
                    self._pending_outlier = None
                    if jump > max_jump and jump > 1e-6:
                        scale = max_jump / jump
                        u = max(0.0, min(1.0, self._prev_raw[0] + (u - self._prev_raw[0]) * scale))
                        v = max(0.0, min(1.0, self._prev_raw[1] + (v - self._prev_raw[1]) * scale))
            else:
                self._pending_outlier = None
        self._prev_raw = (u, v)

        # Stage 2: Adaptive One Euro Filter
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
        cand_sx, cand_sy = _norm_to_screen_px(filt_u, filt_v, screen_w, screen_h)

        # Stage 4: Micro-jitter-only Hysteretic Dead-Zone (never locks during slow aiming)
        if self._lock_px is None:
            self._lock_px = (cand_sx, cand_sy)
            self._last_cand_px = (cand_sx, cand_sy)
            self._locked = False
            self._still_frames = 0
            dz_status = "ACTIVE"
        elif self._locked:
            dist_lock = math.hypot(cand_sx - self._lock_px[0], cand_sy - self._lock_px[1])
            if dist_lock > exit_px or vel > 0.075:
                self._locked = False
                self._still_frames = 0
                self._lock_px = (cand_sx, cand_sy)
                dz_status = "ACTIVE"
            else:
                dz_status = "OUTLIER" if outlier_rejected else "LOCKED"
        else:
            step_px = math.hypot(cand_sx - self._last_cand_px[0], cand_sy - self._last_cand_px[1]) if self._last_cand_px else 999.0
            if step_px < enter_px and vel < 0.045:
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


# ── OS Input & System Automation Helpers (reusing existing Ultron modules) ──

def _get_screen_size() -> tuple[int, int]:
    if _OS == "Windows":
        try:
            u32 = ctypes.windll.user32
            return int(u32.GetSystemMetrics(0)), int(u32.GetSystemMetrics(1))
        except Exception:
            pass
    if _PYAUTOGUI:
        w, h = pyautogui.size()
        return int(w), int(h)
    return 1920, 1080


def _move_cursor(x: int, y: int) -> None:
    if _OS == "Windows":
        try:
            ctypes.windll.user32.SetCursorPos(int(x), int(y))
            return
        except Exception:
            pass
    if _PYAUTOGUI:
        pyautogui.moveTo(int(x), int(y), _pause=False)


def _left_click() -> None:
    if _OS == "Windows":
        try:
            u32 = ctypes.windll.user32
            u32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
            u32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
            return
        except Exception:
            pass
    if _PYAUTOGUI:
        pyautogui.click(button="left", _pause=False)


def _action_double_click() -> None:
    """Perform a single mouse double-click using PyAutoGUI (with OS fallback)."""
    if _PYAUTOGUI:
        try:
            pyautogui.doubleClick(_pause=False)
            return
        except Exception:
            pass
    if _OS == "Windows":
        try:
            u32 = ctypes.windll.user32
            for _ in range(2):
                u32.mouse_event(0x0002, 0, 0, 0, 0)
                u32.mouse_event(0x0004, 0, 0, 0, 0)
                time.sleep(0.05)
        except Exception:
            pass


def _release_mouse_buttons() -> None:
    """Safely release left mouse button if tracking is interrupted."""
    if _OS == "Windows":
        try:
            ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)
            return
        except Exception:
            pass
    if _PYAUTOGUI:
        try:
            pyautogui.mouseUp(button="left", _pause=False)
        except Exception:
            pass


def _scroll_vertical(clicks: int) -> None:
    if clicks == 0:
        return
    if _OS == "Windows":
        try:
            ctypes.windll.user32.mouse_event(0x0800, 0, 0, int(clicks) * 40, 0)
            return
        except Exception:
            pass
    try:
        from actions.computer_control import _scroll
        _scroll("up" if clicks > 0 else "down", abs(int(clicks)))
    except Exception:
        if _PYAUTOGUI:
            pyautogui.scroll(int(clicks), _pause=False)


def _action_show_desktop() -> None:
    try:
        from actions.computer_control import _hotkey
        if _OS == "Windows":
            _hotkey("win", "d")
        elif _OS == "Darwin":
            _hotkey("fn", "f11")
        else:
            _hotkey("ctrl", "alt", "d")
        return
    except Exception:
        pass
    if _PYAUTOGUI and _OS == "Windows":
        pyautogui.hotkey("win", "d")


def _action_lock_workstation() -> None:
    if _OS == "Windows":
        try:
            subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"], **_WIN_HIDE)
            return
        except Exception:
            pass
    elif _OS == "Darwin":
        subprocess.run(["pmset", "displaysleepnow"], capture_output=True)
    else:
        subprocess.run(["loginctl", "lock-session"], capture_output=True)


def _action_volume_up() -> None:
    try:
        from actions.computer_settings import volume_up
        volume_up()
        return
    except Exception:
        pass
    if _PYAUTOGUI:
        pyautogui.press("volumeup")


def _action_volume_down() -> None:
    try:
        from actions.computer_settings import volume_down
        volume_down()
        return
    except Exception:
        pass
    if _PYAUTOGUI:
        pyautogui.press("volumedown")


def _action_next_track() -> None:
    try:
        from actions.media_controller import media_next
        media_next()
        return
    except Exception:
        pass
    if _PYAUTOGUI:
        pyautogui.press("nexttrack")


def _action_prev_track() -> None:
    try:
        from actions.media_controller import media_prev
        media_prev()
        return
    except Exception:
        pass
    if _PYAUTOGUI:
        pyautogui.press("prevtrack")


# ── UI Status Publishing ─────────────────────────────────────────────────────

_GESTURE_LABELS = {
    "NONE":                    ("STANDBY",           "No hand in frame"),
    "TRACKING":                ("POSE STANDBY",      "Show index finger to move cursor"),
    "CURSOR_MOVE":             ("PALM CURSOR",       "Move whole hand | Hold still 1s to click"),
    "DWELL_CLICK":             ("CLICKED",           "Dwell click executed"),
    "TWO_FINGER_DOUBLE_CLICK": ("DOUBLE CLICK",      "Two-finger double-click (300ms hold)"),
    "TWO_FINGER_SCROLL":       ("SCROLLING",         "Two-finger + thumb scroll"),
    "OPEN_PALM":               ("OPEN PALM",         "Show Desktop"),
    "CLOSED_FIST":             ("CLOSED FIST",       "Lock Windows"),
    "THUMB_UP":                ("THUMB UP",          "Volume +"),
    "THUMB_DOWN":              ("THUMB DOWN",        "Volume -"),
    "SWIPE_RIGHT":             ("SWIPE RIGHT",       "Next Track"),
    "SWIPE_LEFT":              ("SWIPE LEFT",        "Previous Track"),
}


def _publish_gesture_ui(gesture: str, detail: str = "", active: bool = True) -> None:
    """Push recognized gesture status to JarvisUI (thread-safe) and callback."""
    global _LAST_GESTURE_NAME, _LAST_GESTURE_DETAIL
    label, default_detail = _GESTURE_LABELS.get(gesture, (gesture, ""))
    final_detail = detail or default_detail
    _LAST_GESTURE_NAME = label if active else "STANDBY"
    _LAST_GESTURE_DETAIL = final_detail

    if _PLAYER_REF is not None:
        try:
            if hasattr(_PLAYER_REF, "set_gesture_status"):
                _PLAYER_REF.set_gesture_status(label if active else "", final_detail, active=active)
        except Exception:
            pass

    if _ON_GESTURE_CALLBACK and active:
        try:
            _ON_GESTURE_CALLBACK(gesture)
        except Exception:
            pass


def _publish_dwell_ui(
    sx: int,
    sy: int,
    progress: float,
    remaining_s: float,
    status: str,
    visible: bool,
) -> None:
    if _PLAYER_REF is not None:
        try:
            if hasattr(_PLAYER_REF, "set_dwell_status"):
                _PLAYER_REF.set_dwell_status(sx, sy, progress, remaining_s, status, visible)
        except Exception:
            pass


# ── Landmark Geometry & Gesture Classification ───────────────────────────────

def _dist2d(a, b) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def _dist3d(a, b) -> float:
    az = float(getattr(a, "z", 0.0)) * 0.5
    bz = float(getattr(b, "z", 0.0)) * 0.5
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (az - bz) ** 2)


def _joint_angle_deg(a, b, c) -> float:
    """Angle at joint b between segments b->a and b->c in degrees (180 = straight)."""
    v1x, v1y, v1z = a.x - b.x, a.y - b.y, float(getattr(a, "z", 0.0)) * 0.5 - float(getattr(b, "z", 0.0)) * 0.5
    v2x, v2y, v2z = c.x - b.x, c.y - b.y, float(getattr(c, "z", 0.0)) * 0.5 - float(getattr(b, "z", 0.0)) * 0.5
    n1 = math.sqrt(v1x * v1x + v1y * v1y + v1z * v1z)
    n2 = math.sqrt(v2x * v2x + v2y * v2y + v2z * v2z)
    if n1 < 1e-6 or n2 < 1e-6:
        return 0.0
    cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y + v1z * v2z) / (n1 * n2)))
    return math.degrees(math.acos(cos_a))


def _finger_states(lm) -> dict[str, Any]:
    """Compute finger extension states, tight-fist guard, and palm-normalized coords."""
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

    # Whole-hand cursor pose: index extended alone (middle, ring, pinky folded; thumb comfortable)
    cursor_pose = (
        index_up
        and not middle_scroll_ok
        and not ring_up
        and not pinky_up
    )

    # Rigid multi-landmark palm center (wrist 0 + MCP knuckles 5, 9, 13, 17):
    # Independent index fingertip motion does not move the cursor.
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
        "palm_size": palm_size,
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
        "index_tip": (float(lm[8].x), float(lm[8].y)),
        "scroll_y": (lm[8].y + lm[12].y) * 0.5,
    }


def classify_static_gesture(states: dict[str, Any]) -> str:
    """Classify discrete poses & whole-hand palm cursor cleanly without conflicts."""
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


def detect_dynamic_swipe(
    history: collections.deque,
    states: dict[str, Any],
    now: float,
) -> str:
    """Detect rapid horizontal hand swipes while preventing cursor/scroll misfires."""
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


# ── Module 4 & 5: Separate Stability Detector & Reliable Dwell-Click Manager ─

class _DwellClickController:
    """Separate stability detector for 1-second dwell clicking using stabilized cursor coordinates."""

    def __init__(self) -> None:
        self.anchor_xy: Optional[tuple[int, int]] = None
        self.stable_since: Optional[float] = None
        self.rearm_needed: bool = False
        self.clicked_xy: Optional[tuple[int, int]] = None
        self.last_click_time: float = 0.0
        self.clicked_flash_until: float = 0.0

    def reset_countdown(self) -> None:
        """Abort active countdown (hand loss, non-cursor gesture, or rapid movement)."""
        self.anchor_xy = None
        self.stable_since = None

    def update(
        self,
        sx: int,
        sy: int,
        cursor_vel: float,
        cfg: dict,
        now: float,
    ) -> dict[str, Any]:
        """Evaluate stabilized cursor stability and execute at most one click per 1s dwell cycle."""
        dwell_time = max(0.4, float(cfg.get("dwell_time_s", 1.0)))
        settle_s = max(0.0, min(dwell_time * 0.4, float(cfg.get("dwell_settle_s", 0.10))))
        radius_px = max(6.0, float(cfg.get("dwell_radius_px", 26.0)))
        rearm_px = max(radius_px + 8.0, float(cfg.get("dwell_rearm_px", 42.0)))
        cooldown = max(0.1, float(cfg.get("dwell_cooldown_s", 0.55)))

        # Reject accidental clicks during rapid cursor movements
        if cursor_vel > 1.25:
            self.reset_countdown()
            return {
                "progress": 0.0,
                "remaining_s": dwell_time,
                "stability_status": "MOVING_FAST",
                "dwell_status": "IDLE",
                "click_status": "SUPPRESSED_FAST",
                "fired": False,
            }

        # Require cursor to move away before allowing another click
        if self.rearm_needed and self.clicked_xy is not None:
            moved_away = math.hypot(sx - self.clicked_xy[0], sy - self.clicked_xy[1]) > rearm_px
            if moved_away and (now - self.last_click_time) >= cooldown:
                self.rearm_needed = False
                self.clicked_xy = None
            elif now < self.clicked_flash_until:
                return {
                    "progress": 1.0,
                    "remaining_s": 0.0,
                    "stability_status": "REARM_WAIT",
                    "dwell_status": "CLICKED",
                    "click_status": "CLICKED!",
                    "fired": False,
                }
            else:
                return {
                    "progress": 0.0,
                    "remaining_s": 0.0,
                    "stability_status": "REARM_WAIT",
                    "dwell_status": "REARM_WAIT",
                    "click_status": "MOVE_TO_REARM",
                    "fired": False,
                }

        if now < self.clicked_flash_until:
            return {
                "progress": 1.0,
                "remaining_s": 0.0,
                "stability_status": "STABLE",
                "dwell_status": "CLICKED",
                "click_status": "CLICKED!",
                "fired": False,
            }

        if self.anchor_xy is None or self.stable_since is None:
            self.anchor_xy = (sx, sy)
            self.stable_since = now
            return {
                "progress": 0.0,
                "remaining_s": dwell_time,
                "stability_status": "MOVING",
                "dwell_status": "MOVING",
                "click_status": "READY",
                "fired": False,
            }

        dist = math.hypot(sx - self.anchor_xy[0], sy - self.anchor_xy[1])
        if dist > radius_px:
            self.anchor_xy = (sx, sy)
            self.stable_since = now
            return {
                "progress": 0.0,
                "remaining_s": dwell_time,
                "stability_status": "MOVING",
                "dwell_status": "MOVING",
                "click_status": "READY",
                "fired": False,
            }

        held = now - self.stable_since
        if held < settle_s:
            return {
                "progress": 0.0,
                "remaining_s": dwell_time,
                "stability_status": "SETTLING",
                "dwell_status": "SETTLING",
                "click_status": "READY",
                "fired": False,
            }

        eff_dur = max(0.2, dwell_time - settle_s)
        progress = min(1.0, (held - settle_s) / eff_dur)
        remaining = max(0.0, dwell_time - held)

        if held >= dwell_time and (now - self.last_click_time) >= cooldown:
            _left_click()
            self.last_click_time = now
            self.clicked_flash_until = now + 0.60
            self.rearm_needed = True
            self.clicked_xy = (sx, sy)
            self.anchor_xy = None
            self.stable_since = None
            return {
                "progress": 1.0,
                "remaining_s": 0.0,
                "stability_status": "STABLE",
                "dwell_status": "CLICKED",
                "click_status": "CLICK_EXECUTED",
                "fired": True,
            }

        return {
            "progress": progress,
            "remaining_s": remaining,
            "stability_status": "STABLE",
            "dwell_status": "DWELLING",
            "click_status": "ARMED",
            "fired": False,
        }


# ── Module 7: Debugging Overlay ──────────────────────────────────────────────

def _roi_to_cam_xy(u: float, v: float, cfg: dict) -> tuple[float, float]:
    """Inverse of _normalize_to_roi (at speed=1) to plot filtered cursor marker on camera."""
    x_min = float(cfg.get("roi_x_min", 0.14))
    x_max = max(x_min + 0.15, float(cfg.get("roi_x_max", 0.86)))
    y_min = float(cfg.get("roi_y_min", 0.12))
    y_max = max(y_min + 0.15, float(cfg.get("roi_y_max", 0.74)))
    speed = max(0.1, float(cfg.get("cursor_speed", 1.00)))
    cu = 0.5 + (u - 0.5) / speed
    cv = 0.5 + (v - 0.5) / speed
    return max(0.0, min(1.0, x_min + cu * (x_max - x_min))), max(0.0, min(1.0, y_min + cv * (y_max - y_min)))


def _draw_debug_frame(
    frame: np.ndarray,
    lm,
    cfg: dict,
    telemetry: dict[str, Any],
) -> np.ndarray:
    """Draw ROI, raw fingertip marker, filtered cursor marker, dwell ring, and 10 telemetry fields."""
    vis = frame.copy()
    h, w = vis.shape[:2]

    rx0 = int(cfg["roi_x_min"] * w)
    ry0 = int(cfg["roi_y_min"] * h)
    rx1 = int(cfg["roi_x_max"] * w)
    ry1 = int(cfg["roi_y_max"] * h)
    cv2.rectangle(vis, (rx0, ry0), (rx1, ry1), (255, 190, 40), 1, cv2.LINE_AA)

    if lm is not None:
        pts = [(int(p.x * w), int(p.y * h)) for p in lm]
        for a, b in _HAND_CONNECTIONS:
            cv2.line(vis, pts[a], pts[b], (0, 175, 230), 1, cv2.LINE_AA)
        for idx, pt in enumerate(pts):
            cv2.circle(vis, pt, 2, (255, 70, 90), -1, cv2.LINE_AA)

        # Marker 0: Rigid palm center (cyan circle - drives whole-hand cursor)
        px_n, py_n = telemetry.get("palm_xy", (0.0, 0.0))
        palm_px = (int(px_n * w), int(py_n * h))
        cv2.circle(vis, palm_px, 8, (255, 220, 40), 2, cv2.LINE_AA)

        # Marker 1: Raw detected index fingertip (red/amber circle)
        raw_px = pts[8]
        cv2.circle(vis, raw_px, 5, (40, 120, 255), 2, cv2.LINE_AA)

        # Marker 2: Stabilized / filtered palm cursor position (bright green crosshair + dwell ring)
        fx_n, fy_n = telemetry.get("filtered_cam_xy", (0.5, 0.5))
        filt_px = (int(fx_n * w), int(fy_n * h))
        cv2.drawMarker(vis, filt_px, (60, 255, 150), cv2.MARKER_CROSS, 16, 2, cv2.LINE_AA)

        prog = float(telemetry.get("dwell_progress", 0.0))
        d_stat = telemetry.get("dwell_status", "IDLE")
        if d_stat == "CLICKED":
            cv2.circle(vis, filt_px, 22, (60, 255, 150), 3, cv2.LINE_AA)
        elif prog > 0.0:
            cv2.circle(vis, filt_px, 20, (70, 120, 160), 2, cv2.LINE_AA)
            cv2.ellipse(
                vis, filt_px, (20, 20), -90, 0, int(prog * 360),
                (60, 255, 180) if prog >= 0.85 else (0, 220, 255), 3, cv2.LINE_AA,
            )

    overlay = vis.copy()
    cv2.rectangle(overlay, (8, 8), (470, 236), (10, 14, 24), -1)
    cv2.addWeighted(overlay, 0.74, vis, 0.26, 0, vis)
    cv2.rectangle(vis, (8, 8), (470, 236), (0, 200, 255), 1)

    rx, ry = telemetry["raw_index_xy"]
    fx, fy = telemetry["filtered_norm_xy"]
    sx, sy = telemetry["screen_xy"]
    vel = float(telemetry["cursor_vel"])
    conf = float(telemetry["confidence"])
    dz = telemetry["deadzone_status"]
    stab = telemetry["stability_status"]
    d_stat = telemetry["dwell_status"]
    d_rem = float(telemetry["dwell_remaining_s"])
    d_prog = float(telemetry["dwell_progress"])
    c_stat = telemetry["click_status"]
    fps = float(telemetry["fps"])

    px_n, py_n = telemetry.get("palm_xy", (0.0, 0.0))
    cur_stat = telemetry.get("cursor_status", "IDLE")
    lines = [
        f"FPS: {fps:.1f}  |  CONF: {conf:.2f}  |  GESTURE: {telemetry['gesture']}",
        f"PALM CTR:  ({px_n:.3f}, {py_n:.3f}) [cyan]  |  {cur_stat}",
        f"INDEX TIP: ({rx:.3f}, {ry:.3f}) [orange]",
        f"FILTERED:  ({fx:.3f}, {fy:.3f}) [green +]  |  PX: ({sx}, {sy})",
        f"DEAD-ZONE: {dz}  |  STABILITY: {stab}  |  VEL: {vel:.2f}/s",
        f"DWELL:     {d_stat} {int(d_prog*100)}% ({d_rem:.2f}s)",
        f"CLICK:     {c_stat}",
    ]
    for idx_l, txt in enumerate(lines):
        col = (225, 240, 255)
        if idx_l == 0 and telemetry["hand_detected"]:
            col = (60, 255, 150)
        elif idx_l == 4 and dz == "LOCKED":
            col = (0, 235, 255)
        elif idx_l in (5, 6) and (d_stat in ("DWELLING", "CLICKED") or c_stat == "CLICK_EXECUTED"):
            col = (80, 255, 140)
        cv2.putText(vis, txt, (16, 28 + idx_l * 28), cv2.FONT_HERSHEY_SIMPLEX, 0.45, col, 1, cv2.LINE_AA)
    return vis


# ── Action Dispatcher (Cooldown, Hold Stability & Discrete Re-arm) ───────────

_HOLD_FRAMES = {
    "OPEN_PALM":               10,
    "CLOSED_FIST":             24,
    "THUMB_UP":                5,
    "THUMB_DOWN":              5,
    "TWO_FINGER_DOUBLE_CLICK": 2,
}

_HOLD_SECONDS = {
    "TWO_FINGER_DOUBLE_CLICK": 0.30,
}

_DISCRETE_ONCE = {"OPEN_PALM", "CLOSED_FIST", "TWO_FINGER_DOUBLE_CLICK"}


class _GestureActionGate:
    """Prevents accidental repeats via hold-frame/duration verification, cooldowns, and release debounce."""

    def __init__(self, base_cooldown: float = 1.2) -> None:
        self.base_cooldown = float(base_cooldown)
        self._last_fire: dict[str, float] = {}
        self._hold_name: str = ""
        self._hold_count: int = 0
        self._hold_start_t: float = 0.0
        self._armed: dict[str, bool] = {
            "OPEN_PALM": True,
            "CLOSED_FIST": True,
            "TWO_FINGER_DOUBLE_CLICK": True,
        }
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

    def try_dynamic(self, gesture: str, now: float) -> bool:
        if now - self._last_fire.get(gesture, 0.0) < self._cooldown_for(gesture):
            return False
        self._last_fire[gesture] = now
        self._dispatch(gesture)
        return True

    def process_static(self, gesture: str, now: float) -> bool:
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
        self._dispatch(gesture)
        return True

    def _dispatch(self, gesture: str) -> None:
        global _LAST_GESTURE_TIME
        _LAST_GESTURE_TIME = time.time()
        _publish_gesture_ui(gesture, active=True)

        if gesture == "OPEN_PALM":
            print("[Minority] OPEN PALM -> Show Desktop")
            _action_show_desktop()
        elif gesture == "CLOSED_FIST":
            print("[Minority] CLOSED FIST -> Lock Workstation")
            _action_lock_workstation()
        elif gesture == "TWO_FINGER_DOUBLE_CLICK":
            print("[Minority] TWO-FINGER HOLD (300ms) -> Double Click")
            _action_double_click()
        elif gesture == "THUMB_UP":
            print("[Minority] THUMB UP -> Volume Up")
            _action_volume_up()
        elif gesture == "THUMB_DOWN":
            print("[Minority] THUMB DOWN -> Volume Down")
            _action_volume_down()
        elif gesture == "SWIPE_RIGHT":
            print("[Minority] SWIPE RIGHT -> Next Track")
            _action_next_track()
        elif gesture == "SWIPE_LEFT":
            print("[Minority] SWIPE LEFT -> Previous Track")
            _action_prev_track()


# ── Coordinate Normalization & Screen Mapping ────────────────────────────────

def _normalize_to_roi(nx: float, ny: float, cfg: dict) -> tuple[float, float]:
    """Map webcam normalized coords into [0, 1] screen space using configurable ROI & speed."""
    x_min = float(cfg.get("roi_x_min", 0.14))
    x_max = max(x_min + 0.15, float(cfg.get("roi_x_max", 0.86)))
    y_min = float(cfg.get("roi_y_min", 0.12))
    y_max = max(y_min + 0.15, float(cfg.get("roi_y_max", 0.74)))
    speed = float(cfg.get("cursor_speed", 1.00))

    u = (nx - x_min) / (x_max - x_min)
    v = (ny - y_min) / (y_max - y_min)
    u = 0.5 + (u - 0.5) * speed
    v = 0.5 + (v - 0.5) * speed
    return max(0.0, min(1.0, u)), max(0.0, min(1.0, v))


def _norm_to_screen_px(u: float, v: float, screen_w: int, screen_h: int) -> tuple[int, int]:
    """Clamp normalized [0, 1] screen coords across the full screen area."""
    u = max(0.0, min(1.0, u))
    v = max(0.0, min(1.0, v))
    sx = int(round(u * max(1, screen_w - 1)))
    sy = int(round(v * max(1, screen_h - 1)))
    sx = max(0, min(screen_w - 1, sx))
    sy = max(0, min(screen_h - 1, sy))
    return sx, sy


def _map_to_screen(
    nx: float,
    ny: float,
    screen_w: int,
    screen_h: int,
    roi_margin: float = 0.14,
    cursor_speed: float = 1.00,
) -> tuple[float, float]:
    """Compatibility helper mapping normalized webcam coords to full screen pixel coordinates."""
    cfg = {
        "roi_x_min": roi_margin,
        "roi_x_max": 1.0 - roi_margin,
        "roi_y_min": roi_margin,
        "roi_y_max": 1.0 - roi_margin,
        "cursor_speed": cursor_speed,
    }
    u, v = _normalize_to_roi(nx, ny, cfg)
    return float(u * max(1, screen_w - 1)), float(v * max(1, screen_h - 1))


# ── Main Tracking Loop ───────────────────────────────────────────────────────

def _open_camera(index: int):
    """Open webcam preferring low-latency 30 FPS MSMF+MJPG on Windows with safe fallback."""
    backends = [cv2.CAP_MSMF, cv2.CAP_DSHOW, cv2.CAP_ANY] if _OS == "Windows" else [cv2.CAP_ANY]
    for backend in backends:
        cap = cv2.VideoCapture(index, backend)
        if cap.isOpened():
            try:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            except Exception:
                pass
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, 30)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            ret, frame = cap.read()
            if ret and frame is not None:
                return cap
            cap.release()
    return None


def _gesture_loop() -> None:
    """Background MediaPipe camera capture, cursor stabilization, 1s dwell-click, and gesture loop."""
    global _GESTURE_RUNNING, _LATEST_RAW_FRAME, _LATEST_ANNOTATED_FRAME, _LATEST_FRAME_TS

    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    cfg = _load_gesture_cfg()
    model_path = _ensure_hand_model()
    options = vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(model_path)),
        running_mode=vision.RunningMode.VIDEO,
        num_hands=1,
        min_hand_detection_confidence=0.55,
        min_hand_presence_confidence=0.55,
        min_tracking_confidence=0.55,
    )

    cap = None
    landmarker = None
    debug_win_open = False
    ui_stream_started = False

    try:
        landmarker = vision.HandLandmarker.create_from_options(options)
        cap = _open_camera(_CAMERA_INDEX)
        if cap is None:
            _GESTURE_RUNNING = False
            print("[Minority] Unable to open optical camera stream.")
            _publish_gesture_ui("NONE", "Camera unavailable", active=False)
            return

        screen_w, screen_h = _get_screen_size()
        stabilizer = CursorStabilizer(cfg)
        gate = _GestureActionGate(cfg["gesture_cooldown"])
        dwell = _DwellClickController()

        swipe_hist: collections.deque = collections.deque(maxlen=10)
        last_ts_ms = 0
        last_seen_hand = 0.0
        last_cfg_reload = time.monotonic()
        last_cursor_xy: Optional[tuple[int, int]] = None
        last_filt_uv: tuple[float, float] = (0.5, 0.5)
        suppress_until = 0.0
        last_scroll_y: Optional[float] = None
        scroll_accum = 0.0
        last_ui_mode = ""
        fps_ema = 30.0
        prev_frame_t = time.monotonic()
        prev_palm: Optional[tuple[float, float, float]] = None
        prev_dwell_visible = False

        # Background latest-frame grabber prevents capture+MediaPipe serialization lag
        cap_lock = threading.Lock()
        cap_event = threading.Event()
        cap_stop = threading.Event()
        cap_slot: dict[str, Any] = {"frame": None, "seq": 0}
        last_seq = 0

        def _cap_reader() -> None:
            while not cap_stop.is_set() and _GESTURE_RUNNING:
                ok, frm = cap.read()
                if ok and frm is not None:
                    with cap_lock:
                        cap_slot["frame"] = frm
                        cap_slot["seq"] += 1
                    cap_event.set()
                else:
                    time.sleep(0.008)

        reader_thread = threading.Thread(target=_cap_reader, name="MinorityCamReader", daemon=True)
        reader_thread.start()

        _publish_gesture_ui("TRACKING", "Minority stabilized sensors online", active=True)

        while _GESTURE_RUNNING:
            if not cap_event.wait(timeout=0.05):
                continue
            with cap_lock:
                seq = cap_slot["seq"]
                frame = cap_slot["frame"]
                cap_event.clear()
            if frame is None or seq == last_seq:
                continue
            last_seq = seq

            frame = cv2.flip(frame, 1)
            now = time.monotonic()
            dt_frame = max(1e-3, now - prev_frame_t)
            prev_frame_t = now
            fps_ema = fps_ema * 0.85 + (1.0 / dt_frame) * 0.15

            if _CFG_DIRTY.is_set() or (now - last_cfg_reload) >= 1.0:
                _CFG_DIRTY.clear()
                cfg = _load_gesture_cfg()
                stabilizer.configure(cfg)
                gate.base_cooldown = float(cfg["gesture_cooldown"])
                last_cfg_reload = now

            ts_ms = max(last_ts_ms + 1, int(now * 1000))
            last_ts_ms = ts_ms

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            res = landmarker.detect_for_video(mp_img, ts_ms)

            lm = None
            mode_label = "NONE"
            dz_status = "IDLE"
            stab_status = "NO_HAND"
            d_status = "IDLE"
            d_prog = 0.0
            d_rem = float(cfg.get("dwell_time_s", 1.0))
            d_visible = False
            c_status = "IDLE"
            vel = 0.0
            conf = 0.0
            ix, iy = 0.0, 0.0
            px, py = 0.0, 0.0
            cursor_status = "NO_HAND"
            filt_u, filt_v = last_filt_uv
            sx, sy = (last_cursor_xy or (screen_w // 2, screen_h // 2))

            if not res.hand_landmarks:
                dwell.reset_countdown()
                hand_lost_long = (now - last_seen_hand) > 0.35
                if hand_lost_long:
                    stabilizer.reset()
                swipe_hist.clear()
                gate.reset_hold(hard=hand_lost_long)
                last_scroll_y = None
                scroll_accum = 0.0
                if last_ui_mode != "NONE":
                    _publish_gesture_ui("NONE", f"No hand | {fps_ema:.0f} FPS", active=True)
                    last_ui_mode = "NONE"
            else:
                last_seen_hand = now
                lm = res.hand_landmarks[0]
                if res.handedness and res.handedness[0]:
                    conf = float(res.handedness[0][0].score)
                states = _finger_states(lm)
                ix, iy = states["index_tip"]
                px, py = states["palm_xy"]

                # 1. Dynamic swipe gestures (multi-finger wave only)
                dyn = detect_dynamic_swipe(swipe_hist, states, now)
                if dyn != "NONE" and now >= suppress_until:
                    dwell.reset_countdown()
                    stabilizer.reset()
                    last_scroll_y = None
                    scroll_accum = 0.0
                    dz_status = "PAUSED"
                    stab_status = "SWIPE"
                    c_status = "PAUSED"
                    cursor_status = f"PAUSED ({dyn})"
                    if gate.try_dynamic(dyn, now):
                        suppress_until = now + 0.35
                        last_ui_mode = dyn
                    mode_label = dyn
                else:
                    static_g = classify_static_gesture(states)
                    if now < suppress_until and static_g in _HOLD_FRAMES:
                        static_g = "TRACKING"

                    # 2. Two-finger vertical scroll (index + middle + thumb out)
                    if static_g == "TWO_FINGER_SCROLL":
                        dwell.reset_countdown()
                        stabilizer.reset()
                        gate.reset_hold()
                        dz_status = "PAUSED"
                        stab_status = "SCROLLING"
                        c_status = "PAUSED"
                        cursor_status = "PAUSED (SCROLL)"
                        sy_cur = states["scroll_y"]
                        if last_scroll_y is not None:
                            dy = sy_cur - last_scroll_y
                            last_scroll_y = sy_cur
                            if abs(dy) > 0.0025:
                                scroll_accum += -dy * cfg["scroll_speed"]
                                steps = int(scroll_accum)
                                if steps != 0:
                                    scroll_accum -= steps
                                    _scroll_vertical(steps)
                                    direction = "Scroll Up" if steps > 0 else "Scroll Down"
                                    if last_ui_mode != direction:
                                        _publish_gesture_ui("TWO_FINGER_SCROLL", direction, active=True)
                                        last_ui_mode = direction
                        else:
                            last_scroll_y = sy_cur
                            scroll_accum = 0.0
                            if last_ui_mode != "TWO_FINGER_SCROLL":
                                _publish_gesture_ui("TWO_FINGER_SCROLL", "Two-finger scroll", active=True)
                                last_ui_mode = "TWO_FINGER_SCROLL"
                        mode_label = "TWO_FINGER_SCROLL"

                    # 3. Discrete static gestures (Open Palm, Closed Fist, Thumb Up/Down, Two-Finger Double-Click)
                    elif static_g in _HOLD_FRAMES:
                        dwell.reset_countdown()
                        stabilizer.reset()
                        last_scroll_y = None
                        scroll_accum = 0.0
                        dz_status = "PAUSED"
                        stab_status = static_g
                        palm_speed = 0.0
                        if prev_palm is not None:
                            dt_p = max(1e-3, now - prev_palm[2])
                            palm_speed = math.hypot(states["palm_x"] - prev_palm[0], states["palm_y"] - prev_palm[1]) / dt_p
                        prev_palm = (states["palm_x"], states["palm_y"], now)

                        if (static_g == "OPEN_PALM" and palm_speed > 0.28) or (static_g == "CLOSED_FIST" and conf < 0.70):
                            gate.reset_hold()
                            fired = False
                        else:
                            fired = gate.process_static(static_g, now)
                        if static_g == "TWO_FINGER_DOUBLE_CLICK":
                            c_status = "DOUBLE_CLICK" if fired else (
                                "RELEASE_TO_REARM" if not gate._armed.get(static_g, True) else "HOLD_300MS"
                            )
                            cursor_status = "PAUSED (2x CLICK)"
                        else:
                            c_status = "PAUSED"
                            cursor_status = f"PAUSED ({static_g})"
                        mode_label = static_g
                        if not fired and static_g != last_ui_mode:
                            _publish_gesture_ui(static_g, active=True)
                            last_ui_mode = static_g

                    # 4. Whole-hand palm-center cursor (index finger shown alone) + 1s Dwell-Click
                    elif static_g == "CURSOR_MOVE":
                        last_scroll_y = None
                        scroll_accum = 0.0
                        gate.reset_hold()
                        cursor_status = "ACTIVE (PALM)"

                        raw_u, raw_v = _normalize_to_roi(px, py, cfg)
                        stab_res = stabilizer.update(raw_u, raw_v, screen_w, screen_h, cfg, now)
                        sx, sy = stab_res["screen_xy"]
                        filt_u, filt_v = stab_res["filtered_norm_xy"]
                        last_filt_uv = (filt_u, filt_v)
                        vel = stab_res["velocity"]
                        dz_status = stab_res["deadzone_status"]

                        if last_cursor_xy is None or (sx, sy) != last_cursor_xy:
                            _move_cursor(sx, sy)
                            last_cursor_xy = (sx, sy)

                        d_res = dwell.update(sx, sy, vel, cfg, now)
                        d_prog = d_res["progress"]
                        d_rem = d_res["remaining_s"]
                        stab_status = d_res["stability_status"]
                        d_status = d_res["dwell_status"]
                        c_status = d_res["click_status"]
                        d_visible = d_status in ("DWELLING", "CLICKED")

                        if d_res["fired"]:
                            _publish_gesture_ui("DWELL_CLICK", f"Clicked ({sx}, {sy})", active=True)
                            last_ui_mode = "DWELL_CLICK"
                            mode_label = "DWELL_CLICK"
                        else:
                            mode_label = "CURSOR_MOVE"
                            if d_status == "DWELLING":
                                _publish_gesture_ui(
                                    "CURSOR_MOVE",
                                    f"Dwell {int(d_prog * 100)}% ({d_rem:.1f}s) | {dz_status}",
                                    active=True,
                                )
                                last_ui_mode = "DWELLING"
                            elif last_ui_mode != "CURSOR_MOVE":
                                _publish_gesture_ui(
                                    "CURSOR_MOVE",
                                    f"Palm ({sx},{sy}) {dz_status} | {fps_ema:.0f} FPS",
                                    active=True,
                                )
                                last_ui_mode = "CURSOR_MOVE"

                    # 5. Non-cursor standby -> cursor stays stationary
                    else:
                        dwell.reset_countdown()
                        stabilizer.reset()
                        gate.reset_hold()
                        last_scroll_y = None
                        scroll_accum = 0.0
                        cursor_status = "DISABLED (SHOW INDEX)"
                        dz_status = "DISABLED"
                        stab_status = "POSE_REQUIRED"
                        c_status = "DISABLED"
                        mode_label = "TRACKING"
                        if last_ui_mode != "TRACKING":
                            _publish_gesture_ui("TRACKING", f"Show index to move | {fps_ema:.0f} FPS", active=True)
                            last_ui_mode = "TRACKING"

            if d_visible or prev_dwell_visible:
                _publish_dwell_ui(sx, sy, d_prog, d_rem, d_status, d_visible)
                prev_dwell_visible = d_visible

            filt_cam_xy = _roi_to_cam_xy(filt_u, filt_v, cfg)
            telemetry = {
                "hand_detected": lm is not None,
                "palm_xy": (px, py),
                "raw_index_xy": (ix, iy),
                "cursor_status": cursor_status,
                "filtered_norm_xy": (filt_u, filt_v),
                "filtered_cam_xy": filt_cam_xy,
                "screen_xy": (sx, sy),
                "cursor_vel": vel,
                "confidence": conf,
                "deadzone_status": dz_status,
                "stability_status": stab_status,
                "dwell_status": d_status,
                "dwell_progress": d_prog,
                "dwell_remaining_s": d_rem,
                "click_status": c_status,
                "gesture": mode_label,
                "fps": fps_ema,
            }
            _update_telemetry(**telemetry)
            annotated = _draw_debug_frame(frame, lm, cfg, telemetry)

            with _FRAME_LOCK:
                _LATEST_RAW_FRAME = frame
                _LATEST_ANNOTATED_FRAME = annotated
                _LATEST_FRAME_TS = now

            if cfg.get("debug_overlay", False):
                if _PLAYER_REF is not None and hasattr(_PLAYER_REF, "start_camera_stream"):
                    if not ui_stream_started:
                        try:
                            _PLAYER_REF.start_camera_stream()
                            ui_stream_started = True
                        except Exception:
                            pass
                else:
                    try:
                        cv2.imshow(_DEBUG_WIN_NAME, annotated)
                        cv2.waitKey(1)
                        debug_win_open = True
                    except Exception:
                        pass
            elif debug_win_open:
                try:
                    cv2.destroyWindow(_DEBUG_WIN_NAME)
                except Exception:
                    pass
                debug_win_open = False
    except Exception as e:
        print(f"[Minority] Gesture engine exception: {e}")
    finally:
        try:
            cap_stop.set()
            if "reader_thread" in locals() and reader_thread.is_alive():
                reader_thread.join(timeout=1.0)
        except Exception:
            pass
        _release_mouse_buttons()
        _publish_dwell_ui(0, 0, 0.0, 0.0, "IDLE", False)
        if ui_stream_started and _PLAYER_REF is not None and hasattr(_PLAYER_REF, "stop_camera_stream"):
            try:
                _PLAYER_REF.stop_camera_stream()
            except Exception:
                pass
        if debug_win_open:
            try:
                cv2.destroyWindow(_DEBUG_WIN_NAME)
            except Exception:
                pass
        if landmarker is not None:
            try:
                landmarker.close()
            except Exception:
                pass
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        with _FRAME_LOCK:
            _LATEST_RAW_FRAME = None
            _LATEST_ANNOTATED_FRAME = None
            _LATEST_FRAME_TS = 0.0
        _update_telemetry(
            hand_detected=False, gesture="NONE", deadzone_status="IDLE",
            stability_status="IDLE", dwell_status="IDLE", dwell_progress=0.0,
            click_status="IDLE", confidence=0.0, fps=0.0,
        )
        _GESTURE_RUNNING = False
        _publish_gesture_ui("", "", active=False)


# ── Public Control & Tool Entrypoint ─────────────────────────────────────────

def start_gesture_engine(
    camera_index: Optional[int] = None,
    cursor_speed: Optional[float] = None,
    player: Any = None,
) -> str:
    """Activate the MediaPipe Minority stabilized index-finger cursor & 1s dwell-click engine."""
    global _GESTURE_RUNNING, _GESTURE_THREAD, _CAMERA_INDEX

    if player is not None:
        set_player(player)

    cfg = _load_gesture_cfg()
    _CAMERA_INDEX = int(camera_index) if camera_index is not None else int(cfg.get("camera_index", 0))

    if cursor_speed is not None:
        try:
            from memory.config_manager import save_gesture_config
            save_gesture_config({"cursor_speed": max(0.3, min(2.5, float(cursor_speed)))})
            cfg = _load_gesture_cfg()
        except Exception:
            pass

    with _ENGINE_LOCK:
        if is_gesture_running():
            return "Project Minority: MediaPipe stabilized dwell-click control is already active."
        _GESTURE_RUNNING = True
        _GESTURE_THREAD = threading.Thread(
            target=_gesture_loop, name="MinorityMediaPipeEngine", daemon=True
        )
        _GESTURE_THREAD.start()

    return (
        "[MINORITY] MEDIAPIPE WHOLE-HAND CURSOR & 1S DWELL / 2-FINGER 2X-CLICK ACTIVE\n"
        + "=" * 60 + "\n"
        + f"Camera: {_CAMERA_INDEX} | Speed: {cfg['cursor_speed']:.2f}x | DeadZone: {cfg['deadzone_enter_px']:.1f}/{cfg['deadzone_exit_px']:.1f}px | Dwell: {cfg['dwell_time_s']:.1f}s\n"
        + "* Index Finger (Palm)      : Move whole hand to steer cursor (finger-only motion locked)\n"
        + f"* Hold Still {cfg['dwell_time_s']:.1f}s          : Automatic single left click (move away to re-arm)\n"
        + "* Index + Middle (Thumb in): Hold 300ms for single Double-Click (release to re-arm)\n"
        + "* Index + Middle + Thumb   : Smooth vertical scroll\n"
        + "* Open Palm / Closed Fist  : Show desktop / Lock Windows\n"
        + "* Thumb Up/Down & Swipes   : Volume Up/Down & Next/Previous track\n"
        + "=" * 60
    )


def stop_gesture_engine() -> str:
    """Stop the MediaPipe gesture tracking engine and release the webcam."""
    global _GESTURE_RUNNING
    with _ENGINE_LOCK:
        if not _GESTURE_RUNNING:
            _publish_dwell_ui(0, 0, 0.0, 0.0, "IDLE", False)
            _publish_gesture_ui("", "", active=False)
            return "Project Minority: Gesture engine is currently in standby."
        _GESTURE_RUNNING = False
        t = _GESTURE_THREAD
    if t is not None and t.is_alive():
        t.join(timeout=2.5)
    _publish_dwell_ui(0, 0, 0.0, 0.0, "IDLE", False)
    _publish_gesture_ui("", "", active=False)
    return "Project Minority: Spatial gesture tracking halted. Camera hardware released."


def get_gesture_status() -> str:
    """Return real-time telemetry for the Minority MediaPipe dwell-click engine."""
    now = time.time()
    last_sec = int(now - _LAST_GESTURE_TIME) if _LAST_GESTURE_TIME > 0 else 999
    cfg = _load_gesture_cfg()
    t = get_debug_telemetry()
    return (
        "[MINORITY] ENGINE TELEMETRY:\n"
        f"* Status:          {'ENGAGED (MediaPipe HandLandmarker)' if is_gesture_running() else 'STANDBY'}\n"
        f"* FPS / Conf:      {t['fps']:.1f} FPS | confidence={t['confidence']:.2f}\n"
        f"* DeadZone / Stab: {t['deadzone_status']} | {t['stability_status']} | vel={t['cursor_vel']:.2f}/s\n"
        f"* Dwell / Click:   {t['dwell_status']} ({int(t['dwell_progress']*100)}%, {t['dwell_remaining_s']:.1f}s) | {t['click_status']}\n"
        f"* Raw -> Screen:   {t['raw_index_xy']} -> {t['filtered_norm_xy']} -> px={t['screen_xy']}\n"
        f"* Speed / Filter:  {cfg['cursor_speed']:.2f}x | min_cutoff={cfg['min_cutoff']}, beta={cfg['beta']}, ema={cfg['smoothing_strength']}\n"
        f"* Last Action:     {_LAST_GESTURE_NAME} ({_LAST_GESTURE_DETAIL or 'idle'}, {last_sec}s ago)"
    )


def gesture_control(parameters: dict, player=None, **kwargs) -> str:
    """Main entrypoint for the gesture_control tool."""
    params = dict(parameters or {})
    action = str(params.get("action") or "start").lower().strip()
    cam_idx = params.get("camera_index")
    speed = params.get("cursor_speed") or params.get("speed")

    if player is not None:
        set_player(player)
        try:
            player.write_log(f"[Minority] Directive: {action}")
        except Exception:
            pass

    try:
        if action in ("start", "enable", "on", "activate", "launch"):
            return start_gesture_engine(
                camera_index=int(cam_idx) if cam_idx is not None else None,
                cursor_speed=float(speed) if speed is not None else None,
                player=player,
            )
        if action in ("stop", "disable", "off", "halt", "kill"):
            return stop_gesture_engine()
        if action in ("status", "telemetry", "info"):
            return get_gesture_status()
        if action in ("debug", "debug_on"):
            from memory.config_manager import save_gesture_config
            save_gesture_config({"debug_overlay": True})
            notify_config_updated()
            return "Project Minority: Debug overlay enabled."
        if action in ("debug_off", "hide_debug"):
            from memory.config_manager import save_gesture_config
            save_gesture_config({"debug_overlay": False})
            notify_config_updated()
            return "Project Minority: Debug overlay disabled."
        if action in ("calibrate", "set_speed", "set_smoothing", "set_dwell", "sensitivity"):
            from memory.config_manager import save_gesture_config
            updates: dict[str, Any] = {}
            if speed is not None:
                updates["cursor_speed"] = max(0.3, min(2.5, float(speed)))
            for k, lo, hi in (
                ("smoothing_strength", 0.0, 1.0),
                ("min_cutoff", 0.1, 5.0),
                ("beta", 0.0, 20.0),
                ("deadzone_enter_px", 0.5, 20.0),
                ("deadzone_exit_px", 1.0, 35.0),
                ("dwell_time_s", 0.4, 5.0),
                ("dwell_radius_px", 8.0, 80.0),
                ("dwell_rearm_px", 15.0, 140.0),
                ("dwell_cooldown_s", 0.1, 3.0),
            ):
                if params.get(k) is not None:
                    updates[k] = max(lo, min(hi, float(params[k])))
            if updates:
                save_gesture_config(updates)
                notify_config_updated()
                return f"Project Minority: Calibration updated -> {updates}"
            return "Provide cursor_speed, smoothing_strength, min_cutoff, beta, deadzone_enter_px, deadzone_exit_px, dwell_time_s, or dwell_radius_px."
        return (
            f"Unknown Minority directive '{action}'. "
            "Available actions: start, stop, status, calibrate, debug_on, debug_off."
        )
    except Exception as e:
        return f"Minority Gesture Engine encountered error: {e}"


TOOL = {
    "name": "gesture_control",
    "description": (
        "Project Minority: MediaPipe whole-hand palm-center cursor (activated when index finger is shown), "
        "1-second dwell left click, and 300ms two-finger double-click (index+middle extended, thumb/ring/pinky folded) "
        "for Ultron. Supports two-finger+thumb scroll, open palm (show desktop), closed fist (lock Windows), "
        "thumb up/down (volume), and swipe left/right (track skip). Actions: start, stop, status, calibrate."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "start | stop | status | calibrate | debug_on | debug_off"
            },
            "camera_index": {
                "type": "INTEGER",
                "description": "Webcam device index (default: 0)"
            },
            "cursor_speed": {
                "type": "NUMBER",
                "description": "Cursor sensitivity multiplier 0.3–2.5 (default: 1.00)"
            },
            "deadzone_enter_px": {
                "type": "NUMBER",
                "description": "Dead-zone enter threshold in pixels (default: 4.0)"
            },
            "deadzone_exit_px": {
                "type": "NUMBER",
                "description": "Dead-zone exit threshold in pixels (default: 8.0)"
            },
            "smoothing_strength": {
                "type": "NUMBER",
                "description": "Adaptive EMA smoothing strength 0.0–1.0 (default: 0.65)"
            },
            "dwell_time_s": {
                "type": "NUMBER",
                "description": "Dwell hover duration in seconds before auto-click (default: 1.0)"
            },
            "dwell_radius_px": {
                "type": "NUMBER",
                "description": "Stability threshold radius in pixels during dwell (default: 26.0)"
            }
        },
        "required": ["action"]
    },
    "handler": gesture_control,
}
