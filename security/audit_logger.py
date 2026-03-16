"""
ARIA Audit Logger
=================
Appends a structured JSON line to logs/audit.jsonl after every tool execution.
Never raises — logging failure must not crash the tool that called it.

Usage
-----
    from security.audit_logger import audit

    audit.log(
        tool          = "search_web",
        input_summary = "python async programming",
        output_summary= "returned 8 results",
        model         = "none",
        duration_ms   = 1240,
    )

    # Log an error
    audit.log_error(
        tool      = "send_email",
        error_msg = "Gmail API 401 Unauthorized",
    )

    # Log a security block
    audit.log_security_block(
        check_type = "privacy_guard",
        reason     = "Aadhaar number detected",
        tool       = "research_pipeline",
    )

    # Query recent entries
    entries = audit.get_recent(limit=10)
    errors  = audit.get_errors(limit=5)
    blocked = audit.get_security_blocks()
"""

from __future__ import annotations

import json
import logging
import os
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# ─── Logging ──────────────────────────────────────────────────────────────────
logger = logging.getLogger("aria.audit_logger")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)s]  %(name)s  %(message)s",
)

# ─── Paths ────────────────────────────────────────────────────────────────────
_THIS_DIR  = Path(__file__).parent
_PROJECT   = _THIS_DIR.parent
_AUDIT_LOG = _PROJECT / "logs" / "audit.jsonl"
_ERROR_LOG = _PROJECT / "logs" / "errors.jsonl"

# ─── Field limits ─────────────────────────────────────────────────────────────
_MAX_SUMMARY_LEN = 300   # characters kept for input/output summary fields
_MAX_ERROR_LEN   = 1000  # characters kept for error messages


# ═════════════════════════════════════════════════════════════════════════════
class AuditLogger:
    """
    Thread-safe append-only audit logger.
    Every entry is a newline-delimited JSON object (JSONL format).
    """

    def __init__(
        self,
        audit_path: Path = _AUDIT_LOG,
        error_path: Path = _ERROR_LOG,
    ) -> None:
        self._audit_path = audit_path
        self._error_path = error_path
        self._ensure_dirs()

    # ── Public: log a successful tool execution ───────────────────────────────
    def log(
        self,
        tool:           str,
        input_summary:  str,
        output_summary: str,
        model:          str  = "none",
        duration_ms:    int  = 0,
        extra:          Optional[dict] = None,
    ) -> None:
        """
        Append one audit entry for a completed tool call.

        Parameters
        ----------
        tool           : name of the tool / function that ran
        input_summary  : short description of the input (truncated at 300 chars)
        output_summary : short description of the output / result
        model          : model used ('qwen2.5:7b', 'claude-haiku-4-5', 'none', ...)
        duration_ms    : wall-clock milliseconds for the tool execution
        extra          : any additional fields to include in the log entry
        """
        entry: dict[str, Any] = {
            "ts":             _now(),
            "event":          "tool_call",
            "tool":           tool,
            "model":          model,
            "duration_ms":    duration_ms,
            "input_summary":  _trunc(input_summary,  _MAX_SUMMARY_LEN),
            "output_summary": _trunc(output_summary, _MAX_SUMMARY_LEN),
            "pid":            os.getpid(),
        }
        if extra:
            entry.update(extra)

        self._append(self._audit_path, entry)

    # ── Public: log an error ──────────────────────────────────────────────────
    def log_error(
        self,
        tool:         str,
        error_msg:    str,
        input_summary: str = "",
        exc:          Optional[BaseException] = None,
        extra:        Optional[dict] = None,
    ) -> None:
        """
        Append an error entry. Optionally include the exception traceback.
        Also appended to the separate errors.jsonl for quick review.
        """
        entry: dict[str, Any] = {
            "ts":            _now(),
            "event":         "tool_error",
            "tool":          tool,
            "input_summary": _trunc(input_summary, _MAX_SUMMARY_LEN),
            "error":         _trunc(error_msg,     _MAX_ERROR_LEN),
            "pid":           os.getpid(),
        }
        if exc is not None:
            entry["traceback"] = _trunc(
                "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
                _MAX_ERROR_LEN,
            )
        if extra:
            entry.update(extra)

        self._append(self._audit_path, entry)
        self._append(self._error_path,  entry)
        logger.error("Tool '%s' error: %s", tool, error_msg[:120])

    # ── Public: log a security block ─────────────────────────────────────────
    def log_security_block(
        self,
        check_type: str,
        reason:     str,
        tool:       str = "",
        extra:      Optional[dict] = None,
    ) -> None:
        """
        Append a security block event — privacy guard, command whitelist, etc.

        Parameters
        ----------
        check_type : 'privacy_guard' | 'command_whitelist' | 'payment_guard' | ...
        reason     : human-readable explanation of what was blocked and why
        tool       : the tool that attempted the blocked action (if known)
        """
        entry: dict[str, Any] = {
            "ts":         _now(),
            "event":      "security_block",
            "check_type": check_type,
            "tool":       tool,
            "reason":     _trunc(reason, _MAX_ERROR_LEN),
            "pid":        os.getpid(),
        }
        if extra:
            entry.update(extra)

        self._append(self._audit_path, entry)
        logger.warning("SECURITY BLOCK [%s]: %s", check_type, reason[:100])

    # ── Public: log a system action ───────────────────────────────────────────
    def log_system_action(
        self,
        action:      str,
        description: str,
        result:      str = "ok",
        extra:       Optional[dict] = None,
    ) -> None:
        """
        Log an OS-level action (app launch, screen lock, audio change, etc.)
        that doesn't fit the tool_call pattern.
        """
        entry: dict[str, Any] = {
            "ts":          _now(),
            "event":       "system_action",
            "action":      action,
            "description": _trunc(description, _MAX_SUMMARY_LEN),
            "result":      result,
            "pid":         os.getpid(),
        }
        if extra:
            entry.update(extra)
        self._append(self._audit_path, entry)

    # ── Public: log ARIA startup / shutdown ───────────────────────────────────
    def log_lifecycle(self, event: str, detail: str = "") -> None:
        """Log 'startup', 'shutdown', 'reload', etc."""
        entry = {
            "ts":     _now(),
            "event":  f"lifecycle_{event}",
            "detail": detail[:200],
            "pid":    os.getpid(),
        }
        self._append(self._audit_path, entry)
        logger.info("ARIA lifecycle: %s %s", event, detail[:60])

    # ── Public: query helpers ─────────────────────────────────────────────────
    def get_recent(self, limit: int = 20) -> list[dict]:
        """Return the last *limit* audit entries (most recent last)."""
        return self._tail(self._audit_path, limit)

    def get_errors(self, limit: int = 20) -> list[dict]:
        """Return the last *limit* error entries."""
        return self._tail(self._error_path, limit)

    def get_security_blocks(self, limit: int = 50) -> list[dict]:
        """Return entries where event == 'security_block'."""
        all_entries = self._read_all(self._audit_path)
        blocks = [e for e in all_entries if e.get("event") == "security_block"]
        return blocks[-limit:]

    def get_tool_stats(self) -> dict[str, dict]:
        """
        Return per-tool statistics:
        {tool_name: {calls, errors, avg_duration_ms, last_called}}
        """
        stats: dict[str, dict] = {}
        for entry in self._read_all(self._audit_path):
            if entry.get("event") not in ("tool_call", "tool_error"):
                continue
            tool = entry.get("tool", "unknown")
            if tool not in stats:
                stats[tool] = {"calls": 0, "errors": 0, "total_ms": 0, "last_called": ""}
            if entry["event"] == "tool_call":
                stats[tool]["calls"] += 1
                stats[tool]["total_ms"] += entry.get("duration_ms", 0)
                stats[tool]["last_called"] = entry.get("ts", "")
            elif entry["event"] == "tool_error":
                stats[tool]["errors"] += 1

        for tool, s in stats.items():
            s["avg_duration_ms"] = (
                round(s["total_ms"] / s["calls"]) if s["calls"] > 0 else 0
            )
            del s["total_ms"]

        return stats

    def rotate(self, keep_days: int = 30) -> int:
        """
        Delete audit entries older than *keep_days* days.
        Returns number of entries removed.
        """
        from datetime import timedelta
        cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
        cutoff_str = cutoff.isoformat(timespec="seconds")

        all_entries = self._read_all(self._audit_path)
        kept   = [e for e in all_entries if e.get("ts", "") >= cutoff_str]
        removed = len(all_entries) - len(kept)

        if removed > 0:
            self._write_all(self._audit_path, kept)
            logger.info("AuditLogger rotated: removed %d entries older than %d days", removed, keep_days)

        return removed

    # ── Internal ──────────────────────────────────────────────────────────────
    def _ensure_dirs(self) -> None:
        self._audit_path.parent.mkdir(parents=True, exist_ok=True)
        self._error_path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _append(path: Path, entry: dict) -> None:
        """Never raises — log failures must not propagate."""
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.error("AuditLogger failed to write to %s: %s", path, exc)

    @staticmethod
    def _read_all(path: Path) -> list[dict]:
        if not path.exists():
            return []
        entries = []
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            entries.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass  # skip corrupted lines
        except Exception as exc:  # noqa: BLE001
            logger.error("AuditLogger failed to read %s: %s", path, exc)
        return entries

    @staticmethod
    def _write_all(path: Path, entries: list[dict]) -> None:
        try:
            with open(path, "w", encoding="utf-8") as fh:
                for entry in entries:
                    fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.error("AuditLogger failed to write %s: %s", path, exc)

    @classmethod
    def _tail(cls, path: Path, limit: int) -> list[dict]:
        all_entries = cls._read_all(path)
        return all_entries[-limit:]

    def __repr__(self) -> str:
        return f"AuditLogger(audit='{self._audit_path}', errors='{self._error_path}')"


# ─── Helpers ──────────────────────────────────────────────────────────────────
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _trunc(text: str, max_len: int) -> str:
    if not isinstance(text, str):
        text = str(text)
    if len(text) <= max_len:
        return text
    return text[:max_len - 3] + "..."


# ─── Module-level singleton ───────────────────────────────────────────────────
audit = AuditLogger()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import time

    a = AuditLogger()
    print(repr(a))
    print()

    # Log a variety of events
    a.log_lifecycle("startup", "ARIA v1.0.0 starting on Ubuntu 24")

    t0 = time.monotonic()
    time.sleep(0.05)
    a.log(
        tool="search_web",
        input_summary="python async best practices",
        output_summary="returned 8 results from DuckDuckGo",
        model="none",
        duration_ms=int((time.monotonic() - t0) * 1000),
    )

    a.log(
        tool="research_pipeline",
        input_summary="what is ChromaDB",
        output_summary="ChromaDB is an open-source vector database...",
        model="claude-haiku-4-5",
        duration_ms=9400,
    )

    a.log(
        tool="draft_text",
        input_summary="write LinkedIn post about Python project",
        output_summary="Generated 280-word professional post",
        model="qwen2.5:7b-instruct-q4_K_M",
        duration_ms=14200,
    )

    a.log_error(
        tool="send_email",
        error_msg="Gmail API returned 401 Unauthorized — token may have expired",
        input_summary="send weekly summary to self",
    )

    a.log_security_block(
        check_type="privacy_guard",
        reason="Aadhaar number detected in outgoing payload",
        tool="research_pipeline",
    )

    a.log_security_block(
        check_type="command_whitelist",
        reason="'rm' is not in the command whitelist",
        tool="run_shell",
    )

    a.log_system_action(
        action="screen_lock",
        description="User idle for 31 minutes — screen locked automatically",
    )

    a.log_lifecycle("shutdown", "Clean shutdown requested by user")

    print("=== Recent audit entries ===")
    for entry in a.get_recent(limit=10):
        ts    = entry.get("ts", "")[:19]
        event = entry.get("event", "")
        tool  = entry.get("tool", entry.get("action", entry.get("check_type", "")))
        model = entry.get("model", "")
        ms    = entry.get("duration_ms", "")
        summary = entry.get("output_summary", entry.get("reason", entry.get("description", entry.get("detail", ""))))
        ms_str = f"  {ms}ms" if ms else ""
        model_str = f"  [{model}]" if model and model != "none" else ""
        print(f"  {ts}  {event:<20}  {tool:<25}{model_str}{ms_str}")
        if summary:
            print(f"                                              → {summary[:70]}")

    print()
    print("=== Security blocks ===")
    for entry in a.get_security_blocks():
        print(f"  [{entry['check_type']}] {entry['reason'][:80]}")

    print()
    print("=== Tool stats ===")
    for tool_name, stats in a.get_tool_stats().items():
        print(f"  {tool_name:<25} calls={stats['calls']}  errors={stats['errors']}  avg={stats['avg_duration_ms']}ms")

    print()
    print("Audit log written to:", a._audit_path)
    print("Error log written to:", a._error_path)
