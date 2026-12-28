"""
core/voice_turn_buffer.py — Natural Explanation Mode & Multilingual Continuation Buffer.

Solves premature cutoffs when the user naturally explains a multi-sentence task
(e.g., "ULTRON, I want to build a website. It should have a modern colorful interface...")
while keeping crisp single-action commands ("Open Chrome", "Scroll down", "Stop") instant.

IMPORTANT: This module operates strictly on recognized text turns & timing metadata.
It NEVER applies destructive spectral filtering or reduces mic_gain on raw audio capture.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from core.multilingual_stt import is_incomplete_utterance

_CRISP_COMMAND_RE = re.compile(
    r"^(?:(?:hey\s+)?ultron[\s,:-]+)?(?:stop|abort|cancel|scroll\s+(?:up|down)|"
    r"(?:next|previous|new|close)\s+tab|refresh|undo|redo|copy|paste|save|mute|"
    r"open\s+(?:chrome|notepad|calculator|explorer|settings|vscode|whatsapp)|"
    r"sleep|wake\s+up|smile|laugh|cry|pout|dance|bounce|நிறுத்து|சிரி|தூங்கு)$",
    re.I,
)

# Cues that the speaker is introducing or continuing a multi-sentence explanation
_EXPLANATION_OPENERS_RE = re.compile(
    r"(?i)\b(?:i\s+want\s+to\s+(?:build|create|make|design|prepare|develop)|"
    r"build\s+(?:me\s+)?a\s+|create\s+(?:me\s+)?a\s+|let(?:'s|\s+us)\s+(?:build|create|plan)|"
    r"it\s+should\s+(?:have|be|include)|make\s+sure\s+it|also\s+add|after\s+that|"
    r"first\s+.*|second\s+.*|and\s+then|enakku\s+oru|athula|apram|அதுல|அப்புறம்|முதல்ல)\b"
)

_CONTINUATION_TAIL_RE = re.compile(
    r"(?i)(?:\b(?:and|also|then|with|including|like|such\s+as|because|so|but|which|that|plus|"
    r"apram|athula|illana|மற்றும்|பிறகு|அப்புறம்|ஆனா|அதனால)|[,;:\-–—])\s*$"
)

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_LATIN_RE = re.compile(r"[A-Za-z]")

# Common Tanglish words that ASR occasionally mis-maps into Devanagari noise
_TANGLISH_CUES = frozenset({
    "pannu", "panna", "pandra", "podu", "sollu", "kaatu", "eduthu", "anuppu",
    "enakku", "unnoda", "ennoda", "athula", "apram", "romba", "nalla", "irukku",
    "irukkanum", "venum", "kudu", "paru", "paaru", "machan", "da", "di", "la", "ku",
})


@dataclass
class TurnDecision:
    ready: bool
    merged_text: str
    explanation_mode: bool
    recommended_wait_s: float
    reason: str


class NaturalExplanationTurnBuffer:
    """Buffers multi-sentence task explanations across natural thinking pauses
    without delaying crisp single-step commands."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        explanation_pause_s: float = 2.2,
        max_buffer_window_s: float = 25.0,
    ) -> None:
        self.enabled = enabled
        self.explanation_pause_s = explanation_pause_s
        self.max_buffer_window_s = max_buffer_window_s
        self._segments: list[str] = []
        self._first_ts: float = 0.0
        self._last_ts: float = 0.0
        self._lock = threading.Lock()

    def is_crisp_command(self, text: str) -> bool:
        return bool(_CRISP_COMMAND_RE.match((text or "").strip().rstrip(".!?")))

    def looks_like_explanation(self, text: str) -> bool:
        t = (text or "").strip()
        if not t or self.is_crisp_command(t):
            return False
        if _EXPLANATION_OPENERS_RE.search(t):
            return True
        if _CONTINUATION_TAIL_RE.search(t):
            return True
        if is_incomplete_utterance(t):
            return True
        return False

    def push_segment(self, text: str, now: Optional[float] = None) -> TurnDecision:
        """Accept a finalized speech segment and decide whether to dispatch immediately
        or wait briefly for the speaker's next explanatory sentence."""
        t = " ".join((text or "").split()).strip()
        ts = time.monotonic() if now is None else now
        if not t:
            return TurnDecision(False, "", False, 0.0, "empty")

        with self._lock:
            # Crisp stop/scroll/open commands NEVER wait in explanation buffer
            if not self.enabled or self.is_crisp_command(t):
                self._segments.clear()
                self._first_ts = 0.0
                self._last_ts = 0.0
                return TurnDecision(True, t, False, 0.0, "crisp_command")

            # Expire stale buffer if speaker started a brand new topic
            if self._segments and (ts - self._last_ts) > self.max_buffer_window_s:
                self._segments.clear()
                self._first_ts = 0.0

            if not self._segments:
                self._first_ts = ts
            self._segments.append(t)
            self._last_ts = ts
            merged = " ".join(self._segments)

            # Check if the speaker explicitly closed the explanation
            explicit_end = bool(re.search(r"(?i)\b(?:that(?:'s|\s+is)\s+all|go\s+ahead|start\s+now|do\s+it|proceed|அவ்வளவுதான்|ஆரம்பி)\b", t))
            if explicit_end or (ts - self._first_ts) >= self.max_buffer_window_s:
                self._segments.clear()
                self._first_ts = 0.0
                self._last_ts = 0.0
                return TurnDecision(True, merged, True, 0.0, "explanation_complete")

            # Wait briefly if the segment looks unfinished or opens a multi-sentence spec
            if _CONTINUATION_TAIL_RE.search(t) or is_incomplete_utterance(t) or (len(self._segments) == 1 and _EXPLANATION_OPENERS_RE.search(t)):
                return TurnDecision(False, merged, True, self.explanation_pause_s, "awaiting_continuation")

            # Normal standalone sentence -> ready right away
            self._segments.clear()
            self._first_ts = 0.0
            self._last_ts = 0.0
            return TurnDecision(True, merged, False, 0.0, "complete_turn")

    def flush_if_due(self, now: Optional[float] = None) -> Optional[str]:
        """Return buffered explanation text once the speaker has paused >= explanation_pause_s."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if not self._segments:
                return None
            if (ts - self._last_ts) >= self.explanation_pause_s:
                merged = " ".join(self._segments)
                self._segments.clear()
                self._first_ts = 0.0
                self._last_ts = 0.0
                return merged
            return None

    def clear(self) -> None:
        with self._lock:
            self._segments.clear()
            self._first_ts = 0.0
            self._last_ts = 0.0


def classify_multilingual_utterance(text: str, preferred_lang: str = "ta") -> dict[str, object]:
    """Detect script/language profile with Tamil/Tanglish protection against false Hindi bias."""
    s = (text or "").strip()
    tamil_chars = len(_TAMIL_RE.findall(s))
    dev_chars = len(_DEVANAGARI_RE.findall(s))
    latin_chars = len(_LATIN_RE.findall(s))
    words = set(re.findall(r"[a-z]+", s.lower()))
    tanglish_hits = sorted(words & _TANGLISH_CUES)

    if tamil_chars > 0 and latin_chars > 0:
        lang = "ta-en"
    elif tamil_chars > 0:
        lang = "ta"
    elif tanglish_hits:
        lang = "tanglish"
    elif dev_chars > 0 and dev_chars >= max(3, latin_chars):
        lang = "hi"
    elif latin_chars > 0:
        lang = "en"
    else:
        lang = preferred_lang

    return {
        "detected": lang,
        "tamil_chars": tamil_chars,
        "devanagari_chars": dev_chars,
        "tanglish_cues": tanglish_hits,
        "preserve_original_script": True,
    }
