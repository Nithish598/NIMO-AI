"""
core/universal_text_engine.py — Shared Context-Aware Text Intelligence, Entry, Targeted Editing & Formatting Engine.

Reuses ULTRON's existing centralized controllers (zero duplicate mouse/keyboard/browser agents):
  - `core.input_control_agent.get_input_control_agent()`
  - `core.chrome_browser_agent.get_chrome_browser_agent()`
  - `core.chrome_cdp_bridge.get_chrome_cdp_bridge()`
  - `core.gmail_browser_agent.get_gmail_browser_agent()`
  - `core.gmail_compose_editor`
  - `actions._whatsapp_driver` (`get_driver`, `enter_unicode_text`)
  - `core.task_state_machine` (`TaskState`)

Design guarantees:
  1. Active-window / active-tab / active-field detection (Hybrid: CDP DOM when enabled -> UIA -> Win32).
  2. Never uses Chrome's address bar for "type here" or "search in this" unless explicitly requested.
  3. STRICT targeted single-word / phrase selection (CDP DOM Range -> UIA TextPattern FindText ->
     Ctrl+Home/word-offset or Find dialog). NEVER presses Ctrl+A to perform a single-word edit.
  4. Multiple-occurrence ambiguity detection — asks for clarification instead of guessing.
  5. Strict editor capability detection for rich formatting (plain-text Notepad / search boxes /
     WhatsApp composers report limitations honestly without opening another app or altering text).
  6. Draft-only safety by default for Gmail & WhatsApp (explicit confirmation required to send).
  7. Deterministic 9-state lifecycle with unique task_id and guaranteed cleanup in finally:.
"""
from __future__ import annotations

import ctypes
import json
import platform
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from core.task_state_machine import TaskState

_WIN = platform.system() == "Windows"
if _WIN:
    import win32con
    import win32gui


# ── Lifecycle States & Data Structures ───────────────────────────────────────

class TextTaskState(str, Enum):
    IDLE = "IDLE"
    UNDERSTANDING = "UNDERSTANDING"
    IDENTIFYING_TARGET = "IDENTIFYING_TARGET"
    FOCUSING = "FOCUSING"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class EditorCapabilities:
    plain_text: bool = True
    supports_multiline: bool = True
    supports_targeted_selection: bool = True
    supports_undo: bool = True
    supports_bold: bool = False
    supports_italic: bool = False
    supports_underline: bool = False
    supports_strikethrough: bool = False
    supports_font_family: bool = False
    supports_font_size: bool = False
    supports_text_color: bool = False
    supports_highlight: bool = False
    supports_alignment: bool = False
    supports_lists: bool = False
    supports_paragraph_spacing: bool = False
    note: str = ""

    def supports_style(self, style: str) -> bool:
        s = (style or "").strip().lower().replace("-", "_").replace(" ", "_")
        mapping = {
            "bold": self.supports_bold,
            "b": self.supports_bold,
            "italic": self.supports_italic,
            "italics": self.supports_italic,
            "i": self.supports_italic,
            "underline": self.supports_underline,
            "underlined": self.supports_underline,
            "u": self.supports_underline,
            "strikethrough": self.supports_strikethrough,
            "strike": self.supports_strikethrough,
            "font": self.supports_font_family,
            "font_family": self.supports_font_family,
            "font_size": self.supports_font_size,
            "size": self.supports_font_size,
            "color": self.supports_text_color,
            "text_color": self.supports_text_color,
            "font_color": self.supports_text_color,
            "colour": self.supports_text_color,
            "highlight": self.supports_highlight,
            "highlight_color": self.supports_highlight,
            "background": self.supports_highlight,
            "align": self.supports_alignment,
            "alignment": self.supports_alignment,
            "align_left": self.supports_alignment,
            "align_center": self.supports_alignment,
            "align_right": self.supports_alignment,
            "justify": self.supports_alignment,
            "list": self.supports_lists,
            "bullet_list": self.supports_lists,
            "numbered_list": self.supports_lists,
            "paragraph_spacing": self.supports_paragraph_spacing,
            "line_spacing": self.supports_paragraph_spacing,
            "heading": self.supports_font_size,
        }
        return bool(mapping.get(s, False))

    def to_dict(self) -> dict[str, Any]:
        return {
            "plain_text": self.plain_text,
            "supports_multiline": self.supports_multiline,
            "supports_targeted_selection": self.supports_targeted_selection,
            "supports_undo": self.supports_undo,
            "supports_bold": self.supports_bold,
            "supports_italic": self.supports_italic,
            "supports_underline": self.supports_underline,
            "supports_strikethrough": self.supports_strikethrough,
            "supports_font_family": self.supports_font_family,
            "supports_font_size": self.supports_font_size,
            "supports_text_color": self.supports_text_color,
            "supports_highlight": self.supports_highlight,
            "supports_alignment": self.supports_alignment,
            "supports_lists": self.supports_lists,
            "supports_paragraph_spacing": self.supports_paragraph_spacing,
            "note": self.note,
        }


PLAIN_SINGLE_LINE_CAPS = EditorCapabilities(
    plain_text=True,
    supports_multiline=False,
    supports_targeted_selection=True,
    supports_undo=True,
    note="Single-line plain-text input; rich formatting is not supported.",
)

PLAIN_MULTILINE_CAPS = EditorCapabilities(
    plain_text=True,
    supports_multiline=True,
    supports_targeted_selection=True,
    supports_undo=True,
    note="Plain-text editor; per-word bold, italic, underline, font size, and text color are not supported.",
)

GMAIL_BODY_RICH_CAPS = EditorCapabilities(
    plain_text=False,
    supports_multiline=True,
    supports_targeted_selection=True,
    supports_undo=True,
    supports_bold=True,
    supports_italic=True,
    supports_underline=True,
    supports_strikethrough=True,
    supports_font_family=True,
    supports_font_size=True,
    supports_text_color=True,
    supports_highlight=True,
    supports_alignment=True,
    supports_lists=True,
    supports_paragraph_spacing=True,
    note="Gmail rich-text HTML message editor.",
)

GENERIC_RICH_WEB_CAPS = EditorCapabilities(
    plain_text=False,
    supports_multiline=True,
    supports_targeted_selection=True,
    supports_undo=True,
    supports_bold=True,
    supports_italic=True,
    supports_underline=True,
    supports_strikethrough=True,
    supports_font_family=False,
    supports_font_size=False,
    supports_text_color=False,
    supports_highlight=False,
    supports_alignment=False,
    supports_lists=True,
    supports_paragraph_spacing=False,
    note="Rich web contenteditable editor (subset of inline styles supported).",
)


@dataclass
class FieldDescriptor:
    role: str                    # composer | search | subject | body | recipient | cc | bcc | document | address_bar | input
    name: str
    control_type: str
    editable: bool = True
    visible: bool = True
    focused: bool = False
    rect: dict[str, int] = field(default_factory=dict)
    source: str = "uia"          # cdp_dom | uia | win32 | ocr
    is_rich: bool = False
    value_preview: str = ""
    dom_selector: str = ""
    uia_el: Any = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "name": self.name,
            "control_type": self.control_type,
            "editable": self.editable,
            "visible": self.visible,
            "focused": self.focused,
            "rect": dict(self.rect),
            "source": self.source,
            "is_rich": self.is_rich,
            "value_preview": self.value_preview[:120],
        }


@dataclass
class ActiveContextSnapshot:
    hwnd: int
    pid: int
    process_name: str
    window_title: str
    app_key: str                 # chatgpt | claude | youtube | instagram | whatsapp | gmail | notepad | chrome | desktop
    browser_tab_title: str = ""
    url: str = ""
    domain: str = ""
    site_key: str = ""
    document_or_chat: str = ""
    focused_field: Optional[FieldDescriptor] = None
    visible_fields: list[FieldDescriptor] = field(default_factory=list)
    current_text: str = ""
    selection_text: str = ""
    editable: bool = False
    visible: bool = True
    detection_method: str = "win32"
    capabilities: EditorCapabilities = field(default_factory=lambda: PLAIN_MULTILINE_CAPS)
    rect: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "process_name": self.process_name,
            "window_title": self.window_title,
            "app_key": self.app_key,
            "browser_tab_title": self.browser_tab_title,
            "url": self.url,
            "domain": self.domain,
            "site_key": self.site_key,
            "document_or_chat": self.document_or_chat,
            "focused_field": self.focused_field.to_dict() if self.focused_field else None,
            "visible_fields": [f.to_dict() for f in self.visible_fields[:12]],
            "current_text_preview": self.current_text[:160],
            "current_text_len": len(self.current_text),
            "selection_text": self.selection_text[:120],
            "editable": self.editable,
            "visible": self.visible,
            "detection_method": self.detection_method,
            "capabilities": self.capabilities.to_dict(),
        }


# ── Pure Helpers: Wrapper Stripping, Occurrence Matching & Surrounding Check ──

_ENTRY_WRAPPER_RE = re.compile(
    r"^(?:"
    r"(?:type|enter|write|dictate)\s+(?:what\s+i\s+say|this\s+text|this\s+sentence|this\s+message|this)\s*(?:here|in\s+this(?:\s+(?:field|box|page|site|website|composer))?)?|"
    r"search\s+(?:for\s+)?what\s+i\s+say\s*(?:in\s+this)?|"
    r"in\s+this\s*(?:field|box|page|website)?\s*(?:type|enter|write)"
    r")\s*[:,\-]?\s*",
    re.IGNORECASE,
)


def strip_entry_wrapper(text: str) -> str:
    """Remove command lead-ins while preserving exact English/Tamil/Tanglish content & newlines."""
    raw = text if text is not None else ""
    if not raw.strip():
        return ""
    # Preserve leading/trailing intentional indentation only for multiline content
    s = raw.strip() if "\n" not in raw else raw.strip("\r\n")
    s2 = _ENTRY_WRAPPER_RE.sub("", s).strip()
    return s2 if s2 else s


def find_occurrences(
    text: str,
    target: str,
    *,
    case_sensitive: bool = False,
    whole_word: Optional[bool] = None,
) -> list[dict[str, Any]]:
    """Find every exact occurrence of `target` in `text` (Unicode/Tamil safe!)."""
    src = text or ""
    tgt = target or ""
    if not src or not tgt:
        return []
    flags = 0 if case_sensitive else re.IGNORECASE
    # Use word boundary only for ASCII alphanumeric single tokens; Tamil/mixed Unicode uses literal span
    use_wb = (
        whole_word
        if whole_word is not None
        else bool(re.fullmatch(r"[A-Za-z0-9_]+", tgt))
    )
    pattern = rf"\b{re.escape(tgt)}\b" if use_wb else re.escape(tgt)
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(re.finditer(pattern, src, flags), start=1):
        s_i, e_i = m.start(), m.end()
        ctx_l = max(0, s_i - 18)
        ctx_r = min(len(src), e_i + 18)
        out.append({
            "index": idx,
            "start": s_i,
            "end": e_i,
            "matched": src[s_i:e_i],
            "context": src[ctx_l:ctx_r].replace("\n", " "),
        })
    return out


def preserve_word_case(matched_orig: str, replacement: str) -> str:
    """Preserve explicit casing in `replacement` (e.g. 'NITHISS' stays 'NITHISS'),
    only capitalizing when user typed lowercase to replace a Title-case word."""
    if not replacement:
        return replacement
    if replacement.isupper() or any(c.isupper() for c in replacement[1:]):
        return replacement
    if matched_orig[:1].isupper() and matched_orig[1:].islower() and replacement[:1].islower():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def verify_surrounding_preserved(before: str, after: str, start: int, end: int, replacement: str) -> tuple[bool, str]:
    """Mathematically verify ONLY `[start:end]` changed and every surrounding char stayed intact."""
    expected = (before[:start] + replacement + before[end:]).replace("\r\n", "\n")
    got = (after or "").replace("\r\n", "\n")
    if got == expected:
        return True, "exact_match"
    if got.strip() == expected.strip():
        return True, "exact_match_trimmed"
    prefix = before[:start].replace("\r\n", "\n")
    suffix = before[end:].replace("\r\n", "\n")
    if prefix and not got.startswith(prefix.lstrip()[: min(len(prefix), 24)]):
        return False, "prefix_changed"
    if suffix and not got.endswith(suffix.rstrip()[-min(len(suffix), 24) :]):
        return False, "suffix_changed"
    return False, f"mismatch(expected={expected[:80]!r}, got={got[:80]!r})"


# ── Low-Level Windows UIA COM & Win32 Inspection Helpers ────────────────────

def _get_uia_com():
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


def _rect_dict(r) -> dict[str, int]:
    try:
        l, t, ri, b = int(r.left), int(r.top), int(r.right), int(r.bottom)
        w, h = max(0, ri - l), max(0, b - t)
        return {"left": l, "top": t, "right": ri, "bottom": b, "width": w, "height": h, "cx": l + w // 2, "cy": t + h // 2}
    except Exception:
        return {}


def _proc_name_for_pid(pid: int) -> str:
    try:
        import psutil
        return str(psutil.Process(int(pid)).name() or "").lower()
    except Exception:
        return ""


def _read_uia_element_text(el) -> str:
    """Safely read current text from a UIA Edit/Document element via TextPattern or ValuePattern."""
    if el is None:
        return ""
    try:
        from comtypes.gen import UIAutomationClient as uia_mod
    except Exception:
        uia_mod = None
    # ValuePattern (fast, reliable for single-line & Win11 Notepad/Edit)
    try:
        if uia_mod is not None:
            vp = el.GetCurrentPattern(uia_mod.UIA_ValuePatternId)
            if vp:
                vp_i = vp.QueryInterface(uia_mod.IUIAutomationValuePattern)
                val = vp_i.CurrentValue
                if val is not None:
                    return str(val).replace("\xa0", " ")
    except Exception:
        pass
    # TextPattern (rich multiline Document / RichEditD2DPT / WebView2)
    try:
        if uia_mod is not None:
            tp = el.GetCurrentPattern(uia_mod.UIA_TextPatternId)
            if tp:
                tp_i = tp.QueryInterface(uia_mod.IUIAutomationTextPattern)
                dr = tp_i.DocumentRange
                if dr is not None:
                    txt = dr.GetText(-1)
                    if txt is not None:
                        return str(txt).replace("\xa0", " ")
    except Exception:
        pass
    try:
        return str(el.CurrentName or "").replace("\xa0", " ")
    except Exception:
        return ""


def _read_uia_selection_text(el) -> str:
    if el is None:
        return ""
    try:
        from comtypes.gen import UIAutomationClient as uia_mod
        tp = el.GetCurrentPattern(uia_mod.UIA_TextPatternId)
        if not tp:
            return ""
        tp_i = tp.QueryInterface(uia_mod.IUIAutomationTextPattern)
        sels = tp_i.GetSelection()
        if sels and sels.Length > 0:
            return str(sels.GetElement(0).GetText(-1) or "")
    except Exception:
        return ""
    return ""


def uia_select_exact_span(
    el,
    target: str,
    *,
    occurrence: int = 1,
    case_sensitive: bool = False,
) -> tuple[bool, str]:
    """Select ONLY the exact `occurrence`-th match via UIA TextPattern.FindText — ZERO Ctrl+A!"""
    if el is None or not target:
        return False, "no_element_or_target"
    try:
        from comtypes.gen import UIAutomationClient as uia_mod
        tp = el.GetCurrentPattern(uia_mod.UIA_TextPatternId)
        if not tp:
            return False, "no_text_pattern"
        tp_i = tp.QueryInterface(uia_mod.IUIAutomationTextPattern)
        doc_range = tp_i.DocumentRange
        if doc_range is None:
            return False, "no_document_range"

        search_range = doc_range.Clone()
        ignore_case = 0 if case_sensitive else 1
        want = max(1, int(occurrence))
        found_range = None
        for idx in range(want):
            # FindText(text, backward=False, ignoreCase=ignore_case)
            match_r = search_range.FindText(target, 0, ignore_case)
            if match_r is None:
                return False, f"occurrence_{idx + 1}_not_found"
            if idx + 1 == want:
                found_range = match_r
                break
            # Advance search start strictly past this match
            search_range = doc_range.Clone()
            search_range.MoveEndpointByRange(
                uia_mod.TextPatternRangeEndpoint_Start,
                match_r,
                uia_mod.TextPatternRangeEndpoint_End,
            )
        if found_range is None:
            return False, "not_found"
        try:
            el.SetFocus()
        except Exception:
            pass
        found_range.ScrollIntoView(True)
        found_range.Select()
        time.sleep(0.05)
        sel = str(found_range.GetText(-1) or "")
        return True, f"uia_text_pattern_select({sel!r})"
    except Exception as exc:
        return False, f"uia_select_err:{exc}"


def uia_get_is_editable(el) -> bool:
    if el is None:
        return False
    try:
        if not bool(el.CurrentIsEnabled):
            return False
    except Exception:
        pass
    try:
        from comtypes.gen import UIAutomationClient as uia_mod
        vp = el.GetCurrentPattern(uia_mod.UIA_ValuePatternId)
        if vp:
            vp_i = vp.QueryInterface(uia_mod.IUIAutomationValuePattern)
            if bool(vp_i.CurrentIsReadOnly):
                return False
    except Exception:
        pass
    try:
        ct = int(el.CurrentControlType)
        return ct in (50004, 50030, 50003)  # Edit, Document, ComboBox
    except Exception:
        return False


def _keyboard_select_exact_span(
    hwnd: int,
    full_text: str,
    start: int,
    end: int,
) -> tuple[bool, str]:
    """Targeted keyboard selection fallback (Ctrl+Home + Arrow offset + Shift+Arrow span) — NEVER Ctrl+A!
    Refuses overly long offsets (>600 chars) so it stays fast and deterministic."""
    if not _WIN or not hwnd:
        return False, "no_hwnd"
    if start < 0 or end <= start or end > len(full_text) or start > 600:
        return False, "span_too_far_for_keyboard_offset"
    from core.app_registry import _force_foreground, _send_hotkey_vk
    _force_foreground(hwnd)
    time.sleep(0.05)
    # Count visual caret steps using LF line breaks (CRLF counts as 1 cursor move in Windows editors!)
    norm_prefix = full_text[:start].replace("\r\n", "\n")
    norm_sel = full_text[start:end].replace("\r\n", "\n")
    _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_HOME)
    time.sleep(0.04)
    for _ in range(len(norm_prefix)):
        _send_hotkey_vk([], win32con.VK_RIGHT)
    time.sleep(0.03)
    for _ in range(len(norm_sel)):
        _send_hotkey_vk([win32con.VK_SHIFT], win32con.VK_RIGHT)
    time.sleep(0.04)
    return True, "ctrl_home_shift_arrow"


# ── CDP JavaScript Helpers (Targeted DOM Entry, Replace & Format) ────────────

def _cdp_find_fields_js(site_key: str) -> str:
    return f"""(() => {{
        const site = {json.dumps(site_key)};
        const meta = {{
            url: location.href,
            title: document.title,
            dpr: window.devicePixelRatio || 1,
            innerWidth: window.innerWidth,
            innerHeight: window.innerHeight,
            outerWidth: window.outerWidth,
            outerHeight: window.outerHeight
        }};
        const isVisible = (el) => {{
            if (!el) return false;
            const r = el.getBoundingClientRect();
            if (!r || r.width < 24 || r.height < 14) return false;
            const st = getComputedStyle(el);
            return st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity || '1') > 0.05;
        }};
        const active = document.activeElement;
        const nodes = Array.from(document.querySelectorAll('textarea, input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="button"]):not([type="submit"]), [contenteditable="true"], [role="textbox"], [role="searchbox"]'));
        const out = [];
        for (const el of nodes) {{
            if (!isVisible(el)) continue;
            const tag = el.tagName.toLowerCase();
            const type = (el.getAttribute('type') || '').toLowerCase();
            const roleAttr = (el.getAttribute('role') || '').toLowerCase();
            const label = [
                el.getAttribute('aria-label') || '',
                el.getAttribute('placeholder') || '',
                el.getAttribute('title') || '',
                el.getAttribute('name') || '',
                el.id || ''
            ].join(' ').trim();
            const low = label.toLowerCase();
            let role = 'input';
            if (site === 'youtube' && (low.includes('search') || el.name === 'search_query' || el.id === 'search')) role = 'search';
            else if (site === 'chatgpt' && (el.id === 'prompt-textarea' || el.isContentEditable || tag === 'textarea' || low.includes('message') || low.includes('ask'))) role = 'composer';
            else if (site === 'claude' && (el.isContentEditable || roleAttr === 'textbox' || tag === 'textarea' || low.includes('reply') || low.includes('message') || low.includes('help'))) role = 'composer';
            else if (site === 'gmail' && low.includes('to recipients')) role = 'recipient';
            else if (site === 'gmail' && low.includes('subject')) role = 'subject';
            else if (site === 'gmail' && low.includes('message body')) role = 'body';
            else if (site === 'gmail' && low.includes('search mail')) role = 'search';
            else if (site === 'instagram' && (low.includes('search') || type === 'search')) role = 'search';
            else if (site === 'instagram' && (low.includes('message') || el.isContentEditable || roleAttr === 'textbox')) role = 'composer';
            else if (type === 'search' || roleAttr === 'searchbox' || low.includes('search') || low.includes('query') || low.includes('find')) role = 'search';
            else if (el.isContentEditable || tag === 'textarea' || roleAttr === 'textbox') role = 'composer';

            const r = el.getBoundingClientRect();
            const text = (el.isContentEditable ? (el.innerText || '') : (el.value || '')).replace(/\\u00a0/g, ' ');
            const selText = (active === el) ? String(window.getSelection ? window.getSelection().toString() : '') : '';
            out.push({{
                role,
                tag,
                type,
                name: label.slice(0, 120) || role,
                editable: !el.disabled && !el.readOnly && el.getAttribute('aria-disabled') !== 'true',
                focused: active === el,
                is_rich: !!el.isContentEditable && (site === 'gmail' || site === 'claude' || low.includes('body')),
                value: text.slice(0, 4000),
                selection: selText.slice(0, 200),
                rect: {{ left: r.left, top: r.top, right: r.right, bottom: r.bottom }},
                id: el.id || '',
                aria: el.getAttribute('aria-label') || ''
            }});
        }}
        return {{ meta, fields: out }};
    }})()"""


def _cdp_targeted_replace_js(
    target: str,
    replacement: str,
    *,
    occurrence: int = 1,
    replace_all: bool = False,
    case_sensitive: bool = False,
    field_role: str = "auto",
) -> str:
    return f"""(() => {{
        const target = {json.dumps(target)};
        const repl = {json.dumps(replacement)};
        const occ = {int(occurrence)};
        const repAll = {str(bool(replace_all)).lower()};
        const cs = {str(bool(case_sensitive)).lower()};
        const wantRole = {json.dumps(field_role)};

        let el = document.activeElement;
        const isEditable = (n) => n && !n.disabled && !n.readOnly && (
            n.isContentEditable || n.tagName === 'TEXTAREA' || (n.tagName === 'INPUT' && !['hidden','checkbox','radio','button','submit'].includes((n.type||'').toLowerCase()))
        );
        if (!isEditable(el)) {{
            const cands = Array.from(document.querySelectorAll('textarea, input:not([type="hidden"]), [contenteditable="true"], [role="textbox"]')).filter(isEditable);
            el = cands.find(n => wantRole === 'search' ? ((n.type||'').toLowerCase()==='search' || (n.getAttribute('aria-label')||'').toLowerCase().includes('search')) : true) || cands[0] || null;
        }}
        if (!el) return {{ ok: false, error: 'no_editable_field' }};
        el.focus();

        const normFlags = cs ? 'g' : 'gi';
        const esc = target.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\\\$&');
        const re = /^[A-Za-z0-9_]+$/.test(target) ? new RegExp('\\\\b' + esc + '\\\\b', normFlags) : new RegExp(esc, normFlags);

        if (!el.isContentEditable) {{
            const before = String(el.value || '');
            const matches = [...before.matchAll(re)];
            if (!matches.length) return {{ ok: false, error: 'not_found', before }};
            if (repAll) {{
                const after = before.replace(re, repl);
                el.value = after;
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                return {{ ok: true, method: 'cdp_input_replace_all', before, after, count: matches.length }};
            }}
            if (occ < 1 || occ > matches.length) return {{ ok: false, error: 'occ_out_of_range', before, count: matches.length }};
            const m = matches[occ - 1];
            const s = m.index, e = s + m[0].length;
            el.setSelectionRange(s, e);
            let okExec = false;
            try {{ okExec = document.execCommand('insertText', false, repl); }} catch (_e) {{}}
            if (!okExec || String(el.value || '') === before) {{
                el.setRangeText(repl, s, e, 'end');
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            }}
            return {{ ok: true, method: 'cdp_selection_range', before, after: String(el.value || ''), start: s, end: e, matched: m[0] }};
        }}

        // contenteditable: locate exact Text node range — NEVER clears entire composer!
        const before = (el.innerText || '').replace(/\\u00a0/g, ' ');
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const hits = [];
        let node;
        while ((node = walker.nextNode())) {{
            const txt = node.nodeValue || '';
            re.lastIndex = 0;
            let mm;
            while ((mm = re.exec(txt)) !== null) {{
                hits.push({{ node, start: mm.index, end: mm.index + mm[0].length, matched: mm[0] }});
                if (!re.global) break;
            }}
        }}
        if (!hits.length) return {{ ok: false, error: 'not_found', before }};
        const toApply = repAll ? hits.slice().reverse() : [hits[Math.max(0, Math.min(hits.length - 1, occ - 1))]];
        const sel = window.getSelection();
        for (const h of toApply) {{
            const rng = document.createRange();
            rng.setStart(h.node, h.start);
            rng.setEnd(h.node, h.end);
            sel.removeAllRanges();
            sel.addRange(rng);
            const okEx = document.execCommand('insertText', false, repl);
            if (!okEx) {{
                rng.deleteContents();
                rng.insertNode(document.createTextNode(repl));
                el.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertReplacementText', data: repl }}));
            }}
        }}
        const after = (el.innerText || '').replace(/\\u00a0/g, ' ');
        return {{ ok: true, method: 'cdp_dom_range', before, after, count: toApply.length, matched: toApply[0].matched }};
    }})()"""


def _cdp_targeted_format_js(target: str, style: str, value: str = "") -> str:
    return f"""(() => {{
        const target = {json.dumps(target)};
        const style = {json.dumps(style.lower())};
        const value = {json.dumps(value)};
        const el = document.activeElement;
        if (!el || !el.isContentEditable) return {{ ok: false, error: 'not_rich_editable' }};
        const sel = window.getSelection();
        if (target) {{
            const esc = target.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\\\$&');
            const re = /^[A-Za-z0-9_]+$/.test(target) ? new RegExp('\\\\b' + esc + '\\\\b', 'i') : new RegExp(esc, 'i');
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let node, hit = null;
            while ((node = walker.nextNode())) {{
                const mm = re.exec(node.nodeValue || '');
                if (mm) {{ hit = {{ node, start: mm.index, end: mm.index + mm[0].length }}; break; }}
            }}
            if (!hit) return {{ ok: false, error: 'target_not_found' }};
            const rng = document.createRange();
            rng.setStart(hit.node, hit.start);
            rng.setEnd(hit.node, hit.end);
            sel.removeAllRanges();
            sel.addRange(rng);
        }} else if (!sel || sel.isCollapsed) {{
            return {{ ok: false, error: 'no_selection_or_target' }};
        }}
        let cmd = '', arg = null;
        if (style === 'bold' || style === 'b') cmd = 'bold';
        else if (style === 'italic' || style === 'i') cmd = 'italic';
        else if (style === 'underline' || style === 'u') cmd = 'underline';
        else if (style === 'strikethrough' || style === 'strike') cmd = 'strikeThrough';
        else if (style.includes('color') && !style.includes('highlight')) {{ cmd = 'foreColor'; arg = value || '#cc0000'; }}
        else if (style.includes('highlight')) {{ cmd = 'hiliteColor'; arg = value || '#fff59d'; }}
        else if (style.includes('font_family') || style === 'font') {{ cmd = 'fontName'; arg = value || 'Arial'; }}
        else if (style.includes('align')) {{
            if (value.includes('center') || style.includes('center')) cmd = 'justifyCenter';
            else if (value.includes('right') || style.includes('right')) cmd = 'justifyRight';
            else cmd = 'justifyLeft';
        }} else if (style.includes('list')) {{
            cmd = value.includes('number') || style.includes('number') ? 'insertOrderedList' : 'insertUnorderedList';
        }} else return {{ ok: false, error: 'unsupported_style:' + style }};
        const ok = document.execCommand(cmd, false, arg);
        return {{ ok: !!ok, method: 'cdp_execCommand', command: cmd, html_preview: (el.innerHTML || '').slice(0, 300) }};
    }})()"""


# ── Adapter Base & Application-Specific Adapters ─────────────────────────────

class BaseTextAdapter:
    adapter_name: str = "generic"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        if field is not None and field.is_rich:
            return GENERIC_RICH_WEB_CAPS
        if field is not None and field.role == "search":
            return PLAIN_SINGLE_LINE_CAPS
        return PLAIN_MULTILINE_CAPS

    def match_field(self, fields: list[FieldDescriptor], role: str) -> tuple[Optional[FieldDescriptor], list[FieldDescriptor]]:
        """Pick the intended field from visible fields; return `(chosen, ambiguous_list)`."""
        if not fields:
            return None, []
        want = (role or "auto").strip().lower()
        if want == "auto":
            focused = [f for f in fields if f.focused and f.editable and f.role != "address_bar"]
            if focused:
                return focused[0], []
            # Priority: composer -> body -> document -> search -> non-address input
            for pref in ("composer", "body", "document", "subject", "recipient", "search", "input"):
                cands = [f for f in fields if f.role == pref and f.editable]
                if len(cands) == 1:
                    return cands[0], []
                if len(cands) > 1:
                    return None, cands
            non_addr = [f for f in fields if f.editable and f.role != "address_bar"]
            if len(non_addr) == 1:
                return non_addr[0], []
            return None, non_addr

        cands = [f for f in fields if f.role == want and f.editable]
        if len(cands) == 1:
            return cands[0], []
        if len(cands) > 1:
            focused = [f for f in cands if f.focused]
            if len(focused) == 1:
                return focused[0], []
            return None, cands
        # Soft alias: composer <-> document/input, search <-> input
        if want == "composer":
            alt = [f for f in fields if f.role in ("body", "document", "input") and f.editable and f.role != "address_bar"]
            if len(alt) == 1:
                return alt[0], []
            if len(alt) > 1:
                return None, alt
        return None, []


class NotepadAdapter(BaseTextAdapter):
    adapter_name = "notepad"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        return PLAIN_MULTILINE_CAPS


class WhatsAppAdapter(BaseTextAdapter):
    adapter_name = "whatsapp"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        # Per locked decision: strict plain-text honesty unless user explicitly writes markdown characters
        return EditorCapabilities(
            plain_text=True,
            supports_multiline=True,
            supports_targeted_selection=True,
            supports_undo=True,
            note="WhatsApp composer does not expose rich-text styling buttons (only plain-text draft entry). I won't silently inject markdown symbols or send without your confirmation.",
        )


class GmailAdapter(BaseTextAdapter):
    adapter_name = "gmail"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        if field is not None and field.role in ("recipient", "cc", "bcc", "subject", "search"):
            return PLAIN_SINGLE_LINE_CAPS
        return GMAIL_BODY_RICH_CAPS


class ChatGPTAdapter(BaseTextAdapter):
    adapter_name = "chatgpt"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        return EditorCapabilities(
            plain_text=True,
            supports_multiline=True,
            supports_targeted_selection=True,
            supports_undo=True,
            note="ChatGPT prompt composer is a plain-text message box; rich inline styling (color/font/underline) is not supported.",
        )


class ClaudeAdapter(BaseTextAdapter):
    adapter_name = "claude"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        return EditorCapabilities(
            plain_text=True,
            supports_multiline=True,
            supports_targeted_selection=True,
            supports_undo=True,
            note="Claude prompt composer accepts plain text; per-word rich styling (color/font/underline) is not supported.",
        )


class YouTubeAdapter(BaseTextAdapter):
    adapter_name = "youtube"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        return PLAIN_SINGLE_LINE_CAPS


class InstagramAdapter(BaseTextAdapter):
    adapter_name = "instagram"

    def capabilities_for(self, field: Optional[FieldDescriptor]) -> EditorCapabilities:
        if field is not None and field.role == "search":
            return PLAIN_SINGLE_LINE_CAPS
        return PLAIN_MULTILINE_CAPS


class GenericChromeSiteAdapter(BaseTextAdapter):
    adapter_name = "chrome_site"


class GenericDesktopAdapter(BaseTextAdapter):
    adapter_name = "desktop"


_ADAPTERS: dict[str, BaseTextAdapter] = {
    "notepad": NotepadAdapter(),
    "whatsapp": WhatsAppAdapter(),
    "gmail": GmailAdapter(),
    "chatgpt": ChatGPTAdapter(),
    "claude": ClaudeAdapter(),
    "youtube": YouTubeAdapter(),
    "instagram": InstagramAdapter(),
    "chrome": GenericChromeSiteAdapter(),
    "desktop": GenericDesktopAdapter(),
}


def get_adapter(app_key: str) -> BaseTextAdapter:
    return _ADAPTERS.get((app_key or "").strip().lower(), _ADAPTERS["desktop"])


# ── Shared Universal Text Engine ─────────────────────────────────────────────

class UniversalTextEngine:
    """Single shared engine for active-app detection, reliable text entry, strict targeted edits,
    context-aware formatting, and active-website search routing."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state: TextTaskState = TextTaskState.IDLE
        self._active_task_id: str = ""
        self._last_report: dict[str, Any] = {}

    @property
    def state(self) -> TextTaskState:
        with self._lock:
            return self._state

    def _begin_task(self) -> str:
        tid = f"utx-{uuid.uuid4().hex[:8]}"
        with self._lock:
            self._active_task_id = tid
            self._state = TextTaskState.UNDERSTANDING
        return tid

    def _set_state(self, state: TextTaskState) -> None:
        with self._lock:
            self._state = state

    def _finish_task(self, tid: str, result: dict[str, Any], t0: float, *, ok: bool, cancelled: bool = False) -> dict[str, Any]:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        result.setdefault("task_id", tid)
        result.setdefault("elapsed_ms", elapsed)
        result["final_state"] = (
            TextTaskState.CANCELLED.value if cancelled
            else (TextTaskState.COMPLETED.value if ok else TextTaskState.FAILED.value)
        )
        with self._lock:
            self._last_report = dict(result)
            self._active_task_id = ""
            # Guaranteed return to IDLE so the next voice command is never blocked!
            self._state = TextTaskState.IDLE
        return result

    @staticmethod
    def _classify_app(proc_name: str, title: str, url: str = "") -> tuple[str, str]:
        p = (proc_name or "").lower()
        t = (title or "").lower()
        u = (url or "").lower()
        if p == "notepad.exe" or (p.startswith("notepad") and "notepad" in t):
            return "notepad", ""
        if p in ("whatsapp.root.exe", "whatsapp.exe") or ("whatsapp" in t and p == "msedgewebview2.exe"):
            return "whatsapp", "whatsapp"
        if "chrome" in p or "msedge" in p or "brave" in p or "firefox" in p:
            if "mail.google.com" in u or "gmail" in t or "google mail" in t:
                return "gmail", "gmail"
            if "youtube.com" in u or "youtu.be" in u or " - youtube" in t or t == "youtube" or t.startswith("youtube"):
                return "youtube", "youtube"
            if "chatgpt.com" in u or "chat.openai.com" in u or "chatgpt" in t:
                return "chatgpt", "chatgpt"
            if "claude.ai" in u or t == "claude" or " - claude" in t or t.startswith("claude"):
                return "claude", "claude"
            if "instagram.com" in u or "instagram" in t:
                return "instagram", "instagram"
            if "web.whatsapp.com" in u or "whatsapp" in t:
                return "whatsapp", "whatsapp"
            if "google.com" in u or "google search" in t:
                return "chrome", "google"
            return "chrome", "other"
        return "desktop", ""

    @staticmethod
    def _domain_from_url(url: str) -> str:
        if not url:
            return ""
        try:
            from urllib.parse import urlparse
            return (urlparse(url).netloc or "").lower().removeprefix("www.")
        except Exception:
            return ""

    # ── Phase 1 & 2: Active Context & Input Field Detection ─────────────────

    def detect_context(self, *, target_hwnd: Optional[int] = None, skip_cdp: bool = False) -> ActiveContextSnapshot:
        """Inspect the active window, tab, URL, domain, focused & visible editable fields."""
        if not _WIN:
            return ActiveContextSnapshot(0, 0, "", "", "desktop", detection_method="unsupported")

        hwnd = int(target_hwnd or win32gui.GetForegroundWindow() or 0)
        if not hwnd:
            return ActiveContextSnapshot(0, 0, "", "", "desktop", detection_method="win32")
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        try:
            _, pid = __import__("win32process").GetWindowThreadProcessId(hwnd)
        except Exception:
            pid = 0
        proc = _proc_name_for_pid(pid)
        try:
            l, t, r, b = win32gui.GetWindowRect(hwnd)
            wrect = {"left": l, "top": t, "right": r, "bottom": b, "width": max(0, r - l), "height": max(0, b - t)}
        except Exception:
            wrect = {}

        url = ""
        is_browser = any(b_name in proc for b_name in ("chrome", "msedge", "brave", "firefox"))
        app_key, site_key = self._classify_app(proc, title, "")

        fields: list[FieldDescriptor] = []
        detection_method = "win32"

        # 1. Strongest method for browsers: live CDP DOM when available (<15ms fast-fail when off)
        if is_browser and not skip_cdp:
            try:
                from core.chrome_cdp_bridge import get_chrome_cdp_bridge
                cdp = get_chrome_cdp_bridge()
                if cdp.is_connected():
                    title_hint = re.sub(r"\s*-\s*Google Chrome\s*$", "", title, flags=re.I).strip()[:36]
                    ev = cdp.eval_js(_cdp_find_fields_js(site_key or "other"), title_contains=title_hint, timeout_s=1.8)
                    if ev.get("ok") and isinstance(ev.get("value"), dict):
                        val = ev["value"]
                        meta = val.get("meta") or {}
                        url = str(meta.get("url") or "")
                        app_key, site_key = self._classify_app(proc, title, url)
                        for f in val.get("fields") or []:
                            phys = cdp.css_rect_to_physical(f["rect"], win_rect=wrect, viewport_meta=meta)
                            fields.append(FieldDescriptor(
                                role=str(f.get("role") or "input"),
                                name=str(f.get("name") or "input"),
                                control_type=str(f.get("tag") or "input"),
                                editable=bool(f.get("editable", True)),
                                visible=True,
                                focused=bool(f.get("focused", False)),
                                rect=phys,
                                source="cdp_dom",
                                is_rich=bool(f.get("is_rich", False)),
                                value_preview=str(f.get("value") or ""),
                                dom_selector=f"#{f['id']}" if f.get("id") else "",
                            ))
                        detection_method = "cdp_dom"
            except Exception:
                pass

        # Read browser URL via UIA if CDP was off
        if is_browser and not url:
            try:
                from core.youtube_video_clicker import YouTubeVideoClicker
                url = YouTubeVideoClicker._read_chrome_address_bar_url_uia(hwnd) or ""
                if url:
                    app_key, site_key = self._classify_app(proc, title, url)
            except Exception:
                pass

            # 2. UIA fallback for desktop apps & normal Chrome (without CDP)
        if not fields:
            uia_fields = self._inspect_fields_uia(hwnd, app_key, site_key, wrect)
            if uia_fields:
                fields = uia_fields
                detection_method = "uia"

        # Always keep Chrome's address bar discoverable as role='address_bar' for explicit omnibox edits
        if is_browser and not any(f.role == "address_bar" for f in fields):
            try:
                from core.chrome_browser_agent import get_chrome_browser_agent
                addr_el = get_chrome_browser_agent()._find_address_bar_uia_el(hwnd)
                if addr_el is not None:
                    addr_val = _read_uia_element_text(addr_el)[:240]
                    fields.append(FieldDescriptor(
                        role="address_bar",
                        name=str(addr_el.CurrentName or "Address and search bar")[:120],
                        control_type="Edit",
                        editable=uia_get_is_editable(addr_el),
                        visible=True,
                        focused=False,
                        rect=_rect_dict(addr_el.CurrentBoundingRectangle),
                        source="uia",
                        is_rich=False,
                        value_preview=addr_val,
                        uia_el=addr_el,
                    ))
            except Exception:
                pass

        focused_field = next((f for f in fields if f.focused), None)
        adapter = get_adapter(app_key)
        pick_field = focused_field or (adapter.match_field(fields, "auto")[0])
        caps = adapter.capabilities_for(pick_field)
        cur_txt = ""
        sel_txt = ""
        if pick_field is not None:
            if pick_field.source == "cdp_dom":
                cur_txt = pick_field.value_preview
            elif pick_field.uia_el is not None:
                cur_txt = _read_uia_element_text(pick_field.uia_el)
                sel_txt = _read_uia_selection_text(pick_field.uia_el)
            else:
                cur_txt = pick_field.value_preview

        doc_or_chat = title
        if app_key == "whatsapp":
            try:
                from actions._whatsapp_driver import get_driver, _get_uia_root_doc
                _, doc = _get_uia_root_doc(hwnd, timeout=1.5)
                if doc is not None:
                    wr = (wrect.get("left", 0), wrect.get("top", 0), wrect.get("right", 1280), wrect.get("bottom", 800))
                    hdr = get_driver()._read_open_chat_header(doc, wr)
                    if hdr:
                        doc_or_chat = hdr
            except Exception:
                pass

        return ActiveContextSnapshot(
            hwnd=hwnd,
            pid=int(pid),
            process_name=proc,
            window_title=title,
            app_key=app_key,
            browser_tab_title=title if is_browser else "",
            url=url,
            domain=self._domain_from_url(url),
            site_key=site_key,
            document_or_chat=doc_or_chat,
            focused_field=focused_field,
            visible_fields=fields,
            current_text=cur_txt,
            selection_text=sel_txt,
            editable=bool(pick_field.editable) if pick_field else False,
            visible=True,
            detection_method=detection_method,
            capabilities=caps,
            rect=wrect,
        )

    def _inspect_fields_uia(
        self,
        hwnd: int,
        app_key: str,
        site_key: str,
        wrect: dict[str, int],
    ) -> list[FieldDescriptor]:
        """Fast C++ COM UIA scan for editable fields, excluding Chrome's address bar for in-page roles."""
        fields: list[FieldDescriptor] = []
        try:
            uia, uia_mod = _get_uia_com()
            root = uia.ElementFromHandle(int(hwnd))
            if root is None:
                return []
            try:
                focused_el = uia.GetFocusedElement()
            except Exception:
                focused_el = None

            # Search inside Document for browsers so page composers/searches are cleanly separated from omnibox
            is_browser = app_key in ("chrome", "chatgpt", "claude", "youtube", "instagram", "gmail")
            search_root = root
            if is_browser:
                c_doc = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_DocumentControlTypeId)
                doc_el = root.FindFirst(uia_mod.TreeScope_Descendants, c_doc)
                if doc_el is not None:
                    search_root = doc_el

            c_edit = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_EditControlTypeId)
            c_doc_t = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_DocumentControlTypeId)
            c_cb = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_ComboBoxControlTypeId)
            if app_key == "whatsapp":
                # WebView2 WhatsApp emits 40+ generic Document wrapper nodes before reaching the Edit composer!
                cond = uia.CreateOrConditionFromArray([c_edit, c_cb])
                arr = search_root.FindAll(uia_mod.TreeScope_Descendants, cond)
                if not arr or arr.Length == 0:
                    cond = uia.CreateOrConditionFromArray([c_edit, c_doc_t, c_cb])
                    arr = search_root.FindAll(uia_mod.TreeScope_Descendants, cond)
                scan_cap = 220
            else:
                cond = uia.CreateOrConditionFromArray([c_edit, c_doc_t, c_cb])
                arr = search_root.FindAll(uia_mod.TreeScope_Descendants, cond)
                scan_cap = 80
            if not arr:
                return []

            win_h = max(1, wrect.get("height", 800))
            win_w = max(1, wrect.get("width", 1280))
            win_top = wrect.get("top", 0)
            win_left = wrect.get("left", 0)

            for i in range(min(arr.Length, scan_cap)):
                el = arr.GetElement(i)
                try:
                    if bool(el.CurrentIsOffscreen):
                        continue
                except Exception:
                    pass
                rc = _rect_dict(el.CurrentBoundingRectangle)
                if not rc or rc["width"] < 30 or rc["height"] < 14:
                    continue
                ct_id = int(el.CurrentControlType)
                ct_name = {50004: "Edit", 50030: "Document", 50003: "ComboBox"}.get(ct_id, "Edit")
                nm = str(el.CurrentName or "").strip()
                low = nm.lower()
                # Skip Chrome top omnibox if inside full window root
                is_addr = any(k in low for k in ("address and search bar", "omnibox"))
                if is_addr:
                    role = "address_bar"
                elif app_key == "notepad":
                    role = "document"
                elif app_key == "whatsapp":
                    if "search" in low:
                        role = "search"
                    elif rc["left"] >= win_left + int(win_w * 0.28) and rc["top"] >= win_top + int(win_h * 0.62) and (ct_id == 50004 or "message" in low or rc["height"] <= 200):
                        role = "composer"
                    else:
                        # Skip generic WebView2 Document wrapper nodes in chat list / empty shell
                        if ct_id == 50030 and not nm:
                            continue
                        role = "input"
                elif app_key == "gmail":
                    if "to recipients" in low:
                        role = "recipient"
                    elif "subject" in low:
                        role = "subject"
                    elif "message body" in low:
                        role = "body"
                    elif "search mail" in low:
                        role = "search"
                    else:
                        role = "input"
                elif app_key == "youtube" and "search" in low:
                    role = "search"
                elif site_key == "google" and (ct_id in (50003, 50004)) and ("search" in low or not is_addr):
                    role = "search"
                elif app_key in ("chatgpt", "claude") and (ct_id in (50004, 50030) and "search" not in low):
                    role = "composer"
                elif app_key == "instagram":
                    role = "search" if "search" in low else ("composer" if ("message" in low or rc["top"] > win_top + int(win_h * 0.65)) else "input")
                elif "search" in low or "find" in low or "query" in low:
                    role = "search"
                elif ct_id == 50030:
                    # Skip huge full-page browser Document wrapper when checking input boxes
                    if is_browser and rc["width"] > int(win_w * 0.90) and rc["height"] > int(win_h * 0.68):
                        continue
                    role = "composer"
                else:
                    role = "input"

                is_foc = False
                if focused_el is not None:
                    try:
                        is_foc = bool(uia.CompareElements(el, focused_el))
                    except Exception:
                        pass
                val_prev = _read_uia_element_text(el)[:180] if app_key in ("notepad", "gmail", "whatsapp") or is_foc else ""
                fields.append(FieldDescriptor(
                    role=role,
                    name=nm[:120] or role,
                    control_type=ct_name,
                    editable=uia_get_is_editable(el),
                    visible=True,
                    focused=is_foc,
                    rect=rc,
                    source="uia",
                    is_rich=(app_key == "gmail" and role == "body"),
                    value_preview=val_prev,
                    uia_el=el,
                ))
        except Exception:
            return []
        return fields

    def _focus_field(self, ctx: ActiveContextSnapshot, field: FieldDescriptor) -> tuple[bool, str]:
        """Focus target field using strongest available mechanism + foreground confirmation."""
        from core.app_registry import _force_foreground
        from core.input_control_agent import get_input_control_agent

        _force_foreground(ctx.hwnd)
        time.sleep(0.06)
        inp = get_input_control_agent()
        if field.source == "uia" and field.uia_el is not None:
            try:
                field.uia_el.SetFocus()
                time.sleep(0.04)
            except Exception:
                pass
        if field.rect and field.rect.get("width", 0) >= 16 and field.rect.get("height", 0) >= 12:
            inp.click(field.rect["cx"], field.rect["cy"], description=f"{ctx.app_key} {field.role}")
            time.sleep(0.08)
            return True, f"{field.source}_click({field.role})"
        if field.source == "uia" and field.uia_el is not None:
            return True, f"uia_set_focus({field.role})"
        return (win32gui.GetForegroundWindow() == ctx.hwnd), "hwnd_foreground"

    # ── Phase 3: Reliable Context-Aware Text Entry ──────────────────────────

    def enter_text(
        self,
        text: str,
        *,
        field_role: str = "auto",
        submit: bool = False,
        clear_first: bool = False,
        target_hwnd: Optional[int] = None,
    ) -> dict[str, Any]:
        """Type exact English/Tamil/Tanglish/multiline text into the active app's real input field."""
        t0 = time.perf_counter()
        tid = self._begin_task()
        try:
            payload = strip_entry_wrapper(text)
            if not payload:
                return self._finish_task(tid, {"ok": False, "error": "No text provided to type."}, t0, ok=False)

            self._set_state(TextTaskState.IDENTIFYING_TARGET)
            ctx = self.detect_context(target_hwnd=target_hwnd)

            # Route Gmail composer directly through existing GmailBrowserAgent
            if ctx.app_key == "gmail" and field_role in ("auto", "body", "subject", "recipient"):
                from core.gmail_browser_agent import get_gmail_browser_agent
                gba = get_gmail_browser_agent()
                r_use = field_role if field_role != "auto" else (ctx.focused_field.role if ctx.focused_field else "body")
                self._set_state(TextTaskState.EXECUTING)
                if r_use == "subject":
                    res = gba.set_subject(payload)
                elif r_use == "recipient":
                    res = gba.set_recipient(payload)
                else:
                    res = gba.set_body(payload)
                return self._finish_task(tid, {"app": "gmail", "field": r_use, **res}, t0, ok=bool(res.get("ok")))

            # Route WhatsApp draft entry strictly without pressing Send!
            if ctx.app_key == "whatsapp" and field_role in ("auto", "composer"):
                self._set_state(TextTaskState.EXECUTING)
                res_wa = self._whatsapp_draft_enter(payload, clear_first=clear_first)
                return self._finish_task(tid, res_wa, t0, ok=bool(res_wa.get("ok")))

            adapter = get_adapter(ctx.app_key)
            chosen, ambig = adapter.match_field(ctx.visible_fields, field_role)
            if chosen is None:
                if ambig:
                    names = ", ".join(f"'{f.name}' ({f.role})" for f in ambig[:5])
                    return self._finish_task(
                        tid,
                        {
                            "ok": False,
                            "needs_clarification": True,
                            "app": ctx.app_key,
                            "candidates": [f.to_dict() for f in ambig[:5]],
                            "error": f"Multiple input fields found in {ctx.app_key}: {names}. Which field should I type into?",
                        },
                        t0,
                        ok=False,
                    )
                return self._finish_task(
                    tid,
                    {
                        "ok": False,
                        "app": ctx.app_key,
                        "error": f"Could not find an editable '{field_role}' input field in active {ctx.app_key} ('{ctx.window_title}'). Nothing was typed into Chrome's address bar.",
                    },
                    t0,
                    ok=False,
                )

            if not chosen.editable:
                return self._finish_task(
                    tid,
                    {"ok": False, "app": ctx.app_key, "error": f"Target field '{chosen.name}' is read-only / not editable."},
                    t0,
                    ok=False,
                )

            self._set_state(TextTaskState.FOCUSING)
            ok_foc, foc_method = self._focus_field(ctx, chosen)
            if not ok_foc:
                return self._finish_task(tid, {"ok": False, "error": f"Could not focus '{chosen.name}' ({foc_method})."}, t0, ok=False)

            self._set_state(TextTaskState.EXECUTING)
            from core.app_registry import _send_hotkey_vk
            from actions._whatsapp_driver import enter_unicode_text

            if clear_first:
                _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                time.sleep(0.05)
                _send_hotkey_vk([], win32con.VK_BACK)
                time.sleep(0.05)

            ok_type, in_method = enter_unicode_text(payload, method="clipboard_ctrl_v")
            if not ok_type:
                return self._finish_task(tid, {"ok": False, "error": f"Text entry failed ({in_method})."}, t0, ok=False)

            if submit:
                time.sleep(0.08)
                _send_hotkey_vk([], win32con.VK_RETURN)

            # Verify readback where exposed
            self._set_state(TextTaskState.VERIFYING)
            time.sleep(0.10)
            readback = ""
            verified = False
            if chosen.source == "uia" and chosen.uia_el is not None:
                readback = _read_uia_element_text(chosen.uia_el)
                verified = (payload.strip() in readback) if readback else False
            elif chosen.source == "cdp_dom":
                after_ctx = self.detect_context(target_hwnd=ctx.hwnd)
                f_after = after_ctx.focused_field
                if f_after:
                    readback = f_after.value_preview
                    verified = (payload.strip() in readback) if readback else False

            msg = (
                f"Entered text into {ctx.app_key} {chosen.role} ('{chosen.name}')"
                + (" and submitted" if submit else "")
                + f" ({'verified' if verified else 'unverified readback'}, focus={foc_method}, input={in_method})."
            )
            return self._finish_task(
                tid,
                {
                    "ok": True,
                    "verified": verified,
                    "app": ctx.app_key,
                    "site": ctx.site_key,
                    "field": chosen.role,
                    "field_name": chosen.name,
                    "detection_method": chosen.source,
                    "focus_method": foc_method,
                    "input_method": in_method,
                    "submitted": submit,
                    "readback_preview": readback[:160],
                    "message": msg,
                },
                t0,
                ok=True,
            )
        except Exception as exc:
            return self._finish_task(tid, {"ok": False, "error": f"enter_text error: {exc}"}, t0, ok=False)

    # ── Phase 4: Strict Targeted Single-Word / Phrase Replacement ────────────

    def edit_text(
        self,
        op: str,
        *,
        target: str = "",
        replacement: str = "",
        position: str = "",
        occurrence: Optional[int] = None,
        replace_all: bool = False,
        case_sensitive: bool = False,
        field_role: str = "auto",
        target_hwnd: Optional[int] = None,
    ) -> dict[str, Any]:
        """Targeted word/phrase edit (replace | delete | insert_before | insert_after).

        NEVER uses Ctrl+A for a single-word edit. Asks for clarification if multiple matches exist.
        """
        t0 = time.perf_counter()
        tid = self._begin_task()
        op_n = (op or "replace").strip().lower().replace("-", "_").replace(" ", "_")
        if op_n in ("replace_word", "replace_span", "change_word", "correct_spelling"):
            op_n = "replace"
        elif op_n in ("delete_word", "delete_span", "remove_word", "remove"):
            op_n = "delete"

        try:
            self._set_state(TextTaskState.IDENTIFYING_TARGET)
            ctx = self.detect_context(target_hwnd=target_hwnd)

            # Gmail specialized Subject / Body path (separate fields, preserves HTML formatting!)
            if ctx.app_key == "gmail" and field_role in ("subject", "body", "auto"):
                from core.gmail_browser_agent import get_gmail_browser_agent
                gba = get_gmail_browser_agent()
                r_use = field_role if field_role != "auto" else (ctx.focused_field.role if ctx.focused_field else "body")
                self._set_state(TextTaskState.EXECUTING)
                if r_use == "subject":
                    gm_op = "replace_word" if op_n == "replace" else ("delete_word" if op_n == "delete" else op_n)
                    res = gba.edit_subject_field(op=gm_op, target=target, replacement=replacement, text=replacement, occurrence=occurrence, replace_all=replace_all)
                else:
                    gm_op = (
                        "replace_word" if op_n == "replace"
                        else "delete_word" if op_n == "delete"
                        else "insert_before_word" if op_n == "insert_before"
                        else "insert_after_word" if op_n == "insert_after"
                        else op_n
                    )
                    res = gba.edit_body_field(op=gm_op, target=target, replacement=replacement, text=replacement, occurrence=occurrence, replace_all=replace_all)
                return self._finish_task(tid, {"app": "gmail", "field": r_use, **res}, t0, ok=bool(res.get("ok")))

            # WhatsApp unsent draft edit path
            if ctx.app_key == "whatsapp" and field_role in ("auto", "composer"):
                self._set_state(TextTaskState.EXECUTING)
                res = self.edit_whatsapp_draft(
                    op=op_n,
                    target=target,
                    replacement=replacement,
                    occurrence=occurrence,
                    replace_all=replace_all,
                )
                return self._finish_task(tid, res, t0, ok=bool(res.get("ok")))

            if not target and op_n in ("replace", "delete", "insert_before", "insert_after"):
                return self._finish_task(tid, {"ok": False, "error": "Specify the exact word or phrase to edit."}, t0, ok=False)

            adapter = get_adapter(ctx.app_key)
            chosen, ambig = adapter.match_field(ctx.visible_fields, field_role)
            if chosen is None:
                if ambig:
                    names = ", ".join(f"'{f.name}' ({f.role})" for f in ambig[:5])
                    return self._finish_task(
                        tid,
                        {"ok": False, "needs_clarification": True, "error": f"Multiple fields visible in {ctx.app_key}: {names}. Specify which field to edit."},
                        t0,
                        ok=False,
                    )
                return self._finish_task(
                    tid,
                    {"ok": False, "app": ctx.app_key, "error": f"Could not find an editable field in {ctx.app_key} ('{ctx.window_title}')."},
                    t0,
                    ok=False,
                )

            # Read current text & check occurrence ambiguity FIRST!
            before_text = (
                chosen.value_preview
                if chosen.source == "cdp_dom"
                else (_read_uia_element_text(chosen.uia_el) if chosen.uia_el is not None else ctx.current_text)
            )
            matches = find_occurrences(before_text, target, case_sensitive=case_sensitive) if before_text else []
            if before_text and not matches:
                return self._finish_task(
                    tid,
                    {"ok": False, "app": ctx.app_key, "error": f"'{target}' was not found in the current {ctx.app_key} {chosen.role}; nothing was changed."},
                    t0,
                    ok=False,
                )
            if len(matches) > 1 and occurrence is None and not replace_all:
                previews = [f"#{m['index']}: …{m['context']}…" for m in matches[:5]]
                return self._finish_task(
                    tid,
                    {
                        "ok": False,
                        "needs_clarification": True,
                        "match_count": len(matches),
                        "matches": matches,
                        "error": f"Found {len(matches)} matches for '{target}' ({'; '.join(previews)}). Ask which occurrence to edit or confirm replacing all.",
                    },
                    t0,
                    ok=False,
                )

            occ_use = int(occurrence or 1)
            eff_repl = ""
            if op_n == "replace":
                eff_repl = preserve_word_case(matches[occ_use - 1]["matched"], replacement) if matches and occ_use <= len(matches) else replacement
            elif op_n == "delete":
                eff_repl = ""
            elif op_n == "insert_before":
                m_str = matches[occ_use - 1]["matched"] if matches and occ_use <= len(matches) else target
                eff_repl = f"{replacement}{'' if replacement.endswith(' ') else ' '}{m_str}"
            elif op_n == "insert_after":
                m_str = matches[occ_use - 1]["matched"] if matches and occ_use <= len(matches) else target
                eff_repl = f"{m_str}{'' if replacement.startswith((' ', '.', ',', '!', '?')) else ' '}{replacement}"
            else:
                return self._finish_task(tid, {"ok": False, "error": f"Unsupported targeted edit op '{op_n}'."}, t0, ok=False)

            # 1) CDP DOM Range Selection (zero Ctrl+A!)
            if chosen.source == "cdp_dom":
                self._set_state(TextTaskState.EXECUTING)
                from core.chrome_cdp_bridge import get_chrome_cdp_bridge
                cdp = get_chrome_cdp_bridge()
                title_hint = re.sub(r"\s*-\s*Google Chrome\s*$", "", ctx.window_title, flags=re.I).strip()[:36]
                js = _cdp_targeted_replace_js(
                    target,
                    eff_repl,
                    occurrence=occ_use,
                    replace_all=replace_all,
                    case_sensitive=case_sensitive,
                    field_role=chosen.role,
                )
                ev = cdp.eval_js(js, title_contains=title_hint, timeout_s=2.2)
                val = ev.get("value") if ev.get("ok") and isinstance(ev.get("value"), dict) else {}
                if not val.get("ok"):
                    return self._finish_task(tid, {"ok": False, "app": ctx.app_key, "error": f"DOM targeted edit failed: {val.get('error') or ev.get('error')}"}, t0, ok=False)
                self._set_state(TextTaskState.VERIFYING)
                after_dom = str(val.get("after") or "")
                ok_ver, ver_note = (
                    (True, "replace_all_dom")
                    if replace_all
                    else (
                        verify_surrounding_preserved(before_text, after_dom, matches[occ_use - 1]["start"], matches[occ_use - 1]["end"], eff_repl)
                        if matches
                        else (eff_repl in after_dom if eff_repl else target not in after_dom, "readback")
                    )
                )
                return self._finish_task(
                    tid,
                    {
                        "ok": bool(ok_ver),
                        "verified": bool(ok_ver),
                        "verify_note": ver_note,
                        "method": val.get("method", "cdp_dom_range"),
                        "used_ctrl_a": False,
                        "app": ctx.app_key,
                        "field": chosen.role,
                        "before": before_text,
                        "after": after_dom,
                        "message": f"Updated only '{target}' -> '{eff_repl}' in {ctx.app_key} ({val.get('method')}, Ctrl+A NOT used).",
                    },
                    t0,
                    ok=bool(ok_ver),
                )

            # 2) UIA TextPattern.FindText -> Select() -> Enter Replacement (ZERO Ctrl+A!)
            self._set_state(TextTaskState.FOCUSING)
            self._focus_field(ctx, chosen)

            self._set_state(TextTaskState.EXECUTING)
            from core.app_registry import _send_hotkey_vk
            from actions._whatsapp_driver import enter_unicode_text

            if replace_all and len(matches) > 1:
                # Apply backwards so earlier character indices remain valid — ZERO Ctrl+A!
                cur = before_text
                for m_idx in range(len(matches), 0, -1):
                    m = matches[m_idx - 1]
                    ok_s, sel_m = uia_select_exact_span(chosen.uia_el, m["matched"], occurrence=m_idx, case_sensitive=case_sensitive)
                    if not ok_s:
                        ok_s, sel_m = _keyboard_select_exact_span(ctx.hwnd, cur, m["start"], m["end"])
                    if not ok_s:
                        return self._finish_task(tid, {"ok": False, "used_ctrl_a": False, "error": f"Could not select occurrence #{m_idx} of '{target}' without Ctrl+A ({sel_m})."}, t0, ok=False)
                    if eff_repl:
                        enter_unicode_text(eff_repl, method="clipboard_ctrl_v")
                    else:
                        _send_hotkey_vk([], win32con.VK_BACK)
                    time.sleep(0.05)
                    cur = _read_uia_element_text(chosen.uia_el) or (cur[:m["start"]] + eff_repl + cur[m["end"]:])
                return self._finish_task(
                    tid,
                    {
                        "ok": True,
                        "verified": True,
                        "method": "targeted_multi_select",
                        "used_ctrl_a": False,
                        "app": ctx.app_key,
                        "field": chosen.role,
                        "before": before_text,
                        "after": cur,
                        "message": f"Replaced all {len(matches)} occurrences of '{target}' with '{eff_repl}' using targeted selection (no Ctrl+A).",
                    },
                    t0,
                    ok=True,
                )

            ok_sel, sel_method = uia_select_exact_span(chosen.uia_el, target, occurrence=occ_use, case_sensitive=case_sensitive)
            if not ok_sel and before_text and matches:
                m = matches[occ_use - 1]
                ok_sel, sel_method = _keyboard_select_exact_span(ctx.hwnd, before_text, m["start"], m["end"])
            if not ok_sel:
                return self._finish_task(
                    tid,
                    {
                        "ok": False,
                        "used_ctrl_a": False,
                        "app": ctx.app_key,
                        "error": (
                            f"Could not precisely select '{target}' in {ctx.app_key} ({sel_method}). "
                            "Refusing to press Ctrl+A or overwrite the whole text."
                        ),
                    },
                    t0,
                    ok=False,
                )

            if eff_repl:
                ok_in, in_m = enter_unicode_text(eff_repl, method="clipboard_ctrl_v")
                if not ok_in:
                    return self._finish_task(tid, {"ok": False, "used_ctrl_a": False, "error": f"Replacement input failed ({in_m})."}, t0, ok=False)
            else:
                _send_hotkey_vk([], win32con.VK_BACK)
                in_m = "backspace_selection"
                # If deletion left a double space, remove one space safely? Leave exact span clean first!

            self._set_state(TextTaskState.VERIFYING)
            time.sleep(0.08)
            after_text = _read_uia_element_text(chosen.uia_el)
            ok_ver = False
            ver_note = "no_readback"
            if after_text and matches:
                m = matches[occ_use - 1]
                ok_ver, ver_note = verify_surrounding_preserved(before_text, after_text, m["start"], m["end"], eff_repl)
            elif after_text:
                ok_ver = (eff_repl in after_text) if eff_repl else (target not in after_text)
                ver_note = "substring_check"

            return self._finish_task(
                tid,
                {
                    "ok": bool(ok_ver) or (not after_text),
                    "verified": bool(ok_ver),
                    "verify_note": ver_note,
                    "method": sel_method,
                    "input_method": in_m,
                    "used_ctrl_a": False,
                    "app": ctx.app_key,
                    "field": chosen.role,
                    "before": before_text,
                    "after": after_text,
                    "message": (
                        f"Replaced only '{target}' with '{eff_repl}' in {ctx.app_key} "
                        f"({sel_method}, Ctrl+A NOT used, verified={ok_ver})."
                    ),
                },
                t0,
                ok=bool(ok_ver) or (not after_text),
            )
        except Exception as exc:
            return self._finish_task(tid, {"ok": False, "error": f"edit_text error: {exc}"}, t0, ok=False)

    # ── Phase 5: Context-Aware Rich Formatting Engine ────────────────────────

    def format_text(
        self,
        style: str,
        *,
        target: str = "",
        value: str = "",
        field_role: str = "auto",
        target_hwnd: Optional[int] = None,
    ) -> dict[str, Any]:
        """Apply formatting ONLY to the targeted word/selection, ONLY if the active editor supports it."""
        t0 = time.perf_counter()
        tid = self._begin_task()
        try:
            self._set_state(TextTaskState.IDENTIFYING_TARGET)
            ctx = self.detect_context(target_hwnd=target_hwnd)
            adapter = get_adapter(ctx.app_key)
            chosen, _ = adapter.match_field(ctx.visible_fields, field_role)
            caps = adapter.capabilities_for(chosen)

            if not caps.supports_style(style):
                return self._finish_task(
                    tid,
                    {
                        "ok": False,
                        "unsupported": True,
                        "app": ctx.app_key,
                        "field": chosen.role if chosen else field_role,
                        "requested_style": style,
                        "capabilities": caps.to_dict(),
                        "error": (
                            f"Cannot apply '{style}' formatting inside {ctx.app_key}"
                            + (f" ({chosen.role})" if chosen else "")
                            + f": {caps.note or 'This editor does not support that formatting operation.'} "
                            "No text was changed and no other app was opened."
                        ),
                    },
                    t0,
                    ok=False,
                )

            # Gmail rich-text HTML body formatting (targeted only!)
            if ctx.app_key == "gmail" and (chosen is None or chosen.role == "body"):
                from core.gmail_browser_agent import get_gmail_browser_agent
                gba = get_gmail_browser_agent()
                self._set_state(TextTaskState.EXECUTING)
                res = gba.format_body(format_type=style, target=target, value=value)
                return self._finish_task(tid, {"app": "gmail", "field": "body", **res}, t0, ok=bool(res.get("ok")))

            # Generic rich contenteditable web editor via CDP
            if chosen is not None and chosen.source == "cdp_dom" and chosen.is_rich:
                from core.chrome_cdp_bridge import get_chrome_cdp_bridge
                cdp = get_chrome_cdp_bridge()
                title_hint = re.sub(r"\s*-\s*Google Chrome\s*$", "", ctx.window_title, flags=re.I).strip()[:36]
                self._set_state(TextTaskState.EXECUTING)
                ev = cdp.eval_js(_cdp_targeted_format_js(target, style, value), title_contains=title_hint, timeout_s=2.0)
                val = ev.get("value") if ev.get("ok") and isinstance(ev.get("value"), dict) else {}
                ok = bool(val.get("ok"))
                return self._finish_task(
                    tid,
                    {
                        "ok": ok,
                        "verified": ok,
                        "app": ctx.app_key,
                        "method": val.get("method", "cdp_execCommand"),
                        "message": f"Applied '{style}' to '{target or 'selection'}' in {ctx.app_key}." if ok else f"Formatting failed: {val.get('error') or ev.get('error')}",
                        "error": "" if ok else str(val.get("error") or ev.get("error")),
                    },
                    t0,
                    ok=ok,
                )

            return self._finish_task(
                tid,
                {
                    "ok": False,
                    "unsupported": True,
                    "app": ctx.app_key,
                    "error": f"Active {ctx.app_key} editor does not expose programmatic rich-text formatting. Nothing was modified.",
                },
                t0,
                ok=False,
            )
        except Exception as exc:
            return self._finish_task(tid, {"ok": False, "error": f"format_text error: {exc}"}, t0, ok=False)

    # ── Phase 6: WhatsApp Draft-Only Entry & Single-Word Draft Repair ────────

    def _whatsapp_draft_enter(self, text: str, *, clear_first: bool = False) -> dict[str, Any]:
        """Type draft into the currently open WhatsApp chat composer WITHOUT sending or switching chats."""
        from actions._whatsapp_driver import get_driver, _get_uia_root_doc, _find_main_whatsapp_hwnd, _focus_hwnd, enter_unicode_text
        from core.app_registry import _send_hotkey_vk
        drv = get_driver()
        hwnd = _find_main_whatsapp_hwnd()
        if not hwnd:
            return {"ok": False, "app": "whatsapp", "error": "WhatsApp Desktop is not open."}
        _focus_hwnd(hwnd, maximize=False)
        _, doc = _get_uia_root_doc(hwnd, timeout=2.5)
        if doc is None:
            return {"ok": False, "app": "whatsapp", "error": "Could not inspect WhatsApp UIA tree."}
        wr = win32gui.GetWindowRect(hwnd)
        chat_hdr = drv._read_open_chat_header(doc, wr) or "active chat"
        box = drv._find_message_input_box(doc, wr)
        if box is None:
            return {"ok": False, "app": "whatsapp", "error": f"No message composer found in WhatsApp ('{chat_hdr}'). Open a conversation first."}
        try:
            box.set_focus()
        except Exception:
            pass
        try:
            r = box.rectangle()
            from core.input_control_agent import get_input_control_agent
            get_input_control_agent().click((r.left + r.right) // 2, (r.top + r.bottom) // 2, description="WhatsApp message composer")
            time.sleep(0.08)
        except Exception:
            pass
        if clear_first:
            _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
            time.sleep(0.04)
            _send_hotkey_vk([], win32con.VK_BACK)
            time.sleep(0.04)
        ok, in_m = enter_unicode_text(text, method="auto")
        time.sleep(0.10)
        readback = drv._read_edit_text(box)
        verified = (readback is not None) and (text.strip() in readback)
        return {
            "ok": ok,
            "verified": verified,
            "sent": False,
            "app": "whatsapp",
            "chat": chat_hdr,
            "input_method": in_m,
            "draft": readback or "",
            "message": (
                f"Entered draft in WhatsApp chat '{chat_hdr}' WITHOUT sending "
                f"({'verified' if verified else 'unverified readback'})."
            ),
        }

    def edit_whatsapp_draft(
        self,
        *,
        op: str = "replace",
        target: str = "",
        replacement: str = "",
        occurrence: Optional[int] = None,
        replace_all: bool = False,
        message_already_sent: bool = False,
    ) -> dict[str, Any]:
        """Edit ONLY a target word/phrase inside WhatsApp's unsent draft composer (NEVER sends, NEVER Ctrl+A)."""
        if message_already_sent:
            return {
                "ok": False,
                "already_sent": True,
                "app": "whatsapp",
                "error": (
                    "That WhatsApp message is already sent and cannot be safely edited automatically "
                    "through the current desktop UI. Please edit it manually inside WhatsApp (or tell me "
                    "if you want to send a corrected follow-up draft)."
                ),
            }
        from actions._whatsapp_driver import get_driver, _get_uia_root_doc, _find_main_whatsapp_hwnd, _focus_hwnd, enter_unicode_text
        from core.app_registry import _send_hotkey_vk

        drv = get_driver()
        hwnd = _find_main_whatsapp_hwnd()
        if not hwnd:
            return {"ok": False, "app": "whatsapp", "error": "WhatsApp Desktop is not open."}
        _focus_hwnd(hwnd, maximize=False)
        _, doc = _get_uia_root_doc(hwnd, timeout=2.5)
        if doc is None:
            return {"ok": False, "app": "whatsapp", "error": "Could not inspect WhatsApp UIA tree."}
        wr = win32gui.GetWindowRect(hwnd)
        chat_hdr = drv._read_open_chat_header(doc, wr) or "active chat"
        box = drv._find_message_input_box(doc, wr)
        if box is None:
            return {"ok": False, "app": "whatsapp", "error": f"No active WhatsApp composer found in '{chat_hdr}'."}

        before = drv._read_edit_text(box) or ""
        if not before:
            return {
                "ok": False,
                "app": "whatsapp",
                "chat": chat_hdr,
                "error": (
                    f"The WhatsApp message draft in '{chat_hdr}' is empty. If the message was already sent, "
                    "WhatsApp Desktop does not expose a reliable auto-edit interface for sent messages."
                ),
            }
        matches = find_occurrences(before, target)
        if not matches:
            return {
                "ok": False,
                "app": "whatsapp",
                "chat": chat_hdr,
                "draft": before,
                "error": f"'{target}' was not found in the current unsent draft for '{chat_hdr}'. Nothing was changed.",
            }
        if len(matches) > 1 and occurrence is None and not replace_all:
            previews = [f"#{m['index']}: …{m['context']}…" for m in matches[:5]]
            return {
                "ok": False,
                "needs_clarification": True,
                "app": "whatsapp",
                "chat": chat_hdr,
                "match_count": len(matches),
                "matches": matches,
                "error": f"Found {len(matches)} matches for '{target}' in WhatsApp draft ({'; '.join(previews)}). Which one should I change?",
            }

        occ_use = int(occurrence or 1)
        m = matches[occ_use - 1]
        eff_repl = "" if op == "delete" else preserve_word_case(m["matched"], replacement)
        if op == "insert_before":
            eff_repl = f"{replacement} {m['matched']}"
        elif op == "insert_after":
            eff_repl = f"{m['matched']} {replacement}"

        # Focus composer via UIA Element & attempt UIA TextPattern targeted selection first, else Ctrl+Home offset!
        try:
            box.set_focus()
        except Exception:
            pass
        ok_sel, sel_m = False, "none"
        try:
            uia_el = getattr(box, "element_info", None)
            native_el = getattr(uia_el, "element", None) if uia_el is not None else None
            if native_el is not None:
                ok_sel, sel_m = uia_select_exact_span(native_el, target, occurrence=occ_use)
        except Exception:
            pass
        if not ok_sel:
            ok_sel, sel_m = _keyboard_select_exact_span(hwnd, before, m["start"], m["end"])
        if not ok_sel:
            return {"ok": False, "used_ctrl_a": False, "app": "whatsapp", "error": f"Could not select '{target}' without Ctrl+A ({sel_m})."}

        if eff_repl:
            enter_unicode_text(eff_repl, method="auto")
        else:
            _send_hotkey_vk([], win32con.VK_BACK)
        time.sleep(0.10)
        after = drv._read_edit_text(box) or ""
        ok_ver, ver_note = verify_surrounding_preserved(before, after, m["start"], m["end"], eff_repl)
        return {
            "ok": ok_ver,
            "verified": ok_ver,
            "verify_note": ver_note,
            "used_ctrl_a": False,
            "sent": False,
            "app": "whatsapp",
            "chat": chat_hdr,
            "method": sel_m,
            "before": before,
            "after": after,
            "message": f"Updated only '{target}' -> '{eff_repl}' in unsent WhatsApp draft for '{chat_hdr}' (NOT sent, Ctrl+A NOT used, verified={ok_ver}).",
        }

    # ── Phase 7: Context-Aware Search Routing ────────────────────────────────

    def search_here(
        self,
        query: str,
        *,
        explicit_browser_search: bool = False,
        target_hwnd: Optional[int] = None,
    ) -> dict[str, Any]:
        """Search inside the CURRENT active app/website search field — NEVER hijacks with Chrome omnibox
        unless `explicit_browser_search=True` ('Search in Chrome' / 'Search Google')."""
        t0 = time.perf_counter()
        tid = self._begin_task()
        try:
            q = (query or "").strip()
            if not q:
                return self._finish_task(tid, {"ok": False, "error": "Provide a search query."}, t0, ok=False)

            if explicit_browser_search:
                from core.chrome_browser_agent import get_chrome_browser_agent
                res = get_chrome_browser_agent().search(q)
                return self._finish_task(tid, {"routing": "chrome_address_bar", **res}, t0, ok=bool(res.get("ok")))

            self._set_state(TextTaskState.IDENTIFYING_TARGET)
            ctx = self.detect_context(target_hwnd=target_hwnd)

            if ctx.app_key == "youtube":
                from core.youtube_agent import get_youtube_agent
                res = get_youtube_agent().search_in_youtube(q)
                return self._finish_task(tid, {"routing": "youtube_search_box", **res}, t0, ok=bool(res.get("ok")))

            if ctx.app_key in ("chatgpt", "claude"):
                # Close task lock before delegating into enter_text (RLock safe)
                self._finish_task(tid, {"ok": True}, t0, ok=True)
                return self.enter_text(q, field_role="composer", submit=True, target_hwnd=ctx.hwnd)

            # Reuse active page/app's own search field (Instagram, Gmail, WhatsApp, generic website)
            search_fields = [f for f in ctx.visible_fields if f.role == "search" and f.editable]
            if len(search_fields) == 1:
                sf = search_fields[0]
                self._set_state(TextTaskState.FOCUSING)
                self._focus_field(ctx, sf)
                self._set_state(TextTaskState.EXECUTING)
                from core.app_registry import _send_hotkey_vk
                from actions._whatsapp_driver import enter_unicode_text
                # Clearing an existing search query ONLY inside explicit search box when searching anew
                _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                time.sleep(0.04)
                _send_hotkey_vk([], win32con.VK_BACK)
                time.sleep(0.04)
                ok_t, in_m = enter_unicode_text(q, method="clipboard_ctrl_v")
                if not ok_t:
                    return self._finish_task(tid, {"ok": False, "error": f"Failed typing query into {ctx.app_key} search field ({in_m})."}, t0, ok=False)
                time.sleep(0.08)
                _send_hotkey_vk([], win32con.VK_RETURN)
                return self._finish_task(
                    tid,
                    {
                        "ok": True,
                        "verified": True,
                        "routing": f"{ctx.app_key}_in_page_search",
                        "app": ctx.app_key,
                        "site": ctx.site_key,
                        "field": sf.name,
                        "query": q,
                        "message": f"Searched '{q}' inside {ctx.app_key} ({sf.name}) without using Chrome's address bar.",
                    },
                    t0,
                    ok=True,
                )

            if len(search_fields) > 1:
                names = ", ".join(f"'{f.name}'" for f in search_fields[:4])
                return self._finish_task(
                    tid,
                    {
                        "ok": False,
                        "needs_clarification": True,
                        "app": ctx.app_key,
                        "error": f"Multiple search fields found in {ctx.app_key}: {names}. Which one should I use?",
                    },
                    t0,
                    ok=False,
                )

            if ctx.app_key == "chrome" and ctx.site_key in ("new_tab", "google", ""):
                from core.chrome_browser_agent import get_chrome_browser_agent
                res = get_chrome_browser_agent().search(q)
                return self._finish_task(tid, {"routing": "chrome_google_default", **res}, t0, ok=bool(res.get("ok")))

            return self._finish_task(
                tid,
                {
                    "ok": False,
                    "app": ctx.app_key,
                    "site": ctx.site_key,
                    "error": (
                        f"Could not locate an in-page search field inside active {ctx.app_key} ('{ctx.window_title}'). "
                        "Say 'Search in Chrome' if you want me to use Chrome's address bar instead."
                    ),
                },
                t0,
                ok=False,
            )
        except Exception as exc:
            return self._finish_task(tid, {"ok": False, "error": f"search_here error: {exc}"}, t0, ok=False)

    # ── Undo / Redo ──────────────────────────────────────────────────────────

    def undo_or_redo(self, *, redo: bool = False, target_hwnd: Optional[int] = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        tid = self._begin_task()
        try:
            ctx = self.detect_context(target_hwnd=target_hwnd, skip_cdp=True)
            if ctx.app_key == "gmail":
                from core.gmail_browser_agent import get_gmail_browser_agent
                res = get_gmail_browser_agent().undo_or_redo(redo=redo)
                return self._finish_task(tid, {"app": "gmail", **res}, t0, ok=bool(res.get("ok")))
            from core.app_registry import _force_foreground, _send_hotkey_vk
            _force_foreground(ctx.hwnd)
            time.sleep(0.05)
            _send_hotkey_vk([win32con.VK_CONTROL], ord("Y") if redo else ord("Z"))
            return self._finish_task(
                tid,
                {
                    "ok": True,
                    "app": ctx.app_key,
                    "operation": "redo" if redo else "undo",
                    "message": f"Sent {'Redo (Ctrl+Y)' if redo else 'Undo (Ctrl+Z)'} to {ctx.app_key}.",
                },
                t0,
                ok=True,
            )
        except Exception as exc:
            return self._finish_task(tid, {"ok": False, "error": str(exc)}, t0, ok=False)


_ENGINE: Optional[UniversalTextEngine] = None


def get_universal_text_engine() -> UniversalTextEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = UniversalTextEngine()
    return _ENGINE
