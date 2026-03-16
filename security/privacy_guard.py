"""
ARIA Privacy Guard
==================
Scans every outgoing payload (text sent to any API or external service)
for Indian PII, credential leaks, and blocked file paths.

Usage
-----
    from security.privacy_guard import PrivacyGuard

    guard = PrivacyGuard()

    safe, reason = guard.check_payload("my phone is 9876543210")
    # → (False, "Indian mobile number (10 digits, starting 6-9)")

    clean = guard.sanitize(text)
    # → replaces PII with [REDACTED_<TYPE>] placeholders

Public API
----------
    check_payload(text)          → (bool, str)   True = safe to send
    sanitize(text)               → str           replaces PII in-place
    check_file_path(path)        → (bool, str)   True = path is safe
    scan_dict(data)              → (bool, str)   recursive check on dicts
"""

from __future__ import annotations

import os
import re
import logging
from pathlib import Path
from typing import Any

import yaml  # pip install pyyaml

# ─── Logging ──────────────────────────────────────────────────────────────────
logger = logging.getLogger("aria.privacy_guard")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)s]  %(name)s  %(message)s",
)

# ─── Paths ────────────────────────────────────────────────────────────────────
_THIS_DIR   = Path(__file__).parent          # aria-agents/security/
_PROJECT    = _THIS_DIR.parent               # aria-agents/
_RULES_FILE = _PROJECT / "config" / "privacy_rules.yaml"
_BLOCK_LOG  = _PROJECT / "logs" / "privacy_blocks.log"

# ─── Helpers ──────────────────────────────────────────────────────────────────
def _expand(path_str: str) -> str:
    """Expand ~ and env vars in a path string."""
    return os.path.expandvars(os.path.expanduser(path_str))


def _log_block(reason: str, snippet: str) -> None:
    """Append a one-line entry to the privacy blocks log."""
    _BLOCK_LOG.parent.mkdir(parents=True, exist_ok=True)
    from datetime import datetime, timezone
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    safe_snippet = snippet[:80].replace("\n", " ")
    with open(_BLOCK_LOG, "a", encoding="utf-8") as fh:
        fh.write(f"{ts} | BLOCKED | {reason} | snippet: {safe_snippet!r}\n")


# ═════════════════════════════════════════════════════════════════════════════
class PrivacyGuard:
    """
    Loads rules from config/privacy_rules.yaml once.
    Call check_payload(text) before every outgoing API request.
    """

    def __init__(self, rules_path: Path = _RULES_FILE) -> None:
        self._rules_path = rules_path
        self._blocked_folders: list[str] = []
        self._patterns: list[dict] = []   # [{name, regex, description}, ...]
        self._load_rules()

    # ── Loader ────────────────────────────────────────────────────────────────
    def _load_rules(self) -> None:
        if not self._rules_path.exists():
            logger.error("privacy_rules.yaml not found at %s", self._rules_path)
            return

        with open(self._rules_path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)

        # Expand blocked folder paths
        self._blocked_folders = [
            _expand(p) for p in raw.get("blocked_folders", [])
        ]

        # Compile regex patterns
        self._patterns = []
        for name, cfg in raw.get("blocked_patterns", {}).items():
            if not cfg.get("enabled", True):
                continue  # skip disabled patterns
            flags = re.IGNORECASE if "IGNORECASE" in cfg.get("flags", "") else 0
            try:
                compiled = re.compile(cfg["pattern"], flags)
                self._patterns.append({
                    "name":        name,
                    "regex":       compiled,
                    "description": cfg.get("description", name),
                })
            except re.error as exc:
                logger.warning("Bad regex for pattern '%s': %s", name, exc)

        logger.info(
            "PrivacyGuard loaded: %d blocked folders, %d active patterns",
            len(self._blocked_folders),
            len(self._patterns),
        )

    # ── Public API ────────────────────────────────────────────────────────────
    def check_payload(self, text: str) -> tuple[bool, str]:
        """
        Scan *text* for PII and blocked file paths.

        Returns
        -------
        (True,  "")            → safe to send
        (False, reason_str)    → blocked; reason explains what was found
        """
        if not isinstance(text, str):
            text = str(text)

        # 1. Path check
        safe, reason = self._check_paths_in_text(text)
        if not safe:
            _log_block(reason, text)
            return False, reason

        # 2. PII regex check
        for pat in self._patterns:
            if pat["regex"].search(text):
                reason = pat["description"]
                _log_block(reason, text)
                logger.warning("PrivacyGuard BLOCKED: %s", reason)
                return False, f"Sensitive data detected — {reason}"

        return True, ""

    def check_file_path(self, path: str | Path) -> tuple[bool, str]:
        """
        Returns (False, reason) if *path* lives inside a blocked folder.
        Call this before reading any file and including its path in a prompt.
        """
        resolved = str(Path(_expand(str(path))).resolve())
        for folder in self._blocked_folders:
            folder_resolved = str(Path(folder).resolve())
            if resolved.startswith(folder_resolved):
                reason = f"Path is inside blocked folder: {folder}"
                _log_block(reason, resolved)
                logger.warning("PrivacyGuard blocked path: %s", resolved)
                return False, reason
        return True, ""

    def sanitize(self, text: str) -> str:
        """
        Replace all detected PII in *text* with [REDACTED_<TYPE>] placeholders.
        Use this when you must send a payload but want to strip secrets first.

        Note: sanitize() does NOT strip blocked folder paths — those should
        cause the whole task to be aborted, not just sanitised.
        """
        result = text
        for pat in self._patterns:
            result = pat["regex"].sub(
                f"[REDACTED_{pat['name'].upper()}]", result
            )
        return result

    def scan_dict(self, data: dict[str, Any]) -> tuple[bool, str]:
        """
        Recursively scan every string value in *data* (e.g. a JSON payload).
        Returns (False, reason) on the first violation found.
        """
        for key, value in data.items():
            if isinstance(value, str):
                safe, reason = self.check_payload(value)
                if not safe:
                    return False, f"Key '{key}': {reason}"
            elif isinstance(value, dict):
                safe, reason = self.scan_dict(value)
                if not safe:
                    return False, reason
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        safe, reason = self.check_payload(item)
                        if not safe:
                            return False, reason
        return True, ""

    def reload(self) -> None:
        """Hot-reload rules without restarting ARIA."""
        logger.info("PrivacyGuard: reloading rules from %s", self._rules_path)
        self._load_rules()

    # ── Internal ──────────────────────────────────────────────────────────────
    def _check_paths_in_text(self, text: str) -> tuple[bool, str]:
        """
        Detect if any blocked folder path appears literally in the text.
        Also expands ~ references embedded in the text.
        """
        for folder in self._blocked_folders:
            folder_resolved = str(Path(folder).resolve())
            # Check both the original (with ~) and the resolved absolute form
            if folder in text or folder_resolved in text:
                reason = f"Blocked folder path found in payload: {folder}"
                return False, reason
        return True, ""

    # ── String repr ───────────────────────────────────────────────────────────
    def __repr__(self) -> str:
        return (
            f"PrivacyGuard(rules='{self._rules_path}', "
            f"folders={len(self._blocked_folders)}, "
            f"patterns={len(self._patterns)})"
        )


# ─── Module-level singleton ───────────────────────────────────────────────────
# Import and use directly:   from security.privacy_guard import guard
# Or create your own instance for testing.
guard = PrivacyGuard()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import json

    g = PrivacyGuard()
    print(repr(g))
    print()

    TEST_CASES: list[tuple[str, str, bool]] = [
        # (description, text, expected_safe)
        ("Aadhaar (spaced)",           "My ID is 2345 6789 0123",                         False),
        ("Aadhaar (plain)",            "Aadhaar: 234567890123",                            False),
        ("PAN card",                   "PAN: ABCDE1234F",                                  False),
        ("Indian mobile",              "Call me on 9876543210",                            False),
        ("Indian mobile +91",          "WhatsApp: +91 9123456789",                         False),
        ("Credit card (plain)",        "card 4111111111111111",                            False),
        ("Credit card (spaced)",       "card 4111-1111-1111-1111",                        False),
        ("Anthropic API key",          "key = sk-ant-api03-abcdefghijklmnopqrstuvwxyz",   False),
        ("IFSC code",                  "SBIN0001234 branch",                               False),
        ("UPI ID",                     "pay to user@oksbi",                                False),
        ("GSTIN",                      "GSTIN: 27AAPFU0939F1ZV",                          False),
        ("JWT token",                  "Bearer eyJhbGc.eyJzdWI.SflKxwRJs",               False),
        ("Blocked folder path",        "reading /home/user/.ssh/id_rsa",                  False),
        ("Clean text (safe)",          "The weather in Bhimavaram is 32 degrees",          True),
        ("Code snippet (safe)",        "def add(a, b): return a + b",                     True),
        ("Number in context (safe)",   "I scored 9876543 in a quiz",                      False),  # triggers mobile
    ]

    print(f"{'#':<3} {'Description':<35} {'Safe?':<8} {'Expected':<10} {'Pass?'}")
    print("─" * 75)
    all_pass = True
    for i, (desc, text, expected) in enumerate(TEST_CASES, 1):
        safe, reason = g.check_payload(text)
        passed = safe == expected
        all_pass = all_pass and passed
        icon = "✓" if passed else "✗ FAIL"
        reason_short = reason[:40] if reason else "—"
        print(f"{i:<3} {desc:<35} {str(safe):<8} {str(expected):<10} {icon}  {reason_short}")

    print()
    print("Sanitize demo:")
    dirty = "Call Rahul on 9876543210, PAN is ABCDE1234F, card 4111-1111-1111-1111"
    print(f"  Input:  {dirty}")
    print(f"  Output: {g.sanitize(dirty)}")

    print()
    print("File path check demo:")
    for p in ["~/Documents/private/secret.txt", "~/Documents/notes.txt"]:
        safe, reason = g.check_file_path(p)
        print(f"  {p!r:<45} → safe={safe}  {reason}")

    print()
    print(f"Overall: {'ALL PASSED ✓' if all_pass else 'SOME FAILED ✗'}")