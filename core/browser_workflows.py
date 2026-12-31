"""
core/browser_workflows.py — Specialized Website Workflow Modules for ULTRON.

All workflows sit cleanly atop `AutonomousBrowserEngine`, `BrowserFormEngine`,
`BrowserInteractionEngine`, `LoginCheckpointManager`, and `AgentBrowserClient`
under ONE shared browser lock and unified task state:
  A. ShoppingWorkflow     — Amazon, Flipkart, Meesho, Shopsy & generic e-commerce
  B. TrainWorkflow        — IRCTC and accessible train search/booking portals
  C. FlightWorkflow       — Google Flights and accessible airline/travel portals
  D. FoodGroceryWorkflow  — Swiggy, Zomato, Blinkit, Zepto & generic food/grocery
     (aliased as FoodWorkflow for backward compatibility)
  E. ResearchWorkflow     — Multi-tab web research, article & table extraction

Non-negotiable safety rules:
  - NEVER bypass CAPTCHA, OTP, login walls, or rate limits (pause honestly in
    `WAITING_FOR_USER_INPUT` via `LoginCheckpointManager`).
  - NEVER place orders, submit checkout/payment, or complete bookings automatically —
    require explicit review + `WAITING_FOR_USER_AUTHORIZATION` and stop strictly
    BEFORE checkout/payment/final order placement.
  - NEVER report cart/action success based only on a click — verify actual DOM cart
    contents and quantities.
  - NEVER invent personal/passenger details.
  - Keep direct CLI navigation/extraction/comparison at 0 LLM tokens wherever possible.
  - Clearly separate verified webpage facts + source URLs from inferences.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Optional
from urllib.parse import quote_plus, urljoin, urlparse

from core.agent_browser_client import AgentBrowserClient, log_browser_event
from core.autonomous_browser_engine import (
    AutonomousBrowserEngine,
    BrowserTaskState,
    BrowserTaskStatus,
    PageObservation,
    TaskCheckpoint,
    detect_prompt_injection,
    get_autonomous_browser_engine,
    sanitize_untrusted_page_data,
)
from core.browser_form_engine import BrowserFormEngine, get_browser_form_engine


# ── Platform Registries & Natural-Language Request Parsers (0 LLM Tokens) ───

ECOMMERCE_PLATFORMS: dict[str, dict[str, str]] = {
    "flipkart": {
        "name": "Flipkart",
        "search": "https://www.flipkart.com/search?q={q}",
        "orders": "https://www.flipkart.com/account/orders",
        "cart": "https://www.flipkart.com/viewcart",
    },
    "amazon": {
        "name": "Amazon",
        "search": "https://www.amazon.in/s?k={q}",
        "orders": "https://www.amazon.in/gp/your-account/order-history",
        "cart": "https://www.amazon.in/gp/cart/view.html",
    },
    "meesho": {
        "name": "Meesho",
        "search": "https://www.meesho.com/search?q={q}",
        "orders": "https://www.meesho.com/orders",
        "cart": "https://www.meesho.com/checkout/cart",
    },
    "shopsy": {
        "name": "Shopsy",
        "search": "https://www.shopsy.in/search?q={q}",
        "orders": "https://www.shopsy.in/account/orders",
        "cart": "https://www.shopsy.in/viewcart",
    },
}

FOOD_GROCERY_PLATFORMS: dict[str, dict[str, str]] = {
    "swiggy": {
        "name": "Swiggy",
        "category": "food",
        "search": "https://www.swiggy.com/search?query={q}",
    },
    "zomato": {
        "name": "Zomato",
        "category": "food",
        "search": "https://www.zomato.com/search?q={q}",
    },
    "blinkit": {
        "name": "Blinkit",
        "category": "grocery",
        "search": "https://blinkit.com/s/?q={q}",
    },
    "zepto": {
        "name": "Zepto",
        "category": "grocery",
        "search": "https://www.zeptonow.com/search?query={q}",
    },
}


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (s or "").strip().lower()).strip("_")[:64]


def _token_overlap_score(needle: str, haystack: str) -> float:
    n_toks = [t for t in re.findall(r"[a-z0-9]+", (needle or "").lower()) if len(t) >= 2]
    h_toks = set(re.findall(r"[a-z0-9]+", (haystack or "").lower()))
    if not n_toks or not h_toks:
        return 0.0
    hits = sum(1 for t in n_toks if t in h_toks)
    return hits / len(n_toks)


def normalize_ecommerce_site(site: str = "", url: str = "", text: str = "") -> str:
    """Resolve Amazon, Flipkart, Meesho, or Shopsy (including 'shopsee') deterministically."""
    for src in (site, url, text):
        low = (src or "").strip().lower()
        if not low:
            continue
        if "amazon" in low:
            return "amazon"
        if "meesho" in low:
            return "meesho"
        if "shopsy" in low or "shopsee" in low:
            return "shopsy"
        if "flipkart" in low:
            return "flipkart"
    return "flipkart"


def normalize_food_grocery_platform(platform: str = "", url: str = "", text: str = "") -> str:
    """Resolve Swiggy, Zomato, Blinkit, or Zepto deterministically."""
    for src in (platform, url, text):
        low = (src or "").strip().lower()
        if not low:
            continue
        if "blinkit" in low or "grofers" in low:
            return "blinkit"
        if "zepto" in low:
            return "zepto"
        if "zomato" in low:
            return "zomato"
        if "swiggy" in low:
            return "swiggy"
    return "swiggy"


def parse_min_rating(text: str) -> Optional[float]:
    s = (text or "").strip().lower()
    if not s:
        return None
    m = re.search(
        r"(?:rating\s*(?:above|over|>=|at\s*least)?\s*|above\s+|over\s+|min(?:imum)?\s+rating\s*)?([1-4](?:\.\d)?|5(?:\.0)?)\s*(?:\+|plus|stars?|★|\s+and\s+above|\s+rating)",
        s,
    )
    if m:
        try:
            v = float(m.group(1))
            if 1.0 <= v <= 5.0:
                return v
        except Exception:
            pass
    m2 = re.search(r"rating\s*(?:above|over|>=|:)?\s*([1-4](?:\.\d)?|5(?:\.0)?)\b", s)
    if m2:
        try:
            v = float(m2.group(1))
            if 1.0 <= v <= 5.0:
                return v
        except Exception:
            pass
    return None


def parse_quantity_from_text(text: str, default: int = 1) -> int:
    s = (text or "").strip().lower()
    if not s:
        return max(1, int(default))
    m = re.search(r"\b(?:qty|quantity|count)\s*[:=]?\s*(\d{1,2})\b", s)
    if m:
        return max(1, min(20, int(m.group(1))))
    m2 = re.search(r"\b(\d{1,2})\s*(?:pieces?|pcs|units?|packs?|items?|plates?|bottles?|boxes?)\b", s)
    if m2:
        return max(1, min(20, int(m2.group(1))))
    return max(1, int(default))


def parse_requested_count(text: str, default: int = 5, max_count: int = 5) -> int:
    """Parse requested comparison count (e.g. 'five best phones', 'top 3 laptops') bounded to 1..max_count."""
    s = (text or "").strip().lower()
    if not s:
        return default
    word_map = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    m_num = re.search(
        r"\b(?:top|best|find|compare|show|list|give\s+me|the)\s+(?:the\s+)?(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b",
        s,
    )
    if not m_num:
        m_num = re.search(
            r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:best|top|good|distinct|eligible|mobile|phone|smartphone|laptop|product|option)",
            s,
        )
    if m_num:
        tok = m_num.group(1)
        val = word_map.get(tok) if tok in word_map else (int(tok) if tok.isdigit() else default)
        if val is not None and val >= 1:
            return max(1, min(max_count, val))
    return default


def parse_shopping_request(
    raw_text: str,
    *,
    site: str = "",
    url: str = "",
    max_budget: Optional[float] = None,
    min_rating: Optional[float] = None,
    variant: str = "",
    quantity: int = 1,
    query_hint: str = "",
) -> dict[str, Any]:
    """Extract clean shopping query, platform, budget, rating, count, variant, and quantity at 0 LLM tokens."""
    txt = (raw_text or "").strip()
    q_hint = (query_hint or "").strip()
    meta_txt = f"{q_hint} {txt}".strip() if (q_hint and txt and q_hint.lower() not in txt.lower()) else (txt or q_hint)
    plat = normalize_ecommerce_site(site, url, meta_txt)
    budget = max_budget if max_budget is not None else parse_budget_inr(meta_txt)
    rating = min_rating if min_rating is not None else parse_min_rating(meta_txt)
    qty = quantity if quantity and int(quantity) > 1 else parse_quantity_from_text(meta_txt, default=1)
    req_count = parse_requested_count(meta_txt, default=5, max_count=5)
    low_txt = meta_txt.lower()
    wants_cheapest = bool(re.search(r"\b(cheapest|lowest\s+price|low\s+to\s+high|most\s+affordable|entry\s+level)\b", low_txt))
    wants_best_in_tier = (not wants_cheapest) and bool(
        re.search(r"\b(best|top|compare|good|flagship|recommended|five|three|four|\d+\s+best)\b", low_txt)
    )

    var_str = (variant or "").strip()
    if not var_str:
        found_vars: list[str] = []
        m_size = re.search(r"\bsize\s*[:=]?\s*(xxxl|xxl|xl|xs|[sml]|\d{2})\b", meta_txt, re.I)
        if m_size:
            found_vars.append(m_size.group(1).upper())
        m_mem = re.search(r"\b(\d{1,2}\s*gb\s*(?:ram)?(?:\s*/\s*\d{2,3}\s*gb)?|\d{2,3}\s*gb\s*(?:rom|storage)?)\b", meta_txt, re.I)
        if m_mem:
            found_vars.append(re.sub(r"\s+", " ", m_mem.group(1).strip()))
        var_str = ", ".join(found_vars)

    def _clean_query_text(source_text: str) -> str:
        cq = (source_text or "").strip()
        # Strip trailing comparison price/rating tags like '— ₹29,999' or '(price ₹29,999)'
        cq = re.sub(r"(?i)\s*(?:—|–|-)\s*(?:₹|rs\.?|inr)\s*[\d,]+.*$", " ", cq)
        cq = re.sub(r"(?i)\(\s*price\s*(?:₹|rs\.?|inr)?\s*[\d,]+\s*\)", " ", cq)
        # Strip multi-word English & Tanglish intent wrappers before single-token cleanup
        cq = re.sub(
            r"(?i)\b(?:open\s+found\s+product\s+page\s+for|direct\s+page\s+order\s+prepare\s+for|"
            r"1\s+right\s+option\s+already\s+parsed|already\s+parsed|add(?:\s+it)?\s+to\s+(?:my\s+)?cart|"
            r"verify(?:\s+the)?\s+cart|do\s+not\s+place(?:\s+the)?\s+order|order\s+poda\s+vendam|"
            r"checkout\s+poga\s+vendam|cart-la\s+add(?:\s+pannitu|\s+pannu)?|cart\s+la\s+add(?:\s+pannitu|\s+pannu)?)\b",
            " ",
            cq,
        )
        # Strip currency budget phrases (note: '₹' is non-word so NEVER guard it with '\b'!)
        cq = re.sub(
            r"(?i)(?:(?:under|below|within|budget(?:-kulla|\s+kulla|\s+of)?)\s*)?(?:₹|rs\.?|inr)\s*[\d,]+k?(?:\s*budget(?:-kulla|\s+kulla)?)?",
            " ",
            cq,
        )
        # Clean natural-language wrappers (English & Tanglish) so search receives crisp product keywords
        cq = re.sub(
            r"(?i)\b(?:ultron|please|search\s+for|find(?:\s+me)?|show(?:\s+me)?|give(?:\s+me)?|list|suggest|buy|order|shop\s+for|compare|best|top|"
            r"prepare\s+checkout|add\s+to\s+cart|check\s+price|"
            r"on\s+(?:amazon|flipkart|meesho|shopsy|shopsee)|(?:amazon|flipkart|meesho|shopsy|shopsee)(?:-la|\s+la)?|"
            r"under\s*[\d,]+k?|below\s*[\d,]+k?|within\s*[\d,]+k?|"
            r"budget(?:-kulla|\s+kulla|\s+of)?\s*[\d,]*k?|budget(?:-kulla|\s+kulla)|"
            r"rating\s*(?:above|over|>=)?\s*\d(?:\.\d)?\+?|cart-la|pannitu|pannu|panni|poda|podu|vendam|poga|kudu|kaattu|thedu|nalla)\b",
            " ",
            cq,
        )
        # Strip Tanglish accusative suffix like 'phone-a' -> '' or 'mobile-a' -> 'mobile'
        cq = re.sub(r"(?i)\bphone-a\b", " ", cq)
        cq = re.sub(r"(?i)\b([a-z0-9]{3,})-a\b", r"\1", cq)
        # Remove leftover count words and leading/trailing articles/prepositions (e.g. 'the five mobile phones' -> 'mobile phones')
        cq = re.sub(
            r"(?i)\b(?:the|a|an|some|any|distinct|eligible|good|options|products|items|one|two|three|four|five|six|seven|eight|nine|ten)\b",
            " ",
            cq,
        )
        cq = re.sub(r"(?i)^\s*\d{1,2}\s+(?=[a-z])", " ", cq)
        cq = re.sub(r"(?i)\b\d{1,2}\s+(?=(?:mobile|phone|smartphone|laptop|earbud|watch|tv|tablet|headphone)s?\b)", " ", cq)
        cq = re.sub(r"[,.;:!?₹]+", " ", cq)
        cq = re.sub(r"\s+", " ", cq).strip()
        return cq

    # Prefer explicit caller `query_hint` when present so Tanglish `goal` never pollutes search terms!
    clean_q = _clean_query_text(q_hint) if q_hint else _clean_query_text(txt)
    if len(clean_q) < 2 and txt:
        clean_q = _clean_query_text(txt)
    if len(clean_q) < 2:
        clean_q = q_hint or txt

    return {
        "platform": plat,
        "platform_name": ECOMMERCE_PLATFORMS.get(plat, {}).get("name", plat.title()),
        "clean_query": clean_q,
        "max_budget": budget,
        "min_rating": rating,
        "requested_count": req_count,
        "wants_best_in_tier": wants_best_in_tier,
        "wants_cheapest": wants_cheapest,
        "variant": var_str,
        "quantity": qty,
    }


def parse_food_grocery_request(
    raw_text: str,
    *,
    platform: str = "",
    url: str = "",
    max_budget: Optional[float] = None,
    min_rating: Optional[float] = None,
    dietary: str = "",
    location: str = "",
    sort_by: str = "",
    quantity: int = 1,
) -> dict[str, Any]:
    """Extract food/grocery query, platform, budget, rating, dietary & delivery filters at 0 LLM tokens."""
    txt = (raw_text or "").strip()
    plat = normalize_food_grocery_platform(platform, url, txt)
    pinfo = FOOD_GROCERY_PLATFORMS.get(plat, {"name": plat.title(), "category": "food"})
    budget = max_budget if max_budget is not None else parse_budget_inr(txt)
    rating = min_rating if min_rating is not None else parse_min_rating(txt)
    qty = quantity if quantity and int(quantity) > 1 else parse_quantity_from_text(txt, default=1)

    low = txt.lower()
    diet = (dietary or "").strip().lower()
    if not diet:
        if re.search(r"\b(?:non[-\s]?veg|chicken|mutton|fish|egg|prawn)\b", low):
            diet = "non-veg"
        elif re.search(r"\b(?:pure\s+veg|veg\s+only|vegetarian|\bveg\b)\b", low):
            diet = "veg"

    free_deliv = bool(re.search(r"\bfree\s+delivery\b", low))
    fast_deliv = bool(re.search(r"\b(?:fast\s+delivery|fastest|quick\s+delivery|under\s+\d+\s*mins?)\b", low))

    sort = (sort_by or "").strip().lower()
    if not sort:
        if re.search(r"\b(?:cheapest|lowest\s+price|low\s+to\s+high|budget)\b", low):
            sort = "price_low"
        elif re.search(r"\b(?:highest\s+rated|best\s+rated|top\s+rated)\b", low):
            sort = "rating"
        elif fast_deliv:
            sort = "delivery_time"

    loc = (location or "").strip()
    if not loc:
        m_loc = re.search(r"\b(?:in|near|at|deliver\s+to)\s+([A-Za-z][A-Za-z\s]{2,28}?)(?:\s+(?:under|below|on|from|with|rating)|$)", txt, re.I)
        if m_loc:
            cand = m_loc.group(1).strip()
            if cand.lower() not in ("swiggy", "zomato", "blinkit", "zepto", "chrome", "tamil", "english"):
                loc = cand

    clean_q = re.sub(
        r"(?i)\b(?:ultron|please|order|find|search\s+for|compare|best|top|restaurants?|groceries|grocery|"
        r"on\s+(?:swiggy|zomato|blinkit|zepto)|(?:swiggy|zomato|blinkit|zepto)(?:-la|\s+la)?|"
        r"under\s*(?:₹|rs\.?|inr)?\s*[\d,]+k?|below\s*(?:₹|rs\.?|inr)?\s*[\d,]+k?|within\s*(?:₹|rs\.?|inr)?\s*[\d,]+k?|"
        r"free\s+delivery|fast\s+delivery|rating\s*(?:above|over|>=)?\s*\d(?:\.\d)?\+?|pannu|kudu|kaattu)\b",
        " ",
        txt,
    )
    clean_q = re.sub(r"[,.;:!?]+", " ", clean_q)
    clean_q = re.sub(r"\s+", " ", clean_q).strip()
    if len(clean_q) < 2:
        clean_q = txt

    return {
        "platform": plat,
        "platform_name": pinfo["name"],
        "category": pinfo["category"],
        "clean_query": clean_q,
        "max_budget": budget,
        "min_rating": rating,
        "dietary": diet,
        "free_delivery": free_deliv,
        "fast_delivery": fast_deliv,
        "sort_by": sort,
        "location": loc,
        "quantity": qty,
    }


# ── Compact Read-Only DOM Extractors (0 LLM Tokens) ─────────────────────────

_EXTRACT_PRODUCTS_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const walkText = el => {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const a = [];
    while (w.nextNode()) { const t = w.currentNode.nodeValue.trim(); if (t) a.push(t); }
    return a.join(' ');
  };
  const parsePrice = s => {
    const m = (s || '').match(/(?:₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)/i);
    return m ? parseFloat(m[1].replace(/,/g, '')) : null;
  };
  const out = [];
  const seen = new Set();
  // Support Amazon, Flipkart (2026 DOM + legacy), Meesho, Shopsy, and generic e-commerce product cards
  const selectors = [
    '[data-component-type="s-search-result"]',
    '[data-asin]:not([data-asin=""])',
    '[data-id]',
    'div.tUxRFH',
    'div._75nlfW > div',
    '[data-testid*="product" i]',
    '[class*="ProductCard" i]',
    '[class*="NewProductCard" i]',
    '.product-card',
    '.product-item',
    'article.product',
    'article[data-product]'
  ];
  const nodes = [];
  const seenNodes = new Set();
  for (const sel of selectors) {
    document.querySelectorAll(sel).forEach(el => {
      if (!seenNodes.has(el) && el.offsetParent !== null) {
        seenNodes.add(el);
        nodes.push(el);
      }
    });
    if (nodes.length >= 40) break;
  }
  const stripBadges = s => clean(s)
    .replace(/^(?:(?:Bestseller|Sponsored|Trending|Hot\s+Deal|Top\s+Rated|Add\s+to\s+Compare|Currently\s+unavailable|Flipkart\s+Assured|F-Assured|Meesho\s+Trusted|Shopsy\s+Assured)\s*)+/i, '')
    .replace(/\s*(?:Add\s+to\s+Compare)\s*/gi, ' ')
    .replace(/\s+\b[1-5](?:\.\d)?\s*[\d,]+\s*Ratings?\s*&\s*[\d,]+\s*Reviews?.*$/i, '')
    .trim();
  for (const card of nodes) {
    const txt = clean(walkText(card));
    if (txt.length < 12 || txt.length > 2200) continue;
    const priceM = txt.match(/(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?/i);
    const priceNum = priceM ? parsePrice(priceM[0]) : null;
    if (priceNum === null) continue;

    // Extract clean product title — check Flipkart 2026 (.RG5Slk), legacy (.KzDlHZ/.wjcEIp), headings, and card img[alt];
    // NEVER fall back to outer card <a> containing specs + ratings!
    const titleEl = card.querySelector('.RG5Slk, .KzDlHZ, .wjcEIp, h2 a, h2, h3, .product-title, [data-testid*="title" i], [class*="ProductTitle" i], a[title]');
    const imgEl = card.querySelector('img[src*="rukminim"], img[src*="flixcart"], img[src*="media-amazon"], img[alt]:not([alt=""]), img');
    const imgAlt = imgEl ? stripBadges(imgEl.getAttribute('alt') || '') : '';
    let title = stripBadges(titleEl ? (titleEl.getAttribute('title') || walkText(titleEl)) : '');
    if ((!title || title.length < 3 || title.length > 140) && imgAlt && imgAlt.length >= 4 && !/^(image|product|flipkart|assured)$/i.test(imgAlt)) {
      title = imgAlt;
    }
    if (!title || title.length < 3) {
      const leaf = Array.from(card.querySelectorAll('div, span, a')).find(el => {
        if (el.children.length > 0) return false;
        const t = stripBadges(el.innerText || '');
        return t.length >= 6 && t.length <= 115 && !/^(?:₹|Rs\.?|INR|\$|\d[\d,]*\s*(?:Ratings?|Reviews?)|%|\d\.\d|Lowest price|Super Deals|Hot Deal|Off on Exchange|Bank Offer)/i.test(t);
      });
      title = leaf ? stripBadges(leaf.innerText || '') : stripBadges(txt.slice(0, 85));
    }
    if (!title || title.length < 3) continue;

    const linkEl = card.querySelector('a[href*="/p/"], a[href*="/dp/"]') || card.querySelector('a[href]') || (card.tagName === 'A' ? card : null);
    const href = linkEl ? (linkEl.href || '') : '';
    let pid = (card.getAttribute('data-id') || card.getAttribute('data-asin') || '').trim();
    if (!pid && href) {
      const pm = href.match(/[?&]pid=([A-Z0-9]+)/i) || href.match(/\/dp\/([A-Z0-9]{10})/i);
      if (pm) pid = pm[1];
    }
    const dedupKey = pid ? `pid:${pid.toLowerCase()}` : `t:${title.toLowerCase()}`;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);

    const imgSrc = imgEl ? (imgEl.currentSrc || imgEl.src || '').trim() : '';
    const rrFullM = txt.match(/\b([1-5](?:\.\d)?)\s*([\d,]+\s*Ratings?(?:\s*&\s*[\d,]+\s*Reviews?)?)/i);
    const ratingM = rrFullM || txt.match(/\b([1-5](?:\.\d)?)\s*(?:★|⭐|stars?|out\s+of\s+5|ratings?)/i) || txt.match(/\b([1-5]\.\d)\b/);
    const ratingStr = ratingM ? ratingM[1] : '';
    const reviewsStr = rrFullM && rrFullM[2] ? clean(rrFullM[2]) : '';
    const specLines = Array.from(card.querySelectorAll('li, .spec, .specs')).map(x => clean(x.innerText)).filter(Boolean).slice(0, 8);
    const deliveryM = txt.match(/(?:free\s+delivery[^\n|]{0,30}|delivery\s+by\s+[^|\n]{3,35}|arrives\s+[^|\n]{3,35}|tomorrow|in\s+\d+\s+days)/i);
    const sellerM = txt.match(/(?:seller|sold\s+by|supplier)[:\s]+([^|\n]{2,45})/i);
    const oos = /\b(out\s+of\s+stock|currently\s+unavailable|sold\s+out|not\s+available|coming\s+soon)\b/i.test(txt);
    const lowStockM = txt.match(/\b(only\s+\d+\s+left(?:\s+in\s+stock)?)\b/i);
    const availability = oos ? 'Out of Stock' : (lowStockM ? clean(lowStockM[1]) : 'In Stock');
    out.push({
      pid,
      title: title.slice(0, 140),
      price_text: priceM ? priceM[0] : '',
      price_num: priceNum,
      rating: ratingStr,
      rating_num: ratingStr ? parseFloat(ratingStr) : null,
      reviews_text: reviewsStr,
      image_url: imgSrc.slice(0, 360),
      specs: specLines,
      delivery: deliveryM ? clean(deliveryM[0]) : '',
      seller: sellerM ? clean(sellerM[1]) : '',
      availability,
      in_stock: !oos,
      href: href.slice(0, 450),
    });
    if (out.length >= 24) break;
  }
  return out;
})()"""

_EXTRACT_TRAINS_JS = r"""(() => {
  window.__ultronTrainSeq = window.__ultronTrainSeq || 1;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const walkText = el => {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const a = [];
    while (w.nextNode()) { const t = w.currentNode.nodeValue.trim(); if (t) a.push(t); }
    return a.join(' ');
  };
  const parseFare = s => {
    const m = (s || '').match(/(?:₹|Rs\.?|INR)\s*([\d,]+)/i);
    return m ? parseFloat(m[1].replace(/,/g, '')) : null;
  };
  const out = [];
  const seen = new Set();
  const nodes = Array.from(document.querySelectorAll(
    '.train-card, .train-row, [data-train-no], app-train-avl-enq, tr.train-item, article.train'
  )).filter(isVis);
  for (const el of nodes) {
    const txt = clean(walkText(el));
    if (txt.length < 15) continue;
    const numAttr = (el.getAttribute('data-train-no') || '').trim();
    const numM = numAttr.match(/^\d{4,5}$/) ? [numAttr, numAttr] : txt.match(/\b(\d{5})\b/);
    const times = txt.match(/\b([0-2]?\d:[0-5]\d)\b/g) || [];
    const durM = txt.match(/\b(\d{1,2}\s*h(?:r|rs?)?\s*(?:\d{1,2}\s*m(?:in)?)?)\b/i);
    const fareM = txt.match(/(?:₹|Rs\.?|INR)\s*[\d,]+/i);
    const availM = txt.match(/\b(AVAILABLE[-\s]*\d+|AVL\s*\d+|RAC[-\s]*\d+|WL[-\s]*\d+|GNWL\s*\d+|PQWL\s*\d+|REGRET|NOT AVAILABLE)\b/i);
    const classes = Array.from(new Set((txt.match(/\b(1A|2A|3A|3E|SL|CC|EC|2S)\b/g) || [])));
    const titleEl = el.querySelector('h2, h3, .train-name, .train-heading, strong');
    const name = clean(titleEl ? titleEl.innerText : txt.slice(0, 70));
    const key = (numM ? numM[1] : name).toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);

    // Inspect per-class tabs/cards inside this train row
    const classDetails = {};
    const classTabs = Array.from(el.querySelectorAll('[data-class], .class-tab, .class-box, button, [role="tab"]')).filter(isVis);
    for (const tab of classTabs) {
      const tTxt = clean(tab.innerText || tab.getAttribute('data-class') || '');
      const cm = (tab.getAttribute('data-class') || tTxt).match(/\b(1A|2A|3A|3E|SL|CC|EC|2S)\b/);
      if (!cm) continue;
      const cls = cm[1];
      const cAvl = tTxt.match(/\b(AVAILABLE[-\s]*\d+|AVL\s*\d+|RAC[-\s]*\d+|WL[-\s]*\d+|GNWL\s*\d+|REGRET|NOT AVAILABLE)\b/i);
      const cFare = tTxt.match(/(?:₹|Rs\.?|INR)\s*[\d,]+/i);
      classDetails[cls] = {
        availability: cAvl ? cAvl[0] : '',
        fare: cFare ? cFare[0] : '',
        fare_num: cFare ? parseFare(cFare[0]) : null,
        selected: Boolean(tab.getAttribute('aria-selected') === 'true' || /\b(active|selected)\b/i.test(tab.className || '')),
      };
    }

    // Check active class detail panel inside this train card
    const panel = el.querySelector('.class-detail, .availability-panel, [data-class-panel]');
    if (panel && isVis(panel)) {
      const pTxt = clean(panel.innerText || '');
      const pCls = (panel.getAttribute('data-active-class') || '').trim() || (pTxt.match(/\b(1A|2A|3A|3E|SL|CC|EC|2S)\b/) || [])[1] || '';
      const pAvl = pTxt.match(/\b(AVAILABLE[-\s]*\d+|AVL\s*\d+|RAC[-\s]*\d+|WL[-\s]*\d+|GNWL\s*\d+|REGRET|NOT AVAILABLE)\b/i);
      const pFare = pTxt.match(/(?:₹|Rs\.?|INR)\s*[\d,]+/i);
      if (pCls) {
        classDetails[pCls] = {
          ...(classDetails[pCls] || {}),
          availability: pAvl ? pAvl[0] : ((classDetails[pCls] || {}).availability || ''),
          fare: pFare ? pFare[0] : ((classDetails[pCls] || {}).fare || ''),
          fare_num: pFare ? parseFare(pFare[0]) : ((classDetails[pCls] || {}).fare_num ?? null),
          selected: true,
        };
      }
    }

    const tid = el.getAttribute('data-ultron-train-id') || ('u_trn_' + (window.__ultronTrainSeq++));
    el.setAttribute('data-ultron-train-id', tid);
    const missing = [];
    if (!fareM && !Object.values(classDetails).some(v => v.fare)) missing.push('fare');
    if (!availM && !Object.values(classDetails).some(v => v.availability)) missing.push('availability');
    if (!durM) missing.push('duration');

    out.push({
      train_number: numM ? numM[1] : '',
      train_name: name.slice(0, 90),
      departure: times[0] || '',
      arrival: times[1] || '',
      duration: durM ? durM[0] : '',
      classes: classes.slice(0, 8),
      class_details: classDetails,
      availability: availM ? availM[0] : '',
      fare: fareM ? fareM[0] : '',
      fare_num: fareM ? parseFare(fareM[0]) : null,
      missing_fields: missing,
      card_selector: `[data-ultron-train-id="${tid}"]`,
      snippet: txt.slice(0, 220),
    });
    if (out.length >= 16) break;
  }
  return out;
})()"""


def _build_click_train_class_js(card_selector: str, travel_class: str) -> str:
    return f"""(() => {{
  const card = document.querySelector({json.dumps(card_selector)});
  if (!card) return {{ ok: false, reason: 'card_not_found' }};
  const want = {json.dumps(travel_class.strip().upper())};
  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
  const isVis = el => {{
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  }};
  const cands = Array.from(card.querySelectorAll('[data-class], .class-tab, .class-box, button, [role="tab"]')).filter(isVis);
  const btn = cands.find(b => {{
    const dc = (b.getAttribute('data-class') || '').trim().toUpperCase();
    const tx = clean(b.innerText || '').toUpperCase();
    return dc === want || new RegExp('\\\\b' + want.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\\\$&') + '\\\\b').test(tx);
  }});
  if (!btn) return {{ ok: false, class_offered: false, reason: 'class_not_offered' }};
  btn.scrollIntoView({{ block: 'center', behavior: 'instant' }});
  btn.click();
  const panel = card.querySelector('.class-detail, .availability-panel, [data-class-panel]') || card;
  const pTxt = clean(panel.innerText || '');
  const avlM = pTxt.match(/\\b(AVAILABLE[-\\s]*\\d+|AVL\\s*\\d+|RAC[-\\s]*\\d+|WL[-\\s]*\\d+|GNWL\\s*\\d+|REGRET|NOT AVAILABLE)\\b/i);
  const fareM = pTxt.match(/(?:₹|Rs\\.?|INR)\\s*[\\d,]+/i);
  return {{
    ok: true,
    class_offered: true,
    travel_class: want,
    availability: avlM ? avlM[0] : '',
    fare: fareM ? fareM[0] : '',
    detail_text: pTxt.slice(0, 160),
  }};
}})()"""


_EXTRACT_FLIGHTS_JS = r"""(() => {
  window.__ultronFlightSeq = window.__ultronFlightSeq || 1;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const walkText = el => {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const a = [];
    while (w.nextNode()) { const t = w.currentNode.nodeValue.trim(); if (t) a.push(t); }
    return a.join(' ');
  };
  const parseFare = s => {
    const m = (s || '').match(/(?:₹|Rs\.?|INR|\$)\s*([\d,]+)/i);
    return m ? parseFloat(m[1].replace(/,/g, '')) : null;
  };
  const out = [];
  const seen = new Set();
  const nodes = Array.from(document.querySelectorAll(
    '.flight-card, .flight-row, [data-flight], li.pIav2d, div[role="listitem"], article.flight'
  )).filter(isVis);
  for (const el of nodes) {
    // Use innerText first so display:none collapsible details panels aren't falsely read before expanding!
    const txt = clean(el.innerText || walkText(el));
    if (txt.length < 20 || txt.length > 1400) continue;
    const fareM = txt.match(/(?:₹|Rs\.?|INR|\$)\s*[\d,]+/i);
    const rawTimes = txt.match(/\b([0-2]?\d:[0-5]\d(?:\s*[AP]M)?)\b/gi) || [];
    const times = [];
    for (const tm of rawTimes) {
      if (!times.length || times[times.length - 1].toUpperCase() !== tm.toUpperCase()) times.push(tm);
    }
    if (!fareM && times.length < 2) continue;
    const durM = txt.match(/\b(\d+\s*h(?:r|rs?)?\s*(?:\d+\s*m(?:in)?)?)\b/i);
    let durMins = null;
    if (durM) {
      const hm = durM[0].match(/(\d+)\s*h/i);
      const mm = durM[0].match(/(\d+)\s*m/i);
      durMins = (hm ? parseInt(hm[1], 10) * 60 : 0) + (mm ? parseInt(mm[1], 10) : 0);
    }
    const stopM = txt.match(/\b(non[-\s]?stop|direct|\d+\s*stops?)\b/i);
    const fnM = txt.match(/\b([A-Z0-9]{2}[-\s]?\d{3,4})\b/);
    const bagMatches = txt.match(/(?:(?:cabin|hand|check-?in|checked|baggage)[^|\n]{0,55}|(?:\d+\s*kg\s*(?:cabin|check-?in|baggage)[^|\n]{0,30}))/gi) || [];
    const baggage = Array.from(new Set(bagMatches.map(clean))).join('; ').slice(0, 140);
    const refM = txt.match(/\b(non[-\s]?refundable|partially\s+refundable|free\s+cancellation|refundable)\b/i);
    const airlineEl = el.querySelector('.airline, .sSHqwe, h3, h4, strong');
    const airline = clean(airlineEl ? airlineEl.innerText : txt.slice(0, 45));
    const key = `${airline}|${times[0] || ''}|${times[1] || ''}|${fareM ? fareM[0] : ''}`.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);

    const fid = el.getAttribute('data-ultron-flight-id') || ('u_flt_' + (window.__ultronFlightSeq++));
    el.setAttribute('data-ultron-flight-id', fid);
    const hasDetailsBtn = Boolean(Array.from(el.querySelectorAll('button, [role="button"], summary')).find(b =>
      isVis(b) && /\b(details|baggage|fare\s+rules|more\s+info|view\s+details)\b/i.test(clean(b.innerText || b.getAttribute('aria-label') || ''))
    ));

    const missing = [];
    if (!fareM) missing.push('fare');
    if (!durM) missing.push('duration');
    if (!stopM) missing.push('stops');
    if (!baggage) missing.push('baggage_conditions');
    if (!refM) missing.push('refund_policy');

    out.push({
      airline: airline.slice(0, 70),
      flight_number: fnM ? fnM[1] : '',
      departure: times[0] || '',
      arrival: times[1] || '',
      duration: durM ? durM[0] : '',
      duration_mins: durMins,
      stops: stopM ? stopM[0] : '',
      fare: fareM ? fareM[0] : '',
      fare_num: fareM ? parseFare(fareM[0]) : null,
      baggage_conditions: baggage,
      refund_policy: refM ? refM[0] : '',
      missing_fields: missing,
      has_details_toggle: hasDetailsBtn,
      card_selector: `[data-ultron-flight-id="${fid}"]`,
      snippet: txt.slice(0, 220),
    });
    if (out.length >= 16) break;
  }
  return out;
})()"""


def _build_expand_flight_details_js(card_selector: str) -> str:
    return f"""(() => {{
  const card = document.querySelector({json.dumps(card_selector)});
  if (!card) return {{ ok: false }};
  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
  const btn = Array.from(card.querySelectorAll('button, [role="button"], summary')).find(b =>
    b.offsetParent !== null && /\\b(details|baggage|fare\\s+rules|more\\s+info|view\\s+details)\\b/i.test(clean(b.innerText || b.getAttribute('aria-label') || ''))
  );
  if (!btn) return {{ ok: false }};
  btn.scrollIntoView({{ block: 'center', behavior: 'instant' }});
  btn.click();
  const txt = clean(card.innerText || '');
  const bagMatches = txt.match(/(?:(?:cabin|hand|check-?in|checked|baggage)[^|\\n]{{0,55}}|(?:\\d+\\s*kg\\s*(?:cabin|check-?in|baggage)[^|\\n]{{0,30}}))/gi) || [];
  const refM = txt.match(/\\b(non[-\\s]?refundable|partially\\s+refundable|free\\s+cancellation|refundable)\\b/i);
  return {{
    ok: true,
    baggage_conditions: Array.from(new Set(bagMatches.map(clean))).join('; ').slice(0, 140),
    refund_policy: refM ? refM[0] : '',
  }};
}})()"""

_EXTRACT_FOOD_JS = r"""(() => {
  window.__ultronFgSeq = window.__ultronFgSeq || 1;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const walkText = el => {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const a = [];
    while (w.nextNode()) { const t = w.currentNode.nodeValue.trim(); if (t) a.push(t); }
    return a.join(' ');
  };
  const parsePrice = s => {
    const m = (s || '').match(/(?:₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)/i);
    if (m) return parseFloat(m[1].replace(/,/g, ''));
    const rp = (s || '').match(/costs?\s*:?\s*(\d{2,5})\s*rupees?/i);
    return rp ? parseFloat(rp[1]) : null;
  };
  const out = [];
  const seen = new Set();
  const selectors = [
    '.restaurant-card', '.menu-item', '.dish-card', '.grocery-card', '.grocery-item',
    '[data-testid*="rest" i]', '[data-testid*="dish" i]', '[data-testid*="menu-item" i]',
    '[data-testid*="grocery" i]', '[data-testid*="product" i]',
    '.product-card', 'article', 'div.styles_container__2'
  ];
  const nodes = [];
  const seenNodes = new Set();
  for (const sel of selectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (!seenNodes.has(el) && isVis(el) && !el.closest('#cart, #cart-drawer, .cart-drawer, header, nav, footer')) {
        seenNodes.add(el);
        nodes.push(el);
      }
    }
    if (nodes.length >= 36) break;
  }
  for (const el of nodes) {
    const txt = clean(walkText(el));
    if (txt.length < 10 || txt.length > 1200) continue;
    let priceM = txt.match(/(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?(?:\s*for\s*two)?/i);
    let priceStr = priceM ? priceM[0] : '';
    if (!priceStr) {
      const rpM = txt.match(/costs?\s*:?\s*(\d{2,5})\s*rupees?/i);
      if (rpM) priceStr = '₹' + rpM[1];
    }
    const priceNum = parsePrice(priceStr || txt);
    const ratingM = txt.match(/\b([1-5](?:\.\d)?)\s*(?:★|⭐|stars?|rating)/i) || txt.match(/\b([1-5]\.\d)\b/);
    const ratingStr = ratingM ? ratingM[1] : '';
    const timeM = txt.match(/\b(\d{1,2}(?:-\d{1,2})?\s*mins?)\b/i);
    const timeNumM = timeM ? timeM[1].match(/\d+/) : null;
    const freeDeliv = /\bfree\s+delivery\b/i.test(txt);
    const delivFeeM = txt.match(/(?:delivery\s*(?:fee|charge|charges?)?[:\s]*((?:₹|Rs\.?|INR)\s*[\d,]+)|((?:₹|Rs\.?|INR)\s*[\d,]+)\s*delivery)/i);
    const delivChargeText = freeDeliv ? 'Free delivery' : (delivFeeM ? clean(delivFeeM[1] || delivFeeM[2] || delivFeeM[0]) : '');
    const delivChargeNum = freeDeliv ? 0 : (delivChargeText ? parsePrice(delivChargeText) : null);
    const offerM = txt.match(/(?:\d+%\s*OFF|FLAT\s*₹?\d+\s*OFF|FREE\s*DELIVERY|SAVE\s*₹?\d+)[^|\n]{0,30}/i);
    const unitM = txt.match(/\b(\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pieces?|pack|packs?|tablets?|eggs?))\b/i);
    if (!priceStr && !timeM && !ratingStr) continue;

    const titleEl = el.querySelector('.item-name, .dish-name, .product-title, .restaurant-name, h2, h3, h4, .name, strong');
    let name = clean(titleEl ? titleEl.innerText : txt.slice(0, 70));
    const srM = name.match(/^(?:Veg|Non-?veg)\s+Item\.\s*([^.]{2,65})\./i);
    if (srM) name = clean(srM[1]);
    if (!name) continue;

    const restEl = el.querySelector('[data-restaurant], .restaurant-name, .store-name, .outlet-name');
    let restaurant = clean(
      el.getAttribute('data-restaurant') ||
      (restEl && restEl !== titleEl ? restEl.innerText : '') ||
      (el.closest('[data-restaurant-name]')?.getAttribute('data-restaurant-name') || '')
    );
    const key = `${name.toLowerCase()}|${restaurant.toLowerCase()}|${unitM ? unitM[1].toLowerCase() : ''}`;
    if (seen.has(key)) continue;
    seen.add(key);

    const vegAttr = (el.getAttribute('data-diet') || el.getAttribute('data-veg') || '').toLowerCase();
    let vegStatus = 'unknown';
    if (vegAttr === 'non-veg' || vegAttr === 'false' || /\bnon[-\s]?veg\b/i.test(txt)) vegStatus = 'non-veg';
    else if (vegAttr === 'veg' || vegAttr === 'true' || /\b(pure\s+veg|veg\s+item|vegetarian|\bveg\b)\b/i.test(txt)) vegStatus = 'veg';

    const oos = /\b(out\s+of\s+stock|currently\s+unavailable|sold\s+out|unavailable)\b/i.test(txt);
    const addBtn = Array.from(el.querySelectorAll('button, [role="button"]')).find(b =>
      isVis(b) && (/^\s*(?:add|add\s+to\s+cart|\+)\s*$/i.test(clean(b.innerText || '')) || /\badd\b/i.test(b.getAttribute('aria-label') || ''))
    );

    const fgid = el.getAttribute('data-ultron-fg-id') || ('u_fg_' + (window.__ultronFgSeq++));
    el.setAttribute('data-ultron-fg-id', fgid);

    out.push({
      name: name.slice(0, 95),
      restaurant: restaurant.slice(0, 80),
      price: priceStr,
      price_num: priceNum,
      unit_size: unitM ? clean(unitM[1]) : '',
      rating: ratingStr,
      rating_num: ratingStr ? parseFloat(ratingStr) : null,
      delivery_time: timeM ? timeM[0] : '',
      delivery_mins: timeNumM ? parseInt(timeNumM[0], 10) : null,
      delivery_charge: delivChargeText,
      delivery_charge_num: delivChargeNum,
      offer: offerM ? clean(offerM[0]) : '',
      veg_status: vegStatus,
      in_stock: !oos,
      has_add_button: Boolean(addBtn),
      card_selector: `[data-ultron-fg-id="${fgid}"]`,
      snippet: txt.slice(0, 190),
    });
    if (out.length >= 16) break;
  }
  return out;
})()"""

_EXTRACT_TABLES_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim().slice(0, 120);
  const tables = [];
  for (const tbl of Array.from(document.querySelectorAll('table')).slice(0, 4)) {
    const rows = [];
    for (const tr of Array.from(tbl.querySelectorAll('tr')).slice(0, 15)) {
      const cells = Array.from(tr.querySelectorAll('th, td')).map(c => clean(c.innerText)).filter(Boolean);
      if (cells.length) rows.push(cells.slice(0, 8));
    }
    if (rows.length >= 2) tables.push(rows);
  }
  return tables;
})()"""

_EXTRACT_SEARCH_LINKS_JS = r"""(() => {
  const out = [];
  const seen = new Set();
  const unwrap = raw => {
    try {
      const u = new URL(raw, location.href);
      // Unwrap DuckDuckGo HTML redirect links (?uddg=https%3A%2F%2F...)
      if (u.hostname.includes('duckduckgo.com') && u.searchParams.get('uddg')) {
        return u.searchParams.get('uddg');
      }
      // Unwrap Google /url?q=... links
      if (u.hostname.includes('google.') && u.pathname === '/url' && u.searchParams.get('q')) {
        return u.searchParams.get('q');
      }
      // Unwrap Bing /ck/a?u=a1<base64url> organic redirect links
      if (u.hostname.includes('bing.com') && u.pathname.startsWith('/ck/')) {
        const b64 = u.searchParams.get('u') || '';
        if (b64.startsWith('a1') && b64.length > 6) {
          try {
            const norm = b64.slice(2).replace(/-/g, '+').replace(/_/g, '/');
            const pad = norm + '='.repeat((4 - (norm.length % 4)) % 4);
            const decoded = atob(pad);
            if (decoded.startsWith('http')) return decoded;
          } catch {}
        }
      }
      return u.href;
    } catch { return raw || ''; }
  };
  const candidates = [
    ...Array.from(document.querySelectorAll('li.b_algo h2 a')),
    ...Array.from(document.querySelectorAll('a.result__a')),
    ...Array.from(document.querySelectorAll('a h3')).map(h => h.closest('a')).filter(Boolean),
    ...Array.from(document.querySelectorAll('a[href]')),
  ];
  for (const a of candidates) {
    const href = unwrap(a.getAttribute('href') || a.href || '');
    const txt = (a.innerText || '').replace(/\s+/g, ' ').trim();
    if (!href.startsWith('http') || txt.length < 4) continue;
    // Strictly reject ALL search-engine self-links, language switchers, and redirect wrappers
    if (/(?:^https?:\/\/[^/]*(?:google\.|duckduckgo\.|bing\.com|microsoft\.com\/.*bing|yahoo\.com\/search))|youtube\.com\/redirect|accounts\.google|support\.google|webcache\.|[?&]setlang=/i.test(href)) continue;
    if (seen.has(href)) continue;
    seen.add(href);
    out.push({title: txt.slice(0, 120), url: href});
    if (out.length >= 6) break;
  }
  return out;
})()"""


def _extract_js_list(client: AgentBrowserClient, js: str, *, task: BrowserTaskState, engine: AutonomousBrowserEngine) -> list[Any]:
    r = client.eval_js(js, session=task.session_name, cancel_event=engine._cancel_event)
    task.cli_commands += 1
    if not r.ok or not isinstance(r.data, dict):
        return []
    val = r.data.get("result")
    if val is None:
        val = r.data.get("value")
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            p = json.loads(val)
            if isinstance(p, list):
                return p
        except Exception:
            pass
    return []


def _clean_search_query(raw: str) -> str:
    """Distill verbose instruction sentences into crisp search keywords so search engines return real websites."""
    s = re.sub(r"\s+", " ", (raw or "").strip())
    s = re.sub(
        r"(?i)\b(please|research|search\s+for|find\s+out|using\s+multiple\s+websites?|in\s+chrome|chrome-la|open\s+chrome|compare\s+them|summarize|present\s+a\s+detailed\s+report|in\s+tamil|and\s+tell\s+me)\b",
        " ",
        s,
    )
    s = re.sub(r"[,.;:!?]+", " ", s)
    toks = [t for t in s.split() if t]
    return " ".join(toks[:10]) if toks else (raw or "").strip()


def discover_urls_for_query(query: str, max_results: int = 5) -> list[dict[str, str]]:
    """Reuse ULTRON's built-in search discovery (`_fetch_ddg_text` + `execute_google_search` fallback)
    to get clean direct target URLs without hitting Google /sorry or DuckDuckGo HTML CAPTCHA walls."""
    q = _clean_search_query(query)
    if not q:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        from core.web_intelligence import _fetch_ddg_text
        for it in (_fetch_ddg_text(q, max_results=max_results) or []):
            u = str(getattr(it, "url", "") or "").strip()
            t = str(getattr(it, "title", "") or "").strip()
            if u.startswith("http") and not re.search(r"bing\.com/search|google\.[^/]+/search", u, re.I) and u not in seen:
                seen.add(u)
                out.append({"title": t, "url": u})
    except Exception:
        pass
    if not out:
        try:
            from core.google_search_engine import execute_google_search
            res = execute_google_search(q, tab="all", page=1) or {}
            for s in (res.get("sources") or res.get("items") or []):
                if not isinstance(s, dict):
                    continue
                u = str(s.get("url") or "").strip()
                t = str(s.get("title") or "").strip()
                if u.startswith("http") and not re.search(r"bing\.com/search|google\.[^/]+/search", u, re.I) and u not in seen:
                    seen.add(u)
                    out.append({"title": t, "url": u})
                    if len(out) >= max_results:
                        break
        except Exception:
            pass
    return out


def parse_budget_inr(text: str) -> Optional[float]:
    """Parse Indian or numeric budget strings like '₹30,000', '30k', 'under 25000', 'under 80'."""
    s = (text or "").strip().lower().replace(",", "")
    if not s:
        return None
    m_k = re.search(r"(?:₹|rs\.?|inr|under|below|budget|within)?\s*(\d+(?:\.\d+)?)\s*k\b", s)
    if m_k:
        return float(m_k.group(1)) * 1000.0
    m_n = re.search(r"(?:₹|rs\.?|inr|under|below|budget|within)\s*(?:₹|rs\.?|inr)?\s*(\d{2,8})\b", s)
    if m_n:
        return float(m_n.group(1))
    m_plain = re.fullmatch(r"\d{2,8}", s)
    if m_plain:
        return float(m_plain.group(0))
    return None


_EXTRACT_PRODUCT_DETAIL_JS = r"""(() => {
  window.__ultronAtcSeq = window.__ultronAtcSeq || 1;
  window.__ultronVarSeq = window.__ultronVarSeq || 1;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const fullBody = document.body.innerText || '';
  // STRICT IDENTITY ISOLATION: cut off "Similar Products" / "Customers also viewed" so unrelated items NEVER leak in!
  const cutRe = /\n\s*(?:Similar\s+Products|Customers\s+also\s+viewed|Frequently\s+bought\s+together|You\s+might\s+be\s+interested\s+in|Sponsored\s+products\s+related)\b/i;
  const cutM = fullBody.match(cutRe);
  const body = cutM ? fullBody.slice(0, cutM.index) : fullBody;

  const h1Text = clean(document.querySelector('h1')?.innerText || '');
  const titleText = h1Text || clean(document.title || '');
  const h1Pos = h1Text ? body.indexOf(h1Text) : -1;
  const afterH1 = h1Pos >= 0 ? body.slice(h1Pos) : body;
  const pidM = location.href.match(/[?&]pid=([A-Z0-9]+)/i) || location.href.match(/\/dp\/([A-Z0-9]{10})/i);
  const pagePid = pidM ? pidM[1] : '';

  // Primary product hero image ONLY from top product gallery (above Similar Products)
  let heroImg = '';
  const heroImgs = Array.from(document.querySelectorAll('img')).filter(img => {
    if (!isVis(img)) return false;
    const r = img.getBoundingClientRect();
    const src = img.currentSrc || img.src || '';
    if (!src || src.startsWith('data:') || r.width < 120 || r.height < 120) return false;
    if (img.closest('header, nav, footer')) return false;
    return true;
  });
  if (heroImgs.length) {
    heroImgs.sort((a, b) => (a.getBoundingClientRect().top + window.scrollY) - (b.getBoundingClientRect().top + window.scrollY));
    const preferred = heroImgs.find(i => /rukminim|flixcart|media-amazon|meesho|product|mobile/i.test(i.currentSrc || i.src || '')) || heroImgs[0];
    heroImg = (preferred.currentSrc || preferred.src || '').slice(0, 360);
  }

  const specs = [];
  const seen = new Set();
  const addSpec = line => {
    const c = clean(line).slice(0, 150);
    if (!c || c.length < 4) return;
    if (/^(?:My Profile|Flipkart Plus|Orders|Wishlist|Become a Seller|Rewards|Gift Cards|Notification|24x7 Customer|Advertise|Download App|All details|Showcase|Specifications|Warranty|Manufacturer info|Show More|Product highlights)$/i.test(c)) return;
    if (!seen.has(c.toLowerCase())) { seen.add(c.toLowerCase()); specs.push(c); }
  };

  // 1. Flipkart 2026 Product highlights block (<div> layout between 'Product highlights' and 'All details' / 'Protection plans')
  const hiM = body.match(/Product\s+highlights\s*\n([\s\S]{10,1200}?)(?:\n\s*(?:All\s+details|Showcase|Specifications|Protection\s+plans|Digital\s+plans|Ratings\s*&\s*Reviews|Questions\s+and\s+Answers)\b|$)/i);
  if (hiM && hiM[1]) {
    for (const ln of hiM[1].split('\n')) {
      const t = clean(ln);
      if (t.length >= 4 && t.length <= 150) addSpec(t);
      if (specs.length >= 14) break;
    }
  }
  // 2. HTML specification tables (Amazon / Flipkart legacy / generic e-commerce)
  for (const tr of Array.from(document.querySelectorAll('table tr')).slice(0, 50)) {
    const cells = Array.from(tr.querySelectorAll('th, td')).map(c => clean(c.innerText)).filter(Boolean);
    if (cells.length >= 2) {
      addSpec(`${cells[0]}: ${cells.slice(1).join(' ')}`);
    }
    if (specs.length >= 16) break;
  }
  // 3. Bullet spec lists (excluding nav/header menus!)
  if (specs.length < 6) {
    for (const li of Array.from(document.querySelectorAll('li, .spec-item, [data-spec]')).slice(0, 90)) {
      if (li.closest('header, nav, footer')) continue;
      const t = clean(li.innerText);
      if (t.length >= 6 && t.length <= 145 && /\b(gb|ram|rom|mah|mp|inch|cm|snapdragon|dimensity|helio|exynos|bionic|tensor|processor|camera|battery|display|warranty|5g|amoled|hz|cotton|fabric|material|weight|bluetooth|waterproof|watt|size|color|colour)\b/i.test(t)) {
        addSpec(t);
      }
      if (specs.length >= 16) break;
    }
  }

  // Extract ACTUAL displayed selling price anchored AFTER h1 (avoids picking wrong variant tile or EMI/bank-offer price!)
  let priceText = '';
  let priceNum = null;
  const priceZone = afterH1.slice(0, 900);
  const fkPriceM = priceZone.match(/\d{1,2}%\s*(?:off)?\s*(?:₹\s*)?[\d,]+\s*(₹\s*[\d,]+)/i);
  if (fkPriceM) {
    priceText = clean(fkPriceM[1]);
    priceNum = parseFloat(fkPriceM[1].replace(/[^\d.]/g, ''));
  }
  if (priceNum === null) {
    const reP = /(?:₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)/gi;
    let m;
    while ((m = reP.exec(priceZone)) !== null) {
      const beforeCtx = priceZone.slice(Math.max(0, m.index - 28), m.index).toLowerCase();
      const afterCtx = priceZone.slice(m.index + m[0].length, m.index + m[0].length + 28).toLowerCase();
      if (/(?:\+|buy\s+at|from|up\s*to|upto|save|exchange|emi|@|fee)\s*$/.test(beforeCtx)) continue;
      if (/^\s*(?:off|\/m|\/day|\/quarter|x\s*\d|protect\s+promise|with\s+bank|cashback)/.test(afterCtx)) continue;
      const v = parseFloat(m[1].replace(/,/g, ''));
      if (!isNaN(v) && v > 0) {
        priceText = clean(m[0]);
        priceNum = v;
        break;
      }
    }
  }
  if (priceNum === null) {
    const fbP = body.match(/(?:₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)/i);
    if (fbP) {
      priceText = clean(fbP[0]);
      priceNum = parseFloat(fbP[1].replace(/,/g, ''));
    }
  }

  // Seller (cleanly strip 'See other sellers', ratings, and tenure suffix)
  let seller = '';
  const sellerM = afterH1.match(/(?:Seller|Sold\s+by|Supplier)[:\s]+([^\n]{2,90})/i) || body.match(/(?:Seller|Sold\s+by|Supplier)[:\s]+([^\n]{2,90})/i);
  if (sellerM) {
    seller = clean(sellerM[1])
      .replace(/\s*(?:See\s+other\s+sellers|View\s+more|\d\.\d\s*[•★]|•\s*\d+).*$/i, '')
      .trim();
  }

  // Delivery (handles multi-line 'Delivery by\nTomorrow, 11 PM' cleanly)
  let delivery = '';
  const delivM = afterH1.match(/(?:Delivery\s+by[\s\n]+[^\n]{2,45}|Free\s+delivery[^\n]{0,55}|Arrives\s+[^\n]{3,55}|Estimated\s+delivery[^\n]{3,55})/i)
    || body.match(/(?:Delivery\s+by[\s\n]+[^\n]{2,45}|Free\s+delivery[^\n]{0,55}|Arrives\s+[^\n]{3,55})/i);
  if (delivM) delivery = clean(delivM[0]);

  // Rating & reviews count from afterH1
  let ratingStr = '';
  let reviewsStr = '';
  const rrM = afterH1.match(/\b([1-5](?:\.\d)?)\s*(?:★|⭐|\|)?\s*([\d,]+\s*Ratings?(?:\s*&\s*[\d,]+\s*Reviews?)?)/i);
  if (rrM) {
    ratingStr = rrM[1];
    reviewsStr = clean(rrM[2]);
  } else {
    const rPipeM = afterH1.match(/\b([1-5](?:\.\d)?)\s*\|\s*([\d,]+)\b/);
    if (rPipeM) {
      ratingStr = rPipeM[1];
      reviewsStr = `${rPipeM[2]} Ratings`;
    } else {
      const rSimple = afterH1.match(/\b([1-5](?:\.\d)?)\s*(?:★|⭐|out\s+of\s+5|stars?)/i);
      if (rSimple) ratingStr = rSimple[1];
    }
  }

  // Availability strictly scoped to main product section (NOT Similar Products!)
  const oosZone = afterH1.slice(0, 1400);
  const oos = /\b(out\s+of\s+stock|currently\s+unavailable|sold\s+out|notify\s+me\s+when\s+available|coming\s+soon)\b/i.test(oosZone);
  const lowStockM = oosZone.match(/\b(only\s+\d+\s+left(?:\s+in\s+stock)?|hurry,\s+only\s+\d+\s+left|in\s+stock)\b/i);
  const availability = oos ? 'Out of Stock' : (lowStockM ? clean(lowStockM[1]) : 'In Stock');

  // Inspect available variants (buttons/swatches/radios/select options)
  const variants = [];
  const varSeen = new Set();
  const varSelectors = [
    '[data-variant]', '[data-size]', '[data-color]', '[data-option]',
    '.variant-option', '.variant-btn', '.swatch', '.size-option', '.color-option',
    '[class*="variant" i] button', '[class*="size" i] button', '[class*="color" i] button',
    '[role="radiogroup"] [role="radio"]'
  ];
  for (const sel of varSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (!isVis(el)) continue;
      const lbl = clean(el.getAttribute('data-variant') || el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || '');
      if (!lbl || lbl.length > 48 || varSeen.has(lbl.toLowerCase())) continue;
      varSeen.add(lbl.toLowerCase());
      const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || /\b(disabled|out-of-stock|oos)\b/i.test(el.className || ''));
      const selected = Boolean(
        el.getAttribute('aria-checked') === 'true' ||
        el.getAttribute('aria-pressed') === 'true' ||
        el.getAttribute('aria-selected') === 'true' ||
        el.checked ||
        /\b(selected|active|is-selected)\b/i.test(el.className || '')
      );
      const vid = el.getAttribute('data-ultron-vid') || ('u_var_' + (window.__ultronVarSeq++));
      el.setAttribute('data-ultron-vid', vid);
      variants.push({ label: lbl, selected, available: !disabled, selector: `[data-ultron-vid="${vid}"]` });
      if (variants.length >= 20) break;
    }
    if (variants.length >= 20) break;
  }

  // Inspect quantity control
  let qtyInfo = { type: 'none', current: 1 };
  const qSel = document.querySelector('select[name*="qty" i], select[id*="qty" i], select[name*="quantity" i], select[id*="quantity" i], select[aria-label*="quantity" i]');
  const qInp = document.querySelector('input[type="number"][name*="qty" i], input[type="number"][id*="qty" i], input[type="number"][name*="quantity" i], input[type="number"][id*="quantity" i]');
  const qInc = Array.from(document.querySelectorAll('button, [role="button"]')).find(b =>
    isVis(b) && (/qty|quantity|inc|plus/i.test((b.getAttribute('aria-label') || b.getAttribute('data-action') || b.id || b.className || '')) && /^(\+|increase|add)$/i.test(clean(b.innerText || b.getAttribute('aria-label') || '+')))
  );
  if (qSel && isVis(qSel)) {
    qtyInfo = { type: 'select', current: parseInt(qSel.value || '1', 10) || 1 };
  } else if (qInp && isVis(qInp)) {
    qtyInfo = { type: 'input', current: parseInt(qInp.value || '1', 10) || 1 };
  } else if (qInc) {
    const valNode = document.querySelector('[data-qty-value], .qty-value, #qty-value, [data-testid*="qty" i]');
    qtyInfo = { type: 'stepper', current: parseInt((valNode && valNode.innerText) || '1', 10) || 1 };
  }

  // Detect BOTH normal text Add-to-Cart buttons AND icon-based Add-to-Cart controls!
  // Strictly exclude header/nav cart links, Buy Now, Checkout, Pay Now, Place Order, Wishlist.
  const isDangerOrNav = (el, txt) => {
    if (el.closest('header, nav, [role="banner"], footer')) return true;
    const combined = `${txt} ${el.getAttribute('aria-label') || ''} ${el.getAttribute('title') || ''} ${el.id || ''}`.toLowerCase();
    return /\b(buy\s+now|place\s+order|proceed\s+to\s+(?:buy|pay|checkout)|checkout|pay\s+now|wishlist|compare|share|view\s+cart|go\s+to\s+cart)\b/i.test(combined);
  };
  let atcSelector = '';
  let atcLabel = '';
  let atcKind = '';
  const clickables = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"], a')).filter(isVis);
  // Pass 1: Normal text/aria Add-to-Cart buttons
  for (const el of clickables) {
    const txt = clean(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '');
    if (isDangerOrNav(el, txt)) continue;
    if (/\badd\s+to\s+(?:cart|bag|basket)\b/i.test(txt)) {
      const aid = el.getAttribute('data-ultron-atc-id') || ('u_atc_' + (window.__ultronAtcSeq++));
      el.setAttribute('data-ultron-atc-id', aid);
      atcSelector = `[data-ultron-atc-id="${aid}"]`;
      atcLabel = txt.slice(0, 60) || 'Add to Cart';
      atcKind = 'text_button';
      break;
    }
  }
  // Pass 2: Icon-based Add-to-Cart button (SVG/icon-only button with cart/bag cues or adjacent to Buy Now)
  if (!atcSelector) {
    for (const el of clickables) {
      const txt = clean(el.innerText || '');
      if (isDangerOrNav(el, txt)) continue;
      const meta = `${el.getAttribute('aria-label') || ''} ${el.getAttribute('title') || ''} ${el.getAttribute('data-testid') || ''} ${el.getAttribute('data-action') || ''} ${el.id || ''} ${typeof el.className === 'string' ? el.className : ''}`.toLowerCase();
      const hasSvgOrIcon = Boolean(el.querySelector('svg, i, img, [class*="icon" i]')) || /🛒|🛍/.test(txt);
      const iconCue = /(add[-_\s]*to[-_\s]*(?:cart|bag|basket)|add[-_\s]*cart|cart[-_\s]*add|atc|cart[-_\s]*btn|bag[-_\s]*btn|icon[-_\s]*cart|shopping[-_\s]*cart)/i.test(meta) || /🛒|🛍/.test(txt);
      const parentTxt = clean((el.parentElement && el.parentElement.innerText) || '').toLowerCase();
      const nearBuyNow = hasSvgOrIcon && /\bbuy\s+now\b/i.test(parentTxt) && txt.length <= 16;
      if ((hasSvgOrIcon && iconCue) || nearBuyNow) {
        const aid = el.getAttribute('data-ultron-atc-id') || ('u_atc_' + (window.__ultronAtcSeq++));
        el.setAttribute('data-ultron-atc-id', aid);
        atcSelector = `[data-ultron-atc-id="${aid}"]`;
        atcLabel = clean(el.getAttribute('aria-label') || el.getAttribute('title') || txt || 'Icon Add to Cart').slice(0, 60);
        atcKind = 'icon_button';
        break;
      }
    }
  }
  // Pass 3: React Native Web / Flipkart 2026 icon-only Add-to-Cart <div> (no role/aria/text)
  // Positioned directly to the LEFT of "Buy with EMI" or "Buy now" on the exact same horizontal action row!
  let atcRect = null;
  if (!atcSelector) {
    const anchors = Array.from(document.querySelectorAll('div, button, a, [role="button"]')).filter(el => {
      if (!isVis(el) || el.closest('header, nav, [role="banner"], footer')) return false;
      const r = el.getBoundingClientRect();
      if (r.top < 120 || r.height < 28 || r.height > 78 || r.width < 80 || r.width > 360) return false;
      const t = clean(el.innerText || '');
      return /^buy\s+with\s+emi\b/i.test(t) || /^buy\s+now\b/i.test(t);
    });
    // Prefer leftmost Buy action on the bar (e.g. "Buy with EMI", else "Buy now")
    anchors.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
    const anchor = anchors[0] || null;
    if (anchor) {
      const ar = anchor.getBoundingClientRect();
      const ay = ar.top + ar.height / 2;
      const cands = Array.from(document.querySelectorAll('div, button, [role="button"], a')).filter(el => {
        if (!isVis(el) || el === anchor || el.contains(anchor) || anchor.contains(el)) return false;
        if (el.closest('header, nav, [role="banner"], footer')) return false;
        const r = el.getBoundingClientRect();
        const cy = r.top + r.height / 2;
        if (r.width < 32 || r.width > 76 || r.height < 32 || r.height > 70) return false;
        if (Math.abs(cy - ay) > 22) return false;
        if (r.right > ar.left + 16 || r.left < ar.left - 140) return false;
        if (!el.querySelector('svg, img')) return false;
        const t = clean(el.innerText || '');
        if (t.length > 4 || /\b(buy|emi|pay|order|checkout|wish|share)\b/i.test(t)) return false;
        return true;
      });
      // Prefer outermost compact square button container (~44x44) closest to anchor.left
      cands.sort((a, b) => {
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        return (rb.width * rb.height) - (ra.width * ra.height);
      });
      const hit = cands[0] || null;
      if (hit) {
        const aid = hit.getAttribute('data-ultron-atc-id') || ('u_atc_' + (window.__ultronAtcSeq++));
        hit.setAttribute('data-ultron-atc-id', aid);
        atcSelector = `[data-ultron-atc-id="${aid}"]`;
        atcLabel = 'Icon Add to Cart (action bar)';
        atcKind = 'icon_button';
        const hr = hit.getBoundingClientRect();
        atcRect = { x: Math.round(hr.x), y: Math.round(hr.y), w: Math.round(hr.width), h: Math.round(hr.height) };
      }
    }
  }
  if (atcSelector && !atcRect) {
    const ae = document.querySelector(atcSelector);
    if (ae) {
      const hr = ae.getBoundingClientRect();
      atcRect = { x: Math.round(hr.x), y: Math.round(hr.y), w: Math.round(hr.width), h: Math.round(hr.height) };
    }
  }

  const colM = body.match(/Selected\s+Color:\s*([^\n]{2,40})/i);
  const varLabelM = body.match(/Variant:\s*([^\n]{2,40})/i);

  return {
    url: location.href,
    pid: pagePid,
    title: titleText,
    selected_color: colM ? clean(colM[1]) : '',
    selected_variant: varLabelM ? clean(varLabelM[1]) : '',
    price_text: priceText,
    price_num: priceNum,
    rating: ratingStr,
    reviews_text: reviewsStr,
    product_image_url: heroImg,
    specs: specs.slice(0, 16),
    seller,
    delivery,
    availability,
    in_stock: !oos,
    variants,
    quantity_control: qtyInfo,
    atc_detected: Boolean(atcSelector),
    atc_kind: atcKind,
    atc_label: atcLabel,
    atc_selector: atcSelector,
    atc_rect: atcRect,
  };
})()"""


def _build_select_variant_js(variant_tokens: list[str]) -> str:
    tokens_json = json.dumps([t.strip() for t in variant_tokens if t and t.strip()])
    return f"""(() => {{
  const tokens = {tokens_json};
  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
  const isVis = el => {{
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  }};
  const results = [];
  for (const want of tokens) {{
    const wLow = want.toLowerCase();
    // 1. Check native <select> variant dropdowns (size/color/storage)
    let done = false;
    for (const sel of Array.from(document.querySelectorAll('select')).filter(isVis)) {{
      const sm = `${{sel.name || ''}} ${{sel.id || ''}} ${{sel.getAttribute('aria-label') || ''}}`.toLowerCase();
      if (/qty|quantity|sort/i.test(sm)) continue;
      const opt = Array.from(sel.options).find(o => clean(o.text).toLowerCase() === wLow || clean(o.text).toLowerCase().includes(wLow));
      if (opt && !opt.disabled) {{
        sel.value = opt.value;
        sel.dispatchEvent(new Event('input', {{ bubbles: true }}));
        sel.dispatchEvent(new Event('change', {{ bubbles: true }}));
        const verified = sel.value === opt.value;
        results.push({{ token: want, matched: clean(opt.text), verified, available: true, method: 'select' }});
        done = true;
        break;
      }}
    }}
    if (done) continue;

    // 2. Check clickable pills/swatches/radios/buttons
    const cands = Array.from(document.querySelectorAll(
      '[data-variant], [data-size], [data-color], [data-option], .variant-option, .variant-btn, .swatch, .size-option, .color-option, [role="radio"], [role="option"], button, label'
    )).filter(el => isVis(el) && !el.closest('header, nav, footer'));
    let best = null;
    for (const el of cands) {{
      const lbl = clean(el.getAttribute('data-variant') || el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || '');
      if (!lbl || lbl.length > 52) continue;
      const lLow = lbl.toLowerCase();
      if (/\b(add to cart|buy now|checkout|pay|submit|search|cart)\b/i.test(lLow)) continue;
      if (lLow === wLow) {{ best = {{ el, lbl, exact: true }}; break; }}
      if (!best && (lLow.includes(wLow) || wLow.includes(lLow)) && Math.min(lLow.length, wLow.length) >= 2) {{
        best = {{ el, lbl, exact: false }};
      }}
    }}
    if (!best) {{
      results.push({{ token: want, matched: '', verified: false, available: false, reason: 'not_found' }});
      continue;
    }}
    const el = best.el;
    const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || /\b(disabled|out-of-stock|oos)\b/i.test(el.className || ''));
    if (disabled) {{
      results.push({{ token: want, matched: best.lbl, verified: false, available: false, reason: 'out_of_stock' }});
      continue;
    }}
    el.scrollIntoView({{ block: 'center', behavior: 'instant' }});
    el.click();
    const selState = Boolean(
      el.getAttribute('aria-checked') === 'true' ||
      el.getAttribute('aria-pressed') === 'true' ||
      el.getAttribute('aria-selected') === 'true' ||
      el.checked ||
      /\b(selected|active|is-selected)\b/i.test(el.className || '') ||
      (document.querySelector('[data-selected-variant], .selected-variant, #selected-variant')?.innerText || '').toLowerCase().includes(wLow)
    );
    results.push({{ token: want, matched: best.lbl, verified: selState, available: true, method: 'click' }});
  }}
  return {{
    all_verified: results.length > 0 && results.every(r => r.verified),
    any_unavailable: results.some(r => r.available === false),
    results,
  }};
}})()"""


def _build_set_quantity_js(target_qty: int) -> str:
    qty = max(1, min(20, int(target_qty)))
    return f"""(() => {{
  const target = {qty};
  const isVis = el => {{
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  }};
  // 1. Native <select> quantity control
  const sel = document.querySelector('select[name*="qty" i], select[id*="qty" i], select[name*="quantity" i], select[id*="quantity" i], select[aria-label*="quantity" i]');
  if (sel && isVis(sel)) {{
    const before = parseInt(sel.value || '1', 10) || 1;
    const opt = Array.from(sel.options).find(o => parseInt(o.value, 10) === target || parseInt((o.text || '').trim(), 10) === target);
    if (opt && !opt.disabled) {{
      sel.value = opt.value;
      sel.dispatchEvent(new Event('input', {{ bubbles: true }}));
      sel.dispatchEvent(new Event('change', {{ bubbles: true }}));
      const after = parseInt(sel.value || '1', 10) || 1;
      return {{ supported: true, method: 'select', before, after, target, verified: after === target }};
    }}
  }}
  // 2. Numeric <input> quantity control
  const inp = document.querySelector('input[type="number"][name*="qty" i], input[type="number"][id*="qty" i], input[type="number"][name*="quantity" i], input[type="number"][id*="quantity" i]');
  if (inp && isVis(inp)) {{
    const before = parseInt(inp.value || '1', 10) || 1;
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    if (setter) setter.call(inp, String(target)); else inp.value = String(target);
    inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
    inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
    const after = parseInt(inp.value || '1', 10) || 1;
    return {{ supported: true, method: 'input', before, after, target, verified: after === target }};
  }}
  // 3. Stepper +/- buttons
  const valNode = document.querySelector('[data-qty-value], .qty-value, #qty-value, [data-testid*="qty-value" i]');
  const incBtn = Array.from(document.querySelectorAll('button, [role="button"]')).find(b =>
    isVis(b) && (/qty|quantity|inc|plus/i.test((b.getAttribute('aria-label') || b.getAttribute('data-action') || b.id || b.className || '')) && /^(\\+|increase|inc)$/i.test((b.innerText || b.getAttribute('aria-label') || '').trim()))
  );
  const decBtn = Array.from(document.querySelectorAll('button, [role="button"]')).find(b =>
    isVis(b) && (/qty|quantity|dec|minus/i.test((b.getAttribute('aria-label') || b.getAttribute('data-action') || b.id || b.className || '')) && /^(-|−|decrease|dec)$/i.test((b.innerText || b.getAttribute('aria-label') || '').trim()))
  );
  if (valNode && (incBtn || decBtn)) {{
    const readCur = () => parseInt((valNode.innerText || valNode.value || '1').replace(/[^\\d]/g, ''), 10) || 1;
    const before = readCur();
    let cur = before;
    for (let step = 0; step < 20 && cur !== target; step++) {{
      const prev = cur;
      if (cur < target && incBtn) incBtn.click();
      else if (cur > target && decBtn) decBtn.click();
      else break;
      cur = readCur();
      if (cur === prev) break;
    }}
    return {{ supported: true, method: 'stepper', before, after: cur, target, verified: cur === target }};
  }}
  return {{ supported: false, method: 'none', before: 1, after: 1, target, verified: target === 1 }};
}})()"""


_VERIFY_CART_JS = r"""(() => {
  window.__ultronCartSeq = window.__ultronCartSeq || 1;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const parsePrice = s => {
    const m = (s || '').match(/(?:₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)/i);
    return m ? parseFloat(m[1].replace(/,/g, '')) : null;
  };

  // 1. Extract live cart line items from cart page / cart drawer / cart sidebar
  const items = [];
  const seen = new Set();
  const rowSelectors = [
    '[data-cart-item]', '.cart-item', '.cart-row', 'tr.cart-item',
    '[data-testid*="cart-item" i]', '.sc-list-item', '#cart-items > *',
    '[class*="CartItem" i]', '[class*="cart-line" i]'
  ];
  const rows = [];
  const seenNodes = new Set();
  for (const sel of rowSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (!seenNodes.has(el) && isVis(el)) { seenNodes.add(el); rows.push(el); }
    }
  }
  for (const row of rows) {
    const txt = clean(row.innerText || '');
    if (txt.length < 3) continue;
    const titleEl = row.querySelector('[data-item-title], .item-title, .cart-item-title, .product-title, h3, h4, strong, a');
    const title = clean(titleEl ? titleEl.innerText : txt.split('\n')[0]).slice(0, 140);
    if (!title) continue;
    // Read quantity from explicit attr / select / input / stepper / "Qty: N"
    let qty = null;
    const qAttr = row.getAttribute('data-qty') || row.getAttribute('data-quantity');
    if (qAttr && /^\d+$/.test(qAttr.trim())) qty = parseInt(qAttr.trim(), 10);
    if (qty === null) {
      const qSel = row.querySelector('select[name*="qty" i], select[name*="quantity" i], select');
      const qInp = row.querySelector('input[type="number"], input[name*="qty" i]');
      const qSpan = row.querySelector('[data-qty-value], .qty-value, .item-qty, [data-testid*="qty" i]');
      if (qSel && /^\d+$/.test((qSel.value || '').trim())) qty = parseInt(qSel.value, 10);
      else if (qInp && /^\d+$/.test((qInp.value || '').trim())) qty = parseInt(qInp.value, 10);
      else if (qSpan) {
        const m = clean(qSpan.innerText).match(/\b(\d{1,3})\b/);
        if (m) qty = parseInt(m[1], 10);
      }
    }
    if (qty === null) {
      const qm = txt.match(/(?:qty|quantity)\s*[:×x]?\s*(\d{1,3})\b/i) || txt.match(/\b[×x]\s*(\d{1,3})\b/);
      qty = qm ? parseInt(qm[1], 10) : 1;
    }
    const varEl = row.querySelector('[data-item-variant], .item-variant, .variant');
    const variant = clean(varEl ? varEl.innerText : '');
    const linkEl = row.querySelector('a[href*="/p/"], a[href*="/dp/"]') || row.querySelector('a[href]');
    const href = linkEl ? (linkEl.href || '') : '';
    const pidM = href.match(/[?&]pid=([A-Z0-9]+)/i) || href.match(/\/dp\/([A-Z0-9]{10})/i);
    const pid = row.getAttribute('data-pid') || (pidM ? pidM[1] : '');
    const priceM = txt.match(/(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?/i);
    const key = `${pid ? pid.toLowerCase() : title.toLowerCase()}|${variant.toLowerCase()}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const rid = row.getAttribute('data-ultron-cart-row') || ('u_crow_' + (window.__ultronCartSeq++));
    row.setAttribute('data-ultron-cart-row', rid);
    items.push({
      pid,
      href: href.slice(0, 320),
      title,
      variant,
      quantity: qty,
      price_text: priceM ? priceM[0] : '',
      price_num: parsePrice(txt),
      row_selector: `[data-ultron-cart-row="${rid}"]`,
    });
  }

  // 1b. Semantic fallback for Flipkart /viewcart and obfuscated React cart pages (only when standard selectors found 0 rows!)
  const pageTxt = clean(document.body ? document.body.innerText : '');
  const onCartPage = /\/(?:viewcart|cart|bag)\b/i.test(location.href) || /\b(place\s+order|price\s+details|my\s+cart)\b/i.test(pageTxt);
  if (items.length === 0 && onCartPage) {
    const prodLinks = Array.from(document.querySelectorAll('a[href*="/p/"], a[href*="/dp/"]')).filter(el => {
      if (!isVis(el) || el.closest('header, nav, footer')) return false;
      return clean(el.innerText || '').length >= 6;
    });
    const usedContainers = new Set();
    for (const a of prodLinks) {
      // Walk up to find the cart item card containing price + Remove/Save for later or qty input
      let box = a.parentElement;
      for (let d = 0; d < 7 && box; d++) {
        const bt = clean(box.innerText || '');
        if (bt.length >= 25 && bt.length <= 1600 && /(?:₹|Rs\.?)\s*[\d,]+/i.test(bt) && /\b(remove|save\s+for\s+later|seller|delivery)\b/i.test(bt)) {
          break;
        }
        box = box.parentElement;
      }
      if (!box || usedContainers.has(box)) continue;
      const bt = clean(box.innerText || '');
      if (bt.length > 2200) continue;
      usedContainers.add(box);

      const title = clean(a.innerText || '').slice(0, 160);
      const href = a.href || '';
      const pidM = href.match(/[?&]pid=([A-Z0-9]+)/i) || href.match(/\/dp\/([A-Z0-9]{10})/i);
      const pid = pidM ? pidM[1] : '';

      // Read Flipkart cart quantity input (often <input type="text" value="1"> between '-' and '+' buttons)
      let qty = 1;
      const qInp = box.querySelector('input[type="text"], input[type="number"]');
      if (qInp && /^\d{1,3}$/.test((qInp.value || '').trim())) {
        qty = parseInt(qInp.value.trim(), 10);
      } else {
        const qm = bt.match(/(?:qty|quantity)\s*[:×x]?\s*(\d{1,3})\b/i);
        if (qm) qty = parseInt(qm[1], 10);
      }

      // Extract selling price (ignore strikethrough MRP if discount price follows)
      let priceText = '';
      let priceNum = null;
      const allP = Array.from(bt.matchAll(/₹\s*([\d,]+)/g));
      if (allP.length >= 2) {
        // On Flipkart cart, MRP often appears before selling price (e.g. '₹49,999 ₹27,999 44% Off') -> pick the selling (lower or post-MRP) price!
        const p0 = parseFloat(allP[0][1].replace(/,/g, ''));
        const p1 = parseFloat(allP[1][1].replace(/,/g, ''));
        if (p1 < p0 && p1 >= p0 * 0.25) {
          priceText = clean(allP[1][0]);
          priceNum = p1;
        } else {
          priceText = clean(allP[0][0]);
          priceNum = p0;
        }
      } else if (allP.length === 1) {
        priceText = clean(allP[0][0]);
        priceNum = parseFloat(allP[0][1].replace(/,/g, ''));
      }

      // Variant line (often directly below title on Flipkart cart, e.g. 'White, 128 GB' or '6 GB RAM')
      const lines = (box.innerText || '').split('\n').map(clean).filter(Boolean);
      const tIdx = lines.findIndex(l => l.toLowerCase().includes(title.toLowerCase().slice(0, 20)));
      const varCand = (tIdx >= 0 && lines[tIdx + 1] && !/^(seller|₹|\d+%|out of stock|delivery)/i.test(lines[tIdx + 1])) ? lines[tIdx + 1] : '';

      const rid = box.getAttribute('data-ultron-cart-row') || ('u_crow_' + (window.__ultronCartSeq++));
      box.setAttribute('data-ultron-cart-row', rid);
      items.push({
        pid,
        href: href.slice(0, 320),
        title,
        variant: varCand.slice(0, 90),
        quantity: qty,
        price_text: priceText,
        price_num: priceNum,
        row_selector: `[data-ultron-cart-row="${rid}"]`,
      });
    }
  }

  // 1c. Semantic fallback for React-Native-Web cart cards (e.g. Flipkart 2026 /viewcart where cards have NO <a href="/p/">)
  if (items.length === 0 && onCartPage) {
    const remNodes = Array.from(document.querySelectorAll('div, button, span, a')).filter(el => {
      if (!isVis(el) || el.children.length > 2) return false;
      return /^remove$/i.test(clean(el.innerText || ''));
    });
    const usedCards = new Set();
    for (const rn of remNodes) {
      let box = rn.parentElement;
      let bestBox = null;
      for (let d = 0; d < 12 && box; d++) {
        const bt = clean(box.innerText || '');
        const remCnt = (bt.match(/\bRemove\b/gi) || []).length;
        if (remCnt > 1) break;
        if (remCnt === 1 && bt.length >= 30 && bt.length <= 2200 && box.querySelector('img')) {
          bestBox = box;
          if (/Qty:\s*\d|Out\s+Of\s+Stock/i.test(bt) && /(?:₹\s*[\d,]+|Out\s+Of\s+Stock)/i.test(bt)) {
            break;
          }
        }
        box = box.parentElement;
      }
      if (!bestBox || usedCards.has(bestBox)) continue;
      usedCards.add(bestBox);

      const lines = (bestBox.innerText || '').split('\n').map(clean).filter(Boolean);
      const bt = clean(bestBox.innerText || '');
      let qty = 1;
      const qm = bt.match(/\bQty\s*:\s*(\d{1,3})\b/i);
      if (qm) qty = parseInt(qm[1], 10);

      // Find exact product title line (skip badges like Zoom, Qty: 1, Only few left, ratings, prices)
      const isSkipLine = l => /^(?:zoom|qty\s*:\s*\d+|only\s+few\s+left|only\s+\d+\s+left|out\s+of\s+stock|save\s+for\s+later|remove|buy\s+this\s+now|express|protected\s+with|free|or\s+pay|add|\d+(?:\.\d)?|•|\([\d,]+\)|\d{1,2}%|\+?\s*₹[\d,]+.*|delivery\s+.*|extended\s+warranty.*)$/i.test(l);
      let titleIdx = lines.findIndex(l => l.length >= 6 && !isSkipLine(l));
      if (titleIdx < 0) continue;
      const title = lines[titleIdx].slice(0, 160);
      const nextL = lines[titleIdx + 1] || '';
      const variant = (nextL && nextL.length <= 60 && !isSkipLine(nextL) && !/^₹/.test(nextL)) ? nextL : '';

      // Selling price: prefer price right after discount % + MRP (e.g. '44%', '₹49,999', '₹27,999'), ignoring Fees/Trust Shield!
      let priceText = '';
      let priceNum = null;
      const pctIdx = lines.findIndex(l => /^\d{1,2}%$/.test(l));
      if (pctIdx >= 0) {
        const pLines = lines.slice(pctIdx + 1, pctIdx + 5).filter(l => /^₹\s*[\d,]+$/.test(l));
        if (pLines.length >= 2) {
          priceText = pLines[1];
          priceNum = parsePrice(pLines[1]);
        } else if (pLines.length === 1) {
          priceText = pLines[0];
          priceNum = parsePrice(pLines[0]);
        }
      }
      if (priceNum === null) {
        const plainP = lines.find(l => /^₹\s*[\d,]+$/.test(l) && !/protect\s+promise/i.test(l));
        if (plainP) { priceText = plainP; priceNum = parsePrice(plainP); }
      }

      const img = bestBox.querySelector('img[src*="rukminim"], img[src*="flixcart"], img');
      const imgSrc = img ? (img.currentSrc || img.src || '').slice(0, 320) : '';
      const pidM = bestBox.innerHTML.match(/[?&]pid=([A-Z0-9]{10,20})/i);
      const pid = pidM ? pidM[1] : '';
      const oos = /\bout\s+of\s+stock\b/i.test(bt);

      const rid = bestBox.getAttribute('data-ultron-cart-row') || ('u_crow_' + (window.__ultronCartSeq++));
      bestBox.setAttribute('data-ultron-cart-row', rid);
      items.push({
        pid,
        href: '',
        title,
        variant,
        quantity: qty,
        price_text: priceText,
        price_num: priceNum,
        in_stock: !oos,
        image_url: imgSrc,
        row_selector: `[data-ultron-cart-row="${rid}"]`,
      });
    }
  }

  // 2. Cart badge / summary totals
  let badgeCount = null;
  const badgeEl = document.querySelector('#nav-cart-count, [data-cart-count], .cart-count, .cart-badge, [data-testid*="cart-count" i]');
  if (badgeEl && isVis(badgeEl)) {
    const bm = clean(badgeEl.innerText).match(/\b(\d{1,3})\b/);
    if (bm) badgeCount = parseInt(bm[1], 10);
  }
  const cartBox = document.querySelector('#cart, #cart-drawer, .cart-drawer, .cart-summary, [data-testid*="cart" i]') || document.body;
  const cTxt = clean(cartBox.innerText || '');
  const subM = cTxt.match(/(?:subtotal|item\s+total|items\s+total|selling\s+price|price\s*\(\d+\s*items?\))[:\s]*((?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?)/i);
  const delivM = cTxt.match(/(?:delivery\s+(?:fee|charge|charges?)|protect\s+promise\s+fee|\bfees)[:\s]*((?:free|(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?))/i);
  const totalM = cTxt.match(/(?:total\s+amount|grand\s+total|to\s+pay|order\s+total|cart\s+total|total)[:\s]*((?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?)/i);

  // 3. Locate safe "View Cart / Go to Cart" link (NEVER Checkout / Pay / Place Order!)
  let cartLinkSel = '';
  for (const el of Array.from(document.querySelectorAll('a, button, [role="button"]')).filter(isVis)) {
    const t = clean(el.innerText || el.getAttribute('aria-label') || '');
    if (/\b(checkout|place\s+order|proceed\s+to\s+(?:buy|pay|checkout)|pay\s+now|buy\s+now)\b/i.test(t)) continue;
    if (/^(?:view\s+cart|go\s+to\s+cart|open\s+cart|cart(?:\s*\(\d+\))?|view\s+bag|my\s+cart)$/i.test(t) || /\/(?:cart|viewcart|bag)\b/i.test(el.getAttribute('href') || '')) {
      const cid = el.getAttribute('data-ultron-cart-link') || ('u_clink_' + (window.__ultronCartSeq++));
      el.setAttribute('data-ultron-cart-link', cid);
      cartLinkSel = `[data-ultron-cart-link="${cid}"]`;
      break;
    }
  }

  // 4. Detect checkout/payment buttons (including React-Native-Web <div> Place Order buttons) so we prove we stopped BEFORE them
  const checkoutBtns = [];
  for (const el of Array.from(document.querySelectorAll('button, [role="button"], a, input[type="submit"], div')).filter(isVis)) {
    if (el.tagName === 'DIV' && el.children.length > 2) continue;
    const t = clean(el.innerText || el.value || el.getAttribute('aria-label') || '');
    if (t.length > 45) continue;
    if (/^(?:proceed\s+to\s+(?:buy|pay|checkout)|place\s+order|checkout|pay\s+now|make\s+payment|proceed\s+to\s+buy\s*\/\s*place\s+order)$/i.test(t) || (el.tagName !== 'DIV' && /\b(proceed\s+to\s+(?:buy|pay|checkout)|place\s+order|checkout|pay\s+now|make\s+payment)\b/i.test(t))) {
      checkoutBtns.push(t.slice(0, 50));
    }
  }

  const itemsTotalQty = items.reduce((acc, it) => acc + (it.quantity || 0), 0);
  return {
    url: location.href,
    items,
    items_count: items.length,
    total_quantity: items.length ? itemsTotalQty : (badgeCount || 0),
    badge_count: badgeCount,
    subtotal: subM ? subM[1] : '',
    delivery_charge: delivM ? delivM[1] : '',
    grand_total: totalM ? totalM[1] : '',
    cart_link_selector: cartLinkSel,
    checkout_buttons_present: Array.from(new Set(checkoutBtns)).slice(0, 5),
  };
})()"""


def _build_update_cart_row_qty_js(row_selector: str, target_qty: int) -> str:
    return f"""(() => {{
  const row = document.querySelector({json.dumps(row_selector)});
  if (!row) return {{ ok: false, reason: 'row_not_found' }};
  const target = {max(1, min(20, int(target_qty)))};
  const sel = row.querySelector('select[name*="qty" i], select[name*="quantity" i], select');
  if (sel) {{
    const opt = Array.from(sel.options).find(o => parseInt(o.value, 10) === target || parseInt((o.text || '').trim(), 10) === target);
    if (opt) {{
      sel.value = opt.value;
      sel.dispatchEvent(new Event('change', {{ bubbles: true }}));
      return {{ ok: parseInt(sel.value, 10) === target, after: parseInt(sel.value, 10), method: 'cart_select' }};
    }}
  }}
  const inp = row.querySelector('input[type="number"], input[name*="qty" i]');
  if (inp) {{
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    if (setter) setter.call(inp, String(target)); else inp.value = String(target);
    inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
    inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
    return {{ ok: parseInt(inp.value, 10) === target, after: parseInt(inp.value, 10), method: 'cart_input' }};
  }}
  const incBtn = Array.from(row.querySelectorAll('button, [role="button"]')).find(b => /^(\\+|inc|increase)$/i.test((b.innerText || b.getAttribute('aria-label') || '').trim()));
  const decBtn = Array.from(row.querySelectorAll('button, [role="button"]')).find(b => /^(-|−|dec|decrease)$/i.test((b.innerText || b.getAttribute('aria-label') || '').trim()));
  const readQty = () => {{
    const qAttr = row.getAttribute('data-qty') || row.getAttribute('data-quantity');
    if (qAttr && /^\\d+$/.test(qAttr.trim())) return parseInt(qAttr.trim(), 10);
    const qSpan = row.querySelector('[data-qty-value], .qty-value, .item-qty, [data-testid*="qty" i]');
    if (qSpan) {{ const m = (qSpan.innerText || '').match(/\\b(\\d{{1,3}})\\b/); if (m) return parseInt(m[1], 10); }}
    return 1;
  }};
  let cur = readQty();
  for (let i = 0; i < 20 && cur !== target; i++) {{
    const prev = cur;
    if (cur < target && incBtn) incBtn.click();
    else if (cur > target && decBtn) decBtn.click();
    else break;
    cur = readQty();
    if (cur === prev) break;
  }}
  return {{ ok: cur === target, after: cur, method: 'cart_stepper' }};
}})()"""


def _eval_js_dict(client: AgentBrowserClient, js: str, *, task: BrowserTaskState, engine: AutonomousBrowserEngine) -> dict[str, Any]:
    r = client.eval_js(js, session=task.session_name, cancel_event=engine._cancel_event)
    task.cli_commands += 1
    if not r.ok or not isinstance(r.data, dict):
        return {}
    val = r.data.get("result") if "result" in r.data else r.data.get("value")
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        try:
            p = json.loads(val)
            if isinstance(p, dict):
                return p
        except Exception:
            pass
    return {}


def _match_cart_contents(
    cart_info: dict[str, Any],
    *,
    expected_title: str,
    expected_qty: int,
    expected_variant: str = "",
) -> dict[str, Any]:
    """Objectively verify whether the actual DOM cart contains the expected item and exact quantity."""
    items = cart_info.get("items") or []
    best_item: Optional[dict[str, Any]] = None
    best_score = 0.0
    for it in items:
        if not isinstance(it, dict):
            continue
        t = str(it.get("title") or "")
        sc = max(
            _token_overlap_score(expected_title, t),
            _token_overlap_score(t, expected_title),
        )
        if expected_title.lower()[:20] in t.lower() or t.lower()[:20] in expected_title.lower():
            sc = max(sc, 0.85)
        if sc > best_score:
            best_score = sc
            best_item = it

    if best_item is None or best_score < 0.45:
        return {
            "verified": False,
            "item_found": False,
            "qty_matched": False,
            "variant_matched": False,
            "matched_item": None,
            "reason": f"Expected item '{expected_title[:60]}' not found in live DOM cart ({len(items)} item(s) present).",
        }

    actual_qty = int(best_item.get("quantity") or 0)
    qty_ok = (actual_qty == int(expected_qty))
    var_ok = True
    if expected_variant:
        row_blob = f"{best_item.get('title', '')} {best_item.get('variant', '')}".lower()
        v_tokens = [tok.strip().lower() for tok in re.split(r"[,/|]+", expected_variant) if tok.strip()]
        # If cart row displays variant info, confirm every requested variant token appears
        if best_item.get("variant"):
            var_ok = all(vt in row_blob for vt in v_tokens)

    return {
        "verified": bool(qty_ok and var_ok),
        "item_found": True,
        "qty_matched": qty_ok,
        "variant_matched": var_ok,
        "actual_qty": actual_qty,
        "expected_qty": int(expected_qty),
        "matched_item": best_item,
        "reason": (
            "Verified item and quantity in actual DOM cart."
            if (qty_ok and var_ok)
            else (
                f"Cart item found ('{best_item.get('title')}'), but quantity is {actual_qty} (expected {expected_qty})."
                if not qty_ok
                else f"Cart item variant '{best_item.get('variant')}' did not match requested '{expected_variant}'."
            )
        ),
    }


def _base_product_model_key(title: str) -> str:
    """Normalize a product title to its base model name so two color/storage variants of the
    same phone (e.g. 'Nothing Phone (4b) (White, 128 GB)' & '(Black, 128 GB)') are recognized as one model."""
    s = (title or "").strip()
    while True:
        new_s = re.sub(
            r"\s*\((?:[^()]*\b(?:gb|tb|ram|rom|black|white|blue|green|red|silver|gold|grey|gray|pink|purple|orange|yellow|mint|cosmic|matte|mosaic|burgundy|wave|twilight|shadow|prismatic|phantom|midnight|pearl|titanium)\b[^()]*)\)\s*$",
            "",
            s,
            flags=re.IGNORECASE,
        ).strip()
        if new_s == s:
            break
        s = new_s
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return s


def _parse_structured_product_specs(page_specs: list[str], card_specs: list[str]) -> dict[str, str]:
    """Deterministically extract RAM & storage, processor, display, battery, and camera strictly
    from verified product-page & search-card lines. Never invents unavailable specs."""
    out = {
        "ram_storage": "",
        "processor": "",
        "display": "",
        "battery": "",
        "camera": "",
        "warranty": "",
    }
    combined = [s for s in (page_specs or []) if s] + [s for s in (card_specs or []) if s]
    for line in combined:
        ln = re.sub(r"\s+", " ", str(line)).strip()
        low = ln.lower()
        if not ln:
            continue
        if not out["ram_storage"] and re.search(r"\b\d{1,2}\s*gb\s*ram\b|\b\d{2,4}\s*(?:gb|tb)\s*(?:rom|storage)\b", low):
            out["ram_storage"] = ln
        elif re.search(r"\b(processor|snapdragon|dimensity|helio|exynos|bionic|tensor|unisoc|octa\s*core|clock\s*speed|chipset|\b\d\s+gen\s+\d)\b", low):
            if len(ln) > len(out["processor"]):
                out["processor"] = ln
        elif re.search(r"\b(display|amoled|oled|lcd|ips|hd\+|fhd\+|inch|cm\s*\(\d)\b", low) and not re.search(r"\b(camera|warranty|mp)\b", low):
            if len(ln) > len(out["display"]):
                out["display"] = ln
        elif re.search(r"\b\d{3,5}\s*mah\b|\bbattery\b", low) and not re.search(r"\b(protection|warranty|plan)\b", low):
            if len(ln) > len(out["battery"]):
                out["battery"] = ln
        elif not out["camera"] and re.search(r"\b\d{1,3}\s*mp\b|\bcamera\b", low):
            out["camera"] = ln
        elif not out["warranty"] and re.search(r"\bwarranty\b", low):
            out["warranty"] = ln
    return out


def _image_stem(url: str) -> str:
    if not url:
        return ""
    path = urlparse(url).path
    fname = path.rsplit("/", 1)[-1].lower()
    return re.sub(r"\.[a-z0-9]+$", "", fname)


def _verify_product_identity(search_item: dict[str, Any], page_det: dict[str, Any]) -> dict[str, Any]:
    """Verify exact product identity across search result and product page so one product's
    image/specs/title can NEVER be mixed with another product."""
    s_pid = str(search_item.get("pid") or "").strip().upper()
    p_pid = str(page_det.get("pid") or "").strip().upper()
    pid_match: Optional[bool] = (s_pid == p_pid) if (s_pid and p_pid) else None

    s_title = str(search_item.get("title") or "").strip()
    p_title = str(page_det.get("title") or "").strip()
    s_base = _base_product_model_key(s_title)
    p_base = _base_product_model_key(p_title)
    title_overlap = max(
        _token_overlap_score(s_base or s_title, p_title),
        _token_overlap_score(p_base or p_title, s_title),
    )
    title_match = bool(
        (s_base and p_base and (s_base in p_base or p_base in s_base))
        or title_overlap >= 0.60
    )

    s_img = str(search_item.get("image_url") or "").strip()
    p_img = str(page_det.get("product_image_url") or "").strip()
    s_stem = _image_stem(s_img)
    p_stem = _image_stem(p_img)
    image_match: Optional[bool] = (s_stem == p_stem) if (s_stem and p_stem) else None

    verified = bool(title_match and (pid_match is not False))
    return {
        "verified": verified,
        "pid_match": pid_match,
        "title_match": title_match,
        "title_overlap": round(title_overlap, 2),
        "image_match": image_match,
        "search_pid": s_pid,
        "page_pid": p_pid,
        "search_title": s_title,
        "page_title": p_title,
        "search_image_url": s_img,
        "page_image_url": p_img,
    }


def _build_product_comparison(products: list[dict[str, Any]], *, query: str, budget: Optional[float], platform_name: str, budget_note: str = "") -> str:
    """Deterministic zero-LLM structured product comparison grounded strictly in verified DOM data."""
    hdr = f"Verified {platform_name} comparison for '{query}'" + (f" (strictly <= ₹{int(budget):,})" if budget else "") + f" — {len(products)} distinct eligible product(s):"
    lines = [hdr]
    if budget_note:
        lines.append(f"Note: {budget_note}")
    for i, p in enumerate(products[:5], start=1):
        price = p.get("price_text") or (f"₹{int(p['price_num']):,}" if p.get("price_num") is not None else "Price on page")
        rating = f"★ {p['rating']}" if p.get("rating") else "Rating N/A"
        rev = f" ({p['reviews_text']})" if p.get("reviews_text") else ""
        avail = p.get("availability") or ("In Stock" if p.get("in_stock", True) else "Out of Stock")
        seller = f" | Seller: {p['seller'][:40]}" if p.get("seller") else ""
        deliv = f" | {p['delivery'][:40]}" if p.get("delivery") else ""
        st = p.get("structured_specs") or {}
        spec_parts = []
        if st.get("ram_storage"):
            spec_parts.append(f"RAM/Storage: {st['ram_storage']}")
        if st.get("processor"):
            spec_parts.append(f"Processor: {st['processor']}")
        if st.get("display"):
            spec_parts.append(f"Display: {st['display']}")
        if st.get("battery"):
            spec_parts.append(f"Battery: {st['battery']}")
        if not spec_parts and p.get("specs"):
            spec_parts.append("; ".join((p.get("specs") or [])[:3])[:140])
        spec_str = (" | " + " | ".join(spec_parts)) if spec_parts else ""
        lines.append(f"{i}. {p['title']} — {price} ({rating}{rev}, {avail}){seller}{deliv}{spec_str}")
    return "\n".join(lines)


def _trim_extra_tabs(
    client: AgentBrowserClient,
    task: BrowserTaskState,
    engine: AutonomousBrowserEngine,
    keep: int = 1,
    keep_tab_id: Optional[str] = None,
) -> Optional[str]:
    """Close leftover/temporary tabs while ALWAYS preserving the requested or active tab
    so Chrome stays bounded (<=2 tabs) on 8 GB RAM and never closes the active search tab."""
    tl = client.tabs_list(session=task.session_name, cancel_event=engine._cancel_event)
    task.cli_commands += 1
    tabs = (tl.data.get("tabs") or []) if (tl.ok and isinstance(tl.data, dict)) else []
    if not tabs:
        return None
    primary_id = keep_tab_id
    if not primary_id:
        for t in tabs:
            if isinstance(t, dict) and t.get("active") and t.get("tabId"):
                primary_id = str(t["tabId"])
                break
    if not primary_id and isinstance(tabs[0], dict) and tabs[0].get("tabId"):
        primary_id = str(tabs[0]["tabId"])
    if len(tabs) <= keep:
        return primary_id
    kept = 0
    for t in tabs:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("tabId") or "")
        if not tid:
            continue
        if tid == primary_id:
            kept += 1
            continue
        if kept < keep - 1:
            kept += 1
            continue
        client.tab_close(tid, session=task.session_name, cancel_event=engine._cancel_event)
        task.cli_commands += 1
    return primary_id


def _verified_scroll_down(
    client: AgentBrowserClient,
    task: BrowserTaskState,
    engine: AutonomousBrowserEngine,
    px: int = 700,
) -> tuple[bool, int, int]:
    """Visibly scroll down and verify window.scrollY actually advanced."""
    r0 = client.eval_js("window.scrollY", session=task.session_name, cancel_event=engine._cancel_event)
    task.cli_commands += 1
    y0 = int(r0.data.get("result") or 0) if (r0.ok and isinstance(r0.data.get("result"), (int, float))) else 0
    r_sc = client.scroll("down", px, session=task.session_name, cancel_event=engine._cancel_event)
    task.cli_commands += 1
    if not r_sc.ok:
        return False, y0, y0
    import time as _t
    _t.sleep(0.35)
    r1 = client.eval_js("window.scrollY", session=task.session_name, cancel_event=engine._cancel_event)
    task.cli_commands += 1
    y1 = int(r1.data.get("result") or y0) if (r1.ok and isinstance(r1.data.get("result"), (int, float))) else y0
    return (y1 > y0), y0, y1


def _llm_compare_or_summarize(
    task: BrowserTaskState,
    system_instruction: str,
    user_payload: str,
    fallback_text: str,
) -> str:
    """Call core/gemini.py REST-only tier (`VISION`) so browser summaries run in ~0.9s
    without contending with the active Gemini Live voice session."""
    try:
        from core import gemini as core_gemini
        safe_payload, _inj_hits = sanitize_untrusted_page_data(user_payload, origin=task.current_url or "web", max_chars=7000)
        prompt = f"{system_instruction}\n\n{safe_payload}"
        task.llm_calls += 1
        task.llm_est_input_chars += len(prompt)
        out = core_gemini.text(prompt, core_gemini.VISION, None, 10000) or ""
        task.llm_est_output_chars += len(out)
        return out.strip() or fallback_text
    except Exception:
        return fallback_text


# ── A. Online Shopping Workflow (Amazon, Flipkart, Meesho, Shopsy) ──────────

def _clean_select_product_name(raw: str) -> str:
    """Normalize a user/LLM `select_product` string by removing list prefixes ('2. ')
    and trailing comparison price/rating annotations ('— ₹29,999', '(★ 4.4)')."""
    s = (raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"^\s*(?:#\s*)?\d{1,2}\s*[.):-]\s+", "", s)
    s = re.sub(r"\s*(?:—|–|-)\s*(?:₹|Rs\.?|INR|\$)\s*[\d,]+.*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\(\s*★.*$", "", s)
    s = re.sub(r"\s*\(\s*price\s*(?:₹|Rs\.?|INR)?\s*[\d,]+\s*\)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _match_product_candidate(
    select_product: str,
    products: list[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministically resolve `select_product` against verified products without guessing.
    Returns `(chosen_or_None, ambiguous_candidates)`."""
    if not products:
        return None, []
    raw_sp = (select_product or "").strip()
    if not raw_sp:
        return (products[0], []) if len(products) == 1 else (None, products[:6])

    # 1. Explicit ordinal selection (e.g. '2', '2nd', 'second', 'second phone', 'option 2')
    ord_map = {
        "1": 1, "1st": 1, "first": 1, "one": 1,
        "2": 2, "2nd": 2, "second": 2, "two": 2,
        "3": 3, "3rd": 3, "third": 3, "three": 3,
        "4": 4, "4th": 4, "fourth": 4, "four": 4,
        "5": 5, "5th": 5, "fifth": 5, "five": 5,
    }
    m_ord = re.match(
        r"^(?:option\s+|number\s+|#\s*)?(1st|2nd|3rd|4th|5th|first|second|third|fourth|fifth|[1-5])(?:\s+(?:one|option|phone|mobile|product|item))?$",
        raw_sp.lower(),
    )
    if m_ord:
        idx = ord_map.get(m_ord.group(1), 0) - 1
        if 0 <= idx < len(products):
            return products[idx], []

    sp_clean = _clean_select_product_name(raw_sp)
    sp_low = sp_clean.lower()
    sp_norm = re.sub(r"[^a-z0-9]+", " ", sp_low).strip()
    if not sp_norm:
        return None, products[:6]

    # 2. Exact title match (raw or cleaned)
    exact = [
        p for p in products
        if re.sub(r"[^a-z0-9]+", " ", (p.get("title") or "").lower()).strip() == sp_norm
    ]
    if len(exact) == 1:
        return exact[0], []

    # 3. Direct substring or high token overlap match
    scored: list[tuple[float, dict[str, Any]]] = []
    for p in products:
        pt = (p.get("title") or "").strip()
        pt_low = pt.lower()
        pt_norm = re.sub(r"[^a-z0-9]+", " ", pt_low).strip()
        ov_full = max(_token_overlap_score(sp_clean, pt), _token_overlap_score(pt, sp_clean))
        # Also test base model + full title match (so 'realme X7 5G (Space Silver, 128 GB) (8 GB RAM)'
        # matches search card 'realme X7 5G (Space Silver, 128 GB)' cleanly!)
        sp_in_pt = bool(sp_norm and sp_norm in pt_norm)
        pt_in_sp = bool(pt_norm and len(pt_norm) >= 8 and pt_norm in sp_norm)
        if sp_in_pt or pt_in_sp or ov_full >= 0.75:
            score = ov_full + (0.35 if sp_in_pt else 0.0) + (0.25 if pt_in_sp else 0.0)
            scored.append((score, p))

    if len(scored) == 1:
        return scored[0][1], []
    if len(scored) > 1:
        scored.sort(key=lambda x: x[0], reverse=True)
        # Accept top candidate ONLY if it strictly separates from runner-up (e.g. exact color/storage match)
        if (scored[0][0] - scored[1][0]) >= 0.18:
            return scored[0][1], []
        return None, [p for _, p in scored[:6]]

    return None, products[:6]


def _token_already_satisfied_on_product_page(
    token: str,
    chosen: dict[str, Any],
    det: dict[str, Any],
    page_url: str,
    page_title: str,
) -> bool:
    """Verify from live opened product page identity (title, selected color/variant, URL slug,
    and verified specs) whether a variant token is ALREADY active on screen.
    Returns False if an explicit unselected variant control matches the token (so interactive
    variant buttons still get clicked!)."""
    tok = re.sub(r"\s+", " ", (token or "").strip()).lower()
    if not tok:
        return True
    tok_compact = re.sub(r"[^a-z0-9]+", "", tok)
    tok_words = re.sub(r"[^a-z0-9]+", " ", tok).strip()
    if not tok_compact:
        return True

    # If the page exposes explicit interactive variant controls and one matching `tok` is NOT selected,
    # we MUST click it instead of assuming it is satisfied!
    for v in (det.get("variants") or []):
        if not isinstance(v, dict):
            continue
        v_lbl = re.sub(r"[^a-z0-9]+", " ", str(v.get("label") or "").lower()).strip()
        v_cmp = re.sub(r"[^a-z0-9]+", "", v_lbl)
        if v_lbl == tok_words or v_cmp == tok_compact:
            if v.get("selected") is False:
                return False
            if v.get("selected") is True:
                return True

    # Check strictly verified live product-page identity fields (never loose marketing body text!)
    hay_parts = [
        str(det.get("title") or ""),
        str(page_title or ""),
        str(det.get("selected_color") or ""),
        str(det.get("selected_variant") or ""),
        str(det.get("url") or page_url or ""),
        str(chosen.get("title") or ""),
    ]
    for sp in (det.get("specs") or [])[:8]:
        sp_s = str(sp or "")
        if re.search(r"\b(?:gb|tb|ram|rom|storage|color|colour)\b", sp_s, re.I):
            hay_parts.append(sp_s)

    for part in hay_parts:
        p_words = re.sub(r"[^a-z0-9]+", " ", part.lower()).strip()
        if not p_words:
            continue
        # Word-boundary match for spaced tokens ('128 gb', '8 gb ram', 'space silver')
        if re.search(r"(?:^|\s)" + re.escape(tok_words) + r"(?:\s|$)", p_words):
            return True
        # Compact memory/storage token match ('128gb' vs '128 gb', '8gb ram' vs '8 gb ram')
        if re.match(r"^\d{1,4}\s*(?:gb|tb)(?:\s*(?:ram|rom|storage))?$", tok_words):
            m_num = re.match(r"^(\d{1,4})\s*(gb|tb)(?:\s*(ram|rom|storage))?$", tok_words)
            if m_num:
                num, unit, qual = m_num.group(1), m_num.group(2), m_num.group(3)
                if qual:
                    pat = rf"(?:^|\s){num}\s*{unit}\s*{qual}(?:\s|$)"
                else:
                    pat = rf"(?:^|\s){num}\s*{unit}(?:\s+(?:rom|storage|ram))?(?:\s|$)"
                if re.search(pat, p_words):
                    return True
    return False


class ShoppingWorkflow:
    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client
        # Remember recently verified comparisons per platform (15-min TTL) so follow-up
        # voice "add that phone to cart" opens the exact verified product URL directly!
        self._recent_comparisons: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def _resolve_cart_url(self, plat: str, current_url: str) -> str:
        if current_url:
            parsed = urlparse(current_url)
            if parsed.hostname in ("127.0.0.1", "localhost"):
                return f"{parsed.scheme}://{parsed.netloc}/cart?platform={quote_plus(plat)}"
        return ECOMMERCE_PLATFORMS.get(plat, {}).get("cart", "")

    def _inspect_and_verify_cart(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        expected_title: str,
        expected_qty: int,
        expected_variant: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read actual DOM cart contents (opening View Cart if needed, NEVER Checkout/Pay)
        and adjust cart quantity if the product page only added 1 unit."""
        cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        match = _match_cart_contents(
            cart_info,
            expected_title=expected_title,
            expected_qty=expected_qty,
            expected_variant=expected_variant,
        )

        # If line items are not rendered inline on the product page, open View Cart / cart URL safely
        if not match["item_found"]:
            cart_link = str(cart_info.get("cart_link_selector") or "").strip()
            navigated_cart = False
            if cart_link:
                r_cl = self.client.click(cart_link, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_cl.ok:
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.5, cancel_event=self.engine._cancel_event)
                    navigated_cart = True
            if not navigated_cart:
                cart_url = self._resolve_cart_url(plat, str(cart_info.get("url") or task.current_url or ""))
                if cart_url and cart_url.rstrip("/") != str(cart_info.get("url") or "").rstrip("/"):
                    r_cu = self.client.open(cart_url, session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    if r_cu.ok:
                        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.5, cancel_event=self.engine._cancel_event)
            cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
            if cart_info.get("url"):
                task.current_url = str(cart_info["url"])
            match = _match_cart_contents(
                cart_info,
                expected_title=expected_title,
                expected_qty=expected_qty,
                expected_variant=expected_variant,
            )

        # If item IS in cart but quantity differs from requested_qty, update quantity inside cart & re-verify
        # (supports both synchronous DOM steppers AND async XHR / page-reload cart steppers!)
        for _adj in range(min(10, abs(expected_qty - int(match.get("actual_qty") or 1)) + 2)):
            if not (match["item_found"] and not match["qty_matched"]):
                break
            prev_q = int(match.get("actual_qty") or 0)
            row_sel = str((match.get("matched_item") or {}).get("row_selector") or "")
            if not row_sel:
                break
            _eval_js_dict(
                self.client,
                _build_update_cart_row_qty_js(row_sel, expected_qty),
                task=task,
                engine=self.engine,
            )
            time.sleep(0.35)
            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=2.5, cancel_event=self.engine._cancel_event)
            cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
            match = _match_cart_contents(
                cart_info,
                expected_title=expected_title,
                expected_qty=expected_qty,
                expected_variant=expected_variant,
            )
            if int(match.get("actual_qty") or 0) == prev_q:
                break
        return cart_info, match

    def _click_add_to_cart_with_recovery(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        det_info: dict[str, Any],
    ) -> tuple[bool, str, str, dict[str, Any]]:
        """Execute Add-to-Cart click supporting both normal text buttons and icon-based buttons,
        using Phase 1 safe modal dismissal & scroll recovery when occluded."""
        recovery_meta: dict[str, Any] = {"attempted": False, "dismissed_modals": 0, "strategy": ""}
        obs_now = self.engine.observe_page(task, wait_for_hydration=False)

        def _attempt_pointer_click(cur_det: dict[str, Any], cur_obs: PageObservation) -> tuple[bool, str, str]:
            atc_sel = str(cur_det.get("atc_selector") or "").strip()
            atc_kind = str(cur_det.get("atc_kind") or "text_button")
            atc_label = str(cur_det.get("atc_label") or "Add to Cart")

            # 1. Real pointer click on tagged DOM selector (respects visual occlusion so modal recovery triggers!)
            if atc_sel:
                r_c = self.client.click(atc_sel, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_c.ok:
                    return True, atc_kind, f"Clicked '{atc_label}' ({atc_kind}) via selector {atc_sel}"

            # 2. Accessibility ref match for normal Add-to-Cart controls
            btn = self.engine.find_ref_by_keywords(
                cur_obs.refs,
                roles=("button", "link"),
                keywords=("add to cart", "add to bag", "add to basket"),
                exclude_keywords=("buy now", "pay", "place order", "checkout", "wishlist"),
            ) or self.engine.find_ref_by_keywords(
                cur_obs.refs,
                keywords=("add to cart", "add to bag", "add to basket"),
                exclude_keywords=("buy now", "pay", "place order", "checkout", "wishlist"),
            )
            if btn:
                r_c = self.client.click(btn[0], session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_c.ok:
                    return True, "accessibility_ref", f"Clicked '{btn[1].get('name') or 'Add to Cart'}' via accessibility ref"

            return False, "", "Add-to-Cart button not clickable via real pointer on initial attempt"

        def _attempt_dom_js_click(cur_det: dict[str, Any]) -> tuple[bool, str, str]:
            atc_kind = str(cur_det.get("atc_kind") or "dom_fallback")
            r_dom = self.client.eval_js(
                "(() => { "
                "const el = document.querySelector('[data-ultron-atc-id]') || "
                "Array.from(document.querySelectorAll('button,[role=\"button\"],a')).find(e => "
                "e.offsetParent && !e.closest('header,nav,footer') && "
                "!/buy\\s+now|checkout|place\\s+order|pay\\s+now/i.test((e.innerText||'')+' '+(e.getAttribute('aria-label')||'')) && "
                "(/add\\s+to\\s+(?:cart|bag|basket)/i.test((e.innerText||'')+' '+(e.getAttribute('aria-label')||'')) || "
                "(e.querySelector('svg,i,img') && /cart|bag|atc/i.test((e.getAttribute('aria-label')||'')+' '+(e.getAttribute('data-testid')||'')+' '+(e.id||'')+' '+(typeof e.className==='string'?e.className:''))))); "
                "if (el) { el.scrollIntoView({block:'center', behavior:'instant'}); el.click(); return (el.innerText || el.getAttribute('aria-label') || 'Icon Add to Cart').trim(); } "
                "return ''; })()",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            res_txt = str((r_dom.data or {}).get("result") or "").strip() if r_dom.ok else ""
            if res_txt:
                return True, atc_kind, f"Clicked '{res_txt}' via DOM fallback"
            return False, "", "DOM fallback click failed"

        # 1. Try real pointer click first (if occluded by a safe promo overlay, pointer click fails cleanly!)
        clicked, kind, detail = _attempt_pointer_click(det_info, obs_now)
        if not clicked:
            # 2. Failed-action recovery: dismiss ONLY safe informational modals (NEVER login/CAPTCHA/payment!), scroll & retry!
            recovery_meta["attempted"] = True
            dm = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += dm.cli_commands
            dismissed_n = int((dm.postcondition or {}).get("dismissed_count") or 0)
            recovery_meta["dismissed_modals"] = dismissed_n
            self.engine.interactions.scroll_verified(direction="up", px=450, session=sess, cancel_event=self.engine._cancel_event)
            fresh_det = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine)
            obs_retry = self.engine.observe_page(task, wait_for_hydration=False)
            clicked, kind, detail = _attempt_pointer_click(fresh_det or det_info, obs_retry)
            if clicked:
                recovery_meta["strategy"] = f"dismiss_safe_modals({dismissed_n})_and_pointer_retry"
            else:
                clicked, kind, detail = _attempt_dom_js_click(fresh_det or det_info)
                if clicked:
                    recovery_meta["strategy"] = f"dismiss_safe_modals({dismissed_n})_and_dom_retry"
                else:
                    fb_ok, fb_msg = self.engine._visual_chrome_fallback(task, action="click", target_label="Add to Cart")
                    if fb_ok:
                        clicked, kind, detail = True, "visual_fallback", fb_msg
                        recovery_meta["strategy"] = "chrome_visual_fallback"
                    else:
                        detail = f"{detail}; recovery failed ({fb_msg})"
        return clicked, kind, detail, recovery_meta

    def run(
        self,
        *,
        query: str,
        site: str = "flipkart",
        url: str = "",
        max_budget: Optional[float] = None,
        min_rating: Optional[float] = None,
        select_product: str = "",
        variant: str = "",
        quantity: int = 1,
        prepare_checkout: bool = False,
        check_order_status: bool = False,
        headed: bool = True,
        user_request: str = "",
        _existing_task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        parsed = parse_shopping_request(
            user_request or query,
            site=site,
            url=url,
            max_budget=max_budget,
            min_rating=min_rating,
            variant=variant,
            quantity=quantity,
            query_hint=query,
        )
        plat = parsed["platform"]
        plat_name = parsed["platform_name"]
        clean_q = parsed["clean_query"] or (query or "").strip()
        budget = parsed["max_budget"]
        req_rating = parsed["min_rating"]
        req_count = int(parsed.get("requested_count") or 5)
        wants_best_in_tier = bool(parsed.get("wants_best_in_tier"))
        req_variant = parsed["variant"]
        req_qty = max(1, int(parsed["quantity"]))
        clean_select = _clean_select_product_name(select_product)

        if check_order_status:
            target_url = url or ECOMMERCE_PLATFORMS.get(plat, ECOMMERCE_PLATFORMS["flipkart"])["orders"]
            task = _existing_task or self.engine.start_task(
                user_request or f"Check order status on {plat_name}",
                workflow="shopping_order_status",
                website=target_url,
                session_name=sess,
                remaining_steps=["Open orders page", "Verify login & read order status"],
            )
            r_o = self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_o.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_o.error)
            obs = self.engine.observe_page(task)
            if obs.gate_type in ("login", "captcha"):
                return self.engine.login_checkpoints.save_and_pause(
                    task,
                    stage="order_status_login",
                    target_url=target_url,
                    obs=obs,
                    state_payload={"site": plat, "check_order_status": True},
                    resume_cb=lambda cp, _u: self.run(
                        query=clean_q, site=plat, url=cp.target_url, check_order_status=True,
                        headed=headed, user_request=user_request, _existing_task=task,
                    ),
                )
            r_read = self.client.read(session=sess, max_output=6000, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            task.extracted_data["order_status_excerpt"] = (r_read.raw_output or "")[:2000]
            task.note_step("Read visible order status")
            task.remaining_steps = []
            return self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)

        # Fast-path: if Boss just ran a verified comparison on this platform and now asks to add
        # one of those exact products to cart, open its verified product URL directly instead of re-searching!
        cached_chosen: Optional[dict[str, Any]] = None
        if prepare_checkout and not url and select_product:
            rec = self._recent_comparisons.get(plat)
            if rec and (time.monotonic() - rec[0]) <= 900.0:
                pool = rec[1]
                if budget is not None:
                    pool_in_b = [p for p in pool if not isinstance(p.get("price_num"), (int, float)) or p["price_num"] <= budget]
                    if pool_in_b:
                        pool = pool_in_b
                cand, _amb = _match_product_candidate(select_product, pool)
                if cand and str(cand.get("href") or "").startswith("http"):
                    cached_chosen = dict(cand)

        tier_min_applied: Optional[int] = None
        if url:
            target_url = url
        elif cached_chosen is not None:
            target_url = str(cached_chosen["href"])
        else:
            tmpl = ECOMMERCE_PLATFORMS.get(plat, ECOMMERCE_PLATFORMS["flipkart"])["search"]
            target_url = tmpl.format(q=quote_plus(clean_q))
            if plat == "flipkart" and budget is not None and budget > 0:
                b_int = int(budget)
                if wants_best_in_tier and b_int >= 15000:
                    # Target the requested budget segment (e.g. ₹20,000–₹30,000 for 'best under ₹30,000')
                    # instead of returning random ₹11k–₹14k entry-level substitutes!
                    tier_min_applied = int(round((b_int * 0.65) / 1000.0)) * 1000
                    target_url += (
                        f"&p%5B%5D=facets.price_range.from%3D{tier_min_applied}"
                        f"&p%5B%5D=facets.price_range.to%3D{b_int}"
                    )
                else:
                    target_url += f"&p%5B%5D=facets.price_range.to%3D{b_int}"

        steps = (
            [
                f"Open verified {plat_name} product page for '{cached_chosen['title'][:45]}'",
                "Verify live stock, price & variant",
                "Request explicit approval before Add to Cart",
                "Verify actual cart contents & stop before checkout/payment",
            ]
            if cached_chosen is not None
            else [
                f"Open {plat_name} & search '{clean_q}'",
                "Scroll, extract & filter products",
                "Inspect individual product pages & compare",
            ]
        )
        if prepare_checkout and cached_chosen is None:
            steps.extend([
                "Select product, variant & quantity",
                "Request explicit approval before Add to Cart",
                "Verify actual cart contents & stop before checkout/payment",
            ])

        task = _existing_task or self.engine.start_task(
            user_request or f"Search '{clean_q}' on {plat_name}",
            workflow="shopping",
            website=target_url,
            session_name=sess,
            remaining_steps=steps,
        )
        task.extracted_data["parsed_request"] = parsed

        chosen: Optional[dict[str, Any]] = None
        if cached_chosen is not None:
            chosen = cached_chosen
            task.extracted_data["reused_recent_comparison"] = True
            obs = PageObservation(ok=True, url=target_url, title=chosen.get("title") or "")
        else:
            # Avoid unnecessary reload if we are already on the same search page during a continuation
            cur_clean = (task.current_url or "").split("#")[0].rstrip("/")
            tgt_clean = target_url.split("#")[0].rstrip("/")
            if _existing_task is not None and cur_clean and cur_clean == tgt_clean:
                obs = self.engine.observe_page(task, wait_for_hydration=False)
            elif url and clean_q and "?" not in url:
                r_open = self.client.open(url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_open.cancelled:
                    return self.engine.stop_current_task("ULTRON STOP")
                if not r_open.ok:
                    return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_open.error)
                obs = self.engine.observe_page(task)
                if obs.gate_type in ("captcha", "login"):
                    return self.engine.login_checkpoints.save_and_pause(
                        task,
                        stage="shopping_search_login",
                        target_url=url,
                        obs=obs,
                        state_payload={
                            "query": clean_q, "site": plat, "max_budget": budget, "min_rating": req_rating,
                            "select_product": clean_select or select_product, "variant": req_variant, "quantity": req_qty,
                            "prepare_checkout": prepare_checkout,
                        },
                        resume_cb=lambda cp, u: self.run(
                            query=clean_q, site=plat, url=cp.target_url, max_budget=budget, min_rating=req_rating,
                            select_product=str((u or {}).get("selected_product") or clean_select or select_product),
                            variant=str((u or {}).get("variant") or req_variant),
                            quantity=int((u or {}).get("quantity") or req_qty),
                            prepare_checkout=prepare_checkout, headed=headed, user_request=user_request,
                            _existing_task=task,
                        ),
                    )
                sb = self.engine.find_search_box_ref(obs.refs)
                if sb:
                    self.client.fill(sb[0], clean_q, session=sess, cancel_event=self.engine._cancel_event)
                    self.client.press("Enter", session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 2
                    obs = self.engine.observe_page(task)
            else:
                r_open = self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_open.cancelled:
                    return self.engine.stop_current_task("ULTRON STOP")
                if not r_open.ok:
                    return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_open.error)
                obs = self.engine.observe_page(task)

            task.note_step(f"Opened {obs.title or target_url}")

            # Phase 2 LoginCheckpointManager integration — pauses safely, verifies login, resumes without restarting!
            if obs.gate_type in ("captcha", "login"):
                return self.engine.login_checkpoints.save_and_pause(
                    task,
                    stage="shopping_search_login",
                    target_url=target_url,
                    obs=obs,
                    state_payload={
                        "query": clean_q, "site": plat, "max_budget": budget, "min_rating": req_rating,
                        "select_product": clean_select or select_product, "variant": req_variant, "quantity": req_qty,
                        "prepare_checkout": prepare_checkout,
                    },
                    resume_cb=lambda cp, u: self.run(
                        query=clean_q, site=plat, url=cp.target_url, max_budget=budget, min_rating=req_rating,
                        select_product=str((u or {}).get("selected_product") or clean_select or select_product),
                        variant=str((u or {}).get("variant") or req_variant),
                        quantity=int((u or {}).get("quantity") or req_qty),
                        prepare_checkout=prepare_checkout, headed=headed, user_request=user_request,
                        _existing_task=task,
                    ),
                )

            # Dismiss any safe promo banner on search page, then visibly scroll using Phase 1 verified scroll!
            dm_srch = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += dm_srch.cli_commands
            sc_res = self.engine.interactions.scroll_verified(direction="down", px=700, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += sc_res.cli_commands
            task.extracted_data["search_scroll"] = {
                "verified": sc_res.verified,
                "before_y": (sc_res.precondition or {}).get("before_pos", 0),
                "after_y": (sc_res.postcondition or {}).get("after_pos", 0),
                "delta": (sc_res.postcondition or {}).get("delta", 0),
            }
            if sc_res.verified:
                task.note_step(f"Verified scroll on {plat_name} results (delta={task.extracted_data['search_scroll']['delta']}px)")

            raw_products = _extract_js_list(self.client, _EXTRACT_PRODUCTS_JS, task=task, engine=self.engine)
            all_products = [p for p in raw_products if isinstance(p, dict) and p.get("title")]

            # If Flipkart targeted tier (e.g. ₹20k–₹30k) returned fewer than req_count distinct models,
            # widen cleanly to <= budget and record an honest budget_tier_note!
            budget_tier_note = ""
            if (
                tier_min_applied is not None
                and not url
                and plat == "flipkart"
                and budget is not None
            ):
                distinct_in_tier = {
                    _base_product_model_key(p["title"])
                    for p in all_products
                    if isinstance(p.get("price_num"), (int, float)) and p["price_num"] <= budget and p.get("in_stock", True)
                }
                if len(distinct_in_tier) < req_count:
                    wider_url = (
                        ECOMMERCE_PLATFORMS["flipkart"]["search"].format(q=quote_plus(clean_q))
                        + f"&p%5B%5D=facets.price_range.to%3D{int(budget)}"
                    )
                    r_wide = self.client.open(wider_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    if r_wide.ok:
                        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
                        wider_raw = _extract_js_list(self.client, _EXTRACT_PRODUCTS_JS, task=task, engine=self.engine)
                        seen_p = {str(x.get("pid") or x.get("title", "")).lower() for x in all_products}
                        for wp in wider_raw:
                            if isinstance(wp, dict) and wp.get("title"):
                                k = str(wp.get("pid") or wp["title"]).lower()
                                if k not in seen_p:
                                    seen_p.add(k)
                                    all_products.append(wp)
                        budget_tier_note = (
                            f"Only {len(distinct_in_tier)} distinct model(s) appeared in ₹{tier_min_applied:,}–₹{int(budget):,}; "
                            f"widened search to include additional options strictly <= ₹{int(budget):,}."
                        )

            # Enforce user's budget & rating filters strictly (never silently ignore budget!)
            filtered_products = list(all_products)
            budget_excluded = 0
            rating_excluded = 0
            oos_excluded = 0
            if budget is not None:
                within = [p for p in filtered_products if isinstance(p.get("price_num"), (int, float)) and p["price_num"] <= budget]
                budget_excluded = len(filtered_products) - len(within)
                filtered_products = within
            if req_rating is not None:
                high_r = [p for p in filtered_products if isinstance(p.get("rating_num"), (int, float)) and p["rating_num"] >= req_rating]
                rating_excluded = len(filtered_products) - len(high_r)
                filtered_products = high_r

            # If filters excluded every item, report honestly instead of picking an over-budget item!
            if all_products and not filtered_products:
                task.extracted_data["all_products_count"] = len(all_products)
                task.extracted_data["products_found"] = 0
                task.extracted_data["budget"] = budget
                task.extracted_data["min_rating"] = req_rating
                cheapest = min(all_products, key=lambda x: x.get("price_num") or 1e12)
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.PARTIALLY_COMPLETED,
                    error=(
                        f"Found {len(all_products)} product(s) on {plat_name}, but 0 matched your filter "
                        f"(budget={budget}, min_rating={req_rating}). Cheapest available is '{cheapest['title']}' at {cheapest.get('price_text') or cheapest.get('price_num')}."
                    ),
                )

            products = filtered_products

            # In comparison mode: deduplicate distinct models & inspect EACH eligible product's ACTUAL product page
            # (up to req_count <= 5) using ONE reused inspection tab (max 2 Chrome tabs total -> low RAM on 8 GB laptop)!
            inspected_count = 0
            identity_mismatches = 0
            if not prepare_checkout and products:
                search_tab_id = _trim_extra_tabs(self.client, task, self.engine, keep=1)
                in_stock_pool = [p for p in products if p.get("in_stock", True)]
                oos_excluded += len(products) - len(in_stock_pool)
                inspect_pool = in_stock_pool or products

                verified_distinct: list[dict[str, Any]] = []
                used_models: set[str] = set()
                opened_inspect_tab = False
                max_candidates_to_try = min(len(inspect_pool), max(req_count * 2, 8))

                for p_cand in inspect_pool[:max_candidates_to_try]:
                    if len(verified_distinct) >= req_count:
                        break
                    if self.engine.is_cancelled():
                        return self.engine.stop_current_task("ULTRON STOP")
                    model_key = _base_product_model_key(str(p_cand.get("title") or ""))
                    if model_key and model_key in used_models:
                        continue

                    href = str(p_cand.get("href") or "").strip()
                    if not href.startswith("http"):
                        if href:
                            href = urljoin(obs.url, href)
                        else:
                            continue

                    if not opened_inspect_tab:
                        r_tab = self.client.tab_new(href, session=sess, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                        if not r_tab.ok:
                            continue
                        opened_inspect_tab = True
                    else:
                        r_nav = self.client.open(href, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                        if not r_nav.ok:
                            continue

                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.5, cancel_event=self.engine._cancel_event)
                    self.engine.interactions.scroll_verified(direction="down", px=650, session=sess, cancel_event=self.engine._cancel_event)
                    det = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine)
                    if not det:
                        continue
                    inspected_count += 1

                    # 1. Verify exact product identity across search card & opened product page!
                    ident = _verify_product_identity(p_cand, det)
                    if not ident["verified"]:
                        identity_mismatches += 1
                        log_browser_event("product_identity_mismatch", task_id=task.task_id, **ident)
                        continue

                    # 2. Strictly enforce budget against the ACTUAL product page displayed price!
                    live_price = det.get("price_num")
                    if budget is not None and isinstance(live_price, (int, float)) and live_price > budget:
                        budget_excluded += 1
                        continue

                    # 3. Exclude products whose live product page is Out of Stock!
                    if det.get("in_stock") is False:
                        oos_excluded += 1
                        continue

                    # 4. Build verified product record binding exact page title, price, specs, image, seller & URL
                    card_specs = list(p_cand.get("specs") or [])
                    page_specs = list(det.get("specs") or [])
                    structured = _parse_structured_product_specs(page_specs, card_specs)

                    p_verified = dict(p_cand)
                    if det.get("title"):
                        p_verified["title"] = det["title"]
                    if det.get("url"):
                        p_verified["href"] = det["url"]
                    if det.get("pid"):
                        p_verified["pid"] = det["pid"]
                    if isinstance(live_price, (int, float)):
                        p_verified["price_num"] = live_price
                    if det.get("price_text"):
                        p_verified["price_text"] = det["price_text"]
                    if det.get("rating"):
                        p_verified["rating"] = det["rating"]
                    if det.get("reviews_text") and (not p_verified.get("reviews_text") or "Reviews" in str(det["reviews_text"])):
                        p_verified["reviews_text"] = det["reviews_text"]
                    if det.get("product_image_url"):
                        p_verified["product_image_url"] = det["product_image_url"]
                    if page_specs:
                        p_verified["specs"] = page_specs
                    p_verified["structured_specs"] = structured
                    if det.get("seller"):
                        p_verified["seller"] = det["seller"]
                    if det.get("delivery"):
                        p_verified["delivery"] = det["delivery"]
                    if det.get("availability"):
                        p_verified["availability"] = det["availability"]
                        p_verified["in_stock"] = bool(det.get("in_stock", True))
                    if det.get("variants"):
                        p_verified["variants"] = [v.get("label") for v in det["variants"][:8] if isinstance(v, dict)]
                    p_verified["product_page_inspected"] = True
                    p_verified["identity_verification"] = ident
                    p_verified["atc_detected"] = bool(det.get("atc_detected"))
                    p_verified["atc_kind"] = det.get("atc_kind") or ""

                    verified_distinct.append(p_verified)
                    if model_key:
                        used_models.add(model_key)

                # Switch cleanly back to the search tab and close the temporary inspection tab to save RAM!
                if opened_inspect_tab:
                    _trim_extra_tabs(self.client, task, self.engine, keep=1, keep_tab_id=search_tab_id)

                if verified_distinct:
                    products = verified_distinct
                    task.note_step(
                        f"Inspected {inspected_count} product page(s); verified {len(products)} distinct eligible product(s)"
                    )

            task.extracted_data["platform"] = plat
            task.extracted_data["budget"] = budget
            task.extracted_data["tier_min_applied"] = tier_min_applied
            task.extracted_data["budget_tier_note"] = budget_tier_note
            task.extracted_data["min_rating"] = req_rating
            task.extracted_data["requested_count"] = req_count
            task.extracted_data["budget_excluded"] = budget_excluded
            task.extracted_data["rating_excluded"] = rating_excluded
            task.extracted_data["oos_excluded"] = oos_excluded
            task.extracted_data["identity_mismatches"] = identity_mismatches
            task.extracted_data["products_found"] = len(products)
            task.extracted_data["product_pages_inspected"] = inspected_count
            task.extracted_data["products"] = products[:8]
            task.note_step(f"Extracted {len(products)} matching product(s) on {plat_name}")

            if not products:
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.PARTIALLY_COMPLETED,
                    error=f"{plat_name} loaded, but no structured product cards matched (the site may require login/pincode or use a dynamic layout). Say 'continue' after updating the page or try another store.",
                )

            cmp_text = _build_product_comparison(products, query=clean_q, budget=budget, platform_name=plat_name, budget_note=budget_tier_note)
            task.extracted_data["comparison"] = cmp_text
            task.note_step("Compared verified product options")

            # Cache verified comparison results for follow-up voice "add that phone to cart" commands
            self._recent_comparisons[plat] = (time.monotonic(), [dict(p) for p in products[:8]])

            if not prepare_checkout:
                task.remaining_steps = []
                out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                out["message"] = cmp_text
                return out

            # Ambiguity-safe product resolution: NEVER guess when multiple products match!
            chosen, ambiguous_candidates = _match_product_candidate(select_product, products)

            if chosen is None:
                opts = [
                    f"{i+1}. {p['title']} — {p.get('price_text') or p.get('price_num')} "
                    f"(★ {p.get('rating') or 'N/A'}, {p.get('availability') or 'In Stock'})"
                    for i, p in enumerate(ambiguous_candidates)
                ]
                reason_prefix = (
                    f"'{clean_select or select_product}' matched multiple or unclear products on {plat_name}."
                    if select_product
                    else f"I found {len(products)} matching options on {plat_name}."
                )
                task.extracted_data["ambiguous_options"] = [p["title"] for p in ambiguous_candidates]
                task.remaining_steps = ["User selects exact product", "Inspect product page & authorize Add to Cart"]
                return self.engine.request_user_input(
                    task,
                    "product_selection",
                    f"{reason_prefix}\n" + "\n".join(opts) + "\nWhich exact product should I open and prepare for your cart?",
                    missing_fields=["selected_product"],
                    resume_cb=lambda u: self.run(
                        query=clean_q, site=plat, url=obs.url, max_budget=budget, min_rating=req_rating,
                        select_product=str((u or {}).get("selected_product") or (u or {}).get("product") or ""),
                        variant=str((u or {}).get("variant") or req_variant),
                        quantity=int((u or {}).get("quantity") or req_qty),
                        prepare_checkout=True, headed=headed, user_request=user_request,
                        _existing_task=task,
                    ),
                )

        # Open chosen individual product page visibly & extract full specs, seller, delivery, stock, variants & ATC
        prod_url = str(chosen.get("href") or "")
        if prod_url:
            if not prod_url.startswith("http"):
                prod_url = urljoin(obs.url, prod_url)
            r_p = self.client.open(prod_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_p.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Failed to open product page: {r_p.error}")
            obs = self.engine.observe_page(task)
            if obs.gate_type in ("login", "captcha"):
                return self.engine.login_checkpoints.save_and_pause(
                    task,
                    stage="product_page_login",
                    target_url=prod_url,
                    obs=obs,
                    state_payload={
                        "query": clean_q, "site": plat, "select_product": chosen["title"],
                        "variant": req_variant, "quantity": req_qty, "prepare_checkout": True,
                    },
                    resume_cb=lambda cp, u: self.run(
                        query=clean_q, site=plat, url=target_url, max_budget=budget, min_rating=req_rating,
                        select_product=chosen["title"],
                        variant=str((u or {}).get("variant") or req_variant),
                        quantity=int((u or {}).get("quantity") or req_qty),
                        prepare_checkout=True, headed=headed, user_request=user_request,
                        _existing_task=task,
                    ),
                )

        det = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine)
        if det:
            if det.get("specs"):
                chosen["specs"] = det["specs"]
            if det.get("seller"):
                chosen["seller"] = det["seller"]
            if det.get("delivery"):
                chosen["delivery"] = det["delivery"]
            if det.get("availability"):
                chosen["availability"] = det["availability"]
                chosen["in_stock"] = bool(det.get("in_stock", True))
            if det.get("price_text"):
                chosen["price_text"] = det["price_text"]
            if det.get("price_num") is not None:
                chosen["price_num"] = det["price_num"]
        task.note_step(f"Opened & inspected '{chosen['title'][:60]}' ({chosen.get('availability', 'In Stock')})")

        # Refuse out-of-stock products honestly!
        if not chosen.get("in_stock", True):
            task.extracted_data["out_of_stock"] = True
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.FAILED,
                error=f"'{chosen['title']}' is currently Out of Stock on {plat_name} and cannot be added to cart.",
            )

        # Select & VERIFY requested variants (color/size/RAM/storage), first checking if the
        # live opened product page ALREADY satisfies each requested variant token!
        variant_report: dict[str, Any] = {}
        if req_variant:
            v_tokens = [tok.strip() for tok in re.split(r"[,/|]+", req_variant) if tok.strip()]
            already_ok: list[str] = []
            need_select: list[str] = []
            for tok in v_tokens:
                if _token_already_satisfied_on_product_page(tok, chosen, det or {}, obs.url, obs.title):
                    already_ok.append(tok)
                else:
                    need_select.append(tok)

            if not need_select:
                variant_report = {
                    "all_verified": True,
                    "any_unavailable": False,
                    "already_matched_on_page": already_ok,
                    "results": [
                        {"token": t, "matched": t, "verified": True, "available": True, "method": "already_active_on_page"}
                        for t in already_ok
                    ],
                }
                task.extracted_data["variant_selection"] = variant_report
                task.note_step(f"Verified variant '{req_variant}' already active on opened product page")
            else:
                variant_report = _eval_js_dict(self.client, _build_select_variant_js(need_select), task=task, engine=self.engine)
                # Re-check opened page identity after click (Flipkart/Amazon swatches often navigate
                # or update page title/URL without exposing a `.selected` CSS class!)
                if variant_report and not variant_report.get("any_unavailable") and not variant_report.get("all_verified"):
                    time.sleep(0.35)
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.0, cancel_event=self.engine._cancel_event)
                    det_post = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine) or det
                    obs_post = self.engine.observe_page(task, wait_for_hydration=False)
                    fixed_results = []
                    all_now = True
                    for r_item in (variant_report.get("results") or []):
                        if isinstance(r_item, dict) and not r_item.get("verified") and r_item.get("reason") != "out_of_stock":
                            t_str = str(r_item.get("token") or "")
                            if _token_already_satisfied_on_product_page(t_str, chosen, det_post or {}, obs_post.url, obs_post.title):
                                r_item = dict(r_item)
                                r_item["verified"] = True
                                r_item["available"] = True
                                r_item["method"] = "verified_post_click_page_identity"
                        if isinstance(r_item, dict) and not r_item.get("verified"):
                            all_now = False
                        fixed_results.append(r_item)
                    variant_report["results"] = fixed_results
                    variant_report["all_verified"] = bool(fixed_results and all_now)
                    det = det_post
                    obs = obs_post

                if already_ok and isinstance(variant_report, dict):
                    variant_report["already_matched_on_page"] = already_ok
                task.extracted_data["variant_selection"] = variant_report
                if variant_report.get("any_unavailable") or not variant_report.get("all_verified"):
                    avail_vars = [v.get("label") for v in (det.get("variants") or []) if isinstance(v, dict) and v.get("available")]
                    return self.engine.request_user_input(
                        task,
                        "variant_selection",
                        f"Requested variant '{req_variant}' could not be verified or is unavailable on {plat_name}. "
                        + (f"Available options: {', '.join(avail_vars)}. " if avail_vars else "")
                        + "Which variant would you like instead?",
                        missing_fields=["variant"],
                        resume_cb=lambda u: self.run(
                            query=clean_q, site=plat, url=target_url, max_budget=budget, min_rating=req_rating,
                            select_product=chosen["title"],
                            variant=str((u or {}).get("variant") or ""),
                            quantity=int((u or {}).get("quantity") or req_qty),
                            prepare_checkout=True, headed=headed, user_request=user_request,
                            _existing_task=task,
                        ),
                    )
                task.note_step(f"Selected & verified variant '{req_variant}'")
                # Re-read product detail in case variant changed price/stock/ATC selector
                det = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine) or det
                if det.get("price_text"):
                    chosen["price_text"] = det["price_text"]
                if det.get("price_num") is not None:
                    chosen["price_num"] = det["price_num"]

        # Set & verify quantity on product page if control exists (else verified & adjusted in cart post-ATC)
        qty_report: dict[str, Any] = {}
        if req_qty > 1:
            qty_report = _eval_js_dict(self.client, _build_set_quantity_js(req_qty), task=task, engine=self.engine)
            task.extracted_data["product_page_qty"] = qty_report
            if qty_report.get("verified"):
                task.note_step(f"Set & verified product quantity={req_qty} via {qty_report.get('method')}")

        # Re-read fresh ATC detection (normal text OR icon-based button)
        det = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine) or det
        atc_kind = str(det.get("atc_kind") or "")
        atc_found = bool(det.get("atc_detected"))
        if not atc_found:
            obs_atc = self.engine.observe_page(task, wait_for_hydration=False)
            ref_atc = self.engine.find_ref_by_keywords(
                obs_atc.refs,
                keywords=("add to cart", "add to bag", "add to basket"),
                exclude_keywords=("buy now", "pay", "place order", "checkout"),
            )
            if ref_atc:
                atc_found = True
                atc_kind = "accessibility_ref"
        task.extracted_data["atc_identification"] = {
            "found": atc_found,
            "kind": atc_kind or "visual_fallback_ready",
            "label": det.get("atc_label") or "",
            "selector": det.get("atc_selector") or "",
        }

        # Consequential idempotency key (Phase 2) — prevents accidental double Add-to-Cart!
        idem_key = f"ecom_atc:{plat}:{_norm_key(chosen['title'])}:{_norm_key(req_variant)}:{req_qty}"
        task.extracted_data["idempotency_key"] = idem_key
        ok_idem, idem_reason = self.engine.check_consequential_idempotency(idem_key)
        if not ok_idem:
            task.extracted_data["duplicate_blocked"] = True
            task.note_step(f"Duplicate prevented ({idem_reason})")
            task.remaining_steps = ["Review cart & complete checkout/payment directly in Chrome"]
            out_dup = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_dup["duplicate_blocked"] = True
            out_dup["message"] = f"Duplicate Add-to-Cart prevented: '{chosen['title']}' (qty {req_qty}) was already added and verified in your cart."
            return out_dup

        est_total = (
            f"₹{int(chosen['price_num'] * req_qty):,}"
            if isinstance(chosen.get("price_num"), (int, float))
            else (chosen.get("price_text") or "See cart")
        )
        review = {
            "Platform": plat_name,
            "Item": chosen["title"],
            "Variant": req_variant or "Default",
            "Quantity": req_qty,
            "Unit Price": chosen.get("price_text") or str(chosen.get("price_num") or "Check page"),
            "Estimated Subtotal": est_total,
            "Availability": chosen.get("availability") or "In Stock",
            "Seller": chosen.get("seller") or "See product page",
            "Delivery": chosen.get("delivery") or "See product page",
            "Key Specs": "; ".join((chosen.get("specs") or [])[:4]) or "See product page",
            "Add-to-Cart Control": atc_kind or "visual_fallback_ready",
            "URL": obs.url,
            "Safety Boundary": "ULTRON will ONLY add to cart & verify cart contents — NEVER checkout, place order, or pay.",
        }

        def _do_add_to_cart_verified() -> dict[str, Any]:
            # Phase 2 idempotency re-check right before consequential execution
            ok_i, why_i = self.engine.check_consequential_idempotency(idem_key)
            if not ok_i:
                task.extracted_data["duplicate_blocked"] = True
                out_d = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                out_d["duplicate_blocked"] = True
                out_d["message"] = why_i
                return out_d

            clicked, click_kind, click_detail, rec_meta = self._click_add_to_cart_with_recovery(
                task=task, sess=sess, det_info=det
            )
            task.extracted_data["atc_click"] = {
                "clicked": clicked,
                "kind": click_kind,
                "detail": click_detail,
                "recovery": rec_meta,
            }
            if not clicked:
                return self.engine.request_user_input(
                    task,
                    "manual_cart_action",
                    f"Could not reliably click Add to Cart on {plat_name} ({click_detail}). The product page is open in Chrome — please click Add to Cart directly and say 'continue'.",
                )

            time.sleep(0.25)
            obs_after = self.engine.observe_page(task, wait_for_hydration=False)
            if obs_after.gate_type in ("login", "captcha"):
                return self.engine.login_checkpoints.save_and_pause(
                    task,
                    stage="post_atc_login",
                    target_url=prod_url or obs.url,
                    obs=obs_after,
                    state_payload={"item": chosen["title"], "variant": req_variant, "quantity": req_qty},
                    resume_cb=lambda _cp, _u: _do_add_to_cart_verified(),
                )
            if obs_after.gate_type == "payment":
                return self.engine.request_user_input(
                    task,
                    "payment",
                    "Reached a payment/checkout screen — ULTRON stopped immediately. Please complete payment directly in Chrome.",
                )

            # Detect Flipkart 2026 guest NativeBridge/login toast before cart check
            r_nb = self.client.eval_js(
                "(() => { const t = (document.body?.innerText || '').slice(0, 4000); "
                "return /add\\s+to\\s+cart\\s+failed|nativebridge\\s+error|missing\\s+cart\\s+items|login\\s+to\\s+see\\s+the\\s+items/i.test(t); })()",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            if r_nb.ok and r_nb.data.get("result") is True:
                obs_login = PageObservation(
                    ok=True,
                    url=obs_after.url or prod_url or obs.url,
                    title=obs_after.title or f"{plat_name} Login Required",
                    gate_type="login",
                    gate_message=f"{plat_name} requires you to log in before adding items to cart. Please log in directly in the visible Chrome window, then tell me 'login done'.",
                )
                return self.engine.login_checkpoints.save_and_pause(
                    task,
                    stage="post_atc_login",
                    target_url=prod_url or obs.url,
                    obs=obs_login,
                    state_payload={"item": chosen["title"], "variant": req_variant, "quantity": req_qty},
                    resume_cb=lambda _cp, _u: _do_add_to_cart_verified(),
                )

            # NEVER claim success from click alone: objectively verify ACTUAL DOM cart contents & quantity!
            cart_info, match = self._inspect_and_verify_cart(
                task=task,
                sess=sess,
                plat=plat,
                expected_title=chosen["title"],
                expected_qty=req_qty,
                expected_variant=req_variant,
            )

            # If cart page itself asks the user to sign in (e.g. Flipkart 'Missing Cart items? Login'), pause cleanly for Login Handoff!
            if not match["verified"]:
                r_clg = self.client.eval_js(
                    "(() => { const t = (document.body?.innerText || '').slice(0, 3500); "
                    "return /missing\\s+cart\\s+items|login\\s+to\\s+see\\s+the\\s+items|sign\\s+in\\s+to\\s+view\\s+your\\s+cart/i.test(t); })()",
                    session=sess,
                    cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1
                if r_clg.ok and r_clg.data.get("result") is True:
                    obs_clg = PageObservation(
                        ok=True,
                        url=str(cart_info.get("url") or task.current_url or ""),
                        title=f"{plat_name} Login Required",
                        gate_type="login",
                        gate_message=f"{plat_name} requires you to log in to add items to your cart. Please log in directly in Chrome and tell me 'login done'.",
                    )
                    return self.engine.login_checkpoints.save_and_pause(
                        task,
                        stage="cart_login_required",
                        target_url=prod_url or obs.url,
                        obs=obs_clg,
                        state_payload={"item": chosen["title"], "variant": req_variant, "quantity": req_qty},
                        resume_cb=lambda _cp, _u: _do_add_to_cart_verified(),
                    )

            # Failed-action recovery: if click appeared to succeed but cart did NOT update,
            # return to product page FIRST (checking live URL), dismiss safe modals, & retry ONCE!
            if not match["verified"]:
                live_url_now = str(cart_info.get("url") or task.current_url or "")
                if prod_url and live_url_now.rstrip("/") != prod_url.rstrip("/"):
                    self.client.open(prod_url, session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.5, cancel_event=self.engine._cancel_event)
                    task.current_url = prod_url
                dm2 = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += dm2.cli_commands
                fresh_det2 = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine)
                if req_variant:
                    _eval_js_dict(self.client, _build_select_variant_js([t.strip() for t in re.split(r"[,/|]+", req_variant) if t.strip()]), task=task, engine=self.engine)
                if req_qty > 1:
                    _eval_js_dict(self.client, _build_set_quantity_js(req_qty), task=task, engine=self.engine)
                clicked2, click_kind2, click_detail2, rec_meta2 = self._click_add_to_cart_with_recovery(
                    task=task, sess=sess, det_info=fresh_det2 or det
                )
                task.extracted_data["atc_recovery_retry"] = {
                    "dismissed_modals": int((dm2.postcondition or {}).get("dismissed_count") or 0),
                    "clicked": clicked2,
                    "kind": click_kind2,
                    "detail": click_detail2,
                    "recovery": rec_meta2,
                }
                if clicked2:
                    time.sleep(0.25)
                    cart_info, match = self._inspect_and_verify_cart(
                        task=task,
                        sess=sess,
                        plat=plat,
                        expected_title=chosen["title"],
                        expected_qty=req_qty,
                        expected_variant=req_variant,
                    )

            task.extracted_data["cart_verification"] = {
                "verified": match["verified"],
                "item_found": match["item_found"],
                "qty_matched": match["qty_matched"],
                "variant_matched": match["variant_matched"],
                "actual_qty": match.get("actual_qty"),
                "expected_qty": req_qty,
                "reason": match["reason"],
                "cart_items": cart_info.get("items") or [],
                "total_quantity": cart_info.get("total_quantity", 0),
                "subtotal": cart_info.get("subtotal") or "",
                "delivery_charge": cart_info.get("delivery_charge") or "",
                "grand_total": cart_info.get("grand_total") or "",
                "checkout_buttons_untouched": cart_info.get("checkout_buttons_present") or [],
                "checkout_stopped_safely": True,
            }

            if not match["verified"]:
                log_browser_event("cart_verification_failed", task_id=task.task_id, platform=plat, reason=match["reason"])
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.FAILED,
                    error=f"Add-to-Cart click could NOT be verified in actual cart: {match['reason']}",
                )

            # Mark idempotency ONLY after objective cart verification succeeded!
            self.engine.mark_consequential_executed(idem_key)
            task.extracted_data["cart_action_verified"] = True
            task.note_step(
                f"Verified cart: '{chosen['title'][:50]}' qty={match.get('actual_qty')} "
                f"(subtotal={cart_info.get('subtotal') or cart_info.get('grand_total') or est_total}). Stopped before checkout/payment."
            )
            task.remaining_steps = ["User reviews cart & completes checkout/payment directly in Chrome"]
            out_ok = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_ok["message"] = (
                f"Verified in {plat_name} cart: {chosen['title']} "
                f"(variant: {req_variant or 'Default'}, qty: {match.get('actual_qty')}, "
                f"total: {cart_info.get('grand_total') or cart_info.get('subtotal') or est_total}). "
                "Stopped safely before checkout and payment — please complete checkout directly in Chrome."
            )
            return out_ok

        task.remaining_steps = [
            "User authorizes Add to Cart",
            "Verify cart contents & quantity",
            "User completes checkout & payment directly in Chrome",
        ]
        return self.engine.request_user_authorization(
            task,
            category="shopping_add_to_cart",
            title=f"Add to Cart ({plat_name}): {chosen['title'][:45]}",
            review_summary=review,
            on_approve=_do_add_to_cart_verified,
        )


# ── B. Train Booking Workflow ────────────────────────────────────────────────

def _build_train_comparison(
    trains: list[dict[str, Any]],
    *,
    source: str,
    destination: str,
    journey_date: str,
    travel_class: str,
) -> str:
    cls_u = (travel_class or "").strip().upper()
    hdr = f"Verified Trains: {source} → {destination}" + (f" on {journey_date}" if journey_date else "") + (f" (Class: {cls_u})" if cls_u else "")
    lines = [hdr + ":"]
    for i, t in enumerate(trains[:8], start=1):
        t_num = str(t.get("train_number") or "").strip()
        t_name = str(t.get("train_name") or "").strip()
        disp = t_name if (t_num and t_name.startswith(t_num)) else f"{t_num} {t_name}".strip()
        sched = f"{t.get('departure') or '?'} → {t.get('arrival') or '?'}" + (f" ({t['duration']})" if t.get("duration") else "")
        cls_det = (t.get("class_details") or {}).get(cls_u) if cls_u else None
        if cls_u and cls_det:
            avl = cls_det.get("availability") or "Not shown"
            fare = cls_det.get("fare") or t.get("fare") or "Not shown"
            cls_str = f"{cls_u}: {avl}, {fare}"
        elif cls_u and cls_u not in (t.get("classes") or []):
            cls_str = f"{cls_u}: Not offered on this train (classes: {', '.join(t.get('classes') or ['N/A'])})"
        else:
            avl = t.get("availability") or "Check class tab"
            fare = t.get("fare") or "Not shown"
            cls_str = f"Classes: {', '.join(t.get('classes') or ['N/A'])} | Avail: {avl} | Fare: {fare}"
        lines.append(f"{i}. {disp} | {sched} | {cls_str}")
    return "\n".join(lines)


class TrainWorkflow:
    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client
        self.forms = get_browser_form_engine()

    def _collect_trains_with_scroll(self, *, task: BrowserTaskState, sess: str, max_scrolls: int = 2) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Extract visible trains, then scroll down to capture additional below-the-fold/lazy trains."""
        merged: dict[str, dict[str, Any]] = {}
        scroll_deltas: list[int] = []

        def _absorb() -> int:
            added = 0
            for item in _extract_js_list(self.client, _EXTRACT_TRAINS_JS, task=task, engine=self.engine):
                if not isinstance(item, dict):
                    continue
                k = str(item.get("train_number") or item.get("train_name") or "").strip().lower()
                if not k:
                    continue
                if k not in merged:
                    merged[k] = item
                    added += 1
                else:
                    # Merge newly visible class_details / fare / availability
                    merged[k].setdefault("class_details", {}).update(item.get("class_details") or {})
                    for fld in ("availability", "fare", "duration", "card_selector"):
                        if item.get(fld) and not merged[k].get(fld):
                            merged[k][fld] = item[fld]
            return added

        _absorb()
        for _ in range(max_scrolls):
            if self.engine.is_cancelled():
                break
            sc = self.engine.interactions.scroll_verified(direction="down", px=750, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += sc.cli_commands
            delta = int((sc.postcondition or {}).get("delta") or 0)
            if sc.verified and delta > 0:
                scroll_deltas.append(delta)
                time.sleep(0.25)
                _absorb()
            else:
                break
        if scroll_deltas:
            self.engine.interactions.scroll_verified(direction="up", px=sum(scroll_deltas), session=sess, cancel_event=self.engine._cancel_event)
        return list(merged.values()), {"passes": len(scroll_deltas), "deltas": scroll_deltas, "total_delta_px": sum(scroll_deltas)}

    def run(
        self,
        *,
        source: str,
        destination: str,
        journey_date: str = "",
        travel_class: str = "",
        selected_train: str = "",
        passengers: Optional[dict[str, Any]] = None,
        prepare_booking: bool = False,
        url: str = "",
        headed: bool = True,
        user_request: str = "",
        _existing_task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        target_url = url or "https://www.irctc.co.in/nget/train-search"
        cls_u = (travel_class or "").strip().upper()
        task = _existing_task or self.engine.start_task(
            user_request or f"Train search {source} to {destination} on {journey_date or 'requested date'}",
            workflow="train_booking",
            website=target_url,
            session_name=sess,
            remaining_steps=[
                "Open train portal & enter route/date",
                "Scroll & extract train schedules, classes, fares & availability",
                "Inspect requested class availability & compare options",
            ] + (["Collect passenger details & authorize booking handoff (stop before payment)"] if prepare_booking else []),
        )

        cur_clean = (task.current_url or "").split("#")[0].rstrip("/")
        tgt_clean = target_url.split("#")[0].rstrip("/")
        if _existing_task is not None and cur_clean and cur_clean == tgt_clean:
            obs = self.engine.observe_page(task, wait_for_hydration=False)
        else:
            r_open = self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_open.cancelled:
                return self.engine.stop_current_task("ULTRON STOP")
            if not r_open.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_open.error)
            obs = self.engine.observe_page(task)
            task.note_step(f"Opened {obs.title or target_url}")

        # Respect IRCTC / site login & CAPTCHA strictly via Phase 2 LoginCheckpointManager — NEVER bypass!
        if obs.gate_type in ("captcha", "login"):
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage="train_portal_login",
                target_url=target_url,
                obs=obs,
                state_payload={
                    "source": source, "destination": destination, "journey_date": journey_date,
                    "travel_class": cls_u, "selected_train": selected_train, "prepare_booking": prepare_booking,
                },
                resume_cb=lambda cp, u: self.run(
                    source=source, destination=destination, journey_date=journey_date,
                    travel_class=cls_u,
                    selected_train=str((u or {}).get("Train Number") or (u or {}).get("selected_train") or selected_train),
                    passengers={**(passengers or {}), **(u or {})} if (passengers or u) else None,
                    prepare_booking=prepare_booking, url=cp.target_url, headed=headed,
                    user_request=user_request, _existing_task=task,
                ),
            )

        # Dismiss safe informational popups (cookie/Aadhaar/promo — NEVER login/CAPTCHA!)
        dm_tr = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += dm_tr.cli_commands

        # IRCTC-specific search flow vs generic portal search form (only fill if results aren't already visible)
        pre_trains = _extract_js_list(self.client, _EXTRACT_TRAINS_JS, task=task, engine=self.engine)
        if not pre_trains and "irctc.co.in" in (obs.url or "").lower():
            self.client.eval_js(
                "(() => { const b = Array.from(document.querySelectorAll('button')).find(x => x.offsetParent !== null && /^(english|ok)$/i.test((x.innerText||'').trim())); if (b) b.click(); return !!b; })()",
                session=sess, cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            time.sleep(0.6)
            pick_station_js = (
                "(() => {"
                " const items = Array.from(document.querySelectorAll('li.ui-autocomplete-list-item, .ui-autocomplete-items li, [role=\"option\"]'));"
                " const real = items.find(li => /\\s-\\s[A-Z]{2,5}\\b/.test(li.innerText || '') && !/----/.test(li.innerText || ''));"
                " if (real) { real.click(); return real.innerText.trim().split('\\n')[0]; }"
                " return '';"
                "})()"
            )
            for css_in, val in (("#origin", source), ("#destination", destination)):
                if not val:
                    continue
                self.client.click(css_in, session=sess, cancel_event=self.engine._cancel_event)
                self.client.type_text(css_in, val, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 2
                time.sleep(1.0)
                self.client.eval_js(pick_station_js, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                time.sleep(0.3)

            if journey_date:
                from datetime import datetime as _dt
                dm = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", journey_date.strip())
                ir_date = f"{dm.group(3)}/{dm.group(2)}/{dm.group(1)}" if dm else journey_date.strip()
                r_def = self.client.eval_js("document.querySelector('#jDate')?.value || ''", session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                def_val = str((r_def.data or {}).get("result") or "").strip()
                use_requested = True
                try:
                    req_d = _dt.strptime(ir_date, "%d/%m/%Y").date()
                    if def_val:
                        srv_d = _dt.strptime(def_val, "%d/%m/%Y").date()
                        delta_days = (req_d - srv_d).days
                        if delta_days < 0 or delta_days > 60:
                            use_requested = False
                            task.extracted_data["date_note"] = f"Requested date {ir_date} is outside IRCTC's 60-day window from server date {def_val}; searched using {def_val}."
                except Exception:
                    pass
                if use_requested and ir_date != def_val:
                    self.client.fill("#jDate", ir_date, session=sess, cancel_event=self.engine._cancel_event)
                    self.client.press("Escape", session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 2

            r_srch = self.client.click("button.search_btn", session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_srch.ok:
                time.sleep(4.0)
                obs = self.engine.observe_page(task)
                task.note_step(f"Searched IRCTC trains {source} → {destination}")
        elif not pre_trains:
            for label_kws, val in (
                (("from", "source", "origin"), source),
                (("to", "destination"), destination),
                (("date", "journey date"), journey_date),
            ):
                if not val:
                    continue
                m = self.engine.find_ref_by_keywords(obs.refs, roles=("textbox", "combobox", "searchbox"), keywords=label_kws)
                if m:
                    self.client.fill(m[0], val, session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
            if cls_u:
                mc = self.engine.find_ref_by_keywords(obs.refs, roles=("combobox", "listbox"), keywords=("class", "coach"))
                if mc:
                    self.client.select(mc[0], cls_u, by="label", session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
            btn_s = self.engine.find_ref_by_keywords(obs.refs, roles=("button",), keywords=("search", "find trains", "check availability"))
            if btn_s:
                self.client.click(btn_s[0], session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.0, cancel_event=self.engine._cancel_event)
                obs = self.engine.observe_page(task, wait_for_hydration=False)
                task.note_step(f"Searched trains {source} → {destination}")

        if obs.gate_type in ("captcha", "login"):
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage="train_post_search_login",
                target_url=obs.url,
                obs=obs,
                state_payload={"source": source, "destination": destination, "journey_date": journey_date, "travel_class": cls_u},
            )

        # Scroll through additional results & capture ALL trains!
        trains, scroll_info = self._collect_trains_with_scroll(task=task, sess=sess, max_scrolls=2)
        task.extracted_data["results_scroll"] = scroll_info

        # Inspect requested class availability by clicking class tabs on up to 4 trains!
        class_inspected_count = 0
        if cls_u and trains:
            for tr in trains[:4]:
                if self.engine.is_cancelled():
                    return self.engine.stop_current_task("ULTRON STOP")
                cd = (tr.get("class_details") or {}).get(cls_u)
                if cd and cd.get("availability") and cd.get("fare"):
                    class_inspected_count += 1
                    continue
                csel = str(tr.get("card_selector") or "")
                if not csel:
                    continue
                clk = _eval_js_dict(self.client, _build_click_train_class_js(csel, cls_u), task=task, engine=self.engine)
                if clk.get("ok"):
                    tr.setdefault("class_details", {})[cls_u] = {
                        "availability": clk.get("availability") or "Not shown",
                        "fare": clk.get("fare") or tr.get("fare") or "Not shown",
                        "selected": True,
                    }
                    if clk.get("availability"):
                        tr["availability"] = clk["availability"]
                    if clk.get("fare"):
                        tr["fare"] = clk["fare"]
                    class_inspected_count += 1
                elif clk.get("class_offered") is False:
                    tr.setdefault("class_details", {})[cls_u] = {"availability": "Class not offered", "fare": "N/A", "selected": False}
            if class_inspected_count:
                task.note_step(f"Inspected '{cls_u}' class availability across {class_inspected_count} train(s)")

        task.extracted_data["route"] = {"source": source, "destination": destination, "date": journey_date, "class": cls_u}
        task.extracted_data["trains_found"] = len(trains)
        task.extracted_data["class_inspected_count"] = class_inspected_count
        task.extracted_data["trains"] = trains[:12]
        task.note_step(f"Extracted {len(trains)} train option(s) (scrolled {scroll_info['total_delta_px']}px)")

        if not trains:
            r_err = self.client.eval_js(
                "(() => { const m = (document.body.innerText || '').match(/(?:Error!\\s*[^\\n]{5,180}|Currently services are not available[^\\n]{5,180}|Invalid journey date[^\\n]{0,80}|No trains found[^\\n]{0,80})/i); return m ? m[0].replace(/\\s+/g, ' ').trim() : ''; })()",
                session=sess, cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            site_err = str((r_err.data or {}).get("result") or "").strip() if r_err.ok else ""
            err_msg = (
                f"Train portal reported: {site_err}"
                if site_err
                else "Train portal is open, but structured train listings were not directly readable (the site may require station confirmation or login). You can complete it in Chrome and say 'continue'."
            )
            return self.engine.finish_task(task, BrowserTaskStatus.PARTIALLY_COMPLETED, error=err_msg)

        cmp_text = _build_train_comparison(trains, source=source, destination=destination, journey_date=journey_date, travel_class=cls_u)
        task.extracted_data["comparison"] = cmp_text

        if not prepare_booking:
            task.remaining_steps = []
            out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out["message"] = cmp_text
            return out

        # Booking preparation: NEVER invent passenger info or guess train when multiple options exist!
        want_train = str(selected_train or (passengers or {}).get("Train Number") or (passengers or {}).get("train_number") or "").strip()
        chosen_train: Optional[dict[str, Any]] = None
        if want_train:
            wt_low = want_train.lower()
            matches = [t for t in trains if wt_low in str(t.get("train_number") or "").lower() or wt_low in str(t.get("train_name") or "").lower()]
            if len(matches) == 1:
                chosen_train = matches[0]
        elif len(trains) == 1:
            chosen_train = trains[0]

        has_pax = bool(passengers and (passengers.get("Passenger Name") or passengers.get("name")))
        if not has_pax or chosen_train is None:
            missing_f = []
            if not has_pax:
                missing_f.extend(["Passenger Name", "Age", "Gender"])
            if chosen_train is None:
                missing_f.append("Train Number")
            task.remaining_steps = ["Provide passenger details & exact train selection", "Review fare & authorize booking handoff"]
            return self.engine.request_user_input(
                task,
                "passenger_details",
                f"{cmp_text}\nPlease provide missing details ({', '.join(missing_f)}) before I prepare booking review.",
                missing_fields=missing_f,
                resume_cb=lambda u: self.run(
                    source=source, destination=destination, journey_date=journey_date,
                    travel_class=cls_u,
                    selected_train=str((u or {}).get("Train Number") or (u or {}).get("train_number") or (u or {}).get("selected_train") or want_train),
                    passengers={**(passengers or {}), **(u or {})},
                    prepare_booking=True, url=obs.url, headed=headed,
                    user_request=user_request, _existing_task=task,
                ),
            )

        t_num = str(chosen_train.get("train_number") or "").strip()
        t_name = str(chosen_train.get("train_name") or "").strip()
        t_disp = t_name if (t_num and t_name.startswith(t_num)) else f"{t_num} {t_name}".strip()
        cls_det = (chosen_train.get("class_details") or {}).get(cls_u) if cls_u else None
        eff_avail = (cls_det or {}).get("availability") or chosen_train.get("availability") or "Not shown on page"
        eff_fare = (cls_det or {}).get("fare") or chosen_train.get("fare") or "Not shown on page"

        idem_key = f"train_book_handoff:{_norm_key(t_num or t_name)}:{_norm_key(journey_date)}:{_norm_key(cls_u)}"
        task.extracted_data["idempotency_key"] = idem_key
        ok_idem, idem_why = self.engine.check_consequential_idempotency(idem_key)
        if not ok_idem:
            task.extracted_data["duplicate_blocked"] = True
            out_dup = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_dup["duplicate_blocked"] = True
            out_dup["message"] = idem_why
            return out_dup

        review = {
            "Train": t_disp,
            "Route": f"{source} → {destination}",
            "Schedule": f"{chosen_train.get('departure') or '?'} → {chosen_train.get('arrival') or '?'}" + (f" ({chosen_train['duration']})" if chosen_train.get("duration") else ""),
            "Date": journey_date or "As selected",
            "Class": cls_u or ", ".join(chosen_train.get("classes") or []) or "Check page",
            "Availability": eff_avail,
            "Fare": eff_fare,
            "Passenger": str(passengers.get("Passenger Name") or passengers.get("name") or "Provided"),
            "URL": obs.url,
            "Safety Boundary": "ULTRON stops strictly BEFORE final booking & payment. You complete IRCTC login, CAPTCHA, and payment directly in Chrome.",
        }

        def _handoff_train_booking() -> dict[str, Any]:
            # Safe non-payment class selection ONLY — NEVER click Pay / Confirm Booking!
            acted = ""
            if cls_u and chosen_train.get("card_selector"):
                clk = _eval_js_dict(self.client, _build_click_train_class_js(str(chosen_train["card_selector"]), cls_u), task=task, engine=self.engine)
                if clk.get("ok"):
                    acted = f"Selected class '{cls_u}' on {t_disp} ({clk.get('availability') or eff_avail}, {clk.get('fare') or eff_fare}). "
                    task.note_step(acted.strip())
            self.engine.mark_consequential_executed(idem_key)
            task.extracted_data["booking_stopped_safely"] = True
            task.remaining_steps = ["User completes IRCTC login/CAPTCHA, passenger entry & payment directly in Chrome"]
            # NEVER fake COMPLETED_AND_VERIFIED for an unbooked train ticket!
            return self.engine.request_user_input(
                task,
                "train_booking_handoff",
                f"{acted}Stopped safely before booking commitment & payment for {t_disp}. Please complete login, CAPTCHA, passenger verification, and payment directly in Chrome.",
            )

        task.remaining_steps = ["User authorizes train booking handoff", "User completes CAPTCHA/OTP/payment in Chrome"]
        return self.engine.request_user_authorization(
            task,
            category="train_booking",
            title=f"Train Booking Review: {t_disp[:42]}",
            review_summary=review,
            on_approve=_handoff_train_booking,
        )


# ── C. Flight Booking Workflow ───────────────────────────────────────────────

def _build_flight_comparison(
    flights: list[dict[str, Any]],
    *,
    origin: str,
    destination: str,
    departure_date: str,
    cabin: str,
    missing_summary: list[str],
) -> str:
    hdr = f"Verified Flights: {origin} → {destination}" + (f" on {departure_date}" if departure_date else "") + f" ({cabin})"
    lines = [hdr + ":"]
    priced = [f for f in flights if isinstance(f.get("fare_num"), (int, float))]
    timed = [f for f in flights if isinstance(f.get("duration_mins"), int) and f["duration_mins"] > 0]
    if priced:
        cheapest = min(priced, key=lambda x: x["fare_num"])
        lines.append(f"• Cheapest: {cheapest['airline']} ({cheapest['departure']}→{cheapest['arrival']}, {cheapest['fare']})")
    if timed:
        fastest = min(timed, key=lambda x: x["duration_mins"])
        lines.append(f"• Fastest: {fastest['airline']} ({fastest['duration']}, {fastest.get('stops') or 'stops N/A'}, {fastest.get('fare') or 'fare N/A'})")
    for i, f in enumerate(flights[:8], start=1):
        fn = f" [{f['flight_number']}]" if f.get("flight_number") else ""
        bag = f.get("baggage_conditions") or "Baggage NOT shown on page"
        ref = f.get("refund_policy") or "Refund policy NOT shown"
        lines.append(
            f"{i}. {f['airline']}{fn} | {f.get('departure') or '?'}→{f.get('arrival') or '?'} "
            f"({f.get('duration') or 'duration N/A'}, {f.get('stops') or 'stops N/A'}) | "
            f"Fare: {f.get('fare') or 'Not shown'} | {bag} | {ref}"
        )
    if missing_summary:
        lines.append("Missing / Unavailable on webpage (never invented): " + "; ".join(missing_summary))
    return "\n".join(lines)


class FlightWorkflow:
    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client

    def _collect_flights_with_scroll(self, *, task: BrowserTaskState, sess: str, max_scrolls: int = 2) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        scroll_deltas: list[int] = []

        def _absorb() -> None:
            for item in _extract_js_list(self.client, _EXTRACT_FLIGHTS_JS, task=task, engine=self.engine):
                if not isinstance(item, dict):
                    continue
                k = f"{item.get('airline','')}|{item.get('departure','')}|{item.get('arrival','')}|{item.get('fare','')}".lower()
                if k not in merged:
                    merged[k] = item

        _absorb()
        for _ in range(max_scrolls):
            if self.engine.is_cancelled():
                break
            sc = self.engine.interactions.scroll_verified(direction="down", px=750, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += sc.cli_commands
            delta = int((sc.postcondition or {}).get("delta") or 0)
            if sc.verified and delta > 0:
                scroll_deltas.append(delta)
                time.sleep(0.25)
                _absorb()
            else:
                break
        if scroll_deltas:
            self.engine.interactions.scroll_verified(direction="up", px=sum(scroll_deltas), session=sess, cancel_event=self.engine._cancel_event)
        return list(merged.values()), {"passes": len(scroll_deltas), "deltas": scroll_deltas, "total_delta_px": sum(scroll_deltas)}

    def run(
        self,
        *,
        origin: str,
        destination: str,
        departure_date: str = "",
        return_date: str = "",
        cabin: str = "Economy",
        max_budget: Optional[float] = None,
        selected_flight: str = "",
        passengers: Optional[dict[str, Any]] = None,
        prepare_booking: bool = False,
        url: str = "",
        headed: bool = True,
        user_request: str = "",
        _existing_task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        q_str = f"Flights from {origin} to {destination}" + (f" on {departure_date}" if departure_date else "")
        target_url = url or f"https://www.google.com/travel/flights?q={quote_plus(q_str)}"
        task = _existing_task or self.engine.start_task(
            user_request or q_str,
            workflow="flight_booking",
            website=target_url,
            session_name=sess,
            remaining_steps=[
                "Open flight search portal",
                "Scroll & extract airlines, schedules, fares, baggage & missing info",
                "Compare best flight options",
            ] + (["Review final price/conditions & authorize booking handoff (stop before payment)"] if prepare_booking else []),
        )

        cur_clean = (task.current_url or "").split("#")[0].rstrip("/")
        tgt_clean = target_url.split("#")[0].rstrip("/")
        if _existing_task is not None and cur_clean and cur_clean == tgt_clean:
            obs = self.engine.observe_page(task, wait_for_hydration=False)
        else:
            r_open = self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_open.cancelled:
                return self.engine.stop_current_task("ULTRON STOP")
            if not r_open.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_open.error)
            obs = self.engine.observe_page(task)
            task.note_step(f"Opened {obs.title or target_url}")

        if obs.gate_type in ("captcha", "login"):
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage="flight_search_login",
                target_url=target_url,
                obs=obs,
                state_payload={"origin": origin, "destination": destination, "departure_date": departure_date, "cabin": cabin},
                resume_cb=lambda cp, u: self.run(
                    origin=origin, destination=destination, departure_date=departure_date,
                    return_date=return_date, cabin=cabin, max_budget=max_budget,
                    selected_flight=str((u or {}).get("Selected Airline/Flight") or selected_flight),
                    passengers={**(passengers or {}), **(u or {})} if (passengers or u) else None,
                    prepare_booking=prepare_booking, url=cp.target_url, headed=headed,
                    user_request=user_request, _existing_task=task,
                ),
            )

        dm_fl = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += dm_fl.cli_commands

        flights, scroll_info = self._collect_flights_with_scroll(task=task, sess=sess, max_scrolls=2)
        task.extracted_data["results_scroll"] = scroll_info

        # Expand up to 2 flight details drawers when baggage/refund info is not shown by default
        expanded_count = 0
        for fl in flights[:2]:
            if fl.get("has_details_toggle") and (not fl.get("baggage_conditions") or not fl.get("refund_policy")):
                exp = _eval_js_dict(self.client, _build_expand_flight_details_js(str(fl["card_selector"])), task=task, engine=self.engine)
                if exp.get("ok"):
                    expanded_count += 1
                    if exp.get("baggage_conditions"):
                        fl["baggage_conditions"] = exp["baggage_conditions"]
                        fl["missing_fields"] = [m for m in (fl.get("missing_fields") or []) if m != "baggage_conditions"]
                    if exp.get("refund_policy"):
                        fl["refund_policy"] = exp["refund_policy"]
                        fl["missing_fields"] = [m for m in (fl.get("missing_fields") or []) if m != "refund_policy"]

        if max_budget is not None and flights:
            within = [f for f in flights if isinstance(f.get("fare_num"), (int, float)) and f["fare_num"] <= max_budget]
            if within:
                flights = within

        # Build explicit missing-information summary so unavailable fields are clearly surfaced!
        missing_summary: list[str] = []
        for f in flights[:8]:
            mf = f.get("missing_fields") or []
            if mf:
                missing_summary.append(f"{f['airline']} ({f.get('departure') or '?'}): missing {', '.join(mf)}")

        task.extracted_data["route"] = {
            "origin": origin, "destination": destination,
            "departure_date": departure_date, "return_date": return_date, "cabin": cabin,
        }
        task.extracted_data["flights_found"] = len(flights)
        task.extracted_data["details_expanded"] = expanded_count
        task.extracted_data["missing_info_summary"] = missing_summary
        task.extracted_data["flights"] = flights[:12]
        task.note_step(f"Extracted {len(flights)} flight option(s) (scrolled {scroll_info['total_delta_px']}px)")

        if not flights:
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.PARTIALLY_COMPLETED,
                error="Flight page opened, but no structured flight cards were extracted yet. Adjust dates/filters in Chrome and say 'continue'.",
            )

        cmp_text = _build_flight_comparison(
            flights, origin=origin, destination=destination, departure_date=departure_date, cabin=cabin, missing_summary=missing_summary
        )
        task.extracted_data["comparison"] = cmp_text
        task.note_step("Compared verified flight options (0 LLM calls)")

        if not prepare_booking:
            task.remaining_steps = []
            out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out["message"] = cmp_text
            return out

        want_fl = str(selected_flight or (passengers or {}).get("Selected Airline/Flight") or (passengers or {}).get("flight") or "").strip()
        pick: Optional[dict[str, Any]] = None
        if want_fl:
            wl = want_fl.lower()
            matches = [f for f in flights if wl in f["airline"].lower() or wl in str(f.get("flight_number") or "").lower() or wl in str(f.get("departure") or "").lower()]
            if len(matches) == 1:
                pick = matches[0]
        elif len(flights) == 1:
            pick = flights[0]

        has_pax = bool(passengers and (passengers.get("Passenger Full Name") or passengers.get("name")))
        if not has_pax or pick is None:
            missing_f = []
            if not has_pax:
                missing_f.append("Passenger Full Name")
            if pick is None:
                missing_f.append("Selected Airline/Flight")
            task.remaining_steps = ["Collect passenger details & exact flight selection", "Show final fare/conditions & authorize booking handoff"]
            return self.engine.request_user_input(
                task,
                "passenger_details",
                f"{cmp_text}\nPlease provide missing details ({', '.join(missing_f)}) before I prepare booking review.",
                missing_fields=missing_f,
                resume_cb=lambda u: self.run(
                    origin=origin, destination=destination, departure_date=departure_date,
                    return_date=return_date, cabin=cabin, max_budget=max_budget,
                    selected_flight=str((u or {}).get("Selected Airline/Flight") or (u or {}).get("flight") or want_fl),
                    passengers={**(passengers or {}), **(u or {})},
                    prepare_booking=True, url=obs.url, headed=headed,
                    user_request=user_request, _existing_task=task,
                ),
            )

        idem_key = f"flight_book_handoff:{_norm_key(pick['airline'])}:{_norm_key(pick.get('departure', ''))}:{_norm_key(departure_date)}"
        task.extracted_data["idempotency_key"] = idem_key
        ok_idem, idem_why = self.engine.check_consequential_idempotency(idem_key)
        if not ok_idem:
            task.extracted_data["duplicate_blocked"] = True
            out_dup = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_dup["duplicate_blocked"] = True
            out_dup["message"] = idem_why
            return out_dup

        review = {
            "Airline": pick.get("airline") or "Selected flight",
            "Flight Number": pick.get("flight_number") or "Not shown on page",
            "Route": f"{origin} → {destination}",
            "Departure / Arrival": f"{pick.get('departure')} → {pick.get('arrival')} ({pick.get('duration') or 'duration not shown'})",
            "Stops": pick.get("stops") or "Not shown on page",
            "Cabin": cabin,
            "Final Fare": pick.get("fare") or "Not shown on page",
            "Baggage & Conditions": pick.get("baggage_conditions") or "Not shown on page — verify on airline checkout",
            "Refund Policy": pick.get("refund_policy") or "Not shown on page",
            "Passenger": str(passengers.get("Passenger Full Name") or passengers.get("name") or "Provided"),
            "URL": obs.url,
            "Safety Boundary": "ULTRON stops strictly BEFORE booking submission & payment. Complete passenger checkout & payment directly in Chrome.",
        }

        def _handoff_flight_booking() -> dict[str, Any]:
            obs_now = self.engine.observe_page(task, wait_for_hydration=False)
            airline_kw = str(pick.get("airline") or "").strip()
            flight_ref = self.engine.find_ref_by_keywords(
                obs_now.refs,
                roles=("button", "link", "listitem"),
                keywords=(airline_kw, str(pick.get("departure") or "")) if airline_kw else ("select flight",),
                exclude_keywords=("pay", "book now", "confirm booking", "checkout"),
            )
            clicked_msg = ""
            if flight_ref:
                r_c = self.client.click(flight_ref[0], session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_c.ok:
                    obs_after = self.engine.observe_page(task, wait_for_hydration=False)
                    clicked_msg = f"Selected '{airline_kw or 'flight'}' (now at {obs_after.title or obs_after.url}). "
                    task.note_step(clicked_msg.strip())
            self.engine.mark_consequential_executed(idem_key)
            task.extracted_data["booking_stopped_safely"] = True
            task.remaining_steps = ["User chooses airline booking link & completes payment directly in Chrome"]
            return self.engine.request_user_input(
                task,
                "flight_booking_handoff",
                f"{clicked_msg}Stopped safely before booking commitment & payment. Please complete passenger checkout & payment directly in Chrome — ULTRON never submits flight bookings or payments.",
            )

        task.remaining_steps = ["User authorizes flight selection", "User completes airline checkout & payment directly in Chrome"]
        return self.engine.request_user_authorization(
            task,
            category="flight_booking",
            title=f"Flight Booking Review: {origin} → {destination}",
            review_summary=review,
            on_approve=_handoff_flight_booking,
        )


# ── D. Food & Grocery Ordering Workflow (Swiggy, Zomato, Blinkit, Zepto) ────

def _build_apply_food_filters_js(
    *,
    dietary: str = "",
    min_rating: Optional[float] = None,
    max_budget: Optional[float] = None,
    free_delivery: bool = False,
    fast_delivery: bool = False,
    sort_by: str = "",
) -> str:
    prefs = json.dumps({
        "dietary": (dietary or "").lower(),
        "min_rating": min_rating,
        "max_budget": max_budget,
        "free_delivery": bool(free_delivery),
        "fast_delivery": bool(fast_delivery),
        "sort_by": (sort_by or "").lower(),
    })
    return f"""(() => {{
  const prefs = {prefs};
  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
  const isVis = el => {{
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  }};
  const isActive = el => Boolean(
    el.checked ||
    el.getAttribute('aria-pressed') === 'true' ||
    el.getAttribute('aria-checked') === 'true' ||
    /\\b(active|selected|is-active|checked)\\b/i.test(el.className || '')
  );

  const filterEls = Array.from(document.querySelectorAll(
    '[data-filter], .filter-chip, .filter-btn, [role="checkbox"], [role="switch"], input[type="checkbox"], .filters button, [class*="filter" i] button, [class*="Filter" i] button'
  )).filter(el => isVis(el) && !el.closest('#cart, #cart-drawer, .cart-drawer'));

  const available = [];
  const applied = [];
  const seenLbl = new Set();

  const tryToggle = (el, lbl, kind) => {{
    if (!isActive(el)) {{
      el.scrollIntoView({{ block: 'center', behavior: 'instant' }});
      el.click();
    }}
    const nowActive = isActive(el);
    applied.push({{ kind, label: lbl, verified: nowActive }});
  }};

  for (const el of filterEls) {{
    const lbl = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('data-filter') || (el.labels && el.labels[0] && el.labels[0].innerText) || '');
    if (!lbl || lbl.length > 48) continue;
    if (!seenLbl.has(lbl.toLowerCase())) {{ seenLbl.add(lbl.toLowerCase()); available.push(lbl); }}
    const low = lbl.toLowerCase();
    if (prefs.dietary === 'veg' && (/\\b(pure\\s+veg|veg\\s+only|veg)\\b/i.test(low) && !/non[-\\s]?veg/i.test(low))) {{
      tryToggle(el, lbl, 'dietary_veg');
    }} else if (prefs.dietary === 'non-veg' && /\\bnon[-\\s]?veg\\b/i.test(low)) {{
      tryToggle(el, lbl, 'dietary_non_veg');
    }} else if (prefs.min_rating && /rating/i.test(low)) {{
      const rm = low.match(/([1-5](?:\\.\\d)?)/);
      if (rm && parseFloat(rm[1]) <= prefs.min_rating + 0.05) tryToggle(el, lbl, 'min_rating');
    }} else if (prefs.free_delivery && /free\\s+delivery/i.test(low)) {{
      tryToggle(el, lbl, 'free_delivery');
    }} else if (prefs.fast_delivery && /fast\\s+delivery|under\\s+\\d+\\s*mins?/i.test(low)) {{
      tryToggle(el, lbl, 'fast_delivery');
    }} else if (prefs.max_budget && /(?:less\\s+than|under|below)\\s*(?:₹|rs\\.?)?\\s*(\\d+)/i.test(low)) {{
      const bm = low.match(/(\\d+)/);
      if (bm && parseFloat(bm[1]) <= prefs.max_budget + 1) tryToggle(el, lbl, 'max_budget');
    }}
  }}

  // Optional sort dropdown
  if (prefs.sort_by) {{
    const sortSel = document.querySelector('select[name*="sort" i], select[id*="sort" i], select[aria-label*="sort" i]');
    if (sortSel && isVis(sortSel)) {{
      const kwMap = {{
        price_low: /low\\s+to\\s+high|price.*asc|cheapest/i,
        rating: /rating|top\\s+rated|highest/i,
        delivery_time: /delivery|fastest|time/i,
      }};
      const rx = kwMap[prefs.sort_by];
      if (rx) {{
        const opt = Array.from(sortSel.options).find(o => rx.test(o.text) || rx.test(o.value));
        if (opt) {{
          sortSel.value = opt.value;
          sortSel.dispatchEvent(new Event('change', {{ bubbles: true }}));
          applied.push({{ kind: 'sort', label: clean(opt.text), verified: sortSel.value === opt.value }});
        }}
      }}
    }}
  }}

  return {{ available_filters: available.slice(0, 15), applied_filters: applied }};
}})()"""


def _build_add_food_grocery_item_js(card_selector: str, item_name: str, target_qty: int) -> str:
    return f"""(() => {{
  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
  const isVis = el => {{
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  }};
  const targetQty = {max(1, min(20, int(target_qty)))};
  let card = {json.dumps(card_selector)} ? document.querySelector({json.dumps(card_selector)}) : null;
  if (!card || !isVis(card)) {{
    const want = {json.dumps(item_name.lower()[:28])};
    const cands = Array.from(document.querySelectorAll('.restaurant-card, .menu-item, .dish-card, .grocery-card, .product-card, [data-testid*="dish" i], [data-testid*="item" i], article'));
    card = cands.find(c => isVis(c) && (c.innerText || '').toLowerCase().includes(want) && (c.innerText || '').length < 1200) || null;
  }}
  if (!card) return {{ ok: false, reason: 'card_not_found' }};
  if (/\\b(out\\s+of\\s+stock|sold\\s+out|currently\\s+unavailable)\\b/i.test(card.innerText || '')) {{
    return {{ ok: false, out_of_stock: true, reason: 'Item is out of stock' }};
  }}
  card.scrollIntoView({{ block: 'center', behavior: 'instant' }});

  const findAdd = () => Array.from(card.querySelectorAll('button, [role="button"]')).find(b => {{
    if (!isVis(b) || b.disabled) return false;
    const t = clean(b.innerText || '');
    const m = clean((b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '') + ' ' + (b.getAttribute('data-action') || '')).toLowerCase();
    if (/\\b(checkout|pay|place\\s+order|remove|minus)\\b/i.test(t + ' ' + m)) return false;
    return /^\\s*(?:add|add\\s+to\\s+(?:cart|bag))\\s*$/i.test(t) ||
           /add[-_\\s]*to[-_\\s]*(?:cart|bag)|add[-_\\s]*item/i.test(m) ||
           (b.querySelector('svg, i') && /add|cart|bag|plus/i.test(m));
  }});
  const findInc = () => Array.from(card.querySelectorAll('button, [role="button"]')).find(b => {{
    if (!isVis(b) || b.disabled) return false;
    const t = clean(b.innerText || '');
    const m = clean((b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('data-action') || '')).toLowerCase();
    return /^\\+$/.test(t) || /increase|increment|plus|qty-inc/i.test(m);
  }});
  const readCardQty = () => {{
    const qEl = card.querySelector('[data-qty-value], .qty-value, .item-qty, [data-testid*="qty" i]');
    if (qEl && isVis(qEl)) {{
      const m = clean(qEl.innerText || qEl.value || '').match(/\\b(\\d{{1,2}})\\b/);
      if (m) return parseInt(m[1], 10);
    }}
    return 0;
  }};

  let curQty = readCardQty();
  let clickedKind = '';
  if (curQty === 0) {{
    const addBtn = findAdd() || findInc();
    if (!addBtn) return {{ ok: false, reason: 'add_button_not_found' }};
    clickedKind = addBtn.querySelector('svg, i') && !clean(addBtn.innerText) ? 'icon_button' : 'text_button';
    addBtn.click();
    // Check if an item customization modal popped up (never guess toppings/addons!)
    const custModal = Array.from(document.querySelectorAll('[role="dialog"], .modal, [class*="customize" i]')).find(
      m => isVis(m) && /\\b(customi[sz]e|choose\\s+your|add-?ons?|select\\s+crust|select\\s+portion)\\b/i.test(m.innerText || '')
    );
    if (custModal) {{
      return {{ ok: false, customization_required: true, reason: 'Item requires customization selection in Chrome.' }};
    }}
    curQty = readCardQty() || 1;
  }}

  for (let step = 0; step < 20 && curQty < targetQty; step++) {{
    const inc = findInc() || findAdd();
    if (!inc) break;
    const prev = curQty;
    inc.click();
    curQty = readCardQty() || (prev + 1);
    if (curQty === prev) break;
  }}

  return {{ ok: true, clicked_kind: clickedKind || 'stepper', card_qty: curQty, target_qty: targetQty }};
}})()"""


def _build_food_grocery_comparison(
    items: list[dict[str, Any]],
    *,
    query: str,
    platform_name: str,
    category: str,
    budget: Optional[float],
    min_rating: Optional[float],
    dietary: str,
) -> str:
    """Deterministic zero-LLM food & grocery comparison grounded strictly in verified DOM data."""
    filters_desc = []
    if budget is not None:
        filters_desc.append(f"budget <= ₹{int(budget):,}")
    if min_rating is not None:
        filters_desc.append(f"rating >= {min_rating}")
    if dietary:
        filters_desc.append(dietary)
    hdr_extra = f" ({', '.join(filters_desc)})" if filters_desc else ""
    lines = [f"Verified {platform_name} ({category}) options for '{query}'{hdr_extra}:"]
    for i, o in enumerate(items[:6], start=1):
        rest = f" @ {o['restaurant']}" if o.get("restaurant") else ""
        unit = f" [{o['unit_size']}]" if o.get("unit_size") else ""
        price = o.get("price") or (f"₹{int(o['price_num'])}" if o.get("price_num") is not None else "Price on page")
        rating = f"★ {o['rating']}" if o.get("rating") else "Rating N/A"
        deliv_t = f" | {o['delivery_time']}" if o.get("delivery_time") else ""
        deliv_c = f" | Delivery: {o['delivery_charge']}" if o.get("delivery_charge") else ""
        veg = f" | {o['veg_status'].upper()}" if o.get("veg_status") in ("veg", "non-veg") else ""
        offer = f" | {o['offer']}" if o.get("offer") else ""
        lines.append(f"{i}. {o['name']}{unit}{rest} — {price} ({rating}{deliv_t}{deliv_c}{veg}{offer})")
    return "\n".join(lines)


class FoodGroceryWorkflow:
    """Unified Food & Grocery Workflow supporting Swiggy, Zomato, Blinkit, and Zepto."""

    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client

    def _inspect_and_verify_food_cart(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        expected_name: str,
        expected_qty: int,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read actual DOM cart contents & quantity (clicking View Cart if needed, NEVER Checkout/Pay)."""
        cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        match = _match_cart_contents(cart_info, expected_title=expected_name, expected_qty=expected_qty)
        if not match["item_found"]:
            cart_link = str(cart_info.get("cart_link_selector") or "").strip()
            if cart_link:
                r_cl = self.client.click(cart_link, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_cl.ok:
                    time.sleep(0.25)
                    cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
                    match = _match_cart_contents(cart_info, expected_title=expected_name, expected_qty=expected_qty)

        # If item is in cart but qty differs, adjust inside cart row & re-verify (handles async/reload steppers!)
        for _adj in range(min(10, abs(expected_qty - int(match.get("actual_qty") or 1)) + 2)):
            if not (match["item_found"] and not match["qty_matched"]):
                break
            prev_q = int(match.get("actual_qty") or 0)
            row_sel = str((match.get("matched_item") or {}).get("row_selector") or "")
            if not row_sel:
                break
            _eval_js_dict(
                self.client,
                _build_update_cart_row_qty_js(row_sel, expected_qty),
                task=task,
                engine=self.engine,
            )
            time.sleep(0.35)
            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=2.5, cancel_event=self.engine._cancel_event)
            cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
            match = _match_cart_contents(cart_info, expected_title=expected_name, expected_qty=expected_qty)
            if int(match.get("actual_qty") or 0) == prev_q:
                break
        return cart_info, match

    def run(
        self,
        *,
        query: str,
        platform: str = "swiggy",
        item: str = "",
        quantity: int = 1,
        max_budget: Optional[float] = None,
        min_rating: Optional[float] = None,
        dietary: str = "",
        location: str = "",
        sort_by: str = "",
        prepare_order: bool = False,
        url: str = "",
        headed: bool = True,
        user_request: str = "",
        _existing_task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        parsed = parse_food_grocery_request(
            user_request or query,
            platform=platform,
            url=url,
            max_budget=max_budget,
            min_rating=min_rating,
            dietary=dietary,
            location=location,
            sort_by=sort_by,
            quantity=quantity,
        )
        plat = parsed["platform"]
        plat_name = parsed["platform_name"]
        category = parsed["category"]
        clean_q = (query or "").strip() or parsed["clean_query"]
        if not query or len(query.split()) > 6:
            clean_q = parsed["clean_query"]
        budget = parsed["max_budget"]
        req_rating = parsed["min_rating"]
        req_diet = parsed["dietary"]
        req_free_deliv = parsed["free_delivery"]
        req_fast_deliv = parsed["fast_delivery"]
        req_sort = parsed["sort_by"]
        req_qty = max(1, int(parsed["quantity"]))

        if url:
            target_url = url
        else:
            tmpl = FOOD_GROCERY_PLATFORMS.get(plat, FOOD_GROCERY_PLATFORMS["swiggy"])["search"]
            target_url = tmpl.format(q=quote_plus(clean_q))

        steps = [
            f"Open {plat_name} ({category})",
            "Inspect & apply matching website filters",
            "Compare items/restaurants, prices, ratings & delivery charges",
        ]
        if prepare_order:
            steps.extend([
                "Request explicit approval before adding to cart",
                "Verify actual cart contents & stop before checkout/payment",
            ])

        task = _existing_task or self.engine.start_task(
            user_request or f"Find '{clean_q}' on {plat_name}",
            workflow=f"{category}_ordering",
            website=target_url,
            session_name=sess,
            remaining_steps=steps,
        )
        task.extracted_data["parsed_request"] = parsed

        cur_clean = (task.current_url or "").split("#")[0].rstrip("/")
        tgt_clean = target_url.split("#")[0].rstrip("/")
        if _existing_task is not None and cur_clean and cur_clean == tgt_clean:
            obs = self.engine.observe_page(task, wait_for_hydration=False)
        else:
            r_open = self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_open.cancelled:
                return self.engine.stop_current_task("ULTRON STOP")
            if not r_open.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_open.error)
            obs = self.engine.observe_page(task)

        task.note_step(f"Opened {obs.title or target_url}")

        # Phase 2 LoginCheckpointManager for login/OTP/CAPTCHA gates
        if obs.gate_type in ("captcha", "login"):
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage=f"{category}_search_login",
                target_url=target_url,
                obs=obs,
                state_payload={
                    "query": clean_q, "platform": plat, "item": item, "quantity": req_qty,
                    "max_budget": budget, "min_rating": req_rating, "dietary": req_diet,
                    "sort_by": req_sort, "prepare_order": prepare_order,
                },
                resume_cb=lambda cp, u: self.run(
                    query=clean_q, platform=plat,
                    item=str((u or {}).get("selected_product") or (u or {}).get("item") or item),
                    quantity=int((u or {}).get("quantity") or req_qty),
                    max_budget=budget, min_rating=req_rating, dietary=req_diet,
                    location=parsed["location"], sort_by=req_sort,
                    prepare_order=prepare_order, url=cp.target_url, headed=headed,
                    user_request=user_request, _existing_task=task,
                ),
            )

        # Delivery location / pincode gate (Swiggy/Zomato/Blinkit/Zepto)
        snap_low = (obs.snapshot_text or "").lower()
        if any(k in snap_low for k in ("enter your delivery location", "setup your precise location", "locate me", "select delivery location", "enter pincode")) and not url:
            return self.engine.request_user_input(
                task,
                "delivery_location",
                f"{plat_name} needs your delivery location/pincode set first. Please select your location in Chrome and say 'continue'.",
                resume_cb=lambda u: self.run(
                    query=clean_q, platform=plat,
                    item=str((u or {}).get("selected_product") or (u or {}).get("item") or item),
                    quantity=int((u or {}).get("quantity") or req_qty),
                    max_budget=budget, min_rating=req_rating, dietary=req_diet,
                    location=str((u or {}).get("location") or parsed["location"]),
                    sort_by=req_sort, prepare_order=prepare_order, url=obs.url, headed=headed,
                    user_request=user_request, _existing_task=task,
                ),
            )

        # Dismiss safe promo popups & inspect/apply website filters when preferences were given
        dm_fg = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += dm_fg.cli_commands

        filter_report = _eval_js_dict(
            self.client,
            _build_apply_food_filters_js(
                dietary=req_diet,
                min_rating=req_rating,
                max_budget=budget,
                free_delivery=req_free_deliv,
                fast_delivery=req_fast_deliv,
                sort_by=req_sort,
            ),
            task=task,
            engine=self.engine,
        )
        task.extracted_data["website_filters"] = filter_report
        if filter_report.get("applied_filters"):
            time.sleep(0.2)
            task.note_step(
                "Applied website filter(s): "
                + ", ".join(f"{f['label']} (verified={f['verified']})" for f in filter_report["applied_filters"])
            )

        # Verified Phase 1 scroll to load lazy menu/grocery cards
        sc_fg = self.engine.interactions.scroll_verified(direction="down", px=550, session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += sc_fg.cli_commands
        task.extracted_data["results_scroll"] = {
            "verified": sc_fg.verified,
            "delta": (sc_fg.postcondition or {}).get("delta", 0),
        }

        items_found = _extract_js_list(self.client, _EXTRACT_FOOD_JS, task=task, engine=self.engine)
        if not items_found and not self.engine.is_cancelled():
            time.sleep(2.2)
            items_found = _extract_js_list(self.client, _EXTRACT_FOOD_JS, task=task, engine=self.engine)
        all_options = [o for o in items_found if isinstance(o, dict) and o.get("name")]

        # Enforce user's budget & preferences deterministically (never silently violate budget or dietary preference!)
        filtered = list(all_options)
        if budget is not None:
            filtered = [o for o in filtered if o.get("price_num") is not None and float(o["price_num"]) <= budget]
        if req_rating is not None:
            filtered = [o for o in filtered if o.get("rating_num") is not None and float(o["rating_num"]) >= req_rating]
        if req_diet in ("veg", "non-veg"):
            diet_matched = [o for o in filtered if o.get("veg_status") == req_diet]
            # Strictly exclude opposite diet; keep unknown only if site had no veg badges
            filtered = diet_matched if diet_matched else [o for o in filtered if o.get("veg_status") != ("non-veg" if req_diet == "veg" else "veg")]
        if req_free_deliv:
            fd = [o for o in filtered if o.get("delivery_charge_num") == 0]
            if fd or any(o.get("delivery_charge_num") is not None for o in filtered):
                filtered = fd

        # Apply deterministic ranking/sorting on verified extracted fields
        if req_sort == "price_low":
            filtered.sort(key=lambda o: (not o.get("in_stock", True), o.get("price_num") if o.get("price_num") is not None else 1e9))
        elif req_sort == "rating":
            filtered.sort(key=lambda o: (not o.get("in_stock", True), -(o.get("rating_num") or 0.0)))
        elif req_sort == "delivery_time":
            filtered.sort(key=lambda o: (not o.get("in_stock", True), o.get("delivery_mins") if o.get("delivery_mins") is not None else 999))

        task.extracted_data["platform"] = plat
        task.extracted_data["category"] = category
        task.extracted_data["query"] = clean_q
        task.extracted_data["budget"] = budget
        task.extracted_data["min_rating"] = req_rating
        task.extracted_data["dietary"] = req_diet
        task.extracted_data["all_options_count"] = len(all_options)
        task.extracted_data["options_found"] = len(filtered)
        task.extracted_data["options"] = filtered[:12]

        if all_options and not filtered:
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.PARTIALLY_COMPLETED,
                error=(
                    f"Found {len(all_options)} option(s) on {plat_name}, but 0 matched your criteria "
                    f"(budget={budget}, min_rating={req_rating}, dietary='{req_diet}', free_delivery={req_free_deliv})."
                ),
            )

        if not filtered:
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.PARTIALLY_COMPLETED,
                error=f"{plat_name} opened, but no menu/grocery cards were readable yet (it may require delivery location or login). Set location in Chrome and say 'continue'.",
            )

        task.note_step(f"Extracted {len(filtered)} matching {category} option(s) on {plat_name}")
        summary = _build_food_grocery_comparison(
            filtered,
            query=clean_q,
            platform_name=plat_name,
            category=category,
            budget=budget,
            min_rating=req_rating,
            dietary=req_diet,
        )
        task.extracted_data["comparison"] = summary

        if not prepare_order:
            task.remaining_steps = []
            out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out["message"] = summary
            return out

        # Ambiguity-safe item/restaurant selection: NEVER blindly pick items[0] when multiple options match!
        pick: Optional[dict[str, Any]] = None
        ambiguous_opts: list[dict[str, Any]] = []
        if item:
            it_low = item.strip().lower()
            exact = [o for o in filtered if o["name"].strip().lower() == it_low or f"{o['name']} {o.get('restaurant', '')}".strip().lower() == it_low]
            if len(exact) == 1:
                pick = exact[0]
            else:
                matches = [
                    o for o in filtered
                    if it_low in o["name"].lower()
                    or it_low in f"{o['name']} {o.get('restaurant', '')}".lower()
                    or _token_overlap_score(it_low, f"{o['name']} {o.get('restaurant', '')}") >= 0.75
                ]
                if len(matches) == 1:
                    pick = matches[0]
                elif len(matches) > 1:
                    ambiguous_opts = matches[:6]
                else:
                    ambiguous_opts = filtered[:6]
        elif len(filtered) == 1:
            pick = filtered[0]
        else:
            ambiguous_opts = filtered[:6]

        if pick is None:
            opts_text = [
                f"{i+1}. {o['name']}"
                + (f" [{o['unit_size']}]" if o.get("unit_size") else "")
                + (f" @ {o['restaurant']}" if o.get("restaurant") else "")
                + f" — {o.get('price') or o.get('price_num')} (★ {o.get('rating') or 'N/A'}, {o.get('delivery_time') or 'N/A'}, delivery: {o.get('delivery_charge') or 'see cart'})"
                for i, o in enumerate(ambiguous_opts)
            ]
            task.extracted_data["ambiguous_options"] = [o["name"] for o in ambiguous_opts]
            task.remaining_steps = ["User chooses exact item/restaurant", "Authorize adding to cart & verify cart"]
            return self.engine.request_user_input(
                task,
                "food_grocery_selection",
                f"Multiple {category} options match on {plat_name}:\n" + "\n".join(opts_text) + "\nWhich exact item should I add to your cart?",
                missing_fields=["selected_product"],
                resume_cb=lambda u: self.run(
                    query=clean_q, platform=plat,
                    item=str((u or {}).get("selected_product") or (u or {}).get("item") or ""),
                    quantity=int((u or {}).get("quantity") or req_qty),
                    max_budget=budget, min_rating=req_rating, dietary=req_diet,
                    location=parsed["location"], sort_by=req_sort,
                    prepare_order=True, url=obs.url, headed=headed,
                    user_request=user_request, _existing_task=task,
                ),
            )

        if not pick.get("in_stock", True):
            task.extracted_data["out_of_stock"] = True
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.FAILED,
                error=f"'{pick['name']}' is currently Out of Stock on {plat_name} and cannot be added to cart.",
            )

        # Phase 2 consequential idempotency key — prevents accidental double cart addition!
        idem_key = f"fg_atc:{plat}:{_norm_key(pick['name'])}:{_norm_key(pick.get('restaurant', ''))}:{req_qty}"
        task.extracted_data["idempotency_key"] = idem_key
        ok_idem, idem_reason = self.engine.check_consequential_idempotency(idem_key)
        if not ok_idem:
            task.extracted_data["duplicate_blocked"] = True
            task.note_step(f"Duplicate prevented ({idem_reason})")
            task.remaining_steps = ["Review cart & complete checkout/payment directly in Chrome"]
            out_dup = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_dup["duplicate_blocked"] = True
            out_dup["message"] = f"Duplicate cart addition prevented: '{pick['name']}' (qty {req_qty}) is already verified in your {plat_name} cart."
            return out_dup

        item_sub = (pick["price_num"] * req_qty) if isinstance(pick.get("price_num"), (int, float)) else None
        deliv_num = pick.get("delivery_charge_num") if isinstance(pick.get("delivery_charge_num"), (int, float)) else 0.0
        est_total_str = (
            f"₹{int(item_sub + deliv_num):,}"
            if item_sub is not None
            else (pick.get("price") or "See cart")
        )

        review = {
            "Platform": plat_name,
            "Category": category.title(),
            "Restaurant / Store": pick.get("restaurant") or plat_name,
            "Item": pick["name"] + (f" ({pick['unit_size']})" if pick.get("unit_size") else ""),
            "Quantity": req_qty,
            "Unit Price": pick.get("price") or str(pick.get("price_num") or "See cart"),
            "Delivery Charge": pick.get("delivery_charge") or "See cart",
            "Estimated Total": est_total_str,
            "Rating": pick.get("rating") or "N/A",
            "Delivery Estimate": pick.get("delivery_time") or "Check cart",
            "Offers": pick.get("offer") or "Check cart coupons",
            "Delivery Address": parsed["location"] or "Verify saved address in Chrome before confirming",
            "URL": obs.url,
            "Safety Boundary": "ULTRON will ONLY add to cart & verify cart contents — NEVER place order or pay.",
        }

        def _do_add_food_to_cart_verified() -> dict[str, Any]:
            ok_i, why_i = self.engine.check_consequential_idempotency(idem_key)
            if not ok_i:
                task.extracted_data["duplicate_blocked"] = True
                out_d = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                out_d["duplicate_blocked"] = True
                out_d["message"] = why_i
                return out_d

            pick_name = pick["name"]
            card_sel = str(pick.get("card_selector") or "")
            add_res = _eval_js_dict(
                self.client,
                _build_add_food_grocery_item_js(card_sel, pick_name, req_qty),
                task=task,
                engine=self.engine,
            )
            if add_res.get("customization_required"):
                return self.engine.request_user_input(
                    task,
                    "item_customization",
                    f"'{pick_name}' opened a customization dialog on {plat_name}. Please choose your preferred add-ons directly in Chrome and say 'continue'.",
                )

            # Recovery pass if safe promo modal blocked initial Add button click
            if not add_res.get("ok"):
                dm_rec = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += dm_rec.cli_commands
                add_res = _eval_js_dict(
                    self.client,
                    _build_add_food_grocery_item_js(card_sel, pick_name, req_qty),
                    task=task,
                    engine=self.engine,
                )
                task.extracted_data["add_recovery"] = {
                    "dismissed_modals": int((dm_rec.postcondition or {}).get("dismissed_count") or 0),
                    "retry_result": add_res,
                }

            if not add_res.get("ok"):
                fb_ok, fb_msg = self.engine._visual_chrome_fallback(task, action="click", target_label=f"Add {pick_name[:28]}")
                if not fb_ok:
                    return self.engine.request_user_input(
                        task,
                        "food_cart_handoff",
                        f"Could not reliably add '{pick_name}' on {plat_name} ({add_res.get('reason') or fb_msg}). Please add the item directly in Chrome.",
                    )

            time.sleep(0.25)
            # Objectively verify ACTUAL DOM cart contents & quantity — NEVER trust click alone!
            cart_info, match = self._inspect_and_verify_food_cart(
                task=task,
                sess=sess,
                expected_name=pick_name,
                expected_qty=req_qty,
            )

            # One safe recovery retry if click succeeded but cart did not reflect the item (e.g. overlay ate click)
            if not match["verified"]:
                dm_rec2 = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += dm_rec2.cli_commands
                add_res2 = _eval_js_dict(
                    self.client,
                    _build_add_food_grocery_item_js(card_sel, pick_name, req_qty),
                    task=task,
                    engine=self.engine,
                )
                task.extracted_data["cart_recovery_retry"] = {
                    "dismissed_modals": int((dm_rec2.postcondition or {}).get("dismissed_count") or 0),
                    "retry_result": add_res2,
                }
                if add_res2.get("ok"):
                    time.sleep(0.25)
                    cart_info, match = self._inspect_and_verify_food_cart(
                        task=task,
                        sess=sess,
                        expected_name=pick_name,
                        expected_qty=req_qty,
                    )

            task.extracted_data["cart_verification"] = {
                "verified": match["verified"],
                "item_found": match["item_found"],
                "qty_matched": match["qty_matched"],
                "actual_qty": match.get("actual_qty"),
                "expected_qty": req_qty,
                "reason": match["reason"],
                "cart_items": cart_info.get("items") or [],
                "total_quantity": cart_info.get("total_quantity", 0),
                "subtotal": cart_info.get("subtotal") or "",
                "delivery_charge": cart_info.get("delivery_charge") or pick.get("delivery_charge") or "",
                "grand_total": cart_info.get("grand_total") or "",
                "checkout_buttons_untouched": cart_info.get("checkout_buttons_present") or [],
                "checkout_stopped_safely": True,
            }

            if not match["verified"]:
                log_browser_event("food_cart_verification_failed", task_id=task.task_id, platform=plat, reason=match["reason"])
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.FAILED,
                    error=f"Add click on {plat_name} could NOT be verified in actual cart: {match['reason']}",
                )

            self.engine.mark_consequential_executed(idem_key)
            task.extracted_data["cart_action_verified"] = True
            task.note_step(
                f"Verified {plat_name} cart: '{pick_name[:45]}' qty={match.get('actual_qty')} "
                f"(total={cart_info.get('grand_total') or cart_info.get('subtotal') or est_total_str}). Stopped before checkout/payment."
            )
            task.remaining_steps = ["User reviews cart, delivery address & completes checkout/payment directly in Chrome"]
            out_ok = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_ok["message"] = (
                f"Verified in {plat_name} cart: {pick_name} (qty: {match.get('actual_qty')}, "
                f"delivery: {cart_info.get('delivery_charge') or pick.get('delivery_charge') or 'see cart'}, "
                f"total: {cart_info.get('grand_total') or cart_info.get('subtotal') or est_total_str}). "
                "Stopped safely before checkout and payment — please review your delivery address and place the order directly in Chrome."
            )
            return out_ok

        task.remaining_steps = [
            "User authorizes adding item to cart",
            "Verify cart contents & quantity",
            "User completes checkout & payment directly in Chrome",
        ]
        return self.engine.request_user_authorization(
            task,
            category=f"{category}_add_to_cart",
            title=f"{plat_name} Cart Review: {pick['name'][:44]}",
            review_summary=review,
            on_approve=_do_add_food_to_cart_verified,
        )


# Preserve backward-compatible class name alias
FoodWorkflow = FoodGroceryWorkflow


# ── D2. Movie Booking & Visual Seat-Map Inspection Workflow ──────────────────

MOVIE_PLATFORMS: dict[str, dict[str, str]] = {
    "bookmyshow": {"name": "BookMyShow", "url": "https://in.bookmyshow.com/explore/movies-{city}"},
    "pvr": {"name": "PVR INOX", "url": "https://www.pvrcinemas.com/"},
    "district": {"name": "District", "url": "https://www.district.in/movies/"},
}


_EXTRACT_SHOWTIMES_JS = r"""(() => {
  window.__ultronShowSeq = window.__ultronShowSeq || 1;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const dates = [];
  for (const dEl of Array.from(document.querySelectorAll('[data-date], .date-tab, .show-date, [role="tab"][data-date]')).filter(isVis)) {
    const lbl = clean(dEl.innerText || dEl.getAttribute('data-date') || '');
    if (!lbl || lbl.length > 35) continue;
    const did = dEl.getAttribute('data-ultron-date-id') || ('u_dt_' + (window.__ultronShowSeq++));
    dEl.setAttribute('data-ultron-date-id', did);
    dates.push({
      label: lbl,
      date_value: dEl.getAttribute('data-date') || lbl,
      selected: Boolean(dEl.getAttribute('aria-selected') === 'true' || /\b(active|selected)\b/i.test(dEl.className || '')),
      selector: `[data-ultron-date-id="${did}"]`,
    });
  }

  const cinemas = [];
  const seenCin = new Set();
  const cinNodes = Array.from(document.querySelectorAll(
    '.cinema-card, .theatre-card, .venue-card, [data-cinema], [data-venue], article.cinema'
  )).filter(isVis);
  for (const cEl of cinNodes) {
    const titleEl = cEl.querySelector('.cinema-name, .theatre-name, .venue-name, h2, h3, h4, strong');
    const cName = clean(cEl.getAttribute('data-cinema') || (titleEl ? titleEl.innerText : ''));
    if (!cName || seenCin.has(cName.toLowerCase())) continue;
    seenCin.add(cName.toLowerCase());
    const locEl = cEl.querySelector('.cinema-location, .venue-address, .location');
    const loc = clean(locEl ? locEl.innerText : '');

    const showtimes = [];
    const showEls = Array.from(cEl.querySelectorAll('[data-showtime], .showtime-btn, .showtime-pill, button, a')).filter(isVis);
    for (const sEl of showEls) {
      const sTxt = clean(sEl.innerText || sEl.getAttribute('data-showtime') || '');
      const tmM = sTxt.match(/\b(\d{1,2}:\d{2}\s*(?:AM|PM)?)\b/i);
      if (!tmM) continue;
      const fmtM = sTxt.match(/\b(IMAX(?:\s*3D|\s*2D)?|4DX|Dolby\s*Atmos|3D|2D|ScreenX)\b/i);
      const prM = sTxt.match(/(?:₹|Rs\.?|INR)\s*[\d,]+/i);
      const soldOut = Boolean(
        sEl.disabled || sEl.getAttribute('aria-disabled') === 'true' ||
        /\b(sold\s*out|housefull|unavailable|disabled)\b/i.test(`${sTxt} ${sEl.className || ''} ${sEl.getAttribute('data-status') || ''}`)
      );
      const filling = /\b(filling\s*fast|almost\s*full)\b/i.test(`${sTxt} ${sEl.className || ''}`);
      const sid = sEl.getAttribute('data-ultron-show-id') || ('u_shw_' + (window.__ultronShowSeq++));
      sEl.setAttribute('data-ultron-show-id', sid);
      showtimes.push({
        time: tmM[1].toUpperCase(),
        format: fmtM ? fmtM[1] : (sEl.getAttribute('data-format') || ''),
        price_hint: prM ? prM[0] : '',
        status: soldOut ? 'sold_out' : (filling ? 'filling_fast' : 'available'),
        available: !soldOut,
        selector: `[data-ultron-show-id="${sid}"]`,
      });
    }
    if (showtimes.length) {
      cinemas.push({ cinema: cName.slice(0, 90), location: loc.slice(0, 90), showtimes });
    }
  }
  return { dates, cinemas };
})()"""


_INSPECT_SEAT_MAP_JS = r"""(() => {
  window.__ultronSeatSeq = window.__ultronSeatSeq || 1;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const parsePrice = s => {
    const m = (s || '').match(/(?:₹|Rs\.?|INR|\$)\s*([\d,]+)/i);
    return m ? parseFloat(m[1].replace(/,/g, '')) : null;
  };

  const seatEls = Array.from(document.querySelectorAll(
    '[data-seat], [data-seat-id], .seat, button[aria-label*="seat" i], [role="gridcell"][data-seat], svg [data-seat], svg .seat'
  )).filter(isVis);

  const seats = [];
  const seen = new Set();
  for (const el of seatEls) {
    const rawId = clean(
      el.getAttribute('data-seat-id') ||
      el.getAttribute('data-seat') ||
      (el.getAttribute('aria-label') || '').replace(/^seat\s*/i, '').split(/[\s,(]/)[0] ||
      el.innerText || ''
    ).toUpperCase();
    if (!rawId || rawId.length > 10) continue;
    const idM = rawId.match(/^([A-Z]{1,2})[- ]?(\d{1,2})$/);
    const seatId = idM ? `${idM[1]}${idM[2]}` : rawId;
    if (seen.has(seatId)) continue;
    seen.add(seatId);

    const row = idM ? idM[1] : (el.getAttribute('data-row') || el.closest('[data-row]')?.getAttribute('data-row') || '?').toUpperCase();
    const num = idM ? parseInt(idM[2], 10) : (parseInt(el.getAttribute('data-col') || '0', 10) || 0);

    const secEl = el.closest('[data-tier], [data-section], .seat-section, .seat-tier');
    const tier = clean(
      el.getAttribute('data-tier') ||
      (secEl && (secEl.getAttribute('data-tier') || secEl.getAttribute('data-section') || secEl.querySelector('h3, h4, .tier-title')?.innerText)) ||
      'Standard'
    ).slice(0, 45);
    const priceSrc = clean(
      el.getAttribute('data-price') ||
      (secEl && (secEl.getAttribute('data-price') || secEl.querySelector('.tier-price, .tier-title, h3, h4')?.innerText)) ||
      el.getAttribute('aria-label') || ''
    );
    let priceNum = /^\d+(?:\.\d+)?$/.test(priceSrc) ? parseFloat(priceSrc) : parsePrice(priceSrc);
    const priceText = priceNum !== null ? `₹${Math.round(priceNum)}` : '';

    const cls = (typeof el.className === 'string' ? el.className : (el.className?.baseVal || '')).toLowerCase();
    const stAttr = (el.getAttribute('data-status') || el.getAttribute('aria-label') || '').toLowerCase();
    const isUnavail = Boolean(
      el.disabled ||
      el.getAttribute('aria-disabled') === 'true' ||
      /\b(booked|sold|occupied|blocked|unavailable|taken|reserved|disabled)\b/i.test(`${cls} ${stAttr}`)
    );
    const isSelected = !isUnavail && Boolean(
      el.getAttribute('aria-pressed') === 'true' ||
      el.getAttribute('aria-selected') === 'true' ||
      el.getAttribute('aria-checked') === 'true' ||
      /\b(selected|active|is-selected)\b/i.test(`${cls} ${stAttr}`)
    );
    const status = isUnavail ? 'unavailable' : (isSelected ? 'selected' : 'available');

    const uid = el.getAttribute('data-ultron-seat-id') || ('u_st_' + (window.__ultronSeatSeq++));
    el.setAttribute('data-ultron-seat-id', uid);
    const rect = el.getBoundingClientRect();
    seats.push({
      seat_id: seatId,
      row,
      number: num,
      tier,
      price_text: priceText,
      price_num: priceNum,
      status,
      selector: `[data-ultron-seat-id="${uid}"]`,
      x: Math.round(rect.left),
      y: Math.round(rect.top),
    });
  }

  // Detect opaque canvas-only seat maps so we NEVER hallucinate seat status
  const canvases = Array.from(document.querySelectorAll('canvas')).filter(isVis);
  const hasCanvasOnly = seats.length === 0 && canvases.some(c => {
    const r = c.getBoundingClientRect();
    return r.width >= 200 && r.height >= 150;
  });

  // Detect payment / booking buttons so we prove we stopped BEFORE them
  const payBtns = [];
  for (const b of Array.from(document.querySelectorAll('button, [role="button"], a, input[type="submit"]')).filter(isVis)) {
    const t = clean(b.innerText || b.value || b.getAttribute('aria-label') || '');
    if (/\b(pay\s*₹|pay\s*now|proceed\s+to\s+pay|book\s+tickets?|confirm\s+booking|reserve\s+seats?|make\s+payment|checkout)\b/i.test(t)) {
      payBtns.push(t.slice(0, 50));
    }
  }

  const available = seats.filter(s => s.status === 'available').map(s => s.seat_id);
  const unavailable = seats.filter(s => s.status === 'unavailable').map(s => s.seat_id);
  const selected = seats.filter(s => s.status === 'selected').map(s => s.seat_id);

  return {
    has_seat_map: seats.length > 0,
    has_canvas_only: hasCanvasOnly,
    total_seats: seats.length,
    available_count: available.length,
    unavailable_count: unavailable.length,
    selected_count: selected.length,
    available_seats: available,
    unavailable_seats: unavailable,
    selected_seats: selected,
    seats,
    payment_buttons_present: Array.from(new Set(payBtns)).slice(0, 5),
  };
})()"""


def _render_visual_seat_map(seat_map: dict[str, Any]) -> str:
    """Render an accurate row-by-row visual seat map (O=Available, X=Unavailable, *=Selected)."""
    seats = [s for s in (seat_map.get("seats") or []) if isinstance(s, dict)]
    if not seats:
        return "(No inspectable DOM/SVG seats found)"
    rows: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in seats:
        key = (str(s.get("tier") or "Standard"), str(s.get("row") or "?"))
        rows.setdefault(key, []).append(s)

    lines = ["Visual Seat Map (O = Available, X = Sold/Unavailable, * = Selected):"]
    for (tier, row), r_seats in rows.items():
        r_seats.sort(key=lambda x: (int(x.get("number") or 0), int(x.get("x") or 0)))
        price_lbl = r_seats[0].get("price_text") or ""
        toks = []
        for s in r_seats:
            sym = "*" if s["status"] == "selected" else ("X" if s["status"] == "unavailable" else "O")
            toks.append(f"[{s['seat_id']}:{sym}]")
        lines.append(f"  Row {row} ({tier}{(' ' + price_lbl) if price_lbl else ''}): " + " ".join(toks))
    lines.append(
        f"Summary: {seat_map.get('available_count', 0)} available, "
        f"{seat_map.get('unavailable_count', 0)} unavailable/sold, "
        f"{seat_map.get('selected_count', 0)} selected."
    )
    return "\n".join(lines)


def _suggest_contiguous_seats(seat_map: dict[str, Any], count: int = 2, preference: str = "") -> list[list[str]]:
    """Suggest best contiguous available seat blocks matching user preference — NEVER includes sold seats."""
    seats = [s for s in (seat_map.get("seats") or []) if isinstance(s, dict) and s.get("status") == "available"]
    if not seats:
        return []
    pref_low = (preference or "").strip().lower()
    want_n = max(1, min(10, int(count or 1)))

    # Group available seats by row
    by_row: dict[str, list[dict[str, Any]]] = {}
    for s in seats:
        by_row.setdefault(str(s.get("row") or "?"), []).append(s)
    row_keys = list(by_row.keys())

    candidates: list[tuple[int, list[str]]] = []
    for r_idx, row in enumerate(row_keys):
        r_seats = sorted(by_row[row], key=lambda x: int(x.get("number") or 0))
        tier_low = str(r_seats[0].get("tier") or "").lower()
        for i in range(0, len(r_seats) - want_n + 1):
            blk = r_seats[i : i + want_n]
            # Verify seats are contiguous by seat number when numbered
            nums = [int(x.get("number") or 0) for x in blk]
            if all(n > 0 for n in nums) and any(nums[j + 1] - nums[j] != 1 for j in range(len(nums) - 1)):
                continue
            score = 10
            if pref_low:
                if pref_low in tier_low or f"row {row.lower()}" in pref_low or row.lower() == pref_low:
                    score += 50
                if "middle" in pref_low or "center" in pref_low:
                    mid_r = len(row_keys) / 2.0
                    score += max(0, 30 - int(abs(r_idx - mid_r) * 10))
                if "back" in pref_low or "rear" in pref_low:
                    score += r_idx * 10
                if "front" in pref_low:
                    score += max(0, (len(row_keys) - r_idx) * 10)
            candidates.append((score, [b["seat_id"] for b in blk]))

    candidates.sort(key=lambda x: -x[0])
    out: list[list[str]] = []
    seen = set()
    for _sc, blk in candidates:
        k = tuple(blk)
        if k not in seen:
            seen.add(k)
            out.append(blk)
        if len(out) >= 4:
            break
    return out


class MovieWorkflow:
    """Movie Booking Research & Visual Seat-Map Inspection Workflow (Phase 4).

    Never reserves or pays without explicit user approval; stops strictly BEFORE
    final booking/payment after verifying selected seats in the live DOM seat map.
    """

    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client

    def run(
        self,
        *,
        movie: str,
        city: str = "chennai",
        cinema: str = "",
        show_date: str = "",
        showtime: str = "",
        seats: Optional[list[str]] = None,
        seat_count: int = 2,
        seat_preference: str = "",
        platform: str = "bookmyshow",
        prepare_booking: bool = False,
        url: str = "",
        headed: bool = True,
        user_request: str = "",
        _existing_task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        plat_low = (platform or "bookmyshow").strip().lower()
        plat_info = MOVIE_PLATFORMS.get(plat_low, MOVIE_PLATFORMS["bookmyshow"])
        city_slug = re.sub(r"[^a-z0-9]+", "-", (city or "chennai").strip().lower()).strip("-") or "chennai"
        target_url = url or plat_info["url"].format(city=city_slug)

        req_seats: list[str] = []
        if seats:
            for s in seats:
                for tok in re.split(r"[\s,;/]+", str(s).strip()):
                    if tok:
                        req_seats.append(tok.upper())

        task = _existing_task or self.engine.start_task(
            user_request or f"Movie showtimes & seat map for '{movie}' in {city}",
            workflow="movie_booking",
            website=target_url,
            session_name=sess,
            remaining_steps=[
                f"Open movie booking portal for '{movie}'",
                "Inspect cinemas, dates & showtimes",
                "Inspect visual seat map (available vs unavailable seats)",
                "Present seat options & stop before reservation/payment without explicit approval",
            ],
        )

        cur_clean = (task.current_url or "").split("#")[0].rstrip("/")
        tgt_clean = target_url.split("#")[0].rstrip("/")
        if _existing_task is not None and cur_clean and cur_clean == tgt_clean:
            obs = self.engine.observe_page(task, wait_for_hydration=False)
        else:
            r_open = self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_open.cancelled:
                return self.engine.stop_current_task("ULTRON STOP")
            if not r_open.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_open.error)
            obs = self.engine.observe_page(task)
            task.note_step(f"Opened {obs.title or target_url}")

        # Login / CAPTCHA gate via Phase 2 LoginCheckpointManager
        if obs.gate_type in ("captcha", "login"):
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage="movie_portal_login",
                target_url=target_url,
                obs=obs,
                state_payload={
                    "movie": movie, "city": city, "cinema": cinema, "show_date": show_date,
                    "showtime": showtime, "seats": req_seats, "seat_count": seat_count,
                    "seat_preference": seat_preference, "prepare_booking": prepare_booking,
                },
                resume_cb=lambda cp, u: self.run(
                    movie=movie, city=city,
                    cinema=str((u or {}).get("cinema") or cinema),
                    show_date=str((u or {}).get("show_date") or show_date),
                    showtime=str((u or {}).get("showtime") or showtime),
                    seats=(u or {}).get("seats") or req_seats,
                    seat_count=int((u or {}).get("seat_count") or seat_count),
                    seat_preference=str((u or {}).get("seat_preference") or seat_preference),
                    platform=plat_low, prepare_booking=prepare_booking, url=cp.target_url,
                    headed=headed, user_request=user_request, _existing_task=task,
                ),
            )

        # Dismiss safe informational/promo modals
        dm_mv = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += dm_mv.cli_commands

        # Check if we are ALREADY on a seat-map page; otherwise inspect cinemas/dates/showtimes first!
        seat_map = _eval_js_dict(self.client, _INSPECT_SEAT_MAP_JS, task=task, engine=self.engine)
        selected_cinema_name = cinema
        selected_showtime_str = showtime

        if not seat_map.get("has_seat_map") and not seat_map.get("has_canvas_only"):
            # Scroll to load additional cinemas/showtimes if needed
            sc_mv = self.engine.interactions.scroll_verified(direction="down", px=600, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += sc_mv.cli_commands
            if sc_mv.verified:
                self.engine.interactions.scroll_verified(direction="up", px=600, session=sess, cancel_event=self.engine._cancel_event)

            st_data = _eval_js_dict(self.client, _EXTRACT_SHOWTIMES_JS, task=task, engine=self.engine)
            dates = st_data.get("dates") or []
            cinemas = st_data.get("cinemas") or []

            # Select requested date tab if present and not already active
            if show_date and dates:
                sd_low = show_date.strip().lower()
                d_match = next((d for d in dates if sd_low in str(d.get("label", "")).lower() or sd_low in str(d.get("date_value", "")).lower()), None)
                if d_match and not d_match.get("selected") and d_match.get("selector"):
                    r_dt = self.client.click(str(d_match["selector"]), session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    if r_dt.ok:
                        time.sleep(0.25)
                        st_data = _eval_js_dict(self.client, _EXTRACT_SHOWTIMES_JS, task=task, engine=self.engine)
                        cinemas = st_data.get("cinemas") or []
                        task.note_step(f"Selected date '{d_match['label']}'")

            task.extracted_data["movie"] = movie
            task.extracted_data["city"] = city
            task.extracted_data["dates"] = [{"label": d.get("label"), "selected": d.get("selected")} for d in dates]
            task.extracted_data["cinemas_found"] = len(cinemas)
            task.extracted_data["cinemas"] = cinemas[:10]

            if not cinemas:
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.PARTIALLY_COMPLETED,
                    error=f"Opened movie page for '{movie}', but no structured cinema/showtime or seat-map elements were found (the site may require city/movie selection or login). Select the showtime in Chrome and say 'continue'.",
                )

            # Match requested cinema & showtime
            cin_matches = cinemas
            if cinema:
                c_low = cinema.strip().lower()
                cm = [c for c in cinemas if c_low in c["cinema"].lower() or c_low in c.get("location", "").lower()]
                if cm:
                    cin_matches = cm

            chosen_show: Optional[tuple[dict[str, Any], dict[str, Any]]] = None
            avail_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for c_obj in cin_matches:
                for sh in (c_obj.get("showtimes") or []):
                    if not sh.get("available"):
                        continue
                    if showtime:
                        if showtime.strip().lower().replace(" ", "") in sh["time"].lower().replace(" ", ""):
                            avail_pairs.append((c_obj, sh))
                    else:
                        avail_pairs.append((c_obj, sh))

            if len(avail_pairs) == 1:
                chosen_show = avail_pairs[0]
            elif showtime and cinema and avail_pairs:
                chosen_show = avail_pairs[0]

            show_lines = [f"Verified Showtimes for '{movie}' ({city}" + (f", {show_date}" if show_date else "") + "):"]
            for c_obj in cin_matches[:6]:
                times_s = ", ".join(
                    f"{s['time']}" + (f" [{s['format']}]" if s.get("format") else "") + (f" ({s['price_hint']})" if s.get("price_hint") else "") + (" [SOLD OUT]" if not s.get("available") else "")
                    for s in (c_obj.get("showtimes") or [])
                )
                show_lines.append(f"- {c_obj['cinema']}" + (f" ({c_obj['location']})" if c_obj.get("location") else "") + f": {times_s}")
            show_summary = "\n".join(show_lines)
            task.extracted_data["showtimes_summary"] = show_summary

            if chosen_show is None:
                if not prepare_booking and not req_seats:
                    task.note_step(f"Extracted showtimes across {len(cinemas)} cinema(s)")
                    task.remaining_steps = []
                    out_st = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                    out_st["message"] = show_summary
                    return out_st
                task.remaining_steps = ["User chooses cinema & showtime", "Inspect visual seat map", "User approves seats"]
                return self.engine.request_user_input(
                    task,
                    "showtime_selection",
                    f"{show_summary}\nWhich cinema and showtime should I open to inspect the seat map?",
                    missing_fields=["cinema", "showtime"],
                    resume_cb=lambda u: self.run(
                        movie=movie, city=city,
                        cinema=str((u or {}).get("cinema") or cinema),
                        show_date=str((u or {}).get("show_date") or show_date),
                        showtime=str((u or {}).get("showtime") or showtime),
                        seats=(u or {}).get("seats") or req_seats,
                        seat_count=int((u or {}).get("seat_count") or seat_count),
                        seat_preference=str((u or {}).get("seat_preference") or seat_preference),
                        platform=plat_low, prepare_booking=True, url=obs.url,
                        headed=headed, user_request=user_request, _existing_task=task,
                    ),
                )

            # Click the exact showtime to open its visual seat map!
            c_obj, sh_obj = chosen_show
            selected_cinema_name = c_obj["cinema"]
            selected_showtime_str = sh_obj["time"]
            r_sh = self.client.click(str(sh_obj["selector"]), session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_sh.ok:
                # Recover if safe promo modal blocked showtime click
                self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
                r_sh = self.client.click(str(sh_obj["selector"]), session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
            if not r_sh.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Could not open showtime {selected_showtime_str} at {selected_cinema_name}: {r_sh.error}")

            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
            obs = self.engine.observe_page(task, wait_for_hydration=False)
            task.note_step(f"Opened seat map for {selected_cinema_name} ({selected_showtime_str})")

            if obs.gate_type in ("captcha", "login"):
                return self.engine.login_checkpoints.save_and_pause(
                    task,
                    stage="movie_seatmap_login",
                    target_url=obs.url,
                    obs=obs,
                    state_payload={"movie": movie, "cinema": selected_cinema_name, "showtime": selected_showtime_str, "seats": req_seats},
                )

            seat_map = _eval_js_dict(self.client, _INSPECT_SEAT_MAP_JS, task=task, engine=self.engine)

        # Handle opaque canvas-only seat map honestly (NEVER hallucinate seat availability!)
        if seat_map.get("has_canvas_only"):
            task.extracted_data["seat_map_canvas_only"] = True
            return self.engine.request_user_input(
                task,
                "canvas_seat_map",
                f"The seat map for '{movie}' ({selected_cinema_name or 'selected cinema'}) is rendered as an opaque canvas without DOM seat data. Please pick your seats directly in Chrome and say 'continue' — ULTRON will never guess seat availability.",
            )

        if not seat_map.get("has_seat_map"):
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.PARTIALLY_COMPLETED,
                error="Seat map did not appear after opening the showtime (the portal may require selecting ticket count or logging in first). Complete that step in Chrome and say 'continue'.",
            )

        visual_map_str = _render_visual_seat_map(seat_map)
        suggestions = _suggest_contiguous_seats(seat_map, count=seat_count, preference=seat_preference)
        seat_by_id = {str(s["seat_id"]).upper(): s for s in (seat_map.get("seats") or []) if isinstance(s, dict)}

        task.extracted_data["seat_map"] = {
            "cinema": selected_cinema_name,
            "showtime": selected_showtime_str,
            "show_date": show_date,
            "total_seats": seat_map.get("total_seats", 0),
            "available_count": seat_map.get("available_count", 0),
            "unavailable_count": seat_map.get("unavailable_count", 0),
            "available_seats": seat_map.get("available_seats") or [],
            "unavailable_seats": seat_map.get("unavailable_seats") or [],
            "selected_seats": seat_map.get("selected_seats") or [],
            "suggested_options": suggestions,
            "visual_map": visual_map_str,
            "payment_buttons_untouched": seat_map.get("payment_buttons_present") or [],
        }
        task.note_step(
            f"Inspected seat map: {seat_map.get('available_count', 0)} available, "
            f"{seat_map.get('unavailable_count', 0)} unavailable"
        )

        # If user hasn't picked exact seats yet, ALWAYS present visual seat map & ask for selection!
        if not req_seats:
            sug_txt = (
                "\nSuggested available contiguous seats: " + " | ".join(", ".join(blk) for blk in suggestions)
                if suggestions
                else ""
            )
            if not prepare_booking:
                task.remaining_steps = ["User chooses preferred seat(s) to prepare booking"]
                out_map = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                out_map["message"] = f"{visual_map_str}{sug_txt}"
                return out_map
            task.remaining_steps = ["User selects exact seat IDs", "User explicitly authorizes seat selection before booking"]
            return self.engine.request_user_input(
                task,
                "seat_selection",
                f"{visual_map_str}{sug_txt}\nPlease tell me the exact seat ID(s) you want (e.g. {', '.join(suggestions[0]) if suggestions else 'F3, F4'}).",
                missing_fields=["seats"],
                resume_cb=lambda u: self.run(
                    movie=movie, city=city, cinema=selected_cinema_name,
                    show_date=show_date, showtime=selected_showtime_str,
                    seats=(
                        (u or {}).get("seats")
                        if isinstance((u or {}).get("seats"), list)
                        else [s.strip() for s in re.split(r"[\s,;]+", str((u or {}).get("seats") or (u or {}).get("selected_product") or "")) if s.strip()]
                    ),
                    seat_count=seat_count, seat_preference=seat_preference,
                    platform=plat_low, prepare_booking=True, url=obs.url,
                    headed=headed, user_request=user_request, _existing_task=task,
                ),
            )

        # Validate EVERY requested seat against live available/unavailable map — NEVER click sold seats!
        invalid_seats = [sid for sid in req_seats if sid not in seat_by_id]
        unavail_seats = [sid for sid in req_seats if sid in seat_by_id and seat_by_id[sid]["status"] == "unavailable"]
        if invalid_seats or unavail_seats:
            task.extracted_data["rejected_seats"] = {"invalid": invalid_seats, "unavailable": unavail_seats}
            parts = []
            if unavail_seats:
                parts.append(f"Seat(s) already SOLD/UNAVAILABLE: {', '.join(unavail_seats)}")
            if invalid_seats:
                parts.append(f"Seat(s) not found on this map: {', '.join(invalid_seats)}")
            sug_txt = (
                "\nAvailable alternatives: " + " | ".join(", ".join(blk) for blk in suggestions)
                if suggestions
                else f"\nAvailable seats: {', '.join((seat_map.get('available_seats') or [])[:12])}"
            )
            return self.engine.request_user_input(
                task,
                "seat_unavailable",
                "; ".join(parts) + f".\n{visual_map_str}{sug_txt}\nPlease pick available seat ID(s) instead.",
                missing_fields=["seats"],
                resume_cb=lambda u: self.run(
                    movie=movie, city=city, cinema=selected_cinema_name,
                    show_date=show_date, showtime=selected_showtime_str,
                    seats=(
                        (u or {}).get("seats")
                        if isinstance((u or {}).get("seats"), list)
                        else [s.strip() for s in re.split(r"[\s,;]+", str((u or {}).get("seats") or (u or {}).get("selected_product") or "")) if s.strip()]
                    ),
                    seat_count=seat_count, seat_preference=seat_preference,
                    platform=plat_low, prepare_booking=True, url=obs.url,
                    headed=headed, user_request=user_request, _existing_task=task,
                ),
            )

        # All requested seats verified AVAILABLE — check idempotency & request EXPLICIT user approval before selecting!
        idem_key = f"movie_seat_select:{_norm_key(movie)}:{_norm_key(selected_cinema_name)}:{_norm_key(selected_showtime_str)}:{'_'.join(sorted(req_seats))}"
        task.extracted_data["idempotency_key"] = idem_key
        ok_idem, idem_why = self.engine.check_consequential_idempotency(idem_key)
        if not ok_idem:
            task.extracted_data["duplicate_blocked"] = True
            out_dup = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_dup["duplicate_blocked"] = True
            out_dup["message"] = idem_why
            return out_dup

        total_price = sum(float(seat_by_id[sid]["price_num"]) for sid in req_seats if seat_by_id[sid].get("price_num") is not None)
        tiers_used = sorted({str(seat_by_id[sid].get("tier") or "Standard") for sid in req_seats})
        review = {
            "Movie": movie,
            "Cinema": selected_cinema_name or "Selected cinema",
            "Date": show_date or "Selected date",
            "Showtime": selected_showtime_str or "Selected showtime",
            "Approved Seats": ", ".join(req_seats),
            "Tier(s)": ", ".join(tiers_used),
            "Estimated Ticket Total": f"₹{int(total_price):,}" if total_price > 0 else "See booking summary",
            "URL": obs.url,
            "Safety Boundary": "ULTRON will ONLY select & verify your approved seats on the seat map — NEVER reserve, book, or pay automatically.",
        }

        def _do_select_approved_seats_verified() -> dict[str, Any]:
            ok_i, why_i = self.engine.check_consequential_idempotency(idem_key)
            if not ok_i:
                task.extracted_data["duplicate_blocked"] = True
                out_d = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                out_d["duplicate_blocked"] = True
                out_d["message"] = why_i
                return out_d

            def _click_seats(cur_map: dict[str, Any]) -> None:
                cur_by_id = {str(s["seat_id"]).upper(): s for s in (cur_map.get("seats") or []) if isinstance(s, dict)}
                for sid in req_seats:
                    s_obj = cur_by_id.get(sid)
                    if not s_obj or s_obj.get("status") == "selected":
                        continue
                    r_sc = self.client.click(str(s_obj["selector"]), session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    if not r_sc.ok:
                        # Safe promo modal occlusion recovery (never touches login/payment!)
                        self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
                        self.client.click(str(s_obj["selector"]), session=sess, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1

            _click_seats(seat_map)
            time.sleep(0.25)
            post_map = _eval_js_dict(self.client, _INSPECT_SEAT_MAP_JS, task=task, engine=self.engine)
            selected_now = set(post_map.get("selected_seats") or [])
            missing_sel = [sid for sid in req_seats if sid not in selected_now]

            # One safe recovery pass if an overlay blocked a seat toggle
            if missing_sel:
                dm_r = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += dm_r.cli_commands
                _click_seats(post_map)
                time.sleep(0.25)
                post_map = _eval_js_dict(self.client, _INSPECT_SEAT_MAP_JS, task=task, engine=self.engine)
                selected_now = set(post_map.get("selected_seats") or [])
                missing_sel = [sid for sid in req_seats if sid not in selected_now]

            verified_ok = (len(missing_sel) == 0)
            task.extracted_data["seat_selection_verification"] = {
                "verified": verified_ok,
                "requested_seats": req_seats,
                "verified_selected_seats": sorted(selected_now.intersection(req_seats)),
                "missing_seats": missing_sel,
                "estimated_total": f"₹{int(total_price):,}" if total_price > 0 else "",
                "payment_buttons_untouched": post_map.get("payment_buttons_present") or [],
                "booking_stopped_safely": True,
            }
            if not verified_ok:
                log_browser_event("movie_seat_verification_failed", task_id=task.task_id, missing=missing_sel)
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.FAILED,
                    error=f"Seat selection could NOT be verified in live seat map — seat(s) not marked selected: {', '.join(missing_sel)}",
                )

            self.engine.mark_consequential_executed(idem_key)
            task.note_step(
                f"Verified seat selection: {', '.join(req_seats)} at {selected_cinema_name} ({selected_showtime_str}). Stopped strictly before reservation/payment."
            )
            task.remaining_steps = ["User reviews selected seats & completes final booking/payment directly in Chrome"]
            out_ok = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_ok["message"] = (
                f"Verified selected seats {', '.join(req_seats)} for '{movie}' at {selected_cinema_name} ({selected_showtime_str})"
                + (f", total ₹{int(total_price):,}" if total_price > 0 else "")
                + ". Stopped safely before final booking and payment — please complete payment directly in Chrome."
            )
            return out_ok

        task.remaining_steps = [
            "User explicitly approves seat selection",
            "Verify seats toggled selected on seat map",
            "User completes final booking & payment directly in Chrome",
        ]
        return self.engine.request_user_authorization(
            task,
            category="movie_seat_selection",
            title=f"Movie Seat Review: {movie[:34]} ({', '.join(req_seats)})",
            review_summary=review,
            on_approve=_do_select_approved_seats_verified,
        )


# ── E. Deep Multi-Website Research Workflow (Phase 4) ────────────────────────

_DEEP_RESEARCH_PAGE_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
    .filter(h => h.offsetParent !== null)
    .map(h => clean(h.innerText))
    .filter(Boolean)
    .slice(0, 18);
  const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').trim();
  const lines = bodyText.split(/\n+/).map(clean).filter(l => l.length >= 4);
  return {
    url: location.href,
    title: clean(document.title || ''),
    headings,
    body_len: bodyText.length,
    scroll_height: Math.max(document.documentElement.scrollHeight || 0, document.body ? document.body.scrollHeight : 0),
    text_sample: bodyText.slice(0, 12000),
    lines: lines.slice(0, 180),
  };
})()"""


def _extract_structured_research_facts(lines: list[str], tables: list[list[list[str]]], full_text: str) -> dict[str, Any]:
    """Deterministically extract dates, fees, eligibility, duration & conditions verbatim from actual webpage text/tables.
    NEVER invents unavailable facts — explicitly lists missing fields."""
    all_lines: list[str] = list(lines or [])
    for tbl in (tables or []):
        for row in tbl:
            if isinstance(row, list) and row:
                all_lines.append(" | ".join(str(c) for c in row))

    dates: list[str] = []
    fees: list[str] = []
    eligibility: list[str] = []
    duration: list[str] = []
    conditions: list[str] = []

    date_re = re.compile(
        r"(?i)\b(?:\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{4}|"
        r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2},?\s+\d{4}|"
        r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})\b"
    )
    fee_re = re.compile(
        r"(?i)(?:(?:₹|rs\.?|inr|\$|usd|€)\s*[\d,]+(?:\.\d{1,2})?(?:\s*\+\s*gst)?|\bfree\s+(?:course|enrollment|tuition|to\s+audit|access)\b|\btuition\s*:\s*free\b)"
    )
    dur_re = re.compile(
        r"(?i)\b(\d{1,3}(?:\s*[-–to]+\s*\d{1,3})?\s*(?:weeks?|months?|days?|hours?|hrs?|years?|semesters?)|self[-\s]?paced)\b"
    )
    elig_re = re.compile(r"(?i)\b(eligib(?:le|ility)|prerequisit|minimum\s+qualification|who\s+(?:can|should)\s+apply|required\s+background|open\s+to\s+all|graduates?|undergraduates?|bachelor'?s)\b")
    cond_re = re.compile(r"(?i)\b(condition|terms|refund|certificate|certification|attendance|passing\s+(?:score|grade)|exam|assessment|scholarship|non[-\s]?refundable|mandatory)\b")

    def _add_unique(bucket: list[str], val: str, limit: int = 6) -> None:
        v = re.sub(r"\s+", " ", (val or "").strip())[:160]
        if v and v.lower() not in {x.lower() for x in bucket} and len(bucket) < limit:
            bucket.append(v)

    for ln in all_lines:
        if len(ln) > 260:
            # Split long paragraphs into sentences so extracted facts stay crisp
            segs = re.split(r"(?<=[.!?])\s+", ln)
        else:
            segs = [ln]
        for seg in segs:
            s = seg.strip()
            if len(s) < 4:
                continue
            if date_re.search(s) or re.search(r"(?i)\b(start\s+date|deadline|last\s+date|cohort|enrollment\s+closes|exam\s+date)\b", s):
                if date_re.search(s):
                    _add_unique(dates, s)
            if fee_re.search(s) or (re.search(r"(?i)\b(fee|fees|cost|price|tuition)\b", s) and re.search(r"(?i)(?:₹|rs\.?|inr|\$|free|\d{3,})", s)):
                _add_unique(fees, s)
            if dur_re.search(s):
                _add_unique(duration, s)
            if elig_re.search(s):
                _add_unique(eligibility, s)
            if cond_re.search(s):
                _add_unique(conditions, s)

    # Also capture normalized primary tokens for cross-source conflict comparison
    fee_tokens = sorted({re.sub(r"\s+", "", m.group(0)).upper() for m in fee_re.finditer(full_text or "")})[:5]
    dur_tokens = sorted({re.sub(r"\s+", " ", m.group(1)).lower() for m in dur_re.finditer(full_text or "")})[:5]
    date_tokens = sorted({re.sub(r"\s+", " ", m.group(0)).strip() for m in date_re.finditer(full_text or "")})[:6]

    missing_fields = []
    if not dates:
        missing_fields.append("dates")
    if not fees:
        missing_fields.append("fees")
    if not eligibility:
        missing_fields.append("eligibility")
    if not duration:
        missing_fields.append("duration")
    if not conditions:
        missing_fields.append("conditions")

    return {
        "dates": dates,
        "fees": fees,
        "eligibility": eligibility,
        "duration": duration,
        "conditions": conditions,
        "normalized_tokens": {
            "fees": fee_tokens,
            "duration": dur_tokens,
            "dates": date_tokens,
        },
        "missing_fields": missing_fields,
    }


def _analyze_research_conflicts_and_gaps(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare extracted facts across independent sources to detect conflicts & missing information."""
    conflicts: list[dict[str, Any]] = []
    missing_gaps: list[dict[str, Any]] = []

    for dim in ("fees", "duration", "dates"):
        by_src = []
        distinct_primary: set[str] = set()
        for s in sources:
            toks = ((s.get("facts") or {}).get("normalized_tokens") or {}).get(dim) or []
            if toks:
                primary = toks[0]
                distinct_primary.add(primary.lower())
                by_src.append({"source": s.get("title") or s.get("url"), "url": s.get("url"), "values": toks[:3]})
        if len(by_src) >= 2 and len(distinct_primary) >= 2:
            conflicts.append({
                "field": dim,
                "detail": f"Independent sources report different {dim}: " + " vs ".join(f"{x['source'][:35]} ({', '.join(x['values'])})" for x in by_src),
                "sources": by_src,
            })

    for s in sources:
        mf = (s.get("facts") or {}).get("missing_fields") or []
        if mf:
            missing_gaps.append({
                "source": s.get("title") or s.get("url"),
                "url": s.get("url"),
                "missing_fields": mf,
            })

    # Fields missing across ALL sources
    all_missing = []
    for fld in ("dates", "fees", "eligibility", "duration", "conditions"):
        if sources and all(fld in ((s.get("facts") or {}).get("missing_fields") or []) for s in sources):
            all_missing.append(fld)

    return {
        "conflicts": conflicts,
        "missing_by_source": missing_gaps,
        "missing_across_all_sources": all_missing,
    }


def _build_deep_research_report(
    *,
    topic: str,
    sources: list[dict[str, Any]],
    analysis: dict[str, Any],
    gate_notes: list[str],
) -> str:
    """Deterministic, source-backed multi-website research report (0 LLM calls, zero fabrication)."""
    lines = [f"DEEP MULTI-WEBSITE RESEARCH REPORT — {topic}", ""]
    lines.append(f"VERIFIED SOURCES READ ({len(sources)} independent page(s)):")
    for s in sources:
        f = s.get("facts") or {}
        lines.append(f"\n[{s['index']}] {s['title'] or s['url']}")
        lines.append(f"    URL: {s['url']}")
        lines.append(
            f"    Scroll & Dynamic Content: {s.get('scroll_passes', 0)} pass(es), "
            f"delta={s.get('total_scroll_delta_px', 0)}px, "
            f"dynamic_loaded={s.get('dynamic_content_loaded', False)}, "
            f"tables={len(s.get('tables') or [])}"
        )
        lines.append("    • Dates: " + ("; ".join(f["dates"][:3]) if f.get("dates") else "Not stated on page"))
        lines.append("    • Fees: " + ("; ".join(f["fees"][:3]) if f.get("fees") else "Not stated on page"))
        lines.append("    • Duration: " + ("; ".join(f["duration"][:3]) if f.get("duration") else "Not stated on page"))
        lines.append("    • Eligibility: " + ("; ".join(f["eligibility"][:2]) if f.get("eligibility") else "Not stated on page"))
        lines.append("    • Conditions: " + ("; ".join(f["conditions"][:2]) if f.get("conditions") else "Not stated on page"))

    conflicts = analysis.get("conflicts") or []
    lines.append("\nCONFLICTING INFORMATION ACROSS SOURCES:")
    if conflicts:
        for c in conflicts:
            lines.append(f"  - [{c['field'].upper()}] {c['detail']}")
    else:
        lines.append("  - No direct numeric conflicts detected among extracted fields.")

    lines.append("\nMISSING / UNAVAILABLE INFORMATION (NOT INVENTED):")
    gaps = analysis.get("missing_by_source") or []
    if gaps:
        for g in gaps:
            lines.append(f"  - {g['source']} ({g['url']}): missing {', '.join(g['missing_fields'])}")
    else:
        lines.append("  - All core dimensions (dates, fees, eligibility, duration, conditions) found across sources.")

    if gate_notes:
        lines.append("\nSKIPPED / RECOVERY NOTES:")
        for gn in gate_notes:
            lines.append(f"  - {gn}")
    return "\n".join(lines)


class ResearchWorkflow:
    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client

    def run(
        self,
        *,
        topic: str,
        urls: Optional[list[str]] = None,
        max_pages: int = 3,
        max_scroll_passes: int = 3,
        headed: bool = False,
        user_request: str = "",
    ) -> dict[str, Any]:
        # Optimize for 8 GB RAM: bounded <=3 tabs, reuse browser session, 0 unnecessary screenshots, 0 unnecessary LLM calls!
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        cap_pages = max(1, min(3, int(max_pages)))
        scroll_cap = max(1, min(4, int(max_scroll_passes)))
        exec_mode = "visible_chrome" if headed else "background_headless"
        task = self.engine.start_task(
            user_request or f"Deep research: {topic}",
            workflow="web_research",
            website=(urls[0] if urls else "web_search"),
            session_name=sess,
            remaining_steps=[
                "Gather independent source URLs",
                f"Open up to {cap_pages} tabs, deep-scroll dynamic content & extract dates/fees/eligibility/duration/conditions",
                "Cross-check sources for conflicts & missing information",
            ],
        )
        task.extracted_data["execution_mode"] = exec_mode

        target_urls: list[str] = []
        seen_urls: set[str] = set()
        for raw_u in (urls or []):
            u = (raw_u or "").strip()
            if u.startswith("http") and u not in seen_urls:
                seen_urls.add(u)
                target_urls.append(u)
            if len(target_urls) >= cap_pages:
                break
        gate_notes: list[str] = []

        try:
            if not target_urls:
                discovered = discover_urls_for_query(topic, max_results=max(5, cap_pages + 3))
                seen_hosts: set[str] = set()
                for item in discovered:
                    u = item.get("url") or ""
                    host = (urlparse(u).hostname or "").lower()
                    if u and u not in seen_urls and (not host or host not in seen_hosts):
                        seen_urls.add(u)
                        if host:
                            seen_hosts.add(host)
                        target_urls.append(u)
                    if len(target_urls) >= cap_pages:
                        break
                if not target_urls:
                    clean_q = _clean_search_query(topic)
                    search_url = f"https://www.bing.com/search?q={quote_plus(clean_q)}"
                    r_s = self.client.open(search_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    if r_s.cancelled:
                        return self.engine.stop_current_task("ULTRON STOP")
                    if r_s.ok:
                        obs_s = self.engine.observe_page(task)
                        if obs_s.gate_type in ("captcha", "login"):
                            gate_notes.append(f"Search page gated ({obs_s.gate_type}): {obs_s.url}")
                        else:
                            links = _extract_js_list(self.client, _EXTRACT_SEARCH_LINKS_JS, task=task, engine=self.engine)
                            for lnk in links:
                                u = str(lnk.get("url") or "").strip() if isinstance(lnk, dict) else ""
                                if u and u not in seen_urls:
                                    seen_urls.add(u)
                                    target_urls.append(u)
                                if len(target_urls) >= cap_pages:
                                    break
                task.note_step(f"Found {len(target_urls)} independent candidate source URL(s)")

            sources: list[dict[str, Any]] = []
            wall_deadline = time.monotonic() + 55.0
            first_opened = False
            for idx, u in enumerate(target_urls, start=1):
                if self.engine.is_cancelled():
                    return self.engine.stop_current_task("ULTRON STOP")
                if sources and time.monotonic() >= wall_deadline:
                    break
                # REAL MULTI-TAB RESEARCH bounded strictly to <=3 tabs (reuses active browser session!)
                if not first_opened:
                    _trim_extra_tabs(self.client, task, self.engine, keep=1)
                    r_o = self.client.open(u, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                    first_opened = True
                else:
                    r_o = self.client.tab_new(u, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if not r_o.ok:
                    gate_notes.append(f"Failed to load source {idx} ({u}): {r_o.error[:100]}")
                    continue

                obs = self.engine.observe_page(task)
                if obs.gate_type in ("captcha", "login"):
                    gate_notes.append(f"Skipped gated source ({obs.gate_type}): {obs.url}")
                    continue

                # Dismiss safe cookie/newsletter modals so full article text is accessible
                dm_r = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += dm_r.cli_commands

                # Capture initial page size BEFORE deep scrolling to verify dynamic content loading
                pre_snap = _eval_js_dict(self.client, _DEEP_RESEARCH_PAGE_JS, task=task, engine=self.engine)
                init_body_len = int(pre_snap.get("body_len") or 0)
                init_height = int(pre_snap.get("scroll_height") or 0)

                # Reject obvious HTTP 404 / error pages cleanly (failure recovery — continue to remaining sources!)
                t_low = (obs.title or "").lower()
                if any(k in t_low for k in ("404", "not found", "access denied", "500 internal server")):
                    if init_body_len < 300:
                        gate_notes.append(f"Skipped error page '{obs.title}' ({obs.url})")
                        continue

                # Deep verified scrolling (up to scroll_cap passes) to trigger lazy/dynamic content!
                scroll_deltas: list[int] = []
                for _sp in range(scroll_cap):
                    if self.engine.is_cancelled():
                        return self.engine.stop_current_task("ULTRON STOP")
                    sc = self.engine.interactions.scroll_verified(direction="down", px=800, session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += sc.cli_commands
                    delta = int((sc.postcondition or {}).get("delta") or 0)
                    if sc.verified and delta > 0:
                        scroll_deltas.append(delta)
                        time.sleep(0.28)
                    else:
                        break

                post_snap = _eval_js_dict(self.client, _DEEP_RESEARCH_PAGE_JS, task=task, engine=self.engine)
                final_body_len = int(post_snap.get("body_len") or init_body_len)
                final_height = int(post_snap.get("scroll_height") or init_height)
                dynamic_loaded = (final_body_len > init_body_len + 40) or (final_height > init_height + 60)

                full_txt = str(post_snap.get("text_sample") or "")
                lines = post_snap.get("lines") if isinstance(post_snap.get("lines"), list) else []
                tables = _extract_js_list(self.client, _EXTRACT_TABLES_JS, task=task, engine=self.engine)

                inj = detect_prompt_injection(full_txt)
                if inj:
                    log_browser_event("prompt_injection_detected", task_id=task.task_id, url=obs.url[:160], hits=inj)

                facts = _extract_structured_research_facts(lines, tables, full_txt)
                sources.append({
                    "index": len(sources) + 1,
                    "url": obs.url,
                    "title": obs.title or post_snap.get("title") or obs.url,
                    "headings": (post_snap.get("headings") or [])[:10],
                    "excerpt": full_txt[:2400],
                    "tables": tables[:4],
                    "facts": facts,
                    "scroll_verified": bool(scroll_deltas),
                    "scroll_passes": len(scroll_deltas),
                    "scroll_deltas": scroll_deltas,
                    "total_scroll_delta_px": sum(scroll_deltas),
                    "initial_body_len": init_body_len,
                    "final_body_len": final_body_len,
                    "dynamic_content_loaded": dynamic_loaded,
                    "prompt_injection_flagged": bool(inj),
                })
                task.note_step(
                    f"Tab {len(sources)}: Deep-read '{(obs.title or obs.url)[:46]}' "
                    f"({len(scroll_deltas)} scroll pass(es), +{sum(scroll_deltas)}px, dynamic={dynamic_loaded})"
                )

            if not sources:
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.FAILED,
                    error="Could not read any accessible sources for this research topic. " + "; ".join(gate_notes),
                )

            # Inspect open tabs count to verify bounded multi-tab state (<= 3 tabs!)
            tl = self.client.tabs_list(session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            open_tabs = (tl.data.get("tabs") or []) if (tl.ok and isinstance(tl.data, dict)) else []

            analysis = _analyze_research_conflicts_and_gaps(sources)
            report = _build_deep_research_report(
                topic=topic, sources=sources, analysis=analysis, gate_notes=gate_notes
            )

            task.extracted_data["topic"] = topic
            task.extracted_data["open_tabs_count"] = len(open_tabs)
            task.extracted_data["open_tabs"] = [{"tabId": t.get("tabId"), "url": t.get("url"), "title": t.get("title")} for t in open_tabs if isinstance(t, dict)]
            task.extracted_data["verified_sources"] = [
                {
                    "title": s["title"],
                    "url": s["url"],
                    "headings": s["headings"],
                    "facts": s["facts"],
                    "tables_count": len(s["tables"]),
                    "tables": s["tables"],
                    "scroll_verified": s["scroll_verified"],
                    "scroll_passes": s["scroll_passes"],
                    "total_scroll_delta_px": s["total_scroll_delta_px"],
                    "dynamic_content_loaded": s["dynamic_content_loaded"],
                    "prompt_injection_flagged": s["prompt_injection_flagged"],
                }
                for s in sources
            ]
            task.extracted_data["conflicts"] = analysis["conflicts"]
            task.extracted_data["missing_by_source"] = analysis["missing_by_source"]
            task.extracted_data["missing_across_all_sources"] = analysis["missing_across_all_sources"]
            task.extracted_data["gate_notes"] = gate_notes
            task.extracted_data["report"] = report
            task.note_step(
                f"Synthesized zero-LLM verified report across {len(sources)} source(s) "
                f"({len(analysis['conflicts'])} conflict(s), {len(open_tabs)} tab(s), mode={exec_mode})"
            )
            task.remaining_steps = []
            out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            mode_note = "[Mode: Background Headless Research] " if not headed else f"[Mode: Visible Chrome ({len(open_tabs)} tab(s))] "
            out["message"] = mode_note + report
            return out
        finally:
            if not headed and sess == AgentBrowserClient.SESSION_RESEARCH:
                try:
                    self.client.close(session=sess)
                except Exception:
                    pass


# ── Unified Workflow Manager Singleton ───────────────────────────────────────

class BrowserWorkflowManager:
    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.shopping = ShoppingWorkflow(self.engine)
        self.train = TrainWorkflow(self.engine)
        self.flight = FlightWorkflow(self.engine)
        self.food = FoodGroceryWorkflow(self.engine)
        self.grocery = self.food
        self.movie = MovieWorkflow(self.engine)
        self.research = ResearchWorkflow(self.engine)
        self.forms = get_browser_form_engine()


_WORKFLOW_MGR: Optional[BrowserWorkflowManager] = None


def get_browser_workflow_manager() -> BrowserWorkflowManager:
    global _WORKFLOW_MGR
    if _WORKFLOW_MGR is None:
        _WORKFLOW_MGR = BrowserWorkflowManager()
    return _WORKFLOW_MGR
