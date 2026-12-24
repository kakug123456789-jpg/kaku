"""Unit tests for KAKU autonomic vitals, circuit breaker, WAL health check & rolling backups."""

import os
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

from brain.llm.client import OllamaClient
from brain.memory.memory_manager import MemoryManager
import bridge.server as bridge_server


class TestVitalsAndResilience(unittest.TestCase):
    def test_memory_health_optimize_and_rolling_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "kaku.sqlite")
            backup_dir = os.path.join(tmp, "backups")
            mem = MemoryManager(db_path=db_path)
            mem.add_message("user", "Internal organ health test")

            hc = mem.health_check()
            self.assertTrue(hc["ok"])
            self.assertEqual(hc["journal_mode"], "wal")
            self.assertEqual(hc["integrity"], "ok")
            self.assertTrue(mem.optimize_and_check())

            for i in range(4):
                p = mem.backup_database(backup_dir, max_backups=2)
                self.assertTrue(p and os.path.isfile(p))
                time.sleep(0.05)

            kept = [f for f in os.listdir(backup_dir) if f.endswith(".sqlite")]
            self.assertLessEqual(len(kept), 2)

    def test_llm_circuit_breaker_opens_and_resets(self):
        client = OllamaClient()
        self.assertEqual(client.circuit_state(), "closed")
        client._record_failure()
        client._record_failure()
        self.assertEqual(client.circuit_state(), "closed")
        client._record_failure()
        self.assertEqual(client.circuit_state(), "open")
        client.reset_circuit()
        self.assertEqual(client.circuit_state(), "closed")

    def test_audio_pipeline_turn_age_tracking(self):
        ap = bridge_server.audio_pipeline
        ap.turn_in_progress = False
        ap.turn_started_at = None
        self.assertEqual(ap.current_turn_age_s(), 0.0)
        ap.turn_in_progress = True
        ap.turn_started_at = time.time() - 12.0
        self.assertGreaterEqual(ap.current_turn_age_s(), 11.0)
        ap.turn_in_progress = False
        ap.turn_started_at = None

    def test_vitals_and_heal_api_endpoints(self):
        client = TestClient(bridge_server.app)
        vr = client.get("/api/vitals")
        self.assertEqual(vr.status_code, 200)
        data = vr.json()
        self.assertIn("score", data)
        self.assertIn("organs", data)
        self.assertGreaterEqual(data["score"], 0)
        self.assertLessEqual(data["score"], 100)

        hr = client.post("/api/vitals/heal")
        self.assertEqual(hr.status_code, 200)
        self.assertIn("actions", hr.json())

    def test_stream_circuit_breaker_and_mid_stream_crash(self):
        import asyncio
        from unittest.mock import patch
        import httpx

        client = OllamaClient()
        # Open circuit -> stream_response returns cooling-down message without hitting network
        for _ in range(3):
            client._record_failure()

        async def _consume_open():
            return [t async for t in client.stream_response([{"role": "user", "content": "hi"}])]

        out = asyncio.run(_consume_open())
        self.assertTrue(out and "cooling down" in out[0].lower())

        # Closed circuit + mid-stream ReadError records failure cleanly
        client.reset_circuit()

        class _BoomStream:
            async def __aenter__(self):
                raise httpx.ReadError("connection reset mid-stream")

            async def __aexit__(self, *_args):
                return False

        class _FakeAsyncClient:
            def stream(self, *_args, **_kwargs):
                return _BoomStream()

        async def _run_boom():
            with patch.object(client, "resolve_model", return_value="llama3.2:3b"), \
                 patch.object(client, "_get_client", return_value=_FakeAsyncClient()):
                async for _ in client.stream_response([{"role": "user", "content": "hi"}]):
                    pass

        with self.assertRaises(httpx.ReadError):
            asyncio.run(_run_boom())
        self.assertEqual(client._cb_failures, 1)

    def test_ram_pressure_auto_downgrades_heavy_model(self):
        from unittest.mock import patch

        client = OllamaClient()
        client._min_free_ram_gb = 1.5
        avail = ["gemma4:e4b", "llama3.2:3b", "deepseek-r1:8b"]
        with patch.object(client, "_available_ram_gb", return_value=0.9):
            chosen = client._apply_ram_guard("gemma4:e4b", avail)
            self.assertEqual(chosen, "llama3.2:3b")
            self.assertIn("auto-downgraded", client.last_ram_downgrade_note)
        with patch.object(client, "_available_ram_gb", return_value=6.0):
            self.assertEqual(client._apply_ram_guard("gemma4:e4b", avail), "gemma4:e4b")
            self.assertEqual(client.last_ram_downgrade_note, "")

    def test_atomic_write_survives_disk_full_without_corrupting_file(self):
        from unittest.mock import patch
        from brain.tools.project_studio import ProjectStudio

        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "important.py")
            with open(target, "w", encoding="utf-8") as f:
                f.write("ORIGINAL_DATA = True\n")
            with patch("brain.tools.project_studio.os.fsync", side_effect=OSError(28, "No space left on device")):
                st, _msg = ProjectStudio.write_project_file(target, "CORRUPTED", overwrite=True)
            self.assertEqual(st, "blocked")
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "ORIGINAL_DATA = True\n")
            self.assertEqual([n for n in os.listdir(td) if n.startswith(".kaku_tmp_")], [])

    def test_watchdog_recovers_wedged_turn(self):
        import asyncio
        from unittest.mock import AsyncMock, patch

        ap = bridge_server.audio_pipeline
        prev_rec = ap.watchdog_recoveries
        ap.turn_in_progress = True
        ap.turn_started_at = time.time() - 200.0

        async def _run_once():
            with patch.object(ap, "interrupt_speaking", new_callable=AsyncMock) as mock_int, \
                 patch("bridge.audio_pipeline.asyncio.sleep", side_effect=[None, asyncio.CancelledError()]):
                await ap.run_watchdog(interval_s=0.01, max_turn_s=60.0)
                return mock_int.called

        try:
            recovered = asyncio.run(_run_once())
            self.assertTrue(recovered)
            self.assertEqual(ap.watchdog_recoveries, prev_rec + 1)
        finally:
            ap.turn_in_progress = False
            ap.turn_started_at = None
            ap.watchdog_recoveries = prev_rec


if __name__ == "__main__":
    unittest.main()
