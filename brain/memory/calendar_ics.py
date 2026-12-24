"""
KAKU — Read-Only Local .ics Calendar Importer (Zero Dependencies, Zero Network Calls)
Parses RFC 5545 VEVENT blocks from user-exported .ics files (Google Calendar,
university portal, etc.) inside a user-configured local folder. Strictly read-only:
never modifies/deletes calendar files and never mixes events into user-created goals.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

_DT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?(Z)?)?$")


def _unfold_ics_lines(raw: str) -> List[str]:
    """Unfolds RFC 5545 continuation lines starting with space or tab."""
    out: List[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _unescape_ics(value: str) -> str:
    return (
        value.replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _parse_ics_dt(raw_val: str) -> Optional[datetime]:
    val = (raw_val or "").strip()
    m = _DT_RE.match(val)
    if not m:
        return None
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hour = int(m.group(4)) if m.group(4) is not None else 0
    minute = int(m.group(5)) if m.group(5) is not None else 0
    second = int(m.group(6)) if m.group(6) is not None else 0
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_ics_text(raw: str, *, source_name: str = "calendar.ics") -> List[Dict[str, str]]:
    """Parses VEVENT entries from raw .ics text safely (read-only)."""
    if not isinstance(raw, str) or "BEGIN:VEVENT" not in raw:
        return []
    events: List[Dict[str, str]] = []
    cur: Optional[Dict[str, str]] = None
    for line in _unfold_ics_lines(raw):
        if line == "BEGIN:VEVENT":
            cur = {"source": source_name}
            continue
        if line == "END:VEVENT":
            if cur and cur.get("start") and cur.get("summary"):
                events.append(cur)
            cur = None
            continue
        if cur is None or ":" not in line:
            continue
        key_part, val = line.split(":", 1)
        key = key_part.split(";", 1)[0].upper().strip()
        if key == "SUMMARY":
            cur["summary"] = _unescape_ics(val)[:200]
        elif key == "DTSTART":
            dt = _parse_ics_dt(val)
            if dt:
                cur["start"] = dt.isoformat()
        elif key == "LOCATION":
            cur["location"] = _unescape_ics(val)[:120]
        elif key == "UID":
            cur["uid"] = val.strip()[:120]
    return events


def load_upcoming_ics_events(
    folder_path: Optional[str],
    *,
    days_ahead: int = 7,
    now: Optional[datetime] = None,
    max_events: int = 20,
) -> List[Dict[str, str]]:
    """Reads all .ics files in *folder_path* and returns sorted upcoming read-only events."""
    folder = (folder_path or "").strip()
    if not folder or not os.path.isdir(folder):
        return []
    ref = now or datetime.now(timezone.utc)
    window_start = ref - timedelta(hours=2)
    window_end = ref + timedelta(days=max(1, min(90, int(days_ahead))))
    collected: List[Dict[str, str]] = []
    try:
        names = sorted(os.listdir(folder))[:30]
    except OSError:
        return []
    for name in names:
        if not name.lower().endswith(".ics"):
            continue
        full = os.path.join(folder, name)
        if not os.path.isfile(full):
            continue
        try:
            if os.path.getsize(full) > 5 * 1024 * 1024:
                continue
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                collected.extend(parse_ics_text(f.read(), source_name=name))
        except OSError:
            continue

    upcoming: List[Dict[str, str]] = []
    for ev in collected:
        try:
            dt = datetime.fromisoformat(ev["start"])
        except Exception:
            continue
        if window_start <= dt <= window_end:
            upcoming.append(ev)
    upcoming.sort(key=lambda e: e["start"])
    return upcoming[:max_events]


def format_upcoming_calendar_brief(events: List[Dict[str, str]], *, limit: int = 4) -> str:
    if not events:
        return ""
    items = []
    for ev in events[:limit]:
        when = ev["start"].replace("T", " ")[:16]
        loc = f" @ {ev['location']}" if ev.get("location") else ""
        items.append(f"{ev['summary']} ({when}{loc})")
    return f"Upcoming calendar (read-only, {len(events)}): " + "; ".join(items)
