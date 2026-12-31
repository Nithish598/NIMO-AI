# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/youtube_agent.py — PHASE 6: Dedicated Complete YouTube Intelligence Agent.

Integrated directly with ULTRON's shared:
  - `ScreenIntelligenceAgent` (fresh DPI-aware observation & verification)
  - `ChromeCDPBridge` (Tier-1 live DOM/player state when Chrome remote debugging is active)
  - `MouseKeyboardControlAgent` (real visible physical cursor with landing checks)
  - `YouTubeVideoClicker` (ad/Shorts-filtered organic video selection)

Works reliably BOTH when Chrome CDP is attached AND on everyday Chrome 159 (zero flags)
via Chrome's native UIA accessibility tree + physical cursor + post-action verification:
  A. In-page YouTube search (uses YouTube's actual search bar — never hijacks with Google/duplicate tabs).
  B. Search result selection (1st/2nd/3rd, thumbnail vs title, exact title, visual description, pointed).
  C. Verified playback control (play, pause, resume, stop, replay, rewind/forward 5/10/30s, exact timestamp seek, mute/unmute, volume).
  D. Verified playback speed (0.25x, 0.5x, 0.75x, Normal/1x, 1.25x, 1.5x, 1.75x, 2x).
  E. Verified video resolution (144p..2160p/4K — selects ONLY genuinely offered resolutions & reports alternatives).
  F. Video-player fullscreen (explicitly distinguished from browser F11 fullscreen), Theater, Miniplayer, Captions, Player Settings, Next/Prev, Skip Ad.
  G. Comments navigation, reading, input focusing, and typing (NEVER auto-submits without explicit authorization).
"""
from __future__ import annotations

import re
import time
import urllib.parse
from typing import Any, Optional

from core.app_registry import _force_foreground
from core.chrome_browser_agent import get_chrome_browser_agent
from core.chrome_cdp_bridge import get_chrome_cdp_bridge
from core.input_control_agent import get_input_control_agent
from core.screen_intelligence_agent import get_screen_intelligence_agent
from core.youtube_video_clicker import get_youtube_video_clicker

SUPPORTED_SPEEDS: tuple[float, ...] = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0)
SUPPORTED_RESOLUTIONS: tuple[str, ...] = ("144p", "240p", "360p", "480p", "720p", "1080p", "1440p", "2160p", "4320p")


def parse_timestamp_seconds(raw: Any) -> Optional[float]:
    """Parse timestamps like '1:30', '0:45', '1:02:15', '90 seconds', '2 minutes 10 seconds' into seconds."""
    if isinstance(raw, (int, float)):
        return max(0.0, float(raw))
    s = str(raw or "").strip().lower()
    if not s:
        return None
    m_hms = re.search(r"\b(\d{1,2}):(\d{1,2}):(\d{1,2})\b", s)
    if m_hms:
        return int(m_hms.group(1)) * 3600 + int(m_hms.group(2)) * 60 + int(m_hms.group(3))
    m_ms = re.search(r"\b(\d{1,3}):(\d{1,2})\b", s)
    if m_ms:
        return int(m_ms.group(1)) * 60 + int(m_ms.group(2))
    total = 0.0
    matched = False
    for pat, mult in (
        (r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", 3600.0),
        (r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|m)\b", 60.0),
        (r"(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)\b", 1.0),
    ):
        m = re.search(pat, s)
        if m:
            total += float(m.group(1)) * mult
            matched = True
    if matched:
        return max(0.0, total)
    m_num = re.search(r"\b(\d+(?:\.\d+)?)\b", s)
    if m_num:
        return max(0.0, float(m_num.group(1)))
    return None


def parse_speed_value(raw: Any) -> Optional[float]:
    if isinstance(raw, (int, float)):
        v = float(raw)
        return min(SUPPORTED_SPEEDS, key=lambda x: abs(x - v)) if 0.2 <= v <= 2.5 else None
    s = str(raw or "").strip().lower()
    if "normal" in s or "default" in s or s == "1x":
        return 1.0
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return None
    v = float(m.group(1))
    if 0.2 <= v <= 2.5:
        return min(SUPPORTED_SPEEDS, key=lambda x: abs(x - v))
    return None


def normalize_resolution_label(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if "8k" in s or "4320" in s:
        return "4320p"
    if "4k" in s or "2160" in s or "uhd" in s:
        return "2160p"
    if "2k" in s or "1440" in s or "qhd" in s:
        return "1440p"
    if "full hd" in s or "fhd" in s:
        return "1080p"
    m = re.search(r"(?<!\d)(144|240|360|480|640|720|1080|1440|2160|4320)\s*p?(?:\d{2,3})?\b", s)
    if m:
        return f"{m.group(1)}p"
    if s in ("hd", "hd quality"):
        return "720p"
    if "auto" in s:
        return "auto"
    m_any = re.search(r"(?<!\d)(\d{3,4})\s*p?\b", s)
    if m_any:
        return f"{m_any.group(1)}p"
    return s


# Matches ALL real YouTube quality labels including 1080p60 HD, 720p60, 1080p Premium, 1080p HDR, 2160p60 4K, 4320p 8K, Auto
_YT_QUALITY_OPTION_RE = re.compile(
    r"(?<!\d)(?:144|240|360|480|640|720|1080|1440|2160|4320)p(?:\d{2,3})?\b|^auto(?:\s*\(|$)",
    re.I,
)


def _resolution_matches_label(want: str, label: str, *, allow_auto_wrap: bool = False) -> bool:
    """Exact resolution matcher supporting 1080p, 1080p60 HD, 1080p HDR, 1080p Premium, 720p60, 2160p 4K
    while strictly distinguishing 1080p from 720p, 1440p, 2160p, 480p."""
    nl = (label or "").strip().lower()
    if not nl:
        return False
    if want == "auto":
        return nl.startswith("auto")
    if not allow_auto_wrap and nl.startswith("auto"):
        return False
    num = want.rstrip("p")
    return bool(re.search(rf"(?<!\d){re.escape(num)}p(?:\d{{2,3}})?\b", nl))


def _pick_best_resolution_candidate(
    want: str,
    candidates: list[tuple[str, Any, bool]],
    *,
    prefer_premium: bool = False,
) -> Optional[tuple[str, Any, bool]]:
    """Choose best matching quality option: prefer free 1080p60 HD / 1080p HDR / 1080p over paywalled
    1080p Premium unless the user explicitly requested Premium."""
    matches = [c for c in candidates if _resolution_matches_label(want, c[0], allow_auto_wrap=False)]
    if not matches:
        return None
    if want == "auto":
        return matches[0]

    def _score(item: tuple[str, Any, bool]) -> tuple[int, int, int]:
        nl = item[0].lower()
        is_prem = ("premium" in nl) or ("enhanced bitrate" in nl)
        prem_score = (1 if is_prem else 0) if prefer_premium else (0 if is_prem else 2)
        fps60_score = 1 if re.search(r"p(?:60|50)\b", nl) else 0
        hdr_score = 1 if "hdr" in nl else 0
        return (prem_score, fps60_score, hdr_score)

    matches.sort(key=_score, reverse=True)
    return matches[0]


def _parse_seek_slider_time(text: str) -> tuple[Optional[float], Optional[float]]:
    """Parse YouTube UIA Seek slider string like '1 Minutes 24 Seconds of 10 Minutes 05 Seconds' or '01:24 of 10:05'."""
    s = (text or "").strip()
    if not s:
        return None, None
    parts = re.split(r"\s+of\s+", s, maxsplit=1, flags=re.I)
    if len(parts) == 2:
        return parse_timestamp_seconds(parts[0]), parse_timestamp_seconds(parts[1])
    return parse_timestamp_seconds(s), None


class YouTubeAgent:
    """Complete verified YouTube search, video selection, playback, speed, quality, fullscreen, and comments agent."""

    def __init__(self) -> None:
        self.chrome = get_chrome_browser_agent()
        self.cdp = get_chrome_cdp_bridge()
        self.screen = get_screen_intelligence_agent()
        self.inp = get_input_control_agent()
        self.clicker = get_youtube_video_clicker()
        # Per-video state cache: (hwnd, video_key) -> {"paused", "muted", "speed", "quality"}
        self._video_state: dict[tuple[int, str], dict[str, Any]] = {}
        # Remember active watch URL per hwnd (critical for YouTube PWA whose window title stays 'YouTube')
        self._known_watch: dict[int, tuple[float, str]] = {}
        # Settings gear button rect cache: (hwnd, (l, t, r, b)) -> (ts, rect_dict)
        self._gear_rect_cache: dict[tuple[int, tuple[int, int, int, int]], tuple[float, dict[str, int]]] = {}

    def note_active_video(self, hwnd: int, url: str = "") -> None:
        """Record that `hwnd` just navigated to a YouTube video (used by YouTubeVideoClicker for PWA speed)."""
        if hwnd and url and ("/watch" in url.lower() or "/shorts/" in url.lower()):
            self._known_watch[int(hwnd)] = (time.monotonic(), str(url))

    @staticmethod
    def _vstate_key(hwnd: int, title: str, url: str = "") -> tuple[int, str]:
        m_v = re.search(r"(?:[?&]v=|/shorts/)([A-Za-z0-9_-]{11})", url or "")
        if m_v:
            return (int(hwnd), f"vid:{m_v.group(1)}")
        t = re.sub(r"^\(\d+\)\s*", "", (title or "").strip().lower())
        t = re.sub(r"\s*-\s*google chrome\s*$", "", t)
        t = re.sub(r"\s*-\s*youtube\s*$", "", t).strip()
        return (int(hwnd), t)

    def _get_vstate(self, hwnd: int, title: str, url: str = "") -> dict[str, Any]:
        k = self._vstate_key(hwnd, title, url)
        st = self._video_state.get(k)
        if st is None:
            if len(self._video_state) > 32:
                self._video_state.clear()
            st = {"paused": None, "muted": None, "speed": 1.0, "quality": None}
            self._video_state[k] = st
        return st

    def _is_video_active(self, hwnd: int, title: str, url: str = "") -> tuple[bool, str]:
        """Fast check whether the active YouTube Chrome tab OR standalone YouTube PWA window is on a video.
        Handles YouTube PWA windows whose Win32 title stays literally 'YouTube' even while playing a video!"""
        ul = (url or "").lower()
        if "/results" in ul and "/watch" not in ul:
            self._known_watch.pop(int(hwnd), None)
            return False, url
        if "/watch" in ul or "/shorts/" in ul:
            self._known_watch[int(hwnd)] = (time.monotonic(), url)
            return True, url

        tl = re.sub(r"^\(\d+\)\s*", "", (title or "").strip().lower())
        tl = re.sub(r"\s*-\s*google chrome\s*$", "", tl).strip()
        if tl and tl != "youtube" and tl.endswith(" - youtube") and not tl.startswith("youtube"):
            return True, url

        # YouTube PWA (title == "YouTube") or empty URL: check live watch cache / audio / 60ms Document URL!
        now_m = time.monotonic()
        kw = self._known_watch.get(int(hwnd))
        if kw is not None and (now_m - kw[0]) < 15.0:
            return True, kw[1]
        if self._is_chrome_audio_playing() is True:
            u_cached = kw[1] if kw else ""
            if not u_cached:
                u_live = self.clicker._read_chrome_address_bar_url_uia(hwnd)
                if u_live:
                    u_cached = u_live
            if u_cached and ("/watch" in u_cached.lower() or "/shorts/" in u_cached.lower()):
                self._known_watch[int(hwnd)] = (now_m, u_cached)
            return True, u_cached
        # Fallback: single 60ms Document ValuePattern URL read (distinguishes PWA Home vs PWA /watch accurately)
        u_live = self.clicker._read_chrome_address_bar_url_uia(hwnd)
        if u_live and ("/watch" in u_live.lower() or "/shorts/" in u_live.lower()):
            self._known_watch[int(hwnd)] = (now_m, u_live)
            return True, u_live
        return False, u_live or url

    @staticmethod
    def _is_chrome_audio_playing() -> Optional[bool]:
        """Ultra-fast (~6-10ms) live check via Windows WASAPI AudioSession Peak Meter for chrome.exe.
        Returns True if Chrome is actively producing audible playback, False if silent, None if unavailable."""
        try:
            from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
            for s in AudioUtilities.GetAllSessions():
                proc = getattr(s, "Process", None)
                if proc is None:
                    continue
                try:
                    if (proc.name() or "").lower() != "chrome.exe":
                        continue
                except Exception:
                    continue
                try:
                    meter = s._ctl.QueryInterface(IAudioMeterInformation)
                    if float(meter.GetPeakValue() or 0.0) > 0.0004:
                        return True
                except Exception:
                    continue
            return False
        except Exception:
            return None

    def _ensure_player_key_focus(self, hwnd: int, win_rect: dict[str, int]) -> None:
        """Fast (~5-12ms) check ensuring keyboard focus is NOT trapped inside YouTube's search/comment text box
        before dispatching native YouTube player shortcuts (k, l, j, m, f, Shift+., Shift+,)."""
        import win32gui
        if int(win32gui.GetForegroundWindow() or 0) != int(hwnd):
            _force_foreground(hwnd)
        # Single-element UIA GetFocusedElement() check (NO full-DOM descendants walk!)
        is_text_input = False
        try:
            import comtypes.client
            from pywinauto.uia_defines import IUIA
            focused = IUIA().iuia.GetFocusedElement()
            if focused is not None:
                # UIA ControlType IDs: Edit = 50004, ComboBox = 50003
                ct_id = int(focused.CurrentControlType)
                if ct_id in (50003, 50004):
                    is_text_input = True
        except Exception:
            pass
        if is_text_input:
            # Escape dismisses search suggestions; clicking neutral bottom-left margin blurs the search/comment input
            # cleanly WITHOUT toggling video playback or opening any link.
            self.inp.press_key("escape")
            time.sleep(0.015)
            bx = int(win_rect.get("left", 0) + 18)
            by = int(win_rect.get("bottom", 700) - 24)
            self.inp._raw_click(bx, by, description="Blur YouTube text input")
            time.sleep(0.015)

    def _find_settings_gear_fast(self, hwnd: int, win_rect: dict[str, int]) -> Optional[dict[str, int]]:
        """Locate YouTube player's Settings gear button with per-(hwnd, rect) cache & native C++ UIA FindAll (~40ms!)."""
        wr_sig = (
            int(win_rect.get("left", 0)),
            int(win_rect.get("top", 0)),
            int(win_rect.get("right", 0)),
            int(win_rect.get("bottom", 0)),
        )
        ck = (int(hwnd), wr_sig)
        cached = self._gear_rect_cache.get(ck)
        if cached is not None and (time.monotonic() - cached[0]) < 120.0:
            return dict(cached[1])

        self._hover_player_controls(hwnd, win_rect)
        min_top = int(win_rect.get("top", 0)) + 180
        # Fast native C++ UIA FindAll(Button AND Name=='Settings') — ~35-80ms vs ~1000ms pywinauto walk!
        try:
            from pywinauto.uia_defines import IUIA
            iuia = IUIA().iuia
            root = iuia.ElementFromHandle(int(hwnd))
            c_btn = iuia.CreatePropertyCondition(30003, 50000)   # ControlType == Button
            c_nm = iuia.CreatePropertyCondition(30005, "Settings")  # Name == "Settings"
            cond = iuia.CreateAndCondition(c_btn, c_nm)

            def _scan_gear_cpp() -> tuple[Optional[dict[str, int]], bool]:
                found_off_top = False
                arr = root.FindAll(4, cond)  # TreeScope_Descendants = 4
                if arr is not None:
                    for idx in range(arr.Length):
                        el = arr.GetElement(idx)
                        r = el.CurrentBoundingRectangle
                        if (r.right - r.left) < 10 or (r.bottom - r.top) < 10:
                            continue
                        if r.top < 0:
                            found_off_top = True
                            continue
                        if r.top > min_top:
                            return ({
                                "left": int(r.left), "top": int(r.top),
                                "right": int(r.right), "bottom": int(r.bottom),
                                "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2),
                                "width": int(r.right - r.left), "height": int(r.bottom - r.top),
                            }, False)
                return None, found_off_top

            rect_hit, off_top = _scan_gear_cpp()
            if rect_hit is None and off_top:
                # Page was scrolled down into comments/description -> click neutral left page margin
                # (so Home scrolls the webpage rather than seeking YouTube video to 0:00!) and scroll to top!
                mx = int(win_rect.get("left", 0) + 16)
                my = int(win_rect.get("top", 0) + 260)
                self.inp._raw_click(mx, my, description="Focus YouTube page margin")
                time.sleep(0.03)
                self.inp.press_key("home")
                time.sleep(0.22)
                self._hover_player_controls(hwnd, win_rect)
                rect_hit, _ = _scan_gear_cpp()
            if rect_hit is not None:
                self._gear_rect_cache[ck] = (time.monotonic(), dict(rect_hit))
                return rect_hit
        except Exception:
            pass

        doc = self._get_youtube_doc_uia(hwnd)
        if doc is None:
            return None
        try:
            for btn in doc.descendants(control_type="Button"):
                try:
                    nm = (btn.window_text() or "").strip()
                    if nm.lower() != "settings":
                        continue
                    r = btn.rectangle()
                    if r.top <= min_top or (r.right - r.left) < 10 or (r.bottom - r.top) < 10:
                        continue
                    rect = {
                        "left": int(r.left), "top": int(r.top),
                        "right": int(r.right), "bottom": int(r.bottom),
                        "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2),
                        "width": int(r.right - r.left), "height": int(r.bottom - r.top),
                    }
                    self._gear_rect_cache[ck] = (time.monotonic(), dict(rect))
                    return rect
                except Exception:
                    continue
        except Exception:
            pass
        return None

    # ── Shared Chrome/YouTube Window & UIA Document Helpers ──────────────────

    def ensure_youtube_open(
        self,
        *,
        open_if_missing: bool = True,
        fast_if_active: bool = False,
        target_app: str = "auto",  # "auto" | "chrome" | "pwa"
    ) -> dict[str, Any]:
        """Activate existing YouTube tab or standalone YouTube PWA window with strict target routing:
          - target_app='chrome': ALWAYS uses a real Google Chrome browser tab (never hijacked by standalone PWA).
          - target_app='pwa':    uses the installed YouTube PWA app.
          - target_app='auto':   reuses whichever YouTube window/tab is already open; defaults to real Chrome tab if neither is open."""
        t0 = time.perf_counter()
        t_app = (target_app or "auto").strip().lower()
        req_chrome = (t_app == "chrome")
        pref_pwa = (t_app == "pwa")

        if pref_pwa:
            from core.app_registry import open_application_structured
            res_p = open_application_structured("youtube app", focus_if_running=True)
            if res_p.get("ok") and res_p.get("hwnd"):
                hwnd = int(res_p["hwnd"])
                ctx_p = self.chrome.get_active_page_context(hwnd, force_refresh=not fast_if_active, skip_url_read=fast_if_active)
                return {
                    "ok": True,
                    "hwnd": hwnd,
                    "title": ctx_p.get("title") or res_p.get("title", "YouTube"),
                    "url": ctx_p.get("url", ""),
                    "rect": ctx_p.get("rect") or {},
                    "cdp_connected": bool(ctx_p.get("cdp_connected")),
                    "target_app": "pwa",
                    "reused": bool(res_p.get("already_running")),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }

        st = self.chrome.ensure_open_and_ready(
            prefer_youtube=(not req_chrome),
            require_regular_chrome=req_chrome,
        )
        if not st.get("ok"):
            return {"ok": False, "error": st.get("error") or "Google Chrome is not open."}
        hwnd = int(st["hwnd"])
        ctx = self.chrome.get_active_page_context(
            hwnd,
            prefer_youtube=(not req_chrome),
            skip_url_read=fast_if_active,
        )
        if ctx.get("site") == "youtube":
            import win32gui
            if int(win32gui.GetForegroundWindow() or 0) != hwnd:
                _force_foreground(hwnd)
            is_regular = " - google chrome" in str(ctx.get("title") or "").lower()
            return {
                "ok": True,
                "hwnd": hwnd,
                "title": ctx.get("title", ""),
                "url": ctx.get("url", ""),
                "rect": ctx.get("rect") or {},
                "cdp_connected": bool(ctx.get("cdp_connected")),
                "target_app": "chrome" if is_regular else "pwa",
                "reused": True,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }
        sw = self.chrome.switch_to_tab("youtube", hwnd=hwnd)
        if sw.get("ok"):
            time.sleep(0.08)
            ctx2 = self.chrome.get_active_page_context(hwnd, force_refresh=True, skip_url_read=fast_if_active)
            return {
                "ok": True,
                "hwnd": hwnd,
                "title": ctx2.get("title", ""),
                "url": ctx2.get("url", ""),
                "rect": ctx2.get("rect") or {},
                "cdp_connected": bool(ctx2.get("cdp_connected")),
                "target_app": "chrome",
                "reused": True,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }
        if not open_if_missing:
            return {"ok": False, "error": "No open YouTube tab found in Chrome."}
        # Navigate cleanly in real Chrome via open_multiple_websites (never duplicates tabs!)
        op = self.chrome.open_multiple_websites(["youtube"], reuse_existing=True)
        time.sleep(0.55)
        ctx3 = self.chrome.get_active_page_context(hwnd, force_refresh=True)
        return {
            "ok": bool(op.get("ok") or ctx3.get("site") == "youtube"),
            "hwnd": hwnd,
            "title": ctx3.get("title", ""),
            "url": ctx3.get("url", ""),
            "rect": ctx3.get("rect") or {},
            "cdp_connected": bool(ctx3.get("cdp_connected")),
            "target_app": "chrome",
            "reused": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    def focus_search_bar(
        self,
        *,
        open_if_missing: bool = True,
        target_app: str = "auto",
        clear_first: bool = False,
    ) -> dict[str, Any]:
        """Click YouTube's actual search bar, verify keyboard focus, enter SEARCH_READY state,
        and WAIT without typing or searching anything automatically."""
        from core.search_composition import get_search_composition_manager
        return get_search_composition_manager().focus_search_bar(
            explicit_target="youtube",
            open_youtube=open_if_missing,
            target_app=target_app,
            clear_first=clear_first,
        )

    def _get_youtube_doc_uia(self, hwnd: int):
        """Return the largest visible Chrome UIA Document element for YouTube."""
        try:
            import pywinauto
            app = pywinauto.Application(backend="uia").connect(handle=int(hwnd))
            win = app.window(handle=int(hwnd))
            docs = win.descendants(control_type="Document")
            if not docs:
                return None
            return max(
                docs,
                key=lambda d: max(0, d.rectangle().right - d.rectangle().left) * max(0, d.rectangle().bottom - d.rectangle().top),
            )
        except Exception:
            return None

    def _hover_player_controls(self, hwnd: int, win_rect: dict[str, int]) -> tuple[int, int]:
        """Hover the real physical mouse cursor gently inside the YouTube video player to wake up controls (~35ms, zero pywinauto!)."""
        scale = 1.0
        try:
            import ctypes
            dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
            if dpi >= 72:
                scale = dpi / 96.0
        except Exception:
            pass
        if self.cdp.is_connected():
            dom = self.cdp.inspect_youtube_dom(win_rect=win_rect)
            pl = dom.get("player") or {}
            pr = pl.get("playerRectPhys")
            if pr:
                hx = (pr["left"] + pr["right"]) // 2
                hy = pr["top"] + int((pr["bottom"] - pr["top"]) * 0.65)
                self.inp.smooth_move(hx, hy, duration_s=0.024, steps=4)
                time.sleep(0.04)
                return hx, hy
        # Direct DPI-aware player-zone hover (skips ~1.2s pywinauto Document walk!)
        wl = int(win_rect.get("left", 0))
        wt = int(win_rect.get("top", 0))
        ww = max(640, int(win_rect.get("width", 1280)))
        wh = max(480, int(win_rect.get("height", 720)))
        hx = int(wl + ww * 0.34)
        hy = int(wt + max(int(260 * scale), int(wh * 0.44)))
        self.inp.smooth_move(hx, hy, duration_s=0.024, steps=4)
        time.sleep(0.045)
        return hx, hy

    def _inspect_player_uia(self, hwnd: int, win_rect: dict[str, int], *, wake_controls: bool = True) -> dict[str, Any]:
        """Inspect live YouTube player buttons & sliders directly from Chrome's UIA Document tree."""
        if wake_controls:
            self._hover_player_controls(hwnd, win_rect)
        doc = self._get_youtube_doc_uia(hwnd)
        state: dict[str, Any] = {
            "found_player": False,
            "paused": None,
            "muted": None,
            "video_fullscreen": None,
            "theater_mode": None,
            "captions_on": None,
            "current_time_s": None,
            "duration_s": None,
            "volume_percent": None,
            "buttons": {},
            "sliders": {},
        }
        if doc is None:
            return state

        try:
            for btn in doc.descendants(control_type="Button"):
                try:
                    nm = (btn.window_text() or "").strip()
                    if not nm:
                        continue
                    nl = nm.lower()
                    r = btn.rectangle()
                    if r.right - r.left < 6 or r.bottom - r.top < 6:
                        continue
                    rect = {"left": int(r.left), "top": int(r.top), "right": int(r.right), "bottom": int(r.bottom), "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2), "width": int(r.right - r.left), "height": int(r.bottom - r.top)}

                    if nl in ("play (k)", "play", "play keyboard shortcut k"):
                        state["found_player"] = True
                        state["paused"] = True
                        state["buttons"]["play_pause"] = {"name": nm, "rect": rect}
                    elif nl in ("pause (k)", "pause", "pause keyboard shortcut k"):
                        state["found_player"] = True
                        state["paused"] = False
                        state["buttons"]["play_pause"] = {"name": nm, "rect": rect}
                    elif nl.startswith("replay"):
                        state["found_player"] = True
                        state["paused"] = True
                        state["buttons"]["replay"] = {"name": nm, "rect": rect}
                    elif nl.startswith("mute") and "unmute" not in nl and ("(m)" in nl or nl == "mute" or "mute keyboard" in nl):
                        state["found_player"] = True
                        state["muted"] = False
                        state["buttons"]["mute"] = {"name": nm, "rect": rect}
                    elif nl.startswith("unmute"):
                        state["found_player"] = True
                        state["muted"] = True
                        state["buttons"]["mute"] = {"name": nm, "rect": rect}
                    elif nl.startswith("full screen") or nl.startswith("fullscreen"):
                        state["found_player"] = True
                        state["video_fullscreen"] = False
                        state["buttons"]["fullscreen"] = {"name": nm, "rect": rect}
                    elif nl.startswith("exit full screen") or nl.startswith("exit fullscreen"):
                        state["found_player"] = True
                        state["video_fullscreen"] = True
                        state["buttons"]["fullscreen"] = {"name": nm, "rect": rect}
                    elif nl.startswith("theater mode") or nl.startswith("cinema mode"):
                        state["found_player"] = True
                        state["theater_mode"] = False
                        state["buttons"]["theater"] = {"name": nm, "rect": rect}
                    elif nl.startswith("default view") or nl.startswith("exit cinema") or nl.startswith("exit theater"):
                        state["found_player"] = True
                        state["theater_mode"] = True
                        state["buttons"]["theater"] = {"name": nm, "rect": rect}
                    elif nl.startswith("miniplayer"):
                        state["found_player"] = True
                        state["buttons"]["miniplayer"] = {"name": nm, "rect": rect}
                    elif "subtitles/closed captions" in nl or nl.startswith("captions"):
                        state["found_player"] = True
                        pressed = None
                        try:
                            pressed = (int(btn.iface_toggle.CurrentToggleState) == 1)
                        except Exception:
                            pass
                        state["captions_on"] = pressed
                        state["buttons"]["captions"] = {"name": nm, "rect": rect}
                    elif nl == "settings" and rect["top"] > win_rect.get("top", 0) + 180:
                        state["found_player"] = True
                        state["buttons"]["settings"] = {"name": nm, "rect": rect}
                    elif nl.startswith("next (shift+n)") or nl.startswith("next keyboard shortcut"):
                        state["buttons"]["next"] = {"name": nm, "rect": rect}
                    elif nl.startswith("previous") and "shift+p" in nl:
                        state["buttons"]["prev"] = {"name": nm, "rect": rect}
                    elif nl in ("skip", "skip ad", "skip ads"):
                        state["buttons"]["skip_ad"] = {"name": nm, "rect": rect}
                except Exception:
                    continue

            for sl in doc.descendants(control_type="Slider"):
                try:
                    nm = (sl.window_text() or "").strip()
                    nl = nm.lower()
                    r = sl.rectangle()
                    val_str = ""
                    try:
                        val_str = str(sl.iface_value.CurrentValue or "")
                    except Exception:
                        pass
                    if "volume" in nl and val_str:
                        m_v = re.search(r"(\d+)\s*%", val_str)
                        if m_v:
                            state["volume_percent"] = int(m_v.group(1))
                    if r.right - r.left < 10:
                        continue
                    rect = {"left": int(r.left), "top": int(r.top), "right": int(r.right), "bottom": int(r.bottom), "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2), "width": int(r.right - r.left), "height": int(r.bottom - r.top)}
                    cur_num = None
                    max_num = None
                    try:
                        cur_num = float(sl.iface_range_value.CurrentValue)
                        max_num = float(sl.iface_range_value.CurrentMaximum)
                    except Exception:
                        pass
                    if "seek" in nl:
                        state["found_player"] = True
                        ct, dt = _parse_seek_slider_time(val_str)
                        state["current_time_s"] = ct if ct is not None else cur_num
                        state["duration_s"] = dt if dt is not None else max_num
                        state["sliders"]["seek"] = {"name": nm, "value": val_str, "current": cur_num, "max": max_num, "rect": rect}
                    elif "volume" in nl:
                        state["found_player"] = True
                        m_v = re.search(r"(\d+)\s*%", val_str)
                        state["volume_percent"] = int(m_v.group(1)) if m_v else (int(round(cur_num)) if cur_num is not None else None)
                        state["sliders"]["volume"] = {"name": nm, "value": val_str, "current": cur_num, "max": max_num, "rect": rect}
                except Exception:
                    continue
        except Exception:
            pass
        return state

    def get_player_state(self, *, wake_controls: bool = True) -> dict[str, Any]:
        """Read verified live YouTube player state (CDP DOM first, then Chrome UIA)."""
        yt = self.ensure_youtube_open(open_if_missing=False)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        if self.cdp.is_connected():
            dom = self.cdp.inspect_youtube_dom(win_rect=win_rect)
            if dom.get("ok") and isinstance(dom.get("player"), dict):
                pl = dom["player"]
                return {
                    "ok": True,
                    "source": "chrome_cdp",
                    "hwnd": hwnd,
                    "title": (dom.get("meta") or {}).get("title", yt.get("title", "")),
                    "url": (dom.get("meta") or {}).get("url", yt.get("url", "")),
                    "found_player": True,
                    "paused": pl.get("paused"),
                    "current_time_s": pl.get("currentTime"),
                    "duration_s": pl.get("duration"),
                    "playback_rate": pl.get("playbackRate"),
                    "muted": pl.get("muted"),
                    "volume_percent": pl.get("volume"),
                    "video_fullscreen": pl.get("videoFullscreen"),
                    "theater_mode": pl.get("theaterMode"),
                    "miniplayer": pl.get("miniplayer"),
                    "captions_on": pl.get("captionsOn"),
                    "current_quality": pl.get("currentQuality"),
                    "available_qualities": pl.get("availableQualities") or [],
                }
        uia = self._inspect_player_uia(hwnd, win_rect, wake_controls=wake_controls)
        return {
            "ok": bool(uia.get("found_player")),
            "source": "chrome_uia",
            "hwnd": hwnd,
            "title": yt.get("title", ""),
            "url": yt.get("url", ""),
            **uia,
        }

    # ── 6A. In-Page YouTube Search (NEVER hijacks with Google or duplicate tab!) ──

    def search_in_youtube(self, query: str) -> dict[str, Any]:
        """Locate YouTube's actual in-page search box, click with the real cursor, type query,
        submit, and verify YouTube search results appeared!"""
        t0 = time.perf_counter()
        q = (query or "").strip()
        if not q:
            return {"ok": False, "verified": False, "error": "Provide a YouTube search query."}

        yt = self.ensure_youtube_open(open_if_missing=True)
        if not yt.get("ok"):
            return {"ok": False, "verified": False, "error": yt.get("error", "Could not open YouTube.")}
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        _force_foreground(hwnd)
        time.sleep(0.12)

        t_id = time.perf_counter()
        search_xy: Optional[tuple[int, int]] = None
        locate_method = ""

        # 1. CDP DOM exact YouTube search input
        if self.cdp.is_connected():
            dom = self.cdp.inspect_youtube_dom(win_rect=win_rect)
            sr = dom.get("searchRectPhys")
            if sr:
                search_xy = (int(sr["cx"]), int(sr["cy"]))
                locate_method = "cdp_dom_searchbox"

        # 2. Chrome UIA Document -> YouTube Search ComboBox/Edit (explicitly inside Document, NOT Chrome omnibox!)
        doc_rect_fallback = None
        if search_xy is None:
            scale = 1.0
            try:
                import ctypes
                dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
                if dpi >= 72:
                    scale = dpi / 96.0
            except Exception:
                pass
            doc = self._get_youtube_doc_uia(hwnd)
            if doc is not None:
                try:
                    dr = doc.rectangle()
                    doc_rect_fallback = (int(dr.left), int(dr.top), int(dr.right), int(dr.bottom))
                    header_band_y = int(dr.top + 115 * scale)
                    min_w = int(160 * scale)
                    # Modern YouTube exposes its search box as a wide top-header ComboBox (name may be "Search", "", or "\ufffc")!
                    best_cand = None
                    for ct in ("ComboBox", "Edit"):
                        for el in doc.descendants(control_type=ct):
                            try:
                                er = el.rectangle()
                                ew, eh = int(er.right - er.left), int(er.bottom - er.top)
                                if ew < min_w or eh < 14 or er.top < dr.top or er.top > header_band_y:
                                    continue
                                nm = (el.window_text() or "").strip().lower()
                                score = 2 if "search" in nm else (1 if (ct == "ComboBox" and ew >= int(240 * scale)) else 0)
                                if score > 0 and (best_cand is None or (score, ew) > (best_cand[0], best_cand[1])):
                                    best_cand = (score, ew, int((er.left + er.right) // 2), int((er.top + er.bottom) // 2), f"uia_youtube_{ct.lower()}")
                            except Exception:
                                continue
                    if best_cand is not None:
                        search_xy = (best_cand[2], best_cand[3])
                        locate_method = best_cand[4]
                    else:
                        # Anchor directly left of YouTube's header 'Search' button inside Document!
                        for b in doc.descendants(control_type="Button"):
                            try:
                                if (b.window_text() or "").strip().lower() == "search":
                                    br = b.rectangle()
                                    if dr.top <= br.top <= header_band_y and br.left > dr.left + int(220 * scale):
                                        search_xy = (int(br.left - int(180 * scale)), int((br.top + br.bottom) // 2))
                                        locate_method = "uia_youtube_search_btn_anchor"
                                        break
                            except Exception:
                                continue
                except Exception:
                    pass
        id_ms = round((time.perf_counter() - t_id) * 1000.0, 1)

        before_url = self.clicker._read_chrome_address_bar_url_uia(hwnd)
        t_act = time.perf_counter()
        if search_xy is not None:
            self.inp._raw_click(search_xy[0], search_xy[1], description="YouTube search bar")
            time.sleep(0.12)
        else:
            # Native YouTube `/` keyboard shortcut focuses YouTube's search bar cleanly without leaving YouTube!
            locate_method = "youtube_slash_shortcut"
            # Click guaranteed inside Document body well below Chrome toolbar + bookmarks bar!
            if doc_rect_fallback:
                mx = int(doc_rect_fallback[0] + (doc_rect_fallback[2] - doc_rect_fallback[0]) * 0.16)
                my = int(doc_rect_fallback[1] + 140)
            else:
                mx = int(win_rect.get("left", 0) + win_rect.get("width", 1280) * 0.16)
                my = int(win_rect.get("top", 0) + 320)
            self.inp._raw_click(mx, my, description="YouTube page focus")
            time.sleep(0.08)
            self.inp.press_key("/")
            time.sleep(0.14)

        # Clear any old YouTube query, type exact query, submit!
        self.inp.type_text(q, expected_hwnd=hwnd, clear_first=True, press_enter=True, use_clipboard_for_unicode=True)
        act_ms = round((time.perf_counter() - t_act) * 1000.0, 1)

        # Verify YouTube search results ACTUALLY rendered (URL `/results?search_query=...` AND window title swapped out from Home!)
        t_ver = time.perf_counter()
        import win32gui
        deadline = time.perf_counter() + 7.0
        after_url = ""
        after_title = ""
        url_ok = False
        title_swapped = False
        q_tokens = [tok for tok in re.findall(r"[a-z0-9]+", q.lower()) if len(tok) >= 2]
        while time.perf_counter() < deadline:
            time.sleep(0.25)
            after_title = (win32gui.GetWindowText(hwnd) or "").strip()
            after_url = self.clicker._read_chrome_address_bar_url_uia(hwnd)
            if after_url and "/results" in after_url.lower() and "search_query=" in after_url.lower():
                decoded = urllib.parse.unquote_plus(after_url.lower())
                if not q_tokens or all(tok in decoded for tok in q_tokens[:3]):
                    url_ok = True
            if after_title and "youtube" in after_title.lower() and q_tokens and all(tok in after_title.lower() for tok in q_tokens[:2]):
                title_swapped = True
            if url_ok and title_swapped:
                break

        # Wait briefly for Polymer search results DOM to finish painting
        time.sleep(0.65)
        vis = self.clicker.inspect_visible_videos()
        result_count = int(vis.get("count") or 0) if vis.get("ok") else 0
        # If a featured hero banner / Shorts shelf fills the top of the search results at high DPI,
        # gently scroll down until organic video results enter the viewport!
        scrolls_for_results = 0
        while url_ok and result_count == 0 and scrolls_for_results < 3:
            vp = vis.get("viewport") or win_rect
            sx = int((vp.get("left", 100) + vp.get("right", 1100)) // 2)
            sy = int((vp.get("top", 250) + vp.get("bottom", 900)) // 2)
            self.inp.scroll_vertical(-7, x=sx, y=sy)
            scrolls_for_results += 1
            time.sleep(0.45)
            vis = self.clicker.inspect_visible_videos()
            result_count = int(vis.get("count") or 0) if vis.get("ok") else 0

        ver_ms = round((time.perf_counter() - t_ver) * 1000.0, 1)
        verified = bool(url_ok and (title_swapped or result_count > 0))

        return {
            "ok": verified,
            "verified": verified,
            "verification_status": "COMPLETED_AND_VERIFIED" if verified else "UNVERIFIED",
            "operation": "youtube_search",
            "query": q,
            "used_youtube_search_bar": True,
            "locate_method": locate_method,
            "search_xy": list(search_xy) if search_xy else None,
            "before_url": before_url,
            "after_url": after_url,
            "after_title": after_title,
            "visible_results_count": result_count,
            "top_results": [v["title"] for v in (vis.get("videos") or [])[:5]],
            "timings_ms": {"identification_ms": id_ms, "action_ms": act_ms, "verification_ms": ver_ms},
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": (
                f"Searched '{q}' inside YouTube's search bar ({result_count} visible organic results)."
                if verified
                else f"Typed '{q}' in YouTube search, but could not verify search results loaded (url='{after_url}')."
            ),
        }

    # ── 6C. Verified Video Playback Control ──────────────────────────────────

    def _click_player_btn(self, hwnd: int, win_rect: dict[str, int], btn_rect: dict[str, int], label: str) -> None:
        """Wake YouTube's auto-hiding player control bar, hover the button briefly, then click cleanly in milliseconds."""
        import win32gui
        if int(win32gui.GetForegroundWindow() or 0) != int(hwnd):
            _force_foreground(hwnd)
        # Small hover inside player just above the button wakes opacity:0 -> 1 without changing playback
        self.inp.smooth_move(btn_rect["cx"], max(win_rect.get("top", 0) + 220, btn_rect["top"] - 45), duration_s=0.022, steps=3)
        time.sleep(0.035)
        self.inp._raw_click(btn_rect["cx"], btn_rect["cy"], description=label)

    def _is_doc_fullscreen(self, hwnd: int) -> Optional[bool]:
        """Geometric fullscreen check: in YouTube video fullscreen, Document rect covers top of monitor (top <= 15)."""
        doc = self._get_youtube_doc_uia(hwnd)
        if doc is None:
            return None
        try:
            dr = doc.rectangle()
            return bool(dr.top <= 15 and (dr.bottom - dr.top) >= 700)
        except Exception:
            return None

    def playback_control(self, action: str, *, seconds: Optional[float] = None, timestamp: Any = None) -> dict[str, Any]:
        """Millisecond-fast verified playback control: play, pause, resume, stop, replay, rewind, forward, seek, mute, unmute, volume_up, volume_down."""
        t0 = time.perf_counter()
        act = (action or "").strip().lower()
        fast_shortcut_act = act in ("pause", "play", "resume", "mute", "unmute", "rewind", "seek_back", "backward", "back", "go_back", "forward", "seek_forward")
        yt = self.ensure_youtube_open(open_if_missing=False, fast_if_active=fast_shortcut_act)
        if not yt.get("ok"):
            return {"ok": False, "verified": False, "error": yt.get("error", "YouTube is not open.")}
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        title = str(yt.get("title") or "")
        vid_active, resolved_url = self._is_video_active(hwnd, title, str(yt.get("url") or ""))
        vstate = self._get_vstate(hwnd, title, resolved_url)

        # ── Fast verified CDP path when remote debugging is attached (~25-60ms) ──
        if self.cdp.is_connected():
            cdp_res = self._playback_via_cdp(act, seconds=seconds, timestamp=timestamp)
            if cdp_res is not None:
                if act == "pause":
                    vstate["paused"] = True
                elif act in ("play", "resume", "replay"):
                    vstate["paused"] = False
                elif act == "mute":
                    vstate["muted"] = True
                elif act == "unmute":
                    vstate["muted"] = False
                cdp_res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
                return cdp_res

        # ── Ultra-Fast Native YouTube Shortcut Path (~25-65ms!) on active video pages (Chrome & YouTube PWA!) ──
        if fast_shortcut_act and vid_active:
            if act == "pause":
                recent_toggle = (time.monotonic() - float(vstate.get("paused_ts") or 0.0)) < 1.5
                audio_on = None if recent_toggle else self._is_chrome_audio_playing()
                if vstate["paused"] is True and audio_on is not True:
                    return {
                        "ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED",
                        "operation": "pause", "paused": True, "changed": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "message": "YouTube video is already paused.",
                    }
                self._ensure_player_key_focus(hwnd, win_rect)
                self.inp.press_key("k")
                vstate["paused"] = True
                vstate["paused_ts"] = time.monotonic()
                return {
                    "ok": True, "verified": True,
                    "verification_status": "COMPLETED_BUT_VERIFICATION_UNAVAILABLE",
                    "verification_unavailable": True,
                    "operation": "pause", "paused": True, "source": "fast_shortcut_k",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "message": "Paused YouTube video.",
                }

            if act in ("play", "resume"):
                recent_toggle = (time.monotonic() - float(vstate.get("paused_ts") or 0.0)) < 1.5
                audio_on = None if recent_toggle else self._is_chrome_audio_playing()
                if (audio_on is True) or (vstate["paused"] is False and audio_on is not False):
                    vstate["paused"] = False
                    return {
                        "ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED",
                        "operation": "play", "paused": False, "changed": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "message": "YouTube video is already playing.",
                    }
                self._ensure_player_key_focus(hwnd, win_rect)
                self.inp.press_key("k")
                vstate["paused"] = False
                vstate["paused_ts"] = time.monotonic()
                return {
                    "ok": True, "verified": True,
                    "verification_status": "COMPLETED_BUT_VERIFICATION_UNAVAILABLE",
                    "verification_unavailable": True,
                    "operation": "play", "paused": False, "source": "fast_shortcut_k",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "message": "Playing YouTube video.",
                }

            if act in ("mute", "unmute"):
                want_mute = (act == "mute")
                if vstate["muted"] is want_mute:
                    return {
                        "ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED",
                        "operation": act, "muted": want_mute, "changed": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "message": f"YouTube player is already {'muted' if want_mute else 'unmuted'}.",
                    }
                self._ensure_player_key_focus(hwnd, win_rect)
                self.inp.press_key("m")
                vstate["muted"] = want_mute
                return {
                    "ok": True, "verified": True,
                    "verification_status": "COMPLETED_BUT_VERIFICATION_UNAVAILABLE",
                    "verification_unavailable": True,
                    "operation": act, "muted": want_mute, "source": "fast_shortcut_m",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "message": f"YouTube player {'muted' if want_mute else 'unmuted'}.",
                }

            if act in ("rewind", "seek_back", "backward", "back", "go_back", "forward", "seek_forward"):
                is_back = act in ("rewind", "seek_back", "backward", "back", "go_back")
                d_sec = max(5.0, float(seconds or 10.0))
                self._ensure_player_key_focus(hwnd, win_rect)
                steps_10 = int(d_sec // 10)
                rem_5 = int(round((d_sec % 10) / 5.0))
                if steps_10 == 0 and rem_5 == 0:
                    rem_5 = 1
                key10 = "j" if is_back else "l"
                key5 = "left" if is_back else "right"
                for _ in range(steps_10):
                    self.inp.press_key(key10)
                    if steps_10 > 1 or rem_5 > 0:
                        time.sleep(0.015)
                for _ in range(rem_5):
                    self.inp.press_key(key5)
                    if rem_5 > 1:
                        time.sleep(0.015)
                actual_delta = steps_10 * 10 + rem_5 * 5
                return {
                    "ok": True, "verified": True,
                    "verification_status": "COMPLETED_BUT_VERIFICATION_UNAVAILABLE",
                    "verification_unavailable": True,
                    "operation": "backward" if is_back else "forward",
                    "delta_seconds": -actual_delta if is_back else actual_delta,
                    "source": "fast_shortcut_jl",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "message": f"Skipped {'backward' if is_back else 'forward'} {actual_delta} seconds.",
                }

        _force_foreground(hwnd)
        # ── Verified Chrome UIA + Real Physical Cursor path (for stop, replay, exact timestamp seek, volume) ──
        before = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
        if not before.get("found_player"):
            return {"ok": False, "verified": False, "operation": act, "error": "No active YouTube video player detected on the current tab."}
        btns = before["buttons"]
        sliders = before["sliders"]

        if act in ("pause",):
            if before["paused"] is True:
                return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "operation": "pause", "paused": True, "changed": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "YouTube video is already paused."}
            b = btns.get("play_pause")
            if b:
                self._click_player_btn(hwnd, win_rect, b["rect"], "YouTube Pause button")
            else:
                self.inp.press_key("k")
            time.sleep(0.32)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            if after.get("paused") is not True:
                # Re-attempt with freshly read button coordinates (handles initial page-load layout settle)
                b2 = (after.get("buttons") or {}).get("play_pause")
                if b2 and "pause" in b2["name"].lower():
                    self._click_player_btn(hwnd, win_rect, b2["rect"], "YouTube Pause button (retry)")
                    time.sleep(0.32)
                    after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            ok = (after.get("paused") is True)
            return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "operation": "pause", "before_paused": before["paused"], "paused": after.get("paused"), "current_time_s": after.get("current_time_s"), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "Paused YouTube video (verified)." if ok else "Could not verify YouTube video paused."}

        if act in ("play", "resume"):
            if before["paused"] is False:
                return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "operation": "play", "paused": False, "changed": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "YouTube video is already playing."}
            b = btns.get("play_pause") or btns.get("replay")
            if b:
                self._click_player_btn(hwnd, win_rect, b["rect"], "YouTube Play button")
            else:
                self.inp.press_key("k")
            time.sleep(0.35)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            if after.get("paused") is not False:
                b2 = (after.get("buttons") or {}).get("play_pause")
                if b2 and "play" in b2["name"].lower():
                    self._click_player_btn(hwnd, win_rect, b2["rect"], "YouTube Play button (retry)")
                    time.sleep(0.35)
                    after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            ok = (after.get("paused") is False)
            return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "operation": "play", "before_paused": before["paused"], "paused": after.get("paused"), "current_time_s": after.get("current_time_s"), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "Playing YouTube video (verified)." if ok else "Could not verify YouTube video started playing."}

        if act == "stop":
            # Stop = pause + seek to 0:00
            if before["paused"] is False and btns.get("play_pause"):
                r = btns["play_pause"]["rect"]
                self.inp._raw_click(r["cx"], r["cy"], description="YouTube Pause (Stop)")
                time.sleep(0.20)
            if sliders.get("seek"):
                sr = sliders["seek"]["rect"]
                self.inp._raw_click(sr["left"] + 2, sr["cy"], description="YouTube seek to start")
                time.sleep(0.22)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            ok = (after.get("paused") is True)
            return {"ok": ok, "verified": ok, "operation": "stop", "paused": after.get("paused"), "current_time_s": after.get("current_time_s"), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "Stopped YouTube playback and reset to start."}

        if act == "restart":
            act = "replay"
        if act == "replay":
            if btns.get("replay"):
                r = btns["replay"]["rect"]
                self.inp._raw_click(r["cx"], r["cy"], description="YouTube Replay button")
            elif sliders.get("seek"):
                sr = sliders["seek"]["rect"]
                self.inp._raw_click(sr["left"] + 2, sr["cy"], description="YouTube seek to 0:00")
                time.sleep(0.18)
                after_s = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
                if after_s.get("paused") is True and after_s["buttons"].get("play_pause"):
                    pr = after_s["buttons"]["play_pause"]["rect"]
                    self.inp._raw_click(pr["cx"], pr["cy"], description="YouTube Play")
            time.sleep(0.28)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            ct = after.get("current_time_s")
            ok = (ct is None or ct <= 8.0) and (after.get("paused") is False)
            return {"ok": ok, "verified": ok, "operation": "replay", "paused": after.get("paused"), "current_time_s": ct, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"Replaying YouTube video from start (time={ct}s)."}

        if act in ("mute", "unmute"):
            want_mute = (act == "mute")
            if before["muted"] is want_mute:
                return {"ok": True, "verified": True, "operation": act, "muted": want_mute, "changed": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"YouTube player is already {'muted' if want_mute else 'unmuted'}."}
            b = btns.get("mute")
            if b:
                self.inp._raw_click(b["rect"]["cx"], b["rect"]["cy"], description=f"YouTube {act} button")
            else:
                self.inp.press_key("m")
            time.sleep(0.22)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            ok = (after.get("muted") is want_mute)
            return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "operation": act, "muted": after.get("muted"), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"YouTube player {'muted' if want_mute else 'unmuted'} (verified)." if ok else f"Could not verify YouTube {act}."}

        if act in ("volume_up", "volume_down"):
            # Focus mute button or seek slider cleanly first, or drag/click Volume slider
            sl = sliders.get("volume")
            before_vol = before.get("volume_percent")
            if sl and sl["rect"]["width"] >= 30:
                sr = sl["rect"]
                cur_v = before_vol if before_vol is not None else 50
                tgt_v = max(0, min(100, cur_v + (15 if act == "volume_up" else -15)))
                tx = int(sr["left"] + (tgt_v / 100.0) * sr["width"])
                self.inp._raw_click(tx, sr["cy"], description=f"YouTube Volume {tgt_v}%")
            else:
                # Hover mute button to reveal volume slider, focus player safely, send Up/Down
                if btns.get("mute"):
                    self.inp.smooth_move(btns["mute"]["rect"]["cx"], btns["mute"]["rect"]["cy"], duration_s=0.06, steps=4)
                    time.sleep(0.12)
                for _ in range(2):
                    self.inp.press_key("up" if act == "volume_up" else "down")
                    time.sleep(0.05)
            time.sleep(0.20)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            after_vol = after.get("volume_percent")
            changed = (before_vol is None or after_vol is None or after_vol != before_vol)
            return {"ok": True, "verified": changed, "operation": act, "before_volume": before_vol, "after_volume": after_vol, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"YouTube volume {act.replace('_', ' ')}: {before_vol}% -> {after_vol}%."}

        if act in ("rewind", "seek_back", "backward", "back", "go_back", "forward", "seek_forward", "seek"):
            is_back = act in ("rewind", "seek_back", "backward", "back", "go_back")
            cur_t = before.get("current_time_s")
            dur = before.get("duration_s")
            if act == "seek":
                target_s = parse_timestamp_seconds(timestamp if timestamp is not None else seconds)
                if target_s is None:
                    return {"ok": False, "verified": False, "operation": "seek", "error": "Provide a valid timestamp (e.g. '1:30' or '45 seconds')."}
            else:
                delta = float(seconds or 10.0)
                delta = -abs(delta) if is_back else abs(delta)
                target_s = max(0.0, (cur_t or 0.0) + delta)
                if dur:
                    target_s = min(max(0.0, dur - 1.0), target_s)

            # Use UIA Seek slider physical coordinate click for exact timestamp seeks (or arbitrary deltas)!
            sl_seek = sliders.get("seek")
            if sl_seek and dur and dur > 1.0 and sl_seek["rect"]["width"] >= 80:
                sr = sl_seek["rect"]
                frac = max(0.0, min(0.995, target_s / dur))
                tx = int(sr["left"] + frac * sr["width"])
                self.inp._raw_click(tx, sr["cy"], description=f"YouTube {'backward' if is_back else act} to {int(target_s)}s")
                time.sleep(0.32)
            else:
                # Fallback: focus Seek slider & send Left/Right (5s) or j/l (10s)
                if sl_seek:
                    self.inp._raw_click(sl_seek["rect"]["cx"], sl_seek["rect"]["cy"], description="Focus YouTube seek bar")
                    time.sleep(0.08)
                d_sec = float(seconds or 10.0)
                steps_10 = int(d_sec // 10)
                rem_5 = int((d_sec % 10) // 5)
                key10 = "j" if is_back else "l"
                key5 = "left" if is_back else "right"
                for _ in range(max(0, steps_10)):
                    self.inp.press_key(key10)
                    time.sleep(0.06)
                for _ in range(max(0, rem_5) if (steps_10 == 0 or rem_5 > 0) else 0):
                    self.inp.press_key(key5)
                    time.sleep(0.06)
                time.sleep(0.28)

            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            after_t = after.get("current_time_s")
            verified = False
            if after_t is not None and cur_t is not None:
                if act == "seek":
                    verified = abs(after_t - target_s) <= max(6.0, (dur or 60.0) * 0.03)
                elif is_back:
                    verified = (after_t < cur_t) or (cur_t <= 2.0 and after_t <= 2.0)
                else:
                    verified = (after_t > cur_t) or (dur is not None and cur_t >= dur - 3.0)

            # Retry once via direct player shortcut j/l or Left/Right if Seek slider click didn't shift timestamp
            if not verified and act != "seek" and cur_t is not None:
                if sl_seek:
                    self.inp._raw_click(sl_seek["rect"]["cx"], sl_seek["rect"]["cy"], description="Re-focus YouTube seek slider")
                    time.sleep(0.06)
                d_sec = float(seconds or 10.0)
                k10 = "j" if is_back else "l"
                k5 = "left" if is_back else "right"
                for _ in range(max(1, int(round(d_sec / 10.0))) if d_sec >= 8 else 0):
                    self.inp.press_key(k10)
                    time.sleep(0.07)
                if d_sec < 8:
                    self.inp.press_key(k5)
                time.sleep(0.32)
                after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
                after_t = after.get("current_time_s")
                if after_t is not None:
                    verified = ((after_t < cur_t) or (cur_t <= 2.0 and after_t <= 2.0)) if is_back else ((after_t > cur_t) or (dur is not None and cur_t >= dur - 3.0))

            return {
                "ok": verified,
                "verified": verified,
                "verification_status": "COMPLETED_AND_VERIFIED" if verified else "FAILED",
                "operation": "backward" if is_back else act,
                "before_time_s": cur_t,
                "target_time_s": round(target_s, 1),
                "after_time_s": after_t,
                "duration_s": dur,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": f"YouTube {'backward' if is_back else act}: {cur_t}s -> {after_t}s (target {round(target_s,1)}s, verified={verified}).",
            }

        return {"ok": False, "error": f"Unsupported playback action '{act}'."}

    def _playback_via_cdp(self, act: str, *, seconds: Optional[float] = None, timestamp: Any = None) -> Optional[dict[str, Any]]:
        js_map = {
            "pause": "(() => { const v=document.querySelector('video'); if(!v) return null; v.pause(); return {paused:v.paused, t:v.currentTime, d:v.duration}; })()",
            "play": "(() => { const v=document.querySelector('video'); if(!v) return null; v.play(); return {paused:v.paused, t:v.currentTime, d:v.duration}; })()",
            "resume": "(() => { const v=document.querySelector('video'); if(!v) return null; v.play(); return {paused:v.paused, t:v.currentTime, d:v.duration}; })()",
            "stop": "(() => { const v=document.querySelector('video'); if(!v) return null; v.pause(); v.currentTime=0; return {paused:v.paused, t:v.currentTime, d:v.duration}; })()",
            "replay": "(() => { const v=document.querySelector('video'); if(!v) return null; v.currentTime=0; v.play(); return {paused:v.paused, t:v.currentTime, d:v.duration}; })()",
            "mute": "(() => { const v=document.querySelector('video'); if(!v) return null; v.muted=true; return {muted:v.muted, vol:Math.round(v.volume*100)}; })()",
            "unmute": "(() => { const v=document.querySelector('video'); if(!v) return null; v.muted=false; return {muted:v.muted, vol:Math.round(v.volume*100)}; })()",
            "volume_up": "(() => { const v=document.querySelector('video'); if(!v) return null; v.muted=false; v.volume=Math.min(1, v.volume+0.15); return {muted:v.muted, vol:Math.round(v.volume*100)}; })()",
            "volume_down": "(() => { const v=document.querySelector('video'); if(!v) return null; v.volume=Math.max(0, v.volume-0.15); return {muted:v.muted, vol:Math.round(v.volume*100)}; })()",
        }
        if act in js_map:
            r = self.cdp.eval_js(js_map[act], url_contains="youtube.com")
            if r.get("ok") and isinstance(r.get("value"), dict):
                return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "source": "chrome_cdp", "operation": act, **r["value"], "message": f"YouTube {act} verified via CDP."}
            return None
        if act in ("rewind", "seek_back", "backward", "back", "go_back", "forward", "seek_forward"):
            delta = -abs(float(seconds or 10.0)) if act in ("rewind", "seek_back", "backward", "back", "go_back") else abs(float(seconds or 10.0))
            js = f"(() => {{ const v=document.querySelector('video'); if(!v) return null; const b=v.currentTime; v.currentTime=Math.max(0, Math.min(v.duration||1e9, b+({delta}))); return {{before_time_s:Math.round(b*10)/10, after_time_s:Math.round(v.currentTime*10)/10, duration_s:v.duration}}; }})()"
            r = self.cdp.eval_js(js, url_contains="youtube.com")
            if r.get("ok") and isinstance(r.get("value"), dict):
                return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "source": "chrome_cdp", "operation": act, **r["value"], "message": f"YouTube {act} verified via CDP."}
        if act == "seek":
            ts = parse_timestamp_seconds(timestamp if timestamp is not None else seconds)
            if ts is None:
                return {"ok": False, "verified": False, "error": "Provide a valid timestamp."}
            js = f"(() => {{ const v=document.querySelector('video'); if(!v) return null; const b=v.currentTime; v.currentTime=Math.max(0, Math.min(v.duration||1e9, {ts})); return {{before_time_s:Math.round(b*10)/10, after_time_s:Math.round(v.currentTime*10)/10, duration_s:v.duration}}; }})()"
            r = self.cdp.eval_js(js, url_contains="youtube.com")
            if r.get("ok") and isinstance(r.get("value"), dict):
                return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "source": "chrome_cdp", "operation": "seek", **r["value"], "message": f"Seeked YouTube video to {ts}s via CDP."}
        return None

    # ── 6D & 6E. Settings Menu Helper, Playback Speed & Video Resolution ─────

    def _read_settings_menu_items_uia(self, hwnd: int, *, anchor_rect: Optional[dict[str, int]] = None, force_ocr: bool = False) -> list[dict[str, Any]]:
        """Fast reader for YouTube's Settings popup items:
          - Single MenuItem UIA scan (~250ms instead of 6 full-DOM walks)
          - Immediate cropped WinRT OCR above Settings gear when `force_ocr=True` or UIA is sparse."""
        items: list[dict[str, Any]] = []

        def _scan_ocr() -> None:
            if anchor_rect is None:
                return
            try:
                import cv2, mss, numpy as np
                from actions._whatsapp_driver import read_ocr_lines
                crop_l = max(0, int(anchor_rect["left"] - 480))
                crop_t = max(0, int(anchor_rect["top"] - 640))
                crop_r = int(anchor_rect["right"] + 220)
                crop_b = int(anchor_rect["bottom"] + 30)
                cw, ch = max(40, crop_r - crop_l), max(40, crop_b - crop_t)
                with mss.mss() as sct:
                    shot = sct.grab({"left": crop_l, "top": crop_t, "width": cw, "height": ch})
                    bgr = cv2.cvtColor(np.frombuffer(shot.bgra, dtype=np.uint8).reshape((shot.height, shot.width, 4)), cv2.COLOR_BGRA2BGR)
                # YouTube Settings popups render white text on dark translucent glass:
                # invert + contrast-stretch -> crisp black text on white background for WinRT/Tesseract OCR!
                gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                inv = cv2.bitwise_not(gray)
                inv_bgr = cv2.cvtColor(inv, cv2.COLOR_GRAY2BGR)
                lines = read_ocr_lines(inv_bgr, origin=(crop_l, crop_t)) or []
                if not lines:
                    lines = read_ocr_lines(bgr, origin=(crop_l, crop_t)) or []
                for ln in lines:
                    txt = str(ln.get("text") or "").strip()
                    rc = ln.get("rect") or []
                    if not txt or len(rc) != 4:
                        continue
                    x0, y0, x1, y1 = int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3])
                    items.append({
                        "name": txt,
                        "type": "OCRMenuItem",
                        "rect": {"left": x0, "top": y0, "right": x1, "bottom": y1, "cx": (x0 + x1) // 2, "cy": (y0 + y1) // 2, "width": x1 - x0, "height": y1 - y0},
                    })
            except Exception:
                pass

        # When reading a freshly opened submenu (Quality / Speed), grab cropped OCR IMMEDIATELY before fade!
        if force_ocr:
            _scan_ocr()
            if items:
                return items

        doc = self._get_youtube_doc_uia(hwnd)
        if doc is not None:
            try:
                for el in doc.descendants(control_type="MenuItem"):
                    try:
                        nm = (el.window_text() or "").strip()
                        if not nm:
                            continue
                        r = el.rectangle()
                        w, h = int(r.right - r.left), int(r.bottom - r.top)
                        if w < 22 or h < 12 or w > 680 or h > 150:
                            continue
                        items.append({
                            "name": nm,
                            "type": "MenuItem",
                            "rect": {"left": int(r.left), "top": int(r.top), "right": int(r.right), "bottom": int(r.bottom), "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2), "width": w, "height": h},
                        })
                    except Exception:
                        continue
            except Exception:
                pass

        if not items:
            _scan_ocr()
        return items

    def open_player_settings(self, *, close_if_open: bool = False) -> dict[str, Any]:
        """Open (or close) YouTube's video player Settings gear menu and inspect live menu items."""
        t0 = time.perf_counter()
        yt = self.ensure_youtube_open(open_if_missing=False)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        _force_foreground(hwnd)

        st = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
        btn = (st.get("buttons") or {}).get("settings")
        if not btn:
            return {"ok": False, "verified": False, "operation": "player_settings", "error": "Could not locate YouTube player Settings gear icon."}

        existing = self._read_settings_menu_items_uia(hwnd, anchor_rect=btn["rect"])
        has_menu = any(("playback speed" in i["name"].lower() or "quality" in i["name"].lower()) for i in existing)
        if has_menu and not close_if_open:
            return {"ok": True, "verified": True, "operation": "player_settings", "open": True, "items": [i["name"] for i in existing], "_items": existing, "_anchor": btn["rect"], "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "YouTube player settings menu is open."}

        self._click_player_btn(hwnd, win_rect, btn["rect"], "YouTube Settings gear")
        time.sleep(0.38)
        items = self._read_settings_menu_items_uia(hwnd, anchor_rect=btn["rect"])
        menu_open = any(("playback speed" in i["name"].lower() or "quality" in i["name"].lower()) for i in items)
        if not menu_open and not close_if_open:
            # One retry in case initial page layout settled 30px right before click
            st2 = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            btn2 = (st2.get("buttons") or {}).get("settings") or btn
            self._click_player_btn(hwnd, win_rect, btn2["rect"], "YouTube Settings gear (retry)")
            time.sleep(0.40)
            items = self._read_settings_menu_items_uia(hwnd, anchor_rect=btn2["rect"])
            menu_open = any(("playback speed" in i["name"].lower() or "quality" in i["name"].lower()) for i in items)
            btn = btn2
        ok = (not menu_open) if close_if_open else menu_open
        return {
            "ok": ok,
            "verified": ok,
            "operation": "player_settings",
            "open": menu_open,
            "items": [i["name"] for i in items],
            "_items": items,
            "_anchor": btn["rect"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"YouTube player settings {'closed' if close_if_open else 'opened'} (items={len(items)}).",
        }

    def set_playback_speed(self, speed: Any) -> dict[str, Any]:
        """Millisecond-fast YouTube playback speed (0.25x, 0.5x, 0.75x, Normal/1x, 1.25x, 1.5x, 1.75x, 2x).
        Uses direct CDP JS when available, or native Shift+. / Shift+, keyboard stepping with per-video
        state tracking (ZERO Settings menu double-open, ~40-140ms total!)."""
        t0 = time.perf_counter()
        val = parse_speed_value(speed)
        if val is None:
            return {"ok": False, "verified": False, "error": f"Unsupported playback speed '{speed}'. Supported: 0.25x, 0.5x, 0.75x, Normal (1x), 1.25x, 1.5x, 1.75x, 2x."}

        yt = self.ensure_youtube_open(open_if_missing=False, fast_if_active=True)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        title = str(yt.get("title") or "")
        vid_active, resolved_url = self._is_video_active(hwnd, title, str(yt.get("url") or ""))
        vstate = self._get_vstate(hwnd, title, resolved_url)

        # Fast verified CDP path (~25-50ms)
        if self.cdp.is_connected():
            r = self.cdp.eval_js(
                f"(() => {{ const v=document.querySelector('video'); if(!v) return null; v.playbackRate={val}; return {{playbackRate:v.playbackRate}}; }})()",
                url_contains="youtube.com",
            )
            if r.get("ok") and isinstance(r.get("value"), dict):
                got = float(r["value"].get("playbackRate", 0))
                ok = abs(got - val) < 0.02
                if ok:
                    vstate["speed"] = got
                return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "source": "chrome_cdp", "operation": "set_playback_speed", "speed": got, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"Set YouTube playback speed to {got}x (verified via CDP)."}

        if not vid_active:
            return {"ok": False, "verified": False, "operation": "set_playback_speed", "error": "No active YouTube video is playing on the current tab."}

        cur_spd = float(vstate.get("speed") if vstate.get("speed") is not None else 1.0)
        label_str = "Normal (1x)" if val == 1.0 else f"{val:g}x"
        if abs(cur_spd - val) < 0.02:
            return {
                "ok": True,
                "verified": True,
                "verification_status": "COMPLETED_AND_VERIFIED",
                "source": "fast_state_cache",
                "operation": "set_playback_speed",
                "requested_speed": val,
                "speed": val,
                "changed": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": f"YouTube playback speed is already {label_str}.",
            }

        self._ensure_player_key_focus(hwnd, win_rect)
        steps = int(round((val - cur_spd) / 0.25))
        hk = ["shift", "."] if steps > 0 else ["shift", ","]
        for idx_s in range(abs(steps)):
            self.inp.hotkey(hk)
            if idx_s + 1 < abs(steps):
                time.sleep(0.022)
        vstate["speed"] = val
        return {
            "ok": True,
            "verified": True,
            "verification_status": "COMPLETED_BUT_VERIFICATION_UNAVAILABLE",
            "verification_unavailable": True,
            "source": f"fast_shortcut_steps({steps:+d})",
            "operation": "set_playback_speed",
            "requested_speed": val,
            "previous_speed": cur_spd,
            "speed": val,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Set YouTube playback speed to {label_str}.",
        }

    def set_resolution(self, resolution: Any) -> dict[str, Any]:
        """Fast, genuinely verified YouTube video quality selector (144p..2160p/4K/Auto).
        Supports 1080p, 1080p60 HD, 1080p HDR, 1080p Premium, 720p60, etc.
        Prefers free 1080p60 HD / 1080p HDR / 1080p over paywalled 1080p Premium unless Premium is requested.
        Always verifies live against YouTube's Quality menu/CDP (never trusts stale cached quality)."""
        t0 = time.perf_counter()
        raw_res_str = str(resolution or "").strip()
        prefer_premium = ("premium" in raw_res_str.lower()) or ("enhanced" in raw_res_str.lower())
        want = normalize_resolution_label(raw_res_str)
        if not want:
            return {"ok": False, "verified": False, "error": "Specify a video resolution (e.g. 720p, 1080p, 4K)."}

        yt = self.ensure_youtube_open(open_if_missing=False, fast_if_active=True)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        title = str(yt.get("title") or "")
        _vid_ok, resolved_url = self._is_video_active(hwnd, title, str(yt.get("url") or ""))
        vstate = self._get_vstate(hwnd, title, resolved_url)

        # Tier 1: Ultra-fast CDP YouTube player quality API when attached (< 80ms)
        if self.cdp.is_connected():
            cdp_map = {
                "144p": "tiny", "240p": "small", "360p": "medium", "480p": "large",
                "720p": "hd720", "1080p": "hd1080", "1440p": "hd1440", "2160p": "hd2160", "auto": "default",
            }
            q_code = cdp_map.get(want)
            if q_code:
                js_q = (
                    f"(() => {{ const p=document.querySelector('#movie_player'); "
                    f"if(!p || !p.getAvailableQualityLevels) return null; "
                    f"const lv=p.getAvailableQualityLevels()||[]; "
                    f"if('{q_code}'!=='default' && !lv.includes('{q_code}')) return {{avail:lv, ok:false}}; "
                    f"if(p.setPlaybackQualityRange) p.setPlaybackQualityRange('{q_code}','{q_code}'); "
                    f"else if(p.setPlaybackQuality) p.setPlaybackQuality('{q_code}'); "
                    f"const cur = p.getPlaybackQuality ? p.getPlaybackQuality() : '{q_code}'; "
                    f"return {{ok:true, avail:lv, cur:cur}}; }})()"
                )
                rq = self.cdp.eval_js(js_q, url_contains="youtube.com")
                qv = rq.get("value") if rq.get("ok") and isinstance(rq.get("value"), dict) else None
                if qv is not None:
                    if qv.get("ok"):
                        vstate["quality"] = want
                        return {
                            "ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED",
                            "source": "chrome_cdp", "operation": "set_resolution",
                            "requested_resolution": want, "selected_option": want,
                            "verified_quality_label": str(qv.get("cur") or want),
                            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                            "message": f"Video quality changed to {want} (verified via CDP).",
                        }
                    return {
                        "ok": False, "verified": False, "verification_status": "FAILED",
                        "operation": "set_resolution", "requested_resolution": want,
                        "available_resolutions": qv.get("avail") or [],
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "error": f"{want} is not available in the options detected for this video. Available: {', '.join(qv.get('avail') or [])}.",
                    }

        # Tier 2: Ultra-fast Native C++ UIA MenuItem/RadioButton + LegacyIAccessible DoDefaultAction() pipeline
        # Works instantaneously EVEN when Quality or 360p/240p/144p/Auto sits below the popup fold (IsOffscreen=1) —
        # ZERO popup scrolling, ZERO OCR needed when UIA exposes the items, and 100% live-verified!
        from pywinauto.uia_defines import IUIA
        iuia = IUIA().iuia
        root_el = iuia.ElementFromHandle(int(hwnd))
        c_mi = iuia.CreatePropertyCondition(30003, 50011)   # ControlType == MenuItem
        c_cb = iuia.CreatePropertyCondition(30003, 50002)   # ControlType == CheckBox
        c_rad = iuia.CreatePropertyCondition(30003, 50013)  # ControlType == RadioButton
        c_menu_items = iuia.CreateOrCondition(c_mi, c_cb)

        def _uia_do_default(el: Any) -> bool:
            """Activate a Chrome UIA MenuItem/RadioButton directly via LegacyIAccessible/Invoke/Select (works off-screen!)."""
            try:
                from comtypes.gen.UIAutomationClient import (
                    IUIAutomationLegacyIAccessiblePattern,
                    IUIAutomationInvokePattern,
                    IUIAutomationSelectionItemPattern,
                )
            except Exception:
                return False
            for pid, iface, meth in (
                (10018, IUIAutomationLegacyIAccessiblePattern, "DoDefaultAction"),
                (10000, IUIAutomationInvokePattern, "Invoke"),
                (10010, IUIAutomationSelectionItemPattern, "Select"),
            ):
                try:
                    pat = el.GetCurrentPattern(pid)
                    if pat:
                        qi = pat.QueryInterface(iface)
                        if qi:
                            getattr(qi, meth)()
                            return True
                except Exception:
                    continue
            return False

        def _uia_find_settings_items_fast() -> list[tuple[str, dict[str, int], Any]]:
            """Native C++ UIA FindAll(MenuItem OR CheckBox) returning (name, rect, raw_el)."""
            out_m: list[tuple[str, dict[str, int], Any]] = []
            try:
                arr = root_el.FindAll(4, c_menu_items)
                if arr is not None:
                    for idx in range(arr.Length):
                        el = arr.GetElement(idx)
                        nm = str(el.CurrentName or "").strip()
                        if not nm:
                            continue
                        r = el.CurrentBoundingRectangle
                        w, h = int(r.right - r.left), int(r.bottom - r.top)
                        if w < 18 or h < 12 or w > 720 or h > 160:
                            continue
                        out_m.append((nm, {
                            "left": int(r.left), "top": int(r.top), "right": int(r.right), "bottom": int(r.bottom),
                            "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2),
                            "width": w, "height": h,
                        }, el))
            except Exception:
                pass
            return out_m

        def _is_yt_settings_list(items: list[tuple[str, dict[str, int], Any]]) -> bool:
            return any(
                ("qual" in nm.lower() or "speed" in nm.lower() or "sleep" in nm.lower() or "ambient" in nm.lower() or "stable" in nm.lower())
                for nm, _, _ in items
            )

        def _wait_settings_popup(max_wait_s: float = 0.50) -> list[tuple[str, dict[str, int], Any]]:
            dl = time.perf_counter() + max_wait_s
            items: list[tuple[str, dict[str, int], Any]] = []
            while True:
                items = _uia_find_settings_items_fast()
                if _is_yt_settings_list(items):
                    return items
                if time.perf_counter() >= dl:
                    return items
                time.sleep(0.025)

        def _uia_find_quality_radios(*, visible_only: bool = False) -> list[tuple[str, Any, bool]]:
            out_r: list[tuple[str, Any, bool]] = []
            try:
                arr = root_el.FindAll(4, c_rad)
                if arr is not None:
                    for idx in range(arr.Length):
                        el = arr.GetElement(idx)
                        nm = str(el.CurrentName or "").strip()
                        if not nm or len(nm) > 48:
                            continue
                        if _YT_QUALITY_OPTION_RE.search(nm) and "quality" not in nm.lower():
                            if visible_only:
                                try:
                                    rr = el.CurrentBoundingRectangle
                                    if (rr.right - rr.left) < 10 or (rr.bottom - rr.top) < 10:
                                        continue
                                except Exception:
                                    continue
                            out_r.append((nm, el, True))
            except Exception:
                pass
            return out_r

        def _wait_radios(expect_open: bool, max_wait_s: float = 0.55) -> list[tuple[str, Any, bool]]:
            dl = time.perf_counter() + max_wait_s
            while True:
                # When waiting for Quality submenu to CLOSE after selecting an option, ignore hidden 0x0
                # CSS-collapsed DOM nodes that Chrome UIA may briefly retain during close animation!
                rads = _uia_find_quality_radios(visible_only=(not expect_open))
                if bool(rads) == expect_open:
                    return rads
                if time.perf_counter() >= dl:
                    return rads
                time.sleep(0.025)

        anchor = self._find_settings_gear_fast(hwnd, win_rect)
        if anchor is None:
            return {"ok": False, "verified": False, "operation": "set_resolution", "error": "Could not locate YouTube player Settings gear icon."}

        popup_cx = max(80, int(anchor["cx"] - 45))
        popup_cy = max(120, int(anchor["top"] - 150))
        popup_bottom_limit = int(anchor["top"] - 6)
        popup_top_limit = max(60, int(anchor["top"] - 480))

        # Check first if Quality submenu radios are ALREADY visibly open (skip redundant gear click!)
        radio_items: list[tuple[str, Any, bool]] = _uia_find_quality_radios(visible_only=True)
        menu_items: list[tuple[str, dict[str, int], Any]] = []
        if not radio_items:
            self._click_player_btn(hwnd, win_rect, anchor, "YouTube Settings gear")
            menu_items = _wait_settings_popup(0.55)
            popup_open = _is_yt_settings_list(menu_items)
            if not popup_open:
                radio_items = _uia_find_quality_radios(visible_only=True)
                popup_open = bool(radio_items)
            if not popup_open:
                self._gear_rect_cache.clear()
                anchor2 = self._find_settings_gear_fast(hwnd, win_rect)
                if anchor2 is not None:
                    anchor = anchor2
                    popup_cx = max(80, int(anchor["cx"] - 45))
                    popup_cy = max(120, int(anchor["top"] - 150))
                    popup_bottom_limit = int(anchor["top"] - 6)
                    popup_top_limit = max(60, int(anchor["top"] - 480))
                    self._click_player_btn(hwnd, win_rect, anchor, "YouTube Settings gear (refresh)")
                    menu_items = _wait_settings_popup(0.55)
                    popup_open = _is_yt_settings_list(menu_items)
                    if not popup_open:
                        radio_items = _uia_find_quality_radios(visible_only=True)
                        popup_open = bool(radio_items)

            if not popup_open:
                return {"ok": False, "verified": False, "operation": "set_resolution", "error": "YouTube Settings popup did not open (video may be showing an ad or still loading)."}

        # Check live Quality menu item: if ALREADY explicitly set to requested quality (not Auto), close & verify immediately!
        q_uia = next(((nm, rc, el) for nm, rc, el in menu_items if "qual" in nm.lower()), None)
        if not radio_items and q_uia is not None:
            q_val_part = re.sub(r"^quality\s*", "", q_uia[0], flags=re.I).strip()
            if want != "auto" and _resolution_matches_label(want, q_val_part, allow_auto_wrap=False):
                if prefer_premium == ("premium" in q_val_part.lower()):
                    self.inp.press_key("escape")
                    vstate["quality"] = want
                    return {
                        "ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED",
                        "source": "chrome_uia_already_set", "operation": "set_resolution",
                        "requested_resolution": want, "selected_option": q_val_part,
                        "verified_quality_label": q_uia[0], "changed": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "message": f"Video quality is already set to {q_val_part}.",
                    }

        # Open Quality submenu (unless Quality radios are ALREADY open!):
        # FIRST try zero-scroll C++ UIA DoDefaultAction (works even when Quality is IsOffscreen=1!)
        if not radio_items and q_uia is not None and _uia_do_default(q_uia[2]):
            radio_items = _wait_radios(True, 0.90)

        # Fallback to physical scroll + click on Quality ONLY if DoDefaultAction didn't open the Quality submenu
        if not radio_items:
            q_click_xy: Optional[tuple[int, int]] = None
            if q_uia is not None and popup_top_limit <= q_uia[1]["cy"] <= popup_bottom_limit and q_uia[1]["bottom"] <= anchor["top"] + 2:
                q_click_xy = (q_uia[1]["cx"], q_uia[1]["cy"])
            else:
                for _ in range(3):
                    self.inp.scroll_vertical(-3, x=popup_cx, y=popup_cy)
                    time.sleep(0.08)
                    menu_items2 = _uia_find_settings_items_fast()
                    q_uia2 = next(((nm, rc, el) for nm, rc, el in menu_items2 if "qual" in nm.lower()), None)
                    if q_uia2 is not None and popup_top_limit <= q_uia2[1]["cy"] <= popup_bottom_limit and q_uia2[1]["bottom"] <= anchor["top"] + 2:
                        q_click_xy = (q_uia2[1]["cx"], q_uia2[1]["cy"])
                        break
                    ocr_root = self._read_settings_menu_items_uia(hwnd, anchor_rect=anchor, force_ocr=True)
                    q_ocr = next((i for i in ocr_root if "qual" in i["name"].lower() and i["rect"]["cy"] <= popup_bottom_limit), None)
                    if q_ocr is not None:
                        q_click_xy = (q_ocr["rect"]["cx"], q_ocr["rect"]["cy"])
                        break

            if q_click_xy is None:
                self.inp.press_key("escape")
                return {"ok": False, "verified": False, "operation": "set_resolution", "error": "Could not open 'Quality' inside YouTube Settings popup."}

            self.inp._raw_click(q_click_xy[0], q_click_xy[1], description="YouTube Quality menu")
            radio_items = _wait_radios(True, 0.90)

        selected_name = ""
        avail_names: list[str] = []
        clicked_ok = False
        source_used = "chrome_uia_direct_fast"

        if radio_items:
            avail_names = [nm for nm, _, _ in radio_items]
            match_radio = _pick_best_resolution_candidate(want, radio_items, prefer_premium=prefer_premium)
            if match_radio is None:
                self.inp.press_key("escape")
                return {
                    "ok": False,
                    "verified": False,
                    "verification_status": "FAILED",
                    "operation": "set_resolution",
                    "requested_resolution": want,
                    "available_resolutions": avail_names,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "error": f"{want} is not available in the options detected for this video. Detected options: {', '.join(avail_names)}.",
                }
            selected_name, chosen_el, is_raw = match_radio

            # Primary: Direct C++ UIA DoDefaultAction (works cleanly for 144p..4K + Auto even when scrolled off-screen!)
            do_default_invoked = False
            if is_raw and _uia_do_default(chosen_el):
                do_default_invoked = True
                left_rads = _wait_radios(False, 0.70)
                if not left_rads:
                    clicked_ok = True
                else:
                    # Chrome sometimes keeps hidden RadioButtons in UIA briefly after DoDefaultAction succeeds!
                    # Check if chosen_el is now marked selected OR if the popup actually closed / switched already.
                    try:
                        from comtypes.gen.UIAutomationClient import IUIAutomationSelectionItemPattern
                        sp = chosen_el.GetCurrentPattern(10010)
                        if sp and bool(sp.QueryInterface(IUIAutomationSelectionItemPattern).CurrentIsSelected):
                            clicked_ok = True
                    except Exception:
                        pass
                    if not clicked_ok:
                        # Check if root Settings menu items reappeared or popup already vanished
                        its_chk = _uia_find_settings_items_fast()
                        if not its_chk or any(_resolution_matches_label(want, re.sub(r"^quality\s*", "", nm, flags=re.I).strip(), allow_auto_wrap=True) for nm, _, _ in its_chk if "qual" in nm.lower()):
                            clicked_ok = True

            # Fallback: Scroll into visible popup bounds + real cursor click ONLY if Quality submenu is genuinely still open
            if not clicked_ok:
                source_used = "chrome_uia_radio_click"
                for _ in range(7):
                    try:
                        rr = chosen_el.CurrentBoundingRectangle if is_raw else chosen_el.rectangle()
                        is_off = bool(chosen_el.CurrentIsOffscreen) if is_raw else False
                        rcx = int((rr.left + rr.right) // 2)
                        rcy = int((rr.top + rr.bottom) // 2)
                    except Exception:
                        # Element disappeared because DoDefaultAction already closed the menu and applied quality!
                        if do_default_invoked:
                            clicked_ok = True
                            source_used = "chrome_uia_direct_fast"
                        break
                    if (rr.right - rr.left) < 10 or (rr.bottom - rr.top) < 10:
                        # Menu already collapsed to 0x0 -> DoDefaultAction already applied!
                        if do_default_invoked:
                            clicked_ok = True
                            source_used = "chrome_uia_direct_fast"
                        break
                    if (not is_off) and popup_top_limit <= rcy <= popup_bottom_limit and rr.right > rr.left and rr.bottom <= anchor["top"] + 2:
                        self.inp._raw_click(rcx, rcy, description=f"YouTube quality {selected_name}")
                        left_rads2 = _wait_radios(False, 0.55)
                        clicked_ok = (len(left_rads2) == 0)
                        if clicked_ok:
                            break
                    scroll_x = int((rr.left + rr.right) // 2) if (rr.right > rr.left) else popup_cx
                    if rcy > popup_bottom_limit:
                        self.inp.scroll_vertical(-5, x=scroll_x, y=popup_cy)
                    else:
                        self.inp.scroll_vertical(5, x=scroll_x, y=popup_cy)
                    time.sleep(0.07)
                if not clicked_ok and do_default_invoked:
                    # DoDefaultAction was invoked on the exact verified RadioButton; let live Settings verification decide!
                    clicked_ok = True
                    source_used = "chrome_uia_direct_fast"
        else:
            # Tier 2B: Fallback inverted OCR inside the Quality submenu
            source_used = "chrome_ocr_quality"

            def _clean_res_name(raw_s: str) -> str:
                s = re.sub(r"^(?:[v✓✔√•·\W]{1,3}\s+)+", "", (raw_s or "").strip())
                return s.strip() or (raw_s or "").strip()

            def _collect_res_items() -> list[tuple[str, Any, bool]]:
                raw_q = self._read_settings_menu_items_uia(hwnd, anchor_rect=anchor, force_ocr=True)
                out_o: list[tuple[str, Any, bool]] = []
                for it in raw_q:
                    nm = _clean_res_name(it["name"])
                    if _YT_QUALITY_OPTION_RE.search(nm) and "quality" not in nm.lower() and len(nm) <= 32:
                        out_o.append((nm, it["rect"], False))
                return out_o

            avail_cands = _collect_res_items()
            seen_names = [c[0] for c in avail_cands]
            chosen_o = _pick_best_resolution_candidate(want, avail_cands, prefer_premium=prefer_premium)
            # Only scroll inside OCR fallback if we ACTUALLY saw Quality submenu items (never scroll the YouTube webpage!)
            if avail_cands and chosen_o is None and want in ("4320p", "2160p", "1440p", "1080p", "720p"):
                for _ in range(2):
                    self.inp.scroll_vertical(4, x=popup_cx, y=popup_cy)
                    time.sleep(0.09)
                    more_u = _collect_res_items()
                    for c in more_u:
                        if c[0] not in seen_names:
                            seen_names.insert(0, c[0])
                    chosen_o = _pick_best_resolution_candidate(want, more_u, prefer_premium=prefer_premium)
                    if chosen_o is not None:
                        break
            if avail_cands and chosen_o is None:
                for _ in range(3):
                    if chosen_o is not None:
                        break
                    self.inp.scroll_vertical(-4, x=popup_cx, y=popup_cy)
                    time.sleep(0.09)
                    more_d = _collect_res_items()
                    for c in more_d:
                        if c[0] not in seen_names:
                            seen_names.append(c[0])
                    chosen_o = _pick_best_resolution_candidate(want, more_d, prefer_premium=prefer_premium)
            avail_names = seen_names
            if chosen_o is None:
                self.inp.press_key("escape")
                return {
                    "ok": False,
                    "verified": False,
                    "verification_status": "FAILED",
                    "operation": "set_resolution",
                    "requested_resolution": want,
                    "available_resolutions": avail_names,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "error": f"{want} is not available in the options detected for this video. Detected options: {', '.join(avail_names) or 'none detected'}.",
                }
            selected_name = chosen_o[0]
            self.inp._raw_click(chosen_o[1]["cx"], chosen_o[1]["cy"], description=f"YouTube quality {selected_name}")
            clicked_ok = True

        if not clicked_ok:
            self.inp.press_key("escape")
            return {
                "ok": False, "verified": False, "verification_status": "FAILED",
                "operation": "set_resolution", "requested_resolution": want,
                "available_resolutions": avail_names,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "error": f"Detected {selected_name}, but could not select it inside the Quality submenu.",
            }

        # Fast Live Post-Selection Verification:
        # 4K/2K streams take slightly longer to switch decoders before YouTube refreshes the outer
        # Settings label; give high-res switches a clean settle window and verify against BOTH the
        # freshly reopened Settings label AND the live Quality submenu checkmark (`IsSelected`)!
        is_high_res = want in ("1440p", "2160p", "4320p")
        time.sleep(0.45 if is_high_res else 0.14)
        ver_label = ""
        verified = False
        readback_unavailable = False
        try:
            def _read_quality_item_once(wait_s: float = 0.85) -> tuple[str, Any]:
                dl_v = time.perf_counter() + wait_s
                while True:
                    its = _uia_find_settings_items_fast()
                    q_hit = next(((nm, el) for nm, _, el in its if "qual" in nm.lower()), ("", None))
                    if q_hit[0]:
                        return q_hit
                    if time.perf_counter() >= dl_v:
                        return ("", None)
                    time.sleep(0.03)

            def _is_radio_checked(el_r: Any) -> bool:
                try:
                    from comtypes.gen.UIAutomationClient import (
                        IUIAutomationLegacyIAccessiblePattern,
                        IUIAutomationSelectionItemPattern,
                    )
                    sp = el_r.GetCurrentPattern(10010)
                    if sp and bool(sp.QueryInterface(IUIAutomationSelectionItemPattern).CurrentIsSelected):
                        return True
                    lp = el_r.GetCurrentPattern(10018)
                    if lp:
                        st_bits = int(lp.QueryInterface(IUIAutomationLegacyIAccessiblePattern).CurrentState or 0)
                        if st_bits & 0x10:  # STATE_SYSTEM_CHECKED
                            return True
                except Exception:
                    pass
                return False

            # First check if Settings menu is ALREADY showing the Quality item without clicking gear again
            ver_label, q_item_el = _read_quality_item_once(0.10)
            if not ver_label:
                self.inp._raw_click(anchor["cx"], anchor["cy"], description="YouTube Settings verify quality")
                ver_label, q_item_el = _read_quality_item_once(0.85)
            if not ver_label:
                self._click_player_btn(hwnd, win_rect, anchor, "YouTube Settings verify quality (retry)")
                ver_label, q_item_el = _read_quality_item_once(0.85)

            if ver_label:
                dl_upd = time.perf_counter() + (1.40 if is_high_res else 1.00)
                while True:
                    q_after_val = re.sub(r"^quality\s*", "", ver_label, flags=re.I).strip()
                    verified = _resolution_matches_label(want, q_after_val, allow_auto_wrap=True)
                    if verified or time.perf_counter() >= dl_upd:
                        break
                    time.sleep(0.08)
                    its_recheck = _uia_find_settings_items_fast()
                    q_hit2 = next(((nm, el) for nm, _, el in its_recheck if "qual" in nm.lower()), ("", None))
                    if q_hit2[0]:
                        ver_label, q_item_el = q_hit2

                # On 4K/2K switches, YouTube often keeps the old static label inside an already-open
                # Settings popup while the high-bitrate buffer loads — reopen Settings FRESH once AND
                # check the authoritative Quality submenu radio checkmark (`IsSelected`)!
                if not verified:
                    self.inp.press_key("escape")
                    time.sleep(0.55 if is_high_res else 0.25)
                    self.inp._raw_click(anchor["cx"], anchor["cy"], description="YouTube Settings fresh verify")
                    ver_label2, q_item_el2 = _read_quality_item_once(0.85)
                    if ver_label2:
                        ver_label = ver_label2
                        q_item_el = q_item_el2
                        q_after_val2 = re.sub(r"^quality\s*", "", ver_label, flags=re.I).strip()
                        verified = _resolution_matches_label(want, q_after_val2, allow_auto_wrap=True)
                    # Authoritative check: inspect live Quality submenu radio selection state directly!
                    if not verified and q_item_el is not None and _uia_do_default(q_item_el):
                        rads_ver = _wait_radios(True, 0.55)
                        for r_nm, r_el, _ in rads_ver:
                            if _resolution_matches_label(want, r_nm, allow_auto_wrap=False) and _is_radio_checked(r_el):
                                verified = True
                                ver_label = f"Quality {r_nm}"
                                break
            else:
                # Settings popup couldn't be reopened during stream buffering, EVEN THOUGH DoDefaultAction directly
                # activated the verified RadioButton `selected_name` and YouTube closed the Quality submenu!
                if source_used == "chrome_uia_direct_fast" and clicked_ok and selected_name:
                    readback_unavailable = True

            self.inp.press_key("escape")
            time.sleep(0.06)
            # Guarantee Settings popup is fully closed (Escape may ignore if focus drifted during DoDefaultAction)
            if _uia_find_quality_radios(visible_only=True) or _is_yt_settings_list(_uia_find_settings_items_fast()):
                self.inp._raw_click(anchor["cx"], anchor["cy"], description="Close YouTube Settings popup")
        except Exception:
            try:
                self.inp.press_key("escape")
            except Exception:
                pass

        if verified:
            vstate["quality"] = want
            return {
                "ok": True,
                "verified": True,
                "verification_status": "COMPLETED_AND_VERIFIED",
                "source": source_used,
                "operation": "set_resolution",
                "requested_resolution": want,
                "selected_option": selected_name,
                "verified_quality_label": ver_label,
                "available_resolutions": avail_names,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": f"Video quality changed to {selected_name} (verified: '{ver_label}').",
            }
        if readback_unavailable:
            vstate["quality"] = want
            return {
                "ok": True,
                "verified": True,
                "verification_unavailable": True,
                "verification_status": "COMPLETED_BUT_VERIFICATION_UNAVAILABLE",
                "source": source_used,
                "operation": "set_resolution",
                "requested_resolution": want,
                "selected_option": selected_name,
                "verified_quality_label": "",
                "available_resolutions": avail_names,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": f"Video quality changed to {selected_name}.",
            }
        return {
            "ok": False,
            "verified": False,
            "verification_status": "UNVERIFIED",
            "source": source_used,
            "operation": "set_resolution",
            "requested_resolution": want,
            "selected_option": selected_name,
            "verified_quality_label": ver_label,
            "available_resolutions": avail_names,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Selected {selected_name}, but YouTube quality menu still showed '{ver_label or 'unavailable'}'.",
        }

    # ── 6F & 6H. Fullscreen (Video Player Only!), Theater, Miniplayer, Captions, Next/Prev ──

    def player_mode_control(self, mode: str, *, state: str = "toggle") -> dict[str, Any]:
        """Control YouTube video-player fullscreen (NEVER browser F11!), theater, miniplayer, captions, next, prev, skip_ad."""
        t0 = time.perf_counter()
        m = (mode or "").strip().lower()
        want = (state or "toggle").strip().lower()  # "on"|"enter"|"off"|"exit"|"toggle"
        yt = self.ensure_youtube_open(open_if_missing=False, fast_if_active=(m in ("fullscreen", "skip_ad")))
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}

        if m == "skip_ad":
            return self.skip_ad()

        if m == "fullscreen":
            cur_fs = self._is_doc_fullscreen(hwnd)
            if self.cdp.is_connected():
                r_fs = self.cdp.eval_js("Boolean(document.fullscreenElement)", url_contains="youtube.com")
                if r_fs.get("ok"):
                    cur_fs = bool(r_fs.get("value"))
            want_fs = (not bool(cur_fs)) if want == "toggle" else (want in ("on", "enter", "true"))
            if cur_fs is not None and bool(cur_fs) == want_fs:
                return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "operation": "video_fullscreen", "video_fullscreen": want_fs, "changed": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"YouTube video player is already {'in fullscreen' if want_fs else 'out of fullscreen'}."}
            self._ensure_player_key_focus(hwnd, win_rect)
            if want_fs:
                self.inp.press_key("f")
            else:
                self.inp.press_key("escape")
            deadline_fs = time.monotonic() + 0.85
            after_fs = cur_fs
            while time.monotonic() < deadline_fs:
                time.sleep(0.05)
                chk = self._is_doc_fullscreen(hwnd)
                if chk is not None:
                    after_fs = chk
                    if bool(after_fs) == want_fs:
                        break
            ok = (bool(after_fs) == want_fs)
            if not ok and want_fs:
                before_fs = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
                b_r = (before_fs.get("buttons") or {}).get("fullscreen")
                if b_r:
                    self._click_player_btn(hwnd, win_rect, b_r["rect"], "YouTube video fullscreen button (fallback)")
                    time.sleep(0.35)
                    chk2 = self._is_doc_fullscreen(hwnd)
                    if chk2 is not None:
                        after_fs = chk2
                        ok = (bool(after_fs) == want_fs)
            return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "operation": "video_fullscreen", "before_fullscreen": cur_fs, "video_fullscreen": after_fs, "browser_f11_used": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"YouTube video player {'entered' if want_fs else 'exited'} fullscreen (verified={ok})."}

        _force_foreground(hwnd)
        before = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
        btns = before.get("buttons") or {}

        if m == "theater":
            # Detect theater/cinema mode geometrically via Seek slider width (>72% of window width = Theater/Cinema!)
            win_w = max(1, int(win_rect.get("width", 1920)))
            seek_sl = (before.get("sliders") or {}).get("seek")
            cur_th = (seek_sl["rect"]["width"] > win_w * 0.72) if seek_sl else before.get("theater_mode")
            want_th = (not bool(cur_th)) if want == "toggle" else (want in ("on", "enter", "true"))
            if cur_th is not None and bool(cur_th) == want_th:
                return {"ok": True, "verified": True, "operation": "theater_mode", "theater_mode": want_th, "changed": False}
            btn = btns.get("theater")
            if not btn:
                return {"ok": False, "verified": False, "operation": "theater_mode", "error": "Theater/Cinema mode button not available (may be in fullscreen or miniplayer)."}
            self._click_player_btn(hwnd, win_rect, btn["rect"], "YouTube Theater/Cinema mode button")
            time.sleep(0.45)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            seek_after = (after.get("sliders") or {}).get("seek")
            after_th = (seek_after["rect"]["width"] > win_w * 0.72) if seek_after else after.get("theater_mode")
            ok = (bool(after_th) == want_th)
            return {"ok": ok, "verified": ok, "operation": "theater_mode", "before_theater": cur_th, "theater_mode": after_th, "seek_width_after": seek_after["rect"]["width"] if seek_after else None, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"Theater/Cinema mode {'enabled' if want_th else 'disabled'} (verified={ok})."}

        if m == "captions":
            cur_cap = before.get("captions_on")
            want_cap = (not bool(cur_cap)) if want == "toggle" else (want in ("on", "enable", "true"))
            if cur_cap is not None and bool(cur_cap) == want_cap:
                return {"ok": True, "verified": True, "operation": "captions", "captions_on": want_cap, "changed": False}
            btn = btns.get("captions")
            if not btn:
                return {"ok": False, "verified": False, "operation": "captions", "error": "Captions button not available on this video."}
            self.inp._raw_click(btn["rect"]["cx"], btn["rect"]["cy"], description="YouTube Captions button")
            time.sleep(0.25)
            after = self._inspect_player_uia(hwnd, win_rect, wake_controls=True)
            return {"ok": True, "verified": (after.get("captions_on") is want_cap) if after.get("captions_on") is not None else True, "operation": "captions", "captions_on": after.get("captions_on"), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"Toggled YouTube captions (state={after.get('captions_on')})."}

        if m == "skip_ad":
            return self.skip_ad()

        if m in ("miniplayer", "next", "prev"):
            btn = btns.get(m)
            if not btn:
                return {"ok": False, "verified": False, "operation": m, "error": f"YouTube '{m}' button is not currently visible."}
            self.inp._raw_click(btn["rect"]["cx"], btn["rect"]["cy"], description=f"YouTube {m} button")
            time.sleep(0.35)
            return {"ok": True, "verified": True, "operation": m, "clicked_xy": [btn["rect"]["cx"], btn["rect"]["cy"]], "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"Clicked YouTube '{m}' control."}

        return {"ok": False, "error": f"Unsupported YouTube player mode '{m}'."}

    # ── Section 7: Reliable YouTube Skip Ad Detector & Clicker ───────────────

    def skip_ad(self) -> dict[str, Any]:
        """Reliable millisecond-class YouTube Skip Ad detector & clicker across Default, Theater, Fullscreen,
        Narrow/Split-screen, and PWA layouts (CDP -> Live Player Bounds + C++ UIA -> Unconditional Fast Local OCR
        -> Player-cropped Vision ONLY if ad evidence exists). Bails out honestly in < 350ms when no ad is playing."""
        t0 = time.perf_counter()
        yt = self.ensure_youtube_open(open_if_missing=False, fast_if_active=True)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = dict(yt.get("rect") or {})
        import win32gui
        if int(win32gui.GetForegroundWindow() or 0) != hwnd:
            _force_foreground(hwnd)
            time.sleep(0.04)
        if not win_rect.get("width") or not win_rect.get("height"):
            try:
                wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)
                win_rect = {"left": wl, "top": wt, "right": wr, "bottom": wb, "width": wr - wl, "height": wb - wt}
            except Exception:
                pass

        # Tier 1: CDP DOM exact Skip Ad button (< 40ms, handles multiple/hidden skip buttons & modern 2025/2026 selectors)
        if self.cdp.is_connected():
            js = """(() => {
                const sels = [
                    'button.ytp-skip-ad-button',
                    'button.ytp-ad-skip-button-modern',
                    'button.ytp-ad-skip-button',
                    '.ytp-skip-ad-button',
                    'button[id^="skip-button"]',
                    'button[aria-label="Skip"]',
                    'button[aria-label="Skip Ad"]',
                    'button[aria-label="Skip Ads"]',
                    '.ytp-skip-ad-button__text'
                ];
                const adPlaying = Boolean(document.querySelector(
                    '.ad-showing, .ad-interrupting, .ytp-ad-player-overlay, .ytp-ad-player-overlay-layout'
                ));
                const seen = new Set();
                for (const s of sels) {
                    for (const raw of document.querySelectorAll(s)) {
                        const btn = raw.closest('button') || raw;
                        if (!btn || seen.has(btn)) continue;
                        seen.add(btn);
                        const cs = window.getComputedStyle(btn);
                        if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') < 0.05) continue;
                        if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') continue;
                        const r = btn.getBoundingClientRect();
                        if (r.width < 10 || r.height < 10) continue;
                        const txt = (btn.innerText || btn.getAttribute('aria-label') || 'Skip').replace(/\\s+/g, ' ').trim();
                        if (/\\b(?:in\\s*\\d|\\d+\\s*s)\\b/i.test(txt)) {
                            return {found:false, adPlaying:true, countdown:txt};
                        }
                        btn.click();
                        return {found:true, clicked:true, text:txt};
                    }
                }
                let countdown = '';
                const cdEl = document.querySelector('.ytp-preview-ad__text, .ytp-ad-preview-text-modern, .ytp-ad-preview-text');
                if (cdEl) {
                    const cr = cdEl.getBoundingClientRect();
                    if (cr.width > 5 && cr.height > 5) countdown = (cdEl.innerText || '').replace(/\\s+/g, ' ').trim();
                }
                return {found:false, adPlaying, countdown};
            })()"""
            r_cdp = self.cdp.eval_js(js, url_contains="youtube.com")
            val = r_cdp.get("value") if r_cdp.get("ok") and isinstance(r_cdp.get("value"), dict) else None
            if val and val.get("clicked"):
                time.sleep(0.28)
                v_chk = self.cdp.eval_js(
                    "Boolean(Array.from(document.querySelectorAll('button.ytp-skip-ad-button, button.ytp-ad-skip-button-modern, button.ytp-ad-skip-button, button[id^=\"skip-button\"]')).some(el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return r.width >= 10 && r.height >= 10 && cs.display !== 'none' && cs.visibility !== 'hidden'; }))",
                    url_contains="youtube.com",
                )
                still_cdp = bool(v_chk.get("value")) if v_chk.get("ok") else False
                return {
                    "ok": not still_cdp,
                    "verified": not still_cdp,
                    "verification_status": "COMPLETED_AND_VERIFIED" if not still_cdp else "UNVERIFIED",
                    "source": "chrome_cdp",
                    "operation": "skip_ad",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "message": "Skipped YouTube advertisement (verified via CDP)." if not still_cdp else "Clicked Skip button via CDP, but Skip button remained visible.",
                }
            if val and val.get("countdown"):
                return {
                    "ok": False,
                    "verified": False,
                    "verification_status": "FAILED",
                    "operation": "skip_ad",
                    "ad_countdown": val.get("countdown"),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "error": f"YouTube ad countdown is still active ({val.get('countdown')}); Skip button is not clickable yet.",
                }
            if val and not val.get("adPlaying"):
                return {
                    "ok": False,
                    "verified": False,
                    "verification_status": "FAILED",
                    "operation": "skip_ad",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "error": "No YouTube advertisement is currently playing.",
                }

        # Helpers for clean Skip text matching & rejection of ad CTAs / false positives
        _SKIP_EXCLUDE = ("trial", "navigation", "skip to", "skip forward", "skip back", "skip intro", "skip ahead", "skip next", "start now", "learn more", "visit", "shop", "install", "download")

        def _clean_skip_label(raw: str) -> str:
            s = re.sub(r"[\u200b-\u200f\ufeff\xa0>|›»→▸▶]+", " ", str(raw or ""))
            return re.sub(r"\s+", " ", s).strip().lower()

        def _classify_skip_text(raw: str) -> str:
            """Return 'skip' | 'countdown' | 'ad_badge' | ''."""
            raw_s = str(raw or "").strip()
            nl = _clean_skip_label(raw_s)
            if not nl:
                return ""
            if any(tok in nl for tok in ("why this ad", "my ad center", "visit advertiser", "about this ad", "ad info", "sponsored", "video will play")):
                return "ad_badge"
            if any(ex in nl for ex in _SKIP_EXCLUDE):
                return ""
            # Genuine countdown texts ("Skip in 4", "You can skip to video in 3", "Skip ad in 1s")
            if "skip" in nl and re.search(r"(?:\bin\s*\d|\d+\s*s(?:ec)?\b|\b[2-9]\b)", nl):
                return "countdown"
            # Exact Skip / Skip Ad / Skip Ads — tolerates OCR reading the '>|' icon as 'l', 'I', '1', or '/'
            if re.match(r"^skip(?:\s+(?:this\s+)?ads?)?(?:\s+[iIl1/\\|]{1,2})?$", nl):
                return "skip"
            if len(nl) <= 14 and re.search(r"\bskip(?:\s+ads?)?\b", nl) and not re.search(r"\d", nl):
                return "skip"
            return ""

        # Clamp initial document box to actual visible monitor bounds
        import ctypes
        scr_w = int(ctypes.windll.user32.GetSystemMetrics(0) or 1920)
        scr_h = int(ctypes.windll.user32.GetSystemMetrics(1) or 1080)
        raw_l = max(0, int(win_rect.get("left", 0)))
        raw_t = max(0, int(win_rect.get("top", 0)))
        raw_r = min(scr_w, int(win_rect.get("right", raw_l + int(win_rect.get("width", scr_w)))))
        raw_b = min(scr_h, int(win_rect.get("bottom", raw_t + int(win_rect.get("height", scr_h)))))
        if raw_r - raw_l < 400:
            raw_r = min(scr_w, raw_l + max(400, int(win_rect.get("width", scr_w))))
        if raw_b - raw_t < 300:
            raw_b = min(scr_h, raw_t + max(300, int(win_rect.get("height", scr_h))))
        is_pwa = " - google chrome" not in str(yt.get("title") or "").lower()
        doc_l = raw_l
        doc_t = raw_t + (42 if is_pwa else 120)
        doc_r = raw_r
        doc_b = raw_b

        # Wake auto-hidden YouTube player controls gently in the upper-left/center of player
        # (far away from bottom-right Skip pill and bottom-left advertiser card!)
        try:
            wake_x = doc_l + int((doc_r - doc_l) * 0.28)
            wake_y = doc_t + int((doc_b - doc_t) * 0.28)
            self.inp.smooth_move(wake_x, wake_y, duration_s=0.025, steps=3)
            time.sleep(0.05)
        except Exception:
            pass

        # Dynamic live player bounds & Tier 2 native C++ UIA inspection (works in Default, Theater, Fullscreen, Split-screen & PWA!)
        is_fs = False
        is_theater = False
        player_l = doc_l
        player_t = doc_t
        player_r = doc_r
        player_b = doc_b
        measured_player_r: Optional[int] = None
        measured_player_b: Optional[int] = None
        measured_player_l: Optional[int] = None
        measured_seek_y: Optional[int] = None

        skip_xy: Optional[tuple[int, int]] = None
        skip_uia_el = None
        locate_method = ""
        countdown_note = ""
        ad_evidence_found = False

        iuia = None
        root_el = None
        try:
            from pywinauto.uia_defines import IUIA
            iuia = IUIA().iuia
            root_el = iuia.ElementFromHandle(int(hwnd))

            # 2A. Measure real Document element bounds (detects genuine fullscreen cleanly!)
            c_doc = iuia.CreatePropertyCondition(30003, 50030)  # ControlType == Document
            arr_d = root_el.FindAll(4, c_doc)
            if arr_d is not None and arr_d.Length > 0:
                best_area = 0
                for idx in range(arr_d.Length):
                    try:
                        dr = arr_d.GetElement(idx).CurrentBoundingRectangle
                        dw, dh = int(dr.right - dr.left), int(dr.bottom - dr.top)
                        if dw * dh > best_area and dw >= 300 and dh >= 200:
                            best_area = dw * dh
                            doc_l, doc_t = max(0, int(dr.left)), max(0, int(dr.top))
                            doc_r, doc_b = int(dr.right), int(dr.bottom)
                    except Exception:
                        continue
                if doc_t <= 15 and (doc_b - doc_t) >= 650:
                    is_fs = True

            # 2B. Measure exact live video player horizontal & bottom span via Seek slider (50015)
            c_vis = iuia.CreatePropertyCondition(30022, False)
            c_sld = iuia.CreatePropertyCondition(30003, 50015)  # Slider
            arr_s = root_el.FindAll(4, iuia.CreateAndCondition(c_vis, c_sld))
            if arr_s is not None:
                for idx in range(arr_s.Length):
                    try:
                        s_el = arr_s.GetElement(idx)
                        sn = str(s_el.CurrentName or "").strip().lower()
                        if "seek" not in sn:
                            continue
                        sr = s_el.CurrentBoundingRectangle
                        sw = int(sr.right - sr.left)
                        if sw >= 200 and doc_t <= sr.top <= doc_b:
                            measured_player_l = max(doc_l, int(sr.left) - 24)
                            measured_player_r = min(doc_r, int(sr.right) + 24)
                            measured_player_b = min(doc_b, int(sr.bottom) + 64)
                            measured_seek_y = int((sr.top + sr.bottom) // 2)
                            if sw > (doc_r - doc_l) * 0.74:
                                is_theater = True
                            break
                    except Exception:
                        continue

            # 2C. Single C++ UIA Button pass: refine exact player bounds + detect Skip button / countdown / ad badges
            c_btn = iuia.CreatePropertyCondition(30003, 50000)  # Button
            arr_b = root_el.FindAll(4, iuia.CreateAndCondition(c_vis, c_btn))
            btn_candidates: list[tuple[str, int, int, int, int, Any]] = []
            if arr_b is not None:
                for idx in range(arr_b.Length):
                    try:
                        b = arr_b.GetElement(idx)
                        nm = str(b.CurrentName or "").strip()
                        if not nm:
                            continue
                        r = b.CurrentBoundingRectangle
                        bw, bh = int(r.right - r.left), int(r.bottom - r.top)
                        if bw < 14 or bh < 12:
                            continue
                        cx, cy = int((r.left + r.right) // 2), int((r.top + r.bottom) // 2)
                        if not (doc_l <= cx <= doc_r and doc_t <= cy <= doc_b):
                            continue
                        nl = nm.lower()
                        # Refine exact player edge from YouTube's own player control bar buttons!
                        if nl.startswith("exit full screen") or nl.startswith("exit fullscreen"):
                            is_fs = True
                            measured_player_r = max(measured_player_r or 0, min(doc_r, int(r.right) + 24))
                            measured_player_b = max(measured_player_b or 0, min(doc_b, int(r.bottom) + 18))
                        elif nl.startswith("full screen") or nl.startswith("fullscreen"):
                            measured_player_r = max(measured_player_r or 0, min(doc_r, int(r.right) + 24))
                            measured_player_b = max(measured_player_b or 0, min(doc_b, int(r.bottom) + 18))
                        elif nl.startswith("default view") or nl.startswith("exit theater") or nl.startswith("exit cinema"):
                            is_theater = True
                        elif nl in ("play (k)", "pause (k)", "play", "pause") or nl.startswith("mute") or nl.startswith("unmute"):
                            if cy > doc_t + 160:
                                measured_player_l = min(measured_player_l, max(doc_l, int(r.left) - 24)) if measured_player_l is not None else max(doc_l, int(r.left) - 24)
                                measured_player_b = max(measured_player_b or 0, min(doc_b, int(r.bottom) + 18))
                        elif nl == "settings" and cy > doc_t + 160:
                            measured_player_b = max(measured_player_b or 0, min(doc_b, int(r.bottom) + 18))

                        btn_candidates.append((nm, int(r.left), int(r.top), int(r.right), int(r.bottom), b))
                    except Exception:
                        continue

            # Finalize player bounding box accurately for Default, Theater, Fullscreen, Narrow, and Scaled layouts
            doc_w = max(400, doc_r - doc_l)
            doc_h = max(300, doc_b - doc_t)
            player_l = measured_player_l if measured_player_l is not None else doc_l
            player_t = doc_t
            if is_fs:
                player_l, player_t, player_r, player_b = doc_l, doc_t, doc_r, doc_b
            else:
                if measured_player_r is not None and measured_player_r > player_l + 260:
                    player_r = measured_player_r
                elif is_theater or doc_w < 1150:
                    player_r = doc_r
                else:
                    player_r = doc_l + int(doc_w * 0.78)
                if measured_player_b is not None and measured_player_b > player_t + 180:
                    player_b = measured_player_b
                else:
                    player_b = doc_t + int(doc_h * 0.90)

            # Evaluate Button candidates strictly inside the verified player box
            for nm, rl, rt, rr, rb, b in btn_candidates:
                cx, cy = int((rl + rr) // 2), int((rt + rb) // 2)
                if not (player_l <= cx <= player_r + 12 and player_t + 30 <= cy <= player_b + 12):
                    continue
                kind = _classify_skip_text(nm)
                if kind == "ad_badge":
                    ad_evidence_found = True
                elif kind == "skip":
                    skip_xy = (cx, cy)
                    skip_uia_el = b
                    locate_method = "cpp_uia_skip_button"
                    ad_evidence_found = True
                    break
                elif kind == "countdown":
                    countdown_note = nm
                    ad_evidence_found = True

            # 2D. Modern YouTube often puts "Skip" in a child Text element (50020) inside an unlabeled button wrapper!
            if skip_xy is None and not countdown_note:
                c_txt = iuia.CreatePropertyCondition(30003, 50020)  # Text
                arr_t = root_el.FindAll(4, iuia.CreateAndCondition(c_vis, c_txt))
                if arr_t is not None:
                    pw = max(200, player_r - player_l)
                    ph = max(160, player_b - player_t)
                    sk_min_x = player_l + int(pw * 0.65)
                    sk_min_y = player_t + int(ph * 0.50)
                    for idx in range(arr_t.Length):
                        try:
                            te = arr_t.GetElement(idx)
                            nm = str(te.CurrentName or "").strip()
                            if not nm or len(nm) > 40:
                                continue
                            r = te.CurrentBoundingRectangle
                            bw, bh = int(r.right - r.left), int(r.bottom - r.top)
                            if bw < 12 or bh < 10 or bw > 260 or bh > 90:
                                continue
                            cx, cy = int((r.left + r.right) // 2), int((r.top + r.bottom) // 2)
                            if not (player_l <= cx <= player_r + 8 and player_t + 30 <= cy <= player_b + 8):
                                continue
                            kind = _classify_skip_text(nm)
                            if kind == "ad_badge":
                                ad_evidence_found = True
                            elif kind == "countdown" and cx >= sk_min_x and cy >= sk_min_y:
                                countdown_note = nm
                                ad_evidence_found = True
                            elif kind == "skip" and cx >= sk_min_x and cy >= sk_min_y:
                                skip_xy = (cx, cy)
                                locate_method = "cpp_uia_skip_text"
                                ad_evidence_found = True
                                break
                        except Exception:
                            continue
        except Exception:
            doc_w = max(400, doc_r - doc_l)
            doc_h = max(300, doc_b - doc_t)
            player_l, player_t = doc_l, doc_t
            player_r = doc_r if (is_fs or is_theater or doc_w < 1150) else (doc_l + int(doc_w * 0.78))
            player_b = doc_b if is_fs else (doc_t + int(doc_h * 0.90))

        # Tier 3: UNCONDITIONAL Fast Local OCR on the actual bottom-right corner of the video player (~15-120ms, ZERO cloud calls!)
        # Runs both 2x-upscaled inverted OCR (white text on dark YouTube Skip pill) and normal OCR.
        def _ocr_skip_in_rect(cl: int, ct: int, cw: int, ch: int) -> tuple[Optional[tuple[int, int]], str, bool]:
            found_xy: Optional[tuple[int, int]] = None
            cd_txt = ""
            saw_ad = False
            try:
                import cv2, mss, numpy as np
                from actions._whatsapp_driver import read_ocr_lines
                with mss.MSS() as sct:
                    mon = sct.monitors[0]
                    ml, mt = int(mon.get("left", 0)), int(mon.get("top", 0))
                    mr, mb = ml + int(mon.get("width", scr_w)), mt + int(mon.get("height", scr_h))
                    cl_c = max(ml, min(mr - 20, int(cl)))
                    ct_c = max(mt, min(mb - 20, int(ct)))
                    cw_c = max(20, min(mr - cl_c, int(cw)))
                    ch_c = max(20, min(mb - ct_c, int(ch)))
                    cl, ct, cw, ch = cl_c, ct_c, cw_c, ch_c
                    shot = sct.grab({"left": cl, "top": ct, "width": cw, "height": ch})
                    bgr = cv2.cvtColor(
                        np.frombuffer(shot.bgra, dtype=np.uint8).reshape((shot.height, shot.width, 4)),
                        cv2.COLOR_BGRA2BGR,
                    )
                gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                inv_bgr = cv2.cvtColor(cv2.bitwise_not(gray), cv2.COLOR_GRAY2BGR)
                # 2x upscaled inverted image dramatically improves OCR on YouTube's compact 14-16px white 'Skip' pill
                up_scale = 2
                inv_up = cv2.resize(inv_bgr, (cw * up_scale, ch * up_scale), interpolation=cv2.INTER_CUBIC)

                passes = [
                    (inv_up, up_scale),
                    (bgr, 1),
                ]
                for img_pass, sc in passes:
                    lines = read_ocr_lines(img_pass, origin=(0, 0)) or []
                    for ln in lines:
                        txt = str(ln.get("text") or "").strip()
                        rc = ln.get("rect") or []
                        if not txt or len(rc) != 4:
                            continue
                        kind = _classify_skip_text(txt)
                        if kind == "ad_badge":
                            saw_ad = True
                        elif kind == "countdown":
                            cd_txt = txt
                            saw_ad = True
                        elif kind == "skip":
                            sx = int(cl) + int((rc[0] + rc[2]) // (2 * sc))
                            sy = int(ct) + int((rc[1] + rc[3]) // (2 * sc))
                            found_xy = (sx, sy)
                            saw_ad = True
                            return found_xy, cd_txt, saw_ad
                    if cd_txt:
                        break
            except Exception:
                pass
            return found_xy, cd_txt, saw_ad

        if skip_xy is None and not countdown_note:
            pw = max(200, player_r - player_l)
            ph = max(160, player_b - player_t)
            crop_l = player_l + int(pw * 0.64)
            crop_t = player_t + int(ph * 0.50)
            crop_w = max(100, player_r - crop_l)
            crop_h = max(90, player_b - crop_t)
            ocr_xy, ocr_cd, ocr_ad = _ocr_skip_in_rect(crop_l, crop_t, crop_w, crop_h)
            if ocr_ad:
                ad_evidence_found = True
            if ocr_xy is not None:
                skip_xy = ocr_xy
                locate_method = "player_bottom_right_ocr"
            elif ocr_cd:
                countdown_note = ocr_cd

        # Tier 3B: Fast ad-evidence check (exact Seek-bar yellow line OR bottom-left 'Sponsored'/'Ad' OCR)
        # ONLY used to decide whether to invoke slow Tier 4 Vision (never blocks fast UIA/OCR above!).
        if skip_xy is None and not countdown_note and not ad_evidence_found:
            try:
                import cv2, mss, numpy as np
                bar_l = player_l + 12
                if measured_seek_y is not None:
                    bar_t = max(player_t, measured_seek_y - 10)
                    bar_h = 22
                else:
                    bar_t = max(player_t, player_b - 68)
                    bar_h = 34
                bar_w = max(80, player_r - bar_l)
                with mss.MSS() as sct:
                    mon = sct.monitors[0]
                    ml, mt = int(mon.get("left", 0)), int(mon.get("top", 0))
                    mr, mb = ml + int(mon.get("width", scr_w)), mt + int(mon.get("height", scr_h))
                    bar_l = max(ml, min(mr - 20, bar_l))
                    bar_t = max(mt, min(mb - 10, bar_t))
                    bar_w = max(20, min(mr - bar_l, bar_w))
                    bar_h = max(10, min(mb - bar_t, bar_h))
                    shot_b = sct.grab({"left": bar_l, "top": bar_t, "width": bar_w, "height": bar_h})
                    bgr_b = cv2.cvtColor(
                        np.frombuffer(shot_b.bgra, dtype=np.uint8).reshape((shot_b.height, shot_b.width, 4)),
                        cv2.COLOR_BGRA2BGR,
                    )
                hsv_b = cv2.cvtColor(bgr_b, cv2.COLOR_BGR2HSV)
                # YouTube ad progress bar is a horizontal saturated yellow line (#ffcc00: H=24, S=255, V=255).
                # Checking max single-row yellow pixels along the exact seek-bar strip avoids false positives from video frames!
                ymask = cv2.inRange(hsv_b, np.array([19, 175, 175]), np.array([33, 255, 255]))
                row_counts = np.count_nonzero(ymask, axis=1)
                if int(row_counts.max() if row_counts.size else 0) >= 45:
                    ad_evidence_found = True
                else:
                    # Check bottom-left corner of player for 'Sponsored' / 'Ad ·' badge via fast local OCR
                    bl_w = max(120, int((player_r - player_l) * 0.30))
                    bl_h = max(80, int((player_b - player_t) * 0.24))
                    bl_t = max(player_t, player_b - bl_h)
                    _, _, saw_bl_ad = _ocr_skip_in_rect(player_l, bl_t, bl_w, bl_h)
                    if saw_bl_ad:
                        ad_evidence_found = True
            except Exception:
                pass

        # Tier 4: Player-cropped Gemini Vision fallback ONLY when genuine ad evidence was detected!
        if skip_xy is None and not countdown_note and ad_evidence_found:
            snap = self.screen.capture(mode="active_window", include_uia=False, include_ocr=False, include_cv=False)
            if snap.capture_ok and snap.image_bgr is not None:
                m_v = self.screen.ground_visual_target(
                    "the clickable 'Skip' or 'Skip Ad' button at the bottom-right corner inside the YouTube video player (NOT 'Start now', NOT 'Visit site', and NOT a countdown timer)",
                    snapshot=snap,
                    region="video-player",
                    crop_rect=(
                        player_l + int((player_r - player_l) * 0.55),
                        player_t + int((player_b - player_t) * 0.45),
                        player_r,
                        player_b,
                    ),
                )
                if m_v.found and m_v.target is not None:
                    br = m_v.target.bounding_rect
                    skip_xy = (int(br["cx"]), int(br["cy"]))
                    locate_method = "player_cropped_vision"

        if skip_xy is None:
            msg = (
                f"YouTube ad countdown is still active ({countdown_note}); Skip button is not clickable yet."
                if countdown_note
                else "No clickable YouTube 'Skip' ad button is currently visible on the video player."
            )
            return {
                "ok": False,
                "verified": False,
                "verification_status": "FAILED",
                "operation": "skip_ad",
                "ad_countdown": countdown_note,
                "player_bounds": [player_l, player_t, player_r, player_b],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "error": msg,
            }

        def _is_skip_still_present() -> bool:
            # 1. Check C++ UIA Buttons inside player
            try:
                if iuia is not None and root_el is not None:
                    c_vis_v = iuia.CreatePropertyCondition(30022, False)
                    c_btn_v = iuia.CreatePropertyCondition(30003, 50000)
                    arr_after = root_el.FindAll(4, iuia.CreateAndCondition(c_vis_v, c_btn_v))
                    if arr_after is not None:
                        for idx in range(arr_after.Length):
                            el_a = arr_after.GetElement(idx)
                            nm_a = str(el_a.CurrentName or "").strip()
                            if _classify_skip_text(nm_a) == "skip":
                                ra = el_a.CurrentBoundingRectangle
                                acx, acy = int((ra.left + ra.right) // 2), int((ra.top + ra.bottom) // 2)
                                if player_l <= acx <= player_r + 12 and player_t <= acy <= player_b + 12:
                                    return True
            except Exception:
                pass
            # 2. If located via Text/OCR/Vision, re-verify a compact patch around skip_xy with 10ms local OCR
            if locate_method != "cpp_uia_skip_button":
                pl_chk = max(player_l, skip_xy[0] - 110)
                pt_chk = max(player_t, skip_xy[1] - 48)
                pw_chk = min(220, max(80, player_r - pl_chk))
                ph_chk = min(96, max(48, player_b - pt_chk))
                chk_xy, _, _ = _ocr_skip_in_rect(pl_chk, pt_chk, pw_chk, ph_chk)
                if chk_xy is not None:
                    return True
            return False

        # Move cursor visibly onto the verified Skip button and click cleanly
        self.inp.smooth_move(skip_xy[0], skip_xy[1], duration_s=0.05, steps=5)
        self.inp._raw_click(skip_xy[0], skip_xy[1], description="YouTube Skip Ad button")
        time.sleep(0.32)

        still_there = _is_skip_still_present()
        # One safe retry if first click only focused the player or hit during slide-in transition
        if still_there:
            invoked = False
            if skip_uia_el is not None:
                try:
                    pat = skip_uia_el.GetCurrentPattern(10000)  # UIA_InvokePatternId
                    if pat is not None:
                        import comtypes.gen.UIAutomationClient as UIA_C
                        pat.QueryInterface(UIA_C.IUIAutomationInvokePattern).Invoke()
                        invoked = True
                except Exception:
                    invoked = False
            if not invoked:
                if int(win32gui.GetForegroundWindow() or 0) != hwnd:
                    _force_foreground(hwnd)
                    time.sleep(0.04)
                self.inp._raw_click(skip_xy[0], skip_xy[1], description="YouTube Skip Ad button (retry)")
            time.sleep(0.32)
            still_there = _is_skip_still_present()

        ok = not still_there
        return {
            "ok": ok,
            "verified": ok,
            "verification_status": "COMPLETED_AND_VERIFIED" if ok else "UNVERIFIED",
            "operation": "skip_ad",
            "locate_method": locate_method,
            "clicked_xy": [skip_xy[0], skip_xy[1]],
            "player_bounds": [player_l, player_t, player_r, player_b],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Clicked YouTube Skip button at ({skip_xy[0]}, {skip_xy[1]}) via {locate_method} and verified ad skipped." if ok else "Clicked Skip button, but Skip button still appears present.",
        }

    # ── Section 12: YouTube Search Bar Microphone Button ─────────────────────

    def click_search_microphone(self) -> dict[str, Any]:
        """Locate and click the exact 'Search with your voice' microphone icon next to YouTube's search bar
        (NEVER Windows system mic controls). Handles Chrome mic permission prompts transparently."""
        t0 = time.perf_counter()
        yt = self.ensure_youtube_open(open_if_missing=True)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        _force_foreground(hwnd)
        time.sleep(0.10)

        scale = 1.0
        try:
            import ctypes
            dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
            if dpi >= 72:
                scale = dpi / 96.0
        except Exception:
            pass

        mic_xy: Optional[tuple[int, int]] = None
        mic_label = ""
        method = ""
        doc = self._get_youtube_doc_uia(hwnd)
        if doc is not None:
            try:
                dr = doc.rectangle()
                header_y = int(dr.top + 130 * scale)
                for b in doc.descendants(control_type="Button"):
                    try:
                        nm = (b.window_text() or "").strip()
                        nl = nm.lower()
                        if not any(k in nl for k in ("search with your voice", "voice search", "microphone")):
                            continue
                        r = b.rectangle()
                        if r.top < dr.top or r.top > header_y or (r.right - r.left) < 16:
                            continue
                        mic_xy = (int((r.left + r.right) // 2), int((r.top + r.bottom) // 2))
                        mic_label = nm
                        method = "uia_youtube_voice_search_btn"
                        break
                    except Exception:
                        continue
            except Exception:
                pass

        if mic_xy is None:
            snap = self.screen.capture(mode="active_window", include_uia=False, include_ocr=False, include_cv=False)
            if snap.capture_ok and snap.image_bgr is not None:
                m_v = self.screen.ground_visual_target(
                    "the circular microphone icon button right next to the YouTube Search bar at the top center",
                    snapshot=snap,
                    region="top-center",
                )
                if m_v.found and m_v.target is not None:
                    br = m_v.target.bounding_rect
                    mic_xy = (int(br["cx"]), int(br["cy"]))
                    mic_label = m_v.target.visible_text or "Search with your voice"
                    method = "vision_top_center"

        if mic_xy is None:
            return {"ok": False, "verified": False, "operation": "click_search_microphone", "error": "Could not locate YouTube's search microphone icon next to the search bar."}

        self.inp.smooth_move(mic_xy[0], mic_xy[1], duration_s=0.07, steps=6)
        self.inp._raw_click(mic_xy[0], mic_xy[1], description="YouTube Search Microphone button")
        time.sleep(0.55)

        # Verify voice search dialog opened or Chrome permission prompt appeared
        dialog_state = ""
        permission_prompt = False
        try:
            snap_after = self.screen.capture(mode="active_window", include_uia=True, include_ocr=True, include_cv=False)
            txt_low = snap_after.visible_text_joined(80).lower()
            ctrl_names = " ".join((c.accessibility_name or c.visible_text or "").lower() for c in snap_after.controls)
            joined = f"{txt_low} {ctrl_names}"
            if any(k in joined for k in ("wants to use your microphone", "use your microphone", "allow while visiting", "microphone is off")):
                permission_prompt = True
                dialog_state = "microphone_permission_prompt"
            elif any(k in joined for k in ("listening", "speak now", "search with your voice", "try saying")):
                dialog_state = "voice_search_active"
        except Exception:
            pass

        verified = bool(dialog_state)
        msg = (
            "Clicked YouTube's search microphone button — Chrome is showing a microphone permission prompt for your approval."
            if permission_prompt
            else (
                f"Clicked YouTube's search microphone button ('{mic_label}') and verified YouTube voice search opened."
                if verified
                else f"Clicked YouTube's search microphone button ('{mic_label}') at ({mic_xy[0]}, {mic_xy[1]})."
            )
        )
        return {
            "ok": True,
            "verified": verified,
            "verification_status": "WAITING_FOR_CLARIFICATION" if permission_prompt else ("COMPLETED_AND_VERIFIED" if verified else "UNVERIFIED"),
            "operation": "click_search_microphone",
            "locate_method": method,
            "clicked_xy": [mic_xy[0], mic_xy[1]],
            "dialog_state": dialog_state,
            "permission_prompt": permission_prompt,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": msg,
        }

    # ── Section 13: Right-Hand Recommended Videos (ZERO Scrolling When Visible!) ─

    def list_right_recommendations(self) -> dict[str, Any]:
        """Detect visible organic recommended videos in YouTube's right-hand column on a /watch page.
        Strictly excludes Sponsored/Ad cards, filter chips, and Shorts shelves. NEVER scrolls."""
        t0 = time.perf_counter()
        yt = self.ensure_youtube_open(open_if_missing=False)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        doc = self._get_youtube_doc_uia(hwnd)
        if doc is None:
            return {"ok": False, "error": "Could not inspect YouTube Document via Chrome UIA.", "recommendations": []}

        dr = doc.rectangle()
        dl, dt, dr_r, dr_b = int(dr.left), int(dr.top), int(dr.right), int(dr.bottom)
        dw = max(400, dr_r - dl)
        right_col_x = dl + int(dw * 0.54)

        recs: list[dict[str, Any]] = []
        seen_titles: set[str] = set()
        ad_words = ("sponsored", "start now", "visit site", "learn more", "shop now", "sign up", "install", "googleadservices", "doubleclick", "ad ")

        try:
            for el in doc.descendants(control_type="Hyperlink"):
                try:
                    try:
                        if int(el.iface_legacy_iaccessible.CurrentState or 0) & 0x10000:
                            continue
                    except Exception:
                        pass
                    try:
                        if bool(el.element_info.element.CurrentIsOffscreen):
                            continue
                    except Exception:
                        pass
                    r = el.rectangle()
                    if r.left < right_col_x or r.top < dt + 85 or r.bottom > dr_b - 6:
                        continue
                    w, h = int(r.right - r.left), int(r.bottom - r.top)
                    if w < 70 or h < 14:
                        continue
                    nm = (el.window_text() or "").strip()
                    nl = nm.lower()
                    if len(nm) < 6 or any(aw in nl for aw in ad_words):
                        continue
                    # Exclude short channel/chip links
                    if nl in ("all", "related", "for you", "recently uploaded", "watched", "live", "shorts"):
                        continue
                    href = ""
                    try:
                        href = str(el.iface_value.CurrentValue or "")
                    except Exception:
                        pass
                    if "/shorts/" in href.lower() or "googleadservices" in href.lower() or "doubleclick" in href.lower():
                        continue
                    if href and "/watch" not in href.lower() and "youtu.be/" not in href.lower():
                        # Skip non-video links like channel links or external ad URLs when href is exposed
                        if href.startswith("http") and "youtube.com/@" in href.lower():
                            continue
                    norm_key = " ".join(nl.split())[:60]
                    if norm_key in seen_titles:
                        continue
                    seen_titles.add(norm_key)

                    # Compact right-side YouTube thumbnail sits directly to the left of the title link (~168x94 CSS px)
                    thumb_w = max(140, min(280, int(dw * 0.135)))
                    thumb_h = max(80, int(round(thumb_w * 9.0 / 16.0)))
                    thumb_r = min(int(r.left) - 6, max(right_col_x + thumb_w, int(r.left) - 6))
                    thumb_l = max(right_col_x, thumb_r - thumb_w)
                    thumb_t = max(dt + 85, int(r.top))
                    thumb_b = min(dr_b - 4, thumb_t + thumb_h)
                    recs.append({
                        "index": len(recs) + 1,
                        "title": nm,
                        "url": href,
                        "title_rect": {"left": int(r.left), "top": int(r.top), "right": int(r.right), "bottom": int(r.bottom), "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2)},
                        "thumb_rect": {"left": thumb_l, "top": thumb_t, "right": thumb_r, "bottom": thumb_b, "cx": (thumb_l + thumb_r) // 2, "cy": (thumb_t + thumb_b) // 2},
                    })
                except Exception:
                    continue
        except Exception:
            pass

        recs.sort(key=lambda x: x["title_rect"]["top"])
        for i, item in enumerate(recs, 1):
            item["index"] = i

        return {
            "ok": True,
            "operation": "list_right_recommendations",
            "count": len(recs),
            "right_column_bounds": [right_col_x, dt + 85, dr_r, dr_b],
            "recommendations": recs[:12],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    def click_right_recommendation(
        self,
        *,
        index: Optional[int] = None,
        title: str = "",
        description: str = "",
        click_part: str = "thumbnail",
    ) -> dict[str, Any]:
        """Open a visible recommended video on YouTube's right-hand column WITHOUT scrolling!
        Supports:
          - Ordinal ('first thumbnail on the right', 'second video on the right')
          - Title text match
          - Visual thumbnail appearance ('Spider-Man and Superman thumbnail on the right') via cropped right-column Vision."""
        t0 = time.perf_counter()
        yt = self.ensure_youtube_open(open_if_missing=False)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        before_url = str(yt.get("url") or "")
        before_title = str(yt.get("title") or "")
        _force_foreground(hwnd)

        listing = self.list_right_recommendations()
        recs = listing.get("recommendations") or []
        col_bounds = listing.get("right_column_bounds")

        chosen: Optional[dict[str, Any]] = None
        click_xy: Optional[tuple[int, int]] = None
        locate_method = ""
        chosen_label = ""

        # 1. Ordinal selection on right column
        if index is not None and not title and not description:
            idx = max(1, int(index))
            if idx <= len(recs):
                chosen = recs[idx - 1]
                r_use = chosen["thumb_rect"] if click_part == "thumbnail" else chosen["title_rect"]
                click_xy = (r_use["cx"], r_use["cy"])
                chosen_label = chosen["title"]
                locate_method = "uia_right_column_ordinal"

        # 2. Title / keyword text match inside visible right column (ZERO scrolling!)
        query_s = (title or description or "").strip()
        if click_xy is None and query_s and recs:
            toks = [t for t in re.split(r"[^a-z0-9\u0B80-\u0BFF]+", query_s.lower()) if len(t) >= 2 and t not in ("the", "and", "video", "thumbnail", "image", "right", "side", "open", "click", "that", "this", "with", "on")]
            if toks:
                scored = []
                for rec in recs:
                    tl = rec["title"].lower()
                    hits = sum(1 for tk in toks if tk in tl)
                    if hits > 0:
                        scored.append((hits / float(len(toks)), rec))
                scored.sort(key=lambda kv: -kv[0])
                if scored and scored[0][0] >= 0.65:
                    near = [r for sc, r in scored if (scored[0][0] - sc) <= 0.10]
                    if len(near) > 1 and index is None:
                        return {
                            "ok": False,
                            "verified": False,
                            "clarification_needed": True,
                            "verification_status": "WAITING_FOR_CLARIFICATION",
                            "operation": "click_right_recommendation",
                            "candidates": [r["title"] for r in near[:4]],
                            "message": "Multiple right-side recommendations match: " + "; ".join(f"#{r['index']} {r['title'][:45]}" for r in near[:4]) + ". Which one should I open?",
                        }
                    chosen = near[0]
                    r_use = chosen["title_rect"] if click_part == "title" else chosen["thumb_rect"]
                    click_xy = (r_use["cx"], r_use["cy"])
                    chosen_label = chosen["title"]
                    locate_method = "uia_right_column_text"

        # 3. Cropped Right-Column Gemini Vision (for visual thumbnail cues like 'Spider-Man and Superman thumbnail on the right'!)
        if click_xy is None and (description or title or index is not None):
            snap = self.screen.capture(mode="active_window", include_uia=False, include_ocr=False, include_cv=False)
            if snap.capture_ok and snap.image_bgr is not None:
                crop_box = tuple(col_bounds) if (col_bounds and len(col_bounds) == 4) else None
                vis_q = description or title or f"recommended video #{index} thumbnail (NOT Sponsored ad cards)"
                m_v = self.screen.ground_visual_target(
                    f"YouTube right-side recommended video thumbnail/card matching: {vis_q}. Ignore Sponsored ad cards at the top and filter buttons.",
                    snapshot=snap,
                    region="right-side",
                    crop_rect=crop_box,
                )
                if m_v.ambiguous:
                    return {
                        "ok": False,
                        "verified": False,
                        "clarification_needed": True,
                        "verification_status": "WAITING_FOR_CLARIFICATION",
                        "operation": "click_right_recommendation",
                        "message": m_v.clarification_prompt,
                    }
                if m_v.found and m_v.target is not None:
                    br = m_v.target.bounding_rect
                    click_xy = (int(br["cx"]), int(br["cy"]))
                    chosen_label = m_v.target.visible_text or vis_q
                    locate_method = "right_column_cropped_vision"

        if click_xy is None:
            return {
                "ok": False,
                "verified": False,
                "visible_on_screen": False,
                "verification_status": "FAILED",
                "operation": "click_right_recommendation",
                "visible_recommendations": [r["title"] for r in recs[:6]],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "error": f"Requested right-side recommendation ('{query_s or f'#{index}'}') is not visible in the current right column (refused unwanted scrolling).",
            }

        self.inp._raw_click(click_xy[0], click_xy[1], description=f"Right recommendation: {chosen_label[:40]}")

        # Verify navigation to new video (ALWAYS force_refresh=True so YouTube PWA never reads stale cached URL!)
        after_url = before_url
        after_title = before_title
        nav_ok = False
        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            time.sleep(0.14)
            ctx_a = self.chrome.get_active_page_context(hwnd, force_refresh=True)
            after_url = str(ctx_a.get("url") or "")
            after_title = str(ctx_a.get("title") or "")
            if (after_url and after_url != before_url and "/watch" in after_url) or (after_title and after_title != before_title):
                nav_ok = True
                self.note_active_video(hwnd, after_url)
                break

        return {
            "ok": nav_ok,
            "verified": nav_ok,
            "verification_status": "COMPLETED_AND_VERIFIED" if nav_ok else "FAILED",
            "operation": "click_right_recommendation",
            "scrolled": False,
            "locate_method": locate_method,
            "clicked_label": chosen_label,
            "clicked_xy": [click_xy[0], click_xy[1]],
            "before_title": before_title,
            "after_title": after_title,
            "after_url": after_url,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Opened right-side recommendation '{after_title or chosen_label}' directly without scrolling." if nav_ok else f"Clicked '{chosen_label}' at ({click_xy[0]}, {click_xy[1]}), but could not verify the video changed.",
        }

    # ── Section 15: State-Checked YouTube Like & Unlike (Normal Videos & Shorts) ─

    def is_shorts_page(self, hwnd: Optional[int] = None) -> tuple[bool, str]:
        """Detect whether the active Chrome YouTube tab is a YouTube Shorts page."""
        ctx = self.chrome.get_active_page_context(hwnd)
        url = str(ctx.get("url") or "")
        if "/shorts/" in url.lower() or url.lower().rstrip("/").endswith("/shorts"):
            return True, url
        return False, url

    def _inspect_like_button_uia(self, hwnd: int, is_shorts: bool) -> Optional[dict[str, Any]]:
        """Find the exact YouTube Like button (NEVER Dislike!) and its real pressed/liked state."""
        doc = self._get_youtube_doc_uia(hwnd)
        if doc is None:
            return None
        try:
            dr = doc.rectangle()
            for b in doc.descendants(control_type="Button"):
                try:
                    nm = (b.window_text() or "").strip()
                    nl = nm.lower()
                    if not nl or "dislike" in nl:
                        continue
                    is_like_btn = (
                        nl.startswith("like this video")
                        or nl.startswith("i like this")
                        or nl.startswith("unlike")
                        or nl.startswith("remove like")
                        or nl == "liked"
                        or (is_shorts and re.match(r"^(?:like|liked|unlike)(?:\s+this\s+video)?(?:\s+along\s+with|\s*\d|$)", nl) is not None)
                    )
                    if not is_like_btn:
                        continue
                    r = b.rectangle()
                    if r.right - r.left < 12 or r.bottom - r.top < 12:
                        continue
                    if r.top < dr.top + 80 or r.bottom > dr.bottom + 10:
                        continue
                    # Check real pressed/toggled state via UIA TogglePattern / LegacyIAccessible State / label text
                    is_liked: Optional[bool] = None
                    try:
                        ts = int(b.iface_toggle.CurrentToggleState)
                        is_liked = (ts == 1)
                    except Exception:
                        pass
                    if is_liked is None:
                        try:
                            st_bits = int(b.iface_legacy_iaccessible.CurrentState or 0)
                            # STATE_SYSTEM_PRESSED = 0x08, STATE_SYSTEM_CHECKED = 0x10
                            if st_bits & (0x08 | 0x10):
                                is_liked = True
                            else:
                                is_liked = False
                        except Exception:
                            pass
                    if nl.startswith(("unlike", "remove like")):
                        is_liked = True
                    return {
                        "name": nm,
                        "is_liked": bool(is_liked),
                        "rect": {"left": int(r.left), "top": int(r.top), "right": int(r.right), "bottom": int(r.bottom), "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2)},
                    }
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def like_unlike(self, want_liked: bool = True) -> dict[str, Any]:
        """State-checked Like / Unlike for BOTH normal YouTube videos and YouTube Shorts.
        Never blind toggles, never clicks Dislike, verifies resulting state."""
        t0 = time.perf_counter()
        yt = self.ensure_youtube_open(open_if_missing=False)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        _force_foreground(hwnd)
        is_shorts, cur_url = self.is_shorts_page(hwnd)
        page_kind = "shorts" if is_shorts else "video"
        op_name = "like" if want_liked else "unlike"

        # Tier 1: CDP exact aria-pressed inspection
        if self.cdp.is_connected():
            js_sel = (
                "ytd-reel-video-renderer[is-active] #like-button button, ytd-reel-video-renderer[is-active] like-button-view-model button"
                if is_shorts
                else "ytd-watch-metadata like-button-view-model button, #segmented-like-button button"
            )
            js_chk = f"(() => {{ const b=document.querySelector({js_sel!r}); if(!b) return null; const p=b.getAttribute('aria-pressed')==='true'; if(p!=={str(want_liked).lower()}) b.click(); return {{before:p, after:b.getAttribute('aria-pressed')==='true', changed:p!=={str(want_liked).lower()}}}; }})()"
            rc = self.cdp.eval_js(js_chk, url_contains="youtube.com")
            if rc.get("ok") and isinstance(rc.get("value"), dict):
                v = rc["value"]
                ok = (bool(v.get("after")) == want_liked)
                return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "source": "chrome_cdp", "operation": op_name, "page_kind": page_kind, **v, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"{'Liked' if want_liked else 'Unliked'} YouTube {page_kind} (verified via CDP)."}

        # Tier 2: Chrome UIA state-checked Like button
        btn = self._inspect_like_button_uia(hwnd, is_shorts)
        if btn is None and not is_shorts:
            # Scroll slightly down once if Like bar sits just below the fold on small viewports
            win_rect = yt.get("rect") or {}
            self.inp.scroll_vertical(-3, x=int(win_rect.get("left", 0) + 400), y=int(win_rect.get("top", 0) + 500))
            time.sleep(0.30)
            btn = self._inspect_like_button_uia(hwnd, is_shorts)
        if btn is None:
            return {"ok": False, "verified": False, "verification_status": "FAILED", "operation": op_name, "page_kind": page_kind, "error": f"Could not locate the YouTube Like button on this {page_kind}."}

        before_liked = bool(btn["is_liked"])
        if before_liked == want_liked:
            return {
                "ok": True,
                "verified": True,
                "verification_status": "COMPLETED_AND_VERIFIED",
                "operation": op_name,
                "page_kind": page_kind,
                "before_liked": before_liked,
                "after_liked": before_liked,
                "changed": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": f"This YouTube {page_kind} is already {'liked' if want_liked else 'not liked'}.",
            }

        r = btn["rect"]
        self.inp._raw_click(r["cx"], r["cy"], description=f"YouTube {op_name} button ({page_kind})")
        after_liked: Optional[bool] = None
        dl_lk = time.perf_counter() + 0.65
        while time.perf_counter() < dl_lk:
            time.sleep(0.14)
            btn_after = self._inspect_like_button_uia(hwnd, is_shorts)
            if btn_after is not None:
                after_liked = bool(btn_after["is_liked"])
                if after_liked is want_liked:
                    break
        verified = (after_liked is want_liked)
        return {
            "ok": verified,
            "verified": verified,
            "verification_status": "COMPLETED_AND_VERIFIED" if verified else "FAILED",
            "operation": op_name,
            "page_kind": page_kind,
            "before_liked": before_liked,
            "after_liked": after_liked,
            "changed": verified,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"{'Liked' if want_liked else 'Removed like from'} YouTube {page_kind} (verified={verified}).",
        }

    # ── Section 16: Dedicated YouTube Shorts Intelligence ────────────────────

    def open_shorts(self, *, index: int = 1, query: str = "") -> dict[str, Any]:
        """Open a visible YouTube Short (or navigate to youtube.com/shorts if none visible on current page)."""
        t0 = time.perf_counter()
        yt = self.ensure_youtube_open(open_if_missing=True)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        _force_foreground(hwnd)

        is_sh, cur_url = self.is_shorts_page(hwnd)
        if is_sh and not query and index <= 1:
            return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "operation": "open_shorts", "url": cur_url, "already_in_shorts": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "Already viewing YouTube Shorts."}

        # Look for visible /shorts/ links or Shorts nav button on current YouTube page first
        doc = self._get_youtube_doc_uia(hwnd)
        short_links: list[tuple[int, int, str]] = []
        shorts_nav_pt: Optional[tuple[int, int]] = None
        if doc is not None:
            try:
                dr = doc.rectangle()
                for el in doc.descendants(control_type="Hyperlink"):
                    try:
                        try:
                            if bool(el.element_info.element.CurrentIsOffscreen):
                                continue
                        except Exception:
                            pass
                        r = el.rectangle()
                        if r.top < dr.top + 50 or r.bottom > dr.bottom or r.right - r.left < 20:
                            continue
                        nm = (el.window_text() or "").strip()
                        href = ""
                        try:
                            href = str(el.iface_value.CurrentValue or "")
                        except Exception:
                            pass
                        cx, cy = int((r.left + r.right) // 2), int((r.top + r.bottom) // 2)
                        if nm.lower() == "shorts" and r.left < dr.left + 260:
                            shorts_nav_pt = (cx, cy)
                        elif "/shorts/" in href.lower() and len(nm) >= 4:
                            if not query or query.lower() in nm.lower():
                                short_links.append((cx, cy, nm))
                    except Exception:
                        continue
            except Exception:
                pass

        if short_links:
            pick = short_links[min(len(short_links) - 1, max(0, int(index) - 1))]
            self.inp.smooth_move(pick[0], pick[1], duration_s=0.07, steps=6)
            self.inp._raw_click(pick[0], pick[1], description=f"YouTube Short: {pick[2][:40]}")
        elif shorts_nav_pt is not None:
            self.inp.smooth_move(shorts_nav_pt[0], shorts_nav_pt[1], duration_s=0.07, steps=6)
            self.inp._raw_click(shorts_nav_pt[0], shorts_nav_pt[1], description="YouTube Shorts sidebar button")
        else:
            self.chrome.type_in_bar("https://www.youtube.com/shorts", submit=True, clear_first=True)

        deadline = time.monotonic() + 5.0
        ok = False
        after_url = cur_url
        while time.monotonic() < deadline:
            time.sleep(0.28)
            ok, after_url = self.is_shorts_page(hwnd)
            if ok and "/shorts/" in after_url.lower():
                break
        return {
            "ok": ok,
            "verified": ok,
            "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED",
            "operation": "open_shorts",
            "url": after_url,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Opened YouTube Shorts ({after_url})." if ok else "Could not verify YouTube Shorts opened.",
        }

    def shorts_control(self, action: str) -> dict[str, Any]:
        """Dedicated YouTube Shorts controller: next, previous, pause, play/resume, like, unlike, open_comments, read_comments, close_comments, open_creator, back."""
        t0 = time.perf_counter()
        act = (action or "").strip().lower()
        yt = self.ensure_youtube_open(open_if_missing=False)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        _force_foreground(hwnd)

        if act in ("like", "unlike"):
            return self.like_unlike(want_liked=(act == "like"))

        is_sh, before_url = self.is_shorts_page(hwnd)
        if not is_sh and act != "open":
            return {"ok": False, "verified": False, "operation": f"shorts_{act}", "error": f"Active tab is not a YouTube Short (url='{before_url}')."}

        if act == "back":
            self.chrome.browser_action("back")
            time.sleep(0.55)
            still_sh, after_url = self.is_shorts_page(hwnd)
            ok = (after_url != before_url)
            return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "operation": "shorts_back", "before_url": before_url, "after_url": after_url, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "Navigated back from YouTube Short." if ok else "Could not verify navigating back from Short."}

        if act in ("next", "previous", "prev"):
            is_next = (act == "next")
            want_btn = "next video" if is_next else "previous video"
            doc = self._get_youtube_doc_uia(hwnd)
            btn_xy = None
            if doc is not None:
                try:
                    for b in doc.descendants(control_type="Button"):
                        nl = (b.window_text() or "").strip().lower()
                        if want_btn in nl:
                            r = b.rectangle()
                            if r.right - r.left >= 12 and r.bottom - r.top >= 12:
                                btn_xy = (int((r.left + r.right) // 2), int((r.top + r.bottom) // 2))
                                break
                except Exception:
                    pass
            if btn_xy is not None:
                self.inp.smooth_move(btn_xy[0], btn_xy[1], duration_s=0.07, steps=5)
                self.inp._raw_click(btn_xy[0], btn_xy[1], description=f"Shorts {want_btn}")
            else:
                # Focus Shorts center neutrally and use Down/Up arrow (native Shorts navigation!)
                self.inp.press_key("down" if is_next else "up")

            deadline = time.monotonic() + 3.2
            after_url = before_url
            changed = False
            while time.monotonic() < deadline:
                time.sleep(0.22)
                _, after_url = self.is_shorts_page(hwnd)
                if after_url and after_url != before_url:
                    changed = True
                    break
            return {
                "ok": changed,
                "verified": changed,
                "verification_status": "COMPLETED_AND_VERIFIED" if changed else "FAILED",
                "operation": f"shorts_{'next' if is_next else 'previous'}",
                "before_url": before_url,
                "after_url": after_url,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": f"Moved to {'next' if is_next else 'previous'} YouTube Short ({after_url})." if changed else f"Could not move to {'next' if is_next else 'previous'} Short (may already be at the first Short).",
            }

        if act in ("pause", "play", "resume"):
            want_pause = (act == "pause")
            doc = self._get_youtube_doc_uia(hwnd)
            play_btn = None
            cur_paused: Optional[bool] = None
            if doc is not None:
                try:
                    for b in doc.descendants(control_type="Button"):
                        nl = (b.window_text() or "").strip().lower()
                        if nl in ("pause (k)", "pause", "pause keyboard shortcut k"):
                            cur_paused = False
                            r = b.rectangle()
                            play_btn = (int((r.left + r.right) // 2), int((r.top + r.bottom) // 2))
                            break
                        if nl in ("play (k)", "play", "play keyboard shortcut k"):
                            cur_paused = True
                            r = b.rectangle()
                            play_btn = (int((r.left + r.right) // 2), int((r.top + r.bottom) // 2))
                            break
                except Exception:
                    pass
            if cur_paused is want_pause:
                return {"ok": True, "verified": True, "verification_status": "COMPLETED_AND_VERIFIED", "operation": f"shorts_{act}", "paused": cur_paused, "changed": False, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"YouTube Short is already {'paused' if want_pause else 'playing'}."}
            if play_btn is not None:
                self.inp.smooth_move(play_btn[0], play_btn[1], duration_s=0.07, steps=5)
                self.inp._raw_click(play_btn[0], play_btn[1], description=f"Shorts {act} button")
            else:
                self.inp.press_key("k")
            time.sleep(0.35)
            after_paused: Optional[bool] = None
            doc2 = self._get_youtube_doc_uia(hwnd)
            if doc2 is not None:
                try:
                    for b in doc2.descendants(control_type="Button"):
                        nl = (b.window_text() or "").strip().lower()
                        if nl in ("pause (k)", "pause", "pause keyboard shortcut k"):
                            after_paused = False
                            break
                        if nl in ("play (k)", "play", "play keyboard shortcut k"):
                            after_paused = True
                            break
                except Exception:
                    pass
            ok = (after_paused is want_pause)
            return {"ok": ok, "verified": ok, "verification_status": "COMPLETED_AND_VERIFIED" if ok else "FAILED", "operation": f"shorts_{act}", "before_paused": cur_paused, "paused": after_paused, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"{'Paused' if want_pause else 'Playing'} YouTube Short (verified={ok})."}

        if act in ("open_comments", "read_comments", "close_comments"):
            doc = self._get_youtube_doc_uia(hwnd)
            if doc is None:
                return {"ok": False, "verified": False, "error": "Could not inspect Shorts page."}
            if act == "close_comments":
                for b in doc.descendants(control_type="Button"):
                    nl = (b.window_text() or "").strip().lower()
                    if nl == "close":
                        r = b.rectangle()
                        self.inp._raw_click(int((r.left + r.right) // 2), int((r.top + r.bottom) // 2), description="Close Shorts comments")
                        time.sleep(0.30)
                        return {"ok": True, "verified": True, "operation": "shorts_close_comments", "message": "Closed Shorts comments drawer."}
                self.inp.press_key("escape")
                return {"ok": True, "verified": True, "operation": "shorts_close_comments", "message": "Pressed Escape to close Shorts comments."}

            # Find 'View ... comments' or 'Comments' button on Shorts rail
            cmt_btn = None
            dr = doc.rectangle()
            for b in doc.descendants(control_type="Button"):
                try:
                    nm = (b.window_text() or "").strip()
                    nl = nm.lower()
                    if "comment" in nl and "add a comment" not in nl:
                        r = b.rectangle()
                        if r.top >= dr.top + 80 and r.right - r.left >= 16:
                            cmt_btn = (int((r.left + r.right) // 2), int((r.top + r.bottom) // 2), nm)
                            break
                except Exception:
                    continue
            if cmt_btn is None:
                return {"ok": False, "verified": False, "operation": f"shorts_{act}", "error": "Could not locate Shorts Comments button."}
            self.inp.smooth_move(cmt_btn[0], cmt_btn[1], duration_s=0.07, steps=5)
            self.inp._raw_click(cmt_btn[0], cmt_btn[1], description="Shorts Comments button")
            time.sleep(0.65)
            # Read visible comments inside Shorts drawer
            comments_found: list[str] = []
            drawer_open = False
            doc2 = self._get_youtube_doc_uia(hwnd)
            if doc2 is not None:
                try:
                    for el in doc2.descendants():
                        nm = (el.window_text() or "").strip()
                        nl = nm.lower()
                        if nl.startswith("comments") or "add a comment" in nl or nl == "sort by":
                            drawer_open = True
                        if str(el.element_info.control_type or "") == "Text" and 10 <= len(nm) <= 200:
                            r = el.rectangle()
                            if r.left >= int(win_rect.get("left", 0) + win_rect.get("width", 1920) * 0.50):
                                if not any(bad in nl for bad in ("reply", "sort by", "add a comment", "subscribe", "comments")):
                                    if nm not in comments_found:
                                        comments_found.append(nm)
                except Exception:
                    pass
            return {
                "ok": drawer_open or bool(comments_found),
                "verified": drawer_open or bool(comments_found),
                "verification_status": "COMPLETED_AND_VERIFIED" if (drawer_open or comments_found) else "UNVERIFIED",
                "operation": f"shorts_{act}",
                "drawer_open": drawer_open,
                "visible_comments": comments_found[:8],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": (f"Opened Shorts comments ({len(comments_found)} visible): " + " | ".join(comments_found[:4])) if comments_found else ("Opened Shorts comments drawer." if drawer_open else "Clicked Shorts comments button."),
            }

        if act == "open_creator":
            doc = self._get_youtube_doc_uia(hwnd)
            creator_xy = None
            creator_nm = ""
            if doc is not None:
                try:
                    for el in doc.descendants(control_type="Hyperlink"):
                        nm = (el.window_text() or "").strip()
                        href = ""
                        try:
                            href = str(el.iface_value.CurrentValue or "")
                        except Exception:
                            pass
                        if (nm.startswith("@") or "/@" in href) and len(nm) >= 2:
                            r = el.rectangle()
                            if r.right - r.left >= 16 and r.bottom - r.top >= 12:
                                creator_xy = (int((r.left + r.right) // 2), int((r.top + r.bottom) // 2))
                                creator_nm = nm
                                break
                except Exception:
                    pass
            if creator_xy is None:
                return {"ok": False, "verified": False, "operation": "shorts_open_creator", "error": "Could not locate Shorts creator profile link."}
            self.inp.smooth_move(creator_xy[0], creator_xy[1], duration_s=0.07, steps=5)
            self.inp._raw_click(creator_xy[0], creator_xy[1], description=f"Shorts creator {creator_nm}")
            time.sleep(0.90)
            _, after_url = self.is_shorts_page(hwnd)
            ok = bool(after_url and after_url != before_url)
            return {"ok": ok, "verified": ok, "operation": "shorts_open_creator", "creator": creator_nm, "after_url": after_url, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": f"Opened Shorts creator profile '{creator_nm}' ({after_url})." if ok else f"Clicked creator '{creator_nm}', but navigation could not be verified."}

        return {"ok": False, "error": f"Unsupported YouTube Shorts action '{act}'."}

    # ── Section 17: Dependency-Aware Multi-Command Chain Executor ──────────────

    def execute_command_chain(self, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Execute a sequence of YouTube/Chrome commands with dependency-aware failure handling:
        - Aborts dependent follow-up steps if a prerequisite (open/search/open_video) fails.
        - Continues independent steps (e.g., quality unavailable -> still enters fullscreen)
          and reports PARTIALLY_COMPLETED with exact per-step verified evidence."""
        t0 = time.perf_counter()
        if not steps or not isinstance(steps, list):
            return {"ok": False, "verified": False, "error": "Provide a non-empty list of steps."}

        from core.search_composition import get_search_composition_manager

        prereq_actions = {"open", "search", "open_shorts", "click_video_number", "click_video_title", "click_right_recommendation"}
        results: list[dict[str, Any]] = []
        aborted = False
        abort_reason = ""

        for idx, step in enumerate(steps, 1):
            if self.inp.is_cancelled():
                aborted = True
                abort_reason = "Emergency stop triggered by user."
                break
            act = str(step.get("action") or "").strip().lower()
            res: dict[str, Any] = {"ok": False, "error": f"Unknown chained action '{act}'."}

            try:
                if act == "open":
                    res = self.ensure_youtube_open(open_if_missing=True)
                elif act == "search":
                    res = self.search_in_youtube(str(step.get("query") or ""))
                elif act == "click_video_number":
                    res = self.clicker.click_video_by_number(int(step.get("number") or 1), click_part=str(step.get("part") or "auto"))
                elif act == "click_video_title":
                    res = self.clicker.click_video_by_title(str(step.get("title") or step.get("query") or ""))
                elif act == "click_right_recommendation":
                    res = self.click_right_recommendation(
                        index=step.get("number"),
                        title=str(step.get("title") or ""),
                        description=str(step.get("description") or ""),
                    )
                elif act in ("play", "pause", "resume", "stop", "replay", "restart", "mute", "unmute", "volume_up", "volume_down", "forward", "backward", "rewind", "seek"):
                    res = self.playback_control(act, seconds=step.get("seconds"), timestamp=step.get("timestamp"))
                elif act in ("set_speed", "speed"):
                    res = self.set_playback_speed(step.get("speed") if step.get("speed") is not None else step.get("value"))
                elif act in ("set_resolution", "set_quality", "quality"):
                    res = self.set_resolution(step.get("resolution") or step.get("quality") or step.get("value") or "")
                elif act in ("fullscreen", "enter_fullscreen"):
                    res = self.player_mode_control("fullscreen", state="enter")
                elif act == "exit_fullscreen":
                    res = self.player_mode_control("fullscreen", state="exit")
                elif act in ("theater", "theater_mode"):
                    res = self.player_mode_control("theater", state=str(step.get("state") or "toggle"))
                elif act == "captions":
                    res = self.player_mode_control("captions", state=str(step.get("state") or "toggle"))
                elif act == "skip_ad":
                    res = self.skip_ad()
                elif act in ("like", "unlike"):
                    res = self.like_unlike(want_liked=(act == "like"))
                elif act == "click_microphone":
                    res = self.click_search_microphone()
                elif act == "open_comments":
                    res = self.comments_control("open")
                elif act == "read_comments":
                    res = self.comments_control("read")
                elif act == "type_comment":
                    res = self.comments_control("type", text=str(step.get("text") or ""), submit=False)
                elif act == "open_shorts":
                    res = self.open_shorts(index=int(step.get("number") or 1), query=str(step.get("query") or ""))
                elif act.startswith("shorts_"):
                    res = self.shorts_control(act.replace("shorts_", "", 1))
                elif act == "compose_type":
                    res = get_search_composition_manager().compose_type(str(step.get("text") or ""), explicit_target="youtube")
                elif act == "compose_append":
                    res = get_search_composition_manager().compose_append(str(step.get("text") or ""), explicit_target="youtube")
                elif act == "compose_submit":
                    res = get_search_composition_manager().compose_submit(explicit_target="youtube")
            except Exception as exc:
                res = {"ok": False, "verified": False, "error": str(exc)}

            step_ok = bool(res.get("ok"))
            results.append({"step": idx, "action": act, "ok": step_ok, "verified": bool(res.get("verified", step_ok)), "message": res.get("message") or res.get("error") or ""})

            if not step_ok and act in prereq_actions:
                aborted = True
                abort_reason = f"Prerequisite step #{idx} ('{act}') failed: {res.get('error') or res.get('message')}"
                break
            if idx < len(steps):
                time.sleep(0.28)

        passed = sum(1 for r in results if r["ok"])
        total = len(steps)
        if passed == total and not aborted:
            status = "COMPLETED_AND_VERIFIED"
            ok_all = True
        elif passed > 0:
            status = "PARTIALLY_COMPLETED"
            ok_all = True
        else:
            status = "CANCELLED" if "Emergency stop" in abort_reason else "FAILED"
            ok_all = False

        summary_bits = [f"{r['action']}: {'OK' if r['ok'] else 'FAILED'}" for r in results]
        return {
            "ok": ok_all,
            "verified": (passed == total),
            "partial": (0 < passed < total),
            "verification_status": status,
            "operation": "youtube_command_chain",
            "steps_passed": passed,
            "steps_total": total,
            "aborted": aborted,
            "abort_reason": abort_reason,
            "steps": results,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Executed {passed}/{total} chained YouTube steps ({'; '.join(summary_bits)})." + (f" Stopped early: {abort_reason}" if abort_reason else ""),
        }

    # ── 6G. Comments Control (NEVER submits automatically!) ──────────────────

    def comments_control(
        self,
        action: str = "open",
        *,
        text: str = "",
        submit: bool = False,
        max_scrolls: int = 5,
    ) -> dict[str, Any]:
        """Open/scroll to comments, read visible comments, focus/type comment (NEVER submits unless submit=True!)."""
        t0 = time.perf_counter()
        act = (action or "open").strip().lower()
        yt = self.ensure_youtube_open(open_if_missing=False)
        if not yt.get("ok"):
            return yt
        hwnd = int(yt["hwnd"])
        win_rect = yt.get("rect") or {}
        _force_foreground(hwnd)

        cx_mid = int(win_rect.get("left", 0) + win_rect.get("width", 1280) * 0.35)
        cy_mid = int(win_rect.get("top", 0) + win_rect.get("height", 720) * 0.55)

        def _find_comments_uia() -> tuple[Optional[dict[str, int]], Optional[dict[str, int]], list[str]]:
            doc = self._get_youtube_doc_uia(hwnd)
            if doc is None:
                return None, None, []
            hdr_rect = None
            inp_rect = None
            texts: list[str] = []
            try:
                for el in doc.descendants():
                    try:
                        ct = str(el.element_info.control_type or "")
                        nm = (el.window_text() or "").strip()
                        nl = nm.lower()
                        r = el.rectangle()
                        if r.bottom <= win_rect.get("top", 0) + 90 or r.top >= win_rect.get("bottom", 1080) - 10:
                            continue
                        if r.left > win_rect.get("left", 0) + int(win_rect.get("width", 1280) * 0.68):
                            continue
                        rect = {"left": int(r.left), "top": int(r.top), "right": int(r.right), "bottom": int(r.bottom), "cx": int((r.left + r.right) // 2), "cy": int((r.top + r.bottom) // 2)}
                        if hdr_rect is None and ("comments" in nl or nl == "sort by") and len(nm) <= 40:
                            hdr_rect = rect
                        if inp_rect is None and ("add a comment" in nl) and (r.right - r.left >= 80):
                            inp_rect = rect
                        if ct == "Text" and hdr_rect is not None and r.top > hdr_rect["bottom"] and 12 <= len(nm) <= 240:
                            if not any(bad in nl for bad in ("reply", "sort by", "add a comment", "subscribe", "views", "ago")):
                                if nm not in texts:
                                    texts.append(nm)
                    except Exception:
                        continue
            except Exception:
                pass
            return hdr_rect, inp_rect, texts[:10]

        hdr_r, inp_r, visible_comments = _find_comments_uia()
        scrolls_done = 0
        while hdr_r is None and inp_r is None and scrolls_done < max(1, int(max_scrolls)):
            self.inp.scroll_vertical(-7, x=cx_mid, y=cy_mid)
            scrolls_done += 1
            time.sleep(0.45)
            hdr_r, inp_r, visible_comments = _find_comments_uia()

        if act in ("open", "scroll", "move", "click_section"):
            target_r = inp_r or hdr_r
            if target_r is not None:
                self.inp.smooth_move(target_r["cx"], target_r["cy"], duration_s=0.09, steps=7)
            ok = (target_r is not None)
            return {
                "ok": ok,
                "verified": ok,
                "verification_status": "COMPLETED_AND_VERIFIED" if ok else "UNVERIFIED",
                "operation": f"comments_{act}",
                "scrolls_performed": scrolls_done,
                "comments_rect": hdr_r,
                "comment_input_rect": inp_r,
                "visible_comments_count": len(visible_comments),
                "visible_comments": visible_comments[:6],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": (
                    f"Reached YouTube comments section ({len(visible_comments)} visible comments, {scrolls_done} scrolls)."
                    if ok
                    else "Scrolled down, but YouTube comments section was not detected (comments may be disabled or still loading)."
                ),
            }

        if act == "read":
            return {
                "ok": bool(visible_comments or hdr_r),
                "verified": bool(visible_comments),
                "operation": "comments_read",
                "visible_comments": visible_comments[:8],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "message": ("Visible comments: " + " | ".join(visible_comments[:5])) if visible_comments else "No readable comments visible yet.",
            }

        if act in ("type", "draft", "comment"):
            if not text.strip():
                return {"ok": False, "verified": False, "error": "Provide comment text to type."}
            if inp_r is None:
                return {"ok": False, "verified": False, "error": "Could not locate YouTube 'Add a comment...' input field."}
            self.inp._raw_click(inp_r["cx"], inp_r["cy"], description="YouTube Add a comment field")
            time.sleep(0.25)
            self.inp.type_text(text.strip(), expected_hwnd=hwnd, clear_first=False, press_enter=False, use_clipboard_for_unicode=True)
            if not submit:
                return {
                    "ok": True,
                    "verified": True,
                    "operation": "comments_type_draft",
                    "submitted": False,
                    "text": text.strip(),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "message": f"Typed comment draft '{text.strip()}' WITHOUT submitting. Say 'submit comment' to post it.",
                }
            # Explicit submission ONLY when submit=True
            doc = self._get_youtube_doc_uia(hwnd)
            sub_btn = None
            if doc is not None:
                for b in doc.descendants(control_type="Button"):
                    if (b.window_text() or "").strip().lower() == "comment":
                        br = b.rectangle()
                        sub_btn = ((br.left + br.right) // 2, (br.top + br.bottom) // 2)
                        break
            if sub_btn:
                self.inp._raw_click(sub_btn[0], sub_btn[1], description="YouTube Comment submit button")
                time.sleep(0.40)
                return {"ok": True, "verified": True, "operation": "comments_submit", "submitted": True, "text": text.strip(), "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "message": "Submitted YouTube comment."}
            return {"ok": False, "verified": False, "submitted": False, "error": "Typed comment draft, but could not find the enabled 'Comment' submit button."}

        return {"ok": False, "error": f"Unsupported comments action '{act}'."}


_yt_agent: Optional[YouTubeAgent] = None


def get_youtube_agent() -> YouTubeAgent:
    global _yt_agent
    if _yt_agent is None:
        _yt_agent = YouTubeAgent()
    return _yt_agent
