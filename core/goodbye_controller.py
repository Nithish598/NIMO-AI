# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/goodbye_controller.py — Exact "Goodbye NIMO" Assistant-Only Shutdown Matcher.

Also preserves backward compatibility for legacy "Goodbye ULTRON" invocations.
"""
from __future__ import annotations

import re

# Reject negated phrases like "don't say goodbye nimo" / "do not close nimo"
_NEGATED_RE = re.compile(
    r"\b(?:don'?t|do\s+not|never|not|stop\s+saying)\b.{0,24}\bgood\s*bye\b|"
    r"(?:சொல்லாதே|மூடாதே|வேண்டாம்)",
    re.I,
)

# Exact complete trigger: "goodbye" + "nimo" (or legacy "ultron"), English or Tamil phonetic
_EXACT_GOODBYE_NIMO_RE = re.compile(
    r"(?:^|[\s.!?,;:\-\"'])(?:"
    r"good\s*bye[\s,!.:;\-]*(?:nimo|ultron)|"
    r"(?:குட்பை|குட்\s*பை)[\s,!.:;\-]*(?:நிமோ|அல்ட்ரான்|உல்ட்ரான்|nimo|ultron)|"
    r"good\s*bye[\s,!.:;\-]*(?:நிமோ|அல்ட்ரான்|உல்ட்ரான்)"
    r")(?:$|[\s.!?,;:\-\"'])",
    re.I,
)


def is_exact_goodbye_nimo(text: str) -> bool:
    """Return True ONLY when the utterance explicitly contains 'Goodbye NIMO' (or legacy 'Goodbye ULTRON')."""
    s = (text or "").strip()
    if not s:
        return False
    if _NEGATED_RE.search(s):
        return False
    return bool(_EXACT_GOODBYE_NIMO_RE.search(s))


# Backward-compatible alias for existing callers
is_exact_goodbye_ultron = is_exact_goodbye_nimo


def get_goodbye_farewell(lang: str = "ta", user_name: str = "Nithish") -> str:
    """Return natural warm farewell message in the active locked response language."""
    code = (lang or "ta").strip().lower()
    name = (user_name or "Nithish").strip() or "Nithish"
    if code.startswith("ta"):
        return f"சரி ஓகே, {name}. போயிட்டு வருகிறேன்."
    if code.startswith("hi"):
        return f"ठीक है {name}, फिर मिलते हैं।"
    if code.startswith("te"):
        return f"సరే {name}, మళ్ళీ కలుద్దాం."
    return f"Alright {name}, goodbye for now. See you later!"
