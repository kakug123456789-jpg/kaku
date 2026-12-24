"""
KAKU — Builder Mode Resumable Plan -> Confirm -> Execute Engine (SQLite)
Before editing files on multi-step requests, proposes a numbered step list, waits for
explicit approval (or user edit), and executes one persisted step at a time so any
interrupted run resumes from the exact unfinished step rather than restarting.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

VALID_PLAN_STATUSES = ("proposed", "approved", "running", "paused", "completed", "cancelled")

_MULTISTEP_VERB_RE = re.compile(
    r"\b(refactor|rewrite|migrate|implement|build|create|scaffold|update|fix|add|modify|edit|rename|delete)\b",
    re.IGNORECASE,
)
_MULTISTEP_CHAIN_RE = re.compile(
    r"(?:\bthen\b|\bafter that\b|\band\s+(?:also\s+)?(?:update|add|edit|write|create|test|run|verify|fix|refactor)\b|^\s*1[.)]\s)",
    re.IGNORECASE | re.MULTILINE,
)
_EXPLICIT_PLAN_RE = re.compile(r"^(?:please\s+)?plan[:\s]+(.+)$", re.IGNORECASE | re.DOTALL)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def is_multistep_builder_request(text: str) -> bool:
    """Returns True for explicit 'plan: ...' or multi-step edit/build requests in Builder mode."""
    raw = (text or "").strip()
    if len(raw) < 12:
        return False
    if _EXPLICIT_PLAN_RE.match(raw):
        return True
    return bool(_MULTISTEP_VERB_RE.search(raw) and _MULTISTEP_CHAIN_RE.search(raw))


def build_plan_steps(request_text: str) -> List[str]:
    """Extracts clean, editable numbered steps from a user's multi-step request."""
    raw = (request_text or "").strip()
    m = _EXPLICIT_PLAN_RE.match(raw)
    body = m.group(1).strip() if m else raw

    # Explicit numbered lines: "1. ... \n 2. ..."
    numbered = [ln.strip() for ln in re.split(r"\r?\n+", body) if re.match(r"^\d+[.)]\s+", ln.strip())]
    if len(numbered) >= 2:
        return [re.sub(r"^\d+[.)]\s+", "", ln).strip()[:180] for ln in numbered[:10]]

    # Clauses separated by ", then " / "; " / " and then "
    clauses = [
        c.strip(" .")
        for c in re.split(r"(?:,\s*then\s+|\s+and\s+then\s+|;\s+|\s+then\s+)", body, flags=re.IGNORECASE)
        if c.strip(" .")
    ]
    if len(clauses) >= 2:
        return [c[:180] for c in clauses[:10]]

    # Fallback 3-step safe engineering plan
    short = body[:110].rstrip(".")
    return [
        f"Inspect relevant workspace files for: {short}",
        f"Apply targeted edits (with confirmation before overwrites): {short}",
        "Verify changes (diff preview & tests) and summarize results",
    ]


class TaskPlanner:
    """Persists multi-step Builder plans and per-step execution logs in SQLite."""

    def __init__(self, memory_manager):
        self.memory = memory_manager
        self._init_schema()

    def _init_schema(self) -> None:
        with self.memory._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_plans (
                    id TEXT PRIMARY KEY,
                    mode_id INTEGER NOT NULL DEFAULT 4,
                    request_text TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    current_step INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'proposed',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_plans_status ON task_plans(status)")

    @staticmethod
    def _row_to_dict(row) -> Dict[str, object]:
        try:
            steps = json.loads(row[3])
            if not isinstance(steps, list):
                steps = []
        except Exception:
            steps = []
        return {
            "id": row[0],
            "mode_id": int(row[1]),
            "request_text": row[2],
            "steps": steps,
            "current_step": int(row[4]),
            "status": row[5],
            "created_at": row[6],
            "updated_at": row[7],
        }

    def create_plan(
        self,
        request_text: str,
        *,
        steps: Optional[List[str]] = None,
        mode_id: int = 4,
    ) -> Dict[str, object]:
        clean_req = (request_text or "").strip()[:1000]
        if not clean_req:
            raise ValueError("Plan request cannot be empty.")
        raw_steps = steps if steps is not None else build_plan_steps(clean_req)
        normalized = [
            {"title": str(s).strip()[:200], "status": "pending", "output": ""}
            for s in raw_steps
            if str(s).strip()
        ][:12]
        if not normalized:
            raise ValueError("Plan must contain at least one step.")
        pid = uuid.uuid4().hex[:10]
        now = _now_iso()
        with self.memory._connect() as conn:
            conn.execute(
                "INSERT INTO task_plans (id, mode_id, request_text, steps_json, current_step, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 0, 'proposed', ?, ?)",
                (pid, int(mode_id), clean_req, json.dumps(normalized), now, now),
            )
        return self.get_plan(pid)  # type: ignore[return-value]

    def get_plan(self, plan_id: str) -> Optional[Dict[str, object]]:
        with self.memory._connect() as conn:
            row = conn.execute(
                "SELECT id, mode_id, request_text, steps_json, current_step, status, created_at, updated_at "
                "FROM task_plans WHERE id = ?",
                (plan_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_plans(self, limit: int = 20) -> List[Dict[str, object]]:
        with self.memory._connect() as conn:
            rows = conn.execute(
                "SELECT id, mode_id, request_text, steps_json, current_step, status, created_at, updated_at "
                "FROM task_plans ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_plan_steps(self, plan_id: str, new_titles: List[str]) -> Optional[Dict[str, object]]:
        plan = self.get_plan(plan_id)
        if not plan:
            return None
        if plan["status"] in ("completed", "cancelled"):
            raise ValueError("Cannot edit a completed or cancelled plan.")
        cleaned = [
            {"title": str(t).strip()[:200], "status": "pending", "output": ""}
            for t in new_titles
            if str(t).strip()
        ][:12]
        if not cleaned:
            raise ValueError("Plan must contain at least one step.")
        with self.memory._connect() as conn:
            conn.execute(
                "UPDATE task_plans SET steps_json = ?, current_step = 0, status = 'proposed', updated_at = ? WHERE id = ?",
                (json.dumps(cleaned), _now_iso(), plan_id),
            )
        return self.get_plan(plan_id)

    def approve_plan(self, plan_id: str) -> Optional[Dict[str, object]]:
        plan = self.get_plan(plan_id)
        if not plan:
            return None
        if plan["status"] == "cancelled":
            raise ValueError("Cannot approve a cancelled plan.")
        if plan["status"] == "completed":
            return plan
        with self.memory._connect() as conn:
            conn.execute(
                "UPDATE task_plans SET status = 'approved', updated_at = ? WHERE id = ?",
                (_now_iso(), plan_id),
            )
        return self.get_plan(plan_id)

    def record_step_result(
        self,
        plan_id: str,
        step_index: int,
        *,
        step_status: str,
        output: str = "",
    ) -> Optional[Dict[str, object]]:
        plan = self.get_plan(plan_id)
        if not plan:
            return None
        steps = list(plan["steps"])  # type: ignore[arg-type]
        if step_index < 0 or step_index >= len(steps):
            raise ValueError("Invalid step index.")
        st = step_status if step_status in ("done", "failed", "skipped") else "done"
        steps[step_index]["status"] = st
        steps[step_index]["output"] = (output or "")[:600]

        next_idx = step_index + 1 if st in ("done", "skipped") else step_index
        if st == "failed":
            plan_status = "paused"
        elif next_idx >= len(steps):
            plan_status = "completed"
        else:
            plan_status = "running"

        with self.memory._connect() as conn:
            conn.execute(
                "UPDATE task_plans SET steps_json = ?, current_step = ?, status = ?, updated_at = ? WHERE id = ?",
                (json.dumps(steps), next_idx, plan_status, _now_iso(), plan_id),
            )
        return self.get_plan(plan_id)

    def cancel_plan(self, plan_id: str) -> Optional[Dict[str, object]]:
        plan = self.get_plan(plan_id)
        if not plan:
            return None
        with self.memory._connect() as conn:
            conn.execute(
                "UPDATE task_plans SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (_now_iso(), plan_id),
            )
        return self.get_plan(plan_id)

    def delete_plan(self, plan_id: str) -> bool:
        with self.memory._connect() as conn:
            cur = conn.execute("DELETE FROM task_plans WHERE id = ?", (plan_id,))
            return cur.rowcount > 0

    @staticmethod
    def format_plan_markdown(plan: Dict[str, object]) -> str:
        steps = plan.get("steps") or []
        lines = [f"**Plan `{plan['id']}` ({plan['status']}) — approve before execution:**"]
        for i, s in enumerate(steps, 1):
            mark = {"done": "[x]", "skipped": "[-]", "failed": "[!]"}.get(s.get("status"), "[ ]")
            lines.append(f"{i}. {mark} {s.get('title', '')}")
        lines.append("Reply **Approve** to begin step 1, **Cancel** to abort, or edit steps in **Inspector → Memory → Plans**.")
        return "\n".join(lines)
