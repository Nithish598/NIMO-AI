"""
actions/story_control.py — Auto-Discovered Continuous Storytelling Tool for ULTRON.

Call this whenever the user asks for a story (short, normal, long, funny, moral, adventure,
mystery, bedtime, educational, Tamil, or English), asks to continue a paused/interrupted story,
or wants to pause/stop/check story state.
"""
from __future__ import annotations

import json
from typing import Any

from core.story_engine import get_story_manager
from memory.config_manager import get_response_language


def story_control(parameters: dict[str, Any], player=None, **kwargs) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "tell").strip().lower()
    mgr = get_story_manager()

    if action in ("tell", "start", "new"):
        lang_req = str(params.get("language") or get_response_language() or "ta").strip().lower()
        res = mgr.start_story(
            topic=str(params.get("topic") or "").strip(),
            genre=str(params.get("genre") or "general").strip().lower(),
            length=str(params.get("length") or "normal").strip().lower(),
            language=lang_req,
        )
        return json.dumps(res, ensure_ascii=False)

    if action in ("continue", "resume"):
        res = mgr.continue_story(summary_hint=str(params.get("note") or ""))
        return json.dumps(res, ensure_ascii=False)

    if action == "save_checkpoint":
        return json.dumps(
            mgr.save_continuation_note(
                str(params.get("note") or params.get("text") or ""),
                completed=bool(params.get("completed", False)),
            ),
            ensure_ascii=False,
        )

    if action == "queue_text":
        return json.dumps(
            mgr.enqueue_story_text(
                str(params.get("text") or ""),
                continuation_note=str(params.get("note") or ""),
                final=bool(params.get("final", True)),
            ),
            ensure_ascii=False,
        )

    if action == "pause":
        return json.dumps(mgr.pause(), ensure_ascii=False)

    if action in ("stop", "cancel"):
        return json.dumps(mgr.interrupt("User requested stop"), ensure_ascii=False)

    return json.dumps({"ok": True, **mgr.get_status()}, ensure_ascii=False)


TOOL = {
    "name": "story_control",
    "description": (
        "Continuous Storytelling Mode. ALWAYS call this BEFORE telling any story ('Tell me a story', "
        "'short/normal/long story', 'Tamil/English story', 'bedtime/moral/funny/adventure/mystery story') "
        "or when the user says 'Continue the story', 'Pause story', or 'Stop the story'. "
        "Follow the returned directive strictly: deliver the COMPLETE uninterrupted story from opening "
        "to satisfying ending WITHOUT stopping after 1-2 sentences and WITHOUT asking 'Should I continue?'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["tell", "continue", "pause", "resume", "stop", "save_checkpoint", "queue_text", "status"],
                "description": "Story operation to perform.",
            },
            "topic": {
                "type": "STRING",
                "description": "Optional story theme or title requested by the user.",
            },
            "genre": {
                "type": "STRING",
                "enum": ["general", "funny", "moral", "adventure", "mystery", "bedtime", "educational", "fiction", "fantasy", "sci-fi", "friendship"],
                "description": "Story genre.",
            },
            "length": {
                "type": "STRING",
                "enum": ["short", "normal", "long"],
                "description": "Story length requested by the user.",
            },
            "language": {
                "type": "STRING",
                "enum": ["ta", "en"],
                "description": "Story language (default: active locked language, ta).",
            },
            "note": {
                "type": "STRING",
                "description": "Optional continuation checkpoint summary.",
            },
            "text": {
                "type": "STRING",
                "description": "Optional story prose for chunk queuing.",
            },
            "completed": {
                "type": "BOOLEAN",
                "description": "True if the story reached a complete ending.",
            },
        },
        "required": ["action"],
    },
    "handler": story_control,
}
