"""
core/intelligent_router.py — Intelligent Multi-App & MCP Task Router (Phases 12 & 13).

Parses complete natural Tamil, Tanglish, and English desktop/application commands
and routes them cleanly according to ULTRON's priority order:
  1. Verified MCP server tools (`mcp_<tool>`)
  2. Official CLIs / Windows APIs / Scripting (`winget`, `code.cmd`, Photoshop COM)
  3. Native Chrome / Browser Automation
  4. OpenSky UIA + AppReadinessManager
  5. Verified launch / web fallback

Never intercepts WhatsApp message sending (handled by core/message_extractor.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from core.message_extractor import is_whatsapp_message_intent


@dataclass
class RoutedTask:
    tool: str
    params: dict[str, Any]
    category: str
    control_layer: str  # mcp | api_cli | browser | uia
    raw: str


_SETTINGS_PAGE_MAP: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:display\s+scaling|screen\s+resolution|multiple\s+displays?|display\s+settings?)\b", re.I), "display"),
    (re.compile(r"\b(?:graphics\s+settings?)\b", re.I), "graphics"),
    (re.compile(r"\b(?:microphone\s+settings?|mic\s+settings?)\b", re.I), "microphone"),
    (re.compile(r"\b(?:sound\s+settings?|audio\s+settings?|output\s+devices?|input\s+devices?)\b", re.I), "sound"),
    (re.compile(r"\b(?:bluetooth\s+settings?|open\s+bluetooth)\b", re.I), "bluetooth"),
    (re.compile(r"\b(?:wi-?fi\s+settings?|open\s+wi-?fi)\b", re.I), "wifi"),
    (re.compile(r"\b(?:network\s+settings?)\b", re.I), "network"),
    (re.compile(r"\b(?:personalization|dark\s+mode\s+settings?|light\s+mode\s+settings?)\b", re.I), "colors"),
    (re.compile(r"\b(?:default\s+apps?)\b", re.I), "default_apps"),
    (re.compile(r"\b(?:installed\s+apps?|apps?\s+settings?)\b", re.I), "apps"),
    (re.compile(r"\b(?:storage\s+settings?)\b", re.I), "storage"),
    (re.compile(r"\b(?:windows\s+update)\b", re.I), "windows_update"),
    (re.compile(r"\b(?:windows\s+security|defender\s+settings?)\b", re.I), "windows_security"),
    (re.compile(r"\b(?:accessibility\s+settings?)\b", re.I), "accessibility"),
    (re.compile(r"\b(?:keyboard\s+settings?)\b", re.I), "keyboard"),
    (re.compile(r"\b(?:mouse\s+settings?)\b", re.I), "mouse"),
    (re.compile(r"\b(?:power\s+settings?|battery\s+settings?)\b", re.I), "power"),
    (re.compile(r"\b(?:about\s+(?:your\s+)?pc|system\s+information)\b", re.I), "about"),
    (re.compile(r"\b(?:task\s+manager)\b", re.I), "task_manager"),
    (re.compile(r"\b(?:device\s+manager)\b", re.I), "device_manager"),
    (re.compile(r"\b(?:disk\s+management)\b", re.I), "disk_management"),
    (re.compile(r"\b(?:computer\s+management)\b", re.I), "computer_management"),
    (re.compile(r"\b(?:control\s+panel)\b", re.I), "control_panel"),
]


def route_intelligent_command(raw_text: str) -> Optional[RoutedTask]:
    """Deterministically route clear high-value MCP/Windows/App commands before LLM fallback."""
    text = (raw_text or "").strip()
    if not text:
        return None
    low = text.lower()
    _is_explicit_bar_clear = bool(re.search(
        r"\b(?:(?:delete|erase|clear)\s+(?:the\s+)?(?:previous|old|last)\s+(?:text|msg|message|query|search)|clear\s+(?:chrome\s+)?(?:search|address)\s*bar)\b",
        low,
    ))
    if not _is_explicit_bar_clear and is_whatsapp_message_intent(text):
        return None

    # 1. MCP Diagnostics / Status
    if re.search(r"\b(?:mcp\s+(?:status|diagnostics|servers?|tools|health)|connected\s+mcp)\b", low):
        return RoutedTask(
            tool="mcp_control",
            params={"action": "diagnostics"},
            category="mcp_diagnostics",
            control_layer="mcp",
            raw=text,
        )

    # 1A. Phase 34 & 37 Deterministic Fast-Path Task Understanding Router (Audio, Radios, Display, Settings, Windows, Paint)
    try:
        from core.task_understanding_agent import parse_command_spec
        spec = parse_command_spec(text)
        if spec is not None and not spec.ambiguous:
            op = spec.operation
            if spec.domain == "emergency_stop":
                return RoutedTask(tool="mcp_desktop_stop", params={"reason": f"User stop command: {text}"}, category="emergency_stop", control_layer="mcp", raw=text)
            if spec.domain == "windows_audio":
                op_map = {"set_volume": "volume_set", "get_volume": "volume_get", "list_devices": "audio_devices"}
                if op == "change_volume" and spec.extra.get("flow", "output") == "output":
                    _d = int(spec.value or 10)
                    return RoutedTask(
                        tool="computer_settings",
                        params={"action": "volume_up" if _d >= 0 else "volume_down", "value": str(abs(_d))},
                        category="windows_audio",
                        control_layer="input",
                        raw=text,
                    )
                if op == "set_mute":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "mute" if spec.value else "unmute", "flow": spec.extra.get("flow", "output")}, category="windows_audio", control_layer="mcp", raw=text)
                if op in op_map:
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": op_map[op], "value": spec.value, "flow": spec.extra.get("flow", "output")}, category="windows_audio", control_layer="mcp", raw=text)
            elif spec.domain == "windows_battery_saver":
                if op == "get_battery_saver":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "battery_saver_status"}, category="windows_battery_saver", control_layer="mcp", raw=text)
                if op == "set_battery_saver":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "battery_saver_on" if spec.value else "battery_saver_off"}, category="windows_battery_saver", control_layer="mcp", raw=text)
            elif spec.domain == "windows_hotspot":
                hs_map = {"get_hotspot": "hotspot_status", "open_hotspot_settings": "hotspot_settings"}
                if op == "set_hotspot":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "hotspot_on" if spec.value else "hotspot_off"}, category="windows_hotspot", control_layer="mcp", raw=text)
                if op in hs_map:
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": hs_map[op]}, category="windows_hotspot", control_layer="mcp", raw=text)
            elif spec.domain == "search_composition":
                _exp_t = str(spec.extra.get("explicit_target") or "")
                if op == "focus_search_bar":
                    return RoutedTask(
                        tool="mcp_youtube_control",
                        params={
                            "action": "focus_search_bar",
                            "target_app": str(spec.extra.get("target_app") or "auto"),
                            "open_if_missing": bool(spec.extra.get("open_youtube", True)),
                            "clear_first": bool(spec.extra.get("clear_first", False)),
                        },
                        category="search_composition",
                        control_layer="mcp",
                        raw=text,
                    )
                if op == "compose_type_and_submit":
                    return RoutedTask(
                        tool="mcp_youtube_control",
                        params={"action": "search", "query": str(spec.value)},
                        category="search_composition",
                        control_layer="mcp",
                        raw=text,
                    )
                _sc_map = {
                    "compose_type": ("type_only", {"text": str(spec.value), "clear_first": bool(spec.extra.get("clear_first", False))}),
                    "compose_append": ("append", {"text": str(spec.value)}),
                    "compose_clear": ("clear_bar", {}),
                    "compose_replace": ("replace_text", {"text": str(spec.value)}),
                    "compose_submit": ("submit", {}),
                    "compose_cancel": ("cancel_search", {}),
                }
                if op in _sc_map:
                    _bc_act, _bc_extra = _sc_map[op]
                    _p = {"action": _bc_act, "browser": "chrome", **_bc_extra}
                    if _exp_t:
                        _p["search_target"] = _exp_t
                    return RoutedTask(tool="browser_control", params=_p, category="search_composition", control_layer="browser", raw=text)
            elif spec.domain == "chrome_tabs":
                _tp: dict[str, Any] = {"action": op, "browser": "chrome"}
                if op == "close_website" and spec.value:
                    _tp["site"] = str(spec.value)
                return RoutedTask(tool="browser_control", params=_tp, category="chrome_tabs", control_layer="browser", raw=text)
            elif spec.domain == "youtube_video":
                if op == "yt_chain":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "chain", "steps": list(spec.value)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_search":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "search", "query": str(spec.value)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_click_microphone":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "click_microphone"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_click_right_recommendation":
                    _rp: dict[str, Any] = {"action": "click_right_recommendation", "description": str(spec.value or ""), "part": str(spec.extra.get("part", "thumbnail"))}
                    if spec.extra.get("number") is not None:
                        _rp["number"] = int(spec.extra["number"])
                    return RoutedTask(tool="mcp_youtube_control", params=_rp, category="youtube_video", control_layer="mcp", raw=text)
                if op in ("yt_like", "yt_unlike"):
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "like" if op == "yt_like" else "unlike"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_open_shorts":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "open_shorts", "number": int(spec.value or 1)}, category="youtube_video", control_layer="mcp", raw=text)
                if op.startswith("yt_shorts_"):
                    return RoutedTask(tool="mcp_youtube_control", params={"action": op.replace("yt_", "", 1)}, category="youtube_video", control_layer="mcp", raw=text)
                if op in ("yt_volume_up", "yt_volume_down", "yt_mute", "yt_unmute"):
                    return RoutedTask(tool="mcp_youtube_control", params={"action": op.replace("yt_", "", 1)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "click_video_number":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "click_video_number", "number": int(spec.value), "part": str(spec.extra.get("part", "auto"))}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "click_thumbnail":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "click_thumbnail", "title": str(spec.value), "part": "thumbnail"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "click_video_description":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "click_video_description", "description": str(spec.value), "part": "thumbnail"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "click_video_title":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "click_video_title", "title": str(spec.value), "part": str(spec.extra.get("part", "auto"))}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "click_pointed_video":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "click_pointed_video"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "list_visible_videos":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "list_visible_videos"}, category="youtube_video", control_layer="mcp", raw=text)
                if op in ("yt_pause", "yt_play", "yt_resume", "yt_stop", "yt_replay", "yt_restart"):
                    return RoutedTask(tool="mcp_youtube_control", params={"action": op.replace("yt_", "")}, category="youtube_video", control_layer="mcp", raw=text)
                if op in ("yt_rewind", "yt_forward"):
                    return RoutedTask(tool="mcp_youtube_control", params={"action": op.replace("yt_", ""), "seconds": float(spec.value or 10)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_seek":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "seek", "timestamp": str(spec.value)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_set_speed":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "set_speed", "query": str(spec.value)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_set_resolution":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "set_resolution", "resolution": str(spec.value)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_fullscreen":
                    _fs_act = "exit_fullscreen" if spec.value == "exit" else ("toggle_fullscreen" if spec.value == "toggle" else "fullscreen")
                    return RoutedTask(tool="mcp_youtube_control", params={"action": _fs_act}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_theater":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "theater_mode"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_miniplayer":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "miniplayer"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_captions":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "captions", "state": str(spec.value or "toggle")}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_player_settings":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "player_settings"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_open_comments":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "open_comments"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_read_comments":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "read_comments"}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_type_comment":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "type_comment", "text": str(spec.value)}, category="youtube_video", control_layer="mcp", raw=text)
                if op == "yt_skip_ad":
                    return RoutedTask(tool="mcp_youtube_control", params={"action": "skip_ad"}, category="youtube_video", control_layer="mcp", raw=text)
            elif spec.domain == "fast_app_launch" and op == "open_app":
                return RoutedTask(
                    tool="open_app",
                    params={"action": "open", "app_name": str(spec.value), "new_window": bool(spec.extra.get("new_window", False))},
                    category="fast_app_launch",
                    control_layer="uia",
                    raw=text,
                )
            elif spec.domain == "cursor_control":
                if op == "cursor_move":
                    if isinstance(spec.value, list) and len(spec.value) == 2:
                        return RoutedTask(tool="mcp_desktop_invoke_control", params={"move_only": True, "x": spec.value[0], "y": spec.value[1]}, category="cursor_control", control_layer="mcp", raw=text)
                    return RoutedTask(tool="mcp_desktop_invoke_control", params={"name": str(spec.value), "move_only": True}, category="cursor_control", control_layer="mcp", raw=text)
                if op == "cursor_click":
                    return RoutedTask(tool="mcp_desktop_invoke_control", params={"name": str(spec.value), "button": spec.extra.get("button", "left"), "clicks": int(spec.extra.get("clicks", 1)), "move_only": False}, category="cursor_control", control_layer="mcp", raw=text)
            elif spec.domain == "chrome_browser":
                if op == "chrome_open_multiple":
                    return RoutedTask(tool="browser_control", params={"action": "open_multiple", "websites": list(spec.value), "browser": "chrome"}, category="chrome_multi_tab", control_layer="browser", raw=text)
                if op == "chrome_switch_tab":
                    return RoutedTask(tool="browser_control", params={"action": "switch_tab", "target": str(spec.value), "browser": "chrome"}, category="chrome_tab_switch", control_layer="browser", raw=text)
                if op == "chrome_switch_tab_index":
                    return RoutedTask(tool="browser_control", params={"action": "switch_tab_index", "amount": int(spec.value), "browser": "chrome"}, category="chrome_tab_switch", control_layer="browser", raw=text)
                if op == "chrome_navigate":
                    want_new = bool(spec.extra.get("new_tab", False))
                    return RoutedTask(tool="browser_control", params={"action": "new_tab" if want_new else "go_to", "url": str(spec.value), "browser": "chrome", "new_tab": want_new}, category="chrome_nav", control_layer="browser", raw=text)
                if op == "chrome_new_tab":
                    return RoutedTask(tool="browser_control", params={"action": "new_tab", "browser": "chrome"}, category="chrome_nav", control_layer="browser", raw=text)
                if op == "chrome_zoom":
                    return RoutedTask(tool="browser_control", params={"action": "zoom_set", "amount": int(spec.value), "browser": "chrome"}, category="chrome_zoom", control_layer="browser", raw=text)
                if op == "chrome_zoom_in":
                    return RoutedTask(tool="browser_control", params={"action": "zoom_in", "amount": abs(int(spec.value or 1)), "browser": "chrome"}, category="chrome_zoom", control_layer="browser", raw=text)
                if op == "chrome_zoom_out":
                    return RoutedTask(tool="browser_control", params={"action": "zoom_out", "amount": abs(int(spec.value or 1)), "browser": "chrome"}, category="chrome_zoom", control_layer="browser", raw=text)
                if op == "chrome_append":
                    return RoutedTask(tool="browser_control", params={"action": "append", "text": str(spec.value), "submit": bool(spec.extra.get("submit", False)), "browser": "chrome"}, category="chrome_nav", control_layer="browser", raw=text)
                if op == "chrome_submit":
                    return RoutedTask(tool="browser_control", params={"action": "submit", "browser": "chrome"}, category="chrome_nav", control_layer="browser", raw=text)
                if op == "chrome_clear":
                    return RoutedTask(tool="browser_control", params={"action": "clear_bar", "browser": "chrome"}, category="chrome_nav", control_layer="browser", raw=text)
                if op == "chrome_replace":
                    return RoutedTask(tool="browser_control", params={"action": "replace_text", "target": str(spec.target or ""), "text": str(spec.value or ""), "browser": "chrome"}, category="chrome_nav", control_layer="browser", raw=text)
                if op == "chrome_type":
                    return RoutedTask(tool="browser_control", params={"action": "type_only", "text": str(spec.value), "clear_first": False, "browser": "chrome"}, category="chrome_nav", control_layer="browser", raw=text)
                if op == "chrome_search":
                    return RoutedTask(tool="browser_control", params={"action": "search", "query": str(spec.value), "browser": "chrome"}, category="chrome_nav", control_layer="browser", raw=text)
            elif spec.domain == "notepad_lifecycle":
                if op == "notepad_open":
                    return RoutedTask(tool="notepad_control", params={"action": "open"}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_clear":
                    return RoutedTask(tool="notepad_control", params={"action": "clear"}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_delete_selected":
                    return RoutedTask(tool="notepad_control", params={"action": "delete_selected"}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_insert":
                    return RoutedTask(tool="notepad_control", params={"action": "insert", "text": str(spec.value)}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_replace":
                    return RoutedTask(tool="notepad_control", params={"action": "replace", "text": str(spec.value)}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_append":
                    return RoutedTask(tool="notepad_control", params={"action": "append", "text": str(spec.value)}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_save":
                    return RoutedTask(tool="notepad_control", params={"action": "save"}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_save_as":
                    return RoutedTask(tool="notepad_control", params={"action": "save_as", "filename": str(spec.value or "")}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_save_and_close":
                    return RoutedTask(tool="notepad_control", params={"action": "save_and_close", "filename": str(spec.value or "")}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_close_without_saving":
                    return RoutedTask(tool="notepad_control", params={"action": "close_without_saving"}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_replace_text":
                    return RoutedTask(tool="notepad_control", params={"action": "replace_text", "target": str(spec.target or ""), "text": str(spec.value or "")}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_delete_text":
                    return RoutedTask(tool="notepad_control", params={"action": "delete_text", "target": str(spec.target or "")}, category="notepad_lifecycle", control_layer="uia", raw=text)
                if op == "notepad_cancel_close":
                    return RoutedTask(tool="notepad_control", params={"action": "cancel_close"}, category="notepad_lifecycle", control_layer="uia", raw=text)
            elif spec.domain == "paint_lifecycle":
                if op == "paint_stop":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "stop"}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_open":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "open"}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_invert_colors":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "invert_colors"}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_new_canvas":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "new_canvas"}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_clear":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "clear"}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_brush_size":
                    _slot = int(spec.value) if str(spec.value or "").strip().isdigit() else 8
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "brush_size", "slot": _slot}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_save":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "save", "save_path": str(spec.value or "")}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_save_and_close":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "save_and_close", "save_path": str(spec.value or "")}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_close_without_saving":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "close_without_saving"}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_close":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "close"}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_erase_object":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "erase_object", "subject": str(spec.value or spec.target or "")}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_erase_and_draw":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "erase_and_draw", "erase_subject": str(spec.target or ""), "subject": str(spec.value or "")}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_zoom_in":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "zoom_in", "slot": max(1, int(spec.value or 1))}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_zoom_out":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "zoom_out", "slot": max(1, int(spec.value or 1))}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_zoom_set":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "zoom_set", "slot": int(spec.value or 100)}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_zoom_reset":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "zoom_reset", "slot": 100}, category="paint_lifecycle", control_layer="mcp", raw=text)
                if op == "paint_zoom_fit":
                    return RoutedTask(tool="mcp_paint_draw", params={"action": "zoom_fit"}, category="paint_lifecycle", control_layer="mcp", raw=text)
            elif spec.domain == "windows_radio":
                radio_map = {
                    "get_wifi": ("wifi_status", None), "set_wifi": ("wifi_on" if spec.value else "wifi_off", None),
                    "get_bluetooth": ("bluetooth_status", None), "set_bluetooth": ("bluetooth_on" if spec.value else "bluetooth_off", None),
                    "get_airplane_mode": ("airplane_status", None), "set_airplane_mode": ("airplane_on" if spec.value else "airplane_off", None),
                }
                if op in radio_map:
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": radio_map[op][0]}, category="windows_radio", control_layer="mcp", raw=text)
            elif spec.domain == "windows_display":
                if op == "set_theme":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "dark_mode" if spec.value == "dark" else "light_mode"}, category="windows_theme", control_layer="mcp", raw=text)
                if op == "get_night_light":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "night_light_get"}, category="windows_night_light", control_layer="mcp", raw=text)
                if op == "set_night_light":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "night_light_on" if spec.value else "night_light_off"}, category="windows_night_light", control_layer="mcp", raw=text)
                if op == "get_brightness":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "brightness_get"}, category="windows_brightness", control_layer="mcp", raw=text)
                if op == "set_brightness":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "brightness_set", "value": int(spec.value)}, category="windows_brightness", control_layer="mcp", raw=text)
                if op == "change_brightness":
                    return RoutedTask(tool="mcp_win_quick_system_control", params={"operation": "brightness_change", "value": int(spec.value)}, category="windows_brightness", control_layer="mcp", raw=text)
                if op == "set_display_scale":
                    return RoutedTask(tool="mcp_win_display_control", params={"action": "set_scale", "value": int(spec.value)}, category="windows_display_scale", control_layer="mcp", raw=text)
            elif spec.domain == "windows_settings" and op == "open_settings":
                return RoutedTask(tool="mcp_win_settings_open", params={"page": str(spec.value)}, category="windows_settings", control_layer="mcp", raw=text)
            elif spec.domain == "window_management":
                wm_map = {"minimize_all": "minimize_all", "restore_all": "restore_all", "window_minimize": "minimize", "window_maximize": "maximize", "window_restore": "restore", "window_close": "close", "window_switch": "switch"}
                if op in wm_map:
                    return RoutedTask(tool="mcp_win_window_control", params={"operation": wm_map[op], "target": str(spec.target or "")}, category="window_management", control_layer="mcp", raw=text)
            elif spec.domain == "universal_input":
                if op == "universal_zoom":
                    return RoutedTask(tool="autonomous_computer_use", params={"action": "zoom", "mode": str(spec.value or "in"), "steps": int(spec.extra.get("steps", 2))}, category="universal_zoom", control_layer="input", raw=text)
                if op == "universal_scroll":
                    return RoutedTask(tool="autonomous_computer_use", params={"action": "scroll", "direction": str(spec.value or "down"), "amount": int(spec.extra.get("amount", 6))}, category="universal_scroll", control_layer="input", raw=text)
            elif spec.domain == "paint_drawing" and op == "paint_draw":
                p_params: dict[str, Any] = {"action": "draw", "subject": str(spec.value)}
                if "clear_canvas" in spec.extra and spec.extra["clear_canvas"] is not None:
                    p_params["clear_canvas"] = bool(spec.extra["clear_canvas"])
                return RoutedTask(tool="mcp_paint_draw", params=p_params, category="paint_draw", control_layer="mcp", raw=text)
    except Exception:
        pass

    # 1B. WhatsApp Unread Messages, Recent Messages, One-by-One Reader & Status (Phase 3)
    if (
        not re.search(r"\b(?:gmail|emails?|inbox|outlook)\b", low)
        and re.search(r"\b(?:unread\s+(?:whatsapp\s+)?messages?|how\s+many\s+unread|which\s+chats?\s+have\s+unread|who\s+sent\s+(?:me\s+)?unread|show\s+(?:my\s+)?unread|who\s+messaged\s+me\s+recently|latest\s+whatsapp\s+messages?|who\s+sent\s+the\s+last\s+message|read\s+(?:my\s+)?recent\s+(?:whatsapp\s+)?messages?)\b", low)
    ):
        return RoutedTask(
            tool="mcp_whatsapp_control",
            params={"action": "inspect_unread"},
            category="whatsapp_inspect",
            control_layer="mcp",
            raw=text,
        )
    if re.search(r"\b(?:read\s+(?:my\s+)?unread\s+messages?\s+one\s+by\s+one|read\s+(?:the\s+)?next\s+unread|continue\s+reading)\b", low):
        return RoutedTask(
            tool="mcp_whatsapp_control",
            params={"action": "read_next_unread"},
            category="whatsapp_reader",
            control_layer="mcp",
            raw=text,
        )
    if re.search(r"\bstop\s+reading\b", low):
        return RoutedTask(
            tool="mcp_whatsapp_control",
            params={"action": "stop_reading"},
            category="whatsapp_reader",
            control_layer="mcp",
            raw=text,
        )
    if re.search(r"\b(?:whatsapp\s+status|open\s+status|show\s+(?:available\s+)?status(?:\s+updates?)?)\b", low):
        return RoutedTask(
            tool="mcp_whatsapp_control",
            params={"action": "view_statuses"},
            category="whatsapp_status",
            control_layer="mcp",
            raw=text,
        )
    if re.search(r"\b(?:next\s+status)\b", low):
        return RoutedTask(tool="mcp_whatsapp_control", params={"action": "next_status"}, category="whatsapp_status", control_layer="mcp", raw=text)
    if re.search(r"\b(?:previous\s+status|prev\s+status)\b", low):
        return RoutedTask(tool="mcp_whatsapp_control", params={"action": "prev_status"}, category="whatsapp_status", control_layer="mcp", raw=text)

    if re.search(r"\b(?:missed\s+(?:whatsapp\s+)?calls?|whatsapp\s+calls?|call\s+history)\b", low):
        return RoutedTask(tool="mcp_whatsapp_control", params={"action": "inspect_calls"}, category="whatsapp_calls", control_layer="mcp", raw=text)

    # 1B-1.5. Mode B — Explicit Chrome Gmail Browser Compose Control (ADD-ONLY; keeps Mode A Gmail API untouched!)
    if (
        "outlook" not in low
        and (
            ("gmail" in low and any(k in low for k in ("chrome", "browser", "compose")))
            or (
                re.search(r"\b(?:chrome[- ]?la|in\s+chrome)\b", low)
                and "gmail" in low
            )
        )
        and any(k in low for k in ("compose", "open", "new message", "write", "type", "generate", "draft"))
        and not re.search(r"\b(?:connect|disconnect|revoke|status|labels|unread|spam|subscription)\b", low)
    ):
        if any(k in low for k in ("generate", "birthday", "professional", "wishes", "apology", "congrat", "thank you", "job application")):
            return RoutedTask(
                tool="mcp_gmail_browser_control",
                params={"action": "generate_email", "purpose": text},
                category="gmail_browser_generate",
                control_layer="mcp",
                raw=text,
            )
        return RoutedTask(
            tool="mcp_gmail_browser_control",
            params={"action": "open_and_compose"},
            category="gmail_browser_compose",
            control_layer="mcp",
            raw=text,
        )

    # 1B-2. Gmail & Outlook Intelligence (Official Incremental OAuth 2.0 + Read/Search/Summarize/Draft/Send)
    if (
        "gmail" in low
        or re.search(r"\b(?:emails?|inbox|mail)\b", low)
        and any(
            k in low
            for k in (
                "unread", "latest", "recent", "spam", "trash", "subscription", "inbox",
                "categorize", "draft", "summarize", "summarise", "read", "search", "find",
                "check", "show", "list", "from ", "about ", "labels", "send", "connect", "disconnect",
            )
        )
    ) and "outlook" not in low:
        # OAuth Connect / Upgrade / Disconnect / Status / Labels
        if re.search(r"\b(?:disconnect|sign\s*out|log\s*out|revoke)\b", low) and "gmail" in low:
            return RoutedTask(tool="mcp_gmail_status", params={"action": "disconnect", "revoke": True}, category="gmail_disconnect", control_layer="mcp", raw=text)
        if re.search(r"\b(?:approve|enable)\b.*\b(?:compose|draft|send)\b", low) and ("gmail" in low or "email" in low):
            return RoutedTask(tool="mcp_gmail_status", params={"action": "connect", "scope_tier": "compose"}, category="gmail_upgrade_compose", control_layer="mcp", raw=text)
        if re.search(r"\b(?:connect|link|sign\s*in|authorize|authenticate|login)\b", low) and "gmail" in low:
            return RoutedTask(tool="mcp_gmail_status", params={"action": "connect", "scope_tier": "readonly"}, category="gmail_connect", control_layer="mcp", raw=text)
        if re.search(r"\b(?:status|which\s+account|connected\s+account|who\s+am\s+i|am\s+i\s+signed)\b", low) and "gmail" in low:
            return RoutedTask(tool="mcp_gmail_status", params={"action": "status"}, category="gmail_status", control_layer="mcp", raw=text)
        if re.search(r"\blabels?\b", low) and ("gmail" in low or "inbox" in low or "email" in low):
            return RoutedTask(tool="mcp_gmail_status", params={"action": "labels"}, category="gmail_labels", control_layer="mcp", raw=text)

        # Summarize selected or latest email
        if re.search(r"\b(?:summarize|summarise|summary\s+of)\b", low) and ("email" in low or "mail" in low or "gmail" in low):
            m_idx = re.search(r"\b(?:email|message)\s*#?(\d+)\b", low)
            mid = m_idx.group(1) if m_idx else ("latest" if any(w in low for w in ("latest", "last", "newest", "recent")) else "this")
            return RoutedTask(tool="mcp_gmail_search_and_read", params={"action": "summarize", "message_id": mid}, category="gmail_summarize", control_layer="mcp", raw=text)

        # Read latest / specific email
        if re.search(r"\b(?:read|open)\b", low) and re.search(r"\b(?:latest|last|newest|first|recent|this|that|\d+(?:st|nd|rd|th)?|#\d+)\s+(?:gmail\s+)?e?mail\b|\bread\s+(?:my\s+)?e?mail\s*#?\d+", low):
            m_idx = re.search(r"#?(\d+)", low)
            mid = m_idx.group(1) if m_idx else ("this" if re.search(r"\b(?:this|that)\b", low) else "latest")
            return RoutedTask(tool="mcp_gmail_search_and_read", params={"action": "read", "message_id": mid}, category="gmail_read", control_layer="mcp", raw=text)

        # Create draft email (preserves exact original language & script; never translates!)
        if re.search(r"\b(?:create|write|make|compose|save)\s+(?:a\s+)?(?:draft\s+email|email\s+draft|gmail\s+draft|draft)\b", low):
            m_to = re.search(r"\bto\s+([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})", text, re.I)
            m_subj = re.search(r"\b(?:subject|about|titled)\s*[:\-]?\s*[\"']?([^\"'\n]+?)[\"']?(?=\s+(?:saying|body|message|with\s+body|with\s+message)\b|$)", text, re.I)
            m_body = re.search(r"\b(?:saying|body|message|with\s+body|with\s+message)\s*[:\-]?\s*(.+)$", text, re.I | re.S)
            if m_to:
                return RoutedTask(
                    tool="mcp_gmail_compose_and_send",
                    params={
                        "action": "draft",
                        "to": m_to.group(1).strip(),
                        "subject": (m_subj.group(1).strip() if m_subj else "Draft from ULTRON"),
                        "body": (m_body.group(1).strip() if m_body else ""),
                    },
                    category="gmail_draft",
                    control_layer="mcp",
                    raw=text,
                )

        # Search by sender: "Search emails from [sender]"
        m_from = re.search(r"\b(?:search|find|show|get|list)\s+(?:my\s+)?(?:gmail\s+|e?mails?\s+)?from\s+(.+?)(?:\s+in\s+gmail)?\s*[.!?]*$", text, re.I)
        if m_from:
            snd = m_from.group(1).strip(" \"'.!?")
            if snd:
                return RoutedTask(tool="mcp_gmail_search_and_read", params={"action": "search", "sender": snd, "max_results": 10}, category="gmail_search", control_layer="mcp", raw=text)

        # Search by subject: "Find the email about [subject]"
        m_about = re.search(r"\b(?:search|find|show|get)\s+(?:the\s+|my\s+)?(?:gmail\s+|e?mails?\s+)?(?:about|regarding|with\s+subject)\s+(.+?)(?:\s+in\s+gmail)?\s*[.!?]*$", text, re.I)
        if m_about:
            sub_q = m_about.group(1).strip(" \"'.!?")
            if sub_q:
                return RoutedTask(tool="mcp_gmail_search_and_read", params={"action": "search", "subject": sub_q, "max_results": 10}, category="gmail_search", control_layer="mcp", raw=text)

        if "subscription" in low:
            return RoutedTask(tool="mcp_gmail_categorize_and_subscriptions", params={"mode": "subscriptions"}, category="gmail_subscriptions", control_layer="mcp", raw=text)
        if "spam" in low:
            return RoutedTask(tool="mcp_gmail_search_and_read", params={"action": "search", "query": "in:spam", "include_spam_trash": True}, category="gmail_spam", control_layer="mcp", raw=text)
        if "unread" in low:
            return RoutedTask(tool="mcp_gmail_search_and_read", params={"action": "search", "unread_only": True, "max_results": 10}, category="gmail_unread", control_layer="mcp", raw=text)
        if "dashboard" in low or "how many" in low or "counts" in low:
            return RoutedTask(tool="mcp_gmail_dashboard", params={}, category="gmail_dashboard", control_layer="mcp", raw=text)
        if any(k in low for k in ("latest", "recent", "inbox", "check", "show", "list")):
            return RoutedTask(tool="mcp_gmail_search_and_read", params={"action": "search", "query": "in:inbox", "max_results": 10}, category="gmail_recent", control_layer="mcp", raw=text)

    if "outlook" in low and any(k in low for k in ("email", "unread", "recent", "inbox", "status", "check")):
        act_ol = "list_unread" if "unread" in low else ("list_recent" if any(k in low for k in ("recent", "inbox", "email")) else "status")
        return RoutedTask(tool="mcp_outlook_control", params={"action": act_ol}, category="outlook", control_layer="mcp", raw=text)

    # 1B-3. Windows 11 Display Scale & Brightness Direct Verified Control (Phase 5)
    m_scale = re.search(r"(?:display\s+scale|scaling|screen\s+scale|dpi).*?(?:to\s+)?(\d{2,3})\s*%?", low)
    if m_scale:
        return RoutedTask(tool="mcp_win_display_control", params={"action": "set_scale", "value": int(m_scale.group(1))}, category="windows_display_scale", control_layer="mcp", raw=text)
    m_bright = re.search(r"(?:brightness|பிரைட்னஸ்).*?(?:to\s+|வந்து\s+)?(\d{1,3})\s*%?", low)
    if m_bright:
        return RoutedTask(tool="mcp_win_display_control", params={"action": "set_brightness", "value": int(m_bright.group(1))}, category="windows_brightness", control_layer="mcp", raw=text)

    # 1C. Microsoft Paint Drawing, Color & Tool Intelligence (Phase 7)
    m_paint_col = re.search(r"(?:change|fill|set|மாத்து|பூசு).*?\b(red|green|blue|yellow|orange|purple|pink|black|white|brown|gray|grey|cyan|turquoise|ரெட்|சிவப்பு|பச்சை|நீலம்|மஞ்சள்)\b", low)
    if m_paint_col and any(k in low for k in ("paint", "elephant", "crocodile", "color", "colour", "fill", "கலர்", "முதலை", "யானை")):
        col_val = m_paint_col.group(1)
        act_p = "fill_color" if any(k in low for k in ("fill", "elephant", "crocodile", "முதலை", "யானை", "change", "மாத்து")) else "set_color"
        return RoutedTask(tool="mcp_paint_draw", params={"action": act_p, "color": col_val}, category="paint_color", control_layer="mcp", raw=text)

    m_paint = re.search(r"\bpaint\b.*?\bdraw\s+(?:an?\s+|the\s+)?([a-z0-9 ,'.&_-]{2,120})", low) or re.search(r"\bdraw\s+(?:an?\s+|the\s+)?([a-z0-9 ,'.&_-]{2,120}?)\s+in\s+(?:ms\s+)?paint\b", low)
    if m_paint:
        subj = m_paint.group(1).strip(" .!?")
        if subj:
            return RoutedTask(
                tool="mcp_paint_draw",
                params={"action": "draw", "subject": subj},
                category="paint_draw",
                control_layer="mcp",
                raw=text,
            )

    # 1C-2. Online Compiler Explicit Workflow (Phase 13)
    if "online compiler" in low or "online python" in low or "online html" in low:
        lang = "html" if "html" in low else ("javascript" if "javascript" in low or "js" in low else ("cpp" if "c++" in low or "cpp" in low else "python"))
        comp = "onecompiler" if lang == "html" else "programiz"
        sample = "<!DOCTYPE html><html><body><h1>Hello from ULTRON</h1></body></html>" if lang == "html" else "print('Hello from ULTRON')"
        return RoutedTask(tool="mcp_online_compiler_run", params={"compiler": comp, "language": lang, "code": sample}, category="online_compiler", control_layer="mcp", raw=text)

    # 1C-3. SEO Technical Audit & Keyword Research (Phase 17)
    m_seo_url = re.search(r"\bseo\b.*?(https?://\S+|\b[a-z0-9.-]+\.(?:com|org|net|io|dev|in|ai)\b)", low)
    if m_seo_url:
        return RoutedTask(tool="mcp_seo_analyze", params={"action": "audit_url", "url": m_seo_url.group(1)}, category="seo_audit", control_layer="mcp", raw=text)
    if "keyword research" in low or ("seo" in low and "keyword" in low):
        return RoutedTask(tool="mcp_seo_analyze", params={"action": "keyword_research", "topic": text}, category="seo_keywords", control_layer="mcp", raw=text)

    # 1D. Chess Engine & Board Interaction (Phase 9)
    if "chess" in low:
        if any(k in low for k in ("detect", "scan", "see", "find")):
            return RoutedTask(tool="mcp_chess_control", params={"action": "detect_board"}, category="chess", control_layer="mcp", raw=text)
        if any(k in low for k in ("legal move", "possible move")):
            return RoutedTask(tool="mcp_chess_control", params={"action": "legal_moves"}, category="chess", control_layer="mcp", raw=text)
        if any(k in low for k in ("best", "analyze", "suggest", "next move")):
            return RoutedTask(tool="mcp_chess_control", params={"action": "best_move"}, category="chess", control_layer="mcp", raw=text)

    # 2. Chrome Profile Account Selection (e.g. "Chrome-la Nithish account select panni open pannu")
    m_prof = (
        re.search(r"chrome(?:-?la|\s+la|\s+in)?\s+([a-z0-9._@ -]{2,32}?)\s+(?:account|profile)\b", text, re.I)
        or re.search(r"(?:open|switch|select)\s+(?:chrome\s+)?(?:profile|account)\s+([a-z0-9._@ -]{2,32})", text, re.I)
    )
    if m_prof and "chrome" in low:
        acct = m_prof.group(1).strip(" -,.?!")
        if acct:
            return RoutedTask(
                tool="mcp_chrome_open_profile",
                params={"account": acct},
                category="chrome_profile",
                control_layer="mcp",
                raw=text,
            )
    if re.search(r"\bchrome\s+(?:profiles?|accounts?)\b", low) and any(k in low for k in ("list", "show", "what", "which")):
        return RoutedTask(
            tool="mcp_chrome_list_profiles",
            params={},
            category="chrome_profile",
            control_layer="mcp",
            raw=text,
        )

    # 3. Local Media Playback in Downloads / Videos / Desktop (NEVER YouTube!)
    m_local_play = (
        re.search(r"(?:downloads|videos|desktop|music)(?:\s+folder)?(?:-?la|\s+la|\s+in)?\s+(?:irukkura\s+|ulla\s+)?(.+?)\s+(?:play\s+pannu|play|podu|open\s+pannu)$", text, re.I)
        or re.search(r"play\s+(.+?)\s+(?:from|in)\s+(?:my\s+)?(downloads|videos|desktop|music)\b", text, re.I)
    )
    if m_local_play:
        if "play " in low[:8]:
            query = m_local_play.group(1).strip()
            folder = m_local_play.group(2).strip().lower()
        else:
            folder_m = re.search(r"\b(downloads|videos|desktop|music)\b", low)
            folder = folder_m.group(1) if folder_m else "downloads"
            query = m_local_play.group(1).strip()
        if query and not any(w in low for w in ("youtube", "spotify")):
            return RoutedTask(
                tool="mcp_win_play_local_media",
                params={"query": query, "folder": folder},
                category="local_media",
                control_layer="mcp",
                raw=text,
            )

    # 4. File Explorer Folder Open + Verified Listing ("Downloads open pannu")
    m_folder_open = re.match(
        r"^(?:open\s+)?(downloads|documents|desktop|pictures|videos|music|recycle\s+bin)(?:\s+folder)?(?:\s+open(?:\s+pannu)?|\s+thira)?$",
        low.strip(" .!?"),
        re.I,
    )
    if m_folder_open and any(k in low for k in ("open", "thira", "pannu")):
        return RoutedTask(
            tool="mcp_win_open_folder_and_list",
            params={"folder": m_folder_open.group(1).lower(), "open_explorer": True},
            category="file_explorer",
            control_layer="mcp",
            raw=text,
        )

    # 5. Microsoft Store Search / Updates (always verifies publisher & confirms before install!)
    if "microsoft store" in low or "ms store" in low or "windows store" in low:
        if "update" in low:
            return RoutedTask(
                tool="mcp_win_store_check_updates",
                params={},
                category="microsoft_store",
                control_layer="mcp",
                raw=text,
            )
        m_store = re.search(r"(?:microsoft|ms|windows)\s+store(?:-?la|\s+la)?\s+(.+?)\s+(?:search|find|install|download|open)", text, re.I)
        if m_store:
            q = re.sub(r"\b(?:panni|and|app|please)\b", "", m_store.group(1), flags=re.I).strip()
            if q:
                return RoutedTask(
                    tool="mcp_win_store_search",
                    params={"query": q},
                    category="microsoft_store",
                    control_layer="mcp",
                    raw=text,
                )

    # 6. Windows 11 Settings Pages & Admin Consoles (24 pages)
    if any(k in low for k in ("open", "show", "go to", "settings", "manager", "management", "control panel", "thira", "pannu")):
        for rx, page_key in _SETTINGS_PAGE_MAP:
            if rx.search(text):
                return RoutedTask(
                    tool="mcp_win_settings_open",
                    params={"page": page_key},
                    category="windows_settings",
                    control_layer="mcp",
                    raw=text,
                )

    # 7. Multi-step VS Code / Coding Project Workflows (Phase 4 & 12 — isolated project creation!)
    if ("vs code" in low or "vscode" in low or "visual studio code" in low) and any(
        k in low for k in ("create", "new folder", "python file", "calculator", "run", "test", "fix", "build")
    ):
        return RoutedTask(
            tool="mcp_coding_project_build",
            params={"goal": text, "open_in_vscode": True},
            category="autonomous_dev",
            control_layer="mcp",
            raw=text,
        )

    # 8. Adobe / Creative Software Launch & Operations (Phase 11 & 13)
    m_creative = re.search(
        r"\b(photoshop|premiere(?:\s+pro)?|after\s+effects|illustrator|indesign|lightroom|audition|acrobat|capcut|davinci\s+resolve|filmora|blender|obs(?:\s+studio)?|audacity)\b",
        low,
    )
    if m_creative and any(k in low for k in ("open", "launch", "start", "edit", "pannu", "thira")):
        return RoutedTask(
            tool="mcp_adobe_creative_control",
            params={"app": m_creative.group(1), "action": "open"},
            category="adobe_creative",
            control_layer="mcp",
            raw=text,
        )

    # 9. Tanglish Chrome Search ("Chrome-la OpenAI pathi search pannu")
    m_chrome_search = re.search(
        r"chrome(?:-?la|\s+la|\s+in)?\s+(.+?)\s+(?:pathi\s+|about\s+)?(?:search|தேடு)(?:\s+pannu)?$",
        text,
        re.I,
    )
    if m_chrome_search:
        q = re.sub(r"\b(?:pathi|about|nu|ன்னு)\b", "", m_chrome_search.group(1), flags=re.I).strip(" -,.?!")
        if q:
            return RoutedTask(
                tool="browser_control",
                params={"action": "search", "browser": "chrome", "query": q},
                category="chrome_search",
                control_layer="browser",
                raw=text,
            )

    # 10. Installed Application Catalogue Discovery
    if re.search(r"\b(?:list|show|discover)\s+(?:all\s+)?(?:installed\s+)?(?:apps|applications)\b", low):
        return RoutedTask(
            tool="mcp_win_list_installed_apps",
            params={"installed_only": "installed" in low, "limit": 50},
            category="app_catalogue",
            control_layer="mcp",
            raw=text,
        )

    return None
