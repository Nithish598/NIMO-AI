"""
memory/conversation_history.py — Persistent Conversation History Store for ULTRON.

Persists real user and assistant chat turns with timestamps in
`memory/conversation_history.json` so the Activity Log panel displays authentic
conversation history across sessions (never static placeholder messages).
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


HISTORY_PATH = _get_base_dir() / "memory" / "conversation_history.json"
MAX_STORED_MESSAGES = 500
_lock = Lock()
_last_sig: tuple[str, str, float] = ("", "", 0.0)


def _format_clock(dt: datetime) -> str:
    try:
        # Cross-platform 12-hour clock like "11:24 AM" without leading zero on hour
        hr = dt.hour % 12 or 12
        ampm = "AM" if dt.hour < 12 else "PM"
        return f"{hr}:{dt.minute:02d} {ampm}"
    except Exception:
        return dt.strftime("%H:%M")


def load_history(limit: int = 120) -> list[dict[str, Any]]:
    """Return the most recent persisted conversation messages (oldest -> newest)."""
    with _lock:
        if not HISTORY_PATH.exists():
            return []
        try:
            raw = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            items = [m for m in raw if isinstance(m, dict) and m.get("text")]
            if limit > 0 and len(items) > limit:
                return items[-limit:]
            return items
        except Exception as e:
            print(f"[History] Load warning: {e}")
            return []


def append_message(role: str, sender: str, text: str) -> dict[str, Any] | None:
    """Append a real conversation message (`role` in 'user' | 'assistant' | 'file') to disk."""
    global _last_sig
    clean = (text or "").strip()
    if not clean:
        return None
    norm_role = role if role in ("user", "assistant", "file") else "user"
    now_mono = time.monotonic()
    with _lock:
        if _last_sig[0] == norm_role and _last_sig[1] == clean and (now_mono - _last_sig[2]) < 2.0:
            return None
        _last_sig = (norm_role, clean, now_mono)

        now_dt = datetime.now()
        entry: dict[str, Any] = {
            "role": norm_role,
            "sender": (sender or ("You" if norm_role == "user" else "Ultron")).strip(),
            "text": clean,
            "timestamp": _format_clock(now_dt),
            "date": now_dt.strftime("%Y-%m-%d"),
            "iso": now_dt.isoformat(timespec="seconds"),
        }

        items: list[dict[str, Any]] = []
        if HISTORY_PATH.exists():
            try:
                raw = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    items = [m for m in raw if isinstance(m, dict) and m.get("text")]
            except Exception:
                items = []

        items.append(entry)
        if len(items) > MAX_STORED_MESSAGES:
            items = items[-MAX_STORED_MESSAGES:]

        try:
            HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            HISTORY_PATH.write_text(
                json.dumps(items, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as e:
            print(f"[History] Save warning: {e}")
        return entry


def clear_history() -> None:
    """Clear all persisted conversation history entries cleanly."""
    global _last_sig
    with _lock:
        _last_sig = ("", "", 0.0)
        try:
            HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            HISTORY_PATH.write_text("[]", encoding="utf-8")
        except Exception as e:
            print(f"[History] Clear warning: {e}")


def get_history_stats() -> dict[str, Any]:
    """Return summary stats of persisted conversation history."""
    items = load_history(limit=0)
    u_cnt = sum(1 for m in items if m.get("role") == "user")
    a_cnt = sum(1 for m in items if m.get("role") == "assistant")
    last_date = items[-1].get("date", "") if items else ""
    return {
        "total": len(items),
        "user": u_cnt,
        "assistant": a_cnt,
        "last_date": last_date,
    }
