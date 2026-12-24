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


if __name__ == "__main__":
    unittest.main()
