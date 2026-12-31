# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
actions/singing_control.py — Auto-Discovered Singing Interaction Mode, Original Singing,
Copyright Check & Honest Dual-Mode Melody Response Tool for ULTRON.

Reuses ULTRON's existing shared microphone ring buffer & Silero VAD (no duplicate mic stream).
Honest Dual-Mode Delivery:
  - Expressive rhythmic/a cappella phrasing via Gemini Live (never fakes pitch-sung vocals,
    never invents missing lyrics, never plays unrelated background music or random rhymes).
  - Optional pure 24 kHz harmonic melody playback (`action="play_detected_melody"`) when the
    user explicitly asks to hear the detected note contour played back.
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


def build_sing_back_directive(res: dict[str, Any]) -> str:
    """Build strict, honest, anti-hallucination musical-response directive."""
    if not res.get("ok"):
        return str(res.get("error") or "Ask the user politely to sing again closer to the mic.")

    eff_bpm = res.get("effective_bpm", res.get("estimated_bpm", 100.0))
    tempo_hint = res.get("tempo_hint", "normal")
    sung = str(res.get("sung_lyrics") or "").strip()
    low_conf = bool(res.get("low_confidence_lyrics", False))
    copyright_flagged = bool(res.get("copyright_flagged", False))
    feedback_req = bool(res.get("feedback_requested", False))
    dur_s = res.get("duration_s", 0.0)
    phrases = res.get("phrase_count", 1)

    if copyright_flagged:
        return (
            "The captured words resemble a copyrighted song. Do NOT reproduce complete copyrighted lyrics "
            "or imitate the original recording. Politely explain that you can only perform an original "
            "variation with different wording and phrasing, or offer to play back the detected melody contour "
            "using ULTRON's harmonic melody player."
        )

    if low_conf or not sung:
        return (
            f"I heard ~{dur_s}s of singing across {phrases} phrase(s) at roughly {eff_bpm} BPM ({tempo_hint}), "
            "but the words were NOT decoded reliably. Do NOT invent lyrics, do NOT produce random rhymes, "
            "and do NOT claim you understood missing words! Politely tell the user the lyrics weren't clear, "
            "offer to either listen again (singing slightly closer) or play back the detected notes using "
            "singing_control(action='play_detected_melody'), and NEVER add unrelated background music."
        )

    base = (
        "Deliver an expressive, rhythmic, line-by-line a cappella musical phrasing of the user's EXACT "
        "captured sung_lyrics (with NO unrelated background music, NO random nursery rhymes, NO invented words, "
        f"and deliberate pauses at '|'), paced near {eff_bpm} BPM ({tempo_hint}). "
        "Be honest that this voice model uses expressive rhythmic phrasing rather than exact pitch-sung studio vocals; "
        "also offer to play back the exact detected melody notes via ULTRON's harmonic melody player if they want. "
    )
    if feedback_req:
        base += (
            f"Only reference real measured observations (duration {dur_s}s, {phrases} phrase(s), ~{eff_bpm} BPM) — "
            "NEVER fabricate vocal-quality, pitch-accuracy, or musicality scores! "
        )
    base += "After finishing, briefly ask: 'How did you like my version?'"
    return base


def singing_control(parameters: dict[str, Any], player=None, **kwargs) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "status").strip().lower()
    rhyme = str(params.get("rhyme") or params.get("query") or "").strip()
    mood = str(params.get("mood") or "happy").strip().lower()
    lang = str(params.get("language") or get_response_language() or "ta").strip().lower()
    topic = str(params.get("topic") or "").strip()
    feedback_requested = bool(params.get("feedback_requested", False))
    try:
        tempo_scale = float(params.get("tempo_scale", 1.0))
    except Exception:
        tempo_scale = 1.0
    try:
        lookback_s = float(params.get("lookback_s", 28.0))
    except Exception:
        lookback_s = 28.0

    sing = get_singing_engine()
    mel = get_melody_engine()

    if action == "sing_rhyme":
        sing.stop()
        res = sing.sing_rhyme(rhyme, tempo_scale=tempo_scale, play_audio=False)
        if res.get("ok"):
            res["language"] = "en"
            res["directive"] = (
                "Perform the returned public-domain lyrics right away with expressive rhythmic phrasing, "
                "clear pauses, and natural cadence — no unrelated background music and no intro filler. "
                "Be honest if asked that this voice model performs rhythmic phrasing rather than true pitch-sung vocals."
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
                "Perform the returned original lyrics cleanly with expressive rhythmic phrasing and clear pauses — "
                "no unrelated background music and no random rhymes. After finishing, ask: 'How did you like my version?'"
            )
        return json.dumps(res, ensure_ascii=False)

    if action == "listen_start":
        sing.stop()
        res = mel.start_listening(
            mode="repeat_or_respond",
            language=lang,
            feedback_requested=feedback_requested,
            await_ack=True,
        )
        res["directive"] = (
            "Briefly confirm ONCE that you are listening and will wait until they finish singing "
            "(short pauses are fine). Then stay completely silent while Singing Mode listens — "
            "do NOT start singing yet and do NOT invent any lyrics."
        )
        return json.dumps(res, ensure_ascii=False)

    if action == "listen_analyze_and_repeat":
        sing.stop()
        if int(mel.get_status().get("session_id", 0)) == 0 and not mel.has_pending_capture():
            res = mel.start_listening(
                mode="repeat_or_respond",
                language=lang,
                feedback_requested=feedback_requested,
                await_ack=True,
            )
            res["directive"] = (
                "Briefly confirm ONCE that you are listening and will wait until they finish singing "
                "(short pauses are fine). Then stay completely silent while Singing Mode listens — "
                "do NOT start singing yet and do NOT invent any lyrics."
            )
            return json.dumps(res, ensure_ascii=False)
        res = mel.analyze_and_repeat(
            tempo_scale=tempo_scale,
            lookback_s=lookback_s,
            language=lang,
            play_audio=False,
        )
        res["directive"] = build_sing_back_directive(res)
        return json.dumps(res, ensure_ascii=False)

    if action == "repeat":
        sing.stop()
        if mel.has_pending_capture():
            res = mel.finalize_captured_session(tempo_scale=tempo_scale, language=lang)
        else:
            res = mel.repeat_last(tempo_scale=tempo_scale, play_audio=False)
        res["directive"] = build_sing_back_directive(res)
        return json.dumps(res, ensure_ascii=False)

    if action == "play_detected_melody":
        # Pure 24 kHz harmonic melody playback ONLY when explicitly requested (no unrelated background music!)
        res = mel.repeat_last(tempo_scale=tempo_scale, play_audio=True, wait=False)
        if res.get("ok"):
            res["directive"] = (
                "Briefly tell the user you are playing back the exact detected melody notes "
                "on ULTRON's harmonic melody player (no unrelated background music). "
                "Ask 'How did you like my version?' afterward."
            )
        return json.dumps(res, ensure_ascii=False)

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
        "Singing Interaction Mode, Original Singing, Copyright Guard, and Honest Melody Playback. "
        "ALWAYS call listen_start first when user says 'listen to me singing', 'I will sing first then you sing', "
        "'repeat my singing', 'sing along with me', 'listen until I finish', or 'tell me how my singing sounds' "
        "(ULTRON pauses live interruptions and waits through short musical pauses until they finish). "
        "Use play_detected_melody ONLY when explicitly asked to play back the detected notes on the 24 kHz harmonic synth. "
        "Use check_copyright before ANY copyrighted song/artist request (never reproduce complete copyrighted lyrics). "
        "Never invent missing lyrics, never add unrelated background music, never produce random rhymes, "
        "and never fabricate pitch or vocal-quality scores."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "sing_rhyme", "list_rhymes", "check_copyright", "sing_original",
                    "listen_start", "listen_analyze_and_repeat", "repeat",
                    "play_detected_melody", "stop", "cancel", "status",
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
            "feedback_requested": {
                "type": "BOOLEAN",
                "description": "True when the user asks how their singing sounds.",
            },
            "tempo_scale": {
                "type": "NUMBER",
                "description": "Playback speed multiplier (e.g. 0.75 slower, 1.0 normal, 1.3 faster).",
            },
            "lookback_s": {
                "type": "NUMBER",
                "description": "Maximum seconds of newly sung microphone audio to analyze.",
            },
        },
        "required": ["action"],
    },
    "handler": singing_control,
}
