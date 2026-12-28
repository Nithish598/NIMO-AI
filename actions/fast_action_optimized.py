"""
actions/fast_action_optimized.py — Deterministic Sub-Millisecond Fast-Action Dispatcher.

Replaces the legacy sleep(0.01) stub with a real zero-LLM-overhead command router
for unambiguous everyday Windows desktop actions (scrolling, browser tabs, copy/paste,
undo/redo, volume, quick app launches, emergency stop). Executes directly through
UnifiedComputerUseEngine & SafetyGate in milliseconds.
"""
from __future__ import annotations

import re
import time
from typing import Any, Optional

from core.autonomous_computer_use import get_computer_use_engine

# Unambiguous deterministic patterns -> (action_kind, payload)
_FAST_RULES: tuple[tuple[re.Pattern, str, dict[str, Any]], ...] = (
    (re.compile(r"^(?:stop|emergency\s+stop|abort|cancel\s+action|halt|நிறுத்து|ஸ்டாப்)$", re.I), "emergency_stop", {}),
    (re.compile(r"^(?:scroll\s+down|page\s+down|கீழே\s+ஸ்க்ரோல்|keezha\s+scroll)$", re.I), "scroll", {"direction": "down", "amount": 6}),
    (re.compile(r"^(?:scroll\s+up|page\s+up|மேலே\s+ஸ்க்ரோல்|mela\s+scroll)$", re.I), "scroll", {"direction": "up", "amount": 6}),
    (re.compile(r"^(?:next\s+tab|switch\s+tab)$", re.I), "hotkey", {"keys": ["ctrl", "tab"]}),
    (re.compile(r"^(?:previous\s+tab|prev\s+tab|last\s+tab)$", re.I), "hotkey", {"keys": ["ctrl", "shift", "tab"]}),
    (re.compile(r"^(?:new\s+tab)$", re.I), "hotkey", {"keys": ["ctrl", "t"]}),
    (re.compile(r"^(?:reopen\s+tab|restore\s+tab)$", re.I), "hotkey", {"keys": ["ctrl", "shift", "t"]}),
    (re.compile(r"^(?:refresh|reload|reload\s+page|refresh\s+page)$", re.I), "hotkey", {"keys": ["f5"]}),
    (re.compile(r"^(?:go\s+back|navigate\s+back)$", re.I), "hotkey", {"keys": ["alt", "left"]}),
    (re.compile(r"^(?:go\s+forward|navigate\s+forward)$", re.I), "hotkey", {"keys": ["alt", "right"]}),
    (re.compile(r"^(?:copy|copy\s+that|copy\s+selection)$", re.I), "hotkey", {"keys": ["ctrl", "c"]}),
    (re.compile(r"^(?:paste|paste\s+here|paste\s+it)$", re.I), "hotkey", {"keys": ["ctrl", "v"]}),
    (re.compile(r"^(?:select\s+all)$", re.I), "hotkey", {"keys": ["ctrl", "a"]}),
    (re.compile(r"^(?:undo)$", re.I), "hotkey", {"keys": ["ctrl", "z"]}),
    (re.compile(r"^(?:redo)$", re.I), "hotkey", {"keys": ["ctrl", "y"]}),
    (re.compile(r"^(?:save|save\s+file)$", re.I), "hotkey", {"keys": ["ctrl", "s"]}),
    (re.compile(r"^(?:minimize\s+window|minimize)$", re.I), "hotkey", {"keys": ["win", "down"]}),
    (re.compile(r"^(?:maximize\s+window|maximize)$", re.I), "hotkey", {"keys": ["win", "up"]}),
    (re.compile(r"^(?:switch\s+window|next\s+window)$", re.I), "hotkey", {"keys": ["alt", "tab"]}),
    (re.compile(r"^(?:mute|unmute|toggle\s+mute)$", re.I), "hotkey", {"keys": ["mute"]}),
    (re.compile(r"^(?:volume\s+up|increase\s+volume)$", re.I), "hotkey", {"keys": ["volumeup"]}),
    (re.compile(r"^(?:volume\s+down|decrease\s+volume)$", re.I), "hotkey", {"keys": ["volumedown"]}),
    (re.compile(r"^(?:open\s+notepad|launch\s+notepad)$", re.I), "open_app", {"target": "notepad"}),
    (re.compile(r"^(?:open\s+chrome|launch\s+chrome|open\s+google\s+chrome)$", re.I), "open_app", {"target": "chrome"}),
    (re.compile(r"^(?:open\s+calculator|launch\s+calculator)$", re.I), "open_app", {"target": "calculator"}),
    (re.compile(r"^(?:open\s+(?:file\s+)?explorer|open\s+this\s+pc|open\s+my\s+computer)$", re.I), "open_explorer", {"target": "this pc"}),
    (re.compile(r"^(?:open\s+recycle\s+bin)$", re.I), "open_explorer", {"target": "recycle bin"}),
    (re.compile(r"^(?:open\s+settings|open\s+windows\s+settings)$", re.I), "open_settings", {"target": ""}),
    (re.compile(r"^(?:open\s+(?:vs\s*code|visual\s+studio\s+code))$", re.I), "open_app", {"target": "vscode"}),
)


def parse_fast_command(utterance: str) -> Optional[tuple[str, dict[str, Any]]]:
    """Sub-millisecond deterministic parser. Returns (kind, payload) or None."""
    cleaned = re.sub(r"^(?:ultron[\s,:-]+|hey\s+ultron[\s,:-]+|please\s+)", "", (utterance or "").strip(), flags=re.I)
    cleaned = cleaned.rstrip(".!?").strip()
    if not cleaned or len(cleaned) > 64:
        return None
    for rx, kind, payload in _FAST_RULES:
        if rx.match(cleaned):
            return kind, dict(payload)
    return None


def execute_fast_command(utterance: str) -> Optional[dict[str, Any]]:
    """Parse and immediately execute an unambiguous desktop fast-command.
    Returns None if the utterance is NOT a deterministic fast command."""
    t0 = time.perf_counter()
    parsed = parse_fast_command(utterance)
    if parsed is None:
        return None
    kind, payload = parsed
    parse_ms = (time.perf_counter() - t0) * 1000.0
    engine = get_computer_use_engine()

    if kind == "emergency_stop":
        engine.estop.trigger_stop("Voice/command fast stop")
        res = {"ok": True, "message": "Stopped all autonomous actions immediately."}
    elif kind == "scroll":
        res = engine.scroll_screen(direction=payload["direction"], amount=payload["amount"])
    elif kind == "hotkey":
        res = engine.press_hotkey_safe(payload["keys"])
    elif kind == "open_app":
        res = engine.open_app_unified(payload["target"])
    elif kind == "open_explorer":
        res = engine.open_explorer(payload["target"])
    elif kind == "open_settings":
        res = engine.open_windows_settings(payload["target"])
    else:
        return None

    total_ms = (time.perf_counter() - t0) * 1000.0
    res["kind"] = kind
    res["parse_ms"] = round(parse_ms, 3)
    res["total_ms"] = round(total_ms, 2)
    return res


def fast_action_optimized(parameters: dict, player=None, speak=None, response=None, session_memory=None) -> str:
    """Auto-discovered ULTRON fast-action tool handler."""
    cmd = str((parameters or {}).get("command") or "").strip()
    if not cmd:
        return "Provide a short deterministic 'command' (e.g. 'scroll down', 'next tab', 'open notepad')."
    res = execute_fast_command(cmd)
    if res is None:
        return f"'{cmd}' is not a simple fast-action; use autonomous_computer_use or autonomous_task instead."
    return f"{res.get('message', 'Done.')} ({res['total_ms']}ms)"


# Backwards-compatible entrypoint for any legacy caller expecting main(args)
def main(args: Any) -> str:
    cmd = args if isinstance(args, str) else str((args or {}).get("command", ""))
    return fast_action_optimized({"command": cmd})


TOOL = {
    "name": "fast_action_optimized",
    "description": (
        "Ultra-low-latency deterministic desktop action dispatcher for unambiguous commands "
        "(scroll down/up, next/previous/new tab, refresh, go back/forward, copy/paste/undo/redo/save, "
        "minimize/maximize/switch window, mute/volume, quick open notepad/chrome/calculator/explorer/settings, stop)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "command": {
                "type": "STRING",
                "description": "Short unambiguous command such as 'scroll down', 'next tab', 'open notepad', 'stop'.",
            }
        },
        "required": ["command"],
    },
    "handler": fast_action_optimized,
}
