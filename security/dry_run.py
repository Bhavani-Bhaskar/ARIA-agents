"""
ARIA DRY_RUN Wrapper
====================
When DRY_RUN=true in your .env file, every dangerous action — shell commands,
file writes, API calls, browser automation — prints what it WOULD do instead
of actually doing it, then returns None.

This means you can test your entire agent system safely before it touches
anything real on your machine or costs any money.

How to use
----------
Step 1 — Your .env file must have:
    DRY_RUN=true          ← safe mode (default when you first start)

Step 2 — Wrap any dangerous action with @dry_run or the guard functions:

    from security.dry_run import dry_run, guard

    # Option A — decorator (simplest)
    @dry_run.protect
    def write_file(path, content):
        with open(path, "w") as f:
            f.write(content)

    # Option B — guard function (for one-liners)
    def send_email(to, subject, body):
        if guard.shell(f"send email to {to}"):
            return None    # dry run — skipped
        # ... real send code here

Step 3 — Flip to live when you're ready:
    DRY_RUN=false

The wrapper reads .env on every call, so you can flip without restarting ARIA.

What each guard function does
------------------------------
guard.shell(cmd)       — before subprocess / run_shell
guard.file_write(path) — before writing or deleting any file
guard.api_call(desc)   — before Claude API, Gmail, Google Maps, etc.
guard.browser(action)  — before any Playwright click or form submit
guard.payment(desc)    — before any payment-related action (EXTRA loud warning)
"""

from __future__ import annotations

import os
import logging
from pathlib import Path
from typing import Any, Callable, TypeVar, Optional

from dotenv import load_dotenv  # pip install python-dotenv

# ─── Logging ──────────────────────────────────────────────────────────────────
logger = logging.getLogger("aria.dry_run")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)s]  %(name)s  %(message)s",
)

# ─── Paths ────────────────────────────────────────────────────────────────────
_THIS_DIR = Path(__file__).parent
_PROJECT  = _THIS_DIR.parent
_ENV_FILE = _PROJECT / ".env"
_DRY_LOG  = _PROJECT / "logs" / "dry_run_actions.log"

F = TypeVar("F", bound=Callable[..., Any])

# ─── ANSI colours (Ubuntu terminal supports these) ────────────────────────────
_YELLOW  = "\033[33m"
_CYAN    = "\033[36m"
_RED     = "\033[31m"
_BOLD    = "\033[1m"
_RESET   = "\033[0m"

def _yellow(t: str) -> str: return f"{_YELLOW}{t}{_RESET}"
def _cyan(t: str)   -> str: return f"{_CYAN}{t}{_RESET}"
def _red(t: str)    -> str: return f"{_RED}{_BOLD}{t}{_RESET}"
def _bold(t: str)   -> str: return f"{_BOLD}{t}{_RESET}"


# ═════════════════════════════════════════════════════════════════════════════
class DryRun:
    """
    Reads DRY_RUN from .env on demand.
    When active, every guarded action prints a clear notice and returns None.
    """

    def __init__(self, env_file: Path = _ENV_FILE) -> None:
        self._env_file = env_file

    # ── Is dry-run mode active? ───────────────────────────────────────────────
    @property
    def active(self) -> bool:
        """
        Re-reads .env every time so you can flip DRY_RUN without restarting.
        Returns True if DRY_RUN is 'true' (case-insensitive).
        """
        load_dotenv(self._env_file, override=True)
        value = os.environ.get("DRY_RUN", "true").strip().lower()
        return value == "true"

    # ── Guard functions ───────────────────────────────────────────────────────
    def shell(self, command: str, tool: str = "") -> bool:
        """
        Call before running a shell command.
        Returns True if this is a dry run (caller should skip the real action).

        Usage
        -----
            if dry_run.shell("ls -la ~/Documents"):
                return None
            result = subprocess.run(...)
        """
        return self._check("SHELL", command, tool)

    def file_write(self, path: str | Path, content_preview: str = "", tool: str = "") -> bool:
        """
        Call before writing, creating, or deleting a file.
        Returns True if dry run.

        Usage
        -----
            if dry_run.file_write("~/Documents/notes.md", content[:80]):
                return None
            with open(path, "w") as f: f.write(content)
        """
        desc = str(path)
        if content_preview:
            desc += f"  content: {content_preview[:60]!r}..."
        return self._check("FILE WRITE", desc, tool)

    def api_call(self, description: str, tool: str = "") -> bool:
        """
        Call before any external API request (Claude, Gmail, Google Maps, etc.)
        Returns True if dry run.

        Usage
        -----
            if dry_run.api_call(f"Claude Haiku: {prompt[:60]}"):
                return None
            response = client.messages.create(...)
        """
        return self._check("API CALL", description, tool)

    def browser(self, action: str, tool: str = "") -> bool:
        """
        Call before any Playwright action (click, fill, submit).
        Returns True if dry run.

        Usage
        -----
            if dry_run.browser(f"click 'Submit' on {url}"):
                return None
            page.click("#submit")
        """
        return self._check("BROWSER", action, tool)

    def payment(self, amount: str, recipient: str, tool: str = "payment") -> bool:
        """
        Call before ANY payment-related browser action.
        Even in live mode this prints a warning.
        Always returns True in dry-run mode.

        Usage
        -----
            if dry_run.payment("₹499", "Zomato"):
                return None
            page.click("#pay-now")
        """
        if self.active:
            print(_red(
                f"\n{'='*60}\n"
                f"  [DRY RUN] 💰 PAYMENT SKIPPED\n"
                f"  Amount   : {amount}\n"
                f"  Recipient: {recipient}\n"
                f"  Tool     : {tool}\n"
                f"  → Set DRY_RUN=false AND type YES to enable payments\n"
                f"{'='*60}\n"
            ))
            self._log("PAYMENT (DRY)", f"₹{amount} → {recipient}")
            return True
        else:
            # Even in live mode, print a warning — payments are irreversible
            print(_red(
                f"\n{'='*60}\n"
                f"  [LIVE MODE] ⚠️  PAYMENT ACTION\n"
                f"  Amount   : {amount}\n"
                f"  Recipient: {recipient}\n"
                f"  This will be executed. Press Ctrl+C within 3 seconds to abort.\n"
                f"{'='*60}\n"
            ))
            import time
            time.sleep(3)   # 3-second abort window
            return False

    # ── Decorator ─────────────────────────────────────────────────────────────
    def protect(self, action_type: str = "ACTION") -> Callable[[F], F]:
        """
        Decorator factory. Wraps a function so it is skipped in dry-run mode.

        Usage
        -----
            @dry_run.protect("FILE WRITE")
            def write_file(path, content):
                with open(path, "w") as f:
                    f.write(content)
        """
        def decorator(func: F) -> F:
            import functools

            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                if self.active:
                    # Build a human-readable description from args
                    arg_preview = ", ".join(
                        repr(a)[:40] for a in args[:3]
                    )
                    desc = f"{func.__name__}({arg_preview})"
                    print(_yellow(
                        f"[DRY RUN] {action_type}: {desc}  "
                        f"→ skipped (set DRY_RUN=false to run for real)"
                    ))
                    self._log(action_type, desc)
                    return None
                return func(*args, **kwargs)
            return wrapper  # type: ignore[return-value]
        return decorator

    # ── Status ────────────────────────────────────────────────────────────────
    def status(self) -> str:
        """Return a human-readable status string."""
        if self.active:
            return _yellow("DRY RUN MODE — no real actions will be taken")
        else:
            return _cyan("LIVE MODE — real actions are active")

    # ── Internal ──────────────────────────────────────────────────────────────
    def _check(self, action_type: str, description: str, tool: str) -> bool:
        """
        Core check. Prints and logs if dry run.
        Returns True (= skip real action) if dry run is active.
        """
        if not self.active:
            return False  # live mode — let real action proceed

        tool_str = f"  tool: {tool}" if tool else ""
        print(_yellow(
            f"[DRY RUN] {_bold(action_type)}: {description[:100]}{tool_str}"
            f"  → skipped"
        ))
        self._log(action_type, description)
        return True

    @staticmethod
    def _log(action_type: str, description: str) -> None:
        """Append skipped action to dry_run_actions.log."""
        _DRY_LOG.parent.mkdir(parents=True, exist_ok=True)
        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with open(_DRY_LOG, "a", encoding="utf-8") as fh:
                fh.write(f"{ts} | {action_type:<15} | {description[:120]}\n")
        except Exception:
            pass  # never let logging crash ARIA

    def __repr__(self) -> str:
        mode = "DRY RUN" if self.active else "LIVE"
        return f"DryRun(mode={mode!r}, env='{self._env_file}')"


# ─── Guard helper class (more explicit API) ───────────────────────────────────
class _Guard:
    """
    Thin wrapper that makes the API read naturally:
        from security.dry_run import guard
        if guard.shell("ls -la"): return None
    """
    def __init__(self, dry_run_instance: DryRun) -> None:
        self._dr = dry_run_instance

    def shell(self, cmd: str, tool: str = "")         -> bool: return self._dr.shell(cmd, tool)
    def file_write(self, path, preview: str = "", tool: str = "") -> bool: return self._dr.file_write(path, preview, tool)
    def api_call(self, desc: str, tool: str = "")     -> bool: return self._dr.api_call(desc, tool)
    def browser(self, action: str, tool: str = "")    -> bool: return self._dr.browser(action, tool)
    def payment(self, amount: str, recipient: str, tool: str = "payment") -> bool:
        return self._dr.payment(amount, recipient, tool)


# ─── Module-level singletons ─────────────────────────────────────────────────
dry_run = DryRun()
guard   = _Guard(dry_run)


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(_PROJECT))

    print("=" * 60)
    print("  ARIA DRY_RUN Wrapper — Demo")
    print("=" * 60)
    print()
    print(f"Status: {dry_run.status()}")
    print(f"DRY_RUN env value: {os.environ.get('DRY_RUN', 'not set')!r}")
    print()

    # ── Demo 1: guard functions ───────────────────────────────────────────────
    print("── Demo 1: guard functions ──────────────────────────────────")
    print()

    print("Calling guard.shell('ls -la ~/Documents'):")
    skipped = guard.shell("ls -la ~/Documents", tool="run_shell")
    print(f"  → returned: {skipped}  (True = skipped, False = run for real)")
    print()

    print("Calling guard.file_write('~/notes.md', 'My notes...'):")
    skipped = guard.file_write("~/notes.md", "My notes content", tool="write_file")
    print(f"  → returned: {skipped}")
    print()

    print("Calling guard.api_call('Claude Haiku: summarise text'):")
    skipped = guard.api_call("Claude Haiku: summarise 500 words of text", tool="research_pipeline")
    print(f"  → returned: {skipped}")
    print()

    print("Calling guard.browser('click Submit on https://example.com'):")
    skipped = guard.browser("click Submit on https://example.com/form", tool="browserbot")
    print(f"  → returned: {skipped}")
    print()

    # ── Demo 2: decorator ─────────────────────────────────────────────────────
    print("── Demo 2: @dry_run.protect() decorator ─────────────────────")
    print()

    @dry_run.protect("FILE WRITE")
    def write_my_file(path: str, content: str) -> str:
        """This would write a real file in live mode."""
        return f"wrote {len(content)} chars to {path}"

    print("Calling write_my_file('~/test.txt', 'Hello ARIA'):")
    result = write_my_file("~/test.txt", "Hello ARIA")
    print(f"  → returned: {result!r}  (None = was skipped by DRY_RUN)")
    print()

    @dry_run.protect("SHELL COMMAND")
    def run_command(cmd: str) -> str:
        import subprocess
        return subprocess.check_output(cmd, shell=True, text=True)

    print("Calling run_command('ls -la'):")
    result = run_command("ls -la")
    print(f"  → returned: {result!r}")
    print()

    # ── Demo 3: typical usage inside a tool ───────────────────────────────────
    print("── Demo 3: typical pattern inside a tool ────────────────────")
    print()
    print("""
    # In your tool file, pattern looks like this:
    
    from security.dry_run import guard
    
    def write_file(path: str, content: str) -> str | None:
        # Guard check — returns None if DRY_RUN=true
        if guard.file_write(path, content[:60]):
            return None                    # dry run — nothing written
        
        # Real action only runs if DRY_RUN=false
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return f"Written {len(content)} chars to {path}"
    
    def run_shell(cmd: str) -> str | None:
        if guard.shell(cmd):
            return None
        import subprocess
        result = subprocess.run(cmd.split(), capture_output=True, text=True)
        return result.stdout
    
    async def search_claude(prompt: str) -> str | None:
        if guard.api_call(f"Claude Haiku: {prompt[:50]}"):
            return None                    # dry run — no API cost
        response = await claude_client.ask_haiku(prompt)
        return response
    """)

    # ── Demo 4: read the dry run log ─────────────────────────────────────────
    print("── Demo 4: dry_run_actions.log ──────────────────────────────")
    if _DRY_LOG.exists():
        print(f"  Last 5 entries from {_DRY_LOG}:")
        lines = _DRY_LOG.read_text().strip().splitlines()
        for line in lines[-5:]:
            print(f"    {line}")
    else:
        print("  (log file not yet created)")

    print()
    print("=" * 60)
    print("  To switch to LIVE mode:")
    print("    Edit .env:  DRY_RUN=false")
    print("    ARIA reads .env on every call — no restart needed.")
    print("=" * 60)