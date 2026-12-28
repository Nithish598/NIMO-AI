"""
actions/opensky_integration.py — Autonomous Windows Computer-Use Tool (OpenSky + Freefall).

Replaces the legacy placeholder stub with ULTRON's real unified desktop control tool:
  - OpenSky out-of-process UI Automation inspection & InvokePattern control pressing
  - Freefall 3-stage ChangeGate observation & tagged Win32 SendInput actuation
  - Windows File Explorer, Drives, Recycle Bin, Settings, Window Focus & App Launch
  - Protected by core/safety_gate.py (hard-deny, HUD confirm, acting lock, Esc×2 stop)
"""
from __future__ import annotations

import json
import time
from typing import Any

from core.autonomous_computer_use import get_computer_use_engine, list_visible_windows


def autonomous_computer_use(parameters: dict, player=None, speak=None, response=None, session_memory=None) -> str:
    """Unified Windows computer-use action handler."""
    t0 = time.perf_counter()
    params = parameters or {}
    action = str(params.get("action") or "observe").strip().lower()
    engine = get_computer_use_engine()

    if action == "emergency_stop":
        reason = str(params.get("reason") or "Stopped by user/assistant command")
        engine.estop.trigger_stop(reason)
        return f"Emergency stop activated ({reason}). All autonomous desktop actions halted."

    if action == "resume":
        engine.estop.clear_stop()
        return "Autonomous desktop controller resumed and ready."

    if action == "observe":
        from core.screen_intelligence_agent import get_screen_intelligence_agent
        include_controls = bool(params.get("include_controls", True))
        obs = engine.observe(include_controls=include_controls, named_walk=bool(params.get("named_walk", False)))
        sa = get_screen_intelligence_agent()
        sw, sh = (obs.screen_size[0], obs.screen_size[1]) if len(obs.screen_size) >= 2 else (1920, 1080)
        summary = {
            "ok": True,
            "epoch": obs.epoch,
            "foreground_window": obs.foreground.get("title", ""),
            "process": obs.foreground.get("process", ""),
            "elevated_uipi_warning": bool(obs.foreground.get("elevated")),
            "screen_size": list(obs.screen_size),
            "screen_changed": obs.changed,
            "change_score": obs.change_score,
            "changed_rect": obs.changed_rect,
            "controls_source": obs.controls_source,
            "controls_count": len(obs.controls),
            "observer": sa.get_observer_status(),
            "top_controls": [
                {
                    "name": c.get("name"),
                    "role": c.get("role"),
                    "x": int(c.get("x", 0) + c.get("width", 0) / 2),
                    "y": int(c.get("y", 0) + c.get("height", 0) / 2),
                    "region": sa.tag_control_region(int(c.get("x", 0) + c.get("width", 0) / 2), int(c.get("y", 0) + c.get("height", 0) / 2), (0, 0), (sw, sh)),
                }
                for c in obs.controls[:30]
            ],
            "capture_ms": obs.capture_ms,
            "uia_ms": obs.uia_ms,
        }
        return json.dumps(summary, ensure_ascii=False)

    if action == "list_controls":
        from core.screen_intelligence_agent import get_screen_intelligence_agent
        sa = get_screen_intelligence_agent()
        obs = engine.observe(include_controls=True, named_walk=True, allow_fallback_uia=True)
        sw, sh = (obs.screen_size[0], obs.screen_size[1]) if len(obs.screen_size) >= 2 else (1920, 1080)
        region_filter = str(params.get("region") or "").strip()
        _rname, _rbox = sa.parse_directional_region(region_filter, (0, 0), (sw, sh)) if region_filter else ("", None)
        ctrls = []
        for c in obs.controls:
            cx = int(c.get("x", 0) + c.get("width", 0) / 2)
            cy = int(c.get("y", 0) + c.get("height", 0) / 2)
            if _rbox is not None and not (_rbox[0] <= cx <= _rbox[2] and _rbox[1] <= cy <= _rbox[3]):
                continue
            item = {
                "name": c.get("name"),
                "role": c.get("role"),
                "x": cx,
                "y": cy,
                "region": sa.tag_control_region(cx, cy, (0, 0), (sw, sh)),
            }
            if "state" in c and c["state"] is not None:
                item["state"] = c["state"]
            ctrls.append(item)
            if len(ctrls) >= 95:
                break
        return json.dumps({
            "ok": True,
            "window": obs.foreground.get("title", ""),
            "source": obs.controls_source,
            "region_filter": _rname or "all",
            "total_count": len(obs.controls),
            "count": len(ctrls),
            "controls": ctrls,
            "uia_ms": obs.uia_ms,
        }, ensure_ascii=False)

    if action in ("invoke_control", "click_target", "click_visible"):
        from core.input_control_agent import get_input_control_agent
        name = str(params.get("target") or params.get("name") or "").strip()
        role = str(params.get("role") or "").strip()
        region = str(params.get("region") or "").strip()
        if not name:
            return "Please provide the control 'target' name or visual/directional description to click."
        res = get_input_control_agent().find_and_interact_anywhere(name, control_type=role, region=region, verify_change=True)
        return json.dumps(res.to_dict(), ensure_ascii=False)

    if action == "select_combobox":
        name = str(params.get("target") or params.get("name") or "").strip()
        option = str(params.get("text") or params.get("option") or "").strip()
        res = engine.select_combobox_option(name=name, option_text=option)
        return json.dumps(res, ensure_ascii=False)

    if action == "set_slider":
        name = str(params.get("target") or params.get("name") or "").strip()
        val = float(params.get("amount") if params.get("amount") is not None else params.get("text", 0))
        res = engine.set_slider_value(name=name, value=val)
        return json.dumps(res, ensure_ascii=False)

    if action == "read_screen_ocr":
        res = engine.read_screen_ocr()
        return json.dumps({k: v for k, v in res.items() if k != "lines"}, ensure_ascii=False)[:6000]

    if action in ("move", "move_cursor", "hover"):
        from core.input_control_agent import get_input_control_agent
        inp = get_input_control_agent()
        target = str(params.get("target") or params.get("name") or "").strip()
        x = float(params["x"]) if params.get("x") is not None else None
        y = float(params["y"]) if params.get("y") is not None else None
        res = inp.move_to_named_or_xy(target, x=x, y=y)
        return json.dumps(res.to_dict(), ensure_ascii=False)

    if action in ("minimize_window", "maximize_window", "restore_window", "close_window"):
        op = action.replace("_window", "")
        res = engine.manage_window(str(params.get("target") or ""), operation=op)
        return json.dumps(res, ensure_ascii=False)

    if action in ("click", "double_click", "right_click", "middle_click"):
        from core.input_control_agent import get_input_control_agent
        inp = get_input_control_agent()
        x = params.get("x")
        y = params.get("y")
        target = str(params.get("target") or params.get("name") or "").strip()
        region = str(params.get("region") or "").strip()
        btn = "right" if action == "right_click" else ("middle" if action == "middle_click" else str(params.get("button") or "left"))
        clicks = 2 if action == "double_click" else int(params.get("clicks") or 1)
        if (x is None or y is None) and target:
            res = inp.find_and_interact_anywhere(target, button=btn, clicks=clicks, control_type=str(params.get("role") or ""), region=region, verify_change=True)
            return json.dumps(res.to_dict(), ensure_ascii=False)
        if x is None or y is None:
            return "Provide either (x, y) coordinates or a UI control 'target' name."
        inp.smooth_move(float(x), float(y), duration_s=0.065, steps=6)
        res = inp._raw_click(float(x), float(y), button=btn, clicks=clicks, description=target)
        return json.dumps(res.to_dict(), ensure_ascii=False)

    if action == "drag":
        try:
            res = engine.drag_from_to(
                float(params["x1"]), float(params["y1"]),
                float(params["x2"]), float(params["y2"]),
                button=str(params.get("button") or "left"),
            )
            return res.get("message", "Done.")
        except KeyError:
            return "drag requires x1, y1, x2, y2 coordinates."

    if action in ("scroll", "scroll_until", "scroll_to"):
        from core.input_control_agent import get_input_control_agent
        inp = get_input_control_agent()
        direction = str(params.get("direction") or "down").strip().lower()
        amount = int(params.get("amount") or 5)
        x = float(params["x"]) if params.get("x") is not None else None
        y = float(params["y"]) if params.get("y") is not None else None
        until_target = str(params.get("target") or "").strip()
        container = str(params.get("container") or params.get("region") or "").strip()
        if until_target:
            res = inp.scroll_until_visible(
                until_target,
                direction=direction,
                container=container,
                click_when_found=bool(params.get("click", False)),
            )
        else:
            res = inp.scroll_smart(direction=direction, amount=amount, container=container, x=x, y=y)
        return res.message or "Done."

    if action == "zoom":
        mode = str(params.get("mode") or params.get("direction") or "in")
        steps = int(params.get("steps") or params.get("amount") or 2)
        x = float(params["x"]) if params.get("x") is not None else None
        y = float(params["y"]) if params.get("y") is not None else None
        res = engine.zoom_screen(mode=mode, steps=steps, x=x, y=y)
        return res.get("message", "Done.")

    if action == "type_text":
        text = str(params.get("text") or "")
        if not text:
            return "Provide 'text' to type."
        res = engine.type_text_safe(
            text,
            press_enter=bool(params.get("press_enter", False)),
            prefer_clipboard=bool(params.get("prefer_clipboard", False)),
        )
        return res.get("message", "Done.")

    if action == "hotkey":
        raw_keys = params.get("keys") or params.get("combo") or ""
        if isinstance(raw_keys, str):
            keys = [k.strip() for k in raw_keys.replace("+", " ").split() if k.strip()]
        elif isinstance(raw_keys, list):
            keys = [str(k).strip() for k in raw_keys if str(k).strip()]
        else:
            keys = []
        if not keys:
            return "Provide 'keys' (e.g. 'ctrl+l' or ['ctrl', 'c'])."
        res = engine.press_hotkey_safe(keys)
        return res.get("message", "Done.")

    if action == "list_windows":
        wins = list_visible_windows(limit=30)
        return json.dumps({"count": len(wins), "windows": wins}, ensure_ascii=False)

    if action == "focus_window":
        target = str(params.get("target") or params.get("window") or "").strip()
        res = engine.focus_window(target)
        return res.get("message", "Done.")

    if action == "open_app":
        target = str(params.get("target") or params.get("app") or "").strip()
        res = engine.open_app_unified(target)
        return res.get("message", "Done.")

    if action == "open_explorer":
        target = str(params.get("target") or params.get("path") or "").strip()
        res = engine.open_explorer(target)
        return res.get("message", "Done.")

    if action == "list_drives":
        drives = engine.list_drives()
        return json.dumps({"drives": drives}, ensure_ascii=False)

    if action == "open_recycle_bin":
        res = engine.open_explorer("recycle bin")
        return res.get("message", "Done.")

    if action == "open_settings":
        page = str(params.get("target") or params.get("page") or "").strip()
        res = engine.open_windows_settings(page)
        return res.get("message", "Done.")

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return f"Unknown autonomous_computer_use action '{action}' ({elapsed_ms:.1f}ms)."


TOOL = {
    "name": "autonomous_computer_use",
    "description": (
        "Unified Windows 11 desktop control engine (OpenSky UIA + Freefall ChangeGate + Win32 SendInput + SafetyGate). "
        "Observe the active screen and UI controls, invoke buttons by exact accessible name without moving the mouse, "
        "click/double_click/right_click/drag/scroll, type text safely, press hotkeys, list/focus windows, "
        "open apps, browse File Explorer/drives/Recycle Bin/Windows Settings, or trigger emergency_stop."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "One of: observe, list_controls, invoke_control, select_combobox, set_slider, read_screen_ocr, "
                    "move, move_cursor, click, double_click, right_click, middle_click, hover, drag, scroll, type_text, hotkey, list_windows, "
                    "focus_window, minimize_window, maximize_window, restore_window, close_window, open_app, "
                    "open_explorer, list_drives, open_recycle_bin, open_settings, emergency_stop, resume"
                ),
            },
            "target": {"type": "STRING", "description": "Control name, visual/directional description (e.g. 'top-right button', 'Spider-Man thumbnail on the right', 'first website result'), window title, app name, folder path, drive, or Settings page."},
            "region": {"type": "STRING", "description": "Optional screen region filter: top-left, top-center, top-right, middle-left, center, middle-right, bottom-left, bottom-center, bottom-right, left-side, right-side, upper-section, lower-section."},
            "role": {"type": "STRING", "description": "Optional UIA role filter (button, link, tab, checkbox, menuitem, listitem)."},
            "text": {"type": "STRING", "description": "Text to type for type_text."},
            "keys": {"type": "STRING", "description": "Shortcut combo for hotkey, e.g. 'ctrl+l', 'ctrl+tab', 'alt+left'."},
            "direction": {"type": "STRING", "description": "Scroll direction: down, up, left, right."},
            "amount": {"type": "INTEGER", "description": "Scroll wheel ticks (default 5)."},
            "x": {"type": "NUMBER", "description": "Screen X coordinate in pixels."},
            "y": {"type": "NUMBER", "description": "Screen Y coordinate in pixels."},
            "x1": {"type": "NUMBER", "description": "Drag start X."},
            "y1": {"type": "NUMBER", "description": "Drag start Y."},
            "x2": {"type": "NUMBER", "description": "Drag end X."},
            "y2": {"type": "NUMBER", "description": "Drag end Y."},
            "press_enter": {"type": "BOOLEAN", "description": "Press Enter after typing."},
        },
        "required": ["action"],
    },
    "handler": autonomous_computer_use,
}
