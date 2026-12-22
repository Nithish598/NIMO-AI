"""
actions/event_timeline.py — Real-Time Event Timeline Verification Action for ULTRON.

Auto-discovered by core/action_loader.py.
Determines whether an event is COMPLETED, ONGOING, UPCOMING, POSTPONED, CANCELLED,
or UNCONFIRMED by comparing retrieved evidence against real-time Asia/Kolkata (IST) date.
"""
from __future__ import annotations

from typing import Any

from core.time_engine import get_ist_now
from core.web_intelligence import verify_event_timeline


def verify_event_timeline_action(
    parameters: dict | None = None,
    player: Any = None,
    **kwargs,
) -> str:
    params = parameters or {}
    event_query = str(params.get("event_name") or params.get("query") or "").strip()
    if not event_query:
        return "Please provide an event name or date to verify."

    if player:
        try:
            player.write_log(f"[EventVerify] Verifying timeline: {event_query}")
        except Exception:
            pass

    rep = verify_event_timeline(event_query)
    today_str = get_ist_now().strftime("%B %d, %Y (%Y-%m-%d IST)")
    sources_str = "\n".join(
        f"- {s.source_name or s.domain} ({s.tier_label}, {s.published_at or 'Undated'}): {s.url}"
        for s in rep.sources
    ) or "- None available"

    return (
        f"ANSWER:\nEvent Status: {rep.status}\n\n"
        f"CURRENT STATUS:\n{rep.status}\n\n"
        f"DATE:\nToday (IST): {today_str} | Announcement Date: {rep.announcement_date} | "
        f"Scheduled Date: {rep.scheduled_date} | Actual Date: {rep.actual_date}\n\n"
        f"EXPLANATION:\n{rep.explanation}\n\n"
        f"SOURCES:\n{sources_str}\n\n"
        f"VERIFICATION:\n{rep.verification}"
    )


TOOL = {
    "name": "verify_event_timeline",
    "description": (
        "Verifies the true status of any scheduled, past, or future event against today's real IST date. "
        "Extracts announcement date, scheduled date, actual date, and classifies strictly as "
        "COMPLETED, ONGOING, UPCOMING, POSTPONED, CANCELLED, or UNCONFIRMED. "
        "ALWAYS call this when the user asks about events with specific dates/months/years (e.g. August 2026, 2027) "
        "or asks whether an event happened, is upcoming, postponed, or cancelled."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "event_name": {
                "type": "STRING",
                "description": "Event description including any mentioned month/year/date (e.g. '2026 Tamil Nadu election August 2026', 'Artemis III 2027')",
            }
        },
        "required": ["event_name"],
    },
    "handler": verify_event_timeline_action,
}
