"""
Real-Time Web Intelligence, Source Verification & Event Timeline Engine for ULTRON.

Provides ChatGPT-style live web retrieval and verification across multiple independent
providers (Google News RSS, Bing News RSS, DuckDuckGo News/Text, Official Gov/Press search,
Wikipedia REST, and HTML page inspection) with:
- Source credibility hierarchy (Official Gov > Official Press > Reputable News > Research > Other)
- Publication date extraction & freshness scoring in Asia/Kolkata (IST)
- Duplicate removal & cross-source corroboration checking
- Event timeline verification (COMPLETED / ONGOING / UPCOMING / POSTPONED / CANCELLED / UNCONFIRMED)
- News categorization (Breaking / Confirmed / Developing / Analysis / Unverified)
- Honest offline / failure handling (never fabricates live search when disconnected)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import unescape
import json
import os
import re
import socket
from typing import Any, Optional
from urllib.parse import quote_plus, urlparse
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup

from core.cache_manager import get_cached_search, get_stale_fallback, set_cached_search
from core.intelligence_classifier import QueryClassification, classify_query
from core.time_engine import IST, get_ist_now, parse_flexible_date


_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9,ta;q=0.8",
}

# ── Credibility Tiers ────────────────────────────────────────────────────────

_TIER1_DOMAINS = (
    "pib.gov.in", "india.gov.in", "tn.gov.in", "eci.gov.in", "rbi.org.in",
    "isro.gov.in", "mea.gov.in", "pmindia.gov.in", "sansad.in",
    "nasa.gov", "who.int", "un.org", "whitehouse.gov", "usa.gov", "gov.uk",
)
_TIER1_SUFFIXES = (".gov.in", ".nic.in", ".gov", ".ac.in")

_TIER2_DOMAINS = (
    "olympics.com", "fifa.com", "icc-cricket.com", "fide.com", "nobelprize.org",
    "prnewswire.com", "businesswire.com", "globenewswire.com",
    "nvidia.com", "openai.com", "blog.google", "microsoft.com", "apple.com",
)

_TIER3_NEWS_DOMAINS = (
    "reuters.com", "apnews.com", "bbc.com", "bbc.co.uk", "thehindu.com",
    "indianexpress.com", "ndtv.com", "timesofindia.indiatimes.com",
    "hindustantimes.com", "livemint.com", "business-standard.com",
    "economictimes.indiatimes.com", "deccanherald.com", "newindianexpress.com",
    "dtnext.in", "thenewsminute.com", "aljazeera.com", "nytimes.com",
    "theguardian.com", "washingtonpost.com", "kathmandupost.com",
    "thehimalayantimes.com", "ani.in", "aninews.in", "ptinews.com",
    "frontline.thehindu.com", "indiatoday.in", "news18.com", "firstpost.com",
)

_TIER4_RESEARCH_DOMAINS = (
    "wikipedia.org", "britannica.com", "arxiv.org", "nature.com",
    "science.org", "ieee.org", "ncbi.nlm.nih.gov",
)

_LOW_TRUST_DOMAINS = (
    "quora.com", "reddit.com", "pinterest.com", "facebook.com", "instagram.com",
    "tiktok.com", "blogspot.com", "wordpress.com", "medium.com",
)


@dataclass
class SearchSourceItem:
    title: str
    url: str
    snippet: str
    provider: str
    source_name: str = ""
    published_at: str = ""
    published_dt: Optional[datetime] = None
    domain: str = ""
    tier: int = 5
    tier_label: str = "Other Web Source"
    credibility_score: float = 0.45
    freshness_score: float = 0.50
    relevance_score: float = 0.50
    final_score: float = 0.50
    corroborated_count: int = 1
    corroborated_sources: list[str] = field(default_factory=list)
    full_excerpt: str = ""
    news_bucket: str = "Confirmed news"   # Breaking / Confirmed / Developing / Analysis / Unverified


# ── Internet Connectivity Check ──────────────────────────────────────────────

def check_internet_available(timeout: float = 2.0) -> bool:
    """Honest, live reachability check. Supports explicit offline test override."""
    if os.environ.get("ULTRON_OFFLINE_TEST", "").strip() == "1":
        return False
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 443), ("www.google.com", 443)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except Exception:
            continue
    return False


# ── Domain Credibility & Date Parsing ────────────────────────────────────────

def evaluate_source_credibility(url: str, source_name: str = "") -> tuple[int, str, float]:
    """Return (tier_1_to_5, label, score_0_to_1)."""
    host = urlparse(url or "").netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]

    if any(host == d or host.endswith("." + d) for d in _TIER1_DOMAINS) or any(host.endswith(s) for s in _TIER1_SUFFIXES):
        return 1, "Official Government", 1.00
    if any(host == d or host.endswith("." + d) for d in _TIER2_DOMAINS):
        return 2, "Official Announcement / Primary", 0.90
    if any(host == d or host.endswith("." + d) for d in _TIER3_NEWS_DOMAINS):
        return 3, "Reputable News Organisation", 0.84
    if any(host == d or host.endswith("." + d) for d in _TIER4_RESEARCH_DOMAINS):
        return 4, "Primary Research / Reference", 0.72
    if any(host == d or host.endswith("." + d) for d in _LOW_TRUST_DOMAINS):
        return 5, "User-Generated / Unverified", 0.22

    # Source name heuristic if RSS link is Google News redirect
    sn_l = (source_name or "").lower()
    if any(n in sn_l for n in ("reuters", "associated press", "ap news", "bbc", "the hindu", "indian express", "ndtv", "hindustan times", "pti", "ani", "pib", "mint", "al jazeera", "times of india", "kathmandu post")):
        return 3, "Reputable News Organisation", 0.84
    if any(n in sn_l for n in ("gov", "government", "ministry", "election commission", "pib")):
        return 1, "Official Government", 0.98
    return 5, "Web Source", 0.48


_DATE_TEXT_PATTERNS = (
    re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b"),
    re.compile(r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\s+(?:19|20)\d{2})\b", re.IGNORECASE),
    re.compile(r"\b((?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\s+\d{1,2},?\s+(?:19|20)\d{2})\b", re.IGNORECASE),
)


def extract_date_from_text(text: str) -> Optional[datetime]:
    if not text:
        return None
    for pat in _DATE_TEXT_PATTERNS:
        m = pat.search(text)
        if m:
            dt = parse_flexible_date(m.group(1), IST)
            if dt:
                return dt
    return None


def _compute_freshness(pub_dt: Optional[datetime], needs_fresh: bool) -> float:
    if pub_dt is None:
        return 0.40 if needs_fresh else 0.65
    now_ist = get_ist_now()
    age_hours = max(0.0, (now_ist - pub_dt).total_seconds() / 3600.0)
    if age_hours <= 24:
        return 1.0
    if age_hours <= 72:
        return 0.92
    if age_hours <= 24 * 14:
        return 0.80
    if age_hours <= 24 * 90:
        return 0.62 if needs_fresh else 0.72
    if age_hours <= 24 * 365:
        return 0.40 if needs_fresh else 0.65
    return 0.20 if needs_fresh else 0.55


def _token_set(text: str) -> set[str]:
    stop = {"the", "a", "an", "in", "on", "at", "of", "for", "to", "and", "or", "is", "are", "was", "with", "by", "from", "as", "news", "latest"}
    words = re.findall(r"[a-zA-Z0-9\u0B80-\u0BFF\u0900-\u097F]+", (text or "").lower())
    return {w for w in words if len(w) > 1 and w not in stop}


def _compute_relevance(query: str, title: str, snippet: str) -> float:
    q_toks = _token_set(query)
    if not q_toks:
        return 0.5
    doc_toks = _token_set(f"{title} {snippet}")
    overlap = len(q_toks.intersection(doc_toks))
    return min(1.0, 0.2 + 0.8 * (overlap / max(1, len(q_toks))))


# ── Multi-Provider Fetchers ──────────────────────────────────────────────────

def _fetch_ddg_news(query: str, max_results: int = 8) -> list[SearchSourceItem]:
    items: list[SearchSourceItem] = []
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            for r in ddgs.news(query, max_results=max_results):
                url = r.get("url") or r.get("href") or ""
                title = (r.get("title") or "").strip()
                snippet = (r.get("body") or "").strip()
                src_name = (r.get("source") or "").strip()
                raw_date = (r.get("date") or "").strip()
                dt = parse_flexible_date(raw_date, IST) if raw_date else extract_date_from_text(f"{title} {snippet}")
                tier, tlabel, cred = evaluate_source_credibility(url, src_name)
                if title or url:
                    items.append(SearchSourceItem(
                        title=title, url=url, snippet=snippet,
                        provider="DDG News", source_name=src_name or urlparse(url).netloc,
                        published_at=dt.strftime("%Y-%m-%d %H:%M IST") if dt else raw_date,
                        published_dt=dt, domain=urlparse(url).netloc.lower(),
                        tier=tier, tier_label=tlabel, credibility_score=cred,
                    ))
    except Exception as e:
        print(f"[WebIntel] DDG news error: {e}")
    return items


def _fetch_ddg_text(query: str, max_results: int = 8, provider_label: str = "DDG Web") -> list[SearchSourceItem]:
    items: list[SearchSourceItem] = []
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=max_results):
                url = r.get("href") or r.get("url") or ""
                title = (r.get("title") or "").strip()
                snippet = (r.get("body") or "").strip()
                dt = extract_date_from_text(f"{title} {snippet}")
                tier, tlabel, cred = evaluate_source_credibility(url)
                if title or url:
                    items.append(SearchSourceItem(
                        title=title, url=url, snippet=snippet,
                        provider=provider_label, source_name=urlparse(url).netloc,
                        published_at=dt.strftime("%Y-%m-%d") if dt else "",
                        published_dt=dt, domain=urlparse(url).netloc.lower(),
                        tier=tier, tier_label=tlabel, credibility_score=cred,
                    ))
    except Exception as e:
        print(f"[WebIntel] {provider_label} error: {e}")
    return items


def _fetch_google_news_rss(query: str, max_results: int = 8) -> list[SearchSourceItem]:
    items: list[SearchSourceItem] = []
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-IN&gl=IN&ceid=IN:en"
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=5.0)
        if resp.status_code != 200:
            return items
        root = ET.fromstring(resp.content)
        for node in root.findall("./channel/item")[:max_results]:
            title = (node.findtext("title") or "").strip()
            link = (node.findtext("link") or "").strip()
            pub_raw = (node.findtext("pubDate") or "").strip()
            desc_raw = (node.findtext("description") or "").strip()
            src_el = node.find("source")
            src_name = (src_el.text or "").strip() if src_el is not None and src_el.text else ""
            src_url = src_el.attrib.get("url", "") if src_el is not None else ""
            clean_desc = unescape(BeautifulSoup(desc_raw, "lxml").get_text(" ", strip=True)) if desc_raw else ""
            dt = parse_flexible_date(pub_raw, IST)
            # Strip trailing " - SourceName" from Google News titles if present
            if src_name and title.endswith(f" - {src_name}"):
                title = title[: -len(f" - {src_name}")].strip()
            tier, tlabel, cred = evaluate_source_credibility(src_url or link, src_name)
            items.append(SearchSourceItem(
                title=title, url=link, snippet=clean_desc[:350],
                provider="Google News RSS", source_name=src_name or urlparse(link).netloc,
                published_at=dt.strftime("%Y-%m-%d %H:%M IST") if dt else pub_raw,
                published_dt=dt, domain=urlparse(src_url or link).netloc.lower(),
                tier=tier, tier_label=tlabel, credibility_score=cred,
            ))
    except Exception as e:
        print(f"[WebIntel] Google News RSS error: {e}")
    return items


def _fetch_bing_news_rss(query: str, max_results: int = 6) -> list[SearchSourceItem]:
    items: list[SearchSourceItem] = []
    url = f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&mkt=en-IN"
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=5.0)
        if resp.status_code != 200:
            return items
        root = ET.fromstring(resp.content)
        for node in root.findall("./channel/item")[:max_results]:
            title = (node.findtext("title") or "").strip()
            link = (node.findtext("link") or "").strip()
            pub_raw = (node.findtext("pubDate") or "").strip()
            desc = (node.findtext("description") or "").strip()
            src_name = ""
            for child in node:
                if child.tag.lower().endswith("source") and child.text:
                    src_name = child.text.strip()
            dt = parse_flexible_date(pub_raw, IST)
            tier, tlabel, cred = evaluate_source_credibility(link, src_name)
            items.append(SearchSourceItem(
                title=title, url=link, snippet=desc[:350],
                provider="Bing News RSS", source_name=src_name or urlparse(link).netloc,
                published_at=dt.strftime("%Y-%m-%d %H:%M IST") if dt else pub_raw,
                published_dt=dt, domain=urlparse(link).netloc.lower(),
                tier=tier, tier_label=tlabel, credibility_score=cred,
            ))
    except Exception as e:
        print(f"[WebIntel] Bing News RSS error: {e}")
    return items


def _fetch_wikipedia_reference(query: str) -> list[SearchSourceItem]:
    """Query Wikipedia search + summary API as a fast structured reference check."""
    items: list[SearchSourceItem] = []
    try:
        r = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query", "list": "search", "srsearch": query,
                "srlimit": 2, "format": "json", "utf8": 1,
            },
            headers=_HEADERS,
            timeout=4.0,
        )
        if r.status_code != 200:
            return items
        hits = r.json().get("query", {}).get("search", [])
        for h in hits[:2]:
            title = h.get("title", "")
            page_url = f"https://en.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}"
            ts = h.get("timestamp", "")
            dt = parse_flexible_date(ts, IST) if ts else None
            clean_snip = BeautifulSoup(h.get("snippet", ""), "lxml").get_text(" ", strip=True)
            # Fetch concise summary for cleaner factual extraction
            try:
                sr = requests.get(
                    f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote_plus(title.replace(' ', '_'))}",
                    headers=_HEADERS, timeout=3.0,
                )
                if sr.status_code == 200:
                    extract = (sr.json().get("extract") or "").strip()
                    if extract:
                        clean_snip = extract[:550]
            except Exception:
                pass
            items.append(SearchSourceItem(
                title=f"{title} - Wikipedia",
                url=page_url,
                snippet=clean_snip,
                provider="Wikipedia API",
                source_name="Wikipedia",
                published_at=dt.strftime("%Y-%m-%d") if dt else "",
                published_dt=dt,
                domain="en.wikipedia.org",
                tier=4,
                tier_label="Primary Research / Reference",
                credibility_score=0.72,
            ))
    except Exception as e:
        print(f"[WebIntel] Wikipedia error: {e}")
    return items


# ── Article Content & Publication Date Enricher ──────────────────────────────

def _enrich_item_from_page(item: SearchSourceItem) -> None:
    """Fetch top article HTML cleanly to extract authoritative pubDate & key sentences."""
    if not item.url or "news.google.com/rss/articles" in item.url:
        return
    try:
        resp = requests.get(item.url, headers=_HEADERS, timeout=3.5, allow_redirects=True)
        if resp.status_code != 200 or "text/html" not in resp.headers.get("Content-Type", ""):
            return
        soup = BeautifulSoup(resp.content[:250_000], "lxml")

        # Extract authoritative publication date from metadata if missing or date-only
        meta_candidates = [
            ("meta", {"property": "article:published_time"}, "content"),
            ("meta", {"name": "pubdate"}, "content"),
            ("meta", {"name": "publishdate"}, "content"),
            ("meta", {"itemprop": "datePublished"}, "content"),
            ("meta", {"property": "og:updated_time"}, "content"),
            ("time", {"datetime": True}, "datetime"),
        ]
        for tag, attrs, attr_name in meta_candidates:
            el = soup.find(tag, attrs=attrs)
            if el and el.get(attr_name):
                dt = parse_flexible_date(str(el.get(attr_name)), IST)
                if dt:
                    item.published_dt = dt
                    item.published_at = dt.strftime("%Y-%m-%d %H:%M IST")
                    break

        # Extract JSON-LD datePublished if still missing
        if item.published_dt is None:
            for sc in soup.find_all("script", attrs={"type": "application/ld+json"})[:3]:
                raw_json = sc.string or ""
                m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', raw_json)
                if m:
                    dt = parse_flexible_date(m.group(1), IST)
                    if dt:
                        item.published_dt = dt
                        item.published_at = dt.strftime("%Y-%m-%d %H:%M IST")
                        break

        # Extract clean article paragraphs
        for bad in soup(["script", "style", "nav", "header", "footer", "aside"]):
            bad.decompose()
        paras = []
        for p in soup.find_all("p"):
            txt = p.get_text(" ", strip=True)
            if len(txt) >= 55 and not any(x in txt.lower() for x in ("cookie", "subscribe now", "sign in", "all rights reserved")):
                paras.append(txt)
            if sum(len(x) for x in paras) >= 650:
                break
        if paras:
            item.full_excerpt = " ".join(paras)[:700]
            if item.published_dt is None:
                dt2 = extract_date_from_text(item.full_excerpt)
                if dt2:
                    item.published_dt = dt2
                    item.published_at = dt2.strftime("%Y-%m-%d")
    except Exception:
        pass


# ── Deduplication, Ranking & News Bucketing ──────────────────────────────────

def _deduplicate_and_rank(query: str, items: list[SearchSourceItem], needs_fresh: bool) -> list[SearchSourceItem]:
    """Remove duplicate URLs and near-duplicate titles while tracking cross-source corroboration."""
    seen_urls: dict[str, SearchSourceItem] = {}
    unique: list[SearchSourceItem] = []

    for item in items:
        if not item.title and not item.snippet:
            continue
        url_key = re.sub(r"[?#].*$", "", (item.url or "").lower().rstrip("/"))
        if url_key and url_key in seen_urls:
            existing = seen_urls[url_key]
            if item.published_dt and (not existing.published_dt or item.published_dt > existing.published_dt):
                existing.published_dt = item.published_dt
                existing.published_at = item.published_at
            continue

        # Token Jaccard check against already accepted items
        toks = _token_set(item.title)
        merged = False
        for existing in unique:
            ex_toks = _token_set(existing.title)
            if toks and ex_toks:
                jacc = len(toks.intersection(ex_toks)) / len(toks.union(ex_toks))
                if jacc >= 0.68:
                    existing.corroborated_count += 1
                    src_lbl = item.source_name or item.domain
                    if src_lbl and src_lbl not in existing.corroborated_sources:
                        existing.corroborated_sources.append(src_lbl)
                    # Keep higher-credibility URL/metadata when same story appears on a better domain
                    if item.credibility_score > existing.credibility_score:
                        existing.url = item.url
                        existing.domain = item.domain
                        existing.tier = item.tier
                        existing.tier_label = item.tier_label
                        existing.credibility_score = item.credibility_score
                        existing.source_name = item.source_name
                    if not existing.published_dt and item.published_dt:
                        existing.published_dt = item.published_dt
                        existing.published_at = item.published_at
                    merged = True
                    break

        if not merged:
            if item.source_name:
                item.corroborated_sources.append(item.source_name)
            if url_key:
                seen_urls[url_key] = item
            unique.append(item)

    for it in unique:
        it.freshness_score = _compute_freshness(it.published_dt, needs_fresh)
        it.relevance_score = _compute_relevance(query, it.title, it.snippet)
        corr_bonus = min(0.15, 0.05 * max(0, it.corroborated_count - 1))
        if needs_fresh:
            it.final_score = round(
                0.35 * it.credibility_score + 0.42 * it.freshness_score + 0.23 * it.relevance_score + corr_bonus,
                4,
            )
        else:
            it.final_score = round(
                0.42 * it.credibility_score + 0.08 * it.freshness_score + 0.50 * it.relevance_score + corr_bonus,
                4,
            )
        it.news_bucket = _classify_news_bucket(it)

    unique.sort(key=lambda x: x.final_score, reverse=True)
    return unique


def _classify_news_bucket(item: SearchSourceItem) -> str:
    txt = f"{item.title} {item.snippet}".lower()
    if any(w in txt for w in ("opinion", "editorial", "column", "analysis:", "why ", "commentary")):
        return "Analysis & Opinion"
    if any(w in txt for w in ("rumour", "rumor", "unconfirmed", "reportedly", "speculation", "allegedly")) or item.tier == 5:
        if item.corroborated_count < 2:
            return "Unverified Reports"
    if item.published_dt:
        age_h = (get_ist_now() - item.published_dt).total_seconds() / 3600.0
        if age_h <= 18 and item.tier <= 3:
            return "Breaking News"
        if age_h <= 72 and any(w in txt for w in ("live", "developing", "updates", "probe", "continu")):
            return "Developing Stories"
    if item.tier <= 3 or item.corroborated_count >= 2:
        return "Confirmed News"
    return "Unverified Reports"


# ── Event Timeline Verification ──────────────────────────────────────────────

@dataclass
class EventTimelineReport:
    event_name: str
    announcement_date: str
    scheduled_date: str
    actual_date: str
    status: str                # COMPLETED | ONGOING | UPCOMING | POSTPONED | CANCELLED | UNCONFIRMED
    explanation: str
    verification: str
    sources: list[SearchSourceItem] = field(default_factory=list)


def verify_event_timeline(query: str, items: Optional[list[SearchSourceItem]] = None) -> EventTimelineReport:
    """Strictly verify event completion/status by comparing retrieved evidence dates with IST now."""
    now_ist = get_ist_now().date()
    cls = classify_query(query)

    if items is None:
        if not check_internet_available():
            return EventTimelineReport(
                event_name=query,
                announcement_date="Unavailable (offline)",
                scheduled_date=", ".join(cls.mentioned_dates) or "Unknown",
                actual_date="Unverified (offline)",
                status="UNCONFIRMED",
                explanation="Internet is disconnected, so live event confirmation could not be retrieved.",
                verification="Unconfirmed — offline failure prevented verification.",
                sources=[],
            )
        items = gather_verified_sources(query, cls, max_enrich=3)

    # For past/completed queries without explicit current-year focus, prefer reference/text over unrelated breaking news
    if cls.temporal_hint == "past" and "wikipedia" in " ".join(s.provider.lower() for s in items[:6]):
        has_wiki = any("wikipedia" in s.provider.lower() for s in items[:6])
        if has_wiki:
            items = sorted(items, key=lambda s: (1 if "wikipedia" in s.provider.lower() or s.tier <= 2 else 0, s.final_score), reverse=True)

    combined_text = " ".join(
        f"{it.title}. {it.snippet}. {it.full_excerpt}" for it in items[:6]
    )
    ct_l = combined_text.lower()

    # Extract date candidates from query and retrieved evidence TEXT (never article pubDate)
    sched_date_str = ", ".join(cls.mentioned_dates) if cls.mentioned_dates else ""
    ref_dt = parse_flexible_date(cls.mentioned_dates[0], IST) if cls.mentioned_dates else None
    if ref_dt is None:
        ref_dt = extract_date_from_text(combined_text)
        if ref_dt:
            sched_date_str = ref_dt.strftime("%Y-%m-%d")

    is_past_date = False
    is_future_date = False
    is_today_date = False
    if ref_dt:
        # Handle month-year strings cleanly (e.g. "August 2026" when today is December 2026 -> past)
        if cls.mentioned_dates and re.match(r"^(?:[A-Za-z]+\s+\d{4}|\d{4})$", cls.mentioned_dates[0].strip()):
            if re.match(r"^\d{4}$", cls.mentioned_dates[0].strip()):
                y = int(cls.mentioned_dates[0].strip())
                is_past_date = y < now_ist.year
                is_future_date = y > now_ist.year
            else:
                ym_ref = (ref_dt.year, ref_dt.month)
                ym_now = (now_ist.year, now_ist.month)
                is_past_date = ym_ref < ym_now
                is_future_date = ym_ref > ym_now
                is_today_date = ym_ref == ym_now
        else:
            d = ref_dt.date()
            is_past_date = d < now_ist
            is_future_date = d > now_ist
            is_today_date = d == now_ist

    # Strip negated delay/cancellation phrases before status matching
    cleaned_l = re.sub(
        r"\b(?:not|never|no|neither|without)\s+(?:be\s+|been\s+)?(?:postponed|cancelled|canceled|rescheduled|called off|delayed)\b",
        " ",
        ct_l,
    )

    def _count_matching_items(patterns: tuple[str, ...]) -> int:
        cnt = 0
        for it in items[:5]:
            txt_i = re.sub(
                r"\b(?:not|never|no|neither|without)\s+(?:be\s+|been\s+)?(?:postponed|cancelled|canceled|rescheduled|called off|delayed)\b",
                " ",
                f"{it.title} {it.snippet}".lower(),
            )
            if any(re.search(rf"\b{re.escape(p)}\b", txt_i) for p in patterns):
                cnt += 1
        return cnt

    cancel_hits = _count_matching_items(("cancelled", "canceled", "called off", "scrapped", "abandoned"))
    postpone_hits = _count_matching_items(("postponed", "rescheduled", "deferred", "pushed back"))
    ongoing_hits = _count_matching_items(("underway", "ongoing", "live updates"))
    complete_hits = _count_matching_items((
        "concluded", "took place", "was held", "held on", "ended on", "results",
        "won", "winner", "sworn in", "elected", "completed", "successfully launched",
        "finished", "occurred", "celebrated", "observed", "totality", "visible across",
    ))

    # Headline-level postponement/cancellation is strong evidence; body-only single mention is weak
    headline_cancel = any(re.search(r"\b(?:cancelled|canceled|called off)\b", it.title.lower()) for it in items[:4])
    headline_postpone = any(re.search(r"\b(?:postponed|rescheduled|deferred)\b", it.title.lower()) for it in items[:4])

    has_cancelled = headline_cancel or (cancel_hits >= 2 and cancel_hits > complete_hits)
    has_postponed = headline_postpone or (postpone_hits >= 2 and postpone_hits > complete_hits)
    has_ongoing = ongoing_hits >= 1 and not has_cancelled and not has_postponed
    has_completed = complete_hits >= 1 or (is_past_date and any(re.search(r"\b(?:20\d{2}|held|happened|witnessed|took place|landed|touched down|launched)\b", f"{it.title} {it.snippet}".lower()) for it in items[:4]) and len(items) >= 2 and cancel_hits == 0 and postpone_hits == 0)

    # Extract announcement / actual date snippets heuristically
    ann_match = re.search(r"(?:announced|scheduled)\s+(?:on|for)\s+([A-Za-z]+\s+\d{1,2},?\s+20\d{2}|\d{4}-\d{2}-\d{2}|[A-Za-z]+\s+20\d{2})", combined_text, re.IGNORECASE)
    announcement_date = ann_match.group(1) if ann_match else "Not explicitly specified"
    act_match = re.search(r"(?:held|took place|occurred|concluded|launched|started)\s+on\s+([A-Za-z]+\s+\d{1,2},?\s+20\d{2}|\d{4}-\d{2}-\d{2})", combined_text, re.IGNORECASE)
    actual_date = act_match.group(1) if act_match else ("See verified articles" if has_completed else "Not independently confirmed")

    # Strict temporal consistency rule:
    if has_cancelled:
        status = "CANCELLED"
        explanation = f"Evidence indicates the event was cancelled/called off (checked against today {now_ist.isoformat()})."
    elif has_postponed:
        status = "POSTPONED"
        explanation = f"Evidence indicates the event was postponed/rescheduled (checked against today {now_ist.isoformat()})."
    elif is_past_date:
        # Past scheduled dates MUST NEVER be labeled UPCOMING
        if has_completed:
            status = "COMPLETED"
            explanation = f"Scheduled period ({sched_date_str}) is in the past relative to today ({now_ist.isoformat()}), and retrieved reports confirm it occurred/concluded."
        elif has_ongoing:
            status = "ONGOING"
            explanation = f"Started in {sched_date_str} and current reports indicate it remains ongoing as of {now_ist.isoformat()}."
        else:
            status = "UNCONFIRMED"
            explanation = (
                f"The scheduled date/period ({sched_date_str}) has ALREADY PASSED relative to today ({now_ist.isoformat()}), "
                f"so it is NOT upcoming; however, retrieved snippets did not conclusively verify completion or postponement."
            )
    elif is_today_date or has_ongoing:
        status = "ONGOING"
        explanation = f"Reports indicate this event is currently taking place around {now_ist.isoformat()}."
    elif is_future_date:
        status = "UPCOMING"
        explanation = f"The scheduled date ({sched_date_str}) is strictly in the future relative to today ({now_ist.isoformat()})."
    else:
        if has_completed:
            status = "COMPLETED"
            explanation = "Retrieved sources describe this event in the past as completed."
        else:
            status = "UNCONFIRMED"
            explanation = "Exact event date/status could not be conclusively verified from retrieved snippets."

    confirmed_tiers = sum(1 for s in items[:5] if s.tier <= 3)
    verification = (
        f"Verified across {len(items[:5])} sources ({confirmed_tiers} official/reputable news) as of {now_ist.isoformat()} IST."
        if items else "No sources available."
    )

    return EventTimelineReport(
        event_name=query,
        announcement_date=announcement_date,
        scheduled_date=sched_date_str or "Not stated",
        actual_date=actual_date,
        status=status,
        explanation=explanation,
        verification=verification,
        sources=items[:5],
    )


# ── Cross-Source Contradiction & Verification Layer ──────────────────────────

def verify_cross_source_consistency(items: list[SearchSourceItem], needs_fresh: bool = True) -> dict[str, Any]:
    """Audit retrieved sources for corroboration, freshness, and disagreement."""
    if not items:
        return {
            "confirmed": False,
            "corroborated_top": False,
            "official_present": False,
            "newest_date": "Unknown",
            "disagreement_note": "No supporting sources returned.",
            "verdict": "Unverified — insufficient sources.",
        }

    top = items[:6]
    official_present = any(it.tier <= 2 for it in top)
    reputable_count = sum(1 for it in top if it.tier <= 3)
    corroborated = any(it.corroborated_count >= 2 for it in top) or reputable_count >= 2
    dated = [it.published_dt for it in top if it.published_dt is not None]
    newest_dt = max(dated) if dated else None
    newest_str = newest_dt.strftime("%Y-%m-%d %H:%M IST") if newest_dt else "Undated"

    # Check if top snippets disagree on key verbs/status (e.g., postponement vs completed, or conflicting years)
    disagreement = ""
    has_cancel_post = any(w in (it.title + " " + it.snippet).lower() for it in top for w in ("postponed", "cancelled", "denied", "false", "rumour"))
    has_confirm = any(w in (it.title + " " + it.snippet).lower() for it in top for w in ("confirmed", "announced", "held", "sworn in", "elected"))
    if has_cancel_post and has_confirm:
        disagreement = "Sources contain mixed or updating statements (both confirmation and delay/denial cues present — treat details carefully)."

    stale_warning = ""
    if needs_fresh and newest_dt:
        age_days = (get_ist_now() - newest_dt).days
        if age_days > 60:
            stale_warning = f"Newest dated source is from {newest_dt.strftime('%Y-%m-%d')} ({age_days} days old)."

    if official_present and corroborated:
        verdict = "Confirmed (official source + multi-source corroboration)."
    elif official_present or reputable_count >= 2:
        verdict = "Confirmed across reputable/official sources."
    elif reputable_count == 1:
        verdict = "Partially verified (single reputable source; treat as developing)."
    else:
        verdict = "Unverified / weak evidence (no Tier 1-3 confirmation)."

    if disagreement:
        verdict = f"{verdict} {disagreement}"
    if stale_warning:
        verdict = f"{verdict} Note: {stale_warning}"

    return {
        "confirmed": official_present or reputable_count >= 2,
        "corroborated_top": corroborated,
        "official_present": official_present,
        "newest_date": newest_str,
        "disagreement_note": disagreement or stale_warning,
        "verdict": verdict,
    }


# ── Query Expansion & Main Retrieval Orchestrator ────────────────────────────

def _build_provider_queries(query: str, cls: QueryClassification) -> dict[str, str]:
    """Translate regional/political/Tamil queries into sharp search queries."""
    q = query.strip()
    now_year = get_ist_now().year
    base = q
    official_q = ""
    news_q = q

    if cls.category == "Government and politics":
        if "tamil nadu" in q.lower() or "தமிழ்நாடு" in q:
            official_q = f"{q} site:tn.gov.in OR site:pib.gov.in OR site:eci.gov.in"
            news_q = f"{q} official {now_year}"
        else:
            official_q = f"{q} site:gov.in OR site:pib.gov.in OR site:nic.in OR site:gov"
            news_q = f"{q} current {now_year}"
    elif cls.category == "Latest news":
        if cls.region_hint == "tamil nadu":
            news_q = f"Tamil Nadu news today {now_year}"
        elif cls.region_hint == "nepal":
            news_q = f"Nepal news today {now_year}"
        elif cls.region_hint == "india":
            news_q = f"India news today {now_year}"
        elif cls.region_hint == "international":
            news_q = f"world breaking news today Reuters BBC {now_year}"
    elif cls.needs_event_timeline:
        if cls.temporal_hint == "past":
            news_q = f"{q} update results {now_year}"
        else:
            news_q = f"{q} official schedule {now_year}"

    return {
        "base": base,
        "news": news_q,
        "official": official_q,
    }


def gather_verified_sources(
    query: str,
    cls: Optional[QueryClassification] = None,
    max_enrich: int = 3,
) -> list[SearchSourceItem]:
    """Run independent search & news providers in parallel, rank, deduplicate, and enrich top pages."""
    cls = cls or classify_query(query)
    queries = _build_provider_queries(query, cls)
    raw_items: list[SearchSourceItem] = []

    # Compute non-blocking multi-provider search with hard bounded wait (prevents ThreadPool shutdown hang)
    pool = ThreadPoolExecutor(max_workers=5)
    futs = []
    try:
        if cls.recommended_mode in ("news", "event", "political") or cls.needs_live_search:
            if cls.temporal_hint != "past":
                futs.append(pool.submit(_fetch_google_news_rss, queries["news"], 8))
                futs.append(pool.submit(_fetch_ddg_news, queries["news"], 8))
                futs.append(pool.submit(_fetch_bing_news_rss, queries["news"], 6))
        futs.append(pool.submit(_fetch_ddg_text, queries["base"], 7, "DDG Web"))
        if queries["official"]:
            futs.append(pool.submit(_fetch_ddg_text, queries["official"], 5, "Official Gov Search"))
        if cls.category in ("Historical information", "General knowledge", "Science", "Government and politics", "Completed events", "Current information"):
            futs.append(pool.submit(_fetch_wikipedia_reference, queries["base"]))

        for f in futs:
            try:
                raw_items.extend(f.result(timeout=7.0))
            except Exception:
                continue
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    ranked = _deduplicate_and_rank(query, raw_items, needs_fresh=cls.needs_live_search and cls.temporal_hint != "past")

    # Enrich top results with live HTML metadata dates & excerpts in bounded non-blocking pool
    to_enrich = [it for it in ranked[:max_enrich] if it.url]
    if to_enrich:
        epool = ThreadPoolExecutor(max_workers=len(to_enrich))
        try:
            efuts = [epool.submit(_enrich_item_from_page, it) for it in to_enrich]
            for ef in efuts:
                try:
                    ef.result(timeout=4.5)
                except Exception:
                    continue
        finally:
            epool.shutdown(wait=False, cancel_futures=True)
        # Re-score after metadata dates are extracted
        ranked = _deduplicate_and_rank(query, ranked, needs_fresh=cls.needs_live_search and cls.temporal_hint != "past")

    return ranked


# ── Unified Search + Synthesis Public Pipeline ───────────────────────────────

def execute_verified_intelligence_query(
    query: str,
    mode: str = "search",
    items_list: Optional[list[str]] = None,
    aspect: str = "general",
) -> dict[str, Any]:
    """
    Full real-time search + verification + ChatGPT-style dossier builder.
    Returns structured dict with `formatted_report`, `internet_available`, `classification`,
    `sources`, `verification`, and `event_report` (when applicable).
    """
    cls = classify_query(query)
    if mode == "news":
        cls.category = "Latest news"
        cls.recommended_mode = "news"
        cls.needs_live_search = True
    elif mode == "event":
        cls.needs_event_timeline = True
        cls.needs_live_search = True
        cls.recommended_mode = "event"

    # 1. Date & time handled locally + network verified
    if cls.recommended_mode == "datetime" and mode not in ("news", "research"):
        from core.time_engine import format_datetime_report
        dt_rep = format_datetime_report()
        return {
            "internet_available": check_internet_available(),
            "classification": cls,
            "sources": [],
            "verification": {"confirmed": True, "verdict": "Verified against local Windows clock + IST telemetry."},
            "formatted_report": (
                f"ANSWER:\n{dt_rep}\n\n"
                "CURRENT STATUS:\nReal-time Asia/Kolkata (IST) clock active.\n\n"
                "SOURCES:\n- Windows System Clock (Asia/Kolkata) + Network Time Verification\n\n"
                "VERIFICATION:\nConfirmed."
            ),
        }

    # 2. Check unexpired cache BEFORE hitting live search (only when online or cache is valid)
    online = check_internet_available()
    cached = get_cached_search(query, mode)
    if cached and online:
        return {
            "internet_available": True,
            "from_cache": True,
            "classification": cls,
            "sources": cached.get("sources", []),
            "verification": {"confirmed": True, "verdict": f"Cached live result (fetched {cached.get('fetched_at_ist')}, unexpired)."},
            "formatted_report": cached["payload"],
        }

    # 3. Strict Offline Failure Handling (NEVER pretend live search ran)
    if not online:
        stale = get_stale_fallback(query, mode)
        stale_note = ""
        if stale:
            stale_note = (
                f"\n\nSTORED CACHE NOTICE (UNVERIFIED / POTENTIALLY OUTDATED from {stale.get('fetched_at_ist', 'unknown time')}):\n"
                f"{stale.get('payload', '')[:600]}"
            )
        now_ist = get_ist_now().strftime("%Y-%m-%d %H:%M IST")
        report = (
            "ANSWER:\n"
            "Internet connection is currently unavailable, so a live web search could not be performed. "
            "Latest real-time information could not be verified.\n\n"
            "CURRENT STATUS:\nOFFLINE — Live verification unavailable.\n\n"
            f"DATE:\n{now_ist}\n\n"
            "EXPLANATION:\n"
            "ULTRON does not fabricate live search results when disconnected. Stored memory/cache below (if any) may be outdated and is NOT verified against current web sources."
            f"{stale_note}\n\n"
            "SOURCES:\n- None (internet disconnected)\n\n"
            "VERIFICATION:\nUnconfirmed — internet unavailable."
        )
        return {
            "internet_available": False,
            "classification": cls,
            "sources": [],
            "verification": {"confirmed": False, "verdict": "Offline — no live search performed."},
            "formatted_report": report,
        }

    # 4. Online Live Multi-Provider Retrieval
    sources = gather_verified_sources(query, cls, max_enrich=3)
    if not sources:
        now_ist = get_ist_now().strftime("%Y-%m-%d %H:%M IST")
        report = (
            f"ANSWER:\nNo verified web results were returned for '{query}'.\n\n"
            "CURRENT STATUS:\nUNCONFIRMED\n\n"
            f"DATE:\n{now_ist}\n\n"
            "EXPLANATION:\nAll live search providers timed out or returned empty results. Please try refining the query.\n\n"
            "SOURCES:\n- None returned\n\n"
            "VERIFICATION:\nCould not verify."
        )
        return {
            "internet_available": True,
            "classification": cls,
            "sources": [],
            "verification": {"confirmed": False, "verdict": "No live sources returned."},
            "formatted_report": report,
        }

    audit = verify_cross_source_consistency(sources, needs_fresh=cls.needs_live_search)
    now_ist_str = get_ist_now().strftime("%B %d, %Y %I:%M %p IST (%Y-%m-%d)")

    # 5. Event Timeline Classification when applicable
    ev_report: Optional[EventTimelineReport] = None
    if cls.needs_event_timeline:
        ev_report = verify_event_timeline(query, items=sources)

    # 6. Build Structured Evidence Dossier (for both Gemini Live voice synthesis & Unified output)
    top_sources = sources[:6]
    evidence_bullets = []
    for i, s in enumerate(top_sources, 1):
        d_str = s.published_at or "Date undated"
        body = s.full_excerpt or s.snippet
        evidence_bullets.append(
            f"{i}. [{s.tier_label} | {s.source_name} | {d_str} | {s.news_bucket} | corr={s.corroborated_count}]\n"
            f"   Title: {s.title}\n"
            f"   Details: {body[:340]}\n"
            f"   URL: {s.url}"
        )

    # Group news cleanly when News mode is active
    news_sections = ""
    if cls.category == "Latest news" or mode == "news":
        buckets: dict[str, list[SearchSourceItem]] = {}
        for s in top_sources:
            buckets.setdefault(s.news_bucket, []).append(s)
        sec_lines = ["NEWS CATEGORIZATION:"]
        for bname in ("Breaking News", "Confirmed News", "Developing Stories", "Analysis & Opinion", "Unverified Reports"):
            if buckets.get(bname):
                sec_lines.append(f"- {bname}:")
                for bitem in buckets[bname][:3]:
                    sec_lines.append(f"  * {bitem.title} [{bitem.source_name}, {bitem.published_at or 'Undated'}] — {bitem.url}")
        news_sections = "\n".join(sec_lines) + "\n\n"

    top_fact = top_sources[0]
    direct_summary = f"{top_fact.title} — {(top_fact.full_excerpt or top_fact.snippet)[:280]}"

    if ev_report:
        status_block = (
            f"{ev_report.status} (Announcement: {ev_report.announcement_date} | "
            f"Scheduled: {ev_report.scheduled_date} | Actual: {ev_report.actual_date})"
        )
        explanation_block = ev_report.explanation + "\n\n" + "\n".join(evidence_bullets[:4])
    else:
        status_block = f"{cls.category} — Checked live as of {now_ist_str}"
        explanation_block = "\n".join(evidence_bullets[:4])

    sources_block = "\n".join(
        f"- {s.source_name or s.domain} ({s.tier_label}, {s.published_at or 'Undated'}): {s.url}"
        for s in top_sources
    )

    formatted = (
        f"ANSWER:\n{direct_summary}\n\n"
        f"CURRENT STATUS:\n{status_block}\n\n"
        f"DATE:\nChecked: {now_ist_str} | Newest source date: {audit['newest_date']}\n\n"
        f"EXPLANATION:\n{explanation_block}\n\n"
        f"{news_sections}"
        f"SOURCES:\n{sources_block}\n\n"
        f"VERIFICATION:\n{audit['verdict']}"
    )

    # Save temporary result with strict category TTL
    src_dates = [s.published_at for s in top_sources if s.published_at]
    src_meta = [{"name": s.source_name, "url": s.url, "date": s.published_at, "tier": s.tier_label} for s in top_sources]
    set_cached_search(
        query=query,
        mode=mode,
        category=cls.category,
        payload=formatted,
        ttl_seconds=cls.cache_ttl_seconds,
        source_dates=src_dates,
        sources=src_meta,
    )

    return {
        "internet_available": True,
        "from_cache": False,
        "classification": cls,
        "sources": top_sources,
        "verification": audit,
        "event_report": ev_report,
        "formatted_report": formatted,
    }
