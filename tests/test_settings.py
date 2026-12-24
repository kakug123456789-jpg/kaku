"""Unit tests for Pydantic v2 typed configuration schema (`config.settings`)."""

import os
import tempfile
import unittest

from config.settings import KakuSettings, load_settings


class TestSettings(unittest.TestCase):
    def test_load_default_repo_config(self):
        cfg = load_settings("config/default_config.yaml")
        self.assertIsInstance(cfg, KakuSettings)
        self.assertEqual(cfg.network.port, 8765)
        self.assertEqual(cfg.stt.model_size, "small.en")
        self.assertGreaterEqual(cfg.llm.max_tokens, 32)
        self.assertEqual(cfg.llm.embed_model, "nomic-embed-text:v1.5")

    def test_missing_file_returns_defaults(self):
        cfg = load_settings("config/does_not_exist_12345.yaml")
        self.assertIsInstance(cfg, KakuSettings)
        self.assertEqual(cfg.system.name, "KAKU")
        self.assertEqual(cfg.tts.speed, 1.08)

    def test_invalid_port_falls_back_cleanly(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as tmp:
            tmp.write("network:\n  port: 999999\n")
            path = tmp.name
        try:
            cfg = load_settings(path)
            self.assertEqual(cfg.network.port, 8765)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
