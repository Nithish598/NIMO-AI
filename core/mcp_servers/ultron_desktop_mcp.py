# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/mcp_servers/ultron_desktop_mcp.py — Windows 11 Live Desktop MCP Server.

Provides a Freefall-aligned MCP JSON-RPC 2.0 server over stdio backed by
ULTRON's UnifiedComputerUseEngine (OpenSky out-of-process UIA helper + Freefall
3-stage ChangeGate + OUR_TAG Win32 SendInput + 4-layer Windows SafetyGate).

Unlike Freefall's standalone Windows MCP (which is hard-locked to dry-run without
its macOS/Swift bridge), this MCP server works live on Windows 11 with full
safety gating and emergency-stop support.

Launch directly as an MCP server:
    python core/mcp_servers/ultron_desktop_mcp.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

_ULTRON_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ULTRON_ROOT) not in sys.path:
    sys.path.insert(0, str(_ULTRON_ROOT))

# Ensure Per-Monitor V2 DPI awareness so Win32 rects, UIA bounds, OCR, and physical cursor coordinates match 1:1!
try:
    import ctypes as _ctypes
    _ctypes.windll.user32.SetProcessDpiAwarenessContext(_ctypes.c_void_p(-4))
except Exception:
    try:
        import ctypes as _ctypes
        _ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

from core.action_verification_engine import get_action_verification_engine
from core.autonomous_computer_use import get_computer_use_engine, list_visible_windows
from core.input_control_agent import get_input_control_agent
from core.screen_intelligence_agent import get_screen_intelligence_agent

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "ultron-desktop-mcp", "version": "1.0.0"}


def tool_desktop_observe(args: dict[str, Any]) -> dict[str, Any]:
    engine = get_computer_use_engine()
    screen = get_screen_intelligence_agent()
    snap = screen.capture(
        mode=str(args.get("mode") or "fullscreen"),
        include_uia=bool(args.get("include_controls", True)),
        include_ocr=bool(args.get("include_ocr", False)),
        include_cv=True,
    )
    obs = engine.observe(
        include_controls=False,
        named_walk=False,
        include_jpeg=bool(args.get("include_jpeg", False)),
    )
    out: dict[str, Any] = {
        "ok": snap.capture_ok,
        "snapshot_id": snap.snapshot_id,
        "captured_at": snap.captured_at,
        "epoch": obs.epoch,
        "foreground": obs.foreground,
        "active_window": snap.active_window.to_dict() if snap.active_window else None,
        "screen_size": list(snap.resolution),
        "dpi": snap.dpi,
        "scale_percent": snap.scale_percent,
        "changed": obs.changed,
        "change_score": obs.change_score,
        "changed_rect": obs.changed_rect,
        "controls_source": "screen_intelligence_uia" if snap.uia_accessible else "ocr_cv",
        "controls_count": len(snap.controls),
        "controls_sample": [c.to_dict() for c in snap.controls[:20]],
        "dialogs_detected": snap.dialogs_detected,
        "loading_indicators": snap.loading_indicators,
        "observer": screen.get_observer_status(),
        "capture_ms": snap.timings_ms.get("capture_ms", obs.capture_ms),
        "uia_ms": snap.timings_ms.get("uia_ms", obs.uia_ms),
        "dom_ms": snap.timings_ms.get("dom_ms", 0.0),
    }
    if obs.jpeg_b64:
        out["jpeg_b64_len"] = len(obs.jpeg_b64)
    return out


def tool_desktop_list_controls(args: dict[str, Any]) -> dict[str, Any]:
    screen = get_screen_intelligence_agent()
    snap = screen.capture(mode="active_window", include_uia=True, include_ocr=False, include_cv=True)
    if not snap.capture_ok:
        snap = screen.capture(mode="fullscreen", include_uia=True, include_ocr=False, include_cv=True)
    region_filter = str(args.get("region") or "").strip()
    _rname, _rbox = screen.parse_directional_region(region_filter, snap.origin, snap.resolution) if region_filter else ("", None)
    ctrls = []
    for c in snap.controls:
        cx, cy = c.bounding_rect["cx"], c.bounding_rect["cy"]
        if _rbox is not None and not (_rbox[0] <= cx <= _rbox[2] and _rbox[1] <= cy <= _rbox[3]):
            continue
        d = c.to_dict()
        d["region"] = screen.tag_control_region(cx, cy, snap.origin, snap.resolution)
        ctrls.append(d)
        if len(ctrls) >= 95:
            break
    return {
        "ok": snap.capture_ok,
        "snapshot_id": snap.snapshot_id,
        "captured_at": snap.captured_at,
        "window": snap.active_window.title if snap.active_window else "",
        "process": snap.active_window.process_name if snap.active_window else "",
        "uia_accessible": snap.uia_accessible,
        "uia_note": snap.uia_note,
        "source": "screen_intelligence_agent",
        "region_filter": _rname or "all",
        "total_count": len(snap.controls),
        "count": len(ctrls),
        "uia_ms": snap.timings_ms.get("uia_ms", 0.0),
        "controls": ctrls,
    }


def tool_desktop_invoke_control(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or args.get("target") or "").strip()
    role = str(args.get("role") or "").strip()
    region = str(args.get("region") or "").strip()
    button = str(args.get("button") or "left").strip().lower()
    clicks = int(args.get("clicks") or 1)
    move_only = bool(args.get("move_only", False))
    x = args.get("x")
    y = args.get("y")
    inp = get_input_control_agent()
    verifier = get_action_verification_engine()
    if x is not None and y is not None:
        if move_only:
            res = inp.move_to_named_or_xy(x=float(x), y=float(y))
        else:
            inp.smooth_move(float(x), float(y), duration_s=0.065, steps=6)
            res = inp._raw_click(float(x), float(y), button=button, clicks=clicks, description=name or f"({x},{y})")
        out = res.to_dict()
        out["verified"] = res.ok
        out["verification_status"] = "COMPLETED_AND_VERIFIED" if res.ok else "FAILED"
        return out
    if not name:
        return {"ok": False, "error": "Provide control 'name' (or x, y coordinates)."}
    res = inp.find_and_interact_anywhere(name, button=button, clicks=clicks, move_only=move_only, control_type=role, region=region, verify_change=not move_only)
    if move_only:
        out = res.to_dict()
        out["verified"] = res.ok
        out["verification_status"] = "COMPLETED_AND_VERIFIED" if res.ok else "FAILED"
        return out
    rec = verifier.verify_click(
        intended_target=name,
        input_result=res,
        before_snapshot=res.before_snapshot,
        after_snapshot=res.after_snapshot,
    )
    out = res.to_dict()
    out["verification_status"] = rec.final_status.value
    out["action_id"] = rec.action_id
    out["verified"] = rec.ok
    return out


def tool_desktop_set_control(args: dict[str, Any]) -> dict[str, Any]:
    """Set a Windows UIA ComboBox option or Slider numeric value with verified readback."""
    engine = get_computer_use_engine()
    kind = str(args.get("kind") or "combobox").strip().lower()
    name = str(args.get("name") or "").strip()
    value = args.get("value")
    if kind == "slider":
        if value is None:
            return {"ok": False, "error": "Provide numeric 'value' for slider."}
        return engine.set_slider_value(name=name, value=float(value))
    return engine.select_combobox_option(name=name, option_text=str(value or ""))


def tool_desktop_read_ocr(args: dict[str, Any]) -> dict[str, Any]:
    """Strictly read-only screen reading via ScreenIntelligenceAgent (fresh screenshot + OCR + UIA)."""
    screen = get_screen_intelligence_agent()
    return screen.read_screen(mode=str(args.get("mode") or "fullscreen"))


def tool_desktop_manage_window(args: dict[str, Any]) -> dict[str, Any]:
    engine = get_computer_use_engine()
    return engine.manage_window(
        str(args.get("target") or ""),
        operation=str(args.get("operation") or "focus"),
        x=args.get("x"),
        y=args.get("y"),
        width=args.get("width"),
        height=args.get("height"),
    )


def tool_desktop_act(args: dict[str, Any]) -> dict[str, Any]:
    """Execute a validated batch (up to 12 steps, matching Freefall's act cap) through SafetyGate."""
    steps = args.get("steps") or []
    if not isinstance(steps, list) or not steps:
        return {"ok": False, "error": "Provide a non-empty 'steps' list."}
    if len(steps) > 12:
        return {"ok": False, "error": "At most 12 steps per desktop_act call (safety cap)."}

    engine = get_computer_use_engine()
    inp = get_input_control_agent()
    results = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            return {"ok": False, "error": f"Step {idx} must be an object.", "results": results}
        op = str(step.get("op") or "").strip().lower()
        if op == "click":
            r = inp._raw_click(float(step["x"]), float(step["y"]), button=str(step.get("button") or "left"), clicks=int(step.get("clicks") or 1))
            res = r.to_dict()
        elif op == "hover":
            r = inp.hover(float(step["x"]), float(step["y"]))
            res = r.to_dict()
        elif op == "invoke":
            r = inp.find_and_interact_anywhere(str(step.get("name") or ""), control_type=str(step.get("role") or ""), verify_change=True)
            res = r.to_dict()
        elif op == "select_combobox":
            res = engine.select_combobox_option(str(step.get("name") or ""), str(step.get("text") or ""))
        elif op == "set_slider":
            res = engine.set_slider_value(str(step.get("name") or ""), float(step.get("amount") if step.get("amount") is not None else step.get("text", 0)))
        elif op == "type":
            r = inp.type_text(str(step.get("text") or ""), press_enter=bool(step.get("press_enter", False)))
            res = r.to_dict()
        elif op == "hotkey":
            raw = step.get("keys") or []
            keys = raw if isinstance(raw, list) else [k.strip() for k in str(raw).replace("+", " ").split() if k.strip()]
            r = inp.hotkey(keys)
            res = r.to_dict()
        elif op == "scroll":
            d = str(step.get("direction") or "down").lower()
            amt = int(step.get("amount") or 5)
            r = inp.scroll_horizontal(-amt if d == "left" else amt) if d in ("left", "right") else inp.scroll_vertical(amt if d == "up" else -amt)
            res = r.to_dict()
        elif op == "open_app":
            res = engine.open_app_unified(str(step.get("target") or ""))
        elif op == "open_explorer":
            res = engine.open_explorer(str(step.get("target") or ""))
        elif op == "open_settings":
            res = engine.open_windows_settings(str(step.get("page") or ""))
        elif op == "focus":
            res = engine.focus_window(str(step.get("target") or ""))
        else:
            res = {"ok": False, "message": f"Unsupported step op: {op}"}
        results.append({"step": idx, "op": op, **res})
        if not res.get("ok"):
            return {"ok": False, "stopped_at": idx, "results": results}
    return {"ok": True, "completed": len(results), "results": results}


def tool_desktop_windows(args: dict[str, Any]) -> dict[str, Any]:
    limit = max(1, min(60, int(args.get("limit") or 30)))
    wins = list_visible_windows(limit=limit)
    return {"ok": True, "count": len(wins), "windows": wins}


def tool_desktop_drives(args: dict[str, Any]) -> dict[str, Any]:
    engine = get_computer_use_engine()
    return {"ok": True, "drives": engine.list_drives()}


def tool_desktop_stop(args: dict[str, Any]) -> dict[str, Any]:
    engine = get_computer_use_engine()
    inp = get_input_control_agent()
    reason = str(args.get("reason") or "Stopped via desktop MCP")
    engine.estop.trigger_stop(reason)
    rel = inp.release_all_inputs()
    return {"ok": True, "stopped": True, "reason": reason, "inputs_released": rel.get("all_clear", True)}


TOOLS: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "desktop_observe": (
        "Observe Windows desktop: active foreground window, ChangeGate diff, screen size, and OpenSky UIA controls.",
        {
            "type": "object",
            "properties": {
                "include_controls": {"type": "boolean"},
                "named_walk": {"type": "boolean"},
                "include_jpeg": {"type": "boolean"},
            },
        },
        tool_desktop_observe,
    ),
    "desktop_list_controls": (
        "List accessible visible UI controls in the active Windows window via OpenSky out-of-process UIA.",
        {"type": "object", "properties": {}},
        tool_desktop_list_controls,
    ),
    "desktop_invoke_control": (
        "Move cursor to or click/double-click/right-click any UI control, text, taskbar button, or named desktop corner/region across the entire Windows desktop with real cursor movement and verification.",
        {"type": "object", "properties": {"name": {"type": "string"}, "target": {"type": "string"}, "role": {"type": "string"}, "button": {"type": "string"}, "clicks": {"type": "integer"}, "move_only": {"type": "boolean"}, "x": {"type": "number"}, "y": {"type": "number"}}},
        tool_desktop_invoke_control,
    ),
    "desktop_set_control": (
        "Set a Windows UIA ComboBox dropdown option (kind='combobox') or Slider value (kind='slider') and verify the updated value.",
        {"type": "object", "properties": {"kind": {"type": "string", "enum": ["combobox", "slider"]}, "name": {"type": "string"}, "value": {"type": "string"}}, "required": ["kind", "name", "value"]},
        tool_desktop_set_control,
    ),
    "desktop_read_ocr": (
        "Capture a fresh screenshot and extract visible text + screen coordinates via Windows native WinRT OCR.",
        {"type": "object", "properties": {}},
        tool_desktop_read_ocr,
    ),
    "desktop_manage_window": (
        "Manage a Windows desktop window (focus, minimize, maximize, restore, close, resize, move) with state verification.",
        {"type": "object", "properties": {"target": {"type": "string"}, "operation": {"type": "string", "enum": ["focus", "minimize", "maximize", "restore", "close", "resize", "move"]}, "x": {"type": "integer"}, "y": {"type": "integer"}, "width": {"type": "integer"}, "height": {"type": "integer"}}, "required": ["operation"]},
        tool_desktop_manage_window,
    ),
    "desktop_act": (
        "Run up to 12 validated desktop actions in sequence through SafetyGate (click, invoke, type, hotkey, scroll, open_app, open_explorer, open_settings, focus).",
        {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {"type": "string", "description": "click | invoke | type | hotkey | scroll | open_app | open_explorer | open_settings | focus"},
                            "target": {"type": "string"},
                            "name": {"type": "string"},
                            "text": {"type": "string"},
                            "keys": {"type": "string"},
                            "direction": {"type": "string"},
                            "amount": {"type": "integer"},
                            "x": {"type": "number"},
                            "y": {"type": "number"},
                        },
                        "required": ["op"],
                    },
                }
            },
            "required": ["steps"],
        },
        tool_desktop_act,
    ),
    "desktop_windows": (
        "List visible non-cloaked top-level Windows 11 desktop windows.",
        {"type": "object", "properties": {"limit": {"type": "integer"}}},
        tool_desktop_windows,
    ),
    "desktop_drives": (
        "List mounted Windows drives with total and free disk capacity.",
        {"type": "object", "properties": {}},
        tool_desktop_drives,
    ),
    "desktop_stop": (
        "Immediately cancel autonomous desktop actions and invalidate the active observation epoch.",
        {"type": "object", "properties": {"reason": {"type": "string"}}},
        tool_desktop_stop,
    ),
}


def _send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_message(msg: dict[str, Any]) -> None:
    req_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return
    if method == "initialize":
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        })
        return
    if method == "ping":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return
    if method == "tools/list":
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {"name": name, "description": desc, "inputSchema": schema}
                    for name, (desc, schema, _fn) in TOOLS.items()
                ]
            },
        })
        return
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if name not in TOOLS:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}})
            return
        try:
            res = TOOLS[name][2](arguments)
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "isError": not bool(res.get("ok", True)),
                },
            })
        except Exception as exc:
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}],
                    "isError": True,
                },
            })
        return
    if req_id is not None:
        _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


def main() -> int:
    for line in sys.stdin:
        s = line.strip()
        if not s:
            continue
        try:
            msg = json.loads(s)
            if isinstance(msg, dict):
                handle_message(msg)
        except json.JSONDecodeError as exc:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
