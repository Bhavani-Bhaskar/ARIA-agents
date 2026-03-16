"""
ARIA Telegram Guard
===================
Checks every incoming Telegram message against an allowed user ID whitelist
before ARIA processes it.

Why this matters
----------------
Your Telegram bot token will eventually be exposed — in a screenshot, an
accidentally committed .env file, or a demo. Without a user ID check, anyone
who finds the token can fully control your machine. The user ID check is your
last line of defence.

Your numeric Telegram user ID cannot be faked — it is assigned by Telegram
and cannot be changed. So even if someone knows your bot token, they cannot
pretend to be you.

How to find your Telegram user ID
----------------------------------
1. Open Telegram on your phone or desktop
2. Search for @userinfobot
3. Send it any message (e.g. "hi")
4. It replies with your numeric ID, e.g.: Your user ID: 987654321
5. Put that number in config/settings.yaml under telegram.allowed_user_ids

Usage in your bot
-----------------
    from security.telegram_guard import telegram_guard

    # In every MessageHandler — first line, always:
    async def handle_message(update, context):
        if not telegram_guard.is_allowed(update.effective_user.id):
            return   # silent rejection — don't reveal bot exists
        # ... rest of handler

    # Or use the decorator:
    @telegram_guard.require_allowed
    async def handle_message(update, context):
        # only runs if user is allowed
        ...
"""

from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Callable

import yaml  # pip install pyyaml

# ─── Logging ──────────────────────────────────────────────────────────────────
logger = logging.getLogger("aria.telegram_guard")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)s]  %(name)s  %(message)s",
)

# ─── Paths ────────────────────────────────────────────────────────────────────
_THIS_DIR    = Path(__file__).parent
_PROJECT     = _THIS_DIR.parent
_SETTINGS    = _PROJECT / "config" / "settings.yaml"
_REJECT_LOG  = _PROJECT / "logs" / "telegram_rejections.log"


# ═════════════════════════════════════════════════════════════════════════════
class TelegramGuard:
    """
    Loads allowed_user_ids from config/settings.yaml.
    Call is_allowed(user_id) on every incoming Telegram message.
    """

    def __init__(self, settings_path: Path = _SETTINGS) -> None:
        self._settings_path = settings_path
        self._allowed_ids: set[int] = set()
        self._load()

    # ── Loader ────────────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self._settings_path.exists():
            logger.error("settings.yaml not found at %s", self._settings_path)
            return

        with open(self._settings_path, "r", encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)

        raw_ids = cfg.get("telegram", {}).get("allowed_user_ids", [])

        # Filter out placeholder zeros and convert to int
        valid_ids = set()
        for uid in raw_ids:
            try:
                uid_int = int(uid)
                if uid_int > 0:
                    valid_ids.add(uid_int)
                else:
                    logger.warning(
                        "Skipping placeholder Telegram user ID: %s  "
                        "→ Replace 0 in settings.yaml with your real ID",
                        uid,
                    )
            except (ValueError, TypeError):
                logger.warning("Invalid Telegram user ID in settings.yaml: %r", uid)

        self._allowed_ids = valid_ids

        if not self._allowed_ids:
            logger.warning(
                "TelegramGuard: no valid user IDs loaded. "
                "ALL Telegram messages will be rejected. "
                "Set telegram.allowed_user_ids in config/settings.yaml."
            )
        else:
            logger.info(
                "TelegramGuard loaded: %d allowed user ID(s)",
                len(self._allowed_ids),
            )

    # ── Public API ────────────────────────────────────────────────────────────
    def is_allowed(self, user_id: int | str) -> bool:
        """
        Return True if *user_id* is in the whitelist.

        Parameters
        ----------
        user_id : int or str
            The Telegram user ID from update.effective_user.id

        Returns
        -------
        bool
            True  → user is allowed, process the message
            False → user is NOT allowed, ignore the message silently
        """
        try:
            uid = int(user_id)
        except (ValueError, TypeError):
            logger.warning("TelegramGuard: invalid user_id type: %r", user_id)
            return False

        allowed = uid in self._allowed_ids

        if not allowed:
            self._log_rejection(uid)
            logger.warning(
                "TelegramGuard: REJECTED user_id=%d (not in whitelist)", uid
            )

        return allowed

    def require_allowed(self, handler_func: Callable) -> Callable:
        """
        Decorator for python-telegram-bot handlers.
        Silently ignores messages from non-whitelisted users.

        Usage
        -----
            @telegram_guard.require_allowed
            async def handle_message(update, context):
                await update.message.reply_text("Hello!")
        """
        @functools.wraps(handler_func)
        async def wrapper(update, context, *args, **kwargs):
            user_id = update.effective_user.id if update.effective_user else None
            if user_id is None or not self.is_allowed(user_id):
                # Silent rejection — don't reveal bot exists to strangers
                return
            return await handler_func(update, context, *args, **kwargs)
        return wrapper

    def add_user(self, user_id: int) -> None:
        """
        Temporarily add a user ID at runtime (not persisted to YAML).
        To make permanent, edit config/settings.yaml and call reload().
        """
        self._allowed_ids.add(int(user_id))
        logger.info("TelegramGuard: temporarily added user_id=%d", user_id)

    def reload(self) -> None:
        """Hot-reload allowed IDs from settings.yaml without restarting ARIA."""
        logger.info("TelegramGuard: reloading from %s", self._settings_path)
        self._load()

    @property
    def allowed_count(self) -> int:
        return len(self._allowed_ids)

    def __repr__(self) -> str:
        return (
            f"TelegramGuard(settings='{self._settings_path}', "
            f"allowed_ids={len(self._allowed_ids)})"
        )

    # ── Internal ──────────────────────────────────────────────────────────────
    @staticmethod
    def _log_rejection(user_id: int) -> None:
        """Write one line to the rejection log."""
        _REJECT_LOG.parent.mkdir(parents=True, exist_ok=True)
        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with open(_REJECT_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{ts} | REJECTED | user_id={user_id}\n")


# ─── Module-level singleton ───────────────────────────────────────────────────
telegram_guard = TelegramGuard()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(_PROJECT))

    g = TelegramGuard()
    print(repr(g))
    print()

    # Read the actual IDs from settings
    with open(_SETTINGS) as fh:
        cfg = yaml.safe_load(fh)
    raw_ids = cfg.get("telegram", {}).get("allowed_user_ids", [])
    print(f"Raw IDs in settings.yaml: {raw_ids}")
    print()

    # Test with a fake allowed ID (add one temporarily for testing)
    FAKE_ALLOWED_ID = 123456789
    FAKE_BLOCKED_ID = 999999999

    g.add_user(FAKE_ALLOWED_ID)

    tests = [
        (FAKE_ALLOWED_ID, True,  "Allowed user"),
        (FAKE_BLOCKED_ID, False, "Unknown user (should be rejected)"),
        (0,               False, "Zero ID"),
        ("abc",           False, "Non-numeric ID"),
    ]

    print(f"{'#':<3} {'User ID':<15} {'Expected':<10} {'Got':<10} {'Pass?'}")
    print("─" * 50)
    all_pass = True
    for i, (uid, expected, desc) in enumerate(tests, 1):
        result = g.is_allowed(uid)
        passed = result == expected
        all_pass = all_pass and passed
        icon = "✓" if passed else "✗ FAIL"
        print(f"{i:<3} {str(uid):<15} {str(expected):<10} {str(result):<10} {icon}  {desc}")

    print()
    print("Decorator demo:")
    print("  @telegram_guard.require_allowed")
    print("  async def handle(update, context): ...")
    print("  → Only executes if update.effective_user.id is in whitelist")

    print()
    print(f"Overall: {'ALL PASSED ✓' if all_pass else 'SOME FAILED ✗'}")
    print()
    print("NEXT STEP: Edit config/settings.yaml")
    print("  telegram:")
    print("    allowed_user_ids:")
    print("      - 0    ← replace with your actual Telegram user ID")
    print()
    print("Get your ID by messaging @userinfobot on Telegram.")