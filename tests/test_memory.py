"""Unit tests for WAL-hardened SQLite MemoryManager & semantic vector search."""

import os
import sqlite3
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager


class TestMemoryManager(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test_kaku.sqlite")
        self.mem = MemoryManager(db_path=self.db_path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_wal_mode_and_indexes_enabled(self):
        conn = sqlite3.connect(self.db_path)
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(mode.lower(), "wal")
            indexes = {row[1] for row in conn.execute("PRAGMA index_list(conversation_history)").fetchall()}
            self.assertIn("idx_conv_session_id", indexes)
        finally:
            conn.close()

    def test_session_history_and_preferences(self):
        self.mem.set_user_name("Kanishk")
        self.assertEqual(self.mem.get_user_name(), "Kanishk")
        self.mem.set_preference("active_mode", "4")
        self.assertEqual(self.mem.get_preference("active_mode"), "4")

        self.mem.add_message("user", "What is dynamic programming?")
        self.mem.add_message("assistant", "It caches overlapping subproblems.")
        hits = self.mem.search_history("dynamic programming")
        self.assertEqual(len(hits), 1)

        old_sid = self.mem.current_session_id
        new_sid = self.mem.start_fresh_session()
        self.assertNotEqual(old_sid, new_sid)

    def test_semantic_vector_upsert_and_cosine_search(self):
        self.mem.store_embedding("note", "dp.md#0", "Old DP note", [1.0, 0.0, 0.0, 0.0])
        self.mem.store_embedding("note", "dp.md#0", "Updated DP memoization note", [0.9, 0.1, 0.0, 0.0])
        self.mem.store_embedding("note", "net.md#0", "TCP three-way handshake", [0.0, 0.0, 1.0, 0.0])

        stats = self.mem.get_stats()
        self.assertEqual(stats["semantic_vectors"], 2)

        results = self.mem.search_semantic([1.0, 0.0, 0.0, 0.0], top_k=2, min_score=0.5)
        self.assertEqual(len(results), 1)
        self.assertIn("Updated DP memoization", results[0]["content"])

    def test_thread_lifecycle_rename_export_delete(self):
        self.mem.add_message("user", "Explain recursion cleanly")
        self.mem.add_message("assistant", "A function calling itself with a base case.")
        sid = self.mem.current_session_id

        threads = self.mem.list_sessions(limit=10)
        self.assertTrue(any(t["session_id"] == sid for t in threads))

        self.assertTrue(self.mem.rename_session(sid, "Recursion Notes"))
        renamed = next(t for t in self.mem.list_sessions(limit=10) if t["session_id"] == sid)
        self.assertEqual(renamed["title"], "Recursion Notes")

        md = self.mem.export_session_markdown(sid)
        self.assertIn("## You", md)
        self.assertIn("Explain recursion cleanly", md)

        self.assertTrue(self.mem.delete_session(sid))
        self.assertNotEqual(self.mem.current_session_id, sid)


if __name__ == "__main__":
    unittest.main()
