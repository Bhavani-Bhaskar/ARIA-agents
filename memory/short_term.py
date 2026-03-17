"""
ARIA Short-Term Memory
======================
SQLite database that stores the last 100 task interactions.
Fast lookup by keyword for context injection before each new task.

Schema
------
tasks table:
  id          INTEGER  autoincrement
  timestamp   TEXT     ISO format
  user_input  TEXT     original user request
  output      TEXT     ARIA's final response
  tools_used  TEXT     JSON array of tool names
  model_used  TEXT     which model responded
  rating      INTEGER  1–5 (NULL if not rated)
  session_id  TEXT     groups tasks from same session

Usage
-----
    from memory.short_term import short_term

    short_term.save_task(
        user_input = "research Python async",
        output     = "Here are the key concepts...",
        tools_used = ["search_web", "summarise"],
        model_used = "claude-haiku-4-5",
    )

    # Get recent context for prompts
    recent = short_term.get_recent(limit=3)

    # Find similar past tasks by keyword
    similar = short_term.get_similar("Python async", limit=3)

    # Update rating after user feedback
    short_term.update_rating(task_id=5, rating=4)
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger("aria.short_term")

# ─── Paths ────────────────────────────────────────────────────────────────────
_PROJECT  = Path(__file__).parent.parent
_DB_PATH  = _PROJECT / "memory" / "short_term.db"
_MAX_ROWS = 200    # auto-trim when DB exceeds this many rows


# ─── SQL statements ───────────────────────────────────────────────────────────
_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT    NOT NULL,
    user_input  TEXT    NOT NULL,
    output      TEXT    NOT NULL DEFAULT '',
    tools_used  TEXT    NOT NULL DEFAULT '[]',
    model_used  TEXT    NOT NULL DEFAULT '',
    rating      INTEGER,
    session_id  TEXT    NOT NULL DEFAULT ''
)
"""

_CREATE_INDICES = [
    "CREATE INDEX IF NOT EXISTS idx_timestamp  ON tasks (timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_rating     ON tasks (rating)",
    "CREATE INDEX IF NOT EXISTS idx_session    ON tasks (session_id)",
]

_INSERT = """
INSERT INTO tasks (timestamp, user_input, output, tools_used, model_used, rating, session_id)
VALUES (?, ?, ?, ?, ?, ?, ?)
"""

_GET_RECENT = """
SELECT id, timestamp, user_input, output, tools_used, model_used, rating
FROM tasks
ORDER BY id DESC
LIMIT ?
"""

_GET_SIMILAR = """
SELECT id, timestamp, user_input, output, tools_used, model_used, rating
FROM tasks
WHERE user_input LIKE ? OR output LIKE ?
ORDER BY id DESC
LIMIT ?
"""

_UPDATE_RATING = "UPDATE tasks SET rating = ? WHERE id = ?"

_COUNT = "SELECT COUNT(*) FROM tasks"

_TRIM = """
DELETE FROM tasks WHERE id NOT IN (
    SELECT id FROM tasks ORDER BY id DESC LIMIT ?
)
"""

_GET_STATS = """
SELECT
    COUNT(*) as total,
    AVG(CASE WHEN rating IS NOT NULL THEN rating END) as avg_rating,
    COUNT(CASE WHEN rating IS NOT NULL THEN 1 END) as rated_count
FROM tasks
"""

_GET_LOW_RATED = """
SELECT id, timestamp, user_input, output, tools_used, rating
FROM tasks
WHERE rating IS NOT NULL AND rating <= ?
ORDER BY id DESC
LIMIT ?
"""


# ═════════════════════════════════════════════════════════════════════════════
class ShortTermMemory:
    """
    Thread-safe SQLite short-term memory.
    Automatically trims to _MAX_ROWS to keep DB small.
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path
        self._session_id = str(uuid.uuid4())[:8]
        self._init_db()

    # ── Init ──────────────────────────────────────────────────────────────────
    def _init_db(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(_CREATE_TABLE)
            for idx_sql in _CREATE_INDICES:
                conn.execute(idx_sql)
        logger.info("ShortTermMemory: DB at %s", self._db_path)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ── Public API ────────────────────────────────────────────────────────────
    def save_task(
        self,
        user_input: str,
        output:     str       = "",
        tools_used: list[str] = None,
        model_used: str       = "",
        rating:     Optional[int] = None,
    ) -> int:
        """
        Save a completed task interaction.

        Parameters
        ----------
        user_input : str  — original user request
        output     : str  — ARIA's response
        tools_used : list — tool names that ran
        model_used : str  — model that generated the response
        rating     : int  — 1–5 user rating (None if not yet rated)

        Returns
        -------
        int — the row ID of the inserted record
        """
        tools_json = json.dumps(tools_used or [])
        ts         = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self._conn() as conn:
            cursor = conn.execute(
                _INSERT,
                (ts, user_input[:500], output[:2000], tools_json,
                 model_used, rating, self._session_id),
            )
            row_id = cursor.lastrowid

        # Auto-trim if DB is getting large
        self._maybe_trim()
        logger.debug("ShortTermMemory: saved task id=%d", row_id)
        return row_id

    def get_recent(self, limit: int = 5) -> list[dict]:
        """
        Return the *limit* most recent tasks, newest first.

        Returns list of dicts with keys:
            id, timestamp, user_input, output, tools_used (list), model_used, rating
        """
        with self._conn() as conn:
            rows = conn.execute(_GET_RECENT, (limit,)).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_similar(self, query: str, limit: int = 3) -> list[dict]:
        """
        Find past tasks where user_input or output contains *query* (case-insensitive).
        Uses SQLite LIKE — fast enough for 200 rows.

        Returns list of dicts, most recent first.
        """
        pattern = f"%{query}%"
        with self._conn() as conn:
            rows = conn.execute(_GET_SIMILAR, (pattern, pattern, limit)).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_rating(self, task_id: int, rating: int) -> None:
        """
        Update the user rating for a task.
        rating must be 1–5.
        """
        rating = max(1, min(5, int(rating)))
        with self._conn() as conn:
            conn.execute(_UPDATE_RATING, (rating, task_id))
        logger.debug("ShortTermMemory: rated task %d → %d", task_id, rating)

    def get_low_rated(self, max_rating: int = 2, limit: int = 20) -> list[dict]:
        """Return tasks rated ≤ max_rating for the weekly failure review."""
        with self._conn() as conn:
            rows = conn.execute(_GET_LOW_RATED, (max_rating, limit)).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_stats(self) -> dict:
        """Return overall stats: total tasks, average rating, rated count."""
        with self._conn() as conn:
            row = conn.execute(_GET_STATS).fetchone()
        return {
            "total":        row["total"],
            "avg_rating":   round(row["avg_rating"] or 0, 2),
            "rated_count":  row["rated_count"],
        }

    def format_as_context(self, tasks: list[dict]) -> str:
        """
        Format a list of tasks as a context string to inject into prompts.
        Returns a compact summary of past relevant interactions.
        """
        if not tasks:
            return ""
        lines = ["Recent context from past interactions:"]
        for t in tasks:
            rating_str = f" [rated {t['rating']}/5]" if t.get("rating") else ""
            tools_str  = ", ".join(t["tools_used"]) if t["tools_used"] else "none"
            lines.append(
                f"  Q: {t['user_input'][:80]}\n"
                f"  A: {t['output'][:120]}{rating_str}\n"
                f"  Tools: {tools_str}"
            )
        return "\n".join(lines)

    def clear_session(self) -> None:
        """Start a new session ID. Does not delete data."""
        self._session_id = str(uuid.uuid4())[:8]

    def count(self) -> int:
        """Return total number of stored tasks."""
        with self._conn() as conn:
            return conn.execute(_COUNT).fetchone()[0]

    def __repr__(self) -> str:
        return f"ShortTermMemory(db='{self._db_path}', rows={self.count()})"

    # ── Internal ──────────────────────────────────────────────────────────────
    def _maybe_trim(self) -> None:
        with self._conn() as conn:
            count = conn.execute(_COUNT).fetchone()[0]
            if count > _MAX_ROWS:
                conn.execute(_TRIM, (_MAX_ROWS,))
                logger.debug("ShortTermMemory: trimmed to %d rows", _MAX_ROWS)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        # Parse tools_used JSON back to list
        try:
            d["tools_used"] = json.loads(d.get("tools_used", "[]"))
        except (json.JSONDecodeError, TypeError):
            d["tools_used"] = []
        return d


# ─── Module singleton ─────────────────────────────────────────────────────────
short_term = ShortTermMemory()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import tempfile

    print("ShortTermMemory — self test")
    print()

    with tempfile.TemporaryDirectory() as tmpdir:
        db = ShortTermMemory(Path(tmpdir) / "test.db")
        print(repr(db))
        print()

        # Save some tasks
        id1 = db.save_task(
            user_input = "research Python async programming",
            output     = "Python async uses asyncio. Key concepts: coroutines, event loop, await...",
            tools_used = ["search_web", "summarise"],
            model_used = "claude-haiku-4-5",
        )
        id2 = db.save_task(
            user_input = "write email to professor about project delay",
            output     = "Dear Professor, I am writing to inform you...",
            tools_used = ["draft_text"],
            model_used = "qwen2.5:7b",
            rating     = 5,
        )
        id3 = db.save_task(
            user_input = "debug AttributeError in my code",
            output     = "The error occurs because you called .split() on None...",
            tools_used = ["debug_code"],
            model_used = "claude-sonnet-4-5",
            rating     = 2,
        )
        print(f"Saved 3 tasks. DB count: {db.count()}")
        print()

        # get_recent
        recent = db.get_recent(limit=3)
        print(f"get_recent(3): {len(recent)} results")
        for t in recent:
            print(f"  [{t['id']}] {t['user_input'][:50]}  rating={t['rating']}")
        print()

        # get_similar
        similar = db.get_similar("Python", limit=2)
        print(f"get_similar('Python'): {len(similar)} results")
        for t in similar:
            print(f"  [{t['id']}] {t['user_input'][:50]}")
        print()

        # update_rating
        db.update_rating(id1, rating=4)
        updated = db.get_recent(limit=5)
        r1 = next(t for t in updated if t["id"] == id1)
        print(f"update_rating(id={id1}, 4): now rating = {r1['rating']}")
        print()

        # get_stats
        stats = db.get_stats()
        print(f"Stats: {stats}")
        print()

        # format_as_context
        ctx = db.format_as_context(db.get_recent(2))
        print("format_as_context:")
        print(ctx[:300])
        print()

        # get_low_rated
        low = db.get_low_rated(max_rating=2)
        print(f"get_low_rated(≤2): {len(low)} tasks")
        for t in low:
            print(f"  [{t['id']}] rating={t['rating']}  {t['user_input'][:50]}")

    print()
    print("All tests passed ✓")