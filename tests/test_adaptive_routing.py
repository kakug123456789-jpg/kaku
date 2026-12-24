"""Unit tests for adaptive complexity-based model routing (Item 4)."""

import os
import tempfile
import unittest
from unittest.mock import patch

from brain.agent.core import KakuAgent
from brain.llm.catalog import classify_query_complexity
from brain.memory.memory_manager import MemoryManager
from brain.modes.mode_manager import ModeManager


def _make_stub_agent(mem: MemoryManager, mode_id: int = 3) -> KakuAgent:
    agent = object.__new__(KakuAgent)
    agent.memory = mem
    agent.mode_manager = ModeManager(memory_manager=mem, default_mode=mode_id)
    agent.mode_manager.set_mode(mode_id)
    agent.last_routing_decision = {}
    return agent


class TestAdaptiveRouting(unittest.TestCase):
    def test_classifier_graceful_fallback_on_missing_or_ambiguous_inputs(self):
        for bad in (None, "", "   "):
            res = classify_query_complexity(bad)
            self.assertEqual(res["tier"], "normal")
            self.assertIsNone(res["recommended_model"])

        # Ambiguous medium-length non-technical sentence falls back to static default
        mid = classify_query_complexity(
            "Can you tell me a few practical ways to organize my weekly desk routine and plan lunches?"
        )
        self.assertEqual(mid["tier"], "normal")
        self.assertIsNone(mid["recommended_model"])

    def test_classifier_routes_trivial_and_hard_queries(self):
        triv = classify_query_complexity("Hello!")
        self.assertEqual(triv["tier"], "trivial")
        self.assertEqual(triv["recommended_model"], "llama3.2:3b")

        math_q = classify_query_complexity("Prove ∀n ≥ 1 that ∑ i = n(n+1)/2 by mathematical induction")
        self.assertEqual(math_q["tier"], "hard")
        self.assertEqual(math_q["recommended_model"], "deepseek-r1:8b")
        self.assertTrue(math_q["think"])

        long_q = classify_query_complexity(
            "Please evaluate the broader organizational and educational impacts of hybrid remote teams "
            "across three departments over the past two years. " * 6,
            conversation_depth=12,
        )
        self.assertEqual(long_q["tier"], "hard")
        self.assertEqual(long_q["recommended_model"], "qwen3.5:9b")

    def test_agent_honors_user_override_and_adaptive_toggle(self):
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "route.sqlite"))
            agent = _make_stub_agent(mem, mode_id=3)  # default: gemma4:e4b

            # Trivial query in Mode 3 routes down to llama3.2:3b
            model, _fbs, think = agent._active_model_routing("thanks!")
            self.assertEqual(model, "llama3.2:3b")
            self.assertFalse(think)
            self.assertEqual(agent.last_routing_decision["source"], "adaptive")

            # Explicit per-mode override is NEVER silently overridden
            agent.mode_manager.set_mode_model(3, "qwen2.5-coder:7b")
            model, _fbs, _think = agent._active_model_routing("thanks!")
            self.assertEqual(model, "qwen2.5-coder:7b")
            self.assertEqual(agent.last_routing_decision["source"], "user_override")

            # Reset override, disable adaptive routing via SQLite preference -> falls back to static default
            agent.mode_manager.set_mode_model(3, "")
            agent.set_adaptive_routing(False)
            model, _fbs, _think = agent._active_model_routing("thanks!")
            self.assertEqual(model, "gemma4:e4b")
            self.assertEqual(agent.last_routing_decision["source"], "adaptive_disabled")

            # Env var override also disables cleanly
            agent.set_adaptive_routing(True)
            with patch.dict(os.environ, {"KAKU_ADAPTIVE_ROUTING": "0"}):
                model, _fbs, _think = agent._active_model_routing("hello")
                self.assertEqual(model, "gemma4:e4b")
                self.assertEqual(agent.last_routing_decision["source"], "adaptive_disabled")

            # Internal preference key never leaks into Saved Memories list
            self.assertFalse(any(f["key"] == "adaptive_routing" for f in mem.list_user_facts()))


if __name__ == "__main__":
    unittest.main()
