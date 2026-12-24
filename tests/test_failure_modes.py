"""First-class failure-mode tests: Ollama down, SQLite locked/corrupt, ENOSPC writes, no GPU."""

import asyncio
import errno
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from brain.agent.planner import TaskPlanner
from brain.llm.client import OllamaClient
from brain.memory.goals import GoalsStore
from brain.memory.memory_manager import MemoryManager, format_sqlite_recovery_message
from brain.modes.mode_manager import ModeManager
from bridge.media import index_study_path
from bridge.state import BridgeMetrics, ConnectionManager
from bridge.vitals import collect_vitals


class _MockNoGpuAudio:
    turn_in_progress = False
    watchdog_recoveries = 0

    def current_turn_age_s(self):
        return 0.0

    def get_vad_status(self):
        return {"threshold": 95, "mode": "adaptive"}


class TestFirstClassFailureModes(unittest.TestCase):
    def test_ollama_offline_degrades_gracefully_in_lockdown(self):
        mm = ModeManager(memory_manager=None, default_mode=1)
        self.assertEqual(mm.active_mode_id, 1)
        self.assertFalse(mm.current.allow_mic)
        self.assertFalse(mm.current.allow_speaker)

        llm = OllamaClient(base_url="http://127.0.0.1:1")
        with patch.object(llm, "_get_client") as mock_gc:
            fake_cli = AsyncMock()
            fake_cli.get.side_effect = httpx.ConnectError("Connection refused")
            fake_cli.post.side_effect = httpx.ConnectError("Connection refused")
            mock_gc.return_value = fake_cli

            self.assertFalse(asyncio.run(llm.check_health()))
            with patch("brain.llm.client.asyncio.sleep", new_callable=AsyncMock):
                reply = asyncio.run(llm.generate_response([{"role": "user", "content": "hi"}]))
            self.assertIn("ollama", reply.lower())

    def test_sqlite_corrupted_and_locked_recovery_messages(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "kaku_memory.sqlite")
            with open(db_path, "wb") as f:
                f.write(b"NOT A SQLITE DATABASE" * 100)

            # Without backup: honestly reports automatic recovery is impossible
            with self.assertRaises(RuntimeError) as ctx_no_bak:
                MemoryManager(db_path=db_path)
            self.assertIn("no rolling backups", str(ctx_no_bak.exception).lower())

            # With rolling backup: points directly at newest backup filename
            bak_dir = os.path.join(td, "backups")
            os.makedirs(bak_dir, exist_ok=True)
            with open(os.path.join(bak_dir, "kaku_memory_20261224_120000.sqlite"), "wb") as f:
                f.write(b"backup")
            with self.assertRaises(RuntimeError) as ctx_bak:
                MemoryManager(db_path=db_path)
            self.assertIn("kaku_memory_20261224_120000.sqlite", str(ctx_bak.exception))

            # Locked database hint
            lock_msg = format_sqlite_recovery_message(db_path, sqlite3.OperationalError("database is locked"))
            self.assertIn("locked", lock_msg.lower())

    def test_enospc_across_goals_plans_and_study_ingest(self):
        with tempfile.TemporaryDirectory() as td:
            mm = MemoryManager(db_path=os.path.join(td, "enospc.sqlite"))
            goals = GoalsStore(mm)
            planner = TaskPlanner(mm)

            goals.add_goal("Existing safe goal")
            with patch.object(mm, "_connect", side_effect=OSError(errno.ENOSPC, "No space left on device")):
                with self.assertRaises(OSError) as g_err:
                    goals.add_goal("Should not corrupt")
                self.assertEqual(g_err.exception.errno, errno.ENOSPC)
                with self.assertRaises(OSError) as p_err:
                    planner.create_plan("Build API and add tests", mode_id=4)
                self.assertEqual(p_err.exception.errno, errno.ENOSPC)

            # Existing goal intact after failed ENOSPC writes
            self.assertEqual(len(goals.list_goals()), 1)
            self.assertEqual(goals.list_goals()[0]["text"], "Existing safe goal")

            # Study ingest handles ENOSPC during embedding storage cleanly without crashing
            note_path = os.path.join(td, "ml_note.md")
            with open(note_path, "w", encoding="utf-8") as f:
                f.write("Gradient descent minimizes convex loss functions iteratively.")

            fake_agent = type("_A", (), {})()
            fake_agent.memory = mm
            fake_agent.studio = type("_S", (), {"resolve_path": lambda _, p: p, "_is_safe_path": lambda _, p: True})()
            fake_agent.llm = type("_L", (), {"embed_text": AsyncMock(return_value=[1.0, 0.0, 0.0])})()
            with patch.object(mm, "store_embedding", side_effect=OSError(errno.ENOSPC, "No space left on device")):
                res = asyncio.run(index_study_path(fake_agent, note_path))
            self.assertTrue(res["ok"])
            self.assertEqual(res["indexed_chunks"], 0)

    def test_no_gpu_surfaces_cpu_fallback_note_in_vitals(self):
        fake_agent = type("_A", (), {})()
        fake_agent.mode_manager = ModeManager(memory_manager=None, default_mode=1)
        fake_agent.llm = type(
            "_L",
            (),
            {
                "check_health": AsyncMock(return_value=True),
                "circuit_state": lambda _: "closed",
                "active_model": "llama3.2:3b",
            },
        )()
        fake_agent._active_model_routing = lambda: ("llama3.2:3b", (), False)
        fake_agent.stt = None
        fake_agent.tts = None
        fake_agent.memory = type(
            "_M",
            (),
            {
                "db_path": "mem.sqlite",
                "health_check": lambda _: {"ok": True, "journal_mode": "wal", "integrity": "ok", "semantic_vectors": 0},
            },
        )()

        with patch("bridge.vitals._probe_gpu_vram", return_value={"available": False}):
            data = asyncio.run(
                collect_vitals(
                    fake_agent,
                    ConnectionManager(),
                    _MockNoGpuAudio(),
                    BridgeMetrics(),
                    os.getcwd(),
                    force_refresh=True,
                )
            )
        self.assertFalse(data["organs"]["gpu"]["available"])
        self.assertIn("cpu", data["organs"]["gpu"]["cpu_fallback_note"].lower())
        self.assertTrue(any("cpu" in issue.lower() for issue in data["issues"]))


if __name__ == "__main__":
    unittest.main()
