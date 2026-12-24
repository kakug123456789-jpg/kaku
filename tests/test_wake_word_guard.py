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

    def test_fallback_when_openwakeword_missing(self):
        import builtins
        from unittest.mock import patch

        orig_import = builtins.__import__

        def _block_oww(name, *args, **kwargs):
            if name == "openwakeword" or name.startswith("openwakeword."):
                raise ImportError("simulated missing openwakeword")
            return orig_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=_block_oww):
            det = WakeWordDetector(model_name="hey_kaku")
        st = det.get_status()
        self.assertEqual(st["engine"], "phrase_fallback")
        self.assertFalse(st["model_loaded"])
        self.assertIn("false_positive_note", st)

    def test_real_openwakeword_onnx_silence_no_false_positive(self):
        det = WakeWordDetector(model_name="hey_kaku", enabled=True)
        st = det.get_status()
        if st["engine"] == "openwakeword":
            # 1280 samples of silence (80 ms @ 16 kHz) must not trigger
            self.assertFalse(det.process_chunk(b"\x00" * 2560))
            self.assertIn("triggers=0", st["false_positive_note"])


if __name__ == "__main__":
    unittest.main()
