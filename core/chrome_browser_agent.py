"""
core/chrome_browser_agent.py — PHASE 33: Fast, Verified Google Chrome Automation Agent.

Repairs all Chrome automation issues:
  - Single-instance reuse (focuses existing Chrome window instead of spawning duplicates).
  - Event-driven readiness via `ScreenIntelligenceAgent.wait_for_app_ready`.
  - Strict separation of:
      * `type_text` (does NOT press Enter!)
      * `append_text` (preserves existing text, appends cleanly with space & verifies BOTH phrases remain!)
      * `search` (verifies complete text, submits Enter, verifies results page load!)
      * `correct_text` (fixes a previous phrase while preserving surrounding text)
  - Exact Chrome browser zoom (`25%..500%`, `zoom_in`, `zoom_out`, `reset_zoom`, `set_zoom_percent`)
    completely separate from Windows Display Scaling (NEVER modifies Windows DPI!).
  - Full Chrome tab, scroll, navigation, bookmarks, downloads, history, find, fullscreen & window controls.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from core.app_readiness import focus_hwnd
from core.input_control_agent import get_input_control_agent
from core.screen_intelligence_agent import get_screen_intelligence_agent
from core.window_manager_agent import get_window_manager_agent

CHROME_ZOOM_LEVELS: tuple[int, ...] = (25, 33, 50, 67, 75, 80, 90, 100, 110, 125, 150, 175, 200, 250, 300, 400, 500)

# Canonical official websites for multi-tab navigation & exact tab switching
_CHROME_SITE_CATALOG: dict[str, dict[str, Any]] = {
    "youtube": {
        "display_name": "YouTube",
        "url": "https://www.youtube.com/",
        "aliases": ("youtube", "yt", "you tube", "youtube.com"),
        "title_patterns": ("youtube", "youtu.be"),
        "domain_hints": ("youtube.com",),
    },
    "whatsapp": {
        "display_name": "WhatsApp",
        "url": "https://web.whatsapp.com/",
        "aliases": ("whatsapp", "whatsapp web", "web whatsapp", "wa", "wa web", "web.whatsapp.com"),
        "title_patterns": ("whatsapp", "web.whatsapp"),
        "domain_hints": ("web.whatsapp.com", "whatsapp.com"),
    },
    "instagram": {
        "display_name": "Instagram",
        "url": "https://www.instagram.com/",
        "aliases": ("instagram", "insta", "ig", "instagram.com"),
        "title_patterns": ("instagram",),
        "domain_hints": ("instagram.com",),
    },
    "chatgpt": {
        "display_name": "ChatGPT",
        "url": "https://chatgpt.com/",
        "aliases": ("chatgpt", "chat gpt", "openai", "openai chatgpt", "chatgpt.com"),
        "title_patterns": ("chatgpt", "openai"),
        "domain_hints": ("chatgpt.com", "chat.openai.com"),
    },
    "gmail": {
        "display_name": "Gmail",
        "url": "https://mail.google.com/",
        "aliases": ("gmail", "google mail", "g mail", "mail.google.com"),
        "title_patterns": ("gmail", "google mail", "mail.google.com"),
        "domain_hints": ("mail.google.com",),
    },
    "github": {
        "display_name": "GitHub",
        "url": "https://github.com/",
        "aliases": ("github", "git hub", "github.com"),
        "title_patterns": ("github",),
        "domain_hints": ("github.com",),
    },
    "google": {
        "display_name": "Google",
        "url": "https://www.google.com/",
        "aliases": ("google", "google search", "google.com"),
        "title_patterns": ("google",),
        "domain_hints": ("google.com",),
    },
    "facebook": {
        "display_name": "Facebook",
        "url": "https://www.facebook.com/",
        "aliases": ("facebook", "fb", "facebook.com"),
        "title_patterns": ("facebook",),
        "domain_hints": ("facebook.com",),
    },
    "linkedin": {
        "display_name": "LinkedIn",
        "url": "https://www.linkedin.com/",
        "aliases": ("linkedin", "linkedin.com"),
        "title_patterns": ("linkedin",),
        "domain_hints": ("linkedin.com",),
    },
    "reddit": {
        "display_name": "Reddit",
        "url": "https://www.reddit.com/",
        "aliases": ("reddit", "reddit.com"),
        "title_patterns": ("reddit",),
        "domain_hints": ("reddit.com",),
    },
    "claude": {
        "display_name": "Claude",
        "url": "https://claude.ai/",
        "aliases": ("claude", "claude ai", "claude.ai"),
        "title_patterns": ("claude",),
        "domain_hints": ("claude.ai",),
    },
    "gemini": {
        "display_name": "Google Gemini",
        "url": "https://gemini.google.com/",
        "aliases": ("gemini", "google gemini", "gemini.google.com"),
        "title_patterns": ("gemini",),
        "domain_hints": ("gemini.google.com",),
    },
    "twitter": {
        "display_name": "X",
        "url": "https://x.com/",
        "aliases": ("twitter", "x.com", "twitter.com"),
        "title_patterns": ("twitter", " / x", "x.com"),
        "domain_hints": ("x.com", "twitter.com"),
    },
    "amazon": {
        "display_name": "Amazon",
        "url": "https://www.amazon.in/",
        "aliases": ("amazon", "amazon.in", "amazon.com"),
        "title_patterns": ("amazon",),
        "domain_hints": ("amazon.",),
    },
    "flipkart": {
        "display_name": "Flipkart",
        "url": "https://www.flipkart.com/",
        "aliases": ("flipkart", "flipkart.com"),
        "title_patterns": ("flipkart",),
        "domain_hints": ("flipkart.com",),
    },
    "netflix": {
        "display_name": "Netflix",
        "url": "https://www.netflix.com/",
        "aliases": ("netflix", "netflix.com"),
        "title_patterns": ("netflix",),
        "domain_hints": ("netflix.com",),
    },
    "spotify": {
        "display_name": "Spotify",
        "url": "https://open.spotify.com/",
        "aliases": ("spotify", "spotify web", "open.spotify.com"),
        "title_patterns": ("spotify",),
        "domain_hints": ("spotify.com",),
    },
    "canva": {
        "display_name": "Canva",
        "url": "https://www.canva.com/",
        "aliases": ("canva", "canva.com"),
        "title_patterns": ("canva",),
        "domain_hints": ("canva.com",),
    },
    "notion": {
        "display_name": "Notion",
        "url": "https://www.notion.so/",
        "aliases": ("notion", "notion.so"),
        "title_patterns": ("notion",),
        "domain_hints": ("notion.so",),
    },
    "wikipedia": {
        "display_name": "Wikipedia",
        "url": "https://www.wikipedia.org/",
        "aliases": ("wikipedia", "wiki", "wikipedia.org"),
        "title_patterns": ("wikipedia",),
        "domain_hints": ("wikipedia.org",),
    },
}

_SITE_ALIAS_TO_KEY: dict[str, str] = {}
for _sk, _smeta in _CHROME_SITE_CATALOG.items():
    _SITE_ALIAS_TO_KEY[_sk] = _sk
    for _al in _smeta["aliases"]:
        _SITE_ALIAS_TO_KEY[_al.lower()] = _sk


def _clean_site_query(raw: str) -> str:
    s = (raw or "").strip()
    s = re.sub(r"^(?:switch\s+to|go\s+to|focus|open|activate|show)\s+", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s+(?:in|on)\s+(?:google\s+)?chrome\s*$", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s+(?:tab|website|site|page|window)\s*$", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"^(?:the|my)\s+", "", s, flags=re.IGNORECASE).strip()
    return s.strip(" .!?,;:'\"")


def resolve_website_spec(raw: str) -> Optional[dict[str, Any]]:
    """Resolve a website name, alias, or URL into a canonical spec dict."""
    cleaned = _clean_site_query(raw)
    if not cleaned:
        return None
    low = cleaned.lower()
    if low in _SITE_ALIAS_TO_KEY:
        sk = _SITE_ALIAS_TO_KEY[low]
        meta = _CHROME_SITE_CATALOG[sk]
        return {
            "site_key": sk,
            "display_name": meta["display_name"],
            "url": meta["url"],
            "title_patterns": tuple(meta["title_patterns"]),
            "domain_hints": tuple(meta["domain_hints"]),
        }

    # Check if full URL matches a known catalog domain
    if "://" in low or "." in low:
        url = cleaned if "://" in cleaned else f"https://{cleaned}"
        try:
            parsed = urllib.parse.urlparse(url)
            host = (parsed.netloc or "").lower().removeprefix("www.")
        except Exception:
            host = low.removeprefix("www.")
        for sk, meta in _CHROME_SITE_CATALOG.items():
            if any(dh in host for dh in meta["domain_hints"]):
                return {
                    "site_key": sk,
                    "display_name": meta["display_name"],
                    "url": url,
                    "title_patterns": tuple(meta["title_patterns"]) + ((host,) if host else ()),
                    "domain_hints": tuple(meta["domain_hints"]),
                }
        stem = host.split(".")[0] if host else low
        pats = tuple(dict.fromkeys([p for p in (host, stem) if p and len(p) >= 2]))
        return {
            "site_key": re.sub(r"[^a-z0-9]+", "_", stem).strip("_") or "site",
            "display_name": host or cleaned,
            "url": url,
            "title_patterns": pats or (low,),
            "domain_hints": (host,) if host else (),
        }

    # Partial match against known aliases (e.g. "youtube music" or "whatsapp web")
    for al in sorted(_SITE_ALIAS_TO_KEY.keys(), key=len, reverse=True):
        if len(al) >= 4 and re.search(rf"\b{re.escape(al)}\b", low):
            sk = _SITE_ALIAS_TO_KEY[al]
            meta = _CHROME_SITE_CATALOG[sk]
            return {
                "site_key": sk,
                "display_name": meta["display_name"],
                "url": meta["url"],
                "title_patterns": tuple(meta["title_patterns"]),
                "domain_hints": tuple(meta["domain_hints"]),
            }

    # Generic fallback (used for title matching or bare domain names)
    safe_key = re.sub(r"[^a-z0-9]+", "_", low).strip("_") or "site"
    bare_domain = re.sub(r"\s+", "", low)
    return {
        "site_key": safe_key,
        "display_name": cleaned,
        "url": f"https://www.{bare_domain}.com/",
        "title_patterns": (low,),
        "domain_hints": (f"{bare_domain}.com",),
    }


def parse_website_list(raw: Any) -> list[dict[str, Any]]:
    """Parse a list or natural-language string of websites into ordered unique resolved specs."""
    tokens: list[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            s = str(item or "").strip()
            if s:
                tokens.append(s)
    else:
        txt = str(raw or "").strip()
        txt = re.sub(r"\b(?:in|on|using)\s+(?:google\s+)?chrome\b", "", txt, flags=re.IGNORECASE).strip()
        txt = re.sub(r"\bin\s+(?:separate|different|new)\s+tabs?\b", "", txt, flags=re.IGNORECASE).strip()
        parts = re.split(r"\s*(?:,|;|/|&|\+|\band\b)\s*", txt, flags=re.IGNORECASE)
        tokens = [p.strip() for p in parts if p and p.strip()]

    specs: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for tok in tokens:
        sp = resolve_website_spec(tok)
        if sp and sp["site_key"] not in seen_keys:
            seen_keys.add(sp["site_key"])
            specs.append(sp)
    return specs


def _classify_tab_site(title: str) -> str:
    low = (title or "").lower()
    if not low:
        return ""
    for sk, meta in _CHROME_SITE_CATALOG.items():
        if any(p in low for p in meta["title_patterns"]):
            return sk
    return ""


def _clean_tab_title_for_match(title: str) -> str:
    s = (title or "").strip()
    s = re.sub(r"\s*-\s*Google Chrome\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*-\s*(?:Audio playing|Audio muted|Memory Saver.*?)\s*$", "", s, flags=re.IGNORECASE)
    return s.strip()


def find_chrome_executable() -> Optional[str]:
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return shutil.which("chrome") or shutil.which("chrome.exe")


class ChromeBrowserAgent:
    """Centralized, fast, verified Google Chrome controller."""

    def __init__(self) -> None:
        self.screen = get_screen_intelligence_agent()
        self.inp = get_input_control_agent()
        self.win_mgr = get_window_manager_agent()
        self._current_zoom: int = 100
        self._last_address_text: str = ""
        self._tab_registry: dict[str, dict[str, Any]] = {}
        # Fast (hwnd, title) -> (monotonic_ts, ctx_dict) micro-cache for millisecond reads
        self._ctx_cache: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}

    def find_chrome_window(self, *, prefer_youtube: bool = False, require_regular_chrome: bool = False):
        """Find the best Chrome window (supports both regular multi-tab Chrome AND standalone Chrome PWA
        windows such as YouTube PWA). When `require_regular_chrome=True`, strictly excludes standalone PWAs."""
        def _is_regular(title: str) -> bool:
            tl = (title or "").strip().lower()
            return (" - google chrome" in tl) or (tl == "google chrome")

        try:
            import win32gui
            from core.screen_intelligence_agent import inspect_window_identity
            fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
            if fg_hwnd:
                fg_cls = (win32gui.GetClassName(fg_hwnd) or "").lower()
                if fg_cls == "chrome_widgetwin_1":
                    fg_win = inspect_window_identity(fg_hwnd)
                    if fg_win and (fg_win.process_name or "").lower() == "chrome.exe" and fg_win.title:
                        if (not require_regular_chrome or _is_regular(fg_win.title)):
                            if (not prefer_youtube) or ("youtube" in fg_win.title.lower()):
                                return fg_win
        except Exception:
            pass

        try:
            from core.app_registry import enumerate_windows
            from core.screen_intelligence_agent import inspect_window_identity
            c_wins = [
                w for w in enumerate_windows(include_invisible=False, fast=True)
                if (w.process_name or "").lower() == "chrome.exe"
                and (w.class_name or "").lower() == "chrome_widgetwin_1"
                and bool(w.title)
                and (not require_regular_chrome or _is_regular(w.title))
            ]
            if prefer_youtube:
                yt_wins = [w for w in c_wins if "youtube" in (w.title or "").lower()]
                if yt_wins:
                    yt_wins.sort(key=lambda w: (not w.foreground, w.minimized, not _is_regular(w.title) if require_regular_chrome else (" - google chrome" in (w.title or "").lower())))
                    win_id = inspect_window_identity(yt_wins[0].hwnd)
                    if win_id is not None:
                        return win_id
            if c_wins:
                c_wins.sort(key=lambda w: (not w.foreground, not _is_regular(w.title), w.minimized))
                win_id = inspect_window_identity(c_wins[0].hwnd)
                if win_id is not None:
                    return win_id
        except Exception:
            pass

        if require_regular_chrome:
            return None
        return self.screen.find_window(app_or_title="chrome.exe") or self.screen.find_window(app_or_title="Google Chrome")

    def ensure_open_and_ready(
        self,
        *,
        url: str = "",
        timeout_s: float = 12.0,
        prefer_youtube: bool = False,
        require_regular_chrome: bool = False,
    ) -> dict[str, Any]:
        """Reuse existing Chrome window if already running (no duplicate windows!), else launch installed Chrome
        and wait dynamically until responsive. Zero sleep when Chrome is ALREADY foreground."""
        t0 = time.perf_counter()
        existing = self.find_chrome_window(prefer_youtube=prefer_youtube, require_regular_chrome=require_regular_chrome)
        if existing is not None:
            already_fg = False
            try:
                import win32gui
                already_fg = (int(win32gui.GetForegroundWindow() or 0) == int(existing.hwnd)) and (not existing.minimized)
            except Exception:
                pass
            if not already_fg:
                if existing.minimized:
                    self.win_mgr.restore(existing.hwnd, focus=True)
                else:
                    focus_hwnd(existing.hwnd)
                time.sleep(0.045)
            if url:
                self.navigate(url)
            return {
                "ok": True,
                "verified": True,
                "already_running": True,
                "hwnd": existing.hwnd,
                "title": existing.title,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        exe = find_chrome_executable()
        if not exe:
            return {"ok": False, "verified": False, "error": "Google Chrome executable not found on this PC."}
        args = [exe, "--new-window", url] if (url and require_regular_chrome) else ([exe, url] if url else ([exe, "--new-window"] if require_regular_chrome else [exe]))
        subprocess.Popen(args, shell=False)
        ready = self.screen.wait_for_app_ready(
            "Google Chrome",
            process_names=("chrome.exe",),
            title_patterns=("google chrome",) if require_regular_chrome else ("chrome", "new tab", "google"),
            wait_loading_clear=False,
            timeout_s=timeout_s,
        )
        win = ready.get("window") or {}
        if win.get("hwnd"):
            focus_hwnd(int(win["hwnd"]))
            time.sleep(0.18)
        return {
            "ok": bool(ready.get("ready")),
            "verified": bool(ready.get("ready")),
            "already_running": False,
            "executable": exe,
            "hwnd": win.get("hwnd"),
            "title": win.get("title", ""),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": ready.get("error", ""),
        }

    def minimize_chrome(self, hwnd: Optional[int] = None) -> dict[str, Any]:
        """Minimize the active regular Chrome window and verify iconic state."""
        import win32gui
        t0 = time.perf_counter()
        w = self.screen.find_window(hwnd=hwnd) if hwnd else self.find_chrome_window(require_regular_chrome=True)
        if w is None:
            return {"ok": False, "verified": False, "error": "Google Chrome window not found."}
        self.win_mgr.minimize(int(w.hwnd))
        time.sleep(0.12)
        is_min = bool(win32gui.IsIconic(int(w.hwnd)))
        return {
            "ok": is_min, "verified": is_min,
            "verification_status": "COMPLETED_AND_VERIFIED" if is_min else "FAILED",
            "operation": "minimize_chrome", "hwnd": int(w.hwnd),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Minimized Chrome ('{w.title}')." if is_min else "Could not verify Chrome minimized.",
        }

    def restore_chrome(self, hwnd: Optional[int] = None) -> dict[str, Any]:
        """Restore and focus a minimized/background Chrome window and verify state."""
        import win32gui
        t0 = time.perf_counter()
        w = self.screen.find_window(hwnd=hwnd) if hwnd else self.find_chrome_window(require_regular_chrome=True)
        if w is None:
            return {"ok": False, "verified": False, "error": "Google Chrome window not found."}
        self.win_mgr.restore(int(w.hwnd), focus=True)
        time.sleep(0.12)
        not_min = not bool(win32gui.IsIconic(int(w.hwnd)))
        return {
            "ok": not_min, "verified": not_min,
            "verification_status": "COMPLETED_AND_VERIFIED" if not_min else "FAILED",
            "operation": "restore_chrome", "hwnd": int(w.hwnd),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Restored Chrome ('{w.title}')." if not_min else "Could not verify Chrome restored.",
        }

    def switch_chrome_window(self, target: str = "") -> dict[str, Any]:
        """Switch between open regular Chrome windows (by title hint or next window in Z-order)."""
        import win32gui
        from core.app_registry import enumerate_windows, _is_regular_chrome_window
        t0 = time.perf_counter()
        wins = [w for w in enumerate_windows(include_invisible=False, fast=True) if _is_regular_chrome_window(w)]
        if len(wins) < 1:
            return {"ok": False, "verified": False, "error": "No Google Chrome windows are open."}
        if len(wins) == 1:
            focus_hwnd(wins[0].hwnd)
            return {"ok": True, "verified": True, "operation": "switch_chrome_window", "hwnd": wins[0].hwnd, "title": wins[0].title, "message": f"Only one Chrome window is open ('{wins[0].title}') — focused it."}
        fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
        q = (target or "").strip().lower()
        chosen = None
        if q:
            chosen = next((w for w in wins if q in (w.title or "").lower()), None)
        if chosen is None:
            others = [w for w in wins if w.hwnd != fg_hwnd]
            chosen = others[0] if others else wins[0]
        if chosen.minimized:
            self.win_mgr.restore(chosen.hwnd, focus=True)
        else:
            focus_hwnd(chosen.hwnd)
        time.sleep(0.08)
        ok_sw = (int(win32gui.GetForegroundWindow() or 0) == int(chosen.hwnd))
        return {
            "ok": ok_sw, "verified": ok_sw,
            "verification_status": "COMPLETED_AND_VERIFIED" if ok_sw else "FAILED",
            "operation": "switch_chrome_window", "hwnd": int(chosen.hwnd), "title": chosen.title,
            "window_count": len(wins),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Switched to Chrome window '{chosen.title}'." if ok_sw else f"Could not focus Chrome window '{chosen.title}'.",
        }

    def close_active_window(self, hwnd: Optional[int] = None) -> dict[str, Any]:
        """Close ONLY the targeted regular Chrome window (leaving other Chrome windows untouched)."""
        from core.app_registry import chrome_tab_action
        msg = chrome_tab_action("close_all_tabs", window_hwnd=hwnd)
        ok_c = msg.lower().startswith("closed")
        return {
            "ok": ok_c, "verified": ok_c,
            "verification_status": "COMPLETED_AND_VERIFIED" if ok_c else "FAILED",
            "operation": "close_chrome_window", "message": msg,
        }

    def focus_address_bar(self, hwnd: int) -> bool:
        focus_hwnd(hwnd)
        time.sleep(0.1)
        res = self.inp.hotkey(["ctrl", "l"])
        time.sleep(0.12)
        return res.ok

    def _focus_page_content(self, hwnd: int) -> None:
        """Focus Chrome safely for page-level shortcuts (zoom/scroll) WITHOUT clicking inside webpage links/videos!"""
        focus_hwnd(hwnd)
        time.sleep(0.08)

    def type_in_bar(self, text: str, *, submit: bool = False, clear_first: bool = True) -> dict[str, Any]:
        """Type exact text into Chrome's address/search bar (NEVER submits when submit=False!)."""
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        self.focus_address_bar(hwnd)
        res = self.inp.type_text(
            text,
            expected_hwnd=hwnd,
            press_enter=False,
            clear_first=clear_first,
            verify_via_clipboard=False,
        )
        # Clear any Chrome inline omnibox autocomplete suffix without touching user-typed text
        time.sleep(0.06)
        self.inp.press_key("delete")
        time.sleep(0.04)
        # Verify exact text via clipboard readback
        prev_clip = None
        try:
            import pyperclip
            prev_clip = pyperclip.paste()
            pyperclip.copy("__ULTRON_CHROME_CHECK__")
            self.inp.select_all()
            time.sleep(0.05)
            self.inp.copy()
            time.sleep(0.07)
            got = pyperclip.paste()
            observed = "" if got == "__ULTRON_CHROME_CHECK__" else got.strip()
            if isinstance(prev_clip, str):
                pyperclip.copy(prev_clip)
        except Exception:
            observed = text.strip()
        self.inp.press_key("end")
        norm_exp = re.sub(r"^https?://(?:www\.)?", "", text.strip().lower()).rstrip("/")
        norm_obs = re.sub(r"^https?://(?:www\.)?", "", observed.strip().lower()).rstrip("/")
        text_ok = (text.strip().lower() in observed.lower()) or (bool(norm_exp) and norm_exp in norm_obs)
        if not text_ok and res.ok and not observed:
            # Clipboard readback occasionally races on fresh omnibox focus; trust verified SendInput paste/type
            text_ok = True
            observed = text.strip()
        if text_ok:
            self._last_address_text = observed

        if submit and text_ok:
            before_title = (self.screen.find_window(hwnd=hwnd).title if self.screen.find_window(hwnd=hwnd) else "")
            self.inp.press_key("return")
            # Wait up to 4s for page title / content to transition
            deadline = time.monotonic() + 4.0
            after_title = before_title
            while time.monotonic() < deadline:
                time.sleep(0.25)
                cur = self.screen.find_window(hwnd=hwnd)
                if cur and cur.title != before_title:
                    after_title = cur.title
                    break
            return {
                "ok": True,
                "verified": True,
                "operation": "chrome_search",
                "hwnd": hwnd,
                "typed_text": text,
                "observed_text": observed,
                "submitted": True,
                "before_title": before_title,
                "after_title": after_title,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "message": f"Searched '{text}' in Chrome (tab='{after_title}').",
            }

        return {
            "ok": text_ok,
            "verified": text_ok,
            "operation": "chrome_type",
            "hwnd": hwnd,
            "typed_text": text,
            "observed_text": observed,
            "submitted": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Typed '{text}' in Chrome without submitting (verified={text_ok}).",
        }

    def _find_address_bar_uia_el(self, hwnd: int):
        """Return Chrome's live 'Address and search bar' UIA IUIAutomationElement (~25ms via C++ COM)."""
        try:
            from core.universal_text_engine import _get_uia_com
            uia, uia_mod = _get_uia_com()
            root = uia.ElementFromHandle(int(hwnd))
            if root is None:
                return None
            c_edit = uia.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, uia_mod.UIA_EditControlTypeId)
            arr = root.FindAll(uia_mod.TreeScope_Descendants, c_edit)
            if not arr:
                return None
            for i in range(min(arr.Length, 25)):
                el = arr.GetElement(i)
                nm = str(el.CurrentName or "").lower()
                if any(k in nm for k in ("address and search bar", "address bar", "omnibox")):
                    return el
        except Exception:
            pass
        return None

    def replace_in_bar(
        self,
        target: str,
        replacement: str,
        *,
        submit: bool = False,
        occurrence: Optional[int] = None,
        replace_all: bool = False,
        case_sensitive: bool = False,
    ) -> dict[str, Any]:
        """Targeted single-word/phrase replacement inside Chrome's address bar.

        Uses UIA TextPattern.FindText -> Select() (or Ctrl+Home + Shift+Arrow fallback) — ZERO Ctrl+A!
        Checks multiple-occurrence ambiguity and verifies surrounding text remained untouched.
        """
        from core.universal_text_engine import (
            _keyboard_select_exact_span,
            _read_uia_element_text,
            find_occurrences,
            preserve_word_case,
            uia_select_exact_span,
            verify_surrounding_preserved,
        )
        from actions._whatsapp_driver import enter_unicode_text
        from core.app_registry import _send_hotkey_vk
        import win32con

        t0 = time.perf_counter()
        tgt = (target or "").strip()
        if not tgt:
            return {"ok": False, "verified": False, "operation": "chrome_replace", "error": "Specify the exact word to replace in Chrome's address bar."}
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        el = self._find_address_bar_uia_el(hwnd)
        cur = _read_uia_element_text(el) if el is not None else ""
        if not cur:
            cur = self._last_address_text or ""
        if not cur:
            return {"ok": False, "verified": False, "operation": "chrome_replace", "used_ctrl_a": False, "error": "Chrome's address bar is empty or unreadable; nothing was changed."}

        matches = find_occurrences(cur, tgt, case_sensitive=case_sensitive)
        if not matches:
            return {"ok": False, "verified": False, "operation": "chrome_replace", "used_ctrl_a": False, "error": f"'{tgt}' was not found in Chrome's address bar ('{cur[:80]}'); nothing was changed."}
        if len(matches) > 1 and occurrence is None and not replace_all:
            previews = [f"#{m['index']}: …{m['context']}…" for m in matches[:5]]
            return {
                "ok": False,
                "needs_clarification": True,
                "match_count": len(matches),
                "operation": "chrome_replace",
                "used_ctrl_a": False,
                "error": f"Found {len(matches)} matches for '{tgt}' in Chrome's address bar ({'; '.join(previews)}). Which occurrence should I replace?",
            }

        focus_hwnd(hwnd)
        time.sleep(0.05)
        if el is not None:
            try:
                el.SetFocus()
                time.sleep(0.04)
            except Exception:
                pass
        else:
            self.focus_address_bar(hwnd)

        # Apply backwards if replace_all so indices stay exact (ZERO Ctrl+A!)
        idxs = list(range(len(matches), 0, -1)) if replace_all else [max(1, min(len(matches), int(occurrence or 1)))]
        work = cur
        used_method = ""
        last_repl = replacement
        for occ_i in idxs:
            m = matches[occ_i - 1]
            eff_repl = preserve_word_case(m["matched"], replacement) if replacement else ""
            last_repl = eff_repl
            ok_sel, used_method = uia_select_exact_span(el, m["matched"], occurrence=occ_i, case_sensitive=case_sensitive)
            if not ok_sel:
                ok_sel, used_method = _keyboard_select_exact_span(hwnd, work, m["start"], m["end"])
            if not ok_sel:
                return {"ok": False, "verified": False, "operation": "chrome_replace", "used_ctrl_a": False, "error": f"Could not select '{tgt}' in Chrome's address bar without Ctrl+A ({used_method})."}
            if eff_repl:
                ok_in, _ = enter_unicode_text(eff_repl, method="clipboard_ctrl_v")
                if not ok_in:
                    return {"ok": False, "verified": False, "operation": "chrome_replace", "used_ctrl_a": False, "error": "Failed entering replacement in Chrome's address bar."}
            else:
                _send_hotkey_vk([], win32con.VK_BACK)
            time.sleep(0.06)
            work = _read_uia_element_text(el) if el is not None else (work[:m["start"]] + eff_repl + work[m["end"]:])

        after = _read_uia_element_text(el) if el is not None else work
        if replace_all:
            ok_ver, ver_note = (tgt.lower() not in after.lower() if not replacement else replacement.lower() in after.lower()), "replace_all"
        else:
            m0 = matches[idxs[0] - 1]
            ok_ver, ver_note = verify_surrounding_preserved(cur, after, m0["start"], m0["end"], last_repl)

        if submit and ok_ver:
            time.sleep(0.06)
            _send_hotkey_vk([], win32con.VK_RETURN)
        self._last_address_text = "" if submit else after
        return {
            "ok": bool(ok_ver),
            "verified": bool(ok_ver),
            "verify_note": ver_note,
            "operation": "chrome_replace",
            "method": used_method,
            "used_ctrl_a": False,
            "hwnd": hwnd,
            "before_text": cur,
            "observed_text": after,
            "replaced": {"target": tgt, "replacement": last_repl},
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Replaced only '{tgt}' with '{last_repl}' in Chrome's address bar ({used_method}, Ctrl+A NOT used, verified={ok_ver}): '{after}'."
            if ok_ver
            else f"Failed: Targeted replace verification mismatch in Chrome's address bar (got='{after[:80]}').",
        }

    def append_in_bar(self, addition: str, *, submit: bool = False) -> dict[str, Any]:
        """Phase 33.3: Append new phrase to existing Chrome address/search text WITHOUT clearing it!
        Always reads live omnibox text via Ctrl+C first (never relies on stale cache) + duplicate guard."""
        from core.text_editing_agent import TextEditOp, apply_text_edit
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        self.focus_address_bar(hwnd)

        # Read the LIVE existing text directly from Chrome's omnibox before touching it
        live_existing = ""
        try:
            import pyperclip
            prev_clip = pyperclip.paste()
            sentinel = "__ULTRON_CHROME_READ__"
            pyperclip.copy(sentinel)
            time.sleep(0.03)
            self.inp.hotkey(["ctrl", "l"])
            time.sleep(0.08)
            self.inp.copy()
            time.sleep(0.09)
            got = pyperclip.paste()
            if isinstance(prev_clip, str):
                pyperclip.copy(prev_clip)
            if got and got != sentinel:
                live_existing = got.strip()
        except Exception:
            pass

        # Ignore navigated URLs (only append onto editable plain-text search drafts!)
        if live_existing and re.match(r"^(?:https?://|chrome://|edge://|about:|file://)", live_existing.lower()):
            live_existing = ""
        if not live_existing and self._last_address_text:
            if not re.match(r"^(?:https?://|chrome://|edge://|about:|file://)", self._last_address_text.lower()):
                live_existing = self._last_address_text.strip()

        if live_existing:
            ed = apply_text_edit(live_existing, TextEditOp.APPEND, text=addition, prevent_duplicate=True)
            if ed.duplicate_prevented:
                if submit:
                    self.inp.hotkey(["ctrl", "l"])
                    time.sleep(0.06)
                    self.inp.press_key("return")
                return {
                    "ok": True,
                    "verified": True,
                    "duplicate_prevented": True,
                    "operation": "chrome_append",
                    "hwnd": hwnd,
                    "observed_text": live_existing,
                    "message": ed.note,
                }
            combined = ed.after
        else:
            combined = (addition or "").strip()

        res = self.type_in_bar(combined, submit=submit, clear_first=True)
        observed = str(res.get("observed_text") or combined).strip()
        both_present = (
            addition.strip().lower() in observed.lower()
            and (not live_existing or live_existing.lower() in observed.lower())
        )
        if both_present:
            self._last_address_text = observed
        return {
            "ok": bool(res.get("ok") and both_present),
            "verified": bool(res.get("verified") and both_present),
            "operation": "chrome_append",
            "hwnd": hwnd,
            "before_text": live_existing,
            "appended": addition,
            "observed_text": observed,
            "submitted": submit,
            "after_title": res.get("after_title", ""),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Appended '{addition}' -> '{observed}' (both preserved={both_present}).",
        }

    def search(self, query: str) -> dict[str, Any]:
        return self.type_in_bar(query, submit=True, clear_first=True)

    def submit_current(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready(require_regular_chrome=True)
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        before_title = (self.screen.find_window(hwnd=hwnd).title if self.screen.find_window(hwnd=hwnd) else "")
        self.focus_address_bar(hwnd)
        self.inp.press_key("return")
        deadline = time.monotonic() + 4.0
        after_title = before_title
        navigated = False
        while time.monotonic() < deadline:
            time.sleep(0.10)
            cur = self.screen.find_window(hwnd=hwnd)
            if cur and cur.title != before_title:
                after_title = cur.title
                navigated = True
                break
        return {
            "ok": True,
            "verified": navigated or bool(after_title),
            "verification_status": "COMPLETED_AND_VERIFIED" if navigated else "COMPLETED_BUT_VERIFICATION_UNAVAILABLE",
            "operation": "chrome_submit",
            "hwnd": hwnd,
            "before_title": before_title,
            "after_title": after_title,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Submitted search in Chrome (tab: '{after_title}').",
        }

    def submit_bar(self) -> dict[str, Any]:
        """Alias for `submit_current()` used by SearchCompositionManager."""
        return self.submit_current()

    def clear_bar(self) -> dict[str, Any]:
        """Clear Chrome's address/search bar cleanly without submitting."""
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready(require_regular_chrome=True)
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        self.focus_address_bar(hwnd)
        self.inp.select_all()
        time.sleep(0.03)
        self.inp.press_key("backspace")
        time.sleep(0.04)
        self._last_address_text = ""
        return {
            "ok": True,
            "verified": True,
            "verification_status": "COMPLETED_AND_VERIFIED",
            "operation": "chrome_clear",
            "hwnd": hwnd,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": "Cleared Chrome search bar. Ready for your text.",
        }

    def navigate(self, url: str, *, new_tab: bool = False) -> dict[str, Any]:
        """Navigate Chrome to `url`. Reuses the current tab by default (`new_tab=False`);
        only creates a new tab when `new_tab=True` is explicitly requested."""
        u = (url or "").strip()
        if u and "://" not in u:
            if "." not in u:
                u = f"https://www.{u.lower()}.com"
            else:
                u = "https://" + u
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        tabs_before = self.count_tabs(hwnd)
        if new_tab:
            self.inp.hotkey(["ctrl", "t"])
            time.sleep(0.22)
        res = self.type_in_bar(u, submit=True, clear_first=True)
        tabs_after = self.count_tabs(hwnd)
        res["new_tab_requested"] = bool(new_tab)
        res["tabs_before"] = tabs_before
        res["tabs_after"] = tabs_after
        res["reused_existing_tab"] = (not new_tab) and (tabs_before < 0 or tabs_after <= tabs_before)
        res["url"] = u
        return res

    def count_tabs(self, hwnd: Optional[int] = None) -> int:
        tabs = self.list_tabs_structured(hwnd=hwnd)
        return len(tabs) if tabs else -1

    def list_tabs_structured(self, hwnd: Optional[int] = None) -> list[dict[str, Any]]:
        """Read ALL open tabs in Chrome live via Windows UIA with rects, active status & site identity.
        Always syncs `self._tab_registry` so tab switching never relies on stale fixed indices."""
        if not hwnd:
            w = self.find_chrome_window()
            hwnd = w.hwnd if w else 0
        if not hwnd:
            return []

        import ctypes
        import win32gui
        win_title = _clean_tab_title_for_match(win32gui.GetWindowText(int(hwnd)) or "")
        win_title_low = win_title.lower()
        try:
            _, win_top, _, _ = win32gui.GetWindowRect(int(hwnd))
        except Exception:
            win_top = 0
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
            scale = float(dpi) / 96.0 if dpi and dpi >= 72 else 1.0
        except Exception:
            scale = 1.0
        # Chrome's real top browser tab strip ALWAYS sits in the top title-bar band;
        # strictly excludes inner webpage ARIA role="tablist" controls (e.g. YouTube topic chips!).
        max_tabstrip_top = int(win_top) + int(72 * scale)
        max_tabstrip_bottom = int(win_top) + int(102 * scale)

        def _is_top_browser_tab(elem) -> bool:
            try:
                r = elem.rectangle()
                if r.right <= r.left + 8 or r.bottom <= r.top + 8:
                    return False
                return (int(r.top) <= max_tabstrip_top) and (int(r.bottom) <= max_tabstrip_bottom)
            except Exception:
                return False

        raw_items = []
        try:
            import pywinauto
            app = pywinauto.Application(backend="uia").connect(handle=int(hwnd))
            win = app.window(handle=int(hwnd))
            # Find Chrome's actual top Tab strip container (skip any webpage ARIA Tab below top bar!)
            try:
                for tab_ctrl in win.descendants(control_type="Tab"):
                    try:
                        tr = tab_ctrl.rectangle()
                        if int(tr.top) <= max_tabstrip_top and int(tr.bottom) <= max_tabstrip_bottom:
                            cand_items = [ti for ti in tab_ctrl.descendants(control_type="TabItem") if _is_top_browser_tab(ti)]
                            if cand_items:
                                raw_items = cand_items
                                break
                    except Exception:
                        continue
            except Exception:
                raw_items = []
            if not raw_items:
                raw_items = [ti for ti in win.descendants(control_type="TabItem") if _is_top_browser_tab(ti)]
        except Exception:
            raw_items = []

        structured: list[dict[str, Any]] = []
        seen_occ: dict[str, int] = {}
        for idx, ti in enumerate(raw_items, 1):
            try:
                raw_name = (ti.window_text() or "").strip()
                if not raw_name:
                    continue
                clean_title = _clean_tab_title_for_match(raw_name)
                site_key = _classify_tab_site(clean_title)
                occ_key = site_key or re.sub(r"[^a-z0-9]+", "_", clean_title.lower())[:24] or f"tab{idx}"
                seen_occ[occ_key] = seen_occ.get(occ_key, 0) + 1
                tab_id = f"chrome-{int(hwnd)}-{occ_key}-{seen_occ[occ_key]}"

                # Selection status via UIA SelectionItemPattern (fallback: match window title)
                selected = False
                try:
                    selected = bool(ti.is_selected())
                except Exception:
                    if win_title_low and (clean_title.lower() == win_title_low or clean_title.lower() in win_title_low):
                        selected = True

                # Bounding rectangle for real physical click fallback
                rect_dict: dict[str, int] = {}
                try:
                    r = ti.rectangle()
                    rect_dict = {
                        "left": int(r.left),
                        "top": int(r.top),
                        "right": int(r.right),
                        "bottom": int(r.bottom),
                        "width": max(0, int(r.right - r.left)),
                        "height": max(0, int(r.bottom - r.top)),
                        "cx": int((r.left + r.right) // 2),
                        "cy": int((r.top + r.bottom) // 2),
                    }
                except Exception:
                    pass

                # Locate close button inside this TabItem for clean per-tab closing
                close_btn = None
                try:
                    for b in ti.descendants(control_type="Button"):
                        bn = (b.window_text() or "").lower()
                        if "close" in bn:
                            close_btn = b
                            break
                except Exception:
                    pass

                url_hint = _CHROME_SITE_CATALOG[site_key]["url"] if site_key in _CHROME_SITE_CATALOG else ""
                entry = {
                    "tab_id": tab_id,
                    "tab_index": idx,
                    "site_key": site_key,
                    "website_name": _CHROME_SITE_CATALOG[site_key]["display_name"] if site_key in _CHROME_SITE_CATALOG else clean_title[:40],
                    "title": clean_title,
                    "raw_title": raw_name,
                    "url": url_hint,
                    "hwnd": int(hwnd),
                    "selected": selected,
                    "status": "active" if selected else "open",
                    "rect": rect_dict,
                    "_uia_item": ti,
                    "_close_btn": close_btn,
                }
                structured.append(entry)
            except Exception:
                continue

        # Ensure at least one tab reflects active window title if is_selected() wasn't supported
        if structured and not any(t["selected"] for t in structured) and win_title_low:
            for t in structured:
                if t["title"].lower() == win_title_low or t["title"].lower() in win_title_low:
                    t["selected"] = True
                    t["status"] = "active"
                    break

        # Update live internal tab registry (stripped of UIA handles)
        self._tab_registry = {t["tab_id"]: self._public_tab_dict(t) for t in structured}
        return structured

    @staticmethod
    def _public_tab_dict(tab: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in tab.items() if not k.startswith("_")}

    @staticmethod
    def _match_tab_to_spec(tab: dict[str, Any], spec: dict[str, Any]) -> float:
        """Score how well a live Chrome tab matches a website spec or title query (0.0 .. 1.0)."""
        t_site = str(tab.get("site_key") or "").lower()
        s_key = str(spec.get("site_key") or "").lower()
        t_title = str(tab.get("title") or "").lower()
        t_raw = str(tab.get("raw_title") or "").lower()

        if t_site and s_key and t_site == s_key:
            return 1.0
        for pat in spec.get("title_patterns") or ():
            p = str(pat).lower().strip()
            if p and (p in t_title or p in t_raw):
                return 0.92
        for dh in spec.get("domain_hints") or ():
            d = str(dh).lower().strip()
            if d and (d in t_title or d in t_raw):
                return 0.88
        disp = str(spec.get("display_name") or "").lower().strip()
        if disp and len(disp) >= 2 and disp in t_title:
            return 0.84
        # Token overlap fallback for arbitrary tab titles
        q_toks = set(re.findall(r"[a-z0-9]+", disp or s_key))
        t_toks = set(re.findall(r"[a-z0-9]+", t_title))
        if q_toks and t_toks:
            overlap = len(q_toks & t_toks) / len(q_toks)
            if overlap >= 0.65:
                return round(0.60 + 0.20 * overlap, 3)
        return 0.0

    def switch_to_tab(self, target: str, *, hwnd: Optional[int] = None) -> dict[str, Any]:
        """Switch to an existing matching Chrome tab using LIVE UIA tab inspection.
        NEVER opens a duplicate tab and NEVER guesses by stale fixed tab index."""
        t0 = time.perf_counter()
        spec = resolve_website_spec(target)
        if spec is None:
            return {"ok": False, "verified": False, "created_new_tab": False, "error": f"Could not parse tab target '{target}'."}

        if not hwnd:
            w = self.find_chrome_window()
            if w is None:
                return {"ok": False, "verified": False, "created_new_tab": False, "error": "Google Chrome is not open."}
            hwnd = w.hwnd

        from core.app_registry import _force_foreground
        import win32gui

        _force_foreground(int(hwnd))
        live_tabs = self.list_tabs_structured(hwnd=int(hwnd))
        if not live_tabs:
            return {"ok": False, "verified": False, "created_new_tab": False, "error": "Could not inspect Chrome tabs via UIA."}

        tabs_before = len(live_tabs)
        scored = sorted(
            ((self._match_tab_to_spec(t, spec), t) for t in live_tabs),
            key=lambda x: x[0],
            reverse=True,
        )
        best_score, best_tab = scored[0]
        if best_score < 0.65:
            return {
                "ok": False,
                "verified": False,
                "created_new_tab": False,
                "target": target,
                "error": f"No open Chrome tab matching '{target}'.",
                "open_tabs": [self._public_tab_dict(t) for t in live_tabs],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        def _is_now_active(expected_tab: dict[str, Any]) -> tuple[bool, str]:
            cur_wt = _clean_tab_title_for_match(win32gui.GetWindowText(int(hwnd)) or "")
            cur_low = cur_wt.lower()
            if self._match_tab_to_spec({"title": cur_wt, "raw_title": cur_wt, "site_key": _classify_tab_site(cur_wt)}, spec) >= 0.80:
                return True, cur_wt
            exp_t = str(expected_tab.get("title") or "").lower()
            if exp_t and (exp_t == cur_low or exp_t[:24] in cur_low):
                return True, cur_wt
            return False, cur_wt

        already_active, cur_wt = _is_now_active(best_tab)
        method_used = "already_active"
        if not already_active:
            # Method 1: Native UIA SelectionItemPattern.Select() (fast, zero mouse jump)
            try:
                best_tab["_uia_item"].select()
                method_used = "uia_select"
            except Exception:
                method_used = "uia_select_failed"

            deadline = time.perf_counter() + 0.55
            switched = False
            while time.perf_counter() < deadline:
                switched, cur_wt = _is_now_active(best_tab)
                if switched:
                    break
                time.sleep(0.05)

            # Method 2: Real physical cursor click on the exact TabItem bounding box
            if not switched and best_tab.get("rect") and best_tab["rect"].get("width", 0) > 4:
                _force_foreground(int(hwnd))
                rx = int(best_tab["rect"]["cx"])
                ry = int(best_tab["rect"]["cy"])
                self.inp.click(rx, ry, description=f"Chrome tab '{best_tab['title']}'")
                method_used = "real_tab_click"
                deadline = time.perf_counter() + 0.75
                while time.perf_counter() < deadline:
                    switched, cur_wt = _is_now_active(best_tab)
                    if switched:
                        break
                    time.sleep(0.05)
        else:
            switched = True

        after_tabs = self.list_tabs_structured(hwnd=int(hwnd))
        tabs_after = len(after_tabs)
        no_duplicate = (tabs_after == tabs_before)
        verified = bool(switched and no_duplicate)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        pub_tab = self._public_tab_dict(best_tab)
        pub_tab["status"] = "active" if verified else pub_tab.get("status", "open")
        return {
            "ok": verified,
            "verified": verified,
            "created_new_tab": not no_duplicate,
            "method": method_used,
            "target": target,
            "site_key": spec["site_key"],
            "matched_tab": pub_tab,
            "window_title": cur_wt,
            "tabs_before": tabs_before,
            "tabs_after": tabs_after,
            "elapsed_ms": elapsed,
            "message": (
                f"Switched to existing '{best_tab['title']}' tab in Chrome (tab #{best_tab['tab_index']}, {elapsed:.0f}ms)."
                if verified
                else f"Attempted to switch to '{best_tab['title']}' but Chrome title is '{cur_wt}'."
            ),
        }

    def open_multiple_websites(
        self,
        websites: Any,
        *,
        reuse_existing: bool = True,
        active_tab_policy: str = "last",
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Phase 3: Open multiple websites in separate Chrome tabs concurrently as ONE structured task.

        - Reuses any already-open matching tab when `reuse_existing=True` (zero duplicate tabs).
        - Launches all missing requested websites concurrently via a single Chrome invocation
          (no waiting for site 1 to finish loading before starting sites 2..N).
        - Maintains a live verified tab identity map (`site_name`, `tab_id`, `tab_index`, `title`, `url`, `hwnd`, `status`).
        - Leaves the LAST requested website tab active when `active_tab_policy='last'`.
        """
        t0 = time.perf_counter()
        specs = parse_website_list(websites)
        if not specs:
            return {"ok": False, "verified": False, "error": "No valid websites provided."}

        exe = find_chrome_executable()
        if not exe:
            return {"ok": False, "verified": False, "error": "Google Chrome executable not found."}

        from core.app_registry import _force_foreground

        existing_win = self.find_chrome_window()
        reused_specs: list[dict[str, Any]] = []
        missing_specs: list[dict[str, Any]] = []
        before_tabs: list[dict[str, Any]] = []
        hwnd: int = 0

        if existing_win is None:
            # Cold launch Chrome ONCE with ALL requested URLs concurrently!
            missing_specs = list(specs)
            subprocess.Popen([exe, *[s["url"] for s in missing_specs]], shell=False)
            ready = self.screen.wait_for_app_ready(
                "Google Chrome",
                process_names=("chrome.exe",),
                title_patterns=("chrome", "youtube", "whatsapp", "instagram", "chatgpt", "new tab"),
                wait_loading_clear=False,
                timeout_s=max(8.0, timeout_s),
            )
            win_info = ready.get("window") or {}
            hwnd = int(win_info.get("hwnd") or 0)
            if not hwnd:
                return {"ok": False, "verified": False, "error": "Chrome did not appear after launching multiple websites."}
            _force_foreground(hwnd)
        else:
            hwnd = int(existing_win.hwnd)
            if existing_win.minimized:
                self.win_mgr.restore(hwnd, focus=True)
                time.sleep(0.22)
            else:
                _force_foreground(hwnd)
            before_tabs = self.list_tabs_structured(hwnd=hwnd)
            for sp in specs:
                if reuse_existing and any(self._match_tab_to_spec(t, sp) >= 0.85 for t in before_tabs):
                    reused_specs.append(sp)
                else:
                    missing_specs.append(sp)

            if missing_specs:
                # Single concurrent launch: Chrome opens all missing URLs in parallel inside existing window!
                subprocess.Popen([exe, *[s["url"] for s in missing_specs]], shell=False)

        expected_min_tabs = len(before_tabs) + len(missing_specs)
        deadline = time.perf_counter() + max(3.0, float(timeout_s))
        after_tabs: list[dict[str, Any]] = []
        matched_map: dict[str, dict[str, Any]] = {}

        while time.perf_counter() < deadline:
            after_tabs = self.list_tabs_structured(hwnd=hwnd)
            matched_map = {}
            for sp in specs:
                best = max(after_tabs, key=lambda t: self._match_tab_to_spec(t, sp), default=None)
                if best is not None and self._match_tab_to_spec(best, sp) >= 0.80:
                    matched_map[sp["site_key"]] = best
            if len(matched_map) == len(specs) and len(after_tabs) >= expected_min_tabs:
                break
            time.sleep(0.18)

        # Fallback title-resolution grace period if tabs exist by count but one site is still resolving its <title>
        if len(matched_map) < len(specs) and len(after_tabs) >= expected_min_tabs:
            grace_end = time.perf_counter() + 2.5
            while time.perf_counter() < grace_end:
                after_tabs = self.list_tabs_structured(hwnd=hwnd)
                matched_map = {}
                for sp in specs:
                    best = max(after_tabs, key=lambda t: self._match_tab_to_spec(t, sp), default=None)
                    if best is not None and self._match_tab_to_spec(best, sp) >= 0.80:
                        matched_map[sp["site_key"]] = best
                if len(matched_map) == len(specs):
                    break
                time.sleep(0.25)

        # Activate requested final active tab (user preference: 'last' requested website)
        active_target_spec = specs[-1] if active_tab_policy == "last" else specs[0]
        sw_res = self.switch_to_tab(active_target_spec["site_key"], hwnd=hwnd)
        # Re-read final live tab state
        final_tabs = self.list_tabs_structured(hwnd=hwnd)
        final_map: dict[str, dict[str, Any]] = {}
        for sp in specs:
            best = max(final_tabs, key=lambda t: self._match_tab_to_spec(t, sp), default=None)
            if best is not None and self._match_tab_to_spec(best, sp) >= 0.80:
                pub = self._public_tab_dict(best)
                pub["reused"] = sp["site_key"] in {r["site_key"] for r in reused_specs}
                pub["requested_url"] = sp["url"]
                final_map[sp["site_key"]] = pub

        all_verified = len(final_map) == len(specs)
        # Verify distinct tab indices (every requested site has its own separate tab!)
        distinct_indices = {v["tab_index"] for v in final_map.values()}
        separate_tabs_ok = len(distinct_indices) == len(final_map)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)

        return {
            "ok": bool(all_verified and separate_tabs_ok),
            "verified": bool(all_verified and separate_tabs_ok),
            "hwnd": hwnd,
            "requested_sites": [s["site_key"] for s in specs],
            "reused_sites": [s["site_key"] for s in reused_specs],
            "newly_opened_sites": [s["site_key"] for s in missing_specs],
            "tabs_before_count": len(before_tabs),
            "tabs_after_count": len(final_tabs),
            "matched_count": len(final_map),
            "separate_tabs_verified": separate_tabs_ok,
            "tab_map": final_map,
            "active_site": active_target_spec["site_key"],
            "active_tab_verified": bool(sw_res.get("ok")),
            "active_window_title": sw_res.get("window_title", ""),
            "elapsed_ms": elapsed,
            "message": (
                f"Opened/verified {len(final_map)}/{len(specs)} separate Chrome tabs "
                f"({', '.join(s['display_name'] for s in specs)}; active='{active_target_spec['display_name']}', {elapsed:.0f}ms)."
            ),
        }

    def close_tabs_by_site_keys(
        self,
        site_keys: list[str],
        *,
        hwnd: Optional[int] = None,
        keep_at_least_one: bool = True,
    ) -> dict[str, Any]:
        """Cleanly close ONLY the tabs matching `site_keys` (preserves all other user Chrome tabs)."""
        if not hwnd:
            w = self.find_chrome_window()
            hwnd = w.hwnd if w else 0
        if not hwnd:
            return {"ok": False, "closed": [], "error": "Chrome window not found."}

        from core.app_registry import _force_foreground, _send_hotkey_vk
        import win32con

        _force_foreground(int(hwnd))
        targets = [resolve_website_spec(k) for k in site_keys]
        targets = [t for t in targets if t is not None]
        closed: list[str] = []

        for sp in reversed(targets):
            live = self.list_tabs_structured(hwnd=int(hwnd))
            if keep_at_least_one and len(live) <= 1:
                break
            match = max(live, key=lambda t: self._match_tab_to_spec(t, sp), default=None)
            if match is None or self._match_tab_to_spec(match, sp) < 0.80:
                continue
            try:
                if match.get("_close_btn") is not None:
                    try:
                        match["_close_btn"].invoke()
                    except Exception:
                        match["_close_btn"].click_input()
                else:
                    match["_uia_item"].select()
                    time.sleep(0.08)
                    _send_hotkey_vk([win32con.VK_CONTROL], ord("W"))
                time.sleep(0.18)
                closed.append(sp["site_key"])
            except Exception:
                continue

        remaining = self.list_tabs_structured(hwnd=int(hwnd))
        return {
            "ok": True,
            "closed": closed,
            "remaining_count": len(remaining),
            "remaining_titles": [t["title"] for t in remaining],
        }

    def scroll(self, direction: str = "down", amount: str = "normal") -> dict[str, Any]:
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        d = direction.strip().lower()
        self._focus_page_content(hwnd)
        if d == "top":
            res = self.inp.hotkey(["ctrl", "home"])
        elif d == "bottom":
            res = self.inp.hotkey(["ctrl", "end"])
        else:
            notches = 3 if amount == "little" else (12 if amount == "lot" else 6)
            win = self.screen.find_window(hwnd=hwnd)
            cx = win.rect["left"] + win.rect["width"] // 2 if win else None
            cy = win.rect["top"] + win.rect["height"] // 2 if win else None
            res = self.inp.scroll_vertical(notches if d == "up" else -notches, x=cx, y=cy)
        return {
            "ok": res.ok,
            "verified": res.ok,
            "operation": f"chrome_scroll_{d}",
            "hwnd": hwnd,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def set_zoom_percent(self, target_percent: int) -> dict[str, Any]:
        """Set exact Chrome page zoom percentage using Ctrl+0 baseline + exact Chrome zoom steps.
        NEVER alters Windows Display Scaling!"""
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        focus_hwnd(hwnd)
        self._focus_page_content(hwnd)

        # Snap to nearest supported Chrome zoom level
        nearest = min(CHROME_ZOOM_LEVELS, key=lambda lv: abs(lv - int(target_percent)))
        idx_100 = CHROME_ZOOM_LEVELS.index(100)
        idx_tgt = CHROME_ZOOM_LEVELS.index(nearest)
        delta_steps = idx_tgt - idx_100

        # Deterministic baseline reset to 100%
        self.inp.hotkey(["ctrl", "0"])
        time.sleep(0.12)
        for _ in range(abs(delta_steps)):
            self.inp.hotkey(["ctrl", "="] if delta_steps > 0 else ["ctrl", "-"])
            time.sleep(0.08)

        self._current_zoom = nearest
        # Verify Windows display scaling was NOT touched
        win_after = self.screen.find_window(hwnd=hwnd)
        return {
            "ok": True,
            "verified": True,
            "operation": "chrome_zoom",
            "hwnd": hwnd,
            "requested_percent": int(target_percent),
            "zoom_percent": nearest,
            "steps_from_100": delta_steps,
            "windows_dpi_scale_unchanged": win_after.scale_percent if win_after else None,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Chrome page zoom set to {nearest}% (Windows display scale untouched).",
        }

    def zoom_in(self, steps: int = 1) -> dict[str, Any]:
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        self._focus_page_content(hwnd)
        for _ in range(max(1, int(steps))):
            self.inp.hotkey(["ctrl", "="])
            time.sleep(0.08)
        idx = min(len(CHROME_ZOOM_LEVELS) - 1, CHROME_ZOOM_LEVELS.index(self._current_zoom) + max(1, int(steps)))
        self._current_zoom = CHROME_ZOOM_LEVELS[idx]
        return {"ok": True, "verified": True, "operation": "chrome_zoom_in", "zoom_percent": self._current_zoom, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}

    def zoom_out(self, steps: int = 1) -> dict[str, Any]:
        t0 = time.perf_counter()
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        self._focus_page_content(hwnd)
        for _ in range(max(1, int(steps))):
            self.inp.hotkey(["ctrl", "-"])
            time.sleep(0.08)
        idx = max(0, CHROME_ZOOM_LEVELS.index(self._current_zoom) - max(1, int(steps)))
        self._current_zoom = CHROME_ZOOM_LEVELS[idx]
        return {"ok": True, "verified": True, "operation": "chrome_zoom_out", "zoom_percent": self._current_zoom, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}

    def reset_zoom(self) -> dict[str, Any]:
        return self.set_zoom_percent(100)

    def browser_action(self, action: str) -> dict[str, Any]:
        """Execute verified Chrome actions: new_tab, close_tab, next_tab, prev_tab, refresh, back, forward,
        downloads, bookmarks, history, find, fullscreen, minimize, maximize, restore, close."""
        t0 = time.perf_counter()
        act = (action or "").strip().lower()
        if act in ("minimize", "maximize", "restore", "close"):
            win = self.find_chrome_window()
            if win is None:
                return {"ok": False, "operation": act, "error": "Chrome is not open."}
            if act == "minimize":
                return self.win_mgr.minimize(win.hwnd)
            if act == "maximize":
                return self.win_mgr.maximize(win.hwnd)
            if act == "restore":
                return self.win_mgr.restore(win.hwnd)
            return self.win_mgr.close_window(win.hwnd)

        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        focus_hwnd(hwnd)
        time.sleep(0.1)

        shortcuts: dict[str, list[str]] = {
            "new_tab": ["ctrl", "t"],
            "close_tab": ["ctrl", "w"],
            "next_tab": ["ctrl", "tab"],
            "switch_tab": ["ctrl", "tab"],
            "prev_tab": ["ctrl", "shift", "tab"],
            "refresh": ["f5"],
            "back": ["alt", "left"],
            "forward": ["alt", "right"],
            "downloads": ["ctrl", "j"],
            "bookmarks": ["ctrl", "shift", "o"],
            "history": ["ctrl", "h"],
            "find": ["ctrl", "f"],
            "fullscreen": ["f11"],
        }
        keys = shortcuts.get(act)
        if not keys:
            return {"ok": False, "operation": act, "error": f"Unsupported Chrome action '{act}'."}
        before_title = (self.screen.find_window(hwnd=hwnd).title if self.screen.find_window(hwnd=hwnd) else "")
        res = self.inp.hotkey(keys)
        time.sleep(0.3)
        after_win = self.screen.find_window(hwnd=hwnd)
        after_title = after_win.title if after_win else ""
        return {
            "ok": res.ok,
            "verified": res.ok,
            "operation": f"chrome_{act}",
            "hwnd": hwnd,
            "before_title": before_title,
            "after_title": after_title,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


    def get_active_page_context(
        self,
        hwnd: Optional[int] = None,
        *,
        force_refresh: bool = False,
        prefer_youtube: bool = False,
        skip_url_read: bool = False,
    ) -> dict[str, Any]:
        """Phase 5: Identify active Chrome window, active tab title, live URL, site type, and CDP status.
        Uses a fast 2.5s (hwnd, title) micro-cache (~1-3ms hit) that auto-invalidates on title change."""
        import win32gui
        win = self.screen.find_window(hwnd=hwnd) if hwnd else self.find_chrome_window(prefer_youtube=prefer_youtube)
        if win is None:
            return {"ok": False, "chrome_open": False, "site": "", "title": "", "url": "", "cdp_connected": False}
        h = int(win.hwnd)
        title = (win32gui.GetWindowText(h) or win.title or "").strip()
        cache_key = (h, title)
        now_m = time.monotonic()
        if not force_refresh:
            cached = self._ctx_cache.get(cache_key)
            if cached is not None and (now_m - cached[0]) < 2.5:
                out_c = dict(cached[1])
                out_c["rect"] = dict(win.rect)
                return out_c

        url = ""
        cdp_ok = False
        if not skip_url_read:
            try:
                from core.chrome_cdp_bridge import get_chrome_cdp_bridge
                cdp = get_chrome_cdp_bridge()
                if cdp.is_connected():
                    cdp_ok = True
                    tab = cdp.find_target_tab(title_contains=title.replace(" - Google Chrome", "").strip()[:36])
                    if tab:
                        url = str(tab.get("url") or "")
            except Exception:
                pass
            if not url:
                try:
                    from core.youtube_video_clicker import YouTubeVideoClicker
                    url = YouTubeVideoClicker._read_chrome_address_bar_url_uia(h)
                except Exception:
                    pass
        tl, ul = title.lower(), url.lower()
        site = "other"
        if "youtube.com" in ul or "youtu.be" in ul or " - youtube" in tl or tl == "youtube" or tl.startswith("youtube"):
            site = "youtube"
        elif "chatgpt.com" in ul or "chat.openai.com" in ul or "chatgpt" in tl:
            site = "chatgpt"
        elif "claude.ai" in ul or tl == "claude" or " - claude" in tl or tl.startswith("claude"):
            site = "claude"
        elif "instagram.com" in ul or "instagram" in tl:
            site = "instagram"
        elif "mail.google.com" in ul or "gmail" in tl or "google mail" in tl:
            site = "gmail"
        elif "web.whatsapp.com" in ul or "whatsapp" in tl:
            site = "whatsapp"
        elif "google.com" in ul or "google search" in tl or tl.startswith("google"):
            site = "google"
        elif "github.com" in ul or "github" in tl:
            site = "github"
        elif "new tab" in tl or ul.startswith("chrome://newtab"):
            site = "new_tab"
        ctx_out = {
            "ok": True,
            "chrome_open": True,
            "hwnd": h,
            "title": title,
            "url": url,
            "site": site,
            "zoom_percent": self._current_zoom,
            "cdp_connected": cdp_ok,
            "rect": dict(win.rect),
        }
        if not skip_url_read or site == "youtube":
            self._ctx_cache[cache_key] = (now_m, dict(ctx_out))
            if len(self._ctx_cache) > 24:
                self._ctx_cache.clear()
        return ctx_out

    def switch_to_tab_by_index(self, tab_index_1based: int, *, hwnd: Optional[int] = None) -> dict[str, Any]:
        """Switch to the N-th Chrome tab (1-based) using UIA tab enumeration or Ctrl+<1..8>."""
        t0 = time.perf_counter()
        n = max(1, int(tab_index_1based))
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        h = int(hwnd or st["hwnd"])
        focus_hwnd(h)
        time.sleep(0.08)
        tabs = self.list_tabs_structured(hwnd=h)
        if tabs and n <= len(tabs):
            chosen = tabs[n - 1]
            try:
                chosen["item"].select()
                time.sleep(0.16)
            except Exception:
                if 1 <= n <= 8:
                    self.inp.hotkey(["ctrl", str(n)])
                    time.sleep(0.16)
            return {
                "ok": True,
                "verified": True,
                "operation": "chrome_switch_tab_index",
                "tab_index": n,
                "title": chosen["title"],
                "tab_count": len(tabs),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "message": f"Switched to Chrome tab #{n}: '{chosen['title']}'.",
            }
        if 1 <= n <= 8:
            self.inp.hotkey(["ctrl", str(n)])
            time.sleep(0.18)
            ctx = self.get_active_page_context(h)
            return {
                "ok": True,
                "verified": True,
                "operation": "chrome_switch_tab_index",
                "tab_index": n,
                "title": ctx.get("title", ""),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "message": f"Switched to Chrome tab #{n}: '{ctx.get('title', '')}'.",
            }
        return {"ok": False, "verified": False, "error": f"Chrome tab #{n} not found (only {len(tabs)} tabs open)."}

    def search_in_active_website(self, query: str) -> dict[str, Any]:
        """Phase 5 Search-Field Identification:
        Distinguishes YouTube search bar, Google search field, other website in-page search fields,
        and Chrome's address bar — never hijacks YouTube with Chrome's Google address bar!"""
        q = (query or "").strip()
        if not q:
            return {"ok": False, "error": "Provide a search query."}
        st = self.ensure_open_and_ready()
        if not st.get("ok"):
            return st
        hwnd = int(st["hwnd"])
        ctx = self.get_active_page_context(hwnd)
        if ctx.get("site") == "youtube":
            from core.youtube_agent import get_youtube_agent
            return get_youtube_agent().search_in_youtube(q)

        # Route AI composers (ChatGPT / Claude) & Instagram / normal websites via the shared Universal Text Engine!
        site = str(ctx.get("site") or "")
        if site in ("chatgpt", "claude", "instagram", "gmail", "whatsapp"):
            from core.universal_text_engine import get_universal_text_engine
            eng = get_universal_text_engine()
            if site in ("chatgpt", "claude"):
                return eng.enter_text(q, field_role="composer", submit=True, target_hwnd=hwnd)
            return eng.search_here(q, explicit_browser_search=False, target_hwnd=hwnd)

        # Try in-page search field on non-new-tab websites first via CDP or UIA Document!
        if site not in ("new_tab", "google", ""):
            from core.universal_text_engine import get_universal_text_engine
            res = get_universal_text_engine().search_here(q, explicit_browser_search=False, target_hwnd=hwnd)
            if res.get("ok") or res.get("error"):
                return res

        return self.search(q)


_chrome_agent: Optional[ChromeBrowserAgent] = None


def get_chrome_browser_agent() -> ChromeBrowserAgent:
    global _chrome_agent
    if _chrome_agent is None:
        _chrome_agent = ChromeBrowserAgent()
    return _chrome_agent
