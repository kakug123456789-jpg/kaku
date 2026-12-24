"""Unit tests for local offline ReminderScheduler (Item 4)."""

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from brain.memory.goals import GoalsStore
from brain.memory.memory_manager import MemoryManager
from bridge.reminders import ReminderScheduler


class _FakeManager:
    def __init__(self):
        self.events = []

    async def broadcast_event(self, payload):
        self.events.append(payload)


class _StubAgent:
    def __init__(self, mem):
        self.goals = GoalsStore(mem)


class TestReminderScheduler(unittest.TestCase):
    def test_fires_due_goal_once_and_respects_toggle(self):
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryManager(db_path=os.path.join(td, "rem.sqlite"))
            agent = _StubAgent(mem)
            mgr = _FakeManager()
            toasts = []

            sched = ReminderScheduler(
                get_agent=lambda: agent,
                manager=mgr,
                notifier=lambda t, b: (toasts.append((t, b)) or True),
            )
            now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
            agent.goals.add_goal("Check benchmark", due_at=(now - timedelta(minutes=2)).isoformat(), linked_project="KAKU")
            agent.goals.add_goal("Future task", due_at=(now + timedelta(hours=3)).isoformat())

            # Disabled scheduler fires nothing
            sched.set_enabled(False)
            self.assertEqual(asyncio.run(sched.check_once(now=now)), [])
            self.assertEqual(len(toasts), 0)

            # Enabled fires exactly the due goal once
            sched.set_enabled(True)
            fired = asyncio.run(sched.check_once(now=now))
            self.assertEqual(len(fired), 1)
            self.assertEqual(len(toasts), 1)
            self.assertIn("Check benchmark [KAKU]", toasts[0][1])
            self.assertEqual(mgr.events[0]["event"], "goal_reminder")

            # Subsequent check does NOT refire the same goal
            self.assertEqual(asyncio.run(sched.check_once(now=now)), [])
            self.assertEqual(len(toasts), 1)


if __name__ == "__main__":
    unittest.main()
