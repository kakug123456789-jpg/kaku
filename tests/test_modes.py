"""Unit tests for KAKU 4-mode progressive capability matrix, auto-reasoning routing, and prompts."""

import unittest

from brain.agent.prompts import (
    build_mode_system_prompt,
    build_multimodal_system_prompt,
    effective_max_tokens,
    extract_action_tag,
    is_deep_reasoning_query,
    is_error_reply,
    sanitize_reply,
    to_speech_text,
)
from brain.modes.mode_manager import MODE_SPECS, ModeManager


class TestModesAndPrompts(unittest.TestCase):
    def test_all_four_modes_defined(self):
        self.assertEqual(sorted(MODE_SPECS.keys()), [1, 2, 3, 4])

    def test_mode1_blocks_peripherals_and_files(self):
        mm = ModeManager(memory_manager=None, default_mode=1)
        for cap in ("mic", "speaker", "camera", "apps", "files", "file_write", "autopilot", "internet", "multimodal"):
            ok, msg = mm.check_capability(cap)
            self.assertFalse(ok, f"Mode 1 should block {cap}")
            self.assertTrue(bool(msg))

    def test_four_mode_progressive_capabilities(self):
        # M1: Lockdown
        self.assertEqual(MODE_SPECS[1].primary_model, "llama3.2:3b")
        # M2: Assistant (Voice + Apps + Read-Only Files)
        self.assertTrue(MODE_SPECS[2].allow_mic and MODE_SPECS[2].allow_speaker and MODE_SPECS[2].allow_apps and MODE_SPECS[2].allow_files)
        self.assertFalse(MODE_SPECS[2].allow_file_write or MODE_SPECS[2].allow_internet)
        # M3: Scholar (Web Study + Multimodal Vision/Audio + Auto DeepSeek-R1)
        self.assertEqual(MODE_SPECS[3].primary_model, "gemma4:e4b")
        self.assertEqual(MODE_SPECS[3].think_mode, "auto")
        self.assertTrue(MODE_SPECS[3].allow_internet and MODE_SPECS[3].allow_multimodal)
        self.assertFalse(MODE_SPECS[3].allow_file_write)
        # M4: Builder (Code Studio + Safety-Gated Auto-Pilot)
        self.assertEqual(MODE_SPECS[4].primary_model, "qwen2.5-coder:7b")
        self.assertTrue(MODE_SPECS[4].allow_file_write and MODE_SPECS[4].allow_autopilot and MODE_SPECS[4].allow_camera)
        self.assertFalse(hasattr(MODE_SPECS[4], "allow_robotics"))

    def test_legacy_mode_preferences_migrate_cleanly(self):
        for old_val, expected in (("3", 2), ("5", 3), ("7", 4), ("8", 4), ("9", 3)):
            class _FakeMem:
                def get_preference(self, key, v=old_val):
                    return v if key == "active_mode" else None
            mm = ModeManager(memory_manager=_FakeMem(), default_mode=1)
            self.assertEqual(mm.active_mode_id, expected, f"old mode {old_val} -> {expected}")

    def test_invalid_mode_raises(self):
        mm = ModeManager(memory_manager=None, default_mode=1)
        with self.assertRaises(ValueError):
            mm.set_mode(5)

    def test_deep_reasoning_classifier(self):
        self.assertTrue(is_deep_reasoning_query("Prove the Master Theorem from first principles"))
        self.assertTrue(is_deep_reasoning_query("What is the derivative of x^3 + 2x at x=2?"))
        self.assertFalse(is_deep_reasoning_query("What is binary search?"))

    def test_prompt_builders_and_hygiene(self):
        base = "You are KAKU."
        self.assertIn("SOVEREIGN LOCKDOWN", build_mode_system_prompt(base, MODE_SPECS[1]))
        self.assertIn("VOICE & WORKSTATION ASSISTANT", build_mode_system_prompt(base, MODE_SPECS[2]))
        p3 = build_mode_system_prompt(base, MODE_SPECS[3], extra_context="[LIVE INTERNET STUDY SOURCES]\nTest")
        self.assertIn("SCHOLAR", p3)
        self.assertIn("Test", p3)
        self.assertIn("FRONTIER TRAITS", p3)
        self.assertIn("Socratic Tutor", build_mode_system_prompt(base, MODE_SPECS[3], response_style="tutor"))
        self.assertIn("Senior Engineer", build_mode_system_prompt(base, MODE_SPECS[4], response_style="engineer"))
        self.assertIn("Exam Prep", build_mode_system_prompt(base, MODE_SPECS[3], response_style="exam_prep"))
        self.assertIn("Concise", build_mode_system_prompt(base, MODE_SPECS[1], response_style="concise"))
        self.assertIn("NEVER emit [ACTION: ...] tags", build_multimodal_system_prompt(base, MODE_SPECS[3]))
        self.assertIn("BUILDER", build_mode_system_prompt(base, MODE_SPECS[4]))

        self.assertEqual(sanitize_reply("Hello  世界 🚀 world"), "Hello world")
        spoken = to_speech_text("Check https://example.com and ```print(1)``` **now**")
        self.assertNotIn("https://", spoken)
        self.assertIn("code snippet shown on dashboard", spoken)
        self.assertEqual(extract_action_tag("ok [ACTION: read_file | notes.md]"), ("read_file", "notes.md"))
        self.assertIsNone(extract_action_tag("no tag here"))
        self.assertTrue(is_error_reply("I encountered an internal error."))
        self.assertFalse(is_error_reply("Everything is operational."))
        self.assertEqual(effective_max_tokens(3, 340, deep_reasoning=True), 1400)
        self.assertEqual(effective_max_tokens(4, 340), 640)
        self.assertEqual(effective_max_tokens(3, 340), 440)

    def test_model_catalog_and_per_mode_overrides(self):
        import os
        import tempfile
        from brain.llm.catalog import build_models_payload, describe_model
        from brain.memory.memory_manager import MemoryManager

        grouped = build_models_payload(
            ["llama3.2:3b", "gemma4:e4b", "deepseek-r1:8b", "qwen2.5-coder:7b", "qwen3.5:9b", "nomic-embed-text:v1.5"]
        )
        self.assertEqual(len(grouped["chat_models"]), 5)
        self.assertEqual(len(grouped["background_models"]), 1)
        for m in grouped["chat_models"]:
            self.assertTrue(bool(m.get("abilities")) and bool(m.get("how_it_helps")))
        custom = describe_model("mistral-small:latest")
        self.assertTrue(bool(custom.get("abilities")) and bool(custom.get("how_it_helps")))

        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(os.path.join(td, "models.sqlite"))
            mm = ModeManager(memory_manager=mem, default_mode=1)
            self.assertEqual(mm.get_model_for_mode(1), "llama3.2:3b")
            self.assertEqual(mm.set_mode_model(1, "qwen3.5:9b"), "qwen3.5:9b")
            # Persists across reload
            mm2 = ModeManager(memory_manager=mem, default_mode=1)
            self.assertEqual(mm2.get_model_for_mode(1), "qwen3.5:9b")
            self.assertEqual(mm2.mode_to_dict(1)["effective_model"], "qwen3.5:9b")
            # Empty resets back to default
            self.assertEqual(mm2.set_mode_model(1, ""), "llama3.2:3b")
            self.assertEqual(mm2.mode_to_dict(1)["model_override"], "")


if __name__ == "__main__":
    unittest.main()
