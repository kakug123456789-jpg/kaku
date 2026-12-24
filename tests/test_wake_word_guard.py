"""Unit tests for explicit opt-in WakeWordDetector guard and honest status reporting."""

import unittest

from brain.wake_word.detector import WakeWordDetector


class TestWakeWordGuard(unittest.TestCase):
    def test_defaults_off_and_reports_honest_engine(self):
        det = WakeWordDetector(model_name="hey_kaku")
        st = det.get_status()
        self.assertFalse(st["enabled"])
        self.assertEqual(st["kill_switch"], "Ctrl+Shift+M")
        self.assertIn(st["engine"], ("openwakeword", "phrase_fallback"))
        # Disabled detector never triggers on audio bytes
        self.assertFalse(det.process_chunk(b"\x00" * 2048))

        det.set_enabled(True)
        self.assertTrue(det.get_status()["enabled"])
        det.set_enabled(False)
        self.assertFalse(det.get_status()["enabled"])

    def test_phrase_verification_word_boundaries(self):
        det = WakeWordDetector()
        self.assertTrue(det.verify_wake_phrase("Hey Kaku, brief me"))
        self.assertFalse(det.verify_wake_phrase("I ate a coconut today"))


if __name__ == "__main__":
    unittest.main()
