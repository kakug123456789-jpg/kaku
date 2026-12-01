"""
KAKU — Memory Manager (SQLite Persistent Storage)
Stores conversational context, user preferences, and assistant memories.
"""

import sqlite3
import os
import json
import uuid
import logging
from contextlib import contextmanager
from typing import List, Dict, Optional

logger = logging.getLogger("KakuMemory")


class MemoryManager:
    def __init__(self, db_path: str = "data/kaku_memory.sqlite"):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()
        self.current_session_id = self._start_new_session()

    @contextmanager
    def _connect(self):
        """Yields a SQLite connection and ensures it is committed and closed."""
        conn = sqlite3.connect(self.db_path)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self):
        """Initialize all database tables (original + new Day 6 tables)."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS conversation_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
            # Day 6: Session tracking table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    start_time DATETIME DEFAULT CURRENT_TIMESTAMP,
                    end_time DATETIME,
                    turn_count INTEGER DEFAULT 0,
                    summary TEXT
                )
            """)
            # Day 6: Add session_id column to conversation_history if missing
            cursor.execute("PRAGMA table_info(conversation_history)")
            columns = [row[1] for row in cursor.fetchall()]
            if "session_id" not in columns:
                cursor.execute(
                    "ALTER TABLE conversation_history ADD COLUMN session_id TEXT"
                )
                logger.info("🧠 Migrated conversation_history: added session_id column.")
            conn.commit()
            logger.info("🧠 Memory database initialized at %s", self.db_path)

    # ── Session Tracking ──────────────────────────────────────────────────

    def _start_new_session(self) -> str:
        """Create a new session record and return its session_id."""
        session_id = str(uuid.uuid4())
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO sessions (session_id) VALUES (?)",
                (session_id,)
            )
            conn.commit()
        logger.info("🆕 New session started: %s", session_id[:8])
        return session_id

    def end_session(self, session_id: Optional[str] = None):
        """Mark a session as ended by setting its end_time."""
        sid = session_id or self.current_session_id
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE sessions SET end_time = CURRENT_TIMESTAMP WHERE session_id = ?",
                (sid,)
            )
            conn.commit()
        logger.info("🔚 Session ended: %s", sid[:8])

    def start_fresh_session(self) -> str:
        """Ends the current conversation session and starts a clean fresh session."""
        try:
            self.end_session(self.current_session_id)
        except Exception:
            pass
        self.current_session_id = self._start_new_session()
        return self.current_session_id

    # ── Message Storage ───────────────────────────────────────────────────

    def add_message(self, role: str, content: str, session_id: Optional[str] = None):
        """Store a message in conversation_history with session association."""
        sid = session_id or self.current_session_id
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO conversation_history (role, content, session_id) VALUES (?, ?, ?)",
                (role, content, sid)
            )
            # Increment session turn count (each user+assistant pair is counted individually)
            cursor.execute(
                "UPDATE sessions SET turn_count = turn_count + 1 WHERE session_id = ?",
                (sid,)
            )
            conn.commit()

    def get_recent_history(self, limit: int = 10, session_id: Optional[str] = None) -> List[Dict[str, str]]:
        """
        Retrieve recent conversation messages.
        If session_id is provided, filters to that session only.
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            if session_id:
                cursor.execute(
                    "SELECT role, content FROM conversation_history "
                    "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                    (session_id, limit)
                )
            else:
                cursor.execute(
                    "SELECT role, content FROM conversation_history ORDER BY id DESC LIMIT ?",
                    (limit,)
                )
            rows = cursor.fetchall()
            return [{"role": r[0], "content": r[1]} for r in reversed(rows)]

    def get_current_session_history(self) -> List[Dict[str, str]]:
        """Return all messages from the current active session."""
        return self.get_recent_history(limit=9999, session_id=self.current_session_id)

    # ── Preference Persistence ────────────────────────────────────────────

    def set_preference(self, key: str, value: str):
        """Store or update a user preference (survives across sessions)."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO user_preferences (key, value, updated_at) "
                "VALUES (?, ?, CURRENT_TIMESTAMP)",
                (key, value)
            )
            conn.commit()
        logger.info("💾 Preference saved: %s = %s", key, value)

    def get_preference(self, key: str) -> Optional[str]:
        """Retrieve a single user preference by key."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT value FROM user_preferences WHERE key = ?",
                (key,)
            )
            row = cursor.fetchone()
            return row[0] if row else None

    def set_user_name(self, name: str):
        """Store the user's preferred name."""
        self.set_preference("user_name", name)
        logger.info("👤 User name set to: %s", name)

    def get_user_name(self) -> Optional[str]:
        """Retrieve the user's stored name."""
        return self.get_preference("user_name")

    def get_all_preferences(self) -> Dict[str, str]:
        """Retrieve all stored user preferences as a dict."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT key, value FROM user_preferences")
            rows = cursor.fetchall()
            return {r[0]: r[1] for r in rows}

    # ── Session Summarization ─────────────────────────────────────────────

    def summarize_session(self, session_id: str, summary_text: str):
        """Store a summary for a completed session."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE sessions SET summary = ? WHERE session_id = ?",
                (summary_text, session_id)
            )
            conn.commit()
        logger.info("📝 Session %s summarized.", session_id[:8])

    def get_recent_session_summaries(self, limit: int = 3) -> List[Dict[str, str]]:
        """Retrieve summaries from prior sessions (most recent first)."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT session_id, summary, start_time FROM sessions "
                "WHERE summary IS NOT NULL AND session_id != ? "
                "ORDER BY start_time DESC LIMIT ?",
                (self.current_session_id, limit)
            )
            rows = cursor.fetchall()
            return [
                {"session_id": r[0], "summary": r[1], "start_time": r[2]}
                for r in rows
            ]

    # ── Memory Search ─────────────────────────────────────────────────────

    def search_history(self, query: str, limit: int = 5) -> List[Dict[str, str]]:
        """Simple LIKE-based search across stored messages."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT role, content, timestamp FROM conversation_history "
                "WHERE content LIKE ? ORDER BY id DESC LIMIT ?",
                (f"%{query}%", limit)
            )
            rows = cursor.fetchall()
            return [
                {"role": r[0], "content": r[1], "timestamp": r[2]}
                for r in rows
            ]

    # ── Context Builder for LLM ───────────────────────────────────────────

    def build_context_messages(
        self,
        system_prompt: str,
        limit: int = 4,
        include_prior_summaries: bool = False,
    ) -> List[Dict[str, str]]:
        """
        Build a clean message list ready for LLM injection:
        1. System prompt enriched with user identity and non-internal preferences.
        2. Recent conversation history from the current active session only.
        """
        memory_lines = []

        user_name = self.get_user_name()
        if user_name:
            memory_lines.append(f"The user's name is {user_name}. Address them by name when appropriate.")

        prefs = self.get_all_preferences()
        # Exclude user_name and internal UI/state keys so they don't confuse conversation topics
        other_prefs = {
            k: v for k, v in prefs.items()
            if k not in ("user_name", "active_mode")
        }
        if other_prefs:
            pref_str = ", ".join(f"{k}: {v}" for k, v in other_prefs.items())
            memory_lines.append(f"Known user preferences: {pref_str}.")

        if include_prior_summaries:
            prior_summaries = self.get_recent_session_summaries(limit=2)
            if prior_summaries:
                summary_notes = "; ".join(s["summary"] for s in prior_summaries)
                memory_lines.append(f"Prior conversation context: {summary_notes}")

        # Build the enriched system prompt
        if memory_lines:
            memory_block = "\n".join(memory_lines)
            enriched_prompt = (
                f"{system_prompt}\n\n"
                f"[Memory Context]\n{memory_block}"
            )
        else:
            enriched_prompt = system_prompt

        messages = [{"role": "system", "content": enriched_prompt}]

        # Add recent conversation history from current session
        history = self.get_recent_history(limit=limit, session_id=self.current_session_id)
        messages.extend(history)

        return messages

    # ── Statistics ─────────────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, object]:
        """
        Return memory statistics:
        - total_messages: count of all stored messages
        - total_sessions: count of all sessions
        - total_preferences: count of stored preferences
        - db_size_bytes: size of the SQLite database file on disk
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM conversation_history")
            total_messages = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM sessions")
            total_sessions = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM user_preferences")
            total_preferences = cursor.fetchone()[0]

        db_size = os.path.getsize(self.db_path) if os.path.exists(self.db_path) else 0

        stats = {
            "total_messages": total_messages,
            "total_sessions": total_sessions,
            "total_preferences": total_preferences,
            "db_size_bytes": db_size,
        }
        logger.debug("📊 Memory stats: %s", stats)
        return stats
