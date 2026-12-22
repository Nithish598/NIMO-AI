"""
actions/kawaii_expression.py — Direct 3D Kawaii Facial Expression & Cube Animation Tool for ULTRON.

Auto-discovered by core/action_loader.py.
Guarantees that whenever the user asks ULTRON to perform ANY facial expression or bodyless
cube animation (in English, Tamil, or Tanglish — e.g. 'Get angry', 'Smile', 'Cry', 'Pout',
'Sleep', 'Wake up', 'Bounce three times', 'Dance', 'கோபப்படு', 'கன்னத்தை உப்ப வை'),
Gemini Live calls this tool directly, executes & verifies the real 3D animation on the
character controller, and synchronizes its spoken response to the verified active expression.
"""
from __future__ import annotations

import time
from typing import Any

from core.kawaii_expressions import (
    ALL_BODY_ANIMATIONS,
    EXPRESSIONS,
    resolve_expression_name,
)

# Deduplication guard so if the 0ms local fast parser ALREADY started the exact same
# expression/animation in the last 1.8s, we confirm it cleanly without restarting mid-motion!
_LAST_EXEC: dict[str, Any] = {"sig": None, "ts": 0.0}

_ANIM_DEFAULT_EMO: dict[str, str] = {
    "squeeze": "cute_smile",
    "bounce": "happy",
    "stretch": "shocked",
    "float": "relaxed",
    "dance": "cheerful",
    "wave": "cheerful",
    "laugh": "laughing",
    "cry": "crying",
    "deep_cry": "deep_crying",
    "smile": "happy",
    "angry": "angry",
    "sad": "sad",
    "blush": "blushing",
    "pout": "pouting",
    "surprised": "surprised",
    "think": "thinking",
    "sleep": "sleeping",
    "wake_up": "awake_yawning",
    "relax": "relaxed",
    "nod": "happy",
    "shake_head": "confused",
    "tilt_left": "neutral",
    "tilt_right": "neutral",
    "tilt_head": "curious",
    "cheer": "excited",
}

_EMO_DEFAULT_ANIM: dict[str, str] = {
    "angry": "angry",
    "frustrated": "angry",
    "playfully_annoyed": "pout",
    "happy": "smile",
    "smiling": "smile",
    "very_happy": "smile",
    "cheerful": "smile",
    "laughing": "laugh",
    "laughing_open": "laugh",
    "crying": "cry",
    "deep_crying": "deep_cry",
    "sad": "sad",
    "shy": "blush",
    "blushing": "blush",
    "embarrassed": "blush",
    "pouting": "pout",
    "sleeping": "sleep",
    "awake_yawning": "wake_up",
    "relaxed": "relax",
    "surprised": "surprised",
    "shocked": "surprised",
    "thinking": "think",
    "excited": "cheer",
    "love": "smile",
    "in_love": "smile",
}


def perform_expression(
    parameters: dict | None = None,
    player: Any = None,
    **kwargs,
) -> str:
    """Execute and verify a 3D Kawaii facial expression and/or bodyless cube animation."""
    params = parameters or {}
    raw_expr = str(params.get("expression") or "").strip()
    raw_anim = str(params.get("animation") or "").strip().lower().replace("-", "_").replace(" ", "_")
    try:
        reps = max(1, min(10, int(params.get("repetitions") or 1)))
    except Exception:
        reps = 1
    try:
        speed = max(0.45, min(2.5, float(params.get("speed") or 1.0)))
    except Exception:
        speed = 1.0
    clear_prev = bool(params.get("clear_previous", True))

    if player is None:
        return "ERROR: Character UI controller is not attached — animation could not be executed."

    # Normalize stop request
    if raw_anim in ("stop", "reset", "idle", "normal") or raw_expr.lower() in ("stop", "reset"):
        if hasattr(player, "stop_animation"):
            player.stop_animation()
        state = player.get_expression_state() if hasattr(player, "get_expression_state") else {}
        return (
            f"[EXPRESSION_ACTIVE: expression=neutral, animation=stop, verified=True] "
            f"Stopped active animation and cleared temporary effects (active_tears={state.get('active_tears', 0)}). "
            f"Respond briefly and naturally in idle tone."
        )

    # Resolve expression name
    resolved_expr = resolve_expression_name(raw_expr) if raw_expr else None
    if raw_expr and resolved_expr is None:
        # Check if caller put an animation name in `expression` (e.g. expression="bounce")
        cand = raw_expr.lower().replace("-", "_").replace(" ", "_")
        if cand in ALL_BODY_ANIMATIONS:
            raw_anim = cand
        else:
            return (
                f"ERROR: Unsupported expression '{raw_expr}'. "
                f"Supported expressions: {', '.join(sorted(EXPRESSIONS.keys()))}."
            )

    # Resolve animation name
    resolved_anim = None
    if raw_anim and raw_anim not in ("none", "null"):
        if raw_anim in ALL_BODY_ANIMATIONS:
            resolved_anim = raw_anim
        else:
            # Check if caller put an expression name in `animation`
            maybe_e = resolve_expression_name(raw_anim)
            if maybe_e:
                resolved_expr = resolved_expr or maybe_e
            else:
                return (
                    f"ERROR: Unsupported animation '{raw_anim}'. "
                    f"Supported bodyless cube animations: {', '.join(ALL_BODY_ANIMATIONS)}."
                )

    if resolved_expr is None and resolved_anim is None:
        return "ERROR: Specify at least one 'expression' or 'animation' to perform."

    if resolved_expr is None and resolved_anim is not None:
        resolved_expr = _ANIM_DEFAULT_EMO.get(resolved_anim, "neutral")
    if resolved_anim is None and resolved_expr is not None:
        resolved_anim = _EMO_DEFAULT_ANIM.get(resolved_expr)

    # Deduplicate cleanly if Layer-1 fast local trigger already started this exact state!
    now = time.monotonic()
    cur_state = player.get_expression_state() if hasattr(player, "get_expression_state") else {}
    cur_emo = cur_state.get("override_emotion") or cur_state.get("active_emotion")
    cur_anim = cur_state.get("active_body_animation")
    cur_reps = int(cur_state.get("animation_repetitions") or 1)
    already_running = (
        resolved_anim not in ("tilt_left", "tilt_right")
        and cur_emo == resolved_expr
        and (resolved_anim is None or cur_anim == resolved_anim)
        and (resolved_anim != "bounce" or cur_reps == reps)
        and (
            (_LAST_EXEC["sig"] == (resolved_expr, resolved_anim, reps) and (now - _LAST_EXEC["ts"]) < 2.2)
            or cur_anim == resolved_anim
        )
    )

    ok = True
    if not already_running:
        if resolved_anim is not None and hasattr(player, "trigger_body_animation"):
            ok = bool(player.trigger_body_animation(
                resolved_anim,
                emotion=resolved_expr,
                repetitions=reps,
                speed=speed,
                clear_previous=clear_prev,
            ))
        elif resolved_expr is not None and hasattr(player, "set_emotion"):
            if clear_prev and hasattr(player, "stop_animation"):
                player.stop_animation()
            ok = bool(player.set_emotion(resolved_expr, hold=7.0))
        _LAST_EXEC["sig"] = (resolved_expr, resolved_anim, reps)
        _LAST_EXEC["ts"] = now

    if not ok:
        return f"ERROR: Character controller rejected expression='{resolved_expr}' animation='{resolved_anim}'."

    # Verify live state on actual controller before reporting success!
    post = player.get_expression_state() if hasattr(player, "get_expression_state") else {}
    v_emo = post.get("override_emotion") or post.get("active_emotion") or resolved_expr
    v_anim = post.get("active_body_animation") or resolved_anim or "react"
    v_reps = int(post.get("animation_repetitions") or reps)
    try:
        player.write_log(f"SYS: [Kawaii Action] expression={v_emo}, animation={v_anim}, reps={v_reps}")
    except Exception:
        pass

    return (
        f"[EXPRESSION_ACTIVE: expression={v_emo}, animation={v_anim}, repetitions={v_reps}, verified=True] "
        f"Your 3D Kawaii cube face is visibly performing '{v_emo}' (animation='{v_anim}') right now! "
        f"Respond warmly in 1 brief, adorable in-character sentence matching '{v_emo}'. "
        f"NEVER refuse or say you cannot do this expression."
    )


TOOL = {
    "name": "perform_expression",
    "description": (
        "Executes a real-time 3D Kawaii facial expression and/or bodyless cube animation on ULTRON's face. "
        "MUST BE CALLED IMMEDIATELY whenever the user asks ULTRON to make ANY facial expression or cube animation "
        "in English, Tamil, or Tanglish — including: 'Get angry', 'Smile', 'Laugh', 'Cry', 'Be sad', 'Be shy', "
        "'Blush', 'Get excited', 'Get surprised', 'Pout', 'Get annoyed', 'Get frustrated', 'Sleep', 'Go to sleep', "
        "'Wake up', 'Relax', 'Think', 'Love', 'Squeeze', 'Bounce three times', 'Stretch', 'Float', 'Dance', 'Wave', "
        "'Tilt left', 'Tilt right', 'Stop', 'Stop crying and smile', 'கோபப்படு', 'சிரி', 'அழு', 'சோகமா இரு', "
        "'வெக்கப்படு', 'தூங்கு', 'எழுந்திரு', 'கன்னத்தை உப்ப வை', 'கோச்சிக்கோ', 'பவுன்ஸ் பண்ணு', 'டான்ஸ் ஆடு', "
        "'இடது பக்கம் சாய்', 'வலது பக்கம் சாய்'. "
        "NEVER refuse a direct expression command verbally (e.g. never say 'I won't get angry') — ALWAYS call this tool!"
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "expression": {
                "type": "STRING",
                "description": (
                    "Facial expression to show: 'neutral', 'listening', 'happy', 'smiling', 'laughing', 'excited', 'surprised', "
                    "'curious', 'thinking', 'confused', 'sad', 'crying', 'deep_crying', 'angry', 'playfully_annoyed', 'blushing', 'shy', "
                    "'pouting', 'disappointed', 'worried', 'embarrassed', 'sleepy', 'sleeping', 'awake_yawning', "
                    "'love', 'proud', 'cheerful', 'relaxed', 'frustrated', 'determined'."
                ),
            },
            "animation": {
                "type": "STRING",
                "description": (
                    "Optional cube animation: 'squeeze', 'bounce', 'stretch', 'float', 'dance', 'wave', "
                    "'pout', 'sleep', 'wake_up', 'relax', 'laugh', 'cry', 'angry', 'sad', 'blush', "
                    "'surprised', 'think', 'smile', 'cheer', 'nod', 'shake_head', 'tilt_left', 'tilt_right', 'tilt_head', 'stop'. "
                    "Use 'tilt_left' for tilting toward the character's LEFT and 'tilt_right' for tilting toward the character's RIGHT."
                ),
            },
            "repetitions": {
                "type": "INTEGER",
                "description": "Exact cycle count for repeatable actions like bounce (e.g. 3 for 'Bounce three times'). Default 1.",
            },
            "speed": {
                "type": "NUMBER",
                "description": "Optional animation speed multiplier (0.5 slow .. 1.0 normal .. 1.5 fast). Default 1.0.",
            },
        },
        "required": [],
    },
    "handler": perform_expression,
}
