"""
ARIA Weekly Review
==================
Run every Sunday (or manually) to understand where ARIA is failing
and how to improve it.

What it does
------------
1. Reads tasks.jsonl for the past 7 days
2. Shows you all tasks rated 1 or 2 (failures)
3. Sends failures to Claude Haiku for analysis
4. Saves improvement suggestions to skills/improvement_suggestions.md
5. You read the suggestions and manually update skills/*.md files

Run it
------
    python3 learning/weekly_review.py

Schedule with cron (every Sunday at 9am)
    crontab -e
    0 9 * * 0 cd ~/aria-agents && python3 learning/weekly_review.py
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

logger = logging.getLogger("aria.weekly_review")

_PROJECT     = Path(__file__).parent.parent
_TASKS_LOG   = _PROJECT / "logs" / "tasks.jsonl"
_SKILLS_DIR  = _PROJECT / "skills"
_SUGGESTIONS = _SKILLS_DIR / "improvement_suggestions.md"


def load_tasks_last_n_days(n: int = 7) -> list[dict]:
    """Load task logs from the past N days."""
    if not _TASKS_LOG.exists():
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=n)).isoformat(timespec="seconds")
    tasks  = []
    with open(_TASKS_LOG, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                t = json.loads(line)
                if t.get("timestamp", "") >= cutoff:
                    tasks.append(t)
            except json.JSONDecodeError:
                pass
    return tasks


def load_from_sqlite(days: int = 7) -> list[dict]:
    """Load tasks from SQLite short-term memory (more reliable source)."""
    from memory.short_term import ShortTermMemory
    mem = ShortTermMemory()
    all_tasks = mem.get_recent(limit=500)
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    return [
        t for t in all_tasks
        if t.get("timestamp", "")[:10] >= cutoff
    ]


def analyse_failures_with_claude(failures: list[dict]) -> str:
    """
    Send failed tasks to Claude Haiku for pattern analysis.
    Returns markdown text with improvement suggestions.
    HUMAN reviews before applying.
    """
    if not failures:
        return "No failures to analyse."

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key or api_key == "your-key-here":
        return "Claude API key not set — cannot analyse failures automatically.\nReview the failures above manually."

    # Build failure summary (no PII — just task descriptions and tools)
    failure_text = "\n\n".join(
        f"Task: {f['user_input'][:100]}\n"
        f"Tools used: {', '.join(f.get('tools_used', []))}\n"
        f"Output: {f.get('output', '')[:150]}\n"
        f"Rating: {f.get('rating', '?')}/5"
        for f in failures[:10]
    )

    prompt = (
        "You are analysing failure cases for an AI assistant called ARIA.\n"
        "These are interactions that received low ratings (1–2 out of 5).\n\n"
        f"{failure_text}\n\n"
        "Identify:\n"
        "1. What patterns caused these failures?\n"
        "2. For each pattern, give a specific improvement rule ARIA should follow.\n"
        "3. Which tools or agents are underperforming?\n\n"
        "Format your response as clear markdown bullet points."
    )

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
        msg    = client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=800,
            messages=[{"role": "user", "content": prompt}],
        )
        return msg.content[0].text.strip()
    except Exception as exc:
        return f"Analysis failed: {exc}"


def extract_preferences(high_rated: list[dict]) -> str:
    """
    Extract user preference patterns from high-rated (4–5) tasks.
    Uses Ollama locally — no API cost.
    """
    if not high_rated:
        return ""
    try:
        import ollama as _o
        task_text = "\n".join(
            f"- [{t.get('rating',5)}/5] {t['user_input'][:80]}"
            for t in high_rated[:15]
        )
        resp = _o.chat(
            model="qwen2.5:7b-instruct-q4_K_M",
            messages=[{
                "role": "user",
                "content": (
                    f"Analyse these highly-rated ARIA interactions and extract "
                    f"3–5 user preference patterns (tone, format, style, topics).\n\n"
                    f"{task_text}\n\n"
                    f"Return as markdown bullet points."
                )
            }],
            options={"temperature": 0.3, "num_predict": 200},
        )
        return resp["message"]["content"].strip()
    except Exception as exc:
        return f"(preference extraction failed: {exc})"


def generate_report(tasks: list[dict]) -> str:
    """Build the full weekly review report."""
    total   = len(tasks)
    rated   = [t for t in tasks if t.get("rating")]
    low     = [t for t in rated  if t.get("rating", 5) <= 2]
    high    = [t for t in rated  if t.get("rating", 0) >= 4]
    avg_rating = (sum(t["rating"] for t in rated) / len(rated)) if rated else 0

    # Tool usage stats
    tool_counts: dict[str, int] = {}
    for t in tasks:
        for tool in t.get("tools_used", []):
            tool_counts[tool] = tool_counts.get(tool, 0) + 1
    top_tools = sorted(tool_counts.items(), key=lambda x: -x[1])[:8]

    lines = [
        f"# ARIA Weekly Review — {date.today().strftime('%d %B %Y')}",
        "",
        "## Summary",
        f"- Total tasks    : {total}",
        f"- Rated tasks    : {len(rated)} ({int(len(rated)/total*100) if total else 0}%)",
        f"- Average rating : {avg_rating:.1f}/5",
        f"- Low rated (≤2) : {len(low)}",
        f"- High rated (≥4): {len(high)}",
        "",
        "## Top tools used",
    ]
    for tool, count in top_tools:
        lines.append(f"  - {tool:<25} {count} calls")

    lines += ["", "## Failed interactions (rated 1–2)"]
    if low:
        for i, t in enumerate(low, 1):
            lines += [
                f"\n### Failure {i}",
                f"- Input   : {t['user_input'][:100]}",
                f"- Tools   : {', '.join(t.get('tools_used', []))}",
                f"- Output  : {t.get('output', '')[:150]}",
                f"- Rating  : {t.get('rating', '?')}/5",
            ]
    else:
        lines.append("No failures this week! 🎉")

    lines += ["", "## Improvement suggestions from Claude Haiku"]
    analysis = analyse_failures_with_claude(low)
    lines.append(analysis)

    lines += ["", "## Extracted preferences (from high-rated tasks)"]
    prefs = extract_preferences(high)
    lines.append(prefs if prefs else "(none extracted)")

    lines += [
        "",
        "---",
        "**What to do with this report:**",
        "1. Read the improvement suggestions above",
        "2. Update the relevant `skills/*.md` file with the corrections",
        "3. Save the updated skill file — ARIA will use it on next start",
        "4. These are suggestions only — you decide what to apply",
    ]

    return "\n".join(lines)


def run_review(days: int = 7, save: bool = True) -> None:
    """Main entry point — run the weekly review."""
    print(f"\n{'═'*55}")
    print(f"  ARIA Weekly Review — last {days} days")
    print(f"{'═'*55}\n")

    print("  Loading tasks from memory...")
    tasks = load_from_sqlite(days)
    print(f"  Found {len(tasks)} tasks\n")

    if not tasks:
        print("  No tasks found for this period.")
        print("  Make sure you've been using ARIA regularly.\n")
        return

    print("  Generating report (may take 10–20s for Claude analysis)...")
    report = generate_report(tasks)

    print("\n" + report)

    if save:
        _SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        _SUGGESTIONS.write_text(report, encoding="utf-8")
        print(f"\n\n  Report saved to: {_SUGGESTIONS}")
        print("  Review it and update skills/*.md files as needed.")

    print(f"\n{'═'*55}")
    print("  Review complete.")
    print(f"{'═'*55}\n")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="ARIA Weekly Review")
    parser.add_argument("--days", type=int, default=7, help="Days to review (default 7)")
    parser.add_argument("--no-save", action="store_true", help="Don't save report to file")
    args = parser.parse_args()
    run_review(days=args.days, save=not args.no_save)