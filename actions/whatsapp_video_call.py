"""
actions/whatsapp_video_call.py — WhatsApp Video Call Action for Ultron AI.

Initiates a WhatsApp video call using Windows UI Automation + OCR + visual
verification via actions/_whatsapp_driver.py.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

from typing import Any


def whatsapp_video_call(
    parameters: dict,
    player: Any = None,
    **kwargs,
) -> str:
    """Place a WhatsApp video call to a contact (with ambiguity verification)."""
    params = parameters or {}
    contact = str(params.get("contact_name") or params.get("contact") or "").strip()
    if not contact:
        return "Please specify the contact name for the WhatsApp video call."

    # Verify unambiguous contact identity before dialing (prevents accidental wrong-person calls)
    try:
        from core.contact_resolver import clean_spoken_contact, resolve_alias_from_cache
        cleaned = clean_spoken_contact(contact) or contact
        resolved, cands, reason = resolve_alias_from_cache(cleaned)
        if reason.startswith("ambiguous") and len(cands) > 1:
            opts = ", ".join(cands[:4])
            return f"Multiple contacts match '{cleaned}': {opts}. Please confirm which contact you want to video call."
        if resolved:
            contact = resolved
    except Exception:
        pass

    print(f"[WhatsApp] Video call requested -> {contact}")
    if player:
        try:
            player.write_log(f"[WhatsApp] Video call -> {contact}")
        except Exception:
            pass

    try:
        from actions._whatsapp_driver import get_driver
        result = get_driver().start_call(contact, video=True)
    except Exception as e:
        result = f"WhatsApp video call failed: {e}"

    print(f"[WhatsApp] {result}")
    if player:
        try:
            player.write_log(f"[WhatsApp] {result}")
        except Exception:
            pass
    return result


TOOL = {
    "name": "whatsapp_video_call",
    "description": (
        "Starts a WhatsApp VIDEO call to a contact on WhatsApp Desktop. "
        "Use for commands like 'Video call Dass', 'Make a WhatsApp video call to Dass', "
        "or 'Start video calling Dass'. "
        "NEVER use this for voice-only calls (use whatsapp_voice_call), text messages "
        "(use send_message), or ending calls (use whatsapp_end_call). "
        "If multiple contacts match or the call fails, tell the user the exact reason or options returned."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "contact_name": {
                "type": "STRING",
                "description": "Name of the WhatsApp contact to video call (e.g. 'Dass').",
            },
        },
        "required": ["contact_name"],
    },
    "handler": whatsapp_video_call,
}
