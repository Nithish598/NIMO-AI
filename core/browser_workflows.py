# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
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
        "login": "https://www.flipkart.com/account/login",
    },
    "amazon": {
        "name": "Amazon",
        "search": "https://www.amazon.in/s?k={q}",
        "orders": "https://www.amazon.in/gp/your-account/order-history",
        "cart": "https://www.amazon.in/gp/cart/view.html",
        "login": "https://www.amazon.in/gp/sign-in.html",
    },
    "meesho": {
        "name": "Meesho",
        "search": "https://www.meesho.com/search?q={q}",
        "orders": "https://www.meesho.com/orders",
        "cart": "https://www.meesho.com/checkout/cart",
        "login": "https://www.meesho.com/auth",
    },
    "shopsy": {
        "name": "Shopsy",
        "search": "https://www.shopsy.in/search?q={q}",
        "orders": "https://www.shopsy.in/account/orders",
        "cart": "https://www.shopsy.in/viewcart",
        "login": "https://www.shopsy.in/login",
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
        "delivery_home": "https://www.zomato.com/delivery",
    },
    "blinkit": {
        "name": "Blinkit",
        "category": "grocery",
        "search": "https://blinkit.com/s/?q={q}",
    },
    "zepto": {
        "name": "Zepto",
        "category": "grocery",
        "search": "https://www.zepto.com/search?query={q}",
    },
}


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (s or "").strip().lower()).strip("_")[:64]


def _token_overlap_score(needle: str, haystack: str) -> float:
    n_toks = [t for t in re.findall(r"[a-z0-9]+", (needle or "").lower()) if len(t) >= 2 or t.isdigit()]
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


_BRAND_KEYWORDS = (
    "samsung", "oneplus", "realme", "vivo", "iqoo", "nothing", "redmi", "xiaomi",
    "motorola", "moto", "poco", "apple", "iphone", "pixel", "oppo", "lava", "cmf",
    "honor", "infinix", "tecno", "asus", "hp", "dell", "lenovo", "acer", "sony",
    "boat", "jbl", "noise", "fire-boltt", "bose", "anker",
)

_SPEC_KEYWORDS = (
    "5g", "amoled", "oled", "poled", "snapdragon", "dimensity", "helio", "exynos",
    "gaming", "ois", "120hz", "144hz", "curved", "waterproof", "ip68", "ip69",
    "fast charging", "wireless charging", "camera", "nfc",
)

_GENERIC_SHOPPING_WORDS = frozenset({
    "mobile", "mobiles", "phone", "phones", "smartphone", "smartphones",
    "smart", "laptop", "laptops", "tablet", "tablets", "earbuds", "earbud",
    "headphones", "headphone", "watch", "smartwatch", "tv", "television",
    "5g", "4g", "amoled", "oled", "gaming", "camera", "android", "ram", "rom",
    "storage", "battery", "processor", "snapdragon", "dimensity", "gb", "tb", "mah",
    "fast", "charging", "curved", "display", "waterproof", "ip68", "ois", "120hz",
})


def parse_spec_requirements(text: str) -> dict[str, Any]:
    """Extract structured hardware/product spec requirements from English/Tanglish/Tamil text at 0 LLM tokens."""
    s = (text or "").strip()
    low = s.lower()
    min_ram_gb: Optional[int] = None
    min_storage_gb: Optional[int] = None
    min_battery_mah: Optional[int] = None

    m_ram = re.search(r"\b(\d{1,2})\s*gb\s*ram\b", low)
    if m_ram:
        v = int(m_ram.group(1))
        if 2 <= v <= 32:
            min_ram_gb = v

    m_sto = re.search(r"\b(\d{2,4})\s*(gb|tb)\s*(?:rom|storage|internal)?\b", low)
    if m_sto:
        raw_v = int(m_sto.group(1))
        unit = m_sto.group(2)
        # Skip if that exact match was actually RAM (e.g. '12 gb ram')
        after = low[m_sto.end():m_sto.end() + 8]
        if not re.match(r"^\s*ram\b", after):
            gb_v = raw_v * 1024 if unit == "tb" else raw_v
            if gb_v >= 32:
                min_storage_gb = gb_v

    m_bat = re.search(r"\b(\d{4,5})\s*mah\b", low)
    if m_bat:
        bv = int(m_bat.group(1))
        if 2000 <= bv <= 25000:
            min_battery_mah = bv

    spec_kws: list[str] = []
    for kw in _SPEC_KEYWORDS:
        if re.search(r"(?:^|\b)" + re.escape(kw) + r"(?:\b|$)", low):
            spec_kws.append(kw)

    brand = ""
    for br in _BRAND_KEYWORDS:
        if re.search(r"(?:^|\b)" + re.escape(br) + r"(?:\b|$)", low):
            brand = br
            break

    return {
        "min_ram_gb": min_ram_gb,
        "min_storage_gb": min_storage_gb,
        "min_battery_mah": min_battery_mah,
        "spec_keywords": spec_kws,
        "brand": brand,
        "has_constraints": bool(min_ram_gb or min_storage_gb or min_battery_mah or spec_kws or brand),
    }


def _is_generic_category_query(clean_q: str) -> bool:
    """Return True for category discovery queries ('mobile phones', '8GB RAM 5G smartphone'),
    False when the user named a specific product model ('Nothing Phone (4b)', 'OnePlus Nord CE 6 Lite 5G')."""
    toks = [t for t in re.findall(r"[a-z0-9]+", (clean_q or "").lower()) if t]
    if not toks:
        return True
    non_generic: list[str] = []
    for t in toks:
        if t in _GENERIC_SHOPPING_WORDS:
            continue
        if re.fullmatch(r"\d{1,5}(?:gb|tb|mah|hz|mp|w)?", t):
            continue
        non_generic.append(t)
    # Only a brand word + generic category ('samsung 5g mobile') is still a category discovery search!
    if not non_generic:
        return True
    if len(non_generic) == 1 and non_generic[0] in _BRAND_KEYWORDS:
        return True
    return False


def _has_explicit_cart_intent(text: str) -> bool:
    low = (text or "").lower()
    return bool(
        re.search(
            r"(?:\b(?:add\s+(?:it\s+|this\s+)?to\s+(?:my\s+)?cart|cart(?:-la|\s+la|\s+add)|add\s+into\s+cart|"
            r"put\s+in\s+cart|prepare\s+checkout|buy\s+this|select\s+this|add\s+pannu|cart-la\s+podu|"
            r"order\s+(?:potru|potturu|podu|podunga|pannu|panna)|potru|potturu)\b|"
            r"கார்ட்|சேர்க்க|சேர்)",
            low,
        )
    )


def _clean_shopping_query_text(source_text: str) -> str:
    """Translate Tamil/Tanglish shopping phrases into crisp English e-commerce search keywords
    so conversational filler ('oru nalla mobile thedi kodu', 'cart-la add pannu', 'order potru')
    NEVER gets typed into Flipkart/Amazon search bars."""
    cq = (source_text or "").strip()
    if not cq:
        return ""
    # Fix common squashed voice-transcription words so product matching works cleanly
    typo_fixes = (
        (r"(?i)\bbareanatomy\b", "bare anatomy"),
        (r"(?i)\bantidanruff\b", "anti dandruff"),
        (r"(?i)\bantidandruff\b", "anti dandruff"),
        (r"(?i)\bantihairfall\b", "anti hairfall"),
        (r"(?i)\brupess\b", "rupees"),
    )
    for pat, rep in typo_fixes:
        cq = re.sub(pat, rep, cq)
    # Map common Tamil script nouns before stripping Tamil filler words
    tamil_map = (
        (r"ஸ்மார்ட்போன்(?:கள்)?", " smartphone "),
        (r"மொபைல்(?:கள்)?|போன்(?:கள்)?", " mobile "),
        (r"லேப்டாப்(?:கள்)?", " laptop "),
        (r"இயர்பட்ஸ்|ஹெட்போன்", " earbuds "),
        (r"வாட்ச்", " smartwatch "),
    )
    for pat, rep in tamil_map:
        cq = re.sub(pat, rep, cq)
    # Remove Tamil script filler / suffix / action tokens (e.g. '-ஐ', 'கார்ட்டில்', 'சேர்க்கவும்', 'தேடு')
    cq = re.sub(r"-[\u0B80-\u0BFF]+", " ", cq)
    cq = re.sub(r"[\u0B80-\u0BFF]+", " ", cq)

    # Strip trailing comparison price/rating tags like '— ₹29,999' or '(price ₹29,999)'
    cq = re.sub(r"(?i)\s*(?:—|–|-)\s*(?:₹|rs\.?|inr)\s*[\d,]+.*$", " ", cq)
    cq = re.sub(r"(?i)\(\s*price\s*(?:₹|rs\.?|inr)?\s*[\d,]+\s*\)", " ", cq)
    # Strip explicit budget range phrases ('between 20000 and 30000', '20k to 30k', '₹20,000 - ₹30,000')
    cq = re.sub(
        r"(?i)(?:between\s+)?(?:₹|rs\.?|inr)?\s*\d[\d,]*(?:\.\d+)?\s*k?\s*(?:to|and|-|–|—)\s*(?:₹|rs\.?|inr)?\s*\d[\d,]*(?:\.\d+)?\s*k?(?:\s*(?:rupees?|rs\.?|inr|budget(?:-kulla|\s+kulla)?))?",
        " ",
        cq,
    )
    # Strip currency / Tanglish budget phrases (note: '₹' is non-word so NEVER guard it with '\b'!)
    cq = re.sub(
        r"(?i)(?:(?:under|below|within|around|about|upto|up\s+to|with|for|at|budget(?:-kulla|\s+kulla|\s+of)?)\s*)?(?:₹|rs\.?|inr)\s*[\d,]+k?(?:\s*(?:budget(?:-kulla|\s+kulla)?|kulla))?",
        " ",
        cq,
    )
    cq = re.sub(r"(?i)(?:\b(?:with|for|at)\s+)?\b\d[\d,]*k?\s*(?:-?\s*kulla|rupees?|rupess|rupa|rs\.?|inr)\b", " ", cq)
    # Strip multi-word English & Tanglish intent wrappers before single-token cleanup
    cq = re.sub(
        r"(?i)\b(?:open\s+found\s+product\s+page\s+for|direct\s+page\s+order\s+prepare\s+for|"
        r"1\s+right\s+option\s+already\s+parsed|already\s+parsed|add(?:\s+it)?\s+(?:in)?to\s+(?:my\s+)?cart|"
        r"verify(?:\s+the)?\s+cart|do\s+not\s+place(?:\s+the)?\s+order|order\s+poda\s+vendam|"
        r"order\s+(?:potru|potturu|podu|podunga|pannu)|"
        r"checkout\s+poga\s+vendam|cart(?:-la|\s+la)\s+add(?:\s+pannitu|\s+pannu)?|"
        r"search\s+panni|thedi\s+kodu|thedi\s+kudu|spec\s+comparison|current\s+offers(?:\s+analysis)?)\b",
        " ",
        cq,
    )
    # Strip Tanglish accusative/locative suffixes attached to nouns ('mobile-ai' -> 'mobile', 'phone-a' -> 'phone', 'flipkart-la' -> '')
    cq = re.sub(r"(?i)\b(?:amazon|flipkart|meesho|shopsy|shopsee)(?:-(?:la|le|il)|(?:\s+la))?\b", " ", cq)
    cq = re.sub(r"(?i)\b([a-z0-9]{3,})-(?:ai|a|la|le|ku|kku|oda|kulla)\b", r"\1", cq)
    # Clean natural-language wrappers (English & Tanglish) so search receives crisp product keywords
    cq = re.sub(
        r"(?i)\b(?:ultron|please|search(?:\s+for)?|find(?:\s+me)?|show(?:\s+me)?|give(?:\s+me)?|list|suggest|buy|order|shop(?:\s+for)?|"
        r"compare|comparison|best|top|latest|today|india|reviews?|specs?|specifications?|offers?|analysis|current|"
        r"prepare\s+checkout|checkout|cart|add|into|check\s+price|price|amount|budget|"
        r"under\s*[\d,]+k?|below\s*[\d,]+k?|within\s*[\d,]+k?|around\s*[\d,]+k?|"
        r"rating\s*(?:above|over|>=)?\s*\d(?:\.\d)?\+?|above\s+\d(?:\.\d)?\s*stars?|"
        r"oru|nalla|thedi|thedu|kodu|kudu|sollu|paaru|venum|vangi|vaangi|eduthu|"
        r"irukkura|irukka|mela|keezha|kulla|mathum|matrum|illa|enna|entha|indha|andha|"
        r"seiyya|serkkavum|pannitu|pannu|panni|poda|podu|podunga|potru|potturu|vendam|poga|kaattu|kitta|la|ai)\b",
        " ",
        cq,
    )
    # Remove leftover count words and leading/trailing articles/prepositions
    cq = re.sub(
        r"(?i)\b(?:the|a|an|some|any|distinct|eligible|good|nice|options?|products?|items?|"
        r"one|two|three|four|five|six|seven|eight|nine|ten|on|in|for|with|and|from|to|of|my|me|this|that)\b",
        " ",
        cq,
    )
    cq = re.sub(r"(?i)^\s*\d{1,2}\s+(?=[a-z])", " ", cq)
    cq = re.sub(r"(?i)\b\d{1,2}\s+(?=(?:mobile|phone|smartphone|laptop|earbud|watch|tv|tablet|headphone)s?\b)", " ", cq)
    cq = re.sub(r"[,.;:!?₹/\\]+", " ", cq)
    cq = re.sub(r"\s+", " ", cq).strip()
    return cq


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
    """Extract clean shopping query, platform, budget range, specs, rating, count, variant, and quantity at 0 LLM tokens."""
    txt = (raw_text or "").strip()
    q_hint = (query_hint or "").strip()
    meta_txt = f"{q_hint} {txt}".strip() if (q_hint and txt and q_hint.lower() not in txt.lower()) else (txt or q_hint)
    plat = normalize_ecommerce_site(site, url, meta_txt)
    rng_min, rng_max = parse_budget_range_inr(meta_txt)
    budget = max_budget if max_budget is not None else (rng_max if rng_max is not None else parse_budget_inr(meta_txt))
    min_budget = rng_min if (rng_min is not None and (budget is None or rng_min < budget)) else None
    rating = min_rating if min_rating is not None else parse_min_rating(meta_txt)
    qty = quantity if quantity and int(quantity) > 1 else parse_quantity_from_text(meta_txt, default=1)
    req_count = parse_requested_count(meta_txt, default=5, max_count=5)
    specs_req = parse_spec_requirements(meta_txt)
    low_txt = meta_txt.lower()
    wants_cheapest = bool(re.search(r"\b(cheapest|lowest\s+price|low\s+to\s+high|most\s+affordable|entry\s+level|kammi\s+price)\b", low_txt))
    wants_best_in_tier = (not wants_cheapest) and bool(
        re.search(r"\b(best|top|compare|good|nalla|flagship|recommended|five|three|four|\d+\s+best)\b", low_txt)
    )

    # Prefer explicit caller `query_hint` when present so Tanglish `goal` never pollutes search terms!
    clean_q = _clean_shopping_query_text(q_hint) if q_hint else _clean_shopping_query_text(txt)
    if len(clean_q) < 2 and txt:
        clean_q = _clean_shopping_query_text(txt)
    if len(clean_q) < 2:
        # If user only gave brand/specs (e.g. '8GB RAM 5G'), fall back cleanly to 'mobile' if phone specs exist
        if specs_req.get("min_ram_gb") or specs_req.get("min_battery_mah") or "5g" in (specs_req.get("spec_keywords") or []):
            clean_q = "5G mobile"
        else:
            clean_q = q_hint or txt

    # Normalize redundant trailing 'mobile'/'phone' after a specific model name when adding to cart
    # (e.g. 'OnePlus Nord CE 6 Lite 5G mobile' -> 'OnePlus Nord CE 6 Lite 5G')
    if not _is_generic_category_query(clean_q):
        stripped_tail = re.sub(r"(?i)\s+(?:mobile|smartphone|phone)$", "", clean_q).strip()
        if len(stripped_tail) >= 4 and not _is_generic_category_query(stripped_tail):
            clean_q = stripped_tail

    var_str = (variant or "").strip()
    if not var_str and not _is_generic_category_query(clean_q):
        found_vars: list[str] = []
        m_size = re.search(r"\bsize\s*[:=]?\s*(xxxl|xxl|xl|xs|[sml]|\d{2})\b", meta_txt, re.I)
        if m_size:
            found_vars.append(m_size.group(1).upper())
        m_mem = re.search(r"\b(\d{1,2}\s*gb\s*(?:ram)?(?:\s*/\s*\d{2,3}\s*gb)?|\d{2,3}\s*gb\s*(?:rom|storage)?)\b", meta_txt, re.I)
        if m_mem:
            found_vars.append(re.sub(r"\s+", " ", m_mem.group(1).strip()))
        var_str = ", ".join(found_vars)
    elif not var_str:
        # Still extract explicit size/memory on generic queries for Phase 3 parser compatibility
        found_vars = []
        m_size = re.search(r"\bsize\s*[:=]?\s*(xxxl|xxl|xl|xs|[sml]|\d{2})\b", meta_txt, re.I)
        if m_size:
            found_vars.append(m_size.group(1).upper())
        m_mem = re.search(r"\b(\d{1,2}\s*gb\s*(?:ram)?(?:\s*/\s*\d{2,3}\s*gb)?|\d{2,3}\s*gb\s*(?:rom|storage)?)\b", meta_txt, re.I)
        if m_mem:
            found_vars.append(re.sub(r"\s+", " ", m_mem.group(1).strip()))
        var_str = ", ".join(found_vars)

    return {
        "platform": plat,
        "platform_name": ECOMMERCE_PLATFORMS.get(plat, {}).get("name", plat.title()),
        "clean_query": clean_q,
        "is_generic_query": _is_generic_category_query(clean_q),
        "min_budget": min_budget,
        "max_budget": budget,
        "min_rating": rating,
        "requested_count": req_count,
        "requested_specs": specs_req,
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
    # If Gemini Live passed a bilingual "Tamil | English" goal (e.g. "Zeptoல ... | Order some snacks on Zepto"),
    # prefer the clean English/Latin segment for search extraction while keeping full text for platform/diet detection!
    search_src = txt
    if "|" in txt:
        parts = [p.strip() for p in txt.split("|") if p.strip()]
        latin_parts = [p for p in parts if len(re.findall(r"[A-Za-z]{2,}", p)) >= 1]
        if latin_parts:
            # Prefer the part with highest ratio of Latin characters (clean English translation)
            search_src = max(
                latin_parts,
                key=lambda p: (len(re.findall(r"[A-Za-z]", p)) / max(1, len(p)), len(re.findall(r"[A-Za-z]{2,}", p))),
            )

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
        m_loc = re.search(r"\b(?:in|near|at|deliver\s+to)\s+([A-Za-z][A-Za-z\s]{2,28}?)(?:\s+(?:under|below|on|from|with|rating)|$)", search_src, re.I)
        if m_loc:
            cand = m_loc.group(1).strip()
            if cand.lower() not in ("swiggy", "zomato", "blinkit", "zepto", "chrome", "tamil", "english"):
                loc = cand

    # Map common Tamil-only food/grocery terms when no English search words exist
    _ta_food_map = (
        ("சிக்கன் பிரியாணி", "chicken biryani"),
        ("மட்டன் பிரியாணி", "mutton biryani"),
        ("வெஜ் பிரியாணி", "veg biryani"),
        ("பிரியாணி", "biryani"),
        ("ஸ்நாக்ஸ்", "snacks"),
        ("தின்பண்ட", "snacks"),
        ("சிப்ஸ்", "chips"),
        ("பிஸ்கட்", "biscuits"),
        ("சாக்லேட்", "chocolate"),
        ("பால்", "milk"),
        ("வெங்காயம்", "onion"),
        ("தக்காளி", "tomato"),
        ("முட்டை", "eggs"),
        ("ரொட்டி", "bread"),
        ("பழம்", "fruits"),
        ("காய்கறி", "vegetables"),
        ("தோசை", "dosa"),
        ("இட்லி", "idli"),
        ("பீட்சா", "pizza"),
        ("பர்கர்", "burger"),
    )
    q_work = search_src
    if len(re.findall(r"[A-Za-z]{3,}", re.sub(r"(?i)\b(?:swiggy|zomato|blinkit|zepto|ultron)\b", "", q_work))) == 0:
        for ta_k, en_v in _ta_food_map:
            if ta_k in txt:
                q_work = en_v
                break

    # Strip non-ASCII (Tamil/Hindi) words when clean English tokens are present so we NEVER paste Tamil sentences into Zepto/Blinkit!
    if re.search(r"[A-Za-z]{2,}", q_work):
        q_work = re.sub(r"[^\x00-\x7F₹]+", " ", q_work)

    clean_q = re.sub(r"\([^)]*(?:₹|rs\.?|inr|\d+\s*(?:g|kg|ml|l))[^)]*\)", " ", q_work, flags=re.I)
    clean_q = re.sub(r"\[[^\]]+\]", " ", clean_q)
    clean_q = re.sub(
        r"(?i)\b(?:ultron|please|order|buy|add|get\s+me|want\s+to|find|search\s+for|compare|best|top|some|any|good|"
        r"random(?:a|-a|\s+ma)?|edhavadhu|yedhavadhu|edhaachum|whichever|"
        r"restaurants?|groceries|grocery|to\s+(?:my\s+)?cart|into\s+(?:my\s+)?cart|and\s+proceed(?:\s+to\s+(?:checkout|payment|review))?|"
        r"proceed\s+to\s+(?:checkout|payment|review)|and\s+change\s+quantity\s+to\s+\d+|change\s+quantity\s+to\s+\d+|"
        r"and\s+show\s+me\s+checkout|show\s+me\s+checkout|"
        r"\d+\s*(?:packs?|packets?|pcs|pieces?|bottles?|boxes?)\s*(?:of)?|"
        r"(?:in|on|at|from)\s+(?:swiggy|zomato|blinkit|zepto)|(?:swiggy|zomato|blinkit|zepto)(?:-la|\s+la)?|"
        r"under\s*(?:₹|rs\.?|inr)?\s*[\d,]+k?|below\s*(?:₹|rs\.?|inr)?\s*[\d,]+k?|within\s*(?:₹|rs\.?|inr)?\s*[\d,]+k?|"
        r"free\s+delivery|fast\s+delivery|rating\s*(?:above|over|>=)?\s*\d(?:\.\d)?\+?|pannu|podu|poda|podunga|kudu|kaattu|venum)\b",
        " ",
        clean_q,
    )
    clean_q = re.sub(r"[,.;:!?|]+", " ", clean_q)
    clean_q = re.sub(r"\b(?:and|from|to|the|a|an|for|of|in|on|my|me)\b$", "", clean_q, flags=re.I)
    clean_q = re.sub(r"^(?:and|from|to|the|a|an|for|of|in|on|my|me)\b", "", clean_q, flags=re.I)
    clean_q = re.sub(r"\s+", " ", clean_q).strip()
    if len(clean_q) < 2:
        clean_q = re.sub(r"[^\x00-\x7F]+", " ", search_src).strip() or txt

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
  window.__ultronCardSeq = window.__ultronCardSeq || 1;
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
    return m ? parseFloat(m[1].replace(/,/g, '')) : null;
  };
  const out = [];
  const seen = new Set();
  const isAmazonHost = /amazon\./i.test(location.hostname || '');
  // Support Amazon, Flipkart (2026 DOM + legacy), Meesho, Shopsy, and generic e-commerce product cards
  const selectors = isAmazonHost
    ? ['[data-component-type="s-search-result"]']
    : [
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
    if (txt.length < 12 || txt.length > 2600) continue;

    // Selling price: on Amazon prefer structured non-strikethrough `.a-price` so MRP/EMI NEVER leaks in!
    let priceText = '';
    let priceNum = null;
    if (isAmazonHost) {
      const offEl = card.querySelector('.a-price:not([data-a-strike="true"]) .a-offscreen');
      const wholeEl = card.querySelector('.a-price:not([data-a-strike="true"]) .a-price-whole');
      if (offEl) {
        const pOff = parsePrice(clean(offEl.innerText || offEl.textContent || ''));
        if (pOff !== null) { priceNum = pOff; priceText = `₹${Math.round(pOff).toLocaleString('en-IN')}`; }
      }
      if (priceNum === null && wholeEl) {
        const wClean = clean(wholeEl.innerText || '').replace(/[^\d,]/g, '');
        if (wClean) { priceNum = parseFloat(wClean.replace(/,/g, '')); priceText = `₹${wClean}`; }
      }
    }
    if (priceNum === null) {
      const priceM = txt.match(/(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?/i);
      if (priceM) {
        priceText = priceM[0];
        priceNum = parsePrice(priceM[0]);
      }
    }
    if (priceNum === null) continue;

    // Extract clean product title — check Amazon h2, Flipkart 2026 (.RG5Slk), legacy (.KzDlHZ/.wjcEIp), headings, and img[alt]
    const titleEl = card.querySelector('.RG5Slk, .KzDlHZ, .wjcEIp, h2 a span, h2 span, h2 a, h2, h3, .product-title, [data-testid*="title" i], [class*="ProductTitle" i], a[title]');
    const imgEl = card.querySelector('img.s-image, img[src*="rukminim"], img[src*="flixcart"], img[src*="media-amazon"], img[alt]:not([alt=""]), img');
    const imgAlt = imgEl ? stripBadges(imgEl.getAttribute('alt') || '') : '';
    let title = stripBadges(titleEl ? (titleEl.getAttribute('title') || walkText(titleEl)) : '');
    if ((!title || title.length < 3 || title.length > 165) && imgAlt && imgAlt.length >= 4 && !/^(image|image placeholder|product|flipkart|assured)$/i.test(imgAlt)) {
      title = imgAlt;
    }
    if (!title || title.length < 3) {
      const leaf = Array.from(card.querySelectorAll('div, span, a')).find(el => {
        if (el.children.length > 0) return false;
        const t = stripBadges(el.innerText || '');
        return t.length >= 6 && t.length <= 125 && !/^(?:₹|Rs\.?|INR|\$|\d[\d,]*\s*(?:Ratings?|Reviews?)|%|\d\.\d|Lowest price|Super Deals|Hot Deal|Off on Exchange|Bank Offer)/i.test(t);
      });
      title = leaf ? stripBadges(leaf.innerText || '') : stripBadges(txt.slice(0, 95));
    }
    if (!title || title.length < 3) continue;

    const linkEl = card.querySelector('a[href*="/p/"], a[href*="/dp/"]') || card.querySelector('h2 a[href]') || card.querySelector('a[href]') || (card.tagName === 'A' ? card : null);
    let href = linkEl ? (linkEl.href || '') : '';
    let pid = (card.getAttribute('data-id') || card.getAttribute('data-asin') || '').trim();
    if (!pid && href) {
      const pm = href.match(/[?&]pid=([A-Z0-9]+)/i) || href.match(/\/dp\/([A-Z0-9]{10})/i);
      if (pm) pid = pm[1];
    }
    // Canonical Amazon /dp/<ASIN> URL avoids broken /sspa/click ad redirects and guarantees exact ASIN match!
    if (isAmazonHost && pid && /^[A-Z0-9]{10}$/i.test(pid) && (!href || /\/sspa\/click/i.test(href) || !/\/dp\//i.test(href))) {
      href = `${location.origin}/dp/${pid}`;
    }
    const dedupKey = pid ? `pid:${pid.toLowerCase()}` : `t:${title.toLowerCase()}`;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);

    const isSponsored = Boolean(
      card.classList.contains('AdHolder') ||
      /\bsponsored\b/i.test(txt.slice(0, 180)) ||
      (linkEl && /\/sspa\/click/i.test(linkEl.getAttribute('href') || ''))
    );

    const imgSrc = imgEl ? (imgEl.currentSrc || imgEl.src || '').trim() : '';
    let ratingStr = '';
    let reviewsStr = '';
    if (isAmazonHost) {
      const amzStar = card.querySelector('i[class*="a-star-"] span.a-icon-alt, span[aria-label*="out of 5 stars"]');
      const amzStarTxt = clean(amzStar ? (amzStar.textContent || amzStar.getAttribute('aria-label') || '') : '');
      const rm = amzStarTxt.match(/\b([1-5](?:\.\d)?)\s*out\s+of\s+5/i);
      if (rm) ratingStr = rm[1];
      const amzRev = card.querySelector('a[href*="#customerReviews"] span, span.s-underline-text');
      const rvt = clean(amzRev ? (amzRev.innerText || '') : '');
      if (rvt && /[\d.]/.test(rvt)) reviewsStr = rvt;
    }
    if (!ratingStr) {
      const rrFullM = txt.match(/(?<![\d,])([1-5](?:\.\d)?)(?![\d,])\s*([\d,]+\s*Ratings?(?:\s*&\s*[\d,]+\s*Reviews?)?)/i);
      const ratingM = rrFullM || txt.match(/(?<![\d,])([1-5](?:\.\d)?)(?![\d,])\s*(?:★|⭐|stars?|out\s+of\s+5|ratings?)/i) || txt.match(/(?<![\d,])([1-5]\.\d)(?![\d,])/);
      ratingStr = ratingM ? ratingM[1] : '';
      if (rrFullM && rrFullM[2]) reviewsStr = clean(rrFullM[2]);
    }
    const specLines = Array.from(card.querySelectorAll('li, .spec, .specs')).map(x => clean(x.innerText)).filter(Boolean).slice(0, 8);
    const deliveryM = txt.match(/(?:free\s+delivery[^\n|]{0,35}|delivery\s+by\s+[^|\n]{3,35}|arrives\s+[^|\n]{3,35}|tomorrow|in\s+\d+\s+days)/i);
    const sellerM = txt.match(/(?:^|\b)(?:sold\s+by|supplier)[:\s]+([^|\n]{2,45})/i);
    const oos = /\b(out\s+of\s+stock|currently\s+unavailable|sold\s+out|not\s+available|coming\s+soon)\b/i.test(txt);
    const lowStockM = txt.match(/\b(only\s+\d+\s+left(?:\s+in\s+stock)?)\b/i);
    const availability = oos ? 'Out of Stock' : (lowStockM ? clean(lowStockM[1]) : 'In Stock');
    out.push({
      pid,
      title: title.slice(0, 160),
      price_text: priceText,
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
      sponsored: isSponsored,
      href: href.slice(0, 450),
    });
    if (out.length >= 24) break;
  }

  // Semantic React-Native-Web product-grid fallback (e.g. Shopsy 2026 where cards are plain <div>s with NO [data-id] or <a>!)
  if (out.length === 0) {
    const priceLeaves = Array.from(document.querySelectorAll('div, span, p, h5')).filter(el => {
      if (!isVis(el) || el.children.length > 0 || el.closest('header, nav, footer')) return false;
      const r = el.getBoundingClientRect();
      return r.top > 100 && /^₹\s*[\d,]+(?:\.\d{1,2})?$/.test(clean(el.innerText || ''));
    });
    const usedBoxes = new Set();
    for (const pl of priceLeaves) {
      let cur = pl.parentElement;
      let best = null;
      for (let d = 0; d < 10 && cur; d++) {
        const r = cur.getBoundingClientRect();
        const imgs = cur.querySelectorAll('img');
        const bt = clean(cur.innerText || '');
        if (imgs.length >= 1 && r.width >= 140 && r.width <= 480 && r.height >= 180 && r.height <= 680 && bt.length >= 16 && bt.length <= 650) {
          best = cur;
          const par = cur.parentElement;
          if (par && par.querySelectorAll('img[src*="rukminim"], img[src*="flixcart"], img[src*="meesho"], img').length > imgs.length) {
            break;
          }
        }
        cur = cur.parentElement;
      }
      if (!best || usedBoxes.has(best)) continue;
      usedBoxes.add(best);

      const lines = (best.innerText || '').split('\n').map(clean).filter(Boolean);
      const isMetaLine = l => /^(?:₹\s*[\d,]+(?:\.\d{1,2})?|\d{1,2}%\s*off|bank\s+offer|hot\s+deal|bestseller|ad|sponsored|free\s+delivery|trending|only\s+few\s+left|\([\d,]+\)|[1-5](?:\.\d)?|★|⭐)$/i.test(l);
      const titleLine = lines.find(l => l.length >= 6 && !isMetaLine(l)) || '';
      if (!titleLine) continue;

      const priceLines = lines.filter(l => /^₹\s*[\d,]+(?:\.\d{1,2})?$/.test(l));
      if (!priceLines.length) continue;
      const p0 = parsePrice(priceLines[0]);
      if (p0 === null) continue;
      // On Shopsy/Meesho selling price appears first (lower than crossed-out MRP)
      let priceText = priceLines[0];
      let priceNum = p0;
      if (priceLines.length >= 2) {
        const p1 = parsePrice(priceLines[1]);
        if (p1 !== null && p1 < p0 && p1 >= p0 * 0.15) {
          priceText = priceLines[1];
          priceNum = p1;
        }
      }

      let ratingStr = '';
      let reviewsStr = '';
      for (let i = 0; i < lines.length; i++) {
        if (/^[1-5](?:\.\d)?$/.test(lines[i])) {
          const nxt = lines[i + 1] || '';
          if (/^\([\d,]+\)$/.test(nxt) || /ratings?/i.test(nxt)) {
            ratingStr = lines[i];
            reviewsStr = nxt;
            break;
          }
        }
      }

      const imgEl = best.querySelector('img');
      const imgSrc = imgEl ? (imgEl.currentSrc || imgEl.src || '').trim() : '';
      const aEl = best.querySelector('a[href*="/p/"], a[href*="/dp/"]') || best.querySelector('a[href]') || best.closest('a[href]');
      const href = aEl ? (aEl.href || '') : '';
      let pid = '';
      if (href) {
        const pm = href.match(/[?&]pid=([A-Z0-9]+)/i) || href.match(/\/p\/([a-z0-9]+)/i);
        if (pm) pid = pm[1];
      }
      const dedupKey = pid ? `pid:${pid.toLowerCase()}` : `t:${titleLine.toLowerCase()}`;
      if (seen.has(dedupKey)) continue;
      seen.add(dedupKey);

      const clickTarget = imgEl || best;
      const cid = clickTarget.getAttribute('data-ultron-card-click') || ('u_card_' + (window.__ultronCardSeq++));
      clickTarget.setAttribute('data-ultron-card-click', cid);
      const isSponsored = lines.some(l => /^(?:ad|sponsored)$/i.test(l));
      const oos = /\b(out\s+of\s+stock|currently\s+unavailable|sold\s+out)\b/i.test(lines.join(' '));

      out.push({
        pid,
        title: titleLine.slice(0, 160),
        price_text: priceText,
        price_num: priceNum,
        rating: ratingStr,
        rating_num: ratingStr ? parseFloat(ratingStr) : null,
        reviews_text: reviewsStr,
        image_url: imgSrc.slice(0, 360),
        specs: [],
        delivery: lines.find(l => /free\s+delivery/i.test(l)) || '',
        seller: '',
        availability: oos ? 'Out of Stock' : 'In Stock',
        in_stock: !oos,
        sponsored: isSponsored,
        href: href.slice(0, 450),
        card_selector: `[data-ultron-card-click="${cid}"]`,
      });
      if (out.length >= 24) break;
    }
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
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0.05;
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
  const host = (location.hostname || '').toLowerCase();
  const isSwiggy = host.includes('swiggy.');
  const isZomato = host.includes('zomato.');
  const isBlinkit = host.includes('blinkit.');
  const isZepto = host.includes('zepto');

  const out = [];
  const seen = new Set();
  const nodes = [];
  const seenNodes = new Set();
  const pushNode = el => {
    if (!el || seenNodes.has(el) || !isVis(el)) return;
    if (el.closest('#cart, #cart-drawer, .cart-drawer, [role="dialog"], header, nav, footer')) return;
    const tid = (el.getAttribute('data-testid') || '').toLowerCase();
    if (tid.startsWith('search-tab') || tid === 'search-pl-dish-group-card' || tid === 'search-pl-wrapper') return;
    seenNodes.add(el);
    nodes.push(el);
  };

  // 1. Platform-precise live selectors first (Swiggy, Zomato, Blinkit, Zepto)
  if (isSwiggy) {
    for (const el of document.querySelectorAll('[data-testid="normal-dish-item"], [data-testid*="rest-card" i], [data-testid*="restaurant-card" i]')) {
      pushNode(el);
      if (nodes.length >= 36) break;
    }
  }
  if (isZepto) {
    for (const el of document.querySelectorAll('a[data-testid="product-card"], a[href*="/pn/"]')) {
      pushNode(el);
      if (nodes.length >= 36) break;
    }
  }
  if (isBlinkit) {
    for (const el of document.querySelectorAll('div[role="button"][id]')) {
      if (/^\d{2,}$/.test((el.id || '').trim())) {
        pushNode(el);
        if (nodes.length >= 36) break;
      }
    }
  }
  if (isZomato && /\/order(?:\/|$|\?)/i.test(location.href)) {
    const seenDish = new Set();
    for (const h of document.querySelectorAll('h4')) {
      if (!isVis(h) || h.closest('header, nav, footer, [role="dialog"]')) continue;
      const nm = clean(h.innerText || '');
      if (!nm || nm.length < 3 || nm.length > 90 || seenDish.has(nm.toLowerCase())) continue;
      let box = h.parentElement;
      let hitBox = null;
      for (let d = 0; d < 6 && box; d++) {
        const bt = clean(box.innerText || '');
        const r = box.getBoundingClientRect();
        if (bt.length >= nm.length + 3 && bt.length <= 550 && r.height >= 45 && r.height <= 260 && /₹\s*\d/.test(bt)) {
          const addEl = Array.from(box.querySelectorAll('button, [role="button"], div, span, i')).find(b => {
            if (!isVis(b) || (b.tagName === 'DIV' && b.children.length > 1)) return false;
            const t = clean(b.innerText || '');
            return /^\s*add\s*$/i.test(t) || /^[-−+]$/.test(t) || (/^\d{1,2}$/.test(t) && box.querySelectorAll('i, svg').length >= 2);
          });
          if (addEl) { hitBox = box; break; }
        }
        box = box.parentElement;
      }
      if (hitBox) {
        seenDish.add(nm.toLowerCase());
        pushNode(hitBox);
        if (nodes.length >= 36) break;
      }
    }
  } else if (isZomato) {
    const seenHref = new Set();
    for (const a of document.querySelectorAll('a[href*="/order"]')) {
      if (!isVis(a) || a.closest('header, nav, footer')) continue;
      const baseHref = (a.getAttribute('href') || '').split('?')[0];
      if (!baseHref || seenHref.has(baseHref)) continue;
      let box = a;
      for (let k = 0; k < 4 && box.parentElement; k++) {
        const t = clean(box.innerText || '');
        const r = box.getBoundingClientRect();
        if (t.length >= 20 && t.length <= 450 && /(?:₹|min)/i.test(t) && r.height >= 120 && r.height <= 560) break;
        box = box.parentElement;
      }
      const bt = clean(box.innerText || '');
      if (bt.length >= 16 && bt.length <= 650 && /(?:₹|min)/i.test(bt)) {
        seenHref.add(baseHref);
        pushNode(box);
        if (nodes.length >= 28) break;
      }
    }
  }

  // 2. Standard & fixture card selectors (preserves Phase 3 mock fixtures & generic food/grocery sites)
  if (nodes.length < 4) {
    const selectors = [
      '.restaurant-card', '.menu-item', '.dish-card', '.grocery-card', '.grocery-item',
      '[data-testid*="menu-item" i]', '[data-testid*="grocery" i]', '[data-testid*="product-card" i]',
      '[data-testid*="rest" i]', '[data-testid*="dish" i]', '[data-testid*="product" i]',
      '.product-card', 'article', 'div.styles_container__2'
    ];
    for (const sel of selectors) {
      for (const el of document.querySelectorAll(sel)) {
        pushNode(el);
        if (nodes.length >= 36) break;
      }
      if (nodes.length >= 36) break;
    }
  }

  // 3. Universal semantic fallback: climb from visible ADD / ₹ nodes in compact grid cards
  if (nodes.length < 2) {
    const addLeaves = Array.from(document.querySelectorAll('button, [role="button"], div')).filter(el =>
      isVis(el) && el.children.length <= 1 && /^\s*add\s*$/i.test(clean(el.innerText || '')) &&
      !el.closest('#cart, #cart-drawer, .cart-drawer, [role="dialog"], header, nav, footer')
    );
    for (const btn of addLeaves) {
      let c = btn.parentElement;
      for (let k = 0; k < 7 && c && c.parentElement; k++) {
        const r = c.getBoundingClientRect();
        const t = clean(c.innerText || '');
        if (r.width >= 130 && r.width <= 460 && r.height >= 150 && r.height <= 520 && /(?:₹|Rs\.?)\s*\d/i.test(t) && t.length <= 500) {
          pushNode(c);
          break;
        }
        c = c.parentElement;
      }
      if (nodes.length >= 24) break;
    }
  }

  const isNoiseLine = l => (
    !l ||
    /^(?:off|add|notify|out\s+of\s+stock|sold\s+out|customisable|customizable|promoted|ad|bestseller|must\s+try|explore|view|−|-|\+|\d{1,2})$/i.test(l) ||
    /^(?:₹|Rs\.?|INR)\s*[\d,]+(?:\.\d{1,2})?(?:\s*for\s*(?:one|two))?$/i.test(l) ||
    /^(?:\d{1,2}%\s*off|flat\s*₹?\d+\s*off|₹\s*[\d,]+\s*off|save\s*₹?\d+|free\s+delivery)$/i.test(l) ||
    /^\d{1,2}(?:\s*[-–]\s*\d{1,2})?\s*mins?$/i.test(l) ||
    /^(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pieces?|pack|packs?|tablets?|eggs?)(?:\s+or\s+\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pack))?$/i.test(l) ||
    /^[1-5](?:\.\d)?(?:\s*\([\d.,kK+]+\))?$/.test(l) ||
    /^\([\d.,kKmM+]+\)$/.test(l)
  );

  for (const el of nodes) {
    const txt = clean(walkText(el));
    if (txt.length < 8 || txt.length > 1200) continue;

    // Extract price (prefer selling price, handle '₹200 for one', 'Costs: 255 rupees', and Blinkit/Zepto selling vs MRP)
    const rawLines = (el.innerText || '').split('\n').map(clean).filter(Boolean);
    let priceStr = '';
    let priceNum = null;
    const priceLine = rawLines.find(l => /^(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?(?:\s*for\s*(?:one|two))?$/i.test(l));
    if (priceLine) {
      priceStr = priceLine;
      priceNum = parsePrice(priceLine);
    }
    if (!priceStr) {
      const priceM = txt.match(/(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?(?:\s*for\s*(?:one|two))?/i);
      if (priceM) { priceStr = priceM[0]; priceNum = parsePrice(priceStr); }
    }
    if (!priceStr) {
      const rpM = txt.match(/costs?\s*:?\s*(\d{2,5})\s*rupees?/i);
      if (rpM) { priceStr = '₹' + rpM[1]; priceNum = parseFloat(rpM[1]); }
    }

    const ratingM = txt.match(/\b([1-5](?:\.\d)?)\s*(?:★|⭐|stars?|rating)/i) ||
                    rawLines.map(l => l.match(/^([1-5]\.\d)(?:\s*\([\d.,kK+]+\))?$/)).find(Boolean) ||
                    txt.match(/\b([1-5]\.\d)\b/);
    const ratingStr = ratingM ? ratingM[1] : '';

    let timeM = txt.match(/\b(\d{1,2}(?:\s*[-–]\s*\d{1,2})?\s*mins?)\b/i);
    let delivTime = timeM ? clean(timeM[1]) : '';
    let delivMins = timeM ? parseInt((timeM[1].match(/\d+/) || ['0'])[0], 10) : null;

    const freeDeliv = /\bfree\s+delivery\b/i.test(txt);
    const delivFeeM = txt.match(/(?:delivery\s*(?:fee|charge|charges?)?[:\s]*((?:₹|Rs\.?|INR)\s*[\d,]+)|((?:₹|Rs\.?|INR)\s*[\d,]+)\s*delivery)/i);
    const delivChargeText = freeDeliv ? 'Free delivery' : (delivFeeM ? clean(delivFeeM[1] || delivFeeM[2] || delivFeeM[0]) : '');
    const delivChargeNum = freeDeliv ? 0 : (delivChargeText ? parsePrice(delivChargeText) : null);
    const offerM = txt.match(/(?:\d{1,2}%\s*OFF|FLAT\s*₹?[\d,]+\s*OFF|₹\s*[\d,]+\s*OFF|FREE\s*DELIVERY|SAVE\s*₹?[\d,]+)/i);
    const unitLine = rawLines.find(l => /^(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pieces?|pack|packs?|tablets?|eggs?)(?:\s+or\s+\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pack))?$/i.test(l));
    const unitM = unitLine ? [unitLine, unitLine] : txt.match(/\b((?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pieces?|pack|packs?|tablets?|eggs?))\b/i);
    if (!priceStr && !delivTime && !ratingStr) continue;

    // Clean product / dish / restaurant name (never polluted with 'ADD ₹ 18' or '20% OFF 8 MINS'!)
    let name = '';
    const srM = txt.match(/^(?:Veg|Non-?veg)\s+Item\.\s*([^.]{2,75})\./i);
    if (srM) {
      name = clean(srM[1]);
    }
    if (!name) {
      const titleEl = el.querySelector('.item-name, .dish-name, .product-title, .restaurant-name, h2, h3, h4, .name, strong');
      if (titleEl) {
        const cand = clean(titleEl.innerText || '');
        if (cand && !isNoiseLine(cand) && !/^add\s+₹/i.test(cand)) name = cand;
      }
    }
    if (!name) {
      const cleanLine = rawLines.find(l => l.length >= 3 && !isNoiseLine(l));
      if (cleanLine) name = cleanLine;
    }
    if (!name) {
      name = clean(txt.replace(/^(?:ADD\s+|Promoted\s+|Ad\s+|\d{1,2}%\s*OFF\s+|₹\s*[\d,]+\s*OFF\s+|\d{1,2}(?:\s*[-–]\s*\d{1,2})?\s*MINS?\s+|₹\s*[\d,]+\s*)+/i, '').slice(0, 80));
    }
    if (!name || isNoiseLine(name)) continue;

    // Restaurant name & Swiggy parent group header extraction (also populates Swiggy delivery time!)
    const restEl = el.querySelector('[data-restaurant], .restaurant-name, .store-name, .outlet-name');
    let restaurant = clean(
      el.getAttribute('data-restaurant') ||
      (restEl && restEl.innerText && clean(restEl.innerText) !== name ? restEl.innerText : '') ||
      (el.closest('[data-restaurant-name]')?.getAttribute('data-restaurant-name') || '')
    );
    if (isSwiggy && !restaurant) {
      const grp = el.closest('[data-testid="search-pl-dish-group-card"]');
      const hdrLink = grp && grp.querySelector('a[href*="/city/"], a[href*="/restaurants/"]');
      if (hdrLink) {
        const ht = clean(hdrLink.innerText || '');
        const rName = clean(ht.replace(/^(?:Ad|By)\s+/i, '').split(/\s+(?:\d\.\d|--)\s*\(|\s*•|\s*\(\d[\d.,kK+]*\)/)[0]);
        if (rName && rName.length >= 2 && rName.toLowerCase() !== name.toLowerCase()) restaurant = rName;
        if (!delivTime) {
          const htm = ht.match(/\b(\d{1,2}(?:\s*[-–]\s*\d{1,2})?\s*mins?)\b/i);
          if (htm) { delivTime = clean(htm[1]); delivMins = parseInt((htm[1].match(/\d+/) || ['0'])[0], 10); }
        }
      }
    }
    if (isZomato && !restaurant) {
      restaurant = name;
    }

    const linkEl = el.tagName === 'A' ? el : el.querySelector('a[href*="/order"], a[href*="/pn/"], a[href*="/city/"]');
    const itemUrl = linkEl ? (linkEl.href || '') : '';

    const key = `${name.toLowerCase()}|${restaurant.toLowerCase()}|${unitM ? unitM[1].toLowerCase() : ''}`;
    if (seen.has(key)) continue;
    seen.add(key);

    const vegAttr = (el.getAttribute('data-diet') || el.getAttribute('data-veg') || '').toLowerCase();
    let vegStatus = 'unknown';
    if (vegAttr === 'non-veg' || vegAttr === 'false' || /\bnon[-\s]?veg\b/i.test(txt)) vegStatus = 'non-veg';
    else if (vegAttr === 'veg' || vegAttr === 'true' || /\b(pure\s+veg|veg\s+item|vegetarian|\bveg\b)\b/i.test(txt)) vegStatus = 'veg';

    const oos = /\b(out\s+of\s+stock|currently\s+unavailable|sold\s+out|unavailable)\b/i.test(txt);
    const addBtn = Array.from(el.querySelectorAll('button, [role="button"], div')).find(b =>
      isVis(b) && (b.tagName !== 'DIV' || b.children.length <= 1) &&
      (/^\s*(?:add|add\s+to\s+cart|\+)\s*$/i.test(clean(b.innerText || '')) || /\badd\b/i.test(b.getAttribute('aria-label') || ''))
    );
    const hasActiveStepper = Boolean(
      !addBtn && (
        rawLines.some(l => /^\d{1,2}$/.test(l) && parseInt(l, 10) >= 1 && parseInt(l, 10) <= 20) &&
        (el.querySelectorAll('button, svg, i').length >= 2 || /[-−+]/.test(txt))
      )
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
      delivery_time: delivTime,
      delivery_mins: delivMins,
      delivery_charge: delivChargeText,
      delivery_charge_num: delivChargeNum,
      offer: offerM ? clean(offerM[0]) : '',
      veg_status: vegStatus,
      in_stock: !oos,
      has_add_button: Boolean(addBtn || hasActiveStepper),
      url: itemUrl.slice(0, 260),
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


def parse_budget_range_inr(text: str) -> tuple[Optional[float], Optional[float]]:
    """Parse explicit INR price ranges like '20000 to 30000', '20k-30k', 'between 15000 and 25000'."""
    s = (text or "").strip().lower().replace(",", "")
    if not s:
        return None, None
    m = re.search(
        r"(?:between\s+)?(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d+)?)\s*(k)?\s*(?:to|and|-|–|—)\s*(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d+)?)\s*(k)?\b",
        s,
    )
    if not m:
        return None, None
    try:
        v1 = float(m.group(1)) * (1000.0 if m.group(2) else 1.0)
        v2 = float(m.group(3)) * (1000.0 if m.group(4) else 1.0)
        # Guard against matching RAM/storage like '8-128' or dates like '12-31'
        if v1 >= 100 and v2 > v1:
            return v1, v2
    except Exception:
        pass
    return None, None


def parse_budget_inr(text: str) -> Optional[float]:
    """Parse Indian or numeric budget strings like '₹30,000', '30k', 'under 25000', '30000-kulla', 'under 80'."""
    s = (text or "").strip().lower().replace(",", "")
    if not s:
        return None
    _rmin, rmax = parse_budget_range_inr(s)
    if rmax is not None:
        return rmax
    m_k = re.search(r"(?:₹|rs\.?|inr|under|below|budget|within|around)?\s*(\d+(?:\.\d+)?)\s*k(?:\b|-?kulla)", s)
    if m_k:
        return float(m_k.group(1)) * 1000.0
    m_n = re.search(r"(?:₹|rs\.?|inr|under|below|budget(?:-kulla|\s+kulla)?|within|around)\s*(?:₹|rs\.?|inr)?\s*(\d{2,8})\b", s)
    if m_n:
        return float(m_n.group(1))
    m_ta = re.search(r"\b(\d{3,8})\s*(?:-?\s*kulla|rupees?|rupess|rupa|rs\.?|inr)\b", s)
    if m_ta:
        return float(m_ta.group(1))
    m_with = re.search(r"\b(?:with|for|at)\s+(\d{3,6})\b", s)
    if m_with:
        return float(m_with.group(1))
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

  // Title: prefer Amazon #productTitle / h1#title, else skip Amazon pqv-ingress/EMI h1s, else clean Shopsy document.title
  const prodTitleEl = document.querySelector('#productTitle, h1#title');
  let h1Text = clean(prodTitleEl?.innerText || '');
  if (!h1Text) {
    const goodH1 = Array.from(document.querySelectorAll('h1')).find(h => {
      if (!isVis(h)) return false;
      if (/^(?:pqv-ingress|attach-warranty-header|pqv-title)$/i.test(h.id || '')) return false;
      const t = clean(h.innerText || '');
      return t.length >= 4 && !/^(?:product\s+summary|standard\s+plans|add\s+to\s+your\s+order|about\s+this\s+item|product\s+information|replacement)/i.test(t);
    });
    h1Text = clean(goodH1?.innerText || '');
  }
  const cleanDocTitle = clean(document.title || '')
    .replace(/\s*Price\s+in\s+India\s*-\s*Buy\s+.*$/i, '')
    .replace(/\s*:\s*(?:Amazon\.in|Shopsy\.in|Flipkart\.com|Meesho)[^|]*$/i, '')
    .replace(/\s*\|\s*(?:Amazon\.in|Shopsy\.in|Flipkart\.com|Meesho).*$/i, '')
    .trim();
  const titleText = h1Text || cleanDocTitle || clean(document.title || '');
  const h1Pos = h1Text ? body.indexOf(h1Text) : (titleText ? body.indexOf(titleText.slice(0, 32)) : -1);
  const afterH1 = h1Pos >= 0 ? body.slice(h1Pos) : body;
  const pidM = location.href.match(/[?&]pid=([A-Z0-9]+)/i) || location.href.match(/\/dp\/([A-Z0-9]{10})/i);
  const pagePid = pidM ? pidM[1] : '';

  // Primary product hero image ONLY from top product gallery (above Similar Products)
  let heroImg = '';
  const amzLanding = document.querySelector('#landingImage, #imgTagWrapperId img');
  if (amzLanding && isVis(amzLanding)) {
    heroImg = (amzLanding.currentSrc || amzLanding.src || '').slice(0, 360);
  }
  if (!heroImg) {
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
  }

  const specs = [];
  const seen = new Set();
  const addSpec = line => {
    const c = clean(line).replace(/^[•·\-–]\s*/, '').trim().slice(0, 160);
    if (!c || c.length < 4) return;
    if (/^(?:My Profile|Flipkart Plus|Orders|Wishlist|Become a Seller|Rewards|Gift Cards|Notification|24x7 Customer|Advertise|Download App|All details|Showcase|Specifications|Warranty|Manufacturer info|Show More|Product highlights|Highlights)$/i.test(c)) return;
    if (/(?:emi\s+plan|interest\s*\(pa\)|installment|standard\s+plans|₹\s*[\d,]+\s*x\s*\d+\s*m)/i.test(c)) return;
    if (!seen.has(c.toLowerCase())) { seen.add(c.toLowerCase()); specs.push(c); }
  };

  // 0. Amazon structured product overview tables & About-this-item bullets (avoids hidden EMI modal tables!)
  for (const tr of Array.from(document.querySelectorAll('#productOverview_feature_div tr, #productDetails_techSpec_section_1 tr, #productDetails_detailBullets_sections1 tr')).slice(0, 30)) {
    if (!isVis(tr)) continue;
    const cells = Array.from(tr.querySelectorAll('th, td')).map(c => clean(c.innerText)).filter(Boolean);
    if (cells.length >= 2) addSpec(`${cells[0]}: ${cells.slice(1).join(' ')}`);
    if (specs.length >= 16) break;
  }
  for (const li of Array.from(document.querySelectorAll('#feature-bullets li')).slice(0, 12)) {
    if (!isVis(li)) continue;
    const t = clean(li.innerText);
    if (t.length >= 8 && !/^see\s+more\s+product\s+details$/i.test(t)) addSpec(t);
    if (specs.length >= 16) break;
  }

  // 1. Flipkart 2026 & Shopsy 'Highlights' / 'Product highlights' block
  const hiM = body.match(/(?:Product\s+highlights|Highlights)\s*\n([\s\S]{10,1200}?)(?:\n\s*(?:Product\s+Highlights|All\s+details|Showcase|Specifications|Protection\s+plans|Digital\s+plans|Frequently\s+Bought|Ratings\s*&\s*Reviews|Questions\s+and\s+Answers)\b|$)/i);
  if (hiM && hiM[1]) {
    for (const ln of hiM[1].split('\n')) {
      const t = clean(ln).replace(/^[•·]\s*/, '').trim();
      if (t.length >= 4 && t.length <= 150) addSpec(t);
      if (specs.length >= 16) break;
    }
  }
  // 2. Visible HTML specification tables (Flipkart legacy / generic e-commerce; skip hidden EMI tables!)
  if (specs.length < 10) {
    for (const tr of Array.from(document.querySelectorAll('table tr')).slice(0, 50)) {
      if (!isVis(tr)) continue;
      if (tr.closest('[class*="emi" i], [id*="emi" i]')) continue;
      const cells = Array.from(tr.querySelectorAll('th, td')).map(c => clean(c.innerText)).filter(Boolean);
      if (cells.length >= 2) {
        addSpec(`${cells[0]}: ${cells.slice(1).join(' ')}`);
      }
      if (specs.length >= 16) break;
    }
  }
  // 3. Bullet spec lists (excluding nav/header menus!)
  if (specs.length < 6) {
    for (const li of Array.from(document.querySelectorAll('li, .spec-item, [data-spec]')).slice(0, 90)) {
      if (!isVis(li) || li.closest('header, nav, footer')) continue;
      const t = clean(li.innerText);
      if (t.length >= 6 && t.length <= 145 && /\b(gb|ram|rom|mah|mp|inch|cm|snapdragon|dimensity|helio|exynos|bionic|tensor|processor|camera|battery|display|warranty|5g|amoled|hz|cotton|fabric|material|weight|bluetooth|waterproof|watt|size|color|colour|mic|playtime|anc)\b/i.test(t)) {
        addSpec(t);
      }
      if (specs.length >= 16) break;
    }
  }

  // Extract ACTUAL displayed selling price: check Amazon structured corePrice first, then Flipkart/Shopsy priceZone!
  let priceText = '';
  let priceNum = null;
  const amzWhole = document.querySelector('#corePriceDisplay_desktop_feature_div .priceToPay .a-price-whole, #corePrice_feature_div .priceToPay .a-price-whole, .priceToPay .a-price-whole, #corePriceDisplay_desktop_feature_div .a-price:not([data-a-strike="true"]) .a-price-whole');
  if (amzWhole && isVis(amzWhole)) {
    const w = clean(amzWhole.innerText || '').replace(/[^\d,]/g, '');
    if (w) {
      priceNum = parseFloat(w.replace(/,/g, ''));
      priceText = `₹${w}`;
    }
  }
  if (priceNum === null) {
    const amzOff = document.querySelector('#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen, #priceblock_ourprice, #priceblock_dealprice');
    if (amzOff) {
      const m = clean(amzOff.textContent || amzOff.innerText || '').match(/(?:₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)/i);
      if (m) { priceText = clean(m[0]); priceNum = parseFloat(m[1].replace(/,/g, '')); }
    }
  }
  const priceZone = afterH1.slice(0, 900);
  if (priceNum === null) {
    const fkPriceM = priceZone.match(/\d{1,2}%\s*(?:off)?\s*(?:₹\s*)?[\d,]+\s*(₹\s*[\d,]+)/i);
    if (fkPriceM) {
      priceText = clean(fkPriceM[1]);
      priceNum = parseFloat(fkPriceM[1].replace(/[^\d.]/g, ''));
    }
  }
  if (priceNum === null) {
    const reP = /(?:₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)/gi;
    let m;
    while ((m = reP.exec(priceZone)) !== null) {
      const beforeCtx = priceZone.slice(Math.max(0, m.index - 28), m.index).toLowerCase();
      const afterCtx = priceZone.slice(m.index + m[0].length, m.index + m[0].length + 28).toLowerCase();
      if (/(?:\+|buy\s+at|from|up\s*to|upto|save|exchange|emi|@|fee|cashback|instant\s+discount)\s*$/.test(beforeCtx)) continue;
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

  // Seller: check Amazon structured merchant block first, then anchor line-start (NEVER match 'Become a Seller'!)
  let seller = '';
  const amzSellerEl = document.querySelector('#sellerProfileTriggerId, #merchant-info, #merchantInfoFeature_feature_div');
  if (amzSellerEl && isVis(amzSellerEl)) {
    const st = clean(amzSellerEl.innerText || '');
    const sm = st.match(/sold\s+by\s+([^.|\n]{2,70}?)(?:\s+and\s+fulfilled|\s+fulfilled|\.$|$)/i);
    seller = clean(sm ? sm[1] : st.replace(/^sold\s+by\s*/i, '')).slice(0, 70);
  }
  if (!seller) {
    const sellerM = afterH1.match(/(?:^|\n)\s*(?:Seller|Sold\s+by|Supplier)\s*[:\n]\s*([^\n]{2,90})/i)
      || body.match(/(?:^|\n)\s*(?:Seller|Sold\s+by|Supplier)\s*[:\n]\s*([^\n]{2,90})/i);
    if (sellerM) {
      const candS = clean(sellerM[1])
        .replace(/\s*(?:See\s+other\s+sellers|View\s+more|\d\.\d\s*[•★]|•\s*\d+).*$/i, '')
        .trim();
      if (candS && !/^(?:add\s+to\s+cart|buy\s+now|login|enter\s+pincode|cart)$/i.test(candS)) {
        seller = candS;
      }
    }
  }

  // Delivery: check Amazon structured delivery block first, then regex
  let delivery = '';
  const amzDelivEl = document.querySelector('#mir-layout-DELIVERY_BLOCK, #deliveryBlockMessage');
  if (amzDelivEl && isVis(amzDelivEl)) {
    delivery = clean(amzDelivEl.innerText || '').replace(/\s*Details\s*$/i, '').slice(0, 120);
  }
  if (!delivery) {
    const delivM = afterH1.match(/(?:Delivery\s+by[\s\n]+[^\n]{2,45}|Free\s+delivery[^\n]{0,55}|Arrives\s+[^\n]{3,55}|Estimated\s+delivery[^\n]{3,55})/i)
      || body.match(/(?:Delivery\s+by[\s\n]+[^\n]{2,45}|Free\s+delivery[^\n]{0,55}|Arrives\s+[^\n]{3,55})/i);
    if (delivM) delivery = clean(delivM[0]);
  }

  // Rating & reviews count: Amazon structured #acrPopover first, else safe lookaround so '1,07,995' or '1 ★ 13,438' histogram NEVER yields rating '1'!
  let ratingStr = '';
  let reviewsStr = '';
  const amzPop = document.querySelector('#acrPopover, span[data-hook="rating-out-of-text"]');
  if (amzPop) {
    const rt = clean(amzPop.getAttribute('title') || amzPop.innerText || '');
    const rm = rt.match(/\b([1-5](?:\.\d)?)\s*out\s+of\s+5/i);
    if (rm) ratingStr = rm[1];
  }
  const amzRevEl = document.querySelector('#acrCustomerReviewText');
  if (amzRevEl && isVis(amzRevEl)) {
    reviewsStr = clean(amzRevEl.innerText || '');
  }
  // Scope rating search BEFORE the Ratings & Reviews breakdown histogram (which starts with '1 ★ ...')!
  const histCut = afterH1.search(/\n\s*Ratings\s*&\s*Reviews\b/i);
  const ratingZone = histCut > 80 ? afterH1.slice(0, histCut) : afterH1.slice(0, 1200);
  if (!ratingStr) {
    const rrM = ratingZone.match(/(?<![\d,])([1-5](?:\.\d)?)(?![\d,])\s*(?:★|⭐|\|)?\s*([\d,]+\s*Ratings?(?:\s*&\s*[\d,]+\s*Reviews?)?)/i);
    if (rrM) {
      ratingStr = rrM[1];
      reviewsStr = reviewsStr || clean(rrM[2]);
    } else {
      const rPipeM = ratingZone.match(/(?<![\d,])([1-5](?:\.\d)?)(?![\d,])\s*\|\s*([\d,]+)\b/);
      if (rPipeM) {
        ratingStr = rPipeM[1];
        reviewsStr = reviewsStr || `${rPipeM[2]} Ratings`;
      } else {
        const rSimple = ratingZone.match(/(?<![\d,])([1-5]\.\d)(?![\d,])\s*(?:★|⭐|out\s+of\s+5|stars?)/i);
        if (rSimple) ratingStr = rSimple[1];
      }
    }
  }
  if (!reviewsStr) {
    const revOnly = afterH1.match(/\b([\d,]+\s*ratings?(?:\s*[\n&]+\s*[\d,]+\s*reviews?)?)/i);
    if (revOnly) reviewsStr = clean(revOnly[1]);
  }

  // Availability strictly scoped to main product section (Amazon #availability first, NOT Similar Products!)
  const amzAvailEl = document.querySelector('#availability');
  const amzAvailTxt = (amzAvailEl && isVis(amzAvailEl)) ? clean(amzAvailEl.innerText || '') : '';
  const oosZone = amzAvailTxt || afterH1.slice(0, 1400);
  const oos = /\b(out\s+of\s+stock|currently\s+unavailable|sold\s+out|notify\s+me\s+when\s+available|coming\s+soon)\b/i.test(oosZone);
  const lowStockM = oosZone.match(/\b(only\s+\d+\s+left(?:\s+in\s+stock)?|hurry,\s+only\s+\d+\s+left|in\s+stock)\b/i);
  const availability = oos ? 'Out of Stock' : (lowStockM ? clean(lowStockM[1]) : 'In Stock');

  // Inspect available variants (buttons/swatches/radios/Amazon twister/Shopsy color chips)
  const variants = [];
  const varSeen = new Set();
  const varSelectors = [
    '#twister li', '#twister-plus-inline-twister li', '[id^="variation_"] li', '[id^="inline-twister-row-"] li',
    '[data-variant]', '[data-size]', '[data-color]', '[data-option]',
    '.variant-option', '.variant-btn', '.swatch', '.size-option', '.color-option',
    '[class*="variant" i] button', '[class*="size" i] button', '[class*="color" i] button',
    '[role="radiogroup"] [role="radio"]'
  ];
  for (const sel of varSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (!isVis(el)) continue;
      const imgIn = el.querySelector('img[alt]:not([alt=""])');
      const rawLbl = clean(
        el.getAttribute('data-variant') ||
        el.getAttribute('aria-label') ||
        el.getAttribute('title') ||
        (imgIn ? imgIn.getAttribute('alt') : '') ||
        el.innerText || ''
      ).replace(/^click\s+to\s+select\s+/i, '').trim();
      const lbl = rawLbl.split('\n')[0].trim();
      if (!lbl || lbl.length > 48 || /^₹/.test(lbl) || varSeen.has(lbl.toLowerCase())) continue;
      varSeen.add(lbl.toLowerCase());
      const clsStr = typeof el.className === 'string' ? el.className : '';
      const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || /\b(disabled|out-of-stock|oos|swatchUnavailable)\b/i.test(clsStr));
      const innerBtn = el.querySelector('button, input');
      const selected = Boolean(
        el.getAttribute('aria-checked') === 'true' ||
        el.getAttribute('aria-pressed') === 'true' ||
        el.getAttribute('aria-selected') === 'true' ||
        (innerBtn && (innerBtn.getAttribute('aria-checked') === 'true' || innerBtn.getAttribute('aria-pressed') === 'true')) ||
        el.checked ||
        /\b(selected|active|is-selected|swatchSelect|selected-swatch)\b/i.test(clsStr)
      );
      const vid = el.getAttribute('data-ultron-vid') || ('u_var_' + (window.__ultronVarSeq++));
      el.setAttribute('data-ultron-vid', vid);
      variants.push({ label: lbl, selected, available: !disabled, selector: `[data-ultron-vid="${vid}"]` });
      if (variants.length >= 20) break;
    }
    if (variants.length >= 20) break;
  }
  // Shopsy/RNW Color swatch list directly after "Color: <Selected>" (strictly scoped to compact swatch box!)
  if (variants.length === 0) {
    const colHdr = Array.from(document.querySelectorAll('div, span')).find(e => isVis(e) && e.children.length <= 2 && /^color\s*:\s*\S/i.test(clean(e.innerText || '')) && clean(e.innerText || '').length <= 50);
    if (colHdr) {
      let box = colHdr.parentElement;
      for (let d = 0; d < 3 && box; d++) {
        const t = clean(box.innerText || '');
        if (/add\s+to\s+cart|buy\s+now|ratings\s*&\s*reviews/i.test(t) || t.length > 350) { box = null; break; }
        if (t.length > 22) break;
        box = box.parentElement;
      }
      if (box) {
        const selColM = clean(colHdr.innerText || '').match(/^color\s*:\s*(.+)$/i);
        const selColLow = selColM ? clean(selColM[1]).toLowerCase() : '';
        for (const el of box.querySelectorAll('div, span, button')) {
          if (!isVis(el) || el.children.length > 0 || el === colHdr || colHdr.contains(el)) continue;
          const lbl = clean(el.innerText || '');
          if (!lbl || lbl.length < 2 || lbl.length > 30 || /^(?:color\s*:|add\s+to\s+cart|buy\s+now|more|₹|\d+%)/i.test(lbl) || varSeen.has(lbl.toLowerCase())) continue;
          varSeen.add(lbl.toLowerCase());
          const vid = el.getAttribute('data-ultron-vid') || ('u_var_' + (window.__ultronVarSeq++));
          el.setAttribute('data-ultron-vid', vid);
          variants.push({ label: lbl, selected: Boolean(selColLow && lbl.toLowerCase() === selColLow), available: true, selector: `[data-ultron-vid="${vid}"]` });
          if (variants.length >= 16) break;
        }
      }
    }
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
  // Pass 0: Explicit visible Amazon #add-to-cart-button (avoids hidden duplicate #add-to-cart-button inside collapsed buybox!)
  const amzAtcVis = Array.from(document.querySelectorAll('#add-to-cart-button, input[name="submit.add-to-cart"]')).find(isVis);
  if (amzAtcVis) {
    const aid = amzAtcVis.getAttribute('data-ultron-atc-id') || ('u_atc_' + (window.__ultronAtcSeq++));
    amzAtcVis.setAttribute('data-ultron-atc-id', aid);
    atcSelector = `[data-ultron-atc-id="${aid}"]`;
    atcLabel = clean(amzAtcVis.value || amzAtcVis.innerText || 'Add to Cart').slice(0, 60);
    atcKind = 'text_button';
  }
  const clickables = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"], a')).filter(isVis);
  // Pass 1: Normal text/aria Add-to-Cart buttons (native buttons + React-Native-Web <div> buttons like Flipkart/Shopsy!)
  if (!atcSelector) {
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
  }
  // Pass 1b: React-Native-Web <div> / <span> "Add to cart" button (no role="button", e.g. Flipkart 2026 non-mobile products!)
  if (!atcSelector) {
    const divCands = Array.from(document.querySelectorAll('div, span')).filter(el => {
      if (!isVis(el) || el.closest('header, nav, [role="banner"], footer')) return false;
      const r = el.getBoundingClientRect();
      if (r.top < 110 || r.width < 65 || r.width > 420 || r.height < 24 || r.height > 76) return false;
      const t = clean(el.innerText || '');
      if (!/^add\s+to\s+(?:cart|bag|basket)$/i.test(t)) return false;
      if (el.children.length > 3) return false;
      // Ignore secondary recommendation carousels below the main product action bar
      const sec = el.closest('[class*="similar" i], [class*="recommend" i]');
      if (sec) return false;
      return true;
    });
    if (divCands.length) {
      // Pick the topmost main action-bar container (preferring the outer ~230x44 button box over inner text span)
      divCands.sort((a, b) => {
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        if (Math.abs(ra.top - rb.top) > 40) return ra.top - rb.top;
        return (rb.width * rb.height) - (ra.width * ra.height);
      });
      const hit = divCands[0];
      const aid = hit.getAttribute('data-ultron-atc-id') || ('u_atc_' + (window.__ultronAtcSeq++));
      hit.setAttribute('data-ultron-atc-id', aid);
      atcSelector = `[data-ultron-atc-id="${aid}"]`;
      atcLabel = clean(hit.innerText || 'Add to cart').slice(0, 60);
      atcKind = 'text_button';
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
      return /^buy\s+with\s+emi\b/i.test(t) || /^buy\s+now\b/i.test(t) || /^buy\s+at\s*₹/i.test(t);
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

  // Pass 4: Detect "Go to cart" / "Go to bag" on product action bar (means product is ALREADY in cart!)
  let alreadyInCart = false;
  let goToCartSelector = '';
  if (!atcSelector) {
    const gtcCands = Array.from(document.querySelectorAll('button, [role="button"], a, div, span')).filter(el => {
      if (!isVis(el) || el.closest('header, nav, [role="banner"], footer')) return false;
      const r = el.getBoundingClientRect();
      if (r.top < 110 || r.width < 60 || r.width > 420 || r.height < 22 || r.height > 78) return false;
      if ((el.tagName === 'DIV' || el.tagName === 'SPAN') && el.children.length > 3) return false;
      return /^go\s+to\s+(?:cart|bag|basket)$/i.test(clean(el.innerText || el.getAttribute('aria-label') || ''));
    });
    if (gtcCands.length) {
      gtcCands.sort((a, b) => {
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        if (Math.abs(ra.top - rb.top) > 40) return ra.top - rb.top;
        return (rb.width * rb.height) - (ra.width * ra.height);
      });
      let target = gtcCands[0];
      let cur = target;
      for (let i = 0; i < 6 && cur; i++) {
        const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
        if (pk && cur[pk] && typeof cur[pk].onClick === 'function') { target = cur; break; }
        cur = cur.parentElement;
      }
      const gid = target.getAttribute('data-ultron-gtc-id') || ('u_gtc_' + (window.__ultronAtcSeq++));
      target.setAttribute('data-ultron-gtc-id', gid);
      alreadyInCart = true;
      goToCartSelector = `[data-ultron-gtc-id="${gid}"]`;
    }
  }

  const colM = body.match(/(?:Selected\s+)?Color\s*:\s*([^\n]{2,40})/i);
  const amzCol = clean(document.querySelector('#variation_color_name .selection, #inline-twister-expanded-dimension-text-color_name')?.innerText || '');
  const amzVar = clean(document.querySelector('#variation_size_name .selection, #inline-twister-expanded-dimension-text-size_name')?.innerText || '');
  const varLabelM = body.match(/Variant:\s*([^\n]{2,40})/i);

  return {
    url: location.href,
    pid: pagePid,
    title: titleText,
    selected_color: amzCol || (colM ? clean(colM[1]) : ''),
    selected_variant: amzVar || (varLabelM ? clean(varLabelM[1]) : ''),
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
    already_in_cart: alreadyInCart,
    go_to_cart_selector: goToCartSelector,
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
    '[data-testid*="cart-item" i]', '#sc-active-cart .sc-list-item[data-asin]', '.sc-list-item', '#cart-items > *',
    '[class*="CartItem" i]', '[class*="cart-line" i]'
  ];
  const rows = [];
  const seenNodes = new Set();
  for (const sel of rowSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (el.closest('#sc-saved-cart, [data-name="SavedForLater"]')) continue;
      if (!seenNodes.has(el) && isVis(el)) { seenNodes.add(el); rows.push(el); }
    }
  }
  for (const row of rows) {
    const txt = clean(row.innerText || '');
    if (txt.length < 3) continue;
    const titleEl = row.querySelector('.sc-product-title, [data-item-title], .item-title, .cart-item-title, .product-title, h3, h4, strong, a');
    const title = clean(titleEl ? titleEl.innerText : txt.split('\n')[0]).slice(0, 140);
    if (!title) continue;
    // Read quantity from explicit attr / select / input / stepper / Amazon data-a-selector="value" / "Qty: N"
    let qty = null;
    const qAttr = row.getAttribute('data-qty') || row.getAttribute('data-quantity');
    if (qAttr && /^\d+$/.test(qAttr.trim())) qty = parseInt(qAttr.trim(), 10);
    if (qty === null) {
      const qSel = row.querySelector('select[name*="qty" i], select[name*="quantity" i], select');
      const qInp = row.querySelector('input[type="number"], input[name*="qty" i]');
      const qSpan = row.querySelector('[data-a-selector="value"], [data-qty-value], .qty-value, .item-qty, [data-testid*="qty" i]');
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
    const pid = row.getAttribute('data-pid') || row.getAttribute('data-asin') || (pidM ? pidM[1] : '');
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

      // Selling price: prefer price right after discount % + MRP (Flipkart '44%\n₹49,999\n₹27,999' OR Shopsy '89% off ₹1,949 ₹198')!
      let priceText = '';
      let priceNum = null;
      const inlineDiscM = bt.match(/\d{1,2}%\s*(?:off)?\s*₹\s*([\d,]+)\s*₹\s*([\d,]+)/i);
      if (inlineDiscM) {
        const pMrp = parseFloat(inlineDiscM[1].replace(/,/g, ''));
        const pSell = parseFloat(inlineDiscM[2].replace(/,/g, ''));
        if (!isNaN(pSell) && pSell > 0 && pSell <= pMrp) {
          priceText = `₹${inlineDiscM[2]}`;
          priceNum = pSell;
        }
      }
      if (priceNum === null) {
        const pctIdx = lines.findIndex(l => /^\d{1,2}%(?:\s*off)?$/i.test(l));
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

  // 1d. Live Food & Grocery Cart Drawer Fallback (Zepto role="dialog", Blinkit My Cart drawer, Swiggy /checkout, Zomato Your Orders sheet)
  const cartDialog = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"], aside')).find(d => {
    if (!isVis(d)) return false;
    const dt = clean(d.innerText || '');
    return dt.length >= 20 && dt.length <= 4000 && /\b(bill\s+summary|item\s+total|delivering\s+in|my\s+cart|login\s+to\s+proceed|to\s+pay)\b/i.test(dt);
  });
  // Zomato expanded 'Your Orders' overlay panel (sits right above the bottom 'Your Order (N) | Subtotal | Continue' bar)
  const zomatoOrdersPanel = (() => {
    const cands = Array.from(document.querySelectorAll('section, div')).filter(d => {
      if (!isVis(d) || d.closest('header, nav, footer')) return false;
      const dt = clean(d.innerText || '');
      const r = d.getBoundingClientRect();
      return /^your\s+orders\b/i.test(dt) && dt.length >= 18 && dt.length <= 3200 && /₹\s*\d/.test(dt) && r.height >= 90 && r.height <= 720;
    });
    cands.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
    return cands[0] || null;
  })();
  const zomatoBottomBar = Array.from(document.querySelectorAll('section, div')).find(d => {
    if (!isVis(d)) return false;
    const dt = clean(d.innerText || '');
    return /\byour\s+order\s*\(\d+\)/i.test(dt) && /\bsubtotal\b/i.test(dt) && dt.length <= 180;
  }) || null;

  const onZomatoVerify = /zomato\.com\/.*\/order\/verify\b/i.test(location.href);
  if (items.length === 0 && (cartDialog || zomatoOrdersPanel || onZomatoVerify || /\/checkout\b/i.test(location.href))) {
    const scope = zomatoOrdersPanel || cartDialog || document.body;
    const seenDrawer = new Set();
    // Locate stepper/price item rows inside the cart drawer (Zepto, Blinkit, Swiggy, Zomato /order & /order/verify)
    const priceNodes = Array.from(scope.querySelectorAll('span, p, div')).filter(el => {
      if (!isVis(el) || el.children.length > 1) return false;
      return /^₹\s*[\d,]+(?:\.\d{1,2})?$/.test(clean(el.innerText || ''));
    });
    for (const pn of priceNodes) {
      if (onZomatoVerify) {
        // Skip only local upsell/tip/fee cards (narrow container <= 420 chars so we never reject the whole left column!)
        let anc = pn.parentElement;
        let skipNode = false;
        for (let a = 0; a < 4 && anc && anc !== scope; a++) {
          const at = clean(anc.innerText || '');
          if (at.length <= 420 && /\b(complete\s+your\s+meal|tip\s+your\s+delivery|get\s+gold|donate\s+to\s+feeding|restaurant\s+packaging|delivery\s+partner\s+fee|platform\s+fee|gst\s*\(govt|cancellation\s+policy)\b/i.test(at)) {
            skipNode = true;
            break;
          }
          anc = anc.parentElement;
        }
        if (skipNode) continue;
      }
      let row = pn.parentElement;
      let bestRow = null;
      for (let d = 0; d < 7 && row && row !== scope; d++) {
        const rt = clean(row.innerText || '');
        if (/\b(bill\s+summary|item\s+total|grand\s+total|to\s+pay|delivery\s+charge|delivery\s+fee|delivery\s+partner\s+fee|restaurant\s+packaging|platform\s+fee|handling\s+charge|handling\s+fee|small\s+cart\s+fee|discount\s+on\s+mrp|login\s+to\s+proceed|coupons\s*&\s*offers|your\s+orders|subtotal|clear\s+cart|complete\s+your\s+meal|get\s+gold|tip\s+your|give\s+a\s+tip|savings\s+on\s+this\s+order|donate\s+to|feeding\s+india|cancellation\s+policy|delivery\s+instructions)\b/i.test(rt)) break;
        const r = row.getBoundingClientRect();
        if (r.height >= 32 && r.height <= 240 && rt.length >= 6 && rt.length <= 320) {
          const rowLines = (row.innerText || '').split('\n').map(clean).filter(Boolean);
          const hasQtyDigit = rowLines.some(l => /^\d{1,2}$/.test(l) && parseInt(l, 10) >= 1 && parseInt(l, 10) <= 20);
          const hasStepperPair = Boolean(
            (/[-−]/.test(rt) && /\+/.test(rt)) ||
            row.querySelectorAll('button, i, [role="button"]').length >= 2
          );
          const hasInteractive = onZomatoVerify
            ? (hasStepperPair && hasQtyDigit)
            : Boolean(row.querySelector('img, button, i, svg') || /[-−+]/.test(rt));
          if (hasInteractive) {
            bestRow = row;
            if ((row.querySelector('img') && row.querySelectorAll('button').length >= 2) || (/[-−]/.test(rt) && /\+/.test(rt))) break;
          }
        }
        row = row.parentElement;
      }
      if (!bestRow || seenDrawer.has(bestRow)) continue;
      seenDrawer.add(bestRow);

      const lines = (bestRow.innerText || '').split('\n').map(clean).filter(Boolean);
      const isSkip = l => /^(?:₹\s*[\d,]+(?:\.\d{1,2})?|[-−+]|add|remove|custom|savings\s+on\s+this\s+order|free|\d{1,2}|\d+\s*items?|(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|gm|ml|l|ltr|pcs|pack))$/i.test(l);
      const title = lines.find(l => l.length >= 3 && !isSkip(l)) || '';
      if (!title) continue;
      const qtyLine = lines.find(l => /^\d{1,2}$/.test(l)) || (() => { const m = clean(bestRow.innerText || '').match(/[-−]\s*(\d{1,2})\s*\+/); return m ? m[1] : ''; })();
      const qty = qtyLine ? parseInt(qtyLine, 10) : 1;
      const varLine = lines.find(l => /^(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|gm|ml|l|ltr|pcs|pack)/i.test(l)) || '';
      const pTxt = clean(pn.innerText || '');
      const key = `${title.toLowerCase()}|${varLine.toLowerCase()}`;
      if (seen.has(key)) continue;
      seen.add(key);

      const rid = bestRow.getAttribute('data-ultron-cart-row') || ('u_crow_' + (window.__ultronCartSeq++));
      bestRow.setAttribute('data-ultron-cart-row', rid);
      items.push({
        pid: '',
        href: '',
        title: title.slice(0, 140),
        variant: varLine.slice(0, 60),
        quantity: qty,
        price_text: pTxt,
        price_num: parsePrice(pTxt),
        row_selector: `[data-ultron-cart-row="${rid}"]`,
      });
    }
    // 1e. Direct stepper-button row fallback inside cartDialog (Zepto logged-in drawer with [data-testid*="minus-btn"] / aria-label="Remove")
    if (items.length === 0 && cartDialog) {
      const minusBtns = Array.from(cartDialog.querySelectorAll('[data-testid*="minus-btn"], button[aria-label="Remove"], button[aria-label*="decrease" i]')).filter(isVis);
      for (const mb of minusBtns) {
        let row = mb.parentElement;
        let bestRow = null;
        for (let d = 0; d < 6 && row && row !== cartDialog; d++) {
          const rt = clean(row.innerText || '');
          const r = row.getBoundingClientRect();
          if (/\b(bill\s+summary|item\s+total|to\s+pay|delivering\s+in|forgot\s+something)\b/i.test(rt)) break;
          if (r.height >= 40 && r.height <= 220 && rt.length >= 8 && rt.length <= 280 && /₹\s*\d/.test(rt)) {
            bestRow = row;
            break;
          }
          row = row.parentElement;
        }
        if (!bestRow || seenDrawer.has(bestRow)) continue;
        seenDrawer.add(bestRow);
        const lines = (bestRow.innerText || '').split('\n').map(clean).filter(Boolean);
        const isSkip = l => /^(?:₹\s*[\d,]+(?:\.\d{1,2})?|[-−+]|add|remove|custom|savings\s+on\s+this\s+order|free|\d{1,2}|\d+\s*items?|(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|gm|ml|l|ltr|pcs|pack))$/i.test(l);
        const title = lines.find(l => l.length >= 3 && !isSkip(l)) || '';
        if (!title) continue;
        const qtyLine = lines.find(l => /^\d{1,2}$/.test(l)) || '1';
        const varLine = lines.find(l => /^(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|gm|ml|l|ltr|pcs|pack)/i.test(l)) || '';
        const pLine = lines.find(l => /^₹\s*[\d,]+(?:\.\d{1,2})?$/.test(l)) || (clean(bestRow.innerText || '').match(/₹\s*[\d,]+(?:\.\d{1,2})?/) || [''])[0];
        const rid = bestRow.getAttribute('data-ultron-cart-row') || ('u_crow_' + (window.__ultronCartSeq++));
        bestRow.setAttribute('data-ultron-cart-row', rid);
        items.push({
          pid: '',
          href: '',
          title: title.slice(0, 140),
          variant: varLine.slice(0, 60),
          quantity: parseInt(qtyLine, 10) || 1,
          price_text: pLine,
          price_num: parsePrice(pLine),
          row_selector: `[data-ultron-cart-row="${rid}"]`,
        });
      }
    }
  }

  // 2. Cart badge / summary totals
  let badgeCount = null;
  const badgeEl = document.querySelector('#nav-cart-count, [data-cart-count], .cart-count, .cart-badge, [data-testid*="cart-count" i], [data-testid="cart-btn"]');
  if (badgeEl && isVis(badgeEl)) {
    const bm = clean(badgeEl.innerText).match(/\b(\d{1,3})\b/);
    if (bm) badgeCount = parseInt(bm[1], 10);
  }
  if (badgeCount === null && zomatoBottomBar) {
    const zm = clean(zomatoBottomBar.innerText || '').match(/your\s+order\s*\((\d{1,3})\)/i);
    if (zm) badgeCount = parseInt(zm[1], 10);
  }
  const cartBox = cartDialog || zomatoBottomBar || document.querySelector('#cart, #cart-drawer, .cart-drawer, .cart-summary, [data-testid*="cart" i]') || document.body;
  const cTxt = clean((cartBox ? cartBox.innerText : '') + ' ' + (zomatoBottomBar ? zomatoBottomBar.innerText : ''));
  const subM = cTxt.match(/(?:subtotal|item\s+total|items\s+total|selling\s+price|price\s*\(\d+\s*items?\))[:\s]*((?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?)/i);
  const delivM = cTxt.match(/(?:delivery\s+(?:fee|charge|charges?)|protect\s+promise\s+fee|\bfees)[:\s]*((?:free|(?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?))/i);
  const clickPayM = cTxt.match(/click\s+to\s+pay\s*((?:₹|Rs\.?|INR)\s*[\d,]+(?:\.\d{1,2})?)/i);
  const toPayDoubleM = cTxt.match(/to\s+pay[:\s]*(?:₹|Rs\.?|INR)\s*[\d,]+(?:\.\d{1,2})?\s+((?:₹|Rs\.?|INR)\s*[\d,]+(?:\.\d{1,2})?)/i);
  const totalM =
    clickPayM ||
    toPayDoubleM ||
    cTxt.match(/(?:to\s+pay|grand\s+total|total\s+customer\s+price|total\s+amount|order\s+total|cart\s+total)[:\s]*((?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?)/i) ||
    cTxt.match(/(?:item\s+total|subtotal|total)[:\s]*((?:₹|Rs\.?|INR|\$)\s*[\d,]+(?:\.\d{1,2})?)/i);
  const loginRequiredInCart = /\b(login\s+to\s+proceed|sign\s+in\s+to\s+proceed|log\s+in\s+to\s+see\s+your\s+exact\s+total|to\s+place\s+your\s+order\s+now,\s*log\s+in)\b/i.test(cTxt);

  // 3. Locate safe "View Cart / Go to Cart" link (including Zomato's [▲] chevron next to 'Your Order (N)')
  let cartLinkSel = '';
  if (zomatoBottomBar && !zomatoOrdersPanel) {
    const chev = zomatoBottomBar.querySelector('i');
    const chevTarget = (chev && chev.parentElement) || chev;
    if (chevTarget && isVis(chevTarget)) {
      const cid = chevTarget.getAttribute('data-ultron-cart-link') || ('u_clink_' + (window.__ultronCartSeq++));
      chevTarget.setAttribute('data-ultron-cart-link', cid);
      cartLinkSel = `[data-ultron-cart-link="${cid}"]`;
    }
  }
  if (!cartLinkSel) {
    for (const el of Array.from(document.querySelectorAll('a, button, [role="button"], [data-testid="cart-btn"], div')).filter(isVis)) {
      if (el.tagName === 'DIV' && el.children.length > 3) continue;
      const t = clean(el.innerText || el.getAttribute('aria-label') || '');
      if (t.length > 50) continue;
      if (/\b(checkout|place\s+order|proceed\s+to\s+(?:buy|pay|checkout)|pay\s+now|buy\s+now|login\s+to\s+proceed)\b/i.test(t)) continue;
      if (/^(?:view\s+cart|go\s+to\s+cart|open\s+cart|cart(?:\s*[\(\[]?\d+[\)\]]?)?|view\s+bag|my\s+cart|\d+\s*items?\s*₹[\d,]+|your\s+order\s*\(\d+\))$/i.test(t) || el.getAttribute('data-testid') === 'cart-btn' || (el.tagName === 'A' && /\/(?:cart|viewcart|bag|checkout)\b/i.test(el.getAttribute('href') || ''))) {
        const cid = el.getAttribute('data-ultron-cart-link') || ('u_clink_' + (window.__ultronCartSeq++));
        el.setAttribute('data-ultron-cart-link', cid);
        cartLinkSel = `[data-ultron-cart-link="${cid}"]`;
        break;
      }
    }
  }

  // Optional 1-click Clear Cart button (e.g. Zomato expanded Your Orders bar)
  let clearCartSel = '';
  const clearBtn = Array.from(document.querySelectorAll('button, [role="button"]')).find(b => isVis(b) && /^clear\s+cart$/i.test(clean(b.innerText || '')));
  if (clearBtn) {
    const clid = clearBtn.getAttribute('data-ultron-clear-cart') || ('u_cclear_' + (window.__ultronCartSeq++));
    clearBtn.setAttribute('data-ultron-clear-cart', clid);
    clearCartSel = `[data-ultron-clear-cart="${clid}"]`;
  }

  // 4. Detect checkout/payment buttons (including React-Native-Web <div> Place Order buttons) so we prove we stopped BEFORE them
  const checkoutBtns = [];
  for (const el of Array.from(document.querySelectorAll('button, [role="button"], a, input[type="submit"], div')).filter(isVis)) {
    if (el.tagName === 'DIV' && el.children.length > 2) continue;
    const t = clean(el.innerText || el.value || el.getAttribute('aria-label') || '');
    if (t.length > 45) continue;
    if (/^(?:proceed\s+to\s+(?:buy|pay|checkout)|place\s+order|checkout|pay\s+now|make\s+payment|login\s+to\s+proceed|continue|proceed\s+to\s+buy\s*\/\s*place\s+order)$/i.test(t) || (el.tagName !== 'DIV' && /\b(proceed\s+to\s+(?:buy|pay|checkout)|place\s+order|checkout|pay\s+now|make\s+payment|login\s+to\s+proceed)\b/i.test(t))) {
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
    login_required: loginRequiredInCart,
    cart_link_selector: cartLinkSel,
    clear_cart_selector: clearCartSel,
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
  let incBtn = Array.from(row.querySelectorAll('button, [role="button"], div, span')).find(b => {{
    if ((b.tagName === 'DIV' || b.tagName === 'SPAN') && b.children.length > 1) return false;
    const t = (b.innerText || '').trim();
    const a = (b.getAttribute('aria-label') || '').trim();
    const tid = (b.getAttribute('data-testid') || '').trim();
    return /^\\+$/.test(t) || /^(?:inc|increase|add|plus)$/i.test(t) || /increase|increment|plus|add\\s+one|qty[-_]?inc/i.test(a) || /^add$/i.test(a) || /plus[-_]?btn|qty[-_]?inc/i.test(tid);
  }});
  let decBtn = Array.from(row.querySelectorAll('button, [role="button"], div, span')).find(b => {{
    if ((b.tagName === 'DIV' || b.tagName === 'SPAN') && b.children.length > 1) return false;
    const t = (b.innerText || '').trim();
    const a = (b.getAttribute('aria-label') || '').trim();
    const tid = (b.getAttribute('data-testid') || '').trim();
    return /^[-−]$/.test(t) || /^(?:dec|decrease|minus)$/i.test(t) || /decrease|decrement|minus|remove\\s+one|qty[-_]?dec/i.test(a) || /^remove$/i.test(a) || /minus[-_]?btn|qty[-_]?dec/i.test(tid);
  }});
  if (!incBtn || !decBtn) {{
    const smallBtns = Array.from(row.querySelectorAll('button, i, [role="button"]')).filter(b => {{
      const r = b.getBoundingClientRect();
      return r.width >= 6 && r.width <= 56 && r.height >= 6 && r.height <= 48;
    }});
    if (smallBtns.length >= 2) {{
      // Use the LAST two small controls (the [- N +] stepper pair on the right, skipping any left-side veg/non-veg icon!)
      if (!decBtn) decBtn = smallBtns[smallBtns.length - 2];
      if (!incBtn) incBtn = smallBtns[smallBtns.length - 1];
    }}
  }}
  const readQty = () => {{
    const qAttr = row.getAttribute('data-qty') || row.getAttribute('data-quantity');
    if (qAttr && /^\\d+$/.test(qAttr.trim())) return parseInt(qAttr.trim(), 10);
    const qSpan = row.querySelector('[data-qty-value], .qty-value, .item-qty, [data-testid*="qty" i]');
    if (qSpan) {{ const m = (qSpan.innerText || '').match(/\\b(\\d{{1,3}})\\b/); if (m) return parseInt(m[1], 10); }}
    const lines = (row.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
    const ql = lines.find(l => /^\\d{{1,2}}$/.test(l) && parseInt(l, 10) >= 1 && parseInt(l, 10) <= 20);
    if (ql) return parseInt(ql, 10);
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
    same phone (e.g. 'Nothing Phone (4b) (White, 128 GB)' & '(Black, 128 GB)', or Amazon
    'Moto g37 Power 5G, Pantone Blue, 4GB | 7000mAh...') are recognized as one model."""
    s = (title or "").strip()
    # Strip Amazon pipe-separated marketing spec suffixes ('| 6.67-inch HD+ | 7000mAh...')
    if "|" in s:
        head = s.split("|", 1)[0].strip()
        if len(head) >= 8:
            s = head
    # Strip trailing comma-separated color/RAM/storage segments on Amazon ('..., Pantone Blue, 4GB RAM, 64GB')
    s = re.sub(
        r",\s*(?:pantone|midnight|bahama|limelight|spotlight|mosaic|black|white|blue|green|red|silver|gold|grey|gray|orange|purple|pink|\d{1,2}\s*gb\b).*$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    while True:
        new_s = re.sub(
            r"\s*\((?:[^()]*(?:\d+\s*(?:gb|tb)|\b(?:ram|rom|storage|black|white|blue|green|red|silver|gold|grey|gray|pink|purple|orange|yellow|mint|cosmic|matte|mosaic|burgundy|wave|twilight|shadow|prismatic|phantom|midnight|pearl|titanium|pantone|bahama|limelight|spotlight|eternal|monaco|fluidity|corsair|cilantro|sapphire|titan)\b)[^()]*)\)\s*$",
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
    # Normalize Amazon CDN resize variants (e.g. '61hjqntxnfl._ac_uy327_fmwebp_ql65_.jpg' <-> '61hjqntxnfl._sx679_.jpg')
    fname = re.sub(r"\._[^/]+_\.[a-z0-9]+$", "", fname)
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
    target_price: Optional[float] = None,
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

    # 3. Direct substring or high token overlap match (strictly verifying model-number tokens!)
    # Normalize spaced model codes like 'CE 6' <-> 'CE6', 'Note 15' <-> 'Note15', 'Phone 4b' <-> 'Phone4b'
    # and squashed typos ('bareanatomy' <-> 'bare anatomy', 'antidanruff' <-> 'anti dandruff')!
    def _norm_model_str(txt: str) -> str:
        s_m = (txt or "").lower()
        s_m = re.sub(r"\bbareanatomy\b", "bare anatomy", s_m)
        s_m = re.sub(r"\bantidanruff\b|\bantidandruff\b", "anti dandruff", s_m)
        s_m = re.sub(r"\b\d{1,4}\s*(?:gb|tb|mah|mp|w|hz)\b", " ", s_m)
        s_m = re.sub(r"\b[45]g\b", " ", s_m)
        s_m = re.sub(r"\b([a-z]{1,4})\s+(\d{1,3}[a-z]?)\b", r"\1\2", s_m)
        return s_m

    sp_model_s = _norm_model_str(sp_low)
    model_num_toks = [t for t in re.findall(r"[a-z0-9]+", sp_model_s) if any(ch.isdigit() for ch in t) and t != "5g"]
    # Also compute bare-digit-less core overlap after removing optional '5g'
    sp_no_5g = re.sub(r"\b5g\b", " ", sp_model_s)

    scored: list[tuple[float, dict[str, Any]]] = []
    for p in products:
        pt = (p.get("title") or "").strip()
        pt_low = pt.lower()
        pt_norm = re.sub(r"[^a-z0-9]+", " ", pt_low).strip()
        pt_model_s = _norm_model_str(pt_low)
        pt_tok_set = set(re.findall(r"[a-z0-9]+", pt_model_s))
        # NEVER match a wrong model number (e.g. 'Nord CE 6 Lite' / 'ce6' MUST NOT match 'Nord CE 4 Lite' / 'ce4'!)
        if model_num_toks and not all(mt in pt_tok_set for mt in model_num_toks):
            continue
        ov_full = max(
            _token_overlap_score(sp_clean, pt),
            _token_overlap_score(pt, sp_clean),
            _token_overlap_score(sp_no_5g, pt_model_s),
        )
        sp_in_pt = bool(sp_norm and sp_norm in pt_norm)
        pt_in_sp = bool(pt_norm and len(pt_norm) >= 8 and pt_norm in sp_norm)
        if sp_in_pt or pt_in_sp or ov_full >= 0.70:
            price_bonus = 0.0
            p_num = p.get("price_num")
            if isinstance(target_price, (int, float)) and target_price > 0 and isinstance(p_num, (int, float)):
                diff = abs(p_num - target_price)
                if diff <= max(15.0, target_price * 0.05):
                    price_bonus = 0.30
                elif diff <= max(50.0, target_price * 0.12):
                    price_bonus = 0.12
            score = ov_full + (0.35 if sp_in_pt else 0.0) + (0.25 if pt_in_sp else 0.0) + price_bonus
            scored.append((score, p))

    if len(scored) == 1:
        return scored[0][1], []
    if len(scored) > 1:
        scored.sort(key=lambda x: x[0], reverse=True)
        # Accept top candidate ONLY if it strictly separates from runner-up (e.g. exact color/storage/price match)
        if (scored[0][0] - scored[1][0]) >= 0.18:
            return scored[0][1], []
        return None, [p for _, p in scored[:6]]

    return None, []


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


def _evaluate_product_spec_match(p: dict[str, Any], spec_req: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a verified product strictly against user-requested hardware specs (RAM, storage, battery, brand, keywords)."""
    if not spec_req or not spec_req.get("has_constraints"):
        return {"checked": False, "matched_all": True, "score": 1.0, "matched": [], "missed": []}
    blob = " ".join(
        [
            str(p.get("title") or ""),
            " ".join(str(x) for x in (p.get("specs") or [])),
            " ".join(str(v) for v in (p.get("structured_specs") or {}).values() if v),
        ]
    ).lower()
    matched: list[str] = []
    missed: list[str] = []

    req_brand = str(spec_req.get("brand") or "").lower()
    if req_brand:
        if re.search(r"(?:^|\b)" + re.escape(req_brand) + r"(?:\b|$)", (p.get("title") or "").lower()):
            matched.append(f"brand:{req_brand}")
        else:
            missed.append(f"brand:{req_brand}")

    min_ram = spec_req.get("min_ram_gb")
    if isinstance(min_ram, int):
        rams = [int(x) for x in re.findall(r"\b(\d{1,2})\s*gb\s*ram\b", blob)]
        if rams and max(rams) >= min_ram:
            matched.append(f"ram>={min_ram}GB")
        else:
            missed.append(f"ram>={min_ram}GB")

    min_sto = spec_req.get("min_storage_gb")
    if isinstance(min_sto, int):
        stos = []
        for num_s, unit in re.findall(r"\b(\d{2,4})\s*(gb|tb)\s*(?:rom|storage)?\b", blob):
            n = int(num_s) * (1024 if unit == "tb" else 1)
            if n >= 32:
                stos.append(n)
        if stos and max(stos) >= min_sto:
            matched.append(f"storage>={min_sto}GB")
        else:
            missed.append(f"storage>={min_sto}GB")

    min_bat = spec_req.get("min_battery_mah")
    if isinstance(min_bat, int):
        bats = [int(x) for x in re.findall(r"\b(\d{4,5})\s*mah\b", blob)]
        if bats and max(bats) >= min_bat:
            matched.append(f"battery>={min_bat}mAh")
        else:
            missed.append(f"battery>={min_bat}mAh")

    for kw in (spec_req.get("spec_keywords") or []):
        if re.search(r"(?:^|\b)" + re.escape(kw) + r"(?:\b|$)", blob):
            matched.append(kw)
        else:
            missed.append(kw)

    total = len(matched) + len(missed)
    return {
        "checked": True,
        "matched_all": len(missed) == 0,
        "score": round(len(matched) / total, 2) if total else 1.0,
        "matched": matched,
        "missed": missed,
    }


class ShoppingWorkflow:
    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client
        # Remember recent live search results & URLs so follow-up "okay order X" skips redundant reloads/searches!
        self._last_search_cache: dict[str, Any] = {}
        # Remember recently verified comparisons & last added item per platform (15-min TTL)
        # so follow-up voice "add that phone" or "remove other items keep only this" works seamlessly!
        self._recent_comparisons: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._last_added_item: dict[str, str] = {}

    def _resolve_cart_url(self, plat: str, current_url: str) -> str:
        if current_url:
            parsed = urlparse(current_url)
            if parsed.hostname in ("127.0.0.1", "localhost"):
                return f"{parsed.scheme}://{parsed.netloc}/cart?platform={quote_plus(plat)}"
        return ECOMMERCE_PLATFORMS.get(plat, {}).get("cart", "")

    def _is_local_mock(self, url_str: str) -> bool:
        try:
            host = (urlparse(url_str or "").hostname or "").lower()
            return host in ("127.0.0.1", "localhost")
        except Exception:
            return False

    def _user_forbade_checkout(self, text: str) -> bool:
        low = (text or "").lower()
        return bool(
            re.search(
                r"\b(?:order\s+poda\s+vendam|checkout\s+poga\s+vendam|only\s+add\s+to\s+cart|"
                r"just\s+add\s+to\s+cart|do\s+not\s+(?:proceed\s+to\s+checkout|place\s+(?:the\s+)?order)|"
                r"don'?t\s+(?:proceed\s+to\s+checkout|place\s+(?:the\s+)?order)|stop\s+(?:at|in)\s+cart)\b",
                low,
            )
        )

    def _wait_for_cart_hydrated(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        timeout_s: float = 4.8,
    ) -> dict[str, Any]:
        """Poll /viewcart until React/SPA cart items OR an explicit empty/login state renders
        so we NEVER report a false 0-item failure during Flipkart's brief loading flash."""
        deadline = time.monotonic() + timeout_s
        last_info: dict[str, Any] = {}
        while True:
            info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
            last_info = info or last_info
            if info and (info.get("items_count") or 0) > 0:
                return info
            # Check if the page explicitly finished rendering an empty/login/checkout state
            r_st = self.client.eval_js(
                "(() => { const t = (document.body?.innerText || '').slice(0, 3000); "
                "return { len: t.trim().length, ready: /your\\s+cart\\s+is\\s+empty|missing\\s+cart\\s+items|login\\s+to\\s+see|place\\s+order|proceed\\s+to\\s+buy/i.test(t) }; })()",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            st = (r_st.data or {}).get("result") if r_st.ok else {}
            if isinstance(st, dict) and st.get("ready") and st.get("len", 0) > 40:
                # Re-run once right after hydration cue in case items rendered simultaneously
                info2 = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
                return info2 or last_info
            if time.monotonic() >= deadline or self.engine.is_cancelled():
                return last_info
            time.sleep(0.35)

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
        """Read actual DOM cart contents (opening View Cart if needed, waiting for full SPA hydration)
        and adjust cart quantity if the product page only added 1 unit."""
        cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        match = _match_cart_contents(
            cart_info,
            expected_title=expected_title,
            expected_qty=expected_qty,
            expected_variant=expected_variant,
        )

        # If line items are not rendered inline on the product page (or we landed on Amazon's
        # '/cart/smart-wagon' interstitial!), open the REAL full View Cart URL cleanly!
        if not match["item_found"]:
            prev_url = str(cart_info.get("url") or task.current_url or "")
            cart_url = self._resolve_cart_url(plat, prev_url)
            cart_link = str(cart_info.get("cart_link_selector") or "").strip()
            is_interstitial = bool(re.search(r"/cart/smart-wagon|/huc/view|/gp/huc", prev_url, re.I))
            landed_on_cart = bool(re.search(r"/(?:viewcart|gp/cart/view|cart|bag)\b", prev_url, re.I)) and not is_interstitial
            if not landed_on_cart and cart_link:
                r_cl = self.client.click(cart_link, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_cl.ok:
                    # Wait briefly for SPA/full navigation to actually reach the full cart view
                    for _ in range(6):
                        time.sleep(0.3)
                        r_u = self.client.eval_js("location.href", session=sess, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                        cur_u = str((r_u.data or {}).get("result") or "") if r_u.ok else ""
                        if cur_u and not re.search(r"/cart/smart-wagon|/huc/view", cur_u, re.I) and (re.search(r"/(?:viewcart|gp/cart/view|cart|bag)\b", cur_u, re.I) or cur_u != prev_url):
                            landed_on_cart = True
                            break
            if not landed_on_cart and cart_url and cart_url.rstrip("/") != prev_url.rstrip("/"):
                r_cu = self.client.open(cart_url, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_cu.ok:
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
            else:
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.5, cancel_event=self.engine._cancel_event)

            # Wait for cart SPA hydration before reading DOM rows (prevents 150ms blank-flash false failures!)
            is_local = self._is_local_mock(prev_url or cart_url)
            cart_info = self._wait_for_cart_hydrated(task=task, sess=sess, timeout_s=1.2 if is_local else 4.8)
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
                r"""(() => {
                  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
                  const isVis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const st = getComputedStyle(e); return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden'; };
                  let el = document.querySelector('[data-ultron-atc-id]');
                  if (!el || !isVis(el)) {
                    el = Array.from(document.querySelectorAll('#add-to-cart-button, input[name="submit.add-to-cart"], button, [role="button"], a')).find(e =>
                      isVis(e) && !e.closest('header,nav,[role="banner"],footer') &&
                      !/buy\s+now|checkout|place\s+order|pay\s+now/i.test((e.innerText||e.value||'')+' '+(e.getAttribute('aria-label')||'')) &&
                      (/add\s+to\s+(?:cart|bag|basket)/i.test((e.innerText||e.value||'')+' '+(e.getAttribute('aria-label')||'')) ||
                       (e.querySelector('svg,i,img') && /cart|bag|atc/i.test((e.getAttribute('aria-label')||'')+' '+(e.getAttribute('data-testid')||'')+' '+(e.id||'')+' '+(typeof e.className==='string'?e.className:''))))
                    );
                  }
                  if (!el) {
                    const divHit = Array.from(document.querySelectorAll('div, span')).find(e => {
                      if (!isVis(e) || e.closest('header,nav,[role="banner"],footer') || e.children.length > 3) return false;
                      const r = e.getBoundingClientRect();
                      return r.top >= 110 && r.width >= 60 && r.width <= 420 && r.height >= 22 && r.height <= 78 && /^add\s+to\s+(?:cart|bag|basket)$/i.test(clean(e.innerText || ''));
                    });
                    if (divHit) {
                      el = divHit;
                      let cur = divHit;
                      for (let i = 0; i < 6 && cur; i++) {
                        const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
                        if (pk && cur[pk] && typeof cur[pk].onClick === 'function') { el = cur; break; }
                        cur = cur.parentElement;
                      }
                    }
                  }
                  if (el) {
                    el.scrollIntoView({block:'center', behavior:'instant'});
                    el.click();
                    return clean(el.innerText || el.value || el.getAttribute('aria-label') || 'Add to Cart');
                  }
                  return '';
                })()""",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            res_txt = str((r_dom.data or {}).get("result") or "").strip() if r_dom.ok else ""
            if res_txt:
                return True, atc_kind, f"Clicked '{res_txt}' via DOM fallback"
            return False, "", "DOM fallback click failed"

        # 0. Already-in-cart fast-path ("Go to cart" on Flipkart/Shopsy product bar after login!)
        if det_info.get("already_in_cart") and det_info.get("go_to_cart_selector"):
            r_gtc = self.client.click(str(det_info["go_to_cart_selector"]), session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_gtc.ok:
                return True, "already_in_cart", "Item already in cart — clicked 'Go to cart'", recovery_meta

        # 1. Try real pointer click first (if occluded by a safe promo overlay, pointer click fails cleanly!)
        clicked, kind, detail = _attempt_pointer_click(det_info, obs_now)
        if not clicked:
            # 2. Failed-action recovery: re-tag fresh DOM (handles React re-hydration removing custom attr!) & retry!
            recovery_meta["attempted"] = True
            dm = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += dm.cli_commands
            dismissed_n = int((dm.postcondition or {}).get("dismissed_count") or 0)
            recovery_meta["dismissed_modals"] = dismissed_n
            self.engine.interactions.scroll_verified(direction="up", px=450, session=sess, cancel_event=self.engine._cancel_event)
            fresh_det = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine)
            if fresh_det and fresh_det.get("already_in_cart") and fresh_det.get("go_to_cart_selector"):
                r_gtc2 = self.client.click(str(fresh_det["go_to_cart_selector"]), session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_gtc2.ok:
                    recovery_meta["strategy"] = "already_in_cart_go_to_cart"
                    return True, "already_in_cart", "Item already in cart — clicked 'Go to cart'", recovery_meta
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

    def _read_checkout_summary(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
    ) -> dict[str, Any]:
        """Read live Flipkart /viewcheckout (or generic checkout Order Summary) DOM:
        delivery address, Change button, SuperCoins checkbox & balance, items + Qty pills,
        Total Amount, and Continue button (all with React-Native-Web onClick tagging!)."""
        js = r"""(() => {
          window.__ultronChkSeq = window.__ultronChkSeq || 1;
          const clean = s => (s || '').replace(/\s+/g, ' ').trim();
          const isVis = el => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const st = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
          };
          const tagReactClickable = (leaf, prefix) => {
            if (!leaf) return '';
            let cur = leaf;
            let best = leaf;
            for (let i = 0; i < 8 && cur; i++) {
              const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
              if (pk && cur[pk] && typeof cur[pk].onClick === 'function') {
                best = cur;
                break;
              }
              if (cur.tagName === 'BUTTON' || cur.tagName === 'A' || cur.getAttribute('role') === 'button') {
                best = cur;
                break;
              }
              cur = cur.parentElement;
            }
            const id = best.getAttribute('data-ultron-chk') || (prefix + '_' + (window.__ultronChkSeq++));
            best.setAttribute('data-ultron-chk', id);
            return `[data-ultron-chk="${id}"]`;
          };

          const rawBody = (document.body && document.body.innerText) || '';
          const body = clean(rawBody);
          const url = location.href;

          // 1. Deliver-to address block
          let deliverTo = { name: '', tag: '', address: '', phone: '', summary: '' };
          const dIdx = rawBody.search(/Deliver\s+to\s*:/i);
          if (dIdx >= 0) {
            const seg = rawBody.slice(dIdx, dIdx + 480).split('\n').map(clean).filter(Boolean);
            const stopRe = /^(?:Pay\s+Using\s+SuperCoins|Qty\s*:\s*\d+|Price\s+Details|Donate\s+to|Order\s+Summary)/i;
            const useful = [];
            for (let i = 1; i < seg.length; i++) {
              if (stopRe.test(seg[i])) break;
              if (/^change$/i.test(seg[i])) continue;
              useful.push(seg[i]);
            }
            for (const ln of useful) {
              if (/^(?:home|work|office)$/i.test(ln) && !deliverTo.tag) deliverTo.tag = ln.toUpperCase();
              else if (/^\+?\d[\d\s-]{8,13}$/.test(ln) && !deliverTo.phone) deliverTo.phone = ln;
              else if (!deliverTo.name && ln.length <= 45) deliverTo.name = ln;
              else if (!deliverTo.address && ln.length >= 8) deliverTo.address = ln;
            }
            deliverTo.summary = [deliverTo.name, deliverTo.tag ? `[${deliverTo.tag}]` : '', deliverTo.address, deliverTo.phone].filter(Boolean).join(' — ');
          }

          // 2. Change address button
          const chgLeaf = Array.from(document.querySelectorAll('div, span, button, a')).find(el =>
            isVis(el) && el.children.length === 0 && !el.closest('header, nav, footer') &&
            el.getBoundingClientRect().top > 80 && el.getBoundingClientRect().top < 560 &&
            /^change$/i.test(clean(el.innerText || ''))
          );
          const changeSel = tagReactClickable(chgLeaf, 'chg');

          // 3. SuperCoins card & checkbox
          const supercoins = { available: false, balance: 0, save_text: '', checked: false, checkbox_selector: '' };
          const scLeaf = Array.from(document.querySelectorAll('div, span, label, p')).find(el =>
            isVis(el) && el.children.length === 0 && /^pay\s+using\s+supercoins$/i.test(clean(el.innerText || ''))
          );
          if (scLeaf) {
            let scBox = scLeaf.parentElement;
            for (let i = 0; i < 6 && scBox; i++) {
              const t = clean(scBox.innerText || '');
              if (/available\s+balance|save\s+extra|supercoins/i.test(t) && t.length >= 25 && t.length <= 360) break;
              scBox = scBox.parentElement;
            }
            const scTxt = clean((scBox && scBox.innerText) || '');
            const balM = scTxt.match(/available\s+balance\s*:?\s*(\d+)/i);
            const saveM = scTxt.match(/(save\s+extra\s*₹\s*[\d,]+\s+using\s+\d+\s+supercoins|using\s+\d+\s+supercoins)/i);
            supercoins.balance = balM ? parseInt(balM[1], 10) : 0;
            supercoins.save_text = saveM ? clean(saveM[1]) : '';
            supercoins.available = Boolean(scLeaf && (supercoins.balance > 0 || supercoins.save_text || /pay\s+using\s+supercoins/i.test(scTxt)));

            // Check native <input type="checkbox"> OR Flipkart React-Native-Web 20x20 checkbox box
            const natCb = scBox ? scBox.querySelector('input[type="checkbox"]') : null;
            if (natCb) {
              supercoins.checked = Boolean(natCb.checked);
              const cid = natCb.getAttribute('data-ultron-chk') || ('sc_cb_' + (window.__ultronChkSeq++));
              natCb.setAttribute('data-ultron-chk', cid);
              supercoins.checkbox_selector = `[data-ultron-chk="${cid}"]`;
            } else if (scBox) {
              const sr = scLeaf.getBoundingClientRect();
              const cbBox = Array.from(scBox.querySelectorAll('div, span')).find(el => {
                if (!isVis(el) || el === scLeaf || el.contains(scLeaf)) return false;
                const r = el.getBoundingClientRect();
                return r.width >= 14 && r.width <= 30 && r.height >= 14 && r.height <= 30 && Math.abs(r.top - sr.top) <= 14 && r.left < sr.left;
              });
              if (cbBox) {
                const bg = (getComputedStyle(cbBox).backgroundColor || '').toLowerCase();
                const hasCheck = Boolean(cbBox.querySelector('svg, img, path')) || (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent' && bg !== 'rgb(255, 255, 255)');
                supercoins.checked = Boolean(hasCheck || cbBox.getAttribute('aria-checked') === 'true');
                supercoins.checkbox_selector = tagReactClickable(cbBox, 'sc_cb');
              } else {
                supercoins.checkbox_selector = tagReactClickable(scLeaf, 'sc_cb');
              }
            }
          }

          // 4. Order Summary items & Qty pills
          const items = [];
          const qtyPills = Array.from(document.querySelectorAll('div, button, span')).filter(el => {
            if (!isVis(el) || el.closest('header, nav, footer')) return false;
            const r = el.getBoundingClientRect();
            return r.width >= 40 && r.width <= 150 && r.height >= 18 && r.height <= 50 && /^qty\s*:\s*\d+$/i.test(clean(el.innerText || ''));
          });
          // Deduplicate nested pills at the same position (prefer innermost compact pill)
          const uniquePills = [];
          for (const p of qtyPills) {
            const pr = p.getBoundingClientRect();
            const existing = uniquePills.findIndex(u => Math.abs(u.getBoundingClientRect().top - pr.top) < 18 && Math.abs(u.getBoundingClientRect().left - pr.left) < 18);
            if (existing < 0) uniquePills.push(p);
            else {
              const er = uniquePills[existing].getBoundingClientRect();
              if ((pr.width * pr.height) < (er.width * er.height)) uniquePills[existing] = p;
            }
          }
          for (const pill of uniquePills) {
            const qm = clean(pill.innerText).match(/(\d+)/);
            const qty = qm ? parseInt(qm[1], 10) : 1;
            const qSel = tagReactClickable(pill, 'qty');
            // Walk up to find card containing title & price
            let card = pill.parentElement;
            for (let d = 0; d < 10 && card; d++) {
              const ct = clean(card.innerText || '');
              if (ct.length >= 25 && ct.length <= 1600 && /₹\s*[\d,]+/.test(ct)) break;
              card = card.parentElement;
            }
            const lines = ((card && card.innerText) || '').split('\n').map(clean).filter(Boolean);
            const skipL = l => /^(?:qty\s*:\s*\d+|zoom|\d+(?:\.\d)?|•|\([\d,]+\)|\d{1,2}%|₹\s*[\d,]+|or\s+pay.*|delivery\s+.*|save\s+for\s+later|remove|buy\s+this\s+now|plus|f-assured)$/i.test(l);
            const title = (lines.find(l => l.length >= 6 && !skipL(l)) || '').slice(0, 150);
            const prices = lines.filter(l => /^₹\s*[\d,]+$/.test(l));
            const priceText = prices.length >= 2 ? prices[1] : (prices[0] || '');
            items.push({ title, qty, price_text: priceText, qty_selector: qSel });
          }

          // 5. Total Amount & Continue button
          const totM = body.match(/(?:total\s+amount|amount\s+payable|to\s+pay|grand\s+total)\s*:?\s*(₹\s*[\d,]+(?:\.\d{1,2})?)/i);
          const totalAmount = totM ? clean(totM[1]) : '';
          const totalNum = totM ? parseFloat(totM[1].replace(/[^\d.]/g, '')) : null;
          const contLeaf = Array.from(document.querySelectorAll('div, span, button, a')).find(el =>
            isVis(el) && el.children.length === 0 && !el.closest('header, nav, footer') &&
            /^continue$/i.test(clean(el.innerText || ''))
          );
          const continueSel = tagReactClickable(contLeaf, 'cont');

          const isOrderSummary = Boolean(
            /\/(?:viewcheckout|checkout)\b/i.test(url) &&
            (deliverTo.summary || continueSel || supercoins.available || items.length > 0)
          );

          return {
            url,
            is_order_summary: isOrderSummary,
            deliver_to: deliverTo,
            change_address_selector: changeSel,
            supercoins,
            items,
            total_amount: totalAmount,
            total_num: totalNum,
            continue_selector: continueSel,
          };
        })()"""
        return _eval_js_dict(self.client, js, task=task, engine=self.engine)

    def _read_saved_addresses_modal(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
    ) -> dict[str, Any]:
        """Extract all saved addresses + 'Add New' button from Flipkart's 'Select delivery address' modal."""
        js = r"""(() => {
          window.__ultronAddrSeq = window.__ultronAddrSeq || 1;
          const clean = s => (s || '').replace(/\s+/g, ' ').trim();
          const isVis = el => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const st = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
          };
          const tagReact = (el, prefix) => {
            if (!el) return '';
            let cur = el, best = el;
            for (let i = 0; i < 8 && cur; i++) {
              const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
              if (pk && cur[pk] && typeof cur[pk].onClick === 'function') { best = cur; break; }
              if (cur.tagName === 'BUTTON' || cur.tagName === 'A' || cur.getAttribute('role') === 'button') { best = cur; break; }
              cur = cur.parentElement;
            }
            const id = best.getAttribute('data-ultron-addr') || (prefix + '_' + (window.__ultronAddrSeq++));
            best.setAttribute('data-ultron-addr', id);
            return `[data-ultron-addr="${id}"]`;
          };

          // Locate the 'Select delivery address' modal root container
          const hdrLeaf = Array.from(document.querySelectorAll('div, span, h1, h2, h3')).find(el =>
            isVis(el) && el.children.length === 0 && /^select\s+delivery\s+address$/i.test(clean(el.innerText || ''))
          );
          let modal = hdrLeaf ? hdrLeaf.parentElement : null;
          for (let i = 0; i < 8 && modal; i++) {
            const t = clean(modal.innerText || '');
            if (/saved\s+addresses/i.test(t) && t.length > 60 && t.length < 6000) break;
            modal = modal.parentElement;
          }
          if (!modal) {
            return { open: false, addresses: [], add_new_selector: '' };
          }

          const addLeaf = Array.from(modal.querySelectorAll('div, span, button, a')).find(el =>
            isVis(el) && el.children.length === 0 && /^(?:\+?\s*)?(?:add\s+new|add\s+(?:a\s+)?new\s+address)$/i.test(clean(el.innerText || ''))
          );
          const addSel = tagReact(addLeaf, 'addnew');

          // Extract clickable saved address cards inside modal (each card has __reactProps.onClick and name + street)
          const cards = [];
          const seenTxt = new Set();
          const candidates = Array.from(modal.querySelectorAll('div, li, label, button')).filter(el => {
            if (!isVis(el)) return false;
            const pk = Object.keys(el).find(k => k.startsWith('__reactProps'));
            const hasClick = Boolean(
              (pk && el[pk] && typeof el[pk].onClick === 'function') ||
              el.tagName === 'LABEL' || el.tagName === 'BUTTON' || el.getAttribute('role') === 'radio'
            );
            if (!hasClick) return false;
            const t = clean(el.innerText || '');
            if (t.length < 22 || t.length > 420) return false;
            if (/select\s+delivery\s+address|saved\s+addresses|^add\s+new$/i.test(t)) return false;
            return true;
          });
          for (const card of candidates) {
            // Skip wrapper divs that contain another candidate card
            if (candidates.some(other => other !== card && card.contains(other))) continue;
            const lines = (card.innerText || '').split('\n').map(clean).filter(Boolean);
            const fullTxt = clean(card.innerText || '');
            if (!fullTxt || seenTxt.has(fullTxt.toLowerCase())) continue;
            seenTxt.add(fullTxt.toLowerCase());
            const selected = lines.some(l => /^selected$/i.test(l)) || card.getAttribute('aria-checked') === 'true';
            const cleanLines = lines.filter(l => !/^selected$/i.test(l));
            const name = cleanLines[0] || '';
            const address = cleanLines.slice(1).join(', ');
            const id = card.getAttribute('data-ultron-addr') || ('addr_' + (window.__ultronAddrSeq++));
            card.setAttribute('data-ultron-addr', id);
            cards.push({
              index: cards.length + 1,
              name,
              address,
              summary: `${name} — ${address}`.slice(0, 180),
              selected,
              selector: `[data-ultron-addr="${id}"]`,
            });
          }
          return { open: true, addresses: cards, add_new_selector: addSel };
        })()"""
        return _eval_js_dict(self.client, js, task=task, engine=self.engine)

    def _apply_supercoins_choice(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        use_supercoins: bool,
    ) -> dict[str, Any]:
        """Toggle Flipkart's Pay Using SuperCoins checkbox and objectively verify both
        checkbox state and live Total Amount update."""
        before = self._read_checkout_summary(task=task, sess=sess)
        sc = before.get("supercoins") or {}
        if not sc.get("available"):
            return {"ok": True, "available": False, "applied": False, "reason": "SuperCoins not available on this order."}
        already = bool(sc.get("checked"))
        if already == bool(use_supercoins):
            return {
                "ok": True,
                "available": True,
                "applied": already,
                "before_total": before.get("total_amount"),
                "after_total": before.get("total_amount"),
                "verified": True,
            }
        cb_sel = str(sc.get("checkbox_selector") or "")
        if not cb_sel:
            return {"ok": False, "available": True, "applied": already, "verified": False, "reason": "SuperCoins checkbox selector not found."}

        r_clk = self.client.click(cb_sel, session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        if not r_clk.ok:
            return {"ok": False, "available": True, "applied": already, "verified": False, "reason": r_clk.error}

        # Poll up to 2.5s for live Total Amount / checkbox update
        after = before
        before_num = before.get("total_num")
        verified = False
        for _ in range(6):
            time.sleep(0.4)
            after = self._read_checkout_summary(task=task, sess=sess)
            sc_a = after.get("supercoins") or {}
            after_num = after.get("total_num")
            price_changed = (
                isinstance(before_num, (int, float))
                and isinstance(after_num, (int, float))
                and ((use_supercoins and after_num < before_num) or ((not use_supercoins) and after_num > before_num))
            )
            if bool(sc_a.get("checked")) == bool(use_supercoins) or price_changed:
                verified = True
                break
        return {
            "ok": verified,
            "available": True,
            "applied": bool(use_supercoins) if verified else already,
            "verified": verified,
            "before_total": before.get("total_amount"),
            "after_total": after.get("total_amount"),
        }

    def _continue_to_payment_step(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
    ) -> dict[str, Any]:
        """Click Continue on Order Summary (and Accept & Continue if open-box popup appears)
        and STOP STRICTLY when the Payment Options screen loads — NEVER clicking Pay/Confirm."""
        handoff = self._proceed_to_payment_window(
            task=task,
            sess=sess,
            plat=plat,
            plat_name=plat_name,
            stop_at_order_summary=False,
        )
        task.extracted_data["payment_handoff"] = handoff
        task.remaining_steps = ["User chooses preferred payment method and completes payment directly in Chrome"]
        out = self.engine.finish_task(
            task,
            BrowserTaskStatus.COMPLETED_AND_VERIFIED if handoff.get("ok") else BrowserTaskStatus.PARTIALLY_COMPLETED,
        )
        sc_meta = task.extracted_data.get("supercoins_choice") or {}
        sc_note = ""
        if sc_meta.get("available"):
            if sc_meta.get("applied"):
                sc_note = f" SuperCoins applied ({sc_meta.get('before_total') or ''} → {sc_meta.get('after_total') or ''})."
            else:
                sc_note = " SuperCoins skipped as requested."
        if handoff.get("stage") == "payment_window_open":
            out["message"] = (
                f"{sc_note.strip()} Clicked Continue and opened the {plat_name} Payment window in Chrome — "
                "please choose your preferred payment method and complete payment directly."
            ).strip()
        elif handoff.get("stage") == "checkout_login_required":
            out["message"] = f"{plat_name} checkout requires login/OTP directly in Chrome."
        else:
            out["message"] = f"{sc_note.strip()} Clicked Continue on {plat_name} checkout — please complete payment directly in Chrome.".strip()
        return out

    def _ask_supercoins_or_proceed(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
        use_supercoins: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Step B of interactive checkout: if SuperCoins are available on Order Summary, ask Boss
        whether to use them (or apply the explicit choice), then click Continue to open Payment!"""
        summary = self._read_checkout_summary(task=task, sess=sess)
        task.extracted_data["order_summary"] = summary
        sc = summary.get("supercoins") or {}

        if sc.get("available"):
            if use_supercoins is None:
                bal = sc.get("balance") or 0
                save_t = sc.get("save_text") or "SuperCoins discount available"
                tot = summary.get("total_amount") or ""
                addr_s = (summary.get("deliver_to") or {}).get("summary") or "your selected address"
                task.remaining_steps = ["Confirm SuperCoins usage", "Click Continue to open Payment window"]
                return self.engine.request_user_input(
                    task,
                    "checkout_supercoins",
                    f"Delivery address ready ({addr_s}). Current total: {tot}. "
                    f"You have {bal} SuperCoins available ({save_t}). "
                    "Would you like to use your SuperCoins? (Say yes to apply SuperCoins, or no to continue without SuperCoins.)",
                    missing_fields=["use_supercoins"],
                    resume_cb=lambda u: self._resume_supercoins_step(
                        task=task, sess=sess, plat=plat, plat_name=plat_name, user_values=u or {}
                    ),
                )
            sc_res = self._apply_supercoins_choice(task=task, sess=sess, use_supercoins=bool(use_supercoins))
            task.extracted_data["supercoins_choice"] = sc_res
            task.note_step(
                f"SuperCoins {'applied' if sc_res.get('applied') else 'not applied'} (verified={sc_res.get('verified')}, total={sc_res.get('after_total')})"
            )

        return self._continue_to_payment_step(task=task, sess=sess, plat=plat, plat_name=plat_name)

    def _resume_supercoins_step(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
        user_values: dict[str, Any],
    ) -> dict[str, Any]:
        raw_choice = user_values.get("use_supercoins")
        if isinstance(raw_choice, bool):
            choice: Optional[bool] = raw_choice
        else:
            txt = str(raw_choice or user_values.get("text") or user_values.get("goal") or "").strip().lower()
            if re.search(r"\b(no|nope|don'?t|skip|vendam|vena|illai|without|cancel)\b", txt):
                choice = False
            elif re.search(r"\b(yes|yeah|yep|use|apply|tick|check|ok|okay|sure|poda|podu|pannu|aama|aamam)\b", txt):
                choice = True
            else:
                choice = None
        if choice is None:
            return self._ask_supercoins_or_proceed(task=task, sess=sess, plat=plat, plat_name=plat_name, use_supercoins=None)
        return self._ask_supercoins_or_proceed(task=task, sess=sess, plat=plat, plat_name=plat_name, use_supercoins=choice)

    def _create_new_delivery_address(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
        provided: dict[str, Any],
        return_to_checkout: bool = True,
        save_approved: bool = True,
    ) -> dict[str, Any]:
        """Google-Form-style interactive new delivery address creation on Flipkart (/account/addresses
        classic semantic HTML form — zero GPS/map blocker!). NEVER invents personal info; preserves
        exact spelling; verifies every entered field; saves and selects the new address in checkout."""
        # Normalize field keys from flexible natural-language / JSON input
        key_map = {
            "full_name": "name", "recipient": "name", "recipient_name": "name",
            "mobile": "phone", "mobile_number": "phone", "phone_number": "phone",
            "pin": "pincode", "pin_code": "pincode", "zip": "pincode", "postal_code": "pincode",
            "area": "locality", "colony": "locality",
            "street": "address", "address_line": "address", "address_line_1": "address", "house": "address", "full_address": "address",
            "district": "city", "town": "city",
            "type": "address_type", "tag": "address_type", "label": "address_type",
            "alt_phone": "alternate_phone", "alternate": "alternate_phone",
        }
        vals: dict[str, str] = {}
        for k, v in (provided or {}).items():
            if v is None or str(v).strip() == "":
                continue
            nk = key_map.get(re.sub(r"[^a-z0-9]+", "_", str(k).strip().lower()).strip("_"), re.sub(r"[^a-z0-9]+", "_", str(k).strip().lower()).strip("_"))
            vals[nk] = str(v).strip()

        # Check required personal fields BEFORE navigating away or guessing anything!
        req_specs = [
            ("name", "Full Name"),
            ("phone", "10-digit Mobile Number"),
            ("pincode", "6-digit Pincode"),
            ("locality", "Locality / Area"),
            ("address", "Address (House No., Building, Street)"),
            ("city", "City / District / Town"),
            ("state", "State (e.g. Tamil Nadu)"),
        ]
        missing = [label for key, label in req_specs if not vals.get(key)]
        if missing:
            task.extracted_data["new_address_collected"] = vals
            task.remaining_steps = ["Collect new delivery address details", "Fill & save address", "Select new address & check SuperCoins"]
            return self.engine.request_user_input(
                task,
                "checkout_new_address",
                "To create your new delivery address (preserving your exact spelling), please share: "
                + ", ".join(missing)
                + " (plus optional Home/Work type, Landmark, or Alternate Phone).",
                missing_fields=[key for key, _ in req_specs if not vals.get(key)],
                resume_cb=lambda u: self._create_new_delivery_address(
                    task=task,
                    sess=sess,
                    plat=plat,
                    plat_name=plat_name,
                    provided={**vals, **(u or {})},
                    return_to_checkout=return_to_checkout,
                    save_approved=save_approved,
                ),
            )

        # Open Flipkart Manage Addresses classic form (clean semantic <input>/<textarea>/<select>, no map wall!)
        addr_url = "https://www.flipkart.com/account/addresses"
        r_o = self.client.open(addr_url, session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        if not r_o.ok:
            return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Could not open Manage Addresses: {r_o.error}")
        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
        time.sleep(1.0)

        # Click 'ADD A NEW ADDRESS' if form inputs aren't already visible
        r_open_fm = self.client.eval_js(
            r"""(() => {
              const ni = document.querySelector('input[name="name"]');
              if (ni && ni.offsetParent !== null) return 'already_open';
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const el = Array.from(document.querySelectorAll('div, button, span')).find(e => e.offsetParent !== null && e.children.length <= 2 && /^add\s+a\s+new\s+address$/i.test(clean(e.innerText || '')));
              if (!el) return '';
              el.setAttribute('data-ultron-add-addr', '1');
              return 'tagged';
            })()""",
            session=sess,
            cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        st_fm = str((r_open_fm.data or {}).get("result") or "") if r_open_fm.ok else ""
        if st_fm == "tagged":
            self.client.click('[data-ultron-add-addr="1"]', session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            time.sleep(1.2)

        # Fill each field smoothly (scroll only if needed, React-compatible value setter + input/change events, verify readback!)
        field_order = [
            ("name", 'input[name="name"]', vals["name"]),
            ("phone", 'input[name="phone"]', re.sub(r"\D", "", vals["phone"])[-10:]),
            ("pincode", 'input[name="pincode"]', re.sub(r"\D", "", vals["pincode"])[:6]),
            ("locality", 'input[name="addressLine2"]', vals["locality"]),
            ("address", 'textarea[name="addressLine1"]', vals["address"]),
            ("city", 'input[name="city"]', vals["city"]),
            ("landmark", 'input[name="landmark"]', vals.get("landmark", "")),
            ("alternate_phone", 'input[name="alternatePhone"]', re.sub(r"\D", "", vals.get("alternate_phone", ""))[-10:] if vals.get("alternate_phone") else ""),
        ]
        fill_report: dict[str, Any] = {}
        for fkey, sel, fval in field_order:
            if not fval:
                continue
            r_set = self.client.eval_js(
                f"""(() => {{
                  const el = document.querySelector({json.dumps(sel)});
                  if (!el) return {{ ok: false, reason: 'not_found' }};
                  const r = el.getBoundingClientRect();
                  if (r.top < 60 || r.bottom > window.innerHeight - 60) {{
                    el.scrollIntoView({{ block: 'center', behavior: 'smooth' }});
                  }}
                  el.focus();
                  const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                  if (setter) setter.call(el, {json.dumps(fval)}); else el.value = {json.dumps(fval)};
                  el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                  el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                  el.dispatchEvent(new Event('blur', {{ bubbles: true }}));
                  return {{ ok: el.value === {json.dumps(fval)}, actual: el.value }};
                }})()""",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            res_d = (r_set.data or {}).get("result") if r_set.ok else {}
            fill_report[fkey] = res_d
            # After pincode, pause briefly so Flipkart's pincode lookup finishes before we verify city/state
            if fkey == "pincode":
                time.sleep(1.0)

        # Select State dropdown cleanly
        want_state = vals.get("state", "")
        if want_state:
            r_st = self.client.eval_js(
                f"""(() => {{
                  const sel = document.querySelector('select[name="state"]');
                  if (!sel) return {{ ok: false, reason: 'not_found' }};
                  const want = {json.dumps(want_state.lower())};
                  const opt = Array.from(sel.options).find(o => (o.text || '').trim().toLowerCase() === want || (o.value || '').trim().toLowerCase() === want || (o.text || '').trim().toLowerCase().includes(want));
                  if (!opt) return {{ ok: false, reason: 'option_not_found' }};
                  sel.value = opt.value;
                  sel.dispatchEvent(new Event('input', {{ bubbles: true }}));
                  sel.dispatchEvent(new Event('change', {{ bubbles: true }}));
                  return {{ ok: sel.value === opt.value, actual: opt.text }};
                }})()""",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            fill_report["state"] = (r_st.data or {}).get("result") if r_st.ok else {}

        # Select Address Type (Home / Work)
        want_type = "Work" if re.search(r"work|office", vals.get("address_type", ""), re.I) else "Home"
        r_tp = self.client.eval_js(
            f"""(() => {{
              const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
              const lbl = Array.from(document.querySelectorAll('label, div, span')).find(e => e.children.length <= 2 && clean(e.innerText || '').toLowerCase() === {json.dumps(want_type.lower())});
              if (!lbl) return {{ ok: false }};
              lbl.click();
              const inp = lbl.querySelector('input[type="radio"]') || (lbl.htmlFor ? document.getElementById(lbl.htmlFor) : null);
              if (inp && !inp.checked) inp.click();
              return {{ ok: true, selected: {json.dumps(want_type)} }};
            }})()""",
            session=sess,
            cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        fill_report["address_type"] = (r_tp.data or {}).get("result") if r_tp.ok else {}
        task.extracted_data["new_address_fill_report"] = fill_report

        failed_req = [k for k in ("name", "phone", "pincode", "locality", "address", "city", "state") if not (fill_report.get(k) or {}).get("ok")]
        if failed_req:
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.PARTIALLY_COMPLETED,
                error=f"Filled address form, but could not verify field(s): {', '.join(failed_req)}. The address form is open in Chrome for inspection.",
            )

        # Click SAVE button and verify saved address appears!
        r_sv_tag = self.client.eval_js(
            r"""(() => {
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const btn = Array.from(document.querySelectorAll('button, input[type="submit"], div')).find(e =>
                e.offsetParent && e.children.length <= 1 && /^(?:save|save\s+address|save\s+and\s+deliver\s+here)$/i.test(clean(e.innerText || e.value || ''))
              );
              if (!btn) return false;
              btn.setAttribute('data-ultron-save-addr', '1');
              return true;
            })()""",
            session=sess,
            cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        if not (r_sv_tag.ok and r_sv_tag.data.get("result") is True):
            return self.engine.finish_task(task, BrowserTaskStatus.PARTIALLY_COMPLETED, error="All address fields filled & verified, but SAVE button was not found.")

        self.client.click('[data-ultron-save-addr="1"]', session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        time.sleep(2.2)

        # Verify the newly saved address now appears in Manage Addresses (and form closed without error)
        r_ver = self.client.eval_js(
            f"""(() => {{
              const body = (document.body?.innerText || '').toLowerCase();
              const hasName = body.includes({json.dumps(vals['name'].lower())});
              const hasPin = body.includes({json.dumps(re.sub(r'\\D', '', vals['pincode'])[:6])});
              const pi = document.querySelector('input[name="pincode"]');
              const formStillOpen = Boolean(pi && pi.offsetParent !== null);
              return {{ saved: Boolean(hasName && hasPin && !formStillOpen), hasName, hasPin, formStillOpen }};
            }})()""",
            session=sess,
            cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        ver_d = (r_ver.data or {}).get("result") if r_ver.ok else {}
        task.extracted_data["new_address_saved"] = ver_d
        if not ver_d.get("saved"):
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.PARTIALLY_COMPLETED,
                error="Clicked SAVE on the new address form, but Flipkart still shows the form or validation message. Please check the visible browser.",
            )
        task.note_step(f"Created & saved new delivery address for '{vals['name']}' ({vals['pincode']})")

        if not return_to_checkout:
            out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out["message"] = f"Created and saved your new {plat_name} delivery address for {vals['name']} ({vals['locality']}, {vals['city']} - {vals['pincode']})."
            return out

        # Return to /viewcheckout, select the newly created address, and proceed to SuperCoins question!
        co_url = "https://www.flipkart.com/viewcheckout?view=FLIPKART&marketplace=FLIPKART&tr_tenant=FLIPKART"
        self.client.open(co_url, session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
        time.sleep(1.5)
        return self._switch_saved_address_in_checkout(
            task=task,
            sess=sess,
            plat=plat,
            plat_name=plat_name,
            address_query=f"{vals['name']} {vals['address'][:25]}",
        )

    def _switch_saved_address_in_checkout(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
        address_query: str = "",
    ) -> dict[str, Any]:
        """Open Flipkart's 'Select delivery address' modal via Change, list saved addresses,
        or select the requested saved address and verify Deliver-to updated!"""
        modal = self._read_saved_addresses_modal(task=task, sess=sess)
        if not modal.get("open"):
            summary = self._read_checkout_summary(task=task, sess=sess)
            chg_sel = str(summary.get("change_address_selector") or "")
            if chg_sel:
                self.client.click(chg_sel, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                time.sleep(1.8)
                modal = self._read_saved_addresses_modal(task=task, sess=sess)

        addrs = modal.get("addresses") or []
        task.extracted_data["saved_addresses"] = addrs
        if not addrs:
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.PARTIALLY_COMPLETED,
                error="Could not read saved delivery addresses modal on Flipkart checkout. Please pick your address directly in Chrome.",
            )

        # Resolve requested saved address (by 1-based number / ordinal OR name/street match)
        chosen_addr: Optional[dict[str, Any]] = None
        aq = (address_query or "").strip()
        if aq:
            ord_m = re.match(r"^(?:address\s+|option\s+|#)?(\d{1,2}|first|second|third|fourth|fifth|sixth|1st|2nd|3rd|4th|5th|6th)\b", aq.lower())
            ord_map = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "sixth": 6, "6th": 6}
            if ord_m:
                tok = ord_m.group(1)
                idx = (int(tok) if tok.isdigit() else ord_map.get(tok, 0)) - 1
                if 0 <= idx < len(addrs):
                    chosen_addr = addrs[idx]
            if chosen_addr is None:
                # Token overlap against name + address
                scored = [(_token_overlap_score(aq, f"{a.get('name', '')} {a.get('address', '')}"), a) for a in addrs]
                scored.sort(key=lambda x: x[0], reverse=True)
                if scored and scored[0][0] >= 0.45 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                    chosen_addr = scored[0][1]

        if chosen_addr is None:
            lines = [f"{a['index']}. {a['summary']}" + (" [Currently Selected]" if a.get("selected") else "") for a in addrs]
            task.remaining_steps = ["Pick saved address or add new address", "Check SuperCoins & open Payment window"]
            return self.engine.request_user_input(
                task,
                "checkout_address_pick",
                "Here are your saved delivery addresses:\n"
                + "\n".join(lines)
                + "\nWhich number/name should I deliver to? (Or say 'add new address' to create a new one, or 'keep current'.)",
                missing_fields=["address_choice"],
                resume_cb=lambda u: self._resume_address_step(
                    task=task, sess=sess, plat=plat, plat_name=plat_name, user_values=u or {}
                ),
            )

        # Click the chosen saved address card and verify Deliver-to updates!
        self.client.click(str(chosen_addr["selector"]), session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        time.sleep(2.0)
        # Some Flipkart flows show a 'Deliver Here' button after selecting an address card
        r_dh = self.client.eval_js(
            r"""(() => {
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const b = Array.from(document.querySelectorAll('div, button, span')).find(e => e.offsetParent && e.children.length <= 1 && /^deliver\s+here$/i.test(clean(e.innerText || '')));
              if (!b) return false;
              b.setAttribute('data-ultron-dh', '1');
              return true;
            })()""",
            session=sess,
            cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        if r_dh.ok and r_dh.data.get("result") is True:
            self.client.click('[data-ultron-dh="1"]', session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            time.sleep(2.0)

        after_sum = self._read_checkout_summary(task=task, sess=sess)
        task.extracted_data["selected_address"] = after_sum.get("deliver_to")
        task.note_step(f"Switched delivery address to: {(after_sum.get('deliver_to') or {}).get('summary') or chosen_addr['summary']}")
        return self._ask_supercoins_or_proceed(task=task, sess=sess, plat=plat, plat_name=plat_name)

    def _resume_address_step(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
        user_values: dict[str, Any],
    ) -> dict[str, Any]:
        """Handle Boss's reply to the Delivery Address prompt (keep / switch saved / create new)."""
        if user_values.get("keep_address") is True:
            return self._ask_supercoins_or_proceed(task=task, sess=sess, plat=plat, plat_name=plat_name)
        # Check if Boss already supplied new address details directly
        addr_keys = {"name", "full_name", "phone", "mobile", "pincode", "locality", "address", "city", "state"}
        if any(k in user_values for k in addr_keys):
            return self._create_new_delivery_address(
                task=task, sess=sess, plat=plat, plat_name=plat_name, provided=user_values, return_to_checkout=True
            )
        txt = str(
            user_values.get("address_choice")
            or user_values.get("text")
            or user_values.get("goal")
            or ""
        ).strip()
        low = txt.lower()
        # If Boss asks right here on Order Summary to remove other items / remove all items from cart,
        # handle it cleanly and automatically return to Order Summary (Address -> SuperCoins -> Payment)!
        if re.search(r"\b(remove\s+all|clear\s+(?:my\s+)?cart|empty\s+(?:my\s+)?cart|ella\s+items?)\b", low):
            return self.manage_cart_items(
                site=plat, remove_all=True, proceed_to_checkout=False, headed=(sess == AgentBrowserClient.SESSION_INTERACTIVE), user_request=txt
            )
        if re.search(r"\b(remove\s+other|keep\s+only|delete\s+other|remove\s+them)\b", low):
            return self.manage_cart_items(
                site=plat,
                keep_item=str(user_values.get("selected_product") or self._last_added_item.get(plat) or ""),
                keep_only=True,
                proceed_to_checkout=True,
                headed=(sess == AgentBrowserClient.SESSION_INTERACTIVE),
                user_request=txt,
            )
        if re.search(r"\b(new\s+address|add\s+new|create\s+(?:a\s+)?new|pudhu\s+address|puthu\s+address)\b", low):
            return self._create_new_delivery_address(
                task=task, sess=sess, plat=plat, plat_name=plat_name, provided={}, return_to_checkout=True
            )
        if re.search(r"\b(no|no\s+need|keep|same\s+address|continue|proceed|dont\s+change|don'?t\s+change|vendam|vena|paravala|idhe\s+podhum)\b", low) and not re.search(r"\b(change\s+to|switch\s+to|deliver\s+to)\b", low):
            return self._ask_supercoins_or_proceed(task=task, sess=sess, plat=plat, plat_name=plat_name)
        # Otherwise Boss wants to list or pick a saved address
        cleaned_q = re.sub(r"(?i)\b(?:change|switch|select|pick|use|deliver\s+to|show|saved|delivery|address|addresses|pannu|maathu|mathu)\b", " ", txt).strip()
        return self._switch_saved_address_in_checkout(
            task=task, sess=sess, plat=plat, plat_name=plat_name, address_query=cleaned_q
        )

    def _wait_for_checkout_summary_hydrated(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        timeout_s: float = 5.5,
    ) -> dict[str, Any]:
        """Poll Flipkart /viewcheckout until Order Summary (Deliver to / SuperCoins / Continue)
        actually hydrates in the DOM so we NEVER read a blank loading spinner!"""
        deadline = time.monotonic() + timeout_s
        last: dict[str, Any] = {}
        while True:
            cur = self._read_checkout_summary(task=task, sess=sess)
            last = cur or last
            if cur and cur.get("is_order_summary") and (
                (cur.get("deliver_to") or {}).get("summary")
                or cur.get("continue_selector")
                or (cur.get("supercoins") or {}).get("available")
                or cur.get("items")
            ):
                return cur
            if time.monotonic() >= deadline or self.engine.is_cancelled():
                return last
            time.sleep(0.45)

    def _run_interactive_checkout_summary(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
        chosen_title: str = "",
        verified_qty: int = 1,
        verified_total: str = "",
    ) -> dict[str, Any]:
        """Pause cleanly on Flipkart /viewcheckout Order Summary:
        1. Ask whether to keep, switch saved, or create a new delivery address.
        2. Then (if SuperCoins are available) ask whether to apply SuperCoins.
        3. Then click Continue and STOP strictly at Step 3 Payment Window!"""
        summary = self._wait_for_checkout_summary_hydrated(task=task, sess=sess, timeout_s=5.0)
        task.extracted_data["order_summary"] = summary
        if not summary.get("is_order_summary"):
            return self._continue_to_payment_step(task=task, sess=sess, plat=plat, plat_name=plat_name)

        addr_s = (summary.get("deliver_to") or {}).get("summary") or "your current saved address"
        tot = summary.get("total_amount") or verified_total or ""
        sc = summary.get("supercoins") or {}
        sc_hint = f" (SuperCoins available: {sc.get('balance')} — {sc.get('save_text')})" if sc.get("available") else ""
        sum_items = summary.get("items") or []
        item_desc = chosen_title or ((sum_items[0].get("title") if sum_items else "") or "your item")
        qty_disp = (sum_items[0].get("qty") if sum_items else None) or verified_qty
        extra_items_hint = ""
        if len(sum_items) > 1:
            names = ", ".join(str(x.get("title") or "item")[:40] for x in sum_items[:4])
            extra_items_hint = (
                f" Note: Your checkout currently has {len(sum_items)} items ({names}) — "
                "say 'remove other items, keep only this' if you only want this item."
            )

        task.remaining_steps = [
            "Confirm or change delivery address",
            "Confirm SuperCoins usage (if available)",
            "Click Continue to open Payment window",
        ]
        return self.engine.request_user_input(
            task,
            "checkout_address",
            f"Verified '{item_desc}' (Qty: {qty_disp}, Total: {tot}) and opened Order Summary on {plat_name}.{sc_hint}{extra_items_hint} "
            f"Current delivery address: {addr_s}. "
            "Do you want to change your delivery address (switch saved address / add a new address), or keep this address?",
            missing_fields=["address_choice"],
            resume_cb=lambda u: self._resume_address_step(
                task=task, sess=sess, plat=plat, plat_name=plat_name, user_values=u or {}
            ),
        )

    def handle_checkout_address(
        self,
        *,
        site: str = "flipkart",
        keep_address: bool = False,
        address_choice: str = "",
        create_new: bool = False,
        new_address_fields: Optional[dict[str, Any]] = None,
        headed: bool = True,
        user_request: str = "",
    ) -> dict[str, Any]:
        """Direct entry point for keeping, switching saved, or creating a new Flipkart delivery address."""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        plat = normalize_ecommerce_site(site, "", user_request)
        plat_name = ECOMMERCE_PLATFORMS.get(plat, {}).get("name", plat.title())
        task = self.engine.start_task(
            user_request or f"Manage {plat_name} delivery address",
            workflow="shopping_checkout_address",
            website="https://www.flipkart.com/viewcheckout?view=FLIPKART&marketplace=FLIPKART&tr_tenant=FLIPKART",
            session_name=sess,
            remaining_steps=["Manage delivery address", "Check SuperCoins & open Payment window"],
        )
        if create_new or new_address_fields:
            return self._create_new_delivery_address(
                task=task,
                sess=sess,
                plat=plat,
                plat_name=plat_name,
                provided=new_address_fields or {},
                return_to_checkout=True,
            )
        # Ensure we are on /viewcheckout
        r_u = self.client.eval_js("location.href", session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        cur_u = str((r_u.data or {}).get("result") or "") if r_u.ok else ""
        if not re.search(r"/(?:viewcheckout|checkout)\b", cur_u, re.I):
            self.client.open("https://www.flipkart.com/viewcheckout?view=FLIPKART&marketplace=FLIPKART&tr_tenant=FLIPKART", session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
        self._wait_for_checkout_summary_hydrated(task=task, sess=sess, timeout_s=5.0)
        if keep_address:
            return self._ask_supercoins_or_proceed(task=task, sess=sess, plat=plat, plat_name=plat_name)
        return self._switch_saved_address_in_checkout(
            task=task, sess=sess, plat=plat, plat_name=plat_name, address_query=address_choice
        )

    def handle_checkout_supercoins(
        self,
        *,
        use_supercoins: Optional[bool] = None,
        site: str = "flipkart",
        headed: bool = True,
        user_request: str = "",
    ) -> dict[str, Any]:
        """Direct entry point to apply/skip SuperCoins on /viewcheckout and click Continue to Payment."""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        plat = normalize_ecommerce_site(site, "", user_request)
        plat_name = ECOMMERCE_PLATFORMS.get(plat, {}).get("name", plat.title())
        task = self.engine.start_task(
            user_request or f"Apply SuperCoins & proceed to {plat_name} Payment",
            workflow="shopping_checkout_supercoins",
            website="https://www.flipkart.com/viewcheckout?view=FLIPKART&marketplace=FLIPKART&tr_tenant=FLIPKART",
            session_name=sess,
            remaining_steps=["Handle SuperCoins", "Click Continue to open Payment window"],
        )
        self._wait_for_checkout_summary_hydrated(task=task, sess=sess, timeout_s=4.5)
        return self._ask_supercoins_or_proceed(
            task=task, sess=sess, plat=plat, plat_name=plat_name, use_supercoins=use_supercoins
        )

    def manage_cart_items(
        self,
        *,
        site: str = "flipkart",
        keep_item: str = "",
        remove_item: str = "",
        keep_only: bool = False,
        remove_all: bool = False,
        proceed_to_checkout: Optional[bool] = None,
        headed: bool = True,
        user_request: str = "",
    ) -> dict[str, Any]:
        """Remove unwanted/other items OR remove ALL items from the live cart (handling Flipkart's
        async XHR removal & confirmation popup cleanly), verify remaining cart contents, and on
        live keep-only flows automatically click Place Order -> Address -> SuperCoins -> Payment!"""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        plat = normalize_ecommerce_site(site, "", user_request)
        plat_name = ECOMMERCE_PLATFORMS.get(plat, {}).get("name", plat.title())
        cart_url = ECOMMERCE_PLATFORMS.get(plat, {}).get("cart", "")
        task = self.engine.start_task(
            user_request or (f"Remove all items from {plat_name} cart" if remove_all else f"Remove unwanted items from {plat_name} cart"),
            workflow="shopping_cart_manage",
            website=cart_url,
            session_name=sess,
            remaining_steps=[
                f"Open {plat_name} cart",
                "Remove all items & verify empty cart" if remove_all else "Remove unwanted items, verify cart & continue to Order Summary",
            ],
        )

        # Open /viewcart cleanly and wait for SPA hydration
        r_u = self.client.eval_js("location.href", session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        cur_u = str((r_u.data or {}).get("result") or "") if r_u.ok else ""
        if not re.search(r"/(?:viewcart|cart|bag)\b", cur_u, re.I) and cart_url:
            self.client.open(cart_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
            cur_u = cart_url
        is_local = self._is_local_mock(cur_u)
        cart_info = self._wait_for_cart_hydrated(task=task, sess=sess, timeout_s=1.5 if is_local else 4.8)
        items = cart_info.get("items") or []
        if not items:
            out_empty = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED if remove_all else BrowserTaskStatus.PARTIALLY_COMPLETED)
            out_empty["message"] = f"Your {plat_name} cart is already empty (0 items)."
            return out_empty

        # Determine keep_item fallback from the JUST-ADDED item first, then recent comparison!
        keep_clean = _clean_select_product_name(keep_item)
        if keep_only and not remove_all and not keep_clean:
            keep_clean = _clean_select_product_name(self._last_added_item.get(plat) or "")
            if not keep_clean:
                rec = self._recent_comparisons.get(plat)
                if rec and rec[1]:
                    keep_clean = _clean_select_product_name(str(rec[1][0].get("title") or ""))

        def _cart_title_score(want: str, title: str) -> float:
            w_norm = re.sub(r"[^a-z0-9]+", " ", (want or "").lower()).strip()
            t_norm = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
            if not w_norm or not t_norm:
                return 0.0
            w_toks = {t for t in w_norm.split() if len(t) >= 2 or t.isdigit()}
            t_toks = {t for t in t_norm.split() if len(t) >= 2 or t.isdigit()}
            if not w_toks or not t_toks:
                return 0.0
            inter = len(w_toks & t_toks)
            union = len(w_toks | t_toks)
            jacc = inter / union
            miss_ratio = (len(w_toks) - inter) / len(w_toks)
            bonus = 0.50 if w_norm == t_norm else (0.20 if (w_norm in t_norm or t_norm in w_norm) else 0.0)
            return jacc + bonus - (0.30 * miss_ratio)

        removed_titles: list[str] = []
        for _pass in range(min(15, len(items) + 2)):
            cur_cart = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
            cur_items = cur_cart.get("items") or []
            if not cur_items:
                break
            target_row = None
            if remove_all:
                target_row = cur_items[0]
            elif keep_only and keep_clean:
                # Pick STRICTLY the single highest-scoring exact match to keep (so two same-brand
                # items like 'Anti-Dandruff' vs 'Anti-Hair Fall' never both get kept!)
                if len(cur_items) <= 1:
                    break
                scored_keep = [(_cart_title_score(keep_clean, str(it.get("title") or "")), idx, it) for idx, it in enumerate(cur_items)]
                scored_keep.sort(key=lambda x: x[0], reverse=True)
                best_score, best_keep_idx, _ = scored_keep[0]
                if best_score < 0.35:
                    break
                for idx, it in enumerate(cur_items):
                    if idx != best_keep_idx:
                        target_row = it
                        break
            elif remove_item:
                rm_clean = _clean_select_product_name(remove_item)
                scored_rm = [(_cart_title_score(rm_clean, str(it.get("title") or "")), it) for it in cur_items]
                scored_rm.sort(key=lambda x: x[0], reverse=True)
                if scored_rm and scored_rm[0][0] >= 0.45:
                    # Only remove once when targeting a named item unless exact duplicate exists
                    if not any(str(scored_rm[0][1].get("title") or "").lower() == rt.lower() for rt in removed_titles):
                        target_row = scored_rm[0][1]
            if target_row is None:
                break

            row_sel = str(target_row.get("row_selector") or "")
            target_title = str(target_row.get("title") or "item")
            # Tag the Remove button inside this exact cart row (supporting React-Native-Web onClick!)
            r_tag = self.client.eval_js(
                f"""(() => {{
                  const row = document.querySelector({json.dumps(row_sel)});
                  if (!row) return '';
                  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
                  const leaf = Array.from(row.querySelectorAll('div, button, a, span')).find(e => e.offsetParent && e.children.length === 0 && /^(?:remove|delete)$/i.test(clean(e.innerText || '')));
                  if (!leaf) return '';
                  let cur = leaf, best = leaf;
                  for (let i = 0; i < 6 && cur && cur !== row; i++) {{
                    const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
                    if (pk && cur[pk] && typeof cur[pk].onClick === 'function') {{ best = cur; break; }}
                    cur = cur.parentElement;
                  }}
                  best.setAttribute('data-ultron-rm-btn', '1');
                  return '[data-ultron-rm-btn="1"]';
                }})()""",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            rm_sel = str((r_tag.data or {}).get("result") or "") if r_tag.ok else ""
            if not rm_sel:
                break
            prev_cnt = len(cur_items)
            self.client.click(rm_sel, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            time.sleep(0.9)

            # Handle Flipkart's confirmation popup ("Remove Item" -> "Remove") if shown!
            r_conf = self.client.eval_js(
                r"""(() => {
                  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
                  const leaves = Array.from(document.querySelectorAll('div, button, span')).filter(e => {
                    if (!e.offsetParent || e.children.length > 1) return false;
                    return /^remove$/i.test(clean(e.innerText || ''));
                  });
                  for (const lf of leaves) {
                    const box = lf.closest('[role="dialog"], [aria-modal="true"]') || lf.parentElement?.parentElement;
                    const bt = clean((box && box.innerText) || '');
                    if (/cancel|are\s+you\s+sure|remove\s+item/i.test(bt)) {
                      let cur = lf, best = lf;
                      for (let i = 0; i < 6 && cur; i++) {
                        const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
                        if (pk && cur[pk] && typeof cur[pk].onClick === 'function') { best = cur; break; }
                        cur = cur.parentElement;
                      }
                      best.setAttribute('data-ultron-rm-conf', '1');
                      return true;
                    }
                  }
                  return false;
                })()""",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            if r_conf.ok and r_conf.data.get("result") is True:
                self.client.click('[data-ultron-rm-conf="1"]', session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                time.sleep(0.8)

            # POLL up to 4.5s for async XHR removal to actually reduce item count in live DOM!
            # (Fixes false "unable to remove" voice mismatch when Flipkart's removal XHR takes ~1.5s!)
            removed_verified = False
            poll_deadline = time.monotonic() + (2.0 if is_local else 4.8)
            while time.monotonic() < poll_deadline and not self.engine.is_cancelled():
                chk_cart = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
                chk_items = chk_cart.get("items") or []
                if len(chk_items) < prev_cnt:
                    removed_verified = True
                    break
                time.sleep(0.4)
            if removed_verified:
                removed_titles.append(target_title)
            else:
                break

        final_cart = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        rem_items = final_cart.get("items") or []
        task.extracted_data["removed_items"] = removed_titles
        task.extracted_data["remaining_items"] = rem_items
        task.extracted_data["cart_total"] = final_cart.get("grand_total") or final_cart.get("subtotal") or ""

        if remove_all:
            ok_empty = len(rem_items) == 0
            out_all = self.engine.finish_task(
                task,
                BrowserTaskStatus.COMPLETED_AND_VERIFIED if ok_empty else BrowserTaskStatus.PARTIALLY_COMPLETED,
            )
            out_all["message"] = (
                f"Removed all {len(removed_titles)} item(s) ({', '.join(removed_titles)}) from your {plat_name} cart. Your cart is now empty."
                if ok_empty
                else f"Removed {len(removed_titles)} item(s), but {len(rem_items)} item(s) still remain in your {plat_name} cart."
            )
            return out_all

        # On real Flipkart/Amazon keep-only flows, automatically continue to Place Order -> Address -> SuperCoins -> Payment!
        want_continue_co = (
            bool(proceed_to_checkout)
            if proceed_to_checkout is not None
            else (bool(keep_only) and not is_local and plat in ("flipkart", "amazon") and not self._user_forbade_checkout(user_request))
        )
        if want_continue_co and rem_items:
            handoff = self._proceed_to_payment_window(
                task=task, sess=sess, plat=plat, plat_name=plat_name, stop_at_order_summary=True
            )
            # Verified fallback if Flipkart's /viewcart Place Order button didn't navigate after DOM removal
            if plat == "flipkart" and handoff.get("stage") not in ("order_summary_open", "payment_window_open", "checkout_login_required"):
                co_url = "https://www.flipkart.com/viewcheckout?view=FLIPKART&marketplace=FLIPKART&tr_tenant=FLIPKART"
                self.client.open(co_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
                time.sleep(1.5)
                handoff = self._proceed_to_payment_window(
                    task=task, sess=sess, plat=plat, plat_name=plat_name, stop_at_order_summary=True
                )
            if handoff.get("stage") == "order_summary_open":
                res_sum = self._run_interactive_checkout_summary(
                    task=task,
                    sess=sess,
                    plat=plat,
                    plat_name=plat_name,
                    chosen_title=str(rem_items[0].get("title") or ""),
                    verified_qty=int(rem_items[0].get("quantity") or 1),
                    verified_total=str(final_cart.get("grand_total") or ""),
                )
                if removed_titles and isinstance(res_sum, dict) and res_sum.get("message"):
                    res_sum["message"] = (
                        f"Removed {len(removed_titles)} other item(s) ({', '.join(removed_titles)}) from your cart and clicked Place Order. "
                        + str(res_sum["message"])
                    )
                return res_sum

        out = self.engine.finish_task(
            task,
            BrowserTaskStatus.COMPLETED_AND_VERIFIED if (removed_titles or len(rem_items) <= 1) else BrowserTaskStatus.PARTIALLY_COMPLETED,
        )
        rem_str = ", ".join(f"{it['title']} (Qty {it['quantity']})" for it in rem_items) or "empty"
        out["message"] = (
            f"Removed {len(removed_titles)} item(s) ({', '.join(removed_titles) or 'none needed'}) from your {plat_name} cart. "
            f"Remaining in cart: {rem_str} (Total: {task.extracted_data['cart_total'] or 'check cart'})."
        )
        return out

    def update_cart_quantity(
        self,
        *,
        quantity: int,
        site: str = "flipkart",
        item_name: str = "",
        delta: int = 0,
        headed: bool = True,
        user_request: str = "",
    ) -> dict[str, Any]:
        """Update product quantity directly on Flipkart /viewcheckout OR /viewcart (via Flipkart's
        Qty: N dropdown pill or standard select/stepper), wait for price recalculation, and verify!"""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        plat = normalize_ecommerce_site(site, "", user_request)
        plat_name = ECOMMERCE_PLATFORMS.get(plat, {}).get("name", plat.title())
        task = self.engine.start_task(
            user_request or f"Update product quantity on {plat_name}",
            workflow="shopping_quantity",
            website=ECOMMERCE_PLATFORMS.get(plat, {}).get("cart", ""),
            session_name=sess,
            remaining_steps=["Locate item Qty control", "Select new quantity & verify updated total"],
        )

        # Inspect current screen (/viewcheckout OR /viewcart)
        r_u = self.client.eval_js("location.href", session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        cur_u = str((r_u.data or {}).get("result") or "") if r_u.ok else ""
        if not re.search(r"/(?:viewcheckout|checkout|viewcart|cart|bag)\b", cur_u, re.I):
            cart_url = ECOMMERCE_PLATFORMS.get(plat, {}).get("cart", "")
            if cart_url:
                self.client.open(cart_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                self._wait_for_cart_hydrated(task=task, sess=sess, timeout_s=4.5)

        # Locate target item's Qty pill & current qty
        js_find_qty = f"""(() => {{
          const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
          const isVis = el => {{ const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden'; }};
          const wantItem = {json.dumps(_clean_select_product_name(item_name).lower())};
          const pills = Array.from(document.querySelectorAll('div, button, span')).filter(el => {{
            if (!isVis(el) || el.closest('header, nav, footer')) return false;
            const r = el.getBoundingClientRect();
            return r.width >= 40 && r.width <= 150 && r.height >= 18 && r.height <= 50 && /^qty\\s*:\\s*\\d+$/i.test(clean(el.innerText || ''));
          }});
          const uniq = [];
          for (const p of pills) {{
            const pr = p.getBoundingClientRect();
            const idx = uniq.findIndex(u => Math.abs(u.getBoundingClientRect().top - pr.top) < 18 && Math.abs(u.getBoundingClientRect().left - pr.left) < 18);
            if (idx < 0) uniq.push(p);
            else if ((pr.width * pr.height) < (uniq[idx].getBoundingClientRect().width * uniq[idx].getBoundingClientRect().height)) uniq[idx] = p;
          }}
          let chosen = uniq[0] || null;
          if (wantItem && uniq.length > 1) {{
            for (const p of uniq) {{
              let box = p.parentElement;
              for (let d = 0; d < 9 && box; d++) {{
                if ((box.innerText || '').toLowerCase().includes(wantItem.slice(0, 18))) {{ chosen = p; break; }}
                box = box.parentElement;
              }}
              if (chosen === p) break;
            }}
          }}
          if (!chosen) return {{ found: false }};
          const qm = clean(chosen.innerText).match(/(\\d+)/);
          const curQty = qm ? parseInt(qm[1], 10) : 1;
          const r = chosen.getBoundingClientRect();
          chosen.setAttribute('data-ultron-qty-pill', '1');
          return {{ found: true, cur_qty: curQty, rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], selector: '[data-ultron-qty-pill="1"]' }};
        }})()"""
        qf = _eval_js_dict(self.client, js_find_qty, task=task, engine=self.engine)
        if not qf.get("found"):
            return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Could not find a visible 'Qty:' dropdown on {plat_name}.")

        cur_qty = int(qf.get("cur_qty") or 1)
        target_qty = max(1, min(10, (cur_qty + delta) if delta else int(quantity or 1)))
        if target_qty == cur_qty:
            out_same = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_same["message"] = f"Quantity is already {cur_qty} on {plat_name}."
            return out_same

        pill_rect = qf.get("rect") or [56, 518, 75, 32]
        # 1. Click Qty pill to open dropdown popup
        self.client.click(str(qf["selector"]), session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        time.sleep(0.8)

        # 2. Pick exact target option anchored near the pill's x/y (NEVER clicking header 'More'!)
        want_label = str(target_qty) if target_qty <= 3 else "more"
        js_pick_opt = f"""(() => {{
          const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
          const px = {int(pill_rect[0])}, py = {int(pill_rect[1])};
          const want = {json.dumps(want_label)};
          const cands = Array.from(document.querySelectorAll('div, li, button, span')).filter(el => {{
            const r = el.getBoundingClientRect();
            const st = getComputedStyle(el);
            if (r.width < 20 || r.width > 220 || r.height < 16 || r.height > 60 || st.display === 'none' || st.visibility === 'hidden') return false;
            if (Math.abs(r.left - px) > 120 || r.top < py - 40 || r.top > py + 280) return false;
            return clean(el.innerText || '').toLowerCase() === want && el.children.length <= 1;
          }});
          if (!cands.length) return '';
          cands.sort((a, b) => (a.getBoundingClientRect().width * a.getBoundingClientRect().height) - (b.getBoundingClientRect().width * b.getBoundingClientRect().height));
          let cur = cands[0], best = cands[0];
          for (let i = 0; i < 6 && cur; i++) {{
            const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
            if (pk && cur[pk] && typeof cur[pk].onClick === 'function') {{ best = cur; break; }}
            cur = cur.parentElement;
          }}
          best.setAttribute('data-ultron-qty-opt', '1');
          return '[data-ultron-qty-opt="1"]';
        }})()"""
        r_opt = self.client.eval_js(js_pick_opt, session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        opt_sel = str((r_opt.data or {}).get("result") or "") if r_opt.ok else ""
        if not opt_sel:
            return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Opened Qty dropdown on {plat_name}, but option '{want_label}' was not found.")

        self.client.click(opt_sel, session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        time.sleep(0.9)

        # If target_qty > 3, Flipkart opens an 'Enter Quantity' input modal -> fill target_qty + Apply!
        if target_qty > 3:
            r_m = self.client.eval_js(
                f"""(() => {{
                  const inp = Array.from(document.querySelectorAll('input')).find(i => i.offsetParent && i.name !== 'q');
                  if (!inp) return false;
                  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                  if (setter) setter.call(inp, {json.dumps(str(target_qty))}); else inp.value = {json.dumps(str(target_qty))};
                  inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
                  inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
                  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
                  const btn = Array.from(document.querySelectorAll('button, div, span')).find(e => e.offsetParent && e.children.length <= 1 && /^(?:apply|save|ok|confirm)$/i.test(clean(e.innerText || '')));
                  if (btn) {{ btn.setAttribute('data-ultron-qty-apply', '1'); return true; }}
                  return false;
                }})()""",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            if r_m.ok and r_m.data.get("result") is True:
                self.client.click('[data-ultron-qty-apply="1"]', session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1

        # Poll up to 3.0s and objectively VERIFY Qty updated in DOM + read new Total Amount!
        actual_qty = cur_qty
        new_total = ""
        for _ in range(7):
            time.sleep(0.45)
            chk = _eval_js_dict(self.client, js_find_qty, task=task, engine=self.engine)
            actual_qty = int(chk.get("cur_qty") or cur_qty)
            if actual_qty == target_qty:
                sum_now = self._read_checkout_summary(task=task, sess=sess)
                new_total = sum_now.get("total_amount") or ""
                if not new_total:
                    vc_now = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
                    new_total = vc_now.get("grand_total") or vc_now.get("subtotal") or ""
                break

        verified = actual_qty == target_qty
        task.extracted_data["quantity_update"] = {
            "before": cur_qty,
            "requested": target_qty,
            "actual": actual_qty,
            "verified": verified,
            "updated_total": new_total,
        }
        out = self.engine.finish_task(
            task,
            BrowserTaskStatus.COMPLETED_AND_VERIFIED if verified else BrowserTaskStatus.FAILED,
            error="" if verified else f"Clicked quantity {target_qty} on {plat_name}, but live DOM still shows Qty: {actual_qty}.",
        )
        if verified:
            out["message"] = f"Updated quantity from {cur_qty} to {actual_qty} on {plat_name}" + (f" (new Total Amount: {new_total})." if new_total else ".")
        return out

    def _proceed_to_payment_window(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        plat: str,
        plat_name: str,
        stop_at_order_summary: bool = False,
    ) -> dict[str, Any]:
        """Advance safely from an open verified multi-step cart (e.g. Flipkart /viewcart 'Place Order'
        -> /viewcheckout Order Summary -> 'Continue') UNTIL either Order Summary (when interactive
        address/SuperCoins confirmation is requested) OR Payment Options window is visible,
        and STOP STRICTLY BEFORE ANY PAYMENT / FINAL ORDER CONFIRMATION!
        NEVER clicks Pay / Pay Now / Pay ₹... / Confirm Order / COD / UPI / Card / OTP."""
        probe_step_js = r"""(() => {
          window.__ultronCoSeq = window.__ultronCoSeq || 1;
          const clean = s => (s || '').replace(/\s+/g, ' ').trim();
          const isVis = el => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const st = getComputedStyle(el);
            return r.width > 18 && r.height > 16 && st.display !== 'none' && st.visibility !== 'hidden';
          };
          const body = clean((document.body && document.body.innerText) || '');
          const url = location.href;
          // Detect Payment Options window (HARD STOP!)
          const paymentHits = [];
          for (const [k, rx] of [
            ['payment_options', /\b(payment\s+options|select\s+a?\s*payment\s+method|choose\s+payment|how\s+would\s+you\s+like\s+to\s+pay)\b/i],
            ['upi', /\b(upi|google\s*pay|phonepe|paytm|bhim\s+upi)\b/i],
            ['cards', /\b(credit\s*\/\s*debit|debit\s*\/\s*credit|add\s+new\s+card|card\s+number|cvv)\b/i],
            ['netbanking', /\b(net\s*banking|wallets?|cash\s+on\s+delivery)\b/i],
          ]) {
            if (rx.test(body)) paymentHits.push(k);
          }
          const isPaymentScreen = (
            (/\/(?:viewcheckout|checkout|payments?|buy\/payselect)\b/i.test(url) && paymentHits.length >= 2) ||
            (paymentHits.includes('payment_options') && paymentHits.length >= 2) ||
            (paymentHits.includes('upi') && paymentHits.includes('cards'))
          );
          const isLoginScreen = /\b(enter\s+email\/mobile\s+number|request\s+otp|verify\s+otp|sign\s+in\s+to\s+your\s+account)\b/i.test(body) && !isPaymentScreen;
          const isOrderSummary = Boolean(
            /\/(?:viewcheckout|checkout)\b/i.test(url) && !isPaymentScreen && !isLoginScreen &&
            (/\bdeliver\s+to\s*:/i.test(body) || /\bpay\s+using\s+supercoins\b/i.test(body) || /\border\s+summary\b/i.test(body))
          );

          // Locate safe intermediate button ONLY (NEVER Pay / Pay ₹ / Confirm Order / COD!)
          const isForbidden = txt => /\b(pay\s+now|pay\s*₹|pay\s+rs|make\s+payment|confirm\s+order|confirm\s*&\s*pay|place\s+your\s+order|complete\s+order|cash\s+on\s+delivery|submit\s+order|finish\s+order)\b/i.test(txt);
          const findBtn = (patterns) => {
            const cands = [];
            for (const el of document.querySelectorAll('button, [role="button"], input[type="submit"], a, div, span')) {
              if (!isVis(el) || el.closest('header, nav, footer')) continue;
              if ((el.tagName === 'DIV' || el.tagName === 'SPAN') && el.children.length > 3) continue;
              const r = el.getBoundingClientRect();
              if (r.width < 45 || r.width > 420 || r.height < 16 || r.height > 84) continue;
              const t = clean(el.innerText || el.value || el.getAttribute('aria-label') || '');
              if (!t || t.length > 42 || isForbidden(t)) continue;
              for (const rx of patterns) {
                if (rx.test(t)) {
                  // Walk up to attach React onClick handler when present!
                  let clickTarget = el;
                  let cur = el;
                  for (let i = 0; i < 6 && cur; i++) {
                    const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
                    if (pk && cur[pk] && typeof cur[pk].onClick === 'function') { clickTarget = cur; break; }
                    cur = cur.parentElement;
                  }
                  cands.push({ el: clickTarget, text: t, area: r.width * r.height, top: r.top });
                  break;
                }
              }
            }
            if (!cands.length) return null;
            cands.sort((a, b) => (b.el.tagName === 'BUTTON' ? 1 : 0) - (a.el.tagName === 'BUTTON' ? 1 : 0) || b.area - a.area);
            const hit = cands[0];
            const id = hit.el.getAttribute('data-ultron-co-btn') || ('u_co_' + (window.__ultronCoSeq++));
            hit.el.setAttribute('data-ultron-co-btn', id);
            return { selector: `[data-ultron-co-btn="${id}"]`, text: hit.text };
          };

          const placeOrderBtn = /\/(?:viewcart|cart|bag)\b/i.test(url)
            ? findBtn([/^place\s+order$/i, /^proceed\s+to\s+(?:buy|checkout)(?:\s*\(\d+\s*items?\))?$/i])
            : null;
          const acceptContinueBtn = /\/(?:viewcheckout|checkout)\b/i.test(url) && !isPaymentScreen
            ? findBtn([/^accept\s*&\s*continue$/i, /^accept\s+and\s+continue$/i])
            : null;
          const continueBtn = /\/(?:viewcheckout|checkout)\b/i.test(url) && !isPaymentScreen
            ? findBtn([/^continue$/i, /^continue\s+to\s+payment$/i])
            : null;

          return {
            url,
            is_payment_screen: isPaymentScreen,
            is_order_summary: isOrderSummary,
            payment_signals: paymentHits,
            is_login_screen: isLoginScreen,
            place_order_btn: placeOrderBtn,
            accept_continue_btn: acceptContinueBtn,
            continue_btn: continueBtn,
          };
        })()"""

        steps_taken: list[str] = []
        last_state: dict[str, Any] = {}
        for _hop in range(3):
            if self.engine.is_cancelled():
                break
            st = _eval_js_dict(self.client, probe_step_js, task=task, engine=self.engine)
            last_state = st or last_state
            if st.get("url"):
                task.current_url = str(st["url"])
            if st.get("is_payment_screen"):
                return {
                    "ok": True,
                    "stage": "payment_window_open",
                    "url": st.get("url") or task.current_url,
                    "payment_signals": st.get("payment_signals") or [],
                    "steps_taken": steps_taken,
                    "payment_untouched": True,
                }
            if st.get("is_login_screen"):
                return {
                    "ok": True,
                    "stage": "checkout_login_required",
                    "url": st.get("url") or task.current_url,
                    "steps_taken": steps_taken,
                    "payment_untouched": True,
                }
            if stop_at_order_summary and st.get("is_order_summary"):
                return {
                    "ok": True,
                    "stage": "order_summary_open",
                    "url": st.get("url") or task.current_url,
                    "steps_taken": steps_taken,
                    "payment_untouched": True,
                }

            btn = st.get("place_order_btn") or st.get("accept_continue_btn") or st.get("continue_btn")
            if not btn or not btn.get("selector"):
                break
            lbl = str(btn.get("text") or "Continue")
            btn_sel = str(btn["selector"])
            url_before_click = str(st.get("url") or task.current_url or "")
            # Scroll button into center viewport before clicking so sticky bars / below-fold layout never swallow the click!
            self.client.eval_js(
                f"(() => {{ const e = document.querySelector({json.dumps(btn_sel)}); if (e) e.scrollIntoView({{block:'center', behavior:'instant'}}); }})()",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            r_clk = self.client.click(btn_sel, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_clk.ok:
                break
            steps_taken.append(f"Clicked '{lbl}'")
            task.note_step(f"Clicked '{lbl}' on {plat_name} checkout")
            time.sleep(1.2)
            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
            navigated_away = False
            for _w in range(7):
                st_after = _eval_js_dict(self.client, probe_step_js, task=task, engine=self.engine)
                last_state = st_after or last_state
                cur_u_after = str(st_after.get("url") or "")
                if cur_u_after:
                    task.current_url = cur_u_after
                if cur_u_after and cur_u_after != url_before_click and not re.search(r"/(?:viewcart|cart|bag)\b", cur_u_after, re.I):
                    navigated_away = True
                if (
                    st_after.get("is_payment_screen")
                    or (stop_at_order_summary and st_after.get("is_order_summary"))
                    or st_after.get("accept_continue_btn")
                    or st_after.get("continue_btn")
                    or st_after.get("is_login_screen")
                ):
                    break
                time.sleep(0.45)

            # Live Flipkart recovery: if clicking Place Order on /viewcart?exploreMode=TRUE didn't navigate
            # off /viewcart, open Flipkart /viewcheckout directly and wait for Order Summary hydration!
            if (
                not navigated_away
                and plat == "flipkart"
                and re.search(r"/viewcart\b", str(last_state.get("url") or ""), re.I)
                and not self._is_local_mock(str(last_state.get("url") or ""))
            ):
                co_url = "https://www.flipkart.com/viewcheckout?view=FLIPKART&marketplace=FLIPKART&tr_tenant=FLIPKART"
                r_co = self.client.open(co_url, session=sess, headed=True, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_co.ok:
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
                    self._wait_for_checkout_summary_hydrated(task=task, sess=sess, timeout_s=5.0)
                    steps_taken.append("Opened Flipkart checkout Order Summary")

        final_st = _eval_js_dict(self.client, probe_step_js, task=task, engine=self.engine) or last_state
        if final_st.get("url"):
            task.current_url = str(final_st["url"])
        still_on_cart = bool(re.search(r"/(?:viewcart|gp/cart/view|cart(?:\?|$|/)|bag)\b", str(final_st.get("url") or ""), re.I))
        stage = (
            "payment_window_open"
            if final_st.get("is_payment_screen")
            else (
                "order_summary_open"
                if (stop_at_order_summary and final_st.get("is_order_summary"))
                else (
                    "checkout_login_required"
                    if final_st.get("is_login_screen")
                    else ("checkout_opened" if (steps_taken and not still_on_cart) else "stayed_in_cart")
                )
            )
        )
        return {
            "ok": bool(steps_taken or final_st.get("is_payment_screen") or final_st.get("is_order_summary")),
            "stage": stage,
            "url": final_st.get("url") or task.current_url,
            "payment_signals": final_st.get("payment_signals") or [],
            "steps_taken": steps_taken,
            "payment_untouched": True,
        }

    def open_payment_window_from_cart(
        self,
        *,
        site: str = "flipkart",
        headed: bool = True,
        user_request: str = "",
        interactive_summary: bool = True,
    ) -> dict[str, Any]:
        """Continue directly from an already-open cart (without re-adding items), click Place Order,
        pause on Order Summary to confirm delivery address & SuperCoins when interactive_summary=True,
        and stop strictly at the Payment Options window."""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        plat = normalize_ecommerce_site(site, "", user_request)
        plat_name = ECOMMERCE_PLATFORMS.get(plat, {}).get("name", plat.title())
        cart_url = ECOMMERCE_PLATFORMS.get(plat, {}).get("cart", "")
        task = self.engine.start_task(
            user_request or f"Open {plat_name} checkout from cart",
            workflow="shopping_checkout_handoff",
            website=cart_url,
            session_name=sess,
            remaining_steps=[f"Verify {plat_name} cart", "Click Place Order & review delivery address/SuperCoins"],
        )
        r_u = self.client.eval_js("location.href", session=sess, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        cur_u = str((r_u.data or {}).get("result") or "") if r_u.ok else ""
        if not re.search(r"/(?:viewcart|cart|bag|viewcheckout|checkout)\b", cur_u, re.I) and cart_url:
            r_o = self.client.open(cart_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_o.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_o.error)
            self._wait_for_cart_hydrated(task=task, sess=sess, timeout_s=4.5)
        handoff = self._proceed_to_payment_window(
            task=task,
            sess=sess,
            plat=plat,
            plat_name=plat_name,
            stop_at_order_summary=bool(interactive_summary and plat == "flipkart"),
        )
        task.extracted_data["payment_handoff"] = handoff
        if handoff.get("stage") == "order_summary_open":
            return self._run_interactive_checkout_summary(task=task, sess=sess, plat=plat, plat_name=plat_name)
        task.remaining_steps = ["User chooses preferred payment method and completes payment directly in Chrome"]
        out = self.engine.finish_task(
            task,
            BrowserTaskStatus.COMPLETED_AND_VERIFIED if handoff.get("ok") else BrowserTaskStatus.PARTIALLY_COMPLETED,
        )
        if handoff.get("stage") == "payment_window_open":
            out["message"] = f"Opened {plat_name} Payment Options window in Chrome ({', '.join(handoff.get('steps_taken') or [])}). Please choose your preferred payment method and complete payment directly."
        elif handoff.get("stage") == "checkout_login_required":
            out["message"] = f"{plat_name} checkout requires login/OTP in Chrome. Please log in directly in the visible browser."
        elif handoff.get("stage") == "checkout_opened":
            out["message"] = f"Clicked Place Order on {plat_name} — checkout is open in Chrome for you to confirm delivery and complete payment."
        else:
            out["message"] = f"{plat_name} cart is open in Chrome, but no Place Order button was available (cart may be empty or require login)."
        return out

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
        proceed_to_payment: Optional[bool] = None,
        require_atc_confirmation: Optional[bool] = None,
        require_login_before_atc: Optional[bool] = None,
        check_order_status: bool = False,
        headed: bool = True,
        user_request: str = "",
        _existing_task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        sess = (
            _existing_task.session_name
            if (_existing_task is not None and getattr(_existing_task, "session_name", ""))
            else (AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH)
        )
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
        min_budget = parsed.get("min_budget")
        budget = parsed["max_budget"]
        req_rating = parsed["min_rating"]
        req_count = int(parsed.get("requested_count") or 5)
        req_specs = parsed.get("requested_specs") or {}
        wants_best_in_tier = bool(parsed.get("wants_best_in_tier"))
        req_variant = parsed["variant"]
        req_qty = max(1, int(parsed["quantity"]))
        clean_select = _clean_select_product_name(select_product)

        # Smart intent safeguard:
        # 1. If Gemini Live set prepare_checkout=True on a generic discovery search ('nalla smartphone thedi kodu')
        #    with NO select_product and NO explicit cart intent -> run full 5-product comparison first!
        if (
            prepare_checkout
            and not clean_select
            and not url
            and parsed.get("is_generic_query")
            and not _has_explicit_cart_intent(user_request or query)
        ):
            prepare_checkout = False

        # 2. If prepare_checkout=True and user named a specific product model ('OnePlus Nord CE 6 Lite 5G')
        #    but Gemini Live omitted select_product -> bind select_product cleanly to clean_q!
        if prepare_checkout and not clean_select and not parsed.get("is_generic_query") and len(clean_q) >= 4:
            select_product = clean_q
            clean_select = clean_q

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

        # Direct product-page fast-path: if caller already passed an exact /dp/ or /p/itm product URL
        # with prepare_checkout=True, NEVER run search-card extraction on the product page (which grabs carousels)!
        direct_product_url = bool(
            prepare_checkout
            and url
            and re.search(r"(?:/dp/[A-Z0-9]{10}\b|/p/itm[a-z0-9]+|[?&]pid=[A-Z0-9]+)", url, re.I)
            and not re.search(r"(?:/s\?|/search\?)", url, re.I)
        )
        if direct_product_url and cached_chosen is None:
            cached_chosen = {
                "title": clean_select or clean_q or "Selected product",
                "href": url,
                "in_stock": True,
                "availability": "In Stock",
            }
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
                if min_budget is not None and min_budget > 0 and min_budget < b_int:
                    tier_min_applied = int(min_budget)
                    target_url += (
                        f"&p%5B%5D=facets.price_range.from%3D{tier_min_applied}"
                        f"&p%5B%5D=facets.price_range.to%3D{b_int}"
                    )
                elif wants_best_in_tier and b_int >= 15000 and parsed.get("is_generic_query"):
                    # Target the requested budget segment (e.g. ₹20,000–₹30,000 for 'best under ₹30,000')
                    # instead of returning random ₹11k–₹14k entry-level substitutes!
                    tier_min_applied = int(round((b_int * 0.65) / 1000.0)) * 1000
                    target_url += (
                        f"&p%5B%5D=facets.price_range.from%3D{tier_min_applied}"
                        f"&p%5B%5D=facets.price_range.to%3D{b_int}"
                    )
                else:
                    target_url += f"&p%5B%5D=facets.price_range.to%3D{b_int}"
            elif plat == "amazon" and budget is not None and budget > 0:
                b_int = int(budget)
                max_paise = b_int * 100
                if min_budget is not None and min_budget > 0 and min_budget < b_int:
                    tier_min_applied = int(min_budget)
                    target_url += f"&rh=p_36%3A{tier_min_applied * 100}-{max_paise}"
                elif wants_best_in_tier and b_int >= 15000 and parsed.get("is_generic_query"):
                    tier_min_applied = int(round((b_int * 0.65) / 1000.0)) * 1000
                    target_url += f"&rh=p_36%3A{tier_min_applied * 100}-{max_paise}"
                else:
                    target_url += f"&rh=p_36%3A-{max_paise}"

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

            # Honest WAF / Access Denied detection (e.g. Meesho Akamai EdgeSuite) — NEVER bypass!
            if obs.gate_type == "waf_blocked":
                task.extracted_data["platform"] = plat
                task.extracted_data["website_restricted"] = True
                task.extracted_data["gate_type"] = "waf_blocked"
                task.extracted_data["restriction_reason"] = obs.gate_reason
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.PARTIALLY_COMPLETED,
                    error=f"{plat_name} blocked automated access (WAF / Access Denied). {obs.gate_reason}",
                )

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
            # Transient SPA 404 / Retry recovery (e.g. Shopsy occasional "Url not found!! 404 [Retry]" on cold /search hit)
            if not raw_products and plat in ("shopsy", "flipkart"):
                r_404 = self.client.eval_js(
                    "(() => { const t = (document.body?.innerText || '').slice(0, 800); "
                    "const is404 = /url\\s+not\\s+found|something\\s+went\\s+wrong/i.test(t); "
                    "if (!is404) return ''; "
                    "const b = Array.from(document.querySelectorAll('button, div, a')).find(e => e.offsetParent && e.children.length <= 1 && /^retry$/i.test((e.innerText||'').trim())); "
                    "if (b) { b.setAttribute('data-ultron-retry', '1'); return '[data-ultron-retry=\"1\"]'; } "
                    "return 'reload'; })()",
                    session=sess,
                    cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1
                retry_act = str((r_404.data or {}).get("result") or "") if r_404.ok else ""
                if retry_act:
                    if retry_act.startswith("["):
                        self.client.click(retry_act, session=sess, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                    else:
                        self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                    time.sleep(1.8)
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
                    raw_products = _extract_js_list(self.client, _EXTRACT_PRODUCTS_JS, task=task, engine=self.engine)
                    if not raw_products and plat == "shopsy":
                        # Fallback: open Shopsy homepage to establish SPA session, then type query into search box!
                        self.client.open("https://www.shopsy.in/", session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
                        time.sleep(1.0)
                        r_sb = self.client.eval_js(
                            "(() => { const i = document.querySelector('input[placeholder*=\"Search\" i], input[type=\"text\"]'); if (i) { i.setAttribute('data-ultron-shp-q','1'); return '[data-ultron-shp-q=\"1\"]'; } return ''; })()",
                            session=sess,
                            cancel_event=self.engine._cancel_event,
                        )
                        task.cli_commands += 1
                        sb_sel = str((r_sb.data or {}).get("result") or "") if r_sb.ok else ""
                        if sb_sel:
                            self.client.click(sb_sel, session=sess, cancel_event=self.engine._cancel_event)
                            self.client.fill(sb_sel, clean_q, session=sess, cancel_event=self.engine._cancel_event)
                            self.client.press("Enter", session=sess, cancel_event=self.engine._cancel_event)
                            task.cli_commands += 3
                            time.sleep(2.2)
                            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
                            raw_products = _extract_js_list(self.client, _EXTRACT_PRODUCTS_JS, task=task, engine=self.engine)
            all_products = [p for p in raw_products if isinstance(p, dict) and p.get("title")]

            # If Flipkart/Amazon targeted tier (e.g. ₹20k–₹30k) returned fewer than req_count distinct models,
            # widen cleanly to <= budget and record an honest budget_tier_note!
            budget_tier_note = ""
            if (
                tier_min_applied is not None
                and not url
                and plat in ("flipkart", "amazon")
                and budget is not None
            ):
                distinct_in_tier = {
                    _base_product_model_key(p["title"])
                    for p in all_products
                    if isinstance(p.get("price_num"), (int, float)) and p["price_num"] <= budget and p.get("in_stock", True)
                }
                if len(distinct_in_tier) < req_count:
                    if plat == "flipkart":
                        wider_url = (
                            ECOMMERCE_PLATFORMS["flipkart"]["search"].format(q=quote_plus(clean_q))
                            + f"&p%5B%5D=facets.price_range.to%3D{int(budget)}"
                        )
                    else:
                        wider_url = (
                            ECOMMERCE_PLATFORMS["amazon"]["search"].format(q=quote_plus(clean_q))
                            + f"&rh=p_36%3A-{int(budget) * 100}"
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
            # Note: on specific named product requests with an exact target price (e.g. 'Bare Anatomy 399 rupees'),
            # allow a tiny +5% tolerance so minor ₹5-₹15 price shifts don't hide the exact item!
            filtered_products = list(all_products)
            budget_excluded = 0
            rating_excluded = 0
            oos_excluded = 0
            target_price_hint: Optional[float] = None
            if budget is not None:
                is_exact_named_price = bool(
                    prepare_checkout
                    and not parsed.get("is_generic_query")
                    and not re.search(r"\b(under|below|within|kulla|max|upto|up\s+to)\b", (user_request or query or "").lower())
                )
                if is_exact_named_price:
                    target_price_hint = budget
                    cap = budget * 1.08 + 20.0
                else:
                    cap = budget
                within = [p for p in filtered_products if isinstance(p.get("price_num"), (int, float)) and p["price_num"] <= cap]
                budget_excluded = len(filtered_products) - len(within)
                filtered_products = within
            if min_budget is not None:
                above_min = [p for p in filtered_products if isinstance(p.get("price_num"), (int, float)) and p["price_num"] >= min_budget]
                if above_min:
                    budget_excluded += len(filtered_products) - len(above_min)
                    filtered_products = above_min
            if req_rating is not None:
                high_r = [p for p in filtered_products if isinstance(p.get("rating_num"), (int, float)) and p["rating_num"] >= req_rating]
                rating_excluded = len(filtered_products) - len(high_r)
                filtered_products = high_r
            # Pre-rank search candidates by spec match so pages matching requested brand/RAM/storage/5G/AMOLED are inspected FIRST!
            if req_specs.get("has_constraints") and not prepare_checkout and filtered_products:
                filtered_products.sort(
                    key=lambda p: (
                        _evaluate_product_spec_match(p, req_specs)["score"],
                        float(p.get("rating_num") or 0.0),
                    ),
                    reverse=True,
                )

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
                # Rank organic (non-sponsored) results ahead of sponsored ads in comparison mode
                inspect_pool = sorted(inspect_pool, key=lambda x: 1 if x.get("sponsored") else 0)

                verified_distinct: list[dict[str, Any]] = []
                used_models: set[str] = set()
                opened_inspect_tab = False
                used_same_tab_click = False
                search_page_url = obs.url or target_url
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
                    card_sel = str(p_cand.get("card_selector") or "").strip()
                    if href:
                        if not href.startswith("http"):
                            href = urljoin(search_page_url, href)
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
                    elif card_sel:
                        # React-Native-Web grid cards without <a href> (e.g. Shopsy): click card visibly!
                        if used_same_tab_click:
                            # Ensure we are back on search page and re-tag card matching title/image
                            r_bk = self.client.open(search_page_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                            task.cli_commands += 1
                            if not r_bk.ok:
                                continue
                            self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
                            fresh_cards = _extract_js_list(self.client, _EXTRACT_PRODUCTS_JS, task=task, engine=self.engine)
                            want_t = str(p_cand.get("title") or "").lower()[:36]
                            matched_fc = next((fc for fc in fresh_cards if isinstance(fc, dict) and str(fc.get("title") or "").lower()[:36] == want_t and fc.get("card_selector")), None)
                            if not matched_fc:
                                continue
                            card_sel = str(matched_fc["card_selector"])
                        r_clk = self.client.click(card_sel, session=sess, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                        if not r_clk.ok:
                            continue
                        used_same_tab_click = True
                        time.sleep(1.2)
                    else:
                        continue

                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.5, cancel_event=self.engine._cancel_event)
                    # Wait briefly for Amazon/Flipkart/Shopsy product hero & buybox to finish painting on fresh tab
                    if plat == "amazon":
                        for _pw in range(6):
                            r_rdy = self.client.eval_js(
                                "Boolean(document.querySelector('#productTitle') && (document.querySelector('#corePriceDisplay_desktop_feature_div .a-price-whole, .priceToPay .a-price-whole, #availability') || document.querySelector('#landingImage')))",
                                session=sess,
                                cancel_event=self.engine._cancel_event,
                            )
                            task.cli_commands += 1
                            if r_rdy.ok and r_rdy.data.get("result") is True:
                                break
                            time.sleep(0.45)
                    self.engine.interactions.scroll_verified(direction="down", px=650, session=sess, cancel_event=self.engine._cancel_event)
                    det = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine)
                    if not det:
                        continue
                    inspected_count += 1

                    # Guard against bank-offer/cashback coupon amounts (e.g. ₹500) overwriting a verified selling price (e.g. ₹24,199)
                    card_p = p_cand.get("price_num")
                    det_p = det.get("price_num")
                    if isinstance(card_p, (int, float)) and card_p > 1000 and isinstance(det_p, (int, float)) and det_p < card_p * 0.15:
                        det["price_num"] = card_p
                        det["price_text"] = p_cand.get("price_text") or det.get("price_text")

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
                    if req_specs.get("has_constraints"):
                        for vp in verified_distinct:
                            vp["spec_match"] = _evaluate_product_spec_match(vp, req_specs)
                        verified_distinct.sort(
                            key=lambda p: (
                                1 if (p.get("spec_match") or {}).get("matched_all") else 0,
                                (p.get("spec_match") or {}).get("score", 0.0),
                                float(p.get("rating_num") or 0.0),
                            ),
                            reverse=True,
                        )
                        exact_spec_hits = [p for p in verified_distinct if (p.get("spec_match") or {}).get("matched_all")]
                        if exact_spec_hits:
                            products = exact_spec_hits[:req_count]
                        else:
                            products = verified_distinct[:req_count]
                            budget_tier_note = (
                                (budget_tier_note + " ") if budget_tier_note else ""
                            ) + "Exact match for every requested spec was not found among top results; showing closest verified matches ranked by spec fit."
                    else:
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
                r_nores = self.client.eval_js(
                    "(() => { const t = (document.body?.innerText || '').slice(0, 1200); "
                    "return { empty_msg: /oops!\\s*no\\s+results\\s+found|no\\s+results\\s+found|0\\s+results/i.test(t), "
                    "waf: /access\\s+denied|don'?t\\s+have\\s+permission|edgesuite\\.net|you\\s+have\\s+been\\s+blocked/i.test(t) }; })()",
                    session=sess,
                    cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1
                nr_info = (r_nores.data or {}).get("result") if r_nores.ok else {}
                if isinstance(nr_info, dict) and nr_info.get("waf"):
                    task.extracted_data["website_restricted"] = True
                    task.extracted_data["gate_type"] = "waf_blocked"
                    err_msg = f"{plat_name} blocked automated browser access (WAF / Access Denied). ULTRON does not bypass website security controls."
                elif isinstance(nr_info, dict) and nr_info.get("empty_msg"):
                    task.extracted_data["empty_search_results"] = True
                    if plat == "meesho":
                        task.extracted_data["website_restricted"] = True
                        err_msg = (
                            f"{plat_name} returned 'Oops! No results found' for '{clean_q}' "
                            "(Meesho restricts automated browser search traffic via Akamai EdgeSuite WAF). "
                            "ULTRON does not bypass website security controls — please browse Meesho directly in Chrome or try Flipkart/Amazon/Shopsy."
                        )
                    else:
                        err_msg = f"{plat_name} returned 'No results found' for '{clean_q}'. Try broader search keywords or another store."
                else:
                    err_msg = f"{plat_name} loaded, but no structured product cards matched (the site may require login/pincode or use a dynamic layout). Say 'continue' after updating the page or try another store."
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.PARTIALLY_COMPLETED,
                    error=err_msg,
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
            chosen, ambiguous_candidates = _match_product_candidate(
                select_product, products, target_price=target_price_hint or budget
            )

            if chosen is None:
                # Honest distinction between "exact model not found on store" vs "multiple variants matched"
                not_found_exact = bool(select_product and not ambiguous_candidates)
                display_cands = ambiguous_candidates if ambiguous_candidates else products[:6]
                # Cache shown options so Boss can say "first one" / "2" immediately in the next turn!
                self._recent_comparisons[plat] = (time.monotonic(), [dict(p) for p in display_cands])
                opts = [
                    f"{i+1}. {p['title']} — {p.get('price_text') or p.get('price_num')} "
                    f"(★ {p.get('rating') or 'N/A'}, {p.get('availability') or 'In Stock'})"
                    for i, p in enumerate(display_cands)
                ]
                if not_found_exact:
                    reason_prefix = (
                        f"Exact product '{clean_select or select_product}' was NOT found on {plat_name}. "
                        f"Closest available products on {plat_name} are:"
                    )
                    task.extracted_data["exact_product_not_found"] = True
                elif select_product:
                    reason_prefix = f"'{clean_select or select_product}' matched {len(display_cands)} variants on {plat_name}:"
                else:
                    reason_prefix = f"I found {len(products)} matching options on {plat_name}:"
                task.extracted_data["ambiguous_options"] = [p["title"] for p in display_cands]
                task.remaining_steps = ["User selects exact product", "Inspect product page & authorize Add to Cart"]
                return self.engine.request_user_input(
                    task,
                    "product_selection",
                    f"{reason_prefix}\n" + "\n".join(opts) + "\nWhich exact number or product should I open and prepare for your cart?",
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
        prod_card_sel = str(chosen.get("card_selector") or "")
        if prod_url:
            if not prod_url.startswith("http"):
                prod_url = urljoin(obs.url, prod_url)
            r_p = self.client.open(prod_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_p.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Failed to open product page: {r_p.error}")
            obs = self.engine.observe_page(task)
        elif prod_card_sel:
            r_pc = self.client.click(prod_card_sel, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_pc.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Failed to open product card: {r_pc.error}")
            time.sleep(1.2)
            obs = self.engine.observe_page(task)
            prod_url = obs.url or ""
            if prod_url:
                chosen["href"] = prod_url
        if prod_url or prod_card_sel:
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
        est_total = (
            f"₹{int(chosen['price_num'] * req_qty):,}"
            if isinstance(chosen.get("price_num"), (int, float))
            else (chosen.get("price_text") or "See cart")
        )
        want_payment_handoff = (
            bool(proceed_to_payment)
            if proceed_to_payment is not None
            else (
                plat in ("flipkart", "amazon", "shopsy", "meesho")
                and not self._is_local_mock(url or obs.url)
                and not self._user_forbade_checkout(user_request or query)
            )
        )
        need_pre_atc_login = (
            bool(require_login_before_atc)
            if require_login_before_atc is not None
            else (
                plat in ("flipkart", "amazon", "shopsy", "meesho")
                and not self._is_local_mock(url or prod_url or obs.url)
            )
        )
        ok_idem, idem_reason = self.engine.check_consequential_idempotency(idem_key)
        if not ok_idem:
            task.extracted_data["duplicate_blocked"] = True
            task.note_step(f"Duplicate prevented ({idem_reason})")
            if want_payment_handoff and not self._is_local_mock(url or prod_url or obs.url):
                return self.open_payment_window_from_cart(
                    site=plat,
                    headed=headed,
                    user_request=user_request,
                    interactive_summary=(plat == "flipkart"),
                )
            task.remaining_steps = ["Review cart & complete checkout/payment directly in Chrome"]
            out_dup = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_dup["duplicate_blocked"] = True
            out_dup["message"] = f"Duplicate Add-to-Cart prevented: '{chosen['title']}' (qty {req_qty}) was already added and verified in your cart."
            return out_dup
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
            "Safety Boundary": (
                "ULTRON will add to cart, verify cart, click Place Order to open the Payment Options window, and STOP strictly before payment — NEVER paying or finalizing an order."
                if want_payment_handoff
                else "ULTRON will ONLY add to cart & verify cart contents (leaving cart open) — NEVER checkout, place order, or pay."
            ),
        }

        def _check_store_logged_out() -> bool:
            """Universally detect guest / logged-out state on Flipkart, Amazon, Shopsy, and Meesho."""
            if not need_pre_atc_login:
                return False
            r_lg_chk = self.client.eval_js(
                r"""(() => {
                  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
                  const isVis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const st = getComputedStyle(e); return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden'; };
                  const urlLow = (location.href || '').toLowerCase();
                  const hostLow = (location.hostname || '').toLowerCase();
                  if (/\/(?:account\/)?login\b|\/ap\/signin|\/gp\/sign-in|\/auth(?:\?|$)/i.test(urlLow)) return true;
                  if (/(?:^|\.)flipkart\.com$/.test(hostLow) || /(?:^|\.)shopsy\.in$/.test(hostLow)) {
                    const aLogin = Array.from(document.querySelectorAll('a[href*="/account/login"], a[href*="/login"]')).find(a => isVis(a) && a.getBoundingClientRect().top < 110 && /^login$/i.test(clean(a.innerText || '')));
                    if (aLogin) return true;
                    const leafLogin = Array.from(document.querySelectorAll('a, span, div, button')).find(e => {
                      if (!isVis(e) || e.children.length > 0) return false;
                      const r = e.getBoundingClientRect();
                      return r.top >= 0 && r.top < 95 && r.left > 450 && /^login$/i.test(clean(e.innerText || ''));
                    });
                    return Boolean(leafLogin);
                  }
                  if (/(?:^|\.)amazon\./.test(hostLow)) {
                    const acctEl = document.querySelector('#nav-link-accountList-nav-line-1, #nav-link-accountList');
                    const txt = clean(acctEl ? acctEl.innerText : '').toLowerCase();
                    return Boolean(txt && /\bsign\s*in\b/.test(txt));
                  }
                  if (/(?:^|\.)meesho\.com$/.test(hostLow)) {
                    const b = (document.body?.innerText || '').slice(0, 2500);
                    return /sign\s+up\s+to\s+view\s+your\s+profile|enter\s+phone\s+number/i.test(b);
                  }
                  return false;
                })()""",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            return bool(r_lg_chk.ok and (r_lg_chk.data or {}).get("result") is True)

        def _open_store_login_and_pause(stage_name: str, resume_target_url: str, resume_fn) -> dict[str, Any]:
            """Open the store's actual Login window visibly in Chrome (Flipkart, Amazon, Shopsy, Meesho),
            tell Boss clearly BEFORE adding to cart, save a LoginCheckpoint, and auto-continue after login!"""
            login_url = ECOMMERCE_PLATFORMS.get(plat, {}).get("login", "")
            opened_via_click = False
            if plat == "amazon":
                r_clk_amz = self.client.click("#nav-link-accountList", session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_clk_amz.ok:
                    opened_via_click = True
                    time.sleep(1.0)
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
            elif plat == "shopsy":
                r_tag_sl = self.client.eval_js(
                    r"""(() => {
                      const clean = s => (s || '').replace(/\s+/g, ' ').trim();
                      const el = Array.from(document.querySelectorAll('a, div, span, button')).find(e => {
                        if (!e.offsetParent || e.children.length > 1) return false;
                        const r = e.getBoundingClientRect();
                        return r.top < 95 && r.left > 450 && /^login$/i.test(clean(e.innerText || ''));
                      });
                      if (!el) return '';
                      let cur = el, best = el;
                      for (let i = 0; i < 6 && cur; i++) {
                        const pk = Object.keys(cur).find(k => k.startsWith('__reactProps'));
                        if (pk && cur[pk] && typeof cur[pk].onClick === 'function') { best = cur; break; }
                        cur = cur.parentElement;
                      }
                      best.setAttribute('data-ultron-shp-login', '1');
                      return '[data-ultron-shp-login="1"]';
                    })()""",
                    session=sess,
                    cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1
                sl_sel = str((r_tag_sl.data or {}).get("result") or "") if r_tag_sl.ok else ""
                if sl_sel:
                    r_csl = self.client.click(sl_sel, session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    if r_csl.ok:
                        opened_via_click = True
                        time.sleep(1.0)
                        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)

            if not opened_via_click and login_url:
                r_lg = self.client.open(login_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_lg.ok:
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)

            obs_lg = self.engine.observe_page(task, wait_for_hydration=False)
            if obs_lg.gate_type == "waf_blocked":
                task.extracted_data["website_restricted"] = True
                task.extracted_data["gate_type"] = "waf_blocked"
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.PARTIALLY_COMPLETED,
                    error=f"{plat_name} login page blocked by WAF / Access Denied. {obs_lg.gate_reason}",
                )
            if not obs_lg.gate_type:
                obs_lg = PageObservation(
                    ok=True,
                    url=obs_lg.url or login_url,
                    title=obs_lg.title or f"{plat_name} Login",
                    gate_type="login",
                    gate_reason=f"Before adding '{chosen['title']}' to your {plat_name} cart, please log in first.",
                )
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage=stage_name,
                target_url=resume_target_url or prod_url or obs.url,
                obs=obs_lg,
                state_payload={"site": plat, "item": chosen["title"], "variant": req_variant, "quantity": req_qty},
                custom_reason=(
                    f"Before adding '{chosen['title']}' to your {plat_name} cart, please log in to {plat_name} first. "
                    f"I have opened the {plat_name} login window in Chrome — finish logging in with your phone/OTP or password, "
                    f"then tell me 'login done' and I will automatically add '{chosen['title']}' to your cart and proceed to checkout."
                ),
                resume_cb=resume_fn,
            )

        def _do_add_to_cart_verified(refresh_det: bool = False) -> dict[str, Any]:
            nonlocal det
            # Phase 2 idempotency re-check right before consequential execution
            ok_i, why_i = self.engine.check_consequential_idempotency(idem_key)
            if not ok_i:
                task.extracted_data["duplicate_blocked"] = True
                out_d = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                out_d["duplicate_blocked"] = True
                out_d["message"] = why_i
                return out_d

            # Universal Pre-Cart Login Check across Flipkart, Amazon, Shopsy & Meesho!
            if _check_store_logged_out():
                return _open_store_login_and_pause(
                    f"{plat}_pre_atc_login",
                    prod_url or obs.url,
                    lambda _cp, _u: _do_add_to_cart_verified(refresh_det=True),
                )

            # After login return (or SPA hydration), wait up to 3.5s for Add-to-Cart OR Go-to-Cart to paint
            if refresh_det or not (det.get("atc_detected") or det.get("already_in_cart")):
                for _w in range(7):
                    fresh_post = _eval_js_dict(self.client, _EXTRACT_PRODUCT_DETAIL_JS, task=task, engine=self.engine)
                    if fresh_post:
                        det = fresh_post
                        if det.get("atc_detected") or det.get("already_in_cart"):
                            break
                    time.sleep(0.5)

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

            # Give real e-commerce SPA XHR (e.g. Flipkart async Add-to-Cart) time to settle before checking cart
            time.sleep(0.25 if self._is_local_mock(prod_url or obs.url) else 1.0)
            obs_after = self.engine.observe_page(task, wait_for_hydration=False)
            if obs_after.gate_type in ("login", "captcha"):
                return self.engine.login_checkpoints.save_and_pause(
                    task,
                    stage="post_atc_login",
                    target_url=prod_url or obs.url,
                    obs=obs_after,
                    state_payload={"item": chosen["title"], "variant": req_variant, "quantity": req_qty},
                    resume_cb=lambda _cp, _u: _do_add_to_cart_verified(refresh_det=True),
                )
            if obs_after.gate_type == "payment":
                return self.engine.request_user_input(
                    task,
                    "payment",
                    "Reached a payment/checkout screen — ULTRON stopped immediately. Please complete payment directly in Chrome.",
                )

            # Detect Flipkart/Shopsy guest NativeBridge/login toast before cart check
            r_nb = self.client.eval_js(
                "(() => { const t = (document.body?.innerText || '').slice(0, 4000); "
                "return /add\\s+to\\s+cart\\s+failed|nativebridge\\s+error|missing\\s+cart\\s+items|login\\s+to\\s+see\\s+the\\s+items/i.test(t); })()",
                session=sess,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            if r_nb.ok and r_nb.data.get("result") is True:
                return _open_store_login_and_pause(
                    "post_atc_login",
                    prod_url or obs.url,
                    lambda _cp, _u: _do_add_to_cart_verified(refresh_det=True),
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

            # If cart page itself asks the user to sign in (e.g. Flipkart 'Missing Cart items? Login'), open Login & pause!
            if not match["verified"]:
                r_clg = self.client.eval_js(
                    "(() => { const t = (document.body?.innerText || '').slice(0, 3500); "
                    "return /missing\\s+cart\\s+items|login\\s+to\\s+see\\s+the\\s+items|sign\\s+in\\s+to\\s+view\\s+your\\s+cart/i.test(t); })()",
                    session=sess,
                    cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1
                if r_clg.ok and r_clg.data.get("result") is True:
                    return _open_store_login_and_pause(
                        "cart_login_required",
                        prod_url or obs.url,
                        lambda _cp, _u: _do_add_to_cart_verified(refresh_det=True),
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
            self._last_added_item[plat] = chosen["title"]
            task.extracted_data["cart_action_verified"] = True
            matched_item = match.get("matched_item") or {}
            verified_total = cart_info.get("grand_total") or cart_info.get("subtotal") or matched_item.get("price_text") or est_total
            task.note_step(
                f"Verified cart: '{chosen['title'][:50]}' qty={match.get('actual_qty')} (total={verified_total})."
            )

            # On real multi-step checkout stores (Flipkart /viewcart -> Place Order -> Order Summary),
            # keep cart open, click Place Order, pause cleanly on Order Summary to confirm delivery address
            # & SuperCoins (when interactive), then click Continue and STOP strictly at Payment Options!
            payment_handoff: Optional[dict[str, Any]] = None
            if want_payment_handoff:
                interactive_summary = (
                    plat == "flipkart"
                    and not self._is_local_mock(str(cart_info.get("url") or prod_url or obs.url))
                )
                payment_handoff = self._proceed_to_payment_window(
                    task=task,
                    sess=sess,
                    plat=plat,
                    plat_name=plat_name,
                    stop_at_order_summary=interactive_summary,
                )
                task.extracted_data["payment_handoff"] = payment_handoff
                task.extracted_data["cart_verification"]["payment_handoff"] = payment_handoff
                if interactive_summary and payment_handoff.get("stage") == "order_summary_open":
                    return self._run_interactive_checkout_summary(
                        task=task,
                        sess=sess,
                        plat=plat,
                        plat_name=plat_name,
                        chosen_title=chosen["title"],
                        verified_qty=int(match.get("actual_qty") or req_qty),
                        verified_total=str(verified_total),
                    )
                if payment_handoff.get("stage") == "checkout_login_required":
                    obs_co_lg = PageObservation(
                        ok=True,
                        url=str(payment_handoff.get("url") or task.current_url or ""),
                        title=f"{plat_name} Checkout Login",
                        gate_type="login",
                        gate_reason=f"{plat_name} requires you to log in before continuing to checkout and payment.",
                    )
                    cart_u = self._resolve_cart_url(plat, str(cart_info.get("url") or prod_url or obs.url))
                    return self.engine.login_checkpoints.save_and_pause(
                        task,
                        stage="checkout_login_required",
                        target_url=cart_u or prod_url or obs.url,
                        obs=obs_co_lg,
                        state_payload={"site": plat, "item": chosen["title"], "quantity": int(match.get("actual_qty") or req_qty)},
                        custom_reason=(
                            f"'{chosen['title']}' is in your {plat_name} cart, and {plat_name} requires login to proceed to checkout. "
                            "Please complete login/OTP in the open Chrome window and tell me 'login done' so I can continue to checkout and payment."
                        ),
                        resume_cb=lambda _cp, _u: self.open_payment_window_from_cart(
                            site=plat, headed=headed, user_request=user_request, interactive_summary=interactive_summary
                        ),
                    )

            task.remaining_steps = ["User chooses preferred payment method and completes payment directly in Chrome"]
            out_ok = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            if payment_handoff and payment_handoff.get("stage") == "payment_window_open":
                out_ok["message"] = (
                    f"Added and verified in {plat_name} cart: {chosen['title']} "
                    f"(qty: {match.get('actual_qty')}, total: {verified_total}), clicked Place Order, "
                    "and opened the Payment Options window in Chrome — please choose your preferred payment method and pay directly."
                )
            elif payment_handoff and payment_handoff.get("stage") == "checkout_opened":
                out_ok["message"] = (
                    f"Added and verified in {plat_name} cart: {chosen['title']} "
                    f"(qty: {match.get('actual_qty')}, total: {verified_total}) and clicked Place Order — "
                    "checkout is now open in Chrome for you to confirm delivery and complete payment."
                )
            elif payment_handoff and payment_handoff.get("stage") == "checkout_login_required":
                out_ok["message"] = (
                    f"Added and verified in {plat_name} cart: {chosen['title']} "
                    f"(qty: {match.get('actual_qty')}, total: {verified_total}). "
                    f"Clicked Place Order — please complete {plat_name} login/OTP in Chrome to open Payment Options."
                )
            else:
                out_ok["message"] = (
                    f"Verified in {plat_name} cart: {chosen['title']} "
                    f"(variant: {req_variant or 'Default'}, qty: {match.get('actual_qty')}, "
                    f"total: {verified_total}). "
                    "Cart is kept open in Chrome and stopped safely before checkout/payment — please complete checkout directly in Chrome."
                )
            return out_ok

        # On live shopping sites (NOT local mock fixtures), Boss explicitly asked to skip the extra
        # Add-to-Cart confirmation popup and go straight into Cart -> Place Order -> Address Prompt ->
        # SuperCoins Prompt -> Continue -> Payment Window (where payment remains 100% user-controlled!).
        need_atc_confirm = (
            bool(require_atc_confirmation)
            if require_atc_confirmation is not None
            else self._is_local_mock(url or prod_url or obs.url)
        )
        if not need_atc_confirm:
            return _do_add_to_cart_verified()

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
        # Remember recent live search results & URLs so follow-up "okay order X" skips redundant reloads/searches!
        self._last_search_cache: dict[str, Any] = {}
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
        # Remember recent live search results & URLs so follow-up "okay order X" skips redundant reloads/searches!
        self._last_search_cache: dict[str, Any] = {}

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
        # On a Zomato restaurant /order menu page, if `item` is the restaurant's own name (e.g. 'SS Hyderabad Biryani'),
        # match the requested dish (`clean_q`, e.g. 'chicken biryani') from that restaurant's menu!
        if plat == "zomato" and "/order" in (obs.url or "").lower() and item and clean_q:
            it_chk = _norm_food_str(item)
            rest_names = {_norm_food_str(o.get("restaurant", "")) for o in filtered if o.get("restaurant")}
            if any(rn and (it_chk in rn or rn in it_chk or _token_overlap_score(it_chk, rn) >= 0.7) for rn in rest_names):
                item = clean_q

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
    '[data-filter], [data-testid*="facet" i], .filter-chip, .filter-btn, [role="checkbox"], [role="switch"], input[type="checkbox"], .filters button, [class*="filter" i] button, [class*="Filter" i] button'
  )).filter(el => isVis(el) && !el.closest('#cart, #cart-drawer, .cart-drawer, [role="dialog"]'));

  // Also include Zomato-style compact <div> filter chips (e.g. 'Pure Veg', 'Rating: 4.5+', 'Offers')
  const seenEl = new Set(filterEls);
  for (const el of document.querySelectorAll('div, span')) {{
    if (seenEl.has(el) || !isVis(el) || el.children.length > 3) continue;
    if (el.closest('#cart, #cart-drawer, .cart-drawer, [role="dialog"], header, nav, footer')) continue;
    const r = el.getBoundingClientRect();
    if (r.top < 120 || r.top > 420 || r.height < 24 || r.height > 54 || r.width < 45 || r.width > 230) continue;
    const t = clean(el.innerText || '');
    if (/^(?:pure\\s+veg|veg\\s+only|non[-\\s]?veg|rat(?:ing|ed)\\s*:?\\s*[1-5](?:\\.\\d)?\\+?|free\\s+delivery|fast\\s+delivery|\\d+\\s*mins?|less\\s+than\\s+(?:₹|rs\\.?)\\s*\\d+|offers)$/i.test(t)) {{
      seenEl.add(el);
      filterEls.push(el);
    }}
  }}

  const available = [];
  const applied = [];
  const seenLbl = new Set();
  const appliedKinds = new Set();

  const tryToggle = (el, lbl, kind) => {{
    if (appliedKinds.has(kind)) return;
    appliedKinds.add(kind);
    const bgBefore = getComputedStyle(el).backgroundColor;
    const clsBefore = String(el.className || '');
    if (!isActive(el)) {{
      el.scrollIntoView({{ block: 'center', behavior: 'instant' }});
      el.click();
    }}
    const nowActive = isActive(el) || getComputedStyle(el).backgroundColor !== bgBefore || String(el.className || '') !== clsBefore;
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
    }} else if (prefs.min_rating && /rat(?:ing|ed)/i.test(low)) {{
      const rm = low.match(/([1-5](?:\\.\\d)?)/);
      if (rm && parseFloat(rm[1]) <= prefs.min_rating + 0.05) tryToggle(el, lbl, 'min_rating');
    }} else if (prefs.free_delivery && /free\\s+delivery/i.test(low)) {{
      tryToggle(el, lbl, 'free_delivery');
    }} else if (prefs.fast_delivery && /fast\\s+delivery|under\\s+\\d+\\s*mins?|^\\d{1,2}\\s*mins?$/i.test(low)) {{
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

  const findAdd = () => {{
    const cands = Array.from(card.querySelectorAll('button, [role="button"], div')).filter(b => {{
      if (!isVis(b) || b.disabled) return false;
      if (getComputedStyle(b).pointerEvents === 'none') return false;
      if (b.tagName === 'DIV' && b.children.length > 1) return false;
      const r = b.getBoundingClientRect();
      if (r.width < 18 || r.height < 16 || r.width > 180 || r.height > 64) return false;
      const t = clean(b.innerText || '');
      const m = clean((b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '') + ' ' + (b.getAttribute('data-action') || '')).toLowerCase();
      if (/\\b(checkout|pay|place\\s+order|remove|minus)\\b/i.test(t + ' ' + m)) return false;
      return /^\\s*(?:add|add\\s+to\\s+(?:cart|bag))\\s*$/i.test(t) ||
             /add[-_\\s]*to[-_\\s]*(?:cart|bag)|add[-_\\s]*item/i.test(m) ||
             (b.querySelector('svg, i') && /add|cart|bag|plus/i.test(m));
    }});
    if (!cands.length) return null;
    // On Swiggy, prefer the real clickable add-button-center container with pointerEvents !== 'none'
    return cands.find(b => /add[-_]?button[-_]?cente|add[-_]?button/i.test((b.getAttribute('data-testid') || '') + ' ' + (b.className || ''))) || cands[cands.length - 1];
  }};
  const findInc = () => {{
    const direct = Array.from(card.querySelectorAll('button, [role="button"], div, span')).find(b => {{
      if (!isVis(b) || b.disabled) return false;
      if ((b.tagName === 'DIV' || b.tagName === 'SPAN') && b.children.length > 1) return false;
      const t = clean(b.innerText || '');
      const m = clean((b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('data-action') || '') + ' ' + (b.getAttribute('data-testid') || '')).toLowerCase();
      return /^\\+$/.test(t) || /increase|increment|plus|qty-inc/i.test(m) || /^add$/i.test(m);
    }});
    if (direct) return direct;
    // SVG / div icon stepper fallback (Zepto [- 1 +] 13x13 SVG buttons AND Blinkit green [- 1 +] pill)
    const btns = Array.from(card.querySelectorAll('button, [role="button"], span[class*="icon" i], div[class*="AddToCart" i] > div')).filter(b => {{
      if (!isVis(b) || b.disabled) return false;
      const r = b.getBoundingClientRect();
      return r.width >= 8 && r.width <= 56 && r.height >= 8 && r.height <= 48;
    }});
    if (btns.length >= 2) return btns[btns.length - 1];
    // Blinkit green stepper pill: find standalone digit element inside card and return its next sibling
    const qtyNode = Array.from(card.querySelectorAll('div, span')).find(e => isVis(e) && e.children.length === 0 && /^\\d{{1,2}}$/.test(clean(e.innerText || '')) && e.nextElementSibling);
    if (qtyNode && qtyNode.nextElementSibling && isVis(qtyNode.nextElementSibling)) return qtyNode.nextElementSibling;
    return null;
  }};
  const readCardQty = () => {{
    // Check explicit visible quantity badges first (handles cards that keep ADD alongside a live qty badge)
    const qEl = card.querySelector('[data-qty-value], .qty-value, .item-qty, [data-testid*="qty" i]');
    if (qEl && isVis(qEl) && getComputedStyle(qEl).pointerEvents !== 'none') {{
      const m = clean(qEl.innerText || qEl.value || '').match(/\\b(\\d{{1,2}})\\b/);
      if (m) return parseInt(m[1], 10);
    }}
    // If a visible clickable ADD button is still shown (e.g. Swiggy pre-renders a hidden '− 1 +' stepper under ADD), qty is 0!
    if (findAdd()) return 0;
    // Live Zepto/Blinkit/Zomato stepper fallback: standalone digit next to visible '-'/ '+' OR 2 stepper icons (Zomato <i>)
    const hasStepper = Boolean(
      Array.from(card.querySelectorAll('button, div, span')).find(b => isVis(b) && /^[-−+]$/.test(clean(b.innerText || ''))) ||
      card.querySelectorAll('i, svg').length >= 2
    );
    if (hasStepper) {{
      const lines = (card.innerText || '').split('\\n').map(clean).filter(Boolean);
      const qLine = lines.find(l => /^\\d{{1,2}}$/.test(l) && parseInt(l, 10) >= 1 && parseInt(l, 10) <= 20);
      if (qLine) return parseInt(qLine, 10);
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
    const inc = findInc();
    if (!inc) break;
    const prev = curQty;
    inc.click();
    curQty = readCardQty();
    if (!curQty || curQty === prev) break;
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
        r_name = (o.get("restaurant") or "").strip()
        rest = f" @ {r_name}" if (r_name and r_name.lower() != (o.get("name") or "").strip().lower()) else ""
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
    """Unified Food & Grocery Workflow supporting Swiggy, Zomato, Blinkit, and Zepto
    with universal 4-app login handoff, cart quantity/removal controls, delivery address recheck,
    and safe payment-window handoff (NEVER clicks Pay/Place Order automatically)."""

    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine = engine or get_autonomous_browser_engine()
        self.client = self.engine.client
        # Remember recent live search results & URLs so follow-up "okay order X" skips redundant reloads/searches!
        self._last_search_cache: dict[str, Any] = {}

    @staticmethod
    def _is_local_fixture_url(url: str) -> bool:
        u = (url or "").lower()
        return ("127.0.0.1" in u) or ("localhost" in u) or u.startswith("file://")

    def _check_food_logged_out(self, task: BrowserTaskState, plat: str) -> dict[str, Any]:
        """Check live DOM for guest/logged-out state on Swiggy, Zomato, Blinkit, or Zepto (0 LLM tokens)."""
        if self._is_local_fixture_url(task.current_url or task.website or ""):
            return {"logged_out": False, "local_fixture": True}
        res = _eval_js_dict(
            self.client,
            """(() => {
              const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
              const isVis = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const st = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
              };
              const host = (location.hostname || '').toLowerCase();
              const body = clean(document.body ? document.body.innerText : '').slice(0, 4500);
              if (host.includes('swiggy.')) {
                const signIn = Array.from(document.querySelectorAll('header span, header a, header button, header div')).find(e => isVis(e) && e.children.length <= 1 && /^sign\\s*in$/i.test(clean(e.innerText || '')));
                const modal = Boolean(document.querySelector('input[name="mobile"], input#mobile') && isVis(document.querySelector('input[name="mobile"], input#mobile')));
                const chkGate = /to\\s+place\\s+your\\s+order\\s+now,\\s*log\\s+in|have\\s+an\\s+account\\?\\s*log\\s+in/i.test(body);
                return { logged_out: Boolean(signIn || modal || chkGate), trigger: signIn ? 'Sign In' : (modal ? 'modal' : (chkGate ? 'checkout_login' : '')) };
              }
              if (host.includes('zomato.')) {
                const logIn = Array.from(document.querySelectorAll('a, button, span')).find(e => isVis(e) && e.getBoundingClientRect().top < 120 && /^log\\s*in$/i.test(clean(e.innerText || '')));
                const modal = /send\\s+one\\s+time\\s+password|enter\\s+mobile\\s+number\\s+to\\s+continue/i.test(body);
                return { logged_out: Boolean(logIn || modal), trigger: logIn ? 'Log in' : (modal ? 'modal' : '') };
              }
              if (host.includes('zepto')) {
                const logIn = document.querySelector('button[aria-label="login" i]') || Array.from(document.querySelectorAll('button, a')).find(e => isVis(e) && e.getBoundingClientRect().top < 120 && /^login$/i.test(clean(e.innerText || '')));
                const modal = Boolean(document.querySelector('[role="dialog"] input[placeholder*="phone" i], [role="dialog"] input[type="tel"]'));
                const cartGate = /\\blogin\\s+to\\s+proceed\\b/i.test(body);
                return { logged_out: Boolean((logIn && isVis(logIn)) || modal || cartGate), trigger: (logIn && isVis(logIn)) ? 'Login' : (modal ? 'modal' : (cartGate ? 'Login to Proceed' : '')) };
              }
              if (host.includes('blinkit.')) {
                const logIn = Array.from(document.querySelectorAll('div, button, a')).find(e => isVis(e) && e.children.length <= 1 && e.getBoundingClientRect().top < 120 && /^login$/i.test(clean(e.innerText || '')));
                const modal = /log\\s+in\\s+or\\s+sign\\s+up|enter\\s+mobile\\s+number/i.test(body);
                const cartGate = /\\blogin\\s+to\\s+proceed\\b/i.test(body);
                return { logged_out: Boolean(logIn || modal || cartGate), trigger: logIn ? 'Login' : (modal ? 'modal' : (cartGate ? 'Login to Proceed' : '')) };
              }
              return { logged_out: false };
            })()""",
            task=task,
            engine=self.engine,
        )
        return res if isinstance(res, dict) else {"logged_out": False}

    def _open_food_login_and_pause(
        self,
        *,
        task: BrowserTaskState,
        plat: str,
        plat_name: str,
        target_url: str,
        stage: str,
        state_payload: dict[str, Any],
        resume_cb: Any,
    ) -> dict[str, Any]:
        """Click the real visible Login / Sign In button on Swiggy, Zomato, Blinkit, or Zepto,
        foreground Chrome, and pause cleanly with a voice prompt + LoginCheckpoint (NEVER captures OTP/passwords)."""
        sess = task.session_name or AgentBrowserClient.SESSION_INTERACTIVE
        r_click = _eval_js_dict(
            self.client,
            """(() => {
              const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
              const isVis = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const st = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
              };
              const host = (location.hostname || '').toLowerCase();
              let el = null;
              if (host.includes('swiggy.')) {
                el = Array.from(document.querySelectorAll('header span, header a, header button, header div')).find(e => isVis(e) && e.children.length <= 1 && /^sign\\s*in$/i.test(clean(e.innerText || ''))) ||
                     Array.from(document.querySelectorAll('div, button')).find(e => isVis(e) && /^log\\s*in$/i.test(clean(e.innerText || '')));
              } else if (host.includes('zomato.')) {
                el = Array.from(document.querySelectorAll('a, button, span')).find(e => isVis(e) && e.getBoundingClientRect().top < 120 && /^log\\s*in$/i.test(clean(e.innerText || '')));
              } else if (host.includes('zepto')) {
                el = document.querySelector('button[aria-label="login" i]') ||
                     Array.from(document.querySelectorAll('button, a')).find(e => isVis(e) && /^(?:login|login\\s+to\\s+proceed)$/i.test(clean(e.innerText || '')));
              } else if (host.includes('blinkit.')) {
                el = Array.from(document.querySelectorAll('div, button, a')).find(e => isVis(e) && e.children.length <= 1 && /^(?:login|login\\s+to\\s+proceed)$/i.test(clean(e.innerText || '')));
              }
              if (el) { el.click(); return { opened: true, label: clean(el.innerText || el.getAttribute('aria-label') || 'Login') }; }
              return { opened: false };
            })()""",
            task=task,
            engine=self.engine,
        )
        time.sleep(1.3)
        try:
            self.client.bring_window_to_front(session=sess)
        except Exception:
            pass
        obs_lg = self.engine.observe_page(task, wait_for_hydration=False)
        obs_lg.gate_type = "login"
        obs_lg.gate_reason = (
            f"Please log in to {plat_name} first. I have opened the {plat_name} login window for you in Chrome — "
            f"enter your phone number and OTP directly in Chrome (never share OTPs here), then say 'login done' or 'continue' "
            f"and I will automatically add your item to cart, check your delivery address, and open the payment screen."
        )
        task.extracted_data["login_window_opened"] = bool(r_click.get("opened"))
        task.extracted_data["login_trigger_label"] = r_click.get("label", "")
        return self.engine.login_checkpoints.save_and_pause(
            task,
            stage=stage,
            target_url=target_url,
            obs=obs_lg,
            state_payload=state_payload,
            resume_cb=resume_cb,
        )

    def _open_zomato_restaurant_and_extract_menu(
        self,
        *,
        task: BrowserTaskState,
        sess: str,
        rest_url: str,
        dish_query: str,
        headed: bool = True,
    ) -> tuple[list[dict[str, Any]], PageObservation]:
        """Open a Zomato restaurant's /order menu page (skipping reload if already open!) and extract dish cards."""
        r_cur = self.client.get_url(session=sess, cancel_event=self.engine._cancel_event)
        cur_u = str((r_cur.data or {}).get("url") or "") if r_cur.ok else ""
        if not (cur_u and cur_u.split("?")[0].rstrip("/") == rest_url.split("?")[0].rstrip("/")):
            r_open = self.client.open(rest_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not r_open.ok:
                return [], self.engine.observe_page(task, wait_for_hydration=False)
            time.sleep(1.8)
        obs_menu = self.engine.observe_page(task, wait_for_hydration=False)
        dishes = _extract_js_list(
            self.client,
            r"""(() => {
              window.__ultronFgSeq = window.__ultronFgSeq || 1;
              const clean = s => (s || '').replace(/\s+/g, ' ').trim();
              const isVis = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const st = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden' && st.pointerEvents !== 'none';
              };
              const parsePrice = s => {
                const m = (s || '').match(/(?:₹|Rs\.?)\s*([\d,]+(?:\.\d{1,2})?)/i);
                return m ? parseFloat(m[1].replace(/,/g, '')) : null;
              };
              const restTitle = clean((document.querySelector('h1') || {}).innerText || '').slice(0, 80);
              const out = [];
              const seen = new Set();
              for (const h of document.querySelectorAll('h4')) {
                if (!isVis(h) || h.closest('header, nav, footer, [role="dialog"]')) continue;
                const nm = clean(h.innerText || '');
                if (!nm || nm.length < 3 || nm.length > 90) continue;
                let box = h.parentElement;
                let foundBox = null;
                for (let d = 0; d < 6 && box; d++) {
                  const bt = clean(box.innerText || '');
                  const r = box.getBoundingClientRect();
                  if (bt.length >= nm.length + 3 && bt.length <= 550 && r.height >= 45 && r.height <= 260 && /₹\s*\d/.test(bt)) {
                    const addEl = Array.from(box.querySelectorAll('button, [role="button"], div, span, i')).find(b => {
                      if (!isVis(b) || (b.tagName === 'DIV' && b.children.length > 1)) return false;
                      const t = clean(b.innerText || '');
                      return /^\s*add\s*$/i.test(t) || /^[-−+]$/.test(t) || (/^\d{1,2}$/.test(t) && box.querySelectorAll('i, svg').length >= 2);
                    });
                    if (addEl) { foundBox = box; break; }
                  }
                  box = box.parentElement;
                }
                if (!foundBox) continue;
                const bt = clean(foundBox.innerText || '');
                const pm = bt.match(/₹\s*[\d,]+(?:\.\d{1,2})?/);
                const key = nm.toLowerCase();
                if (seen.has(key)) continue;
                seen.add(key);
                const fgid = foundBox.getAttribute('data-ultron-fg-id') || ('u_fg_' + (window.__ultronFgSeq++));
                foundBox.setAttribute('data-ultron-fg-id', fgid);
                out.push({
                  name: nm,
                  restaurant: restTitle,
                  price: pm ? pm[0] : '',
                  price_num: pm ? parsePrice(pm[0]) : null,
                  unit_size: '',
                  rating: '',
                  rating_num: null,
                  delivery_time: '',
                  delivery_mins: null,
                  delivery_charge: '',
                  delivery_charge_num: null,
                  offer: '',
                  veg_status: /\bnon[-\s]?veg|chicken|mutton|fish|egg|prawn\b/i.test(nm) ? 'non-veg' : 'unknown',
                  in_stock: !/out\s+of\s+stock|unavailable/i.test(bt),
                  has_add_button: true,
                  url: location.href,
                  card_selector: `[data-ultron-fg-id="${fgid}"]`,
                  snippet: bt.slice(0, 180),
                });
                if (out.length >= 40) break;
              }
              return out;
            })()""",
            task=task,
            engine=self.engine,
        )
        return [d for d in dishes if isinstance(d, dict) and d.get("name")], obs_menu

    def _ensure_food_cart_open(self, *, task: BrowserTaskState, sess: str, plat: str) -> dict[str, Any]:
        """Ensure the food/grocery cart drawer or checkout page is visibly open and return _VERIFY_CART_JS info."""
        cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        if cart_info.get("items"):
            return cart_info
        cart_link = str(cart_info.get("cart_link_selector") or "").strip()
        if cart_link:
            r_cl = self.client.click(cart_link, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_cl.ok:
                time.sleep(1.1)
                cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
                if not cart_info.get("items") and plat in ("zepto", "blinkit"):
                    time.sleep(1.1)
                    cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        if not cart_info.get("items") and plat == "zepto":
            r_zc = self.client.open("https://www.zepto.com/?cart=open", session=sess, headed=True, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_zc.ok:
                time.sleep(2.4)
                cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
                if not cart_info.get("items"):
                    time.sleep(1.3)
                    cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        if not cart_info.get("items") and plat == "swiggy" and "/checkout" not in (cart_info.get("url") or "").lower():
            r_chk = self.client.open("https://www.swiggy.com/checkout", session=sess, headed=True, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_chk.ok:
                time.sleep(2.0)
                cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
        return cart_info

    def update_food_cart_quantity(
        self,
        *,
        platform: str = "swiggy",
        item_name: str = "",
        quantity: int = 0,
        delta: int = 0,
        headed: bool = True,
        user_request: str = "",
    ) -> dict[str, Any]:
        """Increase, decrease, or set exact quantity of an item in Swiggy, Zomato, Blinkit, or Zepto cart (verified!)."""
        plat = normalize_food_grocery_platform(platform, "", user_request)
        plat_name = FOOD_GROCERY_PLATFORMS.get(plat, {}).get("name", plat.title())
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        task = self.engine.start_task(
            user_request or f"Update cart quantity on {plat_name}",
            workflow=f"{plat}_cart_quantity",
            website=plat_name,
            session_name=sess,
            remaining_steps=["Open cart & locate item", "Update quantity & verify DOM change"],
        )
        cart_info = self._ensure_food_cart_open(task=task, sess=sess, plat=plat)
        items = cart_info.get("items") or []
        if not items:
            if item_name and delta >= 0:
                return self.run(
                    query=item_name,
                    platform=plat,
                    item=item_name,
                    quantity=max(1, int(quantity or 1)),
                    prepare_order=True,
                    headed=headed,
                    user_request=user_request or f"Add {item_name} to cart on {plat_name}",
                    _existing_task=task,
                )
            return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Your {plat_name} cart appears to be empty.")

        target_item = items[0]
        if item_name:
            needle = item_name.strip().lower()
            hit = next(
                (it for it in items if needle in str(it.get("title") or "").lower() or _token_overlap_score(needle, str(it.get("title") or "")) >= 0.5),
                None,
            )
            if hit:
                target_item = hit
            elif delta >= 0 and not any(k in (user_request or "").lower() for k in ("increase", "decrease", "reduce", "maathu")):
                return self.run(
                    query=item_name,
                    platform=plat,
                    item=item_name,
                    quantity=max(1, int(quantity or 1)),
                    prepare_order=True,
                    headed=headed,
                    user_request=user_request or f"Add {item_name} to cart on {plat_name}",
                    _existing_task=task,
                )

        before_qty = int(target_item.get("quantity") or 1)
        desired_qty = max(0, (before_qty + int(delta)) if delta else int(quantity or 1))
        row_sel = str(target_item.get("row_selector") or "")
        item_title = str(target_item.get("title") or "item")

        if desired_qty == 0:
            return self.manage_food_cart(
                platform=plat,
                remove_item=item_title,
                headed=headed,
                user_request=user_request or f"Remove {item_title} from {plat_name} cart",
            )

        if before_qty == desired_qty:
            out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out["message"] = f"'{item_title}' on {plat_name} already has quantity {before_qty}."
            return out

        for _ in range(min(12, abs(desired_qty - before_qty) + 3)):
            if not row_sel:
                break
            _eval_js_dict(
                self.client,
                _build_update_cart_row_qty_js(row_sel, desired_qty),
                task=task,
                engine=self.engine,
            )
            time.sleep(0.55)
            cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
            cur_match = next(
                (it for it in (cart_info.get("items") or []) if _token_overlap_score(item_title, str(it.get("title") or "")) >= 0.55),
                None,
            )
            if cur_match is None:
                break
            row_sel = str(cur_match.get("row_selector") or "")
            if int(cur_match.get("quantity") or 0) == desired_qty:
                task.extracted_data["cart_quantity_update"] = {
                    "item": item_title,
                    "before_qty": before_qty,
                    "after_qty": desired_qty,
                    "grand_total": cart_info.get("grand_total") or cart_info.get("subtotal") or "",
                }
                out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                out["message"] = (
                    f"Updated '{item_title}' quantity on {plat_name} from {before_qty} to {desired_qty} "
                    f"(verified; total: {cart_info.get('grand_total') or cart_info.get('subtotal') or 'see cart'})."
                )
                return out

        return self.engine.finish_task(
            task,
            BrowserTaskStatus.FAILED,
            error=f"Could not verify updating '{item_title}' quantity from {before_qty} to {desired_qty} on {plat_name}.",
        )

    def manage_food_cart(
        self,
        *,
        platform: str = "swiggy",
        keep_item: str = "",
        remove_item: str = "",
        keep_only: bool = False,
        remove_all: bool = False,
        proceed_to_checkout: bool = False,
        headed: bool = True,
        user_request: str = "",
    ) -> dict[str, Any]:
        """Remove a specific item, remove all other items (keep_only), or clear the entire cart on Swiggy/Zomato/Blinkit/Zepto."""
        plat = normalize_food_grocery_platform(platform, "", user_request)
        plat_name = FOOD_GROCERY_PLATFORMS.get(plat, {}).get("name", plat.title())
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        task = self.engine.start_task(
            user_request or f"Manage {plat_name} cart",
            workflow=f"{plat}_cart_manage",
            website=plat_name,
            session_name=sess,
            remaining_steps=["Open cart & inspect items", "Remove requested item(s) & verify DOM cart"],
        )
        cart_info = self._ensure_food_cart_open(task=task, sess=sess, plat=plat)
        initial_items = cart_info.get("items") or []
        if not initial_items:
            out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out["message"] = f"Your {plat_name} cart is already empty."
            return out

        def _matches_target(title: str, needle: str) -> bool:
            if not needle:
                return False
            nl = needle.strip().lower()
            tl = (title or "").strip().lower()
            return (nl in tl) or (tl in nl) or (_token_overlap_score(nl, tl) >= 0.55)

        removed_titles: list[str] = []
        # Fast 1-click Clear Cart button (e.g. Zomato expanded Your Orders bar) when remove_all=True!
        if remove_all and cart_info.get("clear_cart_selector"):
            r_cc = self.client.click(str(cart_info["clear_cart_selector"]), session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_cc.ok:
                time.sleep(0.8)
                removed_titles = [str(it.get("title") or "") for it in initial_items]
                cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)

        # On Zomato /order/verify, decrementing the last item below qty=1 may be blocked on the verify page;
        # step back to the restaurant /order page (where Clear Cart & full Your Orders removal live) when removing items!
        if plat == "zomato" and "/order/verify" in str(cart_info.get("url") or "").lower() and (cart_info.get("items") or []):
            back_url = re.sub(r"/order/verify.*$", "/order", str(cart_info.get("url") or ""), flags=re.I)
            if back_url and back_url != cart_info.get("url"):
                r_bk = self.client.open(back_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_bk.ok:
                    time.sleep(1.5)
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.0, cancel_event=self.engine._cancel_event)
                    cart_info = self._ensure_food_cart_open(task=task, sess=sess, plat=plat)
                    if remove_all and cart_info.get("clear_cart_selector"):
                        r_cc2 = self.client.click(str(cart_info["clear_cart_selector"]), session=sess, cancel_event=self.engine._cancel_event)
                        task.cli_commands += 1
                        if r_cc2.ok:
                            time.sleep(0.8)
                            removed_titles = [str(it.get("title") or "") for it in initial_items]
                            cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)

        for _round in range(24):
            cur_items = cart_info.get("items") or []
            if not cur_items:
                break
            victim = None
            if remove_all:
                victim = cur_items[0]
            elif keep_only and keep_item:
                victim = next((it for it in cur_items if not _matches_target(str(it.get("title") or ""), keep_item)), None)
            elif remove_item:
                victim = next((it for it in cur_items if _matches_target(str(it.get("title") or ""), remove_item)), None)
            else:
                victim = cur_items[0]
            if victim is None:
                break
            v_title = str(victim.get("title") or "")
            v_sel = str(victim.get("row_selector") or "")
            v_qty = int(victim.get("quantity") or 1)
            r_dec = _eval_js_dict(
                self.client,
                f"""(() => {{
                  const row = document.querySelector({json.dumps(v_sel)});
                  if (!row) return {{ ok: false }};
                  let dec = Array.from(row.querySelectorAll('button, [role="button"], div, span')).find(b => {{
                    if ((b.tagName === 'DIV' || b.tagName === 'SPAN') && b.children.length > 1) return false;
                    const t = (b.innerText || '').trim();
                    const a = (b.getAttribute('aria-label') || '').trim();
                    const tid = (b.getAttribute('data-testid') || '').trim();
                    return /^[-−]$/.test(t) || /^(?:remove|delete|dec|decrease|minus)$/i.test(t) || /^(?:remove|delete)$/i.test(a) || /minus[-_]?btn|decrease|decrement|qty[-_]?dec/i.test(a + ' ' + tid);
                  }});
                  if (!dec) {{
                    const smallBtns = Array.from(row.querySelectorAll('button, i, [role="button"]')).filter(b => {{
                      const r = b.getBoundingClientRect();
                      return r.width >= 6 && r.width <= 56 && r.height >= 6 && r.height <= 48;
                    }});
                    if (smallBtns.length >= 2) dec = smallBtns[smallBtns.length - 2];
                    else if (smallBtns.length === 1) dec = smallBtns[0];
                  }}
                  if (dec) {{ dec.click(); return {{ ok: true }}; }}
                  return {{ ok: false }};
                }})()""",
                task=task,
                engine=self.engine,
            )
            if not r_dec.get("ok"):
                break
            time.sleep(1.1 if v_qty <= 1 else 0.55)
            # Handle optional "Remove item?" confirmation popup (e.g. Zomato /order/verify when decrementing qty 1 -> 0)
            if v_qty <= 1:
                r_conf = _eval_js_dict(
                    self.client,
                    """(() => {
                      const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
                      const isVis = el => { if (!el) return false; const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden'; };
                      const dlg = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"], .modal')).find(d => isVis(d) && /remove|clear\\s+cart|delete|empty/i.test(clean(d.innerText || '')));
                      if (!dlg) return { confirmed: false };
                      const btn = Array.from(dlg.querySelectorAll('button, [role="button"]')).find(b => isVis(b) && /^(?:yes|remove|confirm|clear|ok|proceed)$/i.test(clean(b.innerText || '')));
                      if (btn) { btn.click(); return { confirmed: true, label: clean(btn.innerText || '') }; }
                      return { confirmed: false };
                    })()""",
                    task=task,
                    engine=self.engine,
                )
                if r_conf.get("confirmed"):
                    time.sleep(1.0)
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=2.5, cancel_event=self.engine._cancel_event)
            cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)
            still_in = any(_matches_target(str(it.get("title") or ""), v_title) for it in (cart_info.get("items") or []))
            if not still_in and v_title not in removed_titles:
                removed_titles.append(v_title)
            elif still_in and v_qty == int(next((it.get("quantity") or 1 for it in (cart_info.get("items") or []) if _matches_target(str(it.get("title") or ""), v_title)), v_qty)):
                # Qty didn't drop; avoid infinite loop
                break

        rem_items = cart_info.get("items") or []
        task.extracted_data["cart_manage"] = {
            "removed_titles": removed_titles,
            "remaining_count": len(rem_items),
            "remaining_items": [str(it.get("title") or "") for it in rem_items],
            "grand_total": cart_info.get("grand_total") or cart_info.get("subtotal") or "",
        }
        if remove_all and rem_items:
            return self.engine.finish_task(task, BrowserTaskStatus.PARTIALLY_COMPLETED, error=f"Removed {len(removed_titles)} item(s), but {len(rem_items)} item(s) still remain in {plat_name} cart.")
        if (proceed_to_checkout or (not remove_all and removed_titles)) and rem_items:
            res_chk = self.handle_food_checkout_address(
                platform=plat,
                keep_address=False,
                proceed_to_payment=True,
                headed=headed,
                user_request=user_request,
                _existing_task=task,
            )
            if removed_titles and isinstance(res_chk, dict):
                res_chk["message"] = f"Removed {', '.join(removed_titles)} from {plat_name} cart. " + str(res_chk.get("message") or "")
            return res_chk
        out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
        if not rem_items:
            out["message"] = f"Cleared your {plat_name} cart cleanly (verified 0 items remaining)."
        else:
            rem_desc = ", ".join(f"{it.get('title')} (qty {it.get('quantity', 1)})" for it in rem_items[:4])
            out["message"] = f"Removed {', '.join(removed_titles) or 'unwanted item(s)'} from {plat_name} cart. Remaining: {rem_desc} (total: {cart_info.get('grand_total') or cart_info.get('subtotal') or 'see cart'})."
        return out

    def handle_food_checkout_address(
        self,
        *,
        platform: str = "swiggy",
        keep_address: bool = False,
        address_choice: str = "",
        proceed_to_payment: bool = True,
        headed: bool = True,
        user_request: str = "",
        _existing_task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        """Recheck/confirm/change delivery address on Swiggy/Zomato/Blinkit/Zepto and advance ONLY up to the Payment window (NEVER pays)."""
        plat = normalize_food_grocery_platform(platform, "", user_request)
        plat_name = FOOD_GROCERY_PLATFORMS.get(plat, {}).get("name", plat.title())
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        task = _existing_task or self.engine.start_task(
            user_request or f"Check delivery address and open payment screen on {plat_name}",
            workflow=f"{plat}_checkout_address",
            website=plat_name,
            session_name=sess,
            remaining_steps=["Verify login & cart", "Confirm delivery address", "Open Payment options window (stop before payment)"],
        )

        cart_info = self._ensure_food_cart_open(task=task, sess=sess, plat=plat)
        # If logged out, trigger real visible Login modal + voice prompt + LoginCheckpoint first!
        lg = self._check_food_logged_out(task, plat)
        if lg.get("logged_out") or cart_info.get("login_required"):
            return self._open_food_login_and_pause(
                task=task,
                plat=plat,
                plat_name=plat_name,
                target_url=cart_info.get("url") or task.current_url or FOOD_GROCERY_PLATFORMS.get(plat, {}).get("search", ""),
                stage=f"{plat}_checkout_login",
                state_payload={"platform": plat, "keep_address": keep_address, "address_choice": address_choice, "proceed_to_payment": proceed_to_payment},
                resume_cb=lambda cp, u: self.handle_food_checkout_address(
                    platform=plat,
                    keep_address=bool((u or {}).get("keep_address", keep_address)),
                    address_choice=str((u or {}).get("address_choice") or address_choice),
                    proceed_to_payment=proceed_to_payment,
                    headed=headed,
                    user_request=user_request,
                    _existing_task=task,
                ),
            )

        # Read live delivery address displayed on checkout/cart/header
        def _click_food_continue_btn() -> dict[str, Any]:
            """Safely locate & real-click checkout navigation button (Continue / Proceed to Checkout / Proceed to Pay) — NEVER final Pay ₹... or Confirm Order!"""
            url_before = ""
            try:
                ru_b = self.client.get_url(session=sess, cancel_event=self.engine._cancel_event)
                if ru_b.ok and isinstance(ru_b.data, dict):
                    url_before = str(ru_b.data.get("url") or "")
            except Exception:
                pass
            probe = _eval_js_dict(
                self.client,
                """(() => {
                  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
                  const isVis = el => { if (!el) return false; const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden'; };
                  const body = clean(document.body ? document.body.innerText : '');
                  const onZomVerify = /zomato\\.com\\/.*\\/order\\/verify\\b/i.test(location.href);
                  const hasPayMethod = /\\b(choose\\s+payment\\s+method|select\\s+payment\\s+method|payment\\s+options|preferred\\s+payment|upi\\s+id|add\\s+new\\s+upi|credit\\s*&\\s*debit\\s+cards|credit\\s*\\/\\s*debit\\s+cards|pay\\s+on\\s+delivery|pay\\s+via\\s+upi)\\b/i.test(body);
                  const hasFinalPayBtn = Array.from(document.querySelectorAll('button, [role="button"], div')).some(b =>
                    isVis(b) && /^pay\\s*₹\\s*[\\d,]+/i.test(clean(b.innerText || '')) && clean(b.innerText || '').length <= 42
                  );
                  if (hasPayMethod || (onZomVerify && hasFinalPayBtn)) {
                    return { already_on_payment: true, on_zomato_verify: onZomVerify, has_final_pay_btn: hasFinalPayBtn };
                  }
                  const cands = Array.from(document.querySelectorAll('button, [role="button"], a, div')).filter(b => {
                    if (!isVis(b) || b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
                    if (b.tagName === 'DIV' && b.children.length > 2) return false;
                    const t = clean(b.innerText || '');
                    if (!t || t.length > 42) return false;
                    // Allow Zepto/Swiggy/Blinkit 'Click to Pay ₹...' / 'Proceed to Pay ₹...' (which ONLY opens the Payment Method selection window, never charges!)
                    if (/^(?:click\\s+to\\s+pay|proceed\\s+to\\s+pay)(?:\\s*₹\\s*[\\d,]+(?:\\.\\d{1,2})?)?$/i.test(t)) return true;
                    // Strictly block final payment confirmation / order placement buttons!
                    if (/\\b(pay\\s*₹|confirm\\s+order|complete\\s+payment|pay\\s+now|place\\s+order)\\b/i.test(t)) return false;
                    return /^(?:continue\\s+to\\s+payment|proceed\\s+to\\s+checkout|proceed|continue|deliver\\s+here|add\\s+address\\s+to\\s+proceed)$/i.test(t);
                  });
                  // Prefer real <button> over wrapper <div>
                  const btn = cands.find(b => b.tagName === 'BUTTON') || cands[0];
                  if (!btn) return { found: false, already_on_payment: false };
                  btn.scrollIntoView({ block: 'center', behavior: 'instant' });
                  btn.setAttribute('data-ultron-pay-nav', '1');
                  return { found: true, tag: btn.tagName, label: clean(btn.innerText || '') };
                })()""",
                task=task,
                engine=self.engine,
            )
            if probe.get("already_on_payment"):
                return {
                    "clicked": False,
                    "already_on_payment": True,
                    "verified": True,
                    "url_before": url_before,
                    "url_after": url_before,
                }
            if not probe.get("found"):
                return {
                    "clicked": False,
                    "already_on_payment": False,
                    "verified": False,
                    "url_before": url_before,
                    "url_after": url_before,
                }
            # Real Playwright click first (fires React/router handlers reliably), JS fallback if Playwright click fails
            r_click = self.client.click('[data-ultron-pay-nav="1"]', session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            clicked_via = "playwright"
            if not r_click.ok:
                r_js_cl = _eval_js_dict(
                    self.client,
                    """(() => { const b = document.querySelector('[data-ultron-pay-nav="1"]'); if (!b) return {ok:false}; b.click(); return {ok:true}; })()""",
                    task=task,
                    engine=self.engine,
                )
                clicked_via = "js_fallback" if r_js_cl.get("ok") else "failed"
            # Wait up to 3.0s for URL transition or checkout/payment UI to mount
            url_after = url_before
            post_state: dict[str, Any] = {}
            for _ in range(6):
                time.sleep(0.5)
                post_state = _eval_js_dict(
                    self.client,
                    """(() => {
                      const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
                      const b = clean(document.body ? document.body.innerText : '');
                      return {
                        url: location.href,
                        on_checkout: /\\/(?:order\\/verify|checkout|payment|pay\\b)/i.test(location.href),
                        has_pay_ui: /\\b(to\\s+pay|pay\\s*₹|choose\\s+payment\\s+method|select\\s+payment\\s+method|payment\\s+options|preferred\\s+payment|upi\\s+id|pay\\s+by\\s+any\\s+upi|credit\\s*&\\s*debit|credit\\s*\\/\\s*debit|cash\\s+on\\s+delivery|pay\\s+on\\s+delivery|wallets|netbanking|delivery\\s+at\\s+home|deliver\\s+here)\\b/i.test(b) || Boolean(document.querySelector('iframe[src*="pay" i], iframe[src*="juspay" i], iframe[src*="razorpay" i]')),
                        has_login_modal: /\\b(send\\s+one\\s+time\\s+password|enter\\s+mobile\\s+number\\s+to\\s+continue|enter\\s+phone\\s+number|login\\s+to\\s+proceed)\\b/i.test(b),
                      };
                    })()""",
                    task=task,
                    engine=self.engine,
                )
                url_after = str(post_state.get("url") or url_before)
                if url_after != url_before or post_state.get("on_checkout") or post_state.get("has_pay_ui") or post_state.get("has_login_modal"):
                    break
            verified = bool(
                clicked_via != "failed"
                and (url_after != url_before or post_state.get("on_checkout") or post_state.get("has_pay_ui") or post_state.get("has_login_modal"))
            )
            return {
                "clicked": clicked_via != "failed",
                "clicked_via": clicked_via,
                "label": probe.get("label") or "",
                "verified": verified,
                "url_before": url_before,
                "url_after": url_after,
                "on_checkout": bool(post_state.get("on_checkout")),
                "has_pay_ui": bool(post_state.get("has_pay_ui")),
                "has_login_modal": bool(post_state.get("has_login_modal")),
            }

        # On Zomato /order, clicking 'Continue' opens the safe /order/verify review page (where the REAL saved address,
        # full bill breakdown, CHANGE address button, and untouched Pay ₹... button live). Advance to /order/verify first!
        if plat == "zomato" and "/order/verify" not in (cart_info.get("url") or "").lower() and cart_info.get("items"):
            r_z_cont = _click_food_continue_btn()
            task.extracted_data["zomato_continue_click"] = r_z_cont
            if r_z_cont.get("has_login_modal"):
                return self._open_food_login_and_pause(
                    task=task,
                    plat=plat,
                    plat_name=plat_name,
                    target_url=r_z_cont.get("url_after") or cart_info.get("url") or "",
                    stage=f"{plat}_checkout_login",
                    state_payload={"platform": plat, "keep_address": keep_address, "address_choice": address_choice, "proceed_to_payment": proceed_to_payment},
                    resume_cb=lambda cp, u: self.handle_food_checkout_address(
                        platform=plat,
                        keep_address=bool((u or {}).get("keep_address", keep_address)),
                        address_choice=str((u or {}).get("address_choice") or address_choice),
                        proceed_to_payment=proceed_to_payment,
                        headed=headed,
                        user_request=user_request,
                        _existing_task=task,
                    ),
                )
            if r_z_cont.get("verified"):
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.5, cancel_event=self.engine._cancel_event)
                cart_info = _eval_js_dict(self.client, _VERIFY_CART_JS, task=task, engine=self.engine)

        addr_info = _eval_js_dict(
            self.client,
            """(() => {
              const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
              const isVis = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const st = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
              };
              const rawBody = (document.body ? document.body.innerText : '');
              let addr = '';
              // 1. Zepto / Blinkit cart drawer top delivery address block (lines right above 'Delivering in' / 'Yay!')
              const cartDlg = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]')).find(d => isVis(d) && d.getBoundingClientRect().width > 240 && /bill\\s+summary|delivering\\s+in|item\\s+total|to\\s+pay/i.test(clean(d.innerText || '')));
              if (cartDlg) {
                const dLines = (cartDlg.innerText || '').split('\\n').map(clean).filter(Boolean);
                if (dLines.length >= 2 && /^(?:home|work|other|office|hostel)$/i.test(dLines[0]) && dLines[1].length >= 8 && !/^(?:yay|delivering|schedule|bill)/i.test(dLines[1])) {
                  addr = `${dLines[0]} — ${dLines[1]}`.slice(0, 150);
                }
              }
              if (!addr) {
                const m = rawBody.match(/(?:delivery\\s+at|deliver(?:ing)?\\s+to|delivery\\s+address|choose\\s+a\\s+delivery\\s+address|deliver\\s+here)[:\\s]*([^\\n]{3,160}(?:\\n[^\\n]{3,160})?)/i);
                if (m) {
                  const joined = m[1].replace(/\\s*\\n\\s*/g, ' — ');
                  addr = clean(joined.split(/\\b(?:CHANGE|Delivery\\s+in|Item\\s+total|Best\\s+in|Order\\s+Online|Menu|₹)\\b/)[0]).replace(/[,\\s—-]+$/, '').slice(0, 150);
                }
              }
              if (!addr) {
                // Zepto header pattern: 'Home - 123 Main Street...' or 'Other - Park Avenue...'
                const zm = rawBody.match(/\\b((?:Home|Work|Other)\\s*-\\s*[^\\n]{8,140})/i);
                if (zm) addr = clean(zm[1].split(/\\b(?:Search|Profile|Cart|Login)\\b/)[0]).slice(0, 150);
              }
              if (!addr) {
                const locInp = document.querySelector('input[placeholder*="Chennai" i], input[placeholder*="location" i], input[placeholder*="address" i]');
                if (locInp && isVis(locInp)) addr = clean(locInp.value || locInp.placeholder || '');
              }
              if (!addr) {
                const hdrAddr = Array.from(document.querySelectorAll('header span, header button, header div')).find(e =>
                  isVis(e) && e.children.length <= 2 && /chennai|bengaluru|bangalore|mumbai|delhi|hyderabad|kolkata|pune|home|work|street|road|nagar/i.test(clean(e.innerText || '')) && clean(e.innerText || '').length >= 4 && clean(e.innerText || '').length <= 90
                );
                if (hdrAddr) addr = clean(hdrAddr.innerText || '');
              }
              const savedCards = Array.from(document.querySelectorAll('div, button')).filter(el =>
                isVis(el) && /deliver\\s+here/i.test(clean(el.innerText || '')) && clean(el.innerText || '').length <= 260
              ).slice(0, 5).map(el => clean(el.innerText || '').slice(0, 160));
              return { address: addr, saved_count: savedCards.length, saved_preview: savedCards };
            })()""",
            task=task,
            engine=self.engine,
        )
        cur_addr = str(addr_info.get("address") or "").strip()
        items_desc = ", ".join(f"{it.get('title')} (qty {it.get('quantity', 1)})" for it in (cart_info.get("items") or [])[:4]) or "your item"
        total_str = cart_info.get("grand_total") or cart_info.get("subtotal") or "see cart"

        if address_choice:
            # Try clicking matching saved address or 'Deliver Here' button (targeting ONLY the Delivery Address CHANGE button, never phone CHANGE!)
            choice_low = json.dumps(address_choice.strip().lower())
            r_sw = _eval_js_dict(
                self.client,
                f"""(() => {{
                  const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
                  const isVis = el => {{ if (!el) return false; const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden'; }};
                  const want = {choice_low};
                  // Find CHANGE button specifically inside a Delivery Address container (avoid clicking phone CHANGE!)
                  let changeBtn = null;
                  const addrBoxes = Array.from(document.querySelectorAll('div, section')).filter(e =>
                    isVis(e) && /delivery\\s+at|deliver(?:ing)?\\s+to|delivery\\s+address/i.test(clean(e.innerText || '')) && clean(e.innerText || '').length <= 360
                  );
                  addrBoxes.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
                  for (const ab of addrBoxes) {{
                    const cb = Array.from(ab.querySelectorAll('button, a, div, span')).find(e => isVis(e) && e.children.length <= 1 && /^(?:change|change\\s+address|select\\s+location|edit)$/i.test(clean(e.innerText || '')));
                    if (cb) {{ changeBtn = cb; break; }}
                  }}
                  if (!changeBtn) {{
                    changeBtn = Array.from(document.querySelectorAll('button, a, div, span')).find(e => isVis(e) && e.children.length <= 1 && /^(?:change|change\\s+address|select\\s+location|edit)$/i.test(clean(e.innerText || '')));
                  }}
                  if (changeBtn && !/deliver\\s+here/i.test(document.body.innerText || '')) {{ changeBtn.click(); }}
                  const cards = Array.from(document.querySelectorAll('div, section')).filter(e => isVis(e) && /deliver\\s+here/i.test(clean(e.innerText || '')) && clean(e.innerText || '').length <= 320);
                  const hit = cards.find(c => clean(c.innerText || '').toLowerCase().includes(want)) || cards[0];
                  if (hit) {{
                    const dh = Array.from(hit.querySelectorAll('button, div')).find(b => isVis(b) && b.children.length <= 1 && /deliver\\s+here/i.test(clean(b.innerText || '')));
                    (dh || hit).click();
                    return {{ ok: true, selected: clean(hit.innerText || '').slice(0, 140) }};
                  }}
                  return {{ ok: false, opened_change: Boolean(changeBtn) }};
                }})()""",
                task=task,
                engine=self.engine,
            )
            time.sleep(1.0)
            task.extracted_data["address_switch"] = r_sw
            keep_address = True

        if not keep_address:
            addr_text = cur_addr or "the currently selected location in Chrome"
            task.extracted_data["delivery_address"] = addr_text
            task.extracted_data["cart_summary"] = {"items": items_desc, "total": total_str}
            return self.engine.request_user_input(
                task,
                "food_checkout_address",
                f"Your {plat_name} checkout has {items_desc} (total: {total_str}). "
                f"Current delivery address is: {addr_text}. "
                "Should I keep this delivery address and proceed to the payment window, or do you want to change the address, adjust item quantity, or remove any item?",
                missing_fields=["keep_address"],
                resume_cb=lambda u: self.handle_food_checkout_address(
                    platform=plat,
                    keep_address=bool((u or {}).get("keep_address", True)) if not (u or {}).get("address_choice") else False,
                    address_choice=str((u or {}).get("address_choice") or ""),
                    proceed_to_payment=True,
                    headed=headed,
                    user_request=user_request,
                    _existing_task=task,
                ),
            )

        # User confirmed address -> safely advance ONLY to the Checkout/Payment screen (NEVER click final Pay ₹... / Confirm Order!)
        if proceed_to_payment:
            r_pay_nav = _click_food_continue_btn()
            if r_pay_nav.get("has_login_modal"):
                return self._open_food_login_and_pause(
                    task=task,
                    plat=plat,
                    plat_name=plat_name,
                    target_url=r_pay_nav.get("url_after") or task.current_url or "",
                    stage=f"{plat}_checkout_login",
                    state_payload={"platform": plat, "keep_address": True, "address_choice": address_choice, "proceed_to_payment": True},
                    resume_cb=lambda cp, u: self.handle_food_checkout_address(
                        platform=plat,
                        keep_address=True,
                        address_choice=address_choice,
                        proceed_to_payment=True,
                        headed=headed,
                        user_request=user_request,
                        _existing_task=task,
                    ),
                )
            obs_after = self.engine.observe_page(task, wait_for_hydration=False)
            task.extracted_data["payment_window_handoff"] = {
                "nav_action": r_pay_nav,
                "url": obs_after.url,
                "delivery_address": cur_addr,
                "stopped_before_payment": True,
            }
            if not r_pay_nav.get("verified") and not r_pay_nav.get("already_on_payment"):
                return self.engine.finish_task(
                    task,
                    BrowserTaskStatus.FAILED,
                    error=f"Could not press the Continue/Proceed button on {plat_name} (page remained at {obs_after.url}). Please click Continue directly in Chrome.",
                )
            out_pay = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_pay["message"] = (
                f"{plat_name} checkout is open and ready for payment ({items_desc}, total: {total_str}"
                + (f", address: {cur_addr}" if cur_addr else "")
                + "). I have stopped strictly before clicking Pay — please review and complete payment directly in Chrome."
            )
            return out_pay

        out = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
        out["message"] = f"Verified {plat_name} delivery address ({cur_addr or 'active location'}) and cart ({items_desc})."
        return out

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
                    time.sleep(0.55)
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
            time.sleep(0.45)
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
        proceed_to_payment: Optional[bool] = None,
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
        if (
            not query
            or "|" in clean_q
            or bool(re.search(r"[^\x00-\x7F]", clean_q))
            or len(clean_q.split()) > 4
            or bool(re.search(r"(?i)\b(?:order|add|buy|some|any|packs?\s+of|packets?\s+of|proceed|checkout|from\s+|zepto|blinkit|swiggy|zomato)\b", clean_q))
        ):
            clean_q = parsed["clean_query"]
        budget = parsed["max_budget"]
        req_rating = parsed["min_rating"]
        req_diet = parsed["dietary"]
        req_free_deliv = parsed["free_delivery"]
        req_fast_deliv = parsed["fast_delivery"]
        req_sort = parsed["sort_by"]
        req_qty = max(1, int(parsed["quantity"]))

        # Fast zero-reload reuse: if Chrome is ALREADY on this platform's matching search/menu page
        # (or user just picked an item/restaurant we cached seconds ago), skip redundant reload & re-search!
        reused_live_page = False
        live_cur_url = ""
        if not url:
            try:
                r_gu = self.client.get_url(session=sess, cancel_event=self.engine._cancel_event)
                if r_gu.ok and isinstance(r_gu.data, dict):
                    live_cur_url = str(r_gu.data.get("url") or "").strip()
            except Exception:
                live_cur_url = ""

        # Zero-reload cache reuse on Swiggy/Blinkit/Zepto when user picks a product from the already-open search page
        # (even if Gemini Live changed `query` from 'snacks' to 'Kurkure Masala Munch Crisps 103.6g'!)
        if not url and item and plat != "zomato" and live_cur_url and plat in live_cur_url.lower() and ("search" in live_cur_url.lower() or "/s/" in live_cur_url.lower()):
            cache = self._last_search_cache
            if cache.get("platform") == plat and (time.monotonic() - float(cache.get("ts") or 0)) < 300.0:
                it_probe = re.sub(r"[^a-z0-9\s]+", " ", re.sub(r"\[[^\]]+\]", " ", item.lower())).strip()
                if any(
                    (it_probe and (it_probe in re.sub(r"[^a-z0-9\s]+", " ", f"{o.get('name', '')} {o.get('restaurant', '')}".lower())))
                    or _token_overlap_score(it_probe, f"{o.get('name', '')} {o.get('restaurant', '')}") >= 0.5
                    for o in (cache.get("options") or [])
                ):
                    target_url = live_cur_url
                    reused_live_page = True

        # Zomato fast direct restaurant jump from recent search cache (eliminates redundant reload & search!)
        if not url and plat == "zomato" and item:
            it_l = re.sub(r"\bbiriyani\b", "biryani", item.strip().lower())
            if "/order" in live_cur_url.lower() and "zomato.com" in live_cur_url.lower():
                # Already on the restaurant's /order page — reuse it with ZERO reload!
                target_url = live_cur_url
                reused_live_page = True
            else:
                cache = self._last_search_cache
                if cache.get("platform") == "zomato" and (time.monotonic() - float(cache.get("ts") or 0)) < 300.0:
                    cached_hit = next(
                        (
                            o for o in (cache.get("options") or [])
                            if "/order" in str(o.get("url") or "").lower()
                            and (it_l in str(o.get("name") or "").lower() or _token_overlap_score(it_l, str(o.get("name") or "")) >= 0.65)
                        ),
                        None,
                    )
                    if cached_hit:
                        target_url = str(cached_hit["url"])

        if url:
            target_url = url
        elif not reused_live_page and not (plat == "zomato" and "/order" in locals().get("target_url", "")):
            if plat == "zomato":
                # Fast direct Zomato Delivery Dish URL (cuts ~8-10s vs homepage typing; falls back only if 0 results!)
                m_city_live = re.search(r"zomato\.com/([a-z0-9-]+)/", live_cur_url.lower())
                city_slug = re.sub(r"[^a-z0-9]+", "-", (parsed["location"] or "").strip().lower()).strip("-") or (m_city_live.group(1) if m_city_live else "chennai")
                dish_slug = re.sub(r"[^a-z0-9]+", "-", clean_q.lower()).strip("-")
                target_url = f"https://www.zomato.com/{city_slug}/delivery/dish-{dish_slug}" if dish_slug else f"https://www.zomato.com/{city_slug}/delivery"
            else:
                tmpl = FOOD_GROCERY_PLATFORMS.get(plat, FOOD_GROCERY_PLATFORMS["swiggy"])["search"]
                target_url = tmpl.format(q=quote_plus(clean_q))

        # Check if Chrome is ALREADY sitting on the exact same search results page for this platform & query (0 reloads!)
        if not reused_live_page and live_cur_url and not self._is_local_fixture_url(target_url):
            lu_l = live_cur_url.lower()
            tu_l = target_url.lower()
            if lu_l.split("#")[0].rstrip("/") == tu_l.split("#")[0].rstrip("/"):
                reused_live_page = True
            elif plat in lu_l and clean_q:
                q_toks = [t for t in re.findall(r"[a-z0-9]+", clean_q.lower()) if len(t) >= 3]
                if q_toks and all(t in lu_l for t in q_toks) and ("search" in lu_l or "/s/" in lu_l or "/dish-" in lu_l):
                    reused_live_page = True
                    target_url = live_cur_url

        steps = [
            f"Open {plat_name} ({category})",
            "Inspect & apply matching website filters",
            "Compare items/restaurants, prices, ratings & delivery charges",
        ]
        if prepare_order:
            steps.extend([
                "Verify login & add item to cart",
                "Check delivery address & open payment screen (stop before payment)",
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
        if reused_live_page or (_existing_task is not None and cur_clean and (cur_clean == tgt_clean or (plat == "zomato" and ("/delivery" in cur_clean or "/order" in cur_clean)))):
            obs = self.engine.observe_page(task, wait_for_hydration=False)
            task.note_step(f"Reused already-open {plat_name} page (0 reloads)")
        else:
            r_open = self.client.open(target_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if r_open.cancelled:
                return self.engine.stop_current_task("ULTRON STOP")
            if not r_open.ok:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=r_open.error)
            obs = self.engine.observe_page(task)
            task.note_step(f"Opened {obs.title or target_url}")

        # Honest WAF / Access Denied detection (NEVER bypass security controls!)
        if obs.gate_type == "waf_blocked":
            task.extracted_data["website_restricted"] = True
            return self.engine.finish_task(
                task,
                BrowserTaskStatus.BLOCKED,
                error=obs.gate_reason or f"{plat_name} blocked automated browser access (Access Denied / WAF).",
            )

        # Phase 2 LoginCheckpointManager for login/OTP/CAPTCHA gates
        if obs.gate_type in ("captcha", "login"):
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage=f"{category}_search_login",
                target_url=obs.url or target_url,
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

        # Zomato Delivery search fallback: ONLY type into Zomato search box if direct /delivery/dish-{slug} had no results!
        if plat == "zomato" and not url and not reused_live_page and clean_q and "/order" not in (obs.url or "").lower():
            z_quick_cards = _extract_js_list(self.client, _EXTRACT_FOOD_JS, task=task, engine=self.engine)
            if not z_quick_cards:
                if "/delivery" not in (obs.url or "").lower() or "/dish-" in (obs.url or "").lower():
                    r_zdh = self.client.open(FOOD_GROCERY_PLATFORMS["zomato"]["delivery_home"], session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    if r_zdh.ok:
                        obs = self.engine.observe_page(task, wait_for_hydration=False)
                r_zfocus = _eval_js_dict(
                    self.client,
                    """(() => {
                      const inp = Array.from(document.querySelectorAll('input')).find(i => /search for restaurant|dish/i.test(i.placeholder || ''));
                      if (!inp) return { ok: false };
                      inp.focus(); inp.click();
                      return { ok: true };
                    })()""",
                    task=task,
                    engine=self.engine,
                )
                if r_zfocus.get("ok"):
                    self.client.type_text('input[placeholder*="Search for restaurant"]', clean_q, session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    time.sleep(1.4)
                    q_pat = json.dumps(clean_q.lower())
                    r_zpick = _eval_js_dict(
                        self.client,
                        f"""(() => {{
                          const clean = s => (s||'').replace(/\\s+/g,' ').trim();
                          const isVis = el => {{ if (!el) return false; const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden'; }};
                          const inp = Array.from(document.querySelectorAll('input')).find(i => /search for restaurant|dish/i.test(i.placeholder || ''));
                          const ir = inp ? inp.getBoundingClientRect() : {{bottom: 100, left: 200}};
                          const q = {q_pat};
                          const toks = q.split(/\\s+/).filter(t => t.length >= 2);
                          const cands = Array.from(document.querySelectorAll('div, p, a')).filter(el => {{
                            if (!isVis(el) || el.children.length > 4) return false;
                            const r = el.getBoundingClientRect();
                            const t = clean(el.innerText || '');
                            return r.top >= ir.bottom - 5 && r.top <= ir.bottom + 340 && r.left >= ir.left - 80 && r.height >= 24 && r.height <= 90 && t.length >= 4 && t.length <= 140;
                          }});
                          const hit = cands.find(el => /delivery\\s+dish/i.test(el.innerText||'') && toks.every(tk => (el.innerText||'').toLowerCase().includes(tk))) ||
                                      cands.find(el => /delivery/i.test(el.innerText||'') && toks.some(tk => (el.innerText||'').toLowerCase().includes(tk))) ||
                                      cands.find(el => toks.some(tk => (el.innerText||'').toLowerCase().includes(tk)));
                          if (hit) {{ hit.click(); return {{ ok: true, picked: clean(hit.innerText) }}; }}
                          return {{ ok: false }};
                        }})()""",
                        task=task,
                        engine=self.engine,
                    )
                    if r_zpick.get("ok"):
                        time.sleep(2.0)
                        obs = self.engine.observe_page(task, wait_for_hydration=False)
                        task.note_step(f"Searched Zomato Delivery for '{clean_q}' ({r_zpick.get('picked', '')[:45]})")

        # Blinkit / Swiggy / Zepto delivery location / pincode modal handling
        loc_modal_info = _eval_js_dict(
            self.client,
            """(() => {
              const clean = s => (s||'').replace(/\\s+/g,' ').trim();
              const isVis = el => { if (!el) return false; const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden'; };
              const locInp = document.querySelector('input[name="select-locality"], input[placeholder*="delivery location" i], input[placeholder*="enter pincode" i]');
              const hasLocInp = Boolean(locInp && isVis(locInp));
              const body = clean(document.body ? document.body.innerText : '').toLowerCase();
              const unserviceable = /not\\s+available\\s+at\\s+this\\s+location|select\\s+a\\s+different\\s+location/.test(body);
              const modalPrompt = hasLocInp || /provide\\s+your\\s+delivery\\s+location|detecting\\s+your\\s+location|enter\\s+your\\s+delivery\\s+location|setup\\s+your\\s+precise\\s+location|select\\s+delivery\\s+location/.test(body);
              return { modalPrompt, hasLocInp, unserviceable };
            })()""",
            task=task,
            engine=self.engine,
        )
        if loc_modal_info.get("hasLocInp") and parsed["location"] and not url:
            self.client.click('input[name="select-locality"], input[placeholder*="delivery location" i]', session=sess, cancel_event=self.engine._cancel_event)
            self.client.type_text('input[name="select-locality"], input[placeholder*="delivery location" i]', parsed["location"], session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 2
            time.sleep(1.8)
            loc_tok = json.dumps(parsed["location"].split(",")[0].strip().lower())
            _eval_js_dict(
                self.client,
                f"""(() => {{
                  const clean = s => (s||'').replace(/\\s+/g,' ').trim();
                  const isVis = el => {{ if (!el) return false; const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden'; }};
                  const tok = {loc_tok};
                  const hit = Array.from(document.querySelectorAll('div, li')).find(el => {{
                    if (!isVis(el) || el.children.length > 4) return false;
                    const r = el.getBoundingClientRect();
                    const t = clean(el.innerText || '');
                    return r.top > 170 && r.top < 580 && r.left > 100 && r.left < 950 && r.height >= 26 && r.height <= 95 && t.toLowerCase().includes(tok) && t.length < 130;
                  }});
                  if (hit) {{ hit.click(); return {{ ok: true, picked: clean(hit.innerText) }}; }}
                  return {{ ok: false }};
                }})()""",
                task=task,
                engine=self.engine,
            )
            time.sleep(2.0)
            loc_modal_info = _eval_js_dict(
                self.client,
                """(() => {
                  const clean = s => (s||'').replace(/\\s+/g,' ').trim();
                  const isVis = el => { if (!el) return false; const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden'; };
                  const locInp = document.querySelector('input[name="select-locality"], input[placeholder*="delivery location" i]');
                  const body = clean(document.body ? document.body.innerText : '').toLowerCase();
                  return {
                    modalPrompt: Boolean(locInp && isVis(locInp)) || /detecting\\s+your\\s+location|provide\\s+your\\s+delivery\\s+location/.test(body),
                    unserviceable: /not\\s+available\\s+at\\s+this\\s+location|select\\s+a\\s+different\\s+location/.test(body),
                  };
                })()""",
                task=task,
                engine=self.engine,
            )

        snap_low = (obs.snapshot_text or "").lower()
        needs_loc_pause = (
            bool(loc_modal_info.get("unserviceable"))
            or (
                (bool(loc_modal_info.get("modalPrompt")) or any(k in snap_low for k in ("enter your delivery location", "setup your precise location", "locate me", "select delivery location", "enter pincode", "provide your delivery location")))
                and (prepare_order or plat != "blinkit")
            )
        )
        if needs_loc_pause and not url:
            reason_loc = (
                f"{plat_name} reported that delivery is not available at '{parsed['location'] or 'the selected pin'}'. Please select a serviceable delivery locality directly in Chrome and say 'continue'."
                if loc_modal_info.get("unserviceable")
                else f"{plat_name} needs your delivery location/pincode set first. Please select your location in Chrome and say 'continue'."
            )
            return self.engine.request_user_input(
                task,
                "delivery_location",
                reason_loc,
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
        if loc_modal_info.get("modalPrompt"):
            task.extracted_data["location_note"] = f"{plat_name} is showing a delivery-location prompt; set your exact locality in Chrome before adding to cart."

        # Dismiss safe promo popups & inspect/apply website filters ONLY when needed (skips slow delays on reused pages!)
        has_pref_filters = bool(req_diet or req_rating or req_free_deliv or req_fast_deliv or req_sort)
        if not reused_live_page:
            dm_fg = self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += dm_fg.cli_commands

        if has_pref_filters and not (plat == "zomato" and "/order" in (obs.url or "").lower()):
            filter_js = _build_apply_food_filters_js(
                dietary=req_diet,
                min_rating=req_rating,
                max_budget=budget,
                free_delivery=req_free_deliv,
                fast_delivery=req_fast_deliv,
                sort_by=req_sort,
            )
            filter_report = _eval_js_dict(self.client, filter_js, task=task, engine=self.engine)
            if not filter_report.get("available_filters") and not url and not reused_live_page:
                time.sleep(0.9)
                filter_report = _eval_js_dict(self.client, filter_js, task=task, engine=self.engine)
            task.extracted_data["website_filters"] = filter_report
            if filter_report.get("applied_filters"):
                time.sleep(1.1)
                task.note_step(
                    "Applied website filter(s): "
                    + ", ".join(f"{f['label']} (verified={f['verified']})" for f in filter_report["applied_filters"])
                )
        else:
            task.extracted_data["website_filters"] = {"available_filters": [], "applied_filters": []}

        # Fast-path extract first; only scroll if cards aren't loaded yet or browsing comparison
        if not reused_live_page and not (plat == "zomato" and "/order" in (obs.url or "").lower()):
            sc_fg = self.engine.interactions.scroll_verified(direction="down", px=550, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += sc_fg.cli_commands
            task.extracted_data["results_scroll"] = {
                "verified": sc_fg.verified,
                "delta": (sc_fg.postcondition or {}).get("delta", 0),
            }

        items_found = _extract_js_list(self.client, _EXTRACT_FOOD_JS, task=task, engine=self.engine)
        if not items_found and not self.engine.is_cancelled():
            time.sleep(1.6)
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
        if filtered and not self._is_local_fixture_url(obs.url or target_url):
            self._last_search_cache = {
                "platform": plat,
                "query": clean_q,
                "page_url": obs.url or target_url,
                "options": filtered[:12],
                "ts": time.monotonic(),
            }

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
            out["message"] = (
                "[SEARCH RESULTS ONLY — NOTHING HAS BEEN ADDED TO CART YET; DO NOT CLAIM AN ITEM WAS ADDED TO CART. "
                "Briefly read the top options and ask Boss which exact item to add.]\n"
                + summary
            )
            return out

        # Ambiguity-safe item/restaurant selection: NEVER blindly pick items[0] when multiple options match!
        def _norm_food_str(s: str) -> str:
            t = re.sub(r"\bbiriyani\b", "biryani", (s or "").strip().lower())
            t = re.sub(r"—\s*₹.*$", "", t)
            t = re.sub(r"(?:--|\s+)\(\s*[\d.,kKmM+]+\s*\)", " ", t)
            t = re.sub(r"\[[^\]]+\]", " ", t)
            t = re.sub(r"\b\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litre|pcs|pack|packs)\b", " ", t)
            t = re.sub(r"[^a-z0-9\s]+", " ", t)
            return re.sub(r"\s+", " ", t).strip()

        def _extract_unit_tok(s: str) -> str:
            if not s:
                return ""
            m_br = re.search(r"\[\s*([^\]]+)\s*\]", s)
            src_u = m_br.group(1) if m_br else s
            m_u = re.search(r"\b(\d+(?:\.\d+)?)\s*(kg|g|gm|gms|ml|l|ltr|litre|pcs|pack|packs)\b", src_u, re.I)
            if not m_u:
                return ""
            unit_norm = m_u.group(2).lower()
            if unit_norm in ("gm", "gms"):
                unit_norm = "g"
            elif unit_norm in ("ltr", "litre"):
                unit_norm = "l"
            elif unit_norm == "packs":
                unit_norm = "pack"
            return f"{m_u.group(1)}{unit_norm}"

        def _unit_matches(want_u: str, opt: dict[str, Any]) -> bool:
            if not want_u:
                return False
            hay_u = f"{opt.get('unit_size') or ''} {opt.get('name') or ''} {opt.get('snippet') or ''}".lower()
            for mu in re.finditer(r"\b(\d+(?:\.\d+)?)\s*(kg|g|gm|gms|ml|l|ltr|litre|pcs|pack|packs)\b", hay_u, re.I):
                u2 = mu.group(2).lower()
                if u2 in ("gm", "gms"):
                    u2 = "g"
                elif u2 in ("ltr", "litre"):
                    u2 = "l"
                elif u2 == "packs":
                    u2 = "pack"
                if f"{mu.group(1)}{u2}" == want_u:
                    return True
            return False

        # Extract optional pack/unit size (e.g. '[103.6 g]' or '450 ml') and price hint ('₹30') BEFORE stripping brackets!
        want_unit = _extract_unit_tok(item) or _extract_unit_tok(query) or _extract_unit_tok(user_request)
        _m_pr_hint = re.search(r"(?:₹|rs\.?)\s*(\d+(?:\.\d{1,2})?)", f"{item} {user_request}", re.I)
        want_price_hint = float(_m_pr_hint.group(1)) if _m_pr_hint else None
        # Also extract restaurant hint when Gemini passes "Chicken Biryani from Ss Hyderabad Biryani" in query/goal
        _m_from_rest = re.search(r"\bfrom\s+['\"]?([A-Za-z0-9][A-Za-z0-9\s&'.-]{2,42})['\"]?(?:\s+(?:to\s+cart|on\s+|and\s+|$))", f"{query} {user_request}", re.I)
        from_rest_hint = _norm_food_str(_m_from_rest.group(1)) if _m_from_rest else ""
        if from_rest_hint in ("swiggy", "zomato", "blinkit", "zepto", "cart"):
            from_rest_hint = ""

        # On a Zomato restaurant /order menu page, if `item` is the restaurant's own name (e.g. 'SS Hyderabad Biryani'),
        # match the requested dish (`clean_q`, e.g. 'chicken biryani') from that restaurant's menu!
        if plat == "zomato" and "/order" in (obs.url or "").lower() and item and clean_q:
            it_chk = _norm_food_str(item)
            rest_names = {_norm_food_str(o.get("restaurant", "")) for o in filtered if o.get("restaurant")}
            if any(rn and (it_chk in rn or rn in it_chk or _token_overlap_score(it_chk, rn) >= 0.7) for rn in rest_names):
                item = clean_q

        def _narrow_by_unit_or_price(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if len(cands) <= 1:
                return cands
            if want_unit:
                u_hits = [o for o in cands if _unit_matches(want_unit, o)]
                if u_hits:
                    cands = u_hits
            if len(cands) > 1 and want_price_hint is not None:
                p_hits = [o for o in cands if o.get("price_num") is not None and abs(float(o["price_num"]) - want_price_hint) <= 1.0]
                if p_hits:
                    cands = p_hits
            if len(cands) > 1 and from_rest_hint:
                r_hits = [
                    o for o in cands
                    if o.get("restaurant") and (
                        from_rest_hint in _norm_food_str(o["restaurant"])
                        or _norm_food_str(o["restaurant"]) in from_rest_hint
                        or _token_overlap_score(from_rest_hint, _norm_food_str(o["restaurant"])) >= 0.65
                    )
                ]
                if r_hits:
                    cands = r_hits
            return cands

        pick: Optional[dict[str, Any]] = None
        ambiguous_opts: list[dict[str, Any]] = []
        if item:
            # Handle explicit "Dish @ Restaurant" picks cleanly (exact format shown in our own options list!)
            if "@" in item:
                raw_dish, raw_rest = item.split("@", 1)
                want_dish = _norm_food_str(raw_dish)
                want_rest = _norm_food_str(raw_rest)

                def _rest_matches(o_rest: str) -> bool:
                    rn = _norm_food_str(o_rest)
                    if not want_rest or not rn:
                        return False
                    return (
                        want_rest == rn
                        or want_rest in rn
                        or rn in want_rest
                        or _token_overlap_score(want_rest, rn) >= 0.65
                    )

                def _dish_matches(o_name: str, *, exact_only: bool = False) -> bool:
                    dn = _norm_food_str(o_name)
                    if not want_dish or not dn:
                        return False
                    if exact_only:
                        return dn == want_dish
                    return (
                        dn == want_dish
                        or want_dish in dn
                        or dn in want_dish
                        or _token_overlap_score(want_dish, dn) >= 0.65
                    )

                pair_exact = _narrow_by_unit_or_price([o for o in filtered if _dish_matches(o["name"], exact_only=True) and _rest_matches(o.get("restaurant", ""))])
                if pair_exact:
                    pick = pair_exact[0]
                else:
                    pair_fuzzy = _narrow_by_unit_or_price([o for o in filtered if _dish_matches(o["name"], exact_only=False) and _rest_matches(o.get("restaurant", ""))])
                    if len(pair_fuzzy) == 1:
                        pick = pair_fuzzy[0]
                    elif len(pair_fuzzy) > 1:
                        pick = sorted(pair_fuzzy, key=lambda o: (len(_norm_food_str(o["name"])), o.get("price_num") or 9999))[0]

            if pick is None:
                it_low = _norm_food_str(item)
                # Tier 1: Exact normalized title / title+restaurant match
                exact = _narrow_by_unit_or_price([
                    o for o in filtered
                    if _norm_food_str(o["name"]) == it_low
                    or _norm_food_str(f"{o['name']} {o.get('restaurant', '')}") == it_low
                    or _norm_food_str(f"{o.get('restaurant', '')} {o['name']}") == it_low
                ])
                if len(exact) == 1:
                    pick = exact[0]
                elif len(exact) > 1 and (want_unit or want_price_hint is not None):
                    pick = exact[0]
                else:
                    # Tier 2: Strict verbatim substring match BEFORE fuzzy token overlap!
                    # Prevents 'ACT II Ready To Eat Popcorn | Butter Flavour' from colliding with 'Cheese Burst' or 'Sour Cream'
                    substr_hits = _narrow_by_unit_or_price([
                        o for o in filtered
                        if it_low and (
                            it_low in _norm_food_str(o["name"])
                            or _norm_food_str(o["name"]) in it_low
                            or it_low in _norm_food_str(f"{o['name']} {o.get('restaurant', '')}")
                            or it_low in _norm_food_str(f"{o.get('restaurant', '')} {o['name']}")
                        )
                    ])
                    if len(substr_hits) == 1:
                        pick = substr_hits[0]
                    elif len(substr_hits) > 1:
                        uniq_rests_s = {_norm_food_str(m.get("restaurant", "")) for m in substr_hits if m.get("restaurant")}
                        if len(uniq_rests_s) == 1 and clean_q:
                            q_norm = _norm_food_str(clean_q)
                            q_hits = [m for m in substr_hits if q_norm in _norm_food_str(m["name"])]
                            pick = sorted(q_hits or substr_hits, key=lambda o: (len(_norm_food_str(o["name"])), o.get("price_num") or 9999))[0]
                        elif want_unit and all(_unit_matches(want_unit, m) for m in substr_hits):
                            pick = substr_hits[0]
                        elif re.search(r"\b(?:random(?:a|-a|\s+ma)?|any\s+one|pick\s+any|choose\s+any|whichever|edhavadhu\s+onnu)\b", user_request or "", re.I):
                            pick = sorted(substr_hits, key=lambda o: (-(o.get("rating_num") or 0.0), o.get("price_num") or 9999))[0]
                        else:
                            ambiguous_opts = substr_hits[:6]
                    else:
                        # Tier 3: Fuzzy token-overlap / restaurant-only fallback
                        matches = _narrow_by_unit_or_price([
                            o for o in filtered
                            if (it_low and (
                                it_low in _norm_food_str(o.get("restaurant", ""))
                                or _token_overlap_score(it_low, _norm_food_str(o["name"])) >= 0.72
                                or _token_overlap_score(it_low, _norm_food_str(f"{o['name']} {o.get('restaurant', '')}")) >= 0.72
                                or (o.get("restaurant") and _token_overlap_score(it_low, _norm_food_str(o.get("restaurant", ""))) >= 0.75)
                            ))
                        ])
                        if len(matches) == 1:
                            pick = matches[0]
                        elif len(matches) > 1:
                            uniq_rests = {_norm_food_str(m.get("restaurant", "")) for m in matches if m.get("restaurant")}
                            if len(uniq_rests) == 1 and clean_q:
                                q_norm = _norm_food_str(clean_q)
                                q_hits = [m for m in matches if q_norm in _norm_food_str(m["name"])]
                                pick = sorted(q_hits or matches, key=lambda o: (len(_norm_food_str(o["name"])), o.get("price_num") or 9999))[0]
                            elif want_unit and all(_unit_matches(want_unit, m) for m in matches):
                                pick = matches[0]
                            elif re.search(r"\b(?:random(?:a|-a|\s+ma)?|any\s+one|pick\s+any|choose\s+any|whichever|edhavadhu\s+onnu)\b", user_request or "", re.I):
                                pick = sorted(matches, key=lambda o: (-(o.get("rating_num") or 0.0), o.get("price_num") or 9999))[0]
                            else:
                                ambiguous_opts = matches[:6]
                        else:
                            ambiguous_opts = filtered[:6]
        elif len(filtered) == 1:
            pick = filtered[0]
        elif filtered and re.search(r"\b(?:random(?:a|-a|\s+ma)?|any\s+one|pick\s+any|choose\s+any|whichever|edhavadhu\s+onnu)\b", user_request or "", re.I):
            pick = sorted(filtered, key=lambda o: (-(o.get("rating_num") or 0.0), o.get("price_num") or 9999))[0]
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
                f"[NOT ADDED TO CART YET — DO NOT SAY IT WAS ADDED; ASK BOSS TO PICK ONE] Multiple {category} options match on {plat_name}:\n" + "\n".join(opts_text) + "\nWhich exact item should I add to your cart?",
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

        # Zomato restaurant-card -> open restaurant /order menu page and match exact dish before cart add!
        if plat == "zomato" and not pick.get("has_add_button") and "/order" in str(pick.get("url") or "").lower():
            rest_name = pick["name"]
            menu_dishes, obs_menu = self._open_zomato_restaurant_and_extract_menu(
                task=task,
                sess=sess,
                rest_url=str(pick["url"]),
                dish_query=clean_q,
                headed=headed,
            )
            obs = obs_menu
            task.extracted_data["zomato_restaurant"] = rest_name
            task.extracted_data["zomato_menu_count"] = len(menu_dishes)
            if menu_dishes:
                q_low = clean_q.lower()
                exact_d = [d for d in menu_dishes if d["name"].lower() == q_low]
                if len(exact_d) == 1:
                    pick = exact_d[0]
                else:
                    matched_d = [
                        d for d in menu_dishes
                        if q_low in d["name"].lower() or _token_overlap_score(q_low, d["name"]) >= 0.65
                    ]
                    if len(matched_d) == 1:
                        pick = matched_d[0]
                    elif len(matched_d) > 1:
                        # Prefer shortest exact-ish dish name (e.g. 'Chicken Biryani' over combos) if exact substring match exists
                        pick = sorted(matched_d, key=lambda d: (len(d["name"]), d.get("price_num") or 9999))[0]
                    else:
                        d_opts = [f"{i+1}. {d['name']} — {d.get('price') or 'see menu'}" for i, d in enumerate(menu_dishes[:6])]
                        return self.engine.request_user_input(
                            task,
                            "food_grocery_selection",
                            f"Opened {rest_name} on Zomato. Which dish should I add to your cart?\n" + "\n".join(d_opts),
                            missing_fields=["selected_product"],
                            resume_cb=lambda u: self.run(
                                query=clean_q, platform=plat,
                                item=str((u or {}).get("selected_product") or (u or {}).get("item") or ""),
                                quantity=int((u or {}).get("quantity") or req_qty),
                                max_budget=budget, min_rating=req_rating, dietary=req_diet,
                                location=parsed["location"], sort_by=req_sort,
                                prepare_order=True, proceed_to_payment=proceed_to_payment,
                                url=str(pick["url"]), headed=headed,
                                user_request=user_request, _existing_task=task,
                            ),
                        )

        # Universal 4-app Pre-Cart Login Check on live food/grocery sites (NEVER on local mock fixtures):
        # Opens real visible Login window + speaks clear Tamil/English prompt + auto-resumes after 'login done'!
        is_local_mock = self._is_local_fixture_url(obs.url or target_url)
        if not is_local_mock:
            lg_pre = self._check_food_logged_out(task, plat)
            if lg_pre.get("logged_out"):
                _pick_resume = (
                    f"{pick['name']} @ {pick['restaurant']}"
                    if (pick.get("restaurant") and plat != "zomato")
                    else pick["name"]
                )
                return self._open_food_login_and_pause(
                    task=task,
                    plat=plat,
                    plat_name=plat_name,
                    target_url=obs.url or target_url,
                    stage=f"{plat}_pre_cart_login",
                    state_payload={
                        "query": clean_q, "platform": plat, "item": _pick_resume, "quantity": req_qty,
                        "max_budget": budget, "min_rating": req_rating, "dietary": req_diet,
                        "location": parsed["location"], "sort_by": req_sort, "prepare_order": True,
                    },
                    resume_cb=lambda cp, u: self.run(
                        query=clean_q, platform=plat,
                        item=str((u or {}).get("selected_product") or (u or {}).get("item") or _pick_resume),
                        quantity=int((u or {}).get("quantity") or req_qty),
                        max_budget=budget, min_rating=req_rating, dietary=req_diet,
                        location=parsed["location"], sort_by=req_sort,
                        prepare_order=True, proceed_to_payment=proceed_to_payment,
                        url=cp.target_url, headed=headed,
                        user_request=user_request, _existing_task=task,
                    ),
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

            time.sleep(0.50)
            # Objectively verify ACTUAL DOM cart contents & quantity — NEVER trust click alone!
            cart_info, match = self._inspect_and_verify_food_cart(
                task=task,
                sess=sess,
                expected_name=pick_name,
                expected_qty=req_qty,
            )

            # One safe recovery retry ONLY if item did not appear in cart at all (never re-add when item is already present!)
            if not match["item_found"]:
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
                "login_required_for_checkout": bool(cart_info.get("login_required")),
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
            want_addr_flow = (
                (not is_local_mock)
                and (proceed_to_payment is not False)
                and (not cart_info.get("login_required"))
            )
            if want_addr_flow:
                task.note_step(
                    f"Verified {plat_name} cart: '{pick_name[:45]}' qty={match.get('actual_qty')} "
                    f"(total={cart_info.get('grand_total') or cart_info.get('subtotal') or est_total_str}). Checking delivery address..."
                )
                return self.handle_food_checkout_address(
                    platform=plat,
                    keep_address=False,
                    proceed_to_payment=True,
                    headed=headed,
                    user_request=user_request,
                    _existing_task=task,
                )

            login_note = (
                f" {plat_name} shows 'Login to Proceed' — please log in directly in Chrome to confirm delivery address & payment."
                if cart_info.get("login_required")
                else " Stopped safely before checkout and payment — please review your delivery address and place the order directly in Chrome."
            )
            task.note_step(
                f"Verified {plat_name} cart: '{pick_name[:45]}' qty={match.get('actual_qty')} "
                f"(total={cart_info.get('grand_total') or cart_info.get('subtotal') or est_total_str}). Stopped before checkout/payment."
            )
            task.remaining_steps = ["User logs in / reviews cart, delivery address & completes checkout/payment directly in Chrome"]
            out_ok = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
            out_ok["message"] = (
                f"Verified in {plat_name} cart: {pick_name} (qty: {match.get('actual_qty')}, "
                f"delivery: {cart_info.get('delivery_charge') or pick.get('delivery_charge') or 'see cart'}, "
                f"total: {cart_info.get('grand_total') or cart_info.get('subtotal') or est_total_str})."
                + login_note
            )
            return out_ok

        # Streamlined live cart-add (matches Flipkart UX when user already logged in & explicitly asked to order);
        # local mock fixtures keep the explicit WAITING_FOR_USER_AUTHORIZATION gate unchanged!
        _explicit_random = bool(
            re.search(r"\b(?:random(?:a|-a|\s+ma)?|any\s+one|pick\s+any|choose\s+any|whichever|edhavadhu\s+onnu)\b", user_request or "", re.I)
        )
        if not is_local_mock and (item or _explicit_random):
            return _do_add_food_to_cart_verified()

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
        # Remember recent live search results & URLs so follow-up "okay order X" skips redundant reloads/searches!
        self._last_search_cache: dict[str, Any] = {}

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
        # Remember recent live search results & URLs so follow-up "okay order X" skips redundant reloads/searches!
        self._last_search_cache: dict[str, Any] = {}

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
