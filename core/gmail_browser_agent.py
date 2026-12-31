# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/gmail_browser_agent.py — Mode B: Advanced Gmail Browser Control Agent in Chrome.

ADD-ONLY module that operates directly inside Gmail in Google Chrome while leaving
Mode A (core/gmail_agent.py Gmail API OAuth workflow) 100% untouched.

Architecture (reuses ULTRON's existing centralized engines — zero duplicate controllers):
  - Window / Tab management: `core.chrome_browser_agent.get_chrome_browser_agent()`
  - Real physical cursor & keyboard: `core.input_control_agent.get_input_control_agent()`
  - Screen intelligence & readiness: `core.screen_intelligence_agent.get_screen_intelligence_agent()`
  - Optional live DOM/CDP bridge: `core.chrome_cdp_bridge.get_chrome_cdp_bridge()`
  - Dynamic Chrome UIA (C++ COM `IUIAutomation` with `pywinauto` fallback — ZERO hardcoded coords!)
  - Rich formatting & exact editing: `core.gmail_compose_editor` (native CF_HTML clipboard + state machine)
  - Send authorization: parks behind ULTRON's existing Voice + Manual `ConfirmBanner` (`core/confirm.py`)
"""
from __future__ import annotations

import ctypes
import re
import threading
import time
import uuid
from typing import Any, Optional

from core.app_registry import _force_foreground
from core.chrome_browser_agent import get_chrome_browser_agent
from core.chrome_cdp_bridge import get_chrome_cdp_bridge
from core.gmail_compose_editor import (
    GmailComposeSession,
    GmailComposeState,
    apply_body_edit,
    apply_body_formatting,
    edit_recipient,
    edit_subject,
    generate_professional_email,
    html_to_plain_text,
    plain_text_to_gmail_html,
    set_clipboard_html_and_text,
    update_body_signature,
    validate_email,
)
from core.input_control_agent import get_input_control_agent
from core.screen_intelligence_agent import get_screen_intelligence_agent

GMAIL_URL = "https://mail.google.com/mail/u/0/#inbox"

# Optional test/dry-run hook so automated tests never fire accidental real clicks when True
DRY_RUN_SEND: bool = False


# ── Fast C++ COM IUIAutomation Control Discovery (DPI/Zoom/Resize-Independent) ──

def _get_uia_com():
    """Return thread-safe C++ COM IUIAutomation interface (fast ~30-90ms on Chrome)."""
    from core.autonomous_computer_use import _ensure_dpi_aware
    _ensure_dpi_aware()
    import comtypes
    import comtypes.client
    try:
        comtypes.CoInitialize()
    except Exception:
        pass
    try:
        from comtypes.gen import UIAutomationClient as uia_mod
    except Exception:
        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
    uia = comtypes.client.CreateObject(uia_mod.CUIAutomation, interface=uia_mod.IUIAutomation)
    return uia, uia_mod


def _rect_from_uia(el) -> Optional[dict[str, int]]:
    try:
        r = el.CurrentBoundingRectangle
        w = int(r.right) - int(r.left)
        h = int(r.bottom) - int(r.top)
        if w <= 2 or h <= 2:
            return None
        return {
            "left": int(r.left),
            "top": int(r.top),
            "right": int(r.right),
            "bottom": int(r.bottom),
            "width": w,
            "height": h,
            "cx": int(r.left) + w // 2,
            "cy": int(r.top) + h // 2,
        }
    except Exception:
        return None


def _get_clipboard_text() -> str:
    """Safely read CF_UNICODETEXT from Windows clipboard."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_UNICODETEXT = 13
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int

    for _ in range(8):
        if user32.OpenClipboard(None):
            try:
                h = user32.GetClipboardData(CF_UNICODETEXT)
                if not h:
                    return ""
                ptr = kernel32.GlobalLock(h)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr) or ""
                finally:
                    kernel32.GlobalUnlock(h)
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return ""


def _set_clipboard_text(text: str) -> bool:
    """Safely write CF_UNICODETEXT to Windows clipboard."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int

    data = (text or "").encode("utf-16-le") + b"\x00\x00"
    for _ in range(10):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                if not h:
                    return False
                ptr = kernel32.GlobalLock(h)
                if not ptr:
                    return False
                try:
                    ctypes.memmove(ptr, data, len(data))
                finally:
                    kernel32.GlobalUnlock(h)
                return bool(user32.SetClipboardData(CF_UNICODETEXT, h))
            finally:
                user32.CloseClipboard()
        time.sleep(0.025)
    return False


class GmailBrowserAgent:
    """Full Chrome Gmail Browser Automation Agent (Mode B — strictly separate from Mode A Gmail API)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.session = GmailComposeSession()
        self.chrome = get_chrome_browser_agent()
        self.inp = get_input_control_agent()
        self.screen = get_screen_intelligence_agent()
        self.cdp = get_chrome_cdp_bridge()

    # ── Fast Targeted C++ COM UIA Lookups (~20-65ms vs 857ms full-inbox scan) ──

    @staticmethod
    def _get_chrome_document_el(hwnd: int):
        """Return (uia, uia_mod, search_root) for Chrome's active web Document."""
        uia, uia_mod = _get_uia_com()
        root = uia.ElementFromHandle(int(hwnd))
        if not root:
            return uia, uia_mod, None
        c_doc = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_DocumentControlTypeId)
        doc_el = root.FindFirst(uia_mod.TreeScope_Descendants, c_doc)
        return uia, uia_mod, (doc_el if doc_el is not None else root)

    def _fast_probe_gmail_ui(self, hwnd: int, *, check_inbox_loaded: bool = False) -> dict[str, Any]:
        """Ultra-fast targeted C++ COM FindFirst probe for Gmail full-load readiness,
        Compose pencil icon, and active New Message dialog (ZERO full-inbox walk!)."""
        out: dict[str, Any] = {
            "compose_btn": None,
            "compose_el": None,
            "compose_enabled": False,
            "inbox_loaded": False,
            "dialog_open": False,
            "to_field": None,
            "subject_field": None,
            "body_field": None,
            "error": "",
        }
        if not hwnd:
            return out
        try:
            uia, uia_mod, sroot = self._get_chrome_document_el(hwnd)
            if sroot is None:
                return out

            # 1. Fast check for Compose pencil button (works in BOTH expanded and collapsed sidebar!)
            c_comp = uia.CreateAndCondition(
                uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ButtonControlTypeId),
                uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Compose"),
            )
            comp_el = sroot.FindFirst(uia_mod.TreeScope_Descendants, c_comp)
            if comp_el is not None:
                rc = _rect_from_uia(comp_el)
                offscreen = False
                enabled = True
                try:
                    offscreen = bool(comp_el.CurrentIsOffscreen)
                except Exception:
                    pass
                try:
                    enabled = bool(comp_el.CurrentIsEnabled)
                except Exception:
                    pass
                if rc and not offscreen and rc["width"] >= 20 and rc["height"] >= 20 and rc["left"] >= 0 and rc["top"] >= 60:
                    out["compose_btn"] = {"name": "Compose", "rect": rc}
                    out["compose_el"] = comp_el
                    out["compose_enabled"] = enabled

            # 2. Fast check for already-open New Message compose dialog
            c_to = uia.CreateAndCondition(
                uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ComboBoxControlTypeId),
                uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "To recipients"),
            )
            c_subj = uia.CreateAndCondition(
                uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_EditControlTypeId),
                uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Subject"),
            )
            to_el = sroot.FindFirst(uia_mod.TreeScope_Descendants, c_to)
            if to_el is not None:
                trc = _rect_from_uia(to_el)
                if trc and trc["width"] >= 40:
                    out["to_field"] = {"name": "To recipients", "rect": trc}
            subj_el = sroot.FindFirst(uia_mod.TreeScope_Descendants, c_subj)
            if subj_el is not None:
                src = _rect_from_uia(subj_el)
                if src and src["width"] >= 80:
                    out["subject_field"] = {"name": "Subject", "rect": src}
            out["dialog_open"] = bool(out["subject_field"] or out["to_field"])

            # 3. Real Gmail full-load verification: Gmail's static skeleton mounts `Compose` & `Main menu`
            #    BEFORE inbox JS hydrates (and unmounts/remounts during load!). `Refresh` button and
            #    `Primary` tab ONLY mount once Gmail's interactive inbox app is 100% loaded!
            if check_inbox_loaded:
                if out["dialog_open"]:
                    out["inbox_loaded"] = True
                else:
                    c_ref = uia.CreateAndCondition(
                        uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ButtonControlTypeId),
                        uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Refresh"),
                    )
                    c_pri = uia.CreateAndCondition(
                        uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_TabItemControlTypeId),
                        uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Primary"),
                    )
                    c_sel = uia.CreateAndCondition(
                        uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_CheckBoxControlTypeId),
                        uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Select"),
                    )
                    c_ready = uia.CreateOrConditionFromArray([c_ref, c_pri, c_sel])
                    rel = sroot.FindFirst(uia_mod.TreeScope_Descendants, c_ready)
                    out["inbox_loaded"] = (rel is not None and _rect_from_uia(rel) is not None)
        except Exception as exc:
            out["error"] = str(exc)
        return out

    def _poll_compose_dialog_fast(self, hwnd: int) -> dict[str, Any]:
        """Ultra-fast (~40-70ms) single-shot poll checking ONLY if the Compose popup appeared."""
        res: dict[str, Any] = {"dialog_open": False, "to_field": None, "subject_field": None}
        if not hwnd:
            return res
        try:
            uia, uia_mod, sroot = self._get_chrome_document_el(hwnd)
            if sroot is None:
                return res
            c_to = uia.CreateAndCondition(
                uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ComboBoxControlTypeId),
                uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "To recipients"),
            )
            c_subj = uia.CreateAndCondition(
                uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_EditControlTypeId),
                uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Subject"),
            )
            hit = sroot.FindFirst(uia_mod.TreeScope_Descendants, uia.CreateOrCondition(c_to, c_subj))
            if hit is not None:
                rc = _rect_from_uia(hit)
                if rc and rc["width"] >= 40:
                    nm = (hit.CurrentName or "").strip()
                    res["dialog_open"] = True
                    if nm.lower().startswith("to"):
                        res["to_field"] = {"name": nm, "rect": rc}
                    else:
                        res["subject_field"] = {"name": nm, "rect": rc}
                        # Grab To recipients too if already mounted
                        to_el = sroot.FindFirst(uia_mod.TreeScope_Descendants, c_to)
                        if to_el is not None:
                            trc = _rect_from_uia(to_el)
                            if trc and trc["width"] >= 40:
                                res["to_field"] = {"name": "To recipients", "rect": trc}
        except Exception:
            pass
        return res

    # ── Dynamic Gmail UIA Discovery (ZERO hardcoded coordinates!) ────────────

    def _scan_gmail_controls(self, hwnd: int) -> dict[str, Any]:
        """Scan active Chrome Gmail window via C++ UIA to dynamically locate ALL Gmail compose controls.

        Fast-path optimization: locates the open compose dialog container first and scopes the detailed
        subtree scan inside ONLY that dialog (~50-90ms instead of scanning thousands of inbox rows!).
        """
        found: dict[str, Any] = {
            "compose_btn": None,
            "to_field": None,
            "to_field_value": "",
            "recipients_btn": None,
            "to_chips": [],
            "to_chip_items": [],
            "collapsed_recipients": [],
            "subject_field": None,
            "subject_value": "",
            "body_field": None,
            "body_text_uia": "",
            "send_btn": None,
            "save_close_btn": None,
            "discard_btn": None,
            "format_toggle_btn": None,
            "draft_saved_indicator": False,
            "message_sent_toast": False,
            "dialog_open": False,
            "toolbar_controls": [],
        }
        if not hwnd:
            return found

        try:
            uia, uia_mod, search_root = self._get_chrome_document_el(hwnd)
            if search_root is None:
                return found

            # 1. Fast FindFirst for Compose button (~30-55ms)
            try:
                c_comp = uia.CreateAndCondition(
                    uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ButtonControlTypeId),
                    uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Compose"),
                )
                comp_el = search_root.FindFirst(uia_mod.TreeScope_Descendants, c_comp)
                if comp_el is not None:
                    crc = _rect_from_uia(comp_el)
                    if crc and crc["width"] >= 20 and crc["height"] >= 20:
                        found["compose_btn"] = {"name": "Compose", "rect": crc}
            except Exception:
                pass

            # 2. Fast check for compose dialog via TreeWalker UP from Subject / Message Body!
            #    Works regardless of whether Gmail renames the dialog from "New Message" to "<Subject>",
            #    AND avoids scanning hundreds of inbox Window/Group nodes (~6x faster!).
            c_btn = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ButtonControlTypeId)
            c_edit = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_EditControlTypeId)
            c_combo = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ComboBoxControlTypeId)
            c_txt = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_TextControlTypeId)
            c_img = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ImageControlTypeId)
            c_li = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ListItemControlTypeId)

            c_sb = uia.CreateOrCondition(
                uia.CreateAndCondition(c_edit, uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Subject")),
                uia.CreateAndCondition(c_edit, uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, "Message Body")),
            )
            anchor_el = search_root.FindFirst(uia_mod.TreeScope_Descendants, c_sb)

            active_dlg: Optional[dict[str, int]] = None
            active_dlg_el = None
            if anchor_el is not None:
                tw = uia.ControlViewWalker
                cur = anchor_el
                doc_rc = _rect_from_uia(search_root)
                doc_w = doc_rc["width"] if doc_rc else 1920
                for _ in range(14):
                    try:
                        parent = tw.GetParentElement(cur)
                        if parent is None:
                            break
                        cur = parent
                        pct = int(cur.CurrentControlType)
                        if pct == uia_mod.UIA_DocumentControlTypeId:
                            break
                        prc = _rect_from_uia(cur)
                        if not prc or prc["width"] < 260 or prc["height"] < 200:
                            continue
                        # Stop at the smallest dialog container that encloses Subject/Body + Send/Save & close
                        # without expanding to the full inbox viewport!
                        if prc["width"] >= int(doc_w * 0.92):
                            continue
                        is_win_role = (pct == uia_mod.UIA_WindowControlTypeId)
                        is_grp_role = (pct == uia_mod.UIA_GroupControlTypeId)
                        if is_win_role:
                            # Outer compose dialog Window (includes titlebar Save & close + To + Subject + Body + Send!)
                            active_dlg = prc
                            active_dlg_el = cur
                            break
                        if is_grp_role and active_dlg_el is None:
                            active_dlg = prc
                            active_dlg_el = cur
                    except Exception:
                        break
            found["dialog_rect"] = active_dlg

            # Check Gmail toast notifications ("Message sent" / "Draft saved") fast via FindFirst
            try:
                for toast_txt, flag_key in (("Message sent", "message_sent_toast"), ("Sending...", "message_sent_toast"), ("Draft saved", "draft_saved_indicator")):
                    ct_cond = uia.CreateAndCondition(c_txt, uia.CreatePropertyCondition(uia_mod.UIA_NamePropertyId, toast_txt))
                    if search_root.FindFirst(uia_mod.TreeScope_Descendants, ct_cond) is not None:
                        found[flag_key] = True
            except Exception:
                pass

            # If NO compose dialog is open, return immediately (zero 2,000-node inbox walk!)
            if active_dlg_el is None:
                found["dialog_open"] = False
                return found

            # Scan ONLY inside the active compose dialog subtree (~30-60 nodes -> ~25ms!)
            c_dlg_items = uia.CreateOrConditionFromArray([c_btn, c_edit, c_combo, c_txt, c_img, c_li])
            arr = active_dlg_el.FindAll(uia_mod.TreeScope_Subtree, c_dlg_items)
            n = arr.Length if arr is not None else 0

            for i in range(n):
                try:
                    el = arr.GetElement(i)
                    ctype = int(el.CurrentControlType)
                    name = (el.CurrentName or "").strip()
                    if not name:
                        continue
                    low = name.lower()
                    rc = _rect_from_uia(el)

                    if ctype == uia_mod.UIA_TextControlTypeId:
                        if "draft saved" in low or low == "saved":
                            found["draft_saved_indicator"] = True
                        elif "message sent" in low or "sending..." in low:
                            found["message_sent_toast"] = True
                        elif low == "recipients" and rc:
                            found["recipients_btn"] = rc
                        elif "@" in name and len(name) <= 180:
                            found["collapsed_recipients"].append(name)
                        continue

                    if rc is None:
                        continue

                    if ctype == uia_mod.UIA_ListItemControlTypeId:
                        if "@" in name or "remove" in low:
                            found["to_chips"].append(name)
                            found["to_chip_items"].append({"name": name, "rect": rc, "el": el})
                        continue

                    if ctype == uia_mod.UIA_ButtonControlTypeId:
                        if (low == "send" or low.startswith("send ") or low.startswith("send\u202a") or "ctrl-enter" in low) and "schedule" not in low and "more send" not in low and "feedback" not in low:
                            found["send_btn"] = {"name": name, "rect": rc}
                        elif low in ("save & close", "save and close") or "save & close" in low:
                            found["save_close_btn"] = {"name": name, "rect": rc}
                        elif "discard draft" in low:
                            found["discard_btn"] = {"name": name, "rect": rc}
                        elif "formatting options" in low:
                            found["format_toggle_btn"] = {"name": name, "rect": rc}
                        elif any(k in low for k in ("bold", "italic", "underline", "font", "size", "text color", "align", "numbered list", "bulleted list", "indent", "remove formatting", "insert link")):
                            found["toolbar_controls"].append({"name": name, "rect": rc})
                        elif "@" in name and len(name) <= 180 and "remove" not in low:
                            found["collapsed_recipients"].append(name)

                    elif ctype in (uia_mod.UIA_EditControlTypeId, uia_mod.UIA_ComboBoxControlTypeId):
                        if low in ("to recipients", "to", "recipients") or low.startswith("to recipients"):
                            val_to = ""
                            try:
                                vp_raw = el.GetCurrentPattern(uia_mod.UIA_ValuePatternId)
                                if vp_raw:
                                    vp = vp_raw.QueryInterface(uia_mod.IUIAutomationValuePattern)
                                    val_to = str(vp.CurrentValue or "").strip()
                            except Exception:
                                pass
                            found["to_field"] = {"name": name, "rect": rc}
                            found["to_field_value"] = val_to
                        elif low == "subject" or low.startswith("subject"):
                            val = ""
                            try:
                                vp_raw = el.GetCurrentPattern(uia_mod.UIA_ValuePatternId)
                                if vp_raw:
                                    vp = vp_raw.QueryInterface(uia_mod.IUIAutomationValuePattern)
                                    val = str(vp.CurrentValue or "")
                            except Exception:
                                pass
                            found["subject_field"] = {"name": name, "rect": rc}
                            found["subject_value"] = val
                        elif low in ("message body", "email body") or "message body" in low:
                            val = ""
                            try:
                                vp_raw = el.GetCurrentPattern(uia_mod.UIA_ValuePatternId)
                                if vp_raw:
                                    vp = vp_raw.QueryInterface(uia_mod.IUIAutomationValuePattern)
                                    val = str(vp.CurrentValue or "")
                            except Exception:
                                pass
                            found["body_field"] = {"name": name, "rect": rc}
                            found["body_text_uia"] = val

                    elif ctype == uia_mod.UIA_ImageControlTypeId:
                        if "save & close" in low and found["save_close_btn"] is None:
                            found["save_close_btn"] = {"name": name, "rect": rc}
                except Exception:
                    continue

            found["dialog_open"] = bool(found["subject_field"] or found["body_field"] or found["send_btn"])
        except Exception as exc:
            found["scan_error"] = str(exc)
        return found

    def _is_gmail_window_title(self, title: str) -> bool:
        low = (title or "").lower()
        return ("gmail" in low or "mail.google.com" in low or " - inbox" in low) and "chrome" in low

    def _is_gmail_fully_loaded_title(self, title: str) -> bool:
        """True only after Gmail transitions past its initial skeleton title ('Gmail - Google Chrome')
        into a real loaded view (e.g. 'Inbox (5,767) - user@gmail.com - Gmail - Google Chrome',
        'Sent Mail - ... - Gmail', 'Drafts - ... - Gmail', etc.)."""
        low = (title or "").strip().lower()
        if not self._is_gmail_window_title(title):
            return False
        if "untitled" in low or low.startswith("loading") or "loading..." in low:
            return False
        # Strip Chrome suffix to inspect actual page title
        page = re.sub(r"\s*-\s*google\s+chrome\s*$", "", low).strip()
        if page in ("gmail", "mail.google.com", "google mail", ""):
            return False
        return True

    def _open_gmail_url_cleanly(self, hwnd: int) -> bool:
        """Open Gmail in Chrome reliably WITHOUT fragile Ctrl+T/Ctrl+L omnibox typing races.
        Uses Chrome's native single-instance URL launch `[chrome.exe, GMAIL_URL]` (falls back to navigate)."""
        import subprocess
        from core.chrome_browser_agent import find_chrome_executable

        exe = find_chrome_executable()
        if exe:
            try:
                subprocess.Popen([exe, GMAIL_URL], shell=False)
                return True
            except Exception:
                pass
        nav = self.chrome.navigate(GMAIL_URL, new_tab=True)
        return bool(nav.get("ok"))

    def _ensure_gmail_tab_active(self) -> tuple[bool, int, str, float, dict[str, Any]]:
        """Activate Chrome, open or reuse a Gmail tab cleanly (ZERO duplicate Gmail tabs!), and WAIT
        until Gmail is 100% loaded & interactive (loaded inbox title + inbox toolbar mounted +
        Compose pencil button visible & enabled). Returns `(ok, hwnd, err, ms, ready_probe)`."""
        import subprocess
        import win32gui
        from core.chrome_browser_agent import find_chrome_executable

        t0 = time.perf_counter()
        self.session.state = GmailComposeState.GMAIL_OPENING
        fresh_navigation = False

        # 1. Ensure regular Chrome window is open & foreground (never Gmail Android app!)
        w = self.chrome.find_chrome_window(require_regular_chrome=True)
        if w is None:
            fresh_navigation = True
            exe = find_chrome_executable()
            if not exe:
                return False, 0, "Google Chrome executable not found on this PC.", 0.0, {}
            # Launch Chrome cleanly first (respects saved session tabs so we don't duplicate a restored Gmail tab!)
            subprocess.Popen([exe], shell=False)
            hwnd = 0
            dl_w = time.monotonic() + 8.0
            while time.monotonic() < dl_w:
                time.sleep(0.12)
                w2 = self.chrome.find_chrome_window(require_regular_chrome=True)
                if w2 is not None:
                    hwnd = int(w2.hwnd)
                    break
            if not hwnd:
                return False, 0, "Failed to open Google Chrome.", 0.0, {}
            _force_foreground(hwnd)
            # Brief settle so Chrome's restored tab strip populates before we check for an existing Gmail tab
            time.sleep(0.35)
        else:
            hwnd = int(w.hwnd)
            if w.minimized:
                self.chrome.win_mgr.restore(hwnd, focus=True)
                time.sleep(0.10)
            elif int(win32gui.GetForegroundWindow() or 0) != hwnd:
                _force_foreground(hwnd)
                time.sleep(0.05)

        if not hwnd:
            return False, 0, "Could not locate active Chrome window.", 0.0, {}

        self.session.hwnd = hwnd
        title = (win32gui.GetWindowText(hwnd) or "").strip()

        # 2. Reuse existing Gmail tab if already open (including restored session tabs!);
        #    otherwise open ONE Gmail tab cleanly via Chrome CLI.
        if not self._is_gmail_window_title(title):
            sw = self.chrome.switch_to_tab("gmail", hwnd=hwnd)
            if sw.get("ok"):
                time.sleep(0.06)
                title = (win32gui.GetWindowText(hwnd) or "").strip()
            else:
                fresh_navigation = True
                if not self._open_gmail_url_cleanly(hwnd):
                    return False, hwnd, "Could not open Gmail in Chrome.", 0.0, {}
                _force_foreground(hwnd)

        # 3. WAIT UNTIL GMAIL WEBSITE IS 100% FULLY LOADED before clicking Compose!
        #    - Already-loaded Gmail tab: passes on tick #1 in ~90-140ms (ZERO wasted delay!)
        #    - Freshly loading Gmail tab: waits patiently (up to 20s) until skeleton splash finishes,
        #      title updates past bare 'Gmail - Google Chrome', inbox toolbar ('Refresh'/'Primary')
        #      is mounted, and Compose pencil icon is enabled & settled!
        deadline = time.monotonic() + (20.0 if fresh_navigation else 12.0)
        soft_fallback_after = time.monotonic() + 9.0
        last_comp_rect: Optional[tuple[int, int, int, int]] = None

        while time.monotonic() < deadline:
            if not win32gui.IsWindow(hwnd):
                w_ref = self.chrome.find_chrome_window(require_regular_chrome=True)
                if w_ref is not None:
                    hwnd = int(w_ref.hwnd)
                    self.session.hwnd = hwnd
                else:
                    time.sleep(0.10)
                    continue

            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not self._is_gmail_window_title(title):
                try:
                    from core.app_registry import enumerate_windows
                    for cw in enumerate_windows(include_invisible=False, fast=True):
                        if (cw.process_name or "").lower() == "chrome.exe" and self._is_gmail_window_title(cw.title or ""):
                            hwnd = int(cw.hwnd)
                            self.session.hwnd = hwnd
                            _force_foreground(hwnd)
                            title = (cw.title or "").strip()
                            break
                except Exception:
                    pass

            if self._is_gmail_window_title(title):
                title_loaded = self._is_gmail_fully_loaded_title(title)
                # Don't waste COM cycles probing while Chrome still shows the bare 'Gmail' skeleton
                if not title_loaded and time.monotonic() < soft_fallback_after:
                    time.sleep(0.12)
                    continue

                probe = self._fast_probe_gmail_ui(hwnd, check_inbox_loaded=True)
                if probe.get("dialog_open"):
                    ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    self.session.stage_timings_ms["gmail_ready_ms"] = ms
                    self.session.state = GmailComposeState.GMAIL_READY
                    return True, hwnd, "", ms, probe

                comp = probe.get("compose_btn")
                if comp and probe.get("compose_enabled") and probe.get("inbox_loaded"):
                    r = comp["rect"]
                    sig = (r["left"], r["top"], r["width"], r["height"])
                    if (not fresh_navigation) or (sig == last_comp_rect):
                        ms = round((time.perf_counter() - t0) * 1000.0, 1)
                        self.session.stage_timings_ms["gmail_ready_ms"] = ms
                        self.session.state = GmailComposeState.GMAIL_READY
                        return True, hwnd, "", ms, probe
                    last_comp_rect = sig
                    time.sleep(0.04)
                    continue
            time.sleep(0.10)

        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return False, hwnd, f"Gmail did not finish loading in Chrome (active tab: '{title}'). Make sure Chrome is signed into Gmail and connected to the internet.", ms, {}

    def _click_real_control(self, rect: dict[str, int], *, hwnd: int = 0) -> bool:
        """Bring Chrome cleanly to foreground if needed, then move ULTRON's real centralized
        Windows cursor directly to the control center and click in milliseconds."""
        try:
            if self.inp.estop.is_stopped():
                self.inp.estop.clear_stop()
        except Exception:
            pass
        if hwnd:
            try:
                import win32gui
                if int(win32gui.GetForegroundWindow() or 0) != int(hwnd):
                    _force_foreground(int(hwnd))
                    time.sleep(0.025)
            except Exception:
                pass
        res = self.inp.click(int(rect["cx"]), int(rect["cy"]))
        return bool(getattr(res, "ok", True))

    def _ensure_compose_open(self, *, focus_to: bool = False) -> tuple[bool, int, dict[str, Any], str]:
        """Wait until Gmail is 100% loaded, then click the Compose pencil icon in milliseconds,
        verify the New Message popup appears, and focus the To field immediately."""
        ok_g, hwnd, err_g, _, probe = self._ensure_gmail_tab_active()
        if not ok_g:
            return False, hwnd, {}, err_g

        t0 = time.perf_counter()
        if not probe:
            probe = self._fast_probe_gmail_ui(hwnd, check_inbox_loaded=False)

        dialog_info: dict[str, Any] = {
            "dialog_open": bool(probe.get("dialog_open")),
            "to_field": probe.get("to_field"),
            "subject_field": probe.get("subject_field"),
        }

        if not dialog_info["dialog_open"]:
            self.session.state = GmailComposeState.COMPOSE_OPENING
            comp = probe.get("compose_btn")
            comp_el = probe.get("compose_el")

            if comp is None:
                probe = self._fast_probe_gmail_ui(hwnd, check_inbox_loaded=False)
                comp = probe.get("compose_btn")
                comp_el = probe.get("compose_el")
            if comp is None:
                return False, hwnd, {}, "Could not locate Gmail's Compose pencil button on screen. Please make sure Gmail inbox is visible."

            # Attempt #1: Instant physical cursor click (~35ms) right after Gmail finished loading!
            # Wait up to 2.8s on Attempt #1 (warm Gmail opens in ~150-350ms; cold Gmail lazy-loads
            # Compose chunk in ~1.2-2.4s without ever double-clicking!). Retry only if genuinely needed.
            attempt_wait_s = (2.8, 1.8)
            for attempt_idx, wait_s in enumerate(attempt_wait_s):
                if attempt_idx > 0:
                    probe = self._fast_probe_gmail_ui(hwnd, check_inbox_loaded=False)
                    if probe.get("dialog_open"):
                        dialog_info = {
                            "dialog_open": True,
                            "to_field": probe.get("to_field"),
                            "subject_field": probe.get("subject_field"),
                        }
                        break
                    comp = probe.get("compose_btn") or comp
                    comp_el = probe.get("compose_el") or comp_el

                self._click_real_control(comp["rect"], hwnd=hwnd)

                # On retry attempt, if an always-on-top overlay sat over the left edge,
                # also trigger UIA InvokePattern as a guaranteed backup.
                if attempt_idx > 0 and comp_el is not None:
                    try:
                        _, uia_mod = _get_uia_com()
                        inv_raw = comp_el.GetCurrentPattern(uia_mod.UIA_InvokePatternId)
                        if inv_raw is not None:
                            inv = inv_raw.QueryInterface(uia_mod.IUIAutomationInvokePattern)
                            inv.Invoke()
                    except Exception:
                        pass

                # Fast ~50ms single-shot poll checking ONLY Subject / To recipients
                dl = time.monotonic() + wait_s
                while time.monotonic() < dl:
                    time.sleep(0.025)
                    dialog_info = self._poll_compose_dialog_fast(hwnd)
                    if dialog_info.get("dialog_open"):
                        break
                if dialog_info.get("dialog_open"):
                    break

            if not dialog_info.get("dialog_open"):
                return False, hwnd, {}, "Clicked Gmail's Compose pencil icon, but the New Message compose window did not appear."
            self.session.stage_timings_ms["compose_open_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)

        ctrl: dict[str, Any] = {
            "compose_btn": probe.get("compose_btn"),
            "to_field": dialog_info.get("to_field"),
            "subject_field": dialog_info.get("subject_field"),
            "body_field": probe.get("body_field"),
            "dialog_open": True,
        }

        if focus_to:
            if ctrl.get("to_field"):
                self._focus_to_field(hwnd, ctrl)
            else:
                ctrl = self._scan_gmail_controls(hwnd)
                self._focus_to_field(hwnd, ctrl)
            self.session.state = GmailComposeState.RECIPIENT_INPUT
        else:
            if self.session.state in (GmailComposeState.IDLE, GmailComposeState.GMAIL_OPENING, GmailComposeState.GMAIL_READY, GmailComposeState.COMPOSE_OPENING):
                self.session.state = GmailComposeState.COMPOSE_READY
        return True, hwnd, ctrl, ""

    def _focus_to_field(self, hwnd: int, ctrl: dict[str, Any], *, click_right: bool = False) -> Optional[dict[str, Any]]:
        """Expand Recipients if collapsed and click Gmail's actual `To recipients` ComboBox cleanly.
        When `click_right=True` (e.g. chips already exist), clicks the empty area to the RIGHT inside
        `To recipients` so existing chips aren't accidentally clicked instead of focusing the input caret."""
        to_f = ctrl.get("to_field")
        if to_f:
            r = to_f["rect"]
            if click_right and r["width"] >= 48:
                tx = int(r["right"] - min(22, max(8, r["width"] // 6)))
            else:
                tx = int(r["left"] + min(64, max(28, r["width"] // 6)))
            self.inp.click(tx, int(r["cy"]))
            time.sleep(0.08)
            return to_f

        # Recipients row is collapsed -> click it to expand `To recipients` ComboBox
        rec_btn = ctrl.get("recipients_btn")
        if rec_btn:
            self._click_real_control(rec_btn, hwnd=hwnd)
        else:
            subj = ctrl.get("subject_field")
            if not subj:
                return None
            r = subj["rect"]
            self.inp.click(int(r["left"] + 45), int(max(r["top"] - 22, 10)))

        # Wait dynamically for `To recipients` ComboBox to expand and then click it cleanly
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            time.sleep(0.10)
            ctrl2 = self._scan_gmail_controls(hwnd)
            if ctrl2.get("to_field"):
                tf = ctrl2["to_field"]
                r2 = tf["rect"]
                if click_right and r2["width"] >= 48:
                    tx2 = int(r2["right"] - min(22, max(8, r2["width"] // 6)))
                else:
                    tx2 = int(r2["left"] + min(24, max(8, r2["width"] // 4)))
                self.inp.click(tx2, int(r2["cy"]))
                time.sleep(0.08)
                return tf
        return None

    @staticmethod
    def _extract_emails_from_chips(chips: list[str]) -> list[str]:
        """Extract clean email addresses from Gmail PeopleKit UIA ListItem chip strings."""
        out: list[str] = []
        seen: set[str] = set()
        for raw in chips or []:
            s = (raw or "").strip()
            m_full = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", s)
            if m_full:
                addr = m_full.group(0)
                if addr.lower() not in seen:
                    seen.add(addr.lower())
                    out.append(addr)
        return out

    def _inspect_live_recipients(self, ctrl: dict[str, Any]) -> dict[str, Any]:
        """Inspect ALL live recipients currently in Chrome Gmail (committed To chips,
        collapsed header recipient text, AND uncommitted text typed manually in the To box).
        NEVER mutates Gmail — read-only ground truth."""
        chips = list(ctrl.get("to_chips") or [])
        collapsed = list(ctrl.get("collapsed_recipients") or [])
        to_val = str(ctrl.get("to_field_value") or "").strip()
        emails = self._extract_emails_from_chips(chips + collapsed + ([to_val] if to_val else []))
        # When Gmail collapses a non-empty To row (e.g. user clicked Subject/Body), the empty placeholder
        # 'Recipients' Text node disappears even if Gmail rendered only a contact's display name instead of '@'
        has_collapsed_header = bool(
            (not ctrl.get("to_field"))
            and (not ctrl.get("recipients_btn"))
            and bool(ctrl.get("subject_field"))
        )
        return {
            "chips": chips,
            "collapsed": collapsed,
            "to_field_value": to_val,
            "emails": emails,
            "has_uncommitted_text": bool(to_val and "@" in to_val),
            "has_any_recipient": bool(chips or collapsed or emails or (to_val and "@" in to_val) or has_collapsed_header),
        }

    def _hydrate_live_subject(self, hwnd: int, ctrl: dict[str, Any]) -> str:
        """Read the ACTUAL LIVE Subject text currently inside Chrome Gmail so manual user edits
        are NEVER overwritten back to stale cached session text."""
        ctrl_now = ctrl if ctrl.get("subject_field") else self._scan_gmail_controls(hwnd)
        live = str(ctrl_now.get("subject_value") or "").strip()
        if live:
            self.session.subject = live
            return live
        subj_f = ctrl_now.get("subject_field")
        if subj_f:
            prev_clip = _get_clipboard_text()
            try:
                _set_clipboard_text("__ULTRON_SUBJ_PROBE__")
                self._click_real_control(subj_f["rect"], hwnd=hwnd)
                time.sleep(0.04)
                self.inp.hotkey(["ctrl", "a"])
                time.sleep(0.03)
                self.inp.hotkey(["ctrl", "c"])
                time.sleep(0.05)
                copied = _get_clipboard_text().strip()
                self.inp.press_key("right")
                if copied != "__ULTRON_SUBJ_PROBE__":
                    self.session.subject = copied
                    return copied
            finally:
                _set_clipboard_text(prev_clip)
        return self.session.subject

    def _hydrate_live_body(self, hwnd: int, ctrl: dict[str, Any]) -> str:
        """Read the ACTUAL LIVE Message Body currently inside Chrome Gmail so any manual spelling
        or wording correction the user made in Chrome is 100% preserved and NEVER reverted."""
        ctrl_now = ctrl if ctrl.get("body_field") else self._scan_gmail_controls(hwnd)
        live_uia = str(ctrl_now.get("body_text_uia") or "").strip()
        live_text = live_uia
        if not live_text:
            body_f = ctrl_now.get("body_field")
            if body_f:
                prev_clip = _get_clipboard_text()
                try:
                    _set_clipboard_text("__ULTRON_BODY_PROBE__")
                    self._click_real_control(body_f["rect"], hwnd=hwnd)
                    time.sleep(0.05)
                    self.inp.hotkey(["ctrl", "a"])
                    time.sleep(0.04)
                    self.inp.hotkey(["ctrl", "c"])
                    time.sleep(0.06)
                    copied = _get_clipboard_text()
                    self.inp.press_key("right")
                    if copied.strip() != "__ULTRON_BODY_PROBE__":
                        live_text = copied.replace("\r\n", "\n").strip()
                finally:
                    _set_clipboard_text(prev_clip)
        if live_text:
            def _norm_cmp(s: str) -> str:
                s = re.sub(r"[\u200b-\u200f\ufeff]", "", s or "")
                s = s.replace("\u00a0", " ").replace("•", " ")
                return re.sub(r"\s+", " ", s).strip()

            cur_norm = _norm_cmp(self.session.body_text)
            live_norm = _norm_cmp(live_text)
            if live_norm != cur_norm:
                # User genuinely changed the text in Gmail -> adopt LIVE text as authoritative truth!
                self.session.body_html = plain_text_to_gmail_html(live_text)
        return live_text or self.session.body_text

    def _sync_recipients_to_gmail(self, hwnd: int, ctrl: dict[str, Any], recipients: list[str]) -> tuple[bool, str]:
        """Clear existing To chips (verifying old chips are removed!), type exact verified recipient email(s)
        directly, commit chip(s), and verify via UIA ListItems."""
        try:
            if self.inp.estop.is_stopped():
                self.inp.estop.clear_stop()
        except Exception:
            pass

        _force_foreground(hwnd)
        # 3-Tier deterministic Gmail PeopleKit chip remover (works on ANY email length, DPI & Chrome zoom!):
        # Tier 1: child Button inside chip ListItem -> Tier 2: direct right-edge 'x' click -> Tier 3: click chip + Delete!
        ctrl_cur = self._scan_gmail_controls(hwnd)
        existing_chips = ctrl_cur.get("to_chips") or []
        chip_items = ctrl_cur.get("to_chip_items") or []
        if chip_items:
            try:
                uia, uia_mod, _ = self._get_chrome_document_el(hwnd)
                c_btn = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ButtonControlTypeId)
            except Exception:
                uia = uia_mod = c_btn = None
            for pass_idx in range(2):
                if not chip_items:
                    break
                for item in reversed(chip_items):
                    cr = item.get("rect")
                    cel = item.get("el")
                    clicked_x = False
                    # Tier 1: child 'x' Button inside ListItem (even if unnamed!)
                    if cel is not None and c_btn is not None:
                        try:
                            btns = cel.FindAll(uia_mod.TreeScope_Descendants, c_btn)
                            if btns and btns.Length > 0:
                                b_el = btns.GetElement(btns.Length - 1)
                                br = _rect_from_uia(b_el)
                                if br:
                                    self._click_real_control(br)
                                    clicked_x = True
                        except Exception:
                            pass
                    # Tier 2: geometric right-edge 'x' icon inside the pill chip itself (height-relative!)
                    if not clicked_x and cr and cr.get("width", 0) >= 40 and cr.get("height", 0) >= 16:
                        x_mult = 0.48 if pass_idx == 0 else 0.56
                        x_close = cr["right"] - max(10, int(cr["height"] * x_mult))
                        y_close = cr["cy"]
                        self.inp.click(x_close, y_close, description=f"Gmail chip remove x ({item.get('name','')[:24]})")
                        clicked_x = True
                    time.sleep(0.10)
                    # Tier 3: click chip body + Delete/Backspace on second pass if chip survived
                    if pass_idx == 1 and cr and cr.get("width", 0) >= 24:
                        self.inp.click(cr["cx"], cr["cy"], description="Gmail chip select")
                        time.sleep(0.05)
                        self.inp.press_key("delete")
                        time.sleep(0.08)
                        self.inp.press_key("backspace")
                        time.sleep(0.08)
                ctrl_cur = self._scan_gmail_controls(hwnd)
                existing_chips = ctrl_cur.get("to_chips") or []
                chip_items = ctrl_cur.get("to_chip_items") or []

        tf = self._focus_to_field(hwnd, ctrl_cur if ctrl_cur.get("to_field") or ctrl_cur.get("recipients_btn") else ctrl, click_right=bool(existing_chips))
        if not tf:
            return False, "Could not locate or expand Gmail's To/Recipients input field."

        # Clear any remaining partial text or leftover chip with Backspace fallback
        # (Gmail PeopleKit chips with zero UIA child buttons select on 1st Backspace, delete on 2nd!)
        if existing_chips:
            for _ in range(3):
                for _ in range(max(2, len(existing_chips) * 2 + 2)):
                    self.inp.press_key("backspace")
                    time.sleep(0.03)
                self.inp.hotkey(["ctrl", "a"])
                time.sleep(0.03)
                self.inp.press_key("backspace")
                time.sleep(0.05)
                chk_clr = self._scan_gmail_controls(hwnd)
                existing_chips = chk_clr.get("to_chips") or []
                if not existing_chips:
                    break
                self._focus_to_field(hwnd, chk_clr, click_right=True)
        else:
            if (ctrl_cur.get("to_field_value") or "").strip():
                self.inp.hotkey(["ctrl", "a"])
                time.sleep(0.03)
                self.inp.press_key("backspace")
                time.sleep(0.03)

        def _paste_and_commit(addr: str) -> None:
            prev_clip = _get_clipboard_text()
            try:
                _set_clipboard_text(addr)
                time.sleep(0.04)
                r_p = self.inp.hotkey(["ctrl", "v"])
                if not getattr(r_p, "ok", True):
                    self.inp.type_text(addr)
            finally:
                time.sleep(0.06)
                _set_clipboard_text(prev_clip)
            time.sleep(0.20)
            self.inp.press_key("enter")
            time.sleep(0.22)

        def _chip_matches(addr: str, chips_low_str: str) -> bool:
            a_low = addr.lower()
            local_at = a_low.split("@")[0] + "@"
            return (a_low in chips_low_str) or (local_at in chips_low_str)

        # Enter each recipient via clipboard Ctrl+V (matches Subject/Body reliability — avoids dropped KEYEVENTF_UNICODE chars!)
        for addr in recipients:
            _paste_and_commit(addr)

        # Dynamically poll up to 1.8s for Gmail PeopleKit to render the real ListItem chip(s) in UIA
        chips: list[str] = []
        ctrl_after = self._scan_gmail_controls(hwnd)
        deadline_c = time.monotonic() + 1.8
        while True:
            chips = list(ctrl_after.get("to_chips") or [])
            verify_pool = chips + list(ctrl_after.get("collapsed_recipients") or [])
            chips_low = " ".join(verify_pool).lower()
            if not recipients:
                if not chips:
                    return True, "Recipient field cleared."
            else:
                missing = [r for r in recipients if not _chip_matches(r, chips_low)]
                if not missing:
                    return True, f"Verified recipient chip(s) in Gmail: {', '.join(recipients)} ({verify_pool})"
                # If text is sitting uncommitted inside the To box, commit it cleanly with Enter/Tab
                tv_now = (ctrl_after.get("to_field_value") or "").strip().lower()
                if tv_now and any(m.lower() in tv_now for m in missing):
                    self.inp.press_key("enter")
                    time.sleep(0.18)
                    self.inp.press_key("tab")
                    time.sleep(0.15)
            if time.monotonic() >= deadline_c:
                break
            time.sleep(0.15)
            ctrl_after = self._scan_gmail_controls(hwnd)

        if not recipients:
            return False, f"Recipient field still contains chip(s): {chips}"

        missing = [r for r in recipients if not _chip_matches(r, " ".join(chips + list(ctrl_after.get("collapsed_recipients") or [])).lower())]
        # One clean retry: refocus To cleanly (center if empty, right edge if chips exist), clear partial text, and type_text fallback
        _force_foreground(hwnd)
        tf_retry_el = ctrl_after.get("to_field") or ctrl.get("to_field")
        if tf_retry_el and not chips:
            rr = tf_retry_el["rect"]
            self.inp.click(int(rr["cx"]), int(rr["cy"]))
            time.sleep(0.10)
            tf2 = tf_retry_el
        else:
            tf2 = self._focus_to_field(hwnd, ctrl_after, click_right=bool(chips))
        if tf2:
            if not chips and (ctrl_after.get("to_field_value") or "").strip():
                self.inp.hotkey(["ctrl", "a"])
                time.sleep(0.03)
                self.inp.press_key("backspace")
                time.sleep(0.04)
            for addr in missing:
                r_t = self.inp.type_text(addr)
                if not getattr(r_t, "ok", True):
                    print(f"[GmailBrowser] FAIL type_text addr={addr!r} msg={getattr(r_t, 'message', '')!r}")
                time.sleep(0.22)
                self.inp.press_key("enter")
                time.sleep(0.28)
            ctrl_retry = self._scan_gmail_controls(hwnd)
            chips2 = list(ctrl_retry.get("to_chips") or []) + list(ctrl_retry.get("collapsed_recipients") or [])
            chips2_low = " ".join(chips2).lower()
            tv2 = (ctrl_retry.get("to_field_value") or "").strip().lower()
            if tv2 and any(m.lower() in tv2 for m in missing):
                self.inp.press_key("tab")
                time.sleep(0.25)
                ctrl_retry = self._scan_gmail_controls(hwnd)
                chips2 = list(ctrl_retry.get("to_chips") or []) + list(ctrl_retry.get("collapsed_recipients") or [])
                chips2_low = " ".join(chips2).lower()
            still_missing = [r for r in recipients if not _chip_matches(r, chips2_low)]
            if not still_missing:
                return True, f"Verified recipient chip(s) in Gmail: {', '.join(recipients)} ({chips2})"
            print(f"[GmailBrowser] FAIL set_recipient missing={still_missing!r} to_val={ctrl_retry.get('to_field_value')!r} to_field={ctrl_retry.get('to_field')!r} chips={chips2!r}")

        return False, f"Typed recipient(s) {', '.join(recipients)}, but could not verify the recipient chip in Chrome Gmail's To field (observed chips: {chips})."

    def _sync_subject_to_gmail(self, hwnd: int, ctrl: dict[str, Any], subject: str) -> tuple[bool, str, str]:
        """Focus actual Gmail Subject field, write exact subject, and verify readback."""
        subj_f = ctrl.get("subject_field")
        if not subj_f:
            ctrl = self._scan_gmail_controls(hwnd)
            subj_f = ctrl.get("subject_field")
        if not subj_f:
            return False, "", "Could not locate Gmail's Subject field."

        self._click_real_control(subj_f["rect"])
        time.sleep(0.06)
        self.inp.hotkey(["ctrl", "a"])
        time.sleep(0.04)
        if subject:
            _set_clipboard_text(subject)
            time.sleep(0.03)
            self.inp.hotkey(["ctrl", "v"])
            time.sleep(0.08)
        else:
            self.inp.press_key("backspace")
            time.sleep(0.05)

        # Verify actual entered Subject via UIA ValuePattern first, then clipboard readback
        ctrl_v = self._scan_gmail_controls(hwnd)
        actual = (ctrl_v.get("subject_value") or "").strip()
        if not actual and subject:
            _set_clipboard_text("")
            self.inp.hotkey(["ctrl", "a"])
            time.sleep(0.03)
            self.inp.hotkey(["ctrl", "c"])
            time.sleep(0.05)
            actual = _get_clipboard_text().strip()
            self.inp.press_key("right")
        ok_match = (actual == subject.strip()) if subject else (actual == "")
        if not ok_match and subject:
            return False, actual, f"Subject readback mismatch (expected '{subject[:60]}', observed '{actual[:60]}')."
        return True, actual, ""

    def _sync_body_to_gmail(self, hwnd: int, ctrl: dict[str, Any], body_html: str, body_text: str) -> tuple[bool, str, str]:
        """Focus actual Gmail Message Body, paste rich CF_HTML cleanly, and verify text readback."""
        body_f = ctrl.get("body_field")
        if not body_f:
            ctrl = self._scan_gmail_controls(hwnd)
            body_f = ctrl.get("body_field")
        if not body_f:
            return False, "", "Could not locate Gmail's Message Body editor."

        self._click_real_control(body_f["rect"])
        time.sleep(0.06)
        self.inp.hotkey(["ctrl", "a"])
        time.sleep(0.05)
        if body_html or body_text:
            ok_clip = set_clipboard_html_and_text(body_html or plain_text_to_gmail_html(body_text), body_text)
            if not ok_clip:
                _set_clipboard_text(body_text)
            time.sleep(0.04)
            self.inp.hotkey(["ctrl", "v"])
            time.sleep(0.12)
        else:
            self.inp.press_key("backspace")
            time.sleep(0.06)

        # Verify body content via clipboard readback (deselect afterward so cursor sits at end cleanly!)
        _set_clipboard_text("")
        self.inp.hotkey(["ctrl", "a"])
        time.sleep(0.04)
        self.inp.hotkey(["ctrl", "c"])
        time.sleep(0.06)
        observed = _get_clipboard_text().strip()
        self.inp.press_key("right")

        expected_norm = re.sub(r"\s+", " ", (body_text or "").strip())
        observed_norm = re.sub(r"\s+", " ", observed)
        if not expected_norm:
            return (observed_norm == ""), observed, ("" if not observed_norm else "Body was not cleared completely.")
        # Check prefix & core presence (Gmail adds subtle bullet/line-break whitespace differences)
        head_tok = expected_norm[:40].lower()
        tail_tok = expected_norm[-30:].lower() if len(expected_norm) > 30 else head_tok
        verified = (head_tok in observed_norm.lower()) and (tail_tok in observed_norm.lower())
        if not verified:
            return False, observed, f"Body verification mismatch (expected '{expected_norm[:50]}...', observed '{observed_norm[:50]}...')."
        return True, observed, ""

    # ── Public High-Level Operations (Phases 1 – 11) ─────────────────────────

    def open_and_compose(self, *, to: str = "", subject: str = "", body: str = "") -> dict[str, Any]:
        """Phase 1: Open/focus Chrome Gmail, click Compose, focus To field, and optionally fill given fields."""
        with self._lock:
            t_start = time.perf_counter()
            ok, hwnd, ctrl, err = self._ensure_compose_open(focus_to=not bool(to))
            if not ok:
                return {"ok": False, "error": err, "state": self.session.state.value}

            if to:
                # Preserve any manually typed recipient already present in Chrome Gmail unless To is empty!
                ctrl_live_rec = self._scan_gmail_controls(hwnd)
                live_rec = self._inspect_live_recipients(ctrl_live_rec)
                if not live_rec["has_any_recipient"]:
                    r_to = self.set_recipient(to)
                    if not r_to.get("ok"):
                        return r_to
                elif live_rec["emails"]:
                    self.session.recipients = list(live_rec["emails"])
            if subject:
                r_sub = self.set_subject(subject)
                if not r_sub.get("ok"):
                    return r_sub
            if body:
                r_bod = self.set_body(body)
                if not r_bod.get("ok"):
                    return r_bod

            total_ms = round((time.perf_counter() - t_start) * 1000.0, 1)
            self.session.stage_timings_ms["open_and_compose_total_ms"] = total_ms
            next_hint = (
                "Gmail Compose is open and the Recipients (To) field is focused — waiting for your recipient."
                if not self.session.recipients
                else ("Recipient is ready — tell me the subject or what email to write." if not self.session.subject else "Email is ready for review, edits, formatting, draft saving, or sending.")
            )
            return {
                "ok": True,
                "verified": True,
                "mode": "gmail_browser",
                "elapsed_ms": total_ms,
                "message": next_hint,
                "session": self.session.snapshot(),
            }

    def set_recipient(self, to: str, *, add: bool = False) -> dict[str, Any]:
        """Phase 2: Enter or add verified recipient email(s) into Gmail's actual To field."""
        with self._lock:
            t0 = time.perf_counter()
            raw_list = [p.strip() for p in re.split(r"[,;]+", to or "") if p.strip()]
            if not raw_list:
                return {"ok": False, "error": "Please specify the recipient email address."}
            validated: list[str] = []
            for addr in raw_list:
                ok_v, msg_v = validate_email(addr)
                if not ok_v:
                    return {"ok": False, "error": msg_v, "needs_clarification": True}
                validated.append(msg_v)

            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}

            self.session.push_undo()
            new_list = list(self.session.recipients) if add else []
            for v in validated:
                if v.lower() not in {x.lower() for x in new_list}:
                    new_list.append(v)

            ok_s, msg_s = self._sync_recipients_to_gmail(hwnd, ctrl, new_list)
            if not ok_s:
                return {"ok": False, "error": msg_s}
            self.session.recipients = new_list
            self.session.state = GmailComposeState.RECIPIENT_VERIFIED
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["recipient_ms"] = ms
            return {
                "ok": True,
                "verified": True,
                "recipients": list(new_list),
                "elapsed_ms": ms,
                "message": msg_s,
                "session": self.session.snapshot(),
            }

    def edit_recipient_field(
        self,
        *,
        op: str = "auto",
        instruction: str = "",
        new_value: str = "",
        position: Any = None,
        old_char: str = "",
        new_char: str = "",
        old_text: str = "",
        new_text: str = "",
        recipient_index: int = 1,
    ) -> dict[str, Any]:
        """Phase 2: Exact character/substring/username correction on the active Gmail recipient."""
        with self._lock:
            t0 = time.perf_counter()
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}

            idx = max(0, int(recipient_index) - 1)
            # ALWAYS hydrate live recipient email(s) directly from Chrome Gmail first so any manual
            # edit the user typed in Gmail's To box is authoritative!
            ctrl_live = self._scan_gmail_controls(hwnd)
            live_rec = self._inspect_live_recipients(ctrl_live)
            if live_rec["emails"]:
                self.session.recipients = list(live_rec["emails"])
                ctrl = ctrl_live

            # If caller named a specific full email (e.g. target='example@gmail.com'), target that chip directly!
            if old_text and "@" in old_text and self.session.recipients:
                for _ri, _addr in enumerate(self.session.recipients):
                    if _addr.lower() == old_text.strip().lower():
                        idx = _ri
                        break

            cur = self.session.recipients[idx] if idx < len(self.session.recipients) else ""
            # If user explicitly asked to remove a chip that is present in UIA (`to_chips`) even without '@' parsed,
            # allow clearing all chips directly instead of failing with "No existing recipient".
            if op in ("clear", "clear_all", "remove_all") and not cur and not self.session.recipients and ctrl_live.get("to_chips"):
                ok_clr, msg_clr = self._sync_recipients_to_gmail(hwnd, ctrl_live, [])
                if not ok_clr:
                    return {"ok": False, "error": msg_clr}
                self.session.state = GmailComposeState.RECIPIENT_INPUT
                return {
                    "ok": True,
                    "verified": True,
                    "before": ", ".join(ctrl_live.get("to_chips") or []),
                    "after": "",
                    "recipients": [],
                    "message": "Cleared recipient field.",
                    "session": self.session.snapshot(),
                }
            res = edit_recipient(
                cur,
                op=op,
                instruction=instruction,
                new_value=new_value,
                position=position,
                old_char=old_char,
                new_char=new_char,
                old_text=old_text,
                new_text=new_text,
            )
            if not res.get("ok"):
                print(f"[GmailBrowser] FAIL edit_recipient_field cur={cur!r} op={op!r} err={res.get('error')!r}")
                return {
                    "ok": False,
                    "error": res.get("error") or "Recipient edit failed.",
                    "before": cur,
                    "needs_clarification": True,
                }

            self.session.push_undo()
            updated_list = list(self.session.recipients)
            after_val = res.get("after", "")
            if not after_val:
                if idx < len(updated_list):
                    updated_list.pop(idx)
            else:
                if idx < len(updated_list):
                    updated_list[idx] = after_val
                else:
                    updated_list.append(after_val)

            ok_s, msg_s = self._sync_recipients_to_gmail(hwnd, ctrl, updated_list)
            if not ok_s:
                print(f"[GmailBrowser] FAIL _sync_recipients_to_gmail target={updated_list!r} err={msg_s!r}")
                return {"ok": False, "error": msg_s}
            self.session.recipients = updated_list
            self.session.state = GmailComposeState.RECIPIENT_VERIFIED if updated_list else GmailComposeState.RECIPIENT_INPUT
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["recipient_edit_ms"] = ms
            return {
                "ok": True,
                "verified": True,
                "before": cur,
                "after": after_val,
                "recipients": list(updated_list),
                "elapsed_ms": ms,
                "message": f"Updated recipient from '{cur}' to '{after_val}'." if after_val else "Cleared recipient field.",
                "session": self.session.snapshot(),
            }

    def set_subject(self, subject: str) -> dict[str, Any]:
        return self.edit_subject_field(op="set", text=subject)

    def edit_subject_field(
        self,
        *,
        op: str = "set",
        text: str = "",
        target: str = "",
        replacement: str = "",
        position: Any = None,
        occurrence: Optional[int] = None,
        replace_all: bool = False,
    ) -> dict[str, Any]:
        """Phase 3: Enter or perform targeted edits on Gmail's actual Subject field.
        Hydrates LIVE Subject from Chrome Gmail before targeted edits so manual user edits are NEVER lost."""
        with self._lock:
            t0 = time.perf_counter()
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}

            op_norm = (op or "set").strip().lower()
            if op_norm not in ("set", "replace_all", "clear", "clear_all"):
                self._hydrate_live_subject(hwnd, ctrl)

            res = edit_subject(
                self.session.subject,
                op=op,
                text=text,
                target=target,
                replacement=replacement,
                position=position,
                occurrence=occurrence,
                replace_all=replace_all,
            )
            if not res.get("ok"):
                return {
                    "ok": False,
                    "needs_clarification": bool(res.get("needs_clarification")),
                    "match_count": res.get("match_count", 0),
                    "error": res.get("error"),
                    "before": self.session.subject,
                }

            self.session.push_undo()
            after_subj = res["after"]
            ok_s, observed, err_s = self._sync_subject_to_gmail(hwnd, ctrl, after_subj)
            if not ok_s:
                return {"ok": False, "error": err_s, "observed": observed}
            self.session.subject = after_subj
            self.session.state = GmailComposeState.SUBJECT_VERIFIED if after_subj else GmailComposeState.SUBJECT_INPUT
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["subject_ms"] = ms
            return {
                "ok": True,
                "verified": True,
                "before": res["before"],
                "subject": after_subj,
                "elapsed_ms": ms,
                "message": f"Verified Gmail subject: '{after_subj}'." if after_subj else "Cleared Gmail subject.",
                "session": self.session.snapshot(),
            }

    def focus_body(self) -> dict[str, Any]:
        """Phase 4 Mode A: Focus the actual Gmail Message Body and wait for dictated content."""
        with self._lock:
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}
            body_f = ctrl.get("body_field")
            if not body_f:
                return {"ok": False, "error": "Could not locate Gmail's Message Body field."}
            self._click_real_control(body_f["rect"])
            time.sleep(0.06)
            self.session.state = GmailComposeState.BODY_INPUT
            return {
                "ok": True,
                "verified": True,
                "message": "Gmail email body is focused and ready. Tell me what you want to write.",
                "session": self.session.snapshot(),
            }

    def set_body(self, text: str) -> dict[str, Any]:
        return self.edit_body_field(op="set", text=text)

    def edit_body_field(
        self,
        *,
        op: str = "append",
        text: str = "",
        target: str = "",
        replacement: str = "",
        paragraph_index: Any = None,
        sentence_index: Any = None,
        char_position: Any = None,
        old_char: str = "",
        new_char: str = "",
        occurrence: Any = None,
        replace_all: bool = False,
        instruction: str = "",
        anchor: str = "",
    ) -> dict[str, Any]:
        """Phase 4 & 6: Exact word, sentence, paragraph, or character edit inside Gmail's body.
        Hydrates LIVE Body from Chrome Gmail before targeted edits so manual user typo fixes are NEVER overwritten!"""
        with self._lock:
            t0 = time.perf_counter()
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}

            op_norm = (op or "append").strip().lower()
            if op_norm not in ("set", "replace_all", "clear", "clear_all"):
                self._hydrate_live_body(hwnd, ctrl)

            res = apply_body_edit(
                self.session.body_html,
                op=op,
                text=text,
                target=target,
                replacement=replacement,
                paragraph_index=paragraph_index,
                sentence_index=sentence_index,
                char_position=char_position,
                old_char=old_char,
                new_char=new_char,
                occurrence=occurrence,
                replace_all=replace_all,
                instruction=instruction,
                anchor=anchor,
            )
            if not res.get("ok"):
                print(f"[GmailBrowser] FAIL edit_body_field op={op!r} target={target!r} err={res.get('error')!r}")
                return {
                    "ok": False,
                    "needs_clarification": bool(res.get("needs_clarification")),
                    "match_count": res.get("match_count", 0),
                    "error": res.get("error"),
                }

            self.session.push_undo()
            ok_s, observed, err_s = self._sync_body_to_gmail(hwnd, ctrl, res["html"], res["text"])
            if not ok_s:
                return {"ok": False, "error": err_s, "observed_preview": observed[:120]}
            self.session.body_html = res["html"]
            self.session.state = GmailComposeState.BODY_VERIFIED if res["text"] else GmailComposeState.BODY_INPUT
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["body_ms"] = ms
            return {
                "ok": True,
                "verified": True,
                "op": op,
                "elapsed_ms": ms,
                "body_length": len(res["text"]),
                "body_preview": res["text"][:260],
                "message": f"Updated and verified Gmail body ({op}).",
                "session": self.session.snapshot(),
            }

    def set_signature(self, *, sender_name: Optional[str] = None, sign_off: Optional[str] = None, remove: bool = False) -> dict[str, Any]:
        """Phase 4: Add, update, or remove signature & sign-off cleanly (preserving manual body edits)."""
        with self._lock:
            t0 = time.perf_counter()
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}
            self._hydrate_live_body(hwnd, ctrl)
            res = update_body_signature(
                self.session.body_html,
                sender_name=sender_name,
                sign_off=sign_off,
                remove=remove,
            )
            self.session.push_undo()
            ok_s, _, err_s = self._sync_body_to_gmail(hwnd, ctrl, res["html"], res["text"])
            if not ok_s:
                return {"ok": False, "error": err_s}
            self.session.body_html = res["html"]
            self.session.signature_name = "" if remove else str(res.get("sender_name") or "")
            self.session.sign_off = "" if remove else str(res.get("sign_off") or "")
            self.session.state = GmailComposeState.BODY_VERIFIED
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "ok": True,
                "verified": True,
                "elapsed_ms": ms,
                "message": "Removed signature from email." if remove else f"Updated signature ({self.session.sign_off} {self.session.signature_name}).",
                "session": self.session.snapshot(),
            }

    def generate_and_compose(
        self,
        *,
        purpose: str,
        to: str = "",
        recipient_name: str = "",
        tone: str = "auto",
        language: str = "English",
        signature_name: str = "",
        sign_off: str = "",
        include_subject: bool = True,
        extra_details: str = "",
        research: bool = False,
    ) -> dict[str, Any]:
        """Phase 4 Mode B & Phase 5: Generate a complete professional subject + multi-paragraph body & type into Gmail."""
        with self._lock:
            t0 = time.perf_counter()
            gen = generate_professional_email(
                purpose,
                recipient_name=recipient_name,
                tone=tone,
                language=language,
                signature_name=signature_name,
                sign_off=sign_off,
                include_subject=include_subject,
                extra_details=extra_details,
                research=research,
            )
            if not gen.get("ok"):
                return gen

            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}

            if to:
                # Preserve any manually typed recipient already present in Chrome Gmail unless To is empty!
                ctrl_live_rec = self._scan_gmail_controls(hwnd)
                live_rec = self._inspect_live_recipients(ctrl_live_rec)
                if not live_rec["has_any_recipient"]:
                    r_to = self.set_recipient(to)
                    if not r_to.get("ok"):
                        return r_to
                elif live_rec["emails"]:
                    self.session.recipients = list(live_rec["emails"])

            self.session.push_undo()
            if include_subject and gen.get("subject"):
                ok_sub, _, err_sub = self._sync_subject_to_gmail(hwnd, ctrl, gen["subject"])
                if not ok_sub:
                    return {"ok": False, "error": err_sub}
                self.session.subject = gen["subject"]

            ok_bod, _, err_bod = self._sync_body_to_gmail(hwnd, ctrl, gen["body_html"], gen["body"])
            if not ok_bod:
                return {"ok": False, "error": err_bod}
            self.session.body_html = gen["body_html"]
            self.session.signature_name = gen.get("signature_name", "")
            self.session.state = GmailComposeState.EMAIL_REVIEW
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["generate_and_compose_ms"] = ms
            return {
                "ok": True,
                "verified": True,
                "source": gen.get("source"),
                "tone": gen.get("tone"),
                "subject": self.session.subject,
                "body": gen["body"],
                "elapsed_ms": ms,
                "message": f"Generated and verified the email in Gmail (Subject: '{self.session.subject}'). Ready for your review, formatting, draft saving, or sending.",
                "session": self.session.snapshot(),
            }

    def format_body(
        self,
        *,
        format_type: str,
        value: str = "",
        target: str = "",
        paragraph_index: Any = None,
        url: str = "",
        scope: str = "",
        instruction: str = "",
    ) -> dict[str, Any]:
        """Phase 7: Apply Gmail-supported rich formatting to a specific word, heading, paragraph, or body."""
        with self._lock:
            t0 = time.perf_counter()
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}
            self._hydrate_live_body(hwnd, ctrl)
            res = apply_body_formatting(
                self.session.body_html,
                format_type=format_type,
                value=value,
                target=target,
                paragraph_index=paragraph_index,
                url=url,
                scope=scope,
                instruction=instruction,
            )
            if not res.get("ok"):
                print(f"[GmailBrowser] FAIL format_body fmt={format_type!r} val={value!r} target={target!r} err={res.get('error')!r}")
                return res

            self.session.push_undo()
            ok_s, _, err_s = self._sync_body_to_gmail(hwnd, ctrl, res["html"], res["text"])
            if not ok_s:
                return {"ok": False, "error": err_s}
            self.session.body_html = res["html"]
            self.session.state = GmailComposeState.EMAIL_REVIEW
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["format_ms"] = ms
            eff_target = str(res.get("target") or target or "").strip()
            target_desc = f" to '{eff_target}'" if eff_target else (f" to paragraph {paragraph_index}" if paragraph_index is not None else "")
            return {
                "ok": True,
                "verified": True,
                "format": res.get("format", format_type),
                "target": eff_target,
                "elapsed_ms": ms,
                "message": f"Applied {format_type}{(' (' + value + ')') if value else ''}{target_desc} in Gmail and verified.",
                "session": self.session.snapshot(),
            }

    def undo_or_redo(self, *, redo: bool = False) -> dict[str, Any]:
        """Phase 6: Undo or redo the last compose edit and re-sync ONLY fields that actually changed
        (never overwrites a manually typed recipient in Gmail!)."""
        with self._lock:
            prev_rec = list(self.session.recipients)
            prev_sub = self.session.subject
            prev_bod = self.session.body_html
            ok_u = self.session.redo() if redo else self.session.undo()
            if not ok_u:
                return {"ok": False, "error": f"Nothing to {'redo' if redo else 'undo'} in the current email."}
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}
            if self.session.recipients != prev_rec and self.session.recipients:
                self._sync_recipients_to_gmail(hwnd, ctrl, self.session.recipients)
            if self.session.subject != prev_sub:
                self._sync_subject_to_gmail(hwnd, ctrl, self.session.subject)
            if self.session.body_html != prev_bod:
                self._sync_body_to_gmail(hwnd, ctrl, self.session.body_html, self.session.body_text)
            return {
                "ok": True,
                "verified": True,
                "message": f"{'Redid' if redo else 'Undid'} the last email edit and synced Gmail.",
                "session": self.session.snapshot(),
            }

    def save_draft(self) -> dict[str, Any]:
        """Phase 8: Allow Gmail to save the draft, close compose cleanly, and verify without sending."""
        with self._lock:
            t0 = time.perf_counter()
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "error": err_c}

            self.session.state = GmailComposeState.DRAFT_SAVING
            # Wait dynamically for Gmail's autosave ("Draft saved" indicator or 1.4s settle)
            draft_ui_seen = False
            deadline = time.monotonic() + 3.2
            while time.monotonic() < deadline:
                ctrl_chk = self._scan_gmail_controls(hwnd)
                if ctrl_chk.get("draft_saved_indicator"):
                    draft_ui_seen = True
                    break
                time.sleep(0.25)

            # Click Gmail's actual "Save & close" button
            ctrl_now = self._scan_gmail_controls(hwnd)
            close_btn = ctrl_now.get("save_close_btn")
            if close_btn:
                self._click_real_control(close_btn["rect"])
            else:
                # Safe fallback: Esc only closes when focused outside menus; try scanning once more
                return {"ok": False, "error": "Could not locate Gmail's 'Save & close' button. Your draft remains open in Gmail."}

            # Verify compose dialog closed cleanly
            closed_ok = False
            close_deadline = time.monotonic() + 3.5
            while time.monotonic() < close_deadline:
                time.sleep(0.2)
                if not self._scan_gmail_controls(hwnd).get("dialog_open"):
                    closed_ok = True
                    break

            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["draft_ms"] = ms
            saved_snapshot = self.session.snapshot()
            if closed_ok:
                self.session.state = GmailComposeState.DRAFT_SAVED
                self.session.reset()
                return {
                    "ok": True,
                    "verified": True,
                    "sent": False,
                    "mode": "gmail_browser_ui_only",
                    "draft_ui_seen": draft_ui_seen,
                    "elapsed_ms": ms,
                    "message": "Email saved as a Gmail draft directly in Chrome and compose window closed (NOT sent).",
                    "saved_email": saved_snapshot,
                }
            return {
                "ok": False,
                "verified": False,
                "error": "Clicked Save & close, but the Gmail compose window is still open.",
            }

    def send_email(self, *, confirmed: bool = True, send_action_id: str = "") -> dict[str, Any]:
        """Mode B (Pure Chrome Gmail UI): Click Gmail's real blue Send button directly in Chrome!

        CRITICAL MANUAL-EDIT PRESERVATION RULE:
          NEVER overwrite, clear, or re-sync the live To, Subject, or Body fields from cached session
          memory before sending! Whatever the user manually typed or edited in Chrome Gmail is
          100% authoritative and is sent AS-IS.
        """
        with self._lock:
            t0 = time.perf_counter()
            ok_c, hwnd, ctrl, err_c = self._ensure_compose_open(focus_to=False)
            if not ok_c:
                return {"ok": False, "verified": False, "error": err_c}

            # Full live control scan of the open compose dialog (read-only!)
            ctrl = self._scan_gmail_controls(hwnd)
            live_rec = self._inspect_live_recipients(ctrl)

            # If user manually typed an email into the To input box and hasn't pressed Enter yet,
            # ONLY commit their exact typed text with Enter — NEVER clear, delete, or overwrite it!
            if not live_rec["chips"] and live_rec["has_uncommitted_text"] and ctrl.get("to_field"):
                tf_r = ctrl["to_field"]["rect"]
                self.inp.click(int(tf_r["right"] - min(18, max(6, tf_r["width"] // 8))), int(tf_r["cy"]))
                time.sleep(0.05)
                self.inp.press_key("enter")
                time.sleep(0.18)
                ctrl = self._scan_gmail_controls(hwnd)
                live_rec = self._inspect_live_recipients(ctrl)

            # Only refuse Send if Gmail's To field is genuinely empty (never auto-overwrite from stale session!)
            if not live_rec["has_any_recipient"]:
                return {
                    "ok": False,
                    "verified": False,
                    "error": "Cannot send: Gmail's To field is currently empty. Please type a recipient email address first.",
                }

            act_id = send_action_id or self.session.pending_send_action_id or f"gbs_{uuid.uuid4().hex[:10]}"
            if act_id in self.session.sent_action_ids:
                return {
                    "ok": True,
                    "verified": True,
                    "verified_sent": True,
                    "already_sent": True,
                    "message": "This composed Gmail message was already sent and verified.",
                }

            # Always prefer LIVE Gmail recipient & subject for reporting (never stale cached typo!)
            to_joined = (
                ", ".join(live_rec["emails"])
                if live_rec["emails"]
                else (
                    ", ".join(live_rec["chips"] or live_rec["collapsed"])
                    if (live_rec["chips"] or live_rec["collapsed"])
                    else "the recipient entered in Gmail"
                )
            )
            subj_sent = (ctrl.get("subject_value") or "").strip() or self.session.subject

            if DRY_RUN_SEND:
                self.session.sent_action_ids.add(act_id)
                self.session.state = GmailComposeState.SEND_COMPLETED
                self.session.reset()
                return {
                    "ok": True,
                    "verified": True,
                    "verified_sent": True,
                    "dry_run": True,
                    "mode": "gmail_browser_ui_only",
                    "to": to_joined,
                    "message": f"[DRY_RUN] Clicked real Gmail Send button in Chrome for {to_joined}.",
                }

            send_btn = ctrl.get("send_btn")
            if send_btn:
                self._click_real_control(send_btn["rect"])
            else:
                body_f = ctrl.get("body_field")
                if not body_f:
                    return {"ok": False, "verified": False, "error": "Could not locate Gmail's blue Send button."}
                self._click_real_control(body_f["rect"])
                time.sleep(0.06)
                self.inp.hotkey(["ctrl", "enter"])

            # Pure Chrome Gmail UI verification (NO Gmail API calls in Mode B!)
            ui_dialog_closed = False
            ui_sent_toast = False
            deadline = time.monotonic() + 6.5
            while time.monotonic() < deadline:
                time.sleep(0.25)
                chk = self._scan_gmail_controls(hwnd)
                if chk.get("message_sent_toast"):
                    ui_sent_toast = True
                if not chk.get("dialog_open"):
                    ui_dialog_closed = True
                    break

            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.session.stage_timings_ms["send_ms"] = ms
            verified = bool(ui_dialog_closed or ui_sent_toast)

            if verified:
                self.session.sent_action_ids.add(act_id)
                self.session.state = GmailComposeState.SEND_COMPLETED
                self.session.reset()
                return {
                    "ok": True,
                    "verified": True,
                    "verified_sent": True,
                    "mode": "gmail_browser_ui_only",
                    "to": to_joined,
                    "subject": subj_sent,
                    "verification": {
                        "ui_dialog_closed": ui_dialog_closed,
                        "ui_sent_toast": ui_sent_toast,
                    },
                    "elapsed_ms": ms,
                    "message": f"Clicked Send in Chrome Gmail and verified delivery to {to_joined}.",
                }
            return {
                "ok": False,
                "verified": False,
                "verified_sent": False,
                "elapsed_ms": ms,
                "error": "Clicked Send in Chrome Gmail, but the compose window did not close (check if Gmail showed a recipient or subject warning).",
            }

    def cancel_compose_send(self, *, keep_as_draft: bool = False) -> dict[str, Any]:
        """Phase 8: Cancel pending send without sending; optionally save as draft."""
        with self._lock:
            self.session.pending_send_action_id = ""
            if keep_as_draft:
                return self.save_draft()
            self.session.state = GmailComposeState.EMAIL_REVIEW
            return {
                "ok": True,
                "cancelled": True,
                "sent": False,
                "chip_removed": False,
                "message": (
                    "Cancelled pending send only — did NOT remove any recipient email chip and did NOT close the Compose window. "
                    "To remove a recipient email chip by clicking its 'x' icon, call action='clear_recipient'."
                ),
                "session": self.session.snapshot(),
            }

    # ── Unified MCP Dispatcher ───────────────────────────────────────────────

    def dispatch(self, args: dict[str, Any]) -> dict[str, Any]:
        # Extract recipient email from ANY parameter alias Gemini Live might choose
        def _resolve_recipient_arg() -> str:
            for k in ("to", "recipient_name", "recipient", "email", "email_address", "address", "value", "text", "replacement"):
                v = str(args.get(k) or "").strip()
                if v:
                    return v
            return ""

        _FORMAT_TOKENS = {
            "bold", "italic", "italics", "underline", "underlined", "strikethrough", "strike",
            "font_family", "font_style", "font_name", "font", "typeface", "font_size", "text_size", "size",
            "text_color", "font_color", "color", "colour", "font_colour", "text_colour",
            "highlight", "highlight_color", "background_color", "bg_color",
            "align", "align_left", "align_center", "align_right",
            "bullet_list", "bulleted_list", "numbered_list", "ordered_list",
            "indent", "outdent", "uppercase", "lowercase", "sentence_case", "clear_formatting",
        }
        raw_act = args.get("action") or args.get("operation")
        if not raw_act:
            _eo_hint = str(args.get("edit_op") or args.get("op") or "").strip().lower().replace("-", "_").replace(" ", "_")
            txt_arg = str(args.get("text") or "").strip()
            has_to = bool(
                args.get("to")
                or args.get("email")
                or args.get("email_address")
                or args.get("recipient")
                or args.get("address")
                or any("@" in str(args.get(k) or "") for k in ("recipient_name", "value", "replacement", "text"))
            )
            has_sub = bool(args.get("subject"))
            has_bod = bool(args.get("body"))
            has_edit = bool(args.get("target") or args.get("old_text") or args.get("old_char") or args.get("position") is not None)

            if _eo_hint in (
                "remove_recipient", "remove_recipients",
                "clear_recipient", "clear_recipients",
                "delete_recipient", "delete_recipients",
                "replace_recipient", "replace_recipients",
                "edit_recipient", "fix_recipient", "correct_recipient",
                "clear_bar", "clear_to", "clear_to_field",
                "remove_email", "delete_email", "clear_email",
                "set_subject", "replace_subject", "update_subject",
                "change_subject", "edit_subject", "rewrite_subject",
                "clear_subject", "remove_subject", "delete_subject",
            ):
                raw_act = _eo_hint
            elif _eo_hint in ("clear", "clear_all", "remove", "remove_all", "delete") and (
                "recipient_index" in args or self.session.state in (GmailComposeState.RECIPIENT_INPUT, GmailComposeState.RECIPIENT_VERIFIED)
            ):
                raw_act = "remove_recipient"
            elif _eo_hint in _FORMAT_TOKENS or _eo_hint in ("format_text", "style_text", "format_body"):
                raw_act = "format_body"
            elif _eo_hint in ("send", "send_email", "send_mail", "send_now"):
                raw_act = "send"
            elif args.get("purpose") and not has_bod:
                raw_act = "generate_email"
            elif args.get("format_type") or args.get("format") or args.get("color") or args.get("font"):
                raw_act = "format_body"
            elif has_edit:
                # Route omitted-action edits to the active field (fall through to body if target is in body/multiline!)
                t_val = str(args.get("target") or args.get("old_text") or "")
                r_val = str(args.get("replacement") or args.get("value") or "")
                t_low = t_val.strip().lower()
                in_subj = bool(t_low and t_low in (self.session.subject or "").lower())
                in_body = bool(t_low and t_low in (self.session.body_text or "").lower())
                if "@" in t_val or "@" in r_val or (
                    self.session.state in (GmailComposeState.RECIPIENT_INPUT, GmailComposeState.RECIPIENT_VERIFIED)
                    and not in_body
                    and not in_subj
                ):
                    raw_act = "edit_recipient"
                elif (
                    (in_subj and not in_body and "\\n" not in txt_arg and "\n" not in txt_arg)
                    or (
                        self.session.state in (GmailComposeState.SUBJECT_INPUT, GmailComposeState.SUBJECT_VERIFIED)
                        and (in_subj or (not in_body and "\\n" not in txt_arg and "\n" not in txt_arg))
                    )
                ):
                    raw_act = "edit_subject"
                else:
                    raw_act = "edit_body"
            elif _eo_hint in ("replace_word", "replace_text", "replace_substring", "replace", "change", "correct_spelling", "fix_spelling"):
                # Never fall through to 'status' (which returns ok=True and makes ULTRON lie!)
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "error": f"Cannot perform '{_eo_hint}' without target text or replacement value.",
                }
            elif ("recipient_index" in args) and not (has_to or has_sub or has_bod or txt_arg or args.get("instruction") or _eo_hint):
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "error": "Missing action/edit_op for recipient_index — specify action='clear_recipient' to remove or action='edit_recipient' with target/replacement to edit.",
                }
            elif _eo_hint and not (has_to or has_sub or has_bod or txt_arg or args.get("instruction")):
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "error": f"Cannot perform edit_op='{_eo_hint}' without action, target, or replacement.",
                }
            elif has_to and not has_sub and not has_bod:
                raw_act = "set_recipient"
            elif has_sub and not has_to and not has_bod:
                raw_act = "set_subject"
            elif has_bod and not has_to and not has_sub:
                raw_act = "set_body"
            elif txt_arg:
                # Smart state-aware routing when Gemini Live omits `action` and passes `text="..."`!
                if re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", txt_arg):
                    raw_act = "set_recipient"
                elif self.session.state == GmailComposeState.BODY_INPUT or len(txt_arg) > 100 or "\n" in txt_arg:
                    raw_act = "append_body" if self.session.body_text else "set_body"
                elif not self.session.subject:
                    raw_act = "set_subject"
                else:
                    raw_act = "append_body" if self.session.body_text else "set_body"
            elif any(args.get(k) for k in ("to", "subject", "body")):
                raw_act = "open_and_compose"
            else:
                # Never silently return ok=True on empty args (e.g. {} or {'app': 'chrome'}) — Gemini Live
                # misreads that as a completed chip removal! Explicit action='status'|'review' still returns ok=True.
                return {
                    "ok": False,
                    "status_only": True,
                    "changed": False,
                    "needs_clarification": True,
                    "session": self.session.snapshot(),
                    "error": (
                        "No action specified — NO change or recipient removal was performed. "
                        "Pass action='clear_recipient' to click the recipient chip's 'x' icon and remove it, "
                        "'open_and_compose' to open Gmail Compose, 'send' to click Send, or 'status' to inspect."
                    ),
                }
        action = str(raw_act).strip().lower().replace("-", "_").replace(" ", "_")

        if action in ("open", "open_gmail", "compose", "open_and_compose", "new_email"):
            to_init = str(args.get("to") or args.get("email") or args.get("email_address") or "")
            if not to_init:
                for _tk in ("recipient_name", "value", "replacement"):
                    _tv = str(args.get(_tk) or "").strip()
                    if "@" in _tv:
                        to_init = _tv
                        break
            return self.open_and_compose(
                to=to_init,
                subject=str(args.get("subject") or ""),
                body=str(args.get("body") or ""),
            )
        if action in ("set_recipient", "add_recipient"):
            return self.set_recipient(_resolve_recipient_arg(), add=(action == "add_recipient"))
        # Handle Gemini Live emitting operation='delete_text'|'remove_text'|'clear_text'|'erase_text'
        if action in ("delete_text", "remove_text", "clear_text", "erase_text"):
            _dt_val = str(args.get("target") or args.get("old_text") or args.get("text") or "").strip()
            _is_rec_del = (
                "@" in _dt_val
                or "recipient_index" in args
                or self.session.state in (GmailComposeState.RECIPIENT_INPUT, GmailComposeState.RECIPIENT_VERIFIED)
                or not self.session.body_text
            )
            if _is_rec_del:
                return self.edit_recipient_field(
                    op="clear",
                    old_text=_dt_val if "@" in _dt_val else "",
                    instruction=str(args.get("instruction") or ""),
                    recipient_index=int(args.get("recipient_index") or 1),
                )
            return self.edit_body_field(op="delete_word", target=_dt_val, instruction=str(args.get("instruction") or ""))
        if action in (
            "edit_recipient", "replace_recipient", "replace_recipients",
            "clear_recipient", "clear_recipients",
            "delete_recipient", "delete_recipients",
            "remove_recipient", "remove_recipients",
            "fix_recipient", "correct_recipient",
            "clear_bar", "clear_to", "clear_to_field",
            "remove_email", "delete_email", "clear_email",
            "remove_chip", "delete_chip", "clear_chip",
            "click_cross", "click_remove", "remove_to", "delete_to",
        ):
            req_rec_op = str(args.get("edit_op") or args.get("op") or "").strip().lower()
            _is_clr_act = action in (
                "clear_recipient", "clear_recipients",
                "delete_recipient", "delete_recipients",
                "remove_recipient", "remove_recipients",
                "clear_bar", "clear_to", "clear_to_field",
                "remove_email", "delete_email", "clear_email",
                "remove_chip", "delete_chip", "clear_chip",
                "click_cross", "click_remove", "remove_to", "delete_to",
            )
            tgt_rec = str(args.get("target") or args.get("old_text") or (args.get("text") if _is_clr_act else "") or "").strip()
            new_val = str(
                args.get("to")
                or args.get("replacement")
                or args.get("value")
                or args.get("email")
                or (args.get("recipient_name") if "@" in str(args.get("recipient_name") or "") else "")
                or ""
            ).strip()
            no_partial_edit = not (args.get("old_char") or args.get("position") is not None)
            no_rec_target = not any(args.get(k) for k in ("target", "old_text", "old_char", "position", "instruction"))
            _generic_rec_tgt = tgt_rec.lower() in ("", "to", "recipient", "recipients", "to field", "email", "mail", "all", "chip", "cross")
            _is_full_rec_tgt = _generic_rec_tgt or ("@" in tgt_rec)
            # Full clear when user invokes remove/clear/delete/replace_recipient with NO replacement and generic/full-email target!
            is_clr = (
                (action in (
                    "clear_recipient", "clear_recipients",
                    "delete_recipient", "delete_recipients",
                    "remove_recipient", "remove_recipients",
                    "replace_recipient", "replace_recipients",
                    "clear_bar", "clear_to", "clear_to_field",
                    "remove_email", "delete_email", "clear_email",
                    "remove_chip", "delete_chip", "clear_chip",
                    "click_cross", "click_remove", "remove_to", "delete_to",
                ) and no_partial_edit and (not new_val) and _is_full_rec_tgt)
                or (req_rec_op in (
                    "clear", "clear_all", "remove", "delete", "remove_all",
                    "clear_recipients", "remove_recipients", "delete_recipients",
                    "replace_recipient", "replace_recipients",
                ) and no_partial_edit and (not new_val) and _is_full_rec_tgt)
                or (req_rec_op == "replace_all" and not new_val and no_rec_target)
            )
            return self.edit_recipient_field(
                op="clear" if is_clr else (
                    "set" if (action in ("replace_recipient", "replace_recipients") and new_val and _is_full_rec_tgt) else (req_rec_op or "auto")
                ),
                instruction=str(args.get("instruction") or ""),
                new_value=new_val,
                position=args.get("position"),
                old_char=str(args.get("old_char") or ""),
                new_char=str(args.get("new_char") or ""),
                old_text="" if _generic_rec_tgt else tgt_rec,
                new_text=str(args.get("text") or args.get("new_text") or ""),
                recipient_index=int(args.get("recipient_index") or 1),
            )
        if action in (
            "set_subject", "replace_subject", "update_subject",
            "change_subject", "edit_subject", "rewrite_subject",
            "clear_subject", "remove_subject", "delete_subject",
        ):
            if action in ("clear_subject", "remove_subject", "delete_subject"):
                _subj_op = "clear"
            elif action in ("set_subject", "replace_subject", "update_subject", "change_subject", "rewrite_subject"):
                _subj_op = "set"
            else:
                _subj_op = str(args.get("edit_op") or args.get("op") or "replace_word")
            return self.edit_subject_field(
                op=_subj_op,
                text=str(args.get("subject") or args.get("text") or ""),
                target=str(args.get("target") or ""),
                replacement=str(args.get("replacement") or args.get("value") or ""),
                position=args.get("position"),
                occurrence=args.get("occurrence"),
                replace_all=bool(args.get("replace_all", False)),
            )
        if action == "focus_body":
            return self.focus_body()
        if action in ("set_body", "append_body", "edit_body", "clear_body", "replace_text", "correct_text", "fix_text"):
            # Accept edit_op, op, OR operation (Gemini Live frequently sends action='edit_body', operation='append'|'replace_all')
            req_op = str(args.get("edit_op") or args.get("op") or (args.get("operation") if args.get("action") else "") or "").strip().lower().replace("-", "_").replace(" ", "_")
            # Graceful rescue if LLM passed old_char/new_char as whole-word target/replacement (e.g. 'Das' -> 'Hari')
            tgt_arg = str(args.get("target") or args.get("old_text") or "")
            repl_arg = str(args.get("replacement") or args.get("value") or "")
            oc_arg = str(args.get("old_char") or "")
            nc_arg = str(args.get("new_char") or "")
            if not tgt_arg and len(oc_arg) > 1:
                tgt_arg = oc_arg
                oc_arg = ""
            if not repl_arg and len(nc_arg) > 1 and not oc_arg:
                repl_arg = nc_arg
                nc_arg = ""
            # Clean literal escaped '\\n' sequences occasionally emitted by Gemini Live
            body_txt = str(args.get("body") or args.get("text") or "")
            if "\\n" in body_txt and "\n" not in body_txt:
                body_txt = body_txt.replace("\\n", "\n")
            # Graceful rescue if LLM passed action='edit_body' with edit_op='edit_recipient' or '@' in target/replacement
            if req_op in ("edit_recipient", "correct_recipient", "fix_recipient") or (
                action in ("replace_text", "correct_text", "fix_text")
                and ("@" in tgt_arg or "@" in repl_arg)
            ):
                return self.edit_recipient_field(
                    op="auto",
                    instruction=str(args.get("instruction") or ""),
                    new_value=str(args.get("to") or repl_arg or ""),
                    position=args.get("position"),
                    old_char=oc_arg,
                    new_char=nc_arg,
                    old_text=tgt_arg,
                    new_text=body_txt,
                )
            # Redirect formatting ops if Gemini Live passed action='edit_body' with edit_op='bold'|'text_color'|'font_family'...
            if req_op in _FORMAT_TOKENS:
                _f_fmt = str(args.get("format_type") or args.get("format") or req_op).strip()
                _f_val = str(args.get("value") or args.get("color") or args.get("font") or args.get("size") or repl_arg or "").strip()
                _f_tgt = str(
                    tgt_arg
                    or args.get("text")
                    or args.get("phrase")
                    or args.get("word")
                    or args.get("words")
                    or args.get("old_text")
                    or ""
                ).strip()
                _BINARY_STYLES = {"bold", "b", "italic", "italics", "i", "underline", "underlined", "u", "strikethrough", "strike", "uppercase", "lowercase", "sentence_case"}
                _STYLE_WORDS = _BINARY_STYLES | {"clear_formatting", "normal"}
                if (not _f_tgt) and (_f_fmt.lower().replace(" ", "_").replace("-", "_") in _BINARY_STYLES) and _f_val and (_f_val.lower().replace(" ", "_").replace("-", "_") not in _STYLE_WORDS):
                    _f_tgt = _f_val
                    _f_val = ""
                return self.format_body(
                    format_type=_f_fmt,
                    value=_f_val,
                    target=_f_tgt,
                    paragraph_index=args.get("paragraph_index"),
                    url=str(args.get("url") or ""),
                    scope=str(args.get("scope") or ""),
                    instruction=str(args.get("instruction") or ""),
                )
            op_map = {"set_body": "set", "append_body": "append", "clear_body": "clear_all"}
            return self.edit_body_field(
                op=op_map.get(action, req_op or "replace_word"),
                text=body_txt,
                target=tgt_arg,
                replacement=repl_arg,
                paragraph_index=args.get("paragraph_index"),
                sentence_index=args.get("sentence_index"),
                char_position=args.get("position") if args.get("position") is not None else args.get("char_position"),
                old_char=oc_arg,
                new_char=nc_arg,
                occurrence=args.get("occurrence"),
                replace_all=bool(args.get("replace_all", False)),
                instruction=str(args.get("instruction") or ""),
                anchor=str(args.get("anchor") or args.get("context") or ""),
            )
        if action in ("set_signature", "remove_signature"):
            return self.set_signature(
                sender_name=args.get("signature_name") if "signature_name" in args else args.get("sender_name"),
                sign_off=args.get("sign_off"),
                remove=(action == "remove_signature"),
            )
        if action in ("generate", "generate_email", "generate_and_compose"):
            return self.generate_and_compose(
                purpose=str(args.get("purpose") or args.get("instruction") or args.get("prompt") or args.get("body") or args.get("text") or ""),
                to=str(args.get("to") or ""),
                recipient_name=str(args.get("recipient_name") or ""),
                tone=str(args.get("tone") or "auto"),
                language=str(args.get("language") or "English"),
                signature_name=str(args.get("signature_name") or args.get("sender_name") or ""),
                sign_off=str(args.get("sign_off") or ""),
                include_subject=bool(args.get("include_subject", True)),
                extra_details=str(args.get("extra_details") or ""),
                research=bool(args.get("research", False)),
            )
        if action in (
            "format", "format_body", "format_text", "style_text", "apply_format",
            "set_font", "change_font", "set_color", "change_color", "set_size",
        ) or action in _FORMAT_TOKENS:
            _fmt_type = str(
                args.get("format_type")
                or args.get("format")
                or (args.get("edit_op") if str(args.get("edit_op") or "").strip().lower().replace("-", "_").replace(" ", "_") in _FORMAT_TOKENS else "")
                or (action if action in _FORMAT_TOKENS else "")
                or ("font_family" if action in ("set_font", "change_font") or args.get("font") else "")
                or ("text_color" if action in ("set_color", "change_color") or args.get("color") else "")
                or ("font_size" if action == "set_size" or args.get("size") else "")
                or ""
            ).strip()
            _f_val = str(args.get("value") or args.get("color") or args.get("font") or args.get("size") or "").strip()
            _f_tgt = str(
                args.get("target")
                or args.get("text")
                or args.get("phrase")
                or args.get("word")
                or args.get("words")
                or args.get("old_text")
                or ""
            ).strip()
            _BINARY_STYLES = {"bold", "b", "italic", "italics", "i", "underline", "underlined", "u", "strikethrough", "strike", "uppercase", "lowercase", "sentence_case"}
            _STYLE_WORDS = _BINARY_STYLES | {"clear_formatting", "normal"}
            if (not _f_tgt) and (_fmt_type.lower().replace(" ", "_").replace("-", "_") in _BINARY_STYLES) and _f_val and (_f_val.lower().replace(" ", "_").replace("-", "_") not in _STYLE_WORDS):
                _f_tgt = _f_val
                _f_val = ""
            return self.format_body(
                format_type=_fmt_type,
                value=_f_val,
                target=_f_tgt,
                paragraph_index=args.get("paragraph_index"),
                url=str(args.get("url") or ""),
                scope=str(args.get("scope") or ""),
                instruction=str(args.get("instruction") or ""),
            )
        if action in ("undo", "revoke"):
            return self.undo_or_redo(redo=False)
        if action == "redo":
            return self.undo_or_redo(redo=True)
        if action in ("save_draft", "draft"):
            return self.save_draft()
        if action in ("send", "send_email", "send_mail", "send_now", "send_message", "send_this_email", "send_the_email", "click_send", "send_as_is"):
            return self.send_email(
                confirmed=True,
                send_action_id=str(args.get("send_action_id") or ""),
            )
        if action in ("cancel", "cancel_send"):
            return self.cancel_compose_send(keep_as_draft=bool(args.get("keep_as_draft", False)))
        if action in ("wait", "pause", "manual_input", "keep_manual", "keep_manual_recipient"):
            # Clear stale cached recipient when user says they will type manually so it can NEVER overwrite!
            self.session.recipients = []
            return {"ok": True, "message": "Understood — leaving Gmail untouched for your manual input.", "session": self.session.snapshot()}
        if action in ("review", "status"):
            return {
                "ok": True,
                "session": self.session.snapshot(),
                "full_body": self.session.body_text,
            }
        if "," in action or "_or_" in action:
            return {
                "ok": False,
                "needs_clarification": True,
                "error": (
                    f"Invalid composite action '{action}'. Retry with ONE exact action: "
                    "'send' (to click Gmail's Send button), 'open_and_compose', 'set_recipient', 'edit_recipient', "
                    "'clear_recipient', 'set_subject', 'edit_subject', 'set_body', 'append_body', 'edit_body', "
                    "'generate_email', 'format_body', 'save_draft', or 'cancel'."
                ),
            }
        return {"ok": False, "error": f"Unsupported gmail_browser_control action '{action}'."}


_AGENT_INSTANCE: Optional[GmailBrowserAgent] = None
_AGENT_LOCK = threading.Lock()


def get_gmail_browser_agent() -> GmailBrowserAgent:
    global _AGENT_INSTANCE
    with _AGENT_LOCK:
        if _AGENT_INSTANCE is None:
            _AGENT_INSTANCE = GmailBrowserAgent()
        return _AGENT_INSTANCE
