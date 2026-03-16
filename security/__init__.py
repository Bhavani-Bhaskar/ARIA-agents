"""
ARIA Security Package
=====================
Import from here for clean access to all three security components.

Quick start
-----------
    from security import guard, whitelist, audit

    # Before every API call:
    safe, reason = guard.check_payload(text_to_send)
    if not safe:
        audit.log_security_block("privacy_guard", reason, tool="my_tool")
        raise PermissionError(f"Payload blocked: {reason}")

    # Before every shell command:
    ok, reason = whitelist.check_command(cmd)
    if not ok:
        audit.log_security_block("command_whitelist", reason, tool="run_shell")
        raise PermissionError(f"Command blocked: {reason}")

    # After every tool execution:
    audit.log("my_tool", input_summary, output_summary, model, duration_ms)
"""

from security.privacy_guard     import PrivacyGuard,     guard
from security.command_whitelist  import CommandWhitelist,  whitelist
from security.audit_logger       import AuditLogger,       audit

__all__ = [
    "PrivacyGuard",    "guard",
    "CommandWhitelist","whitelist",
    "AuditLogger",     "audit",
    "before_api_call",
    "before_shell",
    "after_tool",
]


# ─── Convenience wrappers ─────────────────────────────────────────────────────
def before_api_call(payload: str, tool_name: str) -> None:
    """
    Call this immediately before sending *payload* to any external API.
    Raises PermissionError if the payload contains PII or blocked paths.
    Logs the security block automatically.

    Example
    -------
        before_api_call(user_text, tool_name="research_pipeline")
        response = anthropic_client.messages.create(...)
    """
    safe, reason = guard.check_payload(payload)
    if not safe:
        audit.log_security_block(
            check_type="privacy_guard",
            reason=reason,
            tool=tool_name,
        )
        raise PermissionError(f"[PrivacyGuard] Payload blocked for '{tool_name}': {reason}")


def before_shell(cmd: str, tool_name: str = "run_shell") -> None:
    """
    Call this immediately before passing *cmd* to subprocess.
    Raises PermissionError if the command is not whitelisted.
    Logs the rejection automatically.

    Example
    -------
        before_shell("ls -la ~/Documents")
        result = subprocess.run(["ls", "-la", "~/Documents"], ...)
    """
    ok, reason = whitelist.check_command(cmd)
    if not ok:
        audit.log_security_block(
            check_type="command_whitelist",
            reason=reason,
            tool=tool_name,
        )
        raise PermissionError(f"[CommandWhitelist] Command blocked: {reason}")


def after_tool(
    tool: str,
    input_summary: str,
    output_summary: str,
    model: str = "none",
    duration_ms: int = 0,
) -> None:
    """
    Convenience wrapper for audit.log() — call at the end of every tool.

    Example
    -------
        import time
        t0 = time.monotonic()
        result = my_tool(input)
        after_tool("my_tool", str(input)[:80], str(result)[:80],
                   model="qwen2.5", duration_ms=int((time.monotonic()-t0)*1000))
    """
    audit.log(
        tool=tool,
        input_summary=input_summary,
        output_summary=output_summary,
        model=model,
        duration_ms=duration_ms,
    )
