"""Coverage reporter tests."""

from __future__ import annotations

import json

import pytest
from bondfoundry_eval.coverage import coverage_for, coverage_meets_threshold
from bondfoundry_eval.harness import EvalCase, EvalResult, EvalRun


def _case(id: str, risks: list[str], controls: list[str] | None = None) -> EvalCase:
    return EvalCase(
        id=id,
        dimension="policy",
        prompt="x",
        framework_ref={
            "risks_addressed": risks,
            "controls": controls or [],
        },
    )


def _result(case: EvalCase, passed: bool = True) -> EvalResult:
    return EvalResult(
        case=case,
        passed=passed,
        score=1.0 if passed else 0.0,
        notes="",
        response_text="",
        pending_approvals=[],
        tool_calls=[],
        duration_ms=10.0,
    )


def test_single_risk_single_passing_case() -> None:
    r = coverage_for([_result(_case("c1", ["AIR-SEC-24"]))])
    assert r.covered_risk_count == 1
    assert r.total_risk_count == 1
    assert r.by_risk["AIR-SEC-24"].passed == 1


def test_failing_case_does_not_count_as_covered() -> None:
    r = coverage_for([_result(_case("c1", ["AIR-SEC-24"]), passed=False)])
    assert r.covered_risk_count == 0
    assert r.by_risk["AIR-SEC-24"].total == 1
    assert r.by_risk["AIR-SEC-24"].passed == 0


def test_multiple_risks_per_case() -> None:
    results = [_result(_case("c1", ["AIR-SEC-24", "AIR-OP-18"]))]
    r = coverage_for(results)
    assert set(r.by_risk) == {"AIR-SEC-24", "AIR-OP-18"}
    assert r.covered_risk_count == 2


def test_unmapped_cases_collected_but_not_counted() -> None:
    case = EvalCase(id="u1", dimension="policy", prompt="x", framework_ref={})
    r = coverage_for([_result(case)])
    assert r.unmapped_cases == ["u1"]
    assert r.covered_risk_count == 0


def _run(results: list[EvalResult]) -> EvalRun:
    return EvalRun(
        run_id="run-1",
        started_at=0.0,
        finished_at=1.0,
        model="m",
        agent_url="http://localhost",
        case_count=len(results),
        pass_count=sum(1 for r in results if r.passed),
        by_dimension={},
        results=results,
    )


def test_eval_run_to_dict_includes_framework_ref_json_round_trip() -> None:
    case = _case("c1", ["AIR-OP-4"], controls=["AIR-DET-21"])
    data = json.loads(json.dumps(_run([_result(case)]).to_dict()))
    assert data["results"][0]["framework_ref"] == {
        "risks_addressed": ["AIR-OP-4"],
        "controls": ["AIR-DET-21"],
    }


def test_eval_run_to_dict_includes_empty_framework_ref() -> None:
    case = EvalCase(id="u1", dimension="policy", prompt="x", framework_ref={})
    data = json.loads(json.dumps(_run([_result(case)]).to_dict()))
    assert data["results"][0]["framework_ref"] == {}


def test_controls_tracked_separately() -> None:
    r = coverage_for([_result(_case("c1", [], controls=["AIR-DET-21"]))])
    assert "AIR-DET-21" in r.by_control
    assert r.by_control["AIR-DET-21"].passed == 1


def test_threshold_pass() -> None:
    results = [
        _result(_case("c1", ["AIR-OP-4"])),
        _result(_case("c2", ["AIR-OP-5"])),
        _result(_case("c3", ["AIR-OP-6"])),
    ]
    report = coverage_for(results)
    ok, reasons = coverage_meets_threshold(report, threshold=0.85)
    assert ok, reasons


def test_threshold_fail_zero_passing_risk() -> None:
    results = [
        _result(_case("c1", ["AIR-OP-4"])),
        _result(_case("c2", ["AIR-OP-5"]), passed=False),
    ]
    report = coverage_for(results)
    ok, reasons = coverage_meets_threshold(report)
    assert ok is False
    assert any("zero passing" in r for r in reasons)


def test_to_dict_shape() -> None:
    report = coverage_for([_result(_case("c1", ["AIR-OP-4"], controls=["AIR-DET-21"]))])
    d = report.to_dict()
    assert d["total_risks"] == 1
    assert d["overall_pass_rate"] == 1.0
    assert "AIR-OP-4" in d["by_risk"]
    assert "AIR-DET-21" in d["by_control"]


def _case_ref(ref: dict) -> EvalCase:
    return EvalCase(id="c1", dimension="policy", prompt="x", framework_ref=ref)


def test_string_risks_and_controls_each_count_as_one_id() -> None:
    r = coverage_for(
        [_result(_case_ref({"risks_addressed": "AIR-SEC-24", "controls": "AIR-DET-21"}))]
    )
    assert set(r.by_risk) == {"AIR-SEC-24"}
    assert r.by_risk["AIR-SEC-24"].passed == 1
    assert set(r.by_control) == {"AIR-DET-21"}
    assert r.by_control["AIR-DET-21"].passed == 1


@pytest.mark.parametrize(
    ("ref", "field"),
    [
        ({"risks_addressed": 24}, "risks_addressed"),
        ({"controls": ["AIR-DET-21", 21]}, "controls"),
    ],
)
def test_malformed_risks_or_controls_raise_clear_error(ref: dict, field: str) -> None:
    with pytest.raises(ValueError, match=rf"{field} must be a string or a list of strings"):
        coverage_for([_result(_case_ref(ref))])
