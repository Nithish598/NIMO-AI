"""
Exact Voice-to-WhatsApp Verbatim Message & Recipient Extractor for ULTRON.

Guarantees:
1. Separates command framing (prefix/recipient/suffix) from the exact message payload.
2. Preserves the original script, wording, spelling, capitalization, and punctuation
   verbatim — NEVER translates, paraphrases, summarizes, or expands the message.
3. Separates command language from message language (e.g. Tanglish instruction with
   English or Tamil-script payload).
4. Resolves multi-candidate STT results (Tamil / Tanglish / English / Hindi / Telugu)
   without transliterating spoken English greetings/phrases into Tamil phonetics or
   converting requested Tamil script into English.
5. Flags uncertain/empty extractions so ULTRON asks the user to repeat or confirm
   instead of inventing or guessing words.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Optional, Sequence
import uuid

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")

# Common genuine English words likely to appear in WhatsApp messages/greetings.
# Used ONLY when choosing between Google `en-IN` and `ta-IN` hypotheses for spoken audio
# (e.g. avoiding `ta-IN` transliterating "Hi" -> "ஹாய்" or "what are you doing" -> "வாட் ஆர் யூ டூயிங்").
_ENGLISH_MESSAGE_WORDS = {
    "a", "about", "after", "all", "already", "also", "am", "an", "and", "any",
    "are", "as", "ask", "at", "available", "back", "be", "because", "been",
    "before", "bro", "brother", "busy", "but", "by", "bye", "call", "calling",
    "can", "check", "class", "college", "come", "coming", "cool", "could",
    "day", "did", "dinner", "do", "doing", "done", "don't", "dont", "dude",
    "evening", "fine", "for", "free", "friend", "from", "get", "getting",
    "go", "going", "good", "got", "great", "guy", "guys", "had", "happy",
    "has", "have", "he", "hello", "help", "here", "hey", "hi", "home", "hour",
    "hours", "how", "i", "if", "i'll", "ill", "i'm", "im", "in", "into", "is",
    "it", "it's", "its", "just", "know", "late", "later", "let", "like", "link",
    "lunch", "ma", "make", "man", "many", "maybe", "me", "meet", "meeting",
    "minutes", "miss", "mom", "more", "morning", "my", "need", "new", "nice",
    "night", "no", "not", "notes", "now", "number", "of", "off", "office",
    "ok", "okay", "on", "one", "only", "or", "other", "our", "out", "over",
    "phone", "pic", "please", "pls", "plz", "reach", "reached", "ready",
    "really", "reply", "right", "room", "said", "same", "say", "see", "send",
    "sent", "she", "sir", "sister", "so", "some", "soon", "sorry", "start",
    "still", "stop", "study", "take", "talk", "tell", "text", "thank", "thanks",
    "that", "the", "their", "them", "then", "there", "these", "they", "thing",
    "think", "this", "time", "to", "today", "tomorrow", "tonight", "too",
    "update", "up", "urgent", "us", "wait", "waiting", "want", "was", "way",
    "we", "welcome", "well", "went", "were", "what", "what's", "whats",
    "when", "where", "which", "who", "why", "will", "with", "work", "working",
    "would", "yeah", "yes", "yesterday", "you", "your", "you're", "youre",
}

_TANGLISH_MESSAGE_WORDS = {
    "aama", "ama", "ah", "anga", "anupu", "anuppu", "anuppunga", "apparam", "da", "de",
    "di", "ena", "enna", "epdi", "eppadi", "ethana", "inga", "illa", "illai", "ippo",
    "iruka", "irukka", "irukke", "irukken", "irukku", "kaalai", "kitta",
    "konjam", "kooda", "la", "ma", "machan", "macha", "mama", "mudiyaadhu",
    "mudiyadhu", "mudiyala", "mudiyathu", "naan", "naalaikku", "nalaikku",
    "nalla", "nanba", "ne", "nee", "neenga", "oru", "pa", "paaren", "paaru", "pandra",
    "pandre", "pandren", "pani", "panna", "pannala", "panni", "pannu", "panra", "panre",
    "panren", "panringa", "pesu", "poda", "podu", "poga", "pogalam", "poren", "saapadu",
    "saaptiya", "saptiya", "sapteya", "saptiyan", "sari", "seri", "sollu", "sollunga",
    "summa", "thambi", "than", "thaan", "ulla", "unaku", "unakku", "unga", "vaa",
    "vaanga", "vanakkam", "vandhu", "vara", "varala", "varan", "varen", "varra",
    "varuva", "venum", "veetla", "veetuku",
}

# Stop/command words that must NEVER be accepted as a WhatsApp contact name
_INVALID_RECIPIENT_WORDS = {
    "open", "launch", "start", "close", "whatsapp", "wp", "wapp", "wa", "telegram",
    "message", "msg", "text", "sms", "mail", "email", "chat", "contact", "call",
    "send", "type", "tell", "say", "reply", "search", "find",
    "hi", "hai", "hello", "hey", "ok", "okay", "sari", "seri", "please", "pls",
    "pani", "panni", "pannu", "pannunga", "panna", "podu", "anupu", "anuppu",
    "sollu", "sollunga", "vanakkam", "vandhu", "in", "on", "to", "for", "my", "me",
    "the", "a", "an", "and", "then", "now", "here", "there", "please", "ultron", "jarvis",
    "சரி", "ஓகே", "இப்ப", "இப்போ", "வாட்சப்", "வாட்ஸ்அப்", "ஓபன்", "பண்ணு", "பண்ணி",
    "மெசேஜ்", "அனுப்பு", "போடு", "வந்து", "ஹாய்", "ஹலோ", "என்ன",
}

# Deterministic offline Tanglish -> Tamil script mapping (used ONLY when user explicitly
# asks for Tamil script output, e.g. "... nu Tamil-la anuppu" — NEVER auto-translated!).
_TANGLISH_TO_TAMIL_WORDS: dict[str, str] = {
    "nee": "நீ",
    "ne": "நீ",
    "neenga": "நீங்கள்",
    "naan": "நான்",
    "enna": "என்ன",
    "ena": "என்ன",
    "panra": "பண்ற",
    "pandra": "பண்ற",
    "panre": "பண்றே",
    "pandre": "பண்றே",
    "panren": "பண்றேன்",
    "pandren": "பண்றேன்",
    "panringa": "பண்றீங்க",
    "pannu": "பண்ணு",
    "epdi": "எப்படி",
    "eppadi": "எப்படி",
    "irukka": "இருக்க",
    "iruka": "இருக்க",
    "irukke": "இருக்கே",
    "irukken": "இருக்கேன்",
    "irukku": "இருக்கு",
    "saaptiya": "சாப்டியா",
    "saptiya": "சாப்டியா",
    "sapteya": "சாப்டியா",
    "saptiyan": "சாப்டியா",
    "naalaikku": "நாளைக்கு",
    "nalaikku": "நாளைக்கு",
    "innikku": "இன்னைக்கு",
    "innaikku": "இன்னைக்கு",
    "vara": "வர",
    "varala": "வரல",
    "varen": "வரேன்",
    "varren": "வர்றேன்",
    "mudiyaadhu": "முடியாது",
    "mudiyadhu": "முடியாது",
    "mudiyathu": "முடியாது",
    "mudiyala": "முடியல",
    "illa": "இல்ல",
    "illai": "இல்லை",
    "aama": "ஆமா",
    "ama": "ஆமா",
    "sari": "சரி",
    "seri": "சரி",
    "inga": "இங்க",
    "anga": "அங்க",
    "ippo": "இப்போ",
    "apparam": "அப்புறம்",
    "konjam": "கொஞ்சம்",
    "vanakkam": "வணக்கம்",
    "nandri": "நன்றி",
    "hi": "ஹாய்",
    "hai": "ஹாய்",
    "hello": "ஹலோ",
    "bye": "பாய்",
    "nalla": "நல்ல",
    "da": "டா",
    "di": "டி",
    "ma": "மா",
    "pa": "பா",
    "bro": "ப்ரோ",
    "macha": "மச்சா",
    "machan": "மச்சான்",
    "nanba": "நண்பா",
    "unaku": "உனக்கு",
    "unakku": "உனக்கு",
    "veetla": "வீட்ல",
    "veetuku": "வீட்டுக்கு",
    "poren": "போறேன்",
    "pogalam": "போகலாம்",
    "venum": "வேணும்",
    "vendaam": "வேண்டாம்",
    "vendam": "வேண்டாம்",
    "summa": "சும்மா",
    "than": "தான்",
    "thaan": "தான்",
    "onnum": "ஒன்னும்",
}


def transliterate_tanglish_to_tamil(text: str) -> tuple[str, bool]:
    """Deterministically convert Tanglish words into Tamil script WITHOUT an LLM.

    Returns (converted_text, all_known). Preserves punctuation and spaces exactly.
    """
    if not text or not text.strip():
        return "", False
    if _TAMIL_RE.search(text):
        return text, True
    tokens = re.findall(r"[A-Za-z]+|[^A-Za-z]+", text)
    out: list[str] = []
    word_count = 0
    known_count = 0
    for tok in tokens:
        if tok.isalpha():
            word_count += 1
            mapped = _TANGLISH_TO_TAMIL_WORDS.get(tok.lower())
            if mapped:
                known_count += 1
                out.append(mapped)
            else:
                out.append(tok)
        else:
            out.append(tok)
    if word_count == 0:
        return text, False
    return "".join(out), (known_count == word_count)


# Canonical Latin contact normalization for Tamil-script & spelling variants
_INDIC_CONTACT_ALIASES: dict[str, str] = {
    "நிதீஷ்": "nithish",
    "நிதிஷ்": "nithish",
    "நிதீஷ்குமார்": "nithish kumar",
    "நிதிஷ்குமார்": "nithish kumar",
    "கௌதம்": "gowtham",
    "கெளதம்": "gowtham",
    "கவுதம்": "gowtham",
    "கிரீஷ்": "girish",
    "கிரிஷ்": "girish",
    "தாஸ்": "dass",
    "சதீஷ்": "sathish",
    "சதிஷ்": "sathish",
    "கார்த்திக்": "karthik",
    "பிரவீன்": "praveen",
    "அருண்": "arun",
    "விஜய்": "vijay",
    "சூர்யா": "surya",
    "பாலா": "bala",
    "அஜித்": "ajith",
    "ராகுல்": "rahul",
}


def normalize_contact_query(name: str) -> str:
    """Normalize Tamil-script or trailing-case contact names cleanly for WhatsApp search."""
    raw = (name or "").strip()
    m_after_open = re.search(
        r"(?:whatsapp|வாட்ஸ்அப்|வாட்சப்)?\s*(?:open|ஓபன்|திற)?\s*(?:panni|pani|bani|banne|pannu|பண்ணி|பண்ணு|and|la|ல)\s+(.+)$",
        raw,
        flags=re.IGNORECASE,
    )
    if m_after_open and m_after_open.group(1).strip():
        raw = m_after_open.group(1).strip()
    try:
        from core.contact_resolver import clean_spoken_contact
        s = clean_spoken_contact(raw)
    except Exception:
        s = raw.strip(" ,.:;!?-\"'")
        s = re.sub(r"\s+(?:contact|chat|number|bro|sir|id)\s*$", "", s, flags=re.IGNORECASE).strip()
        s = re.sub(r"(?:-?\s*(?:oda|udaiya|kitta|ku|kku|ukku|ko|ki|கா|க்கு|உக்கு|கிட்ட))$", "", s, flags=re.IGNORECASE).strip()
    # Clean truncated Tamil vowel 'கௌதம' -> 'கௌதம்'
    if s in _INDIC_CONTACT_ALIASES:
        return _INDIC_CONTACT_ALIASES[s]
    for ta_name, lat_name in _INDIC_CONTACT_ALIASES.items():
        if s == ta_name or (len(s) >= 3 and ta_name.startswith(s)):
            return lat_name
    return s


def is_valid_recipient_name(name: str) -> bool:
    """True when extracted recipient looks like a genuine contact name (not 'open' / 'whatsapp')."""
    s = normalize_contact_query(name).strip()
    if not s or len(s) < 2:
        return False
    low = s.lower()
    if low in _INVALID_RECIPIENT_WORDS:
        return False
    tokens = low.split()
    if all(t in _INVALID_RECIPIENT_WORDS for t in tokens):
        return False
    # Reject leaked command phrases (e.g. ASR garble 'WhatsApp open bani Nitish')
    if any(t in ("whatsapp", "telegram", "panni", "bani", "pannu", "message", "open") for t in tokens):
        return False
    return True

_EXPLICIT_TAMIL_SCRIPT_RE = re.compile(
    r"(?:\b(?:in\s+tamil|tamil(?:\s*-\s*|\s+)(?:la|il|ukku|script)|thamizh(?:\s*-\s*|\s+)(?:la|il))\b"
    r"|தமிழ(?:ில்|்ல|ுக்கு))",
    re.IGNORECASE,
)
_EXPLICIT_TANGLISH_SCRIPT_RE = re.compile(
    r"\b(?:in\s+tanglish|tanglish(?:\s*-\s*|\s+)(?:la|il|ukku|script|mein|me)?)\b",
    re.IGNORECASE,
)
_EXPLICIT_ENGLISH_SCRIPT_RE = re.compile(
    r"\b(?:in\s+english|english(?:\s*-\s*|\s+)(?:la|il|ukku|script|mein|me))\b",
    re.IGNORECASE,
)
_EXPLICIT_HINDI_SCRIPT_RE = re.compile(
    r"(?:\b(?:in\s+hindi|hindi(?:\s*-\s*|\s+)(?:mein|me|la|il|script))\b|हिंदी\s*में)",
    re.IGNORECASE,
)
_EXPLICIT_TELUGU_SCRIPT_RE = re.compile(
    r"(?:\b(?:in\s+telugu|telugu(?:\s*-\s*|\s+)(?:lo|la|il|script))\b|తెలుగులో)",
    re.IGNORECASE,
)

# Command signals separating calls / app-launch-only from messaging
_CALL_ONLY_RE = re.compile(
    r"\b(?:voice\s+call|video\s+call|audio\s+call|call\s+pannu|call\s+karo|ring\s+to|cut\s+(?:the\s+)?call|end\s+(?:the\s+)?call|hang\s+up)\b",
    re.IGNORECASE,
)
_MSG_INTENT_SIGNAL_RE = re.compile(
    r"(?:\b(?:message|msg|text|type|send|annuppu|anuppu|anupu|anuppunga|bhejo|pampu|sollu|sollunga|bolo|boliye|cheppu)\b"
    r"|மெசேஜ்|அனுப்பு|அனுப்புங்கள்|சொல்லு|சொல்லுங்கள்|मैसेज|भेजो|बोलो|మెసేజ్|పంపు|చెప్పు)",
    re.IGNORECASE,
)

# Wake & conversational filler prefixes (e.g. "சரி,", "ஓகே.", "ULTRON,")
_WAKE_PREFIX_RE = re.compile(
    r"^(?:\s*(?:(?:hey|hi|ok|okay|sari|seri|சரி|ஓகே|இப்ப|இப்போ|please|pls)\s*[,:\-!\.]*\s+)?)+"
    r"(?:(?:ultron|jarvis|அல்ட்ரான்|अल्ट्रॉन|అల్ట్రాన్)\s*[,:\-!\.\s]+)?",
    re.IGNORECASE,
)

# Platform opening filler before recipient (handles 'panni', 'pani', 'pannu.', 'WhatsApp-ல்', 'ஓபன் பண்ணி', 'ஓபன் பண்ணு.')
_OPEN_PLATFORM_PREFIX_RE = re.compile(
    r"^(?:(?:please|pls|ok|okay|sari|சரி|ஓகே|இப்ப|இப்போ)\s*[,.\-!]?\s*)*"
    r"(?:(?:open|launch|start|use)\s+(?:the\s+)?(?:whatsapp|வாட்சப்|வாட்ஸ்அப்|telegram|signal|discord|instagram|messenger)\s*"
    r"(?:(?:and|&|then|pannittu|pannitu|panni|pani|pannu|karke|kar|chesi|ஓபன்\s*பண்ணி|ஓபன்\s*பண்ணு|திறந்து)[.,\s]*)?"
    r"|(?:whatsapp|வாட்சப்|வாட்ஸ்அப்|telegram|signal|discord|instagram|messenger)\s*"
    r"(?:-\s*(?:la|lo|il|me|mein|வில்|ல்|ல|में|లో)\s*|\s+(?:la|lo|il|me|mein|வில்|ல்|ல|में|లో)\s+|"
    r"\s*(?:open|ஓபன்)\s*(?:pannittu|pannitu|panni|pani|pannu|பண்ணி|பண்ணு|karke|kar|chesi|and)[.,\s]*|"
    r"\s+திறந்து[.,\s]*|\s+खोलके[.,\s]*|\s+खोलकर[.,\s]*|\s+ఓపెన్\s*చేసి[.,\s]*))+",
    re.IGNORECASE,
)

# Trailing command clauses — ordered most-specific first; always anchors to the END ($).
_LANGUAGE_MODIFIER = (
    r"(?:(?:in\s+)?(?:tamil|english|tanglish|hindi|telugu)"
    r"|(?:tamil|english|tanglish|hindi|telugu)\s*[-]?\s*(?:la|lo|il|me|mein|ukku)"
    r"|தமிழ(?:ில்|்ல)|ஆங்கிலத்தில்|இந்தியில்|తెలుగులో)"
)

_QUOTATIVE_JOIN = r"(?:nu|nnu|nra|ndra|endru|ena|ani|ki|னு|நு|ன்னு|என்று|என|अनि|అని)"
_MSG_NOUN = r"(?:whatsapp\s+)?(?:message|msg|text|sms|மெசேஜ்|மெஸேஜ்|செய்தி|டெக்ஸ்ட்|मैसेज|संदेश|మెసేజ్|సందేశం)"
_MSG_VERB = (
    r"(?:send\s+(?:pannu|pannunga|karo|pampu)?|type\s+(?:pannu|pannunga)?|"
    r"pannu(?:nga)?|panni|pani|anuppu(?:nga)?|anupu|anupru|podu(?:nga)?|sollu(?:nga)?|"
    r"bhejo|karo|kardo|likho|bolo|pampu|cheppu|send|"
    r"சென்ட்\s*(?:பண்ணு(?:ங்கள்)?|பண்ணி)?|செண்ட்\s*(?:பண்ணு(?:ங்கள்)?|பண்ணி)?|"
    r"டைப்\s*(?:பண்ணு(?:ங்கள்)?)?|டெக்ஸ்ட்\s*(?:பண்ணு(?:ங்கள்)?)?|"
    r"பண்ணு(?:ங்கள்)?|அனுப்பு(?:ங்கள்)?|சொல்லு(?:ங்கள்)?|போடு(?:ங்கள்)?|"
    r"भेजो|करो|लिखो|పంపు|పంపించు|చెప్పు)"
)

# Command-noise detector — catches leaked Tamil/Tanglish verbs/quotatives before sending
_LEAKED_CMD_NOISE_RE = re.compile(
    r"(?:[\"'\u201c\u201d](?:ன்னு|னு|நு)|"
    r"(?:ன்னு|னு|நு)\s*(?:சென்ட்|செண்ட்|மெசேஜ்|மெஸேஜ்|அனுப்பு|போடு|பண்ணு|சொல்லு)|"
    r"\b(?:message\s+pannu|msg\s+pannu|msg\s+podu|send\s+pannu|nu\s+anupu|nu\s+anuppu|nu\s+msg)\b|"
    r"(?:சென்ட்\s*பண்ணு|செண்ட்\s*பண்ணு|மெசேஜ்\s*போடு|மெசேஜ்\s*பண்ணு|மெசேஜ்\s*அனுப்பு))",
    re.IGNORECASE | re.UNICODE,
)


def has_leaked_command_noise(text: str) -> bool:
    """True when an extracted string still contains command boilerplate (e.g. '\"Hi\"ன்னு சென்ட் பண்ணு')."""
    s = (text or "").strip()
    if not s:
        return True
    if _LEAKED_CMD_NOISE_RE.search(s):
        return True
    # Stray paired outer quotes around a short greeting or word with attached Tamil suffix
    if re.search(r"[\"'\u201d]\s*(?:ன்னு|னு|நு|சென்ட்|பண்ணு|போடு|அனுப்பு)", s):
        return True
    return False


def sanitize_outgoing_message(text: str) -> str:
    """Final safe sanitizer removing ONLY leaked command verbs / quotatives / wrapping quotes.

    Never translates, rewrites, or adds words to legitimate message content.
    """
    s = (text or "").strip()
    if not s:
        return ""
    for _ in range(3):
        prev = s
        s, had = _strip_trailing_command_suffix(s)
        # Strip wrapping quotes even if suffix was attached right after closing quote
        if len(s) >= 2 and (
            (s[0] == '"' and s[-1] == '"')
            or (s[0] == "'" and s[-1] == "'")
            or (s[0] == "\u201c" and s[-1] == "\u201d")
        ):
            s = s[1:-1].strip()
        if s == prev and not had:
            break
    # Strip trailing dangling Tamil quotative after a quote (e.g. '"Hi"ன்னு' -> 'Hi')
    s = re.sub(r"([\"'\u201d\u2019])\s*(?:ன்னு|னு|நு)[\s.!?]*$", r"\1", s).strip()
    if len(s) >= 2 and (
        (s[0] == '"' and s[-1] == '"')
        or (s[0] == "'" and s[-1] == "'")
        or (s[0] == "\u201c" and s[-1] == "\u201d")
    ):
        s = s[1:-1].strip()
    if s.lower() in {"send", "sent", "message", "msg", "சென்ட்", "சென்ட் பண்ணு", "மெசேஜ்", "மெசேஜ் போடு", "அனுப்பு"}:
        return ""
    return s

_TRAILING_SUFFIX_PATTERNS: tuple[re.Pattern[str], ...] = (
    # "... nu Tamil-la message pannu" / "\"Hi\"ன்னு மெசேஜ் போடு" / "... mein message pani"
    re.compile(
        rf"(?:\s+|(?<=[\"'\u201d\u2019\u0B80-\u0BFF]))(?:(?:{_QUOTATIVE_JOIN}|mein|me)\s+)?(?:{_LANGUAGE_MODIFIER}\s+)?{_MSG_NOUN}\s+{_MSG_VERB}(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?[\s.!?।]*$",
        re.IGNORECASE,
    ),
    # "... Tamil-la message" / "... message pannu" / "... message"
    re.compile(
        rf"(?:\s+|(?<=[\"'\u201d\u2019\u0B80-\u0BFF]))(?:(?:{_QUOTATIVE_JOIN}|mein|me)\s+)?(?:{_LANGUAGE_MODIFIER}\s+)?{_MSG_NOUN}[\s.!?।]*$",
        re.IGNORECASE,
    ),
    # "... nu Tamil-la anuppu / sollu / send" / "\"Hi Gautham\"ன்னு அனுப்பு."
    re.compile(
        rf"(?:\s+|(?<=[\"'\u201d\u2019\u0B80-\u0BFF])){_QUOTATIVE_JOIN}(?:\s+{_LANGUAGE_MODIFIER})?\s+{_MSG_VERB}(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?[\s.!?।]*$",
        re.IGNORECASE,
    ),
    # "... ஹாய்னு மெசேஜ் போடு" -> strip attached 'னு'/'ன்னு'/'நு' before verb
    re.compile(
        rf"(?:{_QUOTATIVE_JOIN})(?:\s+{_LANGUAGE_MODIFIER})?\s+(?:{_MSG_NOUN}\s+)?{_MSG_VERB}(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?[\s.!?।]*$",
        re.IGNORECASE,
    ),
    # "... anuppu / send pannu / bhejo / pampu / sollu" (safe action verbs at very end)
    re.compile(
        r"\s+(?:in\s+(?:tamil|english|tanglish|hindi|telugu)\s+)?"
        r"(?:send\s+pannu(?:nga)?|anuppu(?:nga)?|anupu|anupru|sollu(?:nga)?|bhejo|pampu|pampinchu|அனுப்பு(?:ங்கள்)?|சொல்லு(?:ங்கள்)?|भेजो|పంపు)"
        r"(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?[\s.!?।]*$",
        re.IGNORECASE,
    ),
    # "... nu WhatsApp la" / "... என்று வாட்ஸ்அப்" trailing platform residue after verb strip
    re.compile(
        rf"(?:\s+|(?<=[\"'\u201d\u2019]))(?:{_QUOTATIVE_JOIN}\s+)?(?:whatsapp|வாட்ஸ்அப்|வாட்சப்)(?:[-\s]*(?:la|lo|le|ல|ில்))?[\s.!?।]*$",
        re.IGNORECASE,
    ),
    # "... nu sollu" / "... nu" / "\"Hi\"ன்னு" / "ஹாய்னு" dangling quotative
    re.compile(
        rf"(?:\s+|(?<=[\"'\u201d\u2019])){_QUOTATIVE_JOIN}(?:\s+{_LANGUAGE_MODIFIER})?[\s.!?।]*$",
        re.IGNORECASE,
    ),
    # Attached Tamil quotative directly after a Tamil word (e.g. "ஹாய்னு" -> "ஹாய்")
    re.compile(
        r"(?<=[\u0B80-\u0BFF])(?:ன்னு|னு|நு)[\s.!?।]*$",
        re.UNICODE,
    ),
    # "... nu Tamil-la" / "... Tamil-la"
    re.compile(
        rf"(?:\s+|(?<=[\"'\u201d\u2019]))(?:{_QUOTATIVE_JOIN}\s+)?{_LANGUAGE_MODIFIER}[\s.!?।]*$",
        re.IGNORECASE,
    ),
)

# Recipient + body patterns applied AFTER stripping wake word + "open WhatsApp panni" filler.
_RECIPIENT_BODY_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 0. "<Recipient>-oda chat (open panni) <body...>"
    re.compile(
        r"^(?P<rec>[\w\u0B80-\u0BFF\u0900-\u097F\u0C00-\u0C7F][\w.\s\u0B80-\u0BFF\u0900-\u097F\u0C00-\u0C7F]{0,32}?)"
        r"(?:\s*-\s*|\s+)(?:oda|udaiya|chat(?:\s*-\s*|\s+)la|contact(?:\s*-\s*|\s+)ku)\s+(?:chat\s+)?(?:open\s+(?:panni|pani|pannittu|and)\s+)?(?P<body>.+)$",
        re.IGNORECASE | re.UNICODE,
    ),
    # 1a. "<Recipient>-ku / K. / kitta / contact-ku / கா / க்கு / ko / ki <body...>"
    re.compile(
        r"^(?P<rec>[\w\u0B80-\u0BFF\u0900-\u097F\u0C00-\u0C7F][\w.\s\u0B80-\u0BFF\u0900-\u097F\u0C00-\u0C7F]{0,35}?)"
        r"(?:\s*-\s*|\s+)(?:contact\s*-\s*ku|ku|kku|ukku|k\.|kitta|ko|ka|ki|ke|க்கு|உக்கு|கா|கிட்ட|को|కి)\s*[,:\-]?\s+(?P<body>.+)$",
        re.IGNORECASE | re.UNICODE,
    ),
    # 1b. Attached Latin/Mixed + Tamil/Tanglish suffix: "Girishku ...", "Nitishக்கு ...", "கிரீஷுக்கு ...", "நிதீஷ்குமார் ..."
    re.compile(
        r"^(?P<rec>[A-Za-z][A-Za-z0-9_.]{1,28}?)(?:\s*-\s*)?(?:ukku|kku|ku|க்கு|உக்கு|கிட்ட)\s+(?P<body>.+)$",
        re.IGNORECASE | re.UNICODE,
    ),
    re.compile(
        r"^(?P<rec>[\u0B80-\u0BFF][\u0B80-\u0BFF\s]{1,28}?)(?:\s*-\s*|\s+)?(?:ுக்கு|க்கு|கிட்ட)\s+(?P<body>.+)$",
        re.UNICODE,
    ),
    # 1c. Natural Tamil WhatsApp-ல் <Recipient> <msg>ன்னு மெசேஜ் போடு (no suffix on recipient!)
    re.compile(
        r"^(?P<rec>[\u0B80-\u0BFF]{2,28})\s+(?P<body>.+?(?:னு|நு|ன்னு)\s+(?:மெசேஜ்|செய்தி)\s+(?:போடு|அனுப்பு|பண்ணு)[\s.!?]*)$",
        re.UNICODE,
    ),
    # 2. English: "(send/type/text/write/drop) (a) (WhatsApp) message/msg/text to <Recipient> (on WhatsApp) (saying/that/as/:/-) <body...>"
    re.compile(
        r"^(?:send|type|text|write|drop)\s+(?:a\s+|an\s+)?(?:(?:whatsapp|telegram|instagram|signal|discord|messenger)\s+)?(?:message|msg|text)?\s*"
        r"to\s+(?P<rec>[A-Za-z0-9_.\u0B80-\u0BFF\u0900-\u097F\u0C00-\u0C7F ]{1,32}?)"
        r"(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?"
        r"\s*(?:saying|that|as|like|with|:|-|,|\s+)\s*(?P<body>.+)$",
        re.IGNORECASE | re.UNICODE,
    ),
    # 3. English: "(send/type/text) <body...> to <Recipient> (on WhatsApp)"
    re.compile(
        r"^(?:send|type|text|write)\s+(?:the\s+message\s+)?(?P<body>.+?)\s+to\s+"
        r"(?P<rec>[A-Za-z0-9_.\u0B80-\u0BFF\u0900-\u097F\u0C00-\u0C7F ]{1,32}?)"
        r"(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?[\s.!?।]*$",
        re.IGNORECASE | re.UNICODE,
    ),
    # 4. English: "(send/message/msg/text/tell/whatsapp) <Recipient> (on WhatsApp) (saying/that/:/-) <body...>"
    re.compile(
        r"^(?:send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+to|send|message|msg|text|tell|whatsapp)\s+"
        r"(?P<rec>[A-Za-z0-9_.\u0B80-\u0BFF\u0900-\u097F\u0C00-\u0C7F]{1,28})"
        r"(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?"
        r"(?:\s*[:\-]\s*|\s+(?:saying|that|as)\s+|\s+)(?P<body>.+)$",
        re.IGNORECASE | re.UNICODE,
    ),
)

_COMMAND_ONLY_BODY_RE = re.compile(
    rf"^(?:{_QUOTATIVE_JOIN}\s+)?(?:{_LANGUAGE_MODIFIER}\s+)?(?:{_MSG_NOUN}(?:\s+{_MSG_VERB})?|{_MSG_VERB})(?:\s+(?:on|via|in)\s+(?:whatsapp|telegram|instagram|signal|discord|messenger))?[\s.!?।]*$",
    re.IGNORECASE,
)

_REC_TRAILING_CONNECTORS = re.compile(
    r"\s+(?:on|via|in|to|saying|that|nu|nnu|ko|ki|ku|kku)$",
    re.IGNORECASE,
)


@dataclass
class ExtractedMessageCommand:
    matched: bool
    receiver: str
    message_text: str
    platform: str = "WhatsApp"
    source_transcript: str = ""
    source_lang: str = ""
    confidence: Optional[float] = None
    uncertain: bool = False
    reason: str = ""


def detect_requested_script(text: str) -> str:
    """Return explicit script instruction if user stated one ('ta', 'tanglish', 'en', 'hi', 'te'), else ''."""
    s = text or ""
    if _EXPLICIT_TAMIL_SCRIPT_RE.search(s):
        return "ta"
    if _EXPLICIT_TANGLISH_SCRIPT_RE.search(s):
        return "tanglish"
    if _EXPLICIT_ENGLISH_SCRIPT_RE.search(s):
        return "en"
    if _EXPLICIT_HINDI_SCRIPT_RE.search(s):
        return "hi"
    if _EXPLICIT_TELUGU_SCRIPT_RE.search(s):
        return "te"
    return ""


def _detect_platform(text: str, default: str = "WhatsApp") -> str:
    low = (text or "").lower()
    if any(k in low for k in ("telegram", "tg ")):
        return "Telegram"
    if "instagram" in low or "insta " in low:
        return "Instagram"
    if "messenger" in low:
        return "Messenger"
    if "signal" in low:
        return "Signal"
    if "discord" in low:
        return "Discord"
    return default or "WhatsApp"


def _strip_outer_quotes_and_noise(body: str, had_trailing_suffix: bool) -> str:
    """Trim outer wrapper whitespace/quotes/fillers without altering internal wording."""
    s = body.strip()
    if not s:
        return ""
    # Leading quotative / filler residue ("Girish-ku that Hi", "Nithish-ku oru Hi", "அதிக்கு வந்து ஹாய்")
    s = re.sub(r"^(?:saying|that|ki|oru|ஒரு|வந்து|என்று|அని)\s+", "", s, flags=re.IGNORECASE).strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'") or (s[0] == "\u201c" and s[-1] == "\u201d")):
        s = s[1:-1].strip()
    if not had_trailing_suffix and s.endswith(".") and s.count(".") == 1 and not s.endswith(".."):
        s = s[:-1].rstrip()
    return s


def _strip_trailing_command_suffix(body: str) -> tuple[str, bool]:
    """Iteratively remove trailing command boilerplate (max 2 passes) while preserving payload."""
    cur = body.strip()
    stripped_any = False
    for _ in range(3):
        matched_this_pass = False
        for pat in _TRAILING_SUFFIX_PATTERNS:
            m = pat.search(cur)
            if m and m.start() > 0:
                candidate = cur[:m.start()].rstrip(" ,:-")
                if candidate:
                    cur = candidate
                    stripped_any = True
                    matched_this_pass = True
                    break
        if not matched_this_pass:
            break
    return cur, stripped_any


_NON_MESSAGING_TARGET_RE = re.compile(
    r"\b(?:notepad|chrome|google\s+chrome|chat\s*gpt|browser|file\s+explorer|desktop|folder|screen|page|youtube|google)\b|"
    r"நோட்பேட்|குரோம்|க்ரோம்|ஸ்க்ரீன்",
    re.IGNORECASE,
)
_MESSAGING_PLATFORM_RE = re.compile(
    r"\b(?:whatsapp|wapp|telegram|signal|discord|messenger)\b|வாட்ஸ்அப்|வாட்சப்",
    re.IGNORECASE,
)


def is_whatsapp_message_intent(text: str) -> bool:
    """True when text genuinely instructs sending a chat message (never hijacks Notepad/Chrome/ChatGPT/Screen)."""
    s = (text or "").strip()
    if not s:
        return False
    # Never hijack explicit voice/video call or hang-up commands
    if _CALL_ONLY_RE.search(s) and not _MSG_INTENT_SIGNAL_RE.search(s):
        return False
    # CRITICAL GUARD: Never hijack Notepad dictation, Chrome typing/search, ChatGPT, or Screen reading!
    if _NON_MESSAGING_TARGET_RE.search(s) and not _MESSAGING_PLATFORM_RE.search(s):
        return False
    if _MESSAGING_PLATFORM_RE.search(s):
        if _MSG_INTENT_SIGNAL_RE.search(s):
            return True
        if not _CALL_ONLY_RE.search(s):
            parsed = extract_whatsapp_message(s)
            return parsed.matched
        return False
    # Without an explicit messaging platform name, require genuine message-sending framing (not bare "type"/"sollu")
    if re.search(r"\b(?:message|msg|sms|send\s+(?:a\s+)?(?:message|msg|text)|anuppu|anuppunga|bhejo|pampu)\b|மெசேஜ்|அனுப்பு|मैसेज|भेजो", s, re.IGNORECASE):
        return True
    return False


def extract_whatsapp_message(
    transcript: str,
    default_platform: str = "WhatsApp",
) -> ExtractedMessageCommand:
    """Deterministically extract exact (receiver, message_text) from a single transcript.

    Preserves message_text character-for-character in its original script & casing.
    """
    raw = (transcript or "").strip()
    if not raw:
        return ExtractedMessageCommand(False, "", "", default_platform, raw, reason="empty transcript")

    # Guard: do not misclassify call / end-call commands as text messages
    if _CALL_ONLY_RE.search(raw) and not _MSG_INTENT_SIGNAL_RE.search(raw):
        return ExtractedMessageCommand(False, "", "", default_platform, raw, reason="call command")

    platform = _detect_platform(raw, default=default_platform)

    # Work on a working slice by removing ONLY leading wake word and open-platform prefix
    work = raw
    work = _WAKE_PREFIX_RE.sub("", work, count=1).strip()
    work = _OPEN_PLATFORM_PREFIX_RE.sub("", work, count=1).strip()
    # Clean optional leading filler like "and ", "now "
    work = re.sub(r"^(?:and|then|now|please|pls|பண்ணி|பண்ணிட்டு|और)\s+", "", work, flags=re.IGNORECASE).strip()

    for idx, pat in enumerate(_RECIPIENT_BODY_PATTERNS):
        m = pat.match(work)
        if not m:
            continue
        rec = _REC_TRAILING_CONNECTORS.sub("", (m.group("rec") or "").strip()).strip(" ,:-")
        # Clean stray "whatsapp" inside receiver if pattern 3 captured "Girish on WhatsApp"
        rec = re.sub(r"\s+(?:on|via|in)\s+(?:whatsapp|telegram|signal|discord|instagram|messenger)$", "", rec, flags=re.IGNORECASE).strip()
        rec = normalize_contact_query(rec)
        # Never accept command/filler words like 'open', 'whatsapp', 'message' as recipient!
        if not is_valid_recipient_name(rec):
            continue
        raw_body = (m.group("body") or "").strip()
        if not rec or not raw_body:
            continue

        body_clean, stripped_suffix = _strip_trailing_command_suffix(raw_body)
        body_clean = _strip_outer_quotes_and_noise(body_clean, stripped_suffix)

        if not body_clean:
            return ExtractedMessageCommand(
                matched=False,
                receiver=rec,
                message_text="",
                platform=platform,
                source_transcript=raw,
                uncertain=True,
                reason="message body empty after command stripping",
            )

        # Reject false positives where "body" is merely command boilerplate with no actual message
        if (
            body_clean.lower() in {"message", "msg", "whatsapp", "pannu", "anuppu", "send", "call"}
            or _COMMAND_ONLY_BODY_RE.match(raw_body)
            or _COMMAND_ONLY_BODY_RE.match(body_clean)
        ):
            return ExtractedMessageCommand(
                matched=False,
                receiver=rec,
                message_text="",
                platform=platform,
                source_transcript=raw,
                uncertain=True,
                reason="incomplete message content",
            )

        return ExtractedMessageCommand(
            matched=True,
            receiver=rec,
            message_text=body_clean,
            platform=platform,
            source_transcript=raw,
        )

    return ExtractedMessageCommand(False, "", "", platform, raw, reason="no WhatsApp message pattern matched")


def _english_word_ratio(text: str) -> float:
    tokens = re.findall(r"[A-Za-z']+", (text or "").lower())
    if not tokens:
        return 0.0
    hits = sum(1 for t in tokens if t in _ENGLISH_MESSAGE_WORDS)
    return hits / len(tokens)


def _tanglish_word_ratio(text: str) -> float:
    tokens = re.findall(r"[A-Za-z']+", (text or "").lower())
    if not tokens:
        return 0.0
    hits = sum(1 for t in tokens if t in _TANGLISH_MESSAGE_WORDS)
    return hits / len(tokens)


def _is_latin_only(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    return not (_TAMIL_RE.search(s) or _DEVANAGARI_RE.search(s) or _TELUGU_RE.search(s))


def select_best_extracted_message(
    transcripts: Sequence[tuple[str, str, Optional[float]]],
    *,
    llm_receiver: str = "",
    llm_message: str = "",
    default_platform: str = "WhatsApp",
    prefer_latin_receiver: bool = True,
) -> ExtractedMessageCommand:
    """Given candidate (lang_key, transcript, confidence) tuples, pick the most faithful
    verbatim extraction while keeping script fidelity across Tamil / Tanglish / English / Hindi / Telugu.
    """
    valid_inputs = [(lk or "", (txt or "").strip(), conf) for lk, txt, conf in transcripts if txt and txt.strip()]
    if not valid_inputs:
        return ExtractedMessageCommand(False, llm_receiver, "", default_platform, uncertain=True, reason="no transcripts")

    full_joined = " ".join(txt for _, txt, _ in valid_inputs)
    requested_script = detect_requested_script(full_joined)

    # Extract candidates from each transcript (and if Google STT provided alternatives, include primary)
    extracted: list[ExtractedMessageCommand] = []
    for lk, txt, conf in valid_inputs:
        ex = extract_whatsapp_message(txt, default_platform=default_platform)
        ex.source_lang = lk
        ex.confidence = conf
        if ex.matched:
            extracted.append(ex)

    if not extracted:
        # Check if any transcript indicated missing/incomplete message body
        for lk, txt, conf in valid_inputs:
            ex_empty = extract_whatsapp_message(txt, default_platform=default_platform)
            if ex_empty.uncertain and ex_empty.receiver:
                ex_empty.source_lang = lk
                ex_empty.confidence = conf
                return ex_empty
        return ExtractedMessageCommand(False, llm_receiver, "", default_platform, reason="could not parse message boundaries")

    # Find best Latin receiver (WhatsApp Desktop contact lists almost always use Latin names like "Girish")
    best_receiver = extracted[0].receiver
    if prefer_latin_receiver:
        latin_recs = [
            e.receiver for e in extracted
            if e.receiver and _is_latin_only(e.receiver)
        ]
        if latin_recs:
            best_receiver = latin_recs[0]
        elif llm_receiver and _is_latin_only(llm_receiver):
            best_receiver = llm_receiver.strip()

    # Score extracted candidates for script & phonetic faithfulness
    def _rank(e: ExtractedMessageCommand) -> float:
        msg = e.message_text
        conf = float(e.confidence) if e.confidence is not None else 0.78
        score = conf

        has_ta = bool(_TAMIL_RE.search(msg))
        has_hi = bool(_DEVANAGARI_RE.search(msg))
        has_te = bool(_TELUGU_RE.search(msg))
        is_lat = _is_latin_only(msg)

        eng_ratio = _english_word_ratio(msg) if is_lat else 0.0
        tan_ratio = _tanglish_word_ratio(msg) if is_lat else 0.0

        if requested_script == "ta":
            if has_ta:
                score += 0.45
            elif is_lat:
                score -= 0.15
        elif requested_script in ("en", "tanglish"):
            if is_lat:
                score += 0.45
                if requested_script == "tanglish" and tan_ratio >= 0.34:
                    score += 0.15
                elif requested_script == "en" and eng_ratio >= 0.5:
                    score += 0.15
        elif requested_script == "hi":
            if has_hi:
                score += 0.45
        elif requested_script == "te":
            if has_te:
                score += 0.45
        else:
            if is_lat:
                if eng_ratio >= 0.5:
                    score += 0.35
                elif tan_ratio >= 0.34:
                    score += 0.28
                elif conf >= 0.75:
                    score += 0.12
            elif has_ta:
                score += 0.18
            elif has_hi or has_te:
                score += 0.16

        if e.source_lang == "typed":
            score += 1.0

        return score

    best = max(extracted, key=_rank)
    return ExtractedMessageCommand(
        matched=True,
        receiver=best_receiver or best.receiver,
        message_text=best.message_text,
        platform=best.platform,
        source_transcript=best.source_transcript,
        source_lang=best.source_lang,
        confidence=best.confidence,
        uncertain=False,
    )


# ── Fresh Command Record, Deduplication & Structured Audit Logging ───────────

_SECRET_FIELD_SUBSTRS = ("api_key", "token", "secret", "password", "auth", "credential")
_AUDIT_LOCK = threading.Lock()
_DEFAULT_AUDIT_PATH = Path(__file__).resolve().parent.parent / "memory" / "whatsapp_audit.jsonl"


def _requested_lang_label(script_code: str) -> str:
    return {
        "ta": "Tamil",
        "tanglish": "Tanglish",
        "en": "English",
        "hi": "Hindi",
        "te": "Telugu",
    }.get(script_code, "unspecified")


def _detect_actual_script(text: str) -> str:
    if not text:
        return "empty"
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _TELUGU_RE.search(text):
        return "te"
    if _tanglish_word_ratio(text) >= 0.34:
        return "tanglish"
    return "en"


@dataclass
class WhatsAppCommandRecord:
    """Fresh, isolated per-command data object — NEVER reused across turns."""
    command_id: str = field(default_factory=lambda: f"wa-{uuid.uuid4().hex[:10]}")
    timestamp_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    source: str = "voice"  # "voice" | "typed" | "live" | "telegram" | "dashboard"
    wake_word_detected: bool = False
    raw_asr_transcript: str = ""
    final_asr_transcript: str = ""
    parsed_intent: str = "unknown"  # "send_whatsapp_message" | "call" | "other" | "uncertain"
    platform: str = "WhatsApp"
    recipient: str = ""
    extracted_message: str = ""
    requested_language: str = "unspecified"
    requested_script_code: str = ""
    detected_message_script: str = ""
    confidence: Optional[float] = None
    uncertain: bool = False
    uncertainty_reason: str = ""
    selected_contact: str = ""
    final_text_entered: str = ""
    keyboard_input_method: str = ""
    send_operation_count: int = 0
    confirmation_status: str = "not_required"  # "pending" | "confirmed" | "cancelled" | "not_required"
    execution_result: str = ""
    success: bool = False

    def to_audit_dict(self) -> dict[str, Any]:
        """Serialize safe diagnostic fields (never includes credentials or API keys)."""
        raw = asdict(self)
        return {
            k: ("<REDACTED>" if any(s in k.lower() for s in _SECRET_FIELD_SUBSTRS) else v)
            for k, v in raw.items()
        }


def build_whatsapp_command_record(
    final_transcript: str,
    *,
    raw_transcript: str = "",
    stt_candidates: Optional[Sequence[tuple[str, str, Optional[float]]]] = None,
    source: str = "voice",
    command_id: Optional[str] = None,
    confidence: Optional[float] = None,
    default_platform: str = "WhatsApp",
) -> WhatsAppCommandRecord:
    """Build a fresh isolated WhatsAppCommandRecord from a single finalized command."""
    final_txt = (final_transcript or "").strip()
    raw_txt = (raw_transcript or final_txt).strip()
    cid = (command_id or f"wa-{uuid.uuid4().hex[:10]}").strip()
    wake_hit = bool(_WAKE_PREFIX_RE.match(final_txt) or _WAKE_PREFIX_RE.match(raw_txt))

    # Build candidate list — never mix previous turns
    cand_list: list[tuple[str, str, Optional[float]]] = []
    if stt_candidates:
        for item in stt_candidates:
            if item and len(item) >= 2 and str(item[1]).strip():
                cand_list.append((str(item[0]), str(item[1]).strip(), item[2] if len(item) > 2 else None))
    if final_txt:
        cand_list.append(("typed" if source == "typed" else "final", final_txt, confidence))

    req_script = detect_requested_script(final_txt or raw_txt)
    if not req_script and cand_list:
        req_script = detect_requested_script(" ".join(t for _, t, _ in cand_list))

    intent_is_msg = is_whatsapp_message_intent(final_txt)
    if not intent_is_msg and _CALL_ONLY_RE.search(final_txt):
        return WhatsAppCommandRecord(
            command_id=cid,
            source=source,
            wake_word_detected=wake_hit,
            raw_asr_transcript=raw_txt,
            final_asr_transcript=final_txt,
            parsed_intent="call",
            platform=_detect_platform(final_txt, default_platform),
            requested_language=_requested_lang_label(req_script),
            requested_script_code=req_script,
            confidence=confidence,
        )

    if len(cand_list) > 1:
        extracted = select_best_extracted_message(
            cand_list,
            default_platform=default_platform,
        )
    else:
        extracted = extract_whatsapp_message(final_txt, default_platform=default_platform)
        extracted.confidence = confidence

    if not extracted.matched:
        return WhatsAppCommandRecord(
            command_id=cid,
            source=source,
            wake_word_detected=wake_hit,
            raw_asr_transcript=raw_txt,
            final_asr_transcript=final_txt,
            parsed_intent="uncertain" if (intent_is_msg or extracted.uncertain) else "other",
            platform=extracted.platform,
            recipient=extracted.receiver,
            extracted_message="",
            requested_language=_requested_lang_label(req_script),
            requested_script_code=req_script,
            confidence=extracted.confidence if extracted.confidence is not None else confidence,
            uncertain=bool(intent_is_msg or extracted.uncertain),
            uncertainty_reason=extracted.reason or "Could not extract exact recipient and message.",
        )

    # Strip trailing standalone quotative right before suffix check (e.g. "\"Hi\"ன்னு")
    # Also strip trailing 'mein' / 'me' only when preceded by valid payload and suffix was stripped
    body_clean = extracted.message_text
    msg = body_clean
    detected_script = _detect_actual_script(msg)
    uncertain = False
    unc_reason = ""

    # DEFAULT 3: Pure Tamil script ONLY when user explicitly requested Tamil-la / in Tamil!
    if req_script == "ta" and not _TAMIL_RE.search(msg):
        converted, all_known = transliterate_tanglish_to_tamil(msg)
        if all_known and _TAMIL_RE.search(converted):
            msg = converted
            detected_script = "ta"
        else:
            uncertain = True
            unc_reason = "Requested Tamil script output, but extracted message is not fully convertible without guessing."
    elif req_script == "hi" and not _DEVANAGARI_RE.search(msg):
        uncertain = True
        unc_reason = "Requested Hindi script output, but extracted message is not in Devanagari script."
    elif req_script == "te" and not _TELUGU_RE.search(msg):
        uncertain = True
        unc_reason = "Requested Telugu script output, but extracted message is not in Telugu script."

    return WhatsAppCommandRecord(
        command_id=cid,
        source=source,
        wake_word_detected=wake_hit,
        raw_asr_transcript=raw_txt,
        final_asr_transcript=final_txt,
        parsed_intent="send_whatsapp_message" if extracted.platform.lower() == "whatsapp" else f"send_{extracted.platform.lower()}_message",
        platform=extracted.platform,
        recipient=extracted.receiver,
        extracted_message=msg,
        requested_language=_requested_lang_label(req_script),
        requested_script_code=req_script,
        detected_message_script=detected_script,
        confidence=extracted.confidence if extracted.confidence is not None else confidence,
        uncertain=uncertain,
        uncertainty_reason=unc_reason,
    )


def write_whatsapp_audit_log(record: WhatsAppCommandRecord, audit_path: Optional[Path] = None) -> None:
    """Append structured JSONL audit record (never raises, never logs secrets)."""
    try:
        data = record.to_audit_dict()
        print(
            "[WhatsApp Audit] "
            f"id={data['command_id']} | intent={data['parsed_intent']} | "
            f"rec={data['recipient']!r} | msg={data['extracted_message']!r} | "
            f"req_lang={data['requested_language']} | method={data['keyboard_input_method']!r} | "
            f"selected={data['selected_contact']!r} | sends={data['send_operation_count']} | "
            f"ok={data['success']} | result={str(data['execution_result'])[:120]}"
        )
        target = Path(audit_path) if audit_path else _DEFAULT_AUDIT_PATH
        with _AUDIT_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False) + "\n")
    except Exception:
        pass


class DuplicateCommandGuard:
    """Prevents duplicate, partial, or stale WhatsApp send execution."""

    def __init__(self, payload_cooldown_s: float = 8.0, max_history: int = 200) -> None:
        self._lock = threading.Lock()
        self._payload_cooldown_s = float(payload_cooldown_s)
        self._max_history = int(max_history)
        self._seen_command_ids: dict[str, float] = {}
        self._recent_payloads: dict[tuple[str, str, str], float] = {}

    def _prune(self, now: float) -> None:
        if len(self._seen_command_ids) > self._max_history:
            cutoff = now - 300.0
            self._seen_command_ids = {k: v for k, v in self._seen_command_ids.items() if v >= cutoff}
        p_cut = now - max(self._payload_cooldown_s, 30.0)
        self._recent_payloads = {k: v for k, v in self._recent_payloads.items() if v >= p_cut}

    def check_and_reserve(
        self,
        command_id: str,
        platform: str,
        recipient: str,
        message_text: str,
    ) -> tuple[bool, str]:
        """Reserve a single send slot for (command_id, platform, recipient, message_text)."""
        now = time.monotonic()
        cid = (command_id or "").strip()
        pkey = (
            (platform or "whatsapp").strip().lower(),
            re.sub(r"\s+", " ", (recipient or "").strip().lower()),
            (message_text or "").strip(),
        )
        with self._lock:
            self._prune(now)
            if cid and cid in self._seen_command_ids:
                return False, f"Duplicate command_id '{cid}' blocked (already executed)."
            last_ts = self._recent_payloads.get(pkey)
            if last_ts is not None and (now - last_ts) < self._payload_cooldown_s:
                rem = round(self._payload_cooldown_s - (now - last_ts), 1)
                return False, (
                    f"Duplicate message to '{recipient}' blocked "
                    f"(identical message sent recently; cooldown {rem}s remaining)."
                )
            if cid:
                self._seen_command_ids[cid] = now
            self._recent_payloads[pkey] = now
            return True, ""

    def release_on_failure(
        self,
        platform: str,
        recipient: str,
        message_text: str,
        *,
        command_id: str = "",
        keep_command_id: bool = True,
    ) -> None:
        """Allow retrying a failed send on a NEW command, while optionally keeping command_id locked."""
        pkey = (
            (platform or "whatsapp").strip().lower(),
            re.sub(r"\s+", " ", (recipient or "").strip().lower()),
            (message_text or "").strip(),
        )
        with self._lock:
            self._recent_payloads.pop(pkey, None)
            if not keep_command_id and command_id:
                self._seen_command_ids.pop(command_id, None)


_DUPLICATE_GUARD = DuplicateCommandGuard()


def get_duplicate_guard() -> DuplicateCommandGuard:
    return _DUPLICATE_GUARD
