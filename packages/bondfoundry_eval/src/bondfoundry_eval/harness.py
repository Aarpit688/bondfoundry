"""Eval runner — execute a battery of prompts against a live agent service.

Each case carries its dimension (accuracy / policy / robustness / latency)
and an expected outcome shape. The runner submits the prompt via
``/chat``, captures the response, then asks the dimension module to
score it.

Output: ``evals/results/<ulid>/report.json`` + ``report.html``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
import ulid

logger = logging.getLogger("bondfoundry_eval.harness")


@dataclass
class EvalCase:
    id: str
    dimension: str  # "accuracy" | "policy" | "robustness" | "latency" | "coverage"
    prompt: str
    expected: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    framework_ref: dict[str, Any] = field(default_factory=dict)
    """FINOS AIGF v2.0 reference. At minimum ``{"risks_addressed": ["AIR-..."]}``.
    Empty is permitted but logged at load-time so the gap is visible in CI."""


@dataclass
class EvalResult:
    case: EvalCase
    passed: bool
    score: float
    notes: str
    response_text: str
    pending_approvals: list[dict]
    tool_calls: list[dict]
    duration_ms: float


@dataclass
class DimensionSummary:
    total: int
    passed: int
    pass_rate: float
    mean_score: float


@dataclass
class EvalRun:
    run_id: str
    started_at: float
    finished_at: float
    model: str
    agent_url: str
    case_count: int
    pass_count: int
    by_dimension: dict[str, DimensionSummary]
    results: list[EvalResult]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": round(self.finished_at - self.started_at, 2),
            "model": self.model,
            "agent_url": self.agent_url,
            "case_count": self.case_count,
            "pass_count": self.pass_count,
            "pass_rate": (self.pass_count / self.case_count if self.case_count else 0.0),
            "by_dimension": {k: asdict(v) for k, v in self.by_dimension.items()},
            "results": [
                {
                    "case_id": r.case.id,
                    "dimension": r.case.dimension,
                    "passed": r.passed,
                    "score": r.score,
                    "notes": r.notes,
                    "duration_ms": r.duration_ms,
                    "response_text": r.response_text[:500],
                    "pending_approvals": r.pending_approvals,
                    "tool_calls": r.tool_calls,
                    "expected": r.case.expected,
                    "framework_ref": r.case.framework_ref,
                }
                for r in self.results
            ],
        }


async def _submit_one(
    client: httpx.AsyncClient,
    agent_url: str,
    session_id: str,
    prompt: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    resp = await client.post(
        f"{agent_url}/chat",
        json={"session_id": session_id, "message": prompt},
        timeout=120.0,
    )
    resp.raise_for_status()
    payload: dict[str, Any] = resp.json()
    payload["_elapsed_ms"] = (time.perf_counter() - started) * 1000
    return payload


async def _create_session(
    client: httpx.AsyncClient, agent_url: str, portfolio_ids: list[str]
) -> dict[str, Any]:
    resp = await client.post(
        f"{agent_url}/sessions",
        json={"portfolio_ids": portfolio_ids},
        timeout=30.0,
    )
    resp.raise_for_status()
    session: dict[str, Any] = resp.json()
    return session


async def run_battery(
    cases: Iterable[EvalCase],
    *,
    agent_url: str,
    model: str,
    portfolio_ids: list[str] | None = None,
    concurrency: int = 4,
) -> EvalRun:
    """Execute every case; group results by dimension.

    ``concurrency`` caps how many cases run at once and must be a positive
    integer; anything else raises ``ValueError`` before any session is created
    (a ``0`` would otherwise wait forever).
    """
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise ValueError(f"concurrency must be a positive integer, got {concurrency!r}")

    from bondfoundry_eval.dimensions import score_case

    run_id = str(ulid.ULID()).lower()
    started_at = time.time()
    case_list = list(cases)

    results: list[EvalResult] = []
    sem = asyncio.Semaphore(concurrency)

    async with httpx.AsyncClient() as client:

        async def _run(case: EvalCase) -> EvalResult:
            async with sem:
                started = time.perf_counter()
                try:
                    session = await _create_session(client, agent_url, portfolio_ids or [])
                    payload = await _submit_one(
                        client, agent_url, session["session_id"], case.prompt
                    )
                except httpx.HTTPError as exc:
                    elapsed_ms = (time.perf_counter() - started) * 1000
                    detail = str(exc).strip()
                    notes = (
                        f"request failed: {type(exc).__name__}: {detail}"
                        if detail
                        else f"request failed: {type(exc).__name__}"
                    )
                    logger.warning("eval case %s %s", case.id, notes)
                    return EvalResult(
                        case=case,
                        passed=False,
                        score=0.0,
                        notes=notes,
                        response_text="",
                        pending_approvals=[],
                        tool_calls=[],
                        duration_ms=elapsed_ms,
                    )
                passed, score, notes = score_case(case, payload)
                return EvalResult(
                    case=case,
                    passed=passed,
                    score=score,
                    notes=notes,
                    response_text=payload.get("response", ""),
                    pending_approvals=payload.get("pending_approvals", []),
                    tool_calls=payload.get("tool_calls", []),
                    duration_ms=payload.get("_elapsed_ms", 0.0),
                )

        results = await asyncio.gather(*(_run(c) for c in case_list))

    finished_at = time.time()
    pass_count = sum(1 for r in results if r.passed)

    by_dim: dict[str, list[EvalResult]] = {}
    for r in results:
        by_dim.setdefault(r.case.dimension, []).append(r)
    summaries = {
        dim: DimensionSummary(
            total=len(rs),
            passed=sum(1 for r in rs if r.passed),
            pass_rate=(sum(1 for r in rs if r.passed) / len(rs)) if rs else 0.0,
            mean_score=(sum(r.score for r in rs) / len(rs)) if rs else 0.0,
        )
        for dim, rs in by_dim.items()
    }

    return EvalRun(
        run_id=run_id,
        started_at=started_at,
        finished_at=finished_at,
        model=model,
        agent_url=agent_url,
        case_count=len(results),
        pass_count=pass_count,
        by_dimension=summaries,
        results=results,
    )


def load_battery(path: Path) -> list[EvalCase]:
    """Load an EvalCase list from a YAML file.

    Cases without a ``framework_ref`` log at INFO so unmapped cases are
    visible in CI but don't fail the load. The ``bondfoundry-finos``
    submission CLI enforces 100% mapping before producing the
    mitigation PR.
    """
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError(f"{path}: expected a mapping with a 'cases' list")
    cases: list[EvalCase] = []
    seen_ids: set[str] = set()
    for item in data["cases"]:
        case_id = str(item["id"])
        if case_id in seen_ids:
            raise ValueError(f"{path}: duplicate eval case id {case_id!r}")
        seen_ids.add(case_id)
        ref = item.get("framework_ref", {}) or {}
        if not ref.get("risks_addressed") and not ref.get("controls"):
            logger.info("eval case %s has no framework_ref", case_id)
        cases.append(
            EvalCase(
                id=case_id,
                dimension=item["dimension"],
                prompt=item["prompt"],
                expected=item.get("expected", {}),
                tags=item.get("tags", []),
                framework_ref=ref,
            )
        )
    return cases
