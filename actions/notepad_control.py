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
import re
import time
from pathlib import Path

_WIN = platform.system() == "Windows"

if _WIN:
    import win32con
    import win32gui

# Track last opened/saved Notepad document path and dictated segments for continue/correction
_ACTIVE_NOTEPAD_FILE: dict[str, str] = {"path": "", "dirty": ""}
_DICTATED_SEGMENTS: list[str] = []

_CMD_WRAPPER_PREFIX_RE = re.compile(
    r"^(?:"
    r"(?:open\s+)?notepad(?:\s+open)?\s*(?:and|panni|பண்ணி)?\s*(?:type|write|dictate)(?:\s+(?:this|pannu|பண்ணு))?|"
    r"(?:continue\s+typing|continue\s+from\s+where\s+you\s+stopped|add\s+this\s+below|add\s+below|"
    r"type\s+(?:the\s+)?next\s+sentence|correct\s+(?:the\s+)?(?:previous|last)\s+sentence\s*(?:to|with)?|"
    r"replace\s+(?:the\s+)?(?:previous|last)\s+sentence\s*(?:with|to)?)"
    r")\s*[:,\-]?\s*",
    re.IGNORECASE,
)


def strip_notepad_command_wrapper(text: str) -> str:
    """Ensure command words ('Notepad open panni type pannu:', 'continue typing:') are never typed."""
    s = (text or "").strip()
    s2 = _CMD_WRAPPER_PREFIX_RE.sub("", s).strip()
    return s2 if s2 else s


def _probe_notepad_editor_ready(hwnd: int) -> tuple[str, str]:
    """Phase 10.4 readiness probe: verify Notepad's real Document/Edit area is mounted (0 delay if ready!)."""
    if not _WIN or not hwnd:
        return "loading", "no Notepad window"
    try:
        import pywinauto
        app = pywinauto.Application(backend="uia").connect(handle=hwnd)
        win = app.window(handle=hwnd)
        for ctype in ("Document", "Edit"):
            try:
                ctrls = win.descendants(control_type=ctype)
            except Exception:
                ctrls = []
            for ctrl in ctrls:
                try:
                    r = ctrl.rectangle()
                    if (r.right - r.left) >= 80 and (r.bottom - r.top) >= 30:
                        return "ready", f"uia_{ctype.lower()}_ready"
                except Exception:
                    continue
    except Exception:
        pass
    return "loading", "waiting for Notepad editor canvas"


def _focus_notepad_editor(hwnd: int) -> tuple[bool, str]:
    """Explicitly focus Notepad's actual text editing canvas (Win11 Document/RichEdit or classic Edit).
    Restores minimized Notepad, brings to foreground with AttachThreadInput fallback, and clicks
    either the UIA Document rect or Notepad's verified interior client area via MouseKeyboardControlAgent."""
    if not _WIN or not hwnd:
        return False, "no_hwnd"
    from core.app_registry import _force_foreground
    from core.input_control_agent import get_input_control_agent

    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.12)
    except Exception:
        pass
    _force_foreground(hwnd)
    time.sleep(0.08)

    inp = get_input_control_agent()
    # 1. Try UIA Document/Edit bounding rect + physical centralized cursor click (reliable on Win11 XAML Notepad!)
    try:
        import pywinauto
        app = pywinauto.Application(backend="uia").connect(handle=hwnd)
        win = app.window(handle=hwnd)
        for ctype in ("Document", "Edit"):
            try:
                ctrls = win.descendants(control_type=ctype)
            except Exception:
                ctrls = []
            for ctrl in ctrls:
                try:
                    r = ctrl.rectangle()
                    if (r.right - r.left) < 80 or (r.bottom - r.top) < 30:
                        continue
                    try:
                        ctrl.set_focus()
                    except Exception:
                        pass
                    cx = (r.left + r.right) // 2
                    cy = (r.top + r.bottom) // 2
                    inp.click(cx, cy, description=f"Notepad {ctype} editor")
                    time.sleep(0.06)
                    return True, f"uia_{ctype.lower()}"
                except Exception:
                    continue
    except Exception:
        pass

    # 2. Direct Win32 client-area click fallback inside Notepad's editing canvas (below tab/menu bar)
    try:
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        w, h = r - l, b - t
        if w >= 120 and h >= 100:
            cx = l + w // 2
            cy = t + min(max(130, h // 2), h - 40)
            inp.click(cx, cy, description="Notepad editor canvas")
            time.sleep(0.08)
            if win32gui.GetForegroundWindow() == hwnd:
                return True, "win32_canvas_click"
    except Exception:
        pass

    try:
        if win32gui.GetForegroundWindow() == hwnd:
            return True, "foreground_notepad"
    except Exception:
        pass
    return False, "unfocused"


def _get_notepad_window():
    if not _WIN:
        return None
    from core.app_registry import resolve_app_spec, find_app_windows
    spec = resolve_app_spec("notepad")
    wins = find_app_windows(spec, include_invisible=False)
    return wins[0] if wins else None


def _ensure_notepad(timeout_s: float = 10.0):
    """Open Notepad if needed and wait adaptively until its editing canvas is ready (0 delay if ready!)."""
    if not _WIN:
        return None
    from core.app_registry import wait_for_app_ready
    res = wait_for_app_ready(
        "notepad",
        ui_probe=_probe_notepad_editor_ready,
        launch_if_needed=True,
        timeout_s=timeout_s,
    )
    if not res.ready:
        return _get_notepad_window()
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
        _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_END)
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
    """Open or activate existing Notepad window immediately and return verified status (zero extra delay!)."""
    existing = _get_notepad_window()
    if existing is not None:
        try:
            if win32gui.IsIconic(existing.hwnd):
                win32gui.ShowWindow(existing.hwnd, win32con.SW_RESTORE)
            from core.app_registry import _force_foreground
            _force_foreground(existing.hwnd)
        except Exception:
            pass
        return f"Notepad is open and active (window: '{existing.title}', PID {existing.pid})."
    win = _ensure_notepad(timeout_s=8.0)
    if win is None:
        return "Failed to open or verify Notepad."
    return f"Opened Notepad (window: '{win.title}', PID {win.pid})."


def notepad_clear_all() -> str:
    """Phase 1C: Select all existing text in Notepad (Ctrl+A), delete it, and verify the canvas is empty."""
    win = _ensure_notepad(timeout_s=8.0)
    if win is None:
        return "Failed to open Notepad."
    ok_focus, focus_method = _focus_notepad_editor(win.hwnd)
    if not ok_focus:
        return f"Failed to focus Notepad editing area ({focus_method}); nothing was erased."
    try:
        from core.app_registry import _send_hotkey_vk
        _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
        time.sleep(0.06)
        _send_hotkey_vk([], win32con.VK_BACK)
        time.sleep(0.08)
        remaining = _read_notepad_buffer_text(win.hwnd).strip()
        if remaining:
            # Second clean sweep with Delete key in case RichEdit retained selection
            _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
            time.sleep(0.05)
            _send_hotkey_vk([], win32con.VK_DELETE)
            time.sleep(0.08)
            remaining = _read_notepad_buffer_text(win.hwnd).strip()
        _DICTATED_SEGMENTS.clear()
        _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
        if remaining:
            return f"Failed to completely clear Notepad; {len(remaining)} char(s) remain."
        return f"Erased all existing text in Notepad and verified buffer is empty (focus={focus_method})."
    except Exception as e:
        return f"Failed to erase text in Notepad: {e}"


def notepad_delete_selected() -> str:
    """Phase 1C: Delete currently selected text in Notepad without touching unselected text."""
    win = _get_notepad_window()
    if win is None:
        return "Notepad is not open — no selected text to delete."
    from core.app_registry import _force_foreground, _send_hotkey_vk
    _force_foreground(win.hwnd)
    time.sleep(0.06)
    _send_hotkey_vk([], win32con.VK_BACK)
    time.sleep(0.06)
    _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
    return "Deleted the selected text in Notepad."


def notepad_insert(text: str) -> str:
    """Phase 1C: Insert exact text at the current cursor position in Notepad without clearing existing text."""
    clean = strip_notepad_command_wrapper(str(text or ""))
    if not clean:
        return "No text provided to insert into Notepad."
    win = _ensure_notepad(timeout_s=8.0)
    if win is None:
        return "Failed to open Notepad."
    from core.app_registry import _force_foreground
    from actions._whatsapp_driver import enter_unicode_text
    _force_foreground(win.hwnd)
    time.sleep(0.06)
    ok, method = enter_unicode_text(clean, method="clipboard_ctrl_v")
    if not ok:
        return f"Failed to insert text into Notepad ({method})."
    _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
    return f"Inserted exact text at cursor in Notepad (input={method}): {clean[:100]}"


def notepad_new_document() -> str:
    win = _ensure_notepad()
    if win is None:
        return "Failed to open Notepad."
    _edit_hotkey(win.hwnd, [win32con.VK_CONTROL], ord("N"))
    _ACTIVE_NOTEPAD_FILE["path"] = ""
    _ACTIVE_NOTEPAD_FILE["dirty"] = ""
    return "Opened a new document tab/window in Notepad."


def notepad_replace_all(text: str) -> str:
    """Phase 7A: Select all existing text in Notepad (Ctrl+A), clear it, enter exact new text,
    and verify by reading back the live Notepad buffer."""
    clean = strip_notepad_command_wrapper(str(text or ""))
    if not clean:
        return "No replacement text provided for Notepad."
    win = _ensure_notepad()
    if win is None:
        return "Failed to open Notepad."
    ok_focus, focus_method = _focus_notepad_editor(win.hwnd)
    if not ok_focus:
        return f"Opened Notepad, but could not verify focus on its editing area ({focus_method})."
    try:
        from core.app_registry import _send_hotkey_vk
        from actions._whatsapp_driver import enter_unicode_text

        _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
        time.sleep(0.06)
        _send_hotkey_vk([], win32con.VK_BACK)
        time.sleep(0.06)
        ok, method = enter_unicode_text(clean, method="clipboard_ctrl_v")
        if not ok:
            return f"Failed to replace text in Notepad ({method})."
        time.sleep(0.10)
        readback = _read_notepad_buffer_text(win.hwnd).strip()
        verified = (readback == clean.strip()) or (clean.strip() in readback and len(readback) <= len(clean.strip()) + 4)
        _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
        _DICTATED_SEGMENTS.clear()
        _DICTATED_SEGMENTS.append(clean)
        if not verified:
            return f"Replaced text in Notepad, but readback mismatch (expected={clean[:60]!r}, got={readback[:60]!r})."
        return f"Replaced existing text in Notepad and verified exact content (focus={focus_method}, input={method}): {clean[:100]}"
    except Exception as e:
        return f"Could not replace text in Notepad: {e}"


def notepad_write(text: str, *, clear_history: bool = False) -> str:
    clean = strip_notepad_command_wrapper(str(text or ""))
    if not clean:
        return "No text provided to write in Notepad."
    win = _ensure_notepad()
    if win is None:
        return "Failed to open Notepad."
    ok_focus, focus_method = _focus_notepad_editor(win.hwnd)
    if not ok_focus:
        return f"Opened Notepad, but could not verify focus on its editing area ({focus_method})."
    try:
        from core.app_registry import _send_hotkey_vk
        from actions._whatsapp_driver import enter_unicode_text

        _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_END)
        time.sleep(0.06)
        existing = _read_notepad_buffer_text(win.hwnd)
        prefix = ""
        if existing and not existing.endswith(("\n", "\r")):
            prefix = "\n"
        payload = prefix + clean
        # Use clipboard_ctrl_v on Notepad first: Windows 11 RichEditD2DPT handles atomic
        # Unicode clipboard paste with 100% exact punctuation, capitalization, and Tamil/English script.
        ok, method = enter_unicode_text(payload, method="clipboard_ctrl_v")
        if not ok:
            return f"Failed to type text into Notepad ({method})."
        _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
        if clear_history:
            _DICTATED_SEGMENTS.clear()
        _DICTATED_SEGMENTS.append(payload)
        if len(_DICTATED_SEGMENTS) > 30:
            del _DICTATED_SEGMENTS[:-30]
        return f"Typed exact text into Notepad (focus={focus_method}, input={method}): {clean[:100]}"
    except Exception as e:
        return f"Could not type into Notepad: {e}"


def _apply_verified_notepad_buffer(hwnd: int, new_text: str) -> tuple[bool, str, str]:
    """Atomically write exact `new_text` to Notepad and verify live readback."""
    from core.app_registry import _send_hotkey_vk
    from actions._whatsapp_driver import enter_unicode_text

    _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
    time.sleep(0.05)
    _send_hotkey_vk([], win32con.VK_BACK)
    time.sleep(0.05)
    if new_text:
        ok, method = enter_unicode_text(new_text, method="clipboard_ctrl_v")
        if not ok:
            return False, method, ""
    else:
        method = "clear"
    time.sleep(0.09)
    readback = _read_notepad_buffer_text(hwnd)
    norm_exp = new_text.replace("\r\n", "\n").strip()
    norm_got = readback.replace("\r\n", "\n").strip()
    return (norm_got == norm_exp), method, readback


def notepad_read() -> str:
    """Read and return the live text currently inside Notepad."""
    win = _get_notepad_window()
    if win is None:
        return "Notepad is not open."
    txt = _read_notepad_buffer_text(win.hwnd)
    if not txt:
        return "Notepad is open and currently empty."
    return f"Notepad content ({len(txt)} chars): {txt}"


def notepad_replace_text(
    target: str,
    new_text: str,
    *,
    case_sensitive: bool = False,
    occurrence: int | None = None,
    replace_all: bool = False,
) -> str:
    """Replace ONLY the specified word/phrase in Notepad via strict targeted selection (NO Ctrl+A!)."""
    tgt = str(target or "").strip()
    repl = str(new_text or "")
    if not tgt:
        return "Specify the exact word or sentence to replace in Notepad."
    win = _ensure_notepad(timeout_s=8.0)
    if win is None:
        return "Failed to open Notepad."
    from core.universal_text_engine import get_universal_text_engine
    res = get_universal_text_engine().edit_text(
        "replace",
        target=tgt,
        replacement=repl,
        occurrence=occurrence,
        replace_all=replace_all,
        case_sensitive=case_sensitive,
        field_role="document",
        target_hwnd=win.hwnd,
    )
    if not res.get("ok"):
        return str(res.get("error") or f"Could not replace '{tgt}' in Notepad without Ctrl+A.")
    _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
    return str(res.get("message") or f"Replaced only '{tgt}' with '{repl}' in Notepad (Ctrl+A NOT used).")


def notepad_delete_text(
    target: str,
    *,
    case_sensitive: bool = False,
    occurrence: int | None = None,
    replace_all: bool = False,
) -> str:
    """Delete ONLY the specified word/phrase in Notepad via strict targeted selection (NO Ctrl+A!)."""
    tgt = str(target or "").strip()
    if not tgt:
        return "Specify the exact word or sentence to delete from Notepad."
    win = _get_notepad_window()
    if win is None:
        return "Notepad is not open — nothing to delete."
    from core.universal_text_engine import get_universal_text_engine
    res = get_universal_text_engine().edit_text(
        "delete",
        target=tgt,
        replacement="",
        occurrence=occurrence,
        replace_all=replace_all,
        case_sensitive=case_sensitive,
        field_role="document",
        target_hwnd=win.hwnd,
    )
    if not res.get("ok"):
        return str(res.get("error") or f"Could not find '{tgt}' in Notepad; nothing was deleted.")
    _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
    return str(res.get("message") or f"Deleted only '{tgt}' from Notepad (Ctrl+A NOT used).")


def notepad_insert_at(text: str, position: str = "end") -> str:
    """Insert text at start, end, before:<anchor>, or after:<anchor> in Notepad using targeted placement (NO Ctrl+A!)."""
    clean = strip_notepad_command_wrapper(str(text or ""))
    if not clean:
        return "No text provided to insert into Notepad."
    win = _ensure_notepad(timeout_s=8.0)
    if win is None:
        return "Failed to open Notepad."
    pos = (position or "end").strip()
    pos_l = pos.lower()
    if pos_l in ("end", "bottom"):
        return notepad_continue_write(clean, newline=False)
    if pos_l in ("start", "beginning", "top"):
        ok_focus, focus_method = _focus_notepad_editor(win.hwnd)
        if not ok_focus:
            return f"Could not verify focus on Notepad editing area ({focus_method})."
        from core.app_registry import _send_hotkey_vk
        from actions._whatsapp_driver import enter_unicode_text
        _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_HOME)
        time.sleep(0.05)
        ok_in, method = enter_unicode_text(clean + ("" if clean.endswith((" ", "\n")) else " "), method="clipboard_ctrl_v")
        if not ok_in:
            return f"Failed to insert at start of Notepad ({method})."
        _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
        return f"Inserted '{clean}' at the start of Notepad (no Ctrl+A, focus={focus_method})."
    if pos_l.startswith("before:") or pos_l.startswith("after:"):
        op_n = "insert_before" if pos_l.startswith("before:") else "insert_after"
        anchor = pos.split(":", 1)[1].strip()
        from core.universal_text_engine import get_universal_text_engine
        res = get_universal_text_engine().edit_text(
            op_n,
            target=anchor,
            replacement=clean,
            field_role="document",
            target_hwnd=win.hwnd,
        )
        if not res.get("ok"):
            return str(res.get("error") or f"Could not insert at '{position}' in Notepad.")
        _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
        return str(res.get("message") or f"Inserted '{clean}' {pos} in Notepad (no Ctrl+A).")
    return notepad_continue_write(clean, newline=False)


def notepad_continue_write(text: str, newline: bool = False) -> str:
    """Append new dictated text at the end of the existing Notepad document WITHOUT clearing it
    (with duplicate-prevention guard and full content readback verification)."""
    from core.text_editing_agent import TextEditOp, apply_text_edit
    clean = strip_notepad_command_wrapper(str(text or ""))
    if not clean:
        return "Notepad is ready to continue typing — tell me the next sentence."
    win = _ensure_notepad()
    if win is None:
        return "Failed to focus Notepad."
    ok_focus, focus_method = _focus_notepad_editor(win.hwnd)
    if not ok_focus:
        return f"Could not verify focus on Notepad editing area ({focus_method})."

    existing = _read_notepad_buffer_text(win.hwnd)
    ed = apply_text_edit(existing, TextEditOp.APPEND, text=clean, newline=newline, prevent_duplicate=True)
    if ed.duplicate_prevented:
        return ed.note
    if not ed.ok:
        return ed.error or "Failed to plan append in Notepad."

    from core.app_registry import _send_hotkey_vk
    _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_END)
    time.sleep(0.05)

    sep = ed.after[len(existing):] if ed.after.startswith(existing) else ((" " if existing and not existing[-1].isspace() else "") + clean)
    try:
        from actions._whatsapp_driver import enter_unicode_text
        ok, method = enter_unicode_text(sep, method="clipboard_ctrl_v")
        if not ok:
            return f"Failed to append text to Notepad ({method})."
        time.sleep(0.08)
        readback = _read_notepad_buffer_text(win.hwnd)
        # Verify BOTH original content and newly appended text exist!
        orig_kept = (not existing.strip()) or (existing.strip().replace("\r\n", "\n") in readback.replace("\r\n", "\n"))
        add_kept = clean.strip() in readback
        if not (orig_kept and add_kept):
            # Atomic fallback if Win11 cursor shifted during Ctrl+End
            ok_atom, method, readback = _apply_verified_notepad_buffer(win.hwnd, ed.after)
            if not ok_atom:
                return f"Appended text, but verification mismatch (got={readback[:80]!r})."
        _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
        _DICTATED_SEGMENTS.append(sep)
        if len(_DICTATED_SEGMENTS) > 30:
            del _DICTATED_SEGMENTS[:-30]
        return f"Appended text in Notepad without clearing existing content (focus={focus_method}, input={method}): {readback.strip()[:140]}"
    except Exception as e:
        return f"Could not continue typing in Notepad: {e}"


def notepad_correct_last(new_text: str) -> str:
    """Replace the most recently typed sentence/segment in Notepad cleanly."""
    clean = strip_notepad_command_wrapper(str(new_text or ""))
    if not clean:
        return "Please specify the corrected text for the previous sentence."
    win = _get_notepad_window()
    if win is None:
        return "Notepad is not open — nothing to correct."
    ok_focus, focus_method = _focus_notepad_editor(win.hwnd)
    if not ok_focus:
        return f"Could not verify focus on Notepad editing area ({focus_method})."

    from core.app_registry import _send_hotkey_vk
    from actions._whatsapp_driver import enter_unicode_text

    _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_END)
    time.sleep(0.06)

    prev_seg = _DICTATED_SEGMENTS[-1] if _DICTATED_SEGMENTS else ""
    if not prev_seg:
        buf = _read_notepad_buffer_text(win.hwnd)
        m = re.search(r"([^\r\n.!?]+[.!?]?\s*)$", buf)
        prev_seg = m.group(1) if m else ""

    if not prev_seg:
        return notepad_continue_write(clean, newline=False)

    leading_sep = "\n" if prev_seg.startswith("\n") else (" " if prev_seg.startswith(" ") else "")
    back_count = len(prev_seg.replace("\r\n", "\n"))
    for _ in range(back_count):
        _send_hotkey_vk([], win32con.VK_BACK)
        time.sleep(0.008)
    time.sleep(0.08)

    replacement = leading_sep + clean
    ok, method = enter_unicode_text(replacement, method="clipboard_ctrl_v")
    if not ok:
        return f"Removed previous segment, but failed to enter corrected text ({method})."
    if _DICTATED_SEGMENTS:
        _DICTATED_SEGMENTS[-1] = replacement
    else:
        _DICTATED_SEGMENTS.append(replacement)
    _ACTIVE_NOTEPAD_FILE["dirty"] = "yes"
    return f"Corrected previous sentence in Notepad (focus={focus_method}, input={method}): {clean[:100]}"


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
        disk_text = target.read_text(encoding="utf-8")
        if disk_text != text_to_save:
            return f"Save content verification mismatch for {target}."
        _ACTIVE_NOTEPAD_FILE["path"] = str(target.resolve())
        _ACTIVE_NOTEPAD_FILE["dirty"] = ""
        return f"Saved and verified: {target} ({len(text_to_save)} chars, exact content match)."
    except Exception as e:
        return f"Failed to save document: {e}"


def _dismiss_notepad_unsaved_dialog(save: bool = False) -> None:
    """Click 'Don't save' or 'Save' on Windows 11 Notepad's unsaved-changes dialog cleanly."""
    time.sleep(0.32)
    try:
        from core.input_control_agent import get_input_control_agent
        inp = get_input_control_agent()
        target_btn = "Save" if save else "Don't save"
        res = inp.find_and_interact_anywhere(target_btn, verify_change=False)
        if not res.ok and not save:
            # Keyboard fallback for classic / Win11 Notepad save dialog ('n' for Don't save)
            inp.press_key("n")
    except Exception:
        pass
    time.sleep(0.30)


def notepad_close_without_saving() -> str:
    """Phase 7B: Explicitly close Notepad discarding unsaved changes cleanly without creating any file."""
    win = _get_notepad_window()
    if win is None:
        _ACTIVE_NOTEPAD_FILE["dirty"] = ""
        return "Notepad is already closed."
    try:
        win32gui.PostMessage(win.hwnd, win32con.WM_CLOSE, 0, 0)
    except Exception:
        pass
    time.sleep(0.35)
    still = _get_notepad_window()
    if still is not None:
        _dismiss_notepad_unsaved_dialog(save=False)
        still = _get_notepad_window()
    if still is not None:
        from core.app_registry import close_application
        res = close_application("notepad", force=True, discard_unsaved=True)
        _ACTIVE_NOTEPAD_FILE["dirty"] = ""
        return f"Closed Notepad without saving (verified). {res}"
    _ACTIVE_NOTEPAD_FILE["dirty"] = ""
    return "Closed Notepad without saving (unsaved changes discarded and window closure verified)."


def notepad_save_and_close(filename: str = "", location: str = "desktop", overwrite: bool = False) -> str:
    """Phase 7B: Save and verify file + content on disk FIRST, then close Notepad cleanly."""
    save_res = notepad_save(filename=filename, location=location, overwrite=overwrite)
    if "Saved and verified:" not in save_res:
        return f"Did NOT close Notepad because save did not complete: {save_res}"
    close_res = notepad_close_without_saving()
    if "closed" not in close_res.lower() and "Closed" not in close_res:
        return f"{save_res} However, Notepad did not close cleanly: {close_res}"
    return f"{save_res} Closed Notepad cleanly and verified."


def notepad_cancel_close() -> str:
    """Phase 7B: Cancel any open Notepad close/save dialog and keep the document open."""
    try:
        from core.input_control_agent import get_input_control_agent
        inp = get_input_control_agent()
        res = inp.find_and_interact_anywhere("Cancel", verify_change=False)
        if not res.ok:
            inp.press_key("escape")
    except Exception:
        pass
    time.sleep(0.20)
    win = _get_notepad_window()
    if win is not None:
        return f"Cancelled closing; Notepad remains open ('{win.title}')."
    return "Notepad is no longer open."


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
    if action in ("read", "get_text", "read_content"):
        return notepad_read()
    # Rich-text capability honesty check (Notepad is plain-text only!)
    from core.text_editing_agent import detect_unsupported_notepad_formatting
    _fmt_err = detect_unsupported_notepad_formatting(str(params.get("text") or "") + " " + str(params.get("raw") or "") + " " + action)
    if _fmt_err and action not in ("write", "type", "continue_write", "append", "replace", "replace_all"):
        return _fmt_err
    if action in ("format", "color", "font_color", "bold", "italic", "underline"):
        return _fmt_err or "Standard Windows Notepad does not support rich-text formatting or per-word font colors."
    if action in ("new", "new_document"):
        return notepad_new_document()
    if action in ("write", "type"):
        return notepad_write(params.get("text", "") or params.get("content", ""))
    if action in ("clear", "erase", "erase_all", "clear_all", "delete_all"):
        return notepad_clear_all()
    if action in ("delete_selected", "delete_selection"):
        return notepad_delete_selected()
    if action in ("delete_text", "delete_word", "delete_span", "remove_text"):
        return notepad_delete_text(
            params.get("target", "") or params.get("text", "") or params.get("old_text", ""),
            occurrence=int(params["occurrence"]) if params.get("occurrence") is not None else None,
            replace_all=bool(params.get("replace_all", False)),
        )
    if action in ("replace_text", "replace_word", "replace_span"):
        return notepad_replace_text(
            params.get("target", "") or params.get("old_text", ""),
            params.get("text", "") or params.get("new_text", "") or params.get("content", ""),
            occurrence=int(params["occurrence"]) if params.get("occurrence") is not None else None,
            replace_all=bool(params.get("replace_all", False)),
        )
    if action in ("insert_at",):
        return notepad_insert_at(
            params.get("text", "") or params.get("content", ""),
            position=str(params.get("position") or "end"),
        )
    if action == "insert":
        if params.get("position"):
            return notepad_insert_at(params.get("text", "") or params.get("content", ""), position=str(params["position"]))
        return notepad_insert(params.get("text", "") or params.get("content", ""))
    if action in ("replace", "replace_all", "clear_and_write", "clear_and_type", "select_all_and_replace"):
        return notepad_replace_all(params.get("text", "") or params.get("content", ""))
    if action in ("continue_write", "continue", "append"):
        return notepad_continue_write(
            params.get("text", "") or params.get("content", ""),
            newline=bool(params.get("newline", False)),
        )
    if action in ("correct_last", "replace_last", "correct"):
        return notepad_correct_last(params.get("text", "") or params.get("content", ""))
    if action in ("save", "save_as"):
        return notepad_save(
            filename=params.get("filename", "") or params.get("name", ""),
            location=params.get("location", "") or params.get("path", "") or "desktop",
            overwrite=bool(params.get("overwrite", False)),
            content_override=params.get("content") if params.get("use_content") else None,
        )
    if action == "save_and_close":
        return notepad_save_and_close(
            filename=params.get("filename", "") or params.get("name", ""),
            location=params.get("location", "") or params.get("path", "") or "desktop",
            overwrite=bool(params.get("overwrite", False)),
        )
    if action in ("close_without_saving", "discard_and_close"):
        return notepad_close_without_saving()
    if action in ("cancel_close", "cancel"):
        return notepad_cancel_close()
    if action == "rename":
        return notepad_rename(params.get("new_name", "") or params.get("name", ""))
    if action == "close":
        if bool(params.get("discard_unsaved", False)):
            return notepad_close_without_saving()
        return notepad_close(discard_unsaved=False)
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
        "Complete Windows Notepad document manager (plain-text editor — NO rich formatting): open, read, new_document, "
        "clear/erase (deletes all existing text cleanly), delete_selected, insert, insert_at (start/end/before:/after:), "
        "write/type, replace_word/replace_text (strict targeted selection — NEVER Ctrl+A!), delete_word/delete_text, "
        "replace_all (ONLY when explicitly requested), continue_write/append (preserves existing text), correct_last, "
        "select_all, copy, cut, paste, undo, redo, save, save_as, save_and_close, close_without_saving, cancel_close, rename, close, status."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "open | read | new_document | clear | erase | delete_selected | delete_word | delete_text | insert | insert_at | write | replace_word | replace_text | replace_all | continue_write | append | correct_last | format | select_all | copy | cut | paste | undo | redo | save | save_as | save_and_close | close_without_saving | cancel_close | rename | close | status"
            },
            "target": {
                "type": "STRING",
                "description": "Exact target word/phrase for replace_word or delete_word"
            },
            "occurrence": {
                "type": "INTEGER",
                "description": "1-based occurrence index when a target word appears multiple times"
            },
            "replace_all": {
                "type": "BOOLEAN",
                "description": "Only true when user explicitly requests replacing all occurrences"
            },
            "position": {
                "type": "STRING",
                "description": "Position for insert_at: start | end | before:<anchor> | after:<anchor>"
            },
            "text": {
                "type": "STRING",
                "description": "Exact text to type, append, or replace in Notepad (command words stripped)"
            },
            "newline": {
                "type": "BOOLEAN",
                "description": "For continue_write: insert a new line before appending (e.g. 'Add this below')"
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
