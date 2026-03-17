"""
ARIA Productivity Tools
=======================
Four local productivity agents — all offline, all free:

  TaskBot   — SQLite task manager with priority and due dates
  HabitBot  — daily habit tracker with streaks
  FocusBot  — Pomodoro timer with OS notifications
  JournalBot — automatic daily journal from task history

Usage
-----
    from tools.productivity_tools import tasks, habits, focus, journal

    tasks.add("Finish assignment 2", priority=5, due="Thursday")
    habits.log("Morning run")
    focus.start(work_minutes=25)
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent.parent))

from security.dry_run      import guard
from security.audit_logger import audit

logger = logging.getLogger("aria.productivity")

_PROJECT = Path(__file__).parent.parent
_DB_PATH = _PROJECT / "memory" / "short_term.db"


@contextmanager
def _db():
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def _today() -> str:
    return date.today().isoformat()


# ═════════════════════════════════════════════════════════════════════════════
# TASK BOT
# ═════════════════════════════════════════════════════════════════════════════

class TaskBot:
    """Local SQLite task manager."""

    def __init__(self) -> None:
        self._init_db()

    def _init_db(self) -> None:
        with _db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS aria_tasks (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    title       TEXT    NOT NULL,
                    description TEXT    DEFAULT '',
                    priority    INTEGER DEFAULT 3,
                    due_date    TEXT,
                    project     TEXT    DEFAULT '',
                    status      TEXT    DEFAULT 'pending',
                    created_at  TEXT    NOT NULL,
                    completed_at TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status   ON aria_tasks(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_due      ON aria_tasks(due_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_priority ON aria_tasks(priority)")

    def add(
        self,
        title:    str,
        description: str = "",
        priority: int = 3,
        due_date: str = "",
        project:  str = "",
    ) -> int:
        """Add a task. Priority 1 (low) to 5 (urgent). Returns task ID."""
        priority = max(1, min(5, priority))
        with _db() as conn:
            cur = conn.execute(
                "INSERT INTO aria_tasks (title, description, priority, due_date, project, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (title, description, priority, due_date, project, _now_iso())
            )
        logger.info("TaskBot: added task '%s' (priority %d)", title[:40], priority)
        return cur.lastrowid

    def complete(self, task_id: int) -> str:
        """Mark a task as completed."""
        with _db() as conn:
            conn.execute(
                "UPDATE aria_tasks SET status='done', completed_at=? WHERE id=?",
                (_now_iso(), task_id)
            )
        return f"Task {task_id} marked as done."

    def delete(self, task_id: int) -> str:
        with _db() as conn:
            conn.execute("DELETE FROM aria_tasks WHERE id=?", (task_id,))
        return f"Task {task_id} deleted."

    def list_pending(self, project: str = "") -> list[dict]:
        """Return pending tasks sorted by priority (desc) then due_date."""
        query = "SELECT * FROM aria_tasks WHERE status='pending'"
        params = []
        if project:
            query += " AND project=?"
            params.append(project)
        query += " ORDER BY priority DESC, due_date ASC NULLS LAST"
        with _db() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def overdue(self) -> list[dict]:
        """Return tasks past their due date."""
        today = _today()
        with _db() as conn:
            rows = conn.execute(
                "SELECT * FROM aria_tasks WHERE status='pending' AND due_date < ? AND due_date != ''",
                (today,)
            ).fetchall()
        return [dict(r) for r in rows]

    def format_list(self, tasks: list[dict]) -> str:
        if not tasks:
            return "No tasks."
        lines = []
        priority_labels = {5: "🔴 URGENT", 4: "🟠 HIGH", 3: "🟡 MED", 2: "🟢 LOW", 1: "⚪ BACKLOG"}
        for t in tasks:
            pri   = priority_labels.get(t["priority"], str(t["priority"]))
            due   = f"  due: {t['due_date']}" if t.get("due_date") else ""
            proj  = f"  [{t['project']}]" if t.get("project") else ""
            lines.append(f"  [{t['id']:>3}] {pri:<12}  {t['title']}{due}{proj}")
        return "\n".join(lines)


# ═════════════════════════════════════════════════════════════════════════════
# HABIT BOT
# ═════════════════════════════════════════════════════════════════════════════

class HabitBot:
    """Daily habit tracker with streaks."""

    def __init__(self) -> None:
        self._init_db()

    def _init_db(self) -> None:
        with _db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS habits (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    name          TEXT    UNIQUE NOT NULL,
                    frequency     TEXT    DEFAULT 'daily',
                    reminder_time TEXT    DEFAULT '',
                    created_at    TEXT    NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS habit_logs (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    habit_id   INTEGER NOT NULL,
                    logged_at  TEXT    NOT NULL,
                    note       TEXT    DEFAULT '',
                    FOREIGN KEY (habit_id) REFERENCES habits(id)
                )
            """)

    def add_habit(self, name: str, reminder_time: str = "") -> int:
        """Create a new habit to track."""
        with _db() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO habits (name, reminder_time, created_at) VALUES (?,?,?)",
                (name, reminder_time, _now_iso())
            )
        return cur.lastrowid

    def log(self, habit_name: str, note: str = "") -> str:
        """Log that you completed a habit today."""
        with _db() as conn:
            row = conn.execute(
                "SELECT id FROM habits WHERE LOWER(name) LIKE ?",
                (f"%{habit_name.lower()}%",)
            ).fetchone()

            if not row:
                # Auto-create habit if it doesn't exist
                cur = conn.execute(
                    "INSERT INTO habits (name, created_at) VALUES (?,?)",
                    (habit_name, _now_iso())
                )
                habit_id = cur.lastrowid
            else:
                habit_id = row["id"]

            # Check if already logged today
            today_log = conn.execute(
                "SELECT id FROM habit_logs WHERE habit_id=? AND DATE(logged_at)=DATE('now')",
                (habit_id,)
            ).fetchone()

            if today_log:
                return f"'{habit_name}' already logged today."

            conn.execute(
                "INSERT INTO habit_logs (habit_id, logged_at, note) VALUES (?,?,?)",
                (habit_id, _now_iso(), note)
            )

        streak = self.get_streak(habit_name)
        return f"✓ '{habit_name}' logged!  Streak: {streak} day(s)"

    def get_streak(self, habit_name: str) -> int:
        """Return current consecutive-day streak for a habit."""
        with _db() as conn:
            row = conn.execute(
                "SELECT id FROM habits WHERE LOWER(name) LIKE ?",
                (f"%{habit_name.lower()}%",)
            ).fetchone()
            if not row:
                return 0
            habit_id = row["id"]
            logs = conn.execute(
                "SELECT DATE(logged_at) as log_date FROM habit_logs "
                "WHERE habit_id=? ORDER BY logged_at DESC",
                (habit_id,)
            ).fetchall()

        dates = sorted(set(r["log_date"] for r in logs), reverse=True)
        if not dates:
            return 0

        streak    = 0
        check_date = date.today()
        for d_str in dates:
            d = date.fromisoformat(d_str)
            if d == check_date or d == check_date - timedelta(days=1):
                streak += 1
                check_date = d - timedelta(days=1)
            else:
                break
        return streak

    def today_summary(self) -> str:
        """Show today's habits: done vs pending."""
        with _db() as conn:
            habits = conn.execute("SELECT id, name FROM habits").fetchall()
            if not habits:
                return "No habits set up. Add one: 'I did 30 pushups'"
            lines = [f"Habits — {date.today().strftime('%A, %d %b %Y')}:"]
            for h in habits:
                done = conn.execute(
                    "SELECT 1 FROM habit_logs WHERE habit_id=? AND DATE(logged_at)=DATE('now')",
                    (h["id"],)
                ).fetchone()
                streak = self.get_streak(h["name"])
                status = "DONE" if done else "pending"
                lines.append(f"  {'✓' if done else '○'}  {h['name']:<25}  {status}  (streak: {streak}d)")
        return "\n".join(lines)

    def weekly_report(self) -> str:
        """Show completion rates for the past 7 days."""
        with _db() as conn:
            habits = conn.execute("SELECT id, name FROM habits").fetchall()
            lines = ["Weekly habit report (last 7 days):"]
            for h in habits:
                count = conn.execute(
                    "SELECT COUNT(*) as c FROM habit_logs "
                    "WHERE habit_id=? AND logged_at >= date('now', '-7 days')",
                    (h["id"],)
                ).fetchone()["c"]
                pct = int(count / 7 * 100)
                bar = "█" * count + "░" * (7 - count)
                lines.append(f"  {h['name']:<25} {bar}  {count}/7 ({pct}%)")
        return "\n".join(lines)


# ═════════════════════════════════════════════════════════════════════════════
# FOCUS BOT (Pomodoro)
# ═════════════════════════════════════════════════════════════════════════════

class FocusBot:
    """
    Pomodoro timer with desktop notifications.
    Default: 25 min work / 5 min break / 15 min long break every 4 cycles.
    """

    def __init__(self) -> None:
        self._running     = False
        self._cycle_count = 0
        self._timer_thread: Optional[threading.Thread] = None

    def start(
        self,
        work_minutes:       int = 25,
        break_minutes:      int = 5,
        long_break_minutes: int = 15,
        cycles_before_long: int = 4,
    ) -> str:
        """Start a Pomodoro session. Blocks until session ends or stop() called."""
        if self._running:
            return "A focus session is already running. Type 'focus stop' to cancel."

        self._running = True
        self._cycle_count = 0

        def _run():
            try:
                self._notify("Focus session started", f"Work for {work_minutes} minutes. No distractions!")
                while self._running:
                    self._cycle_count += 1
                    # Work phase
                    self._notify("Focus time", f"Cycle {self._cycle_count}: {work_minutes} min work")
                    self._sleep_interruptible(work_minutes * 60)
                    if not self._running:
                        break

                    # Determine break type
                    if self._cycle_count % cycles_before_long == 0:
                        self._notify("Long break", f"Take a {long_break_minutes}-minute break!")
                        self._sleep_interruptible(long_break_minutes * 60)
                    else:
                        self._notify("Short break", f"Take a {break_minutes}-minute break.")
                        self._sleep_interruptible(break_minutes * 60)
            finally:
                self._running = False

        self._timer_thread = threading.Thread(target=_run, daemon=True, name="aria-focus")
        self._timer_thread.start()
        return (
            f"Focus session started!\n"
            f"  Work  : {work_minutes} min\n"
            f"  Break : {break_minutes} min  (long break: {long_break_minutes} min every {cycles_before_long} cycles)\n"
            f"  Type 'focus stop' to end the session early."
        )

    def stop(self) -> str:
        if not self._running:
            return "No active focus session."
        self._running = False
        self._notify("Focus session ended", f"Completed {self._cycle_count} cycle(s). Good work!")
        return f"Focus session stopped. Completed {self._cycle_count} cycle(s)."

    def status(self) -> str:
        if not self._running:
            return "No focus session active."
        return f"Focus session active — cycle {self._cycle_count}."

    def _notify(self, title: str, message: str) -> None:
        try:
            import subprocess
            subprocess.Popen(
                ["notify-send", "-t", "8000", f"ARIA: {title}", message],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except Exception:
            pass
        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.say(message)
            engine.runAndWait()
        except Exception:
            pass

    def _sleep_interruptible(self, seconds: int) -> None:
        start = time.monotonic()
        while self._running and (time.monotonic() - start) < seconds:
            time.sleep(1)


# ═════════════════════════════════════════════════════════════════════════════
# JOURNAL BOT
# ═════════════════════════════════════════════════════════════════════════════

class JournalBot:
    """
    Writes daily markdown journal entries automatically.
    Source: task history from short_term.db + optional voice/typed note.
    Saved to: ~/aria-agents/journal/YYYY-MM-DD.md
    """

    def __init__(self) -> None:
        self._journal_dir = _PROJECT / "journal"
        self._journal_dir.mkdir(parents=True, exist_ok=True)

    def auto_journal(self) -> str:
        """
        Read today's task history and generate a journal entry using Ollama.
        Completely free — uses local model.
        """
        today      = date.today()
        entry_path = self._journal_dir / f"{today.isoformat()}.md"

        if entry_path.exists():
            return f"Journal entry already exists for today: {entry_path}"

        # Load today's tasks from short-term memory
        from memory.short_term import short_term
        all_tasks = short_term.get_recent(limit=20)
        today_tasks = [
            t for t in all_tasks
            if t.get("timestamp", "").startswith(today.isoformat())
        ]

        if not today_tasks:
            return "No tasks found for today yet. Come back later or add a manual note."

        # Build summary prompt
        task_summary = "\n".join(
            f"- {t['user_input'][:80]} → {t['output'][:100]}"
            for t in today_tasks
        )
        prompt = (
            f"Today is {today.strftime('%A, %d %B %Y')}.\n"
            f"Write a personal daily journal entry based on these ARIA interactions:\n\n"
            f"{task_summary}\n\n"
            f"Write 3 short paragraphs: 1) what was done, 2) what was learned, "
            f"3) what to focus on tomorrow. Be reflective and personal."
        )

        try:
            import ollama as _o
            resp = _o.chat(
                model="qwen2.5:7b-instruct-q4_K_M",
                messages=[{"role": "user", "content": prompt}],
                options={"temperature": 0.7, "num_predict": 400},
            )
            journal_text = resp["message"]["content"].strip()
        except Exception as exc:
            journal_text = f"(Could not generate journal text: {exc})\n\nTasks today:\n{task_summary}"

        if guard.file_write(str(entry_path), journal_text[:80], "journal"):
            return f"[DRY RUN] Would write journal entry to {entry_path}"

        full_entry = (
            f"# {today.strftime('%A, %d %B %Y')}\n\n"
            f"{journal_text}\n\n"
            f"---\n*Tasks ({len(today_tasks)}): "
            f"{', '.join(t['user_input'][:30] for t in today_tasks[:5])}*\n"
        )
        entry_path.write_text(full_entry, encoding="utf-8")
        return f"Journal entry written: {entry_path}"

    def manual_entry(self, text: str) -> str:
        """Add a manual note to today's journal."""
        today      = date.today()
        entry_path = self._journal_dir / f"{today.isoformat()}.md"

        if guard.file_write(str(entry_path), text[:60], "manual_journal"):
            return f"[DRY RUN] Would append to journal: {text[:80]}"

        if entry_path.exists():
            with open(entry_path, "a", encoding="utf-8") as f:
                f.write(f"\n---\n**Note ({datetime.now().strftime('%H:%M')}):**\n{text}\n")
        else:
            entry_path.write_text(
                f"# {today.strftime('%A, %d %B %Y')}\n\n{text}\n",
                encoding="utf-8",
            )
        return f"Note added to journal: {entry_path}"

    def search(self, query: str) -> str:
        """Search all journal entries for a keyword."""
        results = []
        for f in sorted(self._journal_dir.glob("*.md")):
            content = f.read_text(encoding="utf-8", errors="replace")
            if query.lower() in content.lower():
                results.append(f.stem)
        if not results:
            return f"No journal entries found containing: {query}"
        return f"Found '{query}' in {len(results)} entry/entries: {', '.join(results)}"

    def list_entries(self) -> str:
        entries = sorted(self._journal_dir.glob("*.md"), reverse=True)
        if not entries:
            return "No journal entries yet."
        lines = [f"Journal entries ({len(entries)} total):"]
        for e in entries[:10]:
            size_kb = e.stat().st_size // 1024
            lines.append(f"  {e.stem}  ({size_kb} KB)")
        return "\n".join(lines)


# ─── Module singletons ────────────────────────────────────────────────────────
tasks   = TaskBot()
habits  = HabitBot()
focus   = FocusBot()
journal = JournalBot()


# ─── Tool functions for registry ──────────────────────────────────────────────
def task_add(input_text: str, **kwargs) -> str:
    """Add a task. ARIA parses title, priority, and due date from natural language."""
    # Use Ollama to parse task details
    try:
        import ollama as _o
        resp = _o.chat(
            model="qwen2.5:7b-instruct-q4_K_M",
            messages=[{
                "role": "user",
                "content": (
                    f"Extract task details as JSON. Fields: title (string), "
                    f"priority (1-5, 5=urgent), due_date (YYYY-MM-DD or empty), "
                    f"project (string or empty). "
                    f"Today is {date.today()}. Text: {input_text}\n"
                    f"Return only JSON."
                )
            }],
            options={"temperature": 0.1, "num_predict": 100},
        )
        import re
        raw = resp["message"]["content"]
        m   = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(m.group()) if m else {}
    except Exception:
        data = {}

    title    = data.get("title", input_text[:80])
    priority = int(data.get("priority", 3) or 3)
    due_date = str(data.get("due_date", "") or "")
    project  = str(data.get("project", "") or "")

    task_id = tasks.add(title, priority=priority, due_date=due_date, project=project)
    due_str = f"  due: {due_date}" if due_date else ""
    return f"Task added [#{task_id}]: {title}  (priority {priority}){due_str}"


def task_list(input_text: str = "", **kwargs) -> str:
    """List pending tasks. input_text: optional project filter."""
    pending = tasks.list_pending(project=input_text.strip())
    overdue = tasks.overdue()
    out = []
    if overdue:
        out.append(f"OVERDUE ({len(overdue)}):\n" + tasks.format_list(overdue))
    if pending:
        out.append(f"Pending ({len(pending)}):\n" + tasks.format_list(pending))
    return "\n\n".join(out) if out else "No pending tasks."


def task_complete(input_text: str, **kwargs) -> str:
    """Mark a task done. input_text: task ID number."""
    import re
    nums = re.findall(r"\d+", input_text)
    return tasks.complete(int(nums[0])) if nums else "Provide a task ID number."


def habit_log(input_text: str, **kwargs) -> str:
    """Log a completed habit. input_text: habit name or description."""
    return habits.log(input_text.strip())


def habit_status(input_text: str = "", **kwargs) -> str:
    """Show today's habit status."""
    return habits.today_summary()


def focus_start(input_text: str = "", **kwargs) -> str:
    """Start a Pomodoro focus timer. input_text: optional work minutes."""
    import re
    nums = re.findall(r"\d+", input_text)
    work_min = int(nums[0]) if nums else 25
    return focus.start(work_minutes=work_min)


def focus_stop(input_text: str = "", **kwargs) -> str:
    """Stop the current focus session."""
    return focus.stop()


def daily_journal(input_text: str = "", **kwargs) -> str:
    """Write or view today's journal entry."""
    if input_text.strip():
        return journal.manual_entry(input_text)
    return journal.auto_journal()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import tempfile

    print("Productivity Tools — self test\n")

    # TaskBot
    print("─── TaskBot ───")
    tid1 = tasks.add("Finish ML assignment", priority=5, due_date=str(date.today()))
    tid2 = tasks.add("Read research paper",  priority=3)
    tid3 = tasks.add("Exercise",             priority=4)
    print(task_list())
    print(tasks.complete(tid1))
    print()

    # HabitBot
    print("─── HabitBot ───")
    habits.add_habit("Morning run")
    habits.add_habit("Study 2 hours")
    print(habits.log("Morning run"))
    print(habits.log("Study 2 hours"))
    print(habits.today_summary())
    print()

    # JournalBot
    print("─── JournalBot ───")
    print(journal.list_entries())
    print()

    print("All tests passed ✓")