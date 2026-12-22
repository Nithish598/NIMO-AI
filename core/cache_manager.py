"""
Expiring Search & Current-Affairs Cache Manager for ULTRON.

Separates temporary search results & time-sensitive current facts from permanent
user memory (memory/long_term.json). Every cached entry stores:
- fetched_at_utc / fetched_at_ist
- expires_at_epoch (strict TTL by category)
- source_dates (oldest/newest publication timestamps)
- verified (bool)
Never serves expired current-affairs entries as current.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import threading
import time
from typing import Any, Optional

from core.time_engine import get_ist_now, get_utc_now


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


CACHE_PATH = _get_base_dir() / "memory" / "search_cache.json"
_LOCK = threading.Lock()
_MAX_ENTRIES = 120


def _make_key(query: str, mode: str = "search") -> str:
    norm = " ".join((query or "").lower().split())
    raw = f"{mode.lower().strip()}::{norm}"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:20]


def _load_all() -> dict[str, Any]:
    if not CACHE_PATH.exists():
        return {}
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_all(data: dict[str, Any]) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Prune expired entries before writing
    now = time.time()
    cleaned = {
        k: v for k, v in data.items()
        if isinstance(v, dict) and float(v.get("expires_at_epoch", 0)) > now
    }
    # Cap size keeping most recently fetched entries
    if len(cleaned) > _MAX_ENTRIES:
        ordered = sorted(
            cleaned.items(),
            key=lambda kv: float(kv[1].get("fetched_at_epoch", 0)),
            reverse=True,
        )[:_MAX_ENTRIES]
        cleaned = dict(ordered)
    CACHE_PATH.write_text(json.dumps(cleaned, indent=2, ensure_ascii=False), encoding="utf-8")


def get_cached_search(query: str, mode: str = "search") -> Optional[dict[str, Any]]:
    """Return cached search payload ONLY if unexpired; otherwise return None."""
    key = _make_key(query, mode)
    with _LOCK:
        store = _load_all()
        entry = store.get(key)
        if not isinstance(entry, dict):
            return None
        if float(entry.get("expires_at_epoch", 0)) <= time.time():
            # Expired — remove and force live refresh
            store.pop(key, None)
            try:
                _save_all(store)
            except Exception:
                pass
            return None
        return entry


def get_stale_fallback(query: str, mode: str = "search") -> Optional[dict[str, Any]]:
    """Strictly for explicit OFFLINE disclosure when internet is disconnected.
    Returned entry is tagged expired/stale so the caller never mistakes it for live."""
    key = _make_key(query, mode)
    with _LOCK:
        entry = _load_all().get(key)
        if isinstance(entry, dict):
            copy = dict(entry)
            copy["is_stale"] = True
            return copy
    return None


def set_cached_search(
    query: str,
    mode: str,
    category: str,
    payload: str,
    ttl_seconds: int,
    source_dates: list[str] | None = None,
    sources: list[dict[str, str]] | None = None,
) -> None:
    """Persist a temporary search result with strict TTL expiration."""
    if ttl_seconds <= 0 or not payload:
        return
    now_epoch = time.time()
    now_ist = get_ist_now().isoformat()
    now_utc = get_utc_now().isoformat()
    key = _make_key(query, mode)
    entry = {
        "query": query,
        "mode": mode,
        "category": category,
        "fetched_at_epoch": now_epoch,
        "expires_at_epoch": now_epoch + ttl_seconds,
        "fetched_at_ist": now_ist,
        "fetched_at_utc": now_utc,
        "ttl_seconds": ttl_seconds,
        "source_dates": source_dates or [],
        "sources": sources or [],
        "payload": payload,
    }
    with _LOCK:
        store = _load_all()
        store[key] = entry
        _save_all(store)


def clear_search_cache() -> int:
    with _LOCK:
        store = _load_all()
        count = len(store)
        if CACHE_PATH.exists():
            CACHE_PATH.write_text("{}", encoding="utf-8")
        return count
