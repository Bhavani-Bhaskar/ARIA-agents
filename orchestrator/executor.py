"""
ARIA Executor  (v2 — params-aware)
===================================
Key change: tools now receive extracted params via context["params"],
not the raw user sentence. This is what fixes "create file named imptext".

  Before: write_file("create me a text file in documents named imptext") → FAIL
  After:  write_file(user_input, context={"params":{"path":"~/Documents/imptext.txt","content":""}}) → WORKS
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("aria.executor")


@dataclass
class StepResult:
    tool:        str
    success:     bool
    output:      Any  = None
    error:       str  = ""
    duration_ms: int  = 0

    def __str__(self) -> str:
        if self.success:
            preview = str(self.output)[:80] if self.output else "(no output)"
            return f"  ✓ {self.tool} ({self.duration_ms}ms) → {preview}"
        return f"  ✗ {self.tool} ({self.duration_ms}ms) ERROR: {self.error}"


@dataclass
class ExecutionResult:
    output:    str              = ""
    success:   bool             = False
    steps_ran: list[StepResult] = field(default_factory=list)
    errors:    list[str]        = field(default_factory=list)
    total_ms:  int              = 0

    @property
    def step_count(self) -> int:
        return len(self.steps_ran)

    @property
    def error_count(self) -> int:
        return len(self.errors)

    def summary(self) -> str:
        lines = [f"Execution: {self.step_count} steps, {self.error_count} errors, {self.total_ms}ms"]
        for s in self.steps_ran:
            lines.append(str(s))
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.output or "(no output)"


class Executor:

    def execute(self, plan, user_input: str = "", context: dict = None) -> ExecutionResult:
        """
        Execute tools from plan.
        plan.params (extracted by IntentParser) is injected into context
        so tools use structured values, not the raw user sentence.
        """
        context = dict(context or {})
        result  = ExecutionResult()
        t_total = time.monotonic()

        if not plan or not plan.tools:
            result.output  = "No tools to execute."
            result.success = False
            return result

        # Inject params from IntentParser into context
        if hasattr(plan, "params") and plan.params:
            context["params"] = plan.params

        try:
            from tools.registry import TOOL_REGISTRY
        except ImportError as exc:
            result.output  = f"Tool registry not available: {exc}"
            result.success = False
            return result

        current_input = user_input

        for i, tool_name in enumerate(plan.tools):
            step = self._run_step(
                tool_name=tool_name,
                current_input=current_input,
                context=context,
                tool_registry=TOOL_REGISTRY,
            )
            result.steps_ran.append(step)

            if step.success and step.output is not None:
                current_input = self._to_input(step.output)
                # After first step in a chain, clear params — use chained output
                if i == 0 and len(plan.tools) > 1:
                    context = {k: v for k, v in context.items() if k != "params"}
            else:
                result.errors.append(f"Step {i+1} ({tool_name}): {step.error}")
                logger.warning("Step %d '%s' failed: %s", i + 1, tool_name, step.error)

        successful = [s for s in result.steps_ran if s.success and s.output]
        if successful:
            result.output  = self._to_string(successful[-1].output)
            result.success = True
        else:
            result.output  = self._error_msg(result.errors, user_input)
            result.success = False

        result.total_ms = int((time.monotonic() - t_total) * 1000)
        logger.info("Executor: %d steps, %d errors, %dms, success=%s",
                    result.step_count, result.error_count, result.total_ms, result.success)
        return result

    def _run_step(self, tool_name, current_input, context, tool_registry):
        t0 = time.monotonic()
        if tool_name not in tool_registry:
            return StepResult(tool=tool_name, success=False,
                              error=f"Tool '{tool_name}' not found in registry")
        tool_fn = tool_registry[tool_name]
        try:
            import inspect
            kwargs = {}
            if "context" in inspect.signature(tool_fn).parameters:
                kwargs["context"] = context
            output      = tool_fn(current_input, **kwargs)
            duration_ms = int((time.monotonic() - t0) * 1000)
            logger.debug("Step '%s' OK (%dms)", tool_name, duration_ms)
            return StepResult(tool=tool_name, success=True, output=output, duration_ms=duration_ms)
        except PermissionError as exc:
            return StepResult(tool=tool_name, success=False,
                              error=f"Security block: {exc}",
                              duration_ms=int((time.monotonic()-t0)*1000))
        except Exception as exc:
            logger.error("Tool '%s' raised %s: %s", tool_name, type(exc).__name__, exc)
            return StepResult(tool=tool_name, success=False,
                              error=f"{type(exc).__name__}: {exc}",
                              duration_ms=int((time.monotonic()-t0)*1000))

    @staticmethod
    def _to_input(output: Any) -> str:
        if output is None: return ""
        if isinstance(output, str): return output
        if isinstance(output, list):
            if all(isinstance(x, str) for x in output): return "\n".join(output)
        import json
        return json.dumps(output, ensure_ascii=False, indent=2)

    @staticmethod
    def _to_string(output: Any) -> str:
        if output is None: return ""
        if isinstance(output, str): return output.strip()
        import json
        if isinstance(output, (list, dict)):
            return json.dumps(output, ensure_ascii=False, indent=2)
        return str(output).strip()

    @staticmethod
    def _error_msg(errors: list, user_input: str) -> str:
        if not errors:
            return f"Could not process: {user_input}"
        return ("I ran into issues:\n" +
                "\n".join(f"  • {e}" for e in errors) +
                "\n\nIf Ollama is not running: ollama serve")

    def __repr__(self) -> str:
        return "Executor(v2)"


executor = Executor()