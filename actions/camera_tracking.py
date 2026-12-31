"""
actions/camera_tracking.py — Unified Voice & Tool Interface for Independent Hand, Face & Eye Camera Modes.

Strictly enforces single-active-mode isolation via `core.camera_tracking_manager`:
  - "Open hand gesture camera"  -> starts ONLY hand tracking
  - "Open face tracking camera" -> starts ONLY face tracking
  - "Open eye tracking camera"  -> starts ONLY eye tracking
  - "Close hand/face/eye ..."   -> stops ONLY that mode if active
  - "Pause / Resume ..."        -> pauses or resumes active mode without losing camera
  - "Recalibrate face/eye ..."  -> restarts neutral pose / 5-point eye calibration
  - "Stop camera control" / "Close all tracking cameras" -> stops everything & releases hardware

Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from core.camera_tracking_manager import get_camera_tracking_manager


def parse_camera_tracking_command(text: str) -> Optional[dict[str, str]]:
    """Deterministically parse explicit voice/text commands for Hand, Face, and Eye camera modes.

    Returns `{"action": ..., "mode": ...}` or None if unrelated conversation.
    """
    raw = (text or "").strip().lower()
    if not raw or len(raw) > 160:
        return None
    norm = re.sub(r"[^\w\s]", " ", raw)
    norm = re.sub(r"\s+", " ", norm).strip()

    # Exact global stop / close all
    if re.search(
        r"\b(?:stop\s+camera\s+control|close\s+all\s+(?:tracking\s+)?cameras?|stop\s+all\s+(?:tracking|camera)\s*(?:modes?|cameras?)?)\b",
        norm,
    ):
        return {"action": "stop_all", "mode": "all"}

    # Identify target mode strictly
    mode: Optional[str] = None
    if re.search(r"\b(?:hand\s+gesture|hand\s+tracking|hand\s+camera|hand\s+cursor|minority\s+(?:mode|control|camera))\b", norm):
        mode = "hand"
    elif re.search(r"\b(?:face\s+tracking|face\s+camera|face\s+cursor|head\s+tracking)\b", norm):
        mode = "face"
    elif re.search(r"\b(?:eye\s+tracking|eye\s+camera|eye\s+cursor|eye\s+corners?|gaze\s+tracking|iris\s+tracking)\b", norm):
        mode = "eye"

    if mode is None:
        return None

    # Action verb detection (English + common Tamil/Tanglish verbs)
    if re.search(r"\b(?:reset\s+calibration|reset\s+workspace|clear\s+calibration)\b", norm):
        return {"action": "reset_calibration", "mode": mode}
    if re.search(r"\b(?:refine(?:\s+eye)?\s+corners?|corner\s+refinement|refine\s+calibration)\b", norm):
        return {"action": "refine", "mode": mode}
    if re.search(r"\b(?:recalibrate|calibrate|calibration)\b", norm):
        return {"action": "recalibrate", "mode": mode}
    if re.search(r"\b(?:pause|freeze|hold|niruthu)\b", norm):
        return {"action": "pause", "mode": mode}
    if re.search(r"\b(?:resume|unpause|continue|thodar)\b", norm):
        return {"action": "resume", "mode": mode}
    if re.search(r"\b(?:close|stop|off|disable|turn\s+off|shut\s+down|exit|mudu|band\s+karo|niruthidu)\b", norm):
        return {"action": "close", "mode": mode}
    if re.search(r"\b(?:open|start|enable|on|turn\s+on|activate|launch|enable\s+pannu|open\s+pannu|on\s+pannu)\b", norm):
        return {"action": "open", "mode": mode}
    if re.search(r"\b(?:status|fps|telemetry|info)\b", norm):
        return {"action": "status", "mode": mode}
    return None


def _format_status(mgr) -> str:
    t = mgr.get_telemetry()
    active = mgr.active_mode()
    if not active:
        return "All tracking cameras are currently stopped (camera hardware released)."
    extra = ""
    if active == "eye":
        extra = (
            f" | gaze={t.get('gaze_fps', 0):.1f} FPS"
            f" | display={t.get('display_resolution', '')}@{int(round(float(t.get('display_dpi_scale', 1.0))*100))}%"
            f" | cal={t.get('calibration_quality') or t.get('calibration_status')}"
            + (" [RECAL RECOMMENDED]" if t.get("needs_recalibration") else "")
        )
    return (
        f"[{active.upper()} TRACKING] status={'PAUSED' if t.get('paused') else 'ACTIVE'} | "
        f"capture={t.get('capture_fps', 0):.1f} FPS | infer={t.get('inference_fps', 0):.1f} FPS | "
        f"cursor={t.get('cursor_fps', 0):.1f} FPS | render={t.get('render_fps', 0):.1f} FPS | "
        f"latency={t.get('latency_ms', 0):.1f} ms | dropped={t.get('dropped_frames', 0)} | "
        f"conf={t.get('confidence', 0):.2f} | pos={t.get('screen_xy')} | "
        f"deadzone={t.get('deadzone_status')} | dwell={t.get('dwell_status')} ({int(t.get('dwell_progress', 0)*100)}%)"
        + extra
    )


def camera_tracking(parameters: dict, player=None, **kwargs) -> str:
    """Unified tool entrypoint for Hand, Face, and Eye independent camera tracking modes."""
    params = dict(parameters or {})
    mgr = get_camera_tracking_manager()
    if player is not None:
        mgr.set_player(player)

    action = str(params.get("action") or "open").strip().lower()
    mode = str(params.get("mode") or "").strip().lower() or None
    cam_idx = params.get("camera_index")

    # Normalize mode synonyms
    if mode in ("hand_gesture", "hands", "gesture", "minority", "hand_tracking"):
        mode = "hand"
    elif mode in ("face_tracking", "head", "head_tracking"):
        mode = "face"
    elif mode in ("eye_tracking", "eyes", "gaze", "iris"):
        mode = "eye"
    elif mode in ("all", "any", ""):
        mode = None if mode != "all" else "all"

    # Normalize action synonyms
    if action in ("open", "start", "enable", "on", "activate", "launch"):
        if not mode or mode == "all":
            mode = "hand"
        res = mgr.start_mode(
            mode,
            camera_index=int(cam_idx) if cam_idx is not None else None,
            player=player,
        )
        if not res.get("ok"):
            return f"Unable to open {mode} tracking camera: {res.get('message')}"
        if mode == "hand":
            return (
                "Hand tracking camera opened independently. Show your index finger and move your "
                "hand inside the frame — hold still 0.5 seconds to click (auto double-click on Desktop apps)."
            )
        if mode == "face":
            return (
                "Face tracking camera opened independently. Look straight at the center of the screen "
                "for 0.5 seconds to calibrate — blink both eyes once briefly to go to the desktop."
            )
        return (
            "Iris eye tracking camera opened independently. If calibration is missing or your display changed, "
            "follow the guided 9-point dots with your eyes while keeping your head still "
            "(say 'Recalibrate eye tracking' or 'Refine eye corners' anytime). "
            "Hold gaze 0.75s to click (auto double-click on Desktop apps), or blink both eyes briefly to go to Desktop."
        )

    if action in ("close", "stop", "disable", "off", "halt"):
        if mode == "all":
            res = mgr.stop_all("Close all tracking cameras")
            return str(res.get("message"))
        res = mgr.stop_mode(mode)
        return str(res.get("message"))

    if action in ("stop_all", "close_all", "emergency_stop"):
        res = mgr.stop_all("Stop camera control")
        return str(res.get("message"))

    if action == "pause":
        res = mgr.pause_mode(None if mode == "all" else mode)
        return str(res.get("message"))

    if action == "resume":
        res = mgr.resume_mode(None if mode == "all" else mode)
        return str(res.get("message"))

    if action in ("refine", "refine_corners"):
        res = mgr.refine_eye_calibration()
        return str(res.get("message"))

    if action in ("recalibrate", "calibrate"):
        res = mgr.recalibrate_mode(None if mode == "all" else mode)
        return str(res.get("message"))

    if action in ("reset_calibration", "reset_workspace"):
        tr = mgr.get_active_tracker()
        if tr is not None and hasattr(tr, "reset_workspace_calibration"):
            return str(tr.reset_workspace_calibration())
        try:
            from memory.config_manager import reset_gesture_calibration
            reset_gesture_calibration()
            return "Hand gesture workspace calibration reset to adaptive defaults."
        except Exception as exc:
            return f"Unable to reset calibration: {exc}"

    if action in ("status", "telemetry", "info"):
        return _format_status(mgr)

    return f"Unknown camera_tracking action '{action}'. Use open, close, pause, resume, recalibrate, stop_all, or status."


TOOL = {
    "name": "camera_tracking",
    "description": (
        "Strictly independent webcam cursor tracking modes for ULTRON: Hand Tracking ('hand', 0.5s dwell + precision cursor), "
        "Face Tracking ('face', calibrated head movement), and Eye Tracking ('eye', 3D head-compensated binocular iris gaze + 9-pt adaptive calibration + optional 4-pt corner refinement + blink-safe dwell). "
        "Only ONE mode runs at a time; opening a mode safely closes any other mode. "
        "Actions: open, close, pause, resume, recalibrate, refine, stop_all, status."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "open | close | pause | resume | recalibrate | stop_all | status",
            },
            "mode": {
                "type": "STRING",
                "description": "hand | face | eye | all",
            },
            "camera_index": {
                "type": "INTEGER",
                "description": "Optional webcam index (default 0)",
            },
        },
        "required": ["action"],
    },
    "handler": camera_tracking,
}
