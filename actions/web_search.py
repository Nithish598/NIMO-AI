"""
actions/web_search.py — Upgraded Real-Time Web Search, News & Verification Action for ULTRON.

Routes searches through core/web_intelligence.py:
- Multi-provider live retrieval (Google News RSS, Bing News RSS, DDG News/Web, Gov/PIB boost, Wikipedia)
- Credibility ranking, deduplication, publication date extraction, and cross-source verification
- Event timeline verification (COMPLETED / ONGOING / UPCOMING / POSTPONED / CANCELLED / UNCONFIRMED)
- Honest offline reporting (never fabricates live search when internet is disconnected)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from core.web_intelligence import (
    _fetch_ddg_news,
    _fetch_ddg_text,
    check_internet_available,
    execute_verified_intelligence_query,
)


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
    res = execute_verified_intelligence_query(q, mode="news")
    return res["formatted_report"]


def _search(query: str) -> str:
    res = execute_verified_intelligence_query(query, mode="search")
    return res["formatted_report"]


def _research(query: str) -> str:
    res = execute_verified_intelligence_query(query, mode="research")
    return res["formatted_report"]


def _price(query: str) -> str:
    q = query if "price" in query.lower() else f"current price of {query} today"
    res = execute_verified_intelligence_query(q, mode="price")
    return res["formatted_report"]


def _compare(items: list[str], aspect: str) -> str:
    if not check_internet_available():
        return (
            "ANSWER:\nInternet is unavailable; live comparison could not be retrieved.\n\n"
            "CURRENT STATUS:\nOFFLINE\n\nVERIFICATION:\nUnconfirmed — internet disconnected."
        )
    parts: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(items)))) as pool:
        futs = {
            item: pool.submit(execute_verified_intelligence_query, f"{item} {aspect}", "search")
            for item in items
        }
        for item, f in futs.items():
            try:
                parts[item] = f.result(timeout=12.0)["formatted_report"]
            except Exception as e:
                parts[item] = f"Lookup failed: {e}"

    lines = [f"COMPARISON — {aspect.upper()}", "=" * 45]
    for item in items:
        lines.append(f"\n▸ {item}\n{parts.get(item, '')}")
    return "\n".join(lines)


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

    if player:
        try:
            player.write_log(f"[Search:{mode}] {query or ', '.join(items)}")
        except Exception:
            pass

    print(f"[WebSearch] 🔍 mode={mode!r}  query={query!r}")

    try:
        if mode == "compare" and items:
            return _compare(items, aspect)
        if mode == "news":
            return _news(query)
        if mode == "research":
            return _research(query)
        if mode == "price":
            return _price(query)
        return execute_verified_intelligence_query(query, mode=mode)["formatted_report"]
    except Exception as e:
        print(f"[WebSearch] ❌ Search failed: {e}")
        return f"Search failed: {e}"


TOOL = {
    "name": "web_search",
    "description": (
        "Performs real-time multi-provider web search, news retrieval, source credibility ranking, "
        "date extraction, cross-source fact verification, and event timeline checks. "
        "Use for ALL questions about current affairs, office holders (CM/PM/President/CEO), latest news "
        "(Tamil Nadu, India, International), prices, weather context, or past/upcoming events. "
        "Modes: 'search' (default), 'news', 'research', 'price', 'compare', 'event'."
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
                "description": "search | news | research | price | compare | event",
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
