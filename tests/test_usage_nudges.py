"""Unit tests for local SQLite usage-pattern learning & dismissible nudges (Item 8)."""

import os
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager


class TestUsagePatternNudges(unittest.TestCase):
    def test_empty_and_corrupt_state_returns_no_suggestions(self):
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "u.sqlite"))
            res = mem.get_mode_usage_summary(current_overrides={}, mode_defaults={1: "llama3.2:3b"})
            self.assertEqual(res["suggestions"], [])
            self.assertEqual(res["counts"], [])

            # Corrupt dismissed list degrades gracefully
            mem.set_preference("dismissed_mode_nudges", "{not-json")
            self.assertEqual(mem._get_dismissed_nudges(), set())

    def test_threshold_override_respect_dismissal_and_reset(self):
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "u2.sqlite"))
            defaults = {2: "llama3.2:3b", 3: "gemma4:e4b"}

            # 4 switches < threshold 5 -> no nudge
            for _ in range(4):
                mem.record_mode_model_switch(2, "llama3.2:3b", "qwen2.5-coder:7b")
            self.assertEqual(
                mem.get_mode_usage_summary(min_switches=5, mode_defaults=defaults)["suggestions"],
                [],
            )

            # 5th switch triggers suggestion (never auto-applies)
            mem.record_mode_model_switch(2, "llama3.2:3b", "qwen2.5-coder:7b")
            summary = mem.get_mode_usage_summary(min_switches=5, mode_defaults=defaults)
            self.assertEqual(len(summary["suggestions"]), 1)
            self.assertEqual(summary["suggestions"][0]["suggested_model"], "qwen2.5-coder:7b")
            self.assertEqual(summary["suggestions"][0]["count"], 5)

            # Respects existing mode_model_overrides (no nudge if already overridden)
            overridden = mem.get_mode_usage_summary(
                min_switches=5,
                current_overrides={2: "qwen2.5-coder:7b"},
                mode_defaults=defaults,
            )
            self.assertEqual(overridden["suggestions"], [])

            # Dismiss persists & stays hidden from user facts list
            mem.dismiss_mode_nudge(2, "qwen2.5-coder:7b")
            self.assertEqual(
                mem.get_mode_usage_summary(min_switches=5, mode_defaults=defaults)["suggestions"],
                [],
            )
            self.assertFalse(any(f["key"] == "dismissed_mode_nudges" for f in mem.list_user_facts()))

            # Reset clears history and dismissed state
            mem.reset_mode_usage()
            reset_summary = mem.get_mode_usage_summary(min_switches=5, mode_defaults=defaults)
            self.assertEqual(reset_summary["counts"], [])
            self.assertEqual(reset_summary["suggestions"], [])

    def test_contextual_goal_nudges_reuse_shared_dismiss_store(self):
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "gn.sqlite"))
            goals = [
                {"id": "g1", "text": "Fix VAD threshold bug", "status": "open", "linked_project": "KAKU"},
                {"id": "g2", "text": "Review graph theory proof", "status": "in_progress", "linked_project": "DSA"},
            ]
            # Mode 1 (Lockdown) does not emit goal nudges
            self.assertEqual(mem.get_contextual_goal_nudges(mode_id=1, goals=goals), [])
            # Mode 4 (Builder) matches KAKU/VAD goal
            b_nudges = mem.get_contextual_goal_nudges(mode_id=4, goals=goals)
            self.assertEqual(len(b_nudges), 1)
            self.assertEqual(b_nudges[0]["goal_id"], "g1")
            # Mode 3 (Scholar) matches DSA/proof goal
            s_nudges = mem.get_contextual_goal_nudges(mode_id=3, goals=goals)
            self.assertEqual(len(s_nudges), 1)
            self.assertEqual(s_nudges[0]["goal_id"], "g2")

            # Dismissing via shared store hides only that nudge
            mem.dismiss_nudge_key(b_nudges[0]["dismiss_key"])
            self.assertEqual(mem.get_contextual_goal_nudges(mode_id=4, goals=goals), [])
            self.assertEqual(len(mem.get_contextual_goal_nudges(mode_id=3, goals=goals)), 1)
            # Reset clears goal nudge dismissals too
            mem.reset_mode_usage()
            self.assertEqual(len(mem.get_contextual_goal_nudges(mode_id=4, goals=goals)), 1)


if __name__ == "__main__":
    unittest.main()
