"""
core/whatsapp_intent_guard.py — PHASE 2: Structured WhatsApp Language, Script, Contact & Activity Log Guard.

Solves all real-world WhatsApp & Activity Log multilingual failures observed in live sessions:
  1. Prevents Gemini Live's secondary ASR (`input_transcription`) Hindi/Korean phonetic hallucinations
     (e.g. "haan, kya kar rahe ho?", "Chenni Teesh", "Nitish Hussain panen Nitish", "이미 있는 텍스트")
     from overwriting clean native audio args (`receiver='Nithish', message_text='Hai enna panra'`)
     or polluting the Activity Log!
  2. Separates recipient, exact message content, requested language, requested script, action,
     confidence, and ambiguity into a strict `WhatsAppStructuredIntent`.
  3. Enforces exact language & script preservation:
     - Tamil dictated / Tamil requested -> Tamil script preserved (NEVER turned into Hindi!).
     - Tanglish requested -> Latin Tanglish preserved (NEVER turned into Tamil or Hindi!).
     - English dictated / English requested -> exact English preserved (NEVER translated into Tamil!).
     - Quoted message text -> preserved 100% verbatim including multi-sentence punctuation!
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from core.message_extractor import (
    WhatsAppCommandRecord,
    build_whatsapp_command_record,
    detect_requested_script,
    has_leaked_command_noise,
    is_valid_recipient_name,
    is_whatsapp_message_intent,
    normalize_contact_query,
    sanitize_outgoing_message,
    transliterate_tanglish_to_tamil,
)

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HANGUL_RE = re.compile(r"[\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F]")
_CJK_RE = re.compile(r"[\u4E00-\u9FFF\u3040-\u30FF]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_LATIN_RE = re.compile(r"[A-Za-z]")

# Classic Romanized Hindi phonetic mis-transcriptions of Tamil/Tanglish speech!
_ROMANIZED_HINDI_DRIFT_RE = re.compile(
    r"\b(?:"
    r"kya\s+kar\s+rahe\s+ho|kya\s+kar\s+raha|kya\s+haal|kaise\s+ho|kahan\s+ho|"
    r"haan\s*,?\s*kya|hai\s*,?\s*kya|bhej\s+do|bhejo|karo|karna\s+hai|"
    r"tumhara|mera\s+naam|theek\s+hai|kuch\s+nahi|kya\s+hua|mujhe|aapko|"
    r"main\s+theek|sab\s+theek|chalo|baat\s+karo"
    r")\b",
    re.IGNORECASE,
)

_EXPLICIT_HINDI_REQUEST_RE = re.compile(
    r"(?:\b(?:in\s+hindi|hindi(?:\s*-\s*|\s+)(?:la|il|mein|me|script)|switch\s+to\s+hindi)\b|हिंदी|हिन्दी|இந்தியில்|இந்தில)",
    re.IGNORECASE,
)

# Quoted message extraction (single, double, or smart quotes) — preserves verbatim multi-sentence text!
_QUOTED_TEXT_RE = re.compile(r"[\"\u201c']([^\"\u201d']{2,400})[\"\u201d']")


@dataclass
class WhatsAppStructuredIntent:
    recipient: str
    message: str
    requested_language: str   # "Tamil" | "Tanglish" | "English" | "Hindi" | "unspecified"
    requested_script: str     # "ta" | "tanglish" | "en" | "hi" | ""
    action: str = "send"      # "send" | "prepare"
    confidence: float = 0.92
    contact_identity: str = ""
    ambiguous: bool = False
    clarification_prompt: str = ""
    source: str = "structured_guard"

    def to_record(self, command_id: str, raw_transcript: str = "") -> WhatsAppCommandRecord:
        return WhatsAppCommandRecord(
            command_id=command_id,
            source=self.source,
            raw_asr_transcript=raw_transcript,
            final_asr_transcript=raw_transcript,
            parsed_intent="send_whatsapp_message",
            platform="WhatsApp",
            recipient=self.recipient,
            extracted_message=self.message,
            requested_language=self.requested_language,
            requested_script_code=self.requested_script,
            detected_message_script=detect_script_kind(self.message),
            uncertain=self.ambiguous,
            uncertainty_reason=self.clarification_prompt,
        )


def detect_script_kind(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    if _TAMIL_RE.search(s):
        return "ta"
    if _DEVANAGARI_RE.search(s):
        return "hi"
    if _LATIN_RE.search(s):
        low = s.lower()
        tanglish_cues = ("enna", "ena", "panra", "pandra", "eppadi", "epdi", "vanakkam", "machan", "da", "di", "vaanga", "poren", "varren", "irukka", "irukken", "saptingala", "saptiya", "nalla", "romba", "seri", "sari", "illa", "aama")
        if any(re.search(rf"\b{w}\b", low) for w in tanglish_cues):
            return "tanglish"
        return "en"
    return "other"


def is_accidental_foreign_asr_drift(text: str, active_lang: str = "ta") -> bool:
    """True when text contains accidental Hindi (Devanagari or Romanized Hindi), Korean Hangul,
    or CJK characters caused by phonetic ASR drift while active language is Tamil/English
    and the user did NOT explicitly ask for Hindi."""
    s = (text or "").strip()
    if not s:
        return False
    lang = (active_lang or "ta").strip().lower()
    if lang == "hi" or _EXPLICIT_HINDI_REQUEST_RE.search(s):
        # Explicit Hindi mode or user explicitly requested Hindi -> allow Devanagari/Hindi!
        return bool(_HANGUL_RE.search(s) or _CJK_RE.search(s))
    if _HANGUL_RE.search(s) or _CJK_RE.search(s):
        return True
    if _DEVANAGARI_RE.search(s):
        return True
    if _ROMANIZED_HINDI_DRIFT_RE.search(s):
        return True
    return False


def filter_activity_log_transcript(text: str, active_lang: str = "ta") -> str:
    """Filter accidental Hindi/Korean/CJK ASR hallucinations out of the Activity Log display
    so the Activity Log stays true to the user's Tamil/English conversation."""
    s = (text or "").strip()
    if not s:
        return ""
    if is_accidental_foreign_asr_drift(s, active_lang=active_lang):
        return ""
    return s


def _extract_quoted_verbatim(text: str) -> str:
    """If the user put exact message text in quotes, extract it 100% verbatim."""
    matches = _QUOTED_TEXT_RE.findall(text or "")
    if not matches:
        return ""
    # Pick longest non-command quoted span
    best = max(matches, key=len).strip()
    if len(best) >= 2 and not best.lower().startswith(("whatsapp", "send ", "message ")):
        return best
    return ""


def _script_code_to_lang_name(code: str, message: str = "") -> str:
    c = (code or "").strip().lower()
    if c == "ta":
        return "Tamil"
    if c == "tanglish":
        return "Tanglish"
    if c == "en":
        return "English"
    if c == "hi":
        return "Hindi"
    det = detect_script_kind(message)
    return {"ta": "Tamil", "tanglish": "Tanglish", "en": "English", "hi": "Hindi"}.get(det, "unspecified")


def resolve_whatsapp_structured_intent(
    *,
    raw_transcript: str = "",
    llm_receiver: str = "",
    llm_message: str = "",
    active_lang: str = "ta",
    is_typed: bool = False,
    command_id: str = "",
) -> WhatsAppStructuredIntent:
    """Resolve recipient, exact message, requested language & script with strict anti-Hindi-drift
    and exact-message-preservation guarantees."""
    t_raw = (raw_transcript or "").strip()
    req_script = detect_requested_script(t_raw)
    explicit_hindi = bool(_EXPLICIT_HINDI_REQUEST_RE.search(t_raw))
    action_mode = "prepare" if re.search(r"\b(?:prepare|draft|preview)\b", t_raw.lower()) and not re.search(r"\b(?:send|anuppu|podu|அனுப்பு|போடு)\b", t_raw.lower()) else "send"

    # 1. Clean candidate from Gemini Live's direct multimodal audio hearing (if provided)
    clean_llm_rec = normalize_contact_query(llm_receiver)
    clean_llm_msg = sanitize_outgoing_message(llm_message)
    llm_rec_ok = is_valid_recipient_name(clean_llm_rec) and not is_accidental_foreign_asr_drift(clean_llm_rec, active_lang)
    llm_msg_ok = (
        bool(clean_llm_msg)
        and not has_leaked_command_noise(clean_llm_msg)
        and (explicit_hindi or not is_accidental_foreign_asr_drift(clean_llm_msg, active_lang))
    )

    # 2. Deterministic text/regex candidate from raw_transcript (100% authoritative for TYPED commands!)
    quoted_msg = _extract_quoted_verbatim(t_raw)
    transcript_has_drift = (not is_typed) and is_accidental_foreign_asr_drift(t_raw, active_lang)

    wa_rec: Optional[WhatsAppCommandRecord] = None
    regex_rec_ok = False
    regex_msg_ok = False
    if t_raw and not transcript_has_drift and (is_typed or is_whatsapp_message_intent(t_raw)):
        wa_rec = build_whatsapp_command_record(
            t_raw,
            raw_transcript=t_raw,
            source="typed" if is_typed else "voice_transcript",
            command_id=command_id or "wa-intent",
        )
        # Quoted text ALWAYS overrides regex message extraction verbatim!
        if quoted_msg:
            wa_rec.extracted_message = quoted_msg
        else:
            wa_rec.extracted_message = sanitize_outgoing_message(wa_rec.extracted_message)

        regex_rec_ok = (
            bool(wa_rec.recipient)
            and is_valid_recipient_name(wa_rec.recipient)
            and len(wa_rec.recipient.split()) <= 3
            and not is_accidental_foreign_asr_drift(wa_rec.recipient, active_lang)
        )
        regex_msg_ok = (
            bool(wa_rec.extracted_message)
            and not has_leaked_command_noise(wa_rec.extracted_message)
            and (explicit_hindi or not is_accidental_foreign_asr_drift(wa_rec.extracted_message, active_lang))
        )

    # 3. Choose the authoritative recipient & message:
    #    - For TYPED text: deterministic parse + verbatim quotes win 100%.
    #    - For LIVE VOICE: NEVER let garbled/drifted secondary ASR overwrite clean native audio!
    final_rec = ""
    final_msg = ""
    src = "structured_guard"

    if is_typed and wa_rec is not None and regex_rec_ok and regex_msg_ok:
        final_rec = wa_rec.recipient
        final_msg = wa_rec.extracted_message
        src = "typed_deterministic"
    elif llm_rec_ok and llm_msg_ok:
        # Native audio is clean! Only prefer quoted exact span from clean transcript if user quoted it.
        final_rec = clean_llm_rec
        final_msg = quoted_msg if (quoted_msg and not transcript_has_drift) else clean_llm_msg
        src = "live_native_audio"
    elif wa_rec is not None and regex_rec_ok and regex_msg_ok:
        final_rec = wa_rec.recipient
        final_msg = wa_rec.extracted_message
        src = "voice_transcript_clean"
    elif llm_rec_ok and (wa_rec is not None and regex_msg_ok):
        final_rec = clean_llm_rec
        final_msg = wa_rec.extracted_message
        src = "hybrid_rec_llm_msg_regex"
    elif (wa_rec is not None and regex_rec_ok) and llm_msg_ok:
        final_rec = wa_rec.recipient
        final_msg = clean_llm_msg
        src = "hybrid_rec_regex_msg_llm"

    # 4. Enforce explicit requested script WITHOUT unwanted translation!
    if final_msg:
        # Never allow accidental Hindi drift to slip out in Tamil/English mode
        if not explicit_hindi and is_accidental_foreign_asr_drift(final_msg, active_lang):
            return WhatsAppStructuredIntent(
                recipient=final_rec,
                message="",
                requested_language=_script_code_to_lang_name(req_script),
                requested_script=req_script,
                action=action_mode,
                confidence=0.2,
                ambiguous=True,
                clarification_prompt="I heard an accidental Hindi/foreign speech recognition drift instead of your exact Tamil/English message. Please repeat the exact message.",
                source="drift_blocked",
            )
        # If user explicitly asked for Tamil script AND dictated Tanglish words (not already Tamil & not quoted),
        # convert known Tanglish words deterministically into Tamil script without altering meaning.
        if req_script == "ta" and not _TAMIL_RE.search(final_msg) and not quoted_msg:
            ta_text, all_known = transliterate_tanglish_to_tamil(final_msg)
            if ta_text and _TAMIL_RE.search(ta_text):
                final_msg = ta_text
        # If user explicitly requested English, refuse silently sending a Tamil translation!
        if req_script == "en" and _TAMIL_RE.search(final_msg) and not _LATIN_RE.search(final_msg):
            return WhatsAppStructuredIntent(
                recipient=final_rec,
                message="",
                requested_language="English",
                requested_script="en",
                action=action_mode,
                confidence=0.3,
                ambiguous=True,
                clarification_prompt="You asked for an English message, but only Tamil text was captured. Please repeat the exact English message.",
                source="script_mismatch_blocked",
            )

    if not final_rec or not final_msg:
        reason = "Recipient name was unclear." if not final_rec else "Exact message content was unclear."
        return WhatsAppStructuredIntent(
            recipient=final_rec,
            message=final_msg,
            requested_language=_script_code_to_lang_name(req_script, final_msg),
            requested_script=req_script or detect_script_kind(final_msg),
            action=action_mode,
            confidence=0.25,
            ambiguous=True,
            clarification_prompt=f"{reason} Please state the contact name and exact message clearly.",
            source=src,
        )

    eff_script = req_script or detect_script_kind(final_msg)
    return WhatsAppStructuredIntent(
        recipient=final_rec,
        message=final_msg,
        requested_language=_script_code_to_lang_name(eff_script, final_msg),
        requested_script=eff_script,
        action=action_mode,
        confidence=0.95 if src in ("typed_deterministic", "live_native_audio") else 0.86,
        contact_identity=final_rec,
        ambiguous=False,
        source=src,
    )
