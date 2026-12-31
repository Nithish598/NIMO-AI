"""
actions/web_search.py — Google-Powered Latest Web Search & Live News Action for ULTRON.

Routes searches through core/google_search_engine.py:
- Primary Google Search (Serper.dev Google SERP + Gemini Google Search Grounding when active)
- Specialized verified live adapters (GoodReturns India Gold Rate + Yahoo spot cross-check,
  Wikipedia REST tech-disambiguated summaries, Google News RSS India, live shopping & specs)
- Preserves ULTRON's older UI display (no embedded Chrome-like panel)
- Simple Date & Time queries return verified clock output without opening any search box
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from core.google_search_engine import (
    check_internet_online,
    classify_search_intent,
    execute_google_search,
)
from core.web_intelligence import (
    _fetch_ddg_news,
    _fetch_ddg_text,
)


def _format_voice_and_log_summary(res: dict[str, Any]) -> str:
    """Format a concise, accurate, strictly grounded summary for ULTRON voice & older display."""
    if res.get("offline"):
        return (
            "Internet appears offline; live search results could not be retrieved. "
            f"Checked: {res.get('checked_at_ist', '')}."
        )
    tab = str(res.get("tab") or "all").lower()
    checked = str(res.get("checked_at_ist") or "")
    q = str(res.get("query") or "")
    lines: list[str] = []

    if tab == "news":
        items = res.get("items") or []
        if not items:
            return f"No recent verified news articles were found for '{q}'."
        lines.append(f"Latest verified news for '{q}' (checked {checked}):")
        for idx, it in enumerate(items[:8], 1):
            pub = it.get("publisher") or it.get("domain") or "News"
            dt = f" ({it.get('published_at')})" if it.get("published_at") else ""
            lines.append(f"{idx}. {it.get('title', '')} — {pub}{dt}\n   {it.get('url', '')}")
        return "\n".join(lines)

    if tab == "shopping":
        items = res.get("items") or []
        if not items:
            return f"No live product results were retrieved for '{q}'."
        lines.append(f"Top live products for '{q}' (checked {checked}):")
        for idx, it in enumerate(items[:6], 1):
            price = it.get("price") or "See merchant"
            specs = f" — {it.get('specs')[:130]}" if it.get("specs") else ""
            lines.append(f"{idx}. {it.get('title', '')} ({price}){specs}\n   {it.get('url', '')}")
        return "\n".join(lines)

    ans = str(res.get("answer") or "").strip()
    exp = str(res.get("explanation") or "").strip()
    if ans:
        lines.append(ans)
    if exp and exp != ans:
        lines.append(exp[:500])

    products = res.get("products") or []
    if products:
        lines.append("\nTop Live Products:")
        for idx, p in enumerate(products[:5], 1):
            specs = f" — {p.get('specs')[:100]}" if p.get("specs") else ""
            lines.append(f"{idx}. {p.get('title', '')} ({p.get('price', '')}){specs}")

    srcs = res.get("sources") or res.get("items") or []
    if srcs:
        lines.append(f"\nVerified live as of {checked}. Sources:")
        for s in srcs[:5]:
            lines.append(f"- {s.get('title', '')} ({s.get('url', '')})")
    return "\n".join(lines) or f"Live Google search completed for '{q}'."


# Backward-compatible helpers imported by main.py and background_monitor.py
def _ddg_news(query: str, max_results: int = 8) -> list[dict]:
    items = _fetch_ddg_news(query, max_results=max_results)
    return [
        {
            "title": it.title,
            "snippet": it.snippet,
            "url": it.url,
            "source": it.source_name,
            "date": it.published_at,
        }
        for it in items
    ]


def _ddg_search(query: str, max_results: int = 6) -> list[dict]:
    items = _fetch_ddg_text(query, max_results=max_results)
    return [
        {"title": it.title, "snippet": it.snippet, "url": it.url}
        for it in items
    ]


def _news(query: str = "") -> str:
    q = (query or "top world news today").strip()
    res = execute_google_search(q, tab="news", page=1)
    return _format_voice_and_log_summary(res)


def _search(query: str) -> str:
    res = execute_google_search(query, tab="all", page=1)
    return _format_voice_and_log_summary(res)


def _research(query: str) -> str:
    res = execute_google_search(query, tab="all", page=1)
    return _format_voice_and_log_summary(res)


def _price(query: str) -> str:
    res = execute_google_search(query, tab="all", page=1)
    return _format_voice_and_log_summary(res)


def _compare(items: list[str], aspect: str) -> str:
    if not check_internet_online():
        return "Internet is unavailable; live comparison could not be retrieved."
    parts: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(items)))) as pool:
        futs = {
            item: pool.submit(execute_google_search, f"{item} {aspect}", tab="all", page=1)
            for item in items
        }
        for item, f in futs.items():
            try:
                parts[item] = _format_voice_and_log_summary(f.result(timeout=12.0))
            except Exception as e:
                parts[item] = f"Lookup failed: {e}"

    lines = [f"COMPARISON — {aspect.upper()}", "=" * 45]
    for item in items:
        lines.append(f"\n▸ {item}\n{parts.get(item, '')}")
    return "\n".join(lines)


def _to_info_panel_payload(res: dict[str, Any]) -> dict[str, Any]:
    """Convert execute_google_search() output into the bright-white ChatGPT Search Results payload."""
    tab = str(res.get("tab") or "all").lower()
    raw_items = (res.get("items") or []) if tab == "news" else (res.get("sources") or res.get("items") or [])
    articles: list[dict[str, Any]] = []
    for s in raw_items[:10]:
        if not isinstance(s, dict):
            continue
        url = str(s.get("url") or "").strip()
        articles.append({
            "title": str(s.get("title") or "").strip(),
            "url": url,
            "source_name": str(s.get("publisher") or s.get("merchant") or s.get("domain") or "Web").strip(),
            "published_at": str(s.get("published_at") or res.get("checked_at_ist") or "").strip(),
            "snippet": str(s.get("specs") or s.get("snippet") or "").strip(),
            "bucket": "Latest News" if tab == "news" else str(s.get("provider") or "Google Search"),
        })
    ans = str(res.get("answer") or "").strip()
    exp = str(res.get("explanation") or "").strip()
    if tab == "news" and not ans and articles:
        ans = f"Latest verified news for '{res.get('query', '')}' ({res.get('checked_at_ist', '')}):"
    return {
        "query": str(res.get("query") or ""),
        "mode": "news" if tab == "news" else "research",
        "intent": str(res.get("intent") or ""),
        "answer": ans,
        "explanation": exp,
        "summary": ans or exp,
        "live_card": res.get("live_card"),
        "products": list(res.get("products") or (res.get("items") if tab == "shopping" else []) or []),
        "related_queries": list(res.get("related_queries") or []),
        "checked_at_ist": str(res.get("checked_at_ist") or ""),
        "provider_used": str(res.get("provider_used") or "Google Search"),
        "status": str(res.get("freshness_status") or ("LIVE_VERIFIED" if articles or ans else "UNCONFIRMED")),
        "verification": f"{res.get('provider_used') or 'Google Search'} • {res.get('checked_at_ist') or ''}".strip(" •"),
        "articles": articles,
        "images": list(res.get("images") or []),
        "videos": [],
        "error": str(res.get("error") or ""),
    }


def web_search(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    query = str(params.get("query", "") or "").strip()
    mode = str(params.get("mode", "search") or "search").lower().strip()
    items = params.get("items", []) or []
    aspect = str(params.get("aspect", "general") or "general").strip() or "general"

    if not query and not items:
        return "Please provide a search query."

    if items and mode != "compare":
        mode = "compare"

    # Guardrail: Simple Date/Time queries should return verified time directly without opening any panel!
    if mode != "compare":
        intent_info = classify_search_intent(query)
        if intent_info["intent"] == "DATETIME_SIMPLE":
            from actions.realtime_clock import format_datetime_report
            return format_datetime_report(verify_network=True)

    if player:
        try:
            player.write_log(f"[GoogleSearch:{mode}] {query or ', '.join(items)}")
        except Exception:
            pass

    print(f"[WebSearch] 🔍 mode={mode!r}  query={query!r}")

    try:
        if mode == "compare" and items:
            q_cmp = " vs ".join(items) + (f" {aspect}" if aspect and aspect != "general" else "")
            if player and hasattr(player, "show_media_loading"):
                player.show_media_loading(f"Comparing {', '.join(items)}…")
            res_cmp = execute_google_search(q_cmp, tab="all", page=1)
            if player and hasattr(player, "show_info"):
                player.show_info(f"COMPARE — {q_cmp}", _to_info_panel_payload(res_cmp))
            return _compare(items, aspect)

        tab = "news" if mode == "news" else ("shopping" if mode == "shopping" else "all")
        if player and hasattr(player, "show_media_loading"):
            player.show_media_loading(f"Searching '{query}'…")
        res = execute_google_search(query, tab=tab, page=1)
        if player and hasattr(player, "show_info"):
            hdr = f"{'NEWS' if tab == 'news' else 'SEARCH'} — {query}"
            player.show_info(hdr, _to_info_panel_payload(res))
        return _format_voice_and_log_summary(res)
    except Exception as e:
        print(f"[WebSearch] ❌ Search failed: {e}")
        return f"Search failed: {e}"


TOOL = {
    "name": "web_search",
    "description": (
        "Google-powered real-time web search, live rate retrieval (gold, prices), "
        "product research (mobiles, laptops), latest Google News, and verified knowledge. "
        "Do NOT call web_search for simple 'what time is it' / 'what is the date' queries (use get_realtime_datetime instead). "
        "Modes: 'search' (default), 'news', 'research', 'price', 'shopping', 'compare', 'event'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "query": {
                "type": "STRING",
                "description": "Search query or topic",
            },
            "mode": {
                "type": "STRING",
                "description": "search | news | research | price | shopping | compare | event",
            },
            "items": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "Items to compare (compare mode)",
            },
            "aspect": {
                "type": "STRING",
                "description": "Comparison aspect: price | specs | reviews | features",
            },
        },
        "required": ["query"],
    },
    "handler": web_search,
}
