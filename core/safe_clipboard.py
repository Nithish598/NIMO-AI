"""
core/safe_clipboard.py — Verified, Non-Destructive Clipboard Manager (Phase 4C).

Fixes clipboard reliability bugs:
  - Preserves existing user clipboard content unless replacement is explicitly requested
    (or restores previous clipboard right after verified paste).
  - Verifies SHA-256 / exact match after copying generated code to clipboard.
  - Verifies target editor window has OS foreground focus BEFORE pasting (`Ctrl+V`)
    so code is NEVER accidentally pasted into an unrelated application!
"""
from __future__ import annotations

import hashlib
import time
from typing import Any, Optional

from core.autonomous_computer_use import get_computer_use_engine, get_foreground_window_info


def _read_clipboard() -> Optional[str]:
    try:
        import pyperclip
        val = pyperclip.paste()
        return val if isinstance(val, str) else ""
    except Exception:
        return None


def _write_clipboard(text: str) -> bool:
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        return False


def verified_copy(text: str, retries: int = 3) -> dict[str, Any]:
    """Copy exact text to clipboard and independently verify SHA-256 match."""
    expected_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    for _ in range(max(1, retries)):
        if not _write_clipboard(text):
            time.sleep(0.05)
            continue
        time.sleep(0.04)
        got = _read_clipboard()
        if got is not None and hashlib.sha256(got.encode("utf-8")).hexdigest() == expected_hash:
            return {"ok": True, "chars": len(text), "sha256": expected_hash[:16]}
        time.sleep(0.06)
    return {"ok": False, "error": "Clipboard verification failed after copy."}


def verified_paste_into_window(
    text: str,
    *,
    expected_window_substrings: tuple[str, ...],
    select_all_first: bool = False,
    save_after: bool = False,
    restore_previous_clipboard: bool = True,
) -> dict[str, Any]:
    """Copy code, verify clipboard content, verify target window focus, paste,
    optionally save, and restore previous unrelated clipboard content."""
    fg = get_foreground_window_info()
    title_l = fg.get("title", "").lower()
    proc_l = fg.get("process", "").lower()

    if expected_window_substrings:
        matched = any(sub.lower() in title_l or sub.lower() in proc_l for sub in expected_window_substrings)
        if not matched:
            return {
                "ok": False,
                "error": (
                    f"Refusing to paste: active window is '{fg.get('title', '')}' ({fg.get('process', '')}), "
                    f"expected one of {list(expected_window_substrings)}."
                ),
            }

    prev = _read_clipboard() if restore_previous_clipboard else None
    cp = verified_copy(text)
    if not cp.get("ok"):
        return cp

    eng = get_computer_use_engine()
    try:
        if select_all_first:
            eng.press_hotkey_safe(["ctrl", "a"])
            time.sleep(0.05)
        res = eng.press_hotkey_safe(["ctrl", "v"])
        if not res.get("ok"):
            return {"ok": False, "error": res.get("message", "Paste failed")}
        time.sleep(0.12)
        if save_after:
            eng.press_hotkey_safe(["ctrl", "s"])
            time.sleep(0.1)
        return {
            "ok": True,
            "target_window": fg.get("title", ""),
            "chars_pasted": len(text),
            "sha256": cp["sha256"],
            "saved": save_after,
            "clipboard_restored": restore_previous_clipboard and prev is not None,
        }
    finally:
        if restore_previous_clipboard and prev is not None:
            time.sleep(0.08)
            _write_clipboard(prev)
