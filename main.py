# NIMO — Intelligent AI Desktop Assistant
# Developed and maintained by Nithish (https://github.com/Nithish598/NIMO-AI)
# See THIRD_PARTY_NOTICES.md for upstream foundation & open-source attributions.

import os as _os_env
import platform as _platform
import socket as _socket_ipv4
import subprocess as _subprocess

# Prefer IPv4 when dual-stack DNS resolves both IPv4 & IPv6 (prevents 10s Gemini Live
# WebSocket handshake TimeoutError when ISP/Wi-Fi IPv6 blackholes googleapis.com, while
# cleanly keeping IPv6 if a host is IPv6-only).
if not getattr(_socket_ipv4, "_nimo_ipv4_patched", False):
    _orig_getaddrinfo = _socket_ipv4.getaddrinfo

    def _nimo_ipv4_preferred_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        res = _orig_getaddrinfo(host, port, family, type, proto, flags)
        if family in (0, _socket_ipv4.AF_UNSPEC):
            v4 = [r for r in res if r[0] == _socket_ipv4.AF_INET]
            if v4:
                return v4
        return res

    _socket_ipv4.getaddrinfo = _nimo_ipv4_preferred_getaddrinfo
    _socket_ipv4._nimo_ipv4_patched = True

# Use Windows D3D11VA hardware video decoding BEFORE PyQt6 loads: combined with
# our strict H.264 + SDR-VP9 selector (excluding AV1/HEVC) and QVideoWidget
# zero-copy GPU presentation, 4K VP9 plays at locked 24/24fps with ~29% CPU!
_os_env.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "d3d11va")
_os_env.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg=false")

# ── Nuclear: force CREATE_NO_WINDOW on EVERY subprocess call on Windows ───────
# This patches Popen itself, so no per-file flag is needed anywhere.
if _platform.system() == "Windows":
    _OrigPopen = _subprocess.Popen

    class _Popen(_OrigPopen):
        def __init__(self, args, **kw):
            kw["creationflags"] = kw.get("creationflags", 0) | _subprocess.CREATE_NO_WINDOW
            kw.pop("startupinfo", None)   # drop any stale/shared STARTUPINFO
            super().__init__(args, **                       kw)

    _subprocess.Popen = _Popen


# ── Console must survive non-UTF-8 code pages ────────────────────────────────
# Every status line in this file carries an emoji, and on a legacy Windows
# console the active code page is the system one — cp1254 in Turkey, cp1251 in
# Russia, cp932 in Japan. Printing an emoji there raises UnicodeEncodeError, and
# because most of these prints sit inside the receive loop it takes the session
# down on startup. Reconfiguring to UTF-8 with a replacement fallback costs
# nothing and makes the app launch the same way in every locale.
import sys as _sys

for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(_sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass          # pythonw / redirected pipes / anything exotic — never fatal

# ─────────────────────────────────────────────────────────────────────────────

import asyncio
import re
import threading
import time
import json
import sys
import traceback
import uuid
from datetime import datetime
from pathlib import Path

import sounddevice as sd
import numpy as np
from google import genai
from google.genai import types
from ui import JarvisUI
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    save_session_summary, pop_last_session,
    search_memory, set_trim_notifier,
)

# The file-backed tools (open_app, web_search, browser_control, …) are no longer
# imported or declared here — they self-describe via a TOOL dict in their own
# actions/*.py file and are auto-discovered by core.action_loader at startup.
# Only tools that are tied to live-session state stay inline in this file
# (screen_process, close_camera, save_memory, manage_monitor, shutdown_jarvis,
# system_status).
from actions.screen_processor  import _capture_camera, _capture_screen
from actions.system_monitor    import SystemMonitor, get_system_status
from actions.proactive         import ProactiveEngine
from actions.background_monitor import (
    add_monitor, remove_monitor, list_monitors, check_all as monitor_check_all,
)
from actions.web_search        import _news as _fetch_news_sync
from memory.config_manager     import (
    get_brief_enabled, get_media_resolution, get_mic_gain, get_proactive_audio_enabled,
    get_push_to_talk_enabled, get_thinking_enabled, get_turn_tuning, get_voice,
    get_live_voice, get_wake_word_enabled, save_wake_word_enabled, get_input_device, get_output_device,
    get_auto_sleep_enabled, get_auto_sleep_timeout, save_auto_sleep_timeout,
    get_response_language, get_response_language_info, get_user_name,
    load_api_keys, is_elevenlabs_primary, is_gemini_tts_primary, is_external_tts_primary,
    get_gemini_key, save_api_keys, remove_gemini_key,
    is_gemini_activated, is_existing_configured_user, save_gemini_activated, was_activation_greeting_played,
    get_ai_provider, get_ai_model,
    get_gemini_tts_voice_id, get_gemini_tts_model_id, get_gemini_tts_fallback_model_id,
    get_elevenlabs_api_key, get_elevenlabs_voice_id, get_elevenlabs_model_id, get_speak_pre_action_announcements,
)
from core.language_manager    import (
    initialize_language_system,
    build_language_protocol_prompt,
    build_creator_identity_prompt,
    detect_explicit_language_switch,
    has_unexpected_foreign_script,
    get_activation_welcome_greeting,
    get_creator_identity_reply,
    get_startup_greeting,
    get_startup_live_directive,
    get_pre_action_ack,
    get_low_confidence_prompt,
    get_incomplete_utterance_prompt,
    get_tool_error_msg,
    get_lang_switched_msg,
    get_system_msg,
    localize_common_tool_result,
    register_language_change_callback,
)
from core.subprocess_utils import patch_windows_subprocesses, record_diagnostic
patch_windows_subprocesses()
from core.multilingual_stt    import recognize_multilingual_audio
from core.message_extractor   import (
    WhatsAppCommandRecord,
    build_whatsapp_command_record,
    has_leaked_command_noise,
    is_valid_recipient_name,
    is_whatsapp_message_intent,
    normalize_contact_query,
    sanitize_outgoing_message,
    write_whatsapp_audit_log,
)
from core.windows_command_parser import (
    parse_windows_command,
    should_execute_windows_command,
)
from core.perf_monitor import log_command_perf, new_command_id
from core.voice_manager import get_voice_manager, get_active_voice_profile, is_female_voice
from core.intelligence_classifier import classify_query
from core.time_engine         import get_ist_now, format_datetime_report
from core.web_intelligence    import execute_verified_intelligence_query
from core                     import gemini as _gemini
from core.plugin_loader        import discover_plugins
from core                      import undo as undo_stack
from core                      import confirm as confirm_gate
from core                      import audio_devices
from core.action_loader        import discover_actions
from core.echo                 import EchoGuard, SpeechActivityGate
from core.viseme               import VisemeStream
from core.wake_word            import (
    WakeWordDetector, is_ready as wake_is_ready, install_and_download as wake_install,
)

# How long the assistant stays awake with no user speech before it auto-sleeps
# again (wake-word mode only).
WAKE_SLEEP_TIMEOUT = 120.0   # seconds (2 minutes)

def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR        = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
# The conversation's model. A NAME, not a decision: the ladder lives in
# core/gemini.py and this is only whichever rung is currently in use, kept here
# as a module attribute because plugins read it (chat_takeover asks main for it
# so that upgrading the assistant upgrades the plugin too).
#
# It is reassigned on every connect, so a model that runs out of quota is
# stepped over and the assistant keeps talking instead of failing to start.
LIVE_MODEL          = "models/gemini-3.1-flash-live-preview"
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000 
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024

# RMS below which 16-bit PCM is treated as room silence; above _LEVEL_FULL it
# reads as a full-height waveform. Tuned so ordinary speech lands mid-range and
# the bars still move for a quiet talker — language- and device-independent.
_LEVEL_FLOOR = 8.0
_LEVEL_FULL  = 1500.0


def _pcm_level(samples) -> float:
    """Map a block of int16 PCM samples to a 0.0–1.0 loudness level for the HUD
    waveform. Returns 0.0 on empty/invalid input so it can never raise."""
    try:
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return 0.0
        rms = float(np.sqrt(np.mean(x * x)))
    except Exception:
        return 0.0
    if rms <= _LEVEL_FLOOR:
        return 0.0
    return min(1.0, (rms - _LEVEL_FLOOR) / (_LEVEL_FULL - _LEVEL_FLOOR))


def _prepare_mic_block(samples, gain: float) -> np.ndarray:
    """Remove DC offset and apply bounded software mic gain to int16 PCM."""
    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return np.asarray(samples, dtype=np.int16)
    x = x - float(np.mean(x))
    if gain != 1.0:
        x = x * gain
    return np.clip(x, -32768.0, 32767.0).astype(np.int16)


# ── Viseme extraction ─────────────────────────────────────────────────────────
# The avatar's mouth used to be driven by one RMS value per ~200 ms write batch,
# which is five updates a second averaged over a fifth of a second — it could
# only ever flap. These read the *shape* of each 20 ms slice straight from the
# spectrum of the audio being played, so no transcript, no forced alignment and
# no language assumption: it works the same for Turkish and English.
#
# Two numbers come out. Openness tracks the first formant — F1 climbs as the jaw
# drops, so /a/ reads open and /i/ or /u/ read closed. Width tracks the second —
# F2 is high for spread vowels (/i/, /e/) and low for rounded ones (/u/, /o/).
# Extra time beyond the device's reported output latency before the microphone
# is trusted again: covers room decay and the speaker's own settling.
_TAIL_MARGIN = 0.35

_VIS_WIN = 1024        # ~43 ms analysis window at 24 kHz: enough for formants
_VIS_HOP = 480         # 20 ms between frames, i.e. 50 shapes a second

# Delay from handing the first bytes of a reply to an already-running output
# stream to hearing them: one callback period, plus whatever the DAC adds.
_FIRST_SOUND = CHUNK_SIZE / RECEIVE_SAMPLE_RATE      # ~43 ms
# How far past the device's own buffer the mouth's timeline may drift before it
# is re-anchored. The buffer is the hard limit on how much audio can be queued
# ahead, so anything beyond it plus a margin for clock error is impossible.
_CURSOR_SLACK = 0.15

# Erring early is the safe direction. A viewer tolerates a mouth that moves
# slightly before the sound far better than one that moves after it — the
# broadcast limits are about 45 ms of lag against 125 ms of lead — so where
# this is uncertain it is biased to lead.


def _pcm_visemes(samples, sr: int = 24000):
    """Slice a PCM block into (level, openness, width) frames, one per 20 ms.

    Returns [] on anything unexpected — the mouth falls back to loudness-only
    articulation rather than the caller having to handle an error.
    """
    try:
        x = np.asarray(samples, dtype=np.float32)
        if x.size < _VIS_WIN:
            return []
        win = np.hanning(_VIS_WIN).astype(np.float32)
        freqs = np.fft.rfftfreq(_VIS_WIN, 1.0 / sr)
        b_f1_lo = (freqs >= 150) & (freqs < 450)     # F1 of close vowels
        b_f1_hi = (freqs >= 450) & (freqs < 1100)    # F1 of open vowels
        b_f2_bk = (freqs >= 600) & (freqs < 1300)    # F2 of rounded vowels
        b_f2_fr = (freqs >= 1700) & (freqs < 3200)   # F2 of spread vowels
        b_hiss = (freqs >= 3800) & (freqs < 8000)    # fricatives

        # One frame per hop across the *whole* block. Stepping only while a full
        # window fits stopped 1024 - 480 samples short of the end, so a 200 ms
        # batch yielded 160 ms of schedule: the mouth ran out of frames before
        # the audio ran out of sound, and each batch no longer lined up with the
        # end of the one before it. Losing 20 % of every batch is most of why
        # the mouth did not track the words.
        out = []
        for start in range(0, x.size, _VIS_HOP):
            # The level gates closures, so it is measured over exactly this
            # 20 ms and never looks ahead. The spectrum needs a longer window
            # to resolve formants and may be short-filled at the very end.
            level = _pcm_level(x[start:start + _VIS_HOP])
            seg = x[start:start + _VIS_WIN]
            if seg.size < _VIS_WIN:
                seg = np.concatenate([seg, np.zeros(_VIS_WIN - seg.size,
                                                    dtype=np.float32)])
            if level <= 0.0:
                out.append((0.0, 0.0, 0.0))
                continue
            mag = np.abs(np.fft.rfft((seg - seg.mean()) * win))
            f1l, f1h = float(mag[b_f1_lo].sum()), float(mag[b_f1_hi].sum())
            f2b, f2f = float(mag[b_f2_bk].sum()), float(mag[b_f2_fr].sum())
            hiss = float(mag[b_hiss].sum())

            openness = f1h / (f1l + f1h + 1e-6)
            width = (f2f - f2b) / (f2f + f2b + 1e-6)
            # A wide-open jaw physically cannot purse, so openness damps width.
            # /a/ has a low enough F2 to read as "rounded" on the bands alone;
            # letting openness suppress the width term is what keeps an open
            # vowel from pursing.
            width *= (1.0 - openness) ** 0.8
            # Fricatives are formed with a nearly closed mouth.
            h = hiss / (f1l + f1h + f2b + f2f + hiss + 1e-6)
            openness *= 1.0 - 0.65 * min(1.0, h * 2.5)
            out.append((level,
                        float(min(1.0, max(0.0, openness))),
                        float(min(1.0, max(-1.0, width)))))
        return out
    except Exception:
        return []


def _pcm_viseme_single(window_samples, hop_samples, sr: int = 24000):
    """Compute one 20 ms (level, openness, width) viseme frame from a 1024-sample rolling window."""
    try:
        level = _pcm_level(hop_samples)
        if level <= 0.0:
            return (0.0, 0.0, 0.0)
        seg = np.asarray(window_samples, dtype=np.float32)
        if seg.size < _VIS_WIN:
            seg = np.concatenate([seg, np.zeros(_VIS_WIN - seg.size, dtype=np.float32)])
        elif seg.size > _VIS_WIN:
            seg = seg[-_VIS_WIN:]
        win = np.hanning(_VIS_WIN).astype(np.float32)
        freqs = np.fft.rfftfreq(_VIS_WIN, 1.0 / sr)
        mag = np.abs(np.fft.rfft((seg - seg.mean()) * win))
        f1l = float(mag[(freqs >= 150) & (freqs < 450)].sum())
        f1h = float(mag[(freqs >= 450) & (freqs < 1100)].sum())
        f2b = float(mag[(freqs >= 600) & (freqs < 1300)].sum())
        f2f = float(mag[(freqs >= 1700) & (freqs < 3200)].sum())
        hiss = float(mag[(freqs >= 3800) & (freqs < 8000)].sum())
        openness = f1h / (f1l + f1h + 1e-6)
        width = (f2f - f2b) / (f2f + f2b + 1e-6)
        width *= (1.0 - openness) ** 0.8
        h = hiss / (f1l + f1h + f2b + f2f + hiss + 1e-6)
        openness *= 1.0 - 0.65 * min(1.0, h * 2.5)
        return (
            level,
            float(min(1.0, max(0.0, openness))),
            float(min(1.0, max(-1.0, width))),
        )
    except Exception:
        return (0.0, 0.0, 0.0)


def _describe_tools(declarations) -> str:
    """One line per capability, straight from the live tool declarations.

    Derived rather than written down: the action and plugin registries are
    discovered at startup, so whatever the user has installed is what the model
    is told it can do. Adding a plugin extends this by itself, and removing one
    stops the model from claiming an ability it no longer has.
    """
    lines = []
    for d in declarations or ():
        try:
            name = d.get("name") if isinstance(d, dict) else getattr(d, "name", None)
            desc = (d.get("description") if isinstance(d, dict)
                    else getattr(d, "description", "")) or ""
        except Exception:
            continue
        if not name:
            continue
        desc = " ".join(str(desc).split())
        lines.append(f"- {name}: {desc[:150]}" if desc else f"- {name}")
    return "\n".join(lines)


def _describe_limits(has_vision: bool, has_mic: bool) -> str:
    """The other half of self-knowledge: what is out of reach, and why.

    Derived from how the program is actually built, not from a list of refusals.
    A model that knows its boundaries stops improvising around them, and stating
    them as architecture rather than as rules keeps the answer honest in any
    language.
    """
    out = [
        "- Anything not listed above is outside your reach. Say so in one clause "
        "and offer the nearest thing you can actually do — never mime an action "
        "you cannot take, and never report a result you did not get.",
        "- You act on this machine only. You cannot reach the user's other "
        "devices, accounts or hardware except through the tools listed above.",
        "- You remember what is in the memory block and what has been said this "
        "session. Anything else you were told before is gone unless it was saved.",
    ]
    if has_vision:
        out.append(
            "- Your sight is not continuous. You see nothing until you call a "
            "vision tool, and then only that single frame at that moment — you "
            "cannot watch, monitor or notice something changing on screen.")
    else:
        out.append("- You have no sight at all in this build.")
    if has_mic:
        out.append(
            "- You hear nothing while the microphone is muted, and you cannot "
            "unmute it yourself.")
    return "\n".join(out)


def _render_prompt(template: str, values: dict) -> str:
    """Fill {tokens} in the prompt template.

    A plain replace rather than str.format: the file is meant to be edited by
    hand, and a stray brace in someone's own wording must never take the app
    down at startup.
    """
    out = template or ""
    for key, val in values.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def _get_api_key() -> str:
    try:
        return (get_gemini_key() or "").strip()
    except Exception:
        return ""


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are NIMO (நிமோ), Your Intelligent AI Companion — an advanced, warm multimodal AI desktop assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)

# Transcript chunks shorter than this may legitimately repeat ("evet, evet"),
# so only longer ones are treated as duplicates.
_REPEAT_MIN = 12


def _is_repeat_chunk(txt: str, buf: list) -> bool:
    """True if this transcript chunk has already been seen this turn.

    Guards against the API re-sending the tail of a response across the several
    turn_completes a tool-using turn produces.
    """
    if len(txt) < _REPEAT_MIN:
        return bool(buf) and txt == buf[-1]
    joined = " ".join(buf)
    return txt in joined

def _clean_transcript(text: str) -> str:    
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)
    return text.strip()


def _clean_transcript_preserve_space(text: str) -> str:
    """Clean control codes while preserving native word/subword spacing for Tamil & English TTS."""
    text = _CTRL_RE.sub("", text or "")
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)


def _append_stream_text(buf: str, raw_piece: str) -> str:
    """Append an incremental transcript piece without splitting Indic/Latin subwords or gluing sentences."""
    if not raw_piece:
        return buf
    if not buf:
        return raw_piece.lstrip()
    stripped = raw_piece.strip()
    if len(stripped) >= _REPEAT_MIN and stripped in buf:
        return buf
    max_ov = min(len(buf), len(raw_piece), 32)
    for k in range(max_ov, 3, -1):
        if buf.endswith(raw_piece[:k]):
            raw_piece = raw_piece[k:]
            break
    if not raw_piece:
        return buf
    if buf[-1] in ".!?।॥" and raw_piece[0] not in " \t\n.,!?;:।॥\"'”’)]":
        return buf + " " + raw_piece
    return buf + raw_piece


def _normalize_transcript_display(text: str) -> str:
    """Clean control noise and duplicate spaces while preserving exact spoken script & punctuation."""
    s = _clean_transcript_preserve_space(text or "")
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def _is_garbled_noise_transcript(text: str) -> bool:
    """Confidence-aware noise filter: True ONLY for empty/pure-symbol noise (never drops real speech)."""
    s = (text or "").strip()
    if not s:
        return True
    return not any(ch.isalnum() for ch in s)


_SENT_SPLIT_RE = re.compile(r"([.!?।॥]+|\n+)(?=\s+)")


def _pop_complete_sentences(buf: str, min_chars: int = 24) -> tuple[list[str], str]:
    """Extract completed sentences ready for streaming TTS while keeping any incomplete tail."""
    if not buf or len(buf) < min_chars:
        return [], buf
    sentences: list[str] = []
    start = 0
    for m in _SENT_SPLIT_RE.finditer(buf):
        end = m.end()
        if m.group(1) == "." and m.start() > 0 and buf[m.start() - 1].isdigit():
            continue
        candidate = buf[start:end].strip()
        if len(candidate) >= min_chars:
            sentences.append(candidate)
            start = end
    remainder = buf[start:].lstrip() if start > 0 else buf
    return sentences, remainder


_PRE_ACTION_SILENT_RE = re.compile(
    r"(?:"
    r"ஒரு\s*நிமிடம்|காத்திருக்கவும்|காத்திருங்கள்|திறக்கிறேன்|மூடுகிறேன்|தேடுகிறேன்|தேடிப்\s*பார்க்கிறேன்|"
    r"அனுப்புகிறேன்|செய்கிறேன்|சரிபார்க்கிறேன்|செயல்படுத்துகிறேன்|"
    r"\b(?:one\s+moment|just\s+a\s+moment|hold\s+on|please\s+wait|processing(?:\s+your\s+request|\.\.\.)?|"
    r"searching(?:\s+the\s+web|\s+for|\.\.\.)?|looking\s+(?:that|it)\s+up|"
    r"checking\s+that\s+for\s+you|working\s+on\s+(?:that|it)|"
    r"(?:opening|launching|starting|closing)\s+(?:whatsapp|chrome|notepad|youtube|gmail|chatgpt|"
    r"vs\s*code|file\s+explorer|file\s+manager|calculator|settings|store|the\s+app|it))\b"
    r")",
    re.I,
)
_PRE_ACTION_KEEP_SPEECH_RE = re.compile(
    r"(?:\?|\b(?:error|failed|unable|could\s+not|couldn'?t|not\s+found|already\s+(?:open|closed)|"
    r"which\s+contact|multiple|confirm|done|completed|sent\s+to|saved|created)\b|"
    r"பிழை|முடியவில்லை|தவறு|கிடைக்கவில்லை|முடிந்தது|அனுப்பப்பட்டது|திறக்கப்பட்டது|மூடப்பட்டது)",
    re.I,
)


def _is_silent_pre_action_message(text: str) -> bool:
    """Return True for internal pre-action status messages that must stay TEXT ONLY (never spoken)."""
    s = (text or "").strip()
    if not s or len(s) > 105:
        return False
    if _PRE_ACTION_KEEP_SPEECH_RE.search(s):
        return False
    return bool(_PRE_ACTION_SILENT_RE.search(s))

TOOL_DECLARATIONS = [
    # ── Inline tools ─────────────────────────────────────────────────────────
    # These stay here (rather than in an actions/*.py TOOL dict) because their
    # handling is woven into live-session state — vision capture/injection,
    # camera stream, memory writes, the monitor engine, and shutdown. All other
    # tools live in their own action file and are auto-discovered by
    # core.action_loader (see JarvisLive.__init__).
    {
        "name": "system_status",
        "description": (
            "Returns real-time system metrics: CPU usage, RAM, GPU load, CPU temperature, "
            "uptime, and process count. Use when the user asks about computer performance, "
            "temperature, memory, or resource usage."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures the screen or webcam image and lets you analyze it. "
            "MUST be called when user asks what is on screen, what you see, "
            "look at camera, analyze my screen, etc. "
            "You have NO visual ability without this tool. "
            "After the image is captured it is sent directly to you — describe what you see and answer the user's question. "
            "When using camera: the live view stays open until user says close it or calls close_camera."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "close_camera",
        "description": (
            "Closes the live camera view shown on screen. "
            "Call when the user says (in ANY language): close camera, stop camera, "
            "turn off camera, that's creepy, etc."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []}
    },
    {
        "name": "manage_monitor",
        "description": (
            "Add, remove, or list background monitoring topics. "
            "NIMO checks these topics once a day and alerts the user when there is a new development. "
            "Use 'add' when the user says 'monitor X', 'track X', 'follow X'. "
            "Use 'remove' when the user says 'stop monitoring X'. "
            "Use 'list' when the user asks what is being monitored. "
            "Do NOT add crypto, financial, or trading topics."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type":        "STRING",
                    "description": "add | remove | list",
                },
                "topic": {
                    "type":        "STRING",
                    "description": "Topic to monitor or stop monitoring (e.g. 'space exploration', 'AI news')",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "shutdown_jarvis",
        "description": (
            "Closes ONLY the NIMO desktop assistant cleanly after playing a complete farewell "
            "(NEVER shuts down, restarts, or sleeps Windows). "
            "STRICT TRIGGER: Call this ONLY when the user explicitly says the exact complete phrase "
            "'Goodbye NIMO' (or legacy 'Goodbye NIMO'). NEVER call this for casual 'Goodbye', 'Bye', "
            "'Good night', or unrelated sentences."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving — just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "recall_memory",
        "description": (
            "Look up a fact you have stored about the user but which is NOT in "
            "the memory block of your system prompt. "
            "The prompt lists the keys it did not have room for under "
            "'[ALSO REMEMBERED]' — if the user asks about anything named there, "
            "call this FIRST. "
            "Also call it before saying you do not know something personal, and "
            "when the user asks what you remember about them (leave query empty "
            "for everything). "
            "This is a local file search: it is instant and costs nothing."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "Keyword to search for — a name, a topic, a category "
                        "(e.g. 'ayse', 'coffee', 'projects'). "
                        "Leave empty to list everything stored."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "undo",
        "description": (
            "Reverse the last change YOU made to this computer — a file you "
            "moved, renamed, created or wrote, or a setting you changed such as "
            "volume, brightness, dark mode or WiFi. "
            "Call this whenever the user says undo, revert, take it back, put it "
            "back, cancel that, or tells you that you did the wrong thing, in ANY "
            "language. "
            "Use action='list' when they ask what can be undone. "
            "This only covers your own actions — it is not the Ctrl+Z of whatever "
            "application is on screen (that is computer_settings with action 'undo')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "undo (default) — reverse the last change | list — show what can be undone",
                },
            },
            "required": [],
        },
    },
]

class _ReconnectSignal(Exception):
    """Raised inside the session TaskGroup to force a clean, voluntary reconnect
    (e.g. the user picked a new voice — the voice is fixed at connect time, so
    the session must be rebuilt).

    Carries `keep_context`: True for an ordinary rebuild, where the stored
    resumption handle is replayed and the conversation continues; False when the
    new session must genuinely start clean (see the voice-change note in
    _on_voice_change)."""

    def __init__(self, keep_context: bool = True):
        super().__init__()
        self.keep_context = keep_context


def _is_reconnect_signal(exc: BaseException) -> bool:
    """True if `exc` is a _ReconnectSignal, or a(n) (Base)ExceptionGroup that
    wraps one — TaskGroup bundles child exceptions into a group."""
    if isinstance(exc, _ReconnectSignal):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_reconnect_signal(sub) for sub in exc.exceptions)
    return False


def _keep_context_of(exc: BaseException) -> bool:
    """Read `keep_context` off a reconnect signal, unwrapping the group the
    TaskGroup put it in. Defaults to True: an unexpected shape must not silently
    wipe the conversation."""
    if isinstance(exc, _ReconnectSignal):
        return getattr(exc, "keep_context", True)
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            if _is_reconnect_signal(sub):
                return _keep_context_of(sub)
    return True


class _DeactivateSignal(Exception):
    """Raised inside the active TaskGroup to return NIMO safely to OFFLINE."""


def _is_deactivate_signal(exc: BaseException) -> bool:
    if isinstance(exc, _DeactivateSignal):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_deactivate_signal(sub) for sub in exc.exceptions)
    return False


class JarvisLive:
    def __init__(self, ui: JarvisUI):
        self.ui             = ui
        self._asst_name     = "NIMO"   # updated each session from config
        self.session              = None
        self.audio_in_queue       = None
        self.out_queue            = None
        self._loop                     = None
        self._is_speaking         = False
        self._speaking_lock       = threading.Lock()
        self._phone_active        = False   # True while phone mic is streaming; pauses PC mic
        self._pending_vision       = None    # (img_bytes, mime_type, question, angle) to inject after tool response
        self._vision_cam_active    = False   # True if camera was opened for vision → auto-close after response
        self._vision_close_pending = False   # True after vision injected; next turn_complete closes camera
        self._vision_last_time     = 0.0     # monotonic time of last screen_process call (cooldown guard)
        self._vision_busy          = False   # True while a vision capture/inject cycle is in flight
        self._interrupted          = False   # True while draining audio after user interrupt
        self._interrupted_at       = 0.0     # monotonic time of last manual interrupt
        self._last_discard_ts      = 0.0     # monotonic time of last discarded server chunk
        self._server_turn_active   = False   # True while Gemini Live is actively streaming a turn
        self._play_gen             = 0       # bumped on interrupt() to abort in-flight playback batches
        # Transcript-driven mouth shapes for the avatar. Fed from the receive
        # loop as words arrive, drained by the playback loop against the audio.
        self._visemes              = VisemeStream()
        self._last_out_logged      = ""      # de-dupes a re-sent transcript tail
        # Push-to-talk
        self._ptt_enabled          = False
        self._ptt_held             = False
        self._ptt                  = None    # core.hotkey.PushToTalk
        self._out_level            = 0.0     # level of the audio being played right now
        self._echo                 = EchoGuard()
        self._speech_gate          = SpeechActivityGate(required_blocks=4)
        try:
            from core.voice_turn_buffer import NaturalExplanationTurnBuffer
            self._turn_buffer = NaturalExplanationTurnBuffer()
        except Exception:
            self._turn_buffer = None
        try:
            from core.hybrid_voice_engine import get_hybrid_voice_engine
            from memory.config_manager import get_adaptive_agc_enabled
            self._voice_engine = get_hybrid_voice_engine()
            self._agc_enabled = get_adaptive_agc_enabled()
        except Exception:
            self._voice_engine = None
            self._agc_enabled = False
        # `stream.write()` returns when the buffer accepts the audio, not when the
        # speaker has finished with it, so sound is still in the room after the
        # speaking flag drops. Streaming the microphone during that gap is how an
        # assistant ends up answering itself. Measured from the device rather than
        # guessed; see _play_audio.
        self._out_latency          = 0.20    # seconds, replaced with the real value
        self._tail_until           = 0.0     # monotonic time the echo tail expires
        # Wall-clock time at which the audio written next will begin to sound.
        # The mouth is scheduled against this, never against "now": batches are
        # handed to the device far faster than they play, so "now" ran the lips
        # ahead of the words and cut every schedule short. 0 = nothing playing.
        self._play_cursor          = 0.0
        self.ui.on_push_to_talk   = self.set_push_to_talk
        self.ui.on_gesture_toggle = self._ui_gesture_toggle
        self.ui.ptt_hold          = self._on_ptt
        self.ui.on_text_command   = self._on_text_command
        self.ui.on_remote_clicked = self._make_remote_key
        self.ui.on_interrupt      = self.interrupt
        self.ui.on_voice_change   = self._on_voice_change     # voice picker → rebuild session
        self.ui.on_audio_device_change = self._on_audio_device_change
        self.ui.on_ai_provider_change = lambda: self.request_reconnect(keep_context=False, reason="AI provider change")
        self.ui.on_activate_nimo  = self._ui_activate_nimo
        self.ui.on_deactivate_nimo = self._ui_deactivate_nimo
        self._eleven_pending_buf: str = ""
        self._tts_fft_tail = np.zeros(_VIS_WIN - _VIS_HOP, dtype=np.int16)
        _vm = get_voice_manager()
        _vm.register_text_logger(self.ui.write_log)
        _vm.register_audio_hooks(
            on_start=self._on_tts_speech_start,
            on_done=self._on_tts_speech_done,
            on_pcm_chunk=self._handle_tts_pcm_chunk,
            on_level=self.ui.set_audio_level,
            on_text_start=self._on_tts_text_start,
        )
        self._reconnect_event: asyncio.Event | None = None
        self._reconnect_keep = True   # False → next rebuild drops the resumption handle

        # ── Session resumption ─────────────────────────────────────────
        # The server issues a resumption handle every few seconds and reissues
        # it as the conversation moves on. Before this, session_resumption was
        # switched ON in the config and the update was never read, so the handle
        # was thrown away and EVERY reconnect — a dropped packet, a voice change,
        # switching microphone — started an empty session. "Unlimited sessions"
        # leaked through exactly this hole.
        #
        # Deliberately in RAM only, never written to disk. Persisting it would
        # make a fresh launch continue yesterday's conversation, which sounds
        # appealing but breaks the session-summary flow: _save_session_summary
        # runs at shutdown and the morning briefing pops it the next day. A
        # conversation that never ends never produces a summary, and the
        # "yesterday we talked about…" line silently disappears.
        self._resume_handle: str | None = None
        # Serialized Gemini Live announcement queue (prevents overlapping speech,
        # reuses the single active Live session & Charon/Kore/Aoede voice)
        self._live_announce_queue: asyncio.Queue[str] | None = None
        self._last_announce_text: str = ""
        self._last_announce_ts: float = 0.0
        self._turn_had_pre_audio: bool = False
        self._turn_done_event: asyncio.Event | None = None
        self._dashboard     = None
        self._briefing_sent    = False          # startup welcome fires once per process when user comes online
        self._existing_user_boot = bool(is_existing_configured_user())
        self._app_state        = "CONNECTING" if self._existing_user_boot else "OFFLINE"
        self._activation_lock  = threading.Lock()
        self._activation_want_online = self._existing_user_boot
        self._activation_event: asyncio.Event | None = None
        self._wakeup_event: asyncio.Event | None = None
        self._activation_done_ev: threading.Event | None = None
        self._activation_result: dict = {}
        self._deactivate_requested: bool = False
        self._in_unified_mode: bool = False
        self._last_low_conf_prompt_at: float = 0.0
        self._last_speech_ended_at: float = 0.0
        self._live_noise_gate_hangover: int = 0
        self._live_noise_preroll: list[bytes] = []
        self._tail_voice_streak: int = 0
        self._play_greeting_on_next_online: bool = False
        self._greeting_played_this_process: bool = self._existing_user_boot
        self._sys_monitor      = SystemMonitor()  # persistent cooldown state
        self._proactive        = ProactiveEngine()
        self._last_user_speech = time.monotonic()  # updated on every user utterance
        self._last_user_activity = time.monotonic()  # updated on sustained human speech, commands, and end of assistant reply
        self._companion_asleep = False
        self._sleep_wake_guard_until = 0.0
        self._tool_busy = False
        self._shutting_down: bool = False
        self._last_confirm_handled_turn_id: str = ""
        self._last_confirm_created_id: str = ""
        self._last_confirm_created_turn_id: str = ""
        self._paint_bg_task: asyncio.Task | None = None
        self._last_paint_turn_id: str = ""
        self._auto_sleep_enabled = get_auto_sleep_enabled()
        self._auto_sleep_timeout = get_auto_sleep_timeout()  # default 10.0 seconds (configurable)
        self._last_char_cmd_turn_id = ""
        self._last_char_cmd_sig = None
        self._session_log: list[str] = []          # conversation turns for end-of-session summary
        # Fresh per-turn transcript isolation (prevents AI response / stale transcript contamination)
        self._current_turn_transcript: str = ""
        self._current_turn_id: str = ""
        self._last_finalized_user_transcript: str = ""
        self._last_finalized_user_id: str = ""
        self._last_finalized_user_at: float = 0.0
        self._last_typed_command_at: float = 0.0

        self._enhanced_live = True  # proactive audio; auto-disabled if the server rejects it
        self._tuned_live    = True  # turn-taking / media / thinking knobs; same fallback

        # Ensure Tamil ('ta-IN') is persisted as default response language and listen for explicit switches
        initialize_language_system()
        register_language_change_callback(self._on_language_change)

        _base_dir = Path(__file__).resolve().parent
        _inline_names = {t["name"] for t in TOOL_DECLARATIONS}

        # File-backed tools: every actions/*.py with a TOOL dict, discovered the
        # same way plugins are. Reserved names = the inline tools above, so an
        # action can never shadow one.
        self._action_registry = discover_actions(
            actions_dir=_base_dir / "actions",
            reserved_names=_inline_names,
            logger=lambda msg: print(f"[Actions] {msg}"),
        )

        # Keep legacy/niche sci-fi actions runnable internally without pushing Gemini Live
        # over its empirical ~68-tool session stall threshold (keeps Live ~52 crisp tools = ~600ms!).
        _NON_LIVE_LEGACY_ACTIONS = {
            "airspace_sentinel", "android_bridge", "audio_matrix", "biometric_sentinel",
            "bounty_hunter", "cloud_watchtower", "desktop_control", "drone_swarm",
            "flight_finder", "game_updater", "ghost_pilot", "iot_overlord",
            "macro_protocol", "meeting_scribe", "minority_control", "network_auditor",
            "network_scanner", "omni_telepathy", "optical_hud", "purge_protocol",
            "self_evolution", "sentry_protocol", "shazam_audio_recognizer",
            "voice_matrix", "war_room", "workspace_recall",
        }
        for _leg in _NON_LIVE_LEGACY_ACTIONS:
            _rec = self._action_registry._actions.get(_leg)
            if _rec is not None:
                _rec.expose_to_live = False

        # Centralized MCP Ecosystem: connect & verify enabled MCP servers in parallel
        # BEFORE Gemini Live builds its tool list, then dynamically register every
        # discovered MCP tool (individual tools for direct router/orchestrator calls +
        # 4 compact dynamic server gateways exposed to Gemini Live!).
        try:
            from core.mcp_manager import get_mcp_manager
            _mcp_mgr = get_mcp_manager()
            _mcp_res = _mcp_mgr.connect_all_enabled(parallel=True)
            _mcp_records = _mcp_mgr.export_action_records(prefix="mcp_", expose_individual_to_live=False)
            _mcp_loaded = 0
            _mcp_live_gw = 0
            for _mrec in _mcp_records:
                if _mrec.name not in _inline_names and not self._action_registry.has(_mrec.name):
                    if self._action_registry.register_action(_mrec):
                        _mcp_loaded += 1
                        if _mrec.expose_to_live:
                            _mcp_live_gw += 1
            _verified_srvs = [
                f"{sid}({info.get('tools_count', 0)} tools, {info.get('connect_ms', 0)}ms)"
                for sid, info in _mcp_res.items() if info.get("ok") and info.get("verified")
            ]
            print(
                f"[MCP] Verified servers ({len(_verified_srvs)}): {', '.join(_verified_srvs) or 'none'} | "
                f"Dynamic tools registered: {_mcp_loaded} ({_mcp_live_gw} Live gateways, "
                f"{len(self._action_registry.get_tool_declarations())} Live action decls)"
            )
        except Exception as _mcp_e:
            print(f"[MCP] Startup discovery note: {_mcp_e}")

        # Plugins must not collide with either an inline tool or a discovered action.
        _core_names = _inline_names | self._action_registry.names()
        self._plugin_registry = discover_plugins(
            plugins_dir=_base_dir / "plugins",
            core_tool_names=_core_names,
            # Console gets the full boot transcript; the activity log gets only
            # what the user has to know about. Every plugin loading correctly is
            # the expected case and does not belong in their conversation.
            logger=lambda msg: print(f"[Plugins] {msg}"),
            notify=lambda msg: self.ui.write_log(f"SYS: {msg}"),
        )
        self.ui.get_plugins = self._plugin_registry.list_for_ui
        self.ui.get_plugin_settings = self._plugin_registry.settings_schemas  # ⚙ settings tab
        self.ui.request_say = self.plugin_say   # plugins: mid-task speech channel

        # Project Prometheus: connect live registries for zero-restart dynamic evolution
        try:
            from actions.self_evolution import set_live_registries
            set_live_registries(self._action_registry, self._plugin_registry)
        except Exception:
            pass

        # Project Chronos stays passive on startup (triggered only on explicit request)

        # ── Wake word ────────────────────────────────────────────────────────
        # _awake gates the mic (see _listen_audio) and the background speakers.
        # It is True whenever wake word is OFF, so default behaviour is unchanged.
        self._wake_enabled     = get_wake_word_enabled()
        self._awake            = not self._wake_enabled
        self._wake_detector: WakeWordDetector | None = None
        self._wake_sleep_timeout = WAKE_SLEEP_TIMEOUT

        # Restore the saved push-to-talk preference. Doing it here rather than
        # in __init__ means the hotkey thread only exists once there is a
        # session to talk to.
        if get_push_to_talk_enabled():
            try:
                self.set_push_to_talk(True)
            except Exception as e:
                print(f"[NIMO] ⚠ Push-to-talk unavailable: {e}")
        # UI control surface for the Wake Word settings section.
        self.ui.wake_is_ready    = wake_is_ready          # () -> bool
        self.ui.wake_get_state   = self._wake_state       # () -> dict
        self.ui.on_wake_toggle   = self._ui_wake_toggle   # (enable: bool) -> str
        self.ui.on_wake_manual   = self._ui_wake_manual   # () -> toggle awake/asleep
        self.ui.on_wake_install  = self._ui_wake_install  # () -> (ok, msg)

        # ── Telegram Remote Bot ──────────────────────────────────────────────
        from core.telegram_bot import init_telegram_bot
        self._telegram_bot = init_telegram_bot(executor=self._execute_telegram_command)
        self.ui.on_telegram_update = self._on_telegram_config_update

        # ── Proactive Screen Mind-Reader Hotkey (Ctrl+Alt+S) ─────────────────
        self._screen_hotkey = None
        try:
            from core.hotkey import GlobalHotkeyTrigger
            self._screen_hotkey = GlobalHotkeyTrigger(
                chord=("ctrl", "alt", "s"),
                on_trigger=self._on_screen_mind_read_hotkey
            )
            self._screen_hotkey.start()
        except Exception as e:
            print(f"[NIMO] Screen Mind-Reader hotkey hook unavailable: {e}")

    def _on_screen_mind_read_hotkey(self) -> None:
        """Triggered globally via Ctrl+Alt+S to proactively analyze the active screen."""
        print("[NIMO] 🧠 Global hotkey Ctrl+Alt+S pressed: Instant Live Screen Reader engaged.")
        self.ui.write_log("SYS: Instant Read-Only Screen Reader engaged via [Ctrl+Alt+S].")
        if self._loop is not None and self.session is not None:
            asyncio.run_coroutine_threadsafe(
                self._inject_instant_screen_read("Read and briefly explain what is displayed on my screen right now."),
                self._loop,
            )
            return
        import threading
        def _execute_mind_reader():
            try:
                from actions.screen_processor import screen_mind_read
                res = screen_mind_read(
                    prompt="Read and briefly explain what is displayed on my screen right now.",
                    player=self.ui,
                    speak=self.speak,
                )
                print(f"[NIMO] Screen Mind-Reader completed: {str(res)[:100]}")
            except Exception as ex:
                print(f"[NIMO] Screen Mind-Reader fault: {ex}")
        threading.Thread(target=_execute_mind_reader, daemon=True).start()

    async def _inject_instant_screen_read(self, user_q: str) -> bool:
        """Capture a fresh live screenshot (~40ms) + active window metadata and inject directly
        into the active Gemini Live voice session for an instant read-only voice reply."""
        if not self.session:
            return False
        loop = asyncio.get_event_loop()
        def _grab_fast_screen():
            img_b_local, mime_local = _capture_screen()
            fg_t = ""
            vis_t: list[str] = []
            try:
                from core.app_registry import get_window_snapshot
                snap = get_window_snapshot(include_background=False)
                fg = snap.get("foreground") or {}
                fg_t = str(fg.get("title") or "").strip()
                for w in (snap.get("visible_windows") or [])[:6]:
                    wt = str(w.get("title") or "").strip()
                    if wt and not w.get("minimized"):
                        vis_t.append(wt[:55])
            except Exception:
                pass
            return img_b_local, mime_local, fg_t, vis_t

        img_b, mime_t, fg_title, vis_list = await loop.run_in_executor(None, _grab_fast_screen)
        _li = get_response_language_info()
        meta_line = f"Active window: {fg_title or 'Desktop'}" + (f" | Visible windows: {'; '.join(vis_list[:4])}" if vis_list else "")
        screen_prompt = (
            f"[READ-ONLY LIVE SCREEN READING | {meta_line}]\n"
            f"User asked: {user_q}\n"
            f"Respond IMMEDIATELY aloud in {_li['name']} ({_li['code']}) in 2-4 clear, natural sentences "
            f"telling the Boss exactly what is displayed on this fresh screenshot right now "
            f"(active app/website, headings, visible text, chat/messages, code, or errors). "
            f"STRICTLY READ-ONLY: do NOT click, type, open apps, search, or call any more tools."
        )
        print(f"[ScreenRead] 🖥️  Fresh capture: {len(img_b):,} bytes | {meta_line[:90]}")
        self._vision_busy = True
        self._vision_last_time = time.monotonic()
        self._pending_vision = (img_b, mime_t, screen_prompt, "screen")
        return await self._flush_pending_vision()

    def _build_full_system_prompt(self) -> tuple[str, list]:
        """
        Builds the unified system instruction containing:
        - Current time & date
        - NIMO Identity & Boss address
        - Hindi & Bilingual Speech protocols
        - Memory context
        - Master NIMO prompt with dynamic capabilities and system limits
        Returns (full_instruction_text, all_tool_declarations).
        """
        try:
            _cfg = json.loads(open(API_CONFIG_PATH, encoding="utf-8").read())
            self._asst_name = (_cfg.get("assistant_name") or "NIMO").strip()
            if self._asst_name.lower() == "nimo":
                self._asst_name = "NIMO"
            _user_name = (_cfg.get("user_name") or "").strip()
        except Exception:
            self._asst_name = "NIMO"
            _user_name = ""

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = get_ist_now()
        time_str = now.strftime("%A, %B %d, %Y — %I:%M:%S %p IST (%Y-%m-%d, Asia/Kolkata)")
        time_ctx = (
            f"[AUTHORITATIVE REAL-TIME DATE & TIME — Asia/Kolkata (IST, UTC+05:30)]\n"
            f"Current Verified IST: {time_str}\n"
            f"Day/Month/Year: {now.strftime('%A')}, {now.strftime('%B')} {now.day}, {now.year}\n"
            f"Rule: For exact current time, countdowns, or multi-hour sessions, ALWAYS call `get_realtime_datetime`. NEVER guess dates from memory, NEVER confuse UTC with IST, and NEVER call any date before {now.strftime('%Y-%m-%d')} 'upcoming'.\n\n"
        )

        _addr = (f"ADDRESS: Always address the user as 'Boss {_user_name}' or 'Boss' ('बॉस' in Hindi)."
                 if _user_name
                 else 'ADDRESS: Always address the user as "Boss Nithish" or "Boss" (\'பாஸ்\' in Tamil). '
                      'Never say "sir" like a generic butler; you are NIMO (நிமோ), created by Boss Nithish.')
        identity_ctx = (
            f"[IDENTITY]\n"
            f"Your name is {self._asst_name}. "
            f"Always refer to yourself as {self._asst_name}.\n"
            f"{_addr}\n\n"
            + build_creator_identity_prompt()
        )

        _all_decls = list(TOOL_DECLARATIONS)
        if hasattr(self, "_action_registry"):
            _all_decls += self._action_registry.get_tool_declarations()
        if hasattr(self, "_plugin_registry"):
            _all_decls += self._plugin_registry.get_tool_declarations()

        _names = {(d.get("name") if isinstance(d, dict) else getattr(d, "name", ""))
                  for d in _all_decls}
        sys_prompt = _render_prompt(sys_prompt, {
            "assistant_name": self._asst_name,
            "platform": f"{_platform.system()} {_platform.release()}".strip(),
            "capabilities": _describe_tools(_all_decls),
            "limits": _describe_limits(
                has_vision="screen_process" in _names,
                has_mic=True,
            ),
        })

        lang_protocol_ctx = build_language_protocol_prompt(user_name=_user_name)

        # Live autonomous capability & connected MCP server summary (keeps NIMO self-aware!)
        mcp_summary = ""
        try:
            from core.mcp_manager import get_mcp_manager
            servers = get_mcp_manager().list_servers()
            srv_lines = []
            for s in servers:
                if s.get("enabled"):
                    tools_preview = ", ".join((s.get("tools") or [])[:12]) or "connecting on demand"
                    srv_lines.append(f"  - {s['id']} ({'connected' if s.get('connected') else 'ready'}): {tools_preview}")
            if srv_lines:
                mcp_summary = (
                    "[UPGRADED AUTONOMOUS ARCHITECTURE — OPENSKY + FREEFALL + CENTRALIZED MCP]\n"
                    "You are upgraded with:\n"
                    "  1. Unified Windows 11 Computer-Use (`autonomous_computer_use` + upgraded `computer_control`): "
                    "OpenSky out-of-process UIA control tree & InvokePattern (`opensky-controls.exe`), Freefall 3-stage ChangeGate, "
                    "tagged Win32 SendInput (`OUR_TAG`), File Explorer/Drives/Settings/Window Focus.\n"
                    "  2. 4-Layer Windows Safety Gate (`core/safety_gate.py`): cmd/PowerShell obfuscation blocker, cross-command TypedLine guard, "
                    "HUD confirmation for deletes/power/payments/credentials/email/security, single-agent acting lock, and global Esc×2 Emergency Stop.\n"
                    "  3. Centralized MCP Manager (`mcp_control`, Gemini-Live-independent):\n"
                    + "\n".join(srv_lines) + "\n"
                    "  4. Closed-Loop Autonomous Task Orchestrator (`autonomous_task`): plans multi-step software/research/desktop tasks, "
                    "writes code, runs tests, auto-fixes bugs, and verifies results.\n"
                    "  5. Sub-ms Deterministic Fast Actions (`fast_action_optimized`) & Natural Explanation Mode (`core/voice_turn_buffer.py`).\n\n"
                )
        except Exception:
            mcp_summary = ""

        parts = [time_ctx, identity_ctx, lang_protocol_ctx]
        if mcp_summary:
            parts.append(mcp_summary)
        if mem_str:
            parts.append(mem_str)
        parts.append(sys_prompt)

        return "\n".join(parts), _all_decls

    def _execute_telegram_command(self, text: str) -> str:
        """Execute command received from Telegram phone client and return reply text."""
        from core import llm_client
        from memory.config_manager import get_ai_provider, get_ai_model
        provider = get_ai_provider() or "gemini"
        model = get_ai_model() or ("models/gemini-3.1-flash-live-preview" if provider == "gemini" else "gemma4:31b-cloud")

        print(f"[Telegram] Remote command from Boss: '{text}'")
        self.ui.write_log(f"Telegram (Boss): {text}")

        sys_prompt, tools_decl = self._build_full_system_prompt()
        lang_info = get_response_language_info()

        explicit_lang = detect_explicit_language_switch(text)
        if explicit_lang:
            from actions.language_control import set_response_language
            set_response_language({"language": explicit_lang}, player=self.ui)
            msg = get_lang_switched_msg(explicit_lang, user_name=get_user_name())
            self.ui.write_log(f"NIMO (Telegram): {msg[:60]}...")
            return msg

        # Deterministic WhatsApp message fast-route (never lets LLM rewrite outgoing payload)
        if is_whatsapp_message_intent(text):
            wa_rec = build_whatsapp_command_record(
                text,
                raw_transcript=text,
                source="telegram",
                command_id=f"wa-{uuid.uuid4().hex[:10]}",
            )
            if wa_rec.parsed_intent == "send_whatsapp_message":
                if wa_rec.uncertain:
                    write_whatsapp_audit_log(wa_rec)
                    return f"Message NOT sent: {wa_rec.uncertainty_reason} Please repeat your exact message."
                res_msg = self._execute_tool_sync(
                    "send_message",
                    {
                        "receiver": wa_rec.recipient,
                        "message_text": wa_rec.extracted_message,
                        "platform": wa_rec.platform,
                        "_command_record": wa_rec,
                    },
                )
                return localize_common_tool_result("send_message", str(res_msg), lang_info["key"])
            if wa_rec.uncertain:
                write_whatsapp_audit_log(wa_rec)
                return f"Message NOT sent: {wa_rec.uncertainty_reason} Please specify recipient and exact message."

        # Deterministic Windows App / Browser Tab / File Manager / Notepad fast-route
        win_cmd = parse_windows_command(text)
        if win_cmd is not None and should_execute_windows_command(win_cmd):
            self.ui.write_log(f"SYS: Desktop cmd → {win_cmd.tool} {win_cmd.params}")
            res_msg = self._execute_tool_sync(win_cmd.tool, win_cmd.params)
            return str(res_msg)

        try:
            res = llm_client.call_unified(
                prompt_or_messages=text,
                system=sys_prompt,
                tools=tools_decl,
                provider=provider,
                model=model,
                timeout=45,
            )

            reply = res.get("content", "")
            tool_calls = res.get("tool_calls", [])

            if tool_calls:
                for tc in tool_calls:
                    fn_name = tc.get("function", {}).get("name", "")
                    fn_args = tc.get("function", {}).get("arguments", {})
                    if isinstance(fn_args, str):
                        try:
                            fn_args = json.loads(fn_args)
                        except Exception:
                            fn_args = {}
                    self.ui.write_log(f"SYS: Telegram calling tool '{fn_name}'...")
                    self.ui.set_active_task(fn_name, details=str(fn_args))
                    try:
                        tool_res = self._execute_tool_sync(fn_name, fn_args)
                        self.ui.set_active_task(fn_name, label="TELEGRAM // SYNTHESIZING REPORT", details=str(fn_args))
                        cur_info = get_response_language_info()
                        followup = llm_client.call_unified(
                            prompt_or_messages=(
                                f"Remote directive from Boss via Telegram: {text}\n"
                                f"Tool '{fn_name}' execution result: {tool_res}\n\n"
                                f"Report the outcome directly to the Boss clearly as NIMO. "
                                f"CRITICAL: Respond STRICTLY in {cur_info['name']} ({cur_info['code']}), NEVER switch language based on the input command language."
                            ),
                            system=sys_prompt,
                            provider=provider,
                            model=model,
                            timeout=30,
                        )
                        reply = followup.get("content", reply or localize_common_tool_result(fn_name, str(tool_res), cur_info["key"]))
                    finally:
                        self.ui.clear_active_task(success=True)

            final_reply = reply or localize_common_tool_result("", "Done.", get_response_language())
            self.ui.write_log(f"NIMO (Telegram): {final_reply[:60]}...")
            return final_reply

        except Exception as e:
            return f"Execution error: {e}"

    def _on_telegram_config_update(self, token: str, chat_id: str, enabled: bool):
        from core.telegram_bot import get_telegram_bot, init_telegram_bot
        bot = get_telegram_bot() or init_telegram_bot(executor=self._execute_telegram_command)
        if bot:
            bot.update_credentials(token, chat_id)
            if enabled and not bot.is_running:
                bot.start()
            elif not enabled and bot.is_running:
                bot.stop()

    # ── Wake word: state machine ─────────────────────────────────────────────

    def _wake_state(self) -> dict:
        # A loaded, running detector is definitively ready; otherwise fall back
        # to the cheap on-disk model-file check (no Model construction).
        ready = bool(self._wake_detector and self._wake_detector.ready) or wake_is_ready()
        return {"enabled": self._wake_enabled, "awake": self._awake, "ready": ready}

    def _ensure_wake_detector(self) -> bool:
        """Load the detector once (model loads on first start). Idempotent."""
        if self._wake_detector is None:
            self._wake_detector = WakeWordDetector(
                on_detect=self._on_wake_detected,
                logger=lambda m: print(f"[Wake] {m}"),
                notify=lambda m: self.ui.write_log(f"SYS: {m}"),
            )
        if not self._wake_detector.ready:
            return self._wake_detector.start()
        return True

    def _on_wake_detected(self) -> None:
        """Called from the detector thread when 'Hey Jarvis' is heard."""
        self.wake(reason="wake word")

    def wake(self, reason: str = "wake word") -> None:
        if self._awake:
            return
        self._awake = True
        self._last_user_speech = time.monotonic()   # start the auto-sleep clock now
        if self._app_state == "ONLINE" and not self.ui.muted:
            self.ui.set_state("LISTENING")
        self.ui.write_log(f"SYS: Awake — {reason}.")
        if self._app_state == "ONLINE" and self._activation_want_online and not self._briefing_sent:
            self._briefing_sent = True
            if hasattr(self, "_loop") and self._loop and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(self._send_startup_briefing(), self._loop)

    def sleep(self, reason: str = "timeout") -> None:
        if not self._awake:
            return
        self._awake = False
        self.set_speaking(False)
        self.ui.set_state("SLEEPING")
        self.ui.write_log(f"SYS: Sleeping — {reason}. Say 'Hey Jarvis' to wake me.")

    def _note_user_activity(self, *, source: str = "voice", wake_if_asleep: bool = True) -> None:
        """Reset the companion auto-sleep inactivity clock and wake smoothly when valid user speech arrives."""
        now = time.monotonic()
        self._last_user_activity = now
        self._last_user_speech = now
        if wake_if_asleep and (self._companion_asleep or self.ui.is_companion_asleep()):
            if now >= self._sleep_wake_guard_until:
                self._wake_companion(reason=source)

    def _enter_companion_sleep(self, reason: str = "inactivity") -> None:
        """Smoothly transition the Kawaii companion into its peaceful sleeping animation without disconnecting Live."""
        if self._companion_asleep:
            return
        self._companion_asleep = True
        self._speech_gate.reset(keep_noise_floor=True)
        try:
            self.ui.enter_companion_sleep()
            self.ui.set_state("SLEEPING")
        except Exception:
            pass
        print(f"[NIMO] 💤 Companion auto-sleep engaged ({reason})")

    def _wake_companion(self, reason: str = "user speech") -> None:
        """Immediately wake the Kawaii companion smoothly with a sleepy blink/stretch back into listening."""
        was_asleep = self._companion_asleep or self.ui.is_companion_asleep()
        self._companion_asleep = False
        now = time.monotonic()
        self._last_user_activity = now
        self._last_user_speech = now
        if not was_asleep:
            return
        try:
            if not self.ui.muted and not self._is_speaking:
                self.ui.set_state("ONLINE" if self.session is None else "LISTENING")
            self.ui.wake_companion(quick=True)
        except Exception:
            pass
        print(f"[NIMO] ✨ Companion woke up ({reason})")

    async def _run_sleep_watch(self) -> None:
        """Non-blocking watchdog for both:
        1. Automatic Kawaii Companion sleep after `self._auto_sleep_timeout` (default 10.0s) of silence.
        2. Optional legacy wake-word mic gating after 2 minutes when `self._wake_enabled` is ON.
        Never blocks the UI thread and never interrupts ongoing speech, tools, or animations.
        """
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()

            with self._speaking_lock:
                speaking = self._is_speaking
            tts_busy = False
            try:
                tts_busy = bool(get_voice_manager().is_speaking())
            except Exception:
                tts_busy = False
            singing_busy = False
            try:
                from core.melody_engine import get_melody_engine as _get_mel_sw
                _mel_sw = _get_mel_sw()
                singing_busy = bool(_mel_sw.is_awaiting_ack() or _mel_sw.is_capturing_singing())
            except Exception:
                singing_busy = False
            busy = speaking or tts_busy or self._tail_active() or self._tool_busy or self._ptt_held or singing_busy

            # 1. Legacy wake-word mic-gate timeout (only when user explicitly enabled wake word)
            if self._wake_enabled and self._awake and not busy:
                if (now - self._last_user_speech) > self._wake_sleep_timeout:
                    self.sleep(reason="no speech for 2 minutes")
                    continue

            # 2. Automatic Kawaii Companion Sleep Mode (default 10.0 seconds of user inactivity)
            if not self._auto_sleep_enabled or not self._awake or self.ui.muted:
                continue

            if busy or bool(self._current_turn_transcript):
                # Never interrupt ongoing conversations, TTS playback, echo tail, or tool tasks;
                # restart the full inactivity window once the active turn finishes.
                self._last_user_activity = now
                continue

            try:
                st = self.ui.get_expression_state()
            except Exception:
                st = {}

            active_anim = st.get("active_body_animation")
            override_prio = int(st.get("override_priority") or 0)
            override_ttl = float(st.get("override_ttl") or 0.0)
            active_emo = str(st.get("active_emotion") or "neutral")

            # If already sleeping (either via auto-sleep or explicit 'Sleep' command), stay peacefully asleep
            if active_anim == "sleep" or active_emo == "sleeping":
                self._companion_asleep = True
                continue

            if self._companion_asleep:
                # Controller woke up externally (e.g., explicit 'Wake up' or command) -> sync flag cleanly
                self._companion_asleep = False
                self._last_user_activity = now
                continue

            # Never interrupt active non-idle cube animations or explicit user expression commands
            if active_anim is not None or (override_prio >= 2 and override_ttl > 0.0):
                self._last_user_activity = now
                continue

            if (now - self._last_user_activity) >= self._auto_sleep_timeout:
                self._enter_companion_sleep(reason=f"no valid user speech for {self._auto_sleep_timeout:.0f}s")

    # ── Wake word: UI callbacks (called from the Qt thread) ──────────────────

    def _ui_wake_toggle(self, enable: bool) -> str:
        """Enable/disable wake word from the settings UI. Returns a status token:
        'enabled' | 'disabled' | 'need_download'."""
        if enable:
            if not wake_is_ready():
                return "need_download"
            self._wake_enabled = True
            save_wake_word_enabled(True)
            self._ensure_wake_detector()
            self.sleep(reason="wake word enabled")
            return "enabled"
        else:
            self._wake_enabled = False
            save_wake_word_enabled(False)
            self.wake(reason="wake word disabled")
            return "disabled"

    def _ui_wake_manual(self) -> None:
        """Manual sleep/wake button in the UI."""
        if not self._wake_enabled:
            return
        if self._awake:
            self.sleep(reason="you tapped sleep")
        else:
            self.wake(reason="you tapped wake")

    def _ui_wake_install(self) -> tuple[bool, str]:
        """Download openwakeword + the model (runs in a UI worker thread)."""
        # Triggered by the user pressing the button, so its progress is exactly
        # what they are waiting to see.
        return wake_install(logger=lambda m: print(f"[Wake] {m}"),
                            notify=lambda m: self.ui.write_log(f"SYS: {m}"))

    def plugin_say(self, instruction: str) -> None:
        """
        Thread-safe speech channel for plugins: lets a plugin ask JARVIS to
        say something short WHILE its run() is still executing (plugins block
        their executor thread, so they can't speak through the tool response
        until they finish). The instruction is injected into the Live session
        exactly like a proactive check-in; Gemini phrases it naturally in the
        user's language. Silently a no-op when no session is connected.
        """
        loop = getattr(self, "_loop", None)
        if not loop or not self.session:
            return

        async def _say():
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": instruction}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[PluginSay] {e}")

        try:
            asyncio.run_coroutine_threadsafe(_say(), loop)
        except Exception as e:
            print(f"[PluginSay] {e}")

    def _set_app_state(self, state: str, detail: str = "") -> None:
        self._app_state = (state or "OFFLINE").upper()
        try:
            self.ui.set_connection_state(self._app_state, detail)
        except Exception:
            pass

    def _notify_activation_result(self, payload: dict) -> None:
        ev = self._activation_done_ev
        if ev is not None:
            self._activation_result = dict(payload)
            ev.set()

    def _ui_activate_nimo(self, raw_api_key: str = "", *, play_greeting: bool = True) -> dict:
        """Explicit 8-step verified Gemini activation executed on user request (or controlled startup).
        Steps: 1. Validate non-empty key -> 2. Save via DPAPI -> 3. Load saved key ->
               4. Verify key with Gemini model -> 5/6. Establish & verify Live session ->
               7. Verify selected voice (e.g. Leda) -> 8. Set ONLINE & play greeting once."""
        from core.secure_credentials import test_gemini_api_connection, is_voice_supported_by_gemini_live

        if not self._activation_lock.acquire(blocking=False):
            return {"ok": False, "state": self._app_state, "error": "Activation already in progress."}

        try:
            # Wait briefly if called just as asyncio run loop is initializing
            deadline_loop = time.monotonic() + 5.0
            while getattr(self, "_loop", None) is None and time.monotonic() < deadline_loop:
                time.sleep(0.05)

            self._set_app_state("CONNECTING", "Validating API key…")
            entered = (raw_api_key or "").strip()
            key_to_use = entered or (get_gemini_key() or "").strip()

            # Step 1: Validate non-empty, non-placeholder key
            if not key_to_use:
                msg = "Gemini API key is required."
                self._set_app_state("ERROR", msg)
                self._app_state = "OFFLINE"
                return {"ok": False, "state": "OFFLINE", "error": msg}

            from core.secure_credentials import validate_gemini_api_key_format
            ok_fmt, msg_fmt = validate_gemini_api_key_format(key_to_use)
            if not ok_fmt:
                self._set_app_state("ERROR", msg_fmt)
                self._app_state = "OFFLINE"
                return {"ok": False, "state": "OFFLINE", "error": msg_fmt}

            # Step 2: Save via Windows DPAPI without touching Gmail accounts; ensure Gemini Live mode
            if entered:
                save_api_keys(entered, mark_activated=True)
            else:
                save_api_keys(key_to_use, mark_activated=True)
            _gemini.reset_cached_key()
            self._enhanced_live = True
            self._tuned_live = True
            self._conn_backoff = 3

            # Step 3: Load back saved key into integration
            loaded_key = (get_gemini_key() or "").strip()
            if not loaded_key:
                msg = "Could not load saved Gemini API key from secure storage."
                self._set_app_state("ERROR", msg)
                self._app_state = "OFFLINE"
                return {"ok": False, "state": "OFFLINE", "error": msg}

            # Step 4: Verify key accepted by configured Gemini model
            target_model = get_ai_model() or LIVE_MODEL
            api_chk = test_gemini_api_connection(loaded_key, timeout_s=10.0, target_model=target_model)
            if not api_chk.get("ok"):
                err = str(api_chk.get("error") or api_chk.get("message") or "Gemini API key verification failed.")
                save_gemini_activated(False)
                record_diagnostic("gemini", err, level="ERROR")
                self._set_app_state("ERROR", err)
                self._app_state = "OFFLINE"
                return {"ok": False, "state": "OFFLINE", "error": err}

            # Step 7 pre-check: Verify configured voice is supported by configured Gemini model
            vprof = get_active_voice_profile()
            v_ok, v_msg = is_voice_supported_by_gemini_live(vprof.voice_name, target_model)
            if not v_ok:
                save_gemini_activated(False)
                record_diagnostic("gemini", v_msg, level="ERROR")
                self._set_app_state("ERROR", v_msg)
                self._app_state = "OFFLINE"
                return {"ok": False, "state": "OFFLINE", "error": v_msg}

            # Step 5, 6, 8: Drive live connection verification on JarvisLive asyncio loop
            self._set_app_state("CONNECTING", "Establishing Gemini Live session…")
            done_ev = threading.Event()
            self._activation_done_ev = done_ev
            self._activation_result = {}
            self._deactivate_requested = False
            self._play_greeting_on_next_online = bool(
                play_greeting and (not self._existing_user_boot) and (not self._greeting_played_this_process) and (not was_activation_greeting_played())
            )
            self._activation_want_online = True

            loop = getattr(self, "_loop", None)
            if loop and loop.is_running():
                def _wake_connect():
                    if self._activation_event is not None:
                        self._activation_event.set()
                    if self._wakeup_event is not None:
                        self._wakeup_event.set()
                    if self._reconnect_event is not None and (self.session is not None or self._in_unified_mode):
                        self._reconnect_keep = False
                        self._reconnect_reason = "ACTIVATE NIMO"
                        self._reconnect_event.set()
                loop.call_soon_threadsafe(_wake_connect)

            finished = done_ev.wait(timeout=35.0)
            self._activation_done_ev = None
            if not finished:
                self._activation_want_online = False
                err = "Timed out while verifying Gemini Live session."
                save_gemini_activated(False)
                record_diagnostic("gemini", err, level="ERROR")
                self._set_app_state("ERROR", err)
                self._app_state = "OFFLINE"
                return {"ok": False, "state": "OFFLINE", "error": err}

            res = dict(self._activation_result or {"ok": False, "state": "OFFLINE", "error": "Activation did not finish."})
            if not res.get("ok"):
                err = str(res.get("error") or "Gemini Live activation failed.")
                save_gemini_activated(False)
                record_diagnostic("gemini", err, level="ERROR")
                self._set_app_state("ERROR", err)
                self._app_state = "OFFLINE"
            return res
        finally:
            self._activation_lock.release()

    def _ui_deactivate_nimo(self, remove_key: bool = False) -> dict:
        """Safely close active Gemini Live session and return to OFFLINE (preserving Gmail)."""
        self._set_app_state("DISCONNECTING")
        self._activation_want_online = False
        self._play_greeting_on_next_online = False
        self._deactivate_requested = True

        try:
            self.set_speaking(False)
            get_voice_manager().stop_all()
        except Exception:
            pass

        loop = getattr(self, "_loop", None)
        if loop and loop.is_running():
            def _wake_disc():
                if self._activation_event is not None:
                    self._activation_event.set()
                if self._wakeup_event is not None:
                    self._wakeup_event.set()
                if self._reconnect_event is not None:
                    self._reconnect_keep = False
                    self._reconnect_reason = "Deactivate"
                    self._reconnect_event.set()
            try:
                loop.call_soon_threadsafe(_wake_disc)
            except Exception:
                pass

        if remove_key:
            remove_gemini_key()
            _gemini.reset_cached_key()
            self._existing_user_boot = False
            self._greeting_played_this_process = False
        else:
            save_gemini_activated(False)

        # Wait briefly so active Live / Unified audio loops unwind cleanly before reporting OFFLINE
        wait_deadline = time.monotonic() + 3.0
        while (self.session is not None or self._in_unified_mode) and time.monotonic() < wait_deadline:
            time.sleep(0.05)

        self._resume_handle = None
        self._set_app_state("OFFLINE")
        self.ui.write_log("STATUS: NIMO is offline.")
        return {"ok": True, "state": "OFFLINE"}

    async def _send_activation_greeting(self) -> None:
        """Speak the single friendly Tamil greeting ONCE right after verified activation."""
        await asyncio.sleep(0.35)
        if not self._activation_want_online:
            return
        greeting = get_activation_welcome_greeting()
        self._greeting_played_this_process = True
        save_gemini_activated(True, greeted=True)
        try:
            if self.session is not None and not is_external_tts_primary():
                if self._turn_done_event:
                    self._turn_done_event.clear()
                directive = (
                    f"[SPEAK_EXACTLY] Greet the user once in warm friendly Tamil by saying: "
                    f"{greeting}"
                )
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": directive}]},
                    turn_complete=True,
                )
            else:
                self.ui.write_log(f"{self._asst_name}: {greeting}")
                await self._speak_via_single_voice(greeting, lang_key="ta")
        except Exception as exc:
            record_diagnostic("gemini", f"Activation greeting note: {exc}", level="WARN")

    def request_reconnect(self, keep_context: bool = True, reason: str = ""):
        """Thread-safe: ask the run loop to tear down and rebuild the Live
        session. Called from the Qt thread. No-op until the async loop and
        reconnect event exist.

        `keep_context=False` drops the resumption handle so the new session
        starts empty — only for changes the server cannot apply to a resumed
        session."""
        loop = getattr(self, "_loop", None)
        ev   = self._reconnect_event
        self._reconnect_keep   = keep_context
        self._reconnect_reason = reason
        if loop and ev is not None:
            loop.call_soon_threadsafe(ev.set)

    def _on_voice_change(self):
        """Voice picker applied via Settings -> Voice Synthesis -> Apply.
        Rebuilds Gemini Live WITHOUT the old resumption handle so the server switches voice,
        while preserving recent conversation turns silently via `_pending_voice_bridge`."""
        try:
            recent = list(self._session_log[-8:]) if getattr(self, "_session_log", None) else []
            self._pending_voice_bridge = "\n".join(recent) if recent else ""
            self._voice_apply_pending = get_live_voice()
        except Exception:
            self._pending_voice_bridge = ""
            self._voice_apply_pending = ""
        self.request_reconnect(keep_context=False, reason=f"voice ({get_live_voice()})")

    def _on_language_change(self, new_lang: str):
        """Called when the user explicitly switches response language via voice/tool.
        Updates SpeechConfig(language_code) & system_instruction cleanly in Live mode."""
        loop = getattr(self, "_loop", None)
        if not loop or not loop.is_running() or self.session is None:
            return
        def _schedule():
            # Give the current Live confirmation turn ~2.4s to finish speaking before reconnecting
            loop.call_later(2.4, lambda: self.request_reconnect(keep_context=True, reason=f"language ({new_lang})"))
        loop.call_soon_threadsafe(_schedule)

    def _on_audio_device_change(self):
        """Microphone or speaker changed. Both streams are opened inside the
        session TaskGroup, so they can only be re-opened by rebuilding it —
        but the conversation is kept, which is the whole reason resumption
        landed before this feature did."""
        self.request_reconnect(keep_context=True, reason="audio device")

    async def _watch_reconnect(self):
        """Session-scoped task: when a voluntary reconnect or deactivation is requested, unwind cleanly."""
        assert self._reconnect_event is not None
        await self._reconnect_event.wait()
        self._reconnect_event.clear()
        if self._deactivate_requested or not self._activation_want_online:
            self._deactivate_requested = False
            raise _DeactivateSignal()
        keep   = self._reconnect_keep
        reason = getattr(self, "_reconnect_reason", "") or "settings"
        self.ui.write_log(
            f"SYS: Applying {reason} — reconnecting"
            + ("..." if keep else " (starting a fresh conversation)...")
        )
        raise _ReconnectSignal(keep_context=keep)

    def _make_remote_key(self):
        """Called from Qt main thread when user presses Remote Control."""
        if self._dashboard is None:
            self.ui.write_log(
                "SYS: Dashboard unavailable. "
                "Run: pip install fastapi \"uvicorn[standard]\" cryptography"
            )
            return None
        key    = self._dashboard.new_key()
        url    = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return url, key, f"{url}/auto-login?key={key}", manual

    def _on_text_command(self, text: str):
        if not self._loop:
            return
        # When NIMO is OFFLINE, keep Gemini Live & AI speech strictly inactive!
        clean_txt_check = (text or "").strip()
        if self._app_state in ("OFFLINE", "DISCONNECTING", "ERROR") or not self._activation_want_online:
            if not clean_txt_check.lower().startswith(("/expr", "/anim")):
                self.ui.write_log("STATUS: NIMO is offline. Open Settings → Gemini API Key and click ACTIVATE NIMO.")
                return
        # Respect wake-word sleep: a typed command must not be answered while
        # asleep either (the sleep gate is not just for the mic). Wake first with
        # "Hey Jarvis" or the WAKE NOW button.
        if self._wake_enabled and not self._awake:
            self.ui.write_log("SYS: I'm asleep — say 'Hey Jarvis' or tap WAKE NOW first.")
            return

        if self.session is not None:
            # New user message clears any prior manual interrupt latch immediately
            self._interrupted = False
            # Record exact fresh typed command for deterministic extraction in _execute_tool
            clean_txt = text.strip()
            # Highest-priority Paint Emergency Stop from typed input (interrupts active Paint drawing immediately!)
            try:
                from core.paint_task_controller import get_paint_task_controller, is_stop_command_text
                _ptc_t = get_paint_task_controller()
                _paint_running = _ptc_t.is_active() or (self._paint_bg_task is not None and not self._paint_bg_task.done())
                if _paint_running and is_stop_command_text(clean_txt):
                    self._trigger_paint_emergency_stop(f"Typed stop: {clean_txt}")
                    return
                # New explicit non-stop command clears any prior EmergencyStop latch safely
                if not is_stop_command_text(clean_txt):
                    from core.safety_gate import get_emergency_stop
                    if get_emergency_stop().is_stopped():
                        get_emergency_stop().clear_stop()
            except Exception:
                pass
            # Interactive local Expression & Body Animation Test Commands:
            # `/expr test`, `/expr pouting`, `/expr crying`, `/anim bounce 3`, `/anim stretch`, `/anim stop`
            if clean_txt.lower().startswith("/expr"):
                parts = clean_txt.split(None, 1)
                arg = parts[1].strip() if len(parts) > 1 else "list"
                low = arg.lower()
                if low in ("reset", "clear", "stop"):
                    self.ui.stop_animation()
                    self.ui.write_log("SYS: [Expression Test] Reset to neutral/base state.")
                elif low in ("test", "showcase", "demo", "cycle", "all"):
                    self.ui.start_expression_test_mode(2600)
                    self.ui.write_log("SYS: [Expression Test Mode] Cycling through all 30 Image-1 expressions & animations (type '/expr stop' or press Esc to stop).")
                elif low == "list":
                    from core.kawaii_expressions import IMAGE1_EXPRESSION_ORDER, EXPRESSIONS
                    self.ui.write_log("SYS: Image-1 Expressions: " + ", ".join(IMAGE1_EXPRESSION_ORDER))
                    extras = sorted(set(EXPRESSIONS.keys()) - set(IMAGE1_EXPRESSION_ORDER))
                    if extras:
                        self.ui.write_log("SYS: Extra Expressions: " + ", ".join(extras))
                elif self.ui.set_emotion(arg, hold=9.0):
                    self.ui.write_log(f"SYS: [Expression Test] Active → {arg}")
                else:
                    self.ui.write_log(f"SYS: Unknown expression '{arg}'. Type '/expr list', '/expr test', or press F9.")
                return
            if clean_txt.lower().startswith("/anim"):
                parts = clean_txt.split()
                arg = parts[1].strip().lower() if len(parts) > 1 else "list"
                if arg in ("stop", "reset", "clear"):
                    self.ui.stop_animation()
                    self.ui.write_log("SYS: [Animation] Returned smoothly to idle.")
                elif arg == "list":
                    from core.kawaii_expressions import ALL_BODY_ANIMATIONS
                    self.ui.write_log("SYS: Cube Animations: " + ", ".join(ALL_BODY_ANIMATIONS))
                else:
                    reps = 1
                    spd = 1.0
                    for tok in parts[2:]:
                        tl = tok.lower()
                        if tl.isdigit():
                            reps = max(1, min(10, int(tl)))
                        elif tl in ("fast", "quick"):
                            spd = 1.4
                        elif tl in ("slow", "slowly"):
                            spd = 0.72
                    if self.ui.trigger_body_animation(arg, repetitions=reps, speed=spd, clear_previous=True):
                        self.ui.write_log(f"SYS: [Animation] Active → {arg} (reps={reps}, speed={spd:.2f}x)")
                    else:
                        self.ui.write_log(f"SYS: Unknown animation '{arg}'. Type '/anim list'.")
                return
            if clean_txt.lower().startswith("/sleep_timeout"):
                parts = clean_txt.split()
                if len(parts) >= 2:
                    try:
                        secs = max(3.0, min(3600.0, float(parts[1])))
                        self._auto_sleep_timeout = secs
                        save_auto_sleep_timeout(secs)
                        self.ui.write_log(f"SYS: Auto-sleep inactivity timeout set to {secs:.1f}s.")
                    except ValueError:
                        self.ui.write_log("SYS: Usage: /sleep_timeout <seconds> (default 10)")
                else:
                    self.ui.write_log(f"SYS: Current auto-sleep timeout: {self._auto_sleep_timeout:.1f}s (default 10.0s).")
                return
            # Direct character animation commands take immediate local priority (without hijacking apps/voice!)
            _direct_anim = self.ui.handle_character_command(clean_txt)
            if _direct_anim is not None:
                if _direct_anim.get("action") == "sleep":
                    self._companion_asleep = True
                    self._sleep_wake_guard_until = time.monotonic() + 1.4
                else:
                    self._note_user_activity(source="text_command", wake_if_asleep=True)
                self.ui.write_log(
                    f"SYS: [Kawaii Animation] {_direct_anim['action']} "
                    f"(expression={_direct_anim['emotion']}, reps={_direct_anim.get('repetitions', 1)})"
                )
            else:
                self._note_user_activity(source="text_command", wake_if_asleep=True)
                self.ui.react_to_text(clean_txt, role="user")
            cmd_id = new_command_id("fast")
            self._current_turn_transcript = clean_txt
            self._current_turn_id = cmd_id
            self._last_finalized_user_transcript = clean_txt
            self._last_finalized_user_id = cmd_id
            self._last_typed_command_at = time.monotonic()

            # Fast local path: execute deterministic desktop/app/file/media commands
            # immediately without waiting for a Gemini Live cloud round-trip.
            # Skip parse_windows_command if a direct Kawaii character command just matched!
            _t_parse = time.perf_counter()
            win_cmd = None if _direct_anim is not None else parse_windows_command(clean_txt)
            _intent_ms = (time.perf_counter() - _t_parse) * 1000.0
            if win_cmd is not None:
                if not should_execute_windows_command(win_cmd):
                    log_command_perf(
                        cmd_id,
                        source="typed_live_dedupe",
                        intent=win_cmd.category,
                        tool=win_cmd.tool,
                        intent_ms=_intent_ms,
                        transcript_len=len(clean_txt),
                        success=True,
                    )
                    return

                async def _run_fast_live():
                    _t_exec = time.perf_counter()
                    ok_flag = True
                    err_type = ""
                    res_str = ""
                    try:
                        # Instant Live-Voice Read-Only Screen Reading (~55ms capture -> immediate character speech!)
                        if win_cmd.tool == "screen_mind_read" and self.session is not None:
                            self.ui.write_log("SYS: Instant Read-Only Screen Reading…")
                            await self._inject_instant_screen_read(
                                str(win_cmd.params.get("prompt") or clean_txt)
                            )
                            return

                        self.ui.write_log(f"SYS: Fast cmd [{win_cmd.category}] → {win_cmd.tool}")
                        self.ui.set_active_task(
                            win_cmd.tool,
                            details=str(win_cmd.params.get("app_name") or win_cmd.params.get("query") or win_cmd.params.get("name") or win_cmd.params.get("action") or ""),
                        )
                        loop = asyncio.get_event_loop()
                        tool_res = await loop.run_in_executor(
                            None,
                            lambda: self._execute_tool_sync(win_cmd.tool, win_cmd.params),
                        )
                        res_str = str(tool_res or "Done.")
                        ok_flag = not any(
                            tag in res_str
                            for tag in ("Failed", "Could not", "Access denied", "CONFLICT", "AMBIGUOUS", "UNSAVED_", "Invalid", "Refusing")
                        )
                        self.ui.write_log(f"{self._asst_name}: {res_str}")
                        self.ui.clear_active_task(success=ok_flag)
                        self.ui.set_emotion("proud" if ok_flag else "worried", hold=3.2)
                        # Let Gemini Live speak a brief natural confirmation in the exact same voice
                        cur_info = get_response_language_info()
                        self._queue_live_announcement(
                            res_str[:180]
                        )
                    except Exception as _fe:
                        ok_flag = False
                        err_type = type(_fe).__name__
                        self.ui.clear_active_task(success=False)
                        self.ui.write_log(f"ERR: Fast command failed — {_fe}")
                    finally:
                        exec_ms = (time.perf_counter() - _t_exec) * 1000.0
                        log_command_perf(
                            cmd_id,
                            source="typed_live_fast",
                            intent=win_cmd.category,
                            tool=win_cmd.tool,
                            intent_ms=_intent_ms,
                            execution_ms=exec_ms,
                            total_ms=_intent_ms + exec_ms,
                            transcript_len=len(clean_txt),
                            success=ok_flag,
                            error_type=err_type,
                        )
                        if not self.ui.muted:
                            self.ui.set_state("LISTENING")

                asyncio.run_coroutine_threadsafe(_run_fast_live(), self._loop)
                return

            _send_text = text
            if _direct_anim is not None:
                _send_text = (
                    f"[LIVE_FACE_PERFORMING: action={_direct_anim['action']}, "
                    f"expression={_direct_anim['emotion']}, repetitions={_direct_anim.get('repetitions', 1)}]\n"
                    f"{text}"
                )
            asyncio.run_coroutine_threadsafe(
                self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": _send_text}]},
                    turn_complete=True
                ),
                self._loop
            )
        else:
            asyncio.run_coroutine_threadsafe(
                self._handle_unified_text_command(
                    text,
                    raw_transcript=text,
                    source="typed",
                    command_id=f"wa-{uuid.uuid4().hex[:10]}",
                ),
                self._loop
            )

    def _get_pre_action_acknowledgment(self, user_text: str, fn_name: str, fn_args: dict) -> str:
        """Generates an immediate human verbal acknowledgment strictly in the active locked language."""
        raw_name = (get_user_name() or "Nithish").strip()
        name = raw_name if raw_name else "Boss"
        return get_pre_action_ack(user_text, fn_name, fn_args, user_name=name)

    def _try_handle_voice_confirmation(self, utterance: str, *, turn_id: str = "", source: str = "voice") -> tuple[bool, str]:
        """Intercept voice/text confirmation or cancellation ONLY while a confirmation popup is active.
        Returns (handled, summary_msg) when consumed by the confirmation system (confirm / cancel / ambiguous)."""
        pend = confirm_gate.get_pending()
        if pend is None:
            return False, ""
        # HARD SAFETY: NEVER allow the voice turn that OPENED the popup to confirm/cancel itself!
        if turn_id and (turn_id == self._last_confirm_created_turn_id or turn_id == pend.created_turn_id):
            return False, ""
        dec = confirm_gate.evaluate_voice_confirmation(
            utterance,
            turn_id=turn_id,
            min_confirm_age_s=0.0 if source == "typed" else 1.8,
        )
        if dec.decision in ("confirm", "cancel"):
            if turn_id:
                self._last_confirm_handled_turn_id = turn_id
            r_cf = confirm_gate.resolve(
                dec.decision == "confirm",
                source=source,
                confirmation_id=dec.confirmation_id,
                sync=False,
            )
            action_word = "CONFIRMED AND EXECUTING" if dec.decision == "confirm" else "CANCELLED"
            return True, f"[CONFIRMATION_{action_word}] {r_cf.get('message', '')}"
        if dec.decision == "ambiguous":
            if turn_id:
                self._last_confirm_handled_turn_id = turn_id
            self.ui.write_log(
                f"SYS: [CONFIRMATION_PENDING] Ambiguous response ({dec.reason}) — keeping popup open."
            )
            if dec.clarification_prompt:
                self._queue_live_announcement(dec.clarification_prompt)
            return True, f"[CONFIRMATION_AMBIGUOUS] {dec.clarification_prompt}"
        return False, ""

    async def _execute_controlled_goodbye_nimo(
        self,
        *,
        trigger_text: str = "Goodbye NIMO",
        exit_fn=None,
    ) -> dict:
        """Phase 4: Controlled assistant-only shutdown triggered strictly by 'Goodbye NIMO'.
        Stops new tasks, cancels pending confirmations safely, releases mouse/keyboard,
        saves session memory, speaks the COMPLETE farewell and waits until audio finishes,
        then closes ONLY NIMO (NEVER touches Windows OS power or unrelated apps)."""
        if self._shutting_down:
            return {"ok": True, "already_shutting_down": True}
        self._shutting_down = True

        from core.goodbye_controller import get_goodbye_farewell
        active_lang = get_response_language() or "ta"
        uname = (get_user_name() or "Nithish").strip() or "Nithish"
        farewell = get_goodbye_farewell(active_lang, uname)

        self.ui.write_log(f"SYS: [GOODBYE_NIMO] Closing NIMO cleanly (trigger={trigger_text!r})...")

        # 1. Cancel any pending confirmation safely (so NO OS power/email runs during close)
        try:
            confirm_gate.cancel_active("goodbye_nimo")
        except Exception:
            pass

        # 2. Stop active background drawing/gesture workers & release ALL mouse/keyboard inputs
        try:
            self._trigger_paint_emergency_stop("Goodbye NIMO")
        except Exception:
            pass
        try:
            if self._paint_bg_task is not None and not self._paint_bg_task.done():
                self._paint_bg_task.cancel()
        except Exception:
            pass
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            get_camera_tracking_manager().stop_all("Goodbye NIMO")
        except Exception:
            pass
        try:
            from actions.gesture_control import stop_gesture_engine
            stop_gesture_engine()
        except Exception:
            pass
        try:
            from core.input_control_agent import get_input_control_agent
            get_input_control_agent().release_all_inputs()
        except Exception:
            pass

        # 3. Save session state/memory with bounded timeout
        try:
            await asyncio.wait_for(self._save_session_summary(), timeout=4.0)
        except Exception as _se:
            print(f"[Goodbye] Session save skipped/timeout: {_se}")

        # 4. Log farewell (keep existing facial expressions untouched)
        self.ui.write_log(f"{self._asst_name}: {farewell}")
        if self._dashboard:
            try:
                asyncio.create_task(self._dashboard.broadcast({
                    "type": "log",
                    "speaker": "nimo",
                    "text": farewell,
                    "ts": datetime.now().isoformat(),
                    "speak": False,
                }))
            except Exception:
                pass

        # 5. Speak COMPLETE farewell and WAIT until audio playback finishes (bounded timeout!)
        farewell_completed = False
        try:
            loop = asyncio.get_running_loop()
            if is_external_tts_primary() or self.session is None:
                vm = get_voice_manager()
                await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda: vm.speak_blocking(
                            farewell,
                            language=active_lang,
                            on_level=self.ui.set_audio_level,
                            on_pcm_chunk=self._handle_tts_pcm_chunk,
                            force_local_engine=True,
                            allow_duplicate=True,
                        ),
                    ),
                    timeout=10.0,
                )
                await asyncio.sleep(0.35)
                farewell_completed = True
            else:
                # Native Gemini Live audio output: send exact farewell & wait for full audio drain
                if self._turn_done_event:
                    self._turn_done_event.clear()
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": f"[SPEAK_EXACTLY] {farewell}"}]},
                    turn_complete=True,
                )
                if self._turn_done_event:
                    try:
                        await asyncio.wait_for(self._turn_done_event.wait(), timeout=7.0)
                    except asyncio.TimeoutError:
                        pass
                drain_deadline = time.monotonic() + 6.0
                while time.monotonic() < drain_deadline:
                    q_empty = (self.audio_in_queue is None) or self.audio_in_queue.empty()
                    with self._speaking_lock:
                        spk_active = bool(self._is_speaking)
                    cursor_done = time.time() >= getattr(self, "_play_cursor", 0.0)
                    if q_empty and (not spk_active) and cursor_done:
                        break
                    await asyncio.sleep(0.08)
                await asyncio.sleep(0.35)
                farewell_completed = True
        except Exception as _fe:
            print(f"[Goodbye] Farewell audio fallback/timeout: {_fe}")

        # 6. Clean resource teardown & close ONLY NIMO (NEVER Windows OS power!)
        try:
            if hasattr(self.ui, "cleanup_media"):
                self.ui.cleanup_media()
        except Exception:
            pass
        try:
            from core.safety_gate import get_emergency_stop
            get_emergency_stop().stop_hooks()
        except Exception:
            pass
        try:
            from core.mcp_manager import get_mcp_manager
            mgr = get_mcp_manager()
            if hasattr(mgr, "shutdown"):
                mgr.shutdown()
        except Exception:
            pass

        self.ui.write_log("SYS: NIMO shutdown complete. Closing assistant window.")
        if callable(exit_fn):
            exit_fn()
            return {"ok": True, "farewell": farewell, "farewell_completed": farewell_completed, "os_power_touched": False}

        try:
            from PyQt6.QtWidgets import QApplication
            app = QApplication.instance()
            if app is not None:
                app.quit()
        except Exception:
            pass
        await asyncio.sleep(0.25)
        os._exit(0)

    async def _handle_unified_text_command(
        self,
        text: str,
        *,
        raw_transcript: str = "",
        stt_candidates: list | None = None,
        source: str = "typed",
        confidence: float | None = None,
        command_id: str | None = None,
    ):
        if self._shutting_down:
            return
        from core import llm_client
        from memory.config_manager import get_ai_provider, get_ai_model
        provider = get_ai_provider() or "gemini"
        model = get_ai_model() or ("models/gemini-3.1-flash-live-preview" if provider == "gemini" else "gemma4:31b-cloud")

        self.ui.set_state("THINKING")
        self.ui.set_active_task("neural_cognition", label="NEURAL COGNITION // ANALYZING DIRECTIVE")
        self.ui.write_log(f"User: {text}")
        if self._dashboard:
            try:
                asyncio.create_task(self._dashboard.broadcast({
                    "type": "log",
                    "speaker": "user",
                    "text": text,
                    "ts": datetime.now().isoformat(),
                }))
            except Exception:
                pass
        print(f"[NIMO] Processing command: '{text}' using {provider.upper()} ({model})...")

        # Phase 4: Creator Identity verified authoritative response
        _creator_ans = get_creator_identity_reply(text, lang=get_response_language())
        if _creator_ans is not None:
            self.ui.clear_active_task(success=True)
            self.ui.write_log(f"{self._asst_name}: {_creator_ans}")
            await self._speak_via_single_voice(_creator_ans, lang_key=get_response_language())
            self.ui.set_state("ONLINE")
            return

        # Phase 4: Exact "Goodbye NIMO" controlled assistant shutdown
        from core.goodbye_controller import is_exact_goodbye_nimo
        if is_exact_goodbye_nimo(text):
            self.ui.clear_active_task(success=True)
            await self._execute_controlled_goodbye_nimo(trigger_text=text)
            return

        # Deterministic Independent Camera Tracking fast-path (Hand / Face / Eye strictly isolated)
        try:
            from actions.camera_tracking import parse_camera_tracking_command, camera_tracking as _cam_track_exec
            _cam_cmd = parse_camera_tracking_command(text)
            if _cam_cmd is not None:
                _cam_reply = _cam_track_exec(_cam_cmd, player=self.ui)
                self.ui.clear_active_task(success=True)
                self.ui.write_log(f"{self._asst_name}: {_cam_reply}")
                await self._speak_via_single_voice(_cam_reply)
                self.ui.set_state("ONLINE")
                return
        except Exception as _ce:
            print(f"[CameraTracking] Fast-path error: {_ce}")

        # Phase 1 / 2 / 5: Unified confirmation interception (voice/text while popup active)
        if confirm_gate.is_pending():
            _handled_c, _ = self._try_handle_voice_confirmation(text, turn_id=command_id or "", source=source)
            if _handled_c:
                self.ui.clear_active_task(success=True)
                self.ui.set_state("ONLINE")
                return
            # Unrelated new task -> invalidate stale power confirmation so old power popup never executes later
            confirm_gate.invalidate_stale_power_on_new_task(text[:40])

        loop = asyncio.get_event_loop()

        # Fast-path explicit language switch (never triggered on normal Tamil/English/Hindi/Telugu commands)
        explicit_lang = detect_explicit_language_switch(text)
        if explicit_lang:
            from actions.language_control import set_response_language
            set_response_language({"language": explicit_lang}, player=self.ui)
            switch_reply = get_lang_switched_msg(explicit_lang, user_name=get_user_name())
            self.ui.clear_active_task(success=True)
            self.ui.write_log(f"{self._asst_name}: {switch_reply}")
            if self._dashboard:
                try:
                    asyncio.create_task(self._dashboard.broadcast({
                        "type": "log",
                        "speaker": "nimo",
                        "text": switch_reply,
                        "ts": datetime.now().isoformat(),
                        "speak": False,
                    }))
                except Exception:
                    pass
            await self._speak_via_single_voice(switch_reply, lang_key=explicit_lang)
            self.ui.set_state("ONLINE")
            return

        # Build unified prompt & tool declarations (locked to active response language)
        sys_prompt, tools_decl = self._build_full_system_prompt()
        active_info = get_response_language_info()

        # ── Deterministic WhatsApp Extraction Gate (ZERO LLM contamination) ──
        if is_whatsapp_message_intent(text):
            wa_rec = build_whatsapp_command_record(
                text,
                raw_transcript=raw_transcript or text,
                stt_candidates=stt_candidates,
                source=source,
                command_id=command_id or f"wa-{uuid.uuid4().hex[:10]}",
                confidence=confidence,
            )
            if wa_rec.uncertain or wa_rec.parsed_intent != "send_whatsapp_message":
                if wa_rec.parsed_intent in ("send_whatsapp_message", "uncertain"):
                    write_whatsapp_audit_log(wa_rec)
                    if active_info["key"] == "ta":
                        clarify = f"செய்தி அனுப்பப்படவில்லை, பாஸ். {wa_rec.uncertainty_reason or 'தயவுசெய்து பெறுநர் மற்றும் சரியான செய்தியை மீண்டும் தெளிவாகக் கூறவும்.'}"
                    else:
                        clarify = f"Message not sent. {wa_rec.uncertainty_reason or 'Please repeat the recipient and exact message clearly.'}"
                    self.ui.clear_active_task(success=False)
                    self.ui.write_log(f"{self._asst_name}: {clarify}")
                    self.speak(clarify)
                    self.ui.set_state("ONLINE")
                    return
            else:
                self.ui.write_log(
                    f"SYS: WhatsApp extraction [{wa_rec.command_id}] → "
                    f"To: {wa_rec.recipient} | Exact: {wa_rec.extracted_message!r} | Lang: {wa_rec.requested_language}"
                )
                self.ui.set_active_task("send_message", details=f"{wa_rec.platform} -> {wa_rec.recipient}")
                tool_res = await loop.run_in_executor(
                    None,
                    lambda: self._execute_tool_sync(
                        "send_message",
                        {
                            "receiver": wa_rec.recipient,
                            "message_text": wa_rec.extracted_message,
                            "platform": wa_rec.platform,
                            "_command_record": wa_rec,
                        },
                    ),
                )
                res_str = str(tool_res)
                if "CONFIRMATION_PENDING" in res_str:
                    reply = (
                        f"{wa_rec.recipient} க்கு '{wa_rec.extracted_message}' எனும் செய்தியை அனுப்ப திரையில் உறுதிப்படுத்தவும், பாஸ்."
                        if active_info["key"] == "ta"
                        else f"Please confirm on screen before sending '{wa_rec.extracted_message}' to {wa_rec.recipient}."
                    )
                else:
                    reply = localize_common_tool_result("send_message", res_str, active_info["key"])
                self.ui.write_log(f"{self._asst_name}: {reply}")
                self.ui.clear_active_task(success=("not sent" not in res_str.lower() and "confirmation_pending" not in res_str.lower()))
                await self._speak_via_single_voice(reply, lang_key=active_info["key"])
                self.ui.set_state("ONLINE")
                return

        # ── Deterministic Windows App / Browser Tab / File Manager / Notepad Fast-Route ──
        _t_win_parse = time.perf_counter()
        win_cmd = parse_windows_command(text)
        _win_intent_ms = (time.perf_counter() - _t_win_parse) * 1000.0
        if win_cmd is not None:
            if not should_execute_windows_command(win_cmd):
                log_command_perf(
                    command_id or new_command_id("win"),
                    source=f"{source}_dedupe",
                    intent=win_cmd.category,
                    tool=win_cmd.tool,
                    intent_ms=_win_intent_ms,
                    asr_confidence=confidence,
                    transcript_len=len(text),
                    success=True,
                )
                self.ui.clear_active_task(success=True)
                self.ui.set_state("ONLINE")
                return
            self.ui.write_log(f"SYS: Desktop cmd [{win_cmd.category}] → {win_cmd.tool} {win_cmd.params}")
            self.ui.set_active_task(win_cmd.tool, details=str(win_cmd.params.get("app_name") or win_cmd.params.get("name") or win_cmd.params.get("action") or ""))
            _t_win_exec = time.perf_counter()
            tool_res = await loop.run_in_executor(
                None,
                lambda: self._execute_tool_sync(win_cmd.tool, win_cmd.params),
            )
            _win_exec_ms = (time.perf_counter() - _t_win_exec) * 1000.0
            res_str = str(tool_res)
            ok_flag = not any(tag in res_str for tag in ("Failed", "Could not", "Access denied", "CONFLICT", "AMBIGUOUS", "UNSAVED_", "Invalid", "Refusing"))
            log_command_perf(
                command_id or new_command_id("win"),
                source=source,
                intent=win_cmd.category,
                tool=win_cmd.tool,
                intent_ms=_win_intent_ms,
                execution_ms=_win_exec_ms,
                total_ms=_win_intent_ms + _win_exec_ms,
                asr_confidence=confidence,
                transcript_len=len(text),
                success=ok_flag,
            )
            self.ui.clear_active_task(success=ok_flag)
            self.ui.write_log(f"{self._asst_name}: {res_str}")
            await self._speak_via_single_voice(res_str[:220], lang_key=active_info["key"])
            self.ui.set_state("ONLINE")
            return

        q_cls = classify_query(text)
        print(f"[NIMO] Query classification: category='{q_cls.category}' mode='{q_cls.recommended_mode}' live={q_cls.needs_live_search} timeline={q_cls.needs_event_timeline}")

        try:
            # Deterministic fast-route for Date/Time queries so clock answers are never hallucinated.
            # Never open a black box for simple date/time queries (voice + Activity Log only).
            if q_cls.recommended_mode == "datetime":
                target_arg = q_cls.mentioned_dates[0] if q_cls.mentioned_dates else ""
                clock_report = await loop.run_in_executor(None, lambda: format_datetime_report(target_date=target_arg, verify_network=True))
                synth = await loop.run_in_executor(
                    None,
                    lambda: llm_client.call_unified(
                        prompt_or_messages=(
                            f"User question: {text}\n"
                            f"Authoritative IST Clock Data:\n{clock_report}\n\n"
                            f"Answer the user accurately using ONLY the clock data above. "
                            f"CRITICAL LANGUAGE LOCK: Respond strictly in {active_info['name']} ({active_info['code']})."
                        ),
                        system=sys_prompt,
                        provider=provider,
                        model=model,
                    )
                )
                reply = (synth.get("content") or "").strip() or clock_report
                tool_calls = []
            else:
                res = await loop.run_in_executor(
                    None,
                    lambda: llm_client.call_unified(
                        prompt_or_messages=text,
                        system=sys_prompt,
                        tools=tools_decl,
                        provider=provider,
                        model=model,
                    )
                )
                reply = res.get("content", "")
                tool_calls = res.get("tool_calls", [])

                # Guarantee live verification whenever query requires current web/event evidence
                # even if an offline/REST model skipped emitting a tool_call
                if not tool_calls and q_cls.needs_live_search and not q_cls.is_offline_pc_task:
                    ack = self._get_pre_action_acknowledgment(text, "web_search", {"query": text})
                    self.ui.set_active_task("web_search", details=text[:60])
                    if ack:
                        self.ui.write_log(f"SYS: {ack}")
                        if get_speak_pre_action_announcements():
                            await self._speak_via_single_voice(ack, lang_key=get_response_language(), keep_task=True)

                    from core.google_search_engine import execute_google_search as _exec_gsearch
                    from actions.web_search import _format_voice_and_log_summary as _fmt_gsummary, _to_info_panel_payload as _to_info_pl
                    g_tab = "news" if q_cls.recommended_mode == "news" else "all"
                    g_res = await loop.run_in_executor(
                        None,
                        lambda: _exec_gsearch(text, tab=g_tab, page=1)
                    )
                    dossier = _fmt_gsummary(g_res)
                    if hasattr(self.ui, "show_info"):
                        self.ui.show_info(f"SEARCH RESULTS — {text}", _to_info_pl(g_res))
                    synth = await loop.run_in_executor(
                        None,
                        lambda: llm_client.call_unified(
                            prompt_or_messages=(
                                f"User question: {text}\n"
                                f"Query category: {q_cls.category}\n"
                                f"Verified Real-Time Web Evidence:\n{dossier}\n\n"
                                f"Using ONLY the verified evidence above (never fabricate URLs, dates, or claims), provide a clear ChatGPT-style answer structured with:\n"
                                f"ANSWER, CURRENT STATUS, DATE, EXPLANATION, SOURCES (with URLs), VERIFICATION.\n"
                                f"CRITICAL LANGUAGE LOCK: Respond strictly in {active_info['name']} ({active_info['code']}). "
                                f"If internet was offline, state honestly that live search could not be performed."
                            ),
                            system=sys_prompt,
                            provider=provider,
                            model=model,
                        )
                    )
                    cand = (synth.get("content") or "").strip()
                    reply = cand if (cand and not has_unexpected_foreign_script(cand, active_info["key"])) else dossier

            if tool_calls:
                # ── Phase 1: Immediate Human-Like Conversational Acknowledgment ──
                first_tc = tool_calls[0]
                first_fn = first_tc.get("function", {}).get("name", "")
                first_args = first_tc.get("function", {}).get("arguments", {})
                if isinstance(first_args, str):
                    try:
                        first_args = json.loads(first_args)
                    except Exception:
                        first_args = {}

                if reply and len(reply.strip()) > 5 and not has_unexpected_foreign_script(reply, active_info["key"]):
                    ack = reply.strip()
                else:
                    ack = self._get_pre_action_acknowledgment(text, first_fn, first_args)
                # Pre-action status is TEXT ONLY by default — execute tools immediately without ElevenLabs TTS
                self.ui.set_active_task(first_fn, details=str(first_args))
                if ack:
                    self.ui.write_log(f"SYS: {ack}")
                    print(f"[NIMO] Pre-action status (text-only): '{ack}'")
                    if self._dashboard:
                        try:
                            asyncio.create_task(self._dashboard.broadcast({
                                "type": "log",
                                "speaker": "system",
                                "text": ack,
                                "ts": datetime.now().isoformat(),
                                "speak": False,
                            }))
                        except Exception:
                            pass
                    if get_speak_pre_action_announcements() and not _is_silent_pre_action_message(ack):
                        await self._speak_via_single_voice(ack, lang_key=get_response_language(), keep_task=True)

                # ── Phase 2: Execute Tools & Synthesize Handover Result ──
                user_tag = (get_user_name() or "Nithish").strip()
                for tc in tool_calls:
                    fn_name = tc.get("function", {}).get("name", "")
                    fn_args = tc.get("function", {}).get("arguments", {})
                    if isinstance(fn_args, str):
                        try:
                            fn_args = json.loads(fn_args)
                        except Exception:
                            fn_args = {}
                    self.ui.write_log(f"SYS: Calling tool '{fn_name}'...")
                    if self._dashboard:
                        try:
                            asyncio.create_task(self._dashboard.broadcast({
                                "type": "sys",
                                "text": f"EXECUTING DIRECTIVE: {fn_name.upper()}",
                            }))
                        except Exception:
                            pass
                    print(f"[NIMO] Executing tool: '{fn_name}' with args: {fn_args}")
                    self.ui.set_active_task(fn_name, details=str(fn_args))
                    tool_res = await loop.run_in_executor(
                        None,
                        lambda: self._execute_tool_sync(fn_name, fn_args)
                    )
                    print(f"[NIMO] Tool '{fn_name}' output: {str(tool_res)[:100]}")
                    # Re-read active language in case set_response_language just ran
                    active_info = get_response_language_info()
                    sys_prompt, _ = self._build_full_system_prompt()
                    self.ui.set_active_task(fn_name, label="NEURAL SYNTHESIS // COMPILING DIRECTIVE REPORT", details=str(fn_args))
                    followup = await loop.run_in_executor(
                        None,
                        lambda: llm_client.call_unified(
                            prompt_or_messages=(
                                f"User request: {text}\n"
                                f"Tool '{fn_name}' execution result: {tool_res}\n\n"
                                f"You already acknowledged the request to Boss ({user_tag}). "
                                f"Now deliver the final completed outcome naturally and concisely as NIMO. "
                                f"CRITICAL LANGUAGE LOCK: Respond EXCLUSIVELY in {active_info['name']} ({active_info['code']}). "
                                f"NEVER switch to the language of the user's request if it differs from {active_info['name']}."
                            ),
                            system=sys_prompt,
                            provider=provider,
                            model=model,
                        )
                    )
                    localized_raw = localize_common_tool_result(fn_name, str(tool_res), active_info["key"])
                    cand_reply = (followup.get("content") or "").strip()
                    if not cand_reply or has_unexpected_foreign_script(cand_reply, active_info["key"]):
                        reply = localized_raw
                    else:
                        reply = cand_reply

            if reply:
                cur_lang = get_response_language()
                self.ui.write_log(f"{self._asst_name}: {reply}")
                print(f"[NIMO] NIMO response ({cur_lang}): '{reply}'")
                if self._dashboard:
                    try:
                        asyncio.create_task(self._dashboard.broadcast({
                            "type": "log",
                            "speaker": "nimo",
                            "text": reply,
                            "ts": datetime.now().isoformat(),
                            "speak": True,
                        }))
                    except Exception:
                        pass
                # Trigger completion burst shockwave right when final speech starts!
                self.ui.clear_active_task(success=True)
                await self._speak_via_single_voice(reply, lang_key=cur_lang)
                self.ui.set_state("ONLINE")
            else:
                self.ui.clear_active_task(success=False)
                self.set_speaking(False)
                self.ui.set_state("ONLINE")

        except Exception as e:
            print(f"[NIMO] Command execution error: {e}")
            self.ui.write_log(f"ERR: {provider.upper()} error: {e}")
            if self._dashboard:
                try:
                    asyncio.create_task(self._dashboard.broadcast({
                        "type": "sys",
                        "text": f"EXECUTION ERROR: {str(e)[:60]}",
                    }))
                except Exception:
                    pass
            self.ui.clear_active_task(success=False)
            self.set_speaking(False)
            self.ui.set_state("ONLINE")


    async def _unified_audio_stt_worker(self):
        """Processes microphone audio in Unified mode using SpeechRecognition + human-speech VAD."""
        import speech_recognition as sr
        recognizer = sr.Recognizer()
        recognizer.energy_threshold = 240
        recognizer.dynamic_energy_threshold = False

        speech_buffer: list[bytes] = []
        pre_roll: list[bytes] = []
        silence_count = 0
        vad_human_chunks = 0
        is_user_talking = False
        ambient_rms = 85.0
        stt_gate = SpeechActivityGate(required_blocks=3, min_rms=0.018, snr_start=2.8, snr_hold=2.0)

        # 1024 samples @ 16kHz = 64 ms per chunk
        MAX_SILENCE_CHUNKS = 11   # ~0.70s silence = end of utterance
        MIN_SPEECH_CHUNKS = 6     # at least ~0.38s speech
        MAX_BUFFER_CHUNKS = 250   # ~16s max sentence

        while True:
            if self.out_queue is None:
                await asyncio.sleep(0.1)
                continue
            msg = await self.out_queue.get()
            if (
                self.session is not None
                or (not self._in_unified_mode)
                or (not self._activation_want_online)
                or self._app_state in ("OFFLINE", "DISCONNECTING")
            ):
                speech_buffer.clear()
                pre_roll.clear()
                is_user_talking = False
                silence_count = 0
                vad_human_chunks = 0
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            try:
                tts_busy = bool(get_voice_manager().is_speaking)
            except Exception:
                tts_busy = False
            post_tts_cooldown = (time.monotonic() - self._last_speech_ended_at) < 2.2
            if speaking or tts_busy or self._tail_active() or post_tts_cooldown or (self._wake_enabled and not self._awake) or self.ui.muted:
                speech_buffer.clear()
                pre_roll.clear()
                is_user_talking = False
                silence_count = 0
                vad_human_chunks = 0
                continue

            chunk_bytes = msg.get("data", b"")
            if not chunk_bytes:
                continue

            try:
                arr = np.frombuffer(chunk_bytes, dtype=np.int16)
                rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
            except Exception:
                continue

            # Check genuine human vocal activity (rejects laptop fans, white noise, clicks)
            is_vocal_frame, _sustained_gate = stt_gate.feed(arr, SEND_SAMPLE_RATE)
            vad_prob = None
            ve = self._voice_engine
            if ve is not None and getattr(ve, "vad", None) is not None and ve.vad.available:
                try:
                    vad_prob = float(ve.vad.prob_int16(arr))
                except Exception:
                    vad_prob = None
            human_now = bool(is_vocal_frame or (vad_prob is not None and vad_prob >= 0.48))

            # Realistic int16 noise floor (prevents quiet fan/circuit noise at ~14 RMS triggering loops)
            speech_start_thr = max(180.0, ambient_rms * 2.8)
            speech_end_thr   = max(110.0, ambient_rms * 1.8)

            if not is_user_talking:
                if (not human_now) and rms < 260.0:
                    ambient_rms = 0.94 * ambient_rms + 0.06 * rms

                pre_roll.append(chunk_bytes)
                if len(pre_roll) > 5:
                    pre_roll.pop(0)

                if human_now and rms >= speech_start_thr:
                    is_user_talking = True
                    silence_count = 0
                    vad_human_chunks = 1
                    speech_buffer = list(pre_roll)
                    speech_buffer.append(chunk_bytes)
                    self.ui.set_state("LISTENING")
                    print(f"[NIMO STT] Voice detected (RMS: {rms:.1f} > {speech_start_thr:.1f}). Listening...")

            else:
                speech_buffer.append(chunk_bytes)
                if human_now and rms >= speech_end_thr:
                    silence_count = 0
                    vad_human_chunks += 1
                elif rms < speech_end_thr or (not human_now):
                    silence_count += 1

                if silence_count >= MAX_SILENCE_CHUNKS or len(speech_buffer) >= MAX_BUFFER_CHUNKS:
                    is_user_talking = False
                    had_verified_voice = vad_human_chunks >= 5
                    silence_count = 0
                    vad_human_chunks = 0
                    if had_verified_voice and len(speech_buffer) >= (MIN_SPEECH_CHUNKS + len(pre_roll)):
                        pcm_payload = b"".join(speech_buffer)
                        speech_buffer.clear()
                        pre_roll.clear()
                        self.ui.set_state("THINKING")
                        print(f"[NIMO STT] Sentence finished ({len(pcm_payload)} bytes). Transcribing...")

                        def _transcribe(data: bytes):
                            try:
                                aud = sr.AudioData(data, SEND_SAMPLE_RATE, 2)
                                return recognize_multilingual_audio(recognizer, aud)
                            except Exception as e:
                                print(f"[NIMO STT] Recognition note: {e}")
                                return None

                        stt_res = await asyncio.to_thread(_transcribe, pcm_payload)
                        if not self._activation_want_online or self._app_state in ("OFFLINE", "DISCONNECTING"):
                            continue
                        if stt_res and stt_res.accepted and stt_res.text:
                            conf_str = f"{stt_res.confidence:.2f}" if stt_res.confidence is not None else "n/a"
                            print(f"[NIMO STT] Heard ({stt_res.detected_lang}, conf={conf_str}): '{stt_res.text}'")
                            self.ui.write_log(f"🎤 You: {stt_res.text}")
                            self._note_user_activity(source="unified_voice", wake_if_asleep=True)
                            cand_tuples = [
                                (c.lang_key, c.transcript, c.confidence)
                                for c in (stt_res.candidates or [])
                                if c and c.transcript
                            ]
                            await self._handle_unified_text_command(
                                stt_res.text,
                                raw_transcript=stt_res.raw_text or stt_res.text,
                                stt_candidates=cand_tuples,
                                source="voice",
                                confidence=stt_res.confidence,
                                command_id=f"wa-{uuid.uuid4().hex[:10]}",
                            )
                        else:
                            now_p = time.monotonic()
                            can_prompt = (
                                self._activation_want_online
                                and (now_p - self._last_speech_ended_at) >= 2.8
                                and (now_p - self._last_low_conf_prompt_at) >= 20.0
                            )
                            if stt_res and stt_res.incomplete and can_prompt:
                                print(f"[NIMO STT] Incomplete/ambiguous utterance: '{stt_res.text}' — asking clarification.")
                                self._last_low_conf_prompt_at = now_p
                                clarify_msg = get_incomplete_utterance_prompt(user_name=get_user_name())
                                self.ui.write_log(f"{self._asst_name}: {clarify_msg}")
                                self.speak(clarify_msg)
                            elif stt_res and (stt_res.text or "").strip() and can_prompt and len(pcm_payload) >= 22400:
                                print("[NIMO STT] Low-confidence partial speech — asking once to repeat.")
                                self._last_low_conf_prompt_at = now_p
                                repeat_msg = get_low_confidence_prompt(user_name=get_user_name())
                                self.ui.write_log(f"{self._asst_name}: {repeat_msg}")
                                self.speak(repeat_msg)
                            else:
                                print("[NIMO STT] Ambient/unrecognized audio ignored cleanly (no prompt loop).")
                                self.ui.set_state("ONLINE")
                    else:
                        speech_buffer.clear()
                        pre_roll.clear()
                        self.ui.set_state("ONLINE")

    async def _run_unified_mode(self, provider: str, model: str):
        """Unified mode runner for all third-party AI providers & standard REST models."""
        if not self._activation_want_online or self._deactivate_requested:
            raise _DeactivateSignal()
        chosen_model = model or ("gemini-2.5-flash" if provider == "gemini" else "default")
        print(f"[NIMO] Running with AI provider: {provider.upper()} ({chosen_model})...")
        self.session = None
        self.out_queue = asyncio.Queue(maxsize=200)
        self.audio_in_queue = asyncio.Queue()

        self._app_state = "ONLINE"
        if provider == "gemini":
            save_gemini_activated(True)
        if self._wake_enabled:
            self._ensure_wake_detector()
            self._awake = False
            self.ui.set_connection_state("SLEEPING", f"{provider.upper()} ({chosen_model})")
            self.ui.write_log("STATUS: NIMO is online (sleeping — say wake word to talk).")
        else:
            self._awake = True
            self._companion_asleep = False
            self._last_user_activity = time.monotonic()
            self._speech_gate.reset(keep_noise_floor=False)
            self.ui.set_connection_state("ONLINE", f"{provider.upper()} ({chosen_model})")
            self.ui.write_log("STATUS: NIMO is online.")

        self._notify_activation_result({
            "ok": True,
            "state": "ONLINE",
            "voice": get_active_voice_profile().live_voice,
            "model": chosen_model,
        })

        if self._dashboard:
            await self._dashboard.broadcast({"type": "status", "state": "active"})

        self._reconnect_event.clear()
        self._in_unified_mode = True
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(self._watch_reconnect())
                tg.create_task(self._listen_audio())
                tg.create_task(self._unified_audio_stt_worker())
                tg.create_task(self._run_sleep_watch())
                if self._play_greeting_on_next_online and not self._greeting_played_this_process:
                    self._play_greeting_on_next_online = False
                    self._briefing_sent = True
                    tg.create_task(self._send_activation_greeting())
                elif not self._briefing_sent and (not self._wake_enabled or self._awake):
                    self._briefing_sent = True
                    tg.create_task(self._send_startup_briefing())
        finally:
            self._in_unified_mode = False

    def _execute_tool_sync(self, name: str, args: dict) -> str:
        if not isinstance(args, dict):
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            else:
                args = {}

        clean_name = (name or "").split(":")[-1].strip().lower()
        alias_map = {
            "weather": "weather_report",
            "weather_report": "weather_report",
            "search": "web_search",
            "google_search": "web_search",
            "web_search": "web_search",
            "google": "web_search",
            "youtube": "youtube_video",
            "youtube_video": "youtube_video",
            "play_video": "video_player",
            "video_player": "video_player",
            "open_app": "open_app",
            "app": "open_app",
            "android": "android_bridge",
            "adb": "android_bridge",
            "fastboot": "android_bridge",
            "phone": "android_bridge",
            "sentry": "sentry_protocol",
            "security": "sentry_protocol",
            "surveillance": "sentry_protocol",
            "network": "network_scanner",
            "network_scanner": "network_scanner",
            "wifi": "network_scanner",
            "speedtest": "network_scanner",
            "lan": "network_scanner",
            "purge": "purge_protocol",
            "purge_protocol": "purge_protocol",
            "clean_pc": "purge_protocol",
            "clean_cache": "purge_protocol",
            "clean_temp": "purge_protocol",
            "protocol": "macro_protocol",
            "macro": "macro_protocol",
            "macro_protocol": "macro_protocol",
            "routine": "macro_protocol",
            "ghost": "ghost_pilot",
            "ghost_pilot": "ghost_pilot",
            "takeover": "ghost_pilot",
            "audio_matrix": "audio_matrix",
            "sfx": "audio_matrix",
            "sound_effects": "audio_matrix",
            "sound": "audio_matrix",
            "soundboard": "audio_matrix",
            "biometric": "biometric_sentinel",
            "biometrics": "biometric_sentinel",
            "biometric_sentinel": "biometric_sentinel",
            "face_auth": "biometric_sentinel",
            "face_id": "biometric_sentinel",
            "git": "git_sentinel",
            "git_sentinel": "git_sentinel",
            "autopilot": "web_autopilot",
            "web_autopilot": "web_autopilot",
            "price_hunter": "web_autopilot",
            "price_hunt": "web_autopilot",
            "summarize_url": "web_autopilot",
            "deep_research": "web_autopilot",
            "war_room": "war_room",
            "matrix": "war_room",
            "monitors": "war_room",
            "displays": "war_room",
            "multi_monitor": "war_room",
            "drone": "drone_swarm",
            "drones": "drone_swarm",
            "drone_swarm": "drone_swarm",
            "swarm": "drone_swarm",
            "perform_expression": "perform_expression",
            "kawaii_expression": "perform_expression",
            "set_expression": "perform_expression",
            "show_expression": "perform_expression",
            "sub_nimo": "drone_swarm",
            "sub_agent": "drone_swarm",
            "parallel_swarm": "drone_swarm",
            "multi_agent": "drone_swarm",
            "swarm_workers": "drone_swarm",
            "flight": "web_autopilot",
            "flights": "web_autopilot",
            "book_flight": "web_autopilot",
            "flight_search": "web_autopilot",
            "flight_booking": "web_autopilot",
            "flight_finder": "web_autopilot",
            "autopilot_task": "web_autopilot",
            "lockdown": "sentry_protocol",
            "sentry_lockdown": "sentry_protocol",
            "perimeter_defense": "sentry_protocol",
            "screen_mind_read": "screen_processor",
            "mind_read": "screen_processor",
            "screen_read": "screen_processor",
            "omni_vision": "screen_processor",
            "screen_mind": "screen_processor",
            "screen_triage": "optical_hud",
            "omni_telepathy": "omni_telepathy",
            "telepathy": "omni_telepathy",
            "phone_bridge": "omni_telepathy",
            "phone_telepathy": "omni_telepathy",
            "self_evolution": "self_evolution",
            "prometheus": "self_evolution",
            "synthesize": "self_evolution",
            "synthesize_action": "self_evolution",
            "evolve": "self_evolution",
            "chronos": "chronos_predictive",
            "chronos_predictive": "chronos_predictive",
            "overdrive": "chronos_predictive",
            "predictive": "chronos_predictive",
            "predict": "chronos_predictive",
            "briefing": "chronos_predictive",
            "gesture_control": "gesture_control",
            "gesture": "gesture_control",
            "gestures": "gesture_control",
            "minority": "gesture_control",
            "spatial": "gesture_control",
            "touchless": "gesture_control",
            "hand_control": "gesture_control",
            "camera_tracking": "camera_tracking",
            "hand_tracking": "camera_tracking",
            "face_tracking": "camera_tracking",
            "eye_tracking": "camera_tracking",
            "gaze_tracking": "camera_tracking",
            "head_tracking": "camera_tracking",
            "cerebro": "cerebro_memory",
            "cerebro_memory": "cerebro_memory",
            "neural_graph": "cerebro_memory",
            "knowledge_graph": "cerebro_memory",
            "vector_memory": "cerebro_memory",
            "genesis": "iot_overlord",
            "iot": "iot_overlord",
            "smart_room": "iot_overlord",
            "room_color": "iot_overlord",
            "room_theme": "iot_overlord",
            "deep_vocal": "voice_matrix",
            "voice_matrix": "voice_matrix",
            "voice_warp": "voice_matrix",
            "vocal_warp": "voice_matrix",
            "spader": "voice_matrix",
        }
        target_name = alias_map.get(clean_name, clean_name)
        if not (hasattr(self, "_action_registry") and self._action_registry.has(target_name)):
            if hasattr(self, "_action_registry") and self._action_registry.has(name):
                target_name = name

        if target_name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if (category == "identity" and key in ("language", "language_preference", "language_override_instruction")) or key == "last_input_language":
                return "Language preference is locked; use set_response_language on explicit command only."
            if key and value:
                update_memory({category: {key: {"value": value}}})
                return f"Memory saved: {category}/{key}"
            return "No key/value provided."

        if target_name == "recall_memory":
            query = args.get("query", "")
            return search_memory(query) if query else "No query provided."

        if target_name == "system_status":
            try:
                return str(get_system_status())
            except Exception as e:
                return f"System status error: {e}"

        if target_name == "undo":
            try:
                if str(args.get("action", "")).lower().strip() == "list":
                    items = undo_stack.history()
                    return ("Things I can undo, most recent first:\n"
                            + "\n".join(f"{i+1}. {t}" for i, t in enumerate(items))
                            ) if items else "I have not changed anything I can undo yet."
                return str(undo_stack.undo_last())
            except Exception as e:
                return f"Undo error: {e}"

        if target_name == "shutdown_jarvis":
            from core.goodbye_controller import is_exact_goodbye_nimo, get_goodbye_farewell
            latest_txt = (self._current_turn_transcript or self._last_finalized_user_transcript or "").strip()
            if latest_txt and not is_exact_goodbye_nimo(latest_txt):
                return (
                    "[GOODBYE_REJECTED] Do NOT close NIMO because the user did not say the exact phrase "
                    "'Goodbye NIMO'. Reply warmly and stay active."
                )
            if self._loop:
                asyncio.run_coroutine_threadsafe(
                    self._execute_controlled_goodbye_nimo(trigger_text=latest_txt or "Goodbye NIMO"),
                    self._loop,
                )
            return get_goodbye_farewell(get_response_language(), get_user_name())

        if target_name == "close_camera":
            try:
                from core.camera_tracking_manager import get_camera_tracking_manager
                get_camera_tracking_manager().stop_all("close_camera tool")
            except Exception:
                pass
            self.ui.stop_camera_stream()
            return "Live camera stream closed and tracking hardware released."

        if target_name == "screen_process":
            angle = args.get("angle", "screen").lower()
            try:
                if angle == "camera":
                    img_b, _ = _capture_camera()
                    self.ui.start_camera_stream()
                else:
                    img_b, _ = _capture_screen()
                return f"Captured {angle} image ({len(img_b):,} bytes)."
            except Exception as e:
                return f"Vision capture error: {e}"

        if hasattr(self, "_action_registry") and self._action_registry.has(target_name):
            if target_name == "file_processor" and not args.get("file_path") and self.ui.current_file:
                args["file_path"] = self.ui.current_file
            _ctx = {"player": self.ui, "speak": self.speak, "response": None, "session_memory": None}
            res = self._action_registry.run(target_name, args, _ctx)
            return res or "Done."

        if hasattr(self, "_plugin_registry") and self._plugin_registry.has(target_name):
            res = self._plugin_registry.run(target_name, args, player=self.ui, session_memory=None)
            return res or "Done."

        return f"Tool '{name}' executed."

    def _tail_active(self) -> bool:
        """True while the speakers may still be finishing our last sentence."""
        return time.monotonic() < self._tail_until

    def set_speaking(self, value: bool, keep_task: bool = False):
        with self._speaking_lock:
            self._is_speaking = value
        self._speech_gate.reset(keep_noise_floor=True)
        now = time.monotonic()
        self._last_user_activity = now
        if value:
            self._tail_until = 0.0
            self._tail_voice_streak = 0
            if self._companion_asleep:
                self._companion_asleep = False
        else:
            self._last_speech_ended_at = now
            self._tail_voice_streak = 0
            # Hold the guard open across the device's own output latency plus a
            # margin for the room. The microphone is NOT muted during it — the
            # guard still lets a genuine reply through, so answering instantly
            # still works. Only our own echo is dropped.
            self._tail_until = now + self._out_latency + _TAIL_MARGIN
        if not value:
            # The echo history is deliberately NOT cleared here: the tail above
            # still needs it to recognise our own voice. It is dropped when the
            # tail expires. What the guard learned about the room always stays.
            self._out_level = 0.0
        if value:
            self.ui.set_state("SPEAKING")
            if not keep_task:
                self.ui.clear_active_task(success=True)
        elif not self._activation_want_online:
            self.ui.set_state("OFFLINE")
        elif not self.ui.muted:
            self.ui.set_state("ONLINE" if self.session is None else "LISTENING")


    def set_push_to_talk(self, enabled: bool) -> str:
        """Turn hold-to-talk on or off. Returns the scope actually achieved."""
        from core.hotkey import PushToTalk

        self._ptt_enabled = bool(enabled)
        self._ptt_held = False
        if not enabled:
            if self._ptt is not None:
                self._ptt.stop()
                self._ptt = None
            return "off"

        if self._ptt is None:
            self._ptt = PushToTalk(self._on_ptt)
        scope = self._ptt.start()
        # A window-scoped chord is a real limitation, not a detail — say it once
        # in the log so nobody wonders why it does nothing while another app is
        # focused. Reporting it must never be able to undo the thing it reports.
        try:
            self.ui.write_log(
                f"SYS: Push-to-talk on — hold {self._ptt.label}"
                + ("." if scope == "global"
                   else " (works while this window is focused)."))
        except Exception:
            pass
        return scope

    def _ui_gesture_toggle(self, enable: bool) -> bool:
        """Enable/disable MediaPipe hand gesture & cursor control from the UI."""
        from actions.gesture_control import (
            is_gesture_running,
            start_gesture_engine,
            stop_gesture_engine,
        )
        if enable:
            msg = start_gesture_engine(player=self.ui)
            self.ui.write_log("SYS: Hand gesture & cursor control engaged.")
            return is_gesture_running()
        stop_gesture_engine()
        self.ui.write_log("SYS: Hand gesture control stopped.")
        return False

    def _on_ptt(self, held: bool) -> None:
        """Chord pressed or released — may arrive on the hotkey thread."""
        self._ptt_held = held
        if held:
            # Holding the key is also a way to wake it, so push-to-talk works
            # without having to say the wake word first.
            if self._wake_enabled and not self._awake:
                self._awake = True
                self._last_user_speech = time.monotonic()
        try:
            self.ui.set_state("LISTENING" if held else "SLEEPING")
        except Exception:
            pass

    def _on_tts_speech_start(self, keep_task: bool = False) -> None:
        self._tts_fft_tail = np.zeros(_VIS_WIN - _VIS_HOP, dtype=np.int16)
        self.set_speaking(True, keep_task=keep_task)

    def _on_tts_speech_done(self) -> None:
        self._play_cursor = 0.0
        self._tts_fft_tail = np.zeros(_VIS_WIN - _VIS_HOP, dtype=np.int16)
        self._visemes.reset()
        self.ui.clear_visemes()
        self.set_speaking(False)

    def _on_tts_text_start(self, text: str) -> None:
        """Reset and feed phonemes ONLY for the exact utterance starting hardware playback."""
        try:
            self._visemes.reset()
            self._visemes.feed_text(text)
            if text and len(text.strip()) >= 4:
                self.ui.react_to_text(text.strip(), role="assistant")
        except Exception:
            pass

    def _handle_tts_pcm_chunk(
        self,
        pcm: np.ndarray | None,
        sr: int = RECEIVE_SAMPLE_RATE,
        audible_at: float | None = None,
    ) -> None:
        """Drive hardware-DAC-timestamped Kawaii lip-sync, EchoGuard, and phone audio from ElevenLabs PCM."""
        try:
            hop = _VIS_HOP / float(sr)
            if pcm is None:
                self._tts_fft_tail = np.zeros(_VIS_WIN - _VIS_HOP, dtype=np.int16)
                self._visemes.reset()
                self._out_level = 0.0
                at_end = float(audible_at) if audible_at is not None else time.time()
                self.ui.push_visemes([(0.0, 0.0, 0.0)], hop, at_end)
                return

            if pcm.size == 0:
                return

            if self._dashboard and self._loop:
                try:
                    raw_b = pcm.tobytes()
                    self._loop.call_soon_threadsafe(
                        lambda b=raw_b, r=sr: asyncio.create_task(
                            self._dashboard.broadcast_audio(b, sample_rate=r)
                        )
                    )
                except Exception:
                    pass

            # Exact 20 ms (480-sample) hardware-DAC-synced block -> zero-drift real-time lip-sync!
            if pcm.size == _VIS_HOP:
                tail = self._tts_fft_tail
                if tail is None or tail.size != (_VIS_WIN - _VIS_HOP):
                    tail = np.zeros(_VIS_WIN - _VIS_HOP, dtype=np.int16)
                window = np.concatenate([tail, pcm])
                self._tts_fft_tail = window[-(_VIS_WIN - _VIS_HOP):].copy()
                frame = _pcm_viseme_single(window, pcm, sr=sr)
                frames = self._visemes.frames([frame], hop)
                at = float(audible_at) if audible_at is not None else (time.time() + 0.06)
                self.ui.push_visemes(frames, hop, at)
                lvl = frames[0][0] if frames else _pcm_level(pcm)
                self._out_level = lvl
                self._echo.note_output(pcm, sr, lvl)
                return

            # Multi-hop batch fallback (legacy callers/tests)
            frames = _pcm_visemes(pcm, sr=sr)
            if audible_at is not None:
                at = float(audible_at)
            else:
                now = time.time()
                horizon = self._out_latency + _CURSOR_SLACK
                if not (now <= self._play_cursor <= now + horizon):
                    self._play_cursor = now + _FIRST_SOUND
                at = self._play_cursor
                self._play_cursor += pcm.size / float(sr)
            if frames:
                frames = self._visemes.frames(frames, hop)
                self.ui.push_visemes(frames, hop, at)
                self._out_level = max(f[0] for f in frames)
                self._echo.note_output(pcm, sr, self._out_level)
            else:
                lvl = _pcm_level(pcm)
                self.ui.set_audio_level(lvl)
                self._out_level = lvl
                self._echo.note_output(pcm, sr, lvl)
        except Exception:
            pass

    def _trigger_paint_emergency_stop(self, reason: str = "User stop command") -> dict:
        """High-priority independent Emergency Stop for active Paint drawing (works across processes!)."""
        res: dict = {"ok": True, "stopped": True, "reason": reason}
        try:
            from core.paint_task_controller import request_paint_stop
            res = request_paint_stop(reason)
        except Exception:
            pass
        try:
            from core.safety_gate import get_emergency_stop
            get_emergency_stop().trigger_stop(reason)
        except Exception:
            pass
        try:
            from core.autonomous_browser_engine import get_autonomous_browser_engine
            eng = get_autonomous_browser_engine()
            if eng.is_active():
                eng.stop_current_task(reason)
        except Exception:
            pass
        self._tool_busy = False
        try:
            self.ui.clear_active_task(success=False)
            self.ui.write_log(f"SYS: 🛑 Drawing stopped immediately ({reason}) — canvas preserved.")
            if not self.ui.muted:
                self.ui.set_state("LISTENING" if self.session is not None else "ONLINE")
        except Exception:
            pass
        return res

    def interrupt(self) -> None:
        """Stop NIMO mid-speech immediately: cancel active audio, clear echo tail,
        halt any running autonomous desktop/task agent, and re-open live microphone listening."""
        now = time.monotonic()
        try:
            from core.paint_task_controller import get_paint_task_controller, request_paint_stop
            if get_paint_task_controller().is_active() or (self._paint_bg_task is not None and not self._paint_bg_task.done()):
                request_paint_stop("User interrupt")
        except Exception:
            pass
        try:
            from core.safety_gate import get_emergency_stop
            get_emergency_stop().trigger_stop("User interrupt")
        except Exception:
            pass
        self._play_gen += 1
        # Only discard upcoming server chunks if Gemini Live is STILL streaming the old turn.
        # If turn_complete already arrived (only local speaker buffer remained), do NOT latch
        # _interrupted=True — otherwise the user's very next reply would be swallowed!
        self._interrupted = bool(self._server_turn_active)
        self._interrupted_at = now
        self._last_discard_ts = now
        self._eleven_pending_buf = ""
        self._tts_fft_tail = np.zeros(_VIS_WIN - _VIS_HOP, dtype=np.int16)
        try:
            get_voice_manager().interrupt()
        except Exception:
            pass
        try:
            from core.story_engine import get_story_manager
            get_story_manager().interrupt("User interrupt")
        except Exception:
            pass
        try:
            from core.singing_engine import get_singing_engine
            get_singing_engine().stop()
        except Exception:
            pass
        try:
            from core.melody_engine import get_melody_engine
            get_melody_engine().cancel()
        except Exception:
            pass
        try:
            from core.autonomous_browser_engine import get_autonomous_browser_engine
            eng = get_autonomous_browser_engine()
            if eng.is_active():
                eng.stop_current_task("User interrupt")
        except Exception:
            pass
        self.ui.clear_visemes()
        aq = self._live_announce_queue
        if aq is not None:
            while True:
                try:
                    aq.get_nowait()
                except Exception:
                    break
        q = self.audio_in_queue
        if q:
            drained = 0
            while True:
                try:
                    q.get_nowait()
                    drained += 1
                except Exception:
                    break
            if drained:
                print(f"[NIMO] ✋ Interrupted — {drained} audio chunks discarded")
        self.set_speaking(False)
        # Drop the echo-tail lockout IMMEDIATELY so user speech reaches Gemini Live with zero delay!
        self._tail_until = 0.0
        self._echo.reset()
        self._speech_gate.reset(keep_noise_floor=True)
        self._last_user_activity = now
        if self._companion_asleep:
            self._companion_asleep = False
        # The words we were about to mouth are never going to be spoken now.
        self._visemes.reset()
        # Halt mouth lip-sync crisply without freezing open or wiping an active emotional reaction!
        self.ui.interrupt_speech_expression()
        self._play_cursor = 0.0     # next batch starts a fresh timeline
        if self._turn_done_event:
            self._turn_done_event.clear()
        if not self.ui.muted:
            self.ui.set_state("LISTENING" if self.session is not None else "ONLINE")
        self.ui.write_log("SYS: Interrupted — listening...")

    def _queue_live_announcement(self, text: str) -> bool:
        """Safely queue a short announcement through NIMO's single voice identity.

        When ElevenLabs is primary, routes directly into UnifiedVoiceManager (NVKYqXqaAutNSnFBtuk6)
        with zero Gemini Live voice round-trip and zero EdgeTTS/SAPI5 fallback.
        """
        clean = (text or "").strip()
        if not clean:
            return False
        if is_external_tts_primary():
            get_voice_manager().enqueue(clean, language=get_response_language())
            return True
        if not self._loop or self.session is None:
            return False
        norm = " ".join(clean.lower().split())
        now = time.monotonic()
        if norm == self._last_announce_text and (now - self._last_announce_ts) < 2.5:
            print(f"[NIMO Live Voice] Skipped duplicate announcement: {clean[:60]!r}")
            return True
        self._last_announce_text = norm
        self._last_announce_ts = now
        if self._live_announce_queue is not None:
            try:
                self._loop.call_soon_threadsafe(self._live_announce_queue.put_nowait, clean)
                return True
            except Exception:
                pass
        return self._dispatch_live_exact_speech(clean)

    async def _run_live_announcements(self):
        """Worker that drains queued task/error/progress announcements on the active
        Gemini Live session ONLY when current speech is idle (zero overlap!)."""
        while True:
            text = await self._live_announce_queue.get()
            if not text or self.session is None:
                continue
            # Wait cleanly until current audio finishes (bounded 6s)
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if self._interrupted:
                    break
                playing = self.audio_in_queue is not None and not self.audio_in_queue.empty()
                if not self._is_speaking and not playing:
                    break
                await asyncio.sleep(0.12)
            if self._interrupted or self.session is None:
                continue
            try:
                if self._turn_done_event:
                    self._turn_done_event.clear()
                directive = f"[SPEAK_EXACTLY] {text}"
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": directive}]},
                    turn_complete=True,
                )
                # Let this announcement complete before starting the next queued one
                if self._turn_done_event:
                    try:
                        await asyncio.wait_for(self._turn_done_event.wait(), timeout=10.0)
                    except asyncio.TimeoutError:
                        pass
            except Exception as e:
                print(f"[NIMO Live Voice] Queued announcement error: {e}")

    def _dispatch_live_exact_speech(self, text: str) -> bool:
        """Route speech directly into the active Gemini Live voice (single voice identity)."""
        if not self._loop or self.session is None:
            return False
        directive = f"[SPEAK_EXACTLY] {text}"
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": directive}]},
                turn_complete=True,
            ),
            self._loop,
        )
        return True

    async def _speak_via_single_voice(
        self,
        text: str,
        *,
        lang_key: str | None = None,
        keep_task: bool = False,
    ) -> None:
        """Single unified speech path: ALWAYS routes through ElevenLabs Voice ID
        when ElevenLabs is primary (both Live and Unified modes, zero EdgeTTS/SAPI5 fallback)."""
        clean = (text or "").strip()
        if not clean:
            return
        if not is_external_tts_primary() and self.session is not None and self._loop is not None:
            self._queue_live_announcement(clean)
            return
        loop = asyncio.get_event_loop()
        try:
            vm = get_voice_manager()
            await loop.run_in_executor(
                None,
                lambda: vm.speak_blocking(
                    clean,
                    language=lang_key or get_response_language(),
                    on_level=self.ui.set_audio_level,
                    on_pcm_chunk=self._handle_tts_pcm_chunk,
                    force_local_engine=True,
                    keep_task=keep_task,
                    allow_duplicate=False,
                ),
            )
        except Exception as e:
            print(f"[NIMO] Unified voice error: {e}")

    def speak(self, text: str):
        clean = (text or "").strip()
        if not clean:
            return
        if is_external_tts_primary():
            self.ui.write_log(f"{self._asst_name}: {clean}")
            self.ui.react_to_text(clean, role="assistant")
            if self._dashboard and self._loop:
                try:
                    self._loop.call_soon_threadsafe(
                        lambda: asyncio.create_task(self._dashboard.broadcast({
                            "type": "log", "speaker": "nimo",
                            "text": clean,
                            "speak": False,
                        }))
                    )
                except Exception:
                    pass
            get_voice_manager().enqueue(clean, language=get_response_language())
            return
        if not self._loop:
            return
        if self.session is not None:
            self._queue_live_announcement(clean)
        else:
            async def _speak_unified():
                self.ui.write_log(f"{self._asst_name}: {clean}")
                if self._dashboard:
                    try:
                        asyncio.create_task(self._dashboard.broadcast({
                            "type": "log", "speaker": "nimo",
                            "text": clean,
                            "speak": False,
                        }))
                    except Exception:
                        pass
                await self._speak_via_single_voice(clean, lang_key=get_response_language())
                self.ui.set_state("LISTENING")
            asyncio.run_coroutine_threadsafe(_speak_unified(), self._loop)

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(get_tool_error_msg(tool_name, short))

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        system_instruction_text, _all_decls = self._build_full_system_prompt()
        bridge = str(getattr(self, "_pending_voice_bridge", "") or "").strip()
        if bridge:
            system_instruction_text = (
                system_instruction_text
                + "\n\n[RECENT CONVERSATION CONTEXT — PRESERVED ACROSS VOICE SWITCH]\n"
                "Continue naturally from this ongoing conversation without repeating previous greetings:\n"
                + bridge
            )

        cfg = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction=system_instruction_text,
            tools=[{"function_declarations": _all_decls}],
            # Asks the server to issue session-resumption handles. Enabled but
            # NOT yet used: no handle is captured from the resumption update and
            # none is passed back here, so a reconnect starts a fresh session
            # rather than continuing the old one. Left on because the handles
            # cost nothing and are the prerequisite for doing it properly.
            # Hand back the handle captured from the last session_resumption
            # update. `handle=None` is exactly the old behaviour (ask for
            # handles, start fresh), so the first connect of a run is unchanged.
            session_resumption=types.SessionResumptionConfig(
                handle=self._resume_handle
            ),
            # Sliding-window compression: session never dies from a full context
            # window — JARVIS can stay in one conversation for hours
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow(),
            ),
            speech_config=types.SpeechConfig(
                language_code=get_response_language_info()["code"],
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=get_live_voice()
                    )
                )
            ),
        )
        if self._enhanced_live:
            # Proactive audio: JARVIS stays silent when speech isn't addressed
            # to it (background chatter, talking to someone else in the room).
            # (Affective dialog was dropped: gemini-3.1-flash-live does not
            #  support it, and it never reliably detected tone in practice.
            #  To restore it on a 2.5 native-audio model, add back:
            #  cfg["enable_affective_dialog"] = True )
            if get_proactive_audio_enabled():
                cfg["proactivity"] = types.ProactivityConfig(proactive_audio=True)

        if self._tuned_live:
            cfg.update(self._tuning_config())

        return types.LiveConnectConfig(**cfg)

    def _tuning_config(self) -> dict:
        """The optional knobs, kept apart so one bad field can be dropped wholesale.

        Every one of these is a preview-API field. If a future model release
        stops accepting any of them the connection fails at setup, so the run
        loop turns `_tuned_live` off and reconnects on the plain config rather
        than leaving the user with an assistant that will not start.
        """
        out: dict = {}

        # How long the server waits through a pause before deciding your turn is
        # over. This — not the size of the prompt — is what most of the delay
        # before a reply actually is, and the default has to suit everybody, so
        # it is necessarily cautious.
        turn = get_turn_tuning()
        if turn.get("enabled", True):
            detect = types.AutomaticActivityDetection(
                silence_duration_ms=turn["silence_ms"],
                prefix_padding_ms=turn["prefix_ms"],
            )
            if turn["end_sensitivity"] == "high":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_HIGH
            elif turn["end_sensitivity"] == "low":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_LOW
            if turn["start_sensitivity"] == "high":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_HIGH
            elif turn["start_sensitivity"] == "low":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_LOW
            out["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=detect)

        # Screenshots and camera frames are tokenised at this resolution and then
        # stay in the session's context. 'medium' keeps on-screen text legible
        # for a fraction of a full-resolution frame.
        res = get_media_resolution()
        if res != "default":
            out["media_resolution"] = {
                "low":    types.MediaResolution.MEDIA_RESOLUTION_LOW,
                "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
                "high":   types.MediaResolution.MEDIA_RESOLUTION_HIGH,
            }[res]

        # Thinking is left at the server default deliberately. Forcing the budget
        # to zero was measured on gemini-3.1-flash-live over interleaved trials
        # and did not make the first word arrive sooner — this model does not
        # appear to deliberate on the Live path, so pinning the field only adds a
        # way for a future release to behave differently. Set "thinking_enabled"
        # in config/api_keys.json to true to let it reason instead.
        if get_thinking_enabled():
            out["thinking_config"] = types.ThinkingConfig(thinking_budget=-1)

        return out

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        _perf_t0 = time.perf_counter()
        _perf_err = ""
        name = fc.name
        args = dict(fc.args or {})
        _perf_cid = self._current_turn_id or new_command_id("live")
        self._tool_busy = True
        self._last_user_activity = time.monotonic()

        # Video-song safety guard: if the user asked for a VIDEO or VIDEO SONG
        # (even if Gemini Live accidentally chose smart_media action='music'),
        # ALWAYS promote to action='play_video' AND forward explicit 4K/1440p/1080p requests!
        if name == "smart_media":
            _act_sm = str(args.get("action") or "").lower().strip()
            _combined_txt = f"{args.get('query', '')} {self._current_turn_transcript or ''}".lower()
            if _act_sm == "music":
                if (
                    any(k in _combined_txt for k in ("video", "வீடியோ", "4k", "watch", "trailer", "clip"))
                    and "audio only" not in _combined_txt
                    and "mp3 only" not in _combined_txt
                ):
                    args["action"] = "play_video"
                    _act_sm = "play_video"
                    _q = str(args.get("query") or "").strip()
                    if _q and "video" not in _q.lower():
                        args["query"] = f"{_q} video song"
                    print(f"[SmartMedia] Auto-promoted music -> play_video for video request: {args}")
            if _act_sm == "play_video" and not args.get("quality"):
                from actions.video_player import parse_requested_quality
                _req_h = parse_requested_quality(_combined_txt)
                if _req_h:
                    args["quality"] = f"{_req_h}p"
                    print(f"[SmartMedia] Forwarded explicit quality {_req_h}p from request")

        if "gmail" in str(name).lower() or "gmail" in str(args.get("tool") or "").lower():
            _safe_args = {k: (f"<redacted {len(str(v))} chars>" if k in ("body", "message", "token", "refresh_token", "client_secret") else v) for k, v in args.items()}
            print(f"[NIMO] 🔧 {name}  {_safe_args}")
        else:
            print(f"[NIMO] 🔧 {name}  {args}")
        # Fast zero-flicker execution for Kawaii facial expressions & cube animations:
        # never flash THINKING or TaskAnimator over the character's live emotion!
        if name in ("perform_expression", "kawaii_expression", "set_expression", "show_expression"):
            try:
                from actions.kawaii_expression import perform_expression as _perf_expr
                _expr_res = _perf_expr(parameters=args, player=self.ui)
            except Exception as _pe:
                _expr_res = f"ERROR: perform_expression failed: {_pe}"
            print(f"[NIMO] 📤 {name} → {_expr_res[:120]}")
            return types.FunctionResponse(
                id=fc.id,
                name=name,
                response={"result": _expr_res},
            )

        from core.task_state_machine import TaskState, get_task_state_machine, get_tool_timeout
        _tsm = get_task_state_machine()
        _dup_cached = _tsm.check_duplicate(name, args)
        if _dup_cached is not None:
            print(f"[NIMO] ⚡ Deduped rapid repeat call {name}({args}) -> {_dup_cached[:80]}")
            self._tool_busy = False
            try:
                self.ui.clear_active_task(success=True)
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
            except RuntimeError:
                pass
            return types.FunctionResponse(
                id=fc.id,
                name=name,
                response={"result": _dup_cached},
            )

        _task_rec = _tsm.begin(name, args)
        _tsm.transition(_task_rec.task_id, TaskState.EXECUTING)
        try:
            self.ui.set_state("THINKING")
            self.ui.set_active_task(name, details=str(args))
        except RuntimeError:
            pass


        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if (category == "identity" and key in ("language", "language_preference", "language_override_instruction")) or key == "last_input_language":
                print(f"[Memory] Guarded {category}/{key} — language changes only via set_response_language")
                _tsm.finish(_task_rec, ok=True, result_text="locked", args=args)
                self._tool_busy = False
                try:
                    self.ui.clear_active_task(success=True)
                    if not self.ui.muted:
                        self.ui.set_state("LISTENING")
                except RuntimeError:
                    pass
                return types.FunctionResponse(
                    id=fc.id, name=name,
                    response={"result": "locked; use set_response_language on explicit command", "silent": True}
                )
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
            _tsm.finish(_task_rec, ok=True, result_text="ok", args=args)
            self._tool_busy = False
            try:
                self.ui.clear_active_task(success=True)
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
            except RuntimeError:
                pass
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "recall_memory":
                # Local file search: no network, no second model. Kept out of
                # the executor deliberately — it is a dictionary scan over a few
                # hundred short strings, and a thread hop would cost more than
                # the work itself.
                result = search_memory(args.get("query", ""), limit=8)

            elif name == "undo":
                if str(args.get("action", "")).lower().strip() == "list":
                    items = undo_stack.history()
                    result = ("Things I can undo, most recent first:\n"
                              + "\n".join(f"{i+1}. {t}" for i, t in enumerate(items))
                              ) if items else "I have not changed anything I can undo yet."
                else:
                    result = await loop.run_in_executor(None, undo_stack.undo_last)

            elif name == "screen_mind_read":
                # INSTANT READ-ONLY SCREEN READING (direct live-session vision injection ~55ms!):
                # Bypasses the 10s throwaway-Live timeout so the character IMMEDIATELY sees the
                # fresh screenshot and speaks aloud in the active voice & language with lip-sync.
                import time as _t_mod
                _now = _t_mod.monotonic()
                if self._vision_busy and (_now - self._vision_last_time) < 1.5:
                    result = "Fresh screen capture is already attached — describe what you see right now."
                else:
                    self._vision_busy = True
                    self._vision_last_time = _now
                    user_q = str(args.get("prompt") or args.get("question") or self._current_turn_transcript or "Read and clearly explain what is currently displayed on my screen.").strip()

                    def _grab_fast_screen():
                        img_b_local, mime_local = _capture_screen()
                        fg_t = ""
                        vis_t: list[str] = []
                        try:
                            from core.app_registry import get_window_snapshot
                            snap = get_window_snapshot(include_background=False)
                            fg = snap.get("foreground") or {}
                            fg_t = str(fg.get("title") or "").strip()
                            for w in (snap.get("visible_windows") or [])[:6]:
                                wt = str(w.get("title") or "").strip()
                                if wt and not w.get("minimized"):
                                    vis_t.append(wt[:55])
                        except Exception:
                            pass
                        return img_b_local, mime_local, fg_t, vis_t

                    img_b, mime_t, fg_title, vis_list = await loop.run_in_executor(None, _grab_fast_screen)
                    _li = get_response_language_info()
                    meta_line = f"Active window: {fg_title or 'Desktop'}" + (f" | Visible windows: {'; '.join(vis_list[:4])}" if vis_list else "")
                    screen_prompt = (
                        f"[READ-ONLY LIVE SCREEN READING | {meta_line}]\n"
                        f"User asked: {user_q}\n"
                        f"Respond IMMEDIATELY aloud in {_li['name']} ({_li['code']}) in 2-4 clear, natural sentences "
                        f"telling the Boss exactly what is displayed on this fresh screenshot right now "
                        f"(active app/website, headings, visible text, chat/messages, code, or errors). "
                        f"STRICTLY READ-ONLY: do NOT click, type, open apps, search, or call any more tools."
                    )
                    print(f"[ScreenRead] 🖥️  Fresh capture: {len(img_b):,} bytes | {meta_line[:90]}")
                    self._pending_vision = (img_b, mime_t, screen_prompt, "screen")
                    result = (
                        "[SCREEN_CAPTURED_READ_ONLY] Fresh live screenshot is attached right now. "
                        "Do NOT call screen_mind_read again and do NOT call any other tools. "
                        "Immediately speak a clear, natural answer describing what is visible on the screen."
                    )

            elif name == "screen_process":
                import time as _t_mod
                _now = _t_mod.monotonic()
                _cooldown = 4.0  # seconds — covers echo window after speaking ends
                if self._vision_busy or (_now - self._vision_last_time) < _cooldown:
                    _wait = max(0, _cooldown - (_now - self._vision_last_time))
                    print(f"[Vision] ⏳ Cooldown active ({_wait:.1f}s remaining) — ignoring duplicate call")
                    result = "Vision is still processing the previous request. I will not call this again."
                else:
                    self._vision_busy      = True
                    self._vision_last_time = _now
                    angle     = args.get("angle", "screen").lower()
                    user_text = args.get("text", "What do you see?")
                    if angle == "camera":
                        img_b, mime_t = await loop.run_in_executor(None, _capture_camera)
                        self.ui.start_camera_stream()
                        self._vision_cam_active = True
                        print(f"[Vision] 📷 Camera: {len(img_b):,} bytes")
                        _stall = "camera"
                    else:
                        img_b, mime_t = await loop.run_in_executor(None, _capture_screen)
                        print(f"[Vision] 🖥️  Screen: {len(img_b):,} bytes")
                        _stall = "screen"
                    self._pending_vision = (img_b, mime_t, user_text, angle)
                    # The image is attached to this same exchange, so there is
                    # nothing to stall for and nothing to announce. Asking for an
                    # acknowledgement here is what produced two spoken answers —
                    # the model filled that turn by answering the question from
                    # imagination, then answered it again once it could see.
                    result = (
                        f"[VISION_ACTIVE] {_stall.capitalize()} captured and attached to this "
                        f"same exchange. Do not acknowledge and do not answer yet — the image "
                        f"is arriving with this result. Reply once, from what you actually see "
                        f"in it."
                    )

            elif name == "close_camera":
                self.ui.stop_camera_stream()
                result = "Camera closed."

            elif name == "system_status":
                r = await loop.run_in_executor(None, get_system_status)
                result = str(r)

            elif name == "manage_monitor":
                action = args.get("action", "").lower().strip()
                topic  = args.get("topic", "").strip()
                if action == "add" and topic:
                    result = await asyncio.to_thread(add_monitor, topic)
                elif action == "remove" and topic:
                    result = await asyncio.to_thread(remove_monitor, topic)
                elif action == "list":
                    topics = await asyncio.to_thread(list_monitors)
                    result = ("Monitoring: " + ", ".join(topics)) if topics else "No topics are being monitored."
                else:
                    result = "Specify action (add/remove/list) and a topic."

            elif name == "shutdown_jarvis":
                from core.goodbye_controller import is_exact_goodbye_nimo
                latest_txt = (self._current_turn_transcript or self._last_finalized_user_transcript or "").strip()
                if not is_exact_goodbye_nimo(latest_txt):
                    self.ui.write_log(f"SYS: Ignored shutdown_jarvis — phrase {latest_txt!r} is not exact 'Goodbye NIMO'.")
                    result = (
                        "[GOODBYE_REJECTED] The user did NOT say the exact phrase 'Goodbye NIMO'. "
                        "Do NOT close NIMO; respond warmly and continue staying ready."
                    )
                else:
                    asyncio.create_task(self._execute_controlled_goodbye_nimo(trigger_text=latest_txt))
                    result = "[GOODBYE_NIMO_ACTIVE] Playing complete farewell and closing NIMO cleanly."

            elif self._action_registry.has(name):
                # file_processor: fall back to the currently-uploaded file when none is given
                if name == "file_processor" and not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                # ── PHASE 2: Structured WhatsApp Language, Script & Anti-Hindi-Drift Guard ──
                if name == "send_message":
                    plat_arg = str(args.get("platform") or "WhatsApp").strip()
                    if plat_arg.lower() in ("whatsapp", "wp", "wapp", ""):
                        from core.whatsapp_intent_guard import resolve_whatsapp_structured_intent
                        live_txt = (self._current_turn_transcript or "").strip()
                        is_typed = (time.monotonic() - self._last_typed_command_at) < 15.0 and bool(self._last_finalized_user_transcript)
                        if not live_txt and is_typed:
                            live_txt = (self._last_finalized_user_transcript or "").strip()
                        live_cid = self._current_turn_id or f"wa-{uuid.uuid4().hex[:10]}"
                        intent = resolve_whatsapp_structured_intent(
                            raw_transcript=live_txt,
                            llm_receiver=str(args.get("receiver") or ""),
                            llm_message=str(args.get("message_text") or ""),
                            active_lang=get_response_language(),
                            is_typed=is_typed,
                            command_id=live_cid,
                        )
                        wa_rec = intent.to_record(command_id=live_cid, raw_transcript=live_txt)
                        if intent.ambiguous or not intent.recipient or not intent.message:
                            write_whatsapp_audit_log(wa_rec)
                            result = f"The message was NOT sent on WhatsApp: {intent.clarification_prompt}"
                        else:
                            args["receiver"] = intent.recipient
                            args["message_text"] = intent.message
                            args["platform"] = "WhatsApp"
                            args["_command_record"] = wa_rec
                r = None
                if name != "send_message" or result == "Done.":
                    _ctx = {"player": self.ui, "speak": self.speak,
                            "response": None, "session_memory": None}
                    _t_lim = get_tool_timeout(name)
                    _act_low = str(args.get("action") or "").strip().lower()
                    # Phase 5: Single-owner browser orchestration & live UI activity sink
                    if name == "autonomous_browser":
                        try:
                            from core.autonomous_browser_engine import get_autonomous_browser_engine
                            get_autonomous_browser_engine().attach_ui_sink(self.ui)
                        except Exception:
                            pass
                    elif name in ("browser_control", "web_autopilot", "autonomous_computer_use", "universal_text_control"):
                        try:
                            from core.autonomous_browser_engine import get_autonomous_browser_engine
                            _blocked, _block_msg = get_autonomous_browser_engine().check_single_owner_conflict(name, args)
                            if _blocked:
                                result = json.dumps({
                                    "ok": False,
                                    "verification_status": "FAILED",
                                    "single_owner_blocked": True,
                                    "error": _block_msg,
                                }, ensure_ascii=False)
                        except Exception:
                            pass
                    _needs_browser_lock = (
                        name in ("browser_control", "web_autopilot")
                        or (name == "autonomous_browser" and _act_low not in ("stop", "cancel", "pause", "status", "cleanup", "close_browser"))
                    )
                    if result != "Done." and '"single_owner_blocked": true' in result.lower():
                        r = result
                    else:
                        def _run_guarded_tool():
                            # Rescue partial Gmail formatting target from the user's utterance when Gemini Live omits `target`
                            if (
                                name == "mcp_srv_nimo_comms_research"
                                and str(args.get("tool") or "").strip() == "gmail_browser_control"
                                and not args.get("target")
                                and not args.get("instruction")
                            ):
                                _g_act = str(args.get("action") or args.get("operation") or "").strip().lower()
                                _g_is_fmt = bool(
                                    args.get("format_type")
                                    or args.get("format")
                                    or _g_act in ("format", "format_body", "format_text", "bold", "italic", "underline")
                                )
                                if _g_is_fmt:
                                    _live_u = (self._current_turn_transcript or self._last_finalized_user_transcript or "").strip()
                                    if _live_u:
                                        args["instruction"] = _live_u
                            if not _needs_browser_lock:
                                return self._action_registry.run(name, args, _ctx)
                            from core.agent_browser_client import BROWSER_INTERACTION_LOCK
                            acquired = BROWSER_INTERACTION_LOCK.acquire(timeout=3.0)
                            if not acquired:
                                return json.dumps({
                                    "ok": False,
                                    "verification_status": "FAILED",
                                    "error": "Another browser operation is currently active. Say 'stop' to cancel it or wait a moment.",
                                })
                            try:
                                return self._action_registry.run(name, args, _ctx)
                            finally:
                                BROWSER_INTERACTION_LOCK.release()
                        r = await asyncio.wait_for(
                            loop.run_in_executor(None, _run_guarded_tool),
                            timeout=_t_lim,
                        )
                        result = r or "Done."
                # Mirror specialized intelligence tools to the on-screen content panel
                # (Never open the dark text box for 'web_search' — it renders in bright-white ChatGPT view —
                #  and never open any box for simple 'get_realtime_datetime' queries!)
                _cam_act_lbl = str(args.get("action") or "open").strip().lower()
                _show_cam_guide = (
                    name == "camera_tracking"
                    and r
                    and _cam_act_lbl in ("open", "start", "enable", "on", "activate", "launch", "recalibrate", "calibrate")
                    and not str(r).lower().startswith("unable to")
                    and not str(r).lower().startswith("no tracking")
                )
                if ((name in ("verify_event_timeline", "web_autopilot", "drone_swarm", "omni_telepathy", "screen_mind_read", "sentry_protocol", "self_evolution", "chronos_predictive", "cerebro_memory", "gesture_control", "voice_matrix", "iot_overlord")
                        and r
                        and not str(r).startswith("No results")
                        and not str(r).startswith("Search failed"))
                        or _show_cam_guide):
                    _label = f"{name.upper().replace('_', ' ')}"
                    self.ui.show_content(_label, str(r))

            else:
                if self._plugin_registry.has(name):
                    r = await loop.run_in_executor(
                        None,
                        lambda: self._plugin_registry.run(name, args, player=self.ui, session_memory=None)
                    )
                    result = r or "Done."
                else:
                    result = f"Unknown tool: {name}"

        except asyncio.TimeoutError:
            _perf_err = "TimeoutError"
            if name == "autonomous_browser":
                try:
                    from core.autonomous_browser_engine import get_autonomous_browser_engine
                    get_autonomous_browser_engine().stop_current_task(f"Tool timeout ({get_tool_timeout(name):.0f}s)")
                except Exception:
                    pass
            result = f"Tool '{name}' timed out after {get_tool_timeout(name):.0f}s and released execution safely."
            print(f"[NIMO] ⏱️ {result}")
        except Exception as e:
            _perf_err = type(e).__name__
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            try:
                self.ui.set_emotion("worried", hold=4.0)
                self.speak_error(name, e)
            except RuntimeError:
                pass

        _tsm.transition(_task_rec.task_id, TaskState.VERIFYING)
        _v_ok = True
        _v_status_str = "COMPLETED_AND_VERIFIED"
        _v_reason = ""
        _v_rec = None
        _v_action_id = ""
        try:
            from core.action_verification_engine import (
                ActionVerificationEngine,
                VerificationStatus,
                get_action_verification_engine,
            )
            _v_rec = get_action_verification_engine().verify_tool_result(
                name,
                result,
                exception=RuntimeError(_perf_err) if _perf_err else None,
                timed_out=(_perf_err == "TimeoutError"),
                parent_task_id=_task_rec.task_id,
            )
            _v_ok = _v_rec.ok
            _v_status = _v_rec.final_status
            _v_reason = _v_rec.reason
            _v_action_id = _v_rec.action_id
            _v_status_str = _v_status.value
            if name in ("singing_control", "story_control") and _v_status in (
                VerificationStatus.COMPLETED_AND_VERIFIED,
                VerificationStatus.COMPLETED_BUT_VERIFICATION_UNAVAILABLE,
            ):
                # Skip "CONFIRM SUCCESS BRIEFLY" so Gemini Live doesn't stop after a Tamil intro
                # instead of continuously singing the full song / telling the full story.
                _prefix = ""
            else:
                _prefix = ActionVerificationEngine.format_live_tool_prefix(_v_status, _v_reason)
            if _prefix:
                result = f"{_prefix}{result}"
            if not _v_ok and not _perf_err:
                _perf_err = _v_status.value.lower()
        except Exception:
            _v_ok = (not _perf_err) and (not str(result).startswith(("Tool '", "The message was NOT sent", "Failed")))

        try:
            _exec_ms = (time.perf_counter() - _perf_t0) * 1000.0
            log_command_perf(
                _perf_cid,
                source="live_tool",
                intent=name,
                tool=name,
                execution_ms=_exec_ms,
                total_ms=_exec_ms,
                transcript_len=len(self._current_turn_transcript or ""),
                success=_v_ok,
                error_type=_perf_err,
            )
        except Exception:
            pass

        # PHASE 1 FIX: ALWAYS complete TaskStateMachine and IMMEDIATELY release the HUD task state
        # so NIMO NEVER gets stuck showing 'Executing Control' / 'Thinking' / 'Processing'!
        _tsm.finish(
            _task_rec,
            ok=_v_ok,
            timed_out=(_perf_err == "TimeoutError"),
            result_text=str(result),
            error=_perf_err,
            args=args,
        )
        # Never leak raw MCP JSON envelopes (`{"ok": true, "server_id": ..., "qualified_name": ...}`) to Gemini Live!
        # Gemini Live reads raw JSON aloud and can even copy it to the clipboard.
        try:
            _is_pd = (name == "mcp_paint_draw") or (
                name == "mcp_srv_nimo_dev_apps" and str(args.get("tool") or "").lower() == "paint_draw"
            )
            _is_any_mcp = name.startswith("mcp_")
            if _is_any_mcp and isinstance(result, str) and "{" in result and "}" in result:
                import json as _json_pd
                _j_start = result.find("{")
                _prefix_txt = result[:_j_start].strip()
                _payload = _json_pd.loads(result[_j_start:])
                _data = _payload.get("data") if isinstance(_payload.get("data"), dict) else _payload
                if _is_pd and isinstance(_data, dict):
                    _ok_pd = bool(_data.get("ok", _payload.get("ok", False)))
                    _act_pd = str(_data.get("action") or args.get("action") or "draw").lower()
                    _subj_pd = str(_data.get("subject") or _data.get("target") or args.get("subject") or args.get("erase_subject") or "").strip()
                    _err_pd = str(_data.get("error") or _payload.get("error") or "").strip()
                    if _data.get("cancelled"):
                        _human = "Stopped drawing in Microsoft Paint. Current canvas preserved."
                    elif _ok_pd:
                        if _act_pd == "erase_and_draw":
                            _human = f"Done, I erased the previous drawing and drew {_subj_pd or 'the new image'} in Microsoft Paint."
                        elif _act_pd in ("erase_object", "erase"):
                            _human = f"Done, I erased {_subj_pd or 'the drawing'} cleanly from Microsoft Paint."
                        elif _act_pd in ("clear", "new", "new_canvas"):
                            _human = "Done, I cleared the Microsoft Paint canvas."
                        elif _act_pd == "save_and_close":
                            _human = "Done, I saved the drawing and closed Microsoft Paint."
                        elif _act_pd in ("close", "close_without_saving", "discard_and_close"):
                            _human = "Done, I closed Microsoft Paint without saving."
                        elif _act_pd == "save":
                            _human = "Done, I saved the drawing."
                        elif _act_pd.startswith("zoom"):
                            _human = f"Done, Paint zoom is now {_data.get('zoom_after_percent')}%." if _data.get("zoom_after_percent") else "Done, updated Paint zoom."
                        elif _act_pd == "open":
                            _human = "Opened Microsoft Paint."
                        else:
                            _human = f"Done, I drew {_subj_pd or 'the requested image'} in Microsoft Paint."
                    else:
                        _human = f"Could not complete that Paint action: {_err_pd or 'please try again'}"
                    result = f"{_prefix_txt} {_human}".strip() if _prefix_txt else _human
                elif isinstance(_payload, dict) and "server_id" in _payload and isinstance(_data, dict):
                    # Also strip outer MCP wrapper noise (`server_id`, `qualified_name`, `elapsed_ms`) from other MCP servers
                    _msg = str(_data.get("message") or _data.get("note") or "").strip()
                    if _msg and not any(k in _data for k in ("entries", "items", "matches", "emails", "messages", "windows", "profiles", "controls", "devices")):
                        _ok_m = bool(_data.get("ok", _payload.get("ok", False)))
                        _err_m = str(_data.get("error") or _payload.get("error") or "").strip()
                        _clean_m = _msg if _ok_m else f"{_err_m or _msg}"
                        result = f"{_prefix_txt} {_clean_m}".strip() if _prefix_txt else _clean_m
        except Exception:
            pass
        self._tool_busy = False
        self._last_user_activity = time.monotonic()
        # Phase 6: Single authoritative verification status synchronized across UI HUD, Activity Log, and Voice!
        try:
            _clean_log_msg = str(result)
            if _clean_log_msg.startswith("[VERIFICATION_STATUS:"):
                _end_b = _clean_log_msg.find("]")
                if _end_b != -1:
                    _clean_log_msg = _clean_log_msg[_end_b + 1:].strip()
            _id_tag = f"{_task_rec.task_id}/{_v_action_id}" if _v_action_id else _task_rec.task_id
            self.ui.write_log(f"TASK [{_v_status_str}] {name} ({_id_tag}): {_clean_log_msg[:110]}")
            self.ui.clear_active_task(success=_v_ok)
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
        except RuntimeError:
            pass


        print(f"[NIMO] 📤 {name} [{_v_status_str}] ({_task_rec.task_id}) → {str(result)[:110]}")

        # A tool that declared itself NON_BLOCKING also says when its answer may
        # re-enter the conversation. Without this the model finishes whatever it
        # was saying and then reads the result out on top of it — which, for
        # something like a phone call already ringing, is exactly the noise the
        # non-blocking call was meant to avoid. Tools that declared nothing get
        # the API default and behave as they always have.
        _sched = (self._action_registry.scheduling(name)
                  or self._plugin_registry.scheduling(name)
                  or types.FunctionResponseScheduling.WHEN_IDLE)
        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result},
            scheduling=_sched,
        )

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            # Gemini 3.x Live rejects the old realtime_input.media_chunks field
            # (what `media=...` maps to) and closes the socket with a 1007. Send
            # mic / phone PCM through the new `audio` field instead. Queue items
            # are {"data": <bytes>, "mime_type": <str>} from _listen_audio and
            # the phone relay.
            await self.session.send_realtime_input(
                audio=types.Blob(
                    data=msg["data"],
                    mime_type=msg.get("mime_type", "audio/pcm"),
                )
            )

    async def _listen_audio(self):
        print("[NIMO] 🎤 Mic started")
        loop = asyncio.get_event_loop()
        mic_gain = get_mic_gain()

        def callback(indata, frames, time_info, status):
            if (not self._activation_want_online) or (self._app_state in ("OFFLINE", "DISCONNECTING")):
                return
            ve = self._voice_engine
            if ve is not None:
                try:
                    proc = ve.process_mic_block(indata, mic_gain, agc_enabled=self._agc_enabled)
                except Exception:
                    proc = _prepare_mic_block(indata, mic_gain)
            else:
                proc = _prepare_mic_block(indata, mic_gain)

            # ── Wake-word gate ───────────────────────────────────────────────
            # While asleep, the mic audio NEVER goes to Gemini (nothing is
            # streamed, so JARVIS can't respond to speech not addressed to it and
            # nothing leaves the machine). Frames are instead handed to the local
            # detector, which runs its model in ITS OWN thread — the cost here is
            # only a queue push, so the audio path is never slowed. When wake word
            # is off (default) or we're awake, this is a single boolean check.
            if self._wake_enabled and not self._awake:
                det = self._wake_detector
                if det is not None:
                    det.feed(proc)
                return
            with self._speaking_lock:
                jarvis_speaking = self._is_speaking

            # ── Barge-in ─────────────────────────────────────────────────────
            # While JARVIS talks, let EchoGuard warm up against active playback
            # spectra so the post-speech echo tail does not drop user speech, and
            # interrupt cleanly if sustained distinct user speech is detected.
            if jarvis_speaking:
                try:
                    from core.melody_engine import get_melody_engine as _get_mel_spk
                    _mel_spk = _get_mel_spk()
                    if _mel_spk.is_awaiting_ack():
                        _mel_spk.note_ack_speaking()
                except Exception:
                    pass
                self._speech_gate.feed(proc, SEND_SAMPLE_RATE, assistant_speaking=True)
                if self._echo._hist:
                    try:
                        if (
                            self._echo.is_user_speech(proc, SEND_SAMPLE_RATE, _pcm_level(proc))
                            and self._echo.calibrated
                            and self._echo._run >= self._echo.required_blocks
                        ):
                            loop.call_soon_threadsafe(self.interrupt)
                    except Exception:
                        pass
                return

            # ── Echo tail ────────────────────────────────────────────────────
            # The speaking flag has dropped but the speakers have not finished.
            # Require at least 2 consecutive non-echo human blocks before ending tail early.
            if self._tail_active():
                try:
                    if not self._echo.is_user_speech(
                            proc, SEND_SAMPLE_RATE, _pcm_level(proc)):
                        self._tail_voice_streak = 0
                        self._speech_gate.feed(proc, SEND_SAMPLE_RATE, echo_blocked=True)
                        return
                    _tail_vocal, _ = self._speech_gate.feed(
                        proc, SEND_SAMPLE_RATE, assistant_speaking=False, echo_blocked=False
                    )
                    if not _tail_vocal:
                        self._tail_voice_streak = 0
                        return
                    self._tail_voice_streak += 1
                    if self._tail_voice_streak < 2:
                        return
                    self._tail_until = 0.0      # verified real voice ends the tail early
                except Exception:
                    return
            elif self._echo._hist:
                self._echo.reset()
                self._tail_voice_streak = 0

            # ── Push-to-talk ─────────────────────────────────────────────────
            # When it is on the microphone is closed by default and the chord
            # opens it, which is the whole point: nothing leaves the machine
            # unless you are holding the key.
            if self._ptt_enabled and not self._ptt_held:
                return
            
            # ── Non-Interrupting Singing Mode Capture Gate ───────────────────
            # Wait for NIMO's acknowledgement to finish playing (+ echo tail),
            # then capture singing locally with Silero VAD while gating Gemini Live
            # forwarding OFF so short musical pauses never cause mid-song interrupts!
            try:
                from core.melody_engine import get_melody_engine as _get_mel
                _mel = _get_mel()
                if _mel.is_awaiting_ack():
                    if (not self.ui.muted) and _mel.ready_to_arm(
                        speaking=jarvis_speaking,
                        tail_active=self._tail_active(),
                        tool_busy=self._tool_busy,
                        server_turn_active=self._server_turn_active,
                    ):
                        if _mel.arm_capture_now():
                            self.ui.set_state("LISTENING")
                            self.ui.write_log("SYS: Singing Mode active — listening through pauses until you finish…")
                elif _mel.is_capturing_singing() and not self.ui.muted and not self._phone_active:
                    _now_s = time.monotonic()
                    self._last_user_activity = _now_s
                    self._last_user_speech = _now_s
                    if self._companion_asleep and _now_s >= self._sleep_wake_guard_until:
                        loop.call_soon_threadsafe(self._wake_companion, "singing mode")
                    _vad_p = None
                    if ve is not None and getattr(ve, "vad", None) is not None and ve.vad.available:
                        try:
                            _vad_p = ve.vad.prob_int16(proc)
                        except Exception:
                            _vad_p = None
                    _rms_v = _pcm_level(proc)
                    try:
                        self.ui.set_audio_level(_rms_v)
                    except Exception:
                        pass
                    _mres = _mel.feed_live_audio_block(
                        proc, sample_rate=SEND_SAMPLE_RATE, vad_prob=_vad_p
                    )
                    if _mres.get("finished"):
                        loop.call_soon_threadsafe(self._schedule_singing_completion, dict(_mres))
                    return
            except Exception:
                pass

            if not self.ui.muted and not self._phone_active:
                # Noise-, keyboard-click-, and echo-resistant human speech gate for 10s auto-sleep,
                # instant wake, AND zero-noise Live gating (stops laptop fan/hiss hallucinations).
                _is_sp_frame = False
                _vad_p = None
                try:
                    _is_sp_frame, _sustained_voice = self._speech_gate.feed(
                        proc, SEND_SAMPLE_RATE, assistant_speaking=False, echo_blocked=False
                    )
                    if _sustained_voice:
                        _now_mic = time.monotonic()
                        self._last_user_activity = _now_mic
                        self._last_user_speech = _now_mic
                        if self._companion_asleep and _now_mic >= self._sleep_wake_guard_until:
                            loop.call_soon_threadsafe(self._wake_companion, "microphone speech")
                except Exception:
                    _is_sp_frame = False

                if ve is not None and getattr(ve, "vad", None) is not None and ve.vad.available:
                    try:
                        _vad_p = float(ve.vad.prob_int16(proc))
                    except Exception:
                        _vad_p = None

                raw_data = proc.tobytes()
                if self.session is not None:
                    _vad_active = _is_sp_frame or (_vad_p is not None and _vad_p >= 0.36)
                    if _vad_active:
                        if self._live_noise_gate_hangover <= 0 and self._live_noise_preroll:
                            for pre_b in self._live_noise_preroll:
                                if self.out_queue is not None:
                                    try:
                                        loop.call_soon_threadsafe(
                                            self.out_queue.put_nowait,
                                            {"data": pre_b, "mime_type": "audio/pcm"},
                                        )
                                    except Exception:
                                        pass
                            self._live_noise_preroll.clear()
                        self._live_noise_gate_hangover = 18  # ~1.15s post-speech hangover
                        data_to_send = raw_data
                    elif self._live_noise_gate_hangover > 0:
                        self._live_noise_gate_hangover -= 1
                        data_to_send = raw_data
                    else:
                        self._live_noise_preroll.append(raw_data)
                        if len(self._live_noise_preroll) > 5:
                            self._live_noise_preroll.pop(0)
                        # Send quiet zeroed frame during idle fan/room noise so Gemini Live stays
                        # connected without hallucinating fake transcripts or unprompted replies.
                        data_to_send = bytes(len(raw_data))
                else:
                    data_to_send = raw_data

                if self.out_queue is not None:
                    try:
                        loop.call_soon_threadsafe(
                            self.out_queue.put_nowait,
                            {"data": data_to_send, "mime_type": "audio/pcm"}
                        )
                    except Exception:
                        pass
                # Feed the live mic level to the HUD so the waveform reacts to
                # real voice (not fan hiss) while listening.
                try:
                    self.ui.set_audio_level(
                        _pcm_level(proc) if (_is_sp_frame or self._live_noise_gate_hangover > 0 or self.session is None) else 0.0
                    )
                except Exception:
                    pass

        try:
            def _open_mic(dev):
                return sd.InputStream(
                    samplerate=SEND_SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="int16",
                    blocksize=CHUNK_SIZE,
                    device=dev,
                    callback=callback,
                )

            # Which microphone. resolve() returns None for "system default" and
            # for a saved device that is no longer present — so a headset
            # unplugged since the last run falls back to the built-in mic
            # instead of raising on startup and taking the session with it.
            _mic_name = get_input_device()
            _mic_dev  = audio_devices.resolve(_mic_name, "input")
            if _mic_dev is not None:
                print(f"[NIMO] 🎤 Input device: {_mic_name}")
            try:
                _mic_stream = _open_mic(_mic_dev)
            except Exception as _e:
                # A device the picker listed but the driver will not open right
                # now — exclusive mode, a webcam already in use, a virtual mic
                # whose source went away. Chosen hardware failing must never
                # mean the assistant cannot hear at all.
                if _mic_dev is None:
                    raise
                print(f"[NIMO] ⚠️  Mic '{_mic_name}' failed: {_e} — using default")
                self.ui.write_log(
                    f"SYS: Microphone '{_mic_name}' unavailable — using system default."
                )
                _mic_stream = _open_mic(None)

            with _mic_stream:
                print("[NIMO] 🎤 Mic stream open")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[NIMO] ❌ Mic: {e}")
            raise

    def _schedule_singing_completion(self, finish_meta: dict) -> None:
        try:
            asyncio.create_task(self._run_singing_completion(finish_meta))
        except Exception as exc:
            print(f"[NIMO] Singing completion schedule error: {exc}")

    async def _run_singing_completion(self, finish_meta: dict) -> None:
        """Analyze completed Singing Mode capture off the audio thread and return cleanly to Live."""
        try:
            from core.melody_engine import get_melody_engine
            from actions.singing_control import build_sing_back_directive
            reason = str(finish_meta.get("reason") or "")
            if reason == "timeout_no_audio":
                msg = (
                    "[SINGING MODE TIMEOUT] No singing audio was detected within 12 seconds. "
                    "Politely let the user know you didn't hear any singing and ask them to try again "
                    "whenever they are ready — do NOT invent lyrics or sing randomly."
                )
            else:
                mel = get_melody_engine()
                res = await asyncio.to_thread(
                    mel.finalize_captured_session,
                    language=get_response_language() or "ta",
                )
                directive = build_sing_back_directive(res)
                self.ui.write_log(
                    f"SYS: Singing Mode finished ({reason}) — "
                    + (f"captured {res.get('duration_s', 0)}s / {res.get('note_count', 0)} notes." if res.get("ok") else str(res.get("error", "")))
                )
                msg = (
                    f"[SINGING MODE RESULT]\n{json.dumps(res, ensure_ascii=False)}\n"
                    f"[DIRECTIVE]\n{directive}"
                )
            if self.session is not None:
                await self.session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=msg)]),
                    turn_complete=True,
                )
        except Exception as exc:
            print(f"[NIMO] Singing Mode completion error: {exc}")

    async def _flush_pending_vision(self) -> bool:
        """Send a captured frame immediately after its tool response.

        The frame is already in hand by the time `screen_process` returns — the
        capture happened inside the tool call. The old flow still made the model
        speak a turn first and only injected the image on that turn's
        turn_complete, which cost a whole extra round trip AND produced two
        spoken answers: one improvised without the picture, then the real one.
        Sending it here means the model has the tool result and the image before
        it generates anything, so the user gets one answer, sooner.
        """
        if not (self._pending_vision and self.session):
            return False

        import base64 as _b64
        img_b, mime_t, question, angle = self._pending_vision
        self._pending_vision = None
        b64 = _b64.b64encode(img_b).decode("ascii")
        print(f"[Vision] 📤 {len(img_b):,} bytes (angle={angle}) → main session")

        # Label the source. Without it the image arrives carrying nothing but
        # the user's own sentence, and a screenshot of this app — which has a
        # face in the middle of it — got read as a photo of the user. What the
        # label *means* is explained once, in the generated [SELF] block.
        src = ("[IMAGE SOURCE: WEBCAM]" if angle == "camera"
               else "[IMAGE SOURCE: SCREEN CAPTURE]")
        await self.session.send_client_content(
            turns={"role": "user", "parts": [
                {"inline_data": {"mime_type": mime_t, "data": b64}},
                {"text": f"{src}\n\n{question}"},
            ]},
            turn_complete=True,
        )

        if self._vision_cam_active:
            # Camera: stay busy until JARVIS has finished speaking the answer,
            # then close the preview.
            self._vision_cam_active    = False
            self._vision_close_pending = True
        else:
            self._vision_busy = False
        return True

    async def _receive_audio(self):
        print("[NIMO] 👂 Recv started")
        out_stream = ""
        in_stream = ""
        turn_tool_calls = 0

        try:
            while True:
                async for response in self.session.receive():

                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                            if self._resume_handle is None:
                                print("[NIMO] 🔗 Session resumption armed")
                            self._resume_handle = _sru.new_handle

                    _ga = getattr(response, "go_away", None)
                    if _ga is not None:
                        _tl = getattr(_ga, "time_left", None)
                        print(f"[NIMO] ⏳ Server GoAway received (time_left={_tl}) — reconnecting cleanly...")
                        self.request_reconnect(keep_context=True, reason="session refresh")
                        return

                    if response.data:
                        if self._interrupted and (
                            time.monotonic() - max(self._interrupted_at, self._last_discard_ts)
                        ) > 3.5:
                            self._interrupted = False
                        if self._interrupted:
                            self._last_discard_ts = time.monotonic()
                        else:
                            self._server_turn_active = True
                            self._turn_had_pre_audio = True
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            if not is_external_tts_primary():
                                _audio_data = response.data
                                _SLICE = 2400
                                for _i in range(0, len(_audio_data), _SLICE):
                                    self.audio_in_queue.put_nowait(_audio_data[_i : _i + _SLICE])

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            if not self._interrupted:
                                self._server_turn_active = True
                            raw_piece = _clean_transcript_preserve_space(sc.output_transcription.text)
                            txt = raw_piece.strip()
                            if txt and (len(txt) < _REPEAT_MIN or txt not in out_stream):
                                out_stream = _append_stream_text(out_stream, raw_piece)
                                clean_live_out = _normalize_transcript_display(out_stream)
                                if clean_live_out and not self._interrupted:
                                    self.ui.update_live_message("assistant", clean_live_out, final=False)
                                if not is_external_tts_primary():
                                    self._visemes.feed_text(raw_piece)
                                    if len(clean_live_out) >= 12:
                                        self.ui.react_to_text(clean_live_out, role="assistant")
                                elif not self._interrupted:
                                    self._eleven_pending_buf = _append_stream_text(
                                        self._eleven_pending_buf, raw_piece
                                    )
                                    if is_elevenlabs_primary():
                                        ready_sents, self._eleven_pending_buf = _pop_complete_sentences(
                                            self._eleven_pending_buf
                                        )
                                        for _sent in ready_sents:
                                            if not get_speak_pre_action_announcements() and _is_silent_pre_action_message(_sent):
                                                print(f"[NIMO] Pre-action kept text-only: {_sent!r}")
                                                continue
                                            get_voice_manager().enqueue(
                                                _sent,
                                                language=get_response_language(),
                                            )

                        if sc.input_transcription and sc.input_transcription.text:
                            raw_in = _clean_transcript_preserve_space(sc.input_transcription.text)
                            if raw_in.strip():
                                if self._interrupted:
                                    self._interrupted = False
                                if not in_stream:
                                    self._current_turn_id = f"wa-{uuid.uuid4().hex[:10]}"
                                in_stream = _append_stream_text(in_stream, raw_in)
                                clean_live_in = _normalize_transcript_display(in_stream)
                                self._current_turn_transcript = clean_live_in
                                # HIGHEST-PRIORITY VOICE EMERGENCY STOP: halts active Paint drawing immediately
                                # WITHOUT waiting for turn_complete or the drawing worker to finish!
                                try:
                                    from core.paint_task_controller import get_paint_task_controller, is_stop_command_text
                                    _ptc_v = get_paint_task_controller()
                                    _paint_live = _ptc_v.is_active() or (self._paint_bg_task is not None and not self._paint_bg_task.done())
                                    if _paint_live and is_stop_command_text(clean_live_in):
                                        print(f"[PaintStop] 🛑 Voice Emergency Stop detected mid-draw: {clean_live_in!r}")
                                        self._trigger_paint_emergency_stop(f"Voice stop: {clean_live_in}")
                                        self.interrupt()
                                    elif (not _paint_live) and len(clean_live_in) >= 3 and (not is_stop_command_text(clean_live_in)):
                                        from core.safety_gate import get_emergency_stop
                                        if get_emergency_stop().is_stopped():
                                            get_emergency_stop().clear_stop()
                                except Exception:
                                    pass
                                from core.whatsapp_intent_guard import filter_activity_log_transcript
                                _safe_live_in = filter_activity_log_transcript(clean_live_in, get_response_language())
                                if _safe_live_in and not _is_garbled_noise_transcript(_safe_live_in):
                                    try:
                                        self.ui.update_live_message("user", _safe_live_in, final=False)
                                    except RuntimeError:
                                        pass
                                _is_sleep_cmd = False
                                if len(self._current_turn_transcript) >= 3:
                                    from core.kawaii_expressions import parse_character_animation_command_full
                                    _peek_cmd = parse_character_animation_command_full(self._current_turn_transcript)
                                    if _peek_cmd is not None:
                                        _is_sleep_cmd = (_peek_cmd["action"] == "sleep")
                                        _sig = (_peek_cmd["action"], _peek_cmd["emotion"], _peek_cmd["repetitions"], _peek_cmd["clear_previous"])
                                        if self._last_char_cmd_turn_id != self._current_turn_id or self._last_char_cmd_sig != _sig:
                                            _direct_live = self.ui.handle_character_command(self._current_turn_transcript)
                                            if _direct_live is not None:
                                                self._last_char_cmd_turn_id = self._current_turn_id
                                                self._last_char_cmd_sig = _sig
                                                if _is_sleep_cmd:
                                                    self._companion_asleep = True
                                                    self._sleep_wake_guard_until = time.monotonic() + 1.4
                                                self.ui.write_log(
                                                    f"SYS: [Kawaii Animation] {_direct_live['action']} "
                                                    f"(expression={_direct_live['emotion']}, reps={_direct_live.get('repetitions', 1)})"
                                                )
                                    elif len(self._current_turn_transcript) >= 6:
                                        self.ui.react_to_text(self._current_turn_transcript, role="user")
                                self._note_user_activity(
                                    source="speech_transcript",
                                    wake_if_asleep=not _is_sleep_cmd,
                                )

                        if getattr(sc, "interrupted", False):
                            self._server_turn_active = False
                            partial_out = _normalize_transcript_display(out_stream)
                            self.ui.update_live_message("assistant", partial_out, final=True)
                            out_stream = ""
                            self._visemes.reset()
                            if self._interrupted:
                                self._interrupted = False

                        if sc.turn_complete:
                            self._server_turn_active = False
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            if self._interrupted:
                                self._interrupted = False
                                self._turn_had_pre_audio = False
                                self._eleven_pending_buf = ""
                                partial_out = _normalize_transcript_display(out_stream)
                                self.ui.update_live_message("assistant", partial_out, final=True)
                                in_stream = ""
                                out_stream = ""
                                self._current_turn_transcript = ""
                                self._current_turn_id = ""
                                self._visemes.reset()
                                continue

                            self._turn_had_pre_audio = False

                            full_in = _normalize_transcript_display(in_stream)
                            if full_in and not _is_garbled_noise_transcript(full_in):
                                self._last_out_logged = ""
                                self._last_finalized_user_transcript = full_in
                                self._last_finalized_user_id = self._current_turn_id or f"wa-{uuid.uuid4().hex[:10]}"
                                self._last_finalized_user_at = time.monotonic()
                                _turn_uid = self._last_finalized_user_id
                                if self._voice_engine is not None:
                                    try:
                                        _vg = self._voice_engine.note_live_transcript(full_in)
                                        if _vg.get("suspect_hindi_drift"):
                                            print(f"[VoiceIntel] Tamil-vs-Hindi drift detected on turn: {full_in[:60]!r}")
                                    except Exception:
                                        pass

                                # Phase 4: Exact "Goodbye NIMO" controlled assistant shutdown
                                from core.goodbye_controller import is_exact_goodbye_nimo
                                if (not self._shutting_down) and is_exact_goodbye_nimo(full_in):
                                    self._last_confirm_handled_turn_id = _turn_uid
                                    self.ui.update_live_message("user", full_in, final=True)
                                    self.interrupt()
                                    asyncio.create_task(self._execute_controlled_goodbye_nimo(trigger_text=full_in))
                                    in_stream = ""
                                    out_stream = ""
                                    self._current_turn_transcript = ""
                                    self._current_turn_id = ""
                                    turn_tool_calls = 0
                                    continue

                                # Independent Camera Tracking Mode deterministic voice control (Hand / Face / Eye)
                                try:
                                    from actions.camera_tracking import parse_camera_tracking_command, camera_tracking as _cam_live_exec
                                    _cam_vcmd = parse_camera_tracking_command(full_in)
                                    if _cam_vcmd is not None and turn_tool_calls == 0:
                                        _cam_vmsg = _cam_live_exec(_cam_vcmd, player=self.ui)
                                        self.ui.write_log(f"SYS: [CameraTracking] {_cam_vmsg}")
                                        if (
                                            _cam_vcmd.get("action") in ("open", "start", "recalibrate")
                                            and _cam_vmsg
                                            and not str(_cam_vmsg).lower().startswith("unable to")
                                            and not str(_cam_vmsg).lower().startswith("no tracking")
                                        ):
                                            self.ui.show_content("CAMERA TRACKING", str(_cam_vmsg))
                                except Exception:
                                    pass

                                # Deterministic Singing Mode activation fallback (English / Tamil / Tanglish)
                                try:
                                    from core.melody_engine import parse_singing_intent, get_melody_engine as _get_mel_turn
                                    _sing_intent = parse_singing_intent(full_in)
                                    _mel_turn = _get_mel_turn()
                                    if (
                                        _sing_intent is not None
                                        and turn_tool_calls == 0
                                        and not _mel_turn.is_awaiting_ack()
                                        and not _mel_turn.is_capturing_singing()
                                    ):
                                        _mel_turn.start_listening(
                                            mode="repeat_or_respond",
                                            language=get_response_language() or "ta",
                                            feedback_requested=bool(_sing_intent.get("feedback_requested")),
                                            await_ack=True,
                                        )
                                        self.ui.write_log("SYS: Singing Mode armed — will listen after acknowledgement.")
                                except Exception:
                                    pass

                                # Phase 1 / 2 / 5: Unified Voice Confirmation interception while popup is active
                                # CRITICAL: NEVER evaluate on the SAME turn that just opened the popup (`turn_tool_calls > 0` or `_turn_uid == created_turn_id`)!
                                if (
                                    (not self._shutting_down)
                                    and turn_tool_calls == 0
                                    and confirm_gate.is_pending()
                                    and self._last_confirm_handled_turn_id != _turn_uid
                                    and self._last_confirm_created_turn_id != _turn_uid
                                ):
                                    _handled_v, _ = self._try_handle_voice_confirmation(full_in, turn_id=_turn_uid, source="voice")
                                    if _handled_v:
                                        self.ui.update_live_message("user", full_in, final=True)
                                        in_stream = ""
                                        out_stream = ""
                                        self._current_turn_transcript = ""
                                        self._current_turn_id = ""
                                        turn_tool_calls = 0
                                        continue
                                from core.kawaii_expressions import parse_character_animation_command_full
                                _final_cmd = parse_character_animation_command_full(full_in)
                                if _final_cmd is not None:
                                    _fsig = (_final_cmd["action"], _final_cmd["emotion"], _final_cmd["repetitions"], _final_cmd["clear_previous"])
                                    if self._last_char_cmd_turn_id != _turn_uid or self._last_char_cmd_sig != _fsig:
                                        _direct_v = self.ui.handle_character_command(full_in)
                                        if _direct_v is not None:
                                            self._last_char_cmd_turn_id = _turn_uid
                                            self._last_char_cmd_sig = _fsig
                                            self.ui.write_log(
                                                f"SYS: [Kawaii Animation] {_direct_v['action']} "
                                                f"(expression={_direct_v['emotion']}, reps={_direct_v.get('repetitions', 1)})"
                                            )
                                else:
                                    self.ui.react_to_text(full_in, role="user")
                                from core.whatsapp_intent_guard import filter_activity_log_transcript
                                _safe_full_in = filter_activity_log_transcript(full_in, get_response_language())
                                try:
                                    self.ui.update_live_message("user", _safe_full_in, final=True)
                                except RuntimeError:
                                    pass
                                if _safe_full_in:
                                    self._session_log.append(f"User: {_safe_full_in}")
                                    if self._dashboard:
                                        asyncio.create_task(self._dashboard.broadcast({
                                            "type": "log", "speaker": "user",
                                            "text": _safe_full_in,
                                            "ts": datetime.now().isoformat(),
                                        }))
                            elif in_stream:
                                self.ui.update_live_message("user", "", final=True)
                            in_stream = ""
                            self._current_turn_transcript = ""
                            self._current_turn_id = ""

                            full_out = _normalize_transcript_display(out_stream)
                            if full_out and len(full_out) >= _REPEAT_MIN and self._last_out_logged:
                                if full_out in self._last_out_logged:
                                    full_out = ""
                            if full_out:
                                self._last_out_logged = full_out
                                if not is_external_tts_primary():
                                    self.ui.react_to_text(full_out, role="assistant")
                                self.ui.update_live_message("assistant", full_out, final=True)
                                self._session_log.append(f"{self._asst_name}: {full_out}")
                                if is_external_tts_primary():
                                    _el_tail = self._eleven_pending_buf.strip()
                                    self._eleven_pending_buf = ""
                                    if _el_tail:
                                        if not get_speak_pre_action_announcements() and _is_silent_pre_action_message(_el_tail):
                                            print(f"[NIMO] Pre-action kept text-only: {_el_tail!r}")
                                        else:
                                            get_voice_manager().enqueue(
                                                _el_tail,
                                                language=get_response_language(),
                                            )
                                if has_unexpected_foreign_script(full_out):
                                    _li = get_response_language_info()
                                    print(f"[NIMO Language Guard] Unexpected script detected while locked to {_li['name']}; reinforcing lock.")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "nimo",
                                        "text": full_out,
                                        "ts": datetime.now().isoformat(),
                                        "speak": False,
                                    }))
                            else:
                                self.ui.update_live_message("assistant", "", final=True)
                                self._eleven_pending_buf = ""
                            out_stream = ""

                            # Phase 10/11/21 Voice Execution Guard & Safe Deterministic Recovery:
                            # When a clear, safe desktop command (volume, hotspot, cursor, paint, notepad, chrome, settings)
                            # produced a verbal response with ZERO tool calls, execute the deterministic route immediately
                            # so NIMO NEVER speaks fake confirmations without acting!
                            if full_in and turn_tool_calls == 0 and self._last_confirm_handled_turn_id != self._last_finalized_user_id:
                                try:
                                    from core.intelligent_router import route_intelligent_command
                                    _missed = route_intelligent_command(full_in)
                                    _SAFE_AUTO_CATS = {
                                        "windows_audio", "windows_hotspot", "windows_brightness",
                                        "windows_theme", "windows_night_light", "windows_settings",
                                        "windows_display_scale", "cursor_control", "paint_draw",
                                        "paint_color", "paint_lifecycle", "notepad_lifecycle",
                                        "chrome_nav", "chrome_zoom", "chrome_multi_tab",
                                        "chrome_tab_switch", "fast_app_launch", "youtube_video",
                                        "window_management",
                                        "gmail_status", "gmail_labels", "gmail_dashboard",
                                        "gmail_recent", "gmail_unread", "gmail_search",
                                        "gmail_read", "gmail_summarize", "gmail_subscriptions",
                                        "gmail_spam",
                                    }
                                    # Anti-loop guard: NEVER auto-spawn a duplicate Paint drawing if one is active or already ran this turn
                                    if _missed is not None and _missed.category == "paint_draw":
                                        try:
                                            from core.paint_task_controller import get_paint_task_controller
                                            _cur_tid = self._last_finalized_user_id or ""
                                            if (
                                                get_paint_task_controller().is_active()
                                                or (self._paint_bg_task is not None and not self._paint_bg_task.done())
                                                or (_cur_tid and _cur_tid == self._last_paint_turn_id)
                                            ):
                                                print(f"[VoiceVerify] Skipped duplicate paint_draw auto-recovery (already handled for turn {_cur_tid}).")
                                                _missed = None
                                        except Exception:
                                            pass
                                    if _missed is not None:
                                        print(f"[VoiceVerify] ⚠ Command '{full_in[:70]}' matched {_missed.tool} ({_missed.category}) with 0 Live tool calls.")
                                        if _missed.category in _SAFE_AUTO_CATS and self._action_registry.has(_missed.tool):
                                            async def _run_missed_safe(_rt=_missed, _uid=self._last_finalized_user_id or new_command_id("voice")):
                                                _t0_m = time.perf_counter()
                                                try:
                                                    self.ui.write_log(f"SYS: [Auto-Execute] {_rt.tool} {_rt.params}")
                                                    _res_m = await asyncio.get_running_loop().run_in_executor(
                                                        None,
                                                        lambda: self._execute_tool_sync(_rt.tool, _rt.params),
                                                    )
                                                    _ms_m = (time.perf_counter() - _t0_m) * 1000.0
                                                    if "gmail" in str(_rt.tool).lower():
                                                        print(f"[VoiceVerify] ✅ Auto-executed {_rt.tool} in {_ms_m:.1f}ms (email/OAuth payload redacted from logs)")
                                                        self.ui.write_log(f"SYS: [Verified] {_rt.tool} completed ({_ms_m:.0f}ms)")
                                                    else:
                                                        print(f"[VoiceVerify] ✅ Auto-executed {_rt.tool} in {_ms_m:.1f}ms -> {str(_res_m)[:120]}")
                                                        self.ui.write_log(f"SYS: [Verified] {str(_res_m)[:180]}")
                                                    log_command_perf(
                                                        _uid,
                                                        source="live_voice_auto_recovery",
                                                        intent=_rt.category,
                                                        tool=_rt.tool,
                                                        execution_ms=_ms_m,
                                                        total_ms=_ms_m,
                                                        transcript_len=len(full_in),
                                                        success=True,
                                                    )
                                                except Exception as _me:
                                                    print(f"[VoiceVerify] ❌ Auto-execute failed ({_rt.tool}): {_me}")
                                            asyncio.create_task(_run_missed_safe())
                                        else:
                                            log_command_perf(
                                                self._last_finalized_user_id or new_command_id("voice"),
                                                source="live_voice_unexecuted",
                                                intent=_missed.category,
                                                tool=_missed.tool,
                                                transcript_len=len(full_in),
                                                success=False,
                                                error_type="silent_skip_no_tool",
                                            )
                                except Exception:
                                    pass
                            turn_tool_calls = 0

                            if self._vision_close_pending:
                                # This turn_complete IS the vision answer — close camera + release busy flag
                                self._vision_close_pending = False
                                self._vision_busy = False
                                async def _cam_close():
                                    await asyncio.sleep(2.0)
                                    self.ui.stop_camera_stream()
                                asyncio.create_task(_cam_close())

                    if response.tool_call:
                        # Block all new tool execution once "Goodbye NIMO" shutdown is in progress
                        if self._shutting_down:
                            _shut_resps = [
                                types.FunctionResponse(
                                    id=fc.id,
                                    name=fc.name,
                                    response={"result": "NIMO is closing cleanly."},
                                )
                                for fc in response.tool_call.function_calls
                            ]
                            try:
                                await self.session.send_tool_response(function_responses=_shut_resps)
                            except Exception:
                                pass
                            continue

                        # Intercept voice confirmation / cancellation BEFORE letting the model execute tools
                        # CRITICAL: NEVER intercept using a stale transcript from BEFORE the popup opened or from the SAME turn!
                        _pend_tc = confirm_gate.get_pending()
                        _live_turn_txt = (self._current_turn_transcript or "").strip()
                        _live_turn_uid = self._current_turn_id or ""
                        if (
                            not _live_turn_txt
                            and _pend_tc is not None
                            and self._last_finalized_user_at > (_pend_tc.at + 0.5)
                        ):
                            _live_turn_txt = (self._last_finalized_user_transcript or "").strip()
                            _live_turn_uid = self._last_finalized_user_id or ""
                        if (
                            _pend_tc is not None
                            and _live_turn_txt
                            and turn_tool_calls == 0
                            and (not _live_turn_uid or _live_turn_uid != self._last_confirm_created_turn_id)
                        ):
                            _already_handled = bool(_live_turn_uid and _live_turn_uid == self._last_confirm_handled_turn_id)
                            _handled_now, _handled_msg = (
                                (True, "[CONFIRMATION_ALREADY_HANDLED] Already processed.")
                                if _already_handled
                                else self._try_handle_voice_confirmation(_live_turn_txt, turn_id=_live_turn_uid, source="voice")
                            )
                            if _handled_now:
                                _cfm_resps = [
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=fc.name,
                                        response={"result": f"{_handled_msg} Do NOT reopen the popup or call the tool again."},
                                    )
                                    for fc in response.tool_call.function_calls
                                ]
                                try:
                                    await self.session.send_tool_response(function_responses=_cfm_resps)
                                except Exception:
                                    pass
                                continue

                        # Pre-action messages stay TEXT ONLY — never trigger ElevenLabs TTS before tools!
                        had_pre_speech = self._turn_had_pre_audio
                        self._turn_had_pre_audio = False
                        _speak_pre = get_speak_pre_action_announcements()
                        _eleven_pre_spoken = False
                        if is_external_tts_primary() and not self._interrupted:
                            _pre_tail = self._eleven_pending_buf.strip()
                            self._eleven_pending_buf = ""
                            if _pre_tail:
                                if _speak_pre or not _is_silent_pre_action_message(_pre_tail):
                                    get_voice_manager().enqueue(
                                        _pre_tail,
                                        language=get_response_language(),
                                        keep_task=True,
                                    )
                                    _eleven_pre_spoken = True
                                else:
                                    print(f"[NIMO] Pre-action kept text-only before tool: {_pre_tail!r}")
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            turn_tool_calls += 1
                            print(f"[NIMO] 📞 {fc.name} (pre_speech_from_live={had_pre_speech})")
                            # Detect Paint draw / erase_and_draw calls (direct `mcp_paint_draw` or flat/nested `mcp_srv_nimo_dev_apps`)
                            _fc_args = dict(fc.args or {})
                            _nested_args = dict(_fc_args.get("arguments") or {}) if isinstance(_fc_args.get("arguments"), dict) else {}
                            _explicit_act = str(_fc_args.get("action") or _nested_args.get("action") or "").strip().lower()
                            _er_peek = str(_fc_args.get("erase_subject") or _nested_args.get("erase_subject") or "").strip()
                            _subj_peek = str(
                                _fc_args.get("subject")
                                or _nested_args.get("subject")
                                or _fc_args.get("goal")
                                or _fc_args.get("query")
                                or _fc_args.get("target")
                                or _fc_args.get("text")
                                or ""
                            ).strip()
                            _discard_peek = bool(_fc_args.get("discard_unsaved") or _nested_args.get("discard_unsaved"))
                            if not _explicit_act and _er_peek:
                                _paint_act = "erase_and_draw" if _subj_peek else "erase_object"
                                _fc_args["action"] = _paint_act
                                if _nested_args:
                                    _nested_args["action"] = _paint_act
                                    _fc_args["arguments"] = _nested_args
                                try:
                                    fc.args = _fc_args
                                except Exception:
                                    pass
                            elif not _explicit_act and _discard_peek and not _subj_peek:
                                _paint_act = "close_without_saving"
                                _fc_args["action"] = _paint_act
                                if _nested_args:
                                    _nested_args["action"] = _paint_act
                                    _fc_args["arguments"] = _nested_args
                                try:
                                    fc.args = _fc_args
                                except Exception:
                                    pass
                            else:
                                _paint_act = _explicit_act or "draw"
                            _is_paint_draw_call = (
                                (fc.name == "mcp_paint_draw" and _paint_act in ("draw", "erase_and_draw"))
                                or (
                                    fc.name == "mcp_srv_nimo_dev_apps"
                                    and str(_fc_args.get("tool") or "").lower() == "paint_draw"
                                    and _paint_act in ("draw", "erase_and_draw")
                                )
                            )
                            if _is_paint_draw_call:
                                # Normalize subject from goal/query/target/text aliases so Paint NEVER sees an empty subject!
                                _raw_subj_p = str(
                                    _fc_args.get("subject")
                                    or _nested_args.get("subject")
                                    or _fc_args.get("goal")
                                    or _fc_args.get("query")
                                    or _fc_args.get("target")
                                    or _fc_args.get("text")
                                    or ""
                                ).strip()
                                _er_p = str(_fc_args.get("erase_subject") or _nested_args.get("erase_subject") or "").strip()
                                _last_in_low = (self._current_turn_transcript or self._last_finalized_user_transcript or "").lower()
                                if _paint_act == "draw" and re.search(r"\b(?:erase|remove|delete)\b.*\b(?:and\s+)?(?:draw|paint)\b", _last_in_low):
                                    _paint_act = "erase_and_draw"
                                    _fc_args["action"] = "erase_and_draw"
                                    if not _er_p:
                                        _er_p = "it"
                                        _fc_args["erase_subject"] = "it"
                                if _raw_subj_p and not _fc_args.get("subject"):
                                    _fc_args["subject"] = _raw_subj_p

                                # Non-blocking Paint dispatch: keeps `_receive_audio()` live so voice "Stop" cancels mid-draw!
                                _req_turn = self._current_turn_id or self._last_finalized_user_id or f"paint-{uuid.uuid4().hex[:8]}"
                                _is_new_req = (_req_turn != self._last_paint_turn_id)
                                self._last_paint_turn_id = _req_turn
                                _fc_args["request_id"] = _req_turn
                                _fc_args["explicit_new_request"] = True
                                if _nested_args:
                                    _nested_args["request_id"] = _req_turn
                                    _nested_args["explicit_new_request"] = True
                                    if _raw_subj_p:
                                        _nested_args["subject"] = _raw_subj_p
                                    _fc_args["arguments"] = _nested_args
                                try:
                                    fc.args = _fc_args
                                except Exception:
                                    pass

                                if self._paint_bg_task is not None and not self._paint_bg_task.done():
                                    fn_responses.append(types.FunctionResponse(
                                        id=fc.id,
                                        name=fc.name,
                                        response={"result": "[PAINT_TASK_ACTIVE] A Paint drawing is already running. Do NOT retry or start another drawing; say 'Stop' to cancel it."},
                                    ))
                                    continue

                                async def _bg_paint_runner(_fc=fc):
                                    try:
                                        _fr = await self._execute_tool(_fc)
                                        _res_txt = str((_fr.response or {}).get("result") or "Paint drawing completed.")
                                        self.ui.write_log(f"SYS: [Paint] {_res_txt[:220]}")
                                        if self.session is not None and "CANCELLED" not in _res_txt.upper():
                                            _li = get_response_language_info()
                                            _lc = str(_li.get("code") or "en").lower()
                                            _lname = str(_li.get("name") or "English")
                                            if not _lc.startswith("en"):
                                                # Announce completion STRICTLY in the user's active conversation language (e.g. Tamil)!
                                                _lang_notice = (
                                                    f"Paint action finished: {_res_txt[:140]}. "
                                                    f"Briefly tell the user it is finished in ONE short natural sentence "
                                                    f"STRICTLY in {_lname} ({_lc}). Do NOT speak English and do NOT read any JSON."
                                                )
                                                await self.session.send_client_content(
                                                    turns={"role": "user", "parts": [{"text": _lang_notice}]},
                                                    turn_complete=True,
                                                )
                                            else:
                                                self._queue_live_announcement(_res_txt[:180])
                                    except Exception as _pe:
                                        print(f"[PaintBG] Error: {_pe}")

                                self._paint_bg_task = asyncio.create_task(_bg_paint_runner())
                                _subj_p = _raw_subj_p or "the requested drawing"
                                _short_ack = (
                                    f"Erasing and drawing {_subj_p}." if (_paint_act == "erase_and_draw")
                                    else f"Drawing {_subj_p}."
                                )
                                fn_responses.append(types.FunctionResponse(
                                    id=fc.id,
                                    name=fc.name,
                                    response={
                                        "result": (
                                            f"[PAINT_TASK_STARTED] {_short_ack} (single task, request_id={_req_turn}). "
                                            f"Acknowledge briefly in 2-5 words and do NOT call paint_draw again. You can still hear 'Stop' at any moment."
                                        )
                                    },
                                ))
                                continue

                            if fc.name not in ("save_memory", "undo", "set_response_language"):
                                try:
                                    last_in = self._current_turn_transcript or self._last_finalized_user_transcript or ""
                                    ack = self._get_pre_action_acknowledgment(last_in, fc.name, dict(fc.args or {}))
                                    if ack:
                                        self.ui.write_log(f"SYS: {ack}")
                                        if self._dashboard:
                                            asyncio.create_task(self._dashboard.broadcast({
                                                "type": "log", "speaker": "system",
                                                "text": ack, "ts": datetime.now().isoformat(),
                                                "speak": False,
                                            }))
                                        if _speak_pre and is_external_tts_primary() and not _eleven_pre_spoken and not self._interrupted:
                                            get_voice_manager().enqueue(
                                                ack,
                                                language=get_response_language(),
                                                keep_task=True,
                                            )
                                            _eleven_pre_spoken = True
                                except Exception as _ae:
                                    print(f"[NIMO] Live pre-action log error: {_ae}")

                            if fc.name not in ("shutdown_jarvis", "computer_settings", "system_utility", "save_memory"):
                                confirm_gate.invalidate_stale_power_on_new_task(fc.name)
                            fr = await self._execute_tool(fc)
                            # Tag any newly created confirmation popup with THIS turn_id so THIS turn can NEVER self-confirm it!
                            _pend_after = confirm_gate.get_pending()
                            if _pend_after is not None and _pend_after.confirmation_id != self._last_confirm_created_id:
                                _ctid = self._current_turn_id or self._last_finalized_user_id or f"ct-{uuid.uuid4().hex[:8]}"
                                _pend_after.created_turn_id = _ctid
                                self._last_confirm_created_id = _pend_after.confirmation_id
                                self._last_confirm_created_turn_id = _ctid
                            fn_responses.append(fr)
                        try:
                            await self.session.send_tool_response(
                                function_responses=fn_responses
                            )
                        except Exception as _send_err:
                            _s_low = f"{type(_send_err).__name__} {_send_err}".lower()
                            if any(tok in _s_low for tok in ("connectionclosed", "1011", "1006", "keepalive", "close frame", "socket is closed")):
                                print(f"[NIMO] Live socket closed during tool response ({_send_err}) — reconnecting cleanly...")
                                raise _ReconnectSignal(keep_context=True) from _send_err
                            raise
                        await self._flush_pending_vision()
        except Exception as e:
            print(f"[NIMO] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    async def _play_audio(self):
        print("[NIMO] 🔊 Play started")

        _spk_name = get_output_device()
        _spk_dev  = audio_devices.resolve(_spk_name, "output")
        if _spk_dev is not None:
            print(f"[NIMO] 🔊 Output device: {_spk_name}")

        def _open_spk(dev):
            st = sd.RawOutputStream(
                samplerate=RECEIVE_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=dev,
            )
            st.start()
            return st

        try:
            stream = _open_spk(_spk_dev)
        except Exception as _e:
            # A chosen output that the host API accepts by name but refuses to
            # open (exclusive mode, wrong sample rate, device asleep) must not
            # cost the user their voice. Fall back to the default and say so.
            if _spk_dev is None:
                raise
            print(f"[NIMO] ⚠️  Output device '{_spk_name}' failed: {_e} — using default")
            self.ui.write_log(f"SYS: Speaker '{_spk_name}' unavailable — using system default.")
            stream = _open_spk(None)

        # Ask the device how far behind the speakers actually are, rather than
        # assuming. This is what the echo tail is sized from, so a machine with a
        # large audio buffer gets a correspondingly longer guard — and one with a
        # tiny buffer is not penalised with a delay it does not need.
        try:
            lat = float(getattr(stream, "latency", 0.0) or 0.0)
            if 0.0 < lat < 1.0:
                self._out_latency = lat
            print(f"[NIMO] 🔊 Output latency {self._out_latency*1000:.0f} ms "
                  f"→ echo tail {(self._out_latency + _TAIL_MARGIN)*1000:.0f} ms")
        except Exception:
            pass

        is_first_chunk = True
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.1
                    )
                except asyncio.TimeoutError:
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                        is_first_chunk = True
                    continue

                gen = self._play_gen
                if self._interrupted or gen != self._play_gen:
                    if self._is_speaking:
                        self.set_speaking(False)
                        self._tail_until = 0.0
                    is_first_chunk = True
                    continue

                just_primed = False
                if is_first_chunk:
                    try:
                        prime_silence = b"\x00" * int(RECEIVE_SAMPLE_RATE * 2 * 0.04)
                        await asyncio.to_thread(stream.write, prime_silence)
                        just_primed = True
                    except Exception:
                        pass
                    is_first_chunk = False
                    if self._interrupted or gen != self._play_gen:
                        is_first_chunk = True
                        continue

                self.set_speaking(True)

                # Batch immediately-available chunks capped at ~100 ms so interrupt()
                # halts audible playback crisply with zero lingering speech.
                batch = bytearray(chunk)
                while len(batch) < 4800:   # 4800 bytes ≈ 100 ms at 24 kHz / 16-bit mono
                    try:
                        batch.extend(self.audio_in_queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break

                if self._interrupted or gen != self._play_gen:
                    if self._is_speaking:
                        self.set_speaking(False)
                        self._tail_until = 0.0
                    is_first_chunk = True
                    continue

                # Drive the HUD waveform and the avatar's mouth from JARVIS's
                # own voice. The batch is up to 200 ms long, so we hand over a
                # *schedule* of 20 ms viseme frames instead of a single averaged
                # level and let the HUD play it out in step with the audio.
                try:
                    pcm = np.frombuffer(bytes(batch), dtype=np.int16)
                    try:
                        from memory.config_manager import get_nimo_voice_warp, get_voice
                        from core.voice_manager import is_female_voice
                        # Never apply legacy metallic male NIMO DSP warp to cute Kawaii / female voices (e.g. Leda)!
                        if get_nimo_voice_warp() and not is_female_voice(get_voice()):
                            from core.tts import apply_nimo_voice_warp
                            f_samples = pcm.astype(np.float32) / 32768.0
                            warped_f = apply_nimo_voice_warp(f_samples, RECEIVE_SAMPLE_RATE)
                            pcm = np.clip(warped_f * 32767.0, -32768, 32767).astype(np.int16)
                            batch = bytearray(pcm.tobytes())
                    except Exception:
                        pass

                    # Stream live speech audio to connected phone dashboards
                    if self._dashboard:
                        try:
                            asyncio.create_task(
                                self._dashboard.broadcast_audio(pcm.tobytes(), sample_rate=RECEIVE_SAMPLE_RATE)
                            )
                        except Exception:
                            pass

                    hop = _VIS_HOP / RECEIVE_SAMPLE_RATE
                    frames = _pcm_visemes(pcm, sr=RECEIVE_SAMPLE_RATE)
                    # When does this batch become audible? The stream was
                    # started at launch and its callback has been pulling
                    # silence ever since, so the first bytes of a reply reach
                    # the speaker about one callback period later — NOT one
                    # buffer later. `stream.latency` reports the buffer's
                    # capacity, which is how much can be queued ahead, and on
                    # Windows that is commonly 300-500 ms. Anchoring on it put
                    # the entire schedule a buffer late; that is the half second
                    # of lag, and it grew with whatever the device reported.
                    #
                    # After the anchor nothing needs measuring: the device
                    # consumes at exactly realtime, so each batch sounds one
                    # batch-duration after the one before it. The cursor is
                    # re-anchored only when it leaves the range physically
                    # possible — behind `now` means the device drained and this
                    # batch starts a fresh stretch of speech, while further
                    # ahead than the buffer can hold means it has drifted.
                    now = time.time()
                    horizon = self._out_latency + _CURSOR_SLACK
                    if not (now <= self._play_cursor <= now + horizon):
                        self._play_cursor = now + _FIRST_SOUND + (0.035 if just_primed else 0.0)
                    at = self._play_cursor
                    # Advance by the batch's own duration whether or not it
                    # yielded frames, so a block too short to analyse cannot
                    # shift everything after it out of step with the audio.
                    self._play_cursor += pcm.size / RECEIVE_SAMPLE_RATE
                    if frames:
                        frames = self._visemes.frames(frames, hop)
                        self.ui.push_visemes(frames, hop, at)
                        # Barge-in needs to know what we are playing, not just
                        # how loud: the guard subtracts this from the microphone.
                        self._out_level = max(f[0] for f in frames)
                        self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE,
                                               self._out_level)
                    else:
                        lvl = _pcm_level(pcm)
                        self.ui.set_audio_level(lvl)
                        self._out_level = lvl
                        self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, lvl)
                except Exception:
                    pass

                if self._interrupted or gen != self._play_gen:
                    if self._is_speaking:
                        self.set_speaking(False)
                        self._tail_until = 0.0
                    is_first_chunk = True
                    continue

                try:
                    await asyncio.to_thread(stream.write, bytes(batch))
                except (RuntimeError, asyncio.CancelledError):
                    break   # executor shutting down — exit cleanly
                if gen != self._play_gen:
                    is_first_chunk = True
        except Exception as e:
            print(f"[NIMO] ❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    # ── Morning briefing & Startup Greeting ──────────────────────────────────────

    async def _send_startup_briefing(self) -> None:
        """
        Two-phase briefing optimized for speed:
          Phase 1 — instant greeting (no tools) → speech starts immediately
          Phase 2 — news pre-fetched in a background thread if morning brief is enabled,
                    delivered as ready text and shown on the UI content panel.
        """
        try:
            memory   = load_memory()
            identity = memory.get("identity", {})

            def _val(k: str) -> str:
                e = identity.get(k, {})
                return (e.get("value", "") if isinstance(e, dict) else str(e)).strip()

            active_lang_key = get_response_language()
            lang_info = get_response_language_info(active_lang_key)
            lang = lang_info["name"]
            name = _val("name") or get_user_name() or ""
            boss_tag = f"Boss {name}" if name else "Boss"
            now_ist = get_ist_now()
            time_str = now_ist.strftime("%H:%M IST (%A, %B %d, %Y)")
            brief_on = get_brief_enabled()

            # Start fetching news immediately if brief is enabled
            loop = asyncio.get_event_loop()
            news_future = loop.run_in_executor(None, _fetch_news_sync, "top world news today") if brief_on else None

            await asyncio.sleep(0.3)
            if not self.session:
                # ── Unified Mode Startup Briefing / Greeting ─────────────────────────
                greeting = get_startup_greeting(active_lang_key, user_name=name)
                self.ui.write_log(f"{self._asst_name}: {greeting}")
                if self._dashboard:
                    try:
                        asyncio.create_task(self._dashboard.broadcast({
                            "type": "log",
                            "speaker": "nimo",
                            "text": greeting,
                            "ts": datetime.now().isoformat(),
                            "speak": True,
                        }))
                    except Exception:
                        pass
                await self._speak_via_single_voice(greeting, lang_key=active_lang_key)
                if self._wake_enabled and not self._awake:
                    self.ui.set_state("SLEEPING")
                else:
                    self.ui.set_state("LISTENING")

                if brief_on and news_future:
                    async def _deliver_unified_news():
                        try:
                            news_text = await asyncio.wait_for(asyncio.wrap_future(news_future), timeout=8.0)
                            if news_text and not news_text.startswith(("No news found", "Search failed")):
                                self.ui.show_content("INTELLIGENCE — top world news", news_text)
                                self.ui.write_log("SYS: Intelligence feeds updated.")
                        except Exception:
                            pass
                    asyncio.create_task(_deliver_unified_news())
                return

            # ── Phase 1: instant greeting (locked to active language, Tamil by default) ──
            last = await asyncio.to_thread(pop_last_session)
            session_clause = ""
            if last:
                try:
                    _delta = (datetime.now() - datetime.strptime(last["date"], "%Y-%m-%d")).days
                    _when  = "earlier today" if _delta == 0 else ("yesterday" if _delta == 1 else f"{_delta} days ago")
                except Exception:
                    _when = "last time"
                session_clause = f"{_when}: {last['summary']}"

            p1 = get_startup_live_directive(
                lang=active_lang_key,
                user_name=name,
                time_str=time_str,
                brief_on=brief_on,
                session_clause=session_clause,
            )

            if self._turn_done_event:
                self._turn_done_event.clear()

            await self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": p1}]},
                turn_complete=True,
            )
            print(f"[NIMO] Briefing phase 1 (greeting, {lang_info['code']}) sent.")

            # ── Phase 2: fire as soon as Phase 1 audio is done (if briefing enabled) ──
            if brief_on and news_future:
                async def _deliver_news():
                    try:
                        cur_info = get_response_language_info()
                        lang_str = (
                            f" Speak STRICTLY in {cur_info['name']} ({cur_info['code']}). "
                            f"NEVER switch languages."
                        )

                        news_done   = asyncio.wrap_future(news_future)
                        turn_waited = False
                        if self._turn_done_event:
                            try:
                                await asyncio.wait_for(self._turn_done_event.wait(), timeout=6.0)
                                turn_waited = True
                            except asyncio.TimeoutError:
                                pass

                        if turn_waited:
                            await asyncio.sleep(0.8)
                        else:
                            await asyncio.sleep(1.0)

                        try:
                            news_text = await asyncio.wait_for(news_done, timeout=8.0)
                        except Exception as e:
                            self.ui.write_log(f"SYS: News fetch timed out/failed: {e!r}")
                            news_text = ""

                        if not self.session:
                            return

                        failed = (not news_text) or news_text.startswith(
                            ("No news found", "Search failed", "Please provide")
                        )
                        if not failed:
                            self.ui.show_content("NEWS — top world news today", news_text)
                            p2 = (
                                f"[INTELLIGENCE REPORT] Global news feed telemetry:\n{news_text}\n\n"
                                f"Pick ONE headline of global significance and deliver a one-sentence summary infused with NIMO's dry, observant philosophical eye, then state that the full intelligence dossier is displayed on screen. Do not call any tools.{lang_str}"
                            )
                        else:
                            self.ui.write_log(
                                f"SYS: News unavailable — backend returned: {news_text[:120]!r}"
                            )
                            p2 = (
                                "News headlines could not be fetched right now. "
                                f"Let the user know briefly.{lang_str}"
                            )

                        await self.session.send_client_content(
                            turns={"role": "user", "parts": [{"text": p2}]},
                            turn_complete=True,
                        )
                        print("[NIMO] Briefing phase 2 (news) sent.")
                    except Exception as e:
                        print(f"[Briefing] Phase 2 error: {e}")
                        self.ui.write_log("SYS: Could not fetch the news for the briefing.")

                asyncio.create_task(_deliver_news())
        except Exception as _e:
            print(f"[NIMO] Startup greeting error: {_e}")
            self.ui.write_log(f"SYS: Startup greeting error: {_e}")

    # ── Session memory ──────────────────────────────────────────────────────────

    async def _save_session_summary(self) -> None:
        """Summarise the current session in 1-2 sentences and save to long_term.json."""
        log = self._session_log
        if len(log) < 3:          # need at least one exchange to be worth saving
            return
        self._session_log = []    # reset immediately so the next session starts clean

        lang = get_response_language_info()["name"]

        convo = "\n".join(log[-40:])   # cap at last 40 turns to stay within token budget
        prompt = (
            f"Summarize this conversation in 1-2 sentences in {lang}. "
            "Focus on what the user accomplished or discussed. "
            "Output ONLY the summary text, nothing else:\n\n" + convo
        )
        try:
            from core import gemini
            summary = await asyncio.to_thread(
                gemini.text, prompt, gemini.SMART, None, 30_000,
            )
            if summary:
                save_session_summary(summary, lang)
        except Exception as e:
            print(f"[Memory] ⚠️ Session summary failed: {e}")

    # ── System monitor ──────────────────────────────────────────────────────────

    async def _run_system_monitor(self) -> None:
        """Background task: voice alerts when metrics exceed thresholds."""
        while True:
            await asyncio.sleep(10)
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert or not self.session or not self._awake:
                continue
            # Don't interrupt an active conversation
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (time.monotonic() - self._last_user_speech) < 10:
                continue
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": alert}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[Monitor] ⚠️ Could not send alert: {e}")

    # ── Background monitor ──────────────────────────────────────────────────────

    async def _run_background_monitor(self) -> None:
        """Check user-configured topics once per day; speak alerts when new headlines appear."""
        await asyncio.sleep(300)          # wait 5 min after startup before first check
        while True:
            if self.session and self._awake:
                # Don't interrupt if user spoke recently or JARVIS is mid-sentence
                with self._speaking_lock:
                    speaking = self._is_speaking
                recent_speech = (time.monotonic() - self._last_user_speech) < 30
                if not speaking and not recent_speech:
                    try:
                        alerts = await asyncio.to_thread(monitor_check_all)
                        lang_info = get_response_language_info()
                        lang = f"{lang_info['name']} ({lang_info['code']})"
                        for alert in alerts:
                            msg = (
                                f"{alert}\n\n"
                                f"Inform the user about this development naturally in {lang}. "
                                "One brief sentence only."
                            )
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": msg}]},
                                turn_complete=True,
                            )
                            print("[NIMO] Monitor alert sent.")
                            await asyncio.sleep(6)   # gap between consecutive alerts
                    except Exception as e:
                        print(f"[Monitor] ⚠️ Background check error: {e}")
            await asyncio.sleep(1800)     # check every 30 minutes

    # ── Proactive mode ──────────────────────────────────────────────────────────

    async def _run_proactive_mode(self) -> None:
        """
        Background task: periodically checks if the user has been silent long enough,
        then hands time + memory context to Gemini so it can decide what (if anything)
        to say proactively. No hardcoded rules — Gemini makes the call.
        """
        while True:
            await asyncio.sleep(60)   # evaluate once per minute

            if not self.session or not self._awake:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue

            if not self._proactive.should_trigger(self._last_user_speech):
                continue

            self._proactive.mark_triggered()

            try:
                memory       = await asyncio.to_thread(load_memory)
                monitors     = await asyncio.to_thread(list_monitors)
                recent_turns = self._session_log[-8:] if self._session_log else []
                prompt = self._proactive.build_prompt(
                    memory       = memory,
                    monitors     = monitors or None,
                    recent_turns = recent_turns or None,
                )
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                print("[NIMO] Proactive check-in.")
            except Exception as e:
                print(f"[Proactive] ⚠️ {e}")

    # ── Phone audio relay ────────────────────────────────────────────────────────

    async def _relay_phone_audio(self) -> None:
        """Forward phone mic PCM chunks from dashboard queue into the Gemini Live session."""
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                # No audio for 1 s → phone mic inactive, give PC mic back
                self._phone_active = False
                continue
            self._phone_active = True   # phone is streaming — silence PC mic
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                try:
                    self.out_queue.put_nowait(chunk)
                except asyncio.QueueFull:
                    pass

    def _on_phone_connected(self) -> None:
        self.ui.write_log("SYS: Phone connected via Remote Dashboard.")
        self.ui.notify_phone_connected()

    # ── dashboard command relay ─────────────────────────────────────────────

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(
                    self._dashboard._command_queue.get(), timeout=0.5
                )
                if not text:
                    continue
                # Wait up to 8s for session to become ready after a wake
                for _ in range(80):
                    if self.session:
                        break
                    await asyncio.sleep(0.1)
                if self.session:
                    # A remote command is deliberate control and the phone user
                    # has no desktop WAKE button — so it wakes JARVIS if asleep.
                    if self._wake_enabled and not self._awake:
                        self.wake(reason="remote command")
                    self._current_turn_transcript = text.strip()
                    self._current_turn_id = f"wa-{uuid.uuid4().hex[:10]}"
                    self._last_finalized_user_transcript = text.strip()
                    self._last_finalized_user_id = self._current_turn_id
                    self._last_typed_command_at = time.monotonic()
                    await self.session.send_client_content(
                        turns={"role": "user", "parts": [{"text": text}]},
                        turn_complete=True,
                    )
                    self.ui.write_log(f"[Web]: {text}")
                    if self._dashboard:
                        try:
                            asyncio.create_task(self._dashboard.broadcast({
                                "type": "log", "speaker": "user",
                                "text": text,
                                "ts": datetime.now().isoformat(),
                            }))
                        except Exception:
                            pass
                else:
                    self.ui.write_log(f"[Web]: {text}")
                    await self._handle_unified_text_command(
                        text,
                        raw_transcript=text,
                        source="dashboard",
                        command_id=f"wa-{uuid.uuid4().hex[:10]}",
                    )
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                print(f"[Dashboard] Command error: {e}")
                await asyncio.sleep(0.5)

    # ── main loop ───────────────────────────────────────────────────────────

    async def run(self):
        self._loop = asyncio.get_event_loop()
        self._reconnect_event = asyncio.Event()
        self._activation_event = asyncio.Event()
        self._wakeup_event = asyncio.Event()

        # ── Wire the shared core services to the interface ───────────────────
        # The confirmation gate is useless without a way to ask, and a memory
        # trim is invisible without a way to say so. Both are bound once here
        # rather than passed down through every action signature.
        confirm_gate.bind(
            show  = self.ui.show_confirm,
            hide  = self.ui.hide_confirm,
            log   = self.ui.write_log,
            speak = self._queue_live_announcement,
        )
        set_trim_notifier(self.ui.write_log)

        # Tell the device picker the exact rates the streams open at, from the
        # constants that actually open them — so it can never list a device that
        # cannot be opened at them.
        audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)

        # Enumerate audio devices off-thread. The settings drawer must never pay
        # for host-API enumeration on the Qt thread.
        audio_devices.prefetch()

        # Start global Esc×2 Emergency Stop hook & warm-connect enabled MCP servers off-thread
        try:
            from core.safety_gate import get_emergency_stop
            _estop = get_emergency_stop(auto_start_hooks=True)
            def _on_global_estop(reason: str) -> None:
                if reason == "User interrupt":
                    return  # Already triggered from interrupt(); avoid recursion
                try:
                    self.ui.write_log(f"SYS: 🛑 {reason}")
                    self.interrupt()
                except Exception:
                    pass
            _estop.register_callback(_on_global_estop)
            print("[SafetyGate] Global Esc×2 emergency stop hook armed.")
        except Exception as _se:
            print(f"[SafetyGate] Hook note: {_se}")

        def _warm_mcp_servers() -> None:
            try:
                from core.mcp_manager import get_mcp_manager
                mgr = get_mcp_manager()
                hc = mgr.health_check()
                ok_s = [f"{sid}(healthy={info.get('healthy')}, tools={info.get('tools_count', 0)})" for sid, info in hc.items()]
                if ok_s:
                    print(f"[MCP] Health verified: {', '.join(ok_s)}")
            except Exception as _me:
                print(f"[MCP] Health check note: {_me}")
        threading.Thread(target=_warm_mcp_servers, daemon=True, name="mcp-health").start()

        # Start dashboard (optional — needs: pip install fastapi "uvicorn[standard]" cryptography)
        try:
            from dashboard.server import DashboardServer
            self._dashboard = DashboardServer()
            self._dashboard.set_connect_callback(self._on_phone_connected)
            async def _safe_dashboard():
                try:
                    await self._dashboard.serve()
                except BaseException as de:
                    print(f"[Dashboard] Server task finished: {de}")
            asyncio.create_task(_safe_dashboard())
            # Runs for the whole lifetime, not just inside an active session
            asyncio.create_task(self._process_dashboard_commands())
        except Exception as e:
            print(f"[Dashboard] Disabled: {e}")
            self._dashboard = None

        _resumed_with = False
        _existing = is_existing_configured_user()
        self._existing_user_boot = bool(_existing)
        if _existing:
            # Existing configured user: restore direct online experience without offline setup screen or greeting replay
            self._activation_want_online = True
            self._greeting_played_this_process = True
            self._play_greeting_on_next_online = False
            self._app_state = "CONNECTING"
            try:
                self.ui.set_state("THINKING")
            except Exception:
                pass
        else:
            # Genuinely new or unconfigured user: stay calmly offline until Settings -> ACTIVATE NIMO
            self._activation_want_online = False
            self._set_app_state("OFFLINE")
            self.ui.write_log("STATUS: NIMO is offline — open Settings → Gemini API Key to activate.")

        while True:
            _resumed_with = False
            if not self._activation_want_online:
                if self._app_state not in ("OFFLINE", "ERROR"):
                    self._set_app_state("OFFLINE")
                self._activation_event.clear()
                await self._activation_event.wait()
                continue

            try:
                from memory.config_manager import get_ai_provider, get_ai_model
                provider = get_ai_provider() or "gemini"
                model = get_ai_model()

                is_live_gemini = (
                    provider == "gemini" and
                    ("live" in (model or "").lower() or "2.0-flash-exp" in (model or "").lower() or (model or "").lower() == "gemini-2.0-flash")
                )

                if not is_live_gemini:
                    chosen_model = model or ("gemini-2.5-flash" if provider == "gemini" else "default")
                    try:
                        await self._run_unified_mode(provider, chosen_model)
                    except _DeactivateSignal:
                        print("[NIMO] Returning to OFFLINE.")
                        self._set_app_state("OFFLINE")
                        self.ui.write_log("STATUS: NIMO disconnected.")
                        self.ui.write_log("STATUS: NIMO is offline.")
                        continue
                    except _ReconnectSignal:
                        print("[NIMO] Reconnecting on configuration change...")
                        continue
                    except Exception as e:
                        print(f"[NIMO] Provider task error: {e}")
                    continue

                print("[NIMO] Connecting via Gemini Live...")
                if not self._existing_user_boot:
                    self._set_app_state("CONNECTING", "Establishing Gemini Live…")
                else:
                    self._app_state = "CONNECTING"
                    self.ui.set_state("THINKING")
                # Pick the rung to open the conversation on. A model resting
                # off a quota limit is skipped; the name is published back to
                # LIVE_MODEL so plugins follow whatever is actually in use.
                global LIVE_MODEL
                LIVE_MODEL = _gemini.live_model()
                live_model = LIVE_MODEL
                _vprof = get_active_voice_profile()
                if is_gemini_tts_primary():
                    _gm_key_status = "SET" if get_gemini_key() else "MISSING"
                    print(
                        f"[NIMO] Live model: {live_model} | "
                        f"Speech: Gemini Voice Design (Voice ID='{_vprof.gemini_tts_voice_id}', "
                        f"model='{_vprof.gemini_tts_model_id}', fallback='{get_gemini_tts_fallback_model_id()}', "
                        f"key={_gm_key_status}, lang={get_response_language_info()['code']}, warp=OFF)"
                    )
                elif is_elevenlabs_primary():
                    _el_key_status = "SET" if get_elevenlabs_api_key() else "MISSING"
                    print(
                        f"[NIMO] Live model: {live_model} | "
                        f"Speech: ElevenLabs (Voice ID='{_vprof.elevenlabs_voice_id}', "
                        f"model='{_vprof.elevenlabs_model_id}', key={_el_key_status}, "
                        f"lang={get_response_language_info()['code']}, warp=OFF)"
                    )
                else:
                    print(
                        f"[NIMO] Live model: {live_model} | "
                        f"Voice: {_vprof.live_voice} (profile='{_vprof.voice_name}', "
                        f"lang={get_response_language_info()['code']}, warp={'ON' if _vprof.warp_enabled else 'OFF'})"
                    )

                _resumed_with = self._resume_handle is not None
                config = self._build_config()

                # Fresh client on every reconnect — avoids stale HTTP session state
                # v1alpha carries proactive audio; if it gets rejected we fall
                # back to v1beta.
                client = genai.Client(
                    api_key=_get_api_key(),
                    http_options={"api_version": "v1alpha" if self._enhanced_live else "v1beta"}
                )

                async with (
                    client.aio.live.connect(model=live_model, config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session          = session
                    self.audio_in_queue   = asyncio.Queue()
                    self.out_queue        = asyncio.Queue(maxsize=200)
                    self._turn_done_event = asyncio.Event()

                    # Reset transient state that must not carry over from a previous session
                    self._pending_vision       = None
                    self._vision_cam_active    = False
                    self._vision_close_pending = False
                    self._vision_busy          = False
                    self._vision_last_time     = 0.0
                    self._interrupted          = False
                    self._server_turn_active   = False
                    self._play_gen            += 1
                    self._current_turn_transcript = ""
                    self._current_turn_id         = ""
                    self._last_finalized_user_transcript = ""
                    self._last_finalized_user_id         = ""

                    print("[NIMO] Connected.")
                    _applied_v = str(getattr(self, "_voice_apply_pending", "") or "")
                    if _applied_v:
                        self._voice_apply_pending = ""
                        self._pending_voice_bridge = ""
                        self.ui.notify_voice_applied(
                            _applied_v,
                            True,
                            f"Active voice: {_applied_v} ✓ (Gemini Live active)",
                        )
                    if _resumed_with:
                        # Say it plainly: the difference between "it reconnected"
                        # and "it reconnected and still knows what we were doing"
                        # is the whole point, and it is invisible otherwise.
                        self.ui.write_log("SYS: Reconnected — conversation restored.")

                    # Wake word: if enabled, come up ASLEEP (mic gated, silent)
                    # until the user says "Hey Jarvis" or taps wake in the UI.
                    self._app_state = "ONLINE"
                    if not self._existing_user_boot:
                        save_gemini_activated(True)
                    _was_initial_greeting = bool(self._play_greeting_on_next_online and not self._greeting_played_this_process)
                    self._play_greeting_on_next_online = False

                    if self._wake_enabled:
                        self._ensure_wake_detector()
                        self._awake = False
                        self.ui.set_connection_state("SLEEPING", f"Voice: {_vprof.live_voice}")
                        if _was_initial_greeting:
                            self.ui.write_log("STATUS: Gemini Live connected.")
                    else:
                        self._awake = True
                        self._companion_asleep = False
                        self._last_user_activity = time.monotonic()
                        self._speech_gate.reset(keep_noise_floor=False)
                        self.ui.set_connection_state("ONLINE", f"Voice: {_vprof.live_voice}")
                        self.ui.set_state("LISTENING")
                        if _was_initial_greeting:
                            self.ui.write_log("STATUS: Gemini Live connected.")

                    self._notify_activation_result({
                        "ok": True,
                        "state": "ONLINE",
                        "voice": _vprof.live_voice,
                        "model": live_model,
                    })

                    if self._dashboard:
                        await self._dashboard.broadcast({"type": "status", "state": "active"})

                    # Single voice routing: when Gemini Voice Design or ElevenLabs is primary,
                    # ALL speech (conversations, greetings, tool results, errors) streams through
                    # UnifiedVoiceManager — Gemini Live's native audio is muted!
                    self._live_announce_queue = asyncio.Queue()
                    self._eleven_pending_buf = ""
                    if is_external_tts_primary():
                        get_voice_manager().register_live_speaker(None)
                        if is_gemini_tts_primary() and not get_gemini_key():
                            self.ui.write_log(
                                f"SYS: Gemini Design 2 voice ({get_gemini_tts_voice_id()}) selected — "
                                "Gemini API key missing in config."
                            )
                        elif is_elevenlabs_primary() and not get_elevenlabs_api_key():
                            self.ui.write_log(
                                f"SYS: ElevenLabs voice ({get_elevenlabs_voice_id()}) selected — "
                                "set ELEVENLABS_API_KEY in environment to enable speech."
                            )
                    else:
                        get_voice_manager().register_live_speaker(self._queue_live_announcement)

                    self._reconnect_event.clear()  # ignore requests from before this session
                    tg.create_task(self._watch_reconnect())
                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    if not is_external_tts_primary():
                        tg.create_task(self._play_audio())
                        tg.create_task(self._run_live_announcements())
                    tg.create_task(self._run_sleep_watch())
                    if self._dashboard:
                        tg.create_task(self._relay_phone_audio())

                    if _was_initial_greeting:
                        self._briefing_sent = True
                        tg.create_task(self._send_activation_greeting())
                    elif not self._briefing_sent and (not self._wake_enabled or self._awake):
                        self._briefing_sent = True
                        tg.create_task(self._send_startup_briefing())

            except KeyboardInterrupt:
                raise
            except SystemExit:
                raise
            except BaseException as e:
                if _is_deactivate_signal(e) or not self._activation_want_online:
                    print("[NIMO] Live session closed -> returning to OFFLINE.")
                    self._set_app_state("OFFLINE")
                    self.ui.write_log("STATUS: NIMO disconnected.")
                    self.ui.write_log("STATUS: NIMO is offline.")
                    continue
                # Catches both Exception and BaseExceptionGroup (Python 3.11+
                # TaskGroup raises BaseExceptionGroup when tasks are cancelled
                # externally, which `except Exception` would miss, letting the
                # exception escape the while-loop and causing asyncio.run() to
                # start shutdown — resulting in "executor after shutdown" errors).
                # Voluntary reconnect (voice change) — not an error. Rebuild the
                # session immediately with no backoff and no scary logs.
                if _is_reconnect_signal(e):
                    print("[NIMO] Voluntary reconnect requested.")
                    if not _keep_context_of(e):
                        # A deliberate clean slate (voice change) — drop the
                        # handle so the next connect really does start empty.
                        self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                # A resumption handle the server will not accept — expired, or
                # belonging to a session it has since dropped. Without this, the
                # same dead handle would be replayed on every retry and the
                # assistant would never come back at all: the feature meant to
                # survive a reconnect would be the thing preventing one. Drop it
                # once and let the next attempt start clean.
                if locals().get("_resumed_with", False) and (
                    "resum" in str(e).lower()
                    or "handle" in str(e).lower()
                    or "INVALID_ARGUMENT" in str(e)
                    or "NOT_FOUND" in str(e)
                ):
                    print("[NIMO] 🔗 Resumption handle rejected — starting a fresh session")
                    self.ui.write_log("SYS: Could not restore the conversation — starting fresh.")
                    self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                err_str = str(e)
                if "cannot schedule new futures after shutdown" in err_str.lower():
                    print("[NIMO] Event loop shutting down — exiting Live loop cleanly.")
                    break
                print(f"[NIMO] Error ({type(e).__name__}): {e}")

                _is_auth_or_config_err = any(
                    tok in err_str.lower()
                    for tok in ("api key not valid", "1007", "401", "403", "invalid_argument", "unsupported voice", "voice_name")
                )
                _is_ws_mid_drop = (not _is_auth_or_config_err) and any(
                    tok in f"{type(e).__name__} {err_str}".lower()
                    for tok in ("connectionclosed", "keepalive", "1011", "1006", "no close frame")
                )
                if _is_ws_mid_drop:
                    print("[NIMO] Transient Gemini Live WebSocket drop — reconnecting to Live session cleanly...")
                    self.ui.write_log("SYS: Connection hiccup — reconnecting live session...")
                    self._conn_backoff = 1
                    continue

                if "handshake" in err_str.lower() or "timeout" in err_str.lower() or "timed out" in err_str.lower() or "deadline" in err_str.lower():
                    _hs_retries = int(getattr(self, "_live_handshake_retries", 0))
                    if _hs_retries < 1:
                        self._live_handshake_retries = _hs_retries + 1
                        print(f"[NIMO] Gemini Live handshake timed out — retrying Live connection ({self._live_handshake_retries}/1)...")
                        self.ui.write_log("SYS: Connection slow — retrying Gemini Live...")
                        await asyncio.sleep(1.0)
                        continue
                    self._live_handshake_retries = 0
                    if self._activation_done_ev is not None:
                        _to_err = "Gemini Live connection timed out during activation."
                        record_diagnostic("gemini", _to_err, level="ERROR")
                        save_gemini_activated(False)
                        self._activation_want_online = False
                        self._play_greeting_on_next_online = False
                        self._notify_activation_result({"ok": False, "state": "OFFLINE", "error": _to_err})
                        self._set_app_state("ERROR", _to_err)
                        self._app_state = "OFFLINE"
                        continue
                    _gemini.note_live_failure(live_model, err_str)
                    nxt = _gemini.live_model()
                    if nxt != live_model:
                        print(f"[NIMO] Gemini Live timed out on {live_model} — trying {nxt}...")
                        self.ui.write_log(f"SYS: Retrying Gemini Live with {nxt.split('/')[-1]}...")
                        self._conn_backoff = 0
                        continue
                    self._conn_backoff = min(getattr(self, "_conn_backoff", 3) * 2, 30)
                    print(f"[NIMO] Gemini Live timed out — backing off {self._conn_backoff}s (staying in Live mode).")
                    self.ui.write_log(f"NET: Gemini Live timed out — retrying in {self._conn_backoff}s.")
                    continue

                traceback.print_exc()

                # Out of quota, or this model is not available to this key —
                # step down the ladder and reconnect straight away. This is the
                # difference between "JARVIS is quieter today" and "JARVIS does
                # not start today": one model means one daily limit, and the
                # limit always arrives mid-conversation.
                if _gemini.note_live_failure(live_model, err_str):
                    nxt = _gemini.live_model()
                    self.ui.write_log(
                        f"SYS: Switching to {nxt.split('/')[-1]} — the previous "
                        f"model is out of quota."
                        if nxt != live_model else
                        "SYS: Every live model is rate-limited — retrying.")
                    self._conn_backoff = 0 if nxt != live_model else 15
                    if nxt == live_model:
                        await asyncio.sleep(self._conn_backoff)
                    continue

                # Clear diagnostic reporting if the Live server ever rejects a voice configuration
                if any(tok in err_str.lower() for tok in ("voice_name", "prebuilt_voice", "speech_config", "unsupported voice")):
                    _v_err = f"[NIMO] Unsupported voice configuration: voice='{get_live_voice()}' on model='{live_model}' — {err_str[:180]}"
                    print(_v_err)
                    record_diagnostic("gemini", _v_err, level="ERROR")
                    self.ui.write_log(f"ERR: Voice '{get_live_voice()}' rejected by {live_model.split('/')[-1]}.")
                    self.ui.notify_voice_applied(
                        get_live_voice(),
                        False,
                        f"Voice '{get_live_voice()}' unsupported on {live_model.split('/')[-1]}",
                    )
                    if self._activation_done_ev is not None:
                        self._activation_want_online = False
                        self._play_greeting_on_next_online = False
                        save_gemini_activated(False)
                        self._notify_activation_result({
                            "ok": False,
                            "state": "OFFLINE",
                            "error": f"Voice '{get_live_voice()}' is unsupported on {live_model.split('/')[-1]}.",
                        })
                        self._set_app_state("ERROR", f"Voice '{get_live_voice()}' unsupported.")
                        self._app_state = "OFFLINE"
                        continue

                # Turn-taking / media / thinking knobs rejected by the server
                # (preview API drift) — drop them first BEFORE treating 1007 as auth failure!
                _err_low = err_str.lower()
                _has_explicit_auth_err = any(
                    tok in _err_low
                    for tok in ("api key not valid", "api_key_invalid", "api key expired", "api_key_expired", "permission_denied", "401", "403")
                )
                _looks_invalid_arg = (
                    "invalid_argument" in _err_low
                    or "invalid argument" in _err_low
                    or ("1007" in err_str and not _has_explicit_auth_err)
                )

                if self._tuned_live and (
                    _looks_invalid_arg
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                    or "realtime_input" in _err_low
                    or "media_resolution" in _err_low
                    or "thinking" in _err_low
                ):
                    self._tuned_live = False
                    print("[NIMO] Live tuning rejected — reconnecting without it.")
                    continue

                # Proactive audio rejected by the server (preview API drift) —
                # drop it and reconnect with the plain v1beta config.
                if self._enhanced_live and (
                    _looks_invalid_arg
                    or "proactiv" in _err_low
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                ):
                    self._enhanced_live = False
                    self.ui.write_log(
                        "SYS: Proactive audio unavailable — reconnecting without it."
                    )
                    continue

                # Invalid API key / auth failure — stay OFFLINE cleanly without spawning setup popups
                if _has_explicit_auth_err or "1007" in err_str or "invalid_argument" in _err_low:
                    _clean_auth_err = f"Gemini API authentication failed ({err_str[:140]})."
                    record_diagnostic("gemini", _clean_auth_err, level="ERROR")
                    save_gemini_activated(False)
                    self._existing_user_boot = False
                    self._activation_want_online = False
                    self._play_greeting_on_next_online = False
                    self._notify_activation_result({"ok": False, "state": "OFFLINE", "error": _clean_auth_err})
                    self._set_app_state("ERROR", "Invalid API key or rejected Live session.")
                    self._app_state = "OFFLINE"
                    self.ui.write_log("STATUS: NIMO stayed offline (Gemini API check failed).")
                    continue

                if self._activation_done_ev is not None:
                    # Initial ACTIVATE NIMO attempt hit an error — return failure honestly & stay OFFLINE
                    _act_err = f"Gemini Live failed to connect ({type(e).__name__}: {err_str[:140]})."
                    record_diagnostic("gemini", _act_err, level="ERROR")
                    save_gemini_activated(False)
                    self._activation_want_online = False
                    self._play_greeting_on_next_online = False
                    self._notify_activation_result({"ok": False, "state": "OFFLINE", "error": _act_err})
                    self._set_app_state("ERROR", _act_err)
                    self._app_state = "OFFLINE"
                    continue

                # Network / timeout errors — log clearly and back off
                is_net_err = any(k in err_str for k in (
                    "TimeoutError", "timed out", "getaddrinfo", "CancelledError",
                    "ConnectionRefusedError", "OSError", "Cannot connect",
                ))
                if is_net_err:
                    _conn_backoff = min(getattr(self, "_conn_backoff", 3) * 2, 60)
                    self._conn_backoff = _conn_backoff
                    self.ui.write_log(
                        f"NET: Connection failed — retrying in {_conn_backoff}s. "
                        "(a VPN may be required)"
                    )
                else:
                    self._conn_backoff = 3
            finally:
                self.session = None
                # Only save if there was a real conversation (≥3 turns)
                if len(self._session_log) >= 3:
                    asyncio.create_task(self._save_session_summary())

            try:
                self.set_speaking(False)
                if not self._activation_want_online:
                    self._set_app_state("OFFLINE")
                else:
                    self.ui.set_state("SLEEPING")
            except RuntimeError:
                break

            if self._dashboard:
                await self._dashboard.broadcast({"type": "status", "state": "offline" if not self._activation_want_online else "sleeping"})

            if not self._activation_want_online:
                continue

            delay = getattr(self, "_conn_backoff", 3)
            print(f"[NIMO] Reconnecting in {delay}s...")
            if self._wakeup_event is not None:
                self._wakeup_event.clear()
                try:
                    await asyncio.wait_for(self._wakeup_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(delay)

# NIMO alias
NimoLive = JarvisLive

def _install_crash_diagnostics() -> None:
    """Record unhandled main & worker-thread exceptions to memory/crash_diagnostics.log."""
    from core.perf_monitor import log_crash_diagnostic

    _orig_sys_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            return _orig_sys_hook(exc_type, exc_value, exc_tb)
        log_crash_diagnostic("main", exc_type, exc_value, exc_tb)
        return _orig_sys_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, "excepthook"):
        _orig_thr_hook = threading.excepthook

        def _thr_hook(args):
            log_crash_diagnostic(
                f"thread:{getattr(args.thread, 'name', 'worker')}",
                args.exc_type,
                args.exc_value,
                args.exc_traceback,
            )
            return _orig_thr_hook(args)

        threading.excepthook = _thr_hook


def main():
    try:
        from core.nimo_branding import migrate_legacy_assistant_data, set_windows_app_user_model_id
        set_windows_app_user_model_id()
        migrate_legacy_assistant_data()
    except Exception:
        pass
    _install_crash_diagnostics()

    ui = JarvisUI("nimo_avatar.png")

    def runner():
        nimo = JarvisLive(ui)
        try:
            asyncio.run(nimo.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    threading.Thread(target=runner, daemon=True, name="nimo-live").start()
    try:
        ui.root.mainloop()
    finally:
        # Deterministic full resource cleanup: GPU avatar, media players, proxy, STT pool, gestures
        try:
            ui.cleanup_media()
        except Exception as e:
            print(f"[Shutdown] cleanup_media note: {e}")
        try:
            from core.media_proxy import shutdown_server
            shutdown_server()
        except Exception:
            pass
        try:
            from core.multilingual_stt import shutdown_stt_pool
            shutdown_stt_pool()
        except Exception:
            pass
        try:
            from core.hybrid_voice_engine import get_hybrid_voice_engine
            get_hybrid_voice_engine().shutdown()
        except Exception:
            pass
        try:
            from core.autonomous_browser_engine import get_autonomous_browser_engine
            get_autonomous_browser_engine().shutdown()
        except Exception:
            pass
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            get_camera_tracking_manager().stop_all("Goodbye NIMO")
        except Exception:
            pass
        try:
            from actions.gesture_control import stop_gesture_engine
            stop_gesture_engine()
        except Exception:
            pass
        try:
            from core.mcp_manager import get_mcp_manager
            get_mcp_manager().close_all()
        except Exception:
            pass
        try:
            from core.safety_gate import get_emergency_stop
            get_emergency_stop().stop_hooks()
        except Exception:
            pass
        except Exception:
            pass

if __name__ == "__main__":
    main()