"""
ARIA Pattern Matcher
====================
Two-path router. For every user query:

  Path 1 (FREE, deterministic, instant)
  ──────────────────────────────────────
  Load pattern file → try patterns in order → first match wins →
  extract named groups → call mapped function → return answer

  Path 2 (LLM, only when Path 1 finds no match)
  ───────────────────────────────────────────────
  Return None → caller sends query to LLM

Currently supports: time_patterns.yaml
Architecture is domain-agnostic — same class handles any future
  data/expense_patterns.yaml, data/weather_patterns.yaml, etc.

Usage
-----
    from orchestrator.pattern_matcher import matcher

    result = matcher.match("what is the time 18 hours before")
    if result:
        print(result)          # "Time 18 hours before now: 03:00 AM (Monday, 16 Mar 2026)"
    else:
        # send to LLM
        ...

    # Match across all loaded domains
    result = matcher.match_all("what time is it")

Adding a new domain
-------------------
    matcher.load_domain("data/expense_patterns.yaml", expense_tool_registry)
"""

from __future__ import annotations

import calendar
import logging
import re
import sys
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

# ─── Project root on path ─────────────────────────────────────────────────────
_PROJECT = Path(__file__).parent.parent
sys.path.insert(0, str(_PROJECT))

logger = logging.getLogger("aria.pattern_matcher")

# Month name → int lookup (shared with time_tools)
_MONTH_NAMES: dict[str, int] = {
    "january": 1,  "jan": 1,
    "february": 2, "feb": 2,
    "march": 3,    "mar": 3,
    "april": 4,    "apr": 4,
    "may": 5,
    "june": 6,     "jun": 6,
    "july": 7,     "jul": 7,
    "august": 8,   "aug": 8,
    "september": 9,"sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11,"nov": 11,
    "december": 12,"dec": 12,
}


# ─── AM/PM resolver ───────────────────────────────────────────────────────────
def _resolve_hour(hour: int, ampm: str) -> int:
    """Convert 12-hour + am/pm to 24-hour."""
    ampm = ampm.lower().strip()
    if ampm == "pm" and hour != 12:
        return hour + 12
    if ampm == "am" and hour == 12:
        return 0
    return hour


# ─── Param coercer ────────────────────────────────────────────────────────────
def _coerce_params(raw: dict, static: dict, user_input: str) -> dict[str, Any]:
    """
    Convert extracted string groups + static params into typed function params.

    Handles:
      amount       → float
      unit         → str (kept as-is; time_tools normalises internally)
      direction    → str
      target_hour  → int (with AM/PM resolution)
      target_minute→ int
      month        → int (name or number)
      day          → int
    """
    params = dict(static)   # start with static defaults from pattern entry

    # Extract AM/PM from the original user input if hour is present
    ampm_match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", user_input, re.I)

    for key, val in raw.items():
        if val is None:
            continue
        val = str(val).strip().lower()

        if key == "amount":
            try:
                params["amount"] = float(val)
            except ValueError:
                params["amount"] = 1.0

        elif key == "unit":
            params["unit"] = val

        elif key == "direction":
            params["direction"] = val

        elif key == "target_hour":
            try:
                hour = int(val)
                # Try to resolve AM/PM from full input
                if ampm_match:
                    ampm = ampm_match.group(3)
                    hour = _resolve_hour(hour, ampm)
                params["target_hour"] = hour
            except ValueError:
                params["target_hour"] = 0

        elif key == "target_minute":
            try:
                params["target_minute"] = int(val)
            except ValueError:
                params["target_minute"] = 0

        elif key == "month":
            if val.isdigit():
                params["month"] = int(val)
            else:
                params["month"] = _MONTH_NAMES.get(val, 1)

        elif key == "day":
            try:
                params["day"] = int(val)
            except ValueError:
                params["day"] = 1

        else:
            params[key] = val

    return params


# ═════════════════════════════════════════════════════════════════════════════
class PatternDomain:
    """
    One loaded pattern file + its associated function registry.
    e.g. time_patterns.yaml + TIME_TOOL_REGISTRY
    """

    def __init__(self, patterns_path: Path, tool_registry: dict[str, Callable]) -> None:
        self.name           = patterns_path.stem
        self._registry      = tool_registry
        self._compiled: list[dict] = []
        self._load(patterns_path)

    def _load(self, path: Path) -> None:
        if not path.exists():
            logger.error("Pattern file not found: %s", path)
            return

        with open(path, encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)

        count = 0
        for entry in raw.get("patterns", []):
            fn_name = entry.get("function")
            fn      = self._registry.get(fn_name)
            if not fn:
                logger.warning("Pattern '%s' references unknown function '%s'",
                               entry.get("id"), fn_name)
                continue

            compiled_patterns = []
            for pat_str in entry.get("patterns", []):
                try:
                    compiled_patterns.append(re.compile(pat_str, re.IGNORECASE))
                except re.error as exc:
                    logger.warning("Bad regex in pattern '%s': %s — %s",
                                   entry.get("id"), pat_str, exc)

            if compiled_patterns:
                self._compiled.append({
                    "id":       entry.get("id", "unknown"),
                    "patterns": compiled_patterns,
                    "function": fn,
                    "fn_name":  fn_name,
                    "params":   entry.get("params", {}),
                })
                count += 1

        logger.info("PatternDomain '%s': loaded %d patterns from %s",
                    self.name, count, path)

    def match(self, user_input: str) -> Optional[str]:
        """
        Try all patterns. Return function output on first match, else None.
        """
        text = user_input.strip().lower()

        for entry in self._compiled:
            for regex in entry["patterns"]:
                m = regex.search(text)
                if m:
                    raw_groups = {k: v for k, v in m.groupdict().items() if v is not None}
                    params     = _coerce_params(raw_groups, entry["params"], user_input)

                    logger.debug(
                        "PatternDomain '%s': matched pattern '%s' → %s(%s)",
                        self.name, entry["id"], entry["fn_name"], params
                    )

                    try:
                        return entry["function"](**params)
                    except TypeError as exc:
                        logger.warning(
                            "Function %s called with wrong params %s: %s",
                            entry["fn_name"], params, exc
                        )
                        return None
        return None


# ═════════════════════════════════════════════════════════════════════════════
class PatternMatcher:
    """
    Loads all domain pattern files.
    match_all() tries every domain and returns the first result found.
    Domains are tried in registration order — add highest-confidence first.

    Usage
    -----
        result = matcher.match_all("what time is it")
        # → "Current time: 02:34 PM  (14:34 in 24hr)"

        result = matcher.match_all("some weird query with no pattern")
        # → None  (send to LLM)
    """

    def __init__(self) -> None:
        self._domains: list[PatternDomain] = []
        self._load_defaults()

    def _load_defaults(self) -> None:
        """Load all built-in pattern files automatically."""
        from tools.time_tools import TIME_TOOL_REGISTRY

        time_patterns_path = _PROJECT / "data" / "time_patterns.yaml"
        if time_patterns_path.exists():
            self.load_domain(time_patterns_path, TIME_TOOL_REGISTRY)
        else:
            logger.warning(
                "time_patterns.yaml not found at %s — time queries will fall to LLM",
                time_patterns_path
            )

    def load_domain(
        self,
        patterns_path: str | Path,
        tool_registry: dict[str, Callable],
    ) -> None:
        """Register a new pattern domain at runtime."""
        path = Path(patterns_path)
        domain = PatternDomain(path, tool_registry)
        self._domains.append(domain)
        logger.info("PatternMatcher: registered domain '%s'", domain.name)

    def match_all(self, user_input: str) -> Optional[str]:
        """
        Try all domains in order.
        Returns the first non-None result, or None if no pattern matched.
        Caller is responsible for sending None results to the LLM.
        """
        for domain in self._domains:
            result = domain.match(user_input)
            if result is not None:
                return result
        return None

    # Convenience alias
    def match(self, user_input: str) -> Optional[str]:
        return self.match_all(user_input)

    def list_domains(self) -> list[str]:
        return [d.name for d in self._domains]

    def __repr__(self) -> str:
        domain_names = ", ".join(self.list_domains()) or "none"
        return f"PatternMatcher(domains=[{domain_names}])"


# ─── Module singleton ─────────────────────────────────────────────────────────
matcher = PatternMatcher()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(_PROJECT))

    print(repr(matcher))
    print()

    # ── 35 diverse time questions ─────────────────────────────────────────────
    test_questions = [
        # BASIC
        ("What is the time",                                   "current_time"),
        ("what's the time right now",                         "current_time"),
        ("tell me the time",                                   "current_time"),
        ("time?",                                              "current_time"),
        ("What is today's date",                               "current_date"),
        ("what date is it",                                    "current_date"),
        ("What day is it today",                               "day_of_week"),
        ("which day of the week",                              "day_of_week"),
        ("current date and time",                              "datetime"),

        # OFFSET — hours (the original failing case)
        ("what is the time 18 hours before",                   "time_behind"),
        ("what is the time in 3 hours",                        "time_ahead"),
        ("time after 6 hours",                                 "time_ahead"),
        ("time 2 hours ago",                                   "time_behind"),
        ("what time will it be 5 hours from now",              "time_ahead"),

        # OFFSET — date/hours arithmetic (the 360 hours case)
        ("what is the date from today if I add 360 hours",     "date_ahead"),
        ("date after adding 720 hours",                        "date_ahead"),
        ("what date is it 360 hours from now",                 "date_ahead"),
        ("what date was it 48 hours ago",                      "date_behind"),

        # OFFSET — days/weeks/months
        ("what date is 90 days from today",                    "date_ahead"),
        ("what was the date 10 days ago",                      "date_behind"),
        ("date 2 weeks from now",                              "date_ahead"),
        ("what date was 3 weeks ago",                          "date_behind"),
        ("what date is 6 months from now",                     "date_ahead"),
        ("date 3 months ago",                                  "date_behind"),
        ("what day will it be in 7 days",                      "date_ahead"),
        ("what day was it 100 days ago",                       "date_behind"),

        # COUNTDOWN
        ("how many hours until midnight",                      "until_midnight"),
        ("how long until midnight",                            "until_midnight"),
        ("how many days until christmas",                      "until_christmas"),
        ("how long until new year",                            "until_new_year"),
        ("days until december 25",                             "until_date"),
        ("how many minutes until 5pm",                        "until_hour"),
        ("how long until 9 am",                                "until_hour"),

        # SINCE
        ("how many days since january 1",                      "days_since"),
        ("days since march 15",                                "days_since"),

        # CALENDAR INFO
        ("what week number is this",                           "week_number"),
        ("is today a weekday",                                 "is_weekday"),
        ("weekday or weekend",                                 "is_weekday"),
        ("how many days in this month",                        "days_in_month"),
        ("how much time is left today",                        "time_remaining"),
        ("time remaining today",                               "time_remaining"),
        ("what day of the year is today",                      "days_since_jan1"),
        ("how many hours since 9am",                           "time_diff"),
    ]

    print(f"{'Question':<52} {'Expected Domain':<18} {'Result / Status'}")
    print("─" * 110)

    matched   = 0
    unmatched = 0

    for question, expected_domain in test_questions:
        result = matcher.match(question)
        if result:
            matched += 1
            short_result = result[:50].replace("\n", " ")
            status = f"✓  {short_result}"
        else:
            unmatched += 1
            status = "✗  NO MATCH — would go to LLM"
        print(f"{question[:51]:<52} {expected_domain:<18} {status}")

    print()
    print(f"Matched: {matched}/{len(test_questions)}  |  "
          f"To LLM: {unmatched}/{len(test_questions)}")
    print()
    if unmatched > 0:
        print("Unmatched queries → add their patterns to data/time_patterns.yaml")
        print("No code changes needed — only the YAML file.")