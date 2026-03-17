"""
ARIA — Main Entry Point
=======================
Run this to start ARIA in CLI mode:

    cd ~/aria-agents
    source .venv/bin/activate
    python3 aria.py

Commands
--------
  help         — show all available commands
  status       — show system health, agent status, memory stats
  history      — show last 10 interactions
  clear        — clear the terminal
  dry          — toggle DRY_RUN mode on/off
  exit / quit  — gracefully shut down ARIA

Any other input is treated as a task request.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

# ─── Project root on path ────────────────────────────────────────────────────
_PROJECT = Path(__file__).parent
sys.path.insert(0, str(_PROJECT))

# ─── Load .env before any other imports ──────────────────────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv(_PROJECT / ".env")
except ImportError:
    pass   # dotenv not installed — .env won't be auto-loaded

# ─── Logging ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.WARNING,   # quiet in CLI; change to INFO for debugging
    format="%(asctime)s  [%(levelname)s]  %(name)s  %(message)s",
)
logger = logging.getLogger("aria.main")

# ─── ANSI colours ────────────────────────────────────────────────────────────
_R = "\033[0m"       # reset
_BOLD = "\033[1m"
_TEAL = "\033[36m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_RED = "\033[31m"
_DIM = "\033[2m"
_PURPLE = "\033[35m"

def teal(t):   return f"{_TEAL}{t}{_R}"
def bold(t):   return f"{_BOLD}{t}{_R}"
def green(t):  return f"{_GREEN}{t}{_R}"
def yellow(t): return f"{_YELLOW}{t}{_R}"
def red(t):    return f"{_RED}{t}{_R}"
def dim(t):    return f"{_DIM}{t}{_R}"
def purple(t): return f"{_PURPLE}{t}{_R}"

# ─── Banner ───────────────────────────────────────────────────────────────────
_BANNER = f"""
{_TEAL}{_BOLD}
  ╔═══════════════════════════════════════╗
  ║          A  R  I  A                  ║
  ║   Autonomous Reasoning &             ║
  ║   Intelligence Agent   v1.0          ║
  ╚═══════════════════════════════════════╝
{_R}"""

_HELP_TEXT = f"""
{bold('Available commands:')}

  {teal('help')}           Show this help
  {teal('status')}         System health, models, memory stats
  {teal('history')}        Last 10 interactions
  {teal('clear')}          Clear terminal
  {teal('dry')}            Toggle DRY_RUN mode on/off
  {teal('exit')} / {teal('quit')}  Shutdown ARIA

{bold('Example task requests:')}

  {dim('→')} research Python async programming
  {dim('→')} write an email to my professor about project delay
  {dim('→')} what time is it
  {dim('→')} find my resume file
  {dim('→')} debug this error: AttributeError: NoneType
  {dim('→')} summarise this text: [paste text]
  {dim('→')} remind me about exam tomorrow at 9am
  {dim('→')} translate this to Telugu: good morning
  {dim('→')} how much did I spend this month
  {dim('→')} stock price of RELIANCE.NS

{bold('Rating:')} After each response, rate it 1–5 (or press Enter to skip).
"""


# ═════════════════════════════════════════════════════════════════════════════
class ARIA:
    """Main ARIA orchestrator — glues planner, executor, and memory together."""

    def __init__(self) -> None:
        self._loaded    = False
        self._planner   = None
        self._executor  = None
        self._short_mem = None
        self._long_mem  = None
        self._dry_run   = None
        self._router    = None
        self._last_task_id: int | None = None

    # ── Lazy loading ──────────────────────────────────────────────────────────
    def _load(self) -> None:
        """Import all modules. Done lazily so startup is fast."""
        if self._loaded:
            return

        print(dim("  Loading components..."), end="", flush=True)
        t0 = time.monotonic()

        from orchestrator.planner   import planner
        from orchestrator.executor  import executor
        from orchestrator.model_router import router
        from memory.short_term      import short_term
        from memory.long_term       import long_term
        from security.dry_run       import dry_run

        self._planner   = planner
        self._executor  = executor
        self._router    = router
        self._short_mem = short_term
        self._long_mem  = long_term
        self._dry_run   = dry_run
        self._loaded    = True

        elapsed = int((time.monotonic() - t0) * 1000)
        print(f"\r  {green('✓')} Ready  {dim(f'({elapsed}ms)')}")

    # ── Core task handler ─────────────────────────────────────────────────────
    def handle(self, user_input: str) -> str:
        """
        Process one user request end-to-end:
          1. Build memory context
          2. Plan tools
          3. Execute
          4. Return result string
        """
        self._load()

        # 1. Build context from memory
        context = self._build_context(user_input)

        # 2. Plan
        plan = self._planner.plan(user_input)
        logger.info(
            "Plan: complexity=%d tools=%s source=%s",
            plan.complexity, plan.tools, plan.source,
        )

        # Show plan to user (compact)
        tools_str = " → ".join(plan.tools) if plan.tools else "(none)"
        tier      = self._router.tier_name(plan.complexity)
        print(dim(f"  Plan [{tier}]: {tools_str}"))

        # 3. Execute
        t0     = time.monotonic()
        result = self._executor.execute(plan, user_input=user_input, context=context)
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        # 4. Save to short-term memory
        self._last_task_id = self._short_mem.save_task(
            user_input = user_input,
            output     = result.output,
            tools_used = plan.tools,
            model_used = self._router.route(plan.complexity),
        )

        # 5. Show any non-fatal errors from individual steps
        if result.errors and not result.success:
            print(yellow(f"\n  ⚠  Some steps had issues:"))
            for err in result.errors[:3]:
                print(yellow(f"     {err}"))

        return result.output

    def rate_last(self, rating: int) -> None:
        """Store the user's rating for the most recent task."""
        if self._last_task_id and self._short_mem:
            self._short_mem.update_rating(self._last_task_id, rating)
            # Save to long-term memory if it was a good interaction (≥ 4)
            if rating >= 4:
                recent = self._short_mem.get_recent(limit=1)
                if recent:
                    t = recent[0]
                    self._long_mem.save_task_pattern(
                        user_input = t["user_input"],
                        output     = t["output"],
                        tools_used = t["tools_used"],
                        rating     = rating,
                    )

    # ── Built-in commands ─────────────────────────────────────────────────────
    def cmd_status(self) -> None:
        self._load()
        print()
        print(bold("  ARIA System Status"))
        print("  " + "─" * 40)

        # DRY_RUN
        mode = self._dry_run.status()
        print(f"  Mode      : {mode}")

        # Models
        models = self._router.get_all_models()
        print(f"  Local     : {models['local_fast']}")
        print(f"  Medium    : {models['api_medium']}")
        print(f"  Best      : {models['api_best']}")

        # Ollama
        try:
            import ollama as _o
            _o.list()
            print(f"  Ollama    : {green('running')}")
        except Exception:
            print(f"  Ollama    : {red('not running')}  (run: ollama serve)")

        # Claude API key
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if api_key and api_key != "your-key-here":
            print(f"  Claude API: {green('key set')}")
        else:
            print(f"  Claude API: {yellow('key not set')}  (add to .env)")

        # Memory
        stats = self._short_mem.get_stats()
        lt_stats = self._long_mem.collection_stats()
        print(f"  Short-term: {stats['total']} tasks  avg rating {stats['avg_rating']}")
        print(f"  Long-term : {sum(lt_stats.values())} memories  ({dict(lt_stats)})")

        # Tools
        from tools.registry import TOOL_REGISTRY
        print(f"  Tools     : {len(TOOL_REGISTRY)} registered")

        print()

    def cmd_history(self) -> None:
        self._load()
        recent = self._short_mem.get_recent(limit=10)
        if not recent:
            print(dim("  No history yet."))
            return
        print()
        print(bold("  Last 10 interactions:"))
        print("  " + "─" * 60)
        for t in reversed(recent):
            ts      = t["timestamp"][:16]
            rating  = f" [{t['rating']}★]" if t.get("rating") else ""
            tools   = ", ".join(t["tools_used"]) if t["tools_used"] else "—"
            print(f"  {dim(ts)}  {t['user_input'][:50]}{green(rating)}")
            print(f"           {dim('Tools:')} {dim(tools)}")
        print()

    def cmd_toggle_dry(self) -> None:
        env_file = _PROJECT / ".env"
        if not env_file.exists():
            print(red("  .env file not found."))
            return
        content  = env_file.read_text()
        if "DRY_RUN=true" in content:
            content = content.replace("DRY_RUN=true", "DRY_RUN=false")
            print(green("  DRY_RUN → false  (LIVE MODE — real actions enabled)"))
        elif "DRY_RUN=false" in content:
            content = content.replace("DRY_RUN=false", "DRY_RUN=true")
            print(yellow("  DRY_RUN → true  (SAFE MODE — no real actions)"))
        else:
            content += "\nDRY_RUN=true\n"
            print(yellow("  DRY_RUN=true added to .env"))
        env_file.write_text(content)
        # Reload env
        try:
            from dotenv import load_dotenv
            load_dotenv(env_file, override=True)
        except ImportError:
            pass

    # ── Context builder ───────────────────────────────────────────────────────
    def _build_context(self, user_input: str) -> dict:
        """
        Pull relevant memories from short-term and long-term stores
        and return as a context dict for the executor.
        """
        ctx = {}
        try:
            recent = self._short_mem.get_recent(limit=3)
            if recent:
                ctx["recent_tasks"] = self._short_mem.format_as_context(recent)
            similar = self._short_mem.get_similar(user_input, limit=2)
            if similar:
                ctx["similar_tasks"] = self._short_mem.format_as_context(similar)
            lt_ctx = self._long_mem.format_context_block(user_input)
            if lt_ctx:
                ctx["long_term"] = lt_ctx
            prefs = self._long_mem.get_preferences(user_input, top_k=2)
            if prefs:
                ctx["preferences"] = "\n".join(prefs)
        except Exception as exc:
            logger.debug("Context build failed (non-critical): %s", exc)
        return ctx


# ═════════════════════════════════════════════════════════════════════════════
# CLI LOOP
# ═════════════════════════════════════════════════════════════════════════════
def main() -> None:
    print(_BANNER)

    # Check DRY_RUN status on startup
    dry_val = os.environ.get("DRY_RUN", "true").strip().lower()
    if dry_val == "true":
        print(yellow("  ⚠  DRY_RUN=true — no real actions will be taken"))
        print(dim("     Type 'dry' to switch to live mode when ready\n"))
    else:
        print(green("  ✓  LIVE MODE — real actions enabled"))
        print(dim("     Type 'dry' to switch back to safe mode\n"))

    aria = ARIA()

    # Lazy-load on first message to give a faster startup feel
    print(dim("  Type 'help' for commands or ask me anything.\n"))

    # ── Main loop ─────────────────────────────────────────────────────────────
    while True:
        try:
            user_input = input(teal("ARIA ›") + " ").strip()
        except (EOFError, KeyboardInterrupt):
            print(f"\n{dim('  Shutting down...')} {teal('Goodbye!')}\n")
            break

        if not user_input:
            continue

        cmd = user_input.lower()

        # ── Built-in commands ──────────────────────────────────────────────
        if cmd in ("exit", "quit", "bye"):
            print(f"\n{teal('  Goodbye!')} Come back anytime.\n")
            break

        elif cmd == "help":
            print(_HELP_TEXT)
            continue

        elif cmd == "status":
            aria.cmd_status()
            continue

        elif cmd == "history":
            aria.cmd_history()
            continue

        elif cmd == "clear":
            os.system("clear")
            print(_BANNER)
            continue

        elif cmd == "dry":
            aria.cmd_toggle_dry()
            continue

        # ── Task request ───────────────────────────────────────────────────
        print()
        t0 = time.monotonic()

        try:
            response = aria.handle(user_input)
        except PermissionError as exc:
            print(red(f"\n  Security block: {exc}"))
            print(dim("  (This request was blocked by the privacy guard or command whitelist)"))
            print()
            continue
        except KeyboardInterrupt:
            print(yellow("\n  Task cancelled."))
            print()
            continue
        except Exception as exc:
            logger.exception("Unexpected error handling: %r", user_input)
            print(red(f"\n  Unexpected error: {exc}"))
            print(dim("  Check logs/ for details."))
            print()
            continue

        elapsed_s = time.monotonic() - t0

        # ── Print response ─────────────────────────────────────────────────
        print()
        print(bold("  Response:"))
        print("  " + "─" * 60)
        # Indent each line of the response
        for line in response.splitlines():
            print(f"  {line}")
        print()
        print(dim(f"  ({elapsed_s:.1f}s)"))
        print()

        # ── Ask for rating ─────────────────────────────────────────────────
        try:
            rating_input = input(dim("  Rate this response (1–5, Enter to skip): ")).strip()
            if rating_input.isdigit():
                rating = int(rating_input)
                if 1 <= rating <= 5:
                    aria.rate_last(rating)
                    stars = "★" * rating + "☆" * (5 - rating)
                    print(dim(f"  Saved {stars}\n"))
                else:
                    print(dim("  Rating must be 1–5\n"))
            else:
                print()  # blank line for spacing
        except (EOFError, KeyboardInterrupt):
            print()
            continue


# ─── Entry point ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    main()