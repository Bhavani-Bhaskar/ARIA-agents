"""
ARIA Planner  (v2 — intent-based, no keyword matching)
=======================================================
Delegates ALL intent understanding to IntentParser.
No hardcoded keyword lists. No substring matching. LLM-first.

Before (broken):
  User → keyword list → wrong tool → raw sentence → error

After (fixed):
  User → IntentParser (LLM) → correct tool + extracted params → works
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("aria.planner")

AVAILABLE_TOOLS: list[str] = [
    "read_file", "write_file", "search_files", "list_directory",
    "organise_folder", "find_duplicates", "ocr_image", "pdf_extract",
    "search_web", "scrape_page", "research_pipeline",
    "youtube_transcript", "fetch_rss_news", "google_trends",
    "draft_text", "summarise", "translate", "fix_grammar", "extract_key_points",
    "run_shell", "system_stats", "launch_app", "set_volume", "lock_screen",
    "calendar_add", "calendar_list", "extract_deadline",
    "add_expense", "expense_summary", "stock_price",
    "browser_open", "browser_click", "browser_fill_form",
    "browser_scrape", "browser_screenshot",
    "send_email", "read_email", "whatsapp_send", "telegram_send",
    "debug_code", "explain_code", "write_function",
    "note_search", "note_create",
    "task_add", "task_list", "task_complete",
    "habit_log", "habit_status",
    "focus_start", "focus_stop",
    "daily_journal",
    "weather_fetch", "get_time", "notify_desktop",
]


@dataclass
class PlanResult:
    """
    Complete plan for one user request.
    params = extracted values (path, content, query, etc.) — used by tools directly.
    """
    tools:      list[str]      = field(default_factory=list)
    params:     dict[str, Any] = field(default_factory=dict)
    complexity: int            = 2
    reasoning:  str            = ""
    source:     str            = "llm"
    model_used: str            = ""

    def is_empty(self) -> bool:
        return len(self.tools) == 0

    def __str__(self) -> str:
        tools_str  = " → ".join(self.tools) if self.tools else "(none)"
        params_str = ", ".join(f"{k}={v!r}" for k, v in self.params.items())
        return (
            f"Plan[complexity={self.complexity}, model={self.model_used}]\n"
            f"  Tools : {tools_str}\n"
            f"  Params: {params_str}\n"
            f"  Why   : {self.reasoning}"
        )


class Planner:
    """Thin wrapper around IntentParser. All intelligence is in intent_parser.py."""

    def plan(self, user_input: str) -> PlanResult:
        if not user_input or not user_input.strip():
            return PlanResult(
                tools=["draft_text"],
                params={"prompt": "", "quality": "fast"},
                complexity=1, reasoning="empty input", source="regex",
            )

        from orchestrator.intent_parser import intent_parser

        try:
            intent = intent_parser.parse(user_input.strip())
        except Exception as exc:
            logger.error("IntentParser failed: %s", exc)
            return PlanResult(
                tools=["draft_text"],
                params={"prompt": user_input, "quality": "fast"},
                complexity=2, reasoning=f"parser error: {exc}", source="regex",
            )

        return PlanResult(
            tools=intent.tools,
            params=intent.params,
            complexity=intent.complexity,
            reasoning=intent.reasoning,
            source="llm" if intent.model_used not in ("regex", "") else "regex",
            model_used=intent.model_used,
        )

    def __repr__(self) -> str:
        return f"Planner(engine=IntentParser, tools={len(AVAILABLE_TOOLS)})"


planner = Planner()

if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent))
    p = Planner()
    print(repr(p))
    print()
    tests = [
        'create me a text file in the documents folder with name "imptext"',
        "what files are in my downloads?",
        "find my resume",
        "remind me about exam on friday at 9am",
        "i spent 300 on swiggy",
        "weather in hyderabad",
        "lock screen",
        "what time is it",
    ]
    for inp in tests:
        plan = p.plan(inp)
        print(f"  {inp[:50]:<52} → {plan.tools[0]:<20} {plan.params}")