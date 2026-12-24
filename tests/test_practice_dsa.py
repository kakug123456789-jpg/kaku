"""Unit tests for DSA practice log parsing, CRUD, and combined weak-area summary."""

import os
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager
from brain.memory.practice import PracticeStore, parse_dsa_log_command


class TestPracticeDsa(unittest.TestCase):
    def test_parse_nl_dsa_log_command(self):
        p1 = parse_dsa_log_command("log: solved two-pointer problem, medium, got it")
        self.assertIsNotNone(p1)
        self.assertEqual(p1["topic"], "two-pointer")
        self.assertEqual(p1["difficulty"], "medium")
        self.assertEqual(p1["outcome"], "solved")

        p2 = parse_dsa_log_command("log: dp knapsack, hard, missed")
        self.assertEqual(p2["difficulty"], "hard")
        self.assertEqual(p2["outcome"], "missed")

        self.assertIsNone(parse_dsa_log_command("Explain two-pointer technique"))

    def test_dsa_crud_and_combined_weak_areas(self):
        with tempfile.TemporaryDirectory() as td:
            mm = MemoryManager(db_path=os.path.join(td, "dsa.sqlite"))
            ps = PracticeStore(mm)
            rec = ps.log_dsa("dynamic programming", "hard", "missed", "0/1 knapsack")
            ps.log_dsa("arrays", "easy", "solved")
            ps.log_quiz_attempt("attention", "Why divide by sqrt(d_k)?", "incorrect")

            self.assertEqual(len(ps.list_dsa_logs()), 2)
            weak = ps.get_weak_areas()
            sources = {w["source"] for w in weak}
            self.assertEqual(sources, {"quiz", "dsa"})
            self.assertTrue(ps.delete_dsa_log(rec["id"]))
            self.assertEqual(len(ps.list_dsa_logs()), 1)


if __name__ == "__main__":
    unittest.main()
