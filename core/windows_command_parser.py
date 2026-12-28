"""
core/windows_command_parser.py — Natural Tamil, Tanglish & English Windows Command Parser.

Maps everyday app, browser/tab, file-manager, Notepad, and Recycle Bin commands
to structured (tool_name, parameters) calls without letting an LLM confuse
folder names with app names or silently drop Tamil/Tanglish suffixes.

IMPORTANT:
  - Never intercepts WhatsApp messaging commands (those strictly belong to
    core/message_extractor.py).
  - Returns None whenever a command is ambiguous, incomplete, or conversational
    so ULTRON falls back gracefully instead of guessing.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from core.message_extractor import is_whatsapp_message_intent

_KNOWN_LOCATIONS: dict[str, str] = {
    "desktop": "desktop",
    "desk": "desktop",
    "downloads": "downloads",
    "download": "downloads",
    "documents": "documents",
    "document": "documents",
    "docs": "documents",
    "pictures": "pictures",
    "picture": "pictures",
    "photos": "pictures",
    "images": "pictures",
    "videos": "videos",
    "video": "videos",
    "music": "music",
    "recycle bin": "recycle bin",
    "trash": "recycle bin",
    "home": "home",
}

# Canonical app phrases ordered longest-first so "whatsapp web" beats "whatsapp"
_APP_PHRASES: list[tuple[str, str]] = [
    ("visual studio code", "vscode"),
    ("microsoft store", "microsoft store"),
    ("whatsapp web", "whatsapp web"),
    ("web whatsapp", "whatsapp web"),
    ("whatsapp desktop", "whatsapp"),
    ("google chrome", "chrome"),
    ("windows explorer", "file explorer"),
    ("file explorer", "file explorer"),
    ("file manager", "file explorer"),
    ("task manager", "task manager"),
    ("windows terminal", "terminal"),
    ("command prompt", "cmd"),
    ("recycle bin", "recycle bin"),
    ("ms store", "microsoft store"),
    ("windows store", "microsoft store"),
    ("vs code", "vscode"),
    ("note pad", "notepad"),
    ("chat gpt", "chatgpt"),
    ("github desktop", "github desktop"),
    ("microsoft edge", "edge"),
    ("ms edge", "edge"),
    ("my computer", "file explorer"),
    ("this pc", "file explorer"),
    ("whatsapp", "whatsapp"),
    ("chrome", "chrome"),
    ("youtube", "youtube"),
    ("gmail", "gmail"),
    ("chatgpt", "chatgpt"),
    ("instagram", "instagram"),
    ("insta", "instagram"),
    ("facebook", "facebook"),
    ("twitter", "twitter"),
    ("linkedin", "linkedin"),
    ("reddit", "reddit"),
    ("netflix", "netflix"),
    ("amazon", "amazon"),
    ("flipkart", "flipkart"),
    ("canva", "canva"),
    ("claude", "claude"),
    ("gemini", "gemini"),
    ("google maps", "google maps"),
    ("google drive", "google drive"),
    ("google docs", "google docs"),
    ("google calendar", "google calendar"),
    ("google meet", "google meet"),
    ("pinterest", "pinterest"),
    ("twitch", "twitch"),
    ("wikipedia", "wikipedia"),
    ("stackoverflow", "stackoverflow"),
    ("notepad", "notepad"),
    ("vscode", "vscode"),
    ("explorer", "file explorer"),
    ("calculator", "calculator"),
    ("settings", "settings"),
    ("store", "microsoft store"),
    ("edge", "edge"),
    ("firefox", "firefox"),
    ("brave", "brave"),
    ("opera", "opera"),
    ("spotify", "spotify"),
    ("telegram", "telegram"),
    ("discord", "discord"),
    ("slack", "slack"),
    ("zoom", "zoom"),
    ("teams", "teams"),
    ("vlc", "vlc"),
    ("terminal", "terminal"),
    ("powershell", "powershell"),
    ("cmd", "cmd"),
    ("paint", "paint"),
    ("word", "word"),
    ("excel", "excel"),
    ("powerpoint", "powerpoint"),
    ("notion", "notion"),
    ("obsidian", "obsidian"),
    ("steam", "steam"),
    ("postman", "postman"),
    ("figma", "figma"),
    ("blender", "blender"),
    ("github", "github"),
    ("google", "google"),
]

# Tamil/Tanglish app & verb aliases normalized before matching
_TAMIL_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("வாட்ஸ்அப் வெப்", "whatsapp web"),
    ("வாட்ஸ்அப்", "whatsapp"),
    ("குரோம்", "chrome"),
    ("க்ரோம்", "chrome"),
    ("நோட்பேட்", "notepad"),
    ("பைல் மேனேஜர்", "file explorer"),
    ("ஃபைல் மேனேஜர்", "file explorer"),
    ("விஎஸ் கோட்", "vs code"),
    ("யூடியூப்", "youtube"),
    ("ஜிமெயில்", "gmail"),
    ("டெஸ்க்டாப்", "desktop"),
    ("டவுன்லோட்ஸ்", "downloads"),
    ("டாக்குமெண்ட்ஸ்", "documents"),
    ("பிக்சர்ஸ்", "pictures"),
    ("ஓபன் பண்ணு", "open"),
    ("திற", "open"),
    ("க்ளோஸ் பண்ணு", "close"),
    ("மூடு", "close"),
    ("சேவ் பண்ணு", "save"),
    ("கிரியேட் பண்ணு", "create"),
    ("எல்லா டேப்ஸையும்", "all tabs"),
    ("எல்லா டேப்களையும்", "all tabs"),
    ("எல்லா டேபும்", "all tabs"),
)


@dataclass
class ParsedWindowsCommand:
    tool: str
    params: dict = field(default_factory=dict)
    category: str = ""
    confidence: float = 0.9
    raw: str = ""


class _RecentCommandGuard:
    """Prevents duplicate rapid execution of the exact same desktop command."""
    def __init__(self, window_s: float = 1.8) -> None:
        self._window_s = window_s
        self._lock = threading.Lock()
        self._last_key = ""
        self._last_ts = 0.0

    def allow(self, cmd: ParsedWindowsCommand) -> bool:
        key = f"{cmd.tool}:{sorted(cmd.params.items())}"
        now = time.time()
        with self._lock:
            if key == self._last_key and (now - self._last_ts) < self._window_s:
                return False
            self._last_key = key
            self._last_ts = now
            return True


_DUP_GUARD = _RecentCommandGuard()


def should_execute_windows_command(cmd: ParsedWindowsCommand) -> bool:
    return _DUP_GUARD.allow(cmd)


def _normalize_text(text: str) -> str:
    s = (text or "").strip()
    for ta, en in _TAMIL_REPLACEMENTS:
        s = s.replace(ta, f" {en} ")
    s = re.sub(r"[“”\"']", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Strip trailing wake-word/punctuation noise
    s = re.sub(r"^(?:ultron|hey ultron|ok ultron)[,\s]+", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"[.!?,]+$", "", s).strip()
    return s


def _strip_tamil_case_suffix(word: str) -> str:
    """Strip common Tanglish case suffixes: -la, -a, -ku, -oda, -nu, -um."""
    return re.sub(r"-(?:la|lo|le|a|ku|kku|oda|nu|nnu|um|irukkura)$", "", word, flags=re.IGNORECASE).strip()


def _detect_location(text_low: str) -> str:
    # Match "on desktop", "in downloads", "desktop-la", "downloads la"
    for loc_key, canonical in sorted(_KNOWN_LOCATIONS.items(), key=lambda kv: len(kv[0]), reverse=True):
        if re.search(rf"\b{re.escape(loc_key)}(?:[-\s]*(?:la|lo|le|folder))?\b", text_low):
            return canonical
    return ""


def _detect_app_phrase(text_low: str) -> str:
    for phrase, canonical in _APP_PHRASES:
        if re.search(rf"\b{re.escape(phrase)}(?:[-\s]*(?:a|la|app|browser))?\b", text_low):
            return canonical
    return ""


def parse_windows_command(raw_text: str) -> Optional[ParsedWindowsCommand]:
    """Parse a natural Tamil/Tanglish/English Windows control command.

    Returns None when:
      - text is empty or conversational
      - text is a WhatsApp *message* command (handled strictly by message_extractor)
      - command is ambiguous/incomplete
    """
    if not raw_text or not raw_text.strip():
        return None

    # NEVER intercept WhatsApp message-sending commands!
    if is_whatsapp_message_intent(raw_text):
        return None

    norm = _normalize_text(raw_text)
    low = norm.lower()
    if not low:
        return None

    # ── 0A. Intelligent MCP & Universal Application Router (Phases 12 & 13) ──
    try:
        from core.intelligent_router import route_intelligent_command
        routed = route_intelligent_command(raw_text)
        if routed is not None:
            return ParsedWindowsCommand(
                tool=routed.tool,
                params=routed.params,
                category=routed.category,
                raw=raw_text,
            )
    except Exception:
        pass

    # ── 0. PHASE 7: Dedicated Read-Only Screen Reading (NEVER clicks/types/searches!) ──
    if re.search(
        r"(?:\b(?:read\s+(?:my\s+|the\s+)?screen|what(?:'s|\s+is)\s+on\s+(?:my\s+|the\s+)?screen|"
        r"tell\s+me\s+what(?:\s+is|'s)\s+(?:displayed|visible|on\s+(?:my\s+)?screen)|"
        r"explain\s+what(?:\s+is|'s)\s+(?:visible|displayed|on\s+(?:my\s+)?screen)|"
        r"read\s+this\s+page|describe\s+(?:my\s+|the\s+)?screen|"
        r"screen(?:[-\s]*la)?\s+(?:enna\s+irukku|read\s+pannu|paathu\s+sollu|padi)|"
        r"intha\s+page\s+read\s+pannu)\b|"
        r"ஸ்க்ரீன்(?:ல|ில்)?\s*(?:என்ன\s+இருக்கு|படி|பார்த்து\s+சொல்லு))",
        raw_text,
        flags=re.IGNORECASE,
    ):
        return ParsedWindowsCommand(
            tool="screen_mind_read",
            params={"prompt": raw_text.strip()},
            category="screen_read",
            raw=raw_text,
        )

    # ── 1. Chrome Tab Management (must come before generic "close chrome") ──
    if re.search(r"\b(?:all\s+(?:the\s+)?tabs|ella\s+tabs?(?:-?um)?|every\s+tab)\b", low) and re.search(r"\b(?:close|moodu|exit|quit)\b", low):
        if "chrome" in low or "browser" in low or "tab" in low:
            return ParsedWindowsCommand(
                tool="browser_control",
                params={"action": "close_all_tabs", "browser": "chrome"},
                category="browser",
                raw=raw_text,
            )

    if re.search(r"\b(?:new\s+tab|puthu\s+tab)\b", low) and re.search(r"\b(?:open|create|start|pannu|thira)\b", low):
        return ParsedWindowsCommand(
            tool="browser_control",
            params={"action": "new_tab", "browser": "chrome"},
            category="browser",
            raw=raw_text,
        )

    if re.search(r"\b(?:current\s+tab|this\s+tab|tab)\b", low) and re.search(r"\b(?:close|moodu|exit)\b", low):
        # Avoid matching "close all tabs" (already handled above)
        return ParsedWindowsCommand(
            tool="browser_control",
            params={"action": "close_tab", "browser": "chrome"},
            category="browser",
            raw=raw_text,
        )

    if re.search(r"\b(?:next\s+tab|adutha\s+tab)\b", low):
        return ParsedWindowsCommand(
            tool="browser_control",
            params={"action": "next_tab", "browser": "chrome"},
            category="browser",
            raw=raw_text,
        )

    if re.search(r"\b(?:previous\s+tab|prev\s+tab|munnadhi\s+tab|back\s+tab)\b", low):
        return ParsedWindowsCommand(
            tool="browser_control",
            params={"action": "prev_tab", "browser": "chrome"},
            category="browser",
            raw=raw_text,
        )

    if re.search(r"\b(?:refresh|reload)\b", low) and "tab" in low:
        return ParsedWindowsCommand(
            tool="browser_control",
            params={"action": "reload", "browser": "chrome"},
            category="browser",
            raw=raw_text,
        )

    # ── 1b. PHASE 8: Chrome Opening, Typing (no submit), Google Search & ChatGPT in Chrome ──
    if ("chrome" in low) and re.search(r"\bchat\s*gpt\b", low) and re.search(r"\b(?:open|launch|start|thira)\b", low) and not re.search(r"\b(?:search|type|write|ask|send)\b", low):
        return ParsedWindowsCommand(
            tool="browser_control",
            params={"action": "open_chatgpt", "browser": "chrome"},
            category="browser",
            raw=raw_text,
        )

    if re.search(r"\bchat\s*gpt\b", low) and re.search(r"\b(?:search|type|write|ask|send|submit|enter)\b", low):
        do_submit = bool(re.search(r"\b(?:search|ask|send|submit)\b", low))
        q_cg = ""
        m_cg1 = re.search(r"^(.+?)\s*(?:nu|nnu|னு|ன்னு)?\s*chat\s*gpt(?:[-\s]*(?:la|ல|in))?\s+(?:search|type|write|ask|send|submit)\b", raw_text.strip(), flags=re.I)
        if m_cg1:
            q_cg = re.sub(r"^(?:ultron|hey ultron|ok ultron|in|on)\s+", "", m_cg1.group(1).strip(" \"'.,:-"), flags=re.I).strip()
        if not q_cg:
            m_cg2 = re.search(r"\bchat\s*gpt(?:[-\s]*(?:la|ல))?\s+(?:la\s+)?(.+?)\s+(?:search|type|write|ask|send|submit)(?:\s+pannu)?\s*$", raw_text.strip(), flags=re.I)
            if m_cg2:
                q_cg = m_cg2.group(1).strip(" \"'.,:-")
        if not q_cg:
            m_cg3 = re.search(r"\b(?:search|type|write|ask|enter)\s+(.+?)\s+(?:in|on|into)\s+chat\s*gpt\b", raw_text.strip(), flags=re.I)
            if m_cg3:
                q_cg = m_cg3.group(1).strip(" \"'.,:-")
        if not q_cg:
            m_cg4 = re.search(r"\bask\s+chat\s*gpt\s+(.+)$", raw_text.strip(), flags=re.I)
            if m_cg4:
                q_cg = m_cg4.group(1).strip(" \"'.,:-")
        q_cg = re.sub(r"\s+(?:nu|nnu|னு|ன்னு)$", "", q_cg, flags=re.I).strip()
        if q_cg:
            return ParsedWindowsCommand(
                tool="browser_control",
                params={
                    "action": "chatgpt_search" if do_submit else "chatgpt_type",
                    "text": q_cg,
                    "submit": do_submit,
                    "browser": "chrome",
                },
                category="browser",
                raw=raw_text,
            )

    if "chrome" in low and re.search(r"\b(?:type|write)\b", low) and not re.search(r"\b(?:search|submit|enter|google)\b", low):
        if re.search(r"\b(?:naan\s+solratha|nan\s+solratha|what\s+i(?:\s+am|'m)?\s+say(?:ing)?|whatever\s+i(?:\s+am|'m)?\s+say(?:ing)?|my\s+text|நான்\s+சொல்றத)\b", raw_text, flags=re.I):
            return ParsedWindowsCommand(
                tool="browser_control",
                params={"action": "type_only", "text": "", "browser": "chrome"},
                category="browser",
                raw=raw_text,
            )
        txt_ch = ""
        m_ct1 = re.search(r"\bchrome\b.*?\b(?:open\s+panni|open\s+and|la)\s+(?:type|write)\s*[:,\-]?\s*(.+)$", raw_text.strip(), flags=re.I)
        if m_ct1:
            txt_ch = re.sub(r"\s*(?:type|write)?\s*(?:pannu|பண்ணு)\s*$", "", m_ct1.group(1), flags=re.I).strip(" \"'")
        if not txt_ch:
            m_ct2 = re.search(r"\bchrome\b.*?\b(?:open\s+panni|la)\s+(.+?)\s+(?:type|write)(?:\s+pannu)?\s*$", raw_text.strip(), flags=re.I)
            if m_ct2:
                txt_ch = m_ct2.group(1).strip(" \"'")
        if not txt_ch:
            m_ct3 = re.search(r"\b(?:type|write)\s+(.+?)\s+(?:in|on|into)\s+chrome\b", raw_text.strip(), flags=re.I)
            if m_ct3:
                txt_ch = m_ct3.group(1).strip(" \"'")
        return ParsedWindowsCommand(
            tool="browser_control",
            params={"action": "type_only", "text": txt_ch, "browser": "chrome"},
            category="browser",
            raw=raw_text,
        )

    # "Type what is OpenAI and search" / "Type <X> and search in Chrome"
    m_type_search = re.search(
        r"^(?:ultron[,\s]+)?(?:in\s+chrome[,\s]+)?(?:open\s+chrome\s+and\s+)?(?:type|write|enter)\s+(.+?)\s+and\s+(?:search|submit|press\s+enter)(?:\s+(?:in|on)\s+(?:google\s+)?chrome)?\s*[.!?]*$",
        raw_text.strip(),
        flags=re.I,
    )
    if m_type_search and "notepad" not in low and "chatgpt" not in low:
        q_ts = m_type_search.group(1).strip(" \"'.,")
        if q_ts:
            return ParsedWindowsCommand(
                tool="browser_control",
                params={"action": "search", "browser": "chrome", "query": q_ts, "engine": "google"},
                category="browser",
                raw=raw_text,
            )

    if "chrome" in low and re.search(r"\bsearch\b|தேடு", raw_text, flags=re.I):
        sq = ""
        m_cs1 = re.search(
            r"\bchrome\b\s*(?:open)?\s*(?:panni|பண்ணி|and)\s+(?:(?:type|write)\s+)?(?:search(?:\s+for)?\s+)?(.+?)(?:\s+(?:and\s+)?(?:search|தேடு)(?:\s+(?:pannu|பண்ணு))?)?\s*[.!?]*$",
            raw_text.strip(), flags=re.I,
        )
        if m_cs1:
            cand = m_cs1.group(1).strip(" \"'.,")
            cand = re.sub(r"\s+(?:and\s+)?(?:search|தேடு)(?:\s+(?:pannu|பண்ணு))?$", "", cand, flags=re.I).strip()
            cand = re.sub(r"^(?:search(?:\s+for)?\s+)", "", cand, flags=re.I).strip()
            if cand and "chrome" not in cand.lower():
                sq = cand
        if not sq:
            # Matches: "What is OpenAI search in Chrome" / "What is OpenAI search on Google Chrome"
            m_cs_eng = re.search(
                r"^(.+?)\s+(?:and\s+)?(?:search|google)\s+(?:in|on)\s+(?:google\s+)?chrome\b",
                raw_text.strip(), flags=re.I,
            )
            if m_cs_eng:
                cand = re.sub(r"^(?:ultron|hey ultron|ok ultron|type|write)\s+", "", m_cs_eng.group(1).strip(" \"'.,"), flags=re.I).strip()
                if cand:
                    sq = cand
        if not sq:
            m_cs2 = re.search(
                r"^(.+?)\s+(?:nu\s+)?(?:google\s+)?chrome(?:[-\s]*(?:la|ல))?\s+(?:search|தேடு)",
                raw_text.strip(), flags=re.I,
            )
            if m_cs2:
                cand = re.sub(r"^(?:ultron|hey ultron|ok ultron)\s+", "", m_cs2.group(1).strip(" \"'.,"), flags=re.I).strip()
                if cand:
                    sq = cand
        if not sq:
            m_cs3 = re.search(r"\bsearch(?:\s+for)?\s+(.+?)\s+(?:in|on)\s+(?:google\s+)?chrome\b", raw_text.strip(), flags=re.I)
            if m_cs3:
                sq = m_cs3.group(1).strip(" \"'.,")
        if sq:
            return ParsedWindowsCommand(
                tool="browser_control",
                params={"action": "search", "browser": "chrome", "query": sq, "engine": "google"},
                category="browser",
                raw=raw_text,
            )

    # ── 1c. Smart Media & Information Center (INTERNAL by default!) ──────────
    if "chrome" not in low and "browser" not in low:
        m_img = re.search(
            r"\b(?:show(?:\s+me)?|search|find|display|get)\s+(?:latest\s+|beautiful\s+)?(?:images?\s+of|photos?\s+of|pictures?\s+of|pics?\s+of)\s+(.+)$",
            norm, flags=re.IGNORECASE,
        ) or re.search(
            r"\b(?:show(?:\s+me)?|search|find|display|get)\s+(?:the\s+)?(?:latest\s+|beautiful\s+)?(.+?)\s+(?:photos?|images?|pictures?|pics?|புகைப்படங்கள்|போட்டோஸ்)\b",
            norm, flags=re.IGNORECASE,
        )
        if m_img:
            q_img = m_img.group(1).strip()
            if q_img and len(q_img) >= 2:
                return ParsedWindowsCommand(
                    tool="smart_media",
                    params={"action": "images", "query": q_img, "destination": "internal"},
                    category="media",
                    raw=raw_text,
                )

        m_news = re.search(
            r"\b(?:show(?:\s+me)?|what(?:\s+is|'s)|tell(?:\s+me)?|find|latest)\s+(?:the\s+)?(?:latest\s+)?(.+?)\s+news\b",
            norm, flags=re.IGNORECASE,
        ) or re.search(
            r"\b(?:latest\s+news\s+(?:about|on)|news\s+(?:about|on))\s+(.+)$",
            norm, flags=re.IGNORECASE,
        )
        if m_news:
            qn = re.sub(r"^(?:the|is|about|on|what|happened\s+in)\s+", "", m_news.group(1).strip(), flags=re.I).strip()
            if qn:
                return ParsedWindowsCommand(
                    tool="smart_media",
                    params={"action": "news", "query": qn, "destination": "internal"},
                    category="media",
                    raw=raw_text,
                )

        m_info = re.search(
            r"\b(?:tell\s+me\s+about|show\s+me\s+information\s+about|info\s+about|about)\s+(.+)$",
            norm, flags=re.IGNORECASE,
        )
        if m_info and norm.lower().startswith(("tell me about", "show me information about", "info about")):
            return ParsedWindowsCommand(
                tool="smart_media",
                params={"action": "info", "query": m_info.group(1).strip(), "destination": "internal"},
                category="media",
                raw=raw_text,
            )

        # Play VIDEO / VIDEO SONG explicitly inside ULTRON's YouTube video player
        # (MUST run BEFORE audio-only music matching so 'play thalapathy video song'
        # ALWAYS opens the video player on screen, never audio-only Mini Music Player!)
        m_play_vid = (
            re.search(
                r"\bplay\s+(?:a|an|some|the|this)?\s*(.+?)\s+(?:4k\s+|hd\s+)?videos?(?:\s+songs?)?\b",
                norm, flags=re.IGNORECASE,
            )
            or re.search(
                r"^(.+?)\s+(?:4k\s+|hd\s+)?videos?(?:\s+songs?)?\s+(?:play\s*pannu|play\s*panu|podu|போடு|பிளே\s*பண்ணு)\b",
                norm, flags=re.IGNORECASE,
            )
            or re.search(
                r"^(.+?)\s+வீடியோ(?:\s+பாடல்)?\s*(?:போடு|பிளே\s*பண்ணு|இயக்கு|play)",
                norm, flags=re.IGNORECASE,
            )
        )
        if m_play_vid:
            qv = re.sub(r"^(?:ultron|jarvis|hey|ok|please)\s+", "", m_play_vid.group(1).strip(), flags=re.I).strip()
            if qv:
                q_final = f"{qv} video song" if ("song" in low or "பாடல்" in norm) else f"{qv} video"
                # Detect explicit resolution request (e.g. 'play thalapathy kacheri video song at 4k')
                req_qual = ""
                for tok, qv_lbl in (("4k", "4k"), ("2160", "2160p"), ("1440", "1440p"), ("2k", "1440p"), ("1080", "1080p"), ("720", "720p"), ("480", "480p"), ("360", "360p")):
                    if re.search(rf"\b{tok}p?\b", low):
                        req_qual = qv_lbl
                        break
                p_vid = {"action": "play_video", "query": q_final, "destination": "internal"}
                if req_qual:
                    p_vid["quality"] = req_qual
                return ParsedWindowsCommand(
                    tool="smart_media",
                    params=p_vid,
                    category="media",
                    raw=raw_text,
                )

        m_vid = re.search(
            r"\b(?:search|show(?:\s+me)?|find)\s+(?:the\s+)?(?:latest\s+)?(.+?)\s+videos?\b",
            norm, flags=re.IGNORECASE,
        )
        if m_vid:
            return ParsedWindowsCommand(
                tool="smart_media",
                params={"action": "videos", "query": m_vid.group(1).strip(), "destination": "internal"},
                category="media",
                raw=raw_text,
            )

        m_song = re.search(
            r"\bplay\s+(?:a|an|some|the)?\s*(.+?)\s+(?:song|songs|music|track|பாடல்)\b",
            norm, flags=re.IGNORECASE,
        )
        if m_song:
            qs = m_song.group(1).strip()
            wants_vid = any(k in low for k in ("video", "வீடியோ", "4k", "watch")) and "audio only" not in low
            return ParsedWindowsCommand(
                tool="smart_media",
                params={
                    "action": "play_video" if wants_vid else "music",
                    "query": (f"{qs} video song" if (wants_vid and "video" not in qs.lower()) else qs),
                    "destination": "internal",
                },
                category="media",
                raw=raw_text,
            )

    # ── 2. Recycle Bin & Refresh ─────────────────────────────────────────────
    if re.search(r"\bempty\s+(?:the\s+)?recycle\s*bin\b", low) or ("recycle bin" in low and "empty" in low):
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "empty_recycle_bin"},
            category="file",
            raw=raw_text,
        )

    if re.search(r"\b(?:open|show)\s+(?:the\s+)?recycle\s*bin\b", low):
        return ParsedWindowsCommand(
            tool="open_app",
            params={"app_name": "recycle bin", "action": "open"},
            category="app",
            raw=raw_text,
        )

    if re.search(r"\brefresh\s+(?:the\s+)?desktop\b", low) or (low.startswith("desktop") and "refresh" in low):
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "refresh", "target": "desktop"},
            category="file",
            raw=raw_text,
        )

    if re.search(r"\brefresh\s+(?:the\s+)?(?:file\s*explorer|file\s*manager|folder|explorer)\b", low):
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "refresh", "target": "explorer"},
            category="file",
            raw=raw_text,
        )

    # ── 3. PHASE 9: Notepad Dictation, Continuous Typing & Correction ────────
    _raw_clean = re.sub(r"^(?:ultron|hey\s+ultron|ok\s+ultron)[,\s]+", "", raw_text.strip(), flags=re.I).strip()

    m_np_dict = re.search(
        r"^(?:(?:open\s+)?(?:notepad|நோட்பேட்)(?:\s+open|\s+ஓபன்)?\s*(?:and|panni|பண்ணி|la|-la)?\s*"
        r"(?:type|write|dictate|டைப்)(?:\s+(?:this|pannu|பண்ணு))?)\s*[:,\-]?\s*(.+)$",
        _raw_clean, flags=re.IGNORECASE | re.DOTALL,
    )
    if m_np_dict:
        dictated = m_np_dict.group(1).strip()
        if dictated:
            return ParsedWindowsCommand(
                tool="notepad_control",
                params={"action": "write", "text": dictated},
                category="notepad",
                raw=raw_text,
            )

    m_np_cont = re.search(
        r"^(?:continue\s+typing|continue\s+from\s+where\s+you\s+stopped|type\s+(?:the\s+)?next\s+sentence|"
        r"add\s+this\s+below|add\s+below|keela\s+add\s+pannu|continue\s+pannu)\s*[:,\-]?\s*(.*)$",
        _raw_clean, flags=re.IGNORECASE | re.DOTALL,
    )
    if m_np_cont:
        want_nl = bool(re.search(r"\b(?:below|keela|next\s+line|new\s+line)\b", _raw_clean[:36], flags=re.I))
        cont_txt = m_np_cont.group(1).strip()
        return ParsedWindowsCommand(
            tool="notepad_control",
            params={"action": "continue_write", "text": cont_txt, "newline": want_nl},
            category="notepad",
            raw=raw_text,
        )

    m_np_corr = re.search(
        r"^(?:correct|replace|fix|change)\s+(?:the\s+)?(?:previous|last)\s+(?:sentence|line)\s*(?:to|with|as)?\s*[:,\-]?\s*(.+)$",
        _raw_clean, flags=re.IGNORECASE | re.DOTALL,
    )
    if m_np_corr:
        corr_txt = m_np_corr.group(1).strip()
        if corr_txt:
            return ParsedWindowsCommand(
                tool="notepad_control",
                params={"action": "correct_last", "text": corr_txt},
                category="notepad",
                raw=raw_text,
            )

    m_save_as = re.search(
        r"\bsave\s+(?:the\s+)?(?:file|document|notepad)?\s*as\s+([A-Za-z0-9_.\-\s]+?)(?:\s+(?:on|in|to)\s+(desktop|downloads|documents|pictures))?$",
        norm, flags=re.IGNORECASE,
    )
    if m_save_as:
        fname = m_save_as.group(1).strip()
        loc = (m_save_as.group(2) or "desktop").strip().lower()
        return ParsedWindowsCommand(
            tool="notepad_control",
            params={"action": "save_as", "filename": fname, "location": loc},
            category="notepad",
            raw=raw_text,
        )

    if re.search(r"\bnotepad\b", low) and re.search(r"\bsave\b", low):
        return ParsedWindowsCommand(
            tool="notepad_control",
            params={"action": "save"},
            category="notepad",
            raw=raw_text,
        )

    m_write = re.match(r"^(?:write|type)\s*[:,\-]?\s*(.+)$", _raw_clean, flags=re.IGNORECASE | re.DOTALL)
    if m_write and "message" not in low and "whatsapp" not in low and "chrome" not in low and "chatgpt" not in low:
        return ParsedWindowsCommand(
            tool="notepad_control",
            params={"action": "write", "text": m_write.group(1).strip()},
            category="notepad",
            raw=raw_text,
        )

    # ── 4. Folder Creation (EN + Tamil/Tanglish!) ────────────────────────────
    # "Desktop-la Nithish-nu oru folder create pannu"
    m_ta_mkdir = re.search(
        r"\b(desktop|downloads|documents|pictures|videos|music)(?:[-\s]*la)?\s+([A-Za-z0-9_.\-\s]+?)(?:[-\s]*(?:nu|nnu|endra|name))?\s+(?:oru\s+)?(?:new\s+)?folder\s+(?:create|make|pannu|uruvaakku)",
        norm, flags=re.IGNORECASE,
    )
    if m_ta_mkdir:
        loc = m_ta_mkdir.group(1).strip().lower()
        fname = _strip_tamil_case_suffix(m_ta_mkdir.group(2).strip())
        if fname:
            return ParsedWindowsCommand(
                tool="file_controller",
                params={"action": "create_folder", "path": loc, "name": fname},
                category="file",
                raw=raw_text,
            )

    # "Create a folder named Nithish on Desktop" / "Create a new folder Nithish on Desktop"
    m_en_mkdir = re.search(
        r"\b(?:create|make)\s+(?:a\s+)?(?:new\s+)?folder\s+(?:named|called)?\s*([A-Za-z0-9_.\-\s]+?)(?:\s+(?:on|in|inside|at)\s+(desktop|downloads|documents|pictures|videos|music))?$",
        norm, flags=re.IGNORECASE,
    )
    if m_en_mkdir:
        fname = m_en_mkdir.group(1).strip()
        loc = (m_en_mkdir.group(2) or _detect_location(low) or "desktop").strip().lower()
        if fname.lower() not in ("on desktop", "in downloads", "on", "in"):
            return ParsedWindowsCommand(
                tool="file_controller",
                params={"action": "create_folder", "path": loc, "name": fname},
                category="file",
                raw=raw_text,
            )

    # ── 5. Copy / Move / Rename / Delete / Restore File Operations ───────────
    m_copy_from_to = re.search(
        r"\b(copy|move)\s+(?:the\s+)?(?:file|folder)?\s*([A-Za-z0-9_.\-\s]+?)\s+from\s+(desktop|downloads|documents|pictures|videos|music)\s+to\s+(desktop|downloads|documents|pictures|videos|music)\b",
        norm, flags=re.IGNORECASE,
    )
    if m_copy_from_to:
        op = m_copy_from_to.group(1).lower()
        name = m_copy_from_to.group(2).strip()
        src_loc = m_copy_from_to.group(3).lower()
        dst_loc = m_copy_from_to.group(4).lower()
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": op, "path": src_loc, "name": name, "destination": dst_loc},
            category="file",
            raw=raw_text,
        )

    m_rename = re.search(
        r"\brename\s+(?:the\s+)?(?:file|folder)?\s*([A-Za-z0-9_.\-\s]+?)\s+to\s+([A-Za-z0-9_.\-\s]+)$",
        norm, flags=re.IGNORECASE,
    )
    if m_rename:
        old_n = m_rename.group(1).strip()
        new_n = m_rename.group(2).strip()
        loc = _detect_location(low) or "desktop"
        if old_n.lower() not in ("this file", "this image", "this folder"):
            return ParsedWindowsCommand(
                tool="file_controller",
                params={"action": "rename", "path": loc, "name": old_n, "new_name": new_n},
                category="file",
                raw=raw_text,
            )

    m_restore = re.search(
        r"\brestore\s+(?:the\s+)?(?:file|folder)?\s*([A-Za-z0-9_.\-]+)\s*(?:from\s+recycle\s*bin)?$",
        norm, flags=re.IGNORECASE,
    )
    if m_restore and not _detect_app_phrase(m_restore.group(1).lower()):
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "restore", "name": m_restore.group(1).strip()},
            category="file",
            raw=raw_text,
        )

    # ── 6. Search / Open Folder or File (BEFORE app open so folder != app!) ─
    # "Downloads-la irukkura ULTRON folder open pannu"
    m_ta_open_folder = re.search(
        r"\b(desktop|downloads|documents|pictures|videos|music)(?:[-\s]*la)?\s+(?:irukkura\s+)?([A-Za-z0-9_.\-\s]+?)\s+(folder|file)\s+(?:open|thira)",
        norm, flags=re.IGNORECASE,
    )
    if m_ta_open_folder:
        loc = m_ta_open_folder.group(1).lower()
        target_name = m_ta_open_folder.group(2).strip()
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "open", "path": loc, "name": target_name},
            category="file",
            raw=raw_text,
        )

    # "Open the ULTRON folder in File Explorer"
    m_en_open_folder = re.search(
        r"\bopen\s+(?:the\s+)?folder\s+(?:named\s+)?([A-Za-z0-9_.\-\s]+?)(?:\s+in\s+(?:file\s*explorer|file\s*manager|desktop|downloads|documents|pictures))?$",
        norm, flags=re.IGNORECASE,
    )
    if m_en_open_folder:
        target_name = m_en_open_folder.group(1).strip()
        loc = _detect_location(low) or "auto"
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "open", "path": loc, "name": target_name},
            category="file",
            raw=raw_text,
        )

    m_en_open_folder2 = re.search(
        r"\bopen\s+(?:the\s+)?([A-Za-z0-9_.\-\s]+?)\s+(folder|file)(?:\s+in\s+(?:file\s*explorer|file\s*manager))?$",
        norm, flags=re.IGNORECASE,
    )
    if m_en_open_folder2:
        target_name = m_en_open_folder2.group(1).strip()
        loc = _detect_location(low) or "auto"
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "open", "path": loc, "name": target_name},
            category="file",
            raw=raw_text,
        )

    # "Open the file named report.pdf"
    m_open_named = re.search(
        r"\bopen\s+(?:the\s+)?file\s+(?:named|called)\s+([A-Za-z0-9_.\-\s]+)$",
        norm, flags=re.IGNORECASE,
    )
    if m_open_named:
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "open", "path": _detect_location(low) or "auto", "name": m_open_named.group(1).strip()},
            category="file",
            raw=raw_text,
        )

    # "Search for all PNG images in Pictures"
    m_search_ext = re.search(
        r"\b(?:search|find)\s+(?:for\s+)?(?:all\s+)?(png|jpg|jpeg|pdf|txt|docx|xlsx|mp4|mp3|zip|py)\b(?:\s+\w+)*?\s+(?:in|on|inside)\s+(desktop|downloads|documents|pictures|videos|music)\b",
        low,
    )
    if m_search_ext:
        return ParsedWindowsCommand(
            tool="file_controller",
            params={
                "action": "find",
                "extension": "." + m_search_ext.group(1).lower(),
                "path": m_search_ext.group(2).lower(),
            },
            category="file",
            raw=raw_text,
        )

    # "Open Desktop / Downloads / Documents / Pictures / Videos"
    m_open_std_dir = re.match(
        r"^(?:open|show)\s+(?:the\s+)?(desktop|downloads|documents|pictures|videos|music)$",
        low,
    )
    if m_open_std_dir:
        return ParsedWindowsCommand(
            tool="file_controller",
            params={"action": "open", "path": m_open_std_dir.group(1)},
            category="file",
            raw=raw_text,
        )

    # ── 7. Universal Application Open / Close / Window Operations ────────────
    app_name = _detect_app_phrase(low)
    if app_name:
        if re.search(r"\b(?:close|exit|quit|moodu|shut|terminate|stop)\b", low):
            if app_name == "notepad":
                return ParsedWindowsCommand(
                    tool="notepad_control",
                    params={"action": "close"},
                    category="notepad",
                    raw=raw_text,
                )
            return ParsedWindowsCommand(
                tool="open_app",
                params={"app_name": app_name, "action": "close"},
                category="app",
                raw=raw_text,
            )
        if re.search(r"\b(?:minimize|min)\b", low):
            return ParsedWindowsCommand(
                tool="open_app",
                params={"app_name": app_name, "action": "minimize"},
                category="app",
                raw=raw_text,
            )
        if re.search(r"\b(?:maximize|max|full\s*screen)\b", low):
            return ParsedWindowsCommand(
                tool="open_app",
                params={"app_name": app_name, "action": "maximize"},
                category="app",
                raw=raw_text,
            )
        if re.search(r"\b(?:restore|unminimize)\b", low):
            return ParsedWindowsCommand(
                tool="open_app",
                params={"app_name": app_name, "action": "restore"},
                category="app",
                raw=raw_text,
            )
        if re.search(r"\b(?:switch\s+to|focus|bring\s+to\s+front)\b", low):
            return ParsedWindowsCommand(
                tool="open_app",
                params={"app_name": app_name, "action": "focus"},
                category="app",
                raw=raw_text,
            )
        if re.search(r"\b(?:open|launch|start|run|thira)\b", low) and "search" not in low:
            # Avoid hijacking multi-step commands like "Open Chrome and search for..."
            if re.search(r"\band\s+(?:search|find|play|watch|type|write|send|message)\b", low):
                return None
            return ParsedWindowsCommand(
                tool="open_app",
                params={"app_name": app_name, "action": "open"},
                category="app",
                raw=raw_text,
            )

    # ── 8. Dynamic Universal Application Open Fallback (Phase 10) ───────────
    if not any(w in low for w in ("folder", "file", "tab", "search", "message", "whatsapp", "screen", "page")):
        m_dyn_open = (
            re.match(r"^(?:open|launch|start)\s+(?:the\s+)?([A-Za-z0-9][A-Za-z0-9 .+\-]{1,36}?)(?:\s+app)?$", norm, flags=re.I)
            or re.match(r"^([A-Za-z0-9][A-Za-z0-9 .+\-]{1,36}?)\s+(?:app\s+)?(?:open(?:\s+pannu)?|launch|start|thira)$", norm, flags=re.I)
        )
        if m_dyn_open:
            cand_app = m_dyn_open.group(1).strip()
            if cand_app and cand_app.lower() not in ("it", "this", "that", "something", "anything", "me", "up"):
                return ParsedWindowsCommand(
                    tool="open_app",
                    params={"app_name": cand_app, "action": "open"},
                    category="app",
                    raw=raw_text,
                )

    # ── 9. Sub-Millisecond Deterministic Fast Desktop Actions (OpenSky/Freefall) ──
    try:
        from actions.fast_action_optimized import parse_fast_command
        fast_hit = parse_fast_command(raw_text)
        if fast_hit is not None:
            return ParsedWindowsCommand(
                tool="fast_action_optimized",
                params={"command": raw_text.strip()},
                category="fast_desktop",
                raw=raw_text,
            )
    except Exception:
        pass

    return None
