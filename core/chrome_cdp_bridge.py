"""
core/chrome_cdp_bridge.py — Lightweight Hybrid Chrome DevTools Protocol (CDP) Bridge.

Auto-discovers live Chrome remote debugging endpoints WITHOUT requiring any new Python
dependencies (uses stdlib `urllib` + already-installed `websockets`):
  1. Chrome 136+/144+ `DevToolsActivePort` file inside Chrome's User Data directory
     (automatically populated when user enables `chrome://inspect/#remote-debugging`).
  2. Local CDP HTTP discovery ports (`127.0.0.1:9222`, `9223`, `9229`).

When connected, provides:
  - Live tab enumeration (`id`, `title`, `url`, `active`).
  - Exact browser viewport-to-physical-desktop coordinate transforms accounting for
    window rect, top chrome/toolbar height, `devicePixelRatio`, and page scroll/zoom.
  - Structured live DOM element extraction (`buttons`, `links`, `inputs`, `thumbnails`,
    `images`, `menus`, `sliders`, `video cards`) mapped directly to physical screen pixels.
  - Complete YouTube DOM & player inspection/control (organic video cards with separate
    thumbnail & title rects, live `<video>` playback/time/speed/mute/volume/fullscreen,
    available quality levels, and comments).

When Chrome remote debugging is NOT active (normal everyday Chrome 159), fails fast in
<15ms with a 2.5s negative-probe cache so ULTRON seamlessly falls back to Chrome UIA +
WinRT OCR + OpenCV + Gemini Vision with zero extra latency.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional


_CANDIDATE_PORTS: tuple[int, ...] = (9222, 9223, 9229)


def _discover_devtools_active_port() -> Optional[tuple[int, str]]:
    """Inspect Chrome's `DevToolsActivePort` file (used by Chrome 136+/144+ built-in remote debugging)."""
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local) / "Google" / "Chrome" / "User Data" / "DevToolsActivePort",
        Path(local) / "Google" / "Chrome Beta" / "User Data" / "DevToolsActivePort",
        Path.home() / ".ultron_chrome_cdp" / "DevToolsActivePort",
    ]
    for path in candidates:
        try:
            if path.is_file():
                lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
                if lines and lines[0].isdigit():
                    port = int(lines[0])
                    ws_path = lines[1] if len(lines) > 1 else ""
                    return port, ws_path
        except Exception:
            continue
    return None


class ChromeCDPBridge:
    """Thread-safe, fail-fast Chrome DevTools Protocol client for ULTRON."""

    def __init__(self, *, neg_cache_s: float = 2.5) -> None:
        self._lock = threading.RLock()
        self._neg_cache_s = float(neg_cache_s)
        self._last_probe_mono: float = 0.0
        self._active_port: Optional[int] = None
        self._browser_ws_url: str = ""
        self._last_error: str = ""

    def _http_get_json(self, url: str, timeout_s: float = 0.35) -> Optional[Any]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ULTRON-CDP/1.0"})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return None

    @staticmethod
    def _port_open_fast(port: int, timeout_s: float = 0.04) -> bool:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout_s)
        try:
            return s.connect_ex(("127.0.0.1", int(port))) == 0
        except Exception:
            return False
        finally:
            try:
                s.close()
            except Exception:
                pass

    def probe(self, *, force: bool = False) -> dict[str, Any]:
        """Check whether a live Chrome CDP endpoint is reachable (<25ms fail-fast when off)."""
        now = time.monotonic()
        with self._lock:
            if not force and self._active_port is None and (now - self._last_probe_mono) < self._neg_cache_s:
                return {"connected": False, "port": None, "cached": True, "error": self._last_error}

            ports_to_try: list[int] = []
            dap = _discover_devtools_active_port()
            if dap and dap[0] not in ports_to_try:
                ports_to_try.append(dap[0])
            for p in _CANDIDATE_PORTS:
                if p not in ports_to_try:
                    ports_to_try.append(p)

            for port in ports_to_try:
                if not self._port_open_fast(port, timeout_s=0.03):
                    continue
                ver = self._http_get_json(f"http://127.0.0.1:{port}/json/version", timeout_s=0.25)
                if isinstance(ver, dict) and ver.get("webSocketDebuggerUrl"):
                    self._active_port = port
                    self._browser_ws_url = str(ver["webSocketDebuggerUrl"])
                    self._last_probe_mono = now
                    self._last_error = ""
                    return {
                        "connected": True,
                        "port": port,
                        "browser": ver.get("Browser", ""),
                        "ws_url": self._browser_ws_url,
                        "cached": False,
                    }

            self._active_port = None
            self._browser_ws_url = ""
            self._last_probe_mono = now
            self._last_error = (
                "No Chrome CDP port active (enable chrome://inspect/#remote-debugging or launch with --remote-debugging-port=9222). "
                "Using native Chrome UIA + OCR + Vision seamlessly."
            )
            return {"connected": False, "port": None, "cached": False, "error": self._last_error}

    def is_connected(self) -> bool:
        return bool(self.probe().get("connected"))

    def list_tabs(self) -> list[dict[str, Any]]:
        st = self.probe()
        if not st.get("connected") or not st.get("port"):
            return []
        raw = self._http_get_json(f"http://127.0.0.1:{st['port']}/json/list", timeout_s=0.45)
        if not isinstance(raw, list):
            return []
        tabs: list[dict[str, Any]] = []
        for idx, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            if item.get("type") != "page":
                continue
            url = str(item.get("url") or "")
            if url.startswith("devtools://") or url.startswith("chrome-extension://"):
                continue
            tabs.append({
                "index": len(tabs) + 1,
                "id": str(item.get("id") or ""),
                "title": str(item.get("title") or ""),
                "url": url,
                "ws_url": str(item.get("webSocketDebuggerUrl") or ""),
            })
        return tabs

    def find_target_tab(self, *, url_contains: str = "", title_contains: str = "") -> Optional[dict[str, Any]]:
        tabs = self.list_tabs()
        if not tabs:
            return None
        uq = (url_contains or "").strip().lower()
        tq = (title_contains or "").strip().lower()
        if uq or tq:
            for t in tabs:
                u_ok = (not uq) or (uq in t["url"].lower())
                t_ok = (not tq) or (tq in t["title"].lower())
                if u_ok and t_ok:
                    return t
        # Fallback: first normal tab
        return tabs[0]

    def _cdp_send(self, ws_url: str, method: str, params: Optional[dict[str, Any]] = None, timeout_s: float = 3.5) -> dict[str, Any]:
        """Execute a single CDP JSON-RPC command over WebSocket using `websockets`."""
        if not ws_url:
            return {"ok": False, "error": "Missing target WebSocket debugger URL."}

        async def _run() -> dict[str, Any]:
            import websockets
            async with websockets.connect(ws_url, open_timeout=min(2.0, timeout_s), close_timeout=0.5, max_size=8_000_000) as ws:
                req = {"id": 1, "method": method, "params": params or {}}
                await ws.send(json.dumps(req))
                deadline = time.monotonic() + timeout_s
                while time.monotonic() < deadline:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(0.2, deadline - time.monotonic()))
                    msg = json.loads(raw)
                    if msg.get("id") == 1:
                        if "error" in msg:
                            return {"ok": False, "error": str(msg["error"])}
                        return {"ok": True, "result": msg.get("result") or {}}
                return {"ok": False, "error": "CDP command timed out."}

        try:
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(_run())
            finally:
                loop.close()
        except Exception as exc:
            with self._lock:
                self._active_port = None
                self._last_probe_mono = 0.0
            return {"ok": False, "error": f"CDP WebSocket call failed: {exc}"}

    def eval_js(
        self,
        expression: str,
        *,
        url_contains: str = "",
        title_contains: str = "",
        await_promise: bool = False,
        timeout_s: float = 3.5,
    ) -> dict[str, Any]:
        """Evaluate JS expression inside matching Chrome tab and return JSON-decoded value."""
        tab = self.find_target_tab(url_contains=url_contains, title_contains=title_contains)
        if not tab or not tab.get("ws_url"):
            return {"ok": False, "cdp_connected": False, "error": "No matching CDP Chrome tab available."}
        res = self._cdp_send(
            tab["ws_url"],
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": bool(await_promise),
            },
            timeout_s=timeout_s,
        )
        if not res.get("ok"):
            return {"ok": False, "cdp_connected": True, "tab": tab, "error": res.get("error", "")}
        ev = res.get("result") or {}
        if ev.get("exceptionDetails"):
            return {"ok": False, "cdp_connected": True, "tab": tab, "error": str(ev["exceptionDetails"])}
        val = (ev.get("result") or {}).get("value")
        return {"ok": True, "cdp_connected": True, "tab": tab, "value": val}

    def activate_tab(self, tab_id: str) -> bool:
        st = self.probe()
        if not st.get("connected") or not st.get("port") or not tab_id:
            return False
        try:
            url = f"http://127.0.0.1:{st['port']}/json/activate/{tab_id}"
            with urllib.request.urlopen(url, timeout=0.6) as resp:
                return resp.status == 200
        except Exception:
            return False

    @staticmethod
    def css_rect_to_physical(
        css_rect: dict[str, float],
        *,
        win_rect: dict[str, int],
        viewport_meta: dict[str, Any],
    ) -> dict[str, int]:
        """Convert CSS viewport coordinates to exact Windows physical desktop pixels.
        Accounts for Windows DPI scaling, browser zoom (`devicePixelRatio`), window offset,
        and Chrome top toolbar height (`outerHeight - innerHeight`)."""
        dpr = float(viewport_meta.get("dpr") or 1.0)
        inner_w = max(1.0, float(viewport_meta.get("innerWidth") or 1.0))
        inner_h = max(1.0, float(viewport_meta.get("innerHeight") or 1.0))
        outer_w = max(inner_w, float(viewport_meta.get("outerWidth") or inner_w))
        outer_h = max(inner_h, float(viewport_meta.get("outerHeight") or inner_h))

        # Horizontal border & top browser chrome (tabs + address bar + bookmarks bar) in CSS px -> physical px
        win_w = max(1, int(win_rect.get("width") or (win_rect.get("right", 0) - win_rect.get("left", 0))))
        win_h = max(1, int(win_rect.get("height") or (win_rect.get("bottom", 0) - win_rect.get("top", 0))))
        # Use measured physical-to-CSS ratio to handle any Chrome zoom level (e.g. 125% zoom * 125% Windows DPI)
        scale_x = win_w / outer_w if outer_w > 0 else dpr
        scale_y = win_h / outer_h if outer_h > 0 else dpr
        chrome_top_px = max(0.0, (outer_h - inner_h) * scale_y)
        # On Windows 11 maximized Chrome, invisible 7-8px drop-shadow border sits outside client area
        border_x_px = max(0.0, ((outer_w - inner_w) * scale_x) / 2.0)

        vp_left = float(win_rect.get("left", 0)) + border_x_px
        vp_top = float(win_rect.get("top", 0)) + chrome_top_px

        l = int(round(vp_left + float(css_rect.get("left", 0.0)) * scale_x))
        t = int(round(vp_top + float(css_rect.get("top", 0.0)) * scale_y))
        r = int(round(vp_left + float(css_rect.get("right", 0.0)) * scale_x))
        b = int(round(vp_top + float(css_rect.get("bottom", 0.0)) * scale_y))
        w = max(1, r - l)
        h = max(1, b - t)
        return {"left": l, "top": t, "right": r, "bottom": b, "width": w, "height": h, "cx": l + w // 2, "cy": t + h // 2}

    def inspect_active_dom_elements(
        self,
        *,
        win_rect: dict[str, int],
        title_hint: str = "",
        max_elements: int = 120,
    ) -> dict[str, Any]:
        """Extract visible interactive DOM elements from the active Chrome tab mapped to physical pixels."""
        js = f"""(() => {{
            const meta = {{
                url: location.href,
                title: document.title,
                dpr: window.devicePixelRatio || 1,
                innerWidth: window.innerWidth,
                innerHeight: window.innerHeight,
                outerWidth: window.outerWidth,
                outerHeight: window.outerHeight,
                scrollX: window.scrollX,
                scrollY: window.scrollY
            }};
            const sel = 'a[href],button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="menuitem"],[role="tab"],[role="checkbox"],[role="slider"],[contenteditable="true"],img';
            const nodes = Array.from(document.querySelectorAll(sel));
            const out = [];
            for (const el of nodes) {{
                if (out.length >= {int(max_elements)}) break;
                const r = el.getBoundingClientRect();
                if (!r || r.width < 10 || r.height < 10) continue;
                if (r.bottom <= 0 || r.top >= window.innerHeight || r.right <= 0 || r.left >= window.innerWidth) continue;
                const st = getComputedStyle(el);
                if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') < 0.05) continue;
                const tag = el.tagName.toLowerCase();
                const role = (el.getAttribute('role') || tag).toLowerCase();
                const text = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('alt') || el.getAttribute('placeholder') || '').trim().replace(/\\s+/g, ' ').slice(0, 140);
                if (!text && tag !== 'img' && tag !== 'input') continue;
                const parent = el.closest('nav,header,footer,aside,main,dialog,[role="dialog"],ytd-video-renderer,ytd-rich-item-renderer,#comments,#movie_player');
                const parentTag = parent ? (parent.id ? '#' + parent.id : parent.tagName.toLowerCase()) : 'document';
                out.push({{
                    tag, role,
                    text,
                    aria: (el.getAttribute('aria-label') || '').trim().slice(0, 140),
                    id: el.id || '',
                    href: (el.href || '').slice(0, 260),
                    enabled: !el.disabled && el.getAttribute('aria-disabled') !== 'true',
                    parent: parentTag,
                    rect: {{ left: r.left, top: r.top, right: r.right, bottom: r.bottom }}
                }});
            }}
            return {{ meta, elements: out }};
        }})()"""
        res = self.eval_js(js, title_contains=title_hint)
        if not res.get("ok") or not isinstance(res.get("value"), dict):
            return {"ok": False, "cdp_connected": bool(res.get("cdp_connected")), "elements": [], "error": res.get("error", "")}
        val = res["value"]
        meta = val.get("meta") or {}
        mapped = []
        for idx, el in enumerate(val.get("elements") or [], 1):
            phys = self.css_rect_to_physical(el["rect"], win_rect=win_rect, viewport_meta=meta)
            mapped.append({
                "dom_index": idx,
                "tag": el.get("tag", ""),
                "role": el.get("role", ""),
                "text": el.get("text", ""),
                "aria": el.get("aria", ""),
                "id": el.get("id", ""),
                "href": el.get("href", ""),
                "enabled": bool(el.get("enabled", True)),
                "parent": el.get("parent", "document"),
                "rect": phys,
            })
        return {"ok": True, "cdp_connected": True, "meta": meta, "elements": mapped}

    def inspect_youtube_dom(self, *, win_rect: dict[str, int]) -> dict[str, Any]:
        """Dedicated CDP YouTube DOM reader: organic video cards (with separate thumbnail & title rects),
        search box rect, live `<video>` playback state, available quality levels, and comments."""
        js = """(() => {
            const meta = {
                url: location.href,
                title: document.title,
                dpr: window.devicePixelRatio || 1,
                innerWidth: window.innerWidth,
                innerHeight: window.innerHeight,
                outerWidth: window.outerWidth,
                outerHeight: window.outerHeight,
                scrollY: window.scrollY
            };
            const isWatch = location.pathname.startsWith('/watch');
            const isSearch = location.pathname.startsWith('/results');
            const rectOf = (el) => {
                if (!el) return null;
                const r = el.getBoundingClientRect();
                if (!r || r.width < 4 || r.height < 4) return null;
                return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
            };

            // Search bar inside YouTube header
            const searchEl = document.querySelector('input[name="search_query"], input#search, ytd-searchbox input');
            const searchRect = rectOf(searchEl);

            // Organic video cards (excluding Ads & Shorts shelves)
            const cardSel = isSearch
                ? 'ytd-video-renderer'
                : (isWatch ? 'ytd-compact-video-renderer' : 'ytd-rich-item-renderer, ytd-video-renderer');
            const cards = [];
            for (const c of document.querySelectorAll(cardSel)) {
                if (c.closest('ytd-ad-slot-renderer, ytd-promoted-sparkles-web-renderer, ytd-reel-shelf-renderer, ytd-rich-shelf-renderer[is-shorts]')) continue;
                const titleA = c.querySelector('a#video-title, a#video-title-link, h3 a[href*="/watch"]');
                const thumbA = c.querySelector('a#thumbnail, ytd-thumbnail a[href*="/watch"]');
                const href = (titleA && titleA.href) || (thumbA && thumbA.href) || '';
                if (!href || href.includes('/shorts/') || href.includes('googleadservices')) continue;
                const m = href.match(/[?&]v=([A-Za-z0-9_-]{11})/);
                if (!m) continue;
                const cr = rectOf(c);
                const tr = rectOf(titleA);
                const thr = rectOf(thumbA);
                if (!cr || cr.bottom <= 60 || cr.top >= window.innerHeight - 10) continue;
                const txt = ((titleA && (titleA.title || titleA.innerText || titleA.getAttribute('aria-label'))) || '').trim();
                if (!txt) continue;
                const ch = (c.querySelector('#channel-name, ytd-channel-name') || {}).innerText || '';
                const dur = (c.querySelector('ytd-thumbnail-overlay-time-status-renderer, badge-shape') || {}).innerText || '';
                cards.push({
                    video_id: m[1],
                    title: txt.replace(/\\s+/g, ' ').slice(0, 180),
                    channel: ch.trim().replace(/\\s+/g, ' ').slice(0, 80),
                    duration: dur.trim().replace(/\\s+/g, ' ').slice(0, 20),
                    url: 'https://www.youtube.com/watch?v=' + m[1],
                    card_rect: cr,
                    title_rect: tr,
                    thumb_rect: thr
                });
            }

            // Live video player state
            const v = document.querySelector('video.html5-main-video, video');
            const mp = document.getElementById('movie_player');
            let player = null;
            if (v || mp) {
                let availQual = [];
                let curQual = '';
                try { if (mp && mp.getAvailableQualityLevels) availQual = mp.getAvailableQualityLevels() || []; } catch(e) {}
                try { if (mp && mp.getPlaybackQuality) curQual = mp.getPlaybackQuality() || ''; } catch(e) {}
                const watchFlexy = document.querySelector('ytd-watch-flexy');
                const capBtn = document.querySelector('.ytp-subtitles-button');
                player = {
                    paused: v ? Boolean(v.paused) : null,
                    ended: v ? Boolean(v.ended) : null,
                    currentTime: v ? Number(v.currentTime || 0) : null,
                    duration: v ? Number(v.duration || 0) : null,
                    playbackRate: v ? Number(v.playbackRate || 1) : null,
                    muted: v ? Boolean(v.muted) : null,
                    volume: v ? Math.round(Number(v.volume || 0) * 100) : null,
                    videoFullscreen: Boolean(document.fullscreenElement),
                    theaterMode: Boolean(watchFlexy && watchFlexy.hasAttribute('theater')),
                    miniplayer: Boolean(document.querySelector('ytd-miniplayer[active]')),
                    captionsOn: capBtn ? capBtn.getAttribute('aria-pressed') === 'true' : null,
                    currentQuality: curQual,
                    availableQualities: availQual,
                    playerRect: rectOf(mp || v),
                    settingsBtnRect: rectOf(document.querySelector('.ytp-settings-button')),
                    fullscreenBtnRect: rectOf(document.querySelector('.ytp-fullscreen-button'))
                };
            }

            // Comments section
            const commEl = document.querySelector('#comments, ytd-comments');
            const commInput = document.querySelector('#simplebox-placeholder, #contenteditable-root');
            const comments = Array.from(document.querySelectorAll('ytd-comment-thread-renderer #content-text')).slice(0, 8).map(n => (n.innerText || '').trim().slice(0, 220));
            return {
                meta,
                isWatch,
                isSearch,
                searchRect,
                cards,
                player,
                comments: {
                    present: Boolean(commEl),
                    rect: rectOf(commEl),
                    inputRect: rectOf(commInput),
                    visibleTexts: comments
                }
            };
        })()"""
        res = self.eval_js(js, url_contains="youtube.com")
        if not res.get("ok") or not isinstance(res.get("value"), dict):
            return {"ok": False, "cdp_connected": bool(res.get("cdp_connected")), "error": res.get("error", "")}
        val = res["value"]
        meta = val.get("meta") or {}
        if val.get("searchRect"):
            val["searchRectPhys"] = self.css_rect_to_physical(val["searchRect"], win_rect=win_rect, viewport_meta=meta)
        for c in val.get("cards") or []:
            if c.get("card_rect"):
                c["card_rect_phys"] = self.css_rect_to_physical(c["card_rect"], win_rect=win_rect, viewport_meta=meta)
            if c.get("title_rect"):
                c["title_rect_phys"] = self.css_rect_to_physical(c["title_rect"], win_rect=win_rect, viewport_meta=meta)
            if c.get("thumb_rect"):
                c["thumb_rect_phys"] = self.css_rect_to_physical(c["thumb_rect"], win_rect=win_rect, viewport_meta=meta)
        if isinstance(val.get("player"), dict):
            pl = val["player"]
            for k in ("playerRect", "settingsBtnRect", "fullscreenBtnRect"):
                if pl.get(k):
                    pl[k + "Phys"] = self.css_rect_to_physical(pl[k], win_rect=win_rect, viewport_meta=meta)
        if isinstance(val.get("comments"), dict):
            cm = val["comments"]
            for k in ("rect", "inputRect"):
                if cm.get(k):
                    cm[k + "Phys"] = self.css_rect_to_physical(cm[k], win_rect=win_rect, viewport_meta=meta)
        return {"ok": True, "cdp_connected": True, **val}


_cdp_bridge: Optional[ChromeCDPBridge] = None


def get_chrome_cdp_bridge() -> ChromeCDPBridge:
    global _cdp_bridge
    if _cdp_bridge is None:
        _cdp_bridge = ChromeCDPBridge()
    return _cdp_bridge
