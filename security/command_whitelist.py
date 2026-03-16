"""
ARIA Command Whitelist
======================
Every shell command ARIA tries to run passes through check_command()
before subprocess is called. If the base command is not in
config/allowed_commands.yaml, the call is rejected and logged.

Usage
-----
    from security.command_whitelist import whitelist

    ok, reason = whitelist.check_command("ls -la ~/Documents")
    # → (True, "")

    ok, reason = whitelist.check_command("rm -rf /")
    # → (False, "'rm' is not in the command whitelist")

    # Get full info about an allowed command
    info = whitelist.get_info("git")
    # → {"command": "git", "desc": "Git version control", "risk": "medium", ...}

    # List all allowed commands
    whitelist.list_commands()
"""

from __future__ import annotations

import logging
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import yaml  # pip install pyyaml

# ─── Logging ──────────────────────────────────────────────────────────────────
logger = logging.getLogger("aria.command_whitelist")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [%(levelname)s]  %(name)s  %(message)s",
)

# ─── Paths ────────────────────────────────────────────────────────────────────
_THIS_DIR    = Path(__file__).parent
_PROJECT     = _THIS_DIR.parent
_CONFIG_FILE = _PROJECT / "config" / "allowed_commands.yaml"
_REJECT_LOG  = _PROJECT / "logs" / "command_rejections.log"

# ─── Dangerous argument patterns ──────────────────────────────────────────────
# Even whitelisted commands can be dangerous with certain arguments.
# These are checked AFTER the base command passes the whitelist.
_DANGEROUS_ARGS: list[tuple[str, list[str], str]] = [
    # (base_command, [dangerous_arg_patterns], reason)
    ("git",       ["--upload-pack", "--receive-pack"],    "Remote git operations not allowed"),
    ("curl",      ["-T", "--upload-file", "--data-urlencode"], "curl upload operations blocked"),
    ("wget",      ["--post-data", "--post-file"],          "wget POST operations blocked"),
    ("python3",   ["-c"],                                  "Inline python -c exec is risky; use a file"),
    ("python",    ["-c"],                                  "Inline python -c exec is risky; use a file"),
    ("systemctl", ["start", "stop", "restart", "enable", "disable", "mask"],
                                                           "systemctl write operations require separate approval"),
    ("ip",        ["addr", "link", "route", "rule"],       "ip write operations not allowed (read-only: ip show)"),
    ("env",       [],                                      ""),   # env alone is fine; env VAR=secret CMD is not
    ("nmcli",     ["connection", "modify", "delete", "add"], "nmcli destructive ops blocked"),
]

_DANGEROUS_ARGS_MAP: dict[str, list[tuple[list[str], str]]] = {}
for _cmd, _args, _reason in _DANGEROUS_ARGS:
    if _cmd not in _DANGEROUS_ARGS_MAP:
        _DANGEROUS_ARGS_MAP[_cmd] = []
    if _args:
        _DANGEROUS_ARGS_MAP[_cmd].append((_args, _reason))


# ═════════════════════════════════════════════════════════════════════════════
class CommandWhitelist:
    """
    Loads allowed_commands.yaml and validates every proposed shell command.
    Thread-safe for read operations; reload() must not be called concurrently.
    """

    def __init__(self, config_path: Path = _CONFIG_FILE) -> None:
        self._config_path = config_path
        self._allowed: dict[str, dict] = {}   # base_cmd → entry dict
        self._load()

    # ── Loader ────────────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self._config_path.exists():
            logger.error("allowed_commands.yaml not found at %s", self._config_path)
            return

        with open(self._config_path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)

        entries = raw.get("allowed_commands", [])
        self._allowed = {entry["command"]: entry for entry in entries if "command" in entry}
        logger.info("CommandWhitelist loaded: %d allowed commands", len(self._allowed))

    # ── Public API ────────────────────────────────────────────────────────────
    def check_command(self, cmd: str) -> tuple[bool, str]:
        """
        Validate *cmd* before passing to subprocess.

        Parameters
        ----------
        cmd : str
            The full shell command string, e.g. "ls -la ~/Documents"

        Returns
        -------
        (True,  "")           → command is allowed
        (False, reason_str)   → command rejected; reason explains why
        """
        if not cmd or not cmd.strip():
            return False, "Empty command"

        # Tokenise safely (handles quotes)
        try:
            tokens = shlex.split(cmd.strip())
        except ValueError as exc:
            reason = f"Could not parse command: {exc}"
            self._log_rejection(cmd, reason)
            return False, reason

        if not tokens:
            return False, "Empty command after parsing"

        base = tokens[0]

        # Strip absolute paths: /usr/bin/ls → ls
        if "/" in base:
            base = Path(base).name

        # Check whitelist
        if base not in self._allowed:
            reason = f"'{base}' is not in the command whitelist"
            self._log_rejection(cmd, reason)
            logger.warning("CommandWhitelist REJECTED: %s", reason)
            return False, reason

        # Check dangerous argument combinations
        if base in _DANGEROUS_ARGS_MAP:
            args = tokens[1:]
            for bad_args, reason_tmpl in _DANGEROUS_ARGS_MAP[base]:
                for bad in bad_args:
                    if bad in args:
                        reason = f"Dangerous argument '{bad}' for '{base}': {reason_tmpl}"
                        self._log_rejection(cmd, reason)
                        logger.warning("CommandWhitelist REJECTED (bad arg): %s", reason)
                        return False, reason

        # Extra: block shell metacharacters that could chain commands
        if any(meta in cmd for meta in [" && ", " || ", ";", "|", "`", "$(", "${", " > ", " >> ", " 2>"]):
            reason = "Command contains shell metacharacters (chaining/redirection not allowed)"
            self._log_rejection(cmd, reason)
            logger.warning("CommandWhitelist REJECTED (metacharacter): %s | cmd=%s", reason, cmd[:80])
            return False, reason

        entry = self._allowed[base]
        risk  = entry.get("risk", "low")

        logger.debug("CommandWhitelist ALLOWED [risk=%s]: %s", risk, cmd[:80])
        return True, ""

    def get_info(self, base_command: str) -> Optional[dict]:
        """Return the whitelist entry for *base_command*, or None."""
        return self._allowed.get(base_command)

    def is_allowed(self, base_command: str) -> bool:
        """Quick boolean check — no logging."""
        return base_command in self._allowed

    def list_commands(self, risk_filter: Optional[str] = None) -> list[dict]:
        """
        Return all allowed commands, optionally filtered by risk level.
        risk_filter: 'low' | 'medium' | 'high' | None (all)
        """
        entries = list(self._allowed.values())
        if risk_filter:
            entries = [e for e in entries if e.get("risk") == risk_filter]
        return sorted(entries, key=lambda x: x["command"])

    def reload(self) -> None:
        """Hot-reload the YAML file without restarting ARIA."""
        logger.info("CommandWhitelist: reloading from %s", self._config_path)
        self._load()

    def __len__(self) -> int:
        return len(self._allowed)

    def __repr__(self) -> str:
        return f"CommandWhitelist(config='{self._config_path}', count={len(self._allowed)})"

    # ── Internal ──────────────────────────────────────────────────────────────
    @staticmethod
    def _log_rejection(cmd: str, reason: str) -> None:
        """Append a line to the rejection log file."""
        _REJECT_LOG.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        safe_cmd = cmd[:120].replace("\n", " ")
        with open(_REJECT_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{ts} | REJECTED | reason={reason!r} | cmd={safe_cmd!r}\n")


# ─── Module-level singleton ───────────────────────────────────────────────────
whitelist = CommandWhitelist()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    wl = CommandWhitelist()
    print(repr(wl))
    print(f"Total allowed commands: {len(wl)}\n")

    TEST_CASES: list[tuple[str, bool, str]] = [
        # (command, expected_allowed, description)
        ("ls -la ~/Documents",                      True,  "Safe ls"),
        ("git status",                              True,  "Safe git status"),
        ("python3 aria.py",                         True,  "Safe python3"),
        ("ollama run qwen2.5:7b",                   True,  "Safe ollama"),
        ("scrot /tmp/screen.png",                   True,  "Safe scrot"),
        ("pactl set-sink-volume @DEFAULT_SINK@ 50%",True,  "Safe pactl"),
        ("brightnessctl s 70%",                     True,  "Safe brightnessctl"),
        ("nmcli device wifi list",                  True,  "Safe nmcli list"),
        ("xdotool getactivewindow",                 True,  "Safe xdotool"),
        ("sensors",                                 True,  "Safe sensors"),
        # Rejected
        ("rm -rf /home",                            False, "rm not in whitelist"),
        ("sudo apt install vim",                    False, "sudo not in whitelist"),
        ("dd if=/dev/zero of=/dev/sda",             False, "dd not in whitelist"),
        ("nc -lvnp 4444",                           False, "nc not in whitelist"),
        ("python3 -c 'import os; os.system(\"rm -rf /\")'", False, "python -c blocked"),
        ("ls && rm -rf /",                          False, "Shell chaining blocked"),
        ("cat /etc/passwd | grep root",             False, "Pipe metacharacter blocked"),
        ("git --upload-pack origin",                False, "Dangerous git argument"),
        ("systemctl stop aria",                     False, "systemctl write blocked"),
        ("/usr/bin/rm -rf /",                       False, "Absolute path to rm"),
        ("",                                        False, "Empty command"),
        ("   ",                                     False, "Whitespace-only command"),
    ]

    print(f"{'#':<3} {'Command':<50} {'Expected':<10} {'Got':<10} {'Pass?'}")
    print("─" * 85)
    all_pass = True
    for i, (cmd, expected, desc) in enumerate(TEST_CASES, 1):
        ok, reason = wl.check_command(cmd)
        passed = ok == expected
        all_pass = all_pass and passed
        icon = "✓" if passed else "✗ FAIL"
        cmd_short = (cmd[:47] + "...") if len(cmd) > 50 else cmd
        reason_short = (f"  [{reason[:35]}]") if reason else ""
        print(f"{i:<3} {cmd_short:<50} {str(expected):<10} {str(ok):<10} {icon}{reason_short}")

    print()
    print(f"Medium-risk commands: {[e['command'] for e in wl.list_commands('medium')]}")
    print()
    print(f"Overall: {'ALL PASSED ✓' if all_pass else 'SOME FAILED ✗'}")