"""Unit tests for natural-language due-date parser (Item 5)."""

import unittest
from datetime import datetime, timezone

from brain.memory.date_parse import parse_due_date


class TestDateParse(unittest.TestCase):
    def setUp(self):
        # Thursday 2026-12-24 10:00 UTC
        self.now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)

    def test_relative_and_explicit_dates(self):
        r1 = parse_due_date("remind me in 30 minutes to stretch", now=self.now)
        self.assertEqual(r1["status"], "parsed")
        self.assertEqual(r1["due_at"], "2026-12-24T10:30:00+00:00")

        r2 = parse_due_date("remind me tomorrow at 9am to study", now=self.now)
        self.assertEqual(r2["due_at"], "2026-12-25T09:00:00+00:00")

        r3 = parse_due_date("remind me at 5pm to review PR", now=self.now)
        self.assertEqual(r3["due_at"], "2026-12-24T17:00:00+00:00")

        r4 = parse_due_date("goal: finish report 2026-12-30 14:15", now=self.now)
        self.assertEqual(r4["due_at"], "2026-12-30T14:15:00+00:00")

        r5 = parse_due_date("remind me next monday at 8am to plan sprint", now=self.now)
        self.assertEqual(r5["due_at"], "2026-12-28T08:00:00+00:00")

    def test_ambiguous_never_guesses_silently(self):
        for phrase in ("remind me soon to refactor", "remind me later to email", "remind me next week to study"):
            res = parse_due_date(phrase, now=self.now)
            self.assertEqual(res["status"], "ambiguous")
            self.assertIsNone(res["due_at"])
            self.assertTrue(bool(res["clarify"]))

        # Past time today triggers clarification rather than silently shifting
        past = parse_due_date("remind me today at 8am to check logs", now=self.now)
        self.assertEqual(past["status"], "ambiguous")
        self.assertIsNone(past["due_at"])

        # Empty/no-date returns status='none'
        self.assertEqual(parse_due_date("", now=self.now)["status"], "none")
        self.assertEqual(parse_due_date("fix the VAD bug", now=self.now)["status"], "none")


if __name__ == "__main__":
    unittest.main()
