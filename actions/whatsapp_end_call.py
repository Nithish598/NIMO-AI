"""
actions/whatsapp_end_call.py — End Active WhatsApp Call Action for Ultron AI.

Detects an active WhatsApp voice/video call via Windows UI Automation + OCR + OpenCV
red end-call verification and cleanly terminates the call.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

from typing import Any


def whatsapp_end_call(
    parameters: dict | None = None,
    player: Any = None,
    **kwargs,
) -> str:
    """Detect and end an active WhatsApp voice or video call."""
    print("[WhatsApp] End-call requested")
    if player:
        try:
            player.write_log("[WhatsApp] Ending active call...")
        except Exception:
            pass

    try:
        from actions._whatsapp_driver import get_driver
        result = get_driver().end_call()
    except Exception as e:
        result = f"Failed to end WhatsApp call: {e}"

    print(f"[WhatsApp] {result}")
    if player:
        try:
            player.write_log(f"[WhatsApp] {result}")
        except Exception:
            pass
    return result


TOOL = {
    "name": "whatsapp_end_call",
    "description": (
        "Detects an active WhatsApp voice or video call and hangs up by clicking the "
        "verified WhatsApp end-call button. Use for commands like 'Cut the call', "
        "'End the call', 'Disconnect WhatsApp call', 'Hang up', or 'Terminate the current call'. "
        "NEVER use to start a call or send a message."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {},
    },
    "handler": whatsapp_end_call,
}
