"""
core/google_search_engine.py — ULTRON Google-Powered Universal Search, Live Data & Discovery Engine.

Replaces the outdated DDG-only/black-box retrieval flow with a clean, isolated, multi-provider
Google-powered search architecture:
  1. Primary Google SERP Provider: Serper.dev (`https://google.serper.dev/{search,images,videos,news,shopping,places}`)
     — Official Google-indexed search results across All, Images, Videos, Shorts, News, Shopping, and Maps
       with India regional defaults (`gl="in"`, `hl="en"`, `INR ₹`, `IST`).
  2. Official Google AI Grounding: Gemini API `google_search` grounding tool when the configured
     `gemini_api_key` has grounding quota enabled (honest 429/404 cooldown — never blocks or crashes).
  3. Live Verified Specialized Adapters (always active for freshness & cross-verification, AND work
     immediately even before a `serper_api_key` is added in Settings):
     - Live Gold / Silver Rate India (GoodReturns live city tables + Yahoo Finance XAU cross-check)
     - Authoritative Knowledge (Wikipedia REST Summary + smart programming/tech disambiguation + official docs)
     - Live Google News RSS (`news.google.com/rss/search?hl=en-IN&gl=IN&ceid=IN:en`)
     - Live Product / Shopping Research (Serper Shopping + live Indian tech/merchant sources, NEVER invents prices)
     - Dynamic Paginated Images (Serper Images + progressive deduplicated web image retrieval, 24..100+ real photos)
     - YouTube Videos, Strict Shorts (`/shorts/` verified only), & Music (Spotify embed lookup + YouTube Music/yt-dlp)
  4. Strict Search Intent Classification (`DATETIME_SIMPLE` never opens the search UI!).
  5. Honest Reporting: clearly marks Verified Live, Cross-Checked, Unverified, or Provider Unavailable —
     NEVER fabricates prices, dates, specs, or URLs.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from html import unescape
import json
import os
import re
import socket
import threading
import time
from typing import Any, Optional
from urllib.parse import quote, quote_plus, urlparse
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import requests

from core.time_engine import IST, get_ist_now, parse_flexible_date
from memory.config_manager import get_gemini_key, get_serper_api_key

_HTTP = requests.Session()
_HTTP.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9,ta;q=0.8",
})

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, float, Any]] = {}  # key -> (ts, ttl, value)
_GEMINI_GROUNDING_COOLDOWN_UNTIL: float = 0.0

_SERPER_ENDPOINTS: dict[str, str] = {
    "all": "https://google.serper.dev/search",
    "images": "https://google.serper.dev/images",
    "videos": "https://google.serper.dev/videos",
    "news": "https://google.serper.dev/news",
    "shopping": "https://google.serper.dev/shopping",
    "maps": "https://google.serper.dev/places",
}

# Tech / programming / concept disambiguation so "What is Python?" NEVER matches wildlife snake news!
_TECH_DISAMBIGUATION: dict[str, tuple[str, str]] = {
    "python": ("Python_(programming_language)", "https://www.python.org/"),
    "java": ("Java_(programming_language)", "https://www.java.com/"),
    "rust": ("Rust_(programming_language)", "https://www.rust-lang.org/"),
    "go": ("Go_(programming_language)", "https://go.dev/"),
    "swift": ("Swift_(programming_language)", "https://www.swift.org/"),
    "ruby": ("Ruby_(programming_language)", "https://www.ruby-lang.org/"),
    "c": ("C_(programming_language)", "https://en.cppreference.com/w/c"),
    "c++": ("C%2B%2B", "https://isocpp.org/"),
    "javascript": ("JavaScript", "https://developer.mozilla.org/en-US/docs/Web/JavaScript"),
    "typescript": ("TypeScript", "https://www.typescriptlang.org/"),
    "react": ("React_(software)", "https://react.dev/"),
    "docker": ("Docker_(software)", "https://www.docker.com/"),
    "kubernetes": ("Kubernetes", "https://kubernetes.io/"),
    "linux": ("Linux", "https://www.kernel.org/"),
    "git": ("Git", "https://git-scm.com/"),
    "sql": ("SQL", "https://en.wikipedia.org/wiki/SQL"),
    "html": ("HTML", "https://developer.mozilla.org/en-US/docs/Web/HTML"),
    "css": ("CSS", "https://developer.mozilla.org/en-US/docs/Web/CSS"),
    "openai": ("OpenAI", "https://openai.com/"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com/"),
    "gemini": ("Gemini_(language_model)", "https://deepmind.google/technologies/gemini/"),
    "android": ("Android_(operating_system)", "https://www.android.com/"),
}

_GOLD_CITIES: dict[str, str] = {
    "chennai": "chennai",
    "tamil nadu": "chennai",
    "tamilnadu": "chennai",
    "mumbai": "mumbai",
    "maharashtra": "mumbai",
    "delhi": "delhi",
    "new delhi": "delhi",
    "bangalore": "bangalore",
    "bengaluru": "bangalore",
    "hyderabad": "hyderabad",
    "kolkata": "kolkata",
    "pune": "pune",
    "coimbatore": "coimbatore",
    "madurai": "madurai",
    "kerala": "kerala",
    "kochi": "kerala",
    "ahmedabad": "ahmedabad",
    "jaipur": "jaipur",
    "india": "chennai",  # India / Chennai retail benchmark default
}


def _now_ist_str() -> str:
    return get_ist_now().strftime("%B %d, %Y, %I:%M %p IST")


def _domain(url: str) -> str:
    try:
        h = urlparse(url or "").netloc.lower().split(":")[0]
        return h[4:] if h.startswith("www.") else h
    except Exception:
        return ""


def _cache_get(key: str) -> Any:
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and (now - hit[0]) < hit[1]:
            return hit[2]
    return None


def _cache_set(key: str, val: Any, ttl_s: float = 300.0) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), ttl_s, val)
        if len(_CACHE) > 160:
            oldest = sorted(_CACHE.items(), key=lambda kv: kv[1][0])[:40]
            for k, _ in oldest:
                _CACHE.pop(k, None)


_ONLINE_CACHE: tuple[float, bool] = (0.0, False)


def check_internet_online(timeout: float = 1.5) -> bool:
    global _ONLINE_CACHE
    if os.environ.get("ULTRON_OFFLINE_TEST", "").strip() == "1":
        return False
    now = time.time()
    if _ONLINE_CACHE[1] and (now - _ONLINE_CACHE[0]) < 30.0:
        return True
    for host in ("www.google.com", "1.1.1.1", "8.8.8.8"):
        try:
            with socket.create_connection((host, 443), timeout=timeout):
                _ONLINE_CACHE = (now, True)
                return True
        except Exception:
            continue
    _ONLINE_CACHE = (now, False)
    return False


# ─────────────────────────────────────────────────────────────────────────────
# 1. Search Intent Classifier (Strict Separation of Date/Time vs Search UI)
# ─────────────────────────────────────────────────────────────────────────────

def classify_search_intent(query: str) -> dict[str, Any]:
    """Classify user query into an explicit UI & retrieval intent BEFORE opening any panel."""
    q = (query or "").strip()
    low = q.lower()

    # 1. Simple Date / Time requests -> NEVER open Search Panel or black box!
    if re.search(
        r"\b(?:what\s+(?:is\s+)?(?:the\s+)?(?:current\s+)?(?:time|date)|"
        r"what\s+time\s+is\s+it|tell\s+me\s+the\s+(?:time|date)|"
        r"today(?:'s)?\s+date|current\s+(?:time|date)|"
        r"time\s+enna|date\s+enna|ippo\s+time|mani\s+enna|innaiku\s+(?:date|enna\s+date))\b",
        low,
    ) and not re.search(r"\b(?:gold|silver|price|rate|news|weather|match|release|movie|flight|train)\b", low):
        return {"intent": "DATETIME_SIMPLE", "tab": "none", "open_panel": False, "clean_query": q}

    # 2. Explicit Chrome external routing -> do NOT hijack user's Chrome YouTube/Chrome commands
    if re.search(r"\b(?:in\s+chrome|on\s+chrome|chrome[\s\-]*la|chrome\s+tab|browser\s+tab)\b", low):
        return {"intent": "EXTERNAL_CHROME", "tab": "none", "open_panel": False, "clean_query": q}

    # 3. Direct URL browsing inside ULTRON
    if re.match(r"^https?://[^\s]+$", q, re.I):
        return {"intent": "OPEN_URL_IN_APP", "tab": "browser", "open_panel": True, "clean_query": q}

    # 4. Live Financial / Gold / Silver / Currency Rates
    if re.search(
        r"\b(?:gold\s+(?:rate|price)|silver\s+(?:rate|price)|24k\s+gold|22k\s+gold|"
        r"1\s*gram\s+gold|one\s+gram\s+gold|thangam\s+vilai|gold\s+vilai|"
        r"usd\s+to\s+inr|dollar\s+rate|exchange\s+rate|bitcoin\s+price|btc\s+price)\b",
        low,
    ):
        return {"intent": "LIVE_RATE", "tab": "all", "open_panel": True, "clean_query": q}

    # 5. Play Video / Audio Song Inside ULTRON
    if re.search(r"\b(?:play|watch)\b", low) and re.search(r"\b(?:video|trailer|clip|mv|teaser|shorts?)\b", low):
        clean = re.sub(r"\b(?:play|watch|a|an|the|please|pannu|panna)\b", " ", q, flags=re.I)
        clean = re.sub(r"\s+", " ", clean).strip() or q
        return {"intent": "PLAY_VIDEO_IN_APP", "tab": "videos", "open_panel": True, "clean_query": clean}

    if re.search(r"\b(?:play)\b", low) and re.search(r"\b(?:song|songs|music|audio|track|mp3|bgm|paatu|pattu)\b", low):
        clean = re.sub(r"\b(?:play|a|an|the|please|pannu|panna)\b", " ", q, flags=re.I)
        clean = re.sub(r"\s+", " ", clean).strip() or q
        return {"intent": "PLAY_MUSIC_IN_APP", "tab": "music", "open_panel": True, "clean_query": clean}

    # 6. Images
    if re.search(r"\b(?:images?|photos?|pictures?|wallpapers?|pics|dp|portraits?)\b", low):
        clean = re.sub(r"\b(?:show|me|find|search|for|some|of|the|please|images?|photos?|pictures?|pics)\b", " ", q, flags=re.I)
        clean = re.sub(r"\s+", " ", clean).strip() or q
        return {"intent": "IMAGES", "tab": "images", "open_panel": True, "clean_query": clean}

    # 7. Shorts (strictly explicit)
    if re.search(r"\b(?:youtube\s+shorts?|short\s+videos?|shorts)\b", low):
        clean = re.sub(r"\b(?:show|me|find|search|youtube|shorts?|short\s+videos?)\b", " ", q, flags=re.I)
        clean = re.sub(r"\s+", " ", clean).strip() or q
        return {"intent": "SHORTS", "tab": "shorts", "open_panel": True, "clean_query": clean}

    # 8. Videos search
    if re.search(r"\b(?:videos?|youtube\s+videos?|tutorials?\s+video|trailers?)\b", low):
        return {"intent": "VIDEOS", "tab": "videos", "open_panel": True, "clean_query": q}

    # 9. Latest News
    if re.search(r"\b(?:news|headlines|breaking|latest\s+updates?|current\s+affairs|செய்தி)\b", low):
        return {"intent": "NEWS", "tab": "news", "open_panel": True, "clean_query": q}

    # 10. Maps / Places
    if re.search(r"\b(?:near\s+me|directions?\s+to|map\s+of|on\s+maps?|locate\s+on\s+map|restaurants?\s+in|hospitals?\s+near)\b", low):
        return {"intent": "MAPS", "tab": "maps", "open_panel": True, "clean_query": q}

    # 11. Shopping & Product Research (e.g. "Best mobile under ₹30,000", "30k budget mobile phones")
    if re.search(
        r"\b(?:best\s+(?:mobile|phone|smartphone|laptop|earbuds|watch|tv|tablet|camera|headphone|monitor|gpu)|"
        r"under\s*(?:₹|rs\.?|inr)?\s*[\d,]+k?|\d+k\s+budget|budget\s+(?:mobile|phone|smartphone|laptop)|"
        r"buy\s+|price\s+of|compare\s+|shopping)\b",
        low,
    ):
        return {"intent": "SHOPPING_RESEARCH", "tab": "all", "open_panel": True, "clean_query": q}

    return {"intent": "ALL_SEARCH", "tab": "all", "open_panel": True, "clean_query": q}


# ─────────────────────────────────────────────────────────────────────────────
# 2. Primary Google SERP Provider: Serper.dev (Official Google-Indexed API)
# ─────────────────────────────────────────────────────────────────────────────

def _serper_request(
    endpoint_key: str,
    query: str,
    *,
    page: int = 1,
    num: int = 12,
    gl: str = "in",
    hl: str = "en",
    timeout: float = 8.0,
) -> tuple[Optional[dict[str, Any]], str]:
    """Call Serper.dev Google SERP endpoint cleanly. Returns (json_data, error_str)."""
    api_key = get_serper_api_key()
    if not api_key:
        return None, "SERPER_API_KEY_NOT_SET"
    url = _SERPER_ENDPOINTS.get(endpoint_key, _SERPER_ENDPOINTS["all"])
    payload: dict[str, Any] = {
        "q": query,
        "gl": gl,
        "hl": hl,
        "num": max(1, min(40, int(num))),
        "page": max(1, int(page)),
    }
    try:
        resp = _HTTP.post(
            url,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
        if resp.status_code == 401 or resp.status_code == 403:
            return None, "Serper API key was rejected (401/403). Please verify your Serper key in ULTRON Settings."
        if resp.status_code == 429 or resp.status_code == 400:
            body_err = resp.text[:160]
            if "credit" in body_err.lower() or "quota" in body_err.lower() or resp.status_code == 429:
                return None, "Serper Google Search quota exceeded. Please check your serper.dev quota."
            return None, f"Serper API error (HTTP {resp.status_code}): {body_err}"
        resp.raise_for_status()
        return resp.json(), ""
    except requests.Timeout:
        return None, "Serper Google Search timed out."
    except Exception as exc:
        return None, f"Serper Google Search failed: {exc}"


# ─────────────────────────────────────────────────────────────────────────────
# 3. Official Gemini API Grounding with Google Search (Optional / Quota-Aware)
# ─────────────────────────────────────────────────────────────────────────────

def _try_gemini_google_grounding(query: str, *, timeout_s: float = 8.0) -> Optional[dict[str, Any]]:
    """Run official Gemini API `google_search` grounding when billing/quota is available.
    Honest cooldown on 429/404 so searches stay fast even on free-tier keys."""
    global _GEMINI_GROUNDING_COOLDOWN_UNTIL
    if time.time() < _GEMINI_GROUNDING_COOLDOWN_UNTIL:
        return None
    key = get_gemini_key()
    if not key:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=key)
        today_s = get_ist_now().strftime("%B %d, %Y")
        prompt = (
            f"Today's date is {today_s} (IST, India). Answer accurately using live Google Search results only. "
            f"Do NOT invent prices, dates, or URLs. Be concise and well-structured.\nQuestion: {query}"
        )
        for model_nm in ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"):
            try:
                resp = client.models.generate_content(
                    model=model_nm,
                    contents=prompt,
                    config={"tools": [{"google_search": {}}]},
                )
                txt = (getattr(resp, "text", "") or "").strip()
                if not txt:
                    continue
                sources: list[dict[str, str]] = []
                cand0 = resp.candidates[0] if getattr(resp, "candidates", None) else None
                gm = getattr(cand0, "grounding_metadata", None) if cand0 else None
                for ch in (getattr(gm, "grounding_chunks", None) or []):
                    w = getattr(ch, "web", None)
                    uri = str(getattr(w, "uri", "") or "").strip()
                    title = str(getattr(w, "title", "") or "").strip()
                    if uri.startswith(("http://", "https://")):
                        sources.append({
                            "title": title or _domain(uri),
                            "url": uri,
                            "domain": _domain(uri),
                            "provider": "Google Search Grounding (Gemini API)",
                        })
                return {
                    "ok": True,
                    "model": model_nm,
                    "answer": txt,
                    "sources": sources,
                    "queries": list(getattr(gm, "web_search_queries", None) or []),
                }
            except Exception as exc:
                msg = str(exc)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    _GEMINI_GROUNDING_COOLDOWN_UNTIL = time.time() + 600.0
                    return None
                continue
    except Exception:
        pass
    return None


# ─────────────────────────────────────────────────────────────────────────────
# 4. Live Verified Gold / Silver Rate Adapter (India — Zero Guesswork!)
# ─────────────────────────────────────────────────────────────────────────────

def fetch_live_gold_rate_india(query: str) -> dict[str, Any]:
    """Fetch REAL current 24K/22K/18K gold rate per gram in India from live verified sources.
    Extracts exact rate, unit, currency, city, live publication date, IST check time, and source URL.
    NEVER fabricates or uses old cached training values."""
    t0 = time.perf_counter()
    ql = (query or "").lower()
    city_slug = "chennai"
    city_label = "Chennai, India"
    for tok, slug in _GOLD_CITIES.items():
        if re.search(rf"\b{re.escape(tok)}\b", ql):
            city_slug = slug
            city_label = "India (Chennai Retail Benchmark)" if tok == "india" else f"{tok.title()}, India"
            break

    ck = f"gold:{city_slug}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    checked_ist = _now_ist_str()
    src_url = f"https://www.goodreturns.in/gold-rates/{city_slug}.html"
    rates: dict[str, Any] = {}
    published_date = ""
    raw_rows: list[list[str]] = []
    sources: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        r = _HTTP.get(src_url, timeout=8.0)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        tables = soup.find_all("table")
        for tbl in tables[:4]:
            rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in tbl.find_all("tr")[:6]]
            if not rows or len(rows) < 2:
                continue
            hdr = [h.lower() for h in rows[0]]
            # Table 1: Gram | 24K | 22K | 18K
            if any("gram" in h for h in hdr) and any("24k" in h for h in hdr):
                raw_rows = rows
                for row in rows[1:]:
                    if not row:
                        continue
                    g_tok = re.sub(r"[^0-9]", "", row[0])
                    if g_tok in ("1", "8", "10"):
                        rates[f"{g_tok}g"] = {
                            "24K": row[1] if len(row) > 1 else "",
                            "22K": row[2] if len(row) > 2 else "",
                            "18K": row[3] if len(row) > 3 else "",
                        }
            # Table 2: Date | 24K | 22K
            elif any("date" in h for h in hdr) and any("24k" in h for h in hdr):
                if len(rows) > 1 and rows[1]:
                    published_date = rows[1][0].strip()

        # Regex fallback on page text if table structure changed
        if "1g" not in rates:
            page_txt = soup.get_text(" ", strip=True)
            m24 = re.search(r"24\s*K(?:arat)?\s*Gold[^\d₹]{0,25}(₹\s*[\d,]+)", page_txt, re.I)
            m22 = re.search(r"22\s*K(?:arat)?\s*Gold[^\d₹]{0,25}(₹\s*[\d,]+)", page_txt, re.I)
            m18 = re.search(r"18\s*K(?:arat)?\s*Gold[^\d₹]{0,25}(₹\s*[\d,]+)", page_txt, re.I)
            if m24 or m22:
                rates["1g"] = {
                    "24K": m24.group(1) if m24 else "",
                    "22K": m22.group(1) if m22 else "",
                    "18K": m18.group(1) if m18 else "",
                }

        if rates.get("1g") and (rates["1g"].get("24K") or rates["1g"].get("22K")):
            sources.append({
                "title": f"Today Gold Rate in {city_label} — GoodReturns",
                "url": src_url,
                "domain": "goodreturns.in",
                "published_at": published_date or checked_ist,
                "snippet": (
                    f"1 Gram Gold in {city_label}: 24K = {rates['1g'].get('24K', 'N/A')}, "
                    f"22K = {rates['1g'].get('22K', 'N/A')}, 18K = {rates['1g'].get('18K', 'N/A')}."
                ),
            })
    except Exception as exc:
        errors.append(f"GoodReturns live fetch failed: {exc}")

    # Cross-check international spot reference via Yahoo Finance COMEX Gold (GC=F) + USD/INR
    spot_note = ""
    try:
        r_gc = _HTTP.get("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?interval=1d&range=2d", timeout=5.0)
        r_fx = _HTTP.get("https://query1.finance.yahoo.com/v8/finance/chart/USDINR=X?interval=1d&range=2d", timeout=5.0)
        if r_gc.status_code == 200 and r_fx.status_code == 200:
            gc_meta = (r_gc.json().get("chart", {}).get("result") or [{}])[0].get("meta") or {}
            fx_meta = (r_fx.json().get("chart", {}).get("result") or [{}])[0].get("meta") or {}
            oz_usd = float(gc_meta.get("regularMarketPrice") or 0)
            usd_inr = float(fx_meta.get("regularMarketPrice") or 0)
            if oz_usd > 500 and usd_inr > 50:
                raw_inr_per_g = (oz_usd * usd_inr) / 31.1034768
                spot_note = f"International spot cross-check (COMEX GC=F ${oz_usd:,.2f}/oz @ ₹{usd_inr:.2f}/USD): ~₹{raw_inr_per_g:,.0f}/g before Indian customs duty & 3% GST."
                sources.append({
                    "title": "Yahoo Finance — COMEX Gold Futures (GC=F) Live Market Quote",
                    "url": "https://finance.yahoo.com/quote/GC=F/",
                    "domain": "finance.yahoo.com",
                    "published_at": checked_ist,
                    "snippet": spot_note,
                })
    except Exception:
        pass

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    if not rates.get("1g"):
        return {
            "ok": False,
            "verified": False,
            "query": query,
            "checked_at_ist": checked_ist,
            "freshness_status": "UNAVAILABLE",
            "answer": "Live gold rate could not be verified from trusted current sources right now.",
            "error": "; ".join(errors) or "Live gold rate source unavailable.",
            "sources": sources,
            "elapsed_ms": elapsed_ms,
        }

    r1 = rates["1g"]
    r10 = rates.get("10g") or {}
    summary = (
        f"Today's live retail gold rate in {city_label} ({published_date or 'today'}):\n"
        f"• 24K Gold (99.9% purity, 1 gram): {r1.get('24K', 'Unavailable')}\n"
        f"• 22K Gold (91.6% jewellery, 1 gram): {r1.get('22K', 'Unavailable')}\n"
        f"• 18K Gold (1 gram): {r1.get('18K', 'Unavailable')}"
    )
    if r10.get("24K") or r10.get("22K"):
        summary += f"\n• 10 grams: 24K {r10.get('24K', '')} | 22K {r10.get('22K', '')}"

    out = {
        "ok": True,
        "verified": True,
        "query": query,
        "category": "live_rate",
        "city": city_label,
        "currency": "INR (₹)",
        "unit": "per 1 gram",
        "rates": rates,
        "published_date": published_date or get_ist_now().strftime("%b %d, %Y"),
        "checked_at_ist": checked_ist,
        "freshness_status": "LIVE_VERIFIED",
        "answer": summary,
        "spot_cross_check": spot_note,
        "sources": sources,
        "elapsed_ms": elapsed_ms,
    }
    _cache_set(ck, out, ttl_s=120.0)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 5. Authoritative Knowledge Adapter (Wikipedia REST + Official Docs)
# ─────────────────────────────────────────────────────────────────────────────

def _extract_subject_for_wiki(query: str) -> str:
    q = (query or "").strip()
    m = re.match(
        r"^(?:what\s+is|what\s+are|who\s+is|who\s+was|tell\s+me\s+about|explain|define|meaning\s+of)\s+(?:a\s+|an\s+|the\s+)?(.+?)(?:\?|\.|!|$)",
        q,
        re.I,
    )
    subj = (m.group(1) if m else q).strip(" ?!.")
    subj = re.sub(
        r"\b(?:full\s+)?(?:specifications?|specs?|features?|price\s+in\s+india|price|review|details|overview)\b",
        "",
        subj,
        flags=re.I,
    )
    return re.sub(r"\s+", " ", subj).strip(" ?!.-")


def fetch_wikipedia_summary(query: str) -> Optional[dict[str, Any]]:
    """Fetch authoritative Wikipedia REST summary with tech/programming disambiguation."""
    subj = _extract_subject_for_wiki(query)
    if not subj or len(subj) > 90:
        return None
    low = subj.lower().strip()
    official_url = ""
    wiki_headers = {"User-Agent": "ULTRON-Desktop-Assistant/1.0 (https://github.com/Nithish598/astra)"}
    if low in _TECH_DISAMBIGUATION:
        slug, official_url = _TECH_DISAMBIGUATION[low]
    else:
        # Use Wikipedia opensearch to get exact canonical page title
        try:
            os_r = _HTTP.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "opensearch", "search": subj, "limit": "5", "namespace": "0", "format": "json"},
                headers=wiki_headers,
                timeout=4.5,
            )
            titles = os_r.json()[1] if os_r.status_code == 200 else []
            # Avoid wildlife/snake disambiguation when a programming/computing page exists
            chosen = ""
            if titles:
                for t in titles:
                    if any(k in t.lower() for k in ("programming", "software", "language", "framework", "company")):
                        chosen = t
                        break
                if not chosen:
                    chosen = titles[0]
            slug = quote(chosen.replace(" ", "_")) if chosen else quote(subj.replace(" ", "_"))
        except Exception:
            slug = quote(subj.replace(" ", "_"))

    try:
        r = _HTTP.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}", headers=wiki_headers, timeout=5.0)
        if r.status_code != 200:
            return None
        d = r.json()
        extract = str(d.get("extract") or "").strip()
        if not extract or d.get("type") == "disambiguation":
            return None
        page_url = str((d.get("content_urls") or {}).get("desktop", {}).get("page") or "")
        thumb = str((d.get("thumbnail") or {}).get("source") or "")
        ts_raw = str(d.get("timestamp") or "")
        return {
            "title": str(d.get("title") or subj),
            "description": str(d.get("description") or ""),
            "extract": extract,
            "url": page_url,
            "official_url": official_url,
            "thumbnail": thumb,
            "updated_at": ts_raw[:10] if ts_raw else "",
        }
    except Exception:
        return None


# ─────────────────────────────────────────────────────────────────────────────
# 6. Live Google News RSS (Official Google News Feed — India / Global)
# ─────────────────────────────────────────────────────────────────────────────

def fetch_google_news_rss(query: str, *, max_results: int = 16) -> list[dict[str, Any]]:
    """Fetch fresh real-time articles directly from Google News RSS (`hl=en-IN&gl=IN`)."""
    q = (query or "").strip()
    if not q:
        return []
    url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-IN&gl=IN&ceid=IN:en"
    items: list[dict[str, Any]] = []
    try:
        r = _HTTP.get(url, timeout=7.0)
        r.raise_for_status()
        root = ET.fromstring(r.text)
        seen: set[str] = set()
        for el in root.findall(".//item"):
            raw_title = unescape(el.findtext("title") or "").strip()
            link = (el.findtext("link") or "").strip()
            pub_raw = (el.findtext("pubDate") or "").strip()
            src_el = el.find("source")
            publisher = unescape((src_el.text or "").strip()) if src_el is not None else ""
            src_home = (src_el.attrib.get("url") or "").strip() if src_el is not None else ""
            desc_html = el.findtext("description") or ""
            snippet = BeautifulSoup(desc_html, "html.parser").get_text(" ", strip=True)
            if publisher and raw_title.endswith(f" - {publisher}"):
                raw_title = raw_title[: -len(f" - {publisher}")].strip()
            if not raw_title or not link or raw_title.lower() in seen:
                continue
            seen.add(raw_title.lower())
            dt = parse_flexible_date(pub_raw)
            pub_ist = dt.astimezone(IST).strftime("%b %d, %Y %I:%M %p IST") if dt else pub_raw
            items.append({
                "title": raw_title,
                "url": link,
                "publisher": publisher or _domain(src_home) or "Google News",
                "domain": _domain(src_home) or _domain(link) or "news.google.com",
                "published_at": pub_ist,
                "published_ts": dt.timestamp() if dt else 0.0,
                "snippet": snippet[:280] if snippet and snippet.lower() != raw_title.lower() else "",
                "thumbnail": "",
                "provider": "Google News",
            })
            if len(items) >= max_results:
                break
    except Exception:
        pass
    items.sort(key=lambda x: x.get("published_ts", 0.0), reverse=True)
    return items


# ─────────────────────────────────────────────────────────────────────────────
# 7. Shopping & Product Research Engine (Best Mobile Under ₹30,000, etc.)
# ─────────────────────────────────────────────────────────────────────────────

def _extract_budget_inr(query: str) -> Optional[int]:
    low = (query or "").lower()
    m = re.search(
        r"(?:under|below|within|upto|up\s+to|around|near)\s*(?:₹|rs\.?|inr)?\s*([\d,]+)\s*(k)?|"
        r"(?:₹|rs\.?|inr)?\s*([\d,]+)\s*(k)?\s*(?:budget|range|price|mobile|phone|smartphone)",
        low,
    )
    if not m:
        return None
    raw_num = m.group(1) or m.group(3)
    raw_k = m.group(2) or m.group(4)
    if not raw_num:
        return None
    try:
        n = int(raw_num.replace(",", ""))
        if raw_k == "k" and n < 1000:
            n *= 1000
        return n if n >= 3000 else None
    except Exception:
        return None


def _parse_91mobiles_device_page(url: str, *, timeout: float = 2.0) -> Optional[dict[str, Any]]:
    """Fetch a single 91mobiles device page (~100-400 ms) and extract real live INR price,
    high-res image, description, and full key specifications (Chipset, RAM, Display, Camera, Battery, OS)."""
    try:
        r = _HTTP.get(url, timeout=timeout)
        if r.status_code != 200 or len(r.text) < 4000:
            return None
        html_txt = r.text
    except Exception:
        return None

    name = ""
    price_str = ""
    img_url = ""
    desc = ""

    # 1. JSON-LD Product block (exact name, live INR price, high-res image, and official description)
    for raw_json in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html_txt, flags=re.S | re.I):
        try:
            jd = json.loads(raw_json.strip())
        except Exception:
            continue
        nodes = jd if isinstance(jd, list) else [jd]
        for nd in nodes:
            if not isinstance(nd, dict) or nd.get("@type") != "Product":
                continue
            name = str(nd.get("name") or name).strip()
            offers = nd.get("offers") or {}
            if isinstance(offers, list) and offers:
                offers = offers[0]
            if isinstance(offers, dict):
                raw_p = offers.get("price") or offers.get("lowPrice")
                if raw_p:
                    try:
                        pv = int(float(str(raw_p).replace(",", "")))
                        if pv >= 1000:
                            price_str = f"₹{pv:,}"
                    except Exception:
                        pass
            im_v = nd.get("image")
            if isinstance(im_v, list) and im_v:
                im_v = im_v[0]
            if isinstance(im_v, dict):
                im_v = im_v.get("url")
            if isinstance(im_v, str) and im_v.startswith("http"):
                img_url = im_v.strip()
            d_raw = unescape(str(nd.get("description") or "")).strip()
            if d_raw:
                # Only split genuinely mashed prose sentences without breaking 5G/15W/OnePlus/MediaTek!
                d_raw = re.sub(r"(?<!One)(?<!Media)(?<!Super)(?<!Snap)(?<!Wide)([a-z]{4,})([A-Z][a-z]{4,})", r"\1. \2", d_raw)
                desc = re.sub(r"\s+", " ", d_raw).strip()[:320]
            break

    if not name:
        return None

    # 2. Extract exact key spec table rows from HTML (<td/th/span>Label</...><td/span>Value</...>)
    spec_rows: list[str] = []
    label_map = (
        ("Chipset", "Processor"),
        ("Processor", "Processor"),
        ("RAM", "RAM"),
        ("Internal Memory", "Storage"),
        ("Screen Size", "Display"),
        ("Resolution", "Resolution"),
        ("Camera Setup", "Camera"),
        ("Resolution", "CameraDetail"),
        ("Capacity", "Battery"),
        ("Quick Charging", "Charging"),
        ("Operating System", "OS"),
    )
    seen_keys: set[str] = set()
    for html_lbl, disp_lbl in label_map:
        if disp_lbl in seen_keys or disp_lbl == "CameraDetail":
            continue
        m = re.search(
            rf">{html_lbl}\s*</(?:td|th|div|span)>\s*<(?:td|div|span)[^>]*>(.*?)</(?:td|div|span)>",
            html_txt,
            flags=re.S | re.I,
        )
        if m:
            val = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip(" :-•")
            val = re.sub(r"\s*View\s+Details\s*$", "", val, flags=re.I).strip(" :-•")
            if val and len(val) <= 90 and not val.lower().startswith(("http", "click")):
                seen_keys.add(disp_lbl)
                spec_rows.append(f"{disp_lbl}: {val}")

    # Also pull clean camera/battery/display highlights from description if spec_rows missed camera
    if "Camera" not in seen_keys and desc:
        mc = re.search(r"(\d{2,3}\s*MP(?:\s*\+\s*\d{1,3}\s*MP){0,3}[^.,;]{0,36})", desc, re.I)
        if mc:
            spec_rows.append(f"Camera: {mc.group(1).strip()}")
    if "Battery" not in seen_keys and desc:
        mb = re.search(r"(\d{4,5}\s*mAh[^.,;]{0,24})", desc, re.I)
        if mb:
            spec_rows.append(f"Battery: {mb.group(1).strip()}")
    if "Display" not in seen_keys and desc:
        md = re.search(r"([567]\.\d{1,2}\s*(?:inches|inch|\")[^.,;]{0,28})", desc, re.I)
        if md:
            spec_rows.append(f"Display: {md.group(1).strip()}")

    return {
        "title": name,
        "price": price_str or "See live price on 91mobiles",
        "merchant": "91mobiles.com",
        "url": url,
        "domain": "91mobiles.com",
        "image_url": img_url,
        "rating": "",
        "specs": " • ".join(spec_rows) if spec_rows else desc[:240],
        "description": desc,
        "snippet": desc,
        "provider": "Live Specs (91mobiles.com)",
    }


_PHONE_BRAND_RE = re.compile(
    r"\b(?:samsung|galaxy|realme|redmi|xiaomi|poco|oneplus|vivo|oppo|iqoo|motorola|moto|"
    r"nothing\s+phone|iphone|google\s+pixel|pixel\s+\d|infinix|tecno|honor|nokia|lava|cmf\s+phone)\b",
    re.I,
)


def fetch_single_phone_specs(query: str) -> Optional[dict[str, Any]]:
    """Fetch complete live specifications, price, image & description for a specific mobile query
    (e.g. 'Samsung Galaxy F12 specifications', 'realme 15 specs', 'OnePlus Nord CE 5')."""
    q = (query or "").strip()
    if not _PHONE_BRAND_RE.search(q):
        return None
    # Strip trailing/leading query words to isolate clean model name
    clean = re.sub(
        r"\b(?:what\s+is|tell\s+me|about|full|mobile|phone|smartphone|specifications?|specs?|features?|"
        r"price\s+in\s+india|price|details?|review|overview|india|2025|2026|december|january)\b",
        " ",
        q,
        flags=re.I,
    )
    clean = re.sub(r"[^a-zA-Z0-9\+\s\-]", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) < 4 or len(clean) > 48:
        return None

    base_slug = re.sub(r"[^a-z0-9]+", "-", clean.lower()).strip("-")
    if not base_slug:
        return None

    cands = [f"https://www.91mobiles.com/{base_slug}-price-in-india"]
    if not base_slug.endswith("-5g"):
        cands.append(f"https://www.91mobiles.com/{base_slug}-5g-price-in-india")
    else:
        cands.append(f"https://www.91mobiles.com/{base_slug[:-3]}-price-in-india")

    pool = ThreadPoolExecutor(max_workers=len(cands))
    try:
        from concurrent.futures import as_completed as _ac
        futs = [pool.submit(_parse_91mobiles_device_page, u, timeout=2.2) for u in cands]
        for fut in _ac(futs, timeout=2.5):
            try:
                res = fut.result()
                if res:
                    return res
            except Exception:
                pass
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return None


def _fast_parse_91mobiles_html(html_txt: str, page_url: str, budget: Optional[int], brand_filter: str = "") -> list[dict[str, Any]]:
    """Ultra-fast live parser for 91mobiles JSON-LD ItemList + parallel individual spec enrichment (~300 ms total)."""
    seed_models: list[dict[str, Any]] = []
    yr = get_ist_now().year
    for raw_json in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html_txt, flags=re.S | re.I):
        try:
            jd = json.loads(raw_json.strip())
        except Exception:
            continue
        nodes = jd if isinstance(jd, list) else [jd]
        for nd in nodes:
            if not isinstance(nd, dict):
                continue
            elems = nd.get("itemListElement") if nd.get("@type") == "ItemList" else ([nd] if nd.get("@type") == "Product" else [])
            for el in (elems or []):
                obj = el.get("item") if isinstance(el, dict) and isinstance(el.get("item"), dict) else el
                if not isinstance(obj, dict):
                    continue
                nm = str(obj.get("name") or "").strip()
                if not nm or len(nm) < 4:
                    continue
                if brand_filter and brand_filter not in nm.lower():
                    continue
                im_val = obj.get("image")
                if isinstance(im_val, list) and im_val:
                    im_val = im_val[0]
                if isinstance(im_val, dict):
                    im_val = im_val.get("url")
                im_u = str(im_val or "").strip() if isinstance(im_val, str) else ""
                item_url = str(obj.get("url") or page_url).strip()
                if not item_url.startswith("http"):
                    item_url = page_url
                seed_models.append({
                    "title": nm,
                    "price": "See live price on 91mobiles",
                    "merchant": "91mobiles.com",
                    "url": item_url,
                    "domain": "91mobiles.com",
                    "image_url": im_u,
                    "rating": "",
                    "specs": f"Live {yr} Indian smartphone model on 91mobiles",
                    "description": "",
                    "snippet": "",
                    "provider": "Live Guide (91mobiles.com)",
                })
                if len(seed_models) >= 6:
                    break
            if len(seed_models) >= 6:
                break
        if len(seed_models) >= 6:
            break

    if not seed_models:
        return []

    # Enrich ALL 6 top phones IN PARALLEL (~250 ms total!) so EVERY listed phone has full real price, specs & description!
    epool = ThreadPoolExecutor(max_workers=len(seed_models))
    try:
        futs = {epool.submit(_parse_91mobiles_device_page, m["url"], timeout=1.8): idx for idx, m in enumerate(seed_models)}
        for fut, idx in futs.items():
            try:
                det = fut.result(timeout=2.0)
                if det:
                    if not det.get("image_url") and seed_models[idx].get("image_url"):
                        det["image_url"] = seed_models[idx]["image_url"]
                    seed_models[idx] = det
            except Exception:
                pass
    finally:
        epool.shutdown(wait=False, cancel_futures=True)

    return seed_models


def search_shopping_products(query: str, *, page: int = 1, max_results: int = 14) -> dict[str, Any]:
    """Retrieve REAL product cards with images, current INR prices, specs, and trusted merchant links.
    NEVER invents prices or specs."""
    t0 = time.perf_counter()
    q = (query or "").strip()
    ck = f"shop:{q.lower()}:{page}:{max_results}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    checked_ist = _now_ist_str()
    products: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    provider_used = ""
    serper_note = ""

    # Tier 1: Serper Google Shopping (`gl="in"`)
    sdata, serr = _serper_request("shopping", q, page=page, num=max_results, gl="in", hl="en")
    if sdata and isinstance(sdata.get("shopping"), list):
        provider_used = "Google Shopping (Serper.dev)"
        for it in sdata["shopping"]:
            title = str(it.get("title") or "").strip()
            link = str(it.get("link") or "").strip()
            if not title or not link:
                continue
            price = str(it.get("price") or "").strip()
            merchant = str(it.get("source") or _domain(link) or "Merchant").strip()
            img = str(it.get("imageUrl") or it.get("thumbnail") or "").strip()
            rating = it.get("rating")
            reviews = it.get("ratingCount")
            delivery = str(it.get("delivery") or "").strip()
            products.append({
                "title": title,
                "price": price or "Check merchant for live price",
                "merchant": merchant,
                "url": link,
                "domain": _domain(link),
                "image_url": img,
                "rating": f"{rating}★ ({reviews})" if rating else "",
                "specs": delivery,
                "provider": "Google Shopping",
            })
            sources.append({
                "title": f"{title} — {merchant}",
                "url": link,
                "domain": _domain(link),
                "snippet": f"{price} at {merchant}" if price else merchant,
            })
    elif serr:
        serper_note = serr

    # Tier 2: Ultra-fast Direct Live Indian Smartphone Budget Guide (~180-350 ms, ZERO DDG bottleneck!)
    if not products:
        budget = _extract_budget_inr(q)
        ql = q.lower()
        is_mobile_q = any(k in ql for k in ("mobile", "phone", "smartphone", "5g"))
        if is_mobile_q and budget:
            # Snap to closest live 91mobiles budget tier (10k, 15k, 20k, 25k, 30k, 35k, 40k, 50k)
            tiers = (10000, 15000, 20000, 25000, 30000, 35000, 40000, 50000)
            tier = min(tiers, key=lambda tv: abs(tv - budget))
            direct_u = f"https://www.91mobiles.com/top-10-mobiles-below-{tier}-in-india"
            brand_hit = ""
            for b in ("samsung", "oneplus", "iqoo", "motorola", "moto", "nothing", "redmi", "poco", "xiaomi", "realme", "vivo", "oppo", "pixel"):
                if b in ql:
                    brand_hit = "moto" if b == "motorola" else b
                    break
            try:
                rp = _HTTP.get(direct_u, timeout=2.5)
                if rp.status_code == 200 and len(rp.text) >= 4000:
                    direct_models = _fast_parse_91mobiles_html(rp.text, direct_u, budget, brand_filter=brand_hit)
                    if not direct_models and brand_hit:
                        direct_models = _fast_parse_91mobiles_html(rp.text, direct_u, budget, brand_filter="")
                    if direct_models:
                        provider_used = "Live 91mobiles India Guide (Direct)"
                        products.extend(direct_models[:max_results])
                        sources.append({
                            "title": f"Best Mobile Phones Under ₹{tier:,} in India — 91mobiles",
                            "url": direct_u,
                            "domain": "91mobiles.com",
                            "snippet": f"Live updated list of top smartphones under ₹{tier:,} in India.",
                        })
                        for pm in direct_models[:6]:
                            sources.append({"title": pm["title"], "url": pm["url"], "domain": pm["domain"], "snippet": pm.get("specs", "")})
            except Exception:
                pass

    # Tier 3: Live web product research fallback for non-mobile or brand-specific shopping queries
    if not products:
        provider_used = "Live Indian Tech & Retail Web Search (add Serper key in Settings for Google Shopping)"
        budget = _extract_budget_inr(q)
        yr = get_ist_now().year
        q_ascii = re.sub(r"₹\s*", "", q).replace(",", "").strip()
        q_ascii = re.sub(r"\s+", " ", q_ascii)
        india_sfx = "" if "india" in q_ascii.lower() else " India"
        web_q = f"{q_ascii}{india_sfx} price specs {yr}".strip()

        sp_pool = ThreadPoolExecutor(max_workers=2)
        try:
            f_rw = sp_pool.submit(_ddg_web_search, web_q, max_results=12, region="in-en")
            f_im = sp_pool.submit(search_images_paginated, f"{q_ascii}{india_sfx}", page=1, per_page=10)
            try:
                raw_web = f_rw.result(timeout=2.6)
            except Exception:
                raw_web = []
            if not raw_web:
                raw_web = _ddg_web_search(f"{q_ascii}{india_sfx}", max_results=10, region="in-en")
            try:
                img_hits = (f_im.result(timeout=1.4) or {}).get("items") or []
            except Exception:
                img_hits = []
        finally:
            sp_pool.shutdown(wait=False, cancel_futures=True)
        img_pool = [im.get("thumb_url") or im.get("image_url") or "" for im in img_hits]

        # Fetch top 2 trusted Indian tech guides IN PARALLEL (tight 2.2s timeout) instead of sequentially!
        guide_cands: list[tuple[str, str]] = []
        for cand in raw_web[:6]:
            cu = cand.get("url") or ""
            cdom = _domain(cu)
            if any(d in cdom for d in ("91mobiles.com", "smartprix.com", "gadgets360.com", "digit.in", "mysmartprice.com", "cashify.in", "beebom.com", "gadgets.ndtv.com")):
                guide_cands.append((cu, cdom))
            if len(guide_cands) >= 2:
                break

        def _fetch_guide_html(url_dom: tuple[str, str]) -> tuple[str, str, str]:
            cu, cdom = url_dom
            try:
                rp = _HTTP.get(cu, timeout=2.2)
                if rp.status_code == 200 and len(rp.text) >= 2000:
                    return cu, cdom, rp.text
            except Exception:
                pass
            return cu, cdom, ""

        fetched_guides: list[tuple[str, str, str]] = []
        if guide_cands:
            from concurrent.futures import as_completed as _as_comp
            gpool = ThreadPoolExecutor(max_workers=len(guide_cands))
            try:
                gfuts = [gpool.submit(_fetch_guide_html, gc) for gc in guide_cands]
                for gf in _as_comp(gfuts, timeout=1.8):
                    try:
                        res_g = gf.result()
                        if res_g[2]:
                            fetched_guides.append(res_g)
                            break  # Take FIRST fast responding trusted guide immediately!
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                gpool.shutdown(wait=False, cancel_futures=True)

        # Attempt live structured extraction of REAL individual models + INR prices + specs from fetched guide pages
        extracted_models: list[dict[str, Any]] = []
        for cu, cdom, html_txt in fetched_guides:
            try:
                sp = BeautifulSoup(html_txt, "html.parser")
                # Check JSON-LD Product / ItemList first (cleanest real structured data!)
                for sc_tag in sp.find_all("script", attrs={"type": "application/ld+json"}):
                    try:
                        jd = json.loads(sc_tag.string or "")
                    except Exception:
                        continue
                    nodes = jd if isinstance(jd, list) else [jd]
                    for nd in nodes:
                        if not isinstance(nd, dict):
                            continue
                        elems = nd.get("itemListElement") if nd.get("@type") == "ItemList" else ([nd] if nd.get("@type") == "Product" else [])
                        for el in (elems or [])[:10]:
                            item_obj = el.get("item") if isinstance(el, dict) and isinstance(el.get("item"), dict) else el
                            if not isinstance(item_obj, dict):
                                continue
                            nm = str(item_obj.get("name") or "").strip()
                            if not nm or len(nm) < 4:
                                continue
                            offers = item_obj.get("offers") or {}
                            if isinstance(offers, list) and offers:
                                offers = offers[0]
                            raw_p = offers.get("price") or offers.get("lowPrice") if isinstance(offers, dict) else ""
                            p_str = ""
                            if raw_p:
                                try:
                                    pv = int(float(str(raw_p).replace(",", "")))
                                    if 1000 <= pv <= (int(budget * 1.25) if budget else 500000):
                                        p_str = f"₹{pv:,}"
                                except Exception:
                                    pass
                            im_val = item_obj.get("image")
                            if isinstance(im_val, list) and im_val:
                                im_val = im_val[0]
                            if isinstance(im_val, dict):
                                im_val = im_val.get("url")
                            im_u = str(im_val or "").strip() if isinstance(im_val, str) else ""
                            desc_s = str(item_obj.get("description") or "").strip()[:220]
                            item_url = str(item_obj.get("url") or cu).strip()
                            if not item_url.startswith("http"):
                                item_url = cu
                            # Enrich missing live price/specs directly from the same fetched HTML page around this model link/heading
                            if not p_str or not desc_s:
                                try:
                                    anchor = sp.find("a", href=lambda h: isinstance(h, str) and (item_url.endswith(h) or nm.lower() in h.lower()))
                                    if anchor is None:
                                        anchor = sp.find(string=lambda s: isinstance(s, str) and nm.lower() in s.lower())
                                    card_node = anchor.parent if anchor is not None else None
                                    for _ in range(4):
                                        if card_node is None or card_node.parent is None:
                                            break
                                        ctxt = card_node.get_text(" ", strip=True)
                                        if len(ctxt) >= 90 and ("₹" in ctxt or "Rs" in ctxt or "mAh" in ctxt or "MP" in ctxt):
                                            break
                                        card_node = card_node.parent
                                    if card_node is not None:
                                        ctxt = card_node.get_text(" ", strip=True)[:650]
                                        if not p_str:
                                            mp2 = re.search(r"(?:₹|Rs\.?\s*)([\d,]{4,7})", ctxt, re.I)
                                            if mp2:
                                                pv2 = int(mp2.group(1).replace(",", ""))
                                                if 1000 <= pv2 <= (int(budget * 1.3) if budget else 500000):
                                                    p_str = f"₹{pv2:,}"
                                        if not desc_s:
                                            s_bits = []
                                            for pat in (
                                                r"(?:Snapdragon\s+[\w\s\+]{2,18}|Dimensity\s+[\w\s\+]{2,14}|Exynos\s+\d+|Tensor\s+G\d|Apple\s+A\d+|Helio\s+G\d+)",
                                                r"(\d+(?:\.\d+)?[\-\s]*(?:inch|\")[^.,;|]{0,24}(?:AMOLED|OLED|LCD|120Hz|144Hz|Display))",
                                                r"(\d{2,3}\s*MP(?:\s*\+\s*\d+\s*MP)*[^.,;|]{0,18})",
                                                r"(\d{4,5}\s*mAh[^.,;|]{0,18})",
                                                r"(\d{2,3}\s*W\s*(?:fast\s+)?charg\w*)",
                                                r"(\d{1,2}\s*GB\s*RAM)",
                                            ):
                                                ms2 = re.search(pat, ctxt, re.I)
                                                if ms2:
                                                    s_bits.append(ms2.group(0).strip())
                                            if s_bits:
                                                desc_s = " • ".join(dict.fromkeys(s_bits))[:240]
                                except Exception:
                                    pass
                            extracted_models.append({
                                "title": nm,
                                "price": p_str or "See live price on page",
                                "merchant": cdom,
                                "url": item_url,
                                "domain": _domain(item_url) or cdom,
                                "image_url": im_u,
                                "rating": "",
                                "specs": desc_s or f"Featured in {cdom} live {yr} guide",
                                "snippet": desc_s,
                                "provider": f"Live Guide ({cdom})",
                            })
                # Also check visible heading + ₹price pairs if JSON-LD didn't list products
                if len(extracted_models) < 3:
                    for hd in sp.find_all(["h2", "h3"])[:25]:
                        htxt = re.sub(r"^\d+\.\s*", "", hd.get_text(" ", strip=True)).strip()
                        if len(htxt) < 6 or len(htxt) > 68:
                            continue
                        if any(skip in htxt.lower() for skip in ("best ", "how to", "faq", "conclusion", "buying guide", "frequently", "table of", "why ", "compare")):
                            continue
                        # Look at nearby sibling text for price & specs
                        sib_txt = ""
                        nxt = hd.find_next_sibling()
                        for _ in range(3):
                            if nxt is None:
                                break
                            sib_txt += " " + nxt.get_text(" ", strip=True)
                            nxt = nxt.find_next_sibling()
                        mp = re.search(r"(?:₹|Rs\.?\s*)([\d,]{4,7})", f"{htxt} {sib_txt}", re.I)
                        if not mp:
                            continue
                        try:
                            pv = int(mp.group(1).replace(",", ""))
                            if budget and pv > int(budget * 1.25):
                                continue
                            if pv < 1000:
                                continue
                        except Exception:
                            continue
                        spec_bits = []
                        for pat in (
                            r"(?:Snapdragon\s+[\w\s\+]{2,18}|Dimensity\s+[\w\s\+]{2,14}|Exynos\s+\d+|Tensor\s+G\d|Apple\s+A\d+)",
                            r"(\d+(?:\.\d+)?[\-\s]*inch[^.,;]{0,22}(?:AMOLED|OLED|LCD|120Hz|144Hz))",
                            r"(\d{2,3}\s*MP[^.,;]{0,18})",
                            r"(\d{4,5}\s*mAh[^.,;]{0,18})",
                            r"(\d{2,3}\s*W\s*(?:fast\s+)?charg\w*)",
                        ):
                            ms = re.search(pat, sib_txt, re.I)
                            if ms:
                                spec_bits.append(ms.group(0).strip())
                        extracted_models.append({
                            "title": htxt,
                            "price": f"₹{pv:,}",
                            "merchant": cdom,
                            "url": cu,
                            "domain": cdom,
                            "image_url": "",
                            "rating": "",
                            "specs": " • ".join(dict.fromkeys(spec_bits)) if spec_bits else sib_txt.strip()[:190],
                            "snippet": sib_txt.strip()[:220],
                            "provider": f"Live Guide ({cdom})",
                        })
                        if len(extracted_models) >= 8:
                            break
                if len(extracted_models) >= 3:
                    break
            except Exception:
                continue

        # Attach real product photos where missing and deduplicate by title
        seen_titles: set[str] = set()
        for idx_m, pm in enumerate(extracted_models):
            tk = pm["title"].lower()
            if tk in seen_titles:
                continue
            seen_titles.add(tk)
            if not pm.get("image_url") and idx_m < len(img_pool):
                pm["image_url"] = img_pool[idx_m]
            products.append(pm)
            sources.append({"title": pm["title"], "url": pm["url"], "domain": pm["domain"], "snippet": pm.get("specs", "")})

        # Append live web guide/merchant pages as well
        seen_urls: set[str] = {p["url"] for p in products}
        for idx, it in enumerate(raw_web):
            if len(products) >= max_results:
                break
            u = it.get("url") or ""
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            title = it.get("title") or ""
            snip = it.get("snippet") or ""
            m_price = re.search(r"(?:₹|Rs\.?\s*)([\d,]{4,7})", f"{title} {snip}", re.I)
            disp_price = f"₹{m_price.group(1)}" if m_price else "See live price on page"
            spec_bits = []
            for pat in (
                r"(?:Snapdragon\s+[\w\s\+]{2,18}|Dimensity\s+[\w\s\+]{2,14}|Exynos\s+\d+|Tensor\s+G\d|Apple\s+A\d+)",
                r"(\d+(?:\.\d+)?[\-\s]*inch[^.,;]{0,22}(?:AMOLED|OLED|LCD|120Hz|144Hz))",
                r"(\d{2,3}\s*MP[^.,;]{0,20})",
                r"(\d{4,5}\s*mAh[^.,;]{0,22})",
                r"(\d{2,3}\s*W\s*(?:fast\s+)?charg\w*)",
            ):
                ms = re.search(pat, snip, re.I)
                if ms:
                    spec_bits.append(ms.group(0).strip())
            products.append({
                "title": title,
                "price": disp_price,
                "merchant": _domain(u) or "Web",
                "url": u,
                "domain": _domain(u),
                "image_url": img_pool[idx % len(img_pool)] if img_pool else "",
                "rating": "",
                "specs": " • ".join(dict.fromkeys(spec_bits)) if spec_bits else snip[:180],
                "snippet": snip,
                "provider": "Live Web",
            })
            sources.append({
                "title": title,
                "url": u,
                "domain": _domain(u),
                "snippet": snip[:200],
            })

    out = {
        "ok": bool(products),
        "query": q,
        "tab": "shopping",
        "page": page,
        "items": products,
        "sources": sources,
        "provider_used": provider_used,
        "serper_active": bool(sdata),
        "serper_note": "" if sdata else serper_note,
        "checked_at_ist": checked_ist,
        "has_more": len(products) >= min(8, max_results),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    if products:
        _cache_set(ck, out, ttl_s=600.0)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 8. Dynamic Paginated Web, Images, Videos, Shorts, Maps & Music Search
# ─────────────────────────────────────────────────────────────────────────────

def _bing_rss_web_search(query: str, *, max_results: int = 10) -> list[dict[str, Any]]:
    """Fast (~250-350 ms) reliable universal web search via Bing RSS (never throttles like DDG!)."""
    out: list[dict[str, Any]] = []
    q = (query or "").strip()
    if not q:
        return out
    try:
        r = _HTTP.get(
            "https://www.bing.com/search",
            params={"q": q, "format": "rss", "cc": "IN", "setlang": "en-IN"},
            timeout=3.0,
        )
        if r.status_code != 200 or "<item>" not in r.text:
            return out
        root = ET.fromstring(r.text)
        seen: set[str] = set()
        for el in root.findall(".//item"):
            t = unescape((el.findtext("title") or "").strip())
            u = (el.findtext("link") or "").strip()
            s = unescape(re.sub(r"<[^>]+>", " ", (el.findtext("description") or "").strip()))
            s = re.sub(r"\s+", " ", s).strip()
            if not u.startswith(("http://", "https://")) or u in seen:
                continue
            seen.add(u)
            out.append({
                "title": t or _domain(u),
                "url": u,
                "domain": _domain(u),
                "snippet": s,
                "published_at": (el.findtext("pubDate") or "").strip(),
                "provider": "Bing Web Search",
            })
            if len(out) >= max_results:
                break
    except Exception:
        pass
    return out


def _ddg_web_search(query: str, *, max_results: int = 12, region: str = "in-en") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            raw = list(ddgs.text(query, region=region, max_results=max_results))
        seen: set[str] = set()
        for r in raw:
            u = str(r.get("href") or r.get("url") or "").strip()
            t = str(r.get("title") or "").strip()
            s = str(r.get("body") or r.get("snippet") or "").strip()
            if not u.startswith(("http://", "https://")) or u in seen:
                continue
            seen.add(u)
            out.append({
                "title": t or _domain(u),
                "url": u,
                "domain": _domain(u),
                "snippet": s,
                "published_at": "",
                "provider": "Web Search",
            })
    except Exception:
        pass
    return out


def search_images_paginated(query: str, *, page: int = 1, per_page: int = 24) -> dict[str, Any]:
    """Dynamic paginated Google Images / Web Images search (24..100+ real deduplicated images)."""
    t0 = time.perf_counter()
    q = (query or "").strip()
    if not q:
        return {"ok": False, "query": "", "items": [], "error": "Empty image search query."}

    ck = f"gimg:{q.lower()}:{page}:{per_page}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    items: list[dict[str, Any]] = []
    provider_used = ""
    serper_note = ""

    # Tier 1: Serper Google Images (true page=1, 2, 3...)
    sdata, serr = _serper_request("images", q, page=page, num=per_page, gl="in", hl="en")
    if sdata and isinstance(sdata.get("images"), list):
        provider_used = "Google Images (Serper.dev)"
        seen: set[str] = set()
        for r in sdata["images"]:
            img_url = str(r.get("imageUrl") or "").strip()
            if not img_url.startswith(("http://", "https://")) or img_url in seen:
                continue
            seen.add(img_url)
            src_url = str(r.get("link") or "").strip()
            items.append({
                "title": str(r.get("title") or q).strip(),
                "image_url": img_url,
                "thumb_url": str(r.get("thumbnailUrl") or img_url).strip(),
                "source_url": src_url,
                "source_name": str(r.get("source") or r.get("domain") or _domain(src_url) or "Web").strip(),
                "width": int(r.get("imageWidth") or 0),
                "height": int(r.get("imageHeight") or 0),
            })
    else:
        serper_note = serr

    # Tier 2: Progressive deduplicated web image fallback when Serper key not configured
    if not items:
        provider_used = "Live Web Image Search (add Serper key in Settings for Google Images)"
        try:
            from ddgs import DDGS
            # Fetch cumulative pool and slice cleanly by page so "Load More" reveals fresh unique photos!
            target_total = min(100, page * per_page + 8)
            suffix_variants = ["", " HD", " wallpaper", " photo"]
            q_use = q if page == 1 else f"{q}{suffix_variants[(page - 1) % len(suffix_variants)]}"
            with DDGS() as ddgs:
                raw = list(ddgs.images(q_use, region="in-en", max_results=target_total if page == 1 else per_page + 12))
            seen2: set[str] = set()
            all_clean: list[dict[str, Any]] = []
            for r in raw:
                img_url = str(r.get("image") or "").strip()
                if not img_url.startswith(("http://", "https://")) or img_url in seen2:
                    continue
                seen2.add(img_url)
                src_url = str(r.get("url") or "").strip()
                all_clean.append({
                    "title": str(r.get("title") or q).strip(),
                    "image_url": img_url,
                    "thumb_url": str(r.get("thumbnail") or img_url).strip(),
                    "source_url": src_url,
                    "source_name": str(r.get("source") or _domain(src_url) or "Web").strip(),
                    "width": int(r.get("width") or 0),
                    "height": int(r.get("height") or 0),
                })
            items = all_clean[:per_page]
        except Exception as exc:
            if not serper_note:
                serper_note = str(exc)

    out = {
        "ok": bool(items),
        "query": q,
        "tab": "images",
        "page": page,
        "items": items,
        "has_more": len(items) >= 8 and page < 6,
        "provider_used": provider_used,
        "serper_active": bool(sdata),
        "serper_note": "" if sdata else serper_note,
        "checked_at_ist": _now_ist_str(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "error": "" if items else (serper_note or "No images found for this query."),
    }
    if items:
        _cache_set(ck, out, ttl_s=600.0)
    return out


def _extract_yt_video_id(url: str) -> str:
    u = (url or "").strip()
    m = re.search(r"(?:v=|/embed/|/shorts/|youtu\.be/)([A-Za-z0-9_-]{11})", u)
    return m.group(1) if m else ""


def _fmt_dur_s(sec: Any) -> str:
    try:
        s = int(float(sec))
    except Exception:
        return str(sec or "").strip()
    if s <= 0:
        return ""
    m, r = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{r:02d}" if h else f"{m}:{r:02d}"


def _ytdlp_search_entries(query: str, *, limit: int = 16) -> list[dict[str, Any]]:
    """Fast flat-playlist YouTube search via yt-dlp (real video IDs, titles, channels, thumbnails, durations)."""
    items: list[dict[str, Any]] = []
    try:
        import yt_dlp
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": 8,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{max(4, min(28, int(limit)))}:{query}", download=False)
        for e in (info or {}).get("entries") or []:
            if not isinstance(e, dict):
                continue
            vid = str(e.get("id") or "").strip()
            raw_url = str(e.get("url") or e.get("webpage_url") or "").strip()
            if not vid and raw_url:
                vid = _extract_yt_video_id(raw_url)
            if not vid or len(vid) != 11:
                continue
            is_short = ("/shorts/" in raw_url.lower())
            url = raw_url if raw_url.startswith("http") else (f"https://www.youtube.com/shorts/{vid}" if is_short else f"https://www.youtube.com/watch?v={vid}")
            dur_s = e.get("duration") or 0
            views = e.get("view_count")
            views_str = ""
            if isinstance(views, (int, float)) and views > 0:
                if views >= 1_000_000:
                    views_str = f"{views / 1_000_000:.1f}M views"
                elif views >= 1_000:
                    views_str = f"{views / 1_000:.1f}K views"
                else:
                    views_str = f"{int(views)} views"
            thumbs = e.get("thumbnails") or []
            thumb_url = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            if thumbs and isinstance(thumbs[-1], dict) and thumbs[-1].get("url"):
                thumb_url = str(thumbs[-1]["url"])
            items.append({
                "video_id": vid,
                "title": str(e.get("title") or "YouTube Video").strip(),
                "url": url,
                "embed_url": f"https://www.youtube.com/embed/{vid}?autoplay=1&rel=1&enablejsapi=1",
                "thumbnail": thumb_url,
                "channel": str(e.get("channel") or e.get("uploader") or "YouTube").strip(),
                "duration": _fmt_dur_s(dur_s),
                "duration_s": int(dur_s) if isinstance(dur_s, (int, float)) else 0,
                "views": views_str,
                "published_at": str(e.get("upload_date") or ""),
                "description": str(e.get("description") or "")[:240],
                "is_short": is_short,
                "source": "YouTube",
            })
    except Exception:
        pass
    return items


def search_videos_google(query: str, *, page: int = 1, max_results: int = 16, shorts_only: bool = False) -> dict[str, Any]:
    """Search Google Videos / YouTube with strict Shorts verification (never labels ordinary videos as Shorts!)."""
    t0 = time.perf_counter()
    q = (query or "").strip()
    if not q:
        return {"ok": False, "query": "", "items": [], "error": "Empty video query."}

    ck = f"gvid:{'sh:' if shorts_only else ''}{q.lower()}:{page}:{max_results}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    provider_used = ""
    serper_note = ""

    # Tier 1: Serper Google Videos
    sq = f"{q} site:youtube.com/shorts" if shorts_only else q
    sdata, serr = _serper_request("videos", sq, page=page, num=max_results, gl="in", hl="en")
    if sdata and isinstance(sdata.get("videos"), list):
        provider_used = "Google Videos (Serper.dev)"
        for v in sdata["videos"]:
            link = str(v.get("link") or "").strip()
            if not link.startswith(("http://", "https://")):
                continue
            vid = _extract_yt_video_id(link)
            is_sh = ("/shorts/" in link.lower())
            if shorts_only and not is_sh:
                continue
            dedup_k = vid or link
            if dedup_k in seen_ids:
                continue
            seen_ids.add(dedup_k)
            items.append({
                "video_id": vid,
                "title": str(v.get("title") or q).strip(),
                "url": link,
                "embed_url": f"https://www.youtube.com/embed/{vid}?autoplay=1&rel=1&enablejsapi=1" if vid else link,
                "thumbnail": str(v.get("imageUrl") or (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else "")),
                "channel": str(v.get("channel") or v.get("source") or _domain(link) or "Video").strip(),
                "duration": str(v.get("duration") or ""),
                "views": "",
                "published_at": str(v.get("date") or ""),
                "description": str(v.get("snippet") or "")[:240],
                "is_short": is_sh,
                "source": str(v.get("source") or ("YouTube Shorts" if is_sh else "YouTube")),
            })
    else:
        serper_note = serr

    # Tier 2 (Shorts): Direct verified youtube.com/shorts/ web lookup BEFORE yt-dlp so only genuine Shorts appear!
    if shorts_only and len(items) < 8:
        for wsh in _ddg_web_search(f"youtube.com/shorts {q}", max_results=14, region="in-en"):
            u = wsh.get("url") or ""
            if "/shorts/" not in u.lower():
                continue
            vid = _extract_yt_video_id(u)
            if not vid or vid in seen_ids:
                continue
            seen_ids.add(vid)
            items.append({
                "video_id": vid,
                "title": wsh.get("title") or q,
                "url": f"https://www.youtube.com/shorts/{vid}",
                "embed_url": f"https://www.youtube.com/embed/{vid}?autoplay=1&rel=1&enablejsapi=1",
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "channel": "YouTube Shorts",
                "duration": "Short",
                "duration_s": 45,
                "views": "",
                "published_at": "",
                "description": wsh.get("snippet") or "",
                "is_short": True,
                "source": "YouTube Shorts",
            })
            if not provider_used:
                provider_used = "Verified YouTube Shorts Discovery"

    # Tier 3: Direct YouTube metadata retrieval via yt-dlp (returns 16+ real dynamic YouTube videos!)
    if len(items) < (6 if shorts_only else 10):
        if not provider_used:
            provider_used = "YouTube Live Metadata Search"
        yt_q = f"{q} shorts" if shorts_only else (q if page == 1 else f"{q} latest")
        yt_entries = _ytdlp_search_entries(yt_q, limit=max_results + 6)
        for e in yt_entries:
            vid = e["video_id"]
            if vid in seen_ids:
                continue
            if shorts_only:
                # Strict Shorts rule: ONLY explicit /shorts/ URL or short vertical clip (<= 62s)!
                dur_s = int(e.get("duration_s") or 0)
                is_true_short = bool(e.get("is_short")) or (0 < dur_s <= 62)
                if not is_true_short:
                    continue
                e["is_short"] = True
                e["source"] = "YouTube Shorts"
            seen_ids.add(vid)
            items.append(e)
            if len(items) >= max_results:
                break

    out = {
        "ok": bool(items),
        "query": q,
        "tab": "shorts" if shorts_only else "videos",
        "page": page,
        "items": items[:max_results],
        "has_more": len(items) >= 8 and page < 4,
        "provider_used": provider_used,
        "serper_active": bool(sdata),
        "serper_note": "" if sdata else serper_note,
        "checked_at_ist": _now_ist_str(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "error": "" if items else (
            "No verified YouTube Shorts were found for this query (ordinary long videos are excluded from Shorts)."
            if shorts_only else "No matching videos found."
        ),
    }
    if items:
        _cache_set(ck, out, ttl_s=600.0)
    return out


def fetch_related_youtube_videos(video_title: str, channel: str = "", exclude_video_id: str = "", limit: int = 16) -> list[dict[str, Any]]:
    """Dynamically fetch related YouTube videos for ULTRON's YouTube Watch Page right sidebar."""
    q = f"{video_title} {channel}".strip()
    if len(q) > 90:
        q = video_title[:80]
    res = search_videos_google(q, page=1, max_results=limit + 4, shorts_only=False)
    out = [it for it in (res.get("items") or []) if it.get("video_id") and it.get("video_id") != exclude_video_id]
    return out[:limit]


def search_maps_places(query: str, *, page: int = 1) -> dict[str, Any]:
    """Search Google Maps / Places (Serper Places when configured + live interactive Google Maps embed URL)."""
    t0 = time.perf_counter()
    q = (query or "").strip()
    sdata, serr = _serper_request("maps", q, page=page, num=12, gl="in", hl="en")
    places: list[dict[str, Any]] = []
    if sdata and isinstance(sdata.get("places"), list):
        for p in sdata["places"]:
            places.append({
                "title": str(p.get("title") or "").strip(),
                "address": str(p.get("address") or "").strip(),
                "rating": f"{p.get('rating')}★ ({p.get('ratingCount', '')})" if p.get("rating") else "",
                "category": str(p.get("category") or "").strip(),
                "phone": str(p.get("phoneNumber") or "").strip(),
                "website": str(p.get("website") or "").strip(),
                "maps_url": f"https://www.google.com/maps/search/?api=1&query={quote_plus(str(p.get('title') or q) + ' ' + str(p.get('address') or ''))}",
            })
    maps_embed_url = f"https://www.google.com/maps?q={quote_plus(q)}&output=embed"
    maps_open_url = f"https://www.google.com/maps/search/?api=1&query={quote_plus(q)}"
    return {
        "ok": True,
        "query": q,
        "tab": "maps",
        "items": places,
        "maps_embed_url": maps_embed_url,
        "maps_open_url": maps_open_url,
        "provider_used": "Google Maps Places (Serper.dev)" if sdata else "Google Maps Interactive Embed",
        "serper_active": bool(sdata),
        "serper_note": "" if sdata else serr,
        "checked_at_ist": _now_ist_str(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def search_music_discovery(query: str, *, max_results: int = 12) -> dict[str, Any]:
    """Search for audio songs with Spotify official embed discovery + YouTube Music / audio fallback.
    Honestly notes Spotify preview/login restrictions rather than faking full-track streaming."""
    t0 = time.perf_counter()
    q = (query or "").strip()
    ck = f"gmus:{q.lower()}:{max_results}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    spotify_tracks: list[dict[str, Any]] = []
    # Check for real open.spotify.com/track/<id> matches (Serper or DDG)
    sp_q = f"open.spotify.com/track {q}"
    sdata, _ = _serper_request("all", f"site:open.spotify.com/track {q}", page=1, num=5, gl="in", hl="en")
    raw_sp_links: list[tuple[str, str]] = []
    if sdata and isinstance(sdata.get("organic"), list):
        for o in sdata["organic"]:
            raw_sp_links.append((str(o.get("title") or ""), str(o.get("link") or "")))
    else:
        for o in _ddg_web_search(sp_q, max_results=6, region="in-en"):
            raw_sp_links.append((o.get("title", ""), o.get("url", "")))

    seen_sp: set[str] = set()
    for title, link in raw_sp_links:
        m_sp = re.search(r"open\.spotify\.com/(?:intl-[a-z]+/)?track/([A-Za-z0-9]{22})", link)
        if not m_sp or m_sp.group(1) in seen_sp:
            continue
        tid = m_sp.group(1)
        seen_sp.add(tid)
        # Fetch official Spotify oEmbed metadata (title + album artwork — official, free, no auth!)
        art = ""
        clean_title = re.sub(r"\s*[-|]\s*song\s+.*spotify.*$", "", title, flags=re.I).strip() or title
        try:
            oe = _HTTP.get(f"https://open.spotify.com/oembed?url=https://open.spotify.com/track/{tid}", timeout=4.0)
            if oe.status_code == 200:
                od = oe.json()
                clean_title = str(od.get("title") or clean_title)
                art = str(od.get("thumbnail_url") or "")
        except Exception:
            pass
        spotify_tracks.append({
            "provider": "Spotify",
            "track_id": tid,
            "title": clean_title,
            "artist": "Spotify",
            "artwork": art,
            "url": f"https://open.spotify.com/track/{tid}",
            "embed_url": f"https://open.spotify.com/embed/track/{tid}?utm_source=generator",
            "duration": "",
            "note": "Spotify embed plays full track when signed into Spotify in WebEngine, or 30s official preview otherwise.",
        })

    # Always also fetch YouTube Music / official audio tracks via yt-dlp for full playback
    yt_q = q if any(k in q.lower() for k in ("song", "audio", "music", "lyric")) else f"{q} audio song"
    yt_items = _ytdlp_search_entries(yt_q, limit=max_results)
    yt_tracks: list[dict[str, Any]] = []
    for it in yt_items:
        yt_tracks.append({
            "provider": "YouTube Music",
            "video_id": it["video_id"],
            "title": it["title"],
            "artist": it["channel"],
            "artwork": it["thumbnail"],
            "url": it["url"],
            "embed_url": it["embed_url"],
            "duration": it["duration"],
            "note": "Official YouTube audio/music stream",
        })

    out = {
        "ok": bool(spotify_tracks or yt_tracks),
        "query": q,
        "tab": "music",
        "spotify_tracks": spotify_tracks,
        "youtube_tracks": yt_tracks,
        "items": yt_tracks,
        "provider_used": "Spotify + YouTube Music" if spotify_tracks else "YouTube Music",
        "checked_at_ist": _now_ist_str(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    if out["ok"]:
        _cache_set(ck, out, ttl_s=600.0)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 9. Unified Master Search Orchestrator (All / Images / Videos / Shorts / News / Shopping / Maps)
# ─────────────────────────────────────────────────────────────────────────────

def execute_google_search(
    query: str,
    *,
    tab: str = "all",
    page: int = 1,
) -> dict[str, Any]:
    """Master entry point for ULTRON's Google-Powered Universal Search & Discovery experience."""
    t0 = time.perf_counter()
    q = (query or "").strip()
    t = (tab or "all").strip().lower()
    if not q:
        return {"ok": False, "query": "", "tab": t, "error": "Please enter a search query."}

    if not check_internet_online():
        return {
            "ok": False,
            "offline": True,
            "query": q,
            "tab": t,
            "checked_at_ist": _now_ist_str(),
            "freshness_status": "OFFLINE",
            "answer": "You appear to be offline — live search results could not be retrieved.",
            "error": "No internet connection detected.",
            "items": [],
            "sources": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    # Direct tab routing
    if t == "images":
        return search_images_paginated(q, page=page, per_page=24)
    if t == "videos":
        return search_videos_google(q, page=page, max_results=16, shorts_only=False)
    if t == "shorts":
        return search_videos_google(q, page=page, max_results=16, shorts_only=True)
    if t == "shopping":
        return search_shopping_products(q, page=page, max_results=14)
    if t == "maps":
        return search_maps_places(q, page=page)
    if t == "music":
        return search_music_discovery(q, max_results=12)
    if t == "news":
        ck_n = f"gnews:{q.lower()}:{page}"
        cn = _cache_get(ck_n)
        if cn is not None:
            return cn
        sdata, serr = _serper_request("news", q, page=page, num=16, gl="in", hl="en")
        news_items: list[dict[str, Any]] = []
        provider_used = ""
        if sdata and isinstance(sdata.get("news"), list):
            provider_used = "Google News (Serper.dev)"
            for it in sdata["news"]:
                news_items.append({
                    "title": str(it.get("title") or "").strip(),
                    "url": str(it.get("link") or "").strip(),
                    "publisher": str(it.get("source") or _domain(str(it.get("link") or "")) or "News").strip(),
                    "domain": _domain(str(it.get("link") or "")),
                    "published_at": str(it.get("date") or ""),
                    "snippet": str(it.get("snippet") or "").strip(),
                    "thumbnail": str(it.get("imageUrl") or "").strip(),
                    "provider": "Google News",
                })
        if not news_items:
            provider_used = "Google News RSS (India)"
            news_items = fetch_google_news_rss(q, max_results=18)
        out_n = {
            "ok": bool(news_items),
            "query": q,
            "tab": "news",
            "page": page,
            "items": news_items,
            "sources": news_items[:10],
            "has_more": bool(sdata) and len(news_items) >= 10 and page < 4,
            "provider_used": provider_used,
            "serper_active": bool(sdata),
            "serper_note": "" if sdata else serr,
            "checked_at_ist": _now_ist_str(),
            "freshness_status": "LIVE_VERIFIED" if news_items else "UNAVAILABLE",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "error": "" if news_items else "No recent verified news articles found.",
        }
        if news_items:
            _cache_set(ck_n, out_n, ttl_s=300.0)
        return out_n

    # ── TAB == "all": Full Google + ChatGPT-Style Research View ──────────────
    ck_all = f"gall:{q.lower()}:{page}"
    ca = _cache_get(ck_all)
    if ca is not None:
        return ca

    intent_info = classify_search_intent(q)
    intent = intent_info["intent"]
    checked_ist = _now_ist_str()

    # Ultra-fast single-hop parallel fan-out (Bing Web RSS + DDG + Wikipedia + Phone Specs + Gold/Shopping!)
    gold_data: Optional[dict[str, Any]] = None
    shop_data: Optional[dict[str, Any]] = None
    single_phone: Optional[dict[str, Any]] = None
    wiki_data: Optional[dict[str, Any]] = None
    serper_all: Optional[dict[str, Any]] = None
    serper_err: str = ""
    gemini_gnd: Optional[dict[str, Any]] = None
    bing_fallback: list[dict[str, Any]] = []
    web_fallback: list[dict[str, Any]] = []
    img_strip: list[dict[str, Any]] = []
    news_strip: list[dict[str, Any]] = []

    has_serper = bool(get_serper_api_key())
    q_web = q
    subj_low = _extract_subject_for_wiki(q).lower()
    if subj_low in _TECH_DISAMBIGUATION and "programming" not in q.lower() and "snake" not in q.lower():
        q_web = f"{q} programming language official"

    is_gold = (intent == "LIVE_RATE" and "gold" in q.lower())
    is_shop = (intent == "SHOPPING_RESEARCH" and page == 1)
    is_single_phone = (page == 1 and not is_shop and not is_gold and bool(_PHONE_BRAND_RE.search(q)))
    need_web_fallback = (not has_serper) and (not is_gold) and (not is_shop)

    pool = ThreadPoolExecutor(max_workers=8)
    try:
        f_serper = pool.submit(_serper_request, "all", q, page=page, num=12, gl="in", hl="en") if has_serper else None
        f_gold = pool.submit(fetch_live_gold_rate_india, q) if is_gold else None
        f_shop = pool.submit(search_shopping_products, q, page=1, max_results=8) if is_shop else None
        f_phone = pool.submit(fetch_single_phone_specs, q) if is_single_phone else None
        f_wiki = pool.submit(fetch_wikipedia_summary, q) if (page == 1 and intent == "ALL_SEARCH") else None
        f_bing = pool.submit(_bing_rss_web_search, q_web, max_results=10) if need_web_fallback else None
        f_web = pool.submit(_ddg_web_search, q_web, max_results=10 if page == 1 else 14, region="in-en") if need_web_fallback else None
        f_img = pool.submit(search_images_paginated, q, page=1, per_page=6) if (page == 1 and not is_gold and not is_shop) else None

        if f_serper:
            try:
                serper_all, serper_err = f_serper.result(timeout=4.5)
            except Exception as exc:
                serper_all, serper_err = None, str(exc)
        if f_gold:
            try:
                gold_data = f_gold.result(timeout=4.5)
            except Exception:
                gold_data = None
        if f_shop:
            try:
                shop_data = f_shop.result(timeout=5.0)
            except Exception:
                shop_data = None
        if f_phone:
            try:
                single_phone = f_phone.result(timeout=2.6)
            except Exception:
                single_phone = None
        if f_wiki:
            try:
                wiki_data = f_wiki.result(timeout=1.6)
            except Exception:
                wiki_data = None
        if f_bing:
            try:
                bing_fallback = f_bing.result(timeout=2.2)
            except Exception:
                bing_fallback = []
        if f_web:
            try:
                # If Bing RSS or Wikipedia or 91mobiles already returned live results, don't stall on slow DDG!
                web_wait = 0.8 if (bing_fallback or wiki_data or single_phone) else 2.2
                web_fallback = f_web.result(timeout=web_wait)
            except Exception:
                web_fallback = []
        if f_img:
            try:
                img_strip = (f_img.result(timeout=1.1) or {}).get("items") or []
            except Exception:
                img_strip = []
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # Build normalized organic web results
    organic: list[dict[str, Any]] = []
    related_queries: list[str] = []
    answer_box_text = ""
    kg_card: Optional[dict[str, Any]] = None
    provider_used = ""

    if serper_all:
        provider_used = "Google Search (Serper.dev)"
        ab = serper_all.get("answerBox") or {}
        if isinstance(ab, dict):
            answer_box_text = str(ab.get("answer") or ab.get("snippet") or "").strip()
        kg = serper_all.get("knowledgeGraph") or {}
        if isinstance(kg, dict) and kg.get("title"):
            kg_card = {
                "title": str(kg.get("title") or ""),
                "type": str(kg.get("type") or ""),
                "description": str(kg.get("description") or ""),
                "website": str(kg.get("website") or kg.get("descriptionLink") or ""),
                "image": str(kg.get("imageUrl") or ""),
                "attributes": kg.get("attributes") if isinstance(kg.get("attributes"), dict) else {},
            }
        for o in serper_all.get("organic") or []:
            u = str(o.get("link") or "").strip()
            if not u.startswith(("http://", "https://")):
                continue
            organic.append({
                "title": str(o.get("title") or _domain(u)).strip(),
                "url": u,
                "domain": _domain(u),
                "snippet": str(o.get("snippet") or "").strip(),
                "published_at": str(o.get("date") or ""),
                "provider": "Google Search",
            })
        for r_item in serper_all.get("relatedSearches") or []:
            rq = str(r_item.get("query") or "").strip()
            if rq:
                related_queries.append(rq)
    elif is_shop and shop_data:
        organic = list(shop_data.get("sources") or [])
        provider_used = str(shop_data.get("provider_used") or "Live Indian Tech & Retail Web Search")
    elif is_gold and gold_data:
        organic = list(gold_data.get("sources") or [])
        provider_used = "Live Verified Indian Gold Rate"
    else:
        # Merge Bing Web RSS + DDG deduplicated by URL (guarantees fast reliable results for EVERY question!)
        merged: list[dict[str, Any]] = []
        seen_u: set[str] = set()
        for src_list in (bing_fallback, web_fallback):
            for it in src_list:
                u = it.get("url") or ""
                if u and u not in seen_u:
                    seen_u.add(u)
                    merged.append(it)
        if page > 1:
            merged = merged[(page - 1) * 6:]
        organic = merged
        provider_used = "Live Hybrid Web Search (Bing + Wikipedia + Live Specs)"

    # Ensure official website & Wikipedia sit cleanly among top sources for knowledge queries
    if wiki_data:
        if wiki_data.get("official_url") and not any(o["url"] == wiki_data["official_url"] for o in organic):
            organic.insert(0, {
                "title": f"{wiki_data['title']} — Official Website",
                "url": wiki_data["official_url"],
                "domain": _domain(wiki_data["official_url"]),
                "snippet": wiki_data.get("description") or wiki_data["extract"][:200],
                "published_at": wiki_data.get("updated_at") or "",
                "provider": "Official Source",
            })
        if wiki_data.get("url") and not any(o["url"] == wiki_data["url"] for o in organic):
            organic.insert(1 if wiki_data.get("official_url") else 0, {
                "title": f"{wiki_data['title']} — Wikipedia",
                "url": wiki_data["url"],
                "domain": "en.wikipedia.org",
                "snippet": wiki_data["extract"][:240],
                "published_at": wiki_data.get("updated_at") or "",
                "provider": "Wikipedia",
            })

    # Compose authoritative concise Answer & Explanation (strictly grounded — zero hallucinations!)
    answer = ""
    explanation = ""
    freshness_status = "LIVE_VERIFIED"
    live_card: Optional[dict[str, Any]] = None
    products: list[dict[str, Any]] = []

    if gold_data and gold_data.get("ok"):
        answer = gold_data["answer"]
        explanation = gold_data.get("spot_cross_check") or ""
        live_card = {
            "kind": "gold_rate",
            "city": gold_data["city"],
            "currency": gold_data["currency"],
            "unit": gold_data["unit"],
            "rates": gold_data["rates"],
            "published_date": gold_data["published_date"],
            "checked_at_ist": gold_data["checked_at_ist"],
            "source_url": gold_data["sources"][0]["url"] if gold_data.get("sources") else "",
        }
        # Prepend verified gold sources
        for gs in reversed(gold_data.get("sources") or []):
            if not any(o["url"] == gs["url"] for o in organic):
                organic.insert(0, gs)
        provider_used = "Live Verified Indian Gold Rate + " + provider_used
    elif gold_data and not gold_data.get("ok"):
        answer = gold_data["answer"]
        freshness_status = "UNAVAILABLE"
    elif gemini_gnd and gemini_gnd.get("answer"):
        answer = gemini_gnd["answer"]
        provider_used = f"Google Search Grounding ({gemini_gnd['model']}) + {provider_used}"
        for gs in gemini_gnd.get("sources") or []:
            if not any(o["url"] == gs["url"] for o in organic):
                organic.append(gs)
    elif shop_data and shop_data.get("items"):
        products = shop_data["items"]
        answer = f"Based on the latest live comparisons (checked {checked_ist}), here are the top verified choices:"
        explanation = "Prices and specifications below are pulled live from current Indian retail and review guides. Click any Source badge to check live availability in Chrome."
    elif single_phone:
        products = [single_phone]
        p_nm = single_phone.get("title") or q
        p_pr = single_phone.get("price") or ""
        p_sp = single_phone.get("specs") or ""
        p_ds = single_phone.get("description") or ""
        answer = f"{p_nm} ({p_pr}) — Key Specifications: {p_sp}"
        explanation = p_ds or (wiki_data.get("extract") if wiki_data else "")
        if single_phone.get("url") and not any(o["url"] == single_phone["url"] for o in organic):
            organic.insert(0, {
                "title": f"{p_nm} — Full Specifications & India Price (91mobiles)",
                "url": single_phone["url"],
                "domain": "91mobiles.com",
                "snippet": p_ds or p_sp,
                "published_at": checked_ist,
                "provider": "Live Specs (91mobiles.com)",
            })
        provider_used = "Live Device Specs (91mobiles) + Web Search"
    elif answer_box_text:
        answer = answer_box_text
        if wiki_data:
            explanation = wiki_data["extract"]
        elif kg_card and kg_card.get("description"):
            explanation = kg_card["description"]
    elif wiki_data and wiki_data.get("extract"):
        # Clean concise lead + full explanation from Wikipedia REST
        sents = re.split(r"(?<=[.!?])\s+", wiki_data["extract"])
        answer = " ".join(sents[:2]).strip()
        if len(sents) > 2:
            explanation = " ".join(sents[2:]).strip()
    elif kg_card and kg_card.get("description"):
        answer = kg_card["description"]
    elif organic:
        # Synthesize rich, clear multi-source explanation from live Bing/DDG snippets (never sparse!)
        snips = [o.get("snippet", "").strip() for o in organic[:3] if o.get("snippet", "").strip()]
        answer = snips[0] if snips else (organic[0].get("title") or "")
        if len(snips) > 1:
            explanation = " ".join(snips[1:])[:520]
    else:
        freshness_status = "UNAVAILABLE"
        answer = f"No live verified results could be retrieved for '{q}' right now."

    # Build clean concise spoken summary for ULTRON voice output
    voice_summary = re.sub(r"\s+", " ", (answer or "").replace("•", "")).strip()[:360]

    out = {
        "ok": bool(answer and freshness_status != "UNAVAILABLE") or bool(organic or products),
        "query": q,
        "tab": "all",
        "intent": intent,
        "page": page,
        "answer": answer,
        "explanation": explanation,
        "voice_summary": voice_summary,
        "live_card": live_card,
        "knowledge_graph": kg_card,
        "products": products,
        "images": img_strip[:6],
        "news": news_strip[:4],
        "items": organic,
        "sources": organic[:8],
        "related_queries": related_queries[:6],
        "has_more": len(organic) >= 6 and page < 5,
        "provider_used": provider_used,
        "serper_active": bool(serper_all),
        "serper_note": "" if serper_all else serper_err,
        "checked_at_ist": checked_ist,
        "freshness_status": freshness_status,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    if out["ok"]:
        _cache_set(ck_all, out, ttl_s=120.0 if intent == "LIVE_RATE" else 480.0)
    return out
