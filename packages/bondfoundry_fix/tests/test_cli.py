"""Tests for ``bondfoundry-fix-acceptor`` CLI validation and ``FixAcceptor`` config checks."""

from __future__ import annotations

from pathlib import Path

import pytest
from bondfoundry_fix.acceptor import FixAcceptor
from bondfoundry_fix.cli import run_acceptor
from bondfoundry_fix.order_router import OrderRouter
from bondfoundry_fix.session_mapping import SessionMapping
from click.testing import CliRunner


@pytest.mark.parametrize(
    "bad_interval",
    [0, 0.0, -1, -0.5, float("nan"), float("inf"), float("-inf"), True, False, "1.0"],
)
def test_fix_acceptor_rejects_invalid_approval_poll_interval(bad_interval: object) -> None:
    router = OrderRouter()
    with pytest.raises(ValueError, match="approval_poll_interval"):
        FixAcceptor(
            mapping=SessionMapping([]),
            router=router,
            approval_poll_interval=bad_interval,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("good_interval", [0.05, 1, 2.0])
def test_fix_acceptor_accepts_valid_approval_poll_interval(good_interval: float) -> None:
    router = OrderRouter()
    acceptor = FixAcceptor(
        mapping=SessionMapping([]),
        router=router,
        approval_poll_interval=good_interval,
    )
    assert acceptor._approval_poll_interval == float(good_interval)


@pytest.mark.parametrize("bad_value", ["0", "-1", "nan", "inf", "-inf", "abc"])
def test_cli_rejects_bad_approval_poll_interval_option(bad_value: str, tmp_path: Path) -> None:
    sessions = tmp_path / "fix-sessions.yaml"
    sessions.write_text("sessions: []\n", encoding="utf-8")

    result = CliRunner().invoke(
        run_acceptor,
        ["--sessions", str(sessions), "--approval-poll-interval", bad_value],
    )
    assert result.exit_code == 2
    assert "--approval-poll-interval" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("bad_value", ["0", "-1", "nan", "inf", "-inf", "abc"])
def test_cli_rejects_bad_approval_poll_interval_env(bad_value: str, tmp_path: Path) -> None:
    sessions = tmp_path / "fix-sessions.yaml"
    sessions.write_text("sessions: []\n", encoding="utf-8")

    result = CliRunner().invoke(
        run_acceptor,
        ["--sessions", str(sessions)],
        env={"BONDFOUNDRY_FIX_APPROVAL_POLL_INTERVAL": bad_value},
    )
    assert result.exit_code == 2
    assert "--approval-poll-interval" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("bad_port", ["0", "-1", "65536", "abc"])
def test_cli_rejects_bad_port_option(bad_port: str, tmp_path: Path) -> None:
    sessions = tmp_path / "fix-sessions.yaml"
    sessions.write_text("sessions: []\n", encoding="utf-8")

    result = CliRunner().invoke(
        run_acceptor,
        ["--sessions", str(sessions), "--port", bad_port],
    )
    assert result.exit_code == 2
    assert "--port" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("bad_port", ["0", "-1", "65536", "abc"])
def test_cli_rejects_bad_port_env(bad_port: str, tmp_path: Path) -> None:
    sessions = tmp_path / "fix-sessions.yaml"
    sessions.write_text("sessions: []\n", encoding="utf-8")

    result = CliRunner().invoke(
        run_acceptor,
        ["--sessions", str(sessions)],
        env={"BONDFOUNDRY_FIX_PORT": bad_port},
    )
    assert result.exit_code == 2
    assert "--port" in result.output
    assert "Traceback" not in result.output
