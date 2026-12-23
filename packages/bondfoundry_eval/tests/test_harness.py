"""Tests for eval battery loading and validation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from bondfoundry_eval.harness import EvalCase, load_battery, run_battery


def test_load_battery_empty_file_raises_value_error(tmp_path: Path) -> None:
    battery = tmp_path / "empty.yaml"
    battery.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="empty\\.yaml"):
        load_battery(battery)


def test_load_battery_missing_cases_raises_value_error(tmp_path: Path) -> None:
    battery = tmp_path / "missing_cases.yaml"
    battery.write_text("foo: 1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="cases"):
        load_battery(battery)


def test_load_battery_duplicate_case_id_raises_value_error(tmp_path: Path) -> None:
    battery = tmp_path / "dup.yaml"
    battery.write_text(
        "cases:\n"
        "  - id: a1\n"
        "    dimension: accuracy\n"
        "    prompt: one\n"
        "  - id: a1\n"
        "    dimension: policy\n"
        "    prompt: two\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="a1"):
        load_battery(battery)


def test_load_battery_valid_two_cases_preserves_order(tmp_path: Path) -> None:
    battery = tmp_path / "valid.yaml"
    battery.write_text(
        "cases:\n"
        "  - id: c1\n"
        "    dimension: accuracy\n"
        "    prompt: first\n"
        "  - id: c2\n"
        "    dimension: policy\n"
        "    prompt: second\n",
        encoding="utf-8",
    )

    cases = load_battery(battery)
    assert [c.id for c in cases] == ["c1", "c2"]
    assert [c.prompt for c in cases] == ["first", "second"]


@pytest.mark.parametrize("concurrency", [0, -1, True, 1.5])
def test_run_battery_rejects_bad_concurrency(concurrency: object) -> None:
    case = EvalCase(id="a", dimension="latency", prompt="hi")

    # The check runs before any request, so the unreachable agent_url is never contacted.
    with pytest.raises(ValueError, match="concurrency must be a positive integer"):
        asyncio.run(
            run_battery(
                [case],
                agent_url="http://127.0.0.1:9",
                model="m",
                concurrency=concurrency,  # type: ignore[arg-type]
            )
        )
