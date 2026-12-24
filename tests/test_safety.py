"""Unit tests for STOP STOP barge-in parsing, Study auto-research guard, and ProjectStudio safety."""

import unittest

from brain.stt.whisper_engine import FasterWhisperEngine
from brain.tools.project_studio import ProjectStudio
from brain.tools.study_research import StudyResearcher


class TestSafetyAndGuards(unittest.TestCase):
    def test_stop_stop_detection(self):
        matched, trailing = FasterWhisperEngine.is_stop_stop("stop stop")
        self.assertTrue(matched)
        self.assertEqual(trailing, "")

        matched, trailing = FasterWhisperEngine.is_stop_stop("Stop, stop! Explain binary trees instead.")
        self.assertTrue(matched)
        self.assertIn("binary trees", trailing.lower())

        matched, trailing = FasterWhisperEngine.is_stop_stop("stop stop stop open calculator")
        self.assertTrue(matched)
        self.assertEqual(trailing.lower(), "open calculator")

        matched, trailing = FasterWhisperEngine.is_stop_stop("Please stop talking about that once")
        self.assertFalse(matched)
        self.assertEqual(trailing, "")

    def test_study_auto_research_guard(self):
        self.assertFalse(StudyResearcher.should_auto_research("hi"))
        self.assertFalse(StudyResearcher.should_auto_research("thanks"))
        self.assertFalse(StudyResearcher.should_auto_research("I want you to help me with, no matter what obstacle we face."))
        self.assertFalse(StudyResearcher.should_auto_research("Now listen to me very carefully and don't answer anything yet."))
        self.assertTrue(StudyResearcher.should_auto_research("Explain backpropagation in neural networks"))
        self.assertTrue(StudyResearcher.should_auto_research("What is Dijkstra's algorithm complexity?"))

    def test_project_studio_command_safety(self):
        studio = ProjectStudio()
        level, _reason = studio.check_command_safety("rm -rf /")
        self.assertIn(level, ("blocked", "needs_permission"))
        level2, _reason2 = studio.check_command_safety("shutdown /s /t 0")
        self.assertEqual(level2, "blocked")
        level3, _reason3 = studio.check_command_safety("pip install some_unknown_pkg")
        self.assertEqual(level3, "needs_permission")
        # Regex-hardened edge cases
        self.assertEqual(studio.check_command_safety("rm   -rf ./tmp")[0], "blocked")
        self.assertEqual(studio.check_command_safety("powershell -enc SQBFAFgA")[0], "blocked")
        self.assertEqual(studio.check_command_safety("python -c 'import shutil; shutil.rmtree(\"x\")'")[0], "blocked")
        self.assertEqual(studio.check_command_safety("")[0], "blocked")
        self.assertEqual(studio.check_command_safety("pytest -q")[0], "safe")

    def test_project_studio_blocks_system_paths(self):
        studio = ProjectStudio()
        self.assertFalse(studio._is_safe_path(r"C:\Windows\System32\drivers\etc\hosts"))
        self.assertFalse(studio._is_safe_path(r"C:\Users\demo\.ssh\id_rsa"))
        self.assertFalse(studio._is_safe_path(r"D:\project\.env"))
        # Prefix boundary: C:\Windows_backup must NOT false-positive as C:\Windows
        self.assertTrue(studio._is_safe_path(r"C:\Windows_backup\notes.txt"))

    def test_project_studio_atomic_write_and_empty_edit_guard(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "sample.txt")
            st, _ = ProjectStudio.write_project_file(target, "hello world", overwrite=True)
            self.assertEqual(st, "written")
            # Empty old_text must be rejected cleanly without corrupting file
            est, _ = ProjectStudio.edit_project_file(target, "", "PREFIX")
            self.assertEqual(est, "no_match")
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "hello world")
            # Valid atomic edit succeeds
            est2, _ = ProjectStudio.edit_project_file(target, "world", "KAKU")
            self.assertEqual(est2, "edited")
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "hello KAKU")
            # No leftover temp files
            self.assertEqual([n for n in os.listdir(td) if n.startswith(".kaku_tmp_")], [])

    def test_pending_confirmation_rechecks_capability(self):
        from types import SimpleNamespace
        from brain.agent.actions import ActionRouter
        from brain.modes.mode_manager import ModeManager

        mm = ModeManager(memory_manager=None, default_mode=1)  # Downgraded to Lockdown
        fake_agent = SimpleNamespace(
            mode_manager=mm,
            studio=ProjectStudio(),
            pending_clarification={"type": "confirm_overwrite", "path": "x.txt", "content": "hi"},
            last_options=["Yes"],
            last_sources=[],
            last_thinking="",
        )
        router = ActionRouter(fake_agent)
        res = router.resolve_pending_clarification("yes")
        self.assertIn("blocked", res.lower())
        self.assertIsNone(fake_agent.pending_clarification)

    def test_autopilot_loop_breaker_and_tool_exception_shield(self):
        import asyncio
        from types import SimpleNamespace
        from brain.agent.core import KakuAgent
        from brain.modes.mode_manager import ModeManager

        agent = KakuAgent.__new__(KakuAgent)
        agent.mode_manager = ModeManager(memory_manager=None, default_mode=4)
        agent.llm_temperature = 0.2
        agent.llm_max_tokens = 256
        agent.pending_clarification = None
        agent.last_options = []
        agent.last_thinking = ""
        calls = {"n": 0}

        async def _fake_gen(*_args, **_kwargs):
            return "[ACTION: list_dir | .]"

        async def _fake_exec(*_args, **_kwargs):
            calls["n"] += 1
            raise RuntimeError("boom")

        agent.llm = SimpleNamespace(generate_response=_fake_gen, active_model="qwen2.5-coder:7b")
        agent.actions = SimpleNamespace(execute_async_action=_fake_exec)

        out = asyncio.run(agent._run_llm_reasoning_loop([{"role": "user", "content": "check"}]))
        # Runs once (catches boom cleanly), breaks on duplicate repeat on step 2
        self.assertEqual(calls["n"], 1)
        self.assertIn("error executing list_dir", out.lower())

    def test_wake_word_boundary_and_protected_close(self):
        from brain.wake_word.detector import WakeWordDetector
        from brain.tools.system_tools import SystemTools

        ww = WakeWordDetector.__new__(WakeWordDetector)
        ww.oww_model = None
        self.assertTrue(ww.verify_wake_phrase("Hey Kaku, what time is it?"))
        self.assertFalse(ww.verify_wake_phrase("Please pass the coconut oil"))
        self.assertIn("Refused to close", SystemTools.close_app("explorer"))
        self.assertIn("Refused to close", SystemTools.close_app("kaku"))

    def test_study_researcher_http_pool_and_odd_pcm_guard(self):
        import asyncio
        from brain.tools.study_research import StudyResearcher
        from laptop.audio_node import LaptopAudioNode

        async def _check():
            sr = StudyResearcher()
            c1 = sr._get_client()
            c2 = sr._get_client()
            self.assertIs(c1, c2)
            await sr.aclose()
            self.assertIsNone(sr._client)

        asyncio.run(_check())

        node = LaptopAudioNode.__new__(LaptopAudioNode)
        # Odd-length buffer (5 bytes) must not crash with ValueError
        arr = node._prepare_pcm(b"\x00\x01\x02\x03\x04", 16000)
        self.assertEqual(arr.shape, (2, 1))

    def test_hands_free_model_switch_and_remember_command(self):
        import asyncio
        import os
        import tempfile
        from types import SimpleNamespace
        from brain.agent.actions import ActionRouter
        from brain.memory.memory_manager import MemoryManager
        from brain.modes.mode_manager import ModeManager

        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(os.path.join(td, "hf.sqlite"))
            mm = ModeManager(memory_manager=mem, default_mode=2)
            fake_agent = SimpleNamespace(
                mode_manager=mm,
                memory=mem,
                pending_clarification=None,
                last_options=[],
                last_sources=[],
                last_thinking="",
            )
            router = ActionRouter(fake_agent)
            r1 = router.handle_mode_commands("use deepseek")
            self.assertIn("deepseek-r1:8b", r1)
            self.assertEqual(mm.get_model_for_mode(2), "deepseek-r1:8b")
            # Internal override JSON must never leak into LLM [Memory Context]
            ctx = mem.build_context_messages("You are KAKU.")
            self.assertNotIn("mode_model_overrides", ctx[0]["content"])
            r2 = router.handle_mode_commands("reset model")
            self.assertIn("llama3.2:3b", r2)
            r3 = asyncio.run(router.try_fast_command("remember that my exam is monday", "Remember that my exam is Monday"))
            self.assertIn("Remembered:", r3)
            self.assertTrue(any("monday" in f["value"].lower() for f in mem.list_user_facts()))

    def test_conversational_start_not_hijacked_as_app_open(self):
        import asyncio
        from types import SimpleNamespace
        from brain.agent.actions import ActionRouter
        from brain.modes.mode_manager import ModeManager

        fake_agent = SimpleNamespace(
            mode_manager=ModeManager(memory_manager=None, default_mode=2),
            pending_clarification=None,
            last_options=[],
            last_sources=[],
            last_thinking="",
        )
        router = ActionRouter(fake_agent)
        res = asyncio.run(router.try_fast_command("start a voice session", "Start a voice session"))
        self.assertIsNone(res)


if __name__ == "__main__":
    unittest.main()
