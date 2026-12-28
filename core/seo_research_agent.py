"""
core/seo_research_agent.py — Legitimate SEO Analysis, Google Services & Dated Live Research Agent (Phases 12 & 17).

Performs real technical SEO inspections on public URLs (title, meta description, canonical,
headings H1-H3, internal/external links, alt coverage, robots.txt, sitemap.xml, TTFB),
search-intent classification, and fresh timestamped web research. Never bypasses access
restrictions or fabricates ranking/traffic statistics.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any


class _SEOHTMLParser(HTMLParser):
    def __init__(self, base_host: str) -> None:
        super().__init__()
        self.base_host = base_host.lower()
        self.in_title = False
        self.cur_heading = ""
        self.title_parts: list[str] = []
        self.meta_desc = ""
        self.meta_robots = ""
        self.canonical = ""
        self.og_tags: dict[str, str] = {}
        self.headings: dict[str, list[str]] = {"h1": [], "h2": [], "h3": []}
        self._h_buf: list[str] = []
        self.internal_links = 0
        self.external_links = 0
        self.images_total = 0
        self.images_with_alt = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self.in_title = True
        elif t in ("h1", "h2", "h3"):
            self.cur_heading = t
            self._h_buf = []
        elif t == "meta":
            nm = amap.get("name", "").lower()
            prop = amap.get("property", "").lower()
            content = amap.get("content", "").strip()
            if nm == "description" and content:
                self.meta_desc = content
            elif nm == "robots" and content:
                self.meta_robots = content
            elif prop.startswith("og:") and content:
                self.og_tags[prop] = content
        elif t == "link" and amap.get("rel", "").lower() == "canonical":
            self.canonical = amap.get("href", "").strip()
        elif t == "a":
            href = amap.get("href", "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                parsed = urllib.parse.urlparse(href)
                if not parsed.netloc or parsed.netloc.lower().endswith(self.base_host):
                    self.internal_links += 1
                else:
                    self.external_links += 1
        elif t == "img":
            self.images_total += 1
            if amap.get("alt", "").strip():
                self.images_with_alt += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title = False
        elif t == self.cur_heading and self.cur_heading in self.headings:
            txt = " ".join("".join(self._h_buf).split()).strip()
            if txt and len(self.headings[self.cur_heading]) < 25:
                self.headings[self.cur_heading].append(txt[:140])
            self.cur_heading = ""
            self._h_buf = []

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        elif self.cur_heading:
            self._h_buf.append(data)


def _make_ssl_context():
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _fetch_public_text(url: str, timeout_s: float = 10.0, max_bytes: int = 400_000) -> tuple[int, str, float, str]:
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ULTRON-SEO-Inspector/1.0"},
    )
    ctx = _make_ssl_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s, context=ctx) as resp:
            status = int(getattr(resp, "status", 200))
            body = resp.read(max_bytes).decode("utf-8", errors="replace")
            return status, body, round((time.perf_counter() - t0) * 1000.0, 1), ""
    except Exception as exc:
        return 0, "", round((time.perf_counter() - t0) * 1000.0, 1), str(exc)


def seo_audit_url(url: str) -> dict[str, Any]:
    """Inspect real technical SEO signals on a public URL (title, meta, headings, links, robots.txt, sitemap.xml)."""
    raw_u = (url or "").strip()
    if not raw_u:
        return {"ok": False, "error": "Provide a public 'url' to inspect."}
    if not raw_u.startswith(("http://", "https://")):
        raw_u = "https://" + raw_u
    parsed = urllib.parse.urlparse(raw_u)
    if not parsed.netloc:
        return {"ok": False, "error": f"Invalid URL: {url}"}

    status, html, ttfb_ms, err = _fetch_public_text(raw_u)
    if status == 0:
        return {"ok": False, "url": raw_u, "error": f"Could not fetch URL: {err}"}

    parser = _SEOHTMLParser(parsed.netloc)
    parser.feed(html)
    title = " ".join("".join(parser.title_parts).split()).strip()

    origin = f"{parsed.scheme}://{parsed.netloc}"
    r_status, r_body, _, _ = _fetch_public_text(f"{origin}/robots.txt", timeout_s=5.0, max_bytes=20_000)
    s_status, s_body, _, _ = _fetch_public_text(f"{origin}/sitemap.xml", timeout_s=5.0, max_bytes=30_000)

    issues: list[str] = []
    if not title:
        issues.append("Missing <title> tag.")
    elif len(title) < 25 or len(title) > 65:
        issues.append(f"Title length ({len(title)} chars) outside recommended 30-60 char window.")
    if not parser.meta_desc:
        issues.append("Missing meta description.")
    elif len(parser.meta_desc) < 70 or len(parser.meta_desc) > 165:
        issues.append(f"Meta description length ({len(parser.meta_desc)} chars) outside recommended 120-160 char window.")
    if len(parser.headings["h1"]) == 0:
        issues.append("Missing H1 heading.")
    elif len(parser.headings["h1"]) > 1:
        issues.append(f"Multiple H1 headings detected ({len(parser.headings['h1'])}).")
    if not parser.canonical:
        issues.append("Missing canonical <link> tag.")
    if parser.images_total > 0 and parser.images_with_alt < parser.images_total:
        issues.append(f"{parser.images_total - parser.images_with_alt}/{parser.images_total} images missing alt attributes.")

    return {
        "ok": True,
        "url": raw_u,
        "inspected_utc": datetime.now(timezone.utc).isoformat(),
        "http_status": status,
        "response_ms": ttfb_ms,
        "html_bytes": len(html.encode("utf-8")),
        "title": title,
        "title_length": len(title),
        "meta_description": parser.meta_desc,
        "meta_description_length": len(parser.meta_desc),
        "meta_robots": parser.meta_robots,
        "canonical": parser.canonical,
        "open_graph": parser.og_tags,
        "headings": parser.headings,
        "links": {"internal": parser.internal_links, "external": parser.external_links},
        "images": {"total": parser.images_total, "with_alt": parser.images_with_alt},
        "robots_txt": {"accessible": r_status == 200, "http_status": r_status, "preview": r_body[:300] if r_status == 200 else ""},
        "sitemap_xml": {"accessible": s_status == 200, "http_status": s_status, "url_tags_detected": len(re.findall(r"<loc>", s_body)) if s_status == 200 else 0},
        "technical_issues": issues,
    }


def classify_search_intent(keyword: str) -> str:
    low = (keyword or "").lower()
    if any(w in low for w in ("buy", "price", "discount", "coupon", "order", "download", "sign up", "free trial")):
        return "transactional"
    if any(w in low for w in ("best", "top", "review", "vs", "compare", "alternative", "comparison")):
        return "commercial"
    if any(w in low for w in ("login", "official", "website", "dashboard", "docs", "github")):
        return "navigational"
    return "informational"


def seo_keyword_research(topic: str) -> dict[str, Any]:
    """Search-intent classification + fresh live topic research (never fabricates search-volume/ranking metrics)."""
    q = (topic or "").strip()
    if not q:
        return {"ok": False, "error": "Provide 'topic' or 'keyword'."}
    intent = classify_search_intent(q)
    from core.mcp_servers.ultron_workspace_mcp import tool_web_research
    live = tool_web_research({"query": q, "max_results": 6})
    suggestions = [
        {"keyword": q, "intent": intent},
        {"keyword": f"what is {q}", "intent": "informational"},
        {"keyword": f"how to use {q}", "intent": "informational"},
        {"keyword": f"best {q} tools", "intent": "commercial"},
        {"keyword": f"{q} tutorial", "intent": "informational"},
        {"keyword": f"{q} vs alternatives", "intent": "commercial"},
    ]
    return {
        "ok": True,
        "topic": q,
        "retrieved_utc": datetime.now(timezone.utc).isoformat(),
        "primary_intent": intent,
        "keyword_clusters": suggestions,
        "live_sources": live.get("results", []) if live.get("ok") else [],
        "honest_note": "Search volumes and SERP rank positions require an authenticated SEO data API (e.g. Google Search Console / Ahrefs) and are NOT fabricated here.",
    }


_GOOGLE_SERVICES: dict[str, str] = {
    "search": "https://www.google.com/",
    "gmail": "https://mail.google.com/",
    "drive": "https://drive.google.com/",
    "docs": "https://docs.google.com/",
    "sheets": "https://sheets.google.com/",
    "slides": "https://slides.google.com/",
    "calendar": "https://calendar.google.com/",
    "forms": "https://forms.google.com/",
    "keep": "https://keep.google.com/",
    "photos": "https://photos.google.com/",
    "maps": "https://maps.google.com/",
    "meet": "https://meet.google.com/",
    "contacts": "https://contacts.google.com/",
    "translate": "https://translate.google.com/",
    "gemini": "https://gemini.google.com/",
    "youtube": "https://www.youtube.com/",
}


def google_services_control(service: str, action: str = "open", query: str = "") -> dict[str, Any]:
    """Open or search across connected Google web services or run dated live research."""
    svc = (service or "search").strip().lower().replace("google ", "").replace("google_", "")
    act = (action or "open").strip().lower()
    if act == "fresh_search":
        from core.mcp_servers.ultron_workspace_mcp import tool_web_research
        res = tool_web_research({"query": query or svc, "max_results": 6})
        res["retrieved_utc"] = datetime.now(timezone.utc).isoformat()
        return res

    if svc not in _GOOGLE_SERVICES:
        return {"ok": False, "error": f"Unknown Google service '{service}'. Supported: {sorted(_GOOGLE_SERVICES.keys())}"}

    url = _GOOGLE_SERVICES[svc]
    if query:
        q_enc = urllib.parse.quote_plus(query)
        if svc == "search":
            url = f"https://www.google.com/search?q={q_enc}"
        elif svc == "maps":
            url = f"https://www.google.com/maps/search/{q_enc}"
        elif svc == "translate":
            url = f"https://translate.google.com/?sl=auto&tl=en&text={q_enc}"
        elif svc == "youtube":
            url = f"https://www.youtube.com/results?search_query={q_enc}"
        elif svc == "drive":
            url = f"https://drive.google.com/drive/search?q={q_enc}"

    if act == "url":
        return {"ok": True, "service": svc, "url": url}

    from core.app_readiness import wait_for_window_ready
    from core.mcp_servers.ultron_apps_mcp import _find_chrome_exe
    exe = _find_chrome_exe()
    if exe:
        subprocess.Popen([exe, url], shell=False)
    else:
        os.startfile(url)  # type: ignore[attr-defined]
    rep = wait_for_window_ready(f"Google {svc.title()}", process_names=("chrome.exe",), title_patterns=("google chrome", svc), timeout_s=8.0, focus=True)
    return {"ok": True, "service": svc, "url": url, "verified_window": rep.ready, "window_title": rep.title}
