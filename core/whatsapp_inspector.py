"""
core/whatsapp_inspector.py — Reliable WhatsApp Desktop Unread, Recent, One-by-One Reader,
Status & Missed-Calls Engine (Phase 8).

Repairs all 4 root causes identified during the technical audit:
  1. Fixes the broken `_ocr_image_winrt` import -> calls real `actions._whatsapp_driver.read_ocr_lines`!
  2. Handles Windows 11 WhatsApp Desktop's dual-window WebView2 architecture:
     - Outer shell: `WhatsApp.Root.exe` (title `'WhatsApp'`)
     - Inner WebView2 content: `msedgewebview2.exe` (title `'(105) WhatsApp'` or `'WhatsApp'`)
     Parses the live unread badge from the WebView2 title as an authoritative cross-check AND
     walks BOTH HWNDs for UIA chat rows + OpenCV green unread badges + WinRT OCR!
  3. Dynamic post-launch render wait (polls until chats actually paint instead of failing on a blank splash).
  4. Adds Chats, Unread filter navigation, Status open/navigate/play-pause, and Calls / Missed-Calls inspection.

STRICT HONESTY RULES:
  - Never reports 0 if WhatsApp could not be inspected (returns status='unavailable'/'unreadable'/'logged_out').
  - Clearly distinguishes `unread_chats_count` from `unread_messages_total` and `title_unread_hint`.
  - Preserves original message language/script without translating.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

import cv2
import numpy as np

from core.app_readiness import focus_hwnd, wait_for_window_ready
from core.autonomous_computer_use import get_computer_use_engine, list_visible_windows

_TIME_RE = re.compile(
    r"\b(?:\d{1,2}:\d{2}\s*(?:AM|PM|am|pm)?|Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|\d{1,2}/\d{1,2}/\d{2,4})\b"
)
_UNREAD_TEXT_RE = re.compile(r"\b(\d+)\s+unread\s+messages?\b|\bunread\s+message\b", re.I)
_TITLE_UNREAD_RE = re.compile(r"^\s*\((\d+)\)\s*whatsapp", re.I)
_LOGIN_CUES = (
    "link with phone number", "scan the code", "use whatsapp on your computer",
    "steps to log in", "log into whatsapp", "get started",
)
_IGNORE_SIDEBAR_LABELS = frozenset({
    "all", "unread", "favorites", "favourites", "groups", "archived", "locked chats",
    "chats", "calls", "status", "updates", "channels", "communities", "settings",
    "profile", "meta ai", "search", "search or start a new chat", "new chat", "filter",
    "menu", "minimize", "maximize", "close", "restore", "whatsapp", "ask meta ai or search",
})


@dataclass
class WhatsAppChatRow:
    name: str
    unread: bool = False
    unread_count: Optional[int] = None
    preview: str = ""
    timestamp: str = ""
    direction: str = "unknown"
    muted: bool = False
    pinned: bool = False
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    source: str = "uia"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "unread": self.unread,
            "unread_count": self.unread_count,
            "preview": self.preview,
            "timestamp": self.timestamp,
            "direction": self.direction,
            "muted": self.muted,
            "pinned": self.pinned,
            "rect": list(self.rect),
            "source": self.source,
        }


class WhatsAppReaderState:
    """Tracks one-by-one unread message reading without repeating or auto-marking read."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: list[dict[str, Any]] = []
        self._index: int = 0
        self._active: bool = False
        self._read_keys: set[str] = set()

    def load(self, unread_chats: list[dict[str, Any]], reset_read: bool = False) -> None:
        with self._lock:
            if reset_read:
                self._read_keys.clear()
            self._queue = list(unread_chats)
            self._index = 0
            self._active = bool(self._queue)

    def next_item(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if not self._active:
                return None
            while self._index < len(self._queue):
                item = self._queue[self._index]
                self._index += 1
                key = f"{item.get('name')}|{item.get('preview')}|{item.get('timestamp')}"
                if key in self._read_keys:
                    continue
                self._read_keys.add(key)
                return {
                    "item": item,
                    "position": self._index,
                    "remaining": max(0, len(self._queue) - self._index),
                }
            self._active = False
            return None

    def stop(self) -> None:
        with self._lock:
            self._active = False
            self._queue.clear()
            self._index = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "total": len(self._queue),
                "index": self._index,
                "remaining": max(0, len(self._queue) - self._index),
            }


_reader_state = WhatsAppReaderState()


def get_whatsapp_reader() -> WhatsAppReaderState:
    return _reader_state


def _find_whatsapp_windows() -> list[dict[str, Any]]:
    """Discover BOTH WhatsApp.Root.exe outer shell AND msedgewebview2.exe '(N) WhatsApp' window."""
    wins = list_visible_windows(limit=80)
    matched = []
    for w in wins:
        proc = str(w.get("process") or "").lower()
        title = str(w.get("title") or "").strip()
        low_t = title.lower()
        if proc in ("whatsapp.root.exe", "whatsapp.exe") or ("whatsapp" in low_t and proc in ("msedgewebview2.exe", "applicationframehost.exe")):
            matched.append(w)
    # Prefer the WebView2 inner window first (has exact '(N) WhatsApp' title & DOM), then Root shell
    matched.sort(key=lambda w: (0 if "webview" in str(w.get("process") or "").lower() else 1, -int(w["rect"]["width"] * w["rect"]["height"])))
    return matched


def _extract_title_unread_hint(wins: list[dict[str, Any]]) -> Optional[int]:
    for w in wins:
        m = _TITLE_UNREAD_RE.match(str(w.get("title") or ""))
        if m:
            return int(m.group(1))
    return None


def _ensure_whatsapp_window(timeout_s: float = 15.0, focus: bool = True) -> tuple[bool, Any, list[dict[str, Any]]]:
    wa_wins = _find_whatsapp_windows()
    if wa_wins:
        rep = wait_for_window_ready(
            "WhatsApp",
            process_names=("whatsapp.root.exe", "whatsapp.exe", "msedgewebview2.exe"),
            title_patterns=("whatsapp",),
            timeout_s=0.6,
            focus=focus,
        )
        if rep.ready:
            return True, rep, _find_whatsapp_windows()

    try:
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"], shell=False)
    except Exception:
        try:
            os.startfile("whatsapp:")  # type: ignore[attr-defined]
        except Exception:
            pass

    rep = wait_for_window_ready(
        "WhatsApp",
        process_names=("whatsapp.root.exe", "whatsapp.exe", "msedgewebview2.exe"),
        title_patterns=("whatsapp",),
        timeout_s=timeout_s,
        focus=focus,
    )
    return rep.ready, rep, _find_whatsapp_windows()


def _capture_window_bgr(rect: tuple[int, int, int, int]) -> Optional[np.ndarray]:
    x, y, w, h = rect
    if w < 100 or h < 100:
        return None
    try:
        import mss
        with mss.mss() as sct:
            mon = {"left": max(0, int(x)), "top": max(0, int(y)), "width": int(w), "height": int(h)}
            raw = sct.grab(mon)
            img = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
            return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    except Exception:
        return None


def _run_winrt_ocr_lines(bgr_img: np.ndarray) -> list[dict[str, Any]]:
    """Run real local OCR (Tesseract or Windows native WinRT OcrEngine) via actions._whatsapp_driver.read_ocr_lines."""
    if bgr_img is None or bgr_img.size == 0:
        return []
    try:
        from actions._whatsapp_driver import read_ocr_lines
        raw_lines = read_ocr_lines(bgr_img, origin=(0, 0))
        out: list[dict[str, Any]] = []
        for item in raw_lines or []:
            txt = str(item.get("text") or "").strip()
            rect = item.get("rect")
            if not txt or not rect or len(rect) != 4:
                continue
            x0, y0, x1, y1 = (int(v) for v in rect)
            out.append({
                "text": txt,
                "x": x0,
                "y": y0,
                "w": max(1, x1 - x0),
                "h": max(1, y1 - y0),
            })
        return out
    except Exception:
        return []


def _detect_green_unread_badges(win_bgr: np.ndarray) -> list[dict[str, int]]:
    """Detect WhatsApp's green circular/pill unread count badges strictly inside the left chat sidebar."""
    h, w = win_bgr.shape[:2]
    x0, x1 = int(w * 0.04), int(w * 0.44)
    y0, y1 = int(h * 0.14), int(h * 0.96)
    roi = win_bgr[y0:y1, x0:x1]
    if roi.size == 0:
        return []

    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([40, 95, 100]), np.array([88, 255, 255]))
    kernel = np.ones((3, 3), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    badges: list[dict[str, int]] = []
    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < 80 or area > 2600:
            continue
        bx, by, bw, bh = cv2.boundingRect(cnt)
        aspect = bw / max(1.0, float(bh))
        if not (0.55 <= aspect <= 2.6):
            continue
        if bh < 10 or bh > 48:
            continue
        badges.append({
            "x": x0 + bx,
            "y": y0 + by,
            "w": bw,
            "h": bh,
            "cy": y0 + by + bh // 2,
        })
    badges.sort(key=lambda b: b["cy"])
    dedup: list[dict[str, int]] = []
    for b in badges:
        if not dedup or abs(b["cy"] - dedup[-1]["cy"]) > 22:
            dedup.append(b)
    return dedup


def _inspect_sidebar_uia(hwnds: list[int], win_rect: tuple[int, int, int, int]) -> list[WhatsAppChatRow]:
    """Deep pywinauto UIA walk across BOTH WebView2 and WhatsApp.Root HWNDs."""
    wx, wy, ww, wh = win_rect
    sidebar_max_x = wx + int(ww * 0.45)
    sidebar_min_y = wy + int(wh * 0.11)
    rows: list[WhatsAppChatRow] = []
    seen_names: set[str] = set()

    try:
        from pywinauto import Desktop
        desk = Desktop(backend="uia")
        for hwnd in hwnds:
            if not hwnd:
                continue
            try:
                win = desk.window(handle=hwnd)
                candidates = []
                for ctype in ("ListItem", "DataItem", "Group"):
                    try:
                        candidates.extend(win.descendants(control_type=ctype)[:80])
                    except Exception:
                        continue
                for elem in candidates[:120]:
                    try:
                        info = elem.element_info
                        r = info.rectangle
                        rw, rh = r.right - r.left, r.bottom - r.top
                        if rw < 130 or rh < 34 or rh > 140:
                            continue
                        if r.left > sidebar_max_x or r.top < sidebar_min_y:
                            continue

                        raw_name = (info.name or "").strip()
                        child_texts: list[str] = []
                        try:
                            for ch in elem.descendants(control_type="Text")[:10]:
                                t = (ch.element_info.name or "").strip()
                                if t:
                                    child_texts.append(t)
                        except Exception:
                            pass

                        combined = " | ".join([raw_name, *child_texts]).strip()
                        if not combined:
                            continue
                        low_comb = combined.lower()
                        if low_comb.startswith("archived") or "archived chats" in low_comb:
                            continue

                        name_cand = child_texts[0] if child_texts else raw_name.split(",")[0].strip()
                        if not name_cand or name_cand.lower() in _IGNORE_SIDEBAR_LABELS or len(name_cand) < 2:
                            continue
                        if name_cand.lower() in seen_names:
                            continue
                        seen_names.add(name_cand.lower())

                        unread = False
                        unread_count: Optional[int] = None
                        m_u = _UNREAD_TEXT_RE.search(combined)
                        if m_u:
                            unread = True
                            if m_u.group(1):
                                unread_count = int(m_u.group(1))
                        else:
                            for t in child_texts[1:]:
                                if re.fullmatch(r"\d{1,3}", t) and not _TIME_RE.search(t):
                                    val = int(t)
                                    if 1 <= val <= 999:
                                        unread = True
                                        unread_count = val
                                        break

                        ts_m = _TIME_RE.search(combined)
                        timestamp = ts_m.group(0) if ts_m else ""
                        muted = "muted" in low_comb
                        pinned = "pinned" in low_comb

                        preview_parts = []
                        for t in child_texts[1:]:
                            if t == timestamp or re.fullmatch(r"\d{1,3}", t) or "unread" in t.lower():
                                continue
                            if t.lower() not in _IGNORE_SIDEBAR_LABELS:
                                preview_parts.append(t)
                        preview = " ".join(preview_parts).strip()
                        if not preview and "," in raw_name:
                            segs = [s.strip() for s in raw_name.split(",")[1:] if s.strip() and "unread" not in s.lower() and s.strip() != timestamp]
                            preview = ", ".join(segs)[:200]

                        direction = "outgoing" if (preview.startswith(("You:", "✓")) or "you:" in preview.lower()[:6]) else ("incoming" if preview else "unknown")

                        rows.append(WhatsAppChatRow(
                            name=name_cand,
                            unread=unread,
                            unread_count=unread_count,
                            preview=preview[:220],
                            timestamp=timestamp,
                            direction=direction,
                            muted=muted,
                            pinned=pinned,
                            rect=(r.left, r.top, rw, rh),
                            source="uia",
                        ))
                    except Exception:
                        continue
            except Exception:
                continue
            if rows:
                break
    except Exception:
        pass
    return rows


def _parse_ocr_sidebar_rows(
    win_bgr: np.ndarray,
    win_rect: tuple[int, int, int, int],
    green_badges: list[dict[str, int]],
) -> tuple[list[WhatsAppChatRow], str]:
    """Parse chat sidebar rows cleanly from working WinRT OCR + OpenCV green unread badges."""
    h, w = win_bgr.shape[:2]
    y_off = int(h * 0.12)
    x_off = int(w * 0.04)
    sidebar_crop = win_bgr[y_off : int(h * 0.96), x_off : int(w * 0.45)]
    ocr_boxes = _run_winrt_ocr_lines(sidebar_crop)
    all_text = " ".join(b["text"] for b in ocr_boxes)
    if not ocr_boxes:
        return [], ""

    ocr_boxes.sort(key=lambda b: (b["y"], b["x"]))
    clusters: list[list[dict[str, Any]]] = []
    for box in ocr_boxes:
        if not clusters or (box["y"] - clusters[-1][0]["y"]) > 54:
            clusters.append([box])
        else:
            clusters[-1].append(box)

    rows: list[WhatsAppChatRow] = []
    seen: set[str] = set()
    for cl in clusters:
        texts = [b["text"].strip() for b in sorted(cl, key=lambda b: (b["y"] // 20, b["x"])) if b["text"].strip()]
        if not texts:
            continue
        first = texts[0]
        # Strip trailing timestamp glued to name by OCR
        first_clean = _TIME_RE.sub("", first).strip(" -|•")
        if not first_clean or first_clean.lower() in _IGNORE_SIDEBAR_LABELS or first_clean.lower().startswith("archived"):
            continue
        if first_clean.lower() in seen:
            continue
        seen.add(first_clean.lower())

        row_top = y_off + min(b["y"] for b in cl)
        row_bot = y_off + max(b["y"] + b["h"] for b in cl)
        has_badge = any(row_top - 14 <= b["cy"] <= row_bot + 14 for b in green_badges)
        u_cnt: Optional[int] = None
        if has_badge:
            for t in texts[1:]:
                m_num = re.search(r"\b(\d{1,3})\b", t)
                if m_num and not _TIME_RE.search(t):
                    u_cnt = int(m_num.group(1))
                    break
        joined = " ".join(texts[1:]).strip()
        ts_m = _TIME_RE.search(" ".join(texts))
        rows.append(WhatsAppChatRow(
            name=first_clean,
            unread=has_badge,
            unread_count=u_cnt,
            preview=joined[:220],
            timestamp=ts_m.group(0) if ts_m else "",
            direction="outgoing" if joined.startswith(("You:", "✓")) else ("incoming" if joined else "unknown"),
            rect=(win_rect[0] + x_off, win_rect[1] + row_top, int(w * 0.40), max(40, row_bot - row_top)),
            source="winrt_ocr+opencv" if has_badge else "winrt_ocr",
        ))
    return rows, all_text


def inspect_whatsapp_state(*, open_if_closed: bool = True, filter_unread: bool = False) -> dict[str, Any]:
    """Inspect real WhatsApp Desktop chats, unread chats, unread message counts, and recent messages."""
    t0 = time.perf_counter()
    if open_if_closed:
        ready, rep, wa_wins = _ensure_whatsapp_window(timeout_s=15.0, focus=True)
    else:
        wa_wins = _find_whatsapp_windows()
        rep = wait_for_window_ready(
            "WhatsApp",
            process_names=("whatsapp.root.exe", "whatsapp.exe", "msedgewebview2.exe"),
            title_patterns=("whatsapp",),
            timeout_s=0.6,
            focus=False,
        )
        ready = rep.ready or bool(wa_wins)

    if not ready:
        return {
            "ok": False,
            "status": "unavailable",
            "error": getattr(rep, "error", "") or "WhatsApp Desktop window is not open or not responding.",
            "unread_chats_count": None,
            "unread_messages_total": None,
            "note": "WhatsApp Desktop is closed. Enable auto-launch (open_if_closed=True) or open WhatsApp first. Refusing to report 0 unread messages.",
        }

    if not wa_wins:
        wa_wins = _find_whatsapp_windows()
    title_unread_hint = _extract_title_unread_hint(wa_wins)
    hwnds = [int(w["hwnd"]) for w in wa_wins] if wa_wins else [int(rep.hwnd)]
    primary_win = wa_wins[0] if wa_wins else None
    win_rect = (
        (primary_win["rect"]["x"], primary_win["rect"]["y"], primary_win["rect"]["width"], primary_win["rect"]["height"])
        if primary_win
        else rep.rect
    )
    win_title = primary_win["title"] if primary_win else rep.title

    if open_if_closed:
        # Focus the outer shell (or primary window) so DWM brings WhatsApp fully to front
        root_w = next((w for w in wa_wins if "root" in str(w.get("process") or "").lower()), primary_win)
        focus_hwnd(int(root_w["hwnd"]) if root_w else int(rep.hwnd))
        time.sleep(0.45)
        if filter_unread:
            get_computer_use_engine().click_control_or_text("Unread")
            time.sleep(0.35)

    # Dynamic render poll (up to 6s on cold launch) until UIA or OCR sees actual chat content
    rows: list[WhatsAppChatRow] = []
    green_badges: list[dict[str, int]] = []
    sources_used: list[str] = []
    ocr_all_text = ""

    max_attempts = 4 if open_if_closed else 1
    for attempt in range(max_attempts):
        rows = _inspect_sidebar_uia(hwnds, win_rect)
        if rows and "uia" not in sources_used:
            sources_used.append("uia")

        win_bgr = _capture_window_bgr(win_rect) if (open_if_closed or (primary_win and primary_win.get("active"))) else None
        if win_bgr is not None:
            green_badges = _detect_green_unread_badges(win_bgr)
            if green_badges and "opencv_green_badges" not in sources_used:
                sources_used.append("opencv_green_badges")

            if rows and green_badges:
                wx, wy, _ww, _wh = win_rect
                for badge in green_badges:
                    abs_cy = wy + badge["cy"]
                    for row in rows:
                        _rx, ry, _rw, rh = row.rect
                        if ry - 10 <= abs_cy <= ry + rh + 10:
                            if not row.unread:
                                row.unread = True
                                row.source = "uia+opencv_badge"
                            break

            if not rows:
                ocr_rows, ocr_all_text = _parse_ocr_sidebar_rows(win_bgr, win_rect, green_badges)
                if ocr_rows:
                    rows = ocr_rows
                    if "winrt_ocr" not in sources_used:
                        sources_used.append("winrt_ocr")

        # Check login / QR prompt honestly
        low_ocr = ocr_all_text.lower()
        if any(cue in low_ocr for cue in _LOGIN_CUES):
            return {
                "ok": False,
                "status": "logged_out",
                "window_title": win_title,
                "unread_chats_count": None,
                "unread_messages_total": None,
                "note": "WhatsApp Desktop is showing the login/QR link screen. Please sign in first.",
            }

        if rows or green_badges:
            break
        if attempt + 1 < max_attempts:
            time.sleep(1.2)

    if title_unread_hint is not None and "window_title_badge" not in sources_used:
        sources_used.append("window_title_badge")

    if not rows and not green_badges and title_unread_hint is None:
        return {
            "ok": False,
            "status": "unreadable",
            "window_title": win_title,
            "unread_chats_count": None,
            "unread_messages_total": None,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "note": "WhatsApp Desktop is open, but neither UIA nor OCR exposed readable chat rows (it may be locked, loading, or occluded). Refusing to claim 0 unread messages.",
        }

    unread_rows = [r for r in rows if r.unread]
    visible_unread_chats = max(len(unread_rows), len(green_badges))
    unread_chats_count = title_unread_hint if (title_unread_hint is not None and title_unread_hint >= visible_unread_chats) else visible_unread_chats
    exact_counts = [r.unread_count for r in unread_rows if isinstance(r.unread_count, int)]
    all_counts_known = (
        len(unread_rows) > 0
        and len(exact_counts) == len(unread_rows)
        and len(unread_rows) >= unread_chats_count
    )
    unread_messages_total = sum(exact_counts) if exact_counts else None

    if title_unread_hint is not None and not rows:
        distinction = f"WhatsApp window title reports {title_unread_hint} unread chat(s), though individual chat rows were occluded/unfocused."
    elif all_counts_known:
        distinction = f"{unread_chats_count} unread chat(s), {unread_messages_total} total unread individual message(s) verified."
    elif unread_chats_count > 0:
        distinction = (
            f"{unread_chats_count} unread chat(s) detected"
            + (f" ({len(unread_rows)} visible in current viewport; title badge reports {title_unread_hint})." if title_unread_hint is not None else " (scroll or open Unread filter to inspect all individual message counts).")
        )
    else:
        distinction = "0 unread chats verified across visible sidebar rows."

    unread_dicts = [r.to_dict() for r in unread_rows]
    _reader_state.load(unread_dicts, reset_read=False)

    return {
        "ok": True,
        "status": "verified",
        "window_title": win_title,
        "sources": sources_used,
        "visible_chats_count": len(rows),
        "unread_chats_count": unread_chats_count,
        "visible_unread_chats_count": visible_unread_chats,
        "title_unread_hint": title_unread_hint,
        "unread_messages_total": unread_messages_total,
        "all_individual_counts_known": all_counts_known,
        "green_badges_detected": len(green_badges),
        "distinction_note": distinction,
        "unread_chats": unread_dicts,
        "recent_chats": [r.to_dict() for r in rows[:15]],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def open_and_verify_whatsapp_status(*, contact: str = "", action: str = "open") -> dict[str, Any]:
    """Open WhatsApp Status/Updates tab, VERIFY via real WinRT OCR, list contacts, navigate, or play/pause."""
    ready, rep, wa_wins = _ensure_whatsapp_window(timeout_s=12.0, focus=True)
    if not ready:
        return {"ok": False, "error": getattr(rep, "error", "") or "WhatsApp Desktop is not ready."}

    eng = get_computer_use_engine()
    if action == "next":
        res = eng.press_hotkey_safe(["right"])
        return {"ok": bool(res.get("ok")), "action": "next_status", "message": res.get("message", "")}
    if action == "previous":
        res = eng.press_hotkey_safe(["left"])
        return {"ok": bool(res.get("ok")), "action": "previous_status", "message": res.get("message", "")}
    if action in ("play", "pause", "play_pause"):
        res = eng.press_hotkey_safe(["space"])
        return {"ok": bool(res.get("ok")), "action": "play_pause_status", "message": res.get("message", "")}

    primary_win = wa_wins[0] if wa_wins else None
    win_rect = (
        (primary_win["rect"]["x"], primary_win["rect"]["y"], primary_win["rect"]["width"], primary_win["rect"]["height"])
        if primary_win
        else rep.rect
    )
    hwnds = [int(w["hwnd"]) for w in wa_wins] if wa_wins else [int(rep.hwnd)]

    clicked = False
    try:
        from pywinauto import Desktop
        desk = Desktop(backend="uia")
        for hw in hwnds:
            try:
                win = desk.window(handle=hw)
                for el in win.descendants()[:140]:
                    nm = (el.element_info.name or "").strip().lower()
                    if nm in ("status", "updates", "status updates") or nm.startswith("status"):
                        r = el.element_info.rectangle
                        if r.right - r.left >= 12 and r.left < win_rect[0] + 130:
                            eng.click_at((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0, description="WhatsApp Status tab")
                            clicked = True
                            break
            except Exception:
                continue
            if clicked:
                break
    except Exception:
        pass

    if not clicked:
        wx, wy, _ww, _wh = win_rect
        eng.click_at(wx + 28, wy + 132, description="WhatsApp left rail Status icon")

    time.sleep(0.55)

    verified_open = False
    status_contacts: list[str] = []
    win_bgr = _capture_window_bgr(win_rect)
    ocr_text_all = ""
    if win_bgr is not None:
        h, w = win_bgr.shape[:2]
        sidebar = win_bgr[int(h * 0.05) : int(h * 0.92), int(w * 0.04) : int(w * 0.45)]
        boxes = _run_winrt_ocr_lines(sidebar)
        lines = [b["text"].strip() for b in boxes if b["text"].strip()]
        ocr_text_all = " ".join(lines)
        low_all = ocr_text_all.lower()
        if any(tok in low_all for tok in ("status", "recent updates", "viewed updates", "my status", "recent")):
            verified_open = True
            for ln in lines:
                if ln.lower() not in ("status", "my status", "recent updates", "viewed updates", "recent", "viewed", "add status", "click to add status update") and not _TIME_RE.search(ln) and len(ln) >= 2:
                    if ln not in status_contacts:
                        status_contacts.append(ln)

    if not verified_open:
        return {
            "ok": False,
            "verified_status_open": False,
            "ocr_preview": ocr_text_all[:300],
            "error": "Clicked Status icon, but OCR could not verify that WhatsApp's Status view opened on screen.",
        }

    opened_contact = ""
    if contact and win_bgr is not None:
        h, w = win_bgr.shape[:2]
        sidebar = win_bgr[int(h * 0.05) : int(h * 0.92), int(w * 0.04) : int(w * 0.45)]
        boxes = _run_winrt_ocr_lines(sidebar)
        q = contact.lower()
        for b in boxes:
            if q in b["text"].lower():
                cx = win_rect[0] + int(w * 0.04) + b["x"] + b["w"] // 2
                cy = win_rect[1] + int(h * 0.05) + b["y"] + b["h"] // 2
                eng.click_at(cx, cy, description=f"Open status from {b['text']}")
                time.sleep(0.55)
                opened_contact = b["text"]
                break

    status_viewer_text = ""
    if opened_contact:
        after_bgr = _capture_window_bgr(win_rect)
        if after_bgr is not None:
            ah, aw = after_bgr.shape[:2]
            viewer = after_bgr[int(ah * 0.08) : int(ah * 0.92), int(aw * 0.35) : int(aw * 0.96)]
            v_boxes = _run_winrt_ocr_lines(viewer)
            status_viewer_text = " ".join(b["text"].strip() for b in v_boxes if b["text"].strip())[:500]

    return {
        "ok": True,
        "verified_status_open": True,
        "available_status_contacts": status_contacts[:20],
        "opened_contact": opened_contact,
        "status_viewer_text": status_viewer_text,
        "ocr_preview": ocr_text_all[:400],
    }


def inspect_whatsapp_calls(*, open_if_closed: bool = True) -> dict[str, Any]:
    """Open WhatsApp Calls tab, verify via WinRT OCR, and list recent & missed voice/video calls (Phase 8)."""
    if open_if_closed:
        ready, rep, wa_wins = _ensure_whatsapp_window(timeout_s=12.0, focus=True)
    else:
        wa_wins = _find_whatsapp_windows()
        rep = wait_for_window_ready("WhatsApp", process_names=("whatsapp.root.exe", "whatsapp.exe", "msedgewebview2.exe"), title_patterns=("whatsapp",), timeout_s=0.6, focus=False)
        ready = rep.ready or bool(wa_wins)

    if not ready:
        return {"ok": False, "status": "unavailable", "error": "WhatsApp Desktop is not open or not responding."}

    eng = get_computer_use_engine()
    primary_win = wa_wins[0] if wa_wins else None
    win_rect = (
        (primary_win["rect"]["x"], primary_win["rect"]["y"], primary_win["rect"]["width"], primary_win["rect"]["height"])
        if primary_win
        else rep.rect
    )
    hwnds = [int(w["hwnd"]) for w in wa_wins] if wa_wins else [int(rep.hwnd)]

    clicked = False
    try:
        from pywinauto import Desktop
        desk = Desktop(backend="uia")
        for hw in hwnds:
            try:
                win = desk.window(handle=hw)
                for el in win.descendants()[:140]:
                    nm = (el.element_info.name or "").strip().lower()
                    if nm in ("calls", "call history") or nm.startswith("calls"):
                        r = el.element_info.rectangle
                        if r.right - r.left >= 12 and r.left < win_rect[0] + 130:
                            eng.click_at((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0, description="WhatsApp Calls tab")
                            clicked = True
                            break
            except Exception:
                continue
            if clicked:
                break
    except Exception:
        pass

    if not clicked:
        wx, wy, _ww, _wh = win_rect
        eng.click_at(wx + 28, wy + 180, description="WhatsApp left rail Calls icon")

    time.sleep(0.55)
    win_bgr = _capture_window_bgr(win_rect)
    if win_bgr is None:
        return {"ok": False, "error": "Could not capture WhatsApp window for Calls inspection."}

    h, w = win_bgr.shape[:2]
    sidebar = win_bgr[int(h * 0.05) : int(h * 0.94), int(w * 0.04) : int(w * 0.45)]
    boxes = _run_winrt_ocr_lines(sidebar)
    lines = [b["text"].strip() for b in boxes if b["text"].strip()]
    joined = " ".join(lines)
    if not any(k in joined.lower() for k in ("calls", "recent", "missed", "incoming", "outgoing", "call link")):
        return {"ok": False, "verified_calls_open": False, "ocr_preview": joined[:300], "error": "Could not verify WhatsApp Calls view opened."}

    missed: list[dict[str, str]] = []
    recent: list[str] = []
    for idx, ln in enumerate(lines):
        low = ln.lower()
        if "missed" in low:
            caller = lines[idx - 1] if idx > 0 else "Unknown"
            call_kind = "video" if "video" in low else "voice"
            missed.append({"caller": caller, "detail": ln, "type": call_kind})
        elif low not in ("calls", "recent", "favorites", "create call link") and len(ln) >= 2:
            recent.append(ln)

    return {
        "ok": True,
        "verified_calls_open": True,
        "missed_calls_count": len(missed),
        "missed_calls": missed[:20],
        "recent_call_entries": recent[:25],
    }
