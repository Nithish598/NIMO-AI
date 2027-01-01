# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/subprocess_utils.py — Windows Console Hiding & Redacted Diagnostics Logger.

1. `patch_windows_subprocesses()`: idempotently wraps `subprocess.Popen` on
   Windows with `CREATE_NO_WINDOW` (unless the caller explicitly requests
   `CREATE_NEW_CONSOLE` or `DETACHED_PROCESS`), eliminating black console
   window flashes across `main.py`, `ui.py`, tests, and MCP worker scripts.
2. Thread-safe Diagnostics ring buffer + `memory/diagnostics.log` writer that
   redacts API keys, OAuth tokens, and secrets cleanly while keeping
   `Activity Log` free of technical stack traces and error spam.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
from typing import Any

_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
_DIAG_LOG_PATH = _ROOT / "memory" / "diagnostics.log"
_DIAG_LOCK = threading.Lock()
_DIAG_ENTRIES: deque[dict[str, str]] = deque(maxlen=250)
_DIAG_LISTENERS: list[Any] = []


def redact_secrets(text: str) -> str:
    """Strip API keys, OAuth tokens, and bearer credentials from any string."""
    s = str(text or "")
    if not s:
        return ""
    s = re.sub(r"AIza[0-9A-Za-z_\-]{12,}", "[REDACTED_GEMINI_KEY]", s)
    s = re.sub(r"GOCSPX-[A-Za-z0-9_\-]+", "[REDACTED_CLIENT_SECRET]", s)
    s = re.sub(r"ya29\.[A-Za-z0-9_\-\.]+", "[REDACTED_ACCESS_TOKEN]", s)
    s = re.sub(r"1//[A-Za-z0-9_\-\.]+", "[REDACTED_REFRESH_TOKEN]", s)
    s = re.sub(r"sk-[A-Za-z0-9_\-]{12,}", "[REDACTED_API_KEY]", s)
    s = re.sub(
        r"(\"?(?:access_token|refresh_token|client_secret|id_token|api_key|gemini_api_key)\"?\s*[:=]\s*\"?)[^\",\s}]+",
        r"\1[REDACTED]",
        s,
        flags=re.IGNORECASE,
    )
    return s


def windows_no_window_flags() -> int:
    if platform.system() == "Windows":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def patch_windows_subprocesses() -> bool:
    """Ensure every subprocess launched on Windows hides transient console windows."""
    if platform.system() != "Windows":
        return False
    if getattr(subprocess, "_nimo_popen_patched", False):
        return True

    orig_popen = subprocess.Popen
    create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    create_new_console = int(getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010))
    detached_process = int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))

    class _HiddenPopen(orig_popen):
        def __init__(self, args, **kw):
            flags = int(kw.get("creationflags", 0) or 0)
            if not (flags & (create_new_console | detached_process)):
                kw["creationflags"] = flags | create_no_window
                kw.pop("startupinfo", None)
            super().__init__(args, **kw)

    subprocess.Popen = _HiddenPopen  # type: ignore[misc]
    subprocess._nimo_popen_patched = True  # type: ignore[attr-defined]
    return True


def record_diagnostic(category: str, message: str, *, level: str = "INFO") -> dict[str, str]:
    """Record a secret-redacted diagnostic event into memory + `memory/diagnostics.log`."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cat = (category or "system").strip().upper()[:24]
    lvl = (level or "INFO").strip().upper()[:10]
    clean_msg = redact_secrets(message).replace("\r", " ").strip()[:600]
    entry = {"ts": ts, "level": lvl, "category": cat, "message": clean_msg}
    line = f"[{ts}] [{lvl}] [{cat}] {clean_msg}"

    listeners_copy: list[Any] = []
    with _DIAG_LOCK:
        _DIAG_ENTRIES.append(entry)
        listeners_copy = list(_DIAG_LISTENERS)
        try:
            _DIAG_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            if _DIAG_LOG_PATH.exists() and _DIAG_LOG_PATH.stat().st_size > 2 * 1024 * 1024:
                prev = _DIAG_LOG_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()[-500:]
                _DIAG_LOG_PATH.write_text("\n".join(prev) + "\n", encoding="utf-8")
            with _DIAG_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass

    for cb in listeners_copy:
        try:
            cb(entry)
        except Exception:
            pass
    return entry


def get_diagnostics_history(limit: int = 80) -> list[dict[str, str]]:
    """Return recent in-memory (or log-file seeded) redacted diagnostics entries."""
    with _DIAG_LOCK:
        if not _DIAG_ENTRIES and _DIAG_LOG_PATH.is_file():
            try:
                lines = _DIAG_LOG_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]
                for ln in lines:
                    m = re.match(r"^\[([^\]]+)\]\s+\[([^\]]+)\]\s+\[([^\]]+)\]\s+(.*)$", ln)
                    if m:
                        _DIAG_ENTRIES.append({
                            "ts": m.group(1),
                            "level": m.group(2),
                            "category": m.group(3),
                            "message": redact_secrets(m.group(4)),
                        })
            except Exception:
                pass
        return list(_DIAG_ENTRIES)[-max(1, int(limit)) :]


def clear_diagnostics_history() -> None:
    with _DIAG_LOCK:
        _DIAG_ENTRIES.clear()
        try:
            if _DIAG_LOG_PATH.is_file():
                _DIAG_LOG_PATH.write_text("", encoding="utf-8")
        except Exception:
            pass


def subscribe_diagnostics(callback) -> None:
    with _DIAG_LOCK:
        if callback not in _DIAG_LISTENERS:
            _DIAG_LISTENERS.append(callback)
