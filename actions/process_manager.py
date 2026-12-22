"""
process_manager.py — Process and task manager action for Ultron AI.
Inspect, list, search, and terminate processes on the PC.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

import os
import platform
import subprocess
import psutil

_OS = platform.system()
_WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if _OS == "Windows" else {}


def list_top_processes(limit: int = 10, sort_by: str = "memory") -> str:
    """Return a formatted table of top running processes by CPU or Memory."""
    procs = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
        try:
            info = p.info
            if info and info.get("name"):
                procs.append(info)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    key = "cpu_percent" if sort_by.lower() == "cpu" else "memory_percent"
    top = sorted(procs, key=lambda x: x.get(key) or 0.0, reverse=True)[:limit]

    lines = [f"Top {len(top)} processes (sorted by {sort_by.upper()}):"]
    for p in top:
        pid = p.get("pid", 0)
        name = p.get("name", "unknown")
        cpu = p.get("cpu_percent") or 0.0
        mem = p.get("memory_percent") or 0.0
        lines.append(f"• {name} (PID: {pid}) — RAM: {mem:.1f}% | CPU: {cpu:.1f}%")
    return "\n".join(lines)


def find_processes(query: str) -> str:
    """Search for running processes matching a query name."""
    q = (query or "").lower().strip()
    if not q:
        return "No search query provided."

    matches = []
    for p in psutil.process_iter(["pid", "name", "memory_percent"]):
        try:
            name = (p.info.get("name") or "").lower()
            if q in name:
                matches.append(f"• {p.info.get('name')} (PID: {p.info.get('pid')}) — RAM: {p.info.get('memory_percent', 0):.1f}%")
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not matches:
        return f"No running processes matching '{query}' found."
    return f"Found {len(matches)} process(es) matching '{query}':\n" + "\n".join(matches[:15])


def kill_process(target: str | int, force: bool = False, discard_unsaved: bool = False) -> str:
    """Close an app gracefully via app_registry, or terminate a specific non-system PID/process."""
    target_str = str(target or "").strip()
    if not target_str:
        return "No process name or PID specified to terminate."

    # Guarded numeric PID termination (never kill critical Windows system processes or shell explorer)
    if target_str.isdigit():
        pid = int(target_str)
        try:
            p = psutil.Process(pid)
            name = p.name()
            if _OS == "Windows":
                from core.app_registry import _SYSTEM_PROCESSES
                if name.lower() in _SYSTEM_PROCESSES or name.lower() == "explorer.exe":
                    return f"Refusing to terminate protected Windows system process '{name}' (PID {pid})."
            p.terminate()
            p.wait(timeout=3)
            return f"Successfully terminated process {name} (PID {pid})."
        except psutil.TimeoutExpired:
            if force:
                p.kill()
                return f"Force killed process (PID {pid})."
            return f"Process PID {pid} did not exit after terminate request."
        except psutil.NoSuchProcess:
            return f"Process with PID {pid} was not found."
        except Exception as e:
            return f"Failed to terminate PID {pid}: {e}"

    # On Windows, route registered/known apps through graceful app_registry lifecycle engine
    if _OS == "Windows":
        try:
            from core.app_registry import resolve_app_spec, close_application, _SYSTEM_PROCESSES
            if target_str.lower() in _SYSTEM_PROCESSES:
                return f"Refusing to terminate protected Windows system process '{target_str}'."
            spec = resolve_app_spec(target_str)
            if spec is not None:
                return close_application(target_str, force=force, discard_unsaved=discard_unsaved)
        except Exception as e:
            print(f"[process_manager] app_registry close error: {e}")

    # Strict exact process-name fallback (never substring-kill unrelated apps!)
    q = target_str.lower()
    q_exe = q if (q.endswith(".exe") or _OS != "Windows") else q + ".exe"
    if _OS == "Windows":
        from core.app_registry import _SYSTEM_PROCESSES
        if q in _SYSTEM_PROCESSES or q_exe in _SYSTEM_PROCESSES or q_exe == "explorer.exe":
            return f"Refusing to terminate protected Windows system process '{target_str}'."

    matched = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name == q or name == q_exe:
                matched.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not matched:
        return f"No running application or exact process matching '{target_str}' was found."

    killed = []
    for p in matched:
        try:
            pid = p.pid
            pname = p.name()
            p.terminate()
            killed.append(f"{pname} (PID {pid})")
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    return f"Terminated {len(killed)} process(es): {', '.join(killed)}."


def focus_window_by_name(title_or_name: str) -> str:
    """Bring a window to the front by app name or window title (supports minimized/background apps)."""
    t = (title_or_name or "").strip()
    if not t:
        return "No window title specified."
    if _OS == "Windows":
        try:
            from core.app_registry import resolve_app_spec, window_action, enumerate_windows, _force_foreground
            spec = resolve_app_spec(t)
            if spec is not None:
                res = window_action(t, "focus")
                if "is not running" not in res:
                    return res
            tl = t.lower()
            wins = enumerate_windows(include_invisible=False)
            for w in wins:
                if tl in (w.title or "").lower() or tl in (w.process_name or "").lower():
                    _force_foreground(w.hwnd)
                    return f"Window '{w.title}' brought to foreground (PID {w.pid})."
            return f"Could not find an active window matching '{t}'."
        except Exception as e:
            return f"Focus failed: {e}"
    return f"Window focusing is not supported on {_OS}."


def process_manager_handler(parameters: dict, **kwargs) -> str:
    action = str(parameters.get("action", "list")).lower().strip()
    target = parameters.get("target") or parameters.get("name") or parameters.get("process") or ""
    limit = int(parameters.get("limit", 10))
    sort_by = str(parameters.get("sort_by", "memory")).lower().strip()
    force = bool(parameters.get("force", False))
    discard = bool(parameters.get("discard_unsaved", False))

    if action in ("list", "top", "show"):
        return list_top_processes(limit=limit, sort_by=sort_by)
    elif action in ("kill", "terminate", "stop", "close", "exit", "quit"):
        return kill_process(target, force=force, discard_unsaved=discard)
    elif action in ("find", "search", "check"):
        return find_processes(target)
    elif action in ("focus", "foreground", "switch_to"):
        return focus_window_by_name(target)
    elif action in ("minimize", "maximize", "restore", "refresh", "status"):
        if _OS == "Windows":
            from core.app_registry import window_action
            return window_action(target, action)
        return f"Action '{action}' is not supported on {_OS}."
    elif action in ("windows", "list_windows", "dialogs", "inspect"):
        if _OS == "Windows":
            from core.app_registry import format_window_snapshot
            return format_window_snapshot()
        return list_top_processes(limit=limit, sort_by=sort_by)
    else:
        return (
            f"Unknown action '{action}'. Supported: list, kill, close, find, focus, "
            "minimize, maximize, restore, refresh, status, windows, inspect."
        )


TOOL = {
    "name": "process_manager",
    "description": (
        "Inspects, lists, focuses, minimizes, maximizes, restores, refreshes, checks status, "
        "and safely closes running Windows applications and processes (foreground, minimized, or background). "
        "Never terminates protected Windows system processes or shell explorer.exe. "
        "Use for: close/exit/quit an app, minimize/restore/switch to an app, check if an app is running, "
        "inspect active windows and open dialogs, or list top CPU/RAM processes."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "list | close | kill | find | focus | minimize | maximize | restore | refresh | status | windows | inspect"
            },
            "target": {
                "type": "STRING",
                "description": "Application name (e.g. 'WhatsApp', 'Chrome', 'File Explorer', 'VS Code', 'Notepad'), exact process name, PID, or window title"
            },
            "limit": {
                "type": "INTEGER",
                "description": "Number of processes to list (default: 10)"
            },
            "sort_by": {
                "type": "STRING",
                "description": "'memory' (default) or 'cpu'"
            },
            "force": {
                "type": "BOOLEAN",
                "description": "Only true when user explicitly requests force-closing a hung app."
            }
        },
        "required": ["action"]
    },
    "handler": process_manager_handler
}
