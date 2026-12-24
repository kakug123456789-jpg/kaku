"""Unit tests for hybrid RAG reranking (recency + keyword overlap) and config loading (Item 6)."""

import os
import tempfile
import unittest

from brain.memory.memory_manager import MemoryManager
from config.settings import load_settings


class TestHybridRAGReranking(unittest.TestCase):
    def test_config_exposes_reranking_weights(self):
        cfg = load_settings("config/default_config.yaml")
        self.assertAlmostEqual(cfg.memory.rag_cosine_weight, 0.78)
        self.assertAlmostEqual(cfg.memory.rag_recency_weight, 0.10)
        self.assertAlmostEqual(cfg.memory.rag_keyword_weight, 0.12)
        self.assertAlmostEqual(cfg.memory.rag_recency_half_life_days, 14.0)

    def test_keyword_overlap_and_recency_rerank_ties(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "rag.sqlite")
            mem = MemoryManager(
                db_path=db,
                rag_cosine_weight=0.70,
                rag_recency_weight=0.15,
                rag_keyword_weight=0.15,
                rag_recency_half_life_days=7.0,
            )
            vec = [1.0, 0.0, 0.0, 0.0]
            mem.store_embedding("note", "old_generic", "General discussion of programming", vec)
            mem.store_embedding("note", "match_kw", "Dijkstra shortest path graph algorithm notes", vec)
            # Age the generic row by 60 days so recency clearly favors the newer row
            with mem._connect() as conn:
                conn.execute(
                    "UPDATE semantic_memory SET created_at = datetime('now', '-60 days') WHERE source_ref = 'old_generic'"
                )
            # Force reload so DB timestamp is parsed
            mem._vec_cache = None

            hits = mem.search_semantic(vec, top_k=2, min_score=0.4, query_text="Dijkstra algorithm")
            self.assertEqual(len(hits), 2)
            self.assertEqual(hits[0]["source_ref"], "match_kw")
            self.assertGreater(hits[0]["score"], hits[1]["score"])
            self.assertEqual(hits[0]["keyword_overlap"], 1.0)
            self.assertLess(hits[1]["recency"], 0.1)

    def test_graceful_fallback_without_query_or_timestamps(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "rag_fb.sqlite")
            mem = MemoryManager(db_path=db)
            mem.store_embedding("note", "only", "Transformer attention math", [0.0, 1.0, 0.0, 0.0])
            with mem._connect() as conn:
                conn.execute("UPDATE semantic_memory SET created_at = 'corrupt-ts'")
            mem._vec_cache = None

            hits = mem.search_semantic([0.0, 1.0, 0.0, 0.0], top_k=1, min_score=0.4, query_text="")
            self.assertEqual(len(hits), 1)
            self.assertAlmostEqual(hits[0]["score"], 1.0, places=3)
            self.assertAlmostEqual(hits[0]["cosine"], 1.0, places=3)


if __name__ == "__main__":
    unittest.main()
