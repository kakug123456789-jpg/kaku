"""
KAKU Memory — Local Study Practice Store (Quiz Attempts)
Tracks topics drilled and self-reported correct/incorrect outcomes to surface
weak areas (never gamified scores or streaks). 100% local SQLite.
"""

from __future__ import annotations

import re
import uuid
from typing import Dict, List, Optional

VALID_QUIZ_OUTCOMES = ("correct", "incorrect")
VALID_DSA_DIFFICULTIES = ("easy", "medium", "hard")
VALID_DSA_OUTCOMES = ("solved", "partial", "missed")


def parse_dsa_log_command(text: str) -> Optional[Dict[str, str]]:
    """
    Parses explicit natural-language DSA log commands such as:
      "log: solved two-pointer problem, medium, got it"
      "log: dp knapsack, hard, missed"
    Returns None if not a `log:` command.
    """
    m = re.match(r"^\s*(?:log|dsa\s+log)\s*:\s*(.+)$", text or "", re.I)
    if not m:
        return None
    body = m.group(1).strip()
    parts = [p.strip() for p in body.split(",") if p.strip()]
    if not parts:
        return None

    low_all = body.lower()
    # Infer difficulty
    difficulty = "medium"
    for d in VALID_DSA_DIFFICULTIES:
        if re.search(rf"\b{d}\b", low_all):
            difficulty = d
            break

    # Infer outcome
    if any(w in low_all for w in ("missed", "failed", "stuck", "couldn't", "could not", "wrong", "no")):
        outcome = "missed"
    elif any(w in low_all for w in ("partial", "hint", "almost", "needed help")):
        outcome = "partial"
    else:
        outcome = "solved"

    topic = parts[0]
    topic = re.sub(r"^(?:solved|attempted|practiced|tried|did|missed)\s+", "", topic, flags=re.I)
    topic = re.sub(r"\s+(?:problem|question|lc|leetcode)$", "", topic, flags=re.I).strip()
    if not topic:
        topic = "general dsa"
    return {
        "topic": topic[:80],
        "difficulty": difficulty,
        "outcome": outcome,
        "note": body[:240],
    }


class PracticeStore:
    """SQLite-backed study drill log sharing MemoryManager's database file."""

    def __init__(self, memory_manager) -> None:
        self.memory = memory_manager
        self._init_schema()

    def _init_schema(self) -> None:
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS quiz_attempts (
                    id TEXT PRIMARY KEY,
                    topic TEXT NOT NULL,
                    question TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_quiz_topic ON quiz_attempts(topic)"
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS dsa_logs (
                    id TEXT PRIMARY KEY,
                    topic TEXT NOT NULL,
                    difficulty TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    note TEXT DEFAULT '',
                    practiced_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_dsa_topic ON dsa_logs(topic)"
            )
            conn.commit()

    def log_quiz_attempt(self, topic: str, question: str, outcome: str) -> Dict[str, object]:
        clean_topic = (topic or "general").strip()[:80] or "general"
        clean_q = (question or "").strip()[:400]
        clean_out = (outcome or "").strip().lower()
        if not clean_q:
            raise ValueError("Question text is required.")
        if clean_out not in VALID_QUIZ_OUTCOMES:
            raise ValueError(f"Outcome must be one of {VALID_QUIZ_OUTCOMES}.")
        aid = str(uuid.uuid4())[:8]
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO quiz_attempts (id, topic, question, outcome) VALUES (?, ?, ?, ?)",
                (aid, clean_topic, clean_q, clean_out),
            )
            conn.commit()
            cursor.execute(
                "SELECT id, topic, question, outcome, created_at FROM quiz_attempts WHERE id = ?",
                (aid,),
            )
            row = cursor.fetchone()
        return {
            "id": row[0],
            "topic": row[1],
            "question": row[2],
            "outcome": row[3],
            "created_at": row[4],
        }

    def list_quiz_attempts(self, limit: int = 50) -> List[Dict[str, object]]:
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, topic, question, outcome, created_at FROM quiz_attempts "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            )
            rows = cursor.fetchall()
        return [
            {
                "id": r[0],
                "topic": r[1],
                "question": r[2],
                "outcome": r[3],
                "created_at": r[4],
            }
            for r in rows
        ]

    def delete_quiz_attempt(self, attempt_id: str) -> bool:
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM quiz_attempts WHERE id = ?", (attempt_id,))
            deleted = int(cursor.rowcount or 0) > 0
            conn.commit()
        return deleted

    def log_dsa(
        self,
        topic: str,
        difficulty: str = "medium",
        outcome: str = "solved",
        note: str = "",
    ) -> Dict[str, object]:
        clean_topic = (topic or "general dsa").strip()[:80] or "general dsa"
        clean_diff = (difficulty or "medium").strip().lower()
        clean_out = (outcome or "solved").strip().lower()
        if clean_diff not in VALID_DSA_DIFFICULTIES:
            raise ValueError(f"Difficulty must be one of {VALID_DSA_DIFFICULTIES}.")
        if clean_out not in VALID_DSA_OUTCOMES:
            raise ValueError(f"Outcome must be one of {VALID_DSA_OUTCOMES}.")
        lid = str(uuid.uuid4())[:8]
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO dsa_logs (id, topic, difficulty, outcome, note) VALUES (?, ?, ?, ?, ?)",
                (lid, clean_topic, clean_diff, clean_out, (note or "").strip()[:240]),
            )
            conn.commit()
            cursor.execute(
                "SELECT id, topic, difficulty, outcome, note, practiced_at FROM dsa_logs WHERE id = ?",
                (lid,),
            )
            row = cursor.fetchone()
        return {
            "id": row[0],
            "topic": row[1],
            "difficulty": row[2],
            "outcome": row[3],
            "note": row[4],
            "practiced_at": row[5],
        }

    def list_dsa_logs(self, limit: int = 40) -> List[Dict[str, object]]:
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, topic, difficulty, outcome, note, practiced_at FROM dsa_logs "
                "ORDER BY practiced_at DESC, rowid DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            )
            rows = cursor.fetchall()
        return [
            {
                "id": r[0],
                "topic": r[1],
                "difficulty": r[2],
                "outcome": r[3],
                "note": r[4],
                "practiced_at": r[5],
            }
            for r in rows
        ]

    def delete_dsa_log(self, log_id: str) -> bool:
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM dsa_logs WHERE id = ?", (log_id,))
            deleted = int(cursor.rowcount or 0) > 0
            conn.commit()
        return deleted

    def get_weak_areas(self, limit: int = 12) -> List[Dict[str, object]]:
        """Summarizes drilled quiz and DSA topics ordered by miss rate then low practice count."""
        with self.memory._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT topic,
                       COUNT(*) AS attempts,
                       SUM(CASE WHEN outcome = 'incorrect' THEN 1 ELSE 0 END) AS missed,
                       MAX(created_at) AS last_at
                FROM quiz_attempts
                GROUP BY LOWER(topic)
                """
            )
            quiz_rows = cursor.fetchall()
            cursor.execute(
                """
                SELECT topic,
                       COUNT(*) AS attempts,
                       SUM(CASE WHEN outcome IN ('missed', 'partial') THEN 1 ELSE 0 END) AS missed,
                       MAX(practiced_at) AS last_at
                FROM dsa_logs
                GROUP BY LOWER(topic)
                """
            )
            dsa_rows = cursor.fetchall()

        combined: List[Dict[str, object]] = []
        for source, rows in (("quiz", quiz_rows), ("dsa", dsa_rows)):
            for r in rows:
                att = int(r[1] or 0)
                miss = int(r[2] or 0)
                combined.append({
                    "topic": r[0],
                    "source": source,
                    "attempts": att,
                    "missed": miss,
                    "miss_rate": round(miss / max(att, 1), 2),
                    "last_at": str(r[3] or ""),
                })
        combined.sort(key=lambda x: (-float(x["miss_rate"]), -int(x["missed"]), int(x["attempts"])))
        return combined[: max(1, min(50, int(limit)))]

    def format_weak_areas_text(self) -> str:
        items = self.get_weak_areas(limit=10)
        if not items:
            return "No practice records logged yet. Try `/quiz <topic>` to start drilling."
        lines = ["Weak-area summary (topics ordered by miss rate):"]
        for it in items:
            lines.append(
                f"- {it['topic']} [{it['source']}]: missed {it['missed']}/{it['attempts']} (last: {str(it['last_at'])[:10]})"
            )
        return "\n".join(lines)
