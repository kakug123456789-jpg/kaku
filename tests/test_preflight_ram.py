"""Unit tests for pre-flight RAM check before loading heavy Ollama models."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from brain.llm.client import OllamaClient
from brain.modes.mode_manager import ModeManager
import bridge.server as bridge_server


class TestPreflightRamCheck(unittest.TestCase):
    def test_heavy_model_warns_with_numbers_light_model_never_warns(self):
        client = OllamaClient()
        with patch.object(client, "_available_ram_gb", return_value=1.55):
            w = client.preflight_ram_check("gemma4:e4b")
            self.assertTrue(w["warning"])
            self.assertEqual(w["free_gb"], 1.55)
            self.assertEqual(w["fallback_model"], "llama3.2:3b")
            self.assertIn("1.55 GB free", w["message"])
            self.assertIn("gemma4:e4b", w["message"])

            ok_light = client.preflight_ram_check("llama3.2:3b")
            self.assertFalse(ok_light["warning"])
            self.assertTrue(ok_light["ok"])

        with patch.object(client, "_available_ram_gb", return_value=8.0):
            self.assertFalse(client.preflight_ram_check("gemma4:e4b")["warning"])

    def test_api_returns_ram_warning_unless_forced(self):
        orig = bridge_server.agent
        fake = type("_Fake", (), {})()
        fake.mode_manager = ModeManager(memory_manager=None, default_mode=1)
        fake.llm = OllamaClient()
        fake._active_model_routing = lambda: ("llama3.2:3b", (), False)
        bridge_server.agent = fake
        try:
            tc = TestClient(bridge_server.app)
            with patch.object(fake.llm, "_available_ram_gb", return_value=1.2), patch.object(
                bridge_server, "_schedule_model_transition"
            ):
                r1 = tc.post("/api/modes/model", json={"mode": 2, "model": "qwen3.5:9b"})
                self.assertEqual(r1.status_code, 200)
                self.assertTrue(r1.json().get("ram_warning"))
                self.assertEqual(fake.mode_manager.get_model_for_mode(2), "llama3.2:3b")

                r2 = tc.post("/api/modes/model", json={"mode": 2, "model": "qwen3.5:9b", "force_ram": True})
                self.assertEqual(r2.status_code, 200)
                self.assertTrue(r2.json().get("ok"))
                self.assertEqual(fake.mode_manager.get_model_for_mode(2), "qwen3.5:9b")
        finally:
            bridge_server.agent = orig


if __name__ == "__main__":
    unittest.main()
