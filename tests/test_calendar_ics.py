"""Unit tests for read-only local .ics calendar importer (Item 1)."""

import os
import tempfile
import unittest
from datetime import datetime, timezone

from brain.memory.calendar_ics import format_upcoming_calendar_brief, load_upcoming_ics_events, parse_ics_text

_SAMPLE_ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:ev1@uni
DTSTART:20261225T100000Z
SUMMARY:ML Midsem Exam
LOCATION:Hall B
END:VEVENT
BEGIN:VEVENT
UID:ev2@uni
DTSTART:20261220T090000Z
SUMMARY:Past Lecture
END:VEVENT
END:VCALENDAR
"""


class TestCalendarICS(unittest.TestCase):
    def test_parses_and_filters_upcoming_read_only(self):
        events = parse_ics_text(_SAMPLE_ICS, source_name="uni.ics")
        self.assertEqual(len(events), 2)

        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "uni.ics")
            with open(p, "w", encoding="utf-8") as f:
                f.write(_SAMPLE_ICS)
            now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
            upcoming = load_upcoming_ics_events(td, days_ahead=7, now=now)
            self.assertEqual(len(upcoming), 1)
            self.assertEqual(upcoming[0]["summary"], "ML Midsem Exam")
            brief = format_upcoming_calendar_brief(upcoming)
            self.assertIn("Upcoming calendar (read-only, 1)", brief)
            self.assertIn("Hall B", brief)

        # Missing folder degrades gracefully
        self.assertEqual(load_upcoming_ics_events("does_not_exist_ics_dir"), [])


if __name__ == "__main__":
    unittest.main()
