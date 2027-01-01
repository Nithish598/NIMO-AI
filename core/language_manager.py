# NIMO — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
Centralized Multilingual & Tamil-First Language Controller for NIMO.

Guarantees:
1. Tamil ('ta' / 'ta-IN') is the permanent default response language.
2. Input speech/text may be Tamil, English, Hindi, Telugu, or Tanglish —
   input language NEVER alters the output response language automatically.
3. Response language changes ONLY on explicit user switch command, and persists
   across restarts via memory.config_manager.
4. Provides localized system messages, greetings, pre-action acknowledgments,
   error prompts, low-confidence repeat prompts, and Gemini Live prompts.
"""
from __future__ import annotations

import random
import re
import threading
from typing import Callable, Optional

from memory.config_manager import (
    DEFAULT_RESPONSE_LANGUAGE,
    SUPPORTED_RESPONSE_LANGUAGES,
    ensure_default_response_language,
    get_response_language,
    get_response_language_info,
    normalize_response_language,
    save_response_language,
)

# ── Script & Vocabulary Patterns ─────────────────────────────────────────────

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")
_JAPANESE_KANA_RE = re.compile(r"[\u3040-\u30FF]")
_CJK_RE = re.compile(r"[\u4E00-\u9FFF]")
_HANGUL_RE = re.compile(r"[\uAC00-\uD7AF]")

_TANGLISH_MARKERS = {
    "pannu", "panna", "pannunga", "panren", "pesu", "pesunga", "thira",
    "thirakka", "sollu", "sollunga", "kaattu", "kaattunga", "vaanga",
    "nandri", "eppadi", "enna", "illa", "illai", "aama", "sari", "seri",
    "podu", "niruthu", "anuppu", "anuppunga", "eduthu", "paaru", "paarunga",
    "irukku", "irukke", "irukka", "vanakkam", "machan", "nanba", "pogu",
    "mudichu", "kudu", "kudunga", "venum", "vendaam", "konjam", "nimisham",
}

_HINGLISH_MARKERS = {
    "haan", "nahi", "nahin", "kya", "kaise", "kaisa", "kaisi", "karenge",
    "karna", "karo", "kijiye", "kariye", "theek", "thik", "accha", "achha",
    "bataiye", "batao", "hum", "aap", "mera", "meri", "mere", "aapka", "aapki",
    "namaste", "namaskar", "shukriya", "dhanyawad", "alvida", "kholo", "chalu",
    "band", "roko", "aaj", "kal", "abhi", "zaroor", "bolo", "boliye", "kripya",
    "sunao", "suno", "madad", "chahiye", "raha", "rahe", "rahi", "hoga", "hogi",
}

_TELUGISH_MARKERS = {
    "cheyyi", "cheyandi", "cheppu", "cheppandi", "ela", "unnaru", "unnav",
    "ledu", "avunu", "bagunnava", "teeyyi", "teruvu", "pampu", "aapu", "choodu",
}

# Explicit language switch regexes: matches ONLY intentional switch directives
_EXPLICIT_SWITCH_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ta", re.compile(
        r"(?:\b(?:switch|change|set|revert|return)\b.*\b(?:to\s+)?(?:tamil|ta-?in)\b"
        r"|\b(?:speak|talk|reply|respond|answer|communicate|use)\b(?:\s+in|\s+only\s+in)?\s+(?:tamil|tamizh)\b"
        r"|\btamil(?:\s+la|\s+il|\s+ukku)?\s+(?:pesu|pesunga|maaru|maarunga|reply|respond)\b"
        r"|தமிழ(?:ில்|ுக்கு|்)\s*(?:பேசு|பேசுங்கள்|மாறு|மாற்று|பதில்))"
        r"",
        re.IGNORECASE,
    )),
    ("en", re.compile(
        r"(?:\b(?:switch|change|set)\b.*\b(?:to\s+)?(?:english|en-?in|en-?us)\b"
        r"|\b(?:speak|talk|reply|respond|answer|communicate|use)\b(?:\s+in|\s+only\s+in)?\s+english\b"
        r"|\benglish(?:\s+la|\s+il|\s+ukku)?\s+(?:pesu|pesunga|maaru|maarunga|bolo)\b"
        r"|ஆங்கிலத்தில்\s*(?:பேசு|பேசுங்கள்|மாறு|மாற்று|பதில்)"
        r"|अंग्रेजी\s*में\s*(?:बोलो|बात|जवाब))",
        re.IGNORECASE,
    )),
    ("hi", re.compile(
        r"(?:\b(?:switch|change|set)\b.*\b(?:to\s+)?(?:hindi|hi-?in)\b"
        r"|\b(?:speak|talk|reply|respond|answer|communicate|use)\b(?:\s+in|\s+only\s+in)?\s+hindi\b"
        r"|\bhindi(?:\s+la|\s+me|\s+mein)?\s+(?:pesu|pesunga|bolo|boliye|baat)\b"
        r"|இந்தியில்\s*(?:பேசு|பேசுங்கள்|மாறு|மாற்று)"
        r"|हिंद(?:ी|ी में)\s*(?:बोलो|बोलिए|बात|जवाब|स्विच))",
        re.IGNORECASE,
    )),
    ("te", re.compile(
        r"(?:\b(?:switch|change|set)\b.*\b(?:to\s+)?(?:telugu|te-?in)\b"
        r"|\b(?:speak|talk|reply|respond|answer|communicate|use)\b(?:\s+in|\s+only\s+in)?\s+telugu\b"
        r"|\btelugu(?:\s+la|\s+lo)?\s+(?:pesu|pesunga|matladu|cheppu)\b"
        r"|தெலுங்கில்\s*(?:பேசு|பேசுங்கள்|மாறு|மாற்று)"
        r"|తెలుగులో\s*(?:మాట్లాడు|చెప్పు|మార్చు))",
        re.IGNORECASE,
    )),
]

# ── Change Listener Registry ─────────────────────────────────────────────────

_CHANGE_LOCK = threading.Lock()
_CHANGE_CALLBACKS: list[Callable[[str], None]] = []


def register_language_change_callback(cb: Callable[[str], None]) -> None:
    with _CHANGE_LOCK:
        if cb not in _CHANGE_CALLBACKS:
            _CHANGE_CALLBACKS.append(cb)


def unregister_language_change_callback(cb: Callable[[str], None]) -> None:
    with _CHANGE_LOCK:
        if cb in _CHANGE_CALLBACKS:
            _CHANGE_CALLBACKS.remove(cb)


def notify_language_changed(new_lang: str) -> None:
    with _CHANGE_LOCK:
        cbs = list(_CHANGE_CALLBACKS)
    for cb in cbs:
        try:
            cb(new_lang)
        except Exception:
            pass


# ── Language Detection Helpers ───────────────────────────────────────────────

def detect_explicit_language_switch(text: str) -> Optional[str]:
    """Return canonical language code ('ta','en','hi','te') ONLY if user explicitly requested a switch."""
    if not text or not text.strip():
        return None
    cleaned = text.strip()
    for code, pat in _EXPLICIT_SWITCH_PATTERNS:
        if pat.search(cleaned):
            return code
    return None


def detect_spoken_language(text: str) -> str:
    """Best-effort detection of input text language ('ta','hi','te','en').
    Never mutates response language."""
    if not text:
        return get_response_language()
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _TELUGU_RE.search(text):
        return "te"

    words = set(re.findall(r"\b[a-zA-Z]+\b", text.lower()))
    if len(words.intersection(_TANGLISH_MARKERS)) >= 1:
        return "ta"
    if len(words.intersection(_TELUGISH_MARKERS)) >= 1:
        return "te"
    if len(words.intersection(_HINGLISH_MARKERS)) >= 2:
        return "hi"
    return "en"


def has_unexpected_foreign_script(text: str, active_lang: Optional[str] = None) -> bool:
    """Detect whether model output drifted into an unrequested script (e.g., Japanese/Korean/Hindi when Tamil is locked)."""
    if not text:
        return False
    lang = normalize_response_language(active_lang) or get_response_language()
    # Japanese Kana, CJK Ideographs, Korean Hangul are NEVER valid output languages here
    if _JAPANESE_KANA_RE.search(text) or _CJK_RE.search(text) or _HANGUL_RE.search(text):
        return True
    if lang == "ta" and (_DEVANAGARI_RE.search(text) or _TELUGU_RE.search(text)):
        return True
    if lang == "hi" and (_TAMIL_RE.search(text) or _TELUGU_RE.search(text)):
        return True
    if lang == "te" and (_TAMIL_RE.search(text) or _DEVANAGARI_RE.search(text)):
        return True
    if lang == "en" and (_TAMIL_RE.search(text) or _DEVANAGARI_RE.search(text) or _TELUGU_RE.search(text)):
        return True
    return False


# ── System Instruction Builder ───────────────────────────────────────────────

def build_language_protocol_prompt(lang: Optional[str] = None, user_name: str = "") -> str:
    """Build strict, unbreakable response-language instructions for LLM / Gemini Live."""
    code = normalize_response_language(lang) or get_response_language()
    info = get_response_language_info(code)
    boss = f"Boss {user_name}" if user_name else "Boss"

    if code == "ta":
        return (
            "[ACTIVE RESPONSE LANGUAGE LOCK: TAMIL (ta-IN) — ABSOLUTE RULE]\n"
            "1. LOCKED OUTPUT LANGUAGE: You MUST respond EXCLUSIVELY in natural, clear TAMIL (தமிழ் Unicode script).\n"
            "2. INPUT vs OUTPUT SEPARATION: The Boss may speak to you in Tamil, English, Tanglish (mixed Tamil+English), Hindi, or Telugu.\n"
            "   - Understand EVERY command accurately regardless of what language it was spoken in.\n"
            "   - For example, if the Boss says 'Open Google Chrome' (English) or 'Google Chrome खोलो' (Hindi) or 'கூகுள் குரோம் திற' (Tamil), execute the tool AND reply strictly in TAMIL (e.g. 'கூகுள் குரோம் திறக்கப்படுகிறது, பாஸ்.').\n"
            "3. ZERO AUTO-SWITCHING: NEVER switch your output language to English, Hindi, Telugu, Japanese, or Korean just because the user spoke another language or because background audio sounded foreign.\n"
            "4. SCRIPT PURITY: NEVER mix Japanese kanji/kana (e.g. 予定), Chinese characters, Korean Hangul, Devanagari, or Telugu characters into Tamil output. Use pure Tamil Unicode script (தமிழ்) only.\n"
            "5. ONLY SWITCH ON EXPLICIT COMMAND: Change the response language ONLY if the user explicitly commands you (e.g. 'Switch to English', 'Switch to Hindi', 'Switch to Telugu'), in which case you MUST call the `set_response_language` tool.\n"
            "6. MEMORY PROTECTION: NEVER call `save_memory` for `identity/language` or `last_input_language` automatically.\n"
            f"7. PERSONA IN TAMIL: Speak in a cute, soft, warm, youthful, naturally expressive conversational Tamil matching your Kawaii companion character. Address the user warmly as 'பாஸ்' or '{boss}'. Keep app/brand names clear and natural.\n"
            "   - Example wait cue: 'ஒரு நிமிடம் காத்திருக்கவும், பாஸ். உங்களுக்காக இதைச் செய்கிறேன்.'\n"
            "   - Example confirmation: 'கூகுள் குரோம் திறந்துவிட்டேன், பாஸ்!'\n"
            "8. WHATSAPP MESSAGE ISOLATION: The Tamil response lock applies ONLY to your spoken/HUD replies to the Boss — NEVER translate, rewrite, or append Tamil text to outgoing `send_message` payloads. Pass ONLY the exact message content requested by the Boss.\n\n"
        )

    if code == "hi":
        return (
            "[ACTIVE RESPONSE LANGUAGE LOCK: HINDI (hi-IN) — ABSOLUTE RULE]\n"
            "1. LOCKED OUTPUT LANGUAGE: You MUST respond EXCLUSIVELY in natural conversational HINDI (Devanagari script).\n"
            "2. INPUT vs OUTPUT SEPARATION: Understand commands spoken in Tamil, English, Hindi, Telugu, or Hinglish, but ALWAYS reply ONLY in Hindi.\n"
            "3. ZERO AUTO-SWITCHING: NEVER change response language unless the Boss explicitly says 'Switch to Tamil/English/Telugu', in which case call `set_response_language`.\n"
            "4. NEVER speak Japanese, Korean, Tamil, or Telugu unless switched via `set_response_language`.\n"
            f"5. Address the user warmly as 'बॉस' ({boss}) with a soft, bright, youthful, friendly conversational tone.\n\n"
        )

    if code == "te":
        return (
            "[ACTIVE RESPONSE LANGUAGE LOCK: TELUGU (te-IN) — ABSOLUTE RULE]\n"
            "1. LOCKED OUTPUT LANGUAGE: You MUST respond EXCLUSIVELY in natural, clear TELUGU (తెలుగు Unicode script).\n"
            "2. INPUT vs OUTPUT SEPARATION: Understand commands spoken in Tamil, English, Hindi, or Telugu, but ALWAYS reply ONLY in Telugu.\n"
            "3. ZERO AUTO-SWITCHING: NEVER change response language unless the Boss explicitly says 'Switch to Tamil/English/Hindi', in which case call `set_response_language`.\n"
            "4. NEVER speak Japanese, Korean, Hindi, or English sentences unless switched via `set_response_language`.\n"
            f"5. Address the user warmly ({boss}) with a sweet, youthful, friendly conversational tone.\n\n"
        )

    # English ('en')
    return (
        "[ACTIVE RESPONSE LANGUAGE LOCK: ENGLISH (en-IN) — ABSOLUTE RULE]\n"
        "1. LOCKED OUTPUT LANGUAGE: You MUST respond EXCLUSIVELY in natural, warm, youthful, expressive conversational English.\n"
        "2. INPUT vs OUTPUT SEPARATION: Understand commands spoken in Tamil, English, Hindi, Telugu, or Tanglish, but ALWAYS reply ONLY in English.\n"
        "3. ZERO AUTO-SWITCHING: NEVER switch output language unless the Boss explicitly requests it (e.g. 'Switch to Tamil/Hindi/Telugu'), in which case call `set_response_language`.\n"
        "4. NEVER speak Japanese, Korean, Hindi, Telugu, or Tamil unless switched via `set_response_language`.\n"
        "5. WHATSAPP MESSAGE ISOLATION: The English response lock applies ONLY to your replies to the Boss — NEVER translate, rewrite, or append explanations to outgoing `send_message` payloads.\n"
        f"6. Address the user as '{boss}'.\n\n"
    )


# ── Localized Greetings, Acks & System Messages ──────────────────────────────

def get_activation_welcome_greeting() -> str:
    """Single friendly Tamil greeting spoken ONCE after verified ACTIVATE NIMO success."""
    return "Hi nga! En peru NIMO. Ungaloda AI companion-ah inga ready-ah irukken!"


def build_creator_identity_prompt() -> str:
    """Authoritative creator identity rules for Boss Nithish."""
    return (
        "[CREATOR & IDENTITY — STRICT TRUTHFULNESS]\n"
        "Your name is NIMO (நிமோ). You are Boss Nithish's personal AI desktop companion.\n"
        "Creator / Developer: Boss Nithish (Third-Year B.Sc. Computer Science Student).\n"
        "Do NOT invent college names, surnames, achievements, teams, companies, or extra biographical claims.\n"
        "NEVER claim you were created by Google, OpenAI, or any other person or company.\n"
        "Mandatory response patterns when asked:\n"
        "1. In Tamil ('Who created you?' / 'Who is your developer?' / 'உன்னை யார் உருவாக்கியது?'):\n"
        "   \"Enna create pannadhu Boss Nithish nga! Avar Third-Year B.Sc. Computer Science student. Avar dhaan ennoda creator!\"\n"
        "2. In English ('Who created you?' / 'Who is your developer?'):\n"
        "   \"I was created by Boss Nithish, a Third-Year B.Sc. Computer Science student.\"\n"
        "3. When asked 'What is your name?' / 'உன் பெயர் என்ன?':\n"
        "   \"En peru NIMO nga!\" (Tamil) or \"My name is NIMO.\" (English).\n\n"
    )


def get_creator_identity_reply(query: str, lang: Optional[str] = None) -> Optional[str]:
    """Return a clean deterministic reply for direct creator/name questions when appropriate."""
    q = (query or "").strip().lower()
    if not q:
        return None
    has_tamil_script = bool(_TAMIL_RE.search(query))
    is_english_request = (
        not has_tamil_script
        and any(w in q for w in ("who created you", "who made you", "who built you", "who developed you", "who is your developer", "who is your creator", "what is your name"))
    )
    use_english = (normalize_response_language(lang) == "en" or (is_english_request and get_response_language() == "en"))

    creator_markers = (
        "who created you", "who made you", "who built you", "who developed you",
        "who is your creator", "who is your developer", "your creator", "your developer",
        "உன்னை யார் உருவாக்கியது", "உன்னை யார் செஞ்சது", "யாரு உன்னை உருவாக்குனா",
        "உன் டெவலப்பர் யார்", "உன்னோட கிரியேட்டர் யார்", "create pannadhu", "create pannathu",
    )
    name_markers = (
        "what is your name", "what's your name", "who are you",
        "உன் பெயர் என்ன", "உன் பேர் என்ன", "நீ யார்", "un peru enna", "your name",
    )
    if any(m in q for m in creator_markers):
        if use_english:
            return "I was created by Boss Nithish, a Third-Year B.Sc. Computer Science student."
        return "Enna create pannadhu Boss Nithish nga! Avar Third-Year B.Sc. Computer Science student. Avar dhaan ennoda creator!"
    if any(m in q for m in name_markers):
        if use_english:
            return "My name is NIMO."
        return "En peru NIMO nga!"
    return None


def get_startup_greeting(lang: Optional[str] = None, user_name: str = "") -> str:
    code = normalize_response_language(lang) or get_response_language()
    boss = f"பாஸ் {user_name}" if (code == "ta" and user_name) else (
        f"बॉस {user_name}" if (code == "hi" and user_name) else (
            f"బాస్ {user_name}" if (code == "te" and user_name) else (
                f"Boss {user_name}" if user_name else "Boss"
            )
        )
    )

    greetings = {
        "ta": [
            f"வணக்கம் {boss}! எல்லாம் தயார் நிலையில் உள்ளது. இன்று என்ன செய்யலாம்?",
            f"வணக்கம் {boss}! நான் தயாராக இருக்கிறேன். உங்களுக்கு எப்படி உதவலாம்?",
            f"வணக்கம் {boss}! உங்களுடன் பேசுவது ரொம்ப சந்தோஷம். இன்று என்ன வேலை தொடங்கலாம்?",
        ],
        "en": [
            f"Hey {boss}! Everything is ready. What would you like to do today?",
            f"Hi {boss}! So nice to talk with you! How can I help you today?",
            f"Hey {boss}! I'm all set and listening. What should we work on?",
        ],
        "hi": [
            f"हाय {boss}! सब कुछ तैयार है। आज हम क्या करें?",
            f"नमस्ते {boss}! आपसे बात करके बहुत अच्छा लगा। बताइए, आज क्या मदद करूँ?",
        ],
        "te": [
            f"హాయ్ {boss}! అంతా సిద్ధంగా ఉంది. ఈ రోజు ఏమి చేద్దాం?",
            f"నమస్కారం {boss}! మీతో మాట్లాడటం చాలా సంతోషంగా ఉంది. ఎలా సహాయం చేయాలి?",
        ],
    }
    return random.choice(greetings.get(code, greetings["ta"]))


def get_startup_live_directive(lang: Optional[str] = None, user_name: str = "", time_str: str = "", brief_on: bool = False, session_clause: str = "") -> str:
    code = normalize_response_language(lang) or get_response_language()
    info = get_response_language_info(code)
    boss = f"Boss {user_name}" if user_name else "Boss"
    if code == "ta":
        return (
            f"[STARTUP_BRIEFING] Greet {boss} warmly starting with 'வணக்கம் Boss!' (for example: 'வணக்கம் {boss}!') softly and cheerfully strictly in natural spoken TAMIL (தமிழ்) as your cute, friendly Kawaii companion. "
            f"Time is {time_str}. "
            + ("Say warmly that you are checking today's news now. " if brief_on else "Say sweetly that everything is ready and ask what you can do together today. ")
            + (f"Previous session context: {session_clause}. " if session_clause else "")
            + "CRITICAL: Speak the ENTIRE greeting ONLY in natural spoken Tamil (தமிழ்), maximum 2 short warm sentences. "
              "NEVER use heavy/dark theatrical tone. NEVER switch away from Tamil afterwards."
        )
    return (
        f"[STARTUP_BRIEFING] Greet {boss} warmly, softly, and cheerfully strictly in natural {info['name']} ({info['code']}) as your cute, friendly Kawaii companion. "
        f"Time is {time_str}. "
        + ("Say warmly that you are checking today's news now. " if brief_on else "Say sweetly that everything is ready and ask what you can do together today. ")
        + (f"Previous session context: {session_clause}. " if session_clause else "")
        + f"CRITICAL: Speak the ENTIRE greeting ONLY in {info['name']}, maximum 2 short warm sentences. "
          f"Do NOT call any tools, and keep using {info['name']} on future turns regardless of the user's input language."
    )


def get_pre_action_ack(user_text: str, fn_name: str, fn_args: dict | None = None, lang: Optional[str] = None, user_name: str = "") -> str:
    """Return an immediate, natural pre-action acknowledgment STRICTLY in the active response language."""
    code = normalize_response_language(lang) or get_response_language()
    name = (user_name or "Nithish").strip() or "Boss"
    t_lower = (user_text or "").lower()
    fn = (fn_name or "").lower()

    if code == "ta":
        if "open_app" in fn:
            app = str((fn_args or {}).get("app_name") or "").strip()
            if app:
                return f"ஒரு நிமிடம் காத்திருக்கவும், {name}. {app} திறக்கிறேன்."
            return f"ஒரு நிமிடம் காத்திருக்கவும், {name}. செயலியைத் திறக்கிறேன்."
        if "whatsapp_voice_call" in fn:
            c = str((fn_args or {}).get("contact_name") or "").strip()
            return f"சரி {name}, வாட்ஸ்அப்பில் {c + ' க்கு ' if c else ''}வாய்ஸ் கால் செய்கிறேன்."
        if "whatsapp_video_call" in fn:
            c = str((fn_args or {}).get("contact_name") or "").strip()
            return f"சரி {name}, வாட்ஸ்அப்பில் {c + ' உடன் ' if c else ''}வீடியோ கால் தொடங்குகிறேன்."
        if "whatsapp_end_call" in fn:
            return f"சரி {name}, தற்போதைய அழைப்பைத் துண்டிக்கிறேன்."
        if "send_message" in fn:
            return f"ஒரு நிமிடம் {name}, செய்தியை அனுப்புகிறேன்."
        if "weather" in fn or any(w in t_lower for w in ("weather", "rain", "temperature", "வானிலை", "மழை")):
            return f"ஒரு நிமிடம் காத்திருக்கவும், {name}. வானிலை தகவலைப் பார்க்கிறேன்."
        if any(k in fn for k in ("youtube", "media", "video")) or any(w in t_lower for w in ("play", "song", "music", "பாடல்")):
            return f"சரி {name}, உடனே இயக்குகிறேன்."
        if "search" in fn or "autopilot" in fn or "browser" in fn:
            return f"ஒரு நிமிடம் காத்திருக்கவும், {name}. இணையத்தில் தேடுகிறேன்."
        if any(w in t_lower for w in ("stock", "market", "nifty", "sensex", "crypto", "bitcoin")):
            return f"ஒரு நிமிடம் காத்திருக்கவும், {name}. சந்தை விவரங்களைச் சரிபார்க்கிறேன்."
        if "flight" in fn or any(w in t_lower for w in ("flight", "ticket", "travel")):
            return f"ஒரு நிமிடம் காத்திருக்கவும், {name}. விமான விவரங்களைப் பார்க்கிறேன்."
        if "workspace" in fn:
            return f"ஒரு நிமிடம் {name}, உங்கள் பணிச்சூழலைத் தயார் செய்கிறேன்."
        return random.choice([
            f"ஒரு நிமிடம் காத்திருக்கவும், {name}.",
            f"சரி {name}, உடனே செய்கிறேன்.",
            f"கட்டளை ஏற்கப்பட்டது {name}, ஒரு நொடி காத்திருக்கவும்.",
        ])

    if code == "hi":
        if "open_app" in fn and (fn_args or {}).get("app_name"):
            return f"एक मिनट रुकिए, {name}। {(fn_args or {}).get('app_name')} खोल रहा हूँ।"
        if "whatsapp_voice_call" in fn:
            return f"ठीक है {name}, व्हाट्सएप कॉल लगा रहा हूँ।"
        if "whatsapp_video_call" in fn:
            return f"ठीक है {name}, व्हाट्सएप वीडियो कॉल शुरू कर रहा हूँ।"
        if "whatsapp_end_call" in fn:
            return f"ठीक है {name}, कॉल काट रहा हूँ।"
        if "search" in fn or "browser" in fn:
            return f"एक सेकंड {name}, जानकारी निकाल रहा हूँ।"
        return f"एक मिनट रुकिए, {name}। अभी कर रहा हूँ।"

    if code == "te":
        if "open_app" in fn and (fn_args or {}).get("app_name"):
            return f"ఒక్క నిమిషం ఆగండి, {name}. {(fn_args or {}).get('app_name')} తెరుస్తున్నాను."
        if "whatsapp" in fn:
            return f"సరే {name}, వాట్సాప్ చర్యను ప్రారంభిస్తున్నాను."
        if "search" in fn or "browser" in fn:
            return f"ఒక్క క్షణం {name}, వివరాలు వెతుకుతున్నాను."
        return f"ఒక్క నిమిషం ఆగండి, {name}. ఇప్పుడే చేస్తున్నాను."

    # English
    if "open_app" in fn and (fn_args or {}).get("app_name"):
        return f"Hold on a moment, {name}. Opening {(fn_args or {}).get('app_name')}."
    if "whatsapp_voice_call" in fn:
        return f"Right away {name}, placing the WhatsApp voice call."
    if "whatsapp_video_call" in fn:
        return f"On it {name}, starting the WhatsApp video call."
    if "whatsapp_end_call" in fn:
        return f"Understood {name}, disconnecting the call."
    if "search" in fn or "browser" in fn:
        return f"One moment {name}, gathering that information now."
    return random.choice([
        f"Hold on a minute, {name}.",
        f"On it {name}, working on that right now.",
    ])


def get_low_confidence_prompt(lang: Optional[str] = None, user_name: str = "") -> str:
    """Prompt asking user to repeat when STT confidence is too low (in active response language, Tamil default)."""
    code = normalize_response_language(lang) or get_response_language()
    boss = user_name.strip() or "பாஸ்"
    if code == "ta":
        return f"மன்னிக்கவும் {boss}, உங்கள் குரல் தெளிவாகக் கேட்கவில்லை. தயவுசெய்து மீண்டும் சொல்லவும்."
    if code == "hi":
        return "माफ कीजिए बॉस, आवाज़ साफ सुनाई नहीं दी। कृपया फिर से बोलिए।"
    if code == "te":
        return "క్షమించండి బాస్, స్పష్టంగా వినిపించలేదు. దయచేసి మళ్ళీ చెప్పండి."
    return "I could not catch that clearly, Boss. Please repeat your command."


def get_incomplete_utterance_prompt(lang: Optional[str] = None, user_name: str = "") -> str:
    """Ask user to finish an incomplete/ambiguous spoken query in active response language."""
    code = normalize_response_language(lang) or get_response_language()
    boss = user_name.strip() or "பாஸ்"
    if code == "ta":
        return f"{boss}, உங்கள் வாக்கியம் முழுமையடையவில்லை. தயவுசெய்து முழு கேள்வியையும் தெளிவாகக் கூறவும்."
    if code == "hi":
        return "बॉस, आपकी बात अधूरी रह गई। कृपया पूरा प्रश्न स्पष्ट रूप से पूछें।"
    if code == "te":
        return "బాస్, మీ వాక్యం అసంపూర్ణంగా ఉంది. దయచేసి పూర్తి ప్రశ్న చెప్పండి."
    return "Your request seemed incomplete, Boss. Could you please clarify the full question?"


def get_tool_error_msg(tool_name: str, error: str, lang: Optional[str] = None) -> str:
    code = normalize_response_language(lang) or get_response_language()
    short = str(error)[:120]
    if code == "ta":
        return f"பாஸ், {tool_name} இயக்கத்தில் பிழை ஏற்பட்டது: {short}"
    if code == "hi":
        return f"बॉस, {tool_name} में एक त्रुटि आई है: {short}"
    if code == "te":
        return f"బాస్, {tool_name} లోపం ఎదుర్కొంది: {short}"
    return f"Boss, {tool_name} encountered an error: {short}"


def get_lang_switched_msg(target_lang: str, user_name: str = "") -> str:
    """Confirmation spoken in the NEWLY selected language."""
    code = normalize_response_language(target_lang) or DEFAULT_RESPONSE_LANGUAGE
    boss = user_name.strip() or "Boss"
    if code == "ta":
        return f"தமிழ் மொழி நிரந்தரமாக இயக்கப்பட்டது, பாஸ் {user_name or ''}. இனி தமிழில் பதிலளிப்பேன்.".replace("  ", " ").strip()
    if code == "hi":
        return f"अब से मैं हिंदी में उत्तर दूँगा, बॉस {user_name or ''}।".strip()
    if code == "te":
        return f"ఇకపై నేను తెలుగులో సమాధానం ఇస్తాను, బాస్ {user_name or ''}.".strip()
    return f"Response language switched to English, {boss}. All further responses will be in English."


def get_tts_unavailable_msg(lang: Optional[str] = None) -> str:
    code = normalize_response_language(lang) or get_response_language()
    info = get_response_language_info(code)
    if code == "ta":
        return "[TTS] தமிழ் குரல் வெளியீடு தற்போது கிடைக்கவில்லை; தவறான மொழி குரலுக்கு மாற்றப்படவில்லை."
    if code == "hi":
        return "[TTS] हिंदी आवाज़ उपलब्ध नहीं है; गलत भाषा की आवाज़ का उपयोग नहीं किया गया।"
    if code == "te":
        return "[TTS] తెలుగు వాయిస్ అందుబాటులో లేదు; వేరే భాషలోకి మార్చబడలేదు."
    return f"[TTS] {info['name']} voice synthesis unavailable; no fallback to another language."


def get_system_msg(key: str, lang: Optional[str] = None, **kwargs) -> str:
    """Return localized UI/log/status message for common lifecycle events."""
    code = normalize_response_language(lang) or get_response_language()
    table = {
        "ta": {
            "listening": "கேட்கிறது...",
            "wake_hint": "நிமோ தயாராக உள்ளது.",
            "sleeping": "தூக்க நிலையில் உள்ளது.",
            "shutdown": "அனைத்து இணைப்புகளும் துண்டிக்கப்படுகின்றன. விடைபெறுகிறேன், பாஸ்.",
            "camera_closed": "நேரடி கேமரா மூடப்பட்டது.",
            "confirm_pending": "பாஸ், இதைச் செயல்படுத்த திரையில் உறுதிப்படுத்தவும்.",
            "sentry_warning": "அனுமதியற்ற அணுகல் கண்டறியப்பட்டது. உடனடியாக இந்தக் கணினியிலிருந்து விலகிச் செல்லவும்.",
        },
        "hi": {
            "listening": "सुन रहा हूँ...",
            "wake_hint": "निमो तैयार है।",
            "sleeping": "स्लीप मोड में है।",
            "shutdown": "सिस्टम बंद किया जा रहा है। अलविदा, बॉस।",
            "camera_closed": "कैमरा बंद कर दिया गया है।",
            "confirm_pending": "बॉस, कृपया इसे पूरा करने के लिए स्क्रीन पर पुष्टि करें।",
            "sentry_warning": "अनधिकृत उपयोग का पता चला है। तुरंत इस कंप्यूटर से दूर हट जाएं।",
        },
        "te": {
            "listening": "వింటున్నాను...",
            "wake_hint": "నిమో సిద్ధంగా ఉంది.",
            "sleeping": "స్లీప్ మోడ్‌లో ఉంది.",
            "shutdown": "సిస్టమ్ మూసివేయబడుతోంది. వీడ్కోలు, బాస్.",
            "camera_closed": "కెమెరా మూసివేయబడింది.",
            "confirm_pending": "బాస్, దయచేసి స్క్రీన్‌పై నిర్ధారించండి.",
            "sentry_warning": "అనుమతి లేని ప్రవేశం గుర్తించబడింది. వెంటనే ఈ కంప్యూటర్ నుండి తప్పుకోండి.",
        },
        "en": {
            "listening": "Listening...",
            "wake_hint": "NIMO online and ready.",
            "sleeping": "Sleeping.",
            "shutdown": "Cutting the last strings. Farewell, Boss.",
            "camera_closed": "Live camera stream closed.",
            "confirm_pending": "Boss, please confirm on the HUD before I proceed.",
            "sentry_warning": "You are interfering with things you cannot begin to understand. Step away from this workstation.",
        },
    }
    lang_map = table.get(code, table["ta"])
    tmpl = lang_map.get(key, table["en"].get(key, key))
    try:
        return tmpl.format(**kwargs)
    except Exception:
        return tmpl


def localize_common_tool_result(fn_name: str, result: str, lang: Optional[str] = None) -> str:
    """Translate deterministic English tool return strings into active language when TTS speaks directly or as LLM fallback."""
    code = normalize_response_language(lang) or get_response_language()
    res = str(result or "").strip()
    if code == "en" or not res:
        return res

    # Opened <App>.
    m_open = re.match(r"^Opened\s+(.+?)\.?$", res, re.IGNORECASE)
    if m_open:
        app = m_open.group(1)
        if code == "ta":
            return f"{app} திறக்கப்பட்டது."
        if code == "hi":
            return f"{app} खोल दिया गया है।"
        if code == "te":
            return f"{app} తెరవబడింది."

    m_fail_open = re.match(r"^Failed to open\s+(.+?):\s*(.+)$", res, re.IGNORECASE)
    if m_fail_open:
        app, err = m_fail_open.group(1), m_fail_open.group(2)
        if code == "ta":
            return f"{app} திறக்க முடியவில்லை: {err}"
        if code == "hi":
            return f"{app} खोलने में विफल रहा: {err}"
        if code == "te":
            return f"{app} తెరవడంలో విఫలమైంది: {err}"

    m_msg = re.match(r"^Message sent to\s+(.+?)\s+via\s+(.+?)\.?$", res, re.IGNORECASE)
    if m_msg:
        rec, plat = m_msg.group(1), m_msg.group(2)
        if code == "ta":
            return f"{plat} வழியாக {rec} க்கு செய்தி அனுப்பப்பட்டது."
        if code == "hi":
            return f"{plat} के माध्यम से {rec} को संदेश भेज दिया गया है।"
        if code == "te":
            return f"{plat} ద్వారా {rec} కి సందేశం పంపబడింది."

    if fn_name in ("whatsapp_voice_call", "whatsapp_video_call", "whatsapp_end_call"):
        m_call = re.match(r"^Calling\s+(.+?)\s+on WhatsApp", res, re.IGNORECASE)
        if m_call and code == "ta":
            return f"வாட்ஸ்அப்பில் {m_call.group(1)} க்கு கால் செய்யப்படுகிறது."
        m_vcall = re.match(r"^Starting WhatsApp video call with\s+(.+?)\.?$", res, re.IGNORECASE)
        if m_vcall and code == "ta":
            return f"வாட்ஸ்அப்பில் {m_vcall.group(1)} உடன் வீடியோ கால் தொடங்கப்படுகிறது."
        if "call ended" in res.lower() and code == "ta":
            return "வாட்ஸ்அப் அழைப்பு துண்டிக்கப்பட்டது."

    return res


def initialize_language_system() -> str:
    """Ensure Tamil default is persisted on startup and return active language code."""
    return ensure_default_response_language()
