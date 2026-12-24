"""Unit tests for persistent Goals SQLite table & explicit confirm-before-save flow (Item 1)."""

import asyncio
import os
import tempfile
import unittest

from brain.agent.actions import ActionRouter
from brain.memory.goals import GoalsStore, detect_goal_intent
from brain.memory.memory_manager import MemoryManager
from brain.modes.mode_manager import ModeManager


class _StubAgent:
    def __init__(self, mem: MemoryManager):
        self.memory = mem
        self.goals = GoalsStore(mem)
        self.mode_manager = ModeManager(memory_manager=mem, default_mode=1)
        self.pending_clarification = None
        self.last_options = []


class TestGoalsStoreAndConfirmFlow(unittest.TestCase):
    def test_casual_chat_never_triggers_goal_intent(self):
        self.assertIsNone(detect_goal_intent("I was thinking about refactoring my code someday"))
        self.assertIsNone(detect_goal_intent("Explain Dijkstra's algorithm"))
        self.assertIsNone(detect_goal_intent("My project is coming along nicely"))

        hit = detect_goal_intent("Track this as a goal: fix the VAD threshold bug #KAKU")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["text"], "fix the VAD threshold bug")
        self.assertEqual(hit["linked_project"], "KAKU")

    def test_crud_and_explicit_confirm_gate(self):
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "g.sqlite"))
            agent = _StubAgent(mem)
            router = ActionRouter(agent)

            # 1. Explicit request asks for confirmation — does NOT write to SQLite yet!
            prompt = asyncio.run(
                router.try_fast_command(
                    "add a goal: finish graph theory notes [project: DSA practice]",
                    "add a goal: finish graph theory notes [project: DSA practice]",
                )
            )
            self.assertIn("Add 'finish graph theory notes'", prompt)
            self.assertIn("(y/n)", prompt)
            self.assertEqual(agent.goals.list_goals(), [])

            # 2. Saying 'no' cancels cleanly with zero DB rows
            cancel_msg = router.resolve_pending_clarification("no")
            self.assertIn("cancelled", cancel_msg.lower())
            self.assertEqual(agent.goals.list_goals(), [])

            # 3. Saying 'yes' saves the goal persistently across sessions
            asyncio.run(router.try_fast_command("add goal: finish DSA", "add goal: finish DSA"))
            saved_msg = router.resolve_pending_clarification("yes")
            self.assertIn("Goal saved", saved_msg)
            goals = agent.goals.list_goals()
            self.assertEqual(len(goals), 1)
            gid = goals[0]["id"]
            self.assertEqual(goals[0]["status"], "open")

            # 4. Update status & delete
            updated = agent.goals.update_goal(gid, status="in_progress", linked_project="DSA")
            self.assertEqual(updated["status"], "in_progress")
            self.assertEqual(updated["linked_project"], "DSA")
            self.assertTrue(agent.goals.delete_goal(gid))
            self.assertEqual(agent.goals.list_goals(), [])


if __name__ == "__main__":
    unittest.main()
