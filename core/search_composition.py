"""
core/search_composition.py — Sections 4 & 5: Context-Sensitive Search Routing &
Dedicated Task-Scoped Search Composition State.

Solves:
  - Context-sensitive input targeting:
      * Active YouTube tab -> YouTube's in-page search box (NEVER Chrome's Ctrl+L address bar!)
      * "Type in the address bar" / "Open Chrome and search X" -> Chrome's address bar
      * "Search this website" -> Active website's in-page search field inside Chrome Document
  - Continuous multi-phrase search composition without premature submission:
      * "Type What is Python" -> types "What is Python" (does NOT submit)
      * "And What is OpenAI"  -> appends "And What is OpenAI" -> "What is Python And What is OpenAI" (does NOT erase or submit)
      * "Clear search" / "Replace search text" / "Cancel search"
      * "Search" / "Submit search" -> verifies complete query, submits ONCE, closes composition mode
  - Auto-exits composition state on submit, cancel, tab/window switch, or 45s idle timeout.
"""
from __future__ import annotations

import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from core.app_registry import _force_foreground
from core.chrome_browser_agent import get_chrome_browser_agent
from core.input_control_agent import get_input_control_agent


class SearchPhase(str, Enum):
    IDLE = "IDLE"
    YOUTUBE_OPENING = "YOUTUBE_OPENING"
    YOUTUBE_READY = "YOUTUBE_READY"
    SEARCH_INPUT_FOCUSED = "SEARCH_INPUT_FOCUSED"
    SEARCH_READY = "SEARCH_READY"
    QUERY_RECEIVED = "QUERY_RECEIVED"
    QUERY_TYPED = "QUERY_TYPED"
    SEARCH_REQUESTED = "SEARCH_REQUESTED"
    SEARCHING = "SEARCHING"
    RESULTS_VERIFIED = "RESULTS_VERIFIED"


_PREP_OR_PLACEHOLDER_PATTERNS = (
    r"^(?:what\s+i\s+(?:am\s+)?say(?:ing)?|what\s+i\s+dictate|my\s+(?:next\s+)?(?:command|query|text|words?))$",
    r"^(?:naan\s+sol(?:ra|dra|lu?ra|li)(?:dha|thu|radha|radhu)?|na\s+sol(?:ra|dra|li)(?:dha|thu)?)$",
    r"^(?:wait(?:\s+for\s+my\s+command)?|ready|nothing|none|blank|empty)$",
    r"^(?:youtube\s+)?search\s*(?:bar|box|field|input)$",
    # Full instruction wrappers in English, Tanglish, or Tamil script accidentally passed as `text`
    r"(?:open\s+panni|ஓபன்\s+பண்ணி|open\s+பண்ணி).*(?:na\w*\s+sol\w*|நான்\s+சொல்\S*)",
    r"நான்\s+சொல்\S*\s*(?:டைப்|சர்ச்|type|search)",
    r"(?:சர்ச்\s*(?:பார்|பாக்ஸ்)|search\s*(?:bar|box)).*(?:கிளிக்|வெயிட்|click|wait)",
    r"(?:type|search)\s+what\s+i\s+(?:am\s+)?say(?:ing)?",
)


def is_placeholder_or_prep_text(raw: str) -> bool:
    """Return True if text is empty or a dictation-preparation wrapper (English/Tanglish/Tamil)
    rather than an actual user query."""
    s = re.sub(r"\s+", " ", (raw or "").strip().lower()).strip(" .!?,;:'\"")
    if not s:
        return True
    return any(re.search(p, s, re.I) for p in _PREP_OR_PLACEHOLDER_PATTERNS)


@dataclass
class SearchCompositionState:
    active: bool = False
    phase: SearchPhase = SearchPhase.IDLE
    target_kind: str = ""  # "youtube" | "website" | "chrome_omnibox"
    target_app: str = "auto"  # "chrome" | "pwa" | "auto"
    site_key: str = ""
    window_hwnd: int = 0
    tab_title: str = ""
    accumulated_text: str = ""
    search_xy: Optional[tuple[int, int]] = None
    last_updated: float = 0.0
    idle_timeout_s: float = 45.0
    transitions: list[str] = field(default_factory=list)

    def is_expired(self, now: Optional[float] = None) -> bool:
        if not self.active:
            return True
        t = time.time() if now is None else now
        return (t - self.last_updated) > self.idle_timeout_s

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self.active and not self.is_expired(),
            "phase": self.phase.value if (self.active and not self.is_expired()) else SearchPhase.IDLE.value,
            "target_kind": self.target_kind,
            "target_app": self.target_app,
            "site_key": self.site_key,
            "window_hwnd": self.window_hwnd,
            "tab_title": self.tab_title,
            "accumulated_text": self.accumulated_text,
            "age_s": round(max(0.0, time.time() - self.last_updated), 1) if self.last_updated else 0.0,
            "transitions": list(self.transitions[-12:]),
        }


def strip_search_command_wrappers(raw: str) -> str:
    """Strip command wrapper verbs ('type', 'add', 'append', 'continue typing') without
    damaging meaningful conjunctions like 'And What is OpenAI'."""
    s = (raw or "").strip()
    if not s:
        return ""
    # Strip explicit leading command wrappers only
    s = re.sub(
        r"^(?:please\s+)?(?:type|enter|write|add|append|continue\s+(?:typing|writing)|also\s+type|also\s+add)\s+",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    # Strip explicit trailing wrapper phrases ("into youtube search", "in search bar", "without searching")
    s = re.sub(
        r"\s+(?:in(?:to)?\s+(?:the\s+)?(?:youtube\s+)?(?:search|address)\s*(?:bar|box|field)|without\s+(?:searching|submitting))\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    # Strip surrounding quotes if spoken/quoted
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    return s


def _join_no_duplicate(existing: str, addition: str) -> tuple[str, bool]:
    """Append `addition` to `existing` cleanly with a single space, preventing duplicate insertion.
    Returns (combined_text, was_already_present)."""
    ex = (existing or "").strip()
    ad = (addition or "").strip()
    if not ad:
        return ex, True
    if not ex:
        return ad, False
    ex_low = " ".join(ex.lower().split())
    ad_low = " ".join(ad.lower().split())
    if ex_low == ad_low or ex_low.endswith(" " + ad_low):
        return ex, True
    return f"{ex} {ad}", False


class SearchCompositionManager:
    """Thread-safe task-scoped Search Composition State manager for YouTube, websites, and Chrome."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = SearchCompositionState()

    def get_state(self) -> SearchCompositionState:
        with self._lock:
            if self._state.active and self._state.is_expired():
                self._state = SearchCompositionState()
            return self._state

    def _set_phase(self, phase: SearchPhase) -> None:
        with self._lock:
            self._state.phase = phase
            self._state.last_updated = time.time()
            self._state.transitions.append(phase.value)
            if len(self._state.transitions) > 20:
                self._state.transitions = self._state.transitions[-20:]

    def is_search_ready(self) -> bool:
        """True when ULTRON is actively waiting in SEARCH_READY for user dictation."""
        with self._lock:
            if not self._state.active or self._state.is_expired():
                self._state = SearchCompositionState()
                return False
            return self._state.phase == SearchPhase.SEARCH_READY

    def is_active_for_current_tab(self) -> bool:
        """Return True ONLY if composition mode is active, unexpired, and still on the same tab/window."""
        with self._lock:
            if not self._state.active or self._state.is_expired():
                self._state = SearchCompositionState()
                return False
            try:
                cba = get_chrome_browser_agent()
                ctx = cba.get_active_page_context(skip_url_read=True)
                if not ctx.get("ok"):
                    return False
                cur_hwnd = int(ctx.get("hwnd") or 0)
                cur_site = str(ctx.get("site") or "").lower()
                if self._state.window_hwnd and cur_hwnd and cur_hwnd != self._state.window_hwnd:
                    self._state = SearchCompositionState()
                    return False
                if self._state.target_kind == "youtube" and cur_site != "youtube":
                    self._state = SearchCompositionState()
                    return False
                return True
            except Exception:
                return False

    def _verify_input_has_keyboard_focus(self, el: Any = None, *, wait_s: float = 0.22) -> bool:
        """Fast bounded UIA check confirming an Edit/ComboBox or target search element has keyboard focus."""
        dl = time.perf_counter() + max(0.02, float(wait_s))
        while True:
            try:
                if el is not None:
                    try:
                        if bool(el.CurrentHasKeyboardFocus):
                            return True
                    except Exception:
                        pass
                from pywinauto.uia_defines import IUIA
                focused = IUIA().iuia.GetFocusedElement()
                if focused is not None:
                    ct_id = int(focused.CurrentControlType)
                    if ct_id in (50003, 50004):  # ComboBox=50003, Edit=50004
                        return True
                    nm = str(focused.CurrentName or "").lower()
                    if "search" in nm or "address" in nm:
                        return True
            except Exception:
                pass
            if time.perf_counter() >= dl:
                return False
            time.sleep(0.04)

    def focus_search_bar(
        self,
        *,
        explicit_target: str = "",
        open_youtube: bool = True,
        target_app: str = "auto",  # "chrome" | "pwa" | "auto"
        clear_first: bool = False,
    ) -> dict[str, Any]:
        """Phase 2 SEARCH_READY workflow:
          1. Respect active Chrome context: only targets YouTube when explicit_target='youtube' or YouTube is active.
          2. Locate the actual search input (YouTube in-page box for YouTube; Chrome address/search bar for Chrome).
          3. Click it with the real physical cursor.
          4. Verify keyboard focus via UIA GetFocusedElement() / CurrentHasKeyboardFocus.
          5. Enter SEARCH_READY state and WAIT — NEVER types anything or searches automatically!"""
        from core.app_registry import _send_hotkey_vk
        import win32con

        t0 = time.perf_counter()
        exp = (explicit_target or "").strip().lower()
        t_app = (target_app or "auto").strip().lower()
        transitions: list[str] = [SearchPhase.IDLE.value]

        if exp == "youtube":
            transitions.append(SearchPhase.YOUTUBE_OPENING.value)
            from core.youtube_agent import get_youtube_agent
            yt = get_youtube_agent()
            yt_res = yt.ensure_youtube_open(open_if_missing=open_youtube, target_app=t_app)
            if not yt_res.get("ok"):
                return {
                    "ok": False,
                    "verified": False,
                    "verification_status": "FAILED",
                    "operation": "focus_search_bar",
                    "state": SearchPhase.IDLE.value,
                    "error": yt_res.get("error") or "Could not open YouTube.",
                }
            hwnd = int(yt_res["hwnd"])
            title = str(yt_res.get("title") or "YouTube")
            target_kind = "youtube"
            transitions.append(SearchPhase.YOUTUBE_READY.value)
        else:
            tgt = self._resolve_target(exp)
            if not tgt.get("ok"):
                return {**tgt, "verified": False, "verification_status": "FAILED", "state": SearchPhase.IDLE.value}
            hwnd = int(tgt["hwnd"])
            title = str(tgt.get("title") or "")
            target_kind = str(tgt["target_kind"])

        _force_foreground(hwnd)
        inp = get_input_control_agent()

        if target_kind == "chrome_omnibox":
            inp.hotkey(["ctrl", "l"])
            focus_ok = self._verify_input_has_keyboard_focus(wait_s=0.20)
            if clear_first:
                _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                time.sleep(0.02)
                _send_hotkey_vk([], win32con.VK_BACK)
            transitions.extend([SearchPhase.SEARCH_INPUT_FOCUSED.value, SearchPhase.SEARCH_READY.value])
            with self._lock:
                self._state = SearchCompositionState(
                    active=True,
                    phase=SearchPhase.SEARCH_READY,
                    target_kind="chrome_omnibox",
                    target_app="chrome",
                    site_key="chrome",
                    window_hwnd=hwnd,
                    tab_title=title,
                    accumulated_text="",
                    last_updated=time.time(),
                    transitions=transitions,
                )
            return {
                "ok": True,
                "verified": focus_ok,
                "verification_status": "COMPLETED_AND_VERIFIED" if focus_ok else "UNVERIFIED",
                "operation": "focus_search_bar",
                "state": SearchPhase.SEARCH_READY.value,
                "transitions": transitions,
                "target_kind": "chrome_omnibox",
                "focus_verified": focus_ok,
                "typed_text": "",
                "submitted": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": "Chrome search bar is ready. Tell me what to type.",
            }

        # Locate actual in-page YouTube/website search bar (fast native C++ UIA!)
        xy, el, method = self._locate_inpage_search_box(hwnd, target_kind)
        if xy is None and target_kind == "youtube":
            dl_loc = time.perf_counter() + 2.0
            while xy is None and time.perf_counter() < dl_loc:
                time.sleep(0.15)
                xy, el, method = self._locate_inpage_search_box(hwnd, target_kind)
        if xy is None and target_kind == "youtube":
            inp.press_key("/")
            time.sleep(0.10)
            xy, el, method = self._locate_inpage_search_box(hwnd, target_kind)
            if not method:
                method = "youtube_slash_shortcut"

        if xy is None and not self._verify_input_has_keyboard_focus(el, wait_s=0.12):
            return {
                "ok": False,
                "verified": False,
                "verification_status": "FAILED",
                "operation": "focus_search_bar",
                "state": SearchPhase.IDLE.value,
                "error": f"Could not locate the {target_kind} search bar. Refused to hijack Chrome's address bar.",
            }

        if xy is not None:
            inp._raw_click(xy[0], xy[1], button="left", clicks=1, description=f"{target_kind} search bar")

        focus_ok = self._verify_input_has_keyboard_focus(el, wait_s=0.22)
        if not focus_ok and target_kind == "youtube":
            inp.press_key("/")
            focus_ok = self._verify_input_has_keyboard_focus(el, wait_s=0.22)

        if clear_first and focus_ok:
            _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
            time.sleep(0.03)
            _send_hotkey_vk([], win32con.VK_BACK)
            time.sleep(0.04)

        transitions.extend([SearchPhase.SEARCH_INPUT_FOCUSED.value, SearchPhase.SEARCH_READY.value])
        with self._lock:
            self._state = SearchCompositionState(
                active=True,
                phase=SearchPhase.SEARCH_READY,
                target_kind=target_kind,
                target_app=t_app,
                site_key=target_kind,
                window_hwnd=hwnd,
                tab_title=title,
                accumulated_text="",
                search_xy=xy,
                last_updated=time.time(),
                transitions=transitions,
            )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        label = "YouTube search bar" if target_kind == "youtube" else "search bar"
        return {
            "ok": focus_ok,
            "verified": focus_ok,
            "verification_status": "COMPLETED_AND_VERIFIED" if focus_ok else "FAILED",
            "operation": "focus_search_bar",
            "state": SearchPhase.SEARCH_READY.value if focus_ok else SearchPhase.IDLE.value,
            "transitions": transitions,
            "target_kind": target_kind,
            "target_app": t_app,
            "locate_method": method,
            "search_xy": list(xy) if xy else None,
            "focus_verified": focus_ok,
            "typed_text": "",
            "submitted": False,
            "elapsed_ms": elapsed_ms,
            "message": (
                f"{label.capitalize()} is ready. Tell me what to type."
                if focus_ok
                else f"Clicked {label}, but could not confirm keyboard focus."
            ),
        }

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            prev = self._state.to_dict()
            self._state = SearchCompositionState()
        return {
            "ok": True,
            "verified": True,
            "verification_status": "CANCELLED",
            "operation": "cancel_search_composition",
            "previous_state": prev,
            "message": "Cancelled search composition mode.",
        }

    # ── Target Detection & Focus Helpers ─────────────────────────────────────

    def _resolve_target(self, explicit_target: str = "") -> dict[str, Any]:
        """Decide whether to target YouTube's search bar, active website's search field, or Chrome's omnibox."""
        exp = (explicit_target or "").strip().lower()
        cba = get_chrome_browser_agent()
        st = cba.ensure_open_and_ready()
        if not st.get("ok"):
            return {"ok": False, "error": st.get("error") or "Google Chrome is not open."}
        hwnd = int(st["hwnd"])
        ctx = cba.get_active_page_context(hwnd)
        site = str(ctx.get("site") or "").lower()
        title = str(ctx.get("title") or "")
        url = str(ctx.get("url") or "")

        if exp in ("chrome", "omnibox", "chrome_omnibox", "address_bar", "address bar"):
            target_kind = "chrome_omnibox"
        elif exp == "youtube" or (not exp and site == "youtube"):
            target_kind = "youtube"
        elif not exp and site in ("chatgpt", "claude", "instagram", "gmail", "whatsapp", "google"):
            # NEVER route AI composers, Google search page, or active web apps to Chrome's address bar!
            target_kind = "website"
            if self._state.active and self._state.site_key != site:
                self._state = SearchCompositionState()
        elif exp in ("website", "site", "page", "this_website"):
            target_kind = "youtube" if site == "youtube" else "website"
        elif self._state.active and not self._state.is_expired() and self._state.window_hwnd == hwnd:
            if self._state.target_kind == "youtube" and site == "youtube":
                target_kind = "youtube"
            elif self._state.target_kind == "website" and self._state.site_key == site:
                target_kind = "website"
            else:
                self._state = SearchCompositionState()
                target_kind = "chrome_omnibox"
        else:
            target_kind = "chrome_omnibox"

        return {
            "ok": True,
            "hwnd": hwnd,
            "target_kind": target_kind,
            "site": site or "chrome",
            "title": title,
            "url": url,
            "rect": ctx.get("rect") or {},
        }

    def _locate_inpage_search_box(self, hwnd: int, target_kind: str) -> tuple[Optional[tuple[int, int]], Optional[Any], str]:
        """Locate YouTube's or the active website's in-page search box inside Chrome Document (~40-70ms via C++ UIA!)."""
        try:
            import ctypes
            from pywinauto.uia_defines import IUIA

            scale = 1.0
            try:
                dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
                if dpi >= 72:
                    scale = dpi / 96.0
            except Exception:
                pass

            iuia = IUIA().iuia
            root = iuia.ElementFromHandle(int(hwnd))
            # Find largest Document rect first
            c_doc = iuia.CreatePropertyCondition(30003, 50030)  # Document
            docs = root.FindAll(4, c_doc)
            if docs is None or docs.Length == 0:
                return None, None, ""
            best_doc = None
            best_area = 0
            best_dr = None
            for i in range(docs.Length):
                d = docs.GetElement(i)
                r = d.CurrentBoundingRectangle
                area = max(0, int(r.right - r.left)) * max(0, int(r.bottom - r.top))
                if area > best_area:
                    best_area = area
                    best_doc = d
                    best_dr = r
            if best_doc is None or best_dr is None:
                return None, None, ""

            header_limit_y = int(best_dr.top + (130 if target_kind == "youtube" else 520) * scale)
            min_w = int(140 * scale)

            c_cb = iuia.CreatePropertyCondition(30003, 50003)   # ComboBox
            c_ed = iuia.CreatePropertyCondition(30003, 50004)   # Edit
            c_or = iuia.CreateOrCondition(c_cb, c_ed)
            arr = best_doc.FindAll(4, c_or)
            best_cand = None
            if arr is not None:
                for i in range(arr.Length):
                    try:
                        el = arr.GetElement(i)
                        er = el.CurrentBoundingRectangle
                        ew, eh = int(er.right - er.left), int(er.bottom - er.top)
                        if ew < min_w or eh < 14 or er.top < best_dr.top or er.top > header_limit_y:
                            continue
                        nm = str(el.CurrentName or "").strip().lower()
                        ct_id = int(el.CurrentControlType)
                        score = 0
                        if "search" in nm or "find" in nm or "query" in nm:
                            score = 3
                        elif target_kind == "youtube" and ct_id == 50003 and ew >= int(220 * scale):
                            score = 2
                        elif er.top <= int(best_dr.top + 140 * scale) and ew >= int(220 * scale):
                            score = 1
                        if score > 0 and (best_cand is None or (score, ew) > (best_cand[0], best_cand[1])):
                            ct_nm = "combobox" if ct_id == 50003 else "edit"
                            best_cand = (score, ew, el, (int((er.left + er.right) // 2), int((er.top + er.bottom) // 2)), f"uia_{target_kind}_{ct_nm}")
                    except Exception:
                        continue
            if best_cand is not None:
                return best_cand[3], best_cand[2], best_cand[4]
        except Exception:
            pass
        return None, None, ""

    @staticmethod
    def _read_uia_element_value(el: Any) -> str:
        if el is None:
            return ""
        try:
            # Raw comtypes IUIAutomationElement ValuePattern (UIA_ValuePatternId = 10002)
            vp = el.GetCurrentPattern(10002)
            if vp is not None:
                from comtypes.gen.UIAutomationClient import IUIAutomationValuePattern
                v = vp.QueryInterface(IUIAutomationValuePattern).CurrentValue
                if v is not None:
                    return str(v)
        except Exception:
            pass
        try:
            v = el.iface_value.CurrentValue
            if v is not None:
                return str(v)
        except Exception:
            pass
        try:
            return str(el.CurrentName or "")
        except Exception:
            pass
        try:
            return str(el.window_text() or "")
        except Exception:
            return ""

    def _enter_inpage_text(
        self,
        hwnd: int,
        target_kind: str,
        *,
        mode: str,  # "type" | "append" | "clear" | "replace"
        text: str = "",
        old_text: str = "",
        clear_first: bool = False,
        submit: bool = False,
        occurrence: Optional[int] = None,
        replace_all: bool = False,
    ) -> dict[str, Any]:
        """Type/append/clear/replace/submit inside YouTube's or active website's actual in-page search box."""
        from actions._whatsapp_driver import enter_unicode_text
        from core.app_registry import _send_hotkey_vk
        import win32con

        t0 = time.perf_counter()
        _force_foreground(hwnd)
        time.sleep(0.08)

        inp = get_input_control_agent()
        xy, el, method = self._locate_inpage_search_box(hwnd, target_kind)
        if xy is None and target_kind == "youtube":
            # Safe YouTube shortcut '/' focuses YouTube's in-page search bar cleanly!
            inp.press_key("/")
            time.sleep(0.15)
            xy, el, method = self._locate_inpage_search_box(hwnd, target_kind)
        if xy is None:
            return {
                "ok": False,
                "verified": False,
                "error": f"Could not locate the in-page search bar for '{target_kind}'. Refusing to hijack Chrome's address bar.",
            }

        # Click the actual in-page search bar ONCE with real physical cursor (no duplicate glide!)
        inp._raw_click(xy[0], xy[1], button="left", clicks=1, description=f"{target_kind} search bar")
        time.sleep(0.06)

        # Read real current content from the input box
        live_existing = self._read_uia_element_value(el).strip()
        if live_existing.lower() in ("search", "\ufffc"):
            live_existing = ""
        # When arriving freshly from SEARCH_READY (brand-new user query), NEVER append onto leftover previous queries!
        fresh_from_ready = (
            mode == "type"
            and self._state.active
            and self._state.phase == SearchPhase.SEARCH_READY
            and not self._state.accumulated_text
        )
        if fresh_from_ready:
            clear_first = True
        elif not live_existing and self._state.active and self._state.target_kind == target_kind and self._state.window_hwnd == hwnd:
            live_existing = self._state.accumulated_text

        clean = strip_search_command_wrappers(text)

        if mode == "clear":
            _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
            time.sleep(0.04)
            _send_hotkey_vk([], win32con.VK_BACK)
            time.sleep(0.06)
            final_text = ""
        elif mode == "replace":
            # Strict targeted single-word/phrase replacement (NEVER Ctrl+A!)
            if old_text:
                from core.universal_text_engine import (
                    _keyboard_select_exact_span,
                    find_occurrences,
                    preserve_word_case,
                    uia_select_exact_span,
                    verify_surrounding_preserved,
                )
                if not live_existing:
                    return {
                        "ok": False,
                        "verified": False,
                        "used_ctrl_a": False,
                        "error": f"{target_kind}'s search box is empty; '{old_text}' was not found and nothing was changed.",
                    }
                matches = find_occurrences(live_existing, old_text)
                if not matches:
                    return {
                        "ok": False,
                        "verified": False,
                        "used_ctrl_a": False,
                        "error": f"'{old_text}' was not found in {target_kind}'s search box ('{live_existing[:80]}'); nothing was changed.",
                    }
                if len(matches) > 1 and occurrence is None and not replace_all:
                    previews = [f"#{m['index']}: …{m['context']}…" for m in matches[:5]]
                    return {
                        "ok": False,
                        "needs_clarification": True,
                        "match_count": len(matches),
                        "used_ctrl_a": False,
                        "error": f"Found {len(matches)} matches for '{old_text}' in {target_kind}'s search box ({'; '.join(previews)}). Which occurrence should I change?",
                    }
                idxs = list(range(len(matches), 0, -1)) if replace_all else [max(1, min(len(matches), int(occurrence or 1)))]
                work = live_existing
                sel_m = ""
                last_repl = clean
                for occ_i in idxs:
                    m = matches[occ_i - 1]
                    eff_repl = preserve_word_case(m["matched"], clean) if clean else ""
                    last_repl = eff_repl
                    ok_sel, sel_m = uia_select_exact_span(el, m["matched"], occurrence=occ_i)
                    if not ok_sel:
                        ok_sel, sel_m = _keyboard_select_exact_span(hwnd, work, m["start"], m["end"])
                    if not ok_sel:
                        return {
                            "ok": False,
                            "verified": False,
                            "used_ctrl_a": False,
                            "error": f"Could not precisely select '{old_text}' in {target_kind}'s search box without Ctrl+A ({sel_m}).",
                        }
                    if eff_repl:
                        enter_unicode_text(eff_repl, method="clipboard_ctrl_v")
                    else:
                        _send_hotkey_vk([], win32con.VK_BACK)
                    time.sleep(0.08)
                    xy2, el2, _ = self._locate_inpage_search_box(hwnd, target_kind)
                    work = self._read_uia_element_value(el2 or el).strip() or (work[:m["start"]] + eff_repl + work[m["end"]:])
                obs_rep = work
                if obs_rep.lower() in ("search", "\ufffc"):
                    obs_rep = ""
                if replace_all:
                    ok_ver, ver_note = ((last_repl.lower() in obs_rep.lower()) if last_repl else (old_text.lower() not in obs_rep.lower())), "replace_all"
                else:
                    m0 = matches[idxs[0] - 1]
                    ok_ver, ver_note = verify_surrounding_preserved(live_existing, obs_rep, m0["start"], m0["end"], last_repl)
                if submit and ok_ver:
                    _send_hotkey_vk([], win32con.VK_RETURN)
                with self._lock:
                    self._state.accumulated_text = "" if submit else obs_rep
                    self._state.active = not submit
                    self._state.last_updated = time.time()
                return {
                    "ok": bool(ok_ver),
                    "verified": bool(ok_ver),
                    "verify_note": ver_note,
                    "method": sel_m,
                    "used_ctrl_a": False,
                    "target_kind": target_kind,
                    "used_youtube_search_bar": target_kind == "youtube",
                    "used_chrome_omnibox": False,
                    "accumulated_text": obs_rep,
                    "submitted": submit,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "message": (
                        f"Replaced only '{old_text}' with '{last_repl}' in {target_kind}'s search bar "
                        f"({sel_m}, Ctrl+A NOT used, verified={ok_ver}): '{obs_rep}'."
                    ) if ok_ver else f"Failed: Targeted replace mismatch in {target_kind}'s search bar (got='{obs_rep[:80]}').",
                }
            # Explicit full replacement only when no `old_text` target word was supplied
            final_text = clean
            _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
            time.sleep(0.04)
            _send_hotkey_vk([], win32con.VK_BACK)
            time.sleep(0.05)
            if final_text:
                enter_unicode_text(final_text)
        else:
            # Default: APPEND (NEVER erase existing text unless clear_first=True!)
            if clear_first:
                final_text = clean
                _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                time.sleep(0.04)
                _send_hotkey_vk([], win32con.VK_BACK)
                time.sleep(0.05)
                if final_text:
                    enter_unicode_text(final_text)
            else:
                final_text, already = _join_no_duplicate(live_existing, clean)
                if clean and not already:
                    if live_existing:
                        # Move caret cleanly to END (never overwrite existing text!)
                        _send_hotkey_vk([], win32con.VK_END)
                        time.sleep(0.04)
                        enter_unicode_text(" " + clean)
                    else:
                        enter_unicode_text(clean)

        time.sleep(0.10)
        # Re-read search field to verify exact composed text ACTUALLY landed in the box!
        xy2, el2, _ = self._locate_inpage_search_box(hwnd, target_kind)
        observed = self._read_uia_element_value(el2 or el).strip()
        if observed.lower() in ("search", "\ufffc"):
            observed = ""

        # If nothing landed (e.g. Chrome Omnibox dropdown caught the first click) or text drifted,
        # dismiss any Omnibox dropdown with Escape, SetFocus + re-click YouTube search box, and retry ONCE!
        if final_text and (not observed or (clean and clean.lower() not in observed.lower())):
            try:
                inp.press_key("escape")
                time.sleep(0.03)
                target_el = el2 or el
                if target_el is not None:
                    try:
                        target_el.SetFocus()
                        time.sleep(0.03)
                    except Exception:
                        pass
                click_retry = xy2 or xy
                if click_retry is not None:
                    inp._raw_click(click_retry[0], click_retry[1], button="left", clicks=1, description=f"{target_kind} search bar (retry)")
                    time.sleep(0.05)
                _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                time.sleep(0.04)
                _send_hotkey_vk([], win32con.VK_BACK)
                time.sleep(0.04)
                enter_unicode_text(final_text)
                time.sleep(0.10)
                xy2, el2, _ = self._locate_inpage_search_box(hwnd, target_kind)
                observed = self._read_uia_element_value(el2 or el).strip()
                if observed.lower() in ("search", "\ufffc"):
                    observed = ""
            except Exception:
                pass

        # HONEST VERIFICATION (zero voice/task mismatch!): never report ok=True when text did NOT appear in the search box!
        if final_text and not observed:
            return {
                "ok": False,
                "verified": False,
                "verification_status": "FAILED",
                "operation": f"compose_{mode}",
                "target_kind": target_kind,
                "used_youtube_search_bar": target_kind == "youtube",
                "used_chrome_omnibox": False,
                "accumulated_text": "",
                "submitted": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "error": f"Could not type '{final_text}' into {target_kind}'s search bar — the search box remained empty.",
            }
        verified_text = observed if final_text else ""

        # Update task-scoped composition state
        cba = get_chrome_browser_agent()
        ctx_now = cba.get_active_page_context(hwnd, skip_url_read=True)
        prev_trans = list(self._state.transitions) if self._state.active else []
        if mode == "clear":
            new_phase = SearchPhase.SEARCH_READY
            prev_trans.append(SearchPhase.SEARCH_READY.value)
        elif not clean:
            new_phase = SearchPhase.SEARCH_READY
            prev_trans.append(SearchPhase.SEARCH_READY.value)
        else:
            new_phase = SearchPhase.QUERY_TYPED
            prev_trans.extend([SearchPhase.QUERY_RECEIVED.value, SearchPhase.QUERY_TYPED.value])
        with self._lock:
            self._state = SearchCompositionState(
                active=not submit,
                phase=SearchPhase.SEARCH_REQUESTED if submit else new_phase,
                target_kind=target_kind,
                target_app=self._state.target_app or "auto",
                site_key=str(ctx_now.get("site") or target_kind),
                window_hwnd=hwnd,
                tab_title=str(ctx_now.get("title") or ""),
                accumulated_text="" if submit else verified_text,
                search_xy=xy2 or xy,
                last_updated=time.time(),
                transitions=prev_trans[-20:],
            )

        if submit:
            return self._submit_inpage(hwnd, target_kind, expected_query=verified_text, search_xy=xy2 or xy)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        label = "YouTube's search bar" if target_kind == "youtube" else "the active website's search bar"
        if mode == "clear":
            msg = f"Cleared {label}. Ready for your text."
        elif not clean:
            msg = f"YouTube search bar is ready. Tell me what to type." if target_kind == "youtube" else f"Focused {label}. Tell me what to type."
        else:
            msg = f"Typed in {label}: '{verified_text}' (waiting — say 'Search' when ready)."
        return {
            "ok": True,
            "verified": True,
            "verification_status": "COMPLETED_AND_VERIFIED",
            "operation": f"compose_{mode}",
            "state": new_phase.value,
            "transitions": prev_trans[-12:],
            "target_kind": target_kind,
            "used_youtube_search_bar": target_kind == "youtube",
            "used_chrome_omnibox": False,
            "locate_method": method,
            "accumulated_text": verified_text,
            "submitted": False,
            "elapsed_ms": elapsed_ms,
            "message": msg,
        }

    def _submit_inpage(
        self,
        hwnd: int,
        target_kind: str,
        *,
        expected_query: str = "",
        search_xy: Optional[tuple[int, int]] = None,
    ) -> dict[str, Any]:
        """Submit the verified text already sitting in YouTube's or website's search box."""
        from core.app_registry import _send_hotkey_vk
        import win32con

        t0 = time.perf_counter()
        _force_foreground(hwnd)
        time.sleep(0.06)

        xy, el, method = self._locate_inpage_search_box(hwnd, target_kind)
        live_q = self._read_uia_element_value(el).strip()
        if live_q.lower() in ("search", "\ufffc"):
            live_q = ""
        final_q = live_q or expected_query or self._state.accumulated_text

        # Focus search box before pressing Enter so Enter ALWAYS submits the search bar!
        click_pt = xy or search_xy
        if click_pt is not None:
            inp = get_input_control_agent()
            inp._raw_click(click_pt[0], click_pt[1], button="left", clicks=1, description=f"{target_kind} search bar")
            time.sleep(0.05)

        cba = get_chrome_browser_agent()
        before_ctx = cba.get_active_page_context(hwnd, force_refresh=True)
        before_url = str(before_ctx.get("url") or "")
        before_title = str(before_ctx.get("title") or "")

        prev_trans = list(self._state.transitions) + [SearchPhase.SEARCH_REQUESTED.value, SearchPhase.SEARCHING.value]
        _send_hotkey_vk([], win32con.VK_RETURN)

        # Wait adaptively for page navigation / Polymer results swap (ALWAYS force_refresh=True for YouTube PWA!)
        after_url = before_url
        after_title = before_title
        verified = False
        q_toks = [tok for tok in re.split(r"\W+", final_q.lower()) if len(tok) >= 2]
        deadline = time.monotonic() + 4.5
        while time.monotonic() < deadline:
            time.sleep(0.14)
            ctx_a = cba.get_active_page_context(hwnd, force_refresh=True)
            after_url = str(ctx_a.get("url") or "")
            after_title = str(ctx_a.get("title") or "")
            if target_kind == "youtube":
                if "youtube.com/results" in after_url.lower() and (
                    not q_toks or any(tok in after_title.lower() or tok in urllib.parse.unquote_plus(after_url).lower() for tok in q_toks)
                ):
                    verified = True
                    break
            elif after_url != before_url or after_title != before_title:
                verified = True
                break

        if verified:
            prev_trans.extend([SearchPhase.RESULTS_VERIFIED.value, SearchPhase.IDLE.value])
        with self._lock:
            self._state = SearchCompositionState()

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": verified,
            "verified": verified,
            "verification_status": "COMPLETED_AND_VERIFIED" if verified else "UNVERIFIED",
            "operation": "compose_submit",
            "state": SearchPhase.IDLE.value,
            "transitions": prev_trans[-12:],
            "target_kind": target_kind,
            "used_youtube_search_bar": target_kind == "youtube",
            "used_chrome_omnibox": False,
            "submitted_query": final_q,
            "after_url": after_url,
            "after_title": after_title,
            "elapsed_ms": elapsed_ms,
            "message": (
                f"Submitted search '{final_q}' in {'YouTube' if target_kind == 'youtube' else 'website'} (tab: '{after_title}')."
                if verified
                else f"Pressed Enter in {target_kind} search bar for '{final_q}', but page navigation could not be confirmed."
            ),
        }

    # ── Public Composition API ───────────────────────────────────────────────

    def compose_type(self, text: str, *, explicit_target: str = "", clear_first: bool = False, target_app: str = "auto", submit: bool = False) -> dict[str, Any]:
        # ANTI-HALLUCINATION GUARD: never type empty/placeholder/prep phrases ('naan soldradha', 'what I say', etc.)
        # — focus the search bar and enter SEARCH_READY to wait for actual user speech instead!
        clean_chk = strip_search_command_wrappers(text)
        if is_placeholder_or_prep_text(clean_chk):
            return self.focus_search_bar(
                explicit_target=explicit_target,
                open_youtube=(explicit_target == "youtube"),
                target_app=target_app,
                clear_first=clear_first,
            )
        tgt = self._resolve_target(explicit_target)
        if not tgt.get("ok"):
            return tgt
        if tgt["target_kind"] in ("youtube", "website"):
            return self._enter_inpage_text(
                int(tgt["hwnd"]),
                tgt["target_kind"],
                mode="type",
                text=text,
                clear_first=clear_first,
                submit=submit,
            )
        # Chrome omnibox path
        cba = get_chrome_browser_agent()
        clean = strip_search_command_wrappers(text)
        if clear_first or not self.is_active_for_current_tab():
            r = cba.type_in_bar(clean, submit=False, clear_first=clear_first)
        else:
            r = cba.append_in_bar(clean, submit=False)
        obs = str(r.get("observed_text") or clean)
        with self._lock:
            self._state = SearchCompositionState(
                active=True,
                target_kind="chrome_omnibox",
                site_key="chrome",
                window_hwnd=int(tgt["hwnd"]),
                tab_title=str(tgt.get("title") or ""),
                accumulated_text=obs,
                last_updated=time.time(),
            )
        r["target_kind"] = "chrome_omnibox"
        r["used_chrome_omnibox"] = True
        r["accumulated_text"] = obs
        return r

    def compose_append(self, text: str, *, explicit_target: str = "", submit: bool = False) -> dict[str, Any]:
        tgt = self._resolve_target(explicit_target)
        if not tgt.get("ok"):
            return tgt
        if tgt["target_kind"] in ("youtube", "website"):
            return self._enter_inpage_text(
                int(tgt["hwnd"]),
                tgt["target_kind"],
                mode="append",
                text=text,
                clear_first=False,
                submit=submit,
            )
        cba = get_chrome_browser_agent()
        clean = strip_search_command_wrappers(text)
        r = cba.append_in_bar(clean, submit=submit)
        obs = str(r.get("observed_text") or clean)
        with self._lock:
            self._state = SearchCompositionState(
                active=not submit,
                target_kind="chrome_omnibox",
                site_key="chrome",
                window_hwnd=int(tgt["hwnd"]),
                tab_title=str(tgt.get("title") or ""),
                accumulated_text="" if submit else obs,
                last_updated=time.time(),
            )
        r["target_kind"] = "chrome_omnibox"
        r["used_chrome_omnibox"] = True
        r["accumulated_text"] = obs
        return r

    def compose_clear(self, *, explicit_target: str = "") -> dict[str, Any]:
        tgt = self._resolve_target(explicit_target)
        if not tgt.get("ok"):
            return tgt
        if tgt["target_kind"] in ("youtube", "website"):
            return self._enter_inpage_text(int(tgt["hwnd"]), tgt["target_kind"], mode="clear")
        cba = get_chrome_browser_agent()
        r = cba.clear_bar()
        with self._lock:
            self._state.accumulated_text = ""
            self._state.last_updated = time.time()
        return r

    def compose_replace(
        self,
        new_text: str,
        *,
        old_text: str = "",
        explicit_target: str = "",
        submit: bool = False,
        occurrence: Optional[int] = None,
        replace_all: bool = False,
    ) -> dict[str, Any]:
        tgt = self._resolve_target(explicit_target)
        if not tgt.get("ok"):
            return tgt
        if tgt["target_kind"] in ("youtube", "website"):
            return self._enter_inpage_text(
                int(tgt["hwnd"]),
                tgt["target_kind"],
                mode="replace",
                text=new_text,
                old_text=old_text,
                submit=submit,
                occurrence=occurrence,
                replace_all=replace_all,
            )
        cba = get_chrome_browser_agent()
        if old_text:
            r = cba.replace_in_bar(
                old_text,
                strip_search_command_wrappers(new_text),
                submit=submit,
                occurrence=occurrence,
                replace_all=replace_all,
            )
        else:
            r = cba.type_in_bar(strip_search_command_wrappers(new_text), submit=submit, clear_first=True)
        obs = str(r.get("observed_text") or new_text)
        with self._lock:
            self._state.accumulated_text = "" if submit else obs
            self._state.active = not submit
            self._state.last_updated = time.time()
        return r

    def compose_submit(self, *, explicit_target: str = "") -> dict[str, Any]:
        tgt = self._resolve_target(explicit_target)
        if not tgt.get("ok"):
            return tgt
        if tgt["target_kind"] in ("youtube", "website"):
            return self._submit_inpage(int(tgt["hwnd"]), tgt["target_kind"])
        cba = get_chrome_browser_agent()
        r = cba.submit_bar()
        with self._lock:
            self._state = SearchCompositionState()
        r["target_kind"] = "chrome_omnibox"
        return r


_composition_mgr: Optional[SearchCompositionManager] = None


def get_search_composition_manager() -> SearchCompositionManager:
    global _composition_mgr
    if _composition_mgr is None:
        _composition_mgr = SearchCompositionManager()
    return _composition_mgr
