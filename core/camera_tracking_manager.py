# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/camera_tracking_manager.py — Centralized Single-Owner Camera Resource & Tracking Manager.

Manages ULTRON's three strictly independent camera-based cursor tracking modes:
  - "hand" : Independent Hand Tracking Mode (MediaPipe HandLandmarker)
  - "face" : Independent Face Tracking Mode (MediaPipe FaceLandmarker head pose)
  - "eye"  : Independent Eye Tracking Mode  (MediaPipe FaceLandmarker iris gaze)

Architectural guarantees:
  1. Single camera capture owner (`DirectShow` + MJPG 640x480 @ target 60/30 FPS, buffersize=1)
  2. Strict single-active-mode enforcement — never runs all three models in background
  3. Decoupled Capture thread -> 1-slot latest-frame-only buffer -> Inference thread -> Lazy UI preview
     (zero unbounded frame queues, stale frames dropped automatically)
  4. Zero JPEG encode/decode overhead — UI preview consumes fast direct RGB frames on demand
  5. Centralized cursor execution through `core.input_control_agent.get_input_control_agent()`
  6. Independent Emergency Stop hook (`Esc x 2` / voice `"Stop camera control"`) immediately halts
     cursor updates, cancels pending clicks, and releases all held mouse buttons
  7. Full resource release on stop/switch (threads joined, camera released, model closed, buffers cleared)
"""
from __future__ import annotations

import gc
import platform
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Optional

import cv2
import numpy as np

from core.precision_cursor_filter import get_display_metrics

_OS = platform.system()
VALID_MODES = ("hand", "face", "eye")

# ── Shared Desktop-Only Auto Double-Click Detection (Hand, Face & Eye) ───────

_DESKTOP_UIA_LOCAL = threading.local()
_UIA_LIST_ITEM_TYPE = 50007
_UIA_ICON_CHILD_TYPES = (50006, 50020)  # Image, Text inside a desktop ListItem


def _win32_class_name(hwnd: int) -> str:
    if not hwnd:
        return ""
    import ctypes
    buf = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _is_desktop_surface_point(x: int, y: int) -> bool:
    """Fast Win32 check (<0.1ms): True ONLY for the bare Windows Desktop icon layer.

    Rejects Taskbar (Shell_TrayWnd), Start Menu, context menus (#32768),
    File Explorer windows (CabinetWClass / DirectUIHWND), Chrome, VS Code, ULTRON, etc.
    """
    if _OS != "Windows":
        return False
    try:
        import ctypes
        import ctypes.wintypes as wt
        user32 = ctypes.windll.user32
        hwnd = user32.WindowFromPoint(wt.POINT(int(x), int(y)))
        if not hwnd:
            return False
        chain: list[str] = []
        cur = hwnd
        for _ in range(4):
            if not cur:
                break
            chain.append(_win32_class_name(cur))
            cur = user32.GetParent(cur)
        return (
            bool(chain)
            and chain[0] == "SysListView32"
            and "SHELLDLL_DefView" in chain
            and ("Progman" in chain or "WorkerW" in chain)
        )
    except Exception:
        return False


def _get_thread_uia():
    """Lazily initialize COM IUIAutomation once per worker thread."""
    if getattr(_DESKTOP_UIA_LOCAL, "failed", False):
        return None
    uia = getattr(_DESKTOP_UIA_LOCAL, "uia", None)
    if uia is not None:
        return uia
    try:
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(uia_mod.CUIAutomation, interface=uia_mod.IUIAutomation)
        _DESKTOP_UIA_LOCAL.uia = uia
        return uia
    except Exception:
        _DESKTOP_UIA_LOCAL.failed = True
        return None


def is_desktop_icon_at(x: int, y: int) -> bool:
    """Return True ONLY when (x, y) lies directly over a Windows Desktop app/folder/shortcut icon.

    Empty desktop wallpaper and all non-desktop windows return False -> single-click preserved.
    """
    if not _is_desktop_surface_point(x, y):
        return False
    uia = _get_thread_uia()
    if uia is None:
        return False
    try:
        import ctypes.wintypes as wt
        el = uia.ElementFromPoint(wt.POINT(int(x), int(y)))
        if el is None:
            return False
        ct = int(el.CurrentControlType)
        if ct == _UIA_LIST_ITEM_TYPE:
            return True
        if ct in _UIA_ICON_CHILD_TYPES:
            walker = uia.ControlViewWalker
            parent = walker.GetParentElement(el) if walker is not None else None
            if parent is not None and int(parent.CurrentControlType) == _UIA_LIST_ITEM_TYPE:
                return True
        return False
    except Exception:
        return False


_is_desktop_icon_at = is_desktop_icon_at

# ── Shared Deliberate Single Bilateral Blink -> Show Desktop (Face & Eye) ───

_BLINK_R_EAR = (33, 160, 158, 133, 153, 144)
_BLINK_L_EAR = (362, 385, 387, 263, 373, 380)


def _ear_from_lm(lm, indices: tuple[int, int, int, int, int, int]) -> float:
    import math
    if lm is None or len(lm) < 400:
        return 0.0
    p1, p2, p3, p4, p5, p6 = (lm[i] for i in indices)
    horiz = math.hypot(float(p1.x) - float(p4.x), float(p1.y) - float(p4.y))
    if horiz < 1e-5:
        return 0.0
    v1 = math.hypot(float(p2.x) - float(p6.x), float(p2.y) - float(p6.y))
    v2 = math.hypot(float(p3.x) - float(p5.x), float(p3.y) - float(p5.y))
    return (v1 + v2) / (2.0 * horiz)


def trigger_show_desktop() -> None:
    """Trigger Windows Show Desktop (Win+D) safely via existing computer_control helper."""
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


class BilateralBlinkDesktopDetector:
    """Detect one calibrated deliberate bilateral blink (both eyes closed) -> Show Desktop.

    - Learns each user's open-eye baseline EAR during calibration (`set_baseline`) so
      closing both eyes works accurately across eye shapes, camera angles, and lighting.
    - Blendshape primary rule (`min >= 0.46 and mean >= 0.54`) accepts slightly asymmetric
      real blinks while rejecting single-eye winks and looking down.
    - Allows 1 noisy/open frame mid-blink without wiping the hold timer.
    - Hold threshold `0.20s` (~6 frames @ 30 FPS) rejects fast involuntary micro-blinks
      while feeling responsive on a single deliberate blink; `2.5s` cooldown + full re-open
      prevents accidental Win+D double-toggling.
    """

    def __init__(
        self,
        *,
        hold_s: float = 0.20,
        cooldown_s: float = 2.5,
        close_min_bs: float = 0.46,
        close_mean_bs: float = 0.54,
        open_bs: float = 0.30,
        close_ear: float = 0.17,
        open_ear: float = 0.20,
    ) -> None:
        self.hold_s = float(hold_s)
        self.cooldown_s = float(cooldown_s)
        self.close_min_bs = float(close_min_bs)
        self.close_mean_bs = float(close_mean_bs)
        self.open_bs = float(open_bs)
        self.close_ear = float(close_ear)
        self.open_ear = float(open_ear)
        self._base_ear: float = 0.0
        self._armed: bool = True
        self._closed_since: Optional[float] = None
        self._last_closed_t: float = -999.0
        self._miss_frames: int = 0
        self._last_fire: float = -999.0
        self._last_dbg_t: float = -999.0

    def set_baseline(self, base_ear: float) -> None:
        val = float(base_ear)
        if 0.12 <= val <= 0.50:
            self._base_ear = val

    def reset(self) -> None:
        self._closed_since = None
        self._last_closed_t = -999.0
        self._miss_frames = 0
        self._armed = True

    def update(
        self,
        bl: float,
        br: float,
        now: float,
        *,
        ear_mean: float = 0.0,
        lm: Any = None,
    ) -> bool:
        bl_f, br_f = float(bl), float(br)
        now_f = float(now)
        if ear_mean <= 0.0 and lm is not None:
            r_e = _ear_from_lm(lm, _BLINK_R_EAR)
            l_e = _ear_from_lm(lm, _BLINK_L_EAR)
            if r_e > 0.0 and l_e > 0.0:
                ear_mean = 0.5 * (r_e + l_e)

        eff_close_ear = (
            max(0.11, min(0.21, self._base_ear * 0.62))
            if self._base_ear > 0.0
            else self.close_ear
        )
        eff_open_ear = (
            max(0.16, self._base_ear * 0.78)
            if self._base_ear > 0.0
            else self.open_ear
        )

        bs_min = min(bl_f, br_f)
        bs_mean = 0.5 * (bl_f + br_f)
        bs_closed = (bs_min >= self.close_min_bs) and (bs_mean >= self.close_mean_bs)
        ear_closed = (ear_mean > 0.0) and (ear_mean < eff_close_ear) and (max(bl_f, br_f) >= 0.32)
        both_closed = bs_closed or ear_closed

        both_open = (max(bl_f, br_f) < self.open_bs) and (
            ear_mean <= 0.0 or ear_mean >= eff_open_ear
        )

        if not self._armed:
            if both_open:
                self._armed = True
                self._closed_since = None
                self._miss_frames = 0
            return False

        if both_closed:
            self._miss_frames = 0
            if self._closed_since is None or (now_f - self._last_closed_t) > 0.12:
                self._closed_since = now_f
            self._last_closed_t = now_f
            dur = now_f - self._closed_since
            if dur >= self.hold_s and (now_f - self._last_fire) >= self.cooldown_s:
                self._armed = False
                self._closed_since = None
                self._miss_frames = 0
                self._last_fire = now_f
                print(
                    f"[BlinkDesktop] SHOW_DESKTOP fired "
                    f"(bl={bl_f:.2f}, br={br_f:.2f}, ear={ear_mean:.3f}, base={self._base_ear:.3f}, dur={dur*1000:.0f}ms)"
                )
                return True
        elif self._closed_since is not None:
            # Tolerate 1 noisy frame mid-blink without resetting the deliberate blink timer
            self._miss_frames += 1
            if self._miss_frames > 1:
                dur = now_f - self._closed_since
                if dur >= 0.09 and (now_f - self._last_dbg_t) >= 1.5:
                    self._last_dbg_t = now_f
                    print(
                        f"[BlinkDesktop] blink ended early "
                        f"(bl={bl_f:.2f}, br={br_f:.2f}, ear={ear_mean:.3f}, base={self._base_ear:.3f}, dur={dur*1000:.0f}ms)"
                    )
                self._closed_since = None
                self._miss_frames = 0
        return False


class BaseTrackingMode(ABC):
    """Interface implemented by each strictly independent tracking mode."""

    mode_name: str = "base"

    @abstractmethod
    def initialize(self, display_metrics: dict[str, Any]) -> None:
        """Load ONLY this mode's model and initialize filters."""

    @abstractmethod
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
        """Run inference, cursor update, click logic, and optional lightweight overlay."""

    def reload_config(self) -> None:
        """Reload mode configuration dynamically when user changes sliders."""

    def recalibrate(self) -> str:
        """Trigger mode-specific recalibration (neutral face pose / 5-point eye grid)."""
        return f"{self.mode_name.title()} tracking recalibration started."

    def on_pause_changed(self, paused: bool) -> None:
        """Reset dwell timers and release held buttons when paused."""

    @abstractmethod
    def close(self) -> None:
        """Release model handles and free memory cleanly."""


def _open_low_latency_camera(index: int, width: int = 640, height: int = 480, target_fps: int = 30):
    """Open webcam preferring low-latency DirectShow + MJPG @ 30 FPS with smart exposure lock.

    On Windows laptop webcams, requesting 60 FPS under default auto-exposure often drops the
    sensor to 15 FPS in indoor lighting. Setting MJPG 640x480 @ 30 FPS with exposure=-5
    doubles true capture FPS (15 -> 30+ FPS) while verifying brightness (luma >= 45) so
    very dark rooms automatically fall back to auto-exposure cleanly.
    """
    if _OS == "Windows":
        backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY]
    else:
        backends = [cv2.CAP_ANY]

    for backend in backends:
        cap = None
        try:
            cap = cv2.VideoCapture(int(index), backend)
            if not cap.isOpened():
                if cap is not None:
                    cap.release()
                continue
            try:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            except Exception:
                pass
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(width))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(height))
            cap.set(cv2.CAP_PROP_FPS, int(target_fps))
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

            # Unlock 30 FPS shutter on DirectShow webcams unless frame becomes too dark
            if _OS == "Windows" and backend == cv2.CAP_DSHOW:
                try:
                    cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.25)
                    cap.set(cv2.CAP_PROP_EXPOSURE, -5)
                    ok_e, frm_e = False, None
                    for _ in range(3):
                        ok_e, frm_e = cap.read()
                    if not ok_e or frm_e is None or float(frm_e.mean()) < 45.0:
                        # Too dark for fixed shutter -> revert smoothly to auto-exposure
                        cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.75)
                except Exception:
                    pass

            ok, frm = cap.read()
            if ok and frm is not None and frm.size > 0:
                return cap
            cap.release()
        except Exception:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    return None


class CameraTrackingManager:
    """Single-owner camera & tracking coordinator across Hand, Face, and Eye modes."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active_mode: Optional[str] = None
        self._tracker: Optional[BaseTrackingMode] = None
        self._running_event = threading.Event()
        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._cfg_dirty = threading.Event()

        self._cap = None
        self._cap_thread: Optional[threading.Thread] = None
        self._infer_thread: Optional[threading.Thread] = None
        self._cursor_thread: Optional[threading.Thread] = None
        self._camera_index: int = 0
        self._player: Any = None
        self._ui_stream_started: bool = False
        self._estop_registered: bool = False

        # Dedicated 60 Hz smooth cursor interpolation target slot (zero stepping, anti-teleport)
        self._cursor_lock = threading.Lock()
        self._cursor_target_xy: Optional[tuple[float, float]] = None
        self._cursor_target_ts: float = 0.0
        self._cursor_precision: bool = False
        self._cursor_dwell_lock: bool = False
        self._cursor_active: bool = False
        self._cursor_fps: float = 0.0

        # 1-slot latest-frame-only capture buffer (drops stale frames, zero backlog)
        self._slot_lock = threading.Lock()
        self._slot_event = threading.Event()
        self._slot_frame: Optional[np.ndarray] = None
        self._slot_seq: int = 0
        self._slot_ts: float = 0.0
        self._capture_fps: float = 0.0

        # Latest shared frames for UI preview & screen_processor
        self._frame_lock = threading.Lock()
        self._latest_raw: Optional[np.ndarray] = None
        self._latest_annotated: Optional[np.ndarray] = None
        self._latest_frame_ts: float = 0.0
        self._preview_last_poll_ts: float = 0.0
        self._preview_rgb: Optional[np.ndarray] = None
        self._mirrored_bufs: list[Optional[np.ndarray]] = [None, None]
        self._render_fps: float = 0.0
        self._last_render_ts: float = 0.0

        # Live telemetry snapshot
        self._tele_lock = threading.Lock()
        self._telemetry: dict[str, Any] = self._empty_telemetry()

    @staticmethod
    def _empty_telemetry(mode: Optional[str] = None) -> dict[str, Any]:
        return {
            "active_mode": mode or "NONE",
            "running": bool(mode),
            "paused": False,
            "hand_detected": False,
            "face_detected": False,
            "eyes_detected": False,
            "target_detected": False,
            "raw_index_xy": (0.0, 0.0),
            "palm_xy": (0.0, 0.0),
            "filtered_norm_xy": (0.5, 0.5),
            "filtered_cam_xy": (0.5, 0.5),
            "screen_xy": (0, 0),
            "cursor_vel": 0.0,
            "confidence": 0.0,
            "deadzone_status": "IDLE",
            "stability_status": "IDLE",
            "precision_active": False,
            "dwell_status": "IDLE",
            "dwell_progress": 0.0,
            "dwell_remaining_s": 0.5,
            "click_status": "READY",
            "gesture": "NONE",
            "cursor_status": "IDLE",
            "calibrated": False,
            "calibration_status": "",
            "calibration_quality": "",
            "needs_recalibration": False,
            "display_resolution": "",
            "display_dpi_scale": 1.0,
            "fps": 0.0,
            "capture_fps": 0.0,
            "inference_fps": 0.0,
            "gaze_fps": 0.0,
            "cursor_fps": 0.0,
            "render_fps": 0.0,
            "latency_ms": 0.0,
            "cpu_percent": 0.0,
            "dropped_frames": 0,
        }

    def set_player(self, player: Any) -> None:
        if player is not None:
            self._player = player

    def notify_config_updated(self) -> None:
        self._cfg_dirty.set()

    def _ensure_estop_hook(self) -> None:
        if self._estop_registered:
            return
        try:
            from core.safety_gate import get_emergency_stop
            get_emergency_stop().register_callback(self._on_emergency_stop)
            self._estop_registered = True
        except Exception:
            pass

    def _on_emergency_stop(self, reason: str) -> None:
        """Called asynchronously by EmergencyStopController (Esc x 2 or Stop command)."""
        if not self.is_running():
            return
        # Immediately halt cursor updates before joining threads
        self._stop_event.set()
        self._paused_event.set()
        try:
            from core.input_control_agent import get_input_control_agent
            get_input_control_agent().release_all_inputs()
        except Exception:
            pass
        # Tear down camera & tracker on a non-blocking helper thread if called from hook thread
        threading.Thread(
            target=self.stop_all,
            kwargs={"reason": reason or "Emergency stop"},
            name="UltronCamEstopTeardown",
            daemon=True,
        ).start()

    def is_running(self, mode: Optional[str] = None) -> bool:
        alive = bool(
            self._running_event.is_set()
            and self._infer_thread is not None
            and self._infer_thread.is_alive()
        )
        if not alive:
            return False
        if mode is not None:
            return self._active_mode == str(mode).strip().lower()
        return True

    def active_mode(self) -> Optional[str]:
        return self._active_mode if self.is_running() else None

    def is_paused(self) -> bool:
        return bool(self._paused_event.is_set())

    def get_telemetry(self) -> dict[str, Any]:
        with self._tele_lock:
            return dict(self._telemetry)

    def _update_telemetry(self, **fields: Any) -> None:
        with self._tele_lock:
            self._telemetry.update(fields)

    def get_latest_frame(self, max_age_s: float = 1.0, annotated: bool = False) -> Optional[np.ndarray]:
        """Return a copy of the latest captured/annotated BGR frame (shared with screen_processor/UI)."""
        now = time.monotonic()
        if annotated:
            self._preview_last_poll_ts = now
        with self._frame_lock:
            if self._latest_frame_ts <= 0.0 or (now - self._latest_frame_ts) > max_age_s:
                return None
            src = self._latest_annotated if (annotated and self._latest_annotated is not None) else self._latest_raw
            return None if src is None else src.copy()

    def get_latest_rgb_preview(self, max_age_s: float = 1.0) -> Optional[tuple[np.ndarray, float]]:
        """Fast zero-JPEG preview accessor for PyQt6 HUD (returns contiguous RGB ndarray + ts)."""
        now = time.monotonic()
        self._preview_last_poll_ts = now
        with self._frame_lock:
            if self._latest_frame_ts <= 0.0 or (now - self._latest_frame_ts) > max_age_s:
                return None
            src = self._latest_annotated if self._latest_annotated is not None else self._latest_raw
            ts = self._latest_frame_ts
        if src is None:
            return None
        # Convert outside _frame_lock into reusable contiguous buffer (zero per-frame 921 KB allocs)
        if self._preview_rgb is None or self._preview_rgb.shape != src.shape or self._preview_rgb.dtype != src.dtype:
            self._preview_rgb = np.empty_like(src)
        cv2.cvtColor(src, cv2.COLOR_BGR2RGB, dst=self._preview_rgb)
        if self._last_render_ts > 0.0:
            dt = max(1e-3, now - self._last_render_ts)
            self._render_fps = self._render_fps * 0.8 + (1.0 / dt) * 0.2
        self._last_render_ts = now
        self._update_telemetry(render_fps=round(self._render_fps, 1))
        return self._preview_rgb, ts

    def _create_mode_instance(self, mode: str) -> BaseTrackingMode:
        if mode == "hand":
            from core.hand_tracking_mode import HandTrackingMode
            return HandTrackingMode(player=self._player)
        if mode == "face":
            from core.face_tracking_mode import FaceTrackingMode
            return FaceTrackingMode(player=self._player)
        if mode == "eye":
            from core.eye_tracking_mode import EyeTrackingMode
            return EyeTrackingMode(player=self._player)
        raise ValueError(f"Unsupported tracking mode: {mode!r}")

    def _publish_ui_mode(self, mode: str, label: str, detail: str, active: bool) -> None:
        if self._player is None:
            return
        try:
            if hasattr(self._player, "set_tracking_mode_status"):
                self._player.set_tracking_mode_status(mode, label, detail, active=active, paused=self.is_paused())
            elif hasattr(self._player, "set_gesture_status"):
                self._player.set_gesture_status(label if active else "", detail, active=active)
        except Exception:
            pass

    def _publish_dwell_ui(
        self,
        sx: int,
        sy: int,
        progress: float,
        remaining_s: float,
        status: str,
        visible: bool,
    ) -> None:
        if self._player is None:
            return
        try:
            if hasattr(self._player, "set_dwell_status"):
                self._player.set_dwell_status(sx, sy, progress, remaining_s, status, visible)
        except Exception:
            pass

    def _start_ui_camera_preview(self) -> None:
        if self._player is None:
            return
        try:
            if hasattr(self._player, "start_camera_stream"):
                self._player.start_camera_stream()
                self._ui_stream_started = True
        except Exception:
            pass

    def _stop_ui_camera_preview(self) -> None:
        if not self._ui_stream_started or self._player is None:
            self._ui_stream_started = False
            return
        try:
            if hasattr(self._player, "stop_camera_stream"):
                self._player.stop_camera_stream()
        except Exception:
            pass
        self._ui_stream_started = False

    def start_mode(
        self,
        mode: str,
        *,
        camera_index: Optional[int] = None,
        player: Any = None,
        show_preview: bool = False,
    ) -> dict[str, Any]:
        """Start ONLY the requested tracking mode, safely stopping any other active mode first."""
        m = str(mode or "").strip().lower()
        if m not in VALID_MODES:
            return {"ok": False, "mode": m, "message": f"Unknown tracking mode '{mode}'. Use hand, face, or eye."}

        if player is not None:
            self._player = player

        self._ensure_estop_hook()

        # Clear any stale emergency stop latch when the user explicitly opens a camera mode
        try:
            from core.safety_gate import get_emergency_stop
            if get_emergency_stop().is_stopped():
                get_emergency_stop().clear_stop()
        except Exception:
            pass

        with self._lock:
            if self.is_running(m):
                if self._paused_event.is_set():
                    self._paused_event.clear()
                    if self._tracker is not None:
                        self._tracker.on_pause_changed(False)
                    self._update_telemetry(paused=False)
                    return {"ok": True, "mode": m, "message": f"{m.title()} tracking resumed."}
                return {"ok": True, "mode": m, "message": f"{m.title()} tracking camera is already active."}

            # Strictly stop any different active mode before activating the requested mode
            if self.is_running():
                prev = self._active_mode
                self._teardown_locked(reason=f"Switching from {prev} to {m}")

            if camera_index is None:
                try:
                    from memory.config_manager import get_gesture_config
                    camera_index = int(get_gesture_config().get("camera_index", 0))
                except Exception:
                    camera_index = 0
            self._camera_index = int(camera_index)

            # Real webcam verified on i5-8350U (keeping MediaPipe cpu_num_threads=2 untouched):
            # cv2.setNumThreads(1) stops OpenCV's 8-thread spin storm -> cuts Hand CPU 131% -> 54-79%
            # while maintaining full ~30 FPS capture/inference and 60 Hz cursor glide.
            try:
                cv2.setNumThreads(1)
            except Exception:
                pass

            # Initialize ONLY the requested mode's model
            tracker = self._create_mode_instance(m)
            display_metrics = get_display_metrics()
            try:
                tracker.initialize(display_metrics)
            except Exception as exc:
                try:
                    tracker.close()
                except Exception:
                    pass
                return {"ok": False, "mode": m, "message": f"Failed to initialize {m} tracking model: {exc}"}

            # Open single webcam owner: keep Hand/Face strictly at 640x480 @ 30 FPS (unchanged!).
            # Eye Tracking tries 1280x720 ONLY if the sensor actually sustains >= 18 FPS;
            # otherwise automatically falls back to 640x480 @ 30 FPS + sub-pixel ROI refinement.
            cap = None
            if m == "eye":
                cand = _open_low_latency_camera(self._camera_index, width=1280, height=720, target_fps=30)
                if cand is not None:
                    t_p = time.monotonic()
                    n_p = 0
                    while (time.monotonic() - t_p) < 0.45 and n_p < 10:
                        ok_p, _ = cand.read()
                        if ok_p:
                            n_p += 1
                    dt_p = max(1e-3, time.monotonic() - t_p)
                    if (n_p / dt_p) >= 18.0:
                        cap = cand
                    else:
                        print(f"[CameraTrackingManager] Eye 720p webcam only {n_p/dt_p:.1f} FPS — falling back to 640x480 + sub-pixel ROI.")
                        cand.release()
            if cap is None:
                cap = _open_low_latency_camera(self._camera_index, width=640, height=480, target_fps=30)
            if cap is None:
                try:
                    tracker.close()
                except Exception:
                    pass
                return {"ok": False, "mode": m, "message": f"Unable to open webcam (index {self._camera_index})."}

            self._cap = cap
            self._tracker = tracker
            self._active_mode = m
            self._stop_event.clear()
            self._paused_event.clear()
            self._running_event.set()
            self._slot_frame = None
            self._slot_seq = 0
            self._slot_ts = 0.0
            self._slot_event.clear()
            self._capture_fps = 0.0
            self._render_fps = 0.0
            self._last_render_ts = 0.0
            self._cursor_fps = 0.0
            with self._cursor_lock:
                self._cursor_target_xy = None
                self._cursor_target_ts = 0.0
                self._cursor_active = False
                self._cursor_precision = False
                self._cursor_dwell_lock = False
            self._preview_last_poll_ts = time.monotonic() if show_preview else 0.0
            self._telemetry = self._empty_telemetry(m)

            self._cap_thread = threading.Thread(
                target=self._capture_loop,
                args=(cap,),
                name=f"UltronCamCapture-{m}",
                daemon=True,
            )
            self._infer_thread = threading.Thread(
                target=self._inference_loop,
                args=(m, tracker),
                name=f"UltronCamTracker-{m}",
                daemon=True,
            )
            self._cursor_thread = threading.Thread(
                target=self._cursor_60hz_loop,
                args=(m,),
                name=f"UltronCursor60Hz-{m}",
                daemon=True,
            )
            self._cap_thread.start()
            self._infer_thread.start()
            self._cursor_thread.start()

            if show_preview:
                self._start_ui_camera_preview()

            self._publish_ui_mode(m, f"{m.upper()} TRACKING", f"{m.title()} tracking active", active=True)
            return {
                "ok": True,
                "mode": m,
                "camera_index": self._camera_index,
                "message": f"{m.title()} tracking camera started independently.",
            }

    def pause_mode(self, mode: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            if not self.is_running():
                return {"ok": False, "message": "No tracking camera is currently active."}
            if mode is not None and self._active_mode != str(mode).strip().lower():
                return {
                    "ok": False,
                    "message": f"{str(mode).title()} tracking is not active (active mode: {self._active_mode}).",
                }
            self._paused_event.set()
            if self._tracker is not None:
                try:
                    self._tracker.on_pause_changed(True)
                except Exception:
                    pass
            try:
                from core.input_control_agent import get_input_control_agent
                get_input_control_agent().release_all_inputs()
            except Exception:
                pass
            self._publish_dwell_ui(0, 0, 0.0, 0.0, "IDLE", False)
            self._update_telemetry(paused=True, cursor_status="PAUSED")
            self._publish_ui_mode(self._active_mode or "", f"{(self._active_mode or '').upper()} PAUSED", "Paused", active=True)
            return {"ok": True, "mode": self._active_mode, "message": f"{(self._active_mode or '').title()} tracking paused."}

    def resume_mode(self, mode: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            if not self.is_running():
                return {"ok": False, "message": "No tracking camera is currently active."}
            if mode is not None and self._active_mode != str(mode).strip().lower():
                return {
                    "ok": False,
                    "message": f"{str(mode).title()} tracking is not active (active mode: {self._active_mode}).",
                }
            self._paused_event.clear()
            if self._tracker is not None:
                try:
                    self._tracker.on_pause_changed(False)
                except Exception:
                    pass
            self._update_telemetry(paused=False, cursor_status="ACTIVE")
            self._publish_ui_mode(self._active_mode or "", f"{(self._active_mode or '').upper()} TRACKING", "Resumed", active=True)
            return {"ok": True, "mode": self._active_mode, "message": f"{(self._active_mode or '').title()} tracking resumed."}

    def recalibrate_mode(self, mode: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            if not self.is_running() or self._tracker is None:
                return {"ok": False, "message": "No tracking camera is currently active to recalibrate."}
            if mode is not None and self._active_mode != str(mode).strip().lower():
                return {
                    "ok": False,
                    "message": f"{str(mode).title()} tracking is not active (active mode: {self._active_mode}).",
                }
            msg = self._tracker.recalibrate()
            return {"ok": True, "mode": self._active_mode, "message": msg}

    def refine_eye_calibration(self) -> dict[str, Any]:
        """Trigger optional 4-point corner refinement on active Eye Tracking session."""
        with self._lock:
            if not self.is_running("eye") or self._tracker is None:
                return {"ok": False, "message": "Open Eye Tracking first to refine corner calibration."}
            if hasattr(self._tracker, "refine_corners"):
                msg = self._tracker.refine_corners()
                return {"ok": True, "mode": "eye", "message": msg}
            msg = self._tracker.recalibrate()
            return {"ok": True, "mode": "eye", "message": msg}

    def get_active_tracker(self) -> Optional[BaseTrackingMode]:
        with self._lock:
            return self._tracker if self.is_running() else None

    def stop_mode(self, mode: Optional[str] = None, *, reason: str = "User requested stop") -> dict[str, Any]:
        """Stop ONLY the requested mode (or active mode if mode is None)."""
        with self._lock:
            if not self.is_running():
                self._publish_dwell_ui(0, 0, 0.0, 0.0, "IDLE", False)
                self._stop_ui_camera_preview()
                return {"ok": True, "stopped": None, "message": "No tracking camera is currently running."}
            req = str(mode).strip().lower() if mode else None
            if req and req != self._active_mode:
                return {
                    "ok": True,
                    "stopped": None,
                    "active_mode": self._active_mode,
                    "message": f"{req.title()} tracking camera is already closed ({self._active_mode} tracking remains active).",
                }
            stopped_mode = self._active_mode
            self._teardown_locked(reason=reason)
            return {
                "ok": True,
                "stopped": stopped_mode,
                "message": f"{(stopped_mode or 'Tracking').title()} camera closed and hardware released.",
            }

    def stop_all(self, reason: str = "Close all tracking cameras") -> dict[str, Any]:
        with self._lock:
            stopped = self._active_mode if self.is_running() else None
            self._teardown_locked(reason=reason)
            return {
                "ok": True,
                "stopped": stopped,
                "message": (
                    f"Stopped {stopped} tracking camera and released all resources."
                    if stopped
                    else "All tracking cameras are already stopped."
                ),
            }

    def _teardown_locked(self, reason: str = "") -> None:
        """Stop capture & inference threads, release camera, close model, release inputs."""
        self._stop_event.set()
        self._running_event.clear()
        self._slot_event.set()

        # Immediately release any held mouse buttons and hide dwell ring
        try:
            from core.input_control_agent import get_input_control_agent
            get_input_control_agent().release_all_inputs()
        except Exception:
            pass
        self._publish_dwell_ui(0, 0, 0.0, 0.0, "IDLE", False)

        if self._player is not None and hasattr(self._player, "stop_eye_calibration"):
            try:
                self._player.stop_eye_calibration()
            except Exception:
                pass
        self._stop_ui_camera_preview()

        cur_thread = threading.current_thread()
        if self._cursor_thread is not None and self._cursor_thread.is_alive() and self._cursor_thread is not cur_thread:
            self._cursor_thread.join(timeout=1.5)
        if self._infer_thread is not None and self._infer_thread.is_alive() and self._infer_thread is not cur_thread:
            self._infer_thread.join(timeout=2.5)
        if self._cap_thread is not None and self._cap_thread.is_alive() and self._cap_thread is not cur_thread:
            self._cap_thread.join(timeout=2.0)

        self._cursor_thread = None
        self._infer_thread = None
        self._cap_thread = None
        with self._cursor_lock:
            self._cursor_target_xy = None
            self._cursor_active = False

        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

        if self._tracker is not None:
            try:
                self._tracker.close()
            except Exception:
                pass
            self._tracker = None

        with self._slot_lock:
            self._slot_frame = None
            self._slot_seq = 0
            self._slot_ts = 0.0
        with self._frame_lock:
            self._latest_raw = None
            self._latest_annotated = None
            self._latest_frame_ts = 0.0
        self._preview_rgb = None
        self._mirrored_bufs = [None, None]

        self._active_mode = None
        self._paused_event.clear()
        self._telemetry = self._empty_telemetry(None)
        self._publish_ui_mode("", "", "", active=False)
        gc.collect()

    def _capture_loop(self, cap) -> None:
        """Dedicated capture thread writing into 1-slot latest-frame-only buffer (zero backlog)."""
        prev_t = time.monotonic()
        cap_fps = 30.0
        consec_fail = 0
        while not self._stop_event.is_set() and self._running_event.is_set():
            try:
                ok, frame = cap.read()
            except Exception:
                ok, frame = False, None
            if ok and frame is not None and frame.size > 0:
                consec_fail = 0
                now = time.monotonic()
                dt = max(1e-3, now - prev_t)
                prev_t = now
                cap_fps = cap_fps * 0.85 + (1.0 / dt) * 0.15
                self._capture_fps = cap_fps
                with self._slot_lock:
                    self._slot_frame = frame
                    self._slot_seq += 1
                    self._slot_ts = now
                self._slot_event.set()
            else:
                consec_fail += 1
                time.sleep(0.01 if consec_fail < 20 else 0.05)

    def _inference_loop(self, mode: str, tracker: BaseTrackingMode) -> None:
        """Dedicated inference & cursor-update loop running ONLY the single active mode."""
        from core.input_control_agent import get_input_control_agent
        input_agent = get_input_control_agent()
        display_metrics = get_display_metrics()
        last_display_check = time.monotonic()
        last_cfg_check = last_display_check
        last_seq = 0
        last_ts_ms = 0
        infer_fps = 30.0
        prev_infer_t = time.monotonic()
        dropped_total = 0
        prev_dwell_visible = False
        last_overlay_t = 0.0

        try:
            while not self._stop_event.is_set() and self._running_event.is_set():
                if not self._slot_event.wait(timeout=0.05):
                    continue
                with self._slot_lock:
                    seq = self._slot_seq
                    frame = self._slot_frame
                    cap_ts = self._slot_ts
                    self._slot_event.clear()

                if frame is None or seq == last_seq:
                    continue
                if last_seq > 0 and seq > (last_seq + 1):
                    dropped_total += (seq - last_seq - 1)
                last_seq = seq

                now = time.monotonic()
                dt_inf = max(1e-3, now - prev_infer_t)
                prev_infer_t = now
                infer_fps = infer_fps * 0.85 + (1.0 / dt_inf) * 0.15

                # Refresh display metrics periodically (handles DPI / monitor changes dynamically)
                if (now - last_display_check) >= 4.0:
                    display_metrics = get_display_metrics()
                    last_display_check = now

                if self._cfg_dirty.is_set() or (now - last_cfg_check) >= 1.5:
                    self._cfg_dirty.clear()
                    try:
                        tracker.reload_config()
                    except Exception:
                        pass
                    last_cfg_check = now

                # Mirror frame into alternating pre-allocated BGR buffer (zero alloc churn, zero tear)
                bidx = seq & 1
                mbuf = self._mirrored_bufs[bidx]
                if mbuf is None or mbuf.shape != frame.shape or mbuf.dtype != frame.dtype:
                    mbuf = np.empty_like(frame)
                    self._mirrored_bufs[bidx] = mbuf
                cv2.flip(frame, 1, dst=mbuf)
                mirrored = mbuf

                # Only draw lightweight HUD overlay when UI preview is actively consuming frames (~25-30 Hz)
                preview_active = (now - self._preview_last_poll_ts) <= 1.2
                draw_overlay = preview_active and ((now - last_overlay_t) >= 0.032)

                ts_ms = max(last_ts_ms + 1, int(now * 1000))
                last_ts_ms = ts_ms

                paused = self._paused_event.is_set()
                res = tracker.process_frame(
                    mirrored,
                    now,
                    ts_ms,
                    paused=paused,
                    display_metrics=display_metrics,
                    input_agent=input_agent,
                    draw_overlay=draw_overlay,
                )

                end_t = time.monotonic()
                latency_ms = max(0.0, (end_t - cap_ts) * 1000.0) if cap_ts > 0 else (end_t - now) * 1000.0
                if hasattr(tracker, "record_perf"):
                    try:
                        tracker.record_perf(self._capture_fps, infer_fps, latency_ms)
                    except Exception:
                        pass

                # Publish stabilized target into the 60 Hz smooth cursor interpolator
                tgt_xy = res.pop("cursor_target_xy", None)
                d_lock = bool(res.pop("cursor_dwell_lock", False))
                with self._cursor_lock:
                    if tgt_xy is not None and not paused:
                        self._cursor_target_xy = (float(tgt_xy[0]), float(tgt_xy[1]))
                        self._cursor_target_ts = end_t
                        self._cursor_precision = bool(res.get("precision_active", False))
                        self._cursor_dwell_lock = d_lock
                        self._cursor_active = True
                    else:
                        self._cursor_active = False

                d_vis = bool(res.get("dwell_visible", False)) and not paused
                sx, sy = res.get("screen_xy", (0, 0))
                if d_vis or prev_dwell_visible:
                    self._publish_dwell_ui(
                        int(sx),
                        int(sy),
                        float(res.get("dwell_progress", 0.0)),
                        float(res.get("dwell_remaining_s", 0.0)),
                        str(res.get("dwell_status", "IDLE")),
                        d_vis,
                    )
                    prev_dwell_visible = d_vis

                annotated = res.pop("annotated_frame", None)
                if draw_overlay:
                    last_overlay_t = now
                with self._frame_lock:
                    self._latest_raw = mirrored
                    if annotated is not None:
                        self._latest_annotated = annotated
                    elif not preview_active:
                        self._latest_annotated = None
                    self._latest_frame_ts = now

                res["active_mode"] = mode
                res["running"] = True
                res["paused"] = paused
                res["fps"] = round(infer_fps, 1)
                res["capture_fps"] = round(self._capture_fps, 1)
                res["inference_fps"] = round(infer_fps, 1)
                res.setdefault("gaze_fps", round(infer_fps, 1))
                res["cursor_fps"] = round(self._cursor_fps, 1)
                res["render_fps"] = round(self._render_fps, 1)
                res["latency_ms"] = round(latency_ms, 1)
                res["dropped_frames"] = dropped_total
                res.setdefault("display_resolution", f"{display_metrics.get('width', 0)}x{display_metrics.get('height', 0)}")
                res.setdefault("display_dpi_scale", float(display_metrics.get("scale", 1.0)))
                self._update_telemetry(**res)

        except Exception as exc:
            print(f"[CameraTrackingManager] {mode} loop error: {exc}")
        finally:
            with self._cursor_lock:
                self._cursor_active = False
            try:
                input_agent.release_all_inputs()
            except Exception:
                pass
            if prev_dwell_visible:
                self._publish_dwell_ui(0, 0, 0.0, 0.0, "IDLE", False)

    def _cursor_60hz_loop(self, mode: str) -> None:
        """Dedicated 60 Hz (16.67 ms) critically-damped smooth OS cursor output loop.

        Interpolates smoothly between 30 Hz MediaPipe landmark updates so the Windows cursor
        glides at a true measured 60 FPS with zero frame-stepping and a hard per-tick slew cap
        that makes sudden jumps or teleports physically impossible.
        """
        import ctypes as _ct
        import math as _math
        from core.input_control_agent import get_input_control_agent, _get_cursor_pos

        input_agent = get_input_control_agent()
        winmm = None
        if _OS == "Windows":
            try:
                winmm = _ct.windll.winmm
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None

        period = 1.0 / 60.0
        cur_x: Optional[float] = None
        cur_y: Optional[float] = None
        last_sent: Optional[tuple[int, int]] = None
        was_active = False
        reentry_ticks = 0
        # Per-tick slew limits at 60 Hz (matched directly to Face Tracking's velvety feel!)
        max_px_tick = 24.0
        tick_fps = 60.0
        prev_t = time.perf_counter()
        next_t = prev_t

        try:
            while not self._stop_event.is_set() and self._running_event.is_set():
                next_t += period
                now_pc = time.perf_counter()
                sleep_s = next_t - now_pc
                if sleep_s > 0.002:
                    time.sleep(sleep_s - 0.001)
                while time.perf_counter() < next_t:
                    if self._stop_event.is_set():
                        break
                    time.sleep(0.0004)
                if (time.perf_counter() - next_t) > 0.05:
                    next_t = time.perf_counter()

                t_now = time.perf_counter()
                dt = max(0.004, min(0.050, t_now - prev_t))
                prev_t = t_now
                tick_fps = tick_fps * 0.88 + (1.0 / dt) * 0.12
                self._cursor_fps = tick_fps

                if self._paused_event.is_set():
                    was_active = False
                    continue

                with self._cursor_lock:
                    active = self._cursor_active
                    tgt = self._cursor_target_xy
                    tgt_ts = self._cursor_target_ts
                    prec = self._cursor_precision
                    d_lock = self._cursor_dwell_lock

                if not active or tgt is None or (time.monotonic() - tgt_ts) > 0.35:
                    was_active = False
                    continue

                if not was_active or cur_x is None or cur_y is None:
                    # Start smoothly from actual OS cursor position -> ZERO jump on re-entry!
                    ox, oy = _get_cursor_pos()
                    cur_x, cur_y = float(ox), float(oy)
                    last_sent = (ox, oy)
                    was_active = True
                    reentry_ticks = 8

                dx = tgt[0] - cur_x
                dy = tgt[1] - cur_y
                dist = _math.hypot(dx, dy)
                if dist < 0.65:
                    continue

                # Critically-damped exponential glide (Hand tuned for silky 60 FPS + zero shake; Face/Eye untouched!)
                if mode == "hand":
                    tau = 0.065 if d_lock else (0.058 if prec else 0.016)
                    cap = 16.0 if d_lock else (28.0 if prec else 85.0)
                elif mode == "eye":
                    tau = 0.055 if d_lock else (0.044 if prec else 0.018)
                    cap = 14.0 if d_lock else (22.0 if prec else 62.0)
                else:
                    tau = 0.050 if d_lock else (0.036 if prec else 0.022)
                    cap = max_px_tick
                alpha = 1.0 - _math.exp(-dt / tau)
                step_x = dx * alpha
                step_y = dy * alpha

                # Soft ramp only on large re-entry gaps so active hand motion never feels stalled
                if reentry_ticks > 0:
                    if mode == "hand" and dist <= 60.0:
                        reentry_ticks = 0
                    else:
                        cap = min(cap, 16.0 + (8 - reentry_ticks) * 4.5 if mode == "hand" else 12.0 + (8 - reentry_ticks) * 2.0)
                        reentry_ticks -= 1

                step_mag = _math.hypot(step_x, step_y)
                if step_mag > cap and step_mag > 1e-6:
                    sc = cap / step_mag
                    step_x *= sc
                    step_y *= sc

                cur_x += step_x
                cur_y += step_y
                ix, iy = int(round(cur_x)), int(round(cur_y))
                if last_sent is None or (ix, iy) != last_sent:
                    ok_m, actual = input_agent.move_tracking_cursor(ix, iy)
                    if ok_m:
                        last_sent = actual
        finally:
            if winmm is not None:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass


_MANAGER_SINGLETON: Optional[CameraTrackingManager] = None
_MANAGER_LOCK = threading.Lock()


def get_camera_tracking_manager() -> CameraTrackingManager:
    global _MANAGER_SINGLETON
    if _MANAGER_SINGLETON is None:
        with _MANAGER_LOCK:
            if _MANAGER_SINGLETON is None:
                _MANAGER_SINGLETON = CameraTrackingManager()
    return _MANAGER_SINGLETON
