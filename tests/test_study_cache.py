"""Unit tests for adaptive Scholar mode cache TTL classification & override (Item 7)."""

import os
import time
import unittest
from unittest.mock import patch

from brain.tools.study_research import StudyResearcher


class TestStudyAdaptiveCache(unittest.TestCase):
    def test_ttl_classification_and_graceful_fallback(self):
        sr = StudyResearcher()
        self.assertEqual(sr.resolve_cache_ttl("latest AI news today"), (60.0, "volatile"))
        self.assertEqual(sr.resolve_cache_ttl("bitcoin price right now"), (60.0, "volatile"))
        self.assertEqual(sr.resolve_cache_ttl("proof of Dijkstra algorithm"), (1800.0, "reference"))
        self.assertEqual(sr.resolve_cache_ttl("CAP theorem definition"), (1800.0, "reference"))
        # Ambiguous / missing / empty fall back cleanly to static 300s default
        self.assertEqual(sr.resolve_cache_ttl(""), (300.0, "default"))
        self.assertEqual(sr.resolve_cache_ttl(None), (300.0, "default"))
        self.assertEqual(sr.resolve_cache_ttl("healthy meal ideas for studying"), (300.0, "default"))

    def test_override_and_cache_stats(self):
        sr = StudyResearcher()
        sr.set_ttl_override(120.0)
        self.assertEqual(sr.resolve_cache_ttl("latest news"), (120.0, "override"))
        self.assertEqual(sr.resolve_cache_ttl("proof of Bayes theorem"), (120.0, "override"))
        sr.set_ttl_override(None)

        with patch.dict(os.environ, {"KAKU_STUDY_CACHE_TTL_S": "45"}):
            self.assertEqual(sr.resolve_cache_ttl("CAP theorem"), (45.0, "override"))

        # Validate per-entry cache stats snapshot
        sr._cache["cap theorem"] = (time.time(), 1800.0, "reference", {"ok": True, "query": "cap theorem", "sources": []})
        stats = sr.get_cache_stats()
        self.assertEqual(stats["entries"], 1)
        self.assertEqual(stats["default_ttl_s"], 300.0)


if __name__ == "__main__":
    unittest.main()
