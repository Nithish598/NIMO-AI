"""
actions/language_control.py — Explicit Response Language Switcher for ULTRON.

Auto-discovered by core/action_loader.py.
Changes Ultron's spoken & written response language ONLY when the user
explicitly commands it (e.g. 'Switch to English', 'Switch to Tamil',
'Switch to Hindi', 'Switch to Telugu').
"""
from __future__ import annotations

from typing import Any

from core.language_manager import (
    get_lang_switched_msg,
    notify_language_changed,
)
from memory.config_manager import (
    get_response_language,
    get_response_language_info,
    get_user_name,
    normalize_response_language,
    save_response_language,
)


def set_response_language(
    parameters: dict | None = None,
    player: Any = None,
    **kwargs,
) -> str:
    """Explicitly switch and persist Ultron's response language."""
    params = parameters or {}
    raw_lang = str(params.get("language") or params.get("target_language") or "").strip()
    norm = normalize_response_language(raw_lang)

    if not norm:
        cur = get_response_language_info()
        return (
            f"Unsupported language '{raw_lang}'. Supported languages are Tamil (ta-IN), "
            f"English (en-IN), Hindi (hi-IN), and Telugu (te-IN). "
            f"Currently locked to {cur['name']} ({cur['code']})."
        )

    prev = get_response_language()
    saved = save_response_language(norm)
    info = get_response_language_info(saved)
    user_name = get_user_name()

    msg = get_lang_switched_msg(saved, user_name=user_name)
    if player:
        try:
            player.write_log(f"[Language] Response language locked: {info['name']} ({info['code']})")
        except Exception:
            pass

    if saved != prev:
        notify_language_changed(saved)

    return (
        f"[LANGUAGE_SWITCHED:{saved}] {msg} "
        f"(Speak ONLY in {info['name']} [{info['code']}] from now on.)"
    )


TOOL = {
    "name": "set_response_language",
    "description": (
        "Explicitly switches and permanently saves Ultron's response language. "
        "CALL THIS TOOL ONLY when the user explicitly commands to change the speaking/response language, "
        "such as 'Switch to English', 'Switch to Tamil', 'Switch to Hindi', 'Switch to Telugu', "
        "'Speak in English', or 'தமிழில் பேசு'. "
        "NEVER call this tool simply because the user gave a normal command in English, Hindi, or Telugu."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "language": {
                "type": "STRING",
                "description": "Target response language: 'Tamil', 'English', 'Hindi', or 'Telugu'.",
            }
        },
        "required": ["language"],
    },
    "handler": set_response_language,
}
