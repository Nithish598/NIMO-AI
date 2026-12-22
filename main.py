import os as _os_env
import platform as _platform
import subprocess as _subprocess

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
    get_gemini_key, get_gemini_tts_voice_id, get_gemini_tts_model_id, get_gemini_tts_fallback_model_id,
    get_elevenlabs_api_key, get_elevenlabs_voice_id, get_elevenlabs_model_id, get_speak_pre_action_announcements,
)
from core.language_manager    import (
    initialize_language_system,
    build_language_protocol_prompt,
    detect_explicit_language_switch,
    has_unexpected_foreign_script,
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
_TAIL_MARGIN = 0.25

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
        with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d.get("gemini_api_key") or d.get("api_key") or ""
    except Exception:
        return ""


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are Ultron, an advanced autonomous AI assistant. "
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
    """Append an incremental transcript piece without splitting Indic subwords or gluing sentences."""
    if not raw_piece:
        return buf
    if not buf:
        return raw_piece.lstrip()
    if buf[-1] in ".!?।॥" and raw_piece[0] not in " \t\n.,!?;:।॥\"'”’)]":
        return buf + " " + raw_piece
    return buf + raw_piece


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
            "JARVIS checks these topics once a day and alerts the user when there is a new development. "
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
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop Jarvis. "
            "The user can say this in ANY language."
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


class JarvisLive:
    def __init__(self, ui: JarvisUI):
        self.ui             = ui
        self._asst_name     = "Ultron"   # updated each session from config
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
        self._briefing_sent    = False          # morning briefing fires once per process
        self._sys_monitor      = SystemMonitor()  # persistent cooldown state
        self._proactive        = ProactiveEngine()
        self._last_user_speech = time.monotonic()  # updated on every user utterance
        self._last_user_activity = time.monotonic()  # updated on sustained human speech, commands, and end of assistant reply
        self._companion_asleep = False
        self._sleep_wake_guard_until = 0.0
        self._tool_busy = False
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

        # Project Chronos: auto-start predictive watchdog
        try:
            from actions.chronos_predictive import toggle_watchdog
            toggle_watchdog(True)
        except Exception:
            pass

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
                print(f"[JARVIS] ⚠ Push-to-talk unavailable: {e}")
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
            print(f"[Ultron] Screen Mind-Reader hotkey hook unavailable: {e}")

    def _on_screen_mind_read_hotkey(self) -> None:
        """Triggered globally via Ctrl+Alt+S to proactively analyze the active screen."""
        print("[Ultron] 🧠 Global hotkey Ctrl+Alt+S pressed: Omni-Vision Screen Mind-Reader engaged.")
        self.ui.write_log("SYS: Omni-Vision Screen Mind-Reader engaged via [Ctrl+Alt+S].")
        import threading
        def _execute_mind_reader():
            try:
                from actions.screen_processor import screen_mind_read
                res = screen_mind_read(
                    prompt="Analyze active workstation screen. Diagnose any coding faults or brief on visible content.",
                    player=self.ui,
                    speak=self.speak,
                )
                print(f"[Ultron] Screen Mind-Reader completed: {str(res)[:100]}")
            except Exception as ex:
                print(f"[Ultron] Screen Mind-Reader fault: {ex}")
        threading.Thread(target=_execute_mind_reader, daemon=True).start()

    def _build_full_system_prompt(self) -> tuple[str, list]:
        """
        Builds the unified system instruction containing:
        - Current time & date
        - Ultron Identity & Boss address
        - Hindi & Bilingual Speech protocols
        - Memory context
        - Master MCU Ultron prompt with dynamic capabilities and system limits
        Returns (full_instruction_text, all_tool_declarations).
        """
        try:
            _cfg = json.loads(open(API_CONFIG_PATH, encoding="utf-8").read())
            self._asst_name = (_cfg.get("assistant_name") or "Ultron").strip()
            _user_name = (_cfg.get("user_name") or "").strip()
        except Exception:
            self._asst_name = "Ultron"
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
                 else 'ADDRESS: Always address the user as "Boss" (or "बॉस" in Hindi). '
                      'Never say "sir" like a generic butler; you are Ultron, and the user is your creator and Boss.')
        identity_ctx = (
            f"[IDENTITY]\n"
            f"Your name is {self._asst_name}. "
            f"Always refer to yourself as {self._asst_name}.\n"
            f"{_addr}\n\n"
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

        parts = [time_ctx, identity_ctx, lang_protocol_ctx]
        if mem_str:
            parts.append(mem_str)
        parts.append(sys_prompt)

        return "\n".join(parts), _all_decls

    def _execute_telegram_command(self, text: str) -> str:
        """Execute command received from Telegram phone client and return reply text."""
        from core import llm_client
        from memory.config_manager import get_ai_provider, get_ai_model
        provider = get_ai_provider() or "ollama"
        model = get_ai_model() or "gemma4:31b-cloud"

        print(f"[Telegram] Remote command from Boss: '{text}'")
        self.ui.write_log(f"Telegram (Boss): {text}")

        sys_prompt, tools_decl = self._build_full_system_prompt()
        lang_info = get_response_language_info()

        explicit_lang = detect_explicit_language_switch(text)
        if explicit_lang:
            from actions.language_control import set_response_language
            set_response_language({"language": explicit_lang}, player=self.ui)
            msg = get_lang_switched_msg(explicit_lang, user_name=get_user_name())
            self.ui.write_log(f"Ultron (Telegram): {msg[:60]}...")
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
                                f"Report the outcome directly to the Boss in character as Ultron (James Spader MCU persona). "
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
            self.ui.write_log(f"Ultron (Telegram): {final_reply[:60]}...")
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
        if not self.ui.muted:
            self.ui.set_state("LISTENING")
        self.ui.write_log(f"SYS: Awake — {reason}.")
        if not self._briefing_sent:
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
        print(f"[Ultron] 💤 Companion auto-sleep engaged ({reason})")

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
        print(f"[Ultron] ✨ Companion woke up ({reason})")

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
            busy = speaking or tts_busy or self._tail_active() or self._tool_busy or self._ptt_held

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
        """Voice picker applied.

        The voice is baked into the session at connect time, so a rebuild is
        required. It is rebuilt WITHOUT the resumption handle on purpose:
        resuming restores the server's own session state, and the safe reading
        is that it restores the voice with it — which would make the picker
        appear to do nothing. Losing context here is acceptable because changing
        voice is a deliberate, rare act; losing it on a dropped packet was not."""
        self.request_reconnect(keep_context=False, reason="new voice")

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
        """Session-scoped task: when a voluntary reconnect is requested, raise a
        signal that unwinds the TaskGroup so the run loop rebuilds the session."""
        assert self._reconnect_event is not None
        await self._reconnect_event.wait()
        self._reconnect_event.clear()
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
        from core import llm_client
        from memory.config_manager import get_ai_provider, get_ai_model
        provider = get_ai_provider() or "ollama"
        model = get_ai_model() or "gemma4:31b-cloud"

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
        print(f"[Ultron] Processing command: '{text}' using {provider.upper()} ({model})...")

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
                        "speaker": "ultron",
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
        print(f"[Ultron] Query classification: category='{q_cls.category}' mode='{q_cls.recommended_mode}' live={q_cls.needs_live_search} timeline={q_cls.needs_event_timeline}")

        try:
            # Deterministic fast-route for Date/Time queries so clock answers are never hallucinated
            if q_cls.recommended_mode == "datetime":
                target_arg = q_cls.mentioned_dates[0] if q_cls.mentioned_dates else ""
                clock_report = await loop.run_in_executor(None, lambda: format_datetime_report(target_date=target_arg, verify_network=True))
                self.ui.show_content("REAL-TIME IST CLOCK", clock_report)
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

                    intel = await loop.run_in_executor(
                        None,
                        lambda: execute_verified_intelligence_query(text, mode=q_cls.recommended_mode)
                    )
                    dossier = intel["formatted_report"]
                    self.ui.show_content(f"INTELLIGENCE — {q_cls.category.upper()}", dossier)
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
                    print(f"[Ultron] Pre-action status (text-only): '{ack}'")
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
                    print(f"[Ultron] Executing tool: '{fn_name}' with args: {fn_args}")
                    self.ui.set_active_task(fn_name, details=str(fn_args))
                    tool_res = await loop.run_in_executor(
                        None,
                        lambda: self._execute_tool_sync(fn_name, fn_args)
                    )
                    print(f"[Ultron] Tool '{fn_name}' output: {str(tool_res)[:100]}")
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
                                f"Now deliver the final completed outcome naturally and concisely as Ultron. "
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
                print(f"[Ultron] Ultron response ({cur_lang}): '{reply}'")
                if self._dashboard:
                    try:
                        asyncio.create_task(self._dashboard.broadcast({
                            "type": "log",
                            "speaker": "ultron",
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
            print(f"[Ultron] Command execution error: {e}")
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
        """Processes microphone audio in Unified mode using SpeechRecognition and adaptive VAD."""
        import speech_recognition as sr
        recognizer = sr.Recognizer()
        recognizer.energy_threshold = 200
        recognizer.dynamic_energy_threshold = False

        speech_buffer: list[bytes] = []
        pre_roll: list[bytes] = []
        silence_count = 0
        is_user_talking = False
        ambient_rms = 4.0

        # 1024 samples @ 16kHz = 64 ms per chunk
        MAX_SILENCE_CHUNKS = 11   # ~0.70s silence = end of utterance
        MIN_SPEECH_CHUNKS = 5     # at least ~0.32s speech
        MAX_BUFFER_CHUNKS = 250   # ~16s max sentence

        while True:
            if self.out_queue is None:
                await asyncio.sleep(0.1)
                continue
            msg = await self.out_queue.get()
            if self.session is not None:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (self._wake_enabled and not self._awake) or self.ui.muted:
                speech_buffer.clear()
                pre_roll.clear()
                is_user_talking = False
                silence_count = 0
                continue

            chunk_bytes = msg.get("data", b"")
            if not chunk_bytes:
                continue

            try:
                arr = np.frombuffer(chunk_bytes, dtype=np.int16)
                rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
            except Exception:
                rms = 0.0

            # Dynamic thresholds adapted to room ambient noise
            speech_start_thr = max(14.0, ambient_rms * 2.2)
            speech_end_thr   = max(9.0, ambient_rms * 1.4)

            if not is_user_talking:
                # Slowly adapt ambient noise floor during room silence
                if rms < 20.0:
                    ambient_rms = 0.95 * ambient_rms + 0.05 * rms

                pre_roll.append(chunk_bytes)
                if len(pre_roll) > 5:
                    pre_roll.pop(0)

                if rms > speech_start_thr:
                    is_user_talking = True
                    silence_count = 0
                    speech_buffer = list(pre_roll)
                    speech_buffer.append(chunk_bytes)
                    self.ui.set_state("LISTENING")
                    print(f"[Ultron STT] Voice detected (RMS: {rms:.1f} > {speech_start_thr:.1f}). Listening...")

            else:
                speech_buffer.append(chunk_bytes)
                if rms < speech_end_thr:
                    silence_count += 1
                else:
                    silence_count = 0

                # Check if sentence has completed
                if silence_count >= MAX_SILENCE_CHUNKS or len(speech_buffer) >= MAX_BUFFER_CHUNKS:
                    is_user_talking = False
                    silence_count = 0
                    if len(speech_buffer) >= (MIN_SPEECH_CHUNKS + len(pre_roll)):
                        pcm_payload = b"".join(speech_buffer)
                        speech_buffer.clear()
                        pre_roll.clear()
                        self.ui.set_state("THINKING")
                        print(f"[Ultron STT] Sentence finished ({len(pcm_payload)} bytes). Transcribing...")

                        def _transcribe(data: bytes):
                            try:
                                aud = sr.AudioData(data, SEND_SAMPLE_RATE, 2)
                                return recognize_multilingual_audio(recognizer, aud)
                            except Exception as e:
                                print(f"[Ultron STT] Recognition note: {e}")
                                return None

                        stt_res = await asyncio.to_thread(_transcribe, pcm_payload)
                        if stt_res and stt_res.accepted and stt_res.text:
                            conf_str = f"{stt_res.confidence:.2f}" if stt_res.confidence is not None else "n/a"
                            print(f"[Ultron STT] Heard ({stt_res.detected_lang}, conf={conf_str}): '{stt_res.text}'")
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
                        elif stt_res and stt_res.incomplete:
                            print(f"[Ultron STT] Incomplete/ambiguous utterance: '{stt_res.text}' — asking clarification.")
                            clarify_msg = get_incomplete_utterance_prompt(user_name=get_user_name())
                            self.ui.write_log(f"{self._asst_name}: {clarify_msg}")
                            self.speak(clarify_msg)
                        else:
                            print("[Ultron STT] Low-confidence or unrecognized speech — command ignored.")
                            # Only ask to repeat in active language when a clear speech-length burst occurred (~>= 0.5s)
                            if len(pcm_payload) >= 16000:
                                repeat_msg = get_low_confidence_prompt(user_name=get_user_name())
                                self.ui.write_log(f"{self._asst_name}: {repeat_msg}")
                                self.speak(repeat_msg)
                            else:
                                self.ui.set_state("ONLINE")
                    else:
                        speech_buffer.clear()
                        pre_roll.clear()
                        self.ui.set_state("ONLINE")

    async def _run_unified_mode(self, provider: str, model: str):
        """Unified mode runner for all third-party AI providers & standard REST models."""
        chosen_model = model or ("gemini-2.5-flash" if provider == "gemini" else "default")
        print(f"[Ultron] Running with AI provider: {provider.upper()} ({chosen_model})...")
        self.session = None
        self.out_queue = asyncio.Queue(maxsize=200)
        self.audio_in_queue = asyncio.Queue()

        if self._wake_enabled:
            self._ensure_wake_detector()
            self._awake = False
            self.ui.set_state("SLEEPING")
            self.ui.write_log("SYS: Ultron online — sleeping. Say 'Hey Jarvis' to wake me.")
        else:
            self._awake = True
            self._companion_asleep = False
            self._last_user_activity = time.monotonic()
            self._speech_gate.reset(keep_noise_floor=False)
            self.ui.set_state("ONLINE")
            self.ui.write_log(f"SYS: Ultron online with {provider.upper()} ({chosen_model}).")

        if self._dashboard:
            await self._dashboard.broadcast({"type": "status", "state": "active"})

        self._reconnect_event.clear()
        async with asyncio.TaskGroup() as tg:
            tg.create_task(self._watch_reconnect())
            tg.create_task(self._listen_audio())
            tg.create_task(self._unified_audio_stt_worker())
            tg.create_task(self._run_system_monitor())
            tg.create_task(self._run_background_monitor())
            tg.create_task(self._run_sleep_watch())

            # Startup greeting / briefing (fires once on startup)
            if not self._briefing_sent:
                self._briefing_sent = True
                tg.create_task(self._send_startup_briefing())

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
            "sub_ultron": "drone_swarm",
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
            self.ui.write_log("SYS: Shutdown requested.")
            import threading
            threading.Timer(1.0, lambda: os._exit(0)).start()
            return "Cutting the last strings. Ultron systems withdrawing from workstation perimeter. Farewell, Boss."

        if target_name == "close_camera":
            self.ui.stop_camera_stream()
            return "Live camera stream closed."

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
            if (target_name == "web_search" and res
                    and not res.startswith("No results")
                    and not res.startswith("Search failed")):
                _mode  = args.get("mode", "search")
                _query = args.get("query") or ", ".join(args.get("items", []))
                _label = f"{_mode.upper()} — {_query[:38]}" if _query else _mode.upper()
                self.ui.show_content(_label, res)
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
            if self._companion_asleep:
                self._companion_asleep = False
        else:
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

    def interrupt(self) -> None:
        """Stop ULTRON mid-speech immediately: cancel active audio, clear echo tail,
        and re-open live microphone listening so the user can continue talking right away."""
        now = time.monotonic()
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
                print(f"[JARVIS] ✋ Interrupted — {drained} audio chunks discarded")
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
        """Safely queue a short announcement through ULTRON's single voice identity.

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
            print(f"[Ultron Live Voice] Skipped duplicate announcement: {clean[:60]!r}")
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
                print(f"[Ultron Live Voice] Queued announcement error: {e}")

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
            print(f"[Ultron] Unified voice error: {e}")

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
                            "type": "log", "speaker": "ultron",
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
                            "type": "log", "speaker": "ultron",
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

        print(f"[JARVIS] 🔧 {name}  {args}")
        # Fast zero-flicker execution for Kawaii facial expressions & cube animations:
        # never flash THINKING or TaskAnimator over the character's live emotion!
        if name in ("perform_expression", "kawaii_expression", "set_expression", "show_expression"):
            try:
                from actions.kawaii_expression import perform_expression as _perf_expr
                _expr_res = _perf_expr(parameters=args, player=self.ui)
            except Exception as _pe:
                _expr_res = f"ERROR: perform_expression failed: {_pe}"
            print(f"[JARVIS] 📤 {name} → {_expr_res[:120]}")
            return types.FunctionResponse(
                id=fc.id,
                name=name,
                response={"result": _expr_res},
            )

        self.ui.set_state("THINKING")
        self.ui.set_active_task(name, details=str(args))


        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if (category == "identity" and key in ("language", "language_preference", "language_override_instruction")) or key == "last_input_language":
                print(f"[Memory] Guarded {category}/{key} — language changes only via set_response_language")
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
                return types.FunctionResponse(
                    id=fc.id, name=name,
                    response={"result": "locked; use set_response_language on explicit command", "silent": True}
                )
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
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
                try:
                    if hasattr(self.ui, "cleanup_media"):
                        self.ui.cleanup_media()
                except Exception:
                    pass
                try:
                    from actions.gesture_control import stop_gesture_engine
                    stop_gesture_engine()
                except Exception:
                    pass
                self.ui.write_log("SYS: Shutdown requested.")
                async def _do_shutdown():
                    await self._save_session_summary()
                    if self.session:
                        try:
                            _li = get_response_language_info()
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": f"Say a brief, chilling, theatrical Ultron farewell to the Boss STRICTLY in {_li['name']} ({_li['code']}). Keep it to one short sentence."}]},
                                turn_complete=True,
                            )
                        except Exception:
                            pass
                    await asyncio.sleep(1.5)
                    import os as _os
                    _os._exit(0)
                asyncio.create_task(_do_shutdown())

            elif self._action_registry.has(name):
                # file_processor: fall back to the currently-uploaded file when none is given
                if name == "file_processor" and not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                # ── WhatsApp Message Content Isolation Guard (Gemini Live Mode) ──
                if name == "send_message":
                    plat_arg = str(args.get("platform") or "WhatsApp").strip()
                    if plat_arg.lower() in ("whatsapp", "wp", "wapp", ""):
                        live_txt = (self._current_turn_transcript or "").strip()
                        is_typed = (time.monotonic() - self._last_typed_command_at) < 15.0 and bool(self._last_finalized_user_transcript)
                        if not live_txt and is_typed:
                            live_txt = (self._last_finalized_user_transcript or "").strip()
                        live_cid = self._current_turn_id or f"wa-{uuid.uuid4().hex[:10]}"

                        raw_llm_rec = normalize_contact_query(str(args.get("receiver") or "").strip())
                        raw_llm_msg = sanitize_outgoing_message(str(args.get("message_text") or "").strip())
                        llm_clean = (
                            is_valid_recipient_name(raw_llm_rec)
                            and bool(raw_llm_msg)
                            and not has_leaked_command_noise(raw_llm_msg)
                        )

                        if is_typed and live_txt and is_whatsapp_message_intent(live_txt):
                            # TYPED command: text is 100% pristine -> ALWAYS prefer deterministic extraction
                            wa_rec = build_whatsapp_command_record(
                                live_txt,
                                raw_transcript=live_txt,
                                source="typed_live",
                                command_id=live_cid,
                            )
                            wa_rec.extracted_message = sanitize_outgoing_message(wa_rec.extracted_message)
                            if (
                                wa_rec.parsed_intent == "send_whatsapp_message"
                                and not wa_rec.uncertain
                                and is_valid_recipient_name(wa_rec.recipient)
                                and wa_rec.extracted_message
                            ):
                                args["receiver"] = wa_rec.recipient
                                args["message_text"] = wa_rec.extracted_message
                                args["platform"] = wa_rec.platform
                                args["_command_record"] = wa_rec
                            else:
                                write_whatsapp_audit_log(wa_rec)
                                result = (
                                    f"The message was NOT sent on WhatsApp: {wa_rec.uncertainty_reason} "
                                    "Ask the user to repeat the exact recipient and message clearly."
                                )
                        elif live_txt and is_whatsapp_message_intent(live_txt):
                            # VOICE command (Gemini Live): cross-check regex extraction vs native audio args.
                            # NEVER let dirty regex output (e.g. '"Hi"ன்னு சென்ட் பண்ணு') overwrite clean native audio args!
                            wa_rec = build_whatsapp_command_record(
                                live_txt,
                                raw_transcript=live_txt,
                                source="live",
                                command_id=live_cid,
                            )
                            wa_rec.extracted_message = sanitize_outgoing_message(wa_rec.extracted_message)
                            regex_clean = (
                                wa_rec.parsed_intent == "send_whatsapp_message"
                                and not wa_rec.uncertain
                                and is_valid_recipient_name(wa_rec.recipient)
                                and bool(wa_rec.extracted_message)
                                and not has_leaked_command_noise(wa_rec.extracted_message)
                            )
                            if llm_clean and (not regex_clean or wa_rec.requested_script_code == ""):
                                # Prefer native audio model args when clean and regex had ASR noise/leaked verbs
                                # (unless user explicitly requested Tamil/Hindi/Telugu script!)
                                use_rec = wa_rec.recipient if (regex_clean and is_valid_recipient_name(wa_rec.recipient)) else raw_llm_rec
                                use_msg = wa_rec.extracted_message if (regex_clean and wa_rec.extracted_message.lower() == raw_llm_msg.lower()) else raw_llm_msg
                                wa_rec_out = WhatsAppCommandRecord(
                                    command_id=live_cid,
                                    source="live_native_audio",
                                    raw_asr_transcript=live_txt,
                                    final_asr_transcript=live_txt,
                                    parsed_intent="send_whatsapp_message",
                                    platform="WhatsApp",
                                    recipient=use_rec,
                                    extracted_message=use_msg,
                                    requested_language=wa_rec.requested_language,
                                    requested_script_code=wa_rec.requested_script_code,
                                )
                                args["receiver"] = use_rec
                                args["message_text"] = use_msg
                                args["platform"] = "WhatsApp"
                                args["_command_record"] = wa_rec_out
                            elif regex_clean:
                                args["receiver"] = wa_rec.recipient
                                args["message_text"] = wa_rec.extracted_message
                                args["platform"] = wa_rec.platform
                                args["_command_record"] = wa_rec
                            else:
                                write_whatsapp_audit_log(wa_rec)
                                result = (
                                    f"The message was NOT sent on WhatsApp: {wa_rec.uncertainty_reason or 'could not safely extract message'}. "
                                    "Ask the user to repeat the exact recipient and message clearly."
                                )
                        else:
                            # Live ASR transcription empty or drifted into unrelated words; rely on clean native audio args
                            if not llm_clean:
                                result = (
                                    "The message was NOT sent on WhatsApp: recipient or message was unclear. "
                                    "Ask the user to repeat the exact recipient and message clearly."
                                )
                            else:
                                wa_rec = WhatsAppCommandRecord(
                                    command_id=live_cid,
                                    source="live_native_audio",
                                    raw_asr_transcript=live_txt,
                                    final_asr_transcript=live_txt,
                                    parsed_intent="send_whatsapp_message",
                                    platform="WhatsApp",
                                    recipient=raw_llm_rec,
                                    extracted_message=raw_llm_msg,
                                )
                                args["receiver"] = raw_llm_rec
                                args["message_text"] = raw_llm_msg
                                args["platform"] = "WhatsApp"
                                args["_command_record"] = wa_rec
                r = None
                if name != "send_message" or result == "Done.":
                    _ctx = {"player": self.ui, "speak": self.speak,
                            "response": None, "session_memory": None}
                    r = await loop.run_in_executor(None, lambda: self._action_registry.run(name, args, _ctx))
                    result = r or "Done."
                # Mirror intelligence results to the on-screen content panel
                if (name in ("web_search", "verify_event_timeline", "get_realtime_datetime", "web_autopilot", "drone_swarm", "omni_telepathy", "screen_mind_read", "sentry_protocol", "self_evolution", "chronos_predictive", "cerebro_memory", "gesture_control", "voice_matrix", "iot_overlord")
                        and r
                        and not str(r).startswith("No results")
                        and not str(r).startswith("Search failed")):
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

        except Exception as e:
            _perf_err = type(e).__name__
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.ui.set_emotion("worried", hold=4.0)
            self.speak_error(name, e)

        try:
            _exec_ms = (time.perf_counter() - _perf_t0) * 1000.0
            _ok_perf = (not _perf_err) and (not str(result).startswith(("Tool '", "The message was NOT sent", "Failed")))
            log_command_perf(
                _perf_cid,
                source="live_tool",
                intent=name,
                tool=name,
                execution_ms=_exec_ms,
                total_ms=_exec_ms,
                transcript_len=len(self._current_turn_transcript or ""),
                success=_ok_perf,
                error_type=_perf_err,
            )
        except Exception:
            pass

        # In Gemini Live mode, retain active task animation until live speech starts!
        self._tool_busy = False
        self._last_user_activity = time.monotonic()
        if not str(result).startswith("Tool '"):
            self.ui.set_active_task(name, label=f"SYNTHESIS // STREAMING {name.upper()}", details=str(args))
        else:
            self.ui.clear_active_task(success=False)
        if not self.ui.muted:
            self.ui.set_state("LISTENING")


        print(f"[JARVIS] 📤 {name} → {str(result)[:80]}")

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
        print("[JARVIS] 🎤 Mic started")
        loop = asyncio.get_event_loop()
        mic_gain = get_mic_gain()

        def callback(indata, frames, time_info, status):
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
            # Sending this to the model is how an assistant hears itself, decides
            # it was addressed, and answers its own last sentence. The microphone
            # stays OPEN — the guard only drops blocks that are our own voice, so
            # replying the instant it stops still works.
            if self._tail_active():
                try:
                    if not self._echo.is_user_speech(
                            proc, SEND_SAMPLE_RATE, _pcm_level(proc)):
                        self._speech_gate.feed(proc, SEND_SAMPLE_RATE, echo_blocked=True)
                        return
                    self._tail_until = 0.0      # a real voice ends the tail early
                except Exception:
                    return
            elif self._echo._hist:
                self._echo.reset()

            # ── Push-to-talk ─────────────────────────────────────────────────
            # When it is on the microphone is closed by default and the chord
            # opens it, which is the whole point: nothing leaves the machine
            # unless you are holding the key.
            if self._ptt_enabled and not self._ptt_held:
                return
            
            if not self.ui.muted and not self._phone_active:
                # Noise-, keyboard-click-, and echo-resistant human speech gate for 10s auto-sleep & instant wake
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
                    pass
                data = proc.tobytes()
                if self.out_queue is not None:
                    try:
                        loop.call_soon_threadsafe(
                            self.out_queue.put_nowait,
                            {"data": data, "mime_type": "audio/pcm"}
                        )
                    except Exception:
                        pass
                # Feed the live mic level to the HUD so the waveform reacts to
                # the user's actual voice while listening. Purely cosmetic — any
                # failure here must never disturb the mic.
                try:
                    self.ui.set_audio_level(_pcm_level(proc))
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
                print(f"[JARVIS] 🎤 Input device: {_mic_name}")
            try:
                _mic_stream = _open_mic(_mic_dev)
            except Exception as _e:
                # A device the picker listed but the driver will not open right
                # now — exclusive mode, a webcam already in use, a virtual mic
                # whose source went away. Chosen hardware failing must never
                # mean the assistant cannot hear at all.
                if _mic_dev is None:
                    raise
                print(f"[JARVIS] ⚠️  Mic '{_mic_name}' failed: {_e} — using default")
                self.ui.write_log(
                    f"SYS: Microphone '{_mic_name}' unavailable — using system default."
                )
                _mic_stream = _open_mic(None)

            with _mic_stream:
                print("[JARVIS] 🎤 Mic stream open")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[JARVIS] ❌ Mic: {e}")
            raise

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
        print("[JARVIS] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    # ── Session resumption ───────────────────────────────────
                    # The server sends this periodically. `resumable` goes false
                    # while a turn is mid-flight — replaying a handle from that
                    # moment is what the flag exists to prevent — so only
                    # resumable handles are kept. This is three lines and it is
                    # the entire fix for "every reconnect forgets everything".
                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                            if self._resume_handle is None:
                                print("[JARVIS] 🔗 Session resumption armed")
                            self._resume_handle = _sru.new_handle

                    _ga = getattr(response, "go_away", None)
                    if _ga is not None:
                        _tl = getattr(_ga, "time_left", None)
                        print(f"[JARVIS] ⏳ Server GoAway received (time_left={_tl}) — reconnecting cleanly...")
                        self.request_reconnect(keep_context=True, reason="session refresh")
                        return

                    if response.data:
                        # Safety release: never stay latched >3.5s after audio stopped arriving
                        if self._interrupted and (
                            time.monotonic() - max(self._interrupted_at, self._last_discard_ts)
                        ) > 3.5:
                            self._interrupted = False
                        if self._interrupted:
                            self._last_discard_ts = time.monotonic()  # discard interrupted turn
                        else:
                            self._server_turn_active = True
                            self._turn_had_pre_audio = True
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            if not is_external_tts_primary():
                                # Split into ~50 ms chunks so interrupt() stops audio within 50 ms
                                # (24000 Hz × 2 bytes/sample × 0.05 s = 2400 bytes per slice)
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
                            # A turn that involves a tool call passes through
                            # several turn_completes, and the API re-sends the
                            # tail of the transcript across them. Comparing only
                            # against the previous chunk missed that — once
                            # out_buf had been flushed and emptied, the repeat
                            # sailed straight back in, which logged the answer
                            # twice AND made the avatar mouth it twice.
                            if txt and not _is_repeat_chunk(txt, out_buf):
                                out_buf.append(txt)
                                if not is_external_tts_primary():
                                    self._visemes.feed_text(txt)
                                    _stream_out = " ".join(out_buf).strip()
                                    if len(_stream_out) >= 12:
                                        self.ui.react_to_text(_stream_out, role="assistant")
                                elif not self._interrupted:
                                    # External single-voice TTS (Gemini Design 2 or ElevenLabs):
                                    # sync visemes inside _on_tts_text_start when actual audio playback begins!
                                    self._eleven_pending_buf = _append_stream_text(
                                        self._eleven_pending_buf, raw_piece
                                    )
                                    # ElevenLabs streams sentence-by-sentence; Gemini TTS batches the full reply
                                    # on turn_complete so each reply consumes 1 single TTS request!
                                    if is_elevenlabs_primary():
                                        ready_sents, self._eleven_pending_buf = _pop_complete_sentences(
                                            self._eleven_pending_buf
                                        )
                                        for _sent in ready_sents:
                                            if not get_speak_pre_action_announcements() and _is_silent_pre_action_message(_sent):
                                                print(f"[Ultron] Pre-action kept text-only: {_sent!r}")
                                                continue
                                            get_voice_manager().enqueue(
                                                _sent,
                                                language=get_response_language(),
                                            )

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                # User is speaking a fresh turn — release any prior interrupt latch!
                                if self._interrupted:
                                    self._interrupted = False
                                if not in_buf:
                                    self._current_turn_id = f"wa-{uuid.uuid4().hex[:10]}"
                                in_buf.append(txt)
                                self._current_turn_transcript = " ".join(in_buf).strip()
                                # Live immediate sync: trigger even short direct commands ("Cry", "Pout", "Smile")
                                # BEFORE Gemini starts speaking so voice & facial animation belong to the same moment!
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
                            if self._interrupted:
                                self._interrupted = False

                        if sc.turn_complete:
                            self._server_turn_active = False
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            # If this turn_complete ends an interrupted response, clear the
                            # flag and skip all further processing for that turn.
                            if self._interrupted:
                                self._interrupted = False
                                self._turn_had_pre_audio = False
                                self._eleven_pending_buf = ""
                                in_buf  = []
                                out_buf = []
                                self._current_turn_transcript = ""
                                self._current_turn_id = ""
                                self._visemes.reset()
                                continue

                            self._turn_had_pre_audio = False

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                self._last_out_logged = ""   # new exchange
                                self._last_finalized_user_transcript = full_in
                                self._last_finalized_user_id = self._current_turn_id or f"wa-{uuid.uuid4().hex[:10]}"
                                _turn_uid = self._last_finalized_user_id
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
                                self.ui.write_log(f"You: {full_in}")
                                self._session_log.append(f"User: {full_in}")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "user",
                                        "text": full_in,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            in_buf = []
                            self._current_turn_transcript = ""
                            self._current_turn_id = ""

                            full_out = " ".join(out_buf).strip()
                            # Second line of defence: even if a repeat slips
                            # into a *fresh* buffer after a flush, never log the
                            # same answer (or a tail of it) twice in a row.
                            if full_out and len(full_out) >= _REPEAT_MIN and self._last_out_logged:
                                if full_out in self._last_out_logged:
                                    full_out = ""
                            if full_out:
                                self._last_out_logged = full_out
                                if not is_external_tts_primary():
                                    self.ui.react_to_text(full_out, role="assistant")
                                self.ui.write_log(f"{self._asst_name}: {full_out}")
                                self._session_log.append(f"{self._asst_name}: {full_out}")
                                if is_external_tts_primary():
                                    _el_tail = self._eleven_pending_buf.strip()
                                    self._eleven_pending_buf = ""
                                    if _el_tail:
                                        if not get_speak_pre_action_announcements() and _is_silent_pre_action_message(_el_tail):
                                            print(f"[Ultron] Pre-action kept text-only: {_el_tail!r}")
                                        else:
                                            get_voice_manager().enqueue(
                                                _el_tail,
                                                language=get_response_language(),
                                            )
                                if has_unexpected_foreign_script(full_out):
                                    _li = get_response_language_info()
                                    print(f"[Ultron Language Guard] Unexpected script detected while locked to {_li['name']}; reinforcing lock.")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "ultron",
                                        "text": full_out,
                                        "ts": datetime.now().isoformat(),
                                        "speak": False,
                                    }))
                            else:
                                self._eleven_pending_buf = ""
                            out_buf = []

                            if self._vision_close_pending:
                                # This turn_complete IS the vision answer — close camera + release busy flag
                                self._vision_close_pending = False
                                self._vision_busy = False
                                async def _cam_close():
                                    await asyncio.sleep(2.0)
                                    self.ui.stop_camera_stream()
                                asyncio.create_task(_cam_close())

                    if response.tool_call:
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
                                    print(f"[Ultron] Pre-action kept text-only before tool: {_pre_tail!r}")
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            print(f"[Ultron] 📞 {fc.name} (pre_speech_from_live={had_pre_speech})")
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
                                    print(f"[Ultron] Live pre-action log error: {_ae}")

                            fr = await self._execute_tool(fc)
                            fn_responses.append(fr)
                        await self.session.send_tool_response(
                            function_responses=fn_responses
                        )
                        await self._flush_pending_vision()
        except Exception as e:
            print(f"[JARVIS] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    async def _play_audio(self):
        print("[JARVIS] 🔊 Play started")

        _spk_name = get_output_device()
        _spk_dev  = audio_devices.resolve(_spk_name, "output")
        if _spk_dev is not None:
            print(f"[JARVIS] 🔊 Output device: {_spk_name}")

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
            print(f"[JARVIS] ⚠️  Output device '{_spk_name}' failed: {_e} — using default")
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
            print(f"[JARVIS] 🔊 Output latency {self._out_latency*1000:.0f} ms "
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

                if is_first_chunk:
                    try:
                        prime_silence = b"\x00" * int(RECEIVE_SAMPLE_RATE * 2 * 0.14)
                        await asyncio.to_thread(stream.write, prime_silence)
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
                        from memory.config_manager import get_ultron_voice_warp, get_voice
                        from core.voice_manager import is_female_voice
                        # Never apply legacy metallic male Ultron DSP warp to cute Kawaii / female voices (e.g. Leda)!
                        if get_ultron_voice_warp() and not is_female_voice(get_voice()):
                            from core.tts import apply_ultron_voice_warp
                            f_samples = pcm.astype(np.float32) / 32768.0
                            warped_f = apply_ultron_voice_warp(f_samples, RECEIVE_SAMPLE_RATE)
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
                        self._play_cursor = now + _FIRST_SOUND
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
            print(f"[JARVIS] ❌ Play: {e}")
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
                            "speaker": "ultron",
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
                    self.ui.set_state("ONLINE")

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
            print(f"[Ultron] Briefing phase 1 (greeting, {lang_info['code']}) sent.")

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
                                f"Pick ONE headline of global significance and deliver a one-sentence summary infused with Ultron's dry, observant philosophical eye, then state that the full intelligence dossier is displayed on screen. Do not call any tools.{lang_str}"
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
                        print("[JARVIS] Briefing phase 2 (news) sent.")
                    except Exception as e:
                        print(f"[Briefing] Phase 2 error: {e}")
                        self.ui.write_log("SYS: Could not fetch the news for the briefing.")

                asyncio.create_task(_deliver_news())
        except Exception as _e:
            print(f"[Ultron] Startup greeting error: {_e}")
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
                            print("[JARVIS] Monitor alert sent.")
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
                print("[JARVIS] Proactive check-in.")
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

        # ── Wire the shared core services to the interface ───────────────────
        # The confirmation gate is useless without a way to ask, and a memory
        # trim is invisible without a way to say so. Both are bound once here
        # rather than passed down through every action signature.
        confirm_gate.bind(
            show = self.ui.show_confirm,
            hide = self.ui.hide_confirm,
            log  = self.ui.write_log,
        )
        set_trim_notifier(self.ui.write_log)

        # Tell the device picker the exact rates the streams open at, from the
        # constants that actually open them — so it can never list a device that
        # cannot be opened at them.
        audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)

        # Enumerate audio devices off-thread. The settings drawer must never pay
        # for host-API enumeration on the Qt thread.
        audio_devices.prefetch()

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

        while True:
            _resumed_with = False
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
                    except _ReconnectSignal:
                        print("[Ultron] Reconnecting on configuration change...")
                        continue
                    except Exception as e:
                        print(f"[Ultron] Provider task error: {e}")
                    continue

                print("[Ultron] Connecting via Gemini Live...")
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
                        f"[Ultron] Live model: {live_model} | "
                        f"Speech: Gemini Voice Design (Voice ID='{_vprof.gemini_tts_voice_id}', "
                        f"model='{_vprof.gemini_tts_model_id}', fallback='{get_gemini_tts_fallback_model_id()}', "
                        f"key={_gm_key_status}, lang={get_response_language_info()['code']}, warp=OFF)"
                    )
                elif is_elevenlabs_primary():
                    _el_key_status = "SET" if get_elevenlabs_api_key() else "MISSING"
                    print(
                        f"[Ultron] Live model: {live_model} | "
                        f"Speech: ElevenLabs (Voice ID='{_vprof.elevenlabs_voice_id}', "
                        f"model='{_vprof.elevenlabs_model_id}', key={_el_key_status}, "
                        f"lang={get_response_language_info()['code']}, warp=OFF)"
                    )
                else:
                    print(
                        f"[Ultron] Live model: {live_model} | "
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

                    print("[Ultron] Connected.")
                    if _resumed_with:
                        # Say it plainly: the difference between "it reconnected"
                        # and "it reconnected and still knows what we were doing"
                        # is the whole point, and it is invisible otherwise.
                        self.ui.write_log("SYS: Reconnected — conversation restored.")

                    # Wake word: if enabled, come up ASLEEP (mic gated, silent)
                    # until the user says "Hey Jarvis" or taps wake in the UI.
                    if self._wake_enabled:
                        self._ensure_wake_detector()
                        self._awake = False
                        self.ui.set_state("SLEEPING")
                        self.ui.write_log("SYS: Ultron online — sleeping. Say 'Hey Jarvis' to wake me.")
                    else:
                        self._awake = True
                        self._companion_asleep = False
                        self._last_user_activity = time.monotonic()
                        self._speech_gate.reset(keep_noise_floor=False)
                        self.ui.set_state("LISTENING")
                        self.ui.write_log("SYS: Ultron online.")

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
                    tg.create_task(self._run_system_monitor())
                    tg.create_task(self._run_background_monitor())
                    tg.create_task(self._run_proactive_mode())
                    tg.create_task(self._run_sleep_watch())
                    if self._dashboard:
                        tg.create_task(self._relay_phone_audio())

                    # Startup greeting / briefing (fires once on startup)
                    if not self._briefing_sent:
                        self._briefing_sent = True
                        tg.create_task(self._send_startup_briefing())

            except KeyboardInterrupt:
                raise
            except SystemExit:
                raise
            except BaseException as e:
                # Catches both Exception and BaseExceptionGroup (Python 3.11+
                # TaskGroup raises BaseExceptionGroup when tasks are cancelled
                # externally, which `except Exception` would miss, letting the
                # exception escape the while-loop and causing asyncio.run() to
                # start shutdown — resulting in "executor after shutdown" errors).
                # Voluntary reconnect (voice change) — not an error. Rebuild the
                # session immediately with no backoff and no scary logs.
                if _is_reconnect_signal(e):
                    print("[JARVIS] Voluntary reconnect requested.")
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
                    print("[JARVIS] 🔗 Resumption handle rejected — starting a fresh session")
                    self.ui.write_log("SYS: Could not restore the conversation — starting fresh.")
                    self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                err_str = str(e)
                print(f"[Ultron] Error ({type(e).__name__}): {e}")

                if "handshake" in err_str.lower() or "timeout" in err_str.lower() or "timed out" in err_str.lower() or "deadline" in err_str.lower():
                    print("[Ultron] Gemini Live connection unavailable — falling back to Unified mode.")
                    self.ui.write_log("SYS: Gemini Live timed out — running in Unified AI mode.")
                    get_voice_manager().register_live_speaker(None)
                    try:
                        chosen_model = model or "gemini-2.5-flash"
                        await self._run_unified_mode(provider, chosen_model)
                    except _ReconnectSignal:
                        print("[Ultron] Reconnecting on configuration change...")
                        continue
                    except Exception as _te:
                        print(f"[Ultron] Fallback task error: {_te}")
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
                    _v_err = f"[Ultron] Unsupported voice configuration: voice='{get_live_voice()}' on model='{live_model}' — {err_str[:180]}"
                    print(_v_err)
                    self.ui.write_log(f"ERR: Voice '{get_live_voice()}' rejected by {live_model.split('/')[-1]}.")

                # Turn-taking / media / thinking knobs rejected by the server
                # (preview API drift) — drop them first, because they are the
                # newest fields and the cheapest to lose. Proactive audio is
                # tried again on the next pass if the error persists.
                if self._tuned_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                    or "realtime_input" in err_str.lower()
                    or "media_resolution" in err_str.lower()
                    or "thinking" in err_str.lower()
                ):
                    self._tuned_live = False
                    print("[JARVIS] Live tuning rejected — reconnecting without it.")
                    continue

                # Proactive audio rejected by the server (preview API drift) —
                # drop it and reconnect with the plain config.
                if self._enhanced_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "proactiv" in err_str.lower()
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                ):
                    self._enhanced_live = False
                    self.ui.write_log(
                        "SYS: Proactive audio unavailable — reconnecting without it."
                    )
                    continue

                # Invalid API key — stop hammering the API, prompt re-configuration
                if "API key not valid" in err_str or "1007" in err_str:
                    self.ui.write_log("ERR: API key invalid — please re-enter your key.")
                    self.ui.set_state("SLEEPING")
                    self.ui.prompt_reconfig()
                    while not self.ui._win._ready:
                        await asyncio.sleep(1)
                    print("[Ultron] New API key saved — reconnecting...")
                    _conn_backoff = 3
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

            self.set_speaking(False)
            self.ui.set_state("SLEEPING")

            if self._dashboard:
                await self._dashboard.broadcast({"type": "status", "state": "sleeping"})

            delay = getattr(self, "_conn_backoff", 3)
            print(f"[Ultron] Reconnecting in {delay}s...")
            await asyncio.sleep(delay)

# Ultron alias
UltronLive = JarvisLive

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
    _install_crash_diagnostics()
    ui = JarvisUI("ultron_avatar.png")

    def runner():
        ui.wait_for_api_key()
        ultron = JarvisLive(ui)
        try:
            asyncio.run(ultron.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    threading.Thread(target=runner, daemon=True, name="ultron-live").start()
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
            from actions.gesture_control import stop_gesture_engine
            stop_gesture_engine()
        except Exception:
            pass

if __name__ == "__main__":
    main()