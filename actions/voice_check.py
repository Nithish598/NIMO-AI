"""
actions/voice_check.py — Optional On-Demand Silero VAD + Faster-Whisper Recheck Tool.

Strictly for checking Silero VAD/Whisper status, re-checking unclear Tamil or English
audio segments, or unloading Whisper from RAM.
Does NOT intercept or perform email dictation — emails stay completely on ULTRON's
existing Gmail / Gemini Live pipeline!
"""
from __future__ import annotations

import json
from typing import Any

from core.hybrid_voice_engine import get_hybrid_voice_engine


def voice_check(parameters: dict[str, Any], player=None, **kwargs) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "status").strip().lower()
    text = str(params.get("text") or "").strip()
    eng = get_hybrid_voice_engine()

    if action == "recheck_tamil":
        return json.dumps(
            eng.recheck_speech(live_transcript=text, language_hint="ta"),
            ensure_ascii=False,
        )

    if action == "recheck_english":
        return json.dumps(
            eng.recheck_speech(live_transcript=text, language_hint="en"),
            ensure_ascii=False,
        )

    if action == "unload":
        eng.whisper.unload("manual")
        return json.dumps({"ok": True, **eng.get_status()}, ensure_ascii=False)

    return json.dumps({"ok": True, **eng.get_status()}, ensure_ascii=False)


TOOL = {
    "name": "voice_check",
    "description": (
        "Optional on-demand Silero VAD + local Faster-Whisper helper for unclear speech "
        "or Tamil-vs-Hindi recheck only (NEVER use for email dictation or email addresses). "
        "Actions: status, recheck_tamil, recheck_english, unload."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "recheck_tamil", "recheck_english", "unload"],
                "description": "Operation to run on the local VAD + Whisper helper.",
            },
            "text": {
                "type": "STRING",
                "description": "Optional latest transcript to compare against.",
            },
        },
        "required": ["action"],
    },
    "handler": voice_check,
}
