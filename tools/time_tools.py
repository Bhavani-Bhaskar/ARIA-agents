"""
ARIA Time Tools
===============
All deterministic time/date functions.
These never call an LLM. Input is typed params, output is a formatted string.

Every function here is mapped in data/time_patterns.yaml.
The pattern matcher extracts params from user input and calls these directly.

Functions
---------
  get_current_time()
  get_current_date()
  get_day_of_week()
  get_time_offset(amount, unit, direction)
  get_date_offset(amount, unit, direction)
  hours_to_date(hours, direction)
  time_until_event(target_hour, target_minute)
  time_since_date(month, day)
  days_until_date(month, day)
  week_number()
  is_weekday()
  days_in_current_month()
  time_difference_from_now(target_hour, target_minute)
"""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from typing import Optional


# ─── Unit normaliser ──────────────────────────────────────────────────────────
_UNIT_MAP: dict[str, str] = {
    # seconds
    "second": "seconds", "seconds": "seconds", "sec": "seconds", "secs": "seconds",
    # minutes
    "minute": "minutes", "minutes": "minutes", "min": "minutes", "mins": "minutes",
    # hours
    "hour": "hours", "hours": "hours", "hr": "hours", "hrs": "hours",
    # days
    "day": "days", "days": "days",
    # weeks
    "week": "weeks", "weeks": "weeks", "wk": "weeks", "wks": "weeks",
    # months (approximate — 30 days)
    "month": "months", "months": "months", "mo": "months",
    # years (approximate — 365 days)
    "year": "years", "years": "years", "yr": "years", "yrs": "years",
}

_UNIT_TO_DELTA: dict[str, str] = {
    "seconds": "seconds",
    "minutes": "minutes",
    "hours":   "hours",
    "days":    "days",
    "weeks":   "weeks",
    "months":  "days",   # converted × 30
    "years":   "days",   # converted × 365
}

_MONTH_NAMES: dict[str, int] = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def _now() -> datetime:
    return datetime.now()


def _normalise_unit(raw: str) -> Optional[str]:
    return _UNIT_MAP.get(raw.strip().lower())


def _apply_offset(dt: datetime, amount: float, unit: str, direction: str) -> datetime:
    """Apply a time offset to a datetime. direction: 'ahead' or 'behind'."""
    sign = -1 if direction in ("behind", "ago", "before", "back") else 1
    amount = amount * sign

    if unit == "months":
        delta = timedelta(days=amount * 30)
    elif unit == "years":
        delta = timedelta(days=amount * 365)
    else:
        delta = timedelta(**{_UNIT_TO_DELTA[unit]: amount})

    return dt + delta


# ═════════════════════════════════════════════════════════════════════════════
# CORE FUNCTIONS
# ═════════════════════════════════════════════════════════════════════════════

def get_current_time(**kwargs) -> str:
    """Return the current time."""
    now = _now()
    return now.strftime("Current time: %I:%M %p  (%H:%M in 24hr)")


def get_current_date(**kwargs) -> str:
    """Return today's full date."""
    now = _now()
    return now.strftime("Today is %A, %d %B %Y")


def get_day_of_week(**kwargs) -> str:
    """Return the current day of the week."""
    now = _now()
    return now.strftime("Today is %A")


def get_datetime(**kwargs) -> str:
    """Return both current date and time."""
    now = _now()
    return now.strftime("Today is %A, %d %B %Y — Current time: %I:%M %p")


# ─── Offset: time ─────────────────────────────────────────────────────────────

def get_time_offset(amount: float, unit: str, direction: str = "ahead", **kwargs) -> str:
    """
    Return what the time will be / was after applying an offset.

    Examples
    --------
      get_time_offset(3, "hours", "ahead")   → "Time in 3 hours: 05:30 PM"
      get_time_offset(18, "hours", "behind") → "Time 18 hours ago: 03:00 AM"
    """
    unit = _normalise_unit(unit) or unit
    result_dt = _apply_offset(_now(), amount, unit, direction)

    direction_label = {
        "ahead":  f"in {amount} {unit}",
        "behind": f"{amount} {unit} ago",
        "ago":    f"{amount} {unit} ago",
        "before": f"{amount} {unit} before now",
        "from":   f"in {amount} {unit}",
    }.get(direction, f"{direction} {amount} {unit}")

    return (
        f"Time {direction_label}: "
        f"{result_dt.strftime('%I:%M %p')}  "
        f"({result_dt.strftime('%A, %d %b %Y')})"
    )


# ─── Offset: date ─────────────────────────────────────────────────────────────

def get_date_offset(amount: float, unit: str, direction: str = "ahead", **kwargs) -> str:
    """
    Return the date after applying an offset.

    Examples
    --------
      get_date_offset(90, "days", "ahead")   → "Date in 90 days: Monday, 15 June 2026"
      get_date_offset(2, "weeks", "behind")  → "Date 2 weeks ago: ..."
      get_date_offset(360, "hours", "ahead") → "Date in 360 hours: ..."
    """
    unit = _normalise_unit(unit) or unit
    result_dt = _apply_offset(_now(), amount, unit, direction)

    direction_label = {
        "ahead": f"in {int(amount)} {unit}",
        "behind": f"{int(amount)} {unit} ago",
        "ago": f"{int(amount)} {unit} ago",
        "before": f"{int(amount)} {unit} before today",
        "from": f"in {int(amount)} {unit}",
    }.get(direction, f"{direction} {int(amount)} {unit}")

    return f"Date {direction_label}: {result_dt.strftime('%A, %d %B %Y')}"


# ─── Time until a clock time today ───────────────────────────────────────────

def time_until_event(target_hour: int, target_minute: int = 0, **kwargs) -> str:
    """
    How long until a specific time today (or tomorrow if already passed).

    Examples
    --------
      time_until_event(17, 0)   → "3 hours 24 minutes until 5:00 PM"
      time_until_event(0, 0)    → "X hours until midnight"
    """
    now = _now()
    target = now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)

    if target <= now:
        target += timedelta(days=1)  # already passed today — means tomorrow

    diff = target - now
    total_minutes = int(diff.total_seconds() / 60)
    hours, mins = divmod(total_minutes, 60)

    time_label = target.strftime("%I:%M %p").lstrip("0")

    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if mins:
        parts.append(f"{mins} minute{'s' if mins != 1 else ''}")

    time_str = " ".join(parts) if parts else "less than a minute"
    day_note = " (tomorrow)" if target.date() > now.date() else ""

    return f"{time_str} until {time_label}{day_note}"


def time_until_midnight(**kwargs) -> str:
    """How long until midnight."""
    return time_until_event(0, 0)


# ─── Days until a calendar date ──────────────────────────────────────────────

def days_until_date(month: int, day: int, **kwargs) -> str:
    """
    How many days until a specific month/day this year (or next year if passed).

    Examples
    --------
      days_until_date(12, 25)  → "87 days until December 25"
      days_until_date(1, 1)    → "X days until January 1 (New Year)"
    """
    now = _now().date()
    target = now.replace(month=month, day=day)

    if target < now:
        target = target.replace(year=now.year + 1)

    diff = (target - now).days
    month_name = calendar.month_name[month]

    if diff == 0:
        return f"Today IS {month_name} {day}!"
    elif diff == 1:
        return f"Tomorrow is {month_name} {day} — 1 day away"
    else:
        return f"{diff} days until {month_name} {day}"


def days_until_new_year(**kwargs) -> str:
    return days_until_date(1, 1)


def days_until_christmas(**kwargs) -> str:
    return days_until_date(12, 25)


# ─── Time since a calendar date ──────────────────────────────────────────────

def days_since_date(month: int, day: int, year: Optional[int] = None, **kwargs) -> str:
    """
    How many days have passed since a specific date.

    Examples
    --------
      days_since_date(1, 1)        → "76 days since January 1"
      days_since_date(1, 1, 2024)  → "X days since January 1 2024"
    """
    now = _now().date()
    yr  = year or now.year

    past = now.replace(year=yr, month=month, day=day)
    if past > now:
        past = past.replace(year=yr - 1)

    diff = (now - past).days
    month_name = calendar.month_name[month]
    year_label = f" {yr}" if year else ""

    if diff == 0:
        return f"Today IS {month_name} {day}{year_label}"
    return f"{diff} day{'s' if diff != 1 else ''} since {month_name} {day}{year_label}"


# ─── Remaining time in the day ────────────────────────────────────────────────

def time_remaining_today(**kwargs) -> str:
    """How much time is left today."""
    now = _now()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    diff = midnight - now

    hours = int(diff.total_seconds() // 3600)
    mins  = int((diff.total_seconds() % 3600) // 60)

    return (
        f"Time remaining today: "
        f"{hours} hour{'s' if hours != 1 else ''} "
        f"{mins} minute{'s' if mins != 1 else ''}"
    )


# ─── Week / calendar info ─────────────────────────────────────────────────────

def week_number(**kwargs) -> str:
    """What week of the year is it."""
    now = _now()
    week = now.isocalendar()[1]
    return f"This is week {week} of {now.year}"


def is_weekday(**kwargs) -> str:
    """Is today a weekday or weekend."""
    now = _now()
    day_name = now.strftime("%A")
    if now.weekday() < 5:
        return f"Yes — today is {day_name}, a weekday"
    return f"No — today is {day_name}, a weekend"


def days_in_current_month(**kwargs) -> str:
    """How many days are in this month."""
    now = _now()
    total = calendar.monthrange(now.year, now.month)[1]
    month_name = now.strftime("%B")
    return f"{month_name} {now.year} has {total} days"


def day_of_year(**kwargs) -> str:
    """What day number of the year is today."""
    now = _now()
    day_num = now.timetuple().tm_yday
    total   = 366 if calendar.isleap(now.year) else 365
    return f"Today is day {day_num} of {total} in {now.year}"


# ─── Difference between two times ─────────────────────────────────────────────

def time_difference_from_now(target_hour: int, target_minute: int = 0, **kwargs) -> str:
    """
    Difference between now and a given clock time today.

    Examples
    --------
      time_difference_from_now(9, 0)  → "4 hours 32 minutes have passed since 9:00 AM"
    """
    now    = _now()
    target = now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
    diff   = abs((now - target).total_seconds())

    hours = int(diff // 3600)
    mins  = int((diff % 3600) // 60)
    label = target.strftime("%I:%M %p").lstrip("0")

    direction = "until" if target > now else "since"
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if mins:
        parts.append(f"{mins} minute{'s' if mins != 1 else ''}")

    time_str = " and ".join(parts) if parts else "less than a minute"
    return f"{time_str} {direction} {label}"


# ─── Tool registry entry (for tools/registry.py integration) ─────────────────
TIME_TOOL_REGISTRY = {
    "get_current_time":         get_current_time,
    "get_current_date":         get_current_date,
    "get_day_of_week":          get_day_of_week,
    "get_datetime":             get_datetime,
    "get_time_offset":          get_time_offset,
    "get_date_offset":          get_date_offset,
    "time_until_event":         time_until_event,
    "time_until_midnight":      time_until_midnight,
    "days_until_date":          days_until_date,
    "days_until_new_year":      days_until_new_year,
    "days_until_christmas":     days_until_christmas,
    "days_since_date":          days_since_date,
    "time_remaining_today":     time_remaining_today,
    "week_number":              week_number,
    "is_weekday":               is_weekday,
    "days_in_current_month":    days_in_current_month,
    "day_of_year":              day_of_year,
    "time_difference_from_now": time_difference_from_now,
}


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("Time Tools — self test\n")
    print(get_current_time())
    print(get_current_date())
    print(get_day_of_week())
    print(get_datetime())
    print()
    print(get_time_offset(3, "hours", "ahead"))
    print(get_time_offset(18, "hours", "behind"))
    print(get_date_offset(360, "hours", "ahead"))
    print(get_date_offset(90, "days", "ahead"))
    print(get_date_offset(2, "weeks", "behind"))
    print(get_date_offset(6, "months", "ahead"))
    print()
    print(time_until_midnight())
    print(time_until_event(17, 0))
    print(time_remaining_today())
    print()
    print(days_until_christmas())
    print(days_until_new_year())
    print(days_since_date(1, 1))
    print()
    print(week_number())
    print(is_weekday())
    print(days_in_current_month())
    print(day_of_year())
    print(time_difference_from_now(9, 0))