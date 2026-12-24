"""
KAKU — Local SQLite Usage-Data Report (read-only)
Queries real accumulated usage from `data/kaku_memory.sqlite` without modifying any rows.
Run: .\\.venv\\Scripts\\python.exe scripts/usage_report.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

DB_PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join("data", "kaku_memory.sqlite")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
        is not None
    )


def _count(conn: sqlite3.Connection, table: str, where: str = "") -> int:
    if not _table_exists(conn, table):
        return 0
    sql = f"SELECT COUNT(*) FROM {table}" + (f" WHERE {where}" if where else "")
    return int(conn.execute(sql).fetchone()[0] or 0)


def main() -> None:
    if not os.path.isfile(DB_PATH):
        print(f"Database not found: {DB_PATH}")
        sys.exit(1)

    uri = f"file:{os.path.abspath(DB_PATH)}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        print(f"DB: {DB_PATH} ({os.path.getsize(DB_PATH) / 1024:.1f} KB)")
        print(f"Tables present ({len(tables)}): {', '.join(tables)}")
        print("\n=== Core Conversation & Preferences ===")
        print(f"sessions:             {_count(conn, 'sessions')}")
        print(f"conversation_history: {_count(conn, 'conversation_history')}")
        if _table_exists(conn, "sessions"):
            rng = conn.execute("SELECT MIN(start_time), MAX(start_time) FROM sessions").fetchone()
            print(f"session_range_utc:    {rng[0]} -> {rng[1]}")
        if _table_exists(conn, "user_preferences"):
            prefs = conn.execute("SELECT key, value, updated_at FROM user_preferences ORDER BY key").fetchall()
            print(f"user_preferences ({len(prefs)}):")
            for k, v, ts in prefs:
                print(f"  - {k} = {v} (updated {ts})")

        print("\n=== Modes & Model Usage (mode_usage_events) ===")
        if not _table_exists(conn, "mode_usage_events"):
            print("table not yet created (0 events recorded)")
        else:
            total = _count(conn, "mode_usage_events")
            print(f"total_switch_events: {total}")
            rows = conn.execute(
                "SELECT mode_id, from_model, to_model, COUNT(*) FROM mode_usage_events "
                "GROUP BY mode_id, from_model, to_model ORDER BY COUNT(*) DESC"
            ).fetchall()
            for mid, fm, tm, cnt in rows:
                print(f"  - M{mid}: {fm} -> {tm} ({cnt}x)")

        print("\n=== Semantic Memory / RAG Breakdown ===")
        if _table_exists(conn, "semantic_memory"):
            rows = conn.execute(
                "SELECT source_type, COUNT(*) FROM semantic_memory GROUP BY source_type ORDER BY COUNT(*) DESC"
            ).fetchall()
            for st, cnt in rows:
                print(f"  - {st}: {cnt} chunk(s)")
        else:
            print("  (table missing)")

        print("\n=== Goals & Portfolio ===")
        if not _table_exists(conn, "goals"):
            print("goals: table not yet created (0 goals)")
        else:
            total_g = _count(conn, "goals")
            print(f"total_goals: {total_g}")
            for st, cnt in conn.execute("SELECT status, COUNT(*) FROM goals GROUP BY status ORDER BY status").fetchall():
                print(f"  - {st}: {cnt}")
            done_g = _count(conn, "goals", "status='done'")
            linked_g = _count(conn, "goals", "linked_project IS NOT NULL AND TRIM(linked_project) != ''")
            print(f"completion_rate: {(done_g / total_g * 100):.1f}%" if total_g else "completion_rate: n/a (0 goals)")
            print(f"linked_project_goals (portfolio): {linked_g}")

        print("\n=== Builder Task Plans ===")
        if not _table_exists(conn, "task_plans"):
            print("task_plans: table not yet created (0 plans)")
        else:
            total_p = _count(conn, "task_plans")
            print(f"total_plans: {total_p}")
            for st, cnt in conn.execute("SELECT status, COUNT(*) FROM task_plans GROUP BY status ORDER BY status").fetchall():
                print(f"  - {st}: {cnt}")
            done_p = _count(conn, "task_plans", "status='completed'")
            print(f"completion_rate: {(done_p / total_p * 100):.1f}%" if total_p else "completion_rate: n/a (0 plans)")

        print("\n=== Student & Career Features ===")
        for label, tbl in (
            ("quiz_attempts (/quiz)", "quiz_attempts"),
            ("dsa_logs (DSA tracker)", "dsa_logs"),
            ("interview_history (/interview)", "interview_history"),
        ):
            if not _table_exists(conn, tbl):
                print(f"{label}: table not yet created (0 entries)")
            else:
                print(f"{label}: {_count(conn, tbl)} entries")
        if _table_exists(conn, "semantic_memory"):
            papers = _count(conn, "semantic_memory", "source_type='paper'")
            study_notes = _count(conn, "semantic_memory", "source_type='study_note'")
            print(f"paper summaries (source_type='paper'): {papers}")
            print(f"study notes (source_type='study_note'): {study_notes}")

        # Show backup files currently on disk
        bdir = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "backups")
        backups = sorted(os.listdir(bdir)) if os.path.isdir(bdir) else []
        print(f"\n=== Rolling Backups ({bdir}) ===")
        print(f"count: {len(backups)}")
        for b in backups:
            sz = os.path.getsize(os.path.join(bdir, b)) / 1024
            print(f"  - {b} ({sz:.1f} KB)")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
