"""
ARIA Security Tests
===================
Run with:   python3 tests/test_security.py
Or pytest:  pytest tests/test_security.py -v

Tests cover:
  - PrivacyGuard: all Indian PII patterns, path blocking, sanitize, scan_dict
  - CommandWhitelist: allowed commands, rejected commands, dangerous args, metacharacters
  - AuditLogger: log(), log_error(), log_security_block(), get_recent(), get_tool_stats()
  - Integration: before_api_call(), before_shell(), after_tool()
"""

import sys
import json
import tempfile
import time
from pathlib import Path

# Add project root to path so imports work
sys.path.insert(0, str(Path(__file__).parent.parent))

from security.privacy_guard    import PrivacyGuard
from security.command_whitelist import CommandWhitelist
from security.audit_logger     import AuditLogger

# ─── Helpers ──────────────────────────────────────────────────────────────────
_PASS = 0
_FAIL = 0

def check(desc: str, actual: bool, expected: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    if actual == expected:
        _PASS += 1
        print(f"  ✓  {desc}")
    else:
        _FAIL += 1
        print(f"  ✗  FAIL: {desc}")
        if detail:
            print(f"          got={actual!r}, expected={expected!r}  ({detail})")


def section(title: str) -> None:
    print(f"\n{'═'*60}")
    print(f"  {title}")
    print(f"{'═'*60}")


# ═════════════════════════════════════════════════════════════════════════════
# PRIVACY GUARD TESTS
# ═════════════════════════════════════════════════════════════════════════════
def test_privacy_guard() -> None:
    section("PrivacyGuard — PII Detection")
    g = PrivacyGuard()

    # ── Indian Government IDs ─────────────────────────────────────────────────
    safe, _ = g.check_payload("My Aadhaar is 2345 6789 0123")
    check("Aadhaar spaced (XXXX XXXX XXXX) → blocked", safe, False)

    safe, _ = g.check_payload("Aadhaar: 234567890123")
    check("Aadhaar plain 12-digit → blocked", safe, False)

    safe, _ = g.check_payload("PAN is ABCDE1234F")
    check("PAN card (ABCDE1234F) → blocked", safe, False)

    safe, _ = g.check_payload("Voter ID: ABC1234567")
    check("Voter ID (ABC1234567) → blocked", safe, False)

    safe, _ = g.check_payload("Passport: A1234567")
    check("Indian passport number → blocked", safe, False)

    safe, _ = g.check_payload("GSTIN: 27AAPFU0939F1ZV")
    check("GSTIN → blocked", safe, False)

    # ── Financial ─────────────────────────────────────────────────────────────
    safe, _ = g.check_payload("card 4111111111111111")
    check("Visa card plain → blocked", safe, False)

    safe, _ = g.check_payload("card 4111-1111-1111-1111")
    check("Card with dashes → blocked", safe, False)

    safe, _ = g.check_payload("IFSC SBIN0001234")
    check("IFSC code → blocked", safe, False)

    safe, _ = g.check_payload("pay to user@oksbi now")
    check("UPI ID → blocked", safe, False)

    # ── Phone Numbers ─────────────────────────────────────────────────────────
    safe, _ = g.check_payload("Call me on 9876543210")
    check("Indian mobile 10-digit → blocked", safe, False)

    safe, _ = g.check_payload("WhatsApp: +91 9123456789")
    check("Mobile with +91 → blocked", safe, False)

    # ── Credentials ───────────────────────────────────────────────────────────
    safe, _ = g.check_payload("key = sk-ant-api03-abcdefghijklmnopqrstuvwxyz12345")
    check("Anthropic API key → blocked", safe, False)

    safe, _ = g.check_payload("Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.SflKxwRJSMeKKF2QT4")
    check("JWT token → blocked", safe, False)

    safe, _ = g.check_payload("password=supersecret123")
    check("password= env variable → blocked", safe, False)

    # ── Clean text ────────────────────────────────────────────────────────────
    safe, _ = g.check_payload("The weather in Bhimavaram is 32 degrees Celsius today")
    check("Clean weather text → safe", safe, True)

    safe, _ = g.check_payload("def add(a, b):\n    return a + b")
    check("Python code snippet → safe", safe, True)

    safe, _ = g.check_payload("I scored 98 marks in chemistry out of 100")
    check("Score without phone pattern → safe", safe, True)

    safe, _ = g.check_payload("")
    check("Empty string → safe", safe, True)

    # ── Path blocking ─────────────────────────────────────────────────────────
    section("PrivacyGuard — Path Blocking")
    safe, reason = g.check_file_path("~/Documents/private/secret.txt")
    check("Blocked folder path → rejected", safe, False)
    check("Reason mentions 'blocked folder'", "blocked folder" in reason.lower(), True)

    safe, _ = g.check_file_path("~/Documents/notes.md")
    check("Normal notes path → safe", safe, True)

    safe, _ = g.check_file_path("~/.ssh/id_rsa")
    check(".ssh path → blocked", safe, False)

    # ── Sanitize ──────────────────────────────────────────────────────────────
    section("PrivacyGuard — Sanitize")
    dirty = "Call Rahul on 9876543210, PAN is ABCDE1234F"
    clean = g.sanitize(dirty)
    check("sanitize() removes phone number", "9876543210" not in clean, True)
    check("sanitize() removes PAN", "ABCDE1234F" not in clean, True)
    check("sanitize() keeps non-PII text", "Call Rahul on" in clean, True)
    check("sanitize() adds REDACTED placeholder", "REDACTED" in clean, True)

    # ── scan_dict ─────────────────────────────────────────────────────────────
    section("PrivacyGuard — scan_dict")
    safe, _ = g.scan_dict({"query": "Python best practices", "limit": "10"})
    check("Clean dict → safe", safe, True)

    safe, reason = g.scan_dict({"user": "Rahul", "phone": "9876543210"})
    check("Dict with phone → blocked", safe, False)
    check("scan_dict reason mentions key name", "phone" in reason, True)


# ═════════════════════════════════════════════════════════════════════════════
# COMMAND WHITELIST TESTS
# ═════════════════════════════════════════════════════════════════════════════
def test_command_whitelist() -> None:
    section("CommandWhitelist — Allowed Commands")
    wl = CommandWhitelist()

    allowed_cases = [
        ("ls -la ~/Documents",             "ls with args"),
        ("git status",                      "git status"),
        ("git log --oneline -10",           "git log"),
        ("python3 aria.py",                 "python3"),
        ("pip install requests",            "pip"),
        ("ollama run qwen2.5:7b",           "ollama"),
        ("scrot /tmp/screen.png",           "scrot"),
        ("pactl set-sink-volume @DEFAULT_SINK@ 60%", "pactl"),
        ("brightnessctl s 70%",             "brightnessctl"),
        ("xdotool getactivewindow",         "xdotool"),
        ("sensors",                         "sensors"),
        ("notify-send 'Hello'",             "notify-send"),
        ("nmcli device wifi list",          "nmcli list"),
        ("systemctl status ollama",         "systemctl status"),
        ("find ~/Documents -name '*.pdf'",  "find"),
        ("grep -r 'ARIA' .",               "grep"),
        ("du -sh ~/Documents",             "du"),
    ]
    for cmd, desc in allowed_cases:
        ok, _ = wl.check_command(cmd)
        check(f"Allowed: {desc}", ok, True)

    section("CommandWhitelist — Rejected Commands")

    rejected_cases = [
        ("rm -rf /home",                    "rm not whitelisted"),
        ("sudo apt install vim",            "sudo not whitelisted"),
        ("dd if=/dev/zero of=/dev/sda",     "dd not whitelisted"),
        ("nc -lvnp 4444",                   "nc not whitelisted"),
        ("ssh user@remote.server.com",      "ssh not whitelisted"),
        ("",                                "empty command"),
        ("   ",                             "whitespace only"),
        ("/usr/bin/rm -rf /",               "absolute path to rm"),
        ("shred -u secret.txt",             "shred not whitelisted"),
    ]
    for cmd, desc in rejected_cases:
        ok, _ = wl.check_command(cmd)
        check(f"Rejected: {desc}", ok, False)

    section("CommandWhitelist — Dangerous Arguments")

    dangerous_cases = [
        ("python3 -c 'import os; os.system(\"id\")'", "python3 -c exec"),
        ("git --upload-pack origin",                   "git upload-pack"),
        ("systemctl stop aria",                        "systemctl stop"),
        ("systemctl restart nginx",                    "systemctl restart"),
    ]
    for cmd, desc in dangerous_cases:
        ok, _ = wl.check_command(cmd)
        check(f"Dangerous arg blocked: {desc}", ok, False)

    section("CommandWhitelist — Shell Metacharacter Blocking")

    meta_cases = [
        ("ls && rm -rf /",                     "double ampersand"),
        ("cat /etc/passwd | grep root",        "pipe"),
        ("echo test; rm -rf /",               "semicolon"),
        ("ls > /tmp/out.txt",                 "output redirect"),
        ("cmd `whoami`",                      "backtick"),
        ("echo $(cat /etc/passwd)",           "command substitution"),
    ]
    for cmd, desc in meta_cases:
        ok, _ = wl.check_command(cmd)
        check(f"Metacharacter blocked: {desc}", ok, False)

    section("CommandWhitelist — Utilities")
    info = wl.get_info("git")
    check("get_info('git') returns dict", isinstance(info, dict), True)
    check("get_info('git') has 'desc' field", "desc" in (info or {}), True)

    check("is_allowed('ls') → True",  wl.is_allowed("ls"),  True)
    check("is_allowed('rm') → False", wl.is_allowed("rm"),  False)

    medium_cmds = [e["command"] for e in wl.list_commands("medium")]
    check("list_commands('medium') returns python3", "python3" in medium_cmds, True)


# ═════════════════════════════════════════════════════════════════════════════
# AUDIT LOGGER TESTS
# ═════════════════════════════════════════════════════════════════════════════
def test_audit_logger() -> None:
    section("AuditLogger — Basic Logging")

    with tempfile.TemporaryDirectory() as tmpdir:
        audit_path = Path(tmpdir) / "audit.jsonl"
        error_path = Path(tmpdir) / "errors.jsonl"
        a = AuditLogger(audit_path, error_path)

        # log() writes a tool_call entry
        a.log("search_web", "python async", "8 results", "none", 1200)
        entries = a.get_recent()
        check("log() creates one entry", len(entries), 1)
        check("entry has event=tool_call", entries[0].get("event"), "tool_call")
        check("entry has correct tool",    entries[0].get("tool"),  "search_web")
        check("entry has duration_ms",     entries[0].get("duration_ms"), 1200)
        check("entry has model",           entries[0].get("model"), "none")

        # log_error() writes to both files
        a.log_error("send_email", "401 Unauthorized", "send summary")
        check("log_error() visible in audit",  len(a.get_recent()), 2)
        check("log_error() visible in errors", len(a.get_errors()), 1)
        check("error entry has event=tool_error",
              a.get_errors()[0].get("event"), "tool_error")

        section("AuditLogger — Security Blocks")
        a.log_security_block("privacy_guard", "Aadhaar detected", "research_pipeline")
        blocks = a.get_security_blocks()
        check("log_security_block() creates entry",    len(blocks),                  1)
        check("block has correct check_type",          blocks[0].get("check_type"),  "privacy_guard")
        check("block has reason",                      "Aadhaar" in blocks[0].get("reason", ""), True)

        section("AuditLogger — Tool Stats")
        a.log("draft_text", "LinkedIn post", "280-word draft", "qwen2.5", 14000)
        a.log("draft_text", "tweet draft",   "140-char tweet",  "qwen2.5", 8000)
        a.log_error("draft_text", "timeout after 120s")

        stats = a.get_tool_stats()
        check("stats contains search_web",             "search_web" in stats, True)
        check("stats contains draft_text",             "draft_text" in stats, True)
        check("draft_text call count = 2",             stats["draft_text"]["calls"], 2)
        check("draft_text error count = 1",            stats["draft_text"]["errors"], 1)
        check("draft_text avg_duration_ms = 11000",    stats["draft_text"]["avg_duration_ms"], 11000)

        section("AuditLogger — Truncation")
        long_text = "x" * 500
        a.log("long_tool", long_text, long_text, "none", 0)
        last = a.get_recent(1)[0]
        check("input_summary truncated to ≤303 chars",
              len(last.get("input_summary", "")) <= 303, True)

        section("AuditLogger — Lifecycle")
        a.log_lifecycle("startup", "ARIA v1.0.0")
        a.log_lifecycle("shutdown", "user requested")
        lifecycle = [e for e in a.get_recent() if "lifecycle" in e.get("event","")]
        check("lifecycle events logged", len(lifecycle) >= 2, True)


# ═════════════════════════════════════════════════════════════════════════════
# INTEGRATION: security package
# ═════════════════════════════════════════════════════════════════════════════
def test_integration() -> None:
    section("Integration — security package wrappers")
    from security import before_api_call, before_shell, after_tool

    # before_api_call raises on PII
    raised = False
    try:
        before_api_call("My Aadhaar is 2345 6789 0123", "test_tool")
    except PermissionError:
        raised = True
    check("before_api_call() raises PermissionError on PII", raised, True)

    # before_api_call passes on clean text
    raised = False
    try:
        before_api_call("The weather is sunny today", "test_tool")
    except PermissionError:
        raised = True
    check("before_api_call() passes on clean text", raised, False)

    # before_shell raises on rejected command
    raised = False
    try:
        before_shell("rm -rf /home", "run_shell")
    except PermissionError:
        raised = True
    check("before_shell() raises PermissionError on disallowed command", raised, True)

    # before_shell passes on allowed command
    raised = False
    try:
        before_shell("ls -la ~/Documents", "run_shell")
    except PermissionError:
        raised = True
    check("before_shell() passes on allowed command", raised, False)

    # after_tool writes audit entry
    after_tool("integration_test", "test input", "test output", "none", 42)
    from security.audit_logger import audit
    recent = audit.get_recent(5)
    found = any(e.get("tool") == "integration_test" for e in recent)
    check("after_tool() writes to audit log", found, True)


# ═════════════════════════════════════════════════════════════════════════════
# RUNNER
# ═════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    print("\n" + "═" * 60)
    print("  ARIA Security Test Suite")
    print("═" * 60)

    test_privacy_guard()
    test_command_whitelist()
    test_audit_logger()
    test_integration()

    print("\n" + "═" * 60)
    total = _PASS + _FAIL
    print(f"  Results: {_PASS}/{total} passed", end="")
    if _FAIL == 0:
        print("  ✓  ALL PASSED")
    else:
        print(f"  ✗  {_FAIL} FAILED")
    print("═" * 60)
    sys.exit(0 if _FAIL == 0 else 1)