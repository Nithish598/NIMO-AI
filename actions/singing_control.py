"""
actions/singing_control.py — Auto-Discovered Nursery Rhyme, Original Singing,
Copyright Check & User Melody Recognition Tool for ULTRON.

Reuses ULTRON's existing shared microphone ring buffer (no duplicate mic stream) and
renders clean 24 kHz harmonic melodic synthesis with instant interruption support.
"""
from __future__ import annotations

import json
from typing import Any

from core.melody_engine import get_melody_engine
from core.singing_engine import (
    NURSERY_RHYME_AUDIT,
    RHYME_CATALOG,
    check_song_copyright,
    get_singing_engine,
)
from memory.config_manager import get_response_language


def singing_control(parameters: dict[str, Any], player=None, **kwargs) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "status").strip().lower()
    rhyme = str(params.get("rhyme") or params.get("query") or "").strip()
    mood = str(params.get("mood") or "happy").strip().lower()
    lang = str(params.get("language") or get_response_language() or "ta").strip().lower()
    topic = str(params.get("topic") or "").strip()
    try:
        tempo_scale = float(params.get("tempo_scale", 1.0))
    except Exception:
        tempo_scale = 1.0
    try:
        lookback_s = float(params.get("lookback_s", 18.0))
    except Exception:
        lookback_s = 18.0
    play_audio = bool(params.get("play_audio", True))

    sing = get_singing_engine()
    mel = get_melody_engine()

    if action == "sing_rhyme":
        # Stop any lingering synth tone and sing purely a cappella (no background music).
        sing.stop()
        res = sing.sing_rhyme(rhyme, tempo_scale=tempo_scale, play_audio=False)
        if res.get("ok"):
            res["language"] = "en"
            res["directive"] = (
                "Start singing the returned original English lyrics right away with no intro sentence, "
                "and sing continuously from the first line to the last line without stopping. "
                "Sing cleanly a cappella with expressive musical phrasing and rhythm. No background music."
            )
        return json.dumps(res, ensure_ascii=False)

    if action == "list_rhymes":
        return json.dumps(
            {
                "ok": True,
                "playable_count": len(RHYME_CATALOG),
                "audited_total": len(NURSERY_RHYME_AUDIT),
                "playable_titles": [r.title for r in RHYME_CATALOG.values()],
                "audit": list(NURSERY_RHYME_AUDIT),
            },
            ensure_ascii=False,
        )

    if action == "check_copyright":
        return json.dumps({"ok": True, **check_song_copyright(rhyme)}, ensure_ascii=False)

    if action == "sing_original":
        # Stop any lingering synth tone and sing purely a cappella (no background music).
        sing.stop()
        res = sing.sing_original(
            mood=mood,
            language=lang,
            topic=topic,
            tempo_scale=tempo_scale,
            play_audio=False,
        )
        if res.get("ok"):
            res["directive"] = (
                "Start singing the returned original lyrics right away with no intro sentence, "
                "and sing continuously from the first line to the last line without stopping. "
                "Sing cleanly a cappella with expressive musical phrasing and rhythm. No background music."
            )
        return json.dumps(res, ensure_ascii=False)

    if action == "listen_start":
        return json.dumps(mel.start_listening(), ensure_ascii=False)

    def _attach_sing_back_directive(res: dict[str, Any]) -> dict[str, Any]:
        if not res.get("ok"):
            return res
        eff_bpm = res.get("effective_bpm", res.get("estimated_bpm", 100.0))
        tempo_hint = res.get("tempo_hint", "normal")
        sung = str(res.get("sung_lyrics") or "").strip()
        if sung:
            res["directive"] = (
                "Start singing back the user's EXACT sung_lyrics right away with NO intro sentence and NO saying "
                "'naan paaditen' before singing. Sing cleanly a cappella using ONLY your own singing voice "
                f"(NO background music or synth tone), following note_sequence, pitch_contour, phrase breaks ('|'), "
                f"and {eff_bpm} BPM ({tempo_hint}) tempo. Omit any trailing command phrase such as 'repeat my song' "
                "or 'paaditen' if Whisper captured it at the end. Do NOT call perform_expression mid-song."
            )
        else:
            res["directive"] = (
                "Do NOT say 'naan paaditen' before singing! Immediately hum/sing back the detected melody contour "
                "(note_sequence / pitch_contour) using soft melodic vocal syllables (like 'la-la-la' or 'na-na-na'), "
                f"matching every rise (↑), drop (↓), phrase break ('|'), and {eff_bpm} BPM ({tempo_hint}) tempo "
                "cleanly a cappella with NO intro sentence and NO background music. Do NOT call perform_expression mid-song. "
                "After finishing, briefly note that the words weren't decoded clearly so you sang back the detected melody."
            )
        return res

    if action == "listen_analyze_and_repeat":
        # Stop any lingering synth tone and sing back cleanly a cappella (no background music).
        sing.stop()
        res = mel.analyze_and_repeat(
            tempo_scale=tempo_scale,
            lookback_s=lookback_s,
            language=lang,
            play_audio=False,
        )
        return json.dumps(_attach_sing_back_directive(res), ensure_ascii=False)

    if action == "repeat":
        # Stop any lingering synth tone and sing back cleanly a cappella (no background music).
        sing.stop()
        res = mel.repeat_last(tempo_scale=tempo_scale, play_audio=False)
        return json.dumps(_attach_sing_back_directive(res), ensure_ascii=False)

    if action == "stop":
        s_res = sing.stop()
        return json.dumps({"ok": True, "singing": s_res, "melody": mel.get_status()}, ensure_ascii=False)

    if action == "cancel":
        m_res = mel.cancel()
        return json.dumps({"ok": True, "melody": m_res, "singing": sing.get_status()}, ensure_ascii=False)

    return json.dumps(
        {"ok": True, "singing": sing.get_status(), "melody": mel.get_status()},
        ensure_ascii=False,
    )


TOOL = {
    "name": "singing_control",
    "description": (
        "Nursery Rhyme Performance, Original Singing, Copyright Guard, and User Melody Recognition. "
        "Use for: 'Sing Twinkle Twinkle Little Star' or other traditional nursery rhymes (sing_rhyme), "
        "'Sing a Tamil/English/happy/sad/energetic/lullaby song' (sing_original), "
        "ANY request for Vijay, Tamil cinema, or popular copyrighted English songs (ALWAYS call check_copyright first — "
        "NEVER reproduce full copyrighted lyrics or pretend an original substitute is the original song!), "
        "and 'Listen to my singing and sing it back' (listen_start, then listen_analyze_and_repeat; repeat with "
        "tempo_scale=0.75 for slower or 1.3 for faster; stop/cancel to halt). "
        "For sing_rhyme, sing_original, listen_analyze_and_repeat, and repeat, NO background music or synth tone plays — "
        "skip any intro sentence, never claim 'I already sang it', do NOT call perform_expression mid-song, "
        "and immediately sing cleanly a cappella using only your own singing voice."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "sing_rhyme", "list_rhymes", "check_copyright", "sing_original",
                    "listen_start", "listen_analyze_and_repeat", "repeat",
                    "stop", "cancel", "status",
                ],
                "description": "Singing or melody recognition action to perform.",
            },
            "rhyme": {
                "type": "STRING",
                "description": "Nursery rhyme name or song title/query to check or sing.",
            },
            "mood": {
                "type": "STRING",
                "enum": ["happy", "sad", "energetic", "calm", "lullaby"],
                "description": "Mood for original song composition.",
            },
            "language": {
                "type": "STRING",
                "enum": ["ta", "en"],
                "description": "Song language for original songs (default: active locked language).",
            },
            "topic": {
                "type": "STRING",
                "description": "Optional theme for an original song.",
            },
            "tempo_scale": {
                "type": "NUMBER",
                "description": "Playback speed multiplier (e.g. 0.75 slower, 1.0 normal, 1.3 faster).",
            },
            "lookback_s": {
                "type": "NUMBER",
                "description": "Maximum seconds of newly sung microphone audio to analyze.",
            },
            "play_audio": {
                "type": "BOOLEAN",
                "description": "Deprecated/ignored — background synth music is always off so ULTRON sings cleanly a cappella using its own voice.",
            },
        },
        "required": ["action"],
    },
    "handler": singing_control,
}
