"""
core/smart_media_engine.py — Unified Search, Image, News, Video & Music Backend for ULTRON.

Reuses existing project integrations:
  - core/web_intelligence.py (verified multi-source news & info retrieval)
  - actions/video_player.py:_resolve_youtube (yt-dlp audio/video stream resolver)
  - core/app_registry.py:get_known_folder (OneDrive-aware Pictures folder for downloads)
  - ddgs (real image & video search — NEVER fabricates fake news or random AI images)
"""
from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import requests

_CACHE_DIR = Path(__file__).resolve().parent.parent / "memory" / "media_cache"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9,ta;q=0.8",
}

_MEM_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL_S = 600.0  # 10 minutes
_CACHE_MAX_FILES = 80
_CACHE_MAX_BYTES = 12 * 1024 * 1024  # 12 MB disk cap
_CACHE_MAX_AGE_S = 7 * 86400  # 7 days
_LAST_PRUNE_TS = 0.0

# Shared HTTP session with connection pooling (faster + avoids socket leaks)
_HTTP = requests.Session()
_HTTP.headers.update(_HEADERS)


def _format_verification(raw: Any) -> str:
    """Convert web_intelligence verification dict/str into a clean human-readable badge."""
    if not raw:
        return ""
    if isinstance(raw, dict):
        parts: list[str] = []
        if raw.get("confirmed"):
            parts.append("Confirmed")
        if raw.get("corroborated_top"):
            parts.append("Corroborated")
        if raw.get("official_present"):
            parts.append("Official Source")
        newest = str(raw.get("newest_date") or "").strip()
        if newest:
            parts.append(f"Latest: {newest}")
        return " • ".join(parts) if parts else "Verified sources"
    s = str(raw).strip()
    if s.startswith("{") and s.endswith("}"):
        return "Verified sources"
    return s


def prune_media_cache(
    max_files: int = _CACHE_MAX_FILES,
    max_bytes: int = _CACHE_MAX_BYTES,
    max_age_s: float = _CACHE_MAX_AGE_S,
) -> int:
    """Evict expired/oldest thumbnail cache files so disk/RAM never balloons."""
    removed = 0
    try:
        if not _CACHE_DIR.exists():
            return 0
        now = time.time()
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for p in _CACHE_DIR.iterdir():
            if not p.is_file():
                continue
            try:
                st = p.stat()
                if (now - st.st_mtime) > max_age_s:
                    p.unlink(missing_ok=True)
                    removed += 1
                    continue
                entries.append((st.st_mtime, st.st_size, p))
                total += st.st_size
            except Exception:
                pass
        # Evict oldest first if over file count or byte cap
        entries.sort(key=lambda t: t[0])
        while entries and (len(entries) > max_files or total > max_bytes):
            _mt, sz, path = entries.pop(0)
            try:
                path.unlink(missing_ok=True)
                total -= sz
                removed += 1
            except Exception:
                pass
    except Exception:
        pass
    return removed


def _cache_get(key: str):
    now = time.time()
    with _CACHE_LOCK:
        entry = _MEM_CACHE.get(key)
        if entry and (now - entry[0]) < _CACHE_TTL_S:
            return entry[1]
    return None


def _cache_set(key: str, val: Any) -> None:
    with _CACHE_LOCK:
        _MEM_CACHE[key] = (time.time(), val)
        if len(_MEM_CACHE) > 80:
            oldest = sorted(_MEM_CACHE.items(), key=lambda kv: kv[1][0])[:20]
            for k, _ in oldest:
                _MEM_CACHE.pop(k, None)


def _domain_name(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _fmt_duration(sec: Any) -> str:
    try:
        s = int(float(sec))
    except Exception:
        return ""
    if s <= 0:
        return ""
    m, r = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{r:02d}" if h else f"{m}:{r:02d}"


def _safe_filename(raw: str, ext: str = ".jpg") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (raw or "image").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")[:80] or "image"
    if not ext.startswith("."):
        ext = "." + ext
    return cleaned if cleaned.lower().endswith(ext.lower()) else f"{cleaned}{ext}"


# ── 1. Real Image Search (ddgs) ───────────────────────────────────────────────
def search_images(query: str, max_results: int = 12) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"query": "", "items": [], "error": "Empty image search query."}

    ck = f"img:{q.lower()}:{max_results}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    items: list[dict[str, Any]] = []
    err = ""
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            raw = list(ddgs.images(q, max_results=max_results))
        seen: set[str] = set()
        for r in raw:
            img_url = str(r.get("image") or "").strip()
            if not img_url or not img_url.startswith(("http://", "https://")) or img_url in seen:
                continue
            seen.add(img_url)
            src_url = str(r.get("url") or "").strip()
            items.append({
                "title": str(r.get("title") or q).strip(),
                "image_url": img_url,
                "thumb_url": str(r.get("thumbnail") or img_url).strip(),
                "source_url": src_url,
                "source_name": str(r.get("source") or _domain_name(src_url) or "Web").strip(),
                "width": int(r.get("width") or 0),
                "height": int(r.get("height") or 0),
            })
    except Exception as e:
        err = f"Image search failed: {e}"

    res = {"query": q, "items": items, "error": err}
    if items:
        _cache_set(ck, res)
    return res


def fetch_thumbnail_bytes(url: str, timeout: float = 7.0, max_bytes: int = 4_000_000) -> bytes:
    """Fetch image bytes with local disk caching for fast, non-blocking gallery display."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return b""
    key = hashlib.sha1(u.encode("utf-8")).hexdigest()[:24]
    cp = _CACHE_DIR / f"img_{key}.bin"
    try:
        if cp.exists() and cp.stat().st_size > 128:
            return cp.read_bytes()
    except Exception:
        pass
    try:
        resp = _HTTP.get(u, timeout=timeout, stream=True)
        resp.raise_for_status()
        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=16384):
            buf.extend(chunk)
            if len(buf) > max_bytes:
                break
        resp.close()
        data = bytes(buf)
        if len(data) > 128:
            try:
                _CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cp.write_bytes(data)
                global _LAST_PRUNE_TS
                now = time.time()
                if (now - _LAST_PRUNE_TS) > 120.0:
                    _LAST_PRUNE_TS = now
                    prune_media_cache()
            except Exception:
                pass
        return data
    except Exception:
        return b""


def download_image(url: str, title: str = "ultron_image") -> tuple[bool, str]:
    """Download original-quality image into Windows Pictures/Ultron Downloads."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False, "Invalid image URL."
    try:
        from core.app_registry import get_known_folder
        dest_dir = get_known_folder("pictures") / "Ultron Downloads"
    except Exception:
        dest_dir = Path.home() / "Pictures" / "Ultron Downloads"
    dest_dir.mkdir(parents=True, exist_ok=True)

    try:
        resp = requests.get(u, headers=_HEADERS, timeout=15.0)
        resp.raise_for_status()
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and not ctype.startswith("image/"):
            return False, f"Source did not return an image (Content-Type: {ctype})."
        ext = mimetypes.guess_extension(ctype) or Path(urlparse(u).path).suffix or ".jpg"
        if ext in (".jpe", ".jpeg"):
            ext = ".jpg"
        if ext.lower() not in (".jpg", ".png", ".webp", ".gif", ".bmp"):
            ext = ".jpg"
        fname = _safe_filename(title, ext)
        target = dest_dir / fname
        n = 1
        while target.exists():
            stem = Path(fname).stem
            target = dest_dir / f"{stem}_{n}{ext}"
            n += 1
        target.write_bytes(resp.content)
        return True, str(target)
    except Exception as e:
        return False, f"Download failed: {e}"


# ── 2. Smart Information & News Search (powered by Google Search & Latest News engine) ──
def search_info_and_news(query: str, mode: str = "info") -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"query": "", "summary": "", "articles": [], "images": [], "videos": [], "status": "EMPTY", "verification": "", "error": "Empty query."}

    intel_mode = "news" if mode == "news" else "research"
    ck = f"info:{intel_mode}:{q.lower()}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    from core.google_search_engine import execute_google_search

    g_tab = "news" if intel_mode == "news" else "all"

    def _run_google():
        return execute_google_search(q, tab=g_tab, page=1)

    def _run_imgs():
        return search_images(q, max_results=6)

    def _run_vids():
        return search_videos(q, max_results=4)

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_g = pool.submit(_run_google)
        f_imgs = pool.submit(_run_imgs)
        f_vids = pool.submit(_run_vids)
        try:
            gres = f_g.result(timeout=18.0)
        except Exception as e:
            gres = {"ok": False, "answer": f"Could not retrieve verified results: {e}", "items": [], "sources": [], "freshness_status": "ERROR"}
        try:
            img_res = f_imgs.result(timeout=12.0)
        except Exception:
            img_res = {"items": []}
        try:
            vid_res = f_vids.result(timeout=10.0)
        except Exception:
            vid_res = {"items": []}

    articles: list[dict[str, Any]] = []
    raw_items = (gres.get("items") or []) if g_tab == "news" else (gres.get("products") or gres.get("sources") or gres.get("items") or [])
    for s in raw_items[:12]:
        if not isinstance(s, dict):
            continue
        url = str(s.get("url") or "").strip()
        price_sfx = f" ({s['price']})" if s.get("price") else ""
        snip = str(s.get("specs") or s.get("snippet") or "").strip()
        articles.append({
            "title": (str(s.get("title") or "").strip() + price_sfx).strip(),
            "url": url,
            "source_name": str(s.get("publisher") or s.get("merchant") or s.get("domain") or _domain_name(url) or "Google").strip(),
            "published_at": str(s.get("published_at") or gres.get("checked_at_ist") or "").strip(),
            "snippet": snip,
            "bucket": "Latest News" if g_tab == "news" else str(s.get("provider") or "Google Search"),
            "tier_label": str(s.get("provider") or "").strip(),
        })

    if g_tab == "news":
        top_heads = [a["title"] for a in articles[:3] if a.get("title")]
        summary = (
            f"Latest verified news for '{q}' ({gres.get('checked_at_ist', '')}): " + " • ".join(top_heads)
            if top_heads else f"No recent verified news found for '{q}'."
        )
    else:
        ans = str(gres.get("answer") or "").strip()
        exp = str(gres.get("explanation") or "").strip()
        summary = f"{ans}\n\n{exp}".strip() if (ans and exp and exp != ans) else (ans or exp)

    status = str(gres.get("freshness_status") or ("LIVE_VERIFIED" if articles or summary else "UNCONFIRMED"))
    prov = str(gres.get("provider_used") or "Google Search & Live News")
    checked = str(gres.get("checked_at_ist") or "")
    verification = f"{prov} • Checked {checked}".strip(" •")
    imgs_out = (gres.get("images") or []) or (img_res.get("items") or [])

    out = {
        "query": q,
        "mode": intel_mode,
        "intent": str(gres.get("intent") or ""),
        "summary": summary,
        "answer": str(gres.get("answer") or "").strip(),
        "explanation": str(gres.get("explanation") or "").strip(),
        "live_card": gres.get("live_card"),
        "products": list(gres.get("products") or []),
        "related_queries": list(gres.get("related_queries") or []),
        "checked_at_ist": checked,
        "provider_used": prov,
        "status": status,
        "verification": verification,
        "articles": articles,
        "images": imgs_out,
        "videos": vid_res.get("items") or [],
        "error": "" if (articles or summary or (vid_res.get("items") or [])) else str(gres.get("error") or "No verified results found."),
    }
    if articles or out["images"] or out["videos"]:
        _cache_set(ck, out)
    return out


# ── 3. Video Search (yt-dlp flat fast search + ddgs fallback) ─────────────────
def search_videos(query: str, max_results: int = 8) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"query": "", "items": [], "error": "Empty video query."}

    ck = f"vid:{q.lower()}:{max_results}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    items: list[dict[str, Any]] = []
    err = ""
    try:
        import yt_dlp
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{max_results}:{q}", download=False)
        for e in (info or {}).get("entries") or []:
            if not e:
                continue
            vid = str(e.get("id") or "")
            url = str(e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else ""))
            if not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={vid}" if vid else ""
            thumbs = e.get("thumbnails") or []
            thumb = thumbs[-1].get("url", "") if thumbs else (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else "")
            if url:
                desc = str(e.get("description") or "").strip().replace("\n", " ")
                items.append({
                    "title": str(e.get("title") or "Untitled video").strip(),
                    "url": url,
                    "thumb_url": thumb,
                    "channel": str(e.get("uploader") or e.get("channel") or "YouTube").strip(),
                    "duration": _fmt_duration(e.get("duration")),
                    "source": "YouTube",
                    "description": desc[:160],
                })
    except Exception as e:
        err = f"yt-dlp search failed: {e}"

    if not items:
        try:
            from ddgs import DDGS
            with DDGS() as ddgs:
                raw = list(ddgs.videos(q, max_results=max_results))
            for r in raw:
                u = str(r.get("content") or r.get("url") or "").strip()
                if u:
                    desc = str(r.get("description") or "").strip().replace("\n", " ")
                    items.append({
                        "title": str(r.get("title") or "Video").strip(),
                        "url": u,
                        "thumb_url": str((r.get("images") or {}).get("medium") or (r.get("images") or {}).get("large") or "").strip(),
                        "channel": str(r.get("publisher") or _domain_name(u) or "Web").strip(),
                        "duration": str(r.get("duration") or ""),
                        "source": str(r.get("provider") or "Web"),
                        "description": desc[:160],
                    })
            err = "" if items else err
        except Exception as e2:
            if not err:
                err = f"Video search failed: {e2}"

    out = {"query": q, "items": items, "error": err if not items else ""}
    if items:
        _cache_set(ck, out)
    return out


# ── 4. Music Search (authorized YouTube stream URLs via existing yt-dlp) ──────
def search_music(query: str, max_results: int = 6) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"query": "", "items": [], "error": "Empty music query."}
    music_q = q if any(k in q.lower() for k in ("song", "music", "audio", "track", "ost", "bgm", "பாடல்")) else f"{q} official song"
    res = search_videos(music_q, max_results=max_results)
    items = []
    for it in res.get("items") or []:
        items.append({
            "title": it["title"],
            "artist": it["channel"],
            "url": it["url"],
            "thumb_url": it["thumb_url"],
            "duration": it["duration"],
            "source": it["source"],
            "description": it.get("description", ""),
        })
    return {"query": q, "items": items, "error": res.get("error", "")}


def resolve_audio_stream(url_or_query: str) -> tuple[str, str, str, str]:
    """Resolve an authorized playable audio stream via yt-dlp.
    Returns (audio_url, title, artist, error). Never downloads copyrighted music."""
    try:
        import yt_dlp
    except Exception:
        return "", "", "", "yt-dlp is not installed."

    query = url_or_query if url_or_query.startswith("http") else f"ytsearch1:{url_or_query}"
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(query, download=False)
        if info and info.get("entries"):
            info = info["entries"][0]
        if not info:
            return "", "", "", "Song stream not found."
        formats = [
            f for f in (info.get("formats") or [])
            if str(f.get("protocol") or "").startswith("http") and f.get("url")
        ]
        audio_only = [f for f in formats if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")]
        m4a = [f for f in audio_only if f.get("ext") == "m4a"]
        pool = m4a or audio_only or [f for f in formats if f.get("acodec") not in (None, "none")]
        if not pool:
            return "", "", "", "No playable audio stream offered by provider."
        best = max(pool, key=lambda f: ((f.get("language_preference") or 0), (f.get("abr") or f.get("tbr") or 0)))
        a_url = str(best["url"])
        a_hdrs = dict(best.get("http_headers") or info.get("http_headers") or {})
        vid_id = str(info.get("id") or "")
        a_fid = str(best.get("format_id") or "")

        def _refresh_audio():
            if not vid_id or not a_fid:
                return None
            try:
                ropts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "socket_timeout": 10}
                with yt_dlp.YoutubeDL(ropts) as ydl2:
                    info2 = ydl2.extract_info(f"https://www.youtube.com/watch?v={vid_id}", download=False)
                for f2 in (info2 or {}).get("formats") or []:
                    if str(f2.get("format_id") or "") == a_fid and f2.get("url"):
                        return (f2["url"], dict(f2.get("http_headers") or info2.get("http_headers") or {}))
            except Exception:
                pass
            return None

        try:
            from core.media_proxy import register_stream
            a_url = register_stream(a_url, a_hdrs, refresh_fn=_refresh_audio, cache_audio=True)
        except Exception:
            pass
        return (
            a_url,
            str(info.get("title") or ""),
            str(info.get("uploader") or info.get("channel") or ""),
            "",
        )
    except Exception as e:
        return "", "", "", f"Could not resolve playable audio stream: {e}"


def resolve_video_streams(url_or_query: str, preferred_height: int = 0) -> tuple[str, str, str, str]:
    """Reuse existing actions/video_player.py:_resolve_youtube cleanly (supports explicit quality up to 4K)."""
    from actions.video_player import _resolve_youtube
    return _resolve_youtube(url_or_query, preferred_height=preferred_height)
