"""
core/story_engine.py — Continuous Storytelling State & Ordered Chunk Playback Manager.

Solves ULTRON stopping after 1-2 sentences and asking "Should I continue?" by maintaining
explicit story session state, length/genre specs, exact continuation cursor, and ordered
bounded chunk lifecycle:
  IDLE -> RESPONSE_GENERATION -> AUDIO_GENERATION -> AUDIO_QUEUED -> AUDIO_PLAYING
       -> AUDIO_PAUSED | AUDIO_INTERRUPTED | AUDIO_COMPLETED

Additive & zero-disruption: does NOT alter Gemini Live's normal voice engine or concise
conversational defaults outside explicit story requests.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

_STATE_PATH = Path(__file__).resolve().parent.parent / "memory" / "story_state.json"

_VALID_LENGTHS = ("short", "normal", "long")
_VALID_GENRES = (
    "general", "funny", "moral", "adventure", "mystery",
    "bedtime", "educational", "fiction", "fantasy", "sci-fi", "friendship",
)

_LENGTH_GUIDANCE = {
    "short": (
        "Deliver one COMPLETE short story in a single continuous turn (~140–220 words, "
        "4–6 rich sentences): engaging opening, clear problem/event, climax, and satisfying ending."
    ),
    "normal": (
        "Deliver one COMPLETE well-developed story in a single continuous turn (~320–480 words, "
        "3–5 natural paragraphs): vivid opening, character development, turning point, resolution, and warm ending."
    ),
    "long": (
        "Deliver a richly detailed LONG story continuously (~650–900 words in this chapter/turn) "
        "with natural paragraph pauses. Only stop at a real output limit — never stop after 1–2 sentences "
        "and NEVER ask 'Should I continue?' mid-story. End either at a satisfying full conclusion or a clean "
        "chapter checkpoint so 'Continue the story' resumes seamlessly."
    ),
}


class PlaybackState(str, Enum):
    IDLE = "IDLE"
    RESPONSE_GENERATION = "RESPONSE_GENERATION"
    AUDIO_GENERATION = "AUDIO_GENERATION"
    AUDIO_QUEUED = "AUDIO_QUEUED"
    AUDIO_PLAYING = "AUDIO_PLAYING"
    AUDIO_PAUSED = "AUDIO_PAUSED"
    AUDIO_INTERRUPTED = "AUDIO_INTERRUPTED"
    AUDIO_COMPLETED = "AUDIO_COMPLETED"


@dataclass
class StoryChunk:
    index: int
    text: str
    pause_ms: int = 380
    queued: bool = False
    played: bool = False
    duplicate_guard_key: str = ""


@dataclass
class StorySession:
    story_id: str = ""
    title: str = ""
    topic: str = ""
    genre: str = "general"
    length: str = "normal"
    language: str = "ta"
    chunks: list[StoryChunk] = field(default_factory=list)
    next_index: int = 0
    total_delivered_chunks: int = 0
    continuation_note: str = ""
    completed: bool = False
    state: PlaybackState = PlaybackState.IDLE
    updated_at: float = 0.0


def _chunk_dedupe_key(text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.blake2b(norm.encode("utf-8"), digest_size=12).hexdigest()


def split_story_into_chunks(text: str, max_chunk_chars: int = 380) -> list[StoryChunk]:
    """Split a long story into ordered, natural sentence/paragraph chunks (bounded, no duplicates)."""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", raw) if p.strip()]
    chunks: list[StoryChunk] = []
    seen_hashes: set[str] = set()
    idx = 0

    for p_i, para in enumerate(paragraphs):
        sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", para) if s.strip()]
        if not sentences:
            sentences = [para]
        buf = ""
        for s in sentences:
            if not buf:
                buf = s
            elif len(buf) + 1 + len(s) <= max_chunk_chars:
                buf = f"{buf} {s}"
            else:
                key = _chunk_dedupe_key(buf)
                if key not in seen_hashes:
                    seen_hashes.add(key)
                    chunks.append(StoryChunk(index=idx, text=buf, pause_ms=340, duplicate_guard_key=key))
                    idx += 1
                buf = s
        if buf:
            key = _chunk_dedupe_key(buf)
            if key not in seen_hashes:
                seen_hashes.add(key)
                # Slightly longer natural pause at paragraph boundary (except final chunk)
                pause = 520 if p_i < len(paragraphs) - 1 else 0
                chunks.append(StoryChunk(index=idx, text=buf, pause_ms=pause, duplicate_guard_key=key))
                idx += 1
    return chunks


class ContinuousStoryManager:
    """Thread-safe manager for continuous storytelling, ordered chunk queue & resume state."""

    def __init__(self, max_queue: int = 64, state_path: Optional[Path | str] = None) -> None:
        self._lock = threading.Lock()
        self._state_path = Path(state_path) if state_path else _STATE_PATH
        self._session = StorySession()
        self._queue: collections.deque[StoryChunk] = collections.deque(maxlen=max_queue)
        self._played_keys: collections.deque[str] = collections.deque(maxlen=256)
        self._load_persisted_state()

    def _save_state_locked(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "story_id": self._session.story_id,
                "title": self._session.title,
                "topic": self._session.topic,
                "genre": self._session.genre,
                "length": self._session.length,
                "language": self._session.language,
                "next_index": self._session.next_index,
                "total_delivered_chunks": self._session.total_delivered_chunks,
                "continuation_note": self._session.continuation_note,
                "completed": self._session.completed,
                "state": self._session.state.value,
                "chunks": [
                    {"index": c.index, "text": c.text, "pause_ms": c.pause_ms, "played": c.played}
                    for c in self._session.chunks[-32:]
                ],
                "updated_at": self._session.updated_at,
            }
            self._state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_persisted_state(self) -> None:
        if not self._state_path.exists():
            return
        try:
            d = json.loads(self._state_path.read_text(encoding="utf-8"))
            chunks = [
                StoryChunk(
                    index=int(c.get("index", i)),
                    text=str(c.get("text", "")),
                    pause_ms=int(c.get("pause_ms", 380)),
                    played=bool(c.get("played", False)),
                    duplicate_guard_key=_chunk_dedupe_key(str(c.get("text", ""))),
                )
                for i, c in enumerate(d.get("chunks") or [])
                if str(c.get("text", "")).strip()
            ]
            st_val = str(d.get("state", "IDLE"))
            try:
                st = PlaybackState(st_val)
            except ValueError:
                st = PlaybackState.IDLE
            self._session = StorySession(
                story_id=str(d.get("story_id", "")),
                title=str(d.get("title", "")),
                topic=str(d.get("topic", "")),
                genre=str(d.get("genre", "general")),
                length=str(d.get("length", "normal")),
                language=str(d.get("language", "ta")),
                chunks=chunks,
                next_index=int(d.get("next_index", 0)),
                total_delivered_chunks=int(d.get("total_delivered_chunks", 0)),
                continuation_note=str(d.get("continuation_note", "")),
                completed=bool(d.get("completed", False)),
                state=st,
                updated_at=float(d.get("updated_at", 0.0)),
            )
        except Exception:
            pass

    def start_story(
        self,
        *,
        topic: str = "",
        genre: str = "general",
        length: str = "normal",
        language: str = "ta",
    ) -> dict[str, Any]:
        g = (genre or "general").strip().lower()
        if g not in _VALID_GENRES:
            g = "general"
        ln = (length or "normal").strip().lower()
        if ln not in _VALID_LENGTHS:
            ln = "normal"
        lang = "en" if str(language or "").strip().lower().startswith("en") else "ta"
        sid = f"story-{int(time.time())}"

        with self._lock:
            self._queue.clear()
            self._played_keys.clear()
            self._session = StorySession(
                story_id=sid,
                title=topic.strip()[:80] or f"{g.title()} Story",
                topic=topic.strip(),
                genre=g,
                length=ln,
                language=lang,
                state=PlaybackState.RESPONSE_GENERATION,
                updated_at=time.time(),
            )
            self._save_state_locked()

        lang_line = (
            "Speak naturally in warm, expressive TAMIL (ta-IN) unless English was requested."
            if lang == "ta"
            else "Speak naturally in warm, expressive ENGLISH."
        )
        directive = (
            f"[CONTINUOUS_STORY_MODE: story_id={sid}, genre={g}, length={ln}, language={lang}] "
            f"{_LENGTH_GUIDANCE[ln]} "
            f"Topic: {topic.strip() or 'choose an imaginative original topic matching the genre'}. "
            f"{lang_line} "
            "CRITICAL RULES: "
            "(1) Override brief-reply mode for this turn ONLY. "
            "(2) Do NOT stop after one or two sentences. "
            "(3) Do NOT ask 'Should I continue?', 'Do you want more?', or 'தொடரட்டுமா?' after each paragraph. "
            "(4) Deliver the complete arc uninterrupted: Opening -> Development -> Key Events -> Resolution -> Satisfying Ending."
        )
        return {
            "ok": True,
            "story_id": sid,
            "genre": g,
            "length": ln,
            "language": lang,
            "state": PlaybackState.RESPONSE_GENERATION.value,
            "directive": directive,
        }

    def enqueue_story_text(self, text: str, *, continuation_note: str = "", final: bool = True) -> dict[str, Any]:
        """Convert generated story prose into strictly ordered, deduplicated playback chunks."""
        new_chunks = split_story_into_chunks(text)
        if not new_chunks:
            return {"ok": False, "error": "Empty story text."}
        with self._lock:
            existing_keys = {c.duplicate_guard_key for c in self._session.chunks}
            base_idx = len(self._session.chunks)
            added = 0
            for ch in new_chunks:
                ch.duplicate_guard_key = _chunk_dedupe_key(ch.text)
                if ch.duplicate_guard_key in self._played_keys or ch.duplicate_guard_key in existing_keys:
                    continue
                ch.index = base_idx + added
                ch.queued = True
                existing_keys.add(ch.duplicate_guard_key)
                self._session.chunks.append(ch)
                self._queue.append(ch)
                added += 1
            if continuation_note:
                self._session.continuation_note = continuation_note.strip()[:500]
            self._session.completed = False if not final else (len(self._queue) == 0 and self._session.completed)
            self._session.state = PlaybackState.AUDIO_QUEUED if self._queue else self._session.state
            self._session.updated_at = time.time()
            self._save_state_locked()
            return {
                "ok": True,
                "added_chunks": added,
                "queued_chunks": len(self._queue),
                "total_chunks": len(self._session.chunks),
                "state": self._session.state.value,
            }

    def pop_next_chunk(self) -> Optional[StoryChunk]:
        with self._lock:
            if self._session.state in (PlaybackState.AUDIO_PAUSED, PlaybackState.AUDIO_INTERRUPTED):
                return None
            if not self._queue:
                return None
            ch = self._queue.popleft()
            self._session.state = PlaybackState.AUDIO_PLAYING
            self._session.updated_at = time.time()
            return ch

    def mark_chunk_played(self, chunk_index: int) -> dict[str, Any]:
        """Mark a specific chunk completed; story is AUDIO_COMPLETED only after final chunk plays."""
        with self._lock:
            for ch in self._session.chunks:
                if ch.index == chunk_index:
                    if not ch.played:
                        ch.played = True
                        self._played_keys.append(ch.duplicate_guard_key)
                        self._session.total_delivered_chunks += 1
                    self._session.next_index = max(self._session.next_index, chunk_index + 1)
                    break
            remaining = sum(1 for c in self._session.chunks if not c.played)
            if remaining == 0 and not self._queue and self._session.chunks:
                self._session.state = PlaybackState.AUDIO_COMPLETED
                self._session.completed = True
            self._session.updated_at = time.time()
            self._save_state_locked()
            return {
                "state": self._session.state.value,
                "next_index": self._session.next_index,
                "remaining_chunks": remaining,
                "completed": self._session.completed,
            }

    def pause(self) -> dict[str, Any]:
        with self._lock:
            if self._session.state in (PlaybackState.AUDIO_PLAYING, PlaybackState.AUDIO_QUEUED, PlaybackState.RESPONSE_GENERATION):
                self._session.state = PlaybackState.AUDIO_PAUSED
                self._session.updated_at = time.time()
                self._save_state_locked()
            return {"ok": True, "state": self._session.state.value, "next_index": self._session.next_index}

    def interrupt(self, reason: str = "User stop") -> dict[str, Any]:
        """Stop playback promptly while preserving exact continuation cursor."""
        with self._lock:
            if self._session.state in (
                PlaybackState.RESPONSE_GENERATION,
                PlaybackState.AUDIO_GENERATION,
                PlaybackState.AUDIO_QUEUED,
                PlaybackState.AUDIO_PLAYING,
                PlaybackState.AUDIO_PAUSED,
            ):
                # Re-queue unplayed tail stays preserved in self._session.chunks[next_index:]
                self._queue.clear()
                self._session.state = PlaybackState.AUDIO_INTERRUPTED
                self._session.updated_at = time.time()
                self._save_state_locked()
            return {
                "ok": True,
                "reason": reason,
                "state": self._session.state.value,
                "next_index": self._session.next_index,
            }

    def continue_story(self, *, summary_hint: str = "") -> dict[str, Any]:
        with self._lock:
            if not self._session.story_id:
                return {"ok": False, "error": "No previous story to continue. Say 'Tell me a story' first."}
            if self._session.completed and not self._session.continuation_note:
                return {
                    "ok": True,
                    "completed": True,
                    "state": PlaybackState.AUDIO_COMPLETED.value,
                    "directive": (
                        f"The previous story '{self._session.title}' already reached its ending. "
                        "Briefly tell the user that, and offer a fresh sequel or new story if they want one."
                    ),
                }
            unplayed = [c for c in self._session.chunks if not c.played and c.index >= self._session.next_index]
            if unplayed:
                self._queue.clear()
                for c in unplayed:
                    c.queued = True
                    self._queue.append(c)
                self._session.state = PlaybackState.AUDIO_QUEUED
                self._session.updated_at = time.time()
                self._save_state_locked()
                return {
                    "ok": True,
                    "mode": "buffered_resume",
                    "story_id": self._session.story_id,
                    "next_index": self._session.next_index,
                    "remaining_chunks": len(unplayed),
                    "next_text": " ".join(c.text for c in unplayed),
                    "state": self._session.state.value,
                }

            note = summary_hint.strip() or self._session.continuation_note or self._session.topic
            self._session.state = PlaybackState.RESPONSE_GENERATION
            self._session.updated_at = time.time()
            self._save_state_locked()
            lang_line = "Continue in TAMIL (ta-IN)." if self._session.language == "ta" else "Continue in ENGLISH."
            return {
                "ok": True,
                "mode": "generate_continuation",
                "story_id": self._session.story_id,
                "title": self._session.title,
                "next_index": self._session.next_index,
                "state": self._session.state.value,
                "directive": (
                    f"[CONTINUE_STORY: story_id={self._session.story_id}, title={self._session.title}, "
                    f"resume_from_chunk={self._session.next_index}] "
                    f"Do NOT restart from the beginning. Resume seamlessly from where the story left off "
                    f"({note or 'the previous scene'}) and deliver a complete, satisfying continuation through to its ending. "
                    f"{lang_line} Do NOT ask 'Should I continue?' mid-story."
                ),
            }

    def save_continuation_note(self, note: str, *, completed: bool = False) -> dict[str, Any]:
        with self._lock:
            self._session.continuation_note = (note or "").strip()[:600]
            self._session.completed = bool(completed)
            self._session.state = PlaybackState.AUDIO_COMPLETED if completed else PlaybackState.AUDIO_PAUSED
            self._session.updated_at = time.time()
            self._save_state_locked()
            return {"ok": True, "completed": self._session.completed, "state": self._session.state.value}

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "story_id": self._session.story_id,
                "title": self._session.title,
                "genre": self._session.genre,
                "length": self._session.length,
                "language": self._session.language,
                "state": self._session.state.value,
                "next_index": self._session.next_index,
                "total_chunks": len(self._session.chunks),
                "queued_chunks": len(self._queue),
                "completed": self._session.completed,
            }


_STORY_SINGLETON: Optional[ContinuousStoryManager] = None
_STORY_LOCK = threading.Lock()


def get_story_manager() -> ContinuousStoryManager:
    global _STORY_SINGLETON
    if _STORY_SINGLETON is None:
        with _STORY_LOCK:
            if _STORY_SINGLETON is None:
                _STORY_SINGLETON = ContinuousStoryManager()
    return _STORY_SINGLETON
