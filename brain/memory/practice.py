"""
KAKU Memory — Local Study Practice Store (Quiz Attempts)
Tracks topics drilled and self-reported correct/incorrect outcomes to surface
weak areas (never gamified scores or streaks). 100% local SQLite.
"""

from __future__ import annotations

import uuid
from typing import Dict, List, Optional

VALID_QUIZ_OUTCOMES = ("correct", "incorrect")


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

    def get_weak_areas(self, limit: int = 12) -> List[Dict[str, object]]:
        """Summarizes drilled topics ordered by miss rate then miss count."""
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
                ORDER BY (CAST(SUM(CASE WHEN outcome = 'incorrect' THEN 1 ELSE 0 END) AS REAL) / COUNT(*)) DESC,
                         missed DESC,
                         attempts ASC
                LIMIT ?
                """,
                (max(1, min(50, int(limit))),),
            )
            rows = cursor.fetchall()
        return [
            {
                "topic": r[0],
                "source": "quiz",
                "attempts": int(r[1] or 0),
                "missed": int(r[2] or 0),
                "miss_rate": round((int(r[2] or 0) / int(r[1] or 1)), 2),
                "last_at": str(r[3] or ""),
            }
            for r in rows
        ]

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
