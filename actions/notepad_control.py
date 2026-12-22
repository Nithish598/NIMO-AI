"""
actions/notepad_control.py — Complete Windows Notepad Document Management.
Auto-discovered by core/action_loader.py.

Supports:
  - open, new_document, write/type, select_all, copy, cut, paste, undo, redo
  - save, save_as, rename, close, status
  - Unicode typing (English, Tanglish, Tamil) via actions._whatsapp_driver.enter_unicode_text
  - Unsaved-change detection & safe prompt before closing (never silently discards!)
  - Overwrite protection on save / save_as / rename
"""
from __future__ import annotations

import platform
import time
from pathlib import Path

_WIN = platform.system() == "Windows"

if _WIN:
    import win32con
    import win32gui

# Track last opened/saved Notepad document path in this session
_ACTIVE_NOTEPAD_FILE: dict[str, str] = {"path": "", "dirty": ""}


def _get_notepad_window():
    if not _WIN:
        return None
    from core.app_registry import resolve_app_spec, find_app_windows
    spec = resolve_app_spec("notepad")
    wins = find_app_windows(spec, include_invisible=False)
    return wins[0] if wins else None


def _ensure_notepad(timeout_s: float = 6.0):
    win = _get_notepad_window()
    if win is not None:
        from core.app_registry import _force_foreground
        _force_foreground(win.hwnd)
        return win
    from core.app_registry import open_application
    open_application("notepad", focus_if_running=True, timeout_s=timeout_s)
    return _get_notepad_window()


def _has_unsaved_marker(title: str) -> bool:
    t = (title or "").strip()
    return t.startswith("*") or t.startswith("•") or t.startswith("●") or "* " in t or "• " in t


def _read_notepad_buffer_text(hwnd: int) -> str:
    """Read text from classic Edit or Windows 11 Notepad WinUI RichEditD2DPT via UIA/clipboard."""
    if not _WIN:
        return ""
    try:
        import pywinauto
        app = pywinauto.Application(backend="uia").connect(handle=hwnd)
        win = app.window(handle=hwnd)
        for ctrl in win.descendants(control_type="Document"):
            try:
                val = ctrl.iface_value.CurrentValue
                if val is not None:
                    return str(val)
            except Exception:
                pass
            try:
                txt = ctrl.window_text()
                if txt:
                    return str(txt)
            except Exception:
                pass
    except Exception:
        pass
    # Fallback: read active document via safe Ctrl+A + Ctrl+C (restoring clipboard)
    try:
        import pyperclip
        from core.app_registry import _force_foreground, _send_hotkey_vk
        prev = ""
        try:
            prev = pyperclip.paste()
        except Exception:
            pass
        _force_foreground(hwnd)
        _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
        time.sleep(0.08)
        _send_hotkey_vk([win32con.VK_CONTROL], ord("C"))
        time.sleep(0.15)
        text = pyperclip.paste() or ""
        try:
            pyperclip.copy(prev)
        except Exception:
            pass
        return text
    except Exception:
        return ""


def _edit_hotkey(hwnd: int, mods: list[int], vk: int) -> None:
    from core.app_registry import _force_foreground, _send_hotkey_vk
    _force_foreground(hwnd)
    time.sleep(0.08)
    _send_hotkey_vk(mods, vk)


def notepad_open() -> str:
    win = _ensure_notepad()
    if win is None:
        return "Failed to open or verify Notepad."
    return f"Opened Notepad (window: '{win.title}', PID {win.pid})."


def notepad_new_document() -> str:
    win = _ensure_notepad()
    if win is None:
        return "Failed to open Notepad."
    _edit_hotkey(win.hwnd, [win32con.VK_CONTROL], ord("N"))
    _ACTIVE_NOTEPAD_FILE["path"] = ""
    _ACTIVE_NOTEPAD_FILE["dirty"] = ""
    return "Opened a new document tab/window in Notepad."


def notepad_write(text: str) -> str:
    if text is None or text == "":
        return "No text provided to write in Notepad."
    win = _ensure_notepad()
    if win is None:
        return "Failed to open Notepad."
    from core.app_registry import _force_foreground
    _force_foreground(win.hwnd)
    time.sleep(0.15)
    try:
        from actions._whatsapp_driver import enter_unicode_text
        ok, method = enter_unicode_text(str(text))
        if not ok:
            return f"Failed to type text into Notepad ({method})."
        _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
        return f"Typed text into Notepad ({method}): {str(text)[:80]}"
    except Exception as e:
        return f"Could not type into Notepad: {e}"


def notepad_save(filename: str = "", location: str = "desktop", overwrite: bool = False,
                 content_override: str | None = None) -> str:
    from actions.file_controller import _resolve_path, _validate_windows_name, _is_safe_path
    win = _get_notepad_window()

    # Determine target file path
    if filename:
        ok, msg = _validate_windows_name(filename)
        if not ok:
            return f"Invalid filename: {msg}"
        fname = msg
        if "." not in fname:
            fname += ".txt"
        base = _resolve_path(location or "desktop")
        target = base / fname
    elif _ACTIVE_NOTEPAD_FILE.get("path"):
        target = Path(_ACTIVE_NOTEPAD_FILE["path"])
    else:
        if win is not None:
            _edit_hotkey(win.hwnd, [win32con.VK_CONTROL], ord("S"))
            return "Opened Notepad Save dialog (no filename specified)."
        return "No Notepad window or filename specified to save."

    if not _is_safe_path(target):
        return f"Access denied: {target}"
    if target.exists() and not overwrite and not (
        _ACTIVE_NOTEPAD_FILE.get("path") and Path(_ACTIVE_NOTEPAD_FILE["path"]).resolve() == target.resolve()
    ):
        return (
            f"CONFLICT: '{target.name}' already exists at {target}. "
            f"Ask the user whether to overwrite it, choose another name, or cancel."
        )

    text_to_save = content_override if content_override is not None else (
        _read_notepad_buffer_text(win.hwnd) if win is not None else ""
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text_to_save, encoding="utf-8")
        if not (target.exists() and target.is_file()):
            return f"Save verification failed for {target}."
        _ACTIVE_NOTEPAD_FILE["path"] = str(target.resolve())
        _ACTIVE_NOTEPAD_FILE["dirty"] = ""
        return f"Saved and verified: {target} ({len(text_to_save)} chars)."
    except Exception as e:
        return f"Failed to save document: {e}"


def notepad_rename(new_name: str) -> str:
    cur = _ACTIVE_NOTEPAD_FILE.get("path", "")
    if not cur:
        return "No active saved Notepad file path is recorded to rename."
    from actions.file_controller import rename_file
    p = Path(cur)
    if "." not in new_name and p.suffix:
        new_name = new_name + p.suffix
    res = rename_file(str(p.parent), name=p.name, new_name=new_name)
    if "verified" in res:
        _ACTIVE_NOTEPAD_FILE["path"] = str((p.parent / new_name).resolve())
    return res


def notepad_close(discard_unsaved: bool = False) -> str:
    win = _get_notepad_window()
    if win is None:
        return "Notepad is already closed."
    if not discard_unsaved and (_has_unsaved_marker(win.title) or _ACTIVE_NOTEPAD_FILE.get("dirty") == "yes"):
        return (
            f"UNSAVED_CHANGES: Notepad ('{win.title}') has unsaved changes. "
            f"Ask the user whether to Save, Discard, or Cancel before closing."
        )
    from core.app_registry import close_application
    res = close_application("notepad", force=False, discard_unsaved=discard_unsaved)
    if "Closed" in res or "already closed" in res:
        _ACTIVE_NOTEPAD_FILE["dirty"] = ""
    return res


def notepad_status() -> str:
    win = _get_notepad_window()
    if win is None:
        return "Notepad is not running."
    dirty = _has_unsaved_marker(win.title) or _ACTIVE_NOTEPAD_FILE.get("dirty") == "yes"
    return (
        f"Notepad is running (PID {win.pid}, title='{win.title}', "
        f"unsaved={'yes' if dirty else 'no'}, "
        f"tracked_file='{_ACTIVE_NOTEPAD_FILE.get('path') or 'none'}')."
    )


def notepad_control(parameters: dict = None, player=None, **kwargs) -> str:
    params = parameters or {}
    action = str(params.get("action", "open")).lower().strip()
    if player:
        player.write_log(f"[notepad] {action}")

    if not _WIN:
        return "Notepad document management is supported on Windows only."

    if action == "open":
        return notepad_open()
    if action in ("new", "new_document"):
        return notepad_new_document()
    if action in ("write", "type"):
        return notepad_write(params.get("text", "") or params.get("content", ""))
    if action in ("save", "save_as"):
        return notepad_save(
            filename=params.get("filename", "") or params.get("name", ""),
            location=params.get("location", "") or params.get("path", "") or "desktop",
            overwrite=bool(params.get("overwrite", False)),
            content_override=params.get("content") if params.get("use_content") else None,
        )
    if action == "rename":
        return notepad_rename(params.get("new_name", "") or params.get("name", ""))
    if action == "close":
        return notepad_close(discard_unsaved=bool(params.get("discard_unsaved", False)))
    if action == "status":
        return notepad_status()

    win = _ensure_notepad()
    if win is None:
        return "Notepad is not running."

    hotkeys = {
        "select_all": ([win32con.VK_CONTROL], ord("A")),
        "copy":       ([win32con.VK_CONTROL], ord("C")),
        "cut":        ([win32con.VK_CONTROL], ord("X")),
        "paste":      ([win32con.VK_CONTROL], ord("V")),
        "undo":       ([win32con.VK_CONTROL], ord("Z")),
        "redo":       ([win32con.VK_CONTROL], ord("Y")),
    }
    if action in hotkeys:
        mods, vk = hotkeys[action]
        _edit_hotkey(win.hwnd, mods, vk)
        return f"Executed '{action}' in Notepad."

    return f"Unknown Notepad action: '{action}'."


TOOL = {
    "name": "notepad_control",
    "description": (
        "Complete Windows Notepad document manager: open, new_document, write/type (supports English, Tanglish, Tamil), "
        "select_all, copy, cut, paste, undo, redo, save, save_as (to Desktop/Documents/Downloads), rename, close, status. "
        "Protects unsaved changes and prevents silent file overwrites."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "open | new_document | write | select_all | copy | cut | paste | undo | redo | save | save_as | rename | close | status"
            },
            "text": {
                "type": "STRING",
                "description": "Text to type into Notepad for 'write' action"
            },
            "filename": {
                "type": "STRING",
                "description": "File name for save/save_as (e.g. 'Nithish.txt')"
            },
            "location": {
                "type": "STRING",
                "description": "Folder shortcut or path for save/save_as: desktop | downloads | documents (default: desktop)"
            },
            "new_name": {
                "type": "STRING",
                "description": "New filename for rename"
            },
            "discard_unsaved": {
                "type": "BOOLEAN",
                "description": "Only true when user explicitly chooses to discard unsaved changes."
            },
            "overwrite": {
                "type": "BOOLEAN",
                "description": "Only true when user explicitly approves overwriting an existing file."
            }
        },
        "required": ["action"]
    },
    "handler": notepad_control,
}
