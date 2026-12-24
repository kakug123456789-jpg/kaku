"""Unit tests for proactive idle-unload of heavy Ollama models."""

import asyncio
import time
import unittest
from unittest.mock import AsyncMock, patch

from brain.llm.client import OllamaClient


class TestIdleUnload(unittest.TestCase):
    def test_heavy_model_unloads_after_idle_timeout(self):
        client = OllamaClient(idle_unload_minutes=15)
        client._loaded_heavy_model = "gemma4:e4b"
        client.last_model_used_at = time.time() - (16 * 60)

        with patch.object(client, "unload_model", new_callable=AsyncMock) as mock_unload:
            unloaded = asyncio.run(client.unload_if_idle())
            self.assertEqual(unloaded, "gemma4:e4b")
            mock_unload.assert_awaited_once_with("gemma4:e4b")

        st = client.get_idle_status()
        self.assertEqual(st["last_unloaded_model"], "gemma4:e4b")
        self.assertEqual(st["unload_count"], 1)

    def test_light_model_and_recent_heavy_model_not_evicted(self):
        client = OllamaClient(idle_unload_minutes=15)
        client._loaded_heavy_model = "llama3.2:3b"
        client.last_model_used_at = time.time() - (60 * 60)
        with patch.object(client, "unload_model", new_callable=AsyncMock) as mock_unload:
            self.assertIsNone(asyncio.run(client.unload_if_idle()))
            mock_unload.assert_not_awaited()

        client._loaded_heavy_model = "deepseek-r1:8b"
        client.last_model_used_at = time.time() - (5 * 60)
        with patch.object(client, "unload_model", new_callable=AsyncMock) as mock_unload:
            self.assertIsNone(asyncio.run(client.unload_if_idle()))
            mock_unload.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
