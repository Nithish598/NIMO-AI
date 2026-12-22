"""
Multilingual Confidence-Scored Speech Recognition for ULTRON.

Supports Tamil (ta-IN), English (en-IN), Hindi (hi-IN), Telugu (te-IN),
and Tamil-English mixed speech (Tanglish) without confusing Tamil words
for Hindi or blindly executing low-confidence transcripts.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
import re
import threading
import time
from typing import Any, Optional

from core.language_manager import detect_spoken_language
from memory.config_manager import get_response_language, get_stt_min_confidence

# Shared persistent thread pool (avoids creating/tearing down 4 threads per utterance)
_STT_POOL: Optional[ThreadPoolExecutor] = None
_STT_POOL_LOCK = threading.Lock()


def _get_stt_pool() -> ThreadPoolExecutor:
    global _STT_POOL
    with _STT_POOL_LOCK:
        if _STT_POOL is None:
            _STT_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="stt-probe")
        return _STT_POOL


def shutdown_stt_pool() -> None:
    """Release persistent STT worker threads cleanly on shutdown."""
    global _STT_POOL
    with _STT_POOL_LOCK:
        pool = _STT_POOL
        _STT_POOL = None
    if pool is not None:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


_LOCALE_BY_KEY = {
    "ta": "ta-IN",
    "en": "en-IN",
    "hi": "hi-IN",
    "te": "te-IN",
}

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")


@dataclass
class STTCandidate:
    locale: str
    lang_key: str
    transcript: str
    confidence: Optional[float]
    score: float
    alternatives: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class STTResult:
    text: str
    detected_lang: str
    confidence: Optional[float]
    accepted: bool
    low_confidence: bool
    incomplete: bool = False
    raw_text: str = ""
    candidates: list[STTCandidate] = field(default_factory=list)


_ASR_CORRECTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:ultra on|all tron|altron)\b", re.IGNORECASE), "Ultron"),
    (re.compile(r"\bwhats\s+app\b", re.IGNORECASE), "WhatsApp"),
    (re.compile(r"\bchief\s+mister\b", re.IGNORECASE), "chief minister"),
    (re.compile(r"\bprime\s+mister\b", re.IGNORECASE), "prime minister"),
    (re.compile(r"\btamily\s+nadu\b", re.IGNORECASE), "Tamil Nadu"),
    (re.compile(r"\btamilnadu\b", re.IGNORECASE), "Tamil Nadu"),
    (re.compile(r"\bcurrent\s+tym\b", re.IGNORECASE), "current time"),
    (re.compile(r"\btoday\s+wether\b", re.IGNORECASE), "today weather"),
)

_INCOMPLETE_TRAILING_WORDS = {
    "the", "a", "an", "of", "in", "on", "at", "to", "for", "with", "about",
    "who", "what", "when", "where", "which", "is", "are", "was", "were",
    "open", "call", "search", "switch", "change", "tell",
    "யார்", "என்ன", "எங்கே", "எப்போது", "பற்றி", "திற",
}


def normalize_asr_errors(text: str) -> str:
    """Fix common harmless ASR phonetic splits without altering user intent or translating."""
    out = " ".join((text or "").split())
    for pat, repl in _ASR_CORRECTIONS:
        out = pat.sub(repl, out)
    # Context-aware contact suffix cleanup for unambiguous verified contacts only
    # (never converts 'Das' to 'Nithish' or 'Lithish' to 'Nithish').
    try:
        from core.contact_resolver import resolve_alias_from_cache
        m = re.match(r"^([A-Za-z\u0B80-\u0BFF]{3,20})(-?(?:ku|kku|ukku|kitta|க்கு|உக்கு))\b(.*)$", out, flags=re.IGNORECASE)
        if m:
            spoken, suffix, tail = m.group(1), m.group(2), m.group(3)
            resolved, _cands, reason = resolve_alias_from_cache(spoken)
            if resolved and reason in ("exact_cache", "alias_cache"):
                # Keep original case style if already matching phonetically
                base = resolved.split()[0] if len(spoken.split()) == 1 else resolved
                out = f"{base}{suffix}{tail}"
    except Exception:
        pass
    return out.strip()


def is_incomplete_utterance(text: str) -> bool:
    """Detect cut-off / incomplete voice fragments that should trigger clarification."""
    clean = (text or "").strip().lower().rstrip("?.!,")
    if not clean:
        return True
    words = clean.split()
    # Allow crisp valid 1-2 word commands/answers like 'hello', 'vanakkam', 'hang up', 'unlock'
    valid_short = {"hi", "hello", "hey", "vanakkam", "வணக்கம்", "நன்றி", "thanks", "ok", "yes", "no", "stop", "நிறுத்து", "unlock", "lock", "status"}
    if clean in valid_short:
        return False
    if len(words) == 1 and words[0] in _INCOMPLETE_TRAILING_WORDS:
        return True
    # Trailing preposition / incomplete question starter (e.g. 'who is the', 'what happened in')
    if len(words) >= 2 and words[-1] in _INCOMPLETE_TRAILING_WORDS and words[-1] not in ("today", "now", "here"):
        if any(clean.startswith(p) for p in ("who ", "what ", "when ", "where ", "tell me ", "open ", "call ", "search ", "switch to")):
            return True
    return False


def _score_candidate(
    lang_key: str,
    transcript: str,
    confidence: Optional[float],
    active_lang: str,
) -> float:
    """Compute selection score balancing raw STT confidence with Tamil-vs-Hindi disambiguation."""
    base = float(confidence) if confidence is not None else 0.72

    # Script match guarantees authenticity for Tamil / Devanagari / Telugu
    if lang_key == "ta" and _TAMIL_RE.search(transcript):
        base += 0.08
    elif lang_key == "te" and _TELUGU_RE.search(transcript):
        base += 0.06
    elif lang_key == "hi" and _DEVANAGARI_RE.search(transcript):
        base += 0.03

    # Prior bias for active response language so Tamil accents aren't mistaken for Hindi
    if lang_key == active_lang:
        base += 0.06
    elif active_lang == "ta" and lang_key == "en":
        # English / Tanglish second-highest prior for bilingual Tamil speakers
        base += 0.03

    # Tanglish recognition bonus under English or Tamil hypotheses
    if detect_spoken_language(transcript) == "ta" and lang_key in ("ta", "en"):
        base += 0.05

    return base


def _parse_google_response(
    raw: Any,
    locale: str,
    lang_key: str,
    active_lang: str,
) -> Optional[STTCandidate]:
    """Parse recognize_google(..., show_all=True) payload cleanly."""
    if not raw:
        return None
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return None
        return STTCandidate(
            locale=locale,
            lang_key=lang_key,
            transcript=txt,
            confidence=None,
            score=_score_candidate(lang_key, txt, None, active_lang),
        )
    if isinstance(raw, dict):
        alts = raw.get("alternative") or []
        if not isinstance(alts, list) or not alts:
            return None
        # Inspect top alternatives: prefer an alternative that cleanly matches a known
        # verified contact name when acoustic scores are close (fixes e.g. 'does-ku' -> 'Das-ku'
        # without ever translating or altering non-contact speech).
        best_alt = None
        best_alt_score = -1.0
        try:
            from core.contact_resolver import resolve_alias_from_cache
            _have_cr = True
        except Exception:
            _have_cr = False

        for idx, alt in enumerate(alts[:4]):
            if not isinstance(alt, dict):
                continue
            cand_txt = str(alt.get("transcript", "")).strip()
            if not cand_txt:
                continue
            cval = alt.get("confidence", None)
            try:
                cflt = float(cval) if cval is not None else max(0.65, 0.82 - idx * 0.05)
            except Exception:
                cflt = max(0.65, 0.82 - idx * 0.05)
            bonus = 0.0
            if _have_cr:
                m_c = re.match(
                    r"^(?:(?:whatsapp|call|message|send)\s+)?([A-Za-z\u0B80-\u0BFF]{3,20})(?:-?(?:ku|kku|ukku|kitta|க்கு|உக்கு))\b",
                    cand_txt,
                    flags=re.IGNORECASE,
                )
                if m_c:
                    r_name, _cands, r_why = resolve_alias_from_cache(m_c.group(1))
                    if r_name and r_why in ("exact_cache", "alias_cache"):
                        bonus += 0.09
            sc = cflt + bonus - idx * 0.025
            if sc > best_alt_score:
                best_alt_score = sc
                best_alt = alt

        if not best_alt:
            return None
        txt = str(best_alt.get("transcript", "")).strip()
        conf_val = best_alt.get("confidence", None)
        try:
            conf = float(conf_val) if conf_val is not None else None
        except Exception:
            conf = None
        return STTCandidate(
            locale=locale,
            lang_key=lang_key,
            transcript=txt,
            confidence=conf,
            score=_score_candidate(lang_key, txt, conf, active_lang),
            alternatives=alts,
        )
    return None


def select_best_stt_result(
    candidates: list[STTCandidate],
    min_confidence: Optional[float] = None,
) -> STTResult:
    """Select the highest-scoring multilingual candidate and enforce confidence threshold."""
    thr = get_stt_min_confidence() if min_confidence is None else float(min_confidence)
    valid = [c for c in candidates if c and c.transcript.strip()]
    if not valid:
        return STTResult(
            text="",
            detected_lang=get_response_language(),
            confidence=0.0,
            accepted=False,
            low_confidence=True,
            candidates=[],
        )

    valid.sort(key=lambda c: c.score, reverse=True)
    winner = valid[0]
    raw_conf = winner.confidence

    # Reject low-confidence transcriptions cleanly instead of executing noisy commands
    if raw_conf is not None and raw_conf < thr:
        return STTResult(
            text=winner.transcript,
            detected_lang=winner.lang_key,
            confidence=raw_conf,
            accepted=False,
            low_confidence=True,
            incomplete=False,
            raw_text=winner.transcript,
            candidates=valid,
        )

    cleaned = normalize_asr_errors(winner.transcript)
    incomplete = is_incomplete_utterance(cleaned)
    if incomplete:
        return STTResult(
            text=cleaned,
            detected_lang=detect_spoken_language(cleaned) or winner.lang_key,
            confidence=raw_conf if raw_conf is not None else 0.75,
            accepted=False,
            low_confidence=False,
            incomplete=True,
            raw_text=winner.transcript,
            candidates=valid,
        )

    detected = detect_spoken_language(cleaned) or winner.lang_key
    return STTResult(
        text=cleaned,
        detected_lang=detected,
        confidence=raw_conf if raw_conf is not None else 0.75,
        accepted=True,
        low_confidence=False,
        incomplete=False,
        raw_text=winner.transcript,
        candidates=valid,
    )


def has_speech_energy(audio_data: Any, rms_floor: float = 45.0) -> bool:
    """Fast local VAD energy gate: rejects near-silent/noise-only audio before API probes."""
    try:
        import numpy as np
        raw = audio_data.get_raw_data(convert_rate=16000, convert_width=2) if hasattr(audio_data, "get_raw_data") else None
        if not raw or len(raw) < 320:
            return False
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        if samples.size == 0:
            return False
        rms = float(np.sqrt(np.mean(samples * samples)))
        return rms >= rms_floor
    except Exception:
        return True  # fail-open if non-standard AudioData mock


def recognize_multilingual_audio(
    recognizer: Any,
    audio_data: Any,
    min_confidence: Optional[float] = None,
    timeout_s: float = 4.5,
) -> STTResult:
    """Query Google Web Speech across active language, English/Tanglish, Hindi, and Telugu
    using a persistent thread pool with bounded timeout + VAD gate + early exit."""
    import speech_recognition as sr

    t0 = time.perf_counter()
    if not has_speech_energy(audio_data):
        return STTResult(
            text="",
            detected_lang=get_response_language(),
            confidence=0.0,
            accepted=False,
            low_confidence=True,
            candidates=[],
        )
    active_lang = get_response_language()
    # Order active language + English/Tanglish first (covers Tamil, Tanglish, English)
    primary = [active_lang] + (["en"] if active_lang != "en" else ["ta"])
    ordered_keys = primary + [k for k in ("ta", "en", "hi", "te") if k not in primary]

    def _probe(lang_key: str) -> Optional[STTCandidate]:
        locale = _LOCALE_BY_KEY[lang_key]
        try:
            raw = recognizer.recognize_google(audio_data, language=locale, show_all=True)
            return _parse_google_response(raw, locale, lang_key, active_lang)
        except (sr.UnknownValueError, sr.WaitTimeoutError):
            return None
        except Exception as e:
            print(f"[Multilingual STT] {locale} note: {e}")
            return None

    candidates: list[STTCandidate] = []
    pool = _get_stt_pool()
    futures = {pool.submit(_probe, k): k for k in ordered_keys}
    try:
        for fut in as_completed(futures, timeout=timeout_s):
            try:
                cand = fut.result()
                if cand is not None:
                    candidates.append(cand)
                    # Early exit once primary active/English probe returns very high confidence
                    if (
                        cand.lang_key in primary
                        and cand.confidence is not None
                        and cand.confidence >= 0.92
                        and len(candidates) >= 2
                    ):
                        break
            except Exception:
                pass
    except FuturesTimeoutError:
        pass

    result = select_best_stt_result(candidates, min_confidence=min_confidence)
    # Attach lightweight timing attribute without breaking dataclass signature
    try:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        result._elapsed_ms = elapsed_ms  # type: ignore[attr-defined]
    except Exception:
        pass
    return result
