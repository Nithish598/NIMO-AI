"""
actions/realtime_clock.py — Authoritative IST Date, Time & Countdown Tool for ULTRON.

Auto-discovered by core/action_loader.py.
Uses core/time_engine.py (Windows clock in Asia/Kolkata + independent network check).
"""
from __future__ import annotations

from typing import Any

from core.time_engine import format_datetime_report


def get_realtime_datetime(
    parameters: dict | None = None,
    player: Any = None,
    **kwargs,
) -> str:
    """Return verified real-time IST date, time, weekday, month, year, and optional target date comparison/countdown."""
    params = parameters or {}
    target_date = str(params.get("target_date") or params.get("compare_date") or "").strip()
    verify_net = bool(params.get("verify_network", True))

    report = format_datetime_report(target_date=target_date, verify_network=verify_net)
    if player:
        try:
            player.write_log("[Clock] Retrieved verified IST date/time.")
        except Exception:
            pass
    return report


TOOL = {
    "name": "get_realtime_datetime",
    "description": (
        "Returns the exact, verified current date, local time in India (Asia/Kolkata IST), weekday, "
        "month, year, leap-year info, UTC comparison, and optional countdown or past/future comparison "
        "for any target date. ALWAYS call this tool whenever the user asks the date, time, day of week, "
        "countdown, or whether a date has passed or is upcoming. NEVER guess dates/times from memory."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "target_date": {
                "type": "STRING",
                "description": "Optional date/datetime (e.g. '2026-08-15', '2027-01-01', 'August 2026') to compare against today.",
            },
            "verify_network": {
                "type": "BOOLEAN",
                "description": "Verify system clock against trusted internet time servers (default true).",
            },
        },
    },
    "handler": get_realtime_datetime,
}
