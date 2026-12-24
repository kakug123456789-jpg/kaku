"""Unit tests for opt-in mock interview history and repeat-avoidance tracking."""

import os
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager
from brain.memory.practice import PracticeStore


class TestMockInterview(unittest.TestCase):
    def test_log_repeat_tracking_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            mm = MemoryManager(db_path=os.path.join(td, "iv.sqlite"))
            ps = PracticeStore(mm)

            r1 = ps.log_interview(
                topic="Transformers",
                difficulty="medium",
                question="Why do we scale dot-product attention by sqrt(d_k)?",
                answer="To prevent large logits from saturating softmax.",
                feedback="Strong intuition; mention variance = d_k.",
            )
            ps.log_interview(
                topic="Transformers",
                difficulty="hard",
                question="Compare RoPE vs sinusoidal positional encodings.",
                answer="RoPE encodes relative positions via rotation.",
                feedback="Good summary.",
            )
            ps.log_interview(
                topic="SQL",
                difficulty="easy",
                question="Explain INNER JOIN vs LEFT JOIN.",
            )

            seen = ps.recent_interview_questions("transformers")
            self.assertEqual(len(seen), 2)
            self.assertTrue(any("RoPE" in q for q in seen))
            self.assertFalse(any("JOIN" in q for q in seen))

            self.assertTrue(ps.delete_interview(r1["id"]))
            self.assertEqual(len(ps.recent_interview_questions("transformers")), 1)
            self.assertEqual(len(ps.list_interviews()), 2)


if __name__ == "__main__":
    unittest.main()
