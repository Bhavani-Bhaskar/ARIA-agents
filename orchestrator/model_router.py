"""
ARIA Model Router
=================
Picks the cheapest model that can handle a given task complexity.
Complexity is scored 1–5 by the Planner before routing.

Routing table
-------------
  1–2  →  qwen2.5:7b-instruct-q4_K_M   (free, local, ~10–20 tok/s on CPU)
  3    →  claude-haiku-4-5              (cheap API, ~₹0.01/call)
  4–5  →  claude-sonnet-4-5            (best quality, ~₹0.10/call)

Usage
-----
    from orchestrator.model_router import router

    model = router.route(complexity=2)
    # → "qwen2.5:7b-instruct-q4_K_M"

    model = router.route(complexity=4)
    # → "claude-sonnet-4-5"

    # Route by task description (planner scores internally)
    model = router.route_by_description("fix this Python error")
    # → "claude-sonnet-4-5"
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

import yaml  # pip install pyyaml

logger = logging.getLogger("aria.model_router")

# ─── Paths ────────────────────────────────────────────────────────────────────
_PROJECT  = Path(__file__).parent.parent
_SETTINGS = _PROJECT / "config" / "settings.yaml"

# ─── Complexity keywords — used when caller passes text instead of a number ──
_COMPLEXITY_KEYWORDS: dict[int, list[str]] = {
    1: [
        "what time", "date", "weather", "list files", "show folder",
        "play music", "volume", "brightness", "lock screen", "open app",
    ],
    2: [
        "summarise", "translate", "fix grammar", "what is", "explain briefly",
        "short", "quick", "simple", "one line", "rename", "move file",
    ],
    3: [
        "research", "find information", "write email", "draft post",
        "summarise this document", "compare", "analyse", "schedule",
        "remind me", "extract", "search web",
    ],
    4: [
        "write code", "debug", "fix error", "refactor", "validate idea",
        "plan project", "complex", "multiple steps", "write report",
        "long form", "detailed analysis",
    ],
    5: [
        "architecture", "system design", "explain in detail",
        "comprehensive", "full implementation", "step by step guide",
        "produce complete", "multi-file", "deep research",
    ],
}


# ═════════════════════════════════════════════════════════════════════════════
class ModelRouter:
    """
    Reads model names from config/settings.yaml so they can be changed
    without editing Python code. Falls back to safe defaults if config
    is missing or malformed.
    """

    def __init__(self, settings_path: Path = _SETTINGS) -> None:
        self._settings_path = settings_path
        self._local_fast   = "qwen2.5:7b-instruct-q4_K_M"
        self._api_medium   = "claude-haiku-4-5"
        self._api_best     = "claude-sonnet-4-5"
        self._local_max    = 2   # complexity ≤ this → use local model
        self._medium_max   = 3   # complexity ≤ this → use Haiku
        self._load_settings()

    # ── Loader ────────────────────────────────────────────────────────────────
    def _load_settings(self) -> None:
        if not self._settings_path.exists():
            logger.warning(
                "settings.yaml not found at %s — using default model names",
                self._settings_path,
            )
            return
        try:
            with open(self._settings_path, "r", encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh) or {}
            models   = cfg.get("models",  {})
            routing  = cfg.get("routing", {})
            self._local_fast  = models.get("local_fast",  self._local_fast)
            self._api_medium  = models.get("api_medium",  self._api_medium)
            self._api_best    = models.get("api_best",    self._api_best)
            self._local_max   = int(routing.get("local_max_complexity",  self._local_max))
            self._medium_max  = int(routing.get("medium_max_complexity", self._medium_max))
        except Exception as exc:
            logger.warning("Could not load settings.yaml (%s) — using defaults", exc)

    # ── Public API ────────────────────────────────────────────────────────────
    def route(self, complexity: int) -> str:
        """
        Return the model string for a given complexity score (1–5).

        Parameters
        ----------
        complexity : int, 1–5
            1 = trivial (file list, time, volume)
            2 = simple  (short drafts, grammar, translate)
            3 = medium  (research, emails, summarise doc)
            4 = hard    (code debug, idea validation)
            5 = complex (architecture, full implementation)

        Returns
        -------
        str — one of: local_fast | api_medium | api_best
        """
        complexity = max(1, min(5, int(complexity)))   # clamp to 1–5

        if complexity <= self._local_max:
            model = self._local_fast
            tier  = "LOCAL (free)"
        elif complexity <= self._medium_max:
            model = self._api_medium
            tier  = "HAIKU (cheap)"
        else:
            model = self._api_best
            tier  = "SONNET (best)"

        logger.debug("ModelRouter: complexity=%d → %s [%s]", complexity, model, tier)
        return model

    def route_by_description(self, task_description: str) -> str:
        """
        Estimate complexity from plain-text task description and route.
        Used when the planner has not yet scored the task numerically.

        Parameters
        ----------
        task_description : str
            The user's raw input or a short summary of the task.

        Returns
        -------
        str — model name
        """
        complexity = self.estimate_complexity(task_description)
        return self.route(complexity)

    def estimate_complexity(self, text: str) -> int:
        """
        Keyword-based complexity estimator (no LLM needed).
        Returns a score 1–5. Used as a fallback when Ollama is unavailable.

        Scoring: check each complexity level from highest to lowest.
        Return the highest level whose keywords appear in the text.
        Default: 2 (simple) if no keywords match.
        """
        text_lower = text.lower()
        for level in [5, 4, 3, 2, 1]:
            for keyword in _COMPLEXITY_KEYWORDS[level]:
                if keyword in text_lower:
                    return level
        return 2   # safe default — local model

    def get_all_models(self) -> dict[str, str]:
        """Return a dict of all configured model names for status display."""
        return {
            "local_fast":  self._local_fast,
            "api_medium":  self._api_medium,
            "api_best":    self._api_best,
        }

    def tier_name(self, complexity: int) -> str:
        """Human-readable tier name for a given complexity."""
        complexity = max(1, min(5, int(complexity)))
        if complexity <= self._local_max:
            return "local (free)"
        elif complexity <= self._medium_max:
            return "Haiku (cheap)"
        return "Sonnet (best)"

    def reload(self) -> None:
        """Hot-reload settings without restarting ARIA."""
        self._load_settings()

    def __repr__(self) -> str:
        return (
            f"ModelRouter("
            f"local='{self._local_fast}', "
            f"medium='{self._api_medium}', "
            f"best='{self._api_best}')"
        )


# ─── Module singleton ─────────────────────────────────────────────────────────
router = ModelRouter()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    r = ModelRouter()
    print(repr(r))
    print()

    print("Complexity → Model routing table:")
    print(f"  {'Complexity':<12} {'Tier':<18} {'Model'}")
    print("  " + "─" * 60)
    for c in range(1, 6):
        model = r.route(c)
        tier  = r.tier_name(c)
        print(f"  {c:<12} {tier:<18} {model}")

    print()
    print("Keyword-based estimation:")
    test_inputs = [
        "what time is it",
        "translate this to Telugu",
        "research the best Python frameworks",
        "debug this Python error: AttributeError",
        "write a complete REST API with authentication",
    ]
    for inp in test_inputs:
        c     = r.estimate_complexity(inp)
        model = r.route_by_description(inp)
        print(f"  [{c}] {inp[:50]:<50} → {model}")