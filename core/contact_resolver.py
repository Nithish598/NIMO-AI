"""
core/contact_resolver.py — Context-Aware Contact Pronunciation & Alias Resolver.

Builds a lightweight phonetic + Tamil/Tanglish alias index backed ONLY by real
verified contacts recorded in `memory/contacts_cache.json` (plus any live
candidates returned by WhatsApp search).

Safety invariants:
  - NEVER guesses across different leading consonants (e.g. 'Nithish' != 'Lithish',
    'Nithish' != 'Sathish').
  - NEVER merges distinct names (e.g. 'Nithish' vs 'Das').
  - NEVER lets a short query like 'Das' match an unrelated long word like 'Dastkar'.
  - ALWAYS preserves the actual contact's original spelling for display & verification.
  - When multiple contacts match closely, returns ambiguous=True so ULTRON asks the user.
"""
from __future__ import annotations

from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Optional

_CACHE_PATH = Path(__file__).resolve().parent.parent / "memory" / "contacts_cache.json"
_LOCK = threading.Lock()
_CACHE_MEM: Optional[dict[str, dict[str, Any]]] = None

# Tamil-script <-> Latin canonical names (only clear transliterations)
_TAMIL_NAME_MAP: dict[str, str] = {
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
    "டாஸ்": "dass",
    "தஸ்": "dass",
    "சதீஷ்": "sathish",
    "சதிஷ்": "sathish",
    "லிதீஷ்": "lithish",
    "கார்த்திக்": "karthik",
    "பிரவீன்": "praveen",
    "அருண்": "arun",
    "விஜய்": "vijay",
    "சூர்யா": "surya",
    "பாலா": "bala",
    "அஜித்": "ajith",
    "ராகுல்": "rahul",
    "தனுஷ்": "dhanush",
    "விக்ரம்": "vikram",
    "முரளி": "murali",
    "சஞ்சய்": "sanjay",
    "விக்கி": "vicky",
    "மணி": "mani",
}

# Common Tamil/Tanglish conversational lead-in filler words that must not stick to names
_LEAD_FILLER_RE = re.compile(
    r"^(?:(?:sari|seri|ok|okay|hey|hi|sir|bro|machan|ippo|ipo|appadiye|apadiye|"
    r"andha|antha|indha|intha|plz|please|ultron|jarvis|"
    r"சரி|ஓகே|இப்ப|இப்போ|அப்படியே|அந்த|இந்த|வந்து|ஏய்)\s+)+",
    re.IGNORECASE,
)

# Trailing case/role suffixes attached to contact names in Tamil/Tanglish
_TRAIL_SUFFIX_RE = re.compile(
    r"(?:\s+(?:contact|chat|number|bro|sir|id|whatsapp)|"
    r"(?:-?\s*(?:oda|udaiya|kitta|ku|kku|ukku|ko|ki|கா|க்கு|உக்கு|கிட்ட)))$",
    re.IGNORECASE,
)


def _norm_basic(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+]", " ", (text or "").lower())).strip()


def clean_spoken_contact(name: str) -> str:
    """Strip conversational fillers, suffixes, and normalize Tamil-script name."""
    s = (name or "").strip(" ,.:;!?-\"'")
    # Strip trailing suffixes iteratively (e.g. 'Nithish contact-ku' -> 'Nithish')
    for _ in range(2):
        s2 = _TRAIL_SUFFIX_RE.sub("", s).strip(" ,.:;!?-\"'")
        if s2 == s:
            break
        s = s2
    s = _LEAD_FILLER_RE.sub("", s).strip(" ,.:;!?-\"'")
    if s in _TAMIL_NAME_MAP:
        return _TAMIL_NAME_MAP[s]
    # Exact prefix match for truncated Tamil forms like 'கௌதம' -> 'கௌதம்'
    for ta_name, lat_name in _TAMIL_NAME_MAP.items():
        if s == ta_name or (len(s) >= 3 and ta_name.startswith(s) and len(ta_name) - len(s) <= 2):
            return lat_name
    return s


def phonetic_key(text: str) -> str:
    """Indic/Tanglish-aware phonetic key preserving leading consonant identity.

    Examples:
      'Nithish'  -> 'nitis'
      'Nitish'   -> 'nitis'
      'Nithesh'  -> 'nitis'
      'Nitheesh' -> 'nitis'
      'Gautham'  -> 'gotam'
      'Goutham'  -> 'gotam'
      'Gowtham'  -> 'gotam'
      'Das'      -> 'das'
      'Dass'     -> 'das'
      'Lithish'  -> 'litis'   (distinct from 'nitis'!)
      'Sathish'  -> 'satis'   (distinct from 'nitis'!)
    """
    s = _norm_basic(clean_spoken_contact(text))
    if not s:
        return ""
    tokens: list[str] = []
    for tok in s.split():
        # Strip punctuation/digits kept only if standalone
        if tok.isdigit():
            tokens.append(tok)
            continue
        t = tok
        # Common Indic aspiration / vowel transliteration folds
        t = (
            t.replace("th", "t")
             .replace("dh", "d")
             .replace("ph", "f")
             .replace("kh", "k")
             .replace("bh", "b")
             .replace("gh", "g")
             .replace("sh", "s")
             .replace("zh", "l")
        )
        t = re.sub(r"(?:ow|ou|au)", "o", t)
        t = re.sub(r"(?:ee|ea|ie)", "i", t)
        t = re.sub(r"(?:oo|uu)", "u", t)
        t = re.sub(r"aa", "a", t)
        # Mild medial e/i vowel fold so Nithesh <-> Nithish match cleanly
        if len(t) >= 4:
            t = t[0] + re.sub(r"e", "i", t[1:])
        if len(t) >= 5:
            t = t[0] + t[1:].replace("d", "t")
        # Collapse doubled consonants (Dass -> Das, Nithhish -> Nithish)
        t = re.sub(r"([a-z])\1+", r"\1", t)
        tokens.append(t)
    return " ".join(tokens)


def is_safe_token_prefix(query_tok: str, cand_tok: str) -> bool:
    """True when `cand_tok` legitimately matches `query_tok` as exact/variant prefix.

    Prevents a short 3-char name like 'das' from matching an unrelated 7-char word
    like 'dastkar' while still matching 'dass' (4 chars, len diff <= 2 or exact stem).
    """
    q = query_tok.strip()
    c = cand_tok.strip()
    if not q or not c:
        return False
    if q == c:
        return True
    if not c.startswith(q):
        return False
    if len(q) <= 3:
        # Short names like 'Das' match 'Dass' (len diff <= 1), NOT 'Dastkar' (len diff == 4)!
        return (len(c) - len(q)) <= 1
    return (len(c) - len(q)) <= 3


# ── Real Contact Cache Persistence ───────────────────────────────────────────

def _load_cache() -> dict[str, dict[str, Any]]:
    global _CACHE_MEM
    with _LOCK:
        if _CACHE_MEM is not None:
            return _CACHE_MEM
        try:
            if _CACHE_PATH.exists():
                raw = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    _CACHE_MEM = raw
                    return _CACHE_MEM
        except Exception:
            pass
        _CACHE_MEM = {}
        return _CACHE_MEM


def _save_cache(data: dict[str, dict[str, Any]]) -> None:
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def record_verified_contact(display_name: str, phone_hint: str = "", aliases: Optional[list[str]] = None) -> None:
    """Save a verified real WhatsApp contact name into memory/contacts_cache.json."""
    name = (display_name or "").strip()
    if not name or len(name) < 2:
        return
    key = _norm_basic(name)
    if not key:
        return
    cache = _load_cache()
    with _LOCK:
        entry = cache.get(key) or {
            "name": name,
            "phonetic": phonetic_key(name),
            "phone_hint": "",
            "aliases": [],
            "hits": 0,
            "last_verified": 0,
        }
        entry["name"] = name
        entry["phonetic"] = phonetic_key(name)
        if phone_hint:
            entry["phone_hint"] = phone_hint
        existing_aliases = set(a.lower() for a in entry.get("aliases", []))
        disp_phon = entry["phonetic"]
        disp_lead = disp_phon[0] if disp_phon else ""
        for a in (aliases or []):
            ca = _norm_basic(a)
            ap = phonetic_key(a)
            # Safety: never attach a foreign-leading alias (e.g. 'nitish' on 'Lithish')
            if ca and ca != key and ap and disp_lead and ap[0] == disp_lead:
                existing_aliases.add(ca)
        entry["aliases"] = sorted(existing_aliases)[:12]
        entry["hits"] = int(entry.get("hits", 0)) + 1
        entry["last_verified"] = int(time.time())
        cache[key] = entry
        _save_cache(cache)


def get_known_contacts() -> list[dict[str, Any]]:
    """Return all verified real contacts cached locally."""
    return list(_load_cache().values())


def resolve_alias_from_cache(spoken_name: str) -> tuple[Optional[str], list[str], str]:
    """Resolve a spoken name against verified real contacts ONLY when unambiguous.

    Returns (resolved_display_name_or_None, candidate_names, reason).
    NEVER guesses between distinct names (e.g. 'Nithish' vs 'Das').
    """
    cleaned = clean_spoken_contact(spoken_name)
    q_norm = _norm_basic(cleaned)
    q_phon = phonetic_key(cleaned)
    if not q_norm or not q_phon:
        return None, [], "empty"

    known = get_known_contacts()
    if not known:
        return None, [], "cache_empty"

    q_lead = q_phon[0]
    exact_hits: list[str] = []
    prefix_hits: list[str] = []
    alias_hits: list[str] = []

    for rec in known:
        disp = str(rec.get("name") or "").strip()
        if not disp:
            continue
        d_norm = _norm_basic(disp)
        d_phon = str(rec.get("phonetic") or phonetic_key(disp))
        aliases = [a.lower() for a in rec.get("aliases", [])]

        if d_norm == q_norm or d_phon == q_phon:
            exact_hits.append(disp)
            continue
        if q_norm in aliases:
            alias_hits.append(disp)
            continue
        if d_phon and d_phon[0] == q_lead:
            d_toks = d_phon.split()
            q_toks = q_phon.split()
            if all(any(is_safe_token_prefix(qt, dt) for dt in d_toks) for qt in q_toks):
                prefix_hits.append(disp)

    # Deduplicate preserving order
    def _uniq(seq: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for s in seq:
            k = _norm_basic(s)
            if k not in seen:
                seen.add(k)
                out.append(s)
        return out

    exact_hits = _uniq(exact_hits)
    alias_hits = _uniq(alias_hits)
    prefix_hits = _uniq(prefix_hits)

    if len(exact_hits) == 1:
        return exact_hits[0], exact_hits, "exact_cache"
    if len(exact_hits) > 1:
        return None, exact_hits, "ambiguous_exact"
    if len(alias_hits) == 1:
        return alias_hits[0], alias_hits, "alias_cache"
    if len(prefix_hits) == 1:
        return prefix_hits[0], prefix_hits, "prefix_cache"
    if len(prefix_hits) > 1:
        return None, prefix_hits, "ambiguous_prefix"
    return None, [], "no_match"


def similarity_score(a: str, b: str) -> float:
    """Phonetic-aware similarity strictly in [0, 1]."""
    pa, pb = phonetic_key(a), phonetic_key(b)
    if not pa or not pb:
        return 0.0
    if pa == pb:
        return 1.0
    return SequenceMatcher(None, pa, pb).ratio()


def resolve_contact_candidates(
    spoken_name: str,
    available_contacts: list[str],
    asr_confidence: Optional[float] = None,
) -> dict[str, Any]:
    """Context-aware contact differentiation across live candidate names.

    Strictly separates distinct names (e.g. 'Nithish' vs 'Das', 'Nithish' vs 'Lithish',
    'Nithish' vs 'Sathish'), matches legitimate pronunciation/spelling variants
    ('Nithish' / 'Nitish' / 'Nithesh' / 'நிதீஷ்', 'Das' / 'Dass' / 'தாஸ்'), preserves
    original contact spelling, and flags ambiguity instead of guessing.
    """
    cleaned = clean_spoken_contact(spoken_name)
    q_norm = _norm_basic(cleaned)
    q_phon = phonetic_key(cleaned)
    if not q_norm or not q_phon:
        return {
            "best": None,
            "candidates": [],
            "ambiguous": False,
            "confidence": 0.0,
            "reason": "empty",
        }

    q_lead = q_phon[0]
    q_toks = q_phon.split()
    exact: list[str] = []
    phon_exact: list[str] = []
    prefix_hits: list[str] = []
    near_hits: list[tuple[float, str]] = []

    seen: set[str] = set()
    for raw in available_contacts or []:
        disp = str(raw or "").strip()
        if not disp:
            continue
        k = _norm_basic(disp)
        if not k or k in seen:
            continue
        seen.add(k)
        d_phon = phonetic_key(disp)
        if not d_phon:
            continue
        if k == q_norm:
            exact.append(disp)
            continue
        if d_phon == q_phon:
            phon_exact.append(disp)
            continue
        # Leading-consonant guard: never confuse Nithish with Lithish/Sathish or Das!
        if d_phon[0] != q_lead:
            continue
        d_toks = d_phon.split()
        if all(any(is_safe_token_prefix(qt, dt) for dt in d_toks) for qt in q_toks):
            prefix_hits.append(disp)
            continue
        # Check single-token phonetic similarity (same leading consonant, strict >= 0.84)
        best_tok_sim = max(
            (SequenceMatcher(None, q_toks[0], dt).ratio() for dt in d_toks if dt and dt[0] == q_lead),
            default=0.0,
        )
        if len(q_toks[0]) >= 4 and best_tok_sim >= 0.84:
            near_hits.append((best_tok_sim, disp))

    low_asr = asr_confidence is not None and float(asr_confidence) < 0.60

    if len(exact) == 1:
        return {
            "best": exact[0],
            "candidates": exact,
            "ambiguous": bool(low_asr),
            "confidence": 1.0,
            "reason": "low_asr_confidence" if low_asr else "exact",
        }
    if len(exact) > 1:
        return {"best": None, "candidates": exact, "ambiguous": True, "confidence": 0.9, "reason": "ambiguous_exact"}

    if len(phon_exact) == 1:
        return {
            "best": phon_exact[0],
            "candidates": phon_exact,
            "ambiguous": bool(low_asr),
            "confidence": 0.95,
            "reason": "low_asr_confidence" if low_asr else "phonetic_exact",
        }
    if len(phon_exact) > 1:
        return {"best": None, "candidates": phon_exact, "ambiguous": True, "confidence": 0.85, "reason": "ambiguous_phonetic"}

    if len(prefix_hits) == 1:
        return {
            "best": prefix_hits[0],
            "candidates": prefix_hits,
            "ambiguous": bool(low_asr),
            "confidence": 0.88,
            "reason": "low_asr_confidence" if low_asr else "prefix_exact",
        }
    if len(prefix_hits) > 1:
        return {"best": None, "candidates": prefix_hits, "ambiguous": True, "confidence": 0.78, "reason": "ambiguous_prefix"}

    if near_hits:
        near_hits.sort(key=lambda x: x[0], reverse=True)
        cands = [name for _, name in near_hits[:4]]
        if len(near_hits) == 1 and near_hits[0][0] >= 0.88 and not low_asr:
            return {"best": cands[0], "candidates": cands, "ambiguous": False, "confidence": round(near_hits[0][0], 2), "reason": "phonetic_close"}
        return {"best": None, "candidates": cands, "ambiguous": True, "confidence": round(near_hits[0][0], 2), "reason": "ambiguous_similar"}

    return {"best": None, "candidates": [], "ambiguous": False, "confidence": 0.0, "reason": "no_match"}
