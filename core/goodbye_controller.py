"""
core/goodbye_controller.py — Exact "Goodbye ULTRON" Assistant-Only Shutdown Matcher.

CRITICAL RULES (Phase 4):
  - Triggers ONLY on the complete phrase "Goodbye ULTRON" (both words together).
  - NEVER triggers on casual "Goodbye", "Bye", "Good night", or unrelated sentences.
  - NEVER touches Windows OS power (Shutdown / Restart / Sleep) or unrelated apps.
"""
from __future__ import annotations

import re

# Reject negated phrases like "don't say goodbye ultron" / "do not close ultron"
_NEGATED_RE = re.compile(
    r"\b(?:don'?t|do\s+not|never|not|stop\s+saying)\b.{0,24}\bgood\s*bye\b|"
    r"(?:சொல்லாதே|மூடாதே|வேண்டாம்)",
    re.I,
)

# Exact complete trigger: BOTH "goodbye" AND "ultron" together (supports punctuation/comma/Tamil phonetic)
_EXACT_GOODBYE_ULTRON_RE = re.compile(
    r"(?:^|[\s.!?,;:\-\"'])(?:"
    r"good\s*bye[\s,!.:;\-]*ultron|"
    r"(?:குட்பை|குட்\s*பை)[\s,!.:;\-]*(?:அல்ட்ரான்|உல்ட்ரான்|ultron)|"
    r"good\s*bye[\s,!.:;\-]*(?:அல்ட்ரான்|உல்ட்ரான்)"
    r")(?:$|[\s.!?,;:\-\"'])",
    re.I,
)


def is_exact_goodbye_ultron(text: str) -> bool:
    """Return True ONLY when the utterance explicitly contains the complete 'Goodbye ULTRON' command."""
    s = (text or "").strip()
    if not s:
        return False
    if _NEGATED_RE.search(s):
        return False
    return bool(_EXACT_GOODBYE_ULTRON_RE.search(s))


def get_goodbye_farewell(lang: str = "ta", user_name: str = "Nithish") -> str:
    """Return natural warm farewell message in the active locked response language (zero 'Boss'!)."""
    code = (lang or "ta").strip().lower()
    name = (user_name or "Nithish").strip() or "Nithish"
    if code.startswith("ta"):
        return "சரி ஓகே, நிதீஷ். போயிட்டு வருகிறேன்."
    if code.startswith("hi"):
        return f"ठीक है {name}, फिर मिलते हैं।"
    if code.startswith("te"):
        return f"సరే {name}, మళ్ళీ కలుద్దాం."
    return f"Alright {name}, goodbye for now. See you later!"
