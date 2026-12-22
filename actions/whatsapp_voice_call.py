"""
actions/whatsapp_voice_call.py — WhatsApp Voice Call Action for Ultron AI.

Initiates a WhatsApp voice (audio) call using Windows UI Automation + OCR + visual
verification via actions/_whatsapp_driver.py.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

from typing import Any


def whatsapp_voice_call(
    parameters: dict,
    player: Any = None,
    **kwargs,
) -> str:
    """Place a WhatsApp voice call to a contact (with ambiguity verification)."""
    params = parameters or {}
    contact = str(params.get("contact_name") or params.get("contact") or "").strip()
    if not contact:
        return "Please specify the contact name for the WhatsApp voice call."

    # Verify unambiguous contact identity before dialing (prevents accidental wrong-person calls)
    try:
        from core.contact_resolver import clean_spoken_contact, resolve_alias_from_cache
        cleaned = clean_spoken_contact(contact) or contact
        resolved, cands, reason = resolve_alias_from_cache(cleaned)
        if reason.startswith("ambiguous") and len(cands) > 1:
            opts = ", ".join(cands[:4])
            return f"Multiple contacts match '{cleaned}': {opts}. Please confirm which contact you want to voice call."
        if resolved:
            contact = resolved
    except Exception:
        pass

    print(f"[WhatsApp] Voice call requested -> {contact}")
    if player:
        try:
            player.write_log(f"[WhatsApp] Voice call -> {contact}")
        except Exception:
            pass

    try:
        from actions._whatsapp_driver import get_driver
        result = get_driver().start_call(contact, video=False)
    except Exception as e:
        result = f"WhatsApp voice call failed: {e}"

    print(f"[WhatsApp] {result}")
    if player:
        try:
            player.write_log(f"[WhatsApp] {result}")
        except Exception:
            pass
    return result


TOOL = {
    "name": "whatsapp_voice_call",
    "description": (
        "Starts a WhatsApp VOICE (audio) call to a contact on WhatsApp Desktop. "
        "Use for commands like 'Call Dass on WhatsApp', 'Open WhatsApp and call Dass', "
        "'Make a WhatsApp voice call to Dass', or 'Call my friend Dass'. "
        "NEVER use this to send text messages (use send_message), NEVER use for video calls "
        "(use whatsapp_video_call), and NEVER use to hang up (use whatsapp_end_call). "
        "If multiple contacts match or the call fails, tell the user the exact reason or options returned."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "contact_name": {
                "type": "STRING",
                "description": "Name of the WhatsApp contact to voice call (e.g. 'Dass').",
            },
        },
        "required": ["contact_name"],
    },
    "handler": whatsapp_voice_call,
}
