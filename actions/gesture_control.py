"""
actions/gesture_control.py — Backward-Compatible Facade for ULTRON's Upgraded Hand Tracking Mode.

Delegates directly to the centralized `core.camera_tracking_manager` + `core.hand_tracking_mode`
so there is strictly ONE camera owner, ONE centralized Windows input controller (`InputControlAgent`),
and strict separation across Hand, Face, and Eye tracking modes.

Preserves all existing exports consumed by `ui.py`, `main.py`, `actions/minority_control.py`,
and `actions/screen_processor.py`:
  - `start_gesture_engine`, `stop_gesture_engine`, `is_gesture_running`
  - `get_latest_frame`, `get_debug_telemetry`, `notify_config_updated`
  - `set_player`, `set_gesture_callback`, `get_gesture_status`, `gesture_control`, `TOOL`
  - `OneEuroFilter`, `CursorStabilizer` (upgraded to `AdaptivePrecisionCursorEngine`)
"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional

import numpy as np

from core.camera_tracking_manager import get_camera_tracking_manager
from core.hand_tracking_mode import (
    classify_static_gesture,
    compute_finger_states as _finger_states,
    detect_dynamic_swipe,
    load_hand_config as _load_gesture_cfg,
    normalize_to_roi as _normalize_to_roi,
)
from core.precision_cursor_filter import (
    AdaptivePrecisionCursorEngine,
    OneEuroFilter1D as OneEuroFilter,
    PrecisionFilterProfile,
)

_ON_GESTURE_CALLBACK: Optional[Callable[[str], None]] = None


class CursorStabilizer:
    """Backward-compatible wrapper around `AdaptivePrecisionCursorEngine`."""

    def __init__(self, cfg: Optional[dict] = None) -> None:
        c = cfg or _load_gesture_cfg()
        self._engine = AdaptivePrecisionCursorEngine(
            PrecisionFilterProfile(
                min_cutoff=float(c.get("min_cutoff", 0.45)),
                beta=float(c.get("beta", 1.2)),
                d_cutoff=float(c.get("d_cutoff", 1.0)),
                smoothing_strength=float(c.get("smoothing_strength", 0.42)),
                deadzone_enter_px=float(c.get("deadzone_enter_px", 2.5)),
                deadzone_exit_px=float(c.get("deadzone_exit_px", 6.0)),
                outlier_jump_norm=float(c.get("outlier_jump_norm", 0.085)),
                max_jump_norm=float(c.get("max_jump_norm", 0.30)),
            )
        )

    def configure(self, cfg: dict) -> None:
        self._engine.configure(
            min_cutoff=cfg.get("min_cutoff", 0.45),
            beta=cfg.get("beta", 1.2),
            d_cutoff=cfg.get("d_cutoff", 1.0),
            smoothing_strength=cfg.get("smoothing_strength", 0.42),
            deadzone_enter_px=cfg.get("deadzone_enter_px", 2.5),
            deadzone_exit_px=cfg.get("deadzone_exit_px", 6.0),
            outlier_jump_norm=cfg.get("outlier_jump_norm", 0.085),
            max_jump_norm=cfg.get("max_jump_norm", 0.30),
        )

    def reset(self) -> None:
        self._engine.reset(preserve_output=False)

    def update(
        self,
        raw_u: float,
        raw_v: float,
        screen_w: int,
        screen_h: int,
        cfg: dict,
        now: float,
    ) -> dict[str, Any]:
        return self._engine.update(raw_u, raw_v, screen_w, screen_h, now=now)


def set_gesture_callback(cb: Optional[Callable[[str], None]]) -> None:
    global _ON_GESTURE_CALLBACK
    _ON_GESTURE_CALLBACK = cb


def set_player(player: Any) -> None:
    get_camera_tracking_manager().set_player(player)


def notify_config_updated() -> None:
    get_camera_tracking_manager().notify_config_updated()


def is_gesture_running() -> bool:
    """Return True whenever ANY centralized camera tracking mode is active (prevents camera lock conflicts)."""
    return get_camera_tracking_manager().is_running()


def get_latest_frame(max_age_s: float = 1.0, annotated: bool = False) -> Optional[np.ndarray]:
    """Return latest webcam frame owned by the centralized CameraTrackingManager."""
    return get_camera_tracking_manager().get_latest_frame(max_age_s=max_age_s, annotated=annotated)


def get_debug_telemetry() -> dict[str, Any]:
    """Return live stabilization, dead-zone, dwell, latency, and FPS telemetry."""
    return get_camera_tracking_manager().get_telemetry()


def start_gesture_engine(
    camera_index: Optional[int] = None,
    cursor_speed: Optional[float] = None,
    player: Any = None,
) -> str:
    """Start ONLY the Independent Hand Tracking Mode (0.5s dwell + precision cursor)."""
    mgr = get_camera_tracking_manager()
    if player is not None:
        mgr.set_player(player)

    if cursor_speed is not None:
        try:
            from memory.config_manager import save_gesture_config
            save_gesture_config({"cursor_speed": max(0.3, min(2.5, float(cursor_speed)))})
            mgr.notify_config_updated()
        except Exception:
            pass

    cfg = _load_gesture_cfg()
    res = mgr.start_mode("hand", camera_index=camera_index, player=player)
    if not res.get("ok"):
        return f"[MINORITY] Unable to start hand tracking: {res.get('message')}"

    return (
        "[MINORITY] HAND TRACKING ENGINE ACTIVE (0.5s DWELL + ADAPTIVE PRECISION CURSOR)\n"
        + "=" * 64 + "\n"
        + f"Camera: {res.get('camera_index', 0)} | Speed: {cfg['cursor_speed']:.2f}x | "
        + f"DeadZone: {cfg['deadzone_enter_px']:.1f}/{cfg['deadzone_exit_px']:.1f}px | "
        + f"Dwell: {cfg['dwell_time_s']:.2f}s | OneEuro: min_cutoff={cfg['min_cutoff']}, beta={cfg['beta']}\n"
        + "* Index Finger             : Precision stabilized 60 Hz cursor\n"
        + f"* Hold Still {cfg['dwell_time_s']:.2f}s         : Left click (auto double-click on Desktop apps!)\n"
        + "* Index + Middle (Thumb in): Hold 300ms for single Double-Click\n"
        + "* Index + Middle + Thumb   : Smooth vertical scroll\n"
        + "* Open Palm / Closed Fist  : Show desktop / Lock Windows\n"
        + "* Thumb Up/Down & Swipes   : Volume Up/Down & Next/Previous track\n"
        + "* Face & Eye Tracking      : Blink both eyes once briefly (0.20s) to show Desktop\n"
        + "=" * 64
    )


def stop_gesture_engine() -> str:
    """Stop Hand Tracking Mode independently (or release camera if hand mode is active)."""
    res = get_camera_tracking_manager().stop_mode("hand")
    return str(res.get("message", "Hand tracking camera stopped."))


def get_gesture_status() -> str:
    mgr = get_camera_tracking_manager()
    cfg = _load_gesture_cfg()
    t = mgr.get_telemetry()
    active = mgr.active_mode()
    return (
        "[MINORITY] TRACKING TELEMETRY:\n"
        f"* Active Mode:     {active.upper() if active else 'STANDBY'}\n"
        f"* FPS / Latency:   cap={t.get('capture_fps', 0):.1f} | inf={t.get('inference_fps', 0):.1f} | "
        f"ui={t.get('render_fps', 0):.1f} FPS | lat={t.get('latency_ms', 0):.1f}ms\n"
        f"* Conf / DeadZone: conf={t.get('confidence', 0):.2f} | {t.get('deadzone_status')} | precision={t.get('precision_active')}\n"
        f"* Dwell / Click:   {t.get('dwell_status')} ({int(t.get('dwell_progress', 0)*100)}%, {t.get('dwell_remaining_s', 0):.2f}s) | {t.get('click_status')}\n"
        f"* Cursor Px:       {t.get('screen_xy')} | vel={t.get('cursor_vel', 0):.2f}/s\n"
        f"* Filter Config:   speed={cfg['cursor_speed']:.2f}x | min_cutoff={cfg['min_cutoff']}, beta={cfg['beta']}, ema={cfg['smoothing_strength']}, dwell={cfg['dwell_time_s']:.2f}s"
    )


def gesture_control(parameters: dict, player=None, **kwargs) -> str:
    """Main entrypoint for gesture_control (delegates face/eye requests safely too)."""
    params = dict(parameters or {})
    action = str(params.get("action") or "start").lower().strip()
    mode = str(params.get("mode") or "").lower().strip()
    cam_idx = params.get("camera_index")
    speed = params.get("cursor_speed") or params.get("speed")

    if player is not None:
        set_player(player)
        try:
            player.write_log(f"[CameraTracking] Directive: {action}" + (f" ({mode})" if mode else ""))
        except Exception:
            pass

    if mode in ("face", "eye", "all") or action in ("pause", "resume", "recalibrate", "stop_all"):
        from actions.camera_tracking import camera_tracking
        return camera_tracking({"action": action, "mode": mode or "hand", "camera_index": cam_idx}, player=player)

    try:
        if action in ("start", "enable", "on", "activate", "launch", "open"):
            return start_gesture_engine(
                camera_index=int(cam_idx) if cam_idx is not None else None,
                cursor_speed=float(speed) if speed is not None else None,
                player=player,
            )
        if action in ("stop", "disable", "off", "halt", "kill", "close"):
            return stop_gesture_engine()
        if action in ("status", "telemetry", "info"):
            return get_gesture_status()
        if action in ("debug", "debug_on"):
            from memory.config_manager import save_gesture_config
            save_gesture_config({"debug_overlay": True})
            notify_config_updated()
            return "Hand tracking HUD preview enabled."
        if action in ("debug_off", "hide_debug"):
            from memory.config_manager import save_gesture_config
            save_gesture_config({"debug_overlay": False})
            notify_config_updated()
            return "Hand tracking HUD preview disabled."
        if action in ("calibrate", "set_speed", "set_smoothing", "set_dwell", "sensitivity"):
            from memory.config_manager import save_gesture_config
            updates: dict[str, Any] = {}
            if speed is not None:
                updates["cursor_speed"] = max(0.3, min(2.5, float(speed)))
            for k, lo, hi in (
                ("smoothing_strength", 0.0, 0.95),
                ("min_cutoff", 0.1, 5.0),
                ("beta", 0.0, 20.0),
                ("deadzone_enter_px", 0.5, 20.0),
                ("deadzone_exit_px", 1.0, 35.0),
                ("dwell_time_s", 0.25, 5.0),
                ("dwell_radius_px", 8.0, 80.0),
                ("dwell_rearm_px", 15.0, 140.0),
                ("dwell_cooldown_s", 0.15, 3.0),
            ):
                if params.get(k) is not None:
                    updates[k] = max(lo, min(hi, float(params[k])))
            if updates:
                save_gesture_config(updates)
                notify_config_updated()
                return f"Hand tracking calibration updated -> {updates}"
            return "Provide cursor_speed, smoothing_strength, min_cutoff, beta, deadzone_enter_px, deadzone_exit_px, dwell_time_s, or dwell_radius_px."
        return f"Unknown gesture_control directive '{action}'. Available: start, stop, pause, resume, status, calibrate."
    except Exception as e:
        return f"Hand tracking engine error: {e}"


TOOL = {
    "name": "gesture_control",
    "description": (
        "Independent Hand Gesture Camera Mode: stabilized palm-normalized index-finger cursor with automatic "
        "small-button precision damping, 0.5-second configurable dwell left-click, 300ms two-finger double-click, "
        "two-finger scroll, open palm (show desktop), closed fist (lock Windows), thumb volume, and track swipes. "
        "Actions: start, stop, pause, resume, status, calibrate."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "start | stop | pause | resume | status | calibrate"},
            "mode": {"type": "STRING", "description": "Optional: hand (default) | face | eye | all"},
            "camera_index": {"type": "INTEGER", "description": "Webcam device index (default: 0)"},
            "cursor_speed": {"type": "NUMBER", "description": "Cursor sensitivity multiplier 0.3-2.5 (default: 1.00)"},
            "deadzone_enter_px": {"type": "NUMBER", "description": "Dead-zone enter threshold in px (default: 2.5)"},
            "deadzone_exit_px": {"type": "NUMBER", "description": "Dead-zone exit threshold in px (default: 6.0)"},
            "smoothing_strength": {"type": "NUMBER", "description": "Adaptive EMA smoothing 0.0-0.95 (default: 0.42)"},
            "dwell_time_s": {"type": "NUMBER", "description": "Dwell click activation duration in seconds (default: 0.50)"},
            "dwell_radius_px": {"type": "NUMBER", "description": "Stability radius in pixels during dwell (default: 24.0)"},
        },
        "required": ["action"],
    },
    "handler": gesture_control,
}
