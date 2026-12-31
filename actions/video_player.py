"""
Play a video where the avatar normally is.

The HUD already had a surface for this — the live camera takes the centre of
the screen and gives it back — so a video is the same idea with a different
source, and it shares the same stack rather than inventing a second one. That
means the avatar, the camera and a video can never be on screen together.

WHAT IT ACCEPTS
    a local file        C:\\Users\\me\\clip.mp4, ~/Videos/holiday.mkv
    a direct media URL  https://example.com/trailer.mp4
    a YouTube link      https://youtube.com/watch?v=...
    a YouTube search    "play the new Dune trailer"

    The first two are handed straight to Qt. The last two have to be resolved
    to something playable first, which is what yt-dlp does; without it, this
    says so and offers to open the video in the browser instead of failing.

SOUND IS OFF UNTIL ASKED FOR
    A soundtrack talking over the assistant is the one way this feature could
    make ULTRON worse rather than better, and the microphone is open while it
    plays. So it starts muted, and the user turns sound on — from the button in
    the video header, or by saying so. Closing it works both ways too.
"""
from __future__ import annotations

import re
import threading
import time
import webbrowser
from pathlib import Path

_YT = re.compile(r"(youtube\.com/|youtu\.be/)", re.I)

# Short-lived in-memory YouTube stream URL & multi-quality catalog cache
_YT_CACHE: dict[str, tuple[float, tuple[str, str, str, str]]] = {}
_YT_CATALOG_CACHE: dict[str, tuple[float, dict]] = {}
_CATALOG_BY_PROXY_URL: dict[str, dict] = {}
_YT_CACHE_LOCK = threading.Lock()
_YT_CACHE_TTL_S = 600.0  # 10 min (YouTube stream URLs stay valid for hours)

# Supported YouTube quality tiers (highest -> lowest)
QUALITY_TIERS: tuple[tuple[int, str], ...] = (
    (2160, "2160p 4K"),
    (1440, "1440p 2K"),
    (1080, "1080p Full HD"),
    (720,  "720p HD"),
    (480,  "480p"),
    (360,  "360p"),
)
QUALITY_LABELS: dict[int, str] = {h: lbl for h, lbl in QUALITY_TIERS}


def parse_requested_quality(text: str) -> int:
    """Extract an explicitly requested video resolution (2160/1440/1080/720/480/360) or 0 for Auto."""
    s = (text or "").lower()
    if not s:
        return 0
    if re.search(r"\b(?:2160p?|4k|uhd)\b", s):
        return 2160
    if re.search(r"\b(?:1440p?|2k|qhd)\b", s):
        return 1440
    if re.search(r"\b(?:1080p?|full\s*hd|fhd)\b", s):
        return 1080
    if re.search(r"\b720p?\b", s):
        return 720
    if re.search(r"\b480p?\b", s):
        return 480
    if re.search(r"\b360p?\b", s):
        return 360
    return 0


def detect_hardware_video_profile() -> dict:
    """Inspect real system RAM, CPU cores, and display to pick safe Auto quality.

    Never guarantees 4K on unsupported/low-RAM hardware: Auto stays lean (720p/1080p)
    while allowing manual selection up to 4K where source & hardware permit.
    """
    avail_mb = 1500.0
    total_gb = 8.0
    cores = 4
    try:
        import os as _os
        import psutil
        vm = psutil.virtual_memory()
        avail_mb = float(vm.available) / (1024.0 * 1024.0)
        total_gb = float(vm.total) / (1024.0 ** 3)
        cores = int(_os.cpu_count() or 4)
    except Exception:
        pass
    # 1080p H.264 measured ~296MB RSS on 8GB laptop; 720p H.264 is even lighter (~210MB)
    if avail_mb >= 1300.0 and cores >= 4:
        auto_max = 1080
    else:
        auto_max = 720
    return {
        "avail_mb": round(avail_mb, 1),
        "total_gb": round(total_gb, 2),
        "cores": cores,
        "auto_max_height": auto_max,
        "can_2k": avail_mb >= 650.0 and cores >= 4,
        "can_4k": avail_mb >= 800.0 and cores >= 4,
    }


def get_catalog_for_url(video_url: str) -> dict | None:
    """Return multi-quality catalog associated with a proxied/resolved video URL."""
    if not video_url:
        return None
    with _YT_CACHE_LOCK:
        return _CATALOG_BY_PROXY_URL.get(video_url)


def get_quality_stream(catalog: dict, target_height: int) -> tuple[str, dict | None, str]:
    """Return (proxied_video_url, tier_meta, error) for target_height (0 = Auto).

    Truthfully reports unavailable resolutions without fabricating playable options.
    """
    if not catalog or not isinstance(catalog, dict):
        return "", None, "No quality metadata available for this video."
    qualities: dict[int, dict] = catalog.get("qualities") or {}
    if not qualities:
        return "", None, "No playable quality tiers found."

    if target_height == 0:
        # Auto: pick recommended height or highest available <= auto_max_height
        hw = detect_hardware_video_profile()
        cap = int(hw.get("auto_max_height", 720))
        avail = sorted(qualities.keys())
        under = [h for h in avail if h <= cap]
        chosen_h = under[-1] if under else avail[0]
    else:
        if target_height not in qualities:
            lbl = QUALITY_LABELS.get(target_height, f"{target_height}p")
            return "", None, f"{lbl} is unavailable for this video."
        chosen_h = target_height

    meta = qualities[chosen_h]
    proxied = str(meta.get("proxy_url") or "")
    need_reg = not proxied
    if proxied:
        try:
            from core.media_proxy import is_stream_active
            if not is_stream_active(proxied):
                need_reg = True
        except Exception:
            pass
    if need_reg:
        raw_u = str(meta.get("raw_url") or "")
        hdrs = dict(meta.get("headers") or {})
        refresher = meta.get("refresher")
        if raw_u:
            try:
                from core.media_proxy import register_stream
                proxied = register_stream(raw_u, hdrs, refresh_fn=refresher)
            except Exception:
                proxied = raw_u
            meta["proxy_url"] = proxied
    if proxied:
        with _YT_CACHE_LOCK:
            _CATALOG_BY_PROXY_URL[proxied] = catalog
            if len(_CATALOG_BY_PROXY_URL) > 96:
                for k in list(_CATALOG_BY_PROXY_URL.keys())[:24]:
                    _CATALOG_BY_PROXY_URL.pop(k, None)
    return proxied, meta, ""


def next_lower_quality(catalog: dict, current_height: int) -> int | None:
    """Return the highest available quality strictly below current_height for graceful fallback."""
    if not catalog:
        return None
    qualities = catalog.get("qualities") or {}
    lower = sorted(h for h in qualities.keys() if h < current_height)
    return lower[-1] if lower else None

# Which open request is the current one. Opening happens on a thread now, so
# "stop" can arrive while a video is still being resolved — and without this the
# stop would find nothing playing, say so, and then the video would appear
# anyway a second later. Bumping the number abandons whatever is in flight.
_open_lock = threading.Lock()
_open_seq = 0


def _begin_open() -> int:
    global _open_seq
    with _open_lock:
        _open_seq += 1
        return _open_seq


def _still_wanted(token: int) -> bool:
    with _open_lock:
        return token == _open_seq


def _is_url(text: str) -> bool:
    return text.lower().startswith(("http://", "https://", "file://"))


def _local_path(text: str) -> str:
    """Resolve an existing local video file (absolute, ~/..., Downloads/..., Desktop/..., OneDrive/...)."""
    raw = (text or "").strip().strip('"').strip("'")
    if not raw or raw.lower().startswith(("http://", "https://")):
        return ""
    home = Path.home()
    candidates: list[Path] = [
        Path(raw).expanduser(),
        home / raw,
        home / "OneDrive" / raw,
        home / "OneDrive" / "Desktop" / raw,
        home / "Downloads" / raw,
        home / "Videos" / raw,
        home / "Desktop" / raw,
    ]
    for p in candidates:
        try:
            if p.exists() and p.is_file():
                return str(p.resolve())
        except Exception:
            continue

    # Fuzzy case-insensitive filename match in common user video folders when a media extension is given
    low = raw.lower()
    if any(low.endswith(ext) for ext in (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v")):
        target_name = Path(raw).name.lower()
        for folder in (home / "Downloads", home / "Videos", home / "Desktop", home / "OneDrive" / "Desktop"):
            try:
                if not folder.is_dir():
                    continue
                for item in folder.iterdir():
                    if item.is_file() and item.name.lower() == target_name:
                        return str(item.resolve())
            except Exception:
                continue
    return ""


def invalidate_youtube_cache(url_or_query: str = "") -> None:
    """Drop one or all cached YouTube stream URLs & catalogs (e.g. after HTTP 403 expiry)."""
    with _YT_CACHE_LOCK:
        if not url_or_query:
            _YT_CACHE.clear()
            _YT_CATALOG_CACHE.clear()
            return
        query = url_or_query if _YT.search(url_or_query) else f"ytsearch1:{url_or_query}"
        k = query.strip().lower()
        _YT_CACHE.pop(k, None)
        _YT_CATALOG_CACHE.pop(k, None)


def resolve_youtube_catalog(url_or_query: str) -> tuple[dict | None, str]:
    """Resolve full multi-quality (360p -> 4K) playable catalog for a YouTube URL or query.

    Returns (catalog_dict, error).
    Safe codec policy:
      - <= 1080p: prefer H.264 (avc1 mp4), fallback VP9 (webm). Exclude AV1/HEVC.
      - 1440p / 2160p: prefer VP9 (webm — verified real-time smooth with 0 errors).
      - All HTTP streams are proxied through core/media_proxy.py so Qt6 never hits 403.
    """
    try:
        import yt_dlp
    except Exception:
        return None, (
            "yt-dlp is not installed, so a YouTube video cannot be played inside the HUD. "
            "Run: pip install yt-dlp"
        )

    query = url_or_query if _YT.search(url_or_query) else f"ytsearch1:{url_or_query}"
    cache_key = query.strip().lower()
    now = time.monotonic()
    with _YT_CACHE_LOCK:
        hit = _YT_CATALOG_CACHE.get(cache_key)
        if hit and (now - hit[0]) < _YT_CACHE_TTL_S:
            cat = hit[1]
            a_cached = str(cat.get("audio_url") or "")
            try:
                from core.media_proxy import is_stream_active
                if not a_cached or is_stream_active(a_cached):
                    return cat, ""
            except Exception:
                return cat, ""
            _YT_CATALOG_CACHE.pop(cache_key, None)

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 10,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(query, download=False)
        if info and info.get("entries"):
            info = info["entries"][0]
        if not info:
            return None, "nothing was found for that."
    except Exception as e:
        return None, f"the video could not be resolved: {e}"

    formats = [
        f for f in (info.get("formats") or [])
        if str(f.get("protocol") or "").startswith("http") and f.get("url")
    ]

    def has(f, key):
        return f.get(key) not in (None, "none")

    def best(candidates):
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda f: (
                f.get("language_preference") or 0,
                f.get("fps") or 0,
                f.get("tbr") or 0,
            ),
        )

    def _is_h264(f) -> bool:
        return str(f.get("vcodec") or "").lower().startswith(("avc1", "h264"))

    def _is_vp9(f) -> bool:
        return str(f.get("vcodec") or "").lower().startswith(("vp9", "vp09"))

    def _is_av1_or_hevc(f) -> bool:
        return str(f.get("vcodec") or "").lower().startswith(("av01", "hev1", "hvc1", "hevc"))

    vid_id = str(info.get("id") or "")

    def _make_refresher(target_fid: str, is_audio: bool = False):
        def _refresh():
            if not vid_id:
                return None
            try:
                ropts = {
                    "quiet": True,
                    "no_warnings": True,
                    "skip_download": True,
                    "noplaylist": True,
                    "socket_timeout": 10,
                }
                with yt_dlp.YoutubeDL(ropts) as ydl2:
                    info2 = ydl2.extract_info(
                        f"https://www.youtube.com/watch?v={vid_id}", download=False
                    )
                fmts2 = (info2 or {}).get("formats") or []
                for f2 in fmts2:
                    if target_fid and str(f2.get("format_id") or "") == target_fid and f2.get("url"):
                        return (
                            f2["url"],
                            dict(f2.get("http_headers") or info2.get("http_headers") or {}),
                        )
                # Audio fallback: pick best m4a audio if original fid disappeared
                if is_audio:
                    aud2 = [
                        f2 for f2 in fmts2
                        if f2.get("url") and str(f2.get("protocol") or "").startswith("http")
                        and f2.get("acodec") not in (None, "none") and f2.get("vcodec") in (None, "none")
                    ]
                    m4a2 = [f2 for f2 in aud2 if f2.get("ext") == "m4a"] or aud2
                    if m4a2:
                        b2 = max(m4a2, key=lambda x: (x.get("language_preference") or 0, x.get("abr") or x.get("tbr") or 0))
                        return (b2["url"], dict(b2.get("http_headers") or info2.get("http_headers") or {}))
            except Exception:
                pass
            return None
        return _refresh

    def _proxy_wrap(raw_url: str, hdrs: dict, fid: str, *, cache_audio: bool = False) -> str:
        if not raw_url:
            return ""
        try:
            from core.media_proxy import register_stream
            return register_stream(
                raw_url,
                hdrs,
                refresh_fn=_make_refresher(fid, is_audio=cache_audio),
                cache_audio=cache_audio,
            )
        except Exception as pe:
            print(f"[Video] media proxy note: {pe}")
            return raw_url

    # Build truthful per-tier map (360p, 480p, 720p, 1080p, 1440p, 2160p)
    vid_only = [f for f in formats if has(f, "vcodec") and not has(f, "acodec")]
    combined = [f for f in formats if has(f, "vcodec") and has(f, "acodec")]

    def _bucket_height(h: int) -> int | None:
        if h <= 0:
            return None
        for tier_h in (360, 480, 720, 1080, 1440, 2160):
            if abs(h - tier_h) <= max(45, int(tier_h * 0.12)):
                return tier_h
        return None

    qualities: dict[int, dict] = {}
    for tier_h, tier_lbl in QUALITY_TIERS:
        cand_split = [f for f in vid_only if _bucket_height(int(f.get("height") or 0)) == tier_h]
        cand_comb = [f for f in combined if _bucket_height(int(f.get("height") or 0)) == tier_h]

        chosen = None
        is_combined = False
        if tier_h <= 1080:
            # Prefer crisp H.264 (mp4) first, then VP9 (webm); avoid AV1/HEVC
            chosen = (
                best([f for f in cand_split if _is_h264(f) and f.get("ext") == "mp4"])
                or best([f for f in cand_split if _is_h264(f)])
                or best([f for f in cand_split if _is_vp9(f)])
                or best([f for f in cand_split if not _is_av1_or_hevc(f)])
            )
            if chosen is None and cand_comb:
                chosen = (
                    best([f for f in cand_comb if _is_h264(f)])
                    or best([f for f in cand_comb if not _is_av1_or_hevc(f)])
                )
                is_combined = chosen is not None
        else:
            # 1440p 2K & 2160p 4K: prefer 8-bit SDR VP9 (Profile 0) for zero-copy
            # D3D11VA hardware decoding (24/24fps, ~29% CPU), fallback any VP9 / H.264.
            def _is_sdr(f) -> bool:
                dr = str(f.get("dynamic_range") or "SDR").upper()
                return dr == "SDR" or "HDR" not in dr

            chosen = (
                best([f for f in cand_split if _is_vp9(f) and _is_sdr(f)])
                or best([f for f in cand_split if _is_vp9(f)])
                or best([f for f in cand_split if _is_h264(f)])
                or best([f for f in cand_split if not _is_av1_or_hevc(f)])
            )

        if chosen is not None:
            fid = str(chosen.get("format_id") or "")
            vc = str(chosen.get("vcodec") or "")
            codec_short = "H.264" if _is_h264(chosen) else ("VP9" if _is_vp9(chosen) else vc[:8])
            qualities[tier_h] = {
                "height": tier_h,
                "actual_height": int(chosen.get("height") or tier_h),
                "width": int(chosen.get("width") or 0),
                "label": tier_lbl,
                "codec": codec_short,
                "vcodec": vc,
                "ext": str(chosen.get("ext") or ""),
                "fps": int(round(float(chosen.get("fps") or 30))),
                "tbr": round(float(chosen.get("tbr") or 0.0), 1),
                "format_id": fid,
                "combined": is_combined,
                "raw_url": str(chosen["url"]),
                "headers": dict(chosen.get("http_headers") or info.get("http_headers") or {}),
                "refresher": _make_refresher(fid),
                "proxy_url": "",
            }

    # If video has non-standard height (e.g. vertical Shorts or 240p-only clip), pick best safe fallback
    if not qualities:
        fallback_v = (
            best([f for f in vid_only if _is_h264(f)])
            or best([f for f in vid_only if not _is_av1_or_hevc(f)])
            or best([f for f in combined if not _is_av1_or_hevc(f)])
            or best(vid_only)
            or best(combined)
        )
        if not fallback_v:
            return None, "no playable stream was offered for that video."
        fh = int(fallback_v.get("height") or 360)
        fid = str(fallback_v.get("format_id") or "")
        qualities[fh] = {
            "height": fh,
            "actual_height": fh,
            "width": int(fallback_v.get("width") or 0),
            "label": f"{fh}p",
            "codec": str(fallback_v.get("vcodec") or "")[:8],
            "vcodec": str(fallback_v.get("vcodec") or ""),
            "ext": str(fallback_v.get("ext") or ""),
            "fps": int(round(float(fallback_v.get("fps") or 30))),
            "tbr": round(float(fallback_v.get("tbr") or 0.0), 1),
            "format_id": fid,
            "combined": has(fallback_v, "acodec"),
            "raw_url": str(fallback_v["url"]),
            "headers": dict(fallback_v.get("http_headers") or info.get("http_headers") or {}),
            "refresher": _make_refresher(fid),
            "proxy_url": "",
        }

    # Audio track priority: original track -> user's active language -> Tamil/English -> highest bitrate
    try:
        from memory.config_manager import get_response_language
        active_lang = (get_response_language() or "ta").lower()
    except Exception:
        active_lang = "ta"

    def _best_audio(candidates):
        if not candidates:
            return None
        def _audio_score(f):
            lp = f.get("language_preference") or 0
            lang = str(f.get("language") or "").lower()
            is_orig = 1 if lp > 0 else 0
            lang_match = 2 if (lang and lang.startswith(active_lang)) else (1 if lang.startswith(("ta", "en")) else 0)
            note = str(f.get("format_note") or "").lower()
            orig_note = 1 if "original" in note else 0
            return (is_orig, orig_note, lang_match, lp, f.get("abr") or f.get("tbr") or 0)
        return max(candidates, key=_audio_score)

    aud_only = [f for f in formats if has(f, "acodec") and not has(f, "vcodec")]
    audio = _best_audio([f for f in aud_only if f.get("ext") == "m4a"]) or _best_audio(aud_only)
    a_hdrs = dict((audio or {}).get("http_headers") or info.get("http_headers") or {})
    a_fid = str((audio or {}).get("format_id") or "")
    # cache_audio=True buffers the 2-5 MB soundtrack in RAM with Range-resume & 403 refresh,
    # eliminating FFmpeg "Stream ends prematurely -> Demuxing failed" permanently!
    a_url = _proxy_wrap((audio or {}).get("url", ""), a_hdrs, a_fid, cache_audio=True)

    hw = detect_hardware_video_profile()
    avail_heights = sorted(qualities.keys())
    under_cap = [h for h in avail_heights if h <= int(hw.get("auto_max_height", 720))]
    rec_h = under_cap[-1] if under_cap else avail_heights[0]

    catalog = {
        "title": str(info.get("title") or ""),
        "video_id": vid_id,
        "webpage_url": str(info.get("webpage_url") or url_or_query),
        "duration_s": float(info.get("duration") or 0.0),
        "audio_url": a_url,
        "audio_lang": str((audio or {}).get("language") or ""),
        "qualities": qualities,
        "available_heights": avail_heights,
        "recommended_height": rec_h,
        "hw_profile": hw,
    }

    # Pre-register Auto stream immediately so playback starts without extra delay
    v_url, rec_meta, _ = get_quality_stream(catalog, rec_h)
    print(
        f"[Video] catalog={avail_heights} auto={rec_h}p ({(rec_meta or {}).get('codec')}) "
        f"audio={catalog['audio_lang'] or 'default'}"
    )
    with _YT_CACHE_LOCK:
        _YT_CATALOG_CACHE[cache_key] = (time.monotonic(), catalog)
        if len(_YT_CATALOG_CACHE) > 32:
            oldest = sorted(_YT_CATALOG_CACHE.items(), key=lambda kv: kv[1][0])[:8]
            for k, _ in oldest:
                _YT_CATALOG_CACHE.pop(k, None)
    return catalog, ""


def _resolve_youtube(url_or_query: str, preferred_height: int = 0) -> tuple[str, str, str, str]:
    """(video_url, audio_url, title, error). Resolves multi-quality catalog & returns chosen tier."""
    catalog, err = resolve_youtube_catalog(url_or_query)
    if err or not catalog:
        return "", "", "", err or "the video could not be resolved."

    v_url, meta, q_err = get_quality_stream(catalog, preferred_height)
    if q_err and preferred_height != 0:
        # Graceful fallback to Auto if explicitly requested tier is unavailable
        v_url, meta, q_err = get_quality_stream(catalog, 0)
    if not v_url:
        return "", "", "", q_err or "no playable stream was offered for that video."
    a_url = "" if (meta and meta.get("combined")) else str(catalog.get("audio_url") or "")
    return (v_url, a_url, str(catalog.get("title") or ""), "")


def _cache_and_return(cache_key: str, result: tuple[str, str, str, str]) -> tuple[str, str, str, str]:
    with _YT_CACHE_LOCK:
        _YT_CACHE[cache_key] = (time.monotonic(), result)
        if len(_YT_CACHE) > 40:
            oldest = sorted(_YT_CACHE.items(), key=lambda kv: kv[1][0])[:10]
            for k, _ in oldest:
                _YT_CACHE.pop(k, None)
    return result


def _search_page(query: str) -> str:
    from urllib.parse import quote_plus
    return f"https://www.youtube.com/results?search_query={quote_plus(query)}"


def video_player(parameters: dict = None, response=None, player=None,
                 session_memory=None) -> str:
    params = parameters or {}
    action = (params.get("action") or "play").strip().lower()
    source = (params.get("source") or "").strip()

    if player is None:
        return "There is no display to play a video on."

    # ---- stop -------------------------------------------------------------
    if action in ("stop", "close", "hide"):
        # Cancel an open that has not finished yet, so a video the user has
        # already changed their mind about never reaches the screen.
        was_opening = not player.video_is_playing()
        _begin_open()
        player.stop_video()
        if was_opening:
            return "Stopped it before it opened."
        return "Closed the video."

    # ---- quality ----------------------------------------------------------
    if action in ("quality", "resolution", "set_quality"):
        if not player.video_is_playing():
            return "Nothing is playing."
        q_raw = str(params.get("quality") or source or "auto").lower().strip()
        q_map = {"auto": 0, "360": 360, "360p": 360, "480": 480, "480p": 480,
                 "720": 720, "720p": 720, "hd": 720, "1080": 1080, "1080p": 1080,
                 "fhd": 1080, "full hd": 1080, "1440": 1440, "1440p": 1440, "2k": 1440,
                 "2160": 2160, "2160p": 2160, "4k": 2160, "uhd": 2160}
        target_h = q_map.get(q_raw)
        if target_h is None:
            for k, v in q_map.items():
                if k in q_raw:
                    target_h = v
                    break
        if target_h is None:
            return "Specify a quality: Auto, 360p, 480p, 720p, 1080p, 1440p (2K), or 2160p (4K)."
        if hasattr(player, "set_video_quality"):
            player.set_video_quality(target_h)
            lbl = "Auto" if target_h == 0 else QUALITY_LABELS.get(target_h, f"{target_h}p")
            return f"Switched video quality to {lbl}."
        return "Quality switching is not supported on this display."

    # ---- sound ------------------------------------------------------------
    if action in ("mute", "unmute", "sound_on", "sound_off"):
        if not player.video_is_playing():
            return "Nothing is playing."
        muted = action in ("mute", "sound_off")
        player.set_video_muted(muted)
        return "Muted the video." if muted else "Turned the video's sound on."

    # ---- play -------------------------------------------------------------
    if not source:
        return "What should I play?"

    local = _local_path(source)
    if local:
        player.show_video(local, Path(local).name, muted=True)
        return f"Playing {Path(local).name} on the display, muted."

    # A direct media URL can go straight to the player; a YouTube page cannot.
    if _is_url(source) and not _YT.search(source):
        player.show_video(source, source.rsplit("/", 1)[-1][:44], muted=True)
        return "Playing that on the display, muted."

    # ANSWER FIRST, OPEN SECOND.
    #
    # Working out what to play takes seconds that nothing can remove: measured
    # against YouTube, 3.3s for a spoken phrase (a search, then the video) and
    # 2.0s for a link, plus however long Qt spends buffering before the first
    # frame. Restricting yt-dlp to a lighter client was tried and is not the
    # answer — the fast clients came back with zero usable formats.
    #
    # So the seconds stay, and what changes is where the user spends them:
    # listening to ULTRON say it is coming, instead of watching nothing happen.
    # The same shape whatsapp_call uses, and for the same reason.
    req_h = parse_requested_quality(str(params.get("quality") or source))
    threading.Thread(target=_play_youtube, args=(player, source, _begin_open(), req_h),
                     daemon=True, name="video-open").start()
    # Deliberately a status line rather than a finished English sentence: the
    # model writes the words, in the user's own language.
    return f"status=opening source={source}"


def _play_youtube(player, source: str, token: int, preferred_height: int = 0) -> None:
    """The part that takes seconds. Speaks only if something goes wrong —
    silence means the video is on screen, which the user can see for
    themselves."""
    try:
        url, audio_url, title, err = _resolve_youtube(source, preferred_height=preferred_height)
    except Exception as e:                                  # noqa: BLE001
        url = audio_url = title = ""
        err = str(e)

    if not _still_wanted(token):
        return                       # the user closed it while it was resolving

    if url:
        try:
            player.show_video(url, title or source, muted=True,
                              audio_source=audio_url)
            return
        except Exception as e:                              # noqa: BLE001
            err = str(e)

    # Resolution failed. Opening it in a browser is worse than playing it in the
    # HUD, but it is a great deal better than doing nothing, and the reason is
    # reported rather than swallowed.
    page = source if _YT.search(source) else _search_page(source)
    opened = ""
    try:
        webbrowser.open(page)
        opened = " and it has been opened in the browser instead"
    except Exception:
        pass
    _say(player, "Tell the user, in one short sentence in their own language: "
                 f"'{source}' could not be played on the display "
                 f"({err}){opened}.")


def _say(player, instruction: str) -> None:
    if player is not None and hasattr(player, "request_say"):
        try:
            player.request_say(instruction)
        except Exception:
            pass


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "video_player",
    "description": (
        "If user wants to open a video on YouTube, he will tell you that specifically"
        "If user wants to play a video, then he wants to call this feature"
        "Plays a VIDEO on the assistant's own display, where the avatar "
        "normally is — and stops it, mutes it or unmutes it. Use whenever the "
        "user wants to WATCH something on screen: 'play the new Dune trailer', "
        "'şu videoyu oynat', 'play C:/clips/holiday.mp4', 'put that YouTube "
        "video on the screen', 'stop the video', 'videoyu kapat', 'turn the "
        "sound on', 'sesi aç', 'mute it'. Accepts a local file path, a direct "
        "video URL, a YouTube link, or a description to search YouTube for. "
        "Video always starts MUTED — only call action='unmute' when the user "
        "actually asks to hear it. "
        "This returns the moment it is asked, before the picture appears: when "
        "it answers 'status=opening', say in one short sentence that you are "
        "putting it on the display, and do not wait or call it again. "
        "Do NOT use 'youtube_video' for this: that optional plugin opens videos "
        "in the web browser and summarises transcripts, it never plays anything "
        "on the assistant's display."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": ("'play' (default), 'stop' to close it, 'unmute' "
                                "to turn the sound on, 'mute' to silence it, "
                                "'quality' to change resolution (360p/480p/720p/1080p/1440p/4K/auto)."),
                "enum": ["play", "stop", "mute", "unmute", "quality"],
            },
            "quality": {
                "type": "STRING",
                "description": "Optional video quality: 'auto', '360p', '480p', '720p', '1080p', '1440p', or '4K'.",
            },
            "source": {
                "type": "STRING",
                "description": (
                    "For action='play': a local file path, a direct video URL, "
                    "a YouTube link, or what to search YouTube for. Pass what "
                    "the user actually named, in their own words."
                ),
            },
        },
        "required": ["action"],
    },
    "handler": video_player,
}
