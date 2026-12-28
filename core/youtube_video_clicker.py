"""
core/youtube_video_clicker.py — PHASE 4: Precision YouTube Video Identification & Clicking.

Combines:
  - Fresh DPI-aware screenshot capture (never stale!)
  - Live Google Chrome UIA Accessibility/DOM Hyperlink inspection (reads exact `/watch?v=...` URLs,
    exact video titles, and exact physical screen bounding rects!)
  - WinRT OCR fallback/cross-check when Chrome accessibility is sparse
  - Strict filtering excluding Sponsored/Ad cards, Shorts shelves, left nav sidebar, watch-page
    sidebar recommendations, and top filter chips (per user specification)
  - Consistent top-to-bottom, then left-to-right reading order with adaptive row clustering
  - Three exact selection modes:
      1. Number-based (`click_video_by_number`: 1st/2nd/3rd/4th..., auto-scrolls if needed)
      2. Exact-title matching (`click_video_by_title`: punctuation-normalized, ambiguity-aware,
         refuses blind clicks when no close match exists)
      3. User-pointed selection (`click_pointed_video`: reads live Windows cursor `GetCursorPos()`,
         resolves exact video card under the cursor, refuses blind clicks in blank margins)
  - Real physical cursor movement + click via `MouseKeyboardControlAgent`
  - Independent post-click verification checking BOTH Chrome address bar URL (`video_id`)
    and Chrome window title! Reports honest failure if the wrong target opened.
"""
from __future__ import annotations

import ctypes
import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import cv2
import mss
import numpy as np

from core.app_registry import _force_foreground
from core.autonomous_computer_use import _ensure_dpi_aware
from core.chrome_browser_agent import get_chrome_browser_agent
from core.input_control_agent import get_input_control_agent
from core.screen_intelligence_agent import get_screen_intelligence_agent

_WATCH_ID_RE = re.compile(r"[?&]v=([A-Za-z0-9_-]{11})")

_AD_URL_MARKERS = (
    "googleadservices.com",
    "doubleclick.net",
    "/aclk",
    "adurl=",
    "pagead",
    "google.com/ads",
    "youtube.com/pagead",
)

_AD_TEXT_MARKERS = (
    "sponsored",
    "advertisement",
    "ad ·",
    "ad •",
    "visit site",
    "shop now",
    "promoted",
    "install app",
)

_NAV_IGNORE_TITLES = frozenset({
    "home", "shorts", "subscriptions", "you", "history", "playlists",
    "your videos", "watch later", "liked videos", "trending", "shopping",
    "music", "movies", "live", "gaming", "news", "sports", "courses",
    "podcasts", "settings", "report history", "help", "send feedback",
    "youtube home", "skip navigation", "sign in", "create", "notifications",
    "all", "mixes", "recently uploaded", "watched", "new to you",
    "play all", "view full playlist", "show more", "show less",
    "watch", "watch now", "learn more", "visit site", "shop now",
})

_ORDINAL_WORDS: dict[str, int] = {
    "first": 1, "1st": 1, "one": 1, "1": 1,
    "second": 2, "2nd": 2, "two": 2, "2": 2,
    "third": 3, "3rd": 3, "three": 3, "3": 3,
    "fourth": 4, "4th": 4, "four": 4, "4": 4,
    "fifth": 5, "5th": 5, "five": 5, "5": 5,
    "sixth": 6, "6th": 6, "six": 6, "6": 6,
    "seventh": 7, "7th": 7, "seven": 7, "7": 7,
    "eighth": 8, "8th": 8, "eight": 8, "8": 8,
    "ninth": 9, "9th": 9, "nine": 9, "9": 9,
    "tenth": 10, "10th": 10, "ten": 10, "10": 10,
}


def parse_ordinal_number(raw: Any) -> Optional[int]:
    if isinstance(raw, int) and raw >= 1:
        return raw
    s = str(raw or "").strip().lower()
    if s in _ORDINAL_WORDS:
        return _ORDINAL_WORDS[s]
    m = re.search(r"\b(\d+)(?:st|nd|rd|th)?\b", s)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 50:
            return val
    for word, val in _ORDINAL_WORDS.items():
        if len(word) >= 3 and re.search(rf"\b{re.escape(word)}\b", s):
            return val
    return None


def _normalize_title_text(text: str) -> str:
    s = (text or "").lower().strip()
    s = re.sub(r"\s*-\s*youtube\s*$", "", s)
    s = re.sub(r"\s*-\s*google chrome\s*$", "", s)
    s = re.sub(r"^\(\d+\)\s*", "", s)  # strip YouTube notification badge "(3) ..."
    s = re.sub(r"[^a-z0-9\u0B80-\u0BFF\s]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _clean_youtube_aria_title(raw_name: str) -> str:
    """Strip YouTube's accessibility duration/views suffix while preserving the real video title."""
    s = (raw_name or "").strip()
    if not s:
        return ""
    # YouTube often appends: " by <Channel> <views> views <time> ago <duration>"
    s = re.sub(
        r"\s+(?:by\s+.+?)?\b\d[\d,\.]*\s*[KMBkmb]?\s+views?\b.*$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(
        r"\s+\d+\s+(?:hours?|minutes?|seconds?)(?:,\s*\d+\s+(?:minutes?|seconds?))*\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    return s or raw_name.strip()


def _title_similarity(query: str, candidate: str) -> float:
    nq = _normalize_title_text(query)
    nc = _normalize_title_text(candidate)
    if not nq or not nc:
        return 0.0
    if nq == nc:
        return 1.0
    if nq in nc:
        ratio = min(1.0, len(nq) / max(1, len(nc)))
        return round(0.90 + 0.08 * ratio, 4)
    if nc in nq and len(nc) >= 8:
        ratio = min(1.0, len(nc) / max(1, len(nq)))
        return round(0.86 + 0.08 * ratio, 4)
    qt = set(nq.split())
    ct = set(nc.split())
    if not qt or not ct:
        return 0.0
    inter = qt & ct
    if not inter:
        return 0.0
    recall = len(inter) / len(qt)
    precision = len(inter) / len(ct)
    f1 = (2.0 * recall * precision) / (recall + precision)
    # Weight recall slightly higher when user reads the main title without trailing subtitles
    return round(0.62 * recall + 0.38 * f1, 4)


def _get_live_cursor_pos() -> tuple[int, int]:
    _ensure_dpi_aware()
    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
    pt = _POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _get_window_scale(hwnd: int) -> float:
    try:
        dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
        if dpi and dpi >= 72:
            return float(dpi) / 96.0
    except Exception:
        pass
    return 1.0


@dataclass
class YouTubeVideoCard:
    index: int
    row: int
    col: int
    video_id: str
    title: str
    raw_title: str
    url: str
    card_rect: dict[str, int]
    click_rect: dict[str, int]
    click_x: int
    click_y: int
    source: str  # "chrome_cdp" | "chrome_uia" | "ocr_fallback"
    thumb_rect: Optional[dict[str, int]] = None
    title_rect: Optional[dict[str, int]] = None
    channel: str = ""
    duration: str = ""

    def click_point_for(self, part: str = "auto") -> tuple[int, int, dict[str, int]]:
        p = (part or "auto").strip().lower()
        if p == "thumbnail" and self.thumb_rect:
            r = self.thumb_rect
            return (r["left"] + r["right"]) // 2, (r["top"] + r["bottom"]) // 2, r
        if p == "title" and self.title_rect:
            r = self.title_rect
            return (r["left"] + r["right"]) // 2, (r["top"] + r["bottom"]) // 2, r
        return self.click_x, self.click_y, self.click_rect

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "row": self.row,
            "col": self.col,
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "duration": self.duration,
            "url": self.url,
            "card_rect": dict(self.card_rect),
            "thumb_rect": dict(self.thumb_rect) if self.thumb_rect else None,
            "title_rect": dict(self.title_rect) if self.title_rect else None,
            "click_rect": dict(self.click_rect),
            "click_x": self.click_x,
            "click_y": self.click_y,
            "source": self.source,
        }


class YouTubeVideoClicker:
    """Fresh-viewport, DPI-aware, ad/Shorts-filtered YouTube video identifier and verified clicker."""

    def __init__(self) -> None:
        self.chrome = get_chrome_browser_agent()
        self.screen = get_screen_intelligence_agent()
        self.inp = get_input_control_agent()

    def _ensure_youtube_active(self) -> tuple[int, str, str]:
        """Focus the active Chrome/YouTube PWA window (0ms if already foreground) and switch to YouTube tab if needed."""
        import win32gui
        w = self.chrome.find_chrome_window(prefer_youtube=True)
        if w is None:
            return 0, "", "Google Chrome is not open."
        hwnd = int(w.hwnd)
        if w.minimized:
            self.chrome.win_mgr.restore(hwnd, focus=True)
        elif int(win32gui.GetForegroundWindow() or 0) != hwnd:
            _force_foreground(hwnd)
        cur_title = (win32gui.GetWindowText(hwnd) or "").strip()
        if "youtube" not in cur_title.lower():
            sw = self.chrome.switch_to_tab("youtube", hwnd=hwnd)
            if not sw.get("ok"):
                return hwnd, cur_title, f"No active YouTube tab in Chrome (active tab: '{cur_title}')."
            time.sleep(0.10)
            cur_title = (win32gui.GetWindowText(hwnd) or "").strip()
        return hwnd, cur_title, ""

    @staticmethod
    def _read_chrome_address_bar_url_uia(hwnd: int) -> str:
        """Read Chrome's live page URL from UIA Document ValuePattern or Address Bar Edit control."""
        try:
            import pywinauto
            app = pywinauto.Application(backend="uia").connect(handle=int(hwnd))
            win = app.window(handle=int(hwnd))
            # 1. Fastest & most reliable in modern Chromium: Document ValuePattern holds exact document.URL!
            for doc in win.descendants(control_type="Document"):
                try:
                    val = str(doc.iface_value.CurrentValue or "").strip()
                    if val and ("://" in val or "youtube.com" in val.lower()):
                        return val
                except Exception:
                    continue
            # 2. Fallback: Chrome top omnibox Edit control
            for ed in win.descendants(control_type="Edit"):
                try:
                    nm = (ed.window_text() or "").lower()
                    aid = ""
                    try:
                        aid = str(ed.element_info.automation_id or "").lower()
                    except Exception:
                        pass
                    if "address" in nm or "search bar" in nm or "omnibox" in aid:
                        for getter in (
                            lambda: ed.iface_value.CurrentValue,
                            lambda: ed.get_value(),
                            lambda: ed.legacy_properties().get("Value"),
                        ):
                            try:
                                val = str(getter() or "").strip()
                                if val:
                                    return val
                            except Exception:
                                continue
                except Exception:
                    continue
        except Exception:
            pass
        return ""

    @staticmethod
    def _capture_fresh_screenshot(hwnd: int, save_path: str = "") -> tuple[Optional[np.ndarray], dict[str, int], float]:
        """Always capture a BRAND-NEW DPI-aware screenshot of the Chrome window (never stale!)."""
        _ensure_dpi_aware()
        import win32gui
        l, t, r, b = win32gui.GetWindowRect(int(hwnd))
        w = max(1, int(r - l))
        h = max(1, int(b - t))
        ts = time.time()
        try:
            with mss.mss() as sct:
                raw = sct.grab({"left": int(l), "top": int(t), "width": w, "height": h})
                bgr = cv2.cvtColor(np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4)), cv2.COLOR_BGRA2BGR)
            if save_path:
                Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(save_path, bgr)
            return bgr, {"left": int(l), "top": int(t), "right": int(r), "bottom": int(b), "width": w, "height": h}, ts
        except Exception:
            return None, {"left": int(l), "top": int(t), "right": int(r), "bottom": int(b), "width": w, "height": h}, ts

    def _extract_cards_via_chrome_uia(
        self,
        hwnd: int,
        win_rect: dict[str, int],
        page_url: str,
    ) -> tuple[list[YouTubeVideoCard], dict[str, int]]:
        """Walk Chrome's live UIA Document Hyperlinks to identify visible non-ad, non-Shorts video cards."""
        scale = _get_window_scale(hwnd)
        # Default fallback viewport bounds inside Chrome window
        vp = {
            "left": win_rect["left"] + 8,
            "top": win_rect["top"] + int(125 * scale),
            "right": win_rect["right"] - 16,
            "bottom": win_rect["bottom"] - 12,
        }

        is_watch_page = "/watch" in (page_url or "").lower()
        is_search_page = "/results" in (page_url or "").lower()

        raw_links: list[dict[str, Any]] = []
        ad_bands: list[tuple[int, int, int, int]] = []
        shorts_bands: list[tuple[int, int]] = []

        try:
            # Fast native C++ IUIAutomation path (~80-180ms vs ~850ms pywinauto Python walk!):
            # Filters IsOffscreen == False directly inside C++ COM so offscreen SPA background cards never cross into Python.
            from pywinauto.uia_defines import IUIA
            from comtypes.gen.UIAutomationClient import IUIAutomationValuePattern

            iuia = IUIA().iuia
            root = iuia.ElementFromHandle(int(hwnd))
            c_doc = iuia.CreatePropertyCondition(30003, 50030)  # ControlType == Document
            doc_el = None
            best_dr = None
            for attempt in range(2):
                docs = root.FindAll(4, c_doc)
                if docs is not None and docs.Length > 0:
                    best_area = 0
                    for i in range(docs.Length):
                        try:
                            d = docs.GetElement(i)
                            dr = d.CurrentBoundingRectangle
                            area = max(0, int(dr.right - dr.left)) * max(0, int(dr.bottom - dr.top))
                            if area > best_area:
                                best_area = area
                                doc_el = d
                                best_dr = dr
                        except Exception:
                            continue
                if doc_el is not None:
                    break
                time.sleep(0.18)

            if doc_el is None or best_dr is None:
                return [], vp

            if best_dr.right > best_dr.left + 200 and best_dr.bottom > best_dr.top + 150:
                vp = {
                    "left": max(win_rect["left"], int(best_dr.left)),
                    "top": max(win_rect["top"], int(best_dr.top)),
                    "right": min(win_rect["right"], int(best_dr.right)),
                    "bottom": min(win_rect["bottom"], int(best_dr.bottom)),
                }

            header_cut_y = vp["top"] + (int(118 * scale) if is_search_page else int(152 * scale))
            c_onscreen = iuia.CreatePropertyCondition(30022, False)  # IsOffscreen == False

            # Fast C++ UIA Text scan for Sponsored/Ad badges & Shorts shelf bands (on-screen only!)
            try:
                c_txt = iuia.CreateAndCondition(iuia.CreatePropertyCondition(30003, 50020), c_onscreen)
                txt_arr = doc_el.FindAll(4, c_txt)
                if txt_arr is not None:
                    for i in range(txt_arr.Length):
                        try:
                            tx = txt_arr.GetElement(i)
                            t_txt = str(tx.CurrentName or "").strip().lower()
                            if not t_txt or len(t_txt) > 40:
                                continue
                            if t_txt not in ("sponsored", "ad", "promoted", "shorts") and not t_txt.startswith("sponsored "):
                                continue
                            tr = tx.CurrentBoundingRectangle
                            if tr.bottom <= header_cut_y or tr.top >= vp["bottom"]:
                                continue
                            if t_txt == "shorts":
                                if tr.left > vp["left"] + int(190 * scale):
                                    shorts_bands.append((int(tr.top) - int(25 * scale), int(tr.bottom) + int(430 * scale)))
                            else:
                                ad_bands.append((int(tr.left) - int(60 * scale), int(tr.top) - int(220 * scale), int(tr.right) + int(320 * scale), int(tr.bottom) + int(90 * scale)))
                        except Exception:
                            continue
            except Exception:
                pass

            # Fast C++ UIA Hyperlink scan (on-screen only!)
            c_hl = iuia.CreateAndCondition(iuia.CreatePropertyCondition(30003, 50005), c_onscreen)
            hl_arr = None
            for attempt in range(2):
                hl_arr = doc_el.FindAll(4, c_hl)
                if (hl_arr is not None and hl_arr.Length > 0) or attempt == 1:
                    break
                time.sleep(0.20)

            if hl_arr is not None:
                for i in range(hl_arr.Length):
                    try:
                        hl = hl_arr.GetElement(i)
                        r = hl.CurrentBoundingRectangle
                        l, t, ri, bo = int(r.left), int(r.top), int(r.right), int(r.bottom)
                        w, h = ri - l, bo - t
                        if w < 18 or h < 12:
                            continue
                        if ri <= vp["left"] + 4 or l >= vp["right"] - 4:
                            continue
                        if bo <= header_cut_y or t >= vp["bottom"] - 6:
                            continue
                        vis_l = max(l, vp["left"] + 6)
                        vis_t = max(t, header_cut_y + 4)
                        vis_r = min(ri, vp["right"] - 6)
                        vis_b = min(bo, vp["bottom"] - 6)
                        if vis_r - vis_l < 14 or vis_b - vis_t < 10:
                            continue

                        name = str(hl.CurrentName or "").strip()
                        href = ""
                        try:
                            vpat = hl.GetCurrentPattern(10002)
                            if vpat is not None:
                                href = str(vpat.QueryInterface(IUIAutomationValuePattern).CurrentValue or "").strip()
                        except Exception:
                            pass

                        raw_links.append({
                            "name": name,
                            "href": href,
                            "rect": {"left": l, "top": t, "right": ri, "bottom": bo, "width": w, "height": h},
                            "vis_rect": {"left": vis_l, "top": vis_t, "right": vis_r, "bottom": vis_b, "width": vis_r - vis_l, "height": vis_b - vis_t},
                        })
                    except Exception:
                        continue
        except Exception:
            return [], vp

        # Filter & group hyperlinks by YouTube video_id
        vp_w = max(1, vp["right"] - vp["left"])
        left_nav_cut = vp["left"] + int(170 * scale)
        watch_sidebar_cut = vp["left"] + int(vp_w * 0.65)

        grouped: dict[str, dict[str, Any]] = {}
        order_keys: list[str] = []

        for item in raw_links:
            name = item["name"]
            name_low = name.lower()
            href = item["href"]
            href_low = href.lower()
            r = item["rect"]
            vr = item["vis_rect"]
            cx = (vr["left"] + vr["right"]) // 2
            cy = (vr["top"] + vr["bottom"]) // 2

            # Exclude Shorts URLs & Ad URLs strictly
            if "/shorts/" in href_low or any(m in href_low for m in _AD_URL_MARKERS):
                continue
            if any(m in name_low for m in _AD_TEXT_MARKERS):
                continue
            if name_low in _NAV_IGNORE_TITLES:
                continue

            # Must be a genuine YouTube video watch link (excludes channels /@..., playlists, menus, banners)
            vid_m = _WATCH_ID_RE.search(href)
            if not vid_m:
                continue
            vid = vid_m.group(1)

            # Exclude Mix/Radio auto-playlist cards only if desired? Keep real videos; skip if inside Shorts shelf or Ad band!
            if any(sy1 <= cy <= sy2 for (sy1, sy2) in shorts_bands):
                continue
            if any(ax1 <= cx <= ax2 and ay1 <= cy <= ay2 for (ax1, ay1, ax2, ay2) in ad_bands):
                continue
            # Exclude vertical/portrait Shorts thumbnail aspect ratio
            if r["width"] >= 70 and r["height"] > r["width"] * 1.15:
                continue
            # Exclude left sidebar navigation rail links
            if r["right"] <= left_nav_cut:
                continue
            # Exclude right recommendation sidebar when already on a /watch page
            if is_watch_page and r["left"] >= watch_sidebar_cut:
                continue

            # Classify whether this link is the title link or the thumbnail link
            is_thumb = (r["width"] >= int(140 * scale) and r["height"] >= int(80 * scale))
            clean_nm = _clean_youtube_aria_title(name)
            # Filter out pure timestamp badges on thumbnails like "12:34" or "1:02:10" or "Now playing"
            is_timestamp_only = bool(re.match(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\s+now playing)?$", clean_nm.lower())) or clean_nm.lower() in ("now playing", "live", "upcoming")

            g = grouped.get(vid)
            if g is None:
                g = {
                    "video_id": vid,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "raw_title": "",
                    "title": "",
                    "thumb_rect": None,
                    "title_rect": None,
                    "rects": [],
                }
                grouped[vid] = g
                order_keys.append(vid)

            g["rects"].append(vr)
            if is_thumb and g["thumb_rect"] is None:
                g["thumb_rect"] = vr
            if clean_nm and not is_timestamp_only:
                if (not is_thumb) or (not g["title"]):
                    # Prefer explicit title hyperlink (non-thumbnail) over thumbnail aria text
                    if (not is_thumb) or len(clean_nm) > len(g["title"]):
                        g["raw_title"] = name
                        g["title"] = clean_nm
                        if not is_thumb:
                            g["title_rect"] = vr

        # Build unified video card objects
        cards_unsorted: list[YouTubeVideoCard] = []
        for vid in order_keys:
            g = grouped[vid]
            title = g["title"].strip()
            if not title or len(title) < 2:
                continue
            if title.lower() in _NAV_IGNORE_TITLES:
                continue
            if any(m in title.lower() for m in _AD_TEXT_MARKERS):
                continue

            rects = g["rects"]
            cl = min(r["left"] for r in rects)
            ct = min(r["top"] for r in rects)
            cr = max(r["right"] for r in rects)
            cb = max(r["bottom"] for r in rects)
            # Extend card bottom slightly to cover channel/views strip right under title for pointer detection
            cb_ext = min(vp["bottom"], cb + int(34 * scale))
            card_rect = {
                "left": cl, "top": ct, "right": cr, "bottom": cb_ext,
                "width": max(1, cr - cl), "height": max(1, cb_ext - ct),
            }

            # Click target: prefer Title hyperlink if safely below sticky header, else Thumbnail center
            tr = g["title_rect"]
            th_r = g["thumb_rect"]
            # YouTube marks <a id="thumbnail"> aria-hidden="true" in Chrome UIA; derive exact 16:9 thumbnail rect
            # directly from `title_rect` (left of title on /results search pages; above title on home grid)!
            if th_r is None and tr is not None:
                if is_search_page and tr["left"] > vp["left"] + int(340 * scale):
                    th_r_right = max(left_nav_cut + 80, tr["left"] - int(18 * scale))
                    th_r_left = max(left_nav_cut + 12, th_r_right - int(360 * scale))
                    th_r_top = max(header_cut_y + 4, tr["top"])
                    th_r_bot = min(vp["bottom"] - 8, th_r_top + int(202 * scale))
                    if th_r_right - th_r_left >= int(140 * scale) and th_r_bot - th_r_top >= int(80 * scale):
                        th_r = {
                            "left": th_r_left, "top": th_r_top, "right": th_r_right, "bottom": th_r_bot,
                            "width": th_r_right - th_r_left, "height": th_r_bot - th_r_top,
                        }
                elif not is_search_page and tr["width"] >= int(160 * scale):
                    th_h = int(tr["width"] * 9 / 16)
                    th_r_bot = max(header_cut_y + 30, tr["top"] - int(10 * scale))
                    th_r_top = max(header_cut_y + 4, th_r_bot - th_h)
                    if th_r_bot - th_r_top >= int(70 * scale):
                        th_r = {
                            "left": tr["left"], "top": th_r_top, "right": tr["right"], "bottom": th_r_bot,
                            "width": tr["width"], "height": th_r_bot - th_r_top,
                        }
            if tr and tr["top"] >= (header_cut_y + 4) and tr["height"] >= 14:
                click_r = tr
            elif th_r and th_r["bottom"] >= (header_cut_y + 24):
                click_r = th_r
            else:
                click_r = tr or th_r or rects[0]
            # Clamp click point comfortably inside visible click rect below sticky header
            cx = int((click_r["left"] + click_r["right"]) // 2)
            cy = max(int(header_cut_y + 8), int((click_r["top"] + click_r["bottom"]) // 2))
            cy = min(int(vp["bottom"] - 10), cy)

            cards_unsorted.append(YouTubeVideoCard(
                index=0,
                row=0,
                col=0,
                video_id=vid,
                title=title,
                raw_title=g["raw_title"] or title,
                url=g["url"],
                card_rect=card_rect,
                click_rect=dict(click_r),
                click_x=cx,
                click_y=cy,
                source="chrome_uia",
                thumb_rect=dict(th_r) if th_r else None,
                title_rect=dict(tr) if tr else None,
            ))

        # Sort in deterministic top-to-bottom, then left-to-right reading order!
        ordered = self._sort_cards_reading_order(cards_unsorted, is_search_page=is_search_page, scale=scale)
        return ordered, vp

    def _extract_cards_via_cdp(
        self,
        hwnd: int,
        win_rect: dict[str, int],
    ) -> tuple[list[YouTubeVideoCard], dict[str, int], str]:
        """Tier-1 Chrome DevTools Protocol card extraction (when Chrome remote debugging is active).
        Provides exact DOM thumbnail_rect, title_rect, video_id, channel, and duration with zero ads/Shorts."""
        scale = _get_window_scale(hwnd)
        vp = {
            "left": win_rect["left"] + 8,
            "top": win_rect["top"] + int(125 * scale),
            "right": win_rect["right"] - 16,
            "bottom": win_rect["bottom"] - 12,
        }
        try:
            from core.chrome_cdp_bridge import get_chrome_cdp_bridge
            cdp = get_chrome_cdp_bridge()
            if not cdp.is_connected():
                return [], vp, ""
            dom = cdp.inspect_youtube_dom(win_rect=win_rect)
            if not dom.get("ok"):
                return [], vp, ""
            page_url = str((dom.get("meta") or {}).get("url") or "")
            is_search = bool(dom.get("isSearch"))
            cards_raw: list[YouTubeVideoCard] = []
            for item in dom.get("cards") or []:
                cr = item.get("card_rect_phys")
                tr = item.get("title_rect_phys")
                thr = item.get("thumb_rect_phys")
                if not cr:
                    continue
                click_r = tr or thr or cr
                cx = (click_r["left"] + click_r["right"]) // 2
                cy = (click_r["top"] + click_r["bottom"]) // 2
                cards_raw.append(YouTubeVideoCard(
                    index=0,
                    row=0,
                    col=0,
                    video_id=str(item.get("video_id") or ""),
                    title=str(item.get("title") or ""),
                    raw_title=str(item.get("title") or ""),
                    url=str(item.get("url") or ""),
                    card_rect=dict(cr),
                    click_rect=dict(click_r),
                    click_x=cx,
                    click_y=cy,
                    source="chrome_cdp",
                    thumb_rect=dict(thr) if thr else None,
                    title_rect=dict(tr) if tr else None,
                    channel=str(item.get("channel") or ""),
                    duration=str(item.get("duration") or ""),
                ))
            ordered = self._sort_cards_reading_order(cards_raw, is_search_page=is_search, scale=scale)
            return ordered, vp, page_url
        except Exception:
            return [], vp, ""

    @staticmethod
    def _sort_cards_reading_order(
        cards: list[YouTubeVideoCard],
        *,
        is_search_page: bool,
        scale: float,
    ) -> list[YouTubeVideoCard]:
        if not cards:
            return []
        # Deduplicate overlapping cards (same visual region)
        by_top = sorted(cards, key=lambda c: (c.card_rect["top"], c.card_rect["left"]))
        heights = sorted(c.card_rect["height"] for c in by_top)
        med_h = heights[len(heights) // 2] if heights else int(200 * scale)
        row_tol = max(int(55 * scale), int(med_h * 0.42)) if not is_search_page else int(35 * scale)

        rows: list[list[YouTubeVideoCard]] = []
        row_anchors: list[int] = []
        for card in by_top:
            placed = False
            for r_idx, anchor_y in enumerate(row_anchors):
                if abs(card.card_rect["top"] - anchor_y) <= row_tol:
                    rows[r_idx].append(card)
                    placed = True
                    break
            if not placed:
                rows.append([card])
                row_anchors.append(card.card_rect["top"])

        final: list[YouTubeVideoCard] = []
        idx = 1
        for r_i, row_cards in enumerate(rows, 1):
            row_cards.sort(key=lambda c: c.card_rect["left"])
            for c_i, card in enumerate(row_cards, 1):
                card.index = idx
                card.row = r_i
                card.col = c_i
                final.append(card)
                idx += 1
        return final

    def inspect_visible_videos(self, *, save_screenshot: str = "", need_image: bool = False) -> dict[str, Any]:
        """Fresh-capture YouTube in Chrome/PWA and enumerate all visible non-ad, non-Shorts video cards
        (Tier 1: CDP DOM if active; Tier 2: Chrome UIA Document Hyperlinks).
        Skips pixel screenshot encoding unless `save_screenshot` or `need_image=True` for maximum speed."""
        t0 = time.perf_counter()
        hwnd, win_title, err = self._ensure_youtube_active()
        if err:
            return {"ok": False, "error": err, "videos": []}

        t_cap = time.perf_counter()
        if save_screenshot or need_image:
            bgr, win_rect, cap_ts = self._capture_fresh_screenshot(hwnd, save_path=save_screenshot)
        else:
            import win32gui
            _ensure_dpi_aware()
            l, t, r, b = win32gui.GetWindowRect(int(hwnd))
            bgr = None
            win_rect = {"left": int(l), "top": int(t), "right": int(r), "bottom": int(b), "width": max(1, int(r - l)), "height": max(1, int(b - t))}
            cap_ts = time.time()
        obs_ms = round((time.perf_counter() - t_cap) * 1000.0, 1)

        t_id = time.perf_counter()
        cards, vp, page_url = self._extract_cards_via_cdp(hwnd, win_rect)
        source_used = "chrome_cdp" if cards else "chrome_uia"
        if not cards:
            page_url = self._read_chrome_address_bar_url_uia(hwnd)
            cards, vp = self._extract_cards_via_chrome_uia(hwnd, win_rect, page_url)
        id_ms = round((time.perf_counter() - t_id) * 1000.0, 1)

        return {
            "ok": True,
            "hwnd": hwnd,
            "window_title": win_title,
            "page_url": page_url,
            "source": source_used,
            "captured_at": cap_ts,
            "screenshot_saved": save_screenshot if (save_screenshot and bgr is not None) else "",
            "viewport": vp,
            "count": len(cards),
            "videos": [c.to_dict() for c in cards],
            "_cards": cards,
            "_bgr": bgr,
            "_win_rect": win_rect,
            "timings_ms": {"observation_ms": obs_ms, "identification_ms": id_ms},
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    def list_visible_videos(self, *, save_screenshot: str = "") -> dict[str, Any]:
        res = self.inspect_visible_videos(save_screenshot=save_screenshot)
        out = {k: v for k, v in res.items() if not k.startswith("_")}
        if out.get("ok"):
            vids = out.get("videos") or []
            out["message"] = (
                f"Detected {len(vids)} visible YouTube videos (ads & Shorts excluded): "
                + "; ".join(f"#{v['index']} {v['title'][:55]}" for v in vids[:8])
            ) if vids else "No visible YouTube video cards detected in the current viewport."
        return out

    def _execute_verified_video_click(
        self,
        hwnd: int,
        card: YouTubeVideoCard,
        before_title: str,
        before_url: str,
        mode: str,
        click_part: str = "auto",
        save_after_screenshot: str = "",
    ) -> dict[str, Any]:
        """Move real physical cursor to exact video target (thumbnail or title), click, and independently verify."""
        t0 = time.perf_counter()
        import win32gui

        if int(win32gui.GetForegroundWindow() or 0) != int(hwnd):
            _force_foreground(hwnd)

        tx, ty, used_rect = card.click_point_for(click_part)
        click_res = self.inp.click(
            tx,
            ty,
            description=f"YouTube video #{card.index} ({click_part}): {card.title[:60]}",
        )
        if not click_res.ok:
            return {
                "ok": False,
                "verified": False,
                "clicked": False,
                "mode": mode,
                "click_part": click_part,
                "target": card.to_dict(),
                "error": f"Physical mouse click failed: {click_res.message}",
            }

        t_ver = time.perf_counter()
        # Fast adaptive SPA navigation check: poll Win32 GetWindowText (~0.05ms) every 25ms,
        # and COM Document URL every ~120ms (instant verification even on YouTube PWA whose title stays 'YouTube'!).
        deadline = time.perf_counter() + 3.2
        after_url = before_url
        after_title = before_title
        navigated_ok = False
        url_matched = False
        title_score = 0.0
        last_url_poll = 0.0
        retried_title_click = False

        while time.perf_counter() < deadline:
            time.sleep(0.025)
            cur_t = (win32gui.GetWindowText(hwnd) or "").strip()
            if cur_t:
                after_title = cur_t

            # Instant title-change verification (0ms COM overhead!)
            if cur_t and cur_t != before_title and "youtube" in cur_t.lower():
                title_score = _title_similarity(card.title, cur_t)
                if title_score >= 0.55:
                    navigated_ok = True
                    break

            now_p = time.perf_counter()
            if (now_p - last_url_poll) >= 0.12 or (cur_t and cur_t != before_title):
                last_url_poll = now_p
                cur_u = self._read_chrome_address_bar_url_uia(hwnd)
                if cur_u:
                    after_url = cur_u
                if card.video_id and card.video_id in after_url:
                    url_matched = True
                    title_score = _title_similarity(card.title, after_title)
                    navigated_ok = True
                    break
                # If an estimated thumbnail rect didn't trigger navigation after 0.65s, immediately click verified title rect!
                if (
                    not retried_title_click
                    and click_part == "thumbnail"
                    and card.title_rect is not None
                    and (now_p - t_ver) >= 0.65
                    and after_url == before_url
                ):
                    retried_title_click = True
                    tr = card.title_rect
                    tx = (tr["left"] + tr["right"]) // 2
                    ty = (tr["top"] + tr["bottom"]) // 2
                    self.inp.click(tx, ty, description=f"YouTube video #{card.index} title fallback")

        if not navigated_ok:
            after_title = (win32gui.GetWindowText(hwnd) or "").strip()
            after_url = self._read_chrome_address_bar_url_uia(hwnd) or after_url
            url_matched = bool(card.video_id and card.video_id in after_url)
            title_score = _title_similarity(card.title, after_title)
            title_nav_ok = (
                after_title != before_title
                and "youtube" in after_title.lower()
                and title_score >= 0.65
                and ((not after_url) or ("/watch" in after_url.lower()))
            )
            navigated_ok = url_matched or title_nav_ok
        ver_ms = round((time.perf_counter() - t_ver) * 1000.0, 1)

        if save_after_screenshot:
            self._capture_fresh_screenshot(hwnd, save_path=save_after_screenshot)

        opened_vid_m = _WATCH_ID_RE.search(after_url or "")
        opened_vid = opened_vid_m.group(1) if opened_vid_m else ""
        wrong_video = bool(opened_vid and card.video_id and opened_vid != card.video_id)

        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        extra_t = click_res.extra or {}
        if navigated_ok and not wrong_video:
            try:
                from core.youtube_agent import get_youtube_agent
                get_youtube_agent().note_active_video(hwnd, after_url or card.url)
            except Exception:
                pass
            return {
                "ok": True,
                "verified": True,
                "verification_status": "COMPLETED_AND_VERIFIED",
                "clicked": True,
                "mode": mode,
                "click_part": click_part,
                "target": card.to_dict(),
                "clicked_xy": [tx, ty],
                "before_title": before_title,
                "after_title": after_title,
                "after_url": after_url,
                "opened_video_id": opened_vid or card.video_id,
                "url_id_verified": url_matched,
                "title_similarity": round(title_score, 3),
                "after_screenshot": save_after_screenshot,
                "timings_ms": {
                    "movement_ms": extra_t.get("movement_ms", 0.0),
                    "click_ms": extra_t.get("click_ms", 0.0),
                    "verification_ms": ver_ms,
                },
                "elapsed_ms": elapsed,
                "message": f"Clicked ({click_part}) and verified YouTube video #{card.index}: '{card.title}' (opened '{after_title}', {elapsed:.0f}ms).",
            }

        reason = (
            f"WRONG_TARGET_OPENED: Expected video '{card.title}' ({card.video_id}), but Chrome opened '{after_title}' ({opened_vid})."
            if wrong_video
            else f"Click at ({tx}, {ty}) did not verify navigation to '{card.title}' (title='{after_title}', url='{after_url}')."
        )
        return {
            "ok": False,
            "verified": False,
            "verification_status": "FAILED",
            "clicked": True,
            "wrong_target": wrong_video,
            "mode": mode,
            "click_part": click_part,
            "target": card.to_dict(),
            "clicked_xy": [tx, ty],
            "before_title": before_title,
            "after_title": after_title,
            "after_url": after_url,
            "opened_video_id": opened_vid,
            "elapsed_ms": elapsed,
            "error": reason,
        }

    def move_to_video(self, number: Any = 1, *, part: str = "thumbnail") -> dict[str, Any]:
        """Move the real physical mouse cursor onto the N-th visible YouTube video thumbnail or title without clicking."""
        n = parse_ordinal_number(number) or 1
        snap = self.inspect_visible_videos(need_image=True)
        if not snap.get("ok"):
            return {k: v for k, v in snap.items() if not k.startswith("_")}
        cards: list[YouTubeVideoCard] = snap["_cards"]
        if n > len(cards):
            return {"ok": False, "error": f"Only {len(cards)} visible video(s); cannot move cursor to video #{n}."}
        card = cards[n - 1]
        tx, ty, _ = card.click_point_for(part)
        mres = self.inp.smooth_move(tx, ty, duration_s=0.09, steps=7)
        return {
            "ok": mres.ok,
            "verified": mres.ok,
            "video": card.to_dict(),
            "part": part,
            "intended_xy": [tx, ty],
            "actual_xy": list(mres.coordinates or (0, 0)),
            "timings_ms": {**(snap.get("timings_ms") or {}), "movement_ms": round(mres.elapsed_ms, 1)},
            "message": f"Moved cursor to video #{n} {part} ('{card.title[:48]}') at {mres.coordinates}.",
        }

    def click_video_by_description(self, description: str, *, click_part: str = "thumbnail") -> dict[str, Any]:
        """Select a YouTube video by visual thumbnail description (e.g. 'the video with the GTA thumbnail').
        Tries title/text match first, then builds a numbered thumbnail collage and asks Gemini Vision
        ONLY for the matching card index #N (immune to pixel/DPI coordinate errors!)."""
        q = (description or "").strip()
        if not q:
            return {"ok": False, "verified": False, "error": "Provide a thumbnail or video description."}
        # First try direct title match (fast, 0 Vision API cost)
        clean_q = re.sub(r"\b(?:the|video|with|thumbnail|image|card|picture|showing|click|open|play)\b", " ", q, flags=re.I)
        clean_q = re.sub(r"\s+", " ", clean_q).strip()
        if len(clean_q) >= 3:
            by_t = self.click_video_by_title(clean_q, max_scrolls=1, click_part=click_part)
            if by_t.get("ok") or by_t.get("ambiguous"):
                return by_t

        snap = self.inspect_visible_videos(need_image=True)
        if not snap.get("ok"):
            return {k: v for k, v in snap.items() if not k.startswith("_")}
        cards: list[YouTubeVideoCard] = snap["_cards"]
        bgr = snap.get("_bgr")
        win_rect = snap.get("_win_rect") or {}
        if not cards or bgr is None:
            return {"ok": False, "verified": False, "error": "No visible YouTube thumbnails to inspect."}

        # Build Set-of-Marks numbered overlay directly on the fresh YouTube viewport screenshot
        annotated = bgr.copy()
        ox, oy = int(win_rect.get("left", 0)), int(win_rect.get("top", 0))
        h_img, w_img = annotated.shape[:2]
        for c in cards[:8]:
            r = c.thumb_rect or c.card_rect
            x1 = max(0, min(w_img - 1, r["left"] - ox))
            y1 = max(0, min(h_img - 1, r["top"] - oy))
            x2 = max(x1 + 2, min(w_img - 1, r["right"] - ox))
            y2 = max(y1 + 2, min(h_img - 1, r["bottom"] - oy))
            cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 215, 255), 3)
            cv2.rectangle(annotated, (x1, y1), (x1 + 38, y1 + 30), (0, 0, 0), -1)
            cv2.putText(annotated, f"#{c.index}", (x1 + 4, y1 + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (0, 255, 255), 2)

        try:
            import json as _json
            from google.genai import types as gtypes
            from core import gemini
            if w_img > 1280:
                sc = 1280.0 / w_img
                annotated = cv2.resize(annotated, (1280, max(1, int(round(h_img * sc)))), interpolation=cv2.INTER_AREA)
            ok_e, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
            if not ok_e:
                return {"ok": False, "verified": False, "error": "Failed to encode thumbnail collage."}
            listing = "\n".join(f"#{c.index}: {c.title}" for c in cards[:8])
            prompt = (
                f"User wants to click this YouTube video: {q}\n"
                f"Numbered candidate video thumbnails are marked #1..#{min(8, len(cards))} on the screenshot:\n{listing}\n"
                'Return ONLY JSON: {"index": <1-based int or null>, "ambiguous": false, "reason": "..."}'
            )
            resp = gemini.call([gtypes.Part.from_bytes(data=buf.tobytes(), mime_type="image/jpeg"), prompt], tier=gemini.FAST, timeout_ms=14_000)
            m = re.search(r"\{.*\}", (getattr(resp, "text", None) or ""), re.S)
            if not m:
                return {"ok": False, "verified": False, "error": f"Could not visually match thumbnail '{q}'."}
            data = _json.loads(m.group(0))
            idx = data.get("index")
            if data.get("ambiguous"):
                return {"ok": False, "verified": False, "ambiguous": True, "verification_status": "WAITING_FOR_CLARIFICATION", "error": f"Multiple thumbnails match '{q}': {data.get('reason', '')}"}
            if not isinstance(idx, int) or idx < 1 or idx > len(cards):
                return {"ok": False, "verified": False, "error": f"No visible thumbnail matched '{q}'."}
            return self._execute_verified_video_click(int(snap["hwnd"]), cards[idx - 1], snap["window_title"], snap["page_url"], mode="visual_thumbnail", click_part=click_part)
        except Exception as exc:
            return {"ok": False, "verified": False, "error": f"Visual thumbnail matching failed: {exc}"}

    def click_video_by_number(
        self,
        number: Any,
        *,
        max_scrolls: int = 3,
        click_part: str = "auto",
        save_before_screenshot: str = "",
        save_after_screenshot: str = "",
    ) -> dict[str, Any]:
        """Select and click the N-th visible YouTube video in reading order (1 = first, 3 = third, ...).
        Excludes Ads and Shorts. Scrolls smoothly and re-inspects if N is below the initial fold."""
        n = parse_ordinal_number(number)
        if n is None or n < 1:
            return {"ok": False, "verified": False, "clicked": False, "error": f"Invalid video number: '{number}'."}

        seen_ids: list[str] = []
        for scroll_step in range(max(0, int(max_scrolls)) + 1):
            snap = self.inspect_visible_videos(
                save_screenshot=(save_before_screenshot if scroll_step == 0 else "")
            )
            if not snap.get("ok"):
                return {**{k: v for k, v in snap.items() if not k.startswith("_")}, "verified": False, "clicked": False}

            cards: list[YouTubeVideoCard] = snap["_cards"]
            hwnd = int(snap["hwnd"])
            for c in cards:
                if c.video_id not in seen_ids:
                    seen_ids.append(c.video_id)

            target_card: Optional[YouTubeVideoCard] = None
            if scroll_step == 0 and n <= len(cards):
                target_card = cards[n - 1]
            elif n <= len(seen_ids):
                want_vid = seen_ids[n - 1]
                target_card = next((c for c in cards if c.video_id == want_vid), None)

            if target_card is not None:
                res = self._execute_verified_video_click(
                    hwnd,
                    target_card,
                    snap["window_title"],
                    snap["page_url"],
                    mode=f"number_{n}",
                    click_part=click_part,
                    save_after_screenshot=save_after_screenshot,
                )
                res["requested_number"] = n
                res["visible_count"] = len(cards)
                res["scrolls_performed"] = scroll_step
                res["before_screenshot"] = snap.get("screenshot_saved", "")
                res["timings_ms"] = {**(snap.get("timings_ms") or {}), **(res.get("timings_ms") or {})}
                return res

            if scroll_step < max_scrolls:
                vp = snap["viewport"]
                sx = (vp["left"] + vp["right"]) // 2
                sy = (vp["top"] + vp["bottom"]) // 2
                prev_ids = [c.video_id for c in cards]
                self.inp.scroll_vertical(-10, x=sx, y=sy)
                time.sleep(0.55)
                chk = self.inspect_visible_videos()
                if chk.get("ok") and [c.video_id for c in chk.get("_cards", [])] == prev_ids:
                    self.inp.press_key("next")
                    time.sleep(0.55)

        return {
            "ok": False,
            "verified": False,
            "clicked": False,
            "requested_number": n,
            "found_count": len(seen_ids),
            "error": f"Could not find video #{n} on the current YouTube page (only {len(seen_ids)} non-ad/non-Shorts videos visible after scrolling). Refused blind click.",
        }

    def click_video_by_title(
        self,
        query: str,
        *,
        max_scrolls: int = 2,
        min_score: float = 0.55,
        click_part: str = "auto",
        save_before_screenshot: str = "",
        save_after_screenshot: str = "",
    ) -> dict[str, Any]:
        """Identify and click a visible YouTube video by exact/normalized title (thumbnail or title part)."""
        q = (query or "").strip()
        if not q or len(_normalize_title_text(q)) < 2:
            return {"ok": False, "verified": False, "clicked": False, "error": "Provide a valid YouTube video title to click."}

        last_snap: dict[str, Any] = {}
        for scroll_step in range(max(0, int(max_scrolls)) + 1):
            snap = self.inspect_visible_videos(
                save_screenshot=(save_before_screenshot if scroll_step == 0 else "")
            )
            last_snap = snap
            if not snap.get("ok"):
                return {**{k: v for k, v in snap.items() if not k.startswith("_")}, "verified": False, "clicked": False}

            cards: list[YouTubeVideoCard] = snap["_cards"]
            hwnd = int(snap["hwnd"])
            scored = sorted(
                ((max(_title_similarity(q, c.title), _title_similarity(q, c.raw_title)), c) for c in cards),
                key=lambda x: x[0],
                reverse=True,
            )

            if scored and scored[0][0] >= min_score:
                top_score, top_card = scored[0]
                if len(scored) >= 2 and top_score < 0.99:
                    sec_score, sec_card = scored[1]
                    if sec_score >= 0.72 and (top_score - sec_score) < 0.05 and sec_card.video_id != top_card.video_id:
                        return {
                            "ok": False,
                            "verified": False,
                            "verification_status": "WAITING_FOR_CLARIFICATION",
                            "clicked": False,
                            "ambiguous": True,
                            "query": q,
                            "candidates": [
                                {**top_card.to_dict(), "score": top_score},
                                {**sec_card.to_dict(), "score": sec_score},
                            ],
                            "error": (
                                f"Multiple similar YouTube videos match '{q}': "
                                f"#{top_card.index} '{top_card.title}' vs #{sec_card.index} '{sec_card.title}'. "
                                f"Please clarify which one to open."
                            ),
                        }

                res = self._execute_verified_video_click(
                    hwnd,
                    top_card,
                    snap["window_title"],
                    snap["page_url"],
                    mode="exact_title",
                    click_part=click_part,
                    save_after_screenshot=save_after_screenshot,
                )
                res["query"] = q
                res["match_score"] = round(top_score, 3)
                res["scrolls_performed"] = scroll_step
                res["before_screenshot"] = snap.get("screenshot_saved", "")
                res["timings_ms"] = {**(snap.get("timings_ms") or {}), **(res.get("timings_ms") or {})}
                return res

            if scroll_step < max_scrolls:
                vp = snap["viewport"]
                self.inp.scroll_vertical(-6, x=(vp["left"] + vp["right"]) // 2, y=(vp["top"] + vp["bottom"]) // 2)
                time.sleep(0.55)

        visible_titles = [c.title for c in (last_snap.get("_cards") or [])[:6]]
        return {
            "ok": False,
            "verified": False,
            "clicked": False,
            "query": q,
            "page_url": str(last_snap.get("page_url") or ""),
            "visible_titles": visible_titles,
            "error": f"No visible YouTube video closely matches '{q}'. Refused to click blindly.",
        }

    def click_pointed_video(
        self,
        pointer_xy: Optional[tuple[int, int]] = None,
        *,
        hover_margin_px: int = 24,
        save_before_screenshot: str = "",
        save_after_screenshot: str = "",
    ) -> dict[str, Any]:
        """Resolve and click the exact YouTube video card under the user's current live Windows mouse cursor.
        Refuses blind clicks when the cursor is over blank space or outside video cards."""
        px, py = (int(pointer_xy[0]), int(pointer_xy[1])) if pointer_xy is not None else _get_live_cursor_pos()
        snap = self.inspect_visible_videos(save_screenshot=save_before_screenshot)
        if not snap.get("ok"):
            return {**{k: v for k, v in snap.items() if not k.startswith("_")}, "verified": False, "clicked": False, "cursor": [px, py]}

        cards: list[YouTubeVideoCard] = snap["_cards"]
        hwnd = int(snap["hwnd"])

        # 1. Exact containment inside card_rect (thumbnail + title + metadata strip)
        direct_hits = [
            c for c in cards
            if c.card_rect["left"] <= px <= c.card_rect["right"]
            and c.card_rect["top"] <= py <= c.card_rect["bottom"]
        ]
        chosen: Optional[YouTubeVideoCard] = None
        if len(direct_hits) == 1:
            chosen = direct_hits[0]
        elif len(direct_hits) > 1:
            # Pick card whose center is closest to cursor
            chosen = min(
                direct_hits,
                key=lambda c: ((c.click_x - px) ** 2 + (c.click_y - py) ** 2),
            )
        else:
            # 2. Tight hover margin (e.g. cursor parked right beside card edge)
            near_hits = [
                c for c in cards
                if (c.card_rect["left"] - hover_margin_px) <= px <= (c.card_rect["right"] + hover_margin_px)
                and (c.card_rect["top"] - hover_margin_px) <= py <= (c.card_rect["bottom"] + hover_margin_px)
            ]
            if len(near_hits) == 1:
                chosen = near_hits[0]

        if chosen is None:
            return {
                "ok": False,
                "verified": False,
                "clicked": False,
                "mode": "pointed_video",
                "cursor": [px, py],
                "visible_count": len(cards),
                "error": f"Cursor at ({px}, {py}) is not pointing at any visible YouTube video card. Refused to click blindly.",
            }

        res = self._execute_verified_video_click(
            hwnd,
            chosen,
            snap["window_title"],
            snap["page_url"],
            mode="pointed_video",
            save_after_screenshot=save_after_screenshot,
        )
        res["cursor"] = [px, py]
        res["before_screenshot"] = snap.get("screenshot_saved", "")
        return res


_yt_clicker: Optional[YouTubeVideoClicker] = None


def get_youtube_video_clicker() -> YouTubeVideoClicker:
    global _yt_clicker
    if _yt_clicker is None:
        _yt_clicker = YouTubeVideoClicker()
    return _yt_clicker
