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

    def test_briefing_surfaces_overdue_due_soon_and_stale(self):
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "brief.sqlite"))
            store = GoalsStore(mem)
            # Empty store returns empty briefing
            self.assertEqual(store.build_briefing(), "")

            now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
            store.add_goal("Ship parser", due_at=(now - timedelta(hours=3)).isoformat(), linked_project="KAKU")
            store.add_goal("Review graphs", due_at=(now + timedelta(hours=12)).isoformat(), linked_project="DSA")
            stale = store.add_goal("Clean benchmarks")
            with mem._connect() as conn:
                conn.execute(
                    "UPDATE goals SET updated_at = ? WHERE id = ?",
                    ((now - timedelta(days=12)).isoformat(), stale["id"]),
                )
            brief = store.build_briefing(stale_days=7, now=now)
            self.assertIn("Overdue (1): Ship parser [KAKU]", brief)
            self.assertIn("Due soon (1): Review graphs [DSA]", brief)
            self.assertIn("Untouched >7d (1): Clean benchmarks", brief)

    def test_project_portfolio_rollup(self):
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "port.sqlite"))
            store = GoalsStore(mem)
            g1 = store.add_goal("Build UI", linked_project="KAKU")
            store.update_goal(g1["id"], status="done")
            store.add_goal("Add RAG eval", linked_project="kaku")
            store.add_goal("Revise DP", linked_project="DSA")
            store.add_goal("Unlinked task")

            rollup = store.project_portfolio_summary()
            self.assertEqual(len(rollup), 2)
            kaku_p = next(p for p in rollup if p["project"].lower() == "kaku")
            self.assertEqual(kaku_p["done"], 1)
            self.assertEqual(kaku_p["open"], 1)
            self.assertEqual(kaku_p["open_items"], ["Add RAG eval"])

    def test_voice_brief_me_matches_slash_brief(self):
        from brain.memory.goals import build_combined_briefing
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "vbrief.sqlite"))
            agent = _StubAgent(mem)
            router = ActionRouter(agent)
            agent.goals.add_goal(
                "Submit ML lab",
                due_at=(datetime.now(timezone.utc) + timedelta(hours=6)).isoformat(),
            )
            res_slash = asyncio.run(router.try_fast_command("/brief", "/brief"))
            res_voice = asyncio.run(router.try_fast_command("brief me!", "brief me"))
            res_shared = build_combined_briefing(agent.memory, agent.goals)
            self.assertEqual(res_slash, res_shared)
            self.assertEqual(res_voice, res_shared)
            self.assertIn("Submit ML lab", res_voice)
            # Mode 1 speaker gate remains strictly off
            self.assertFalse(agent.mode_manager.current.allow_speaker)


if __name__ == "__main__":
    unittest.main()
