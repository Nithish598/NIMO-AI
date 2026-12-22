"""
actions/minority_control.py — Unified alias wrapper for Project Minority hand/cursor control.
Delegates directly to actions.gesture_control so voice calls share one MediaPipe engine.
"""
from __future__ import annotations


def minority_control(parameters: dict, player=None, **kwargs) -> str:
    """Delegate Minority hand-tracking & cursor directives to actions.gesture_control."""
    from actions.gesture_control import gesture_control

    params = dict(parameters or {})
    if "action" not in params:
        q = str(params.get("query", "")).lower().strip()
        if any(w in q for w in ("stop", "disable", "off", "halt", "close")):
            params["action"] = "stop"
        elif any(w in q for w in ("status", "telemetry", "info")):
            params["action"] = "status"
        else:
            params["action"] = "start"
    return gesture_control(params, player=player, **kwargs)


TOOL = {
    "name": "minority_control",
    "description": (
        "Project Minority: Enables or stops MediaPipe webcam index-finger cursor and 1-second dwell-click control. "
        "Supports smooth cursor movement, automatic 1s dwell left-click, two-finger scroll, open palm (show desktop), "
        "closed fist (lock Windows), thumb up/down (volume), and swipe left/right (track skip)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "start | stop | status"
            },
            "query": {
                "type": "STRING",
                "description": "Optional natural directive (e.g. 'start', 'stop', 'status')"
            },
            "camera_index": {
                "type": "INTEGER",
                "description": "Webcam device index (default: 0)"
            }
        },
        "required": []
    },
    "handler": minority_control,
}
