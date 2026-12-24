"""Unit tests for permission-gated action chains (Item 7)."""

import unittest

from brain.agent.actions import ActionRouter, split_action_chain
from brain.modes.mode_manager import ModeManager


class _FakeTools:
    def get_local_time(self):
        return "12:00 PM"

    def get_system_metrics(self):
        return {"cpu_usage": "12%", "ram_usage": "45%"}

    def find_files(self, q):
        return [q]


class _FakeAgent:
    def __init__(self, mode_id: int):
        self.mode_manager = ModeManager(memory_manager=None, default_mode=mode_id)
        self.tools = _FakeTools()
        self.pending_clarification = None
        self.last_options = []


class TestActionChains(unittest.TestCase):
    def test_splits_valid_chains_only(self):
        self.assertEqual(
            split_action_chain("open file notes.md, then open it in Canvas"),
            ["open file notes.md", "open it in Canvas"],
        )
        self.assertEqual(split_action_chain("explain recursion and then loops"), [])

    def test_mode_gates_and_write_pause(self):
        # Mode 1 (Lockdown) blocks file & app steps
        m1_router = ActionRouter(_FakeAgent(1))
        out1 = m1_router.execute_action_chain(["open file notes.md", "open it in Canvas"])
        self.assertIn("blocked", out1.lower())

        # Mode 2 (Assistant) runs safe read/Canvas chain AND pauses on write/delete
        m2_router = ActionRouter(_FakeAgent(2))
        out2 = m2_router.execute_action_chain(["find notes.md", "open it in Canvas"])
        self.assertIn("Found 1 match", out2)
        self.assertIn("Ready to open notes.md in Canvas", out2)

        out3 = m2_router.execute_action_chain(["open file notes.md", "delete notes.md"])
        self.assertIn("paused", out3.lower())
        self.assertIn("confirmation", out3.lower())


if __name__ == "__main__":
    unittest.main()
