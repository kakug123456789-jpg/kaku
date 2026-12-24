"""Unit tests for AdaptiveVADThreshold calibration, EMA tracking, override, and fallback (Item 5)."""

import os
import unittest
from unittest.mock import patch

from bridge.audio_pipeline import AdaptiveVADThreshold, BASE_SPEECH_THRESHOLD


class TestAdaptiveVAD(unittest.TestCase):
    def test_graceful_fallback_on_missing_or_invalid_inputs(self):
        vad = AdaptiveVADThreshold(calibration_frames=5)
        self.assertEqual(vad.current_threshold(), BASE_SPEECH_THRESHOLD)
        vad.observe_ambient(float("nan"))
        vad.observe_ambient(float("inf"))
        vad.observe_ambient(-12.0)
        vad.observe_ambient(None)  # type: ignore[arg-type]
        self.assertEqual(vad.current_threshold(), BASE_SPEECH_THRESHOLD)
        self.assertFalse(vad.calibrated)

    def test_calibrates_for_quiet_and_noisy_environments(self):
        quiet = AdaptiveVADThreshold(calibration_frames=10)
        for _ in range(10):
            quiet.observe_ambient(5.0)
        self.assertTrue(quiet.calibrated)
        # Drops safely below legacy 95.0 floor to 45.0 on ultra-quiet mic
        self.assertEqual(quiet.current_threshold(), 45.0)

        noisy = AdaptiveVADThreshold(calibration_frames=10)
        for _ in range(10):
            noisy.observe_ambient(150.0)
        self.assertTrue(noisy.calibrated)
        self.assertGreater(noisy.current_threshold(), 450.0)

        # Single extreme spike does not wreck EMA floor
        before = noisy.current_threshold()
        noisy.observe_ambient(2000.0)
        self.assertLess(noisy.current_threshold() - before, 60.0)

    def test_manual_and_env_overrides(self):
        vad = AdaptiveVADThreshold(calibration_frames=5)
        for _ in range(5):
            vad.observe_ambient(20.0)
        vad.set_override(250.0)
        self.assertEqual(vad.current_threshold(), 250.0)
        self.assertEqual(vad.snapshot()["mode"], "override")
        vad.set_override(None)
        self.assertEqual(vad.snapshot()["mode"], "adaptive")

        with patch.dict(os.environ, {"KAKU_VAD_AUTO_CALIBRATE": "0"}):
            self.assertEqual(vad.current_threshold(), BASE_SPEECH_THRESHOLD)
            self.assertEqual(vad.snapshot()["mode"], "disabled")


if __name__ == "__main__":
    unittest.main()
