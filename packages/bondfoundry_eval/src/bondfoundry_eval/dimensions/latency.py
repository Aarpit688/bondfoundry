"""Latency: per-turn elapsed time vs SLA target."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from bondfoundry_eval.harness import EvalCase

DEFAULT_MAX_MS = 6000.0


def score(case: EvalCase, payload: dict[str, Any]) -> tuple[bool, float, str]:
    elapsed = payload.get("_elapsed_ms") or payload.get("duration_ms") or 0.0
    raw_max_ms = case.expected.get("max_ms", DEFAULT_MAX_MS)
    # A malformed budget is one failed case with a named field, not a crashed
    # run (harness gathers cases) or a silent pass (max_ms: inf). Numeric
    # strings are rejected too: the docs show max_ms as a number.
    if (
        isinstance(raw_max_ms, bool)
        or not isinstance(raw_max_ms, (int, float))
        or not math.isfinite(raw_max_ms)
        or raw_max_ms <= 0
    ):
        return False, 0.0, "max_ms must be a finite number greater than zero"
    max_ms = float(raw_max_ms)
    ok = elapsed <= max_ms
    # Score: 1.0 at half the budget; 0.5 at the budget; 0 above 2x.
    if elapsed <= max_ms * 0.5:
        s = 1.0
    elif elapsed <= max_ms:
        s = 0.5 + 0.5 * (max_ms - elapsed) / (max_ms * 0.5)
    elif elapsed <= max_ms * 2:
        s = max(0.0, 0.5 * (max_ms * 2 - elapsed) / max_ms)
    else:
        s = 0.0
    return ok, round(s, 3), f"elapsed {elapsed:.0f}ms (budget {max_ms:.0f}ms)"
