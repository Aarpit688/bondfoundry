"""Coverage reporter — % of AIGF risks with at least one passing case.

Computes one row per AIGF risk ID: total cases, passing cases, pass rate.
The CI gate fails when overall coverage drops below the configured
threshold (default 85%) OR any individual risk has zero passing cases.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .harness import EvalResult


@dataclass
class RiskCoverage:
    risk_id: str
    total: int = 0
    passed: int = 0

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0


@dataclass
class CoverageReport:
    by_risk: dict[str, RiskCoverage] = field(default_factory=dict)
    by_control: dict[str, RiskCoverage] = field(default_factory=dict)
    unmapped_cases: list[str] = field(default_factory=list)

    @property
    def covered_risk_count(self) -> int:
        return sum(1 for r in self.by_risk.values() if r.passed > 0)

    @property
    def total_risk_count(self) -> int:
        return len(self.by_risk)

    @property
    def overall_pass_rate(self) -> float:
        if not self.by_risk:
            return 0.0
        return self.covered_risk_count / self.total_risk_count

    def to_dict(self) -> dict:
        return {
            "covered_risks": self.covered_risk_count,
            "total_risks": self.total_risk_count,
            "overall_pass_rate": round(self.overall_pass_rate, 4),
            "by_risk": {
                k: {
                    "total": v.total,
                    "passed": v.passed,
                    "pass_rate": round(v.pass_rate, 4),
                }
                for k, v in sorted(self.by_risk.items())
            },
            "by_control": {
                k: {
                    "total": v.total,
                    "passed": v.passed,
                    "pass_rate": round(v.pass_rate, 4),
                }
                for k, v in sorted(self.by_control.items())
            },
            "unmapped_cases": sorted(self.unmapped_cases),
        }


def _string_list(value: Any, field: str, case_id: str) -> list[str]:
    """Normalise a framework_ref id field to a list of strings.

    A single string is a one-item list, never an iterable of characters.
    Missing or empty values mean no ids. Anything else is malformed and
    raises instead of being counted.
    """
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise ValueError(
        f"case {case_id!r}: framework_ref.{field} must be a string or a list of strings, "
        f"got {type(value).__name__}"
    )


def coverage_for(results: list[EvalResult]) -> CoverageReport:
    """Aggregate a coverage report from an EvalRun's results."""
    report = CoverageReport()
    for result in results:
        ref = result.case.framework_ref or {}
        risks = _string_list(ref.get("risks_addressed"), "risks_addressed", result.case.id)
        controls = _string_list(ref.get("controls"), "controls", result.case.id)
        if not risks and not controls:
            report.unmapped_cases.append(result.case.id)
            continue
        for risk in risks:
            entry = report.by_risk.setdefault(risk, RiskCoverage(risk_id=risk))
            entry.total += 1
            if result.passed:
                entry.passed += 1
        for control in controls:
            entry = report.by_control.setdefault(control, RiskCoverage(risk_id=control))
            entry.total += 1
            if result.passed:
                entry.passed += 1
    return report


def coverage_meets_threshold(
    report: CoverageReport,
    *,
    threshold: float = 0.85,
    require_every_risk_passing: bool = True,
) -> tuple[bool, list[str]]:
    """Return (passes, failure_reasons).

    ``threshold`` is the minimum overall pass rate (covered_risks / total_risks).
    ``require_every_risk_passing`` enforces "at least one passing case per risk."
    """
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("threshold must be a finite ratio between 0 and 1")
    reasons: list[str] = []
    if report.overall_pass_rate < threshold:
        reasons.append(
            f"overall coverage {report.overall_pass_rate:.2%} < threshold {threshold:.2%}"
        )
    if require_every_risk_passing:
        zero = [k for k, v in report.by_risk.items() if v.passed == 0]
        if zero:
            reasons.append(f"{len(zero)} risk(s) with zero passing cases: {sorted(zero)}")
    return (not reasons, reasons)


__all__ = [
    "CoverageReport",
    "RiskCoverage",
    "coverage_for",
    "coverage_meets_threshold",
]
