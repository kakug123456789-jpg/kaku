"""Unit tests for resumable Builder mode plan -> confirm -> execute engine (Item 6)."""

import os
import tempfile
import unittest

from brain.agent.planner import TaskPlanner, build_plan_steps, is_multistep_builder_request
from brain.memory.memory_manager import MemoryManager


class TestTaskPlanner(unittest.TestCase):
    def test_detects_multistep_and_builds_editable_steps(self):
        self.assertFalse(is_multistep_builder_request("what is a list?"))
        self.assertTrue(is_multistep_builder_request("refactor auth.py, then add unit tests"))
        self.assertTrue(is_multistep_builder_request("plan: 1. inspect api\n2. patch bug\n3. run tests"))

        steps = build_plan_steps("1. inspect api\n2. patch bug\n3. run tests")
        self.assertEqual(steps, ["inspect api", "patch bug", "run tests"])

    def test_edit_approve_pause_and_resume_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "plan.sqlite")
            mem = MemoryManager(db_path=db)
            planner = TaskPlanner(mem)

            p = planner.create_plan("refactor parser, then run tests", mode_id=4)
            self.assertEqual(p["status"], "proposed")
            self.assertEqual(p["current_step"], 0)

            # Edit steps before approval
            edited = planner.update_plan_steps(p["id"], ["Read parser.py", "Refactor helper", "Run unittest"])
            self.assertEqual(len(edited["steps"]), 3)
            approved = planner.approve_plan(p["id"])
            self.assertEqual(approved["status"], "approved")

            # Complete step 0, fail step 1 -> pauses cleanly
            planner.record_step_result(p["id"], 0, step_status="done", output="inspected")
            paused = planner.record_step_result(p["id"], 1, step_status="failed", output="syntax error")
            self.assertEqual(paused["status"], "paused")
            self.assertEqual(paused["current_step"], 1)

            # Fresh TaskPlanner instance resumes from step 1 (never restarts step 0!)
            restarted = TaskPlanner(MemoryManager(db_path=db))
            loaded = restarted.get_plan(p["id"])
            self.assertEqual(loaded["current_step"], 1)
            self.assertEqual(loaded["steps"][0]["status"], "done")

            restarted.record_step_result(p["id"], 1, step_status="done", output="fixed")
            done = restarted.record_step_result(p["id"], 2, step_status="done", output="all green")
            self.assertEqual(done["status"], "completed")
            self.assertEqual(done["current_step"], 3)

            # Cancel / delete clean path
            p2 = restarted.create_plan("plan: check logs, then archive")
            self.assertEqual(restarted.cancel_plan(p2["id"])["status"], "cancelled")
            self.assertTrue(restarted.delete_plan(p2["id"]))


if __name__ == "__main__":
    unittest.main()
