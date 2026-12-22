"""
Real-Time Date, Time & Verification Engine for ULTRON.

Guarantees:
1. Uses Windows system clock with timezone-aware Python datetime defaulted to Asia/Kolkata (IST, +05:30).
2. Never confuses UTC and IST; exposes both cleanly with explicit labels.
3. Supports leap years, month/year transitions, date differences, and countdown calculations.
4. Independently verifies time against trusted network time services (HTTP Date headers / time APIs)
   and reports discrepancies safely without modifying the OS clock.
"""
from __future__ import annotations

import calendar
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta, timezone
from email.utils import parsedate_to_datetime
import re
from typing import Any, Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc


@dataclass
class NetworkTimeCheck:
    internet_available: bool
    network_verified: bool
    source: str
    network_utc: Optional[datetime]
    network_ist: Optional[datetime]
    system_utc: datetime
    system_ist: datetime
    skew_seconds: Optional[float]
    discrepancy_detected: bool
    warning: str = ""


def get_utc_now() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(UTC)


def get_ist_now() -> datetime:
    """Return timezone-aware current Asia/Kolkata (IST) datetime."""
    return datetime.now(UTC).astimezone(IST)


def is_leap_year(year: int) -> bool:
    return calendar.isleap(year)


def days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def add_months(dt: datetime | date, months: int) -> date:
    """Safely advance/rewind by months handling month-end & leap-year transitions."""
    d = dt.date() if isinstance(dt, datetime) else dt
    total_months = (d.year * 12 + (d.month - 1)) + months
    target_year = total_months // 12
    target_month = (total_months % 12) + 1
    target_day = min(d.day, days_in_month(target_year, target_month))
    return date(target_year, target_month, target_day)


def parse_flexible_date(text: str, tz: ZoneInfo = IST) -> Optional[datetime]:
    """Parse common date/datetime formats into timezone-aware IST datetime."""
    if not text or not str(text).strip():
        return None
    raw = str(text).strip()

    # Try ISO-8601 first
    iso_candidate = raw.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=tz)
        return parsed.astimezone(tz)
    except Exception:
        pass

    # Try RFC 2822 (RSS pubDate / HTTP Date)
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(tz)
    except Exception:
        pass

    # Common textual formats
    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.")
    formats = (
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d %B %Y",
        "%d %b %Y",
        "%B %d, %Y",
        "%b %d, %Y",
        "%B %d %Y",
        "%b %d %Y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d %B %Y %H:%M",
    )
    for fmt in formats:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=tz)
        except Exception:
            continue

    # Month + Year only (e.g., "August 2026" -> use last day or 1st for range checks cleanly; caller may inspect)
    m_my = re.match(r"^(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\s+(20\d{2}|19\d{2})$", cleaned, re.IGNORECASE)
    if m_my:
        mon_str, yr_s = m_my.group(1), m_my.group(2)
        for fmt in ("%B %Y", "%b %Y"):
            try:
                base = datetime.strptime(f"{mon_str[:3] if len(mon_str)==4 else mon_str} {yr_s}", fmt)
                return base.replace(tzinfo=tz)
            except Exception:
                pass
    return None


def calculate_time_difference(target: datetime | date | str, reference: Optional[datetime] = None) -> dict[str, Any]:
    """Compute exact difference/countdown between reference (default IST now) and target."""
    ref = reference or get_ist_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=IST)
    else:
        ref = ref.astimezone(IST)

    if isinstance(target, str):
        parsed = parse_flexible_date(target, IST)
        if parsed is None:
            return {"error": f"Could not parse date/time: {target!r}"}
        tgt_dt = parsed
    elif isinstance(target, datetime):
        tgt_dt = target.replace(tzinfo=IST) if target.tzinfo is None else target.astimezone(IST)
    else:
        tgt_dt = datetime.combine(target, dt_time(0, 0), tzinfo=IST)

    delta = tgt_dt - ref
    total_secs = int(delta.total_seconds())
    abs_secs = abs(total_secs)
    days = abs_secs // 86400
    hours = (abs_secs % 86400) // 3600
    minutes = (abs_secs % 3600) // 60
    seconds = abs_secs % 60

    relation = "FUTURE" if total_secs > 0 else ("PAST" if total_secs < 0 else "NOW")
    return {
        "relation": relation,
        "target_ist": tgt_dt.isoformat(),
        "reference_ist": ref.isoformat(),
        "total_seconds": total_secs,
        "calendar_days_diff": (tgt_dt.date() - ref.date()).days,
        "days": days,
        "hours": hours,
        "minutes": minutes,
        "seconds": seconds,
        "human": f"{days}d {hours}h {minutes}m ({'remaining' if relation == 'FUTURE' else 'ago' if relation == 'PAST' else 'now'})",
    }


def _probe_network_utc(timeout: float = 2.5) -> tuple[Optional[datetime], str]:
    """Fetch trusted UTC timestamp from external servers without touching OS clock."""
    import requests

    def _from_timeapi() -> tuple[Optional[datetime], str]:
        r = requests.get(
            "https://timeapi.io/api/Time/current/zone?timeZone=UTC",
            timeout=timeout,
            headers={"User-Agent": "ULTRON-TimeVerifier/1.0"},
        )
        if r.status_code == 200:
            data = r.json()
            iso = data.get("dateTime")
            if iso:
                dt = datetime.fromisoformat(iso)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                return dt.astimezone(UTC), "timeapi.io"
        return None, ""

    def _from_http_head(url: str, label: str) -> tuple[Optional[datetime], str]:
        r = requests.head(url, timeout=timeout, allow_redirects=True)
        date_hdr = r.headers.get("Date")
        if date_hdr:
            dt = parsedate_to_datetime(date_hdr)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC), f"HTTP Date ({label})"
        return None, ""

    probes = [
        _from_timeapi,
        lambda: _from_http_head("https://www.google.com", "google.com"),
        lambda: _from_http_head("https://www.cloudflare.com", "cloudflare.com"),
        lambda: _from_http_head("https://www.microsoft.com", "microsoft.com"),
    ]
    with ThreadPoolExecutor(max_workers=len(probes)) as pool:
        futs = [pool.submit(fn) for fn in probes]
        for fut in as_completed(futs, timeout=timeout + 0.5):
            try:
                dt, src = fut.result()
                if dt is not None:
                    return dt, src
            except Exception:
                continue
    return None, ""


def verify_network_time(max_skew_seconds: float = 60.0, timeout: float = 2.5) -> NetworkTimeCheck:
    """Compare local Windows system clock against trusted internet time safely."""
    sys_utc = get_utc_now()
    sys_ist = sys_utc.astimezone(IST)
    try:
        net_utc, src = _probe_network_utc(timeout=timeout)
    except Exception:
        net_utc, src = None, ""

    if net_utc is None:
        return NetworkTimeCheck(
            internet_available=False,
            network_verified=False,
            source="Windows System Clock (Asia/Kolkata)",
            network_utc=None,
            network_ist=None,
            system_utc=sys_utc,
            system_ist=sys_ist,
            skew_seconds=None,
            discrepancy_detected=False,
            warning="Trusted network time unavailable (offline or timed out); using local Windows clock.",
        )

    net_ist = net_utc.astimezone(IST)
    skew = (sys_utc - net_utc).total_seconds()
    discrepancy = abs(skew) > max_skew_seconds
    warn = ""
    if discrepancy:
        warn = (
            f"CLOCK SKEW ALERT: Windows clock ({sys_ist.strftime('%Y-%m-%d %H:%M:%S IST')}) differs from "
            f"{src} ({net_ist.strftime('%Y-%m-%d %H:%M:%S IST')}) by {skew:+.1f}s. "
            f"Using trusted network time reference without altering OS clock."
        )
    return NetworkTimeCheck(
        internet_available=True,
        network_verified=True,
        source=src,
        network_utc=net_utc,
        network_ist=net_ist,
        system_utc=sys_utc,
        system_ist=sys_ist,
        skew_seconds=round(skew, 2),
        discrepancy_detected=discrepancy,
        warning=warn,
    )


def get_datetime_snapshot(verify_network: bool = True) -> dict[str, Any]:
    """Return authoritative date/time telemetry in Asia/Kolkata (IST) + UTC."""
    net = verify_network_time() if verify_network else verify_network_time(timeout=0.0)
    # If significant discrepancy detected and network time succeeded, expose trusted ref alongside system clock
    effective_ist = net.network_ist if (net.discrepancy_detected and net.network_ist) else net.system_ist
    effective_utc = effective_ist.astimezone(UTC)

    return {
        "timezone": "Asia/Kolkata (IST, UTC+05:30)",
        "date_iso": effective_ist.strftime("%Y-%m-%d"),
        "date_human": effective_ist.strftime("%B %d, %Y"),
        "time_24h": effective_ist.strftime("%H:%M:%S"),
        "time_12h": effective_ist.strftime("%I:%M:%S %p"),
        "weekday": effective_ist.strftime("%A"),
        "month": effective_ist.strftime("%B"),
        "month_number": effective_ist.month,
        "year": effective_ist.year,
        "is_leap_year": is_leap_year(effective_ist.year),
        "days_in_current_month": days_in_month(effective_ist.year, effective_ist.month),
        "utc_iso": effective_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "system_ist_iso": net.system_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
        "internet_available": net.internet_available,
        "network_verified": net.network_verified,
        "network_source": net.source,
        "skew_seconds": net.skew_seconds,
        "discrepancy_detected": net.discrepancy_detected,
        "warning": net.warning,
    }


def format_datetime_report(target_date: str = "", verify_network: bool = True) -> str:
    """Format an unambiguous verified date/time/countdown report for AI & tools."""
    snap = get_datetime_snapshot(verify_network=verify_network)
    if snap["network_verified"]:
        verified_str = f"Yes via {snap['network_source']} (skew {snap['skew_seconds']:+.1f}s)"
    else:
        verified_str = f"Local Windows Clock only ({snap['warning']})"

    lines = [
        f"AUTHORITATIVE TIME REPORT ({snap['timezone']})",
        f"- Date     : {snap['date_human']} ({snap['date_iso']})",
        f"- Time IST : {snap['time_12h']} ({snap['time_24h']} IST)",
        f"- Weekday  : {snap['weekday']}",
        f"- Month    : {snap['month']} ({snap['month_number']}) — {snap['days_in_current_month']} days",
        f"- Year     : {snap['year']} (Leap Year: {'Yes' if snap['is_leap_year'] else 'No'})",
        f"- UTC Ref  : {snap['utc_iso']}",
        f"- Verified : {verified_str}",
    ]
    if snap["discrepancy_detected"]:
        lines.append(f"- ALERT    : {snap['warning']}")
    if target_date:
        ref_dt = parse_flexible_date(snap["date_iso"] + " " + snap["time_24h"], IST)
        diff = calculate_time_difference(target_date, reference=ref_dt)
        if "error" in diff:
            lines.append(f"- Countdown Error: {diff['error']}")
        else:
            lines.append(f"- Target Comparison ({target_date}): {diff['relation']} — {diff['human']} (calendar days: {diff['calendar_days_diff']:+d})")
    return "\n".join(lines)
