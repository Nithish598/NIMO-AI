"""
actions/smart_media.py — ULTRON Unified Smart Media & Information Center Action.
Auto-discovered by core/action_loader.py.

Routes photos, info/news, videos, and music INSIDE the existing ULTRON UI panel
by default, and ONLY opens Google Chrome when the user explicitly requests Chrome
or an external browser.

Supports Tamil, Tanglish, English, Hindi, and Telugu natural requests.
"""
from __future__ import annotations

import threading
import webbrowser
from urllib.parse import quote_plus

from core.smart_media_engine import (
    resolve_video_streams,
    search_images,
    search_info_and_news,
    search_music,
    search_videos,
)


def _wants_external_browser(destination: str, query: str) -> bool:
    d = (destination or "").strip().lower()
    if d in ("chrome", "browser", "external", "web", "google_chrome"):
        return True
    q = (query or "").lower()
    return any(k in q for k in ("in chrome", "on chrome", "in browser", "on browser", "chrome-la", "chrome la"))


def _clean_external_query(query: str) -> str:
    import re
    s = re.sub(r"\b(?:in|on)\s+(?:chrome|browser)\b", "", query or "", flags=re.I)
    s = re.sub(r"\bchrome[-\s]*la\b", "", s, flags=re.I)
    return s.strip() or (query or "").strip()


def smart_media(parameters: dict = None, player=None, **kwargs) -> str:
    params = parameters or {}
    action = str(params.get("action") or "info").lower().strip()
    query = str(params.get("query") or params.get("source") or "").strip()
    destination = str(params.get("destination") or "internal").lower().strip()
    auto_play = bool(params.get("auto_play", True))

    # Auto-promote misrouted 'music' -> 'play_video' when user explicitly asked for a video song!
    _ql = query.lower()
    if action == "music" and any(k in _ql for k in ("video", "வீடியோ", "4k", "hd video", "trailer", "clip")):
        if "audio only" not in _ql and "mp3 only" not in _ql:
            action = "play_video"

    if action in ("close", "stop", "hide", "dismiss"):
        if player:
            if hasattr(player, "stop_music"):
                player.stop_music()
            if hasattr(player, "stop_video"):
                player.stop_video()
        return "Stopped media playback."

    if not query:
        return "Please clarify what you want me to search, show, or play."

    # ── Explicit external Chrome destination ONLY when requested ─────────────
    if _wants_external_browser(destination, query):
        clean_q = _clean_external_query(query)
        from actions.browser_control import browser_control
        if action == "images":
            url = f"https://www.google.com/search?tbm=isch&q={quote_plus(clean_q)}"
            return browser_control({"action": "go_to", "browser": "chrome", "url": url}, player=player)
        if action in ("videos", "play_video"):
            url = f"https://www.youtube.com/results?search_query={quote_plus(clean_q)}"
            return browser_control({"action": "go_to", "browser": "chrome", "url": url}, player=player)
        if action == "news":
            url = f"https://news.google.com/search?q={quote_plus(clean_q)}"
            return browser_control({"action": "go_to", "browser": "chrome", "url": url}, player=player)
        return browser_control({"action": "search", "browser": "chrome", "query": clean_q, "engine": "google"}, player=player)

    # ── Internal ULTRON Unified Smart Media & Information Center (DEFAULT) ───
    if player and hasattr(player, "show_media_loading"):
        label_map = {
            "images": f"Searching photos of '{query}'…",
            "info": f"Researching '{query}'…",
            "news": f"Fetching latest news on '{query}'…",
            "videos": f"Searching videos for '{query}'…",
            "play_video": f"Loading video '{query}' inside ULTRON…",
            "music": f"Searching music for '{query}'…",
            "search": f"Searching '{query}'…",
        }
        player.show_media_loading(label_map.get(action, f"Searching '{query}'…"))

    if action == "images":
        res = search_images(query, max_results=12)
        items = res.get("items") or []
        if player and hasattr(player, "show_images"):
            player.show_images(query, items, error=res.get("error", ""))
        if not items:
            return f"No real photographs found for '{query}' inside ULTRON ({res.get('error') or 'empty results'})."
        return f"Displayed {len(items)} real photographs of '{query}' inside ULTRON's image gallery. Click any photo to preview or download."

    if action in ("info", "news", "search"):
        mode = "news" if action == "news" else "info"
        res = search_info_and_news(query, mode=mode)
        title = f"{'LATEST NEWS' if mode == 'news' else 'INFO'} — {query}"
        if player and hasattr(player, "show_info"):
            player.show_info(title, res)
        summary = res.get("summary") or ""
        n_art = len(res.get("articles") or [])
        n_img = len(res.get("images") or [])
        if not summary and not n_art:
            return f"Could not find verified {mode} results for '{query}'."
        return (
            f"Displayed {mode} card inside ULTRON for '{query}' "
            f"({n_art} sources, {n_img} photos, status={res.get('status')}). "
            f"Summary: {summary[:420]}"
        )

    if action == "videos":
        res = search_videos(query, max_results=8)
        items = res.get("items") or []
        if player and hasattr(player, "show_videos"):
            player.show_videos(query, items, error=res.get("error", ""))
        if not items:
            return f"No playable videos found for '{query}' ({res.get('error') or 'empty'})."
        return f"Displayed {len(items)} video results for '{query}' inside ULTRON. Click 'PLAY IN ULTRON' on any video to watch directly."

    if action == "play_video":
        from actions.video_player import QUALITY_LABELS, parse_requested_quality
        req_h = parse_requested_quality(str(params.get("quality") or query))
        # Clean trailing quality qualifiers like 'at 4k' / 'in 4k' / '4k la' so YouTube finds the official upload
        import re as _re
        clean_q = _re.sub(r"\b(?:at|in|on)\s+(?:2160p?|4k|uhd|1440p?|2k|1080p?|720p?|480p?|360p?)\b", "", query, flags=_re.I).strip()
        clean_q = _re.sub(r"\b(?:2160p?|4k|uhd|1440p?|2k|1080p?|720p?|480p?|360p?)[-\s]*la\b", "", clean_q, flags=_re.I).strip()
        base_q = clean_q or query
        vid_q = base_q if any(k in base_q.lower() for k in ("video", "trailer", "clip", "hd")) else f"{base_q} video"
        res = search_videos(vid_q, max_results=6)
        items = res.get("items") or []
        if player and hasattr(player, "show_videos") and items:
            player.show_videos(query, items, error="")
        # Try top matches in order so a single unavailable/restricted result never fails playback
        candidates = [it["url"] for it in items[:3] if it.get("url")] or [vid_q]
        v_url = a_url = title = err = ""
        for cand_url in candidates:
            v_url, a_url, title, err = resolve_video_streams(cand_url, preferred_height=req_h)
            if v_url:
                break
        if v_url and player and hasattr(player, "show_video"):
            player.show_video(v_url, title or query, muted=False, audio_source=a_url)
            q_note = f" in {QUALITY_LABELS.get(req_h, f'{req_h}p')}" if req_h else ""
            return f"Playing video '{title or query}'{q_note} inside ULTRON."
        return f"Displayed video results inside ULTRON, but direct embedded playback was unavailable: {err}."

    if action == "music":
        res = search_music(query, max_results=6)
        items = res.get("items") or []
        if player and hasattr(player, "show_music"):
            player.show_music(query, items, auto_play=auto_play, error=res.get("error", ""))
        if not items:
            return f"No playable songs found for '{query}' ({res.get('error') or 'empty'})."
        top = items[0]["title"]
        return f"Loaded {len(items)} songs matching '{query}' inside ULTRON's Mini Music Player. Playing '{top}' (you can pick another track from the list)."

    return f"Unknown smart_media action '{action}'. Use: images | info | news | videos | play_video | music | search | close."


TOOL = {
    "name": "smart_media",
    "description": (
        "ULTRON Unified Smart Media & Information Center. "
        "Use by DEFAULT (destination='internal') whenever the user asks for: "
        "photos/images ('Show me Thalapathy Vijay photos', 'Iron Man images'), "
        "info/biography ('Tell me about Thalapathy Vijay'), "
        "latest news ('Show me the latest Vijay news'), "
        "videos ('Search technology videos', 'Play Thalapathy video song', 'Play this video inside ULTRON' -> use action='play_video' whenever the user says 'video' or 'video song'!), "
        "or audio-only music ('Play a Thalapathy audio song' -> action='music' ONLY when user did NOT ask for a video). "
        "All results display INSIDE ULTRON without opening Chrome. "
        "Set destination='chrome' ONLY when the user explicitly asks to open/search/play in Chrome or an external browser."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "images | info | news | videos | play_video | music | search | close"
            },
            "query": {
                "type": "STRING",
                "description": "Search topic, person, song name, artist, or video query"
            },
            "destination": {
                "type": "STRING",
                "description": "'internal' (DEFAULT — display inside ULTRON) or 'chrome' (ONLY if user explicitly says Chrome/browser)"
            },
            "quality": {
                "type": "STRING",
                "description": "Optional video resolution for play_video: 'auto', '360p', '480p', '720p', '1080p', '1440p', or '4K'."
            },
            "auto_play": {
                "type": "BOOLEAN",
                "description": "For music: automatically start top match while showing alternate matches (default: true)"
            }
        },
        "required": ["action", "query"]
    },
    "handler": smart_media,
}
