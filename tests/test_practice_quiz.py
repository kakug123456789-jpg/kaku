"""Unit tests for /quiz flashcard generation parsing and weak-area tracking."""

import os
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager
from brain.memory.practice import PracticeStore
from bridge.routes_study import _parse_cards_json


class TestPracticeQuiz(unittest.TestCase):
    def test_parse_cards_json_and_fallback(self):
        raw_json = 'Here are cards:\n[{"q": "What is ReLU?", "a": "max(0, x)."}, {"q": "Why LayerNorm?", "a": "Stabilizes activations."}]'
        cards = _parse_cards_json(raw_json, 5)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["q"], "What is ReLU?")

        raw_txt = "Q1: Define softmax.\nA1: Exponentiates and normalizes logits.\nQ2: What is Adam?\nA2: Adaptive moment optimizer."
        cards2 = _parse_cards_json(raw_txt, 5)
        self.assertEqual(len(cards2), 2)
        self.assertIn("softmax", cards2[0]["q"])

    def test_log_weak_areas_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            mm = MemoryManager(db_path=os.path.join(td, "q.sqlite"))
            ps = PracticeStore(mm)
            a1 = ps.log_quiz_attempt("Backprop", "Explain chain rule", "incorrect")
            ps.log_quiz_attempt("Backprop", "Define vanishing gradient", "correct")
            ps.log_quiz_attempt("Transformers", "Why sqrt(d_k)?", "incorrect")
            ps.log_quiz_attempt("SQL", "Difference WHERE vs HAVING", "correct")

            weak = ps.get_weak_areas()
            self.assertEqual(weak[0]["topic"], "Transformers")
            self.assertEqual(weak[0]["miss_rate"], 1.0)
            self.assertEqual(weak[1]["topic"], "Backprop")
            self.assertEqual(weak[1]["missed"], 1)
            self.assertEqual(weak[1]["attempts"], 2)

            txt = ps.format_weak_areas_text()
            self.assertIn("Transformers", txt)
            self.assertIn("missed 1/1", txt)

            self.assertTrue(ps.delete_quiz_attempt(a1["id"]))
            self.assertFalse(ps.delete_quiz_attempt("nonexistent"))


if __name__ == "__main__":
    unittest.main()
