"""
Intelligent Search & Query Decision Classifier for ULTRON.

Classifies every incoming user query (Tamil, Tanglish, English, Hindi, Telugu)
into the 14 supported domain categories and decides:
- Whether real-time clock telemetry is needed
- Whether live web search is required
- Whether event-timeline verification (PAST/COMPLETED/ONGOING/UPCOMING/POSTPONED/CANCELLED) applies
- Whether the request is an offline personal-computer operation (no internet needed)
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Optional

from core.time_engine import get_ist_now, parse_flexible_date


CATEGORIES = (
    "Date and time",
    "Personal computer operations",
    "Latest news",
    "Upcoming events",
    "Completed events",
    "Government and politics",
    "Financial and economic updates",
    "Sports",
    "Technology",
    "Science",
    "Entertainment",
    "Current information",
    "Historical information",
    "General knowledge",
)


@dataclass
class QueryClassification:
    category: str
    needs_live_search: bool
    needs_clock: bool
    needs_event_timeline: bool
    is_offline_pc_task: bool
    recommended_mode: str          # 'datetime' | 'pc_action' | 'news' | 'event' | 'political' | 'price' | 'research' | 'search' | 'knowledge'
    cache_ttl_seconds: int
    temporal_hint: str             # 'past' | 'present' | 'future' | 'mixed' | 'timeless'
    mentioned_dates: list[str] = field(default_factory=list)
    region_hint: str = ""          # e.g. 'tamil nadu', 'india', 'international', 'nepal'


_MONTH_YEAR_RE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\s+(?:19|20)\d{2}\b",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-9]{2})\b")

_PC_OPS_KEYWORDS = (
    "open ", "launch ", "close ", "lock ", "unlock ", "shutdown", "restart",
    "volume", "mute", "unmute", "brightness", "screenshot", "whatsapp", "call ",
    "video call", "hang up", "cut the call", "send message", "gesture", "cursor",
    "desktop", "switch to tamil", "switch to english", "switch to hindi",
    "switch to telugu", "play music", "pause", "next track", "previous track",
    "timer", "alarm", "reminder", "clipboard", "wifi", "bluetooth",
    "திற", "மூடு", "லாக்", "அன்லாக்", "கால்", "மெசேஜ்", "பாடல்", "வால்யூம்",
    "खोलो", "बंद करो", "कॉल", "मैसेज", "pannu", "thira", "anuppu",
)

_DATETIME_KEYWORDS = (
    "what date", "today's date", "todays date", "current date", "what day",
    "weekday", "what time", "current time", "local time", "time in india",
    "ist time", "month and year", "which year", "which month", "leap year",
    "how many days", "countdown", "days until", "days left", "days ago",
    "தேதி", "நேரம்", "கிழமை", "மாதம்", "ஆண்டு", "இன்று என்ன நாள்", "எத்தனை மணி",
    "innaiku date", "ippo time", "enna kizhamai", "आज की तारीख", "समय", "कितने बजे",
)

_NEWS_KEYWORDS = (
    "latest news", "breaking news", "today's news", "todays news", "news today",
    "what happened", "headlines", "current affairs", "recent updates", "updates in",
    "happening in", "செய்தி", "செய்திகள்", "இன்றைய செய்தி", "என்ன நடந்தது", "நடப்பு",
    "news sollu", "taaza khabar", "aaj ki khabar", "ताज़ा खबर", "समाचार",
)

_POLITICS_KEYWORDS = (
    "chief minister", "prime minister", "president", "governor", "minister",
    "cabinet", "election", "parliament", "assembly", "mla", "mp ", "mps ",
    "cm of", "pm of", "government", "bill passed", "policy", "ordinance",
    "முதலமைச்சர்", "பிரதமர்", "ஜனாதிபதி", "ஆளுநர்", "அமைச்சர்", "தேர்தல்", "அரசு",
    "मुख्यमंत्री", "प्रधानमंत्री", "राष्ट्रपति", "सरकार",
)

_FINANCE_KEYWORDS = (
    "stock", "share price", "nifty", "sensex", "market", "rupee", "usd to inr",
    "exchange rate", "gold price", "silver price", "inflation", "gdp", "rbi",
    "repo rate", "bitcoin", "crypto", "budget", "price of", "cost of", "rate today",
    "பங்குச் சந்தை", "தங்கம் விலை", "விலை", "ரூபாய்", "शेयर बाजार", "सोने का भाव",
)

_SPORTS_KEYWORDS = (
    "cricket", "ipl", "world cup", "match", "score", "olympics", "football",
    "fifa", "chess", "tennis", "badminton", "f1", "formula 1", "tournament",
    "grands prix", "champion", "கிரிக்கெட்", "போட்டி", "உலகக் கோப்பை", "स्कोर",
)

_TECH_KEYWORDS = (
    "ai ", "artificial intelligence", "openai", "chatgpt", "gemini", "llm",
    "nvidia", "apple", "iphone", "android", "windows", "linux", "software",
    "chip", "semiconductor", "quantum", "cybersecurity", "spacecraft", "spacex",
    "isro", "launch", "processor", "gpu", "தொழில்நுட்பம்", "செயற்கை நுண்ணறிவு",
)

_SCIENCE_KEYWORDS = (
    "nasa", "isro", "climate", "discovery", "physics", "biology", "medicine",
    "vaccine", "research", "study", "planet", "asteroid", "eclipse", "nobel",
    "அறிவியல்", "விண்வெளி", "ஆய்வு", "ग्रहण", "विज्ञान",
)

_ENTERTAINMENT_KEYWORDS = (
    "movie", "film", "cinema", "actor", "actress", "box office", "oscar",
    "release date", "trailer", "song", "album", "ott", "netflix", "kollywood",
    "bollywood", "hollywood", "திரைப்படம்", "நடிகர்", "நடிகை", "படம்",
)

_EVENT_KEYWORDS = (
    "event", "summit", "conference", "election", "scheduled", "ceremony",
    "festival", "launch", "mission", "cup", "championship", "expo", "budget",
    "postponed", "cancelled", "canceled", "status of", "did ", "has ", "will ",
    "நிகழ்வு", "மாநாடு", "நடந்ததா", "நடைபெறுமா", "தள்ளிவைக்க", "ரத்து",
)

_CURRENT_TIME_WORDS = (
    "current", "currently", "now", "today", "latest", "recent", "this year",
    "right now", "present", "alive", "ceo of", "head of", "who is ", "who leads",
    "தற்போதைய", "இப்போது", "இன்று", "யார்", "तब", "वर्तमान", "अभी", "कौन है",
)


def _extract_region(q_lower: str) -> str:
    for region in ("tamil nadu", "tamilnadu", "தமிழ்நாடு", "chennai", "சென்னை"):
        if region in q_lower:
            return "tamil nadu"
    for region in ("nepal", "நேபாளம்", "नेपाल"):
        if region in q_lower:
            return "nepal"
    for region in ("india", "bharat", "இந்தியா", "भारत"):
        if region in q_lower:
            return "india"
    if any(w in q_lower for w in ("international", "world", "global", "உலக", "अंतरराष्ट्रीय")):
        return "international"
    return ""


def _extract_dates_and_temporal(text: str) -> tuple[list[str], str]:
    now_ist = get_ist_now().date()
    mentioned: list[str] = []
    relations: set[str] = set()

    for m in _ISO_DATE_RE.findall(text):
        mentioned.append(m)
        dt = parse_flexible_date(m)
        if dt:
            d = dt.date()
            relations.add("past" if d < now_ist else ("future" if d > now_ist else "present"))

    for m in _MONTH_YEAR_RE.findall(text):
        mentioned.append(m)
        dt = parse_flexible_date(m)
        if dt:
            # Month+Year comparison: if (year, month) < current (year, month) -> definitely past!
            ym_tgt = (dt.year, dt.month)
            ym_now = (now_ist.year, now_ist.month)
            if ym_tgt < ym_now:
                relations.add("past")
            elif ym_tgt > ym_now:
                relations.add("future")
            else:
                relations.add("present")

    for y_str in _YEAR_RE.findall(text):
        if any(y_str in md for md in mentioned):
            continue
        y = int(y_str)
        mentioned.append(y_str)
        if y < now_ist.year:
            relations.add("past")
        elif y > now_ist.year:
            relations.add("future")
        else:
            relations.add("present")

    if not relations:
        return mentioned, "timeless"
    if len(relations) > 1:
        return mentioned, "mixed"
    return mentioned, next(iter(relations))


def classify_query(query: str) -> QueryClassification:
    """Classify user query into one of 14 categories and decide search/clock/timeline needs."""
    q = (query or "").strip()
    q_l = f" {q.lower()} "
    mentioned_dates, temporal = _extract_dates_and_temporal(q)
    region = _extract_region(q_l)

    # 1. Date & time queries (strictly local + independent time verification, not general news)
    if any(k in q_l for k in _DATETIME_KEYWORDS) and not any(k in q_l for k in ("news", "release", "election", "match", "price", "event")):
        return QueryClassification(
            category="Date and time",
            needs_live_search=False,
            needs_clock=True,
            needs_event_timeline=False,
            is_offline_pc_task=True,
            recommended_mode="datetime",
            cache_ttl_seconds=0,
            temporal_hint="present",
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # 2. Personal computer operations (never search the internet needlessly)
    is_question = q.endswith("?") or any(q_l.strip().startswith(w) for w in ("who ", "what ", "when ", "where ", "why ", "how ", "is ", "did ", "will "))
    if any(k in q_l for k in _PC_OPS_KEYWORDS) and not is_question and not any(k in q_l for k in _NEWS_KEYWORDS):
        return QueryClassification(
            category="Personal computer operations",
            needs_live_search=False,
            needs_clock=False,
            needs_event_timeline=False,
            is_offline_pc_task=True,
            recommended_mode="pc_action",
            cache_ttl_seconds=0,
            temporal_hint="present",
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    has_event_word = any(k in q_l for k in _EVENT_KEYWORDS)
    has_current_word = any(k in q_l for k in _CURRENT_TIME_WORDS)

    # 3. Latest news
    if any(k in q_l for k in _NEWS_KEYWORDS):
        return QueryClassification(
            category="Latest news",
            needs_live_search=True,
            needs_clock=True,
            needs_event_timeline=False,
            is_offline_pc_task=False,
            recommended_mode="news",
            cache_ttl_seconds=180,
            temporal_hint="present",
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # 4. Event Timeline: explicit past/present/future date + event/status cues
    if temporal == "future" or ("upcoming" in q_l or "scheduled for" in q_l and temporal != "past"):
        if temporal == "future":
            return QueryClassification(
                category="Upcoming events",
                needs_live_search=True,
                needs_clock=True,
                needs_event_timeline=True,
                is_offline_pc_task=False,
                recommended_mode="event",
                cache_ttl_seconds=1800,
                temporal_hint="future",
                mentioned_dates=mentioned_dates,
                region_hint=region,
            )

    is_past_question = any(q_l.strip().startswith(p) for p in ("when did ", "in which year did ", "who invented ", "who discovered "))
    if is_past_question and not has_current_word and temporal != "future":
        return QueryClassification(
            category="Completed events",
            needs_live_search=True,
            needs_clock=False,
            needs_event_timeline=True,
            is_offline_pc_task=False,
            recommended_mode="research",
            cache_ttl_seconds=86400,
            temporal_hint="past",
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    if (has_event_word and mentioned_dates) or any(w in q_l for w in ("status of", "did ", "postponed", "cancelled", "scheduled for", "occurred", "happen in")):
        if temporal == "future":
            cat = "Upcoming events"
        elif temporal == "past":
            cat = "Completed events"
        else:
            cat = "Current information"
        return QueryClassification(
            category=cat,
            needs_live_search=True,
            needs_clock=True,
            needs_event_timeline=True,
            is_offline_pc_task=False,
            recommended_mode="event",
            cache_ttl_seconds=900,
            temporal_hint=temporal,
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # 5. Government and politics
    if any(k in q_l for k in _POLITICS_KEYWORDS):
        return QueryClassification(
            category="Government and politics",
            needs_live_search=True,
            needs_clock=True,
            needs_event_timeline=has_event_word or bool(mentioned_dates),
            is_offline_pc_task=False,
            recommended_mode="political",
            cache_ttl_seconds=900,
            temporal_hint="present" if has_current_word or not temporal else temporal,
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # 6. Financial and economic updates
    if any(k in q_l for k in _FINANCE_KEYWORDS):
        return QueryClassification(
            category="Financial and economic updates",
            needs_live_search=True,
            needs_clock=True,
            needs_event_timeline=False,
            is_offline_pc_task=False,
            recommended_mode="price" if ("price" in q_l or "cost" in q_l or "விலை" in q_l) else "search",
            cache_ttl_seconds=180,
            temporal_hint="present",
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # 7. Domain categories (Sports, Tech, Science, Entertainment)
    if any(k in q_l for k in _SPORTS_KEYWORDS):
        return QueryClassification(
            category="Sports",
            needs_live_search=True,
            needs_clock=True,
            needs_event_timeline=has_event_word or bool(mentioned_dates),
            is_offline_pc_task=False,
            recommended_mode="event" if (has_event_word or mentioned_dates) else "news",
            cache_ttl_seconds=300,
            temporal_hint=temporal,
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    if any(k in q_l for k in _TECH_KEYWORDS):
        needs_web = has_current_word or bool(mentioned_dates) or any(w in q_l for w in ("latest", "new", "update", "release", "ceo", "version", "model"))
        return QueryClassification(
            category="Technology",
            needs_live_search=needs_web or True,
            needs_clock=needs_web,
            needs_event_timeline=bool(mentioned_dates),
            is_offline_pc_task=False,
            recommended_mode="search",
            cache_ttl_seconds=900,
            temporal_hint=temporal,
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    if any(k in q_l for k in _SCIENCE_KEYWORDS):
        needs_web = has_current_word or bool(mentioned_dates) or any(w in q_l for w in ("latest", "mission", "discovery", "launch"))
        return QueryClassification(
            category="Science",
            needs_live_search=needs_web,
            needs_clock=needs_web,
            needs_event_timeline=bool(mentioned_dates),
            is_offline_pc_task=False,
            recommended_mode="research" if needs_web else "knowledge",
            cache_ttl_seconds=3600,
            temporal_hint=temporal,
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    if any(k in q_l for k in _ENTERTAINMENT_KEYWORDS):
        return QueryClassification(
            category="Entertainment",
            needs_live_search=True,
            needs_clock=True,
            needs_event_timeline=bool(mentioned_dates) or "release" in q_l,
            is_offline_pc_task=False,
            recommended_mode="search",
            cache_ttl_seconds=900,
            temporal_hint=temporal,
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # 8. Historical information / Completed historical events ("when did...", old dates < 2024)
    is_past_question = any(q_l.strip().startswith(p) for p in ("when did ", "in which year did ", "who invented ", "who discovered "))
    if (
        (temporal == "past" and mentioned_dates and all(re.match(r"^(1\d{3}|20[012][0-4])", d) for d in mentioned_dates))
        or is_past_question
        or any(w in q_l for w in ("history of", "historical", "ancient", "independence", "world war", "dynasty", "empire", "invented", "discovered in", "chandrayaan-3", "apollo 11", "வரலாறு", "சுதந்திர"))
    ) and not has_current_word:
        return QueryClassification(
            category="Completed events" if (has_event_word or is_past_question or "land" in q_l) else "Historical information",
            needs_live_search=True,
            needs_clock=False,
            needs_event_timeline=has_event_word or is_past_question or "completed" in q_l,
            is_offline_pc_task=False,
            recommended_mode="research",
            cache_ttl_seconds=86400,
            temporal_hint="past",
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # 9. Current information vs General knowledge
    if has_current_word or mentioned_dates or region:
        return QueryClassification(
            category="Current information",
            needs_live_search=True,
            needs_clock=True,
            needs_event_timeline=bool(mentioned_dates),
            is_offline_pc_task=False,
            recommended_mode="search",
            cache_ttl_seconds=600,
            temporal_hint=temporal if temporal != "timeless" else "present",
            mentioned_dates=mentioned_dates,
            region_hint=region,
        )

    # Stable general knowledge ("what is photosynthesis", "explain recursion", etc.)
    stable_gk = any(q_l.strip().startswith(p) for p in ("define ", "explain ", "what does ", "meaning of ", "how does ", "why is the sky", "what is photosynthesis"))
    return QueryClassification(
        category="General knowledge",
        needs_live_search=not stable_gk,
        needs_clock=False,
        needs_event_timeline=False,
        is_offline_pc_task=False,
        recommended_mode="knowledge" if stable_gk else "search",
        cache_ttl_seconds=3600,
        temporal_hint="timeless",
        mentioned_dates=mentioned_dates,
        region_hint=region,
    )
