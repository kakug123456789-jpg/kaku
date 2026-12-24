"""
KAKU — Lightweight Natural-Language Due-Date Parser (Zero Dependencies)
Parses common local reminder expressions ("in 30 minutes", "at 5pm", "tomorrow at 9am",
"next monday", "on 2026-12-30"). Never guesses silently for ambiguous phrases ("soon", "later").
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_AMBIGUOUS_RE = re.compile(
    r"\b(soon|later|sometime|eventually|whenever|asap|next\s+week|this\s+weekend|tonight\s+ish|a\s+bit)\b",
    re.IGNORECASE,
)
_REL_RE = re.compile(
    r"\bin\s+(\d{1,4})\s*(min|mins|minute|minutes|hr|hrs|hour|hours|day|days)\b",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2}))?\b")
_TIME_RE = re.compile(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.IGNORECASE)
_WEEKDAY_RE = re.compile(
    r"\b(?:next\s+|on\s+)?(monday|mon|tuesday|tues?|wednesday|wed|thursday|thurs?|friday|fri|saturday|sat|sunday|sun)\b",
    re.IGNORECASE,
)


def _extract_time(text: str) -> Optional[Tuple[int, int]]:
    for m in _TIME_RE.finditer(text):
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        ampm = (m.group(3) or "").lower()
        # Skip standalone numbers without 'at', colon, or am/pm
        if not ampm and ":" not in m.group(0) and not m.group(0).lower().startswith("at"):
            continue
        if minute > 59 or hour > 23:
            return None
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        elif not ampm and hour > 23:
            return None
        return hour, minute
    return None


def parse_due_date(
    text: Optional[str],
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Optional[str]]:
    """
    Returns:
      {
        "due_at": ISO-8601 UTC string or None,
        "status": "parsed" | "none" | "ambiguous",
        "clarify": human clarification prompt if ambiguous else None,
        "matched": matched phrase or None,
      }
    """
    if not isinstance(text, str) or not text.strip():
        return {"due_at": None, "status": "none", "clarify": None, "matched": None}

    raw = text.strip()
    low = raw.lower()
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)

    # 1. Explicit ISO date (YYYY-MM-DD [HH:MM])
    m_iso = _ISO_DATE_RE.search(raw)
    if m_iso:
        date_s = m_iso.group(1)
        hour = int(m_iso.group(2)) if m_iso.group(2) is not None else 9
        minute = int(m_iso.group(3)) if m_iso.group(3) is not None else 0
        try:
            dt = datetime.strptime(date_s, "%Y-%m-%d").replace(hour=hour, minute=minute, tzinfo=timezone.utc)
            return {"due_at": dt.isoformat(), "status": "parsed", "clarify": None, "matched": m_iso.group(0)}
        except ValueError:
            return {
                "due_at": None,
                "status": "ambiguous",
                "clarify": f"'{m_iso.group(0)}' isn't a valid date. Please give a date like YYYY-MM-DD or 'tomorrow at 9am'.",
                "matched": m_iso.group(0),
            }

    # 2. Relative offset ("in 30 minutes", "in 2 hours", "in 3 days")
    m_rel = _REL_RE.search(low)
    if m_rel:
        qty = int(m_rel.group(1))
        unit = m_rel.group(2)
        if unit.startswith("min"):
            dt = ref + timedelta(minutes=qty)
        elif unit.startswith(("hr", "hour")):
            dt = ref + timedelta(hours=qty)
        else:
            dt = ref + timedelta(days=qty)
        return {
            "due_at": dt.replace(second=0, microsecond=0).isoformat(),
            "status": "parsed",
            "clarify": None,
            "matched": m_rel.group(0),
        }

    # 3. Ambiguous phrases -> refuse to guess silently!
    if _AMBIGUOUS_RE.search(low) and not _extract_time(low):
        return {
            "due_at": None,
            "status": "ambiguous",
            "clarify": "When exactly should I remind you? For example: 'at 5pm', 'in 2 hours', 'tomorrow at 9am', or '2026-12-30'.",
            "matched": _AMBIGUOUS_RE.search(low).group(0),
        }

    # 4. Tomorrow / Today / Weekday with optional time
    hm = _extract_time(low)
    if "tomorrow" in low:
        hour, minute = hm if hm else (9, 0)
        dt = (ref + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return {"due_at": dt.isoformat(), "status": "parsed", "clarify": None, "matched": "tomorrow"}

    if "today" in low or "tonight" in low:
        if not hm and "tonight" in low:
            hour, minute = (20, 0)
        elif hm:
            hour, minute = hm
        else:
            return {
                "due_at": None,
                "status": "ambiguous",
                "clarify": "What time today should I set the reminder for? (e.g. 'today at 6pm')",
                "matched": "today",
            }
        dt = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if dt <= ref:
            return {
                "due_at": None,
                "status": "ambiguous",
                "clarify": f"{hour:02d}:{minute:02d} has already passed today. Did you mean tomorrow at {hour:02d}:{minute:02d}?",
                "matched": f"{hour:02d}:{minute:02d}",
            }
        return {"due_at": dt.isoformat(), "status": "parsed", "clarify": None, "matched": "today"}

    m_wd = _WEEKDAY_RE.search(low)
    if m_wd:
        target_wd = _WEEKDAYS[m_wd.group(1).lower()]
        days_ahead = (target_wd - ref.weekday()) % 7
        if days_ahead == 0 or "next " in low:
            days_ahead = days_ahead or 7
        hour, minute = hm if hm else (9, 0)
        dt = (ref + timedelta(days=days_ahead)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return {"due_at": dt.isoformat(), "status": "parsed", "clarify": None, "matched": m_wd.group(0)}

    # 5. Standalone time ("at 5pm", "17:30")
    if hm:
        hour, minute = hm
        dt = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if dt <= ref:
            dt += timedelta(days=1)
        return {"due_at": dt.isoformat(), "status": "parsed", "clarify": None, "matched": f"{hour:02d}:{minute:02d}"}

    return {"due_at": None, "status": "none", "clarify": None, "matched": None}
