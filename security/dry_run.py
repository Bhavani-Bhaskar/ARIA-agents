"""
ARIA DRY_RUN Wrapper
====================
FIX: `from dotenv import load_dotenv` was at module level — hard crash if
     python-dotenv is not installed.  Now wrapped in try/except.
     Falls back to reading the .env file manually when dotenv is unavailable.
"""

from __future__ import annotations

import os
import logging
from pathlib import Path
from typing import Any, Callable, TypeVar, Optional

# ── dotenv is optional — load it if available, fall back to manual parsing ──
try:
    from dotenv import load_dotenv as _load_dotenv
    _DOTENV_AVAILABLE = True
except ImportError:
    _DOTENV_AVAILABLE = False

logger = logging.getLogger("aria.dry_run")

_THIS_DIR = Path(__file__).parent
_PROJECT  = _THIS_DIR.parent
_ENV_FILE = _PROJECT / ".env"
_DRY_LOG  = _PROJECT / "logs" / "dry_run_actions.log"

F = TypeVar("F", bound=Callable[..., Any])

_YELLOW = "\033[33m"
_CYAN   = "\033[36m"
_RED    = "\033[31m"
_BOLD   = "\033[1m"
_RESET  = "\033[0m"

def _yellow(t): return f"{_YELLOW}{t}{_RESET}"
def _cyan(t):   return f"{_CYAN}{t}{_RESET}"
def _red(t):    return f"{_RED}{_BOLD}{t}{_RESET}"
def _bold(t):   return f"{_BOLD}{t}{_RESET}"


def _load_env(env_file: Path) -> None:
    """Load .env file — uses python-dotenv if available, manual parse otherwise."""
    if not env_file.exists():
        return
    if _DOTENV_AVAILABLE:
        _load_dotenv(env_file, override=True)
        return
    # Manual fallback parser — handles KEY=value and KEY="value" formats
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            os.environ.setdefault(key, val)
    except Exception as exc:
        logger.debug("Could not parse .env manually: %s", exc)


class DryRun:
    """
    Reads DRY_RUN from .env on demand.
    When active, every guarded action prints a clear notice and returns None.
    """

    def __init__(self, env_file: Path = _ENV_FILE) -> None:
        self._env_file = env_file

    @property
    def active(self) -> bool:
        _load_env(self._env_file)
        value = os.environ.get("DRY_RUN", "true").strip().lower()
        return value == "true"

    def shell(self, command: str, tool: str = "") -> bool:
        return self._check("SHELL", command, tool)

    def file_write(self, path, content_preview: str = "", tool: str = "") -> bool:
        desc = str(path)
        if content_preview:
            desc += f"  content: {content_preview[:60]!r}..."
        return self._check("FILE WRITE", desc, tool)

    def api_call(self, description: str, tool: str = "") -> bool:
        return self._check("API CALL", description, tool)

    def browser(self, action: str, tool: str = "") -> bool:
        return self._check("BROWSER", action, tool)

    def payment(self, amount: str, recipient: str, tool: str = "payment") -> bool:
        if self.active:
            print(_red(
                f"\n{'='*60}\n"
                f"  [DRY RUN] PAYMENT SKIPPED\n"
                f"  Amount   : {amount}\n"
                f"  Recipient: {recipient}\n"
                f"  → Set DRY_RUN=false AND type YES to enable payments\n"
                f"{'='*60}\n"
            ))
            self._log("PAYMENT (DRY)", f"₹{amount} → {recipient}")
            return True
        else:
            print(_red(
                f"\n{'='*60}\n"
                f"  [LIVE MODE] PAYMENT ACTION\n"
                f"  Amount: {amount}  Recipient: {recipient}\n"
                f"  Press Ctrl+C within 3 seconds to abort.\n"
                f"{'='*60}\n"
            ))
            import time
            time.sleep(3)
            return False

    def protect(self, action_type: str = "ACTION") -> Callable[[F], F]:
        def decorator(func: F) -> F:
            import functools
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                if self.active:
                    arg_preview = ", ".join(repr(a)[:40] for a in args[:3])
                    desc = f"{func.__name__}({arg_preview})"
                    print(_yellow(f"[DRY RUN] {action_type}: {desc}  → skipped"))
                    self._log(action_type, desc)
                    return None
                return func(*args, **kwargs)
            return wrapper  # type: ignore[return-value]
        return decorator

    def status(self) -> str:
        if self.active:
            return _yellow("DRY RUN MODE — no real actions will be taken")
        return _cyan("LIVE MODE — real actions are active")

    def _check(self, action_type: str, description: str, tool: str) -> bool:
        if not self.active:
            return False
        tool_str = f"  tool: {tool}" if tool else ""
        print(_yellow(
            f"[DRY RUN] {_bold(action_type)}: {description[:100]}{tool_str}  → skipped"
        ))
        self._log(action_type, description)
        return True

    @staticmethod
    def _log(action_type: str, description: str) -> None:
        _DRY_LOG.parent.mkdir(parents=True, exist_ok=True)
        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with open(_DRY_LOG, "a", encoding="utf-8") as fh:
                fh.write(f"{ts} | {action_type:<15} | {description[:120]}\n")
        except Exception:
            pass

    def __repr__(self) -> str:
        mode = "DRY RUN" if self.active else "LIVE"
        return f"DryRun(mode={mode!r}, env='{self._env_file}')"


class _Guard:
    def __init__(self, dry_run_instance: DryRun) -> None:
        self._dr = dry_run_instance

    def shell(self, cmd, tool=""):         return self._dr.shell(cmd, tool)
    def file_write(self, path, preview="", tool=""): return self._dr.file_write(path, preview, tool)
    def api_call(self, desc, tool=""):     return self._dr.api_call(desc, tool)
    def browser(self, action, tool=""):    return self._dr.browser(action, tool)
    def payment(self, amount, recipient, tool="payment"):
        return self._dr.payment(amount, recipient, tool)


dry_run = DryRun()
guard   = _Guard(dry_run)
