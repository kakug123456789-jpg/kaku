"""
KAKU — Memory Manager (SQLite Persistent Storage)
Stores conversational context, user preferences, and assistant memories.
"""

import math
import re
import sqlite3
import os
import json
import threading
import time
import uuid
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import List, Dict, Optional

import numpy as np

logger = logging.getLogger("KakuMemory")


INTERNAL_PREF_KEYS = frozenset({
    "active_mode",
    "mode_model_overrides",
    "adaptive_routing",
    "dismissed_mode_nudges",
    "calendar_ics_dir",
    "study_indexed_dirs",
    "wake_word_enabled",
})


_RAG_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "what", "when", "where", "how", "why",
    "who", "can", "could", "would", "should", "about", "into", "your", "you",
})


def _tokenize_keywords(text: str) -> set[str]:
    if not isinstance(text, str) or not text:
        return set()
    return {
        tok for tok in re.findall(r"[a-z0-9_]{3,}", text.lower())
        if tok not in _RAG_STOPWORDS
    }


def _parse_sqlite_ts(raw: Optional[str]) -> Optional[float]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def format_sqlite_recovery_message(db_path: str, exc: Exception) -> str:
    """Builds an actionable recovery hint pointing at rolling backups in data/backups/."""
    msg = str(exc or "").lower()
    backup_dir = os.path.join(os.path.dirname(os.path.abspath(db_path)) or ".", "backups")
    backups = []
    if os.path.isdir(backup_dir):
        backups = sorted(
            (f for f in os.listdir(backup_dir) if f.endswith(".sqlite")),
            reverse=True,
        )
    if "locked" in msg or "busy" in msg:
        return (
            f"SQLite database '{db_path}' is locked by another process. "
            "Close duplicate KAKU instances (check Task Manager for python/pythonw) and retry."
        )
    if any(k in msg for k in ("malformed", "not a database", "corrupt", "disk image")):
        if backups:
            return (
                f"SQLite database '{db_path}' appears corrupted ({exc}). "
                f"Stop KAKU and restore the latest rolling backup from '{backup_dir}' "
                f"(newest: {backups[0]})."
            )
        return (
            f"SQLite database '{db_path}' appears corrupted ({exc}), and no rolling backups "
            f"were found in '{backup_dir}'. Automatic recovery is impossible without a backup; "
            "move the damaged file aside so KAKU can create a fresh database."
        )
    return f"SQLite database error at '{db_path}': {exc}"


class MemoryManager:
    def __init__(
        self,
        db_path: str = "data/kaku_memory.sqlite",
        *,
        rag_cosine_weight: float = 0.78,
        rag_recency_weight: float = 0.10,
        rag_keyword_weight: float = 0.12,
        rag_recency_half_life_days: float = 14.0,
    ):
        self.db_path = db_path
        self.rag_cosine_weight = max(0.0, float(rag_cosine_weight))
        self.rag_recency_weight = max(0.0, float(rag_recency_weight))
        self.rag_keyword_weight = max(0.0, float(rag_keyword_weight))
        self.rag_recency_half_life_days = max(0.5, float(rag_recency_half_life_days))
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_db()
        self.current_session_id = self._start_new_session()
        # In-memory vectorized embedding matrix cache guarded by RLock for thread safety
        self._lock = threading.RLock()
        self._vec_cache: Optional[tuple] = None

    @contextmanager
    def _connect(self):
        """Yields a WAL-configured SQLite connection with busy timeout and clean commit/close."""
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self):
        """Initialize all database tables, WAL journaling, and query indexes."""
        try:
            self._init_db_inner()
        except sqlite3.DatabaseError as exc:
            hint = format_sqlite_recovery_message(self.db_path, exc)
            logger.error("💥 %s", hint)
            raise RuntimeError(hint) from exc

    def _init_db_inner(self):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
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
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS semantic_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_type TEXT NOT NULL,
                    source_ref TEXT NOT NULL,
                    content TEXT NOT NULL,
                    embedding BLOB NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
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
            cursor.execute("PRAGMA table_info(sessions)")
            s_cols = [row[1] for row in cursor.fetchall()]
            if "title" not in s_cols:
                cursor.execute("ALTER TABLE sessions ADD COLUMN title TEXT")
                logger.info("🧠 Migrated sessions: added title column.")
            if "pinned" not in s_cols:
                cursor.execute("ALTER TABLE sessions ADD COLUMN pinned INTEGER DEFAULT 0")
                logger.info("🧠 Migrated sessions: added pinned column.")
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_conv_session_id ON conversation_history(session_id)"
            )
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS mode_usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mode_id INTEGER NOT NULL,
                    from_model TEXT NOT NULL,
                    to_model TEXT NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_mode_usage_mode ON mode_usage_events(mode_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_semantic_ref ON semantic_memory(source_type, source_ref)"
            )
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

    def list_sessions(self, limit: int = 30) -> List[Dict[str, object]]:
        """Lists recent non-empty conversation threads with pinned threads first."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT s.session_id,
                       s.title,
                       s.start_time,
                       s.end_time,
                       s.turn_count,
                       COALESCE(s.pinned, 0),
                       (SELECT content FROM conversation_history ch
                        WHERE ch.session_id = s.session_id AND ch.role = 'user'
                        ORDER BY ch.id ASC LIMIT 1) AS first_user
                FROM sessions s
                WHERE s.turn_count > 0 OR s.session_id = ?
                ORDER BY COALESCE(s.pinned, 0) DESC, s.start_time DESC
                LIMIT ?
                """,
                (self.current_session_id, limit),
            )
            rows = cursor.fetchall()

        results: List[Dict[str, object]] = []
        for sid, title, start_t, end_t, turn_count, pinned, first_user in rows:
            auto = (first_user or "New conversation").strip().replace("\n", " ")
            if len(auto) > 52:
                auto = auto[:49].rstrip() + "..."
            results.append({
                "session_id": sid,
                "title": (title or "").strip() or auto,
                "start_time": start_t,
                "end_time": end_t,
                "turn_count": int(turn_count or 0),
                "pinned": bool(pinned),
                "is_active": sid == self.current_session_id,
            })
        return results

    def toggle_pin_session(self, session_id: str) -> Optional[bool]:
        """Toggles the pinned status of a conversation thread."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COALESCE(pinned, 0) FROM sessions WHERE session_id = ?", (session_id,))
            row = cursor.fetchone()
            if not row:
                return None
            new_val = 0 if int(row[0] or 0) else 1
            cursor.execute("UPDATE sessions SET pinned = ? WHERE session_id = ?", (new_val, session_id))
            return bool(new_val)

    def get_session_messages(self, session_id: str) -> List[Dict[str, str]]:
        """Returns all messages belonging to a specific session in chronological order."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT role, content, timestamp FROM conversation_history "
                "WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            )
            rows = cursor.fetchall()
        return [{"role": r[0], "content": r[1], "timestamp": r[2]} for r in rows]

    def switch_session(self, session_id: str) -> bool:
        """Switches the active conversation thread if the session exists."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session_id,))
            if not cursor.fetchone():
                return False
        self.current_session_id = session_id
        return True

    def rename_session(self, session_id: str, title: str) -> bool:
        """Updates the display title of a conversation thread."""
        clean = (title or "").strip()[:100]
        if not clean:
            return False
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE sessions SET title = ? WHERE session_id = ?",
                (clean, session_id),
            )
            return cursor.rowcount > 0

    def delete_session(self, session_id: str) -> bool:
        """Deletes a thread and all of its stored messages."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM conversation_history WHERE session_id = ?", (session_id,))
            cursor.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            deleted = cursor.rowcount > 0
        if session_id == self.current_session_id:
            self.current_session_id = self._start_new_session()
        return deleted

    def export_session_markdown(self, session_id: Optional[str] = None) -> str:
        """Formats a conversation thread as clean downloadable Markdown."""
        sid = session_id or self.current_session_id
        msgs = self.get_session_messages(sid)
        lines = [f"# KAKU Conversation ({sid[:8]})", ""]
        for m in msgs:
            heading = "## You" if m["role"] == "user" else "## KAKU"
            ts = f" _{m['timestamp']}_" if m.get("timestamp") else ""
            lines.append(f"{heading}{ts}")
            lines.append("")
            lines.append(m["content"])
            lines.append("")
        return "\n".join(lines).strip() + "\n"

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

    def delete_preference(self, key: str) -> bool:
        """Removes a stored preference/fact by key."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM user_preferences WHERE key = ?", (key,))
            return cursor.rowcount > 0

    def list_user_facts(self) -> List[Dict[str, str]]:
        """Lists user-facing saved memories/preferences, excluding internal runtime keys."""
        prefs = self.get_all_preferences()
        return [
            {"key": k, "value": v}
            for k, v in sorted(prefs.items())
            if k not in INTERNAL_PREF_KEYS
        ]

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
            if k != "user_name" and k not in INTERNAL_PREF_KEYS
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

    # ── Semantic Vector Memory (nomic-embed-text:v1.5) ───────────────────

    def store_embedding(
        self,
        source_type: str,
        source_ref: str,
        content: str,
        vector: List[float],
    ) -> None:
        """Stores a normalized float32 embedding vector alongside content in SQLite."""
        clean = (content or "").strip()
        if not clean or not vector:
            return
        arr = np.asarray(vector, dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        if norm > 0:
            arr = arr / norm
        blob = arr.tobytes()
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM semantic_memory WHERE source_type = ? AND source_ref = ?",
                (source_type, source_ref),
            )
            cursor.execute(
                "INSERT INTO semantic_memory (source_type, source_ref, content, embedding) VALUES (?, ?, ?, ?)",
                (source_type, source_ref, clean[:2000], blob),
            )
            # Keep semantic table bounded for fast in-memory cosine scans
            cursor.execute(
                "DELETE FROM semantic_memory WHERE id NOT IN "
                "(SELECT id FROM semantic_memory ORDER BY id DESC LIMIT 600)"
            )
        # Incremental in-memory matrix cache update avoids full 600-BLOB reload on every turn
        now_ts = time.time()
        with self._lock:
            cache = self._vec_cache
            if cache is not None and cache[0] == arr.shape[0]:
                dim, meta, mat = cache
                new_key = (source_type, source_ref)
                keep_idx = [i for i, m in enumerate(meta) if (m[0], m[1]) != new_key]
                entry = (source_type, source_ref, clean[:2000], now_ts)
                if len(keep_idx) == len(meta):
                    new_meta = [entry] + meta
                    new_mat = np.vstack([arr.reshape(1, -1), mat]) if mat.shape[0] > 0 else arr.reshape(1, -1)
                else:
                    new_meta = [entry] + [meta[i] for i in keep_idx]
                    kept_mat = mat[keep_idx] if keep_idx else np.empty((0, dim), dtype=np.float32)
                    new_mat = np.vstack([arr.reshape(1, -1), kept_mat])
                if len(new_meta) > 600:
                    new_meta = new_meta[:600]
                    new_mat = new_mat[:600]
                self._vec_cache = (dim, new_meta, new_mat)
            else:
                self._vec_cache = None

    def _load_vec_matrix(self, expected_dim: int) -> tuple:
        """Builds and caches a contiguous float32 matrix for BLAS cosine similarity."""
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT source_type, source_ref, content, embedding, created_at "
                "FROM semantic_memory ORDER BY id DESC LIMIT 600"
            )
            rows = cursor.fetchall()

        meta: List[tuple] = []
        vecs: List[np.ndarray] = []
        for s_type, s_ref, text, blob, created_at in rows:
            vec = np.frombuffer(blob, dtype=np.float32)
            if vec.shape[0] != expected_dim:
                continue
            meta.append((s_type, s_ref, text, _parse_sqlite_ts(created_at)))
            vecs.append(vec)
        mat = np.vstack(vecs).astype(np.float32, copy=False) if vecs else np.empty((0, expected_dim), dtype=np.float32)
        with self._lock:
            self._vec_cache = (expected_dim, meta, mat)
            return self._vec_cache

    def get_rag_config(self) -> Dict[str, object]:
        return {
            "cosine_weight": self.rag_cosine_weight,
            "recency_weight": self.rag_recency_weight,
            "keyword_weight": self.rag_keyword_weight,
            "recency_half_life_days": self.rag_recency_half_life_days,
        }

    def search_semantic(
        self,
        query_vector: List[float],
        top_k: int = 4,
        min_score: float = 0.42,
        query_text: str = "",
        rerank: bool = True,
    ) -> List[Dict[str, object]]:
        """
        Vectorized BLAS cosine similarity search with optional lightweight hybrid reranking
        (recency decay + keyword overlap). Gracefully falls back to pure cosine when
        query_text or timestamps are missing.
        """
        if not query_vector:
            return []
        q = np.asarray(query_vector, dtype=np.float32)
        q_norm = float(np.linalg.norm(q))
        if q_norm == 0:
            return []
        q = q / q_norm

        with self._lock:
            cache = self._vec_cache
        if cache is None or cache[0] != q.shape[0]:
            cache = self._load_vec_matrix(q.shape[0])
        _, meta, mat = cache
        if mat.shape[0] == 0:
            return []

        sims = mat @ q
        use_rerank = bool(rerank and (self.rag_recency_weight > 0 or self.rag_keyword_weight > 0))
        candidate_floor = min_score * 0.85 if use_rerank else min_score
        hits = np.flatnonzero(sims >= candidate_floor)
        if hits.size == 0:
            return []

        pool = hits[np.argsort(sims[hits])[::-1][: max(top_k * 8, 24)]]
        q_tokens = _tokenize_keywords(query_text) if use_rerank else set()
        now_ts = time.time()
        half_life_s = self.rag_recency_half_life_days * 86400.0
        scored: List[tuple] = []

        for idx in pool:
            cos_val = float(sims[idx])
            s_type, s_ref, text, created_ts = meta[idx]
            if not use_rerank:
                scored.append((cos_val, cos_val, 0.0, 0.0, s_type, s_ref, text))
                continue

            w_cos = self.rag_cosine_weight
            w_rec = self.rag_recency_weight if created_ts is not None else 0.0
            w_kw = self.rag_keyword_weight if q_tokens else 0.0
            total_w = w_cos + w_rec + w_kw
            if total_w <= 0:
                scored.append((cos_val, cos_val, 0.0, 0.0, s_type, s_ref, text))
                continue

            rec_val = 0.0
            if w_rec > 0 and created_ts is not None:
                age_s = max(0.0, now_ts - created_ts)
                rec_val = math.exp(-math.log(2.0) * (age_s / half_life_s))

            kw_val = 0.0
            if w_kw > 0:
                c_tokens = _tokenize_keywords(text)
                if c_tokens:
                    kw_val = len(q_tokens & c_tokens) / len(q_tokens)

            blended = (w_cos * cos_val + w_rec * rec_val + w_kw * kw_val) / total_w
            if blended >= min_score or cos_val >= min_score:
                scored.append((blended, cos_val, rec_val, kw_val, s_type, s_ref, text))

        scored.sort(key=lambda t: t[0], reverse=True)
        return [
            {
                "score": round(blended, 3),
                "cosine": round(cos_val, 3),
                "recency": round(rec_val, 3),
                "keyword_overlap": round(kw_val, 3),
                "source_type": s_type,
                "source_ref": s_ref,
                "content": text,
            }
            for blended, cos_val, rec_val, kw_val, s_type, s_ref, text in scored[:top_k]
        ]

    def list_indexed_sources(
        self,
        source_types: Optional[tuple] = ("note", "study_note", "paper"),
    ) -> List[Dict[str, object]]:
        """Lists unique indexed documents grouped from `semantic_memory` rows."""
        with self._connect() as conn:
            cursor = conn.cursor()
            if source_types:
                placeholders = ",".join("?" for _ in source_types)
                cursor.execute(
                    f"SELECT source_type, source_ref, created_at FROM semantic_memory "
                    f"WHERE source_type IN ({placeholders}) ORDER BY id DESC",
                    tuple(source_types),
                )
            else:
                cursor.execute("SELECT source_type, source_ref, created_at FROM semantic_memory ORDER BY id DESC")
            rows = cursor.fetchall()

        grouped: Dict[tuple, Dict[str, object]] = {}
        for s_type, s_ref, created_at in rows:
            base = str(s_ref).split("#", 1)[0]
            key = (str(s_type), base)
            item = grouped.get(key)
            if item is None:
                grouped[key] = {
                    "source_type": str(s_type),
                    "source": base,
                    "chunks": 1,
                    "last_indexed": str(created_at or ""),
                }
            else:
                item["chunks"] = int(item["chunks"]) + 1
                if str(created_at or "") > str(item["last_indexed"]):
                    item["last_indexed"] = str(created_at or "")
        return sorted(grouped.values(), key=lambda x: str(x["last_indexed"]), reverse=True)

    def delete_indexed_source(self, source_type: str, source_prefix: str) -> int:
        """Removes all semantic_memory chunks belonging to a document and invalidates cache."""
        clean_type = (source_type or "").strip()
        clean_prefix = (source_prefix or "").strip()
        if not clean_type or not clean_prefix:
            return 0
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM semantic_memory WHERE source_type = ? AND (source_ref = ? OR source_ref LIKE ?)",
                (clean_type, clean_prefix, f"{clean_prefix}#%"),
            )
            deleted = int(cursor.rowcount or 0)
            conn.commit()
        if deleted > 0:
            with self._lock:
                self._vec_cache = None
        return deleted

    def search_study_keyword(self, query: str, limit: int = 4) -> List[Dict[str, object]]:
        """Offline keyword fallback across indexed study_note/note/paper chunks."""
        tokens = _tokenize_keywords(query)
        if not tokens:
            return []
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT source_type, source_ref, content FROM semantic_memory "
                "WHERE source_type IN ('study_note', 'note', 'paper') ORDER BY id DESC LIMIT 300"
            )
            rows = cursor.fetchall()
        scored = []
        for s_type, s_ref, content in rows:
            c_tokens = _tokenize_keywords(str(content or ""))
            hits = len(tokens & c_tokens)
            if hits > 0:
                scored.append((hits / len(tokens), s_type, s_ref, content))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {"score": round(sc, 3), "source_type": st, "source_ref": sr, "content": txt}
            for sc, st, sr, txt in scored[:limit]
        ]

    # ── Statistics ─────────────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, object]:
        """
        Return memory statistics:
        - total_messages, total_sessions, total_preferences, semantic_vectors, db_size_bytes
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM conversation_history")
            total_messages = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM sessions")
            total_sessions = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM user_preferences")
            total_preferences = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM semantic_memory")
            semantic_vectors = cursor.fetchone()[0]

        db_size = os.path.getsize(self.db_path) if os.path.exists(self.db_path) else 0

        stats = {
            "total_messages": total_messages,
            "total_sessions": total_sessions,
            "total_preferences": total_preferences,
            "semantic_vectors": semantic_vectors,
            "db_size_bytes": db_size,
            "rag": self.get_rag_config(),
        }
        logger.debug("📊 Memory stats: %s", stats)
        return stats

    # ── Local Mode Usage-Pattern Learning (zero external telemetry) ────────

    def record_mode_model_switch(self, mode_id: int, from_model: str, to_model: str) -> None:
        """Records a manual mode/model switch locally in SQLite for optional default nudges."""
        src = (from_model or "").strip()
        dst = (to_model or "").strip()
        if not isinstance(mode_id, int) or mode_id < 1 or not dst or src == dst:
            return
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO mode_usage_events (mode_id, from_model, to_model) VALUES (?, ?, ?)",
                (mode_id, src[:120], dst[:120]),
            )

    def _get_dismissed_nudges(self) -> set[str]:
        raw = self.get_preference("dismissed_mode_nudges")
        if not raw:
            return set()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return {str(x) for x in parsed if isinstance(x, str)}
        except Exception:
            pass
        return set()

    def dismiss_mode_nudge(self, mode_id: int, model: str) -> None:
        """Marks a mode/model default nudge as dismissed so it is only shown once."""
        clean = (model or "").strip()
        if not clean:
            return
        dismissed = self._get_dismissed_nudges()
        dismissed.add(f"{int(mode_id)}:{clean}")
        self.set_preference("dismissed_mode_nudges", json.dumps(sorted(dismissed)))

    def reset_mode_usage(self) -> None:
        """Clears local mode switch history and dismissed nudges."""
        with self._connect() as conn:
            conn.execute("DELETE FROM mode_usage_events")
            conn.execute("DELETE FROM user_preferences WHERE key = 'dismissed_mode_nudges'")

    def get_mode_usage_summary(
        self,
        *,
        min_switches: int = 5,
        current_overrides: Optional[Dict[int, str]] = None,
        mode_defaults: Optional[Dict[int, str]] = None,
    ) -> Dict[str, object]:
        """Summarizes local switch frequencies and suggests (never auto-applies) new defaults."""
        overrides = current_overrides or {}
        defaults = mode_defaults or {}
        dismissed = self._get_dismissed_nudges()
        threshold = max(1, int(min_switches))

        with self._connect() as conn:
            rows = conn.execute(
                "SELECT mode_id, to_model, COUNT(*) AS cnt "
                "FROM mode_usage_events "
                "GROUP BY mode_id, to_model "
                "ORDER BY mode_id ASC, cnt DESC"
            ).fetchall()

        counts: List[Dict[str, object]] = []
        top_by_mode: Dict[int, tuple[str, int]] = {}
        for mode_id, to_model, cnt in rows:
            counts.append({"mode_id": int(mode_id), "model": str(to_model), "count": int(cnt)})
            if int(mode_id) not in top_by_mode:
                top_by_mode[int(mode_id)] = (str(to_model), int(cnt))

        suggestions: List[Dict[str, object]] = []
        for mode_id, (model, cnt) in sorted(top_by_mode.items()):
            if cnt < threshold:
                continue
            effective = overrides.get(mode_id) or defaults.get(mode_id, "")
            if model == effective:
                continue
            if f"{mode_id}:{model}" in dismissed:
                continue
            suggestions.append({
                "mode_id": mode_id,
                "suggested_model": model,
                "current_model": effective,
                "count": cnt,
            })

        return {"counts": counts, "suggestions": suggestions, "min_switches": threshold}

    def get_contextual_goal_nudges(
        self,
        *,
        mode_id: int,
        goals: List[Dict[str, Optional[str]]],
    ) -> List[Dict[str, object]]:
        """
        Matches open/in_progress goals to the active mode context, reusing the existing
        dismissed_mode_nudges store (zero second nudge system). Never auto-acts on a goal.
        """
        mode_keywords = {
            3: ("study", "exam", "dsa", "quiz", "proof", "theorem", "math", "notes", "research", "learn", "paper", "course", "graph", "ml", "ai"),
            4: ("kaku", "code", "bug", "fix", "refactor", "build", "api", "test", "ui", "css", "script", "app", "repo", "vad"),
        }
        kws = mode_keywords.get(int(mode_id))
        if not kws or not goals:
            return []
        dismissed = self._get_dismissed_nudges()
        for g in goals:
            if g.get("status") not in ("open", "in_progress"):
                continue
            gid = str(g.get("id") or "")
            if not gid:
                continue
            key = f"goal:{gid}:mode:{int(mode_id)}"
            if key in dismissed:
                continue
            hay = f"{g.get('text') or ''} {g.get('linked_project') or ''}".lower()
            if any(re.search(rf"\b{re.escape(kw)}\b", hay) for kw in kws):
                return [{
                    "dismiss_key": key,
                    "goal_id": gid,
                    "mode_id": int(mode_id),
                    "text": str(g.get("text") or ""),
                    "linked_project": str(g.get("linked_project") or ""),
                }]
        return []

    def dismiss_nudge_key(self, key: str) -> None:
        """Persists any nudge dismissal key (mode switch or goal-context) in the shared list."""
        clean = (key or "").strip()[:120]
        if not clean:
            return
        dismissed = self._get_dismissed_nudges()
        dismissed.add(clean)
        self.set_preference("dismissed_mode_nudges", json.dumps(sorted(dismissed)))

    def health_check(self) -> Dict[str, object]:
        """Runs a fast non-blocking SQLite WAL integrity probe."""
        with self._connect() as conn:
            cursor = conn.cursor()
            integrity = cursor.execute("PRAGMA quick_check(1)").fetchone()[0]
            journal = cursor.execute("PRAGMA journal_mode").fetchone()[0]
            vec_count = cursor.execute("SELECT COUNT(*) FROM semantic_memory").fetchone()[0]
            msg_count = cursor.execute("SELECT COUNT(*) FROM conversation_history").fetchone()[0]
        db_size = os.path.getsize(self.db_path) if os.path.exists(self.db_path) else 0
        return {
            "ok": str(integrity).lower() == "ok",
            "integrity": str(integrity),
            "journal_mode": str(journal).lower(),
            "semantic_vectors": int(vec_count),
            "total_messages": int(msg_count),
            "db_size_kb": round(db_size / 1024.0, 1),
        }

    def optimize_and_check(self) -> bool:
        """Checkpoints WAL passively and runs SQLite query-planner optimization."""
        with self._connect() as conn:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            conn.execute("PRAGMA optimize")
            row = conn.execute("PRAGMA quick_check(1)").fetchone()
        return bool(row and str(row[0]).lower() == "ok")

    def backup_database(self, backup_dir: str, max_backups: int = 3) -> Optional[str]:
        """Creates a safe atomic online SQLite backup while live in WAL mode."""
        if not os.path.isfile(self.db_path):
            return None
        import time as _time
        os.makedirs(backup_dir, exist_ok=True)
        stamp = _time.strftime("%Y%m%d_%H%M%S")
        dest = os.path.join(backup_dir, f"kaku_memory_{stamp}.sqlite")
        src_conn = sqlite3.connect(self.db_path, timeout=5.0)
        dst_conn = sqlite3.connect(dest)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        # Rotate old backups so disk stays lean
        existing = sorted(
            (os.path.join(backup_dir, f) for f in os.listdir(backup_dir) if f.startswith("kaku_memory_") and f.endswith(".sqlite")),
            key=os.path.getmtime,
            reverse=True,
        )
        for old_path in existing[max_backups:]:
            try:
                os.remove(old_path)
            except OSError:
                pass
        return dest

    def backup_database_if_stale(
        self,
        backup_dir: str,
        max_age_hours: float = 6.0,
        max_backups: int = 3,
    ) -> Optional[str]:
        """Creates a rolling backup only when none exists or the newest is older than max_age_hours."""
        if not os.path.isfile(self.db_path):
            return None
        if os.path.isdir(backup_dir):
            existing = sorted(
                (
                    os.path.join(backup_dir, f)
                    for f in os.listdir(backup_dir)
                    if f.startswith("kaku_memory_") and f.endswith(".sqlite")
                ),
                key=os.path.getmtime,
                reverse=True,
            )
            if existing:
                age_hours = (time.time() - os.path.getmtime(existing[0])) / 3600.0
                if age_hours < max_age_hours:
                    return None
        return self.backup_database(backup_dir, max_backups=max_backups)
