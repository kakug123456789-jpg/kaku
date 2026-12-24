"""
KAKU — Persistent Cross-Session Goals Store (SQLite, 100% Local)
Distinct from mode_usage_events and memory facts. Goals are only ever created
upon explicit user intent + confirmation — never silently inferred from chat.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

VALID_GOAL_STATUSES = ("open", "in_progress", "done", "dropped")

_EXPLICIT_GOAL_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:please\s+)?remind\s+me\s+(?:at\s+.+?\s+|in\s+.+?\s+|tomorrow(?:\s+at\s+.+?)?\s+|today(?:\s+at\s+.+?)?\s+|on\s+.+?\s+)?to\s+(.+)$", re.IGNORECASE), "remind"),
    (re.compile(r"^(?:please\s+)?track\s+(?:this\s+)?as\s+(?:a\s+)?goal[:\s]+(.+)$", re.IGNORECASE), "track"),
    (re.compile(r"^(?:please\s+)?(?:add|set|create)\s+(?:a\s+)?goal[:\s]+(.+)$", re.IGNORECASE), "add"),
    (re.compile(r"^(?:please\s+)?goal[:\s]+(.+)$", re.IGNORECASE), "add"),
)

_PROJECT_TAG_RE = re.compile(r"\s*(?:\[project:\s*([^\]]+)\]|#([a-zA-Z0-9_-]{2,24}))\s*$", re.IGNORECASE)


def detect_goal_intent(text: str) -> Optional[Dict[str, str]]:
    """
    Detects ONLY explicit user goal/reminder intent. Never infers goals from casual remarks.
    Returns {'text': ..., 'linked_project': ..., 'raw': ..., 'kind': ...} or None.
    """
    raw = (text or "").strip()
    if len(raw) < 6 or len(raw) > 300:
        return None
    for pat, kind in _EXPLICIT_GOAL_PATTERNS:
        m = pat.match(raw)
        if not m:
            continue
        goal_body = m.group(1).strip().rstrip(".!")
        linked = ""
        pm = _PROJECT_TAG_RE.search(goal_body)
        if pm:
            linked = (pm.group(1) or pm.group(2) or "").strip()
            goal_body = goal_body[:pm.start()].strip()
        if len(goal_body) >= 3:
            return {
                "text": goal_body[:240],
                "linked_project": linked[:80],
                "raw": raw,
                "kind": kind,
            }
    return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_iso(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


class GoalsStore:
    """Manages the local SQLite `goals` table using MemoryManager's WAL connection."""

    def __init__(self, memory_manager):
        self.memory = memory_manager
        self._init_schema()

    def _init_schema(self) -> None:
        with self.memory._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS goals (
                    id TEXT PRIMARY KEY,
                    text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    due_at TEXT,
                    linked_project TEXT,
                    reminded_at TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_goals_status ON goals(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_goals_due ON goals(due_at)")

    def add_goal(
        self,
        text: str,
        *,
        status: str = "open",
        due_at: Optional[str] = None,
        linked_project: Optional[str] = None,
    ) -> Dict[str, Optional[str]]:
        clean = (text or "").strip()[:240]
        if not clean:
            raise ValueError("Goal text cannot be empty.")
        st = status if status in VALID_GOAL_STATUSES else "open"
        gid = uuid.uuid4().hex[:10]
        now = _now_iso()
        proj = (linked_project or "").strip()[:80] or None
        due = (due_at or "").strip()[:64] or None
        if due is not None and _parse_iso(due) is None:
            raise ValueError("due_at must be a valid ISO-8601 timestamp.")
        with self.memory._connect() as conn:
            conn.execute(
                "INSERT INTO goals (id, text, status, created_at, updated_at, due_at, linked_project, reminded_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (gid, clean, st, now, now, due, proj),
            )
        return self.get_goal(gid) or {
            "id": gid, "text": clean, "status": st,
            "created_at": now, "updated_at": now,
            "due_at": due, "linked_project": proj, "reminded_at": None,
        }

    @staticmethod
    def _row_to_dict(row) -> Dict[str, Optional[str]]:
        return {
            "id": row[0],
            "text": row[1],
            "status": row[2],
            "created_at": row[3],
            "updated_at": row[4],
            "due_at": row[5],
            "linked_project": row[6] or "",
            "reminded_at": row[7],
        }

    def get_goal(self, goal_id: str) -> Optional[Dict[str, Optional[str]]]:
        with self.memory._connect() as conn:
            row = conn.execute(
                "SELECT id, text, status, created_at, updated_at, due_at, linked_project, reminded_at "
                "FROM goals WHERE id = ?",
                (goal_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_goals(
        self,
        *,
        statuses: Optional[Tuple[str, ...]] = None,
        limit: int = 50,
    ) -> List[Dict[str, Optional[str]]]:
        sql = (
            "SELECT id, text, status, created_at, updated_at, due_at, linked_project, reminded_at "
            "FROM goals"
        )
        params: List[object] = []
        if statuses:
            valid = [s for s in statuses if s in VALID_GOAL_STATUSES]
            if not valid:
                return []
            placeholders = ",".join("?" for _ in valid)
            sql += f" WHERE status IN ({placeholders})"
            params.extend(valid)
        sql += " ORDER BY CASE WHEN status IN ('open','in_progress') THEN 0 ELSE 1 END, due_at IS NULL, due_at ASC, updated_at DESC LIMIT ?"
        params.append(max(1, min(200, int(limit))))
        with self.memory._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_goal(
        self,
        goal_id: str,
        *,
        text: Optional[str] = None,
        status: Optional[str] = None,
        due_at: Optional[str] = None,
        linked_project: Optional[str] = None,
        clear_due: bool = False,
    ) -> Optional[Dict[str, Optional[str]]]:
        existing = self.get_goal(goal_id)
        if not existing:
            return None
        new_text = existing["text"] if text is None else (text.strip()[:240] or existing["text"])
        new_status = existing["status"]
        if status is not None:
            if status not in VALID_GOAL_STATUSES:
                raise ValueError(f"Invalid status '{status}'. Expected one of {VALID_GOAL_STATUSES}.")
            new_status = status
        new_due = existing["due_at"]
        reset_reminded = False
        if clear_due:
            new_due = None
            reset_reminded = True
        elif due_at is not None:
            cleaned_due = due_at.strip()[:64] or None
            if cleaned_due is not None and _parse_iso(cleaned_due) is None:
                raise ValueError("due_at must be a valid ISO-8601 timestamp.")
            if cleaned_due != new_due:
                reset_reminded = True
            new_due = cleaned_due
        new_proj = existing["linked_project"] if linked_project is None else (linked_project.strip()[:80] or None)
        now = _now_iso()
        reminded = None if reset_reminded else existing["reminded_at"]
        with self.memory._connect() as conn:
            conn.execute(
                "UPDATE goals SET text = ?, status = ?, updated_at = ?, due_at = ?, linked_project = ?, reminded_at = ? "
                "WHERE id = ?",
                (new_text, new_status, now, new_due, new_proj, reminded, goal_id),
            )
        return self.get_goal(goal_id)

    def delete_goal(self, goal_id: str) -> bool:
        with self.memory._connect() as conn:
            cur = conn.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
            return cur.rowcount > 0

    def list_due_unreminded(self, now: Optional[datetime] = None) -> List[Dict[str, Optional[str]]]:
        ref = now or datetime.now(timezone.utc)
        due: List[Dict[str, Optional[str]]] = []
        for g in self.list_goals(statuses=("open", "in_progress"), limit=100):
            if g.get("reminded_at") or not g.get("due_at"):
                continue
            dt = _parse_iso(g["due_at"])
            if dt and dt <= ref:
                due.append(g)
        return due

    def mark_reminded(self, goal_id: str) -> None:
        with self.memory._connect() as conn:
            conn.execute(
                "UPDATE goals SET reminded_at = ? WHERE id = ?",
                (_now_iso(), goal_id),
            )

    def build_briefing(self, *, stale_days: int = 7, now: Optional[datetime] = None) -> str:
        """Builds a single concise session-start briefing for overdue, upcoming (48h), and stale goals."""
        ref = now or datetime.now(timezone.utc)
        active = self.list_goals(statuses=("open", "in_progress"), limit=50)
        if not active:
            return ""
        overdue: List[str] = []
        soon: List[str] = []
        stale: List[str] = []
        stale_cutoff = ref - timedelta(days=max(1, int(stale_days)))
        soon_cutoff = ref + timedelta(hours=48)

        for g in active:
            label = str(g["text"])
            proj = f" [{g['linked_project']}]" if g.get("linked_project") else ""
            due_dt = _parse_iso(g.get("due_at"))
            upd_dt = _parse_iso(g.get("updated_at"))
            if due_dt and due_dt < ref:
                overdue.append(f"{label}{proj}")
            elif due_dt and due_dt <= soon_cutoff:
                soon.append(f"{label}{proj} (due {due_dt.strftime('%b %d %H:%M')})")
            elif upd_dt and upd_dt < stale_cutoff:
                stale.append(f"{label}{proj}")

        if not (overdue or soon or stale):
            return ""
        parts: List[str] = ["**Goals Briefing:**"]
        if overdue:
            parts.append(f"Overdue ({len(overdue)}): " + "; ".join(overdue[:3]))
        if soon:
            parts.append(f"Due soon ({len(soon)}): " + "; ".join(soon[:3]))
        if stale:
            parts.append(f"Untouched >{stale_days}d ({len(stale)}): " + "; ".join(stale[:3]))
        return "\n".join(parts)

    def project_portfolio_summary(self) -> List[Dict[str, object]]:
        """Rolls up goals tagged with linked_project into lightweight portfolio cards."""
        all_goals = self.list_goals(statuses=None, limit=200)
        grouped: Dict[str, Dict[str, object]] = {}
        for g in all_goals:
            raw_proj = (g.get("linked_project") or "").strip()
            if not raw_proj:
                continue
            key = raw_proj.lower()
            entry = grouped.get(key)
            if entry is None:
                entry = {
                    "project": raw_proj,
                    "done": 0,
                    "open": 0,
                    "dropped": 0,
                    "last_activity": str(g.get("updated_at") or ""),
                    "open_items": [],
                }
                grouped[key] = entry
            st = g.get("status")
            if st == "done":
                entry["done"] = int(entry["done"]) + 1
            elif st == "dropped":
                entry["dropped"] = int(entry["dropped"]) + 1
            else:
                entry["open"] = int(entry["open"]) + 1
                if len(entry["open_items"]) < 3:
                    entry["open_items"].append(str(g.get("text") or ""))
            upd = str(g.get("updated_at") or "")
            if upd > str(entry["last_activity"]):
                entry["last_activity"] = upd
        return sorted(grouped.values(), key=lambda x: str(x["last_activity"]), reverse=True)


def build_combined_briefing(memory, goals_store: Optional[GoalsStore], stale_days: int = 7) -> str:
    """
    Single shared briefing formatter used by /brief API, text /brief, and voice 'brief me'
    (Piper TTS speaks this exact output in voice-enabled modes).
    """
    from brain.memory.calendar_ics import format_upcoming_calendar_brief, load_upcoming_ics_events

    parts: List[str] = []
    if goals_store is not None:
        g_brief = goals_store.build_briefing(stale_days=max(1, min(90, int(stale_days))))
        if g_brief:
            parts.append(g_brief)
    if memory is not None:
        ics_dir = memory.get_preference("calendar_ics_dir") or ""
        if ics_dir:
            cal_line = format_upcoming_calendar_brief(load_upcoming_ics_events(ics_dir, days_ahead=7))
            if cal_line:
                parts.append(cal_line)
    return "\n".join(parts)
