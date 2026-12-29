"""Session-mapping resolver tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from bondfoundry_fix.session_mapping import FixSession, SessionMapping, load_sessions


def _write_session_config(path: Path, allowed_tools: str | None = None) -> Path:
    allowed_tools_line = "" if allowed_tools is None else f"    allowed_tools: {allowed_tools}\n"
    path.write_text(
        "sessions:\n"
        "  - sender_comp_id: OMS01\n"
        "    target_comp_id: BONDFOUNDRY\n"
        "    tenant_id: demo\n"
        "    portfolio_id: demo:treasury\n"
        "    fix_actor_id: engine:fix:oms01\n"
        f"{allowed_tools_line}"
    )
    return path


def test_resolve_returns_session():
    mapping = SessionMapping(
        [
            FixSession(
                sender_comp_id="OMS01",
                target_comp_id="BONDFOUNDRY",
                tenant_id="demo",
                portfolio_id="demo:treasury",
                fix_actor_id="engine:fix:oms01",
            ),
        ]
    )
    sess = mapping.resolve("OMS01", "BONDFOUNDRY")
    assert sess is not None
    assert sess.tenant_id == "demo"


def test_unknown_pair_rejected():
    mapping = SessionMapping([])
    with pytest.raises(PermissionError):
        mapping.require("UNKNOWN", "BONDFOUNDRY")


def test_load_sessions_from_yaml(tmp_path: Path):
    cfg = tmp_path / "fix.yaml"
    cfg.write_text(
        "sessions:\n"
        "  - sender_comp_id: OMS01\n"
        "    target_comp_id: BONDFOUNDRY\n"
        "    tenant_id: demo\n"
        "    portfolio_id: demo:treasury\n"
        "    fix_actor_id: engine:fix:oms01\n"
        "    allowed_tools: [create_trade]\n"
    )
    mapping = load_sessions(cfg)
    assert len(mapping) == 1
    sess = mapping.require("OMS01", "BONDFOUNDRY")
    assert "create_trade" in sess.allowed_tools


def test_load_sessions_missing_allowed_tools_uses_default(tmp_path: Path):
    cfg = _write_session_config(tmp_path / "fix.yaml")
    sess = load_sessions(cfg).require("OMS01", "BONDFOUNDRY")
    assert sess.allowed_tools == ("create_trade",)


def test_load_sessions_accepts_a_list_of_tool_names(tmp_path: Path):
    cfg = _write_session_config(tmp_path / "fix.yaml", "[create_trade, cancel_trade]")
    sess = load_sessions(cfg).require("OMS01", "BONDFOUNDRY")
    assert sess.allowed_tools == ("create_trade", "cancel_trade")


@pytest.mark.parametrize(
    "allowed_tools",
    [
        "create_trade",
        "7",
        "[create_trade, 7]",
        '[create_trade, ""]',
        '["   "]',
        "{create_trade: true}",
    ],
)
def test_load_sessions_rejects_invalid_allowed_tools(tmp_path: Path, allowed_tools: str):
    cfg = _write_session_config(tmp_path / "fix.yaml", allowed_tools)
    with pytest.raises(ValueError) as excinfo:
        load_sessions(cfg)
    message = str(excinfo.value)
    assert "allowed_tools" in message
    assert "OMS01" in message
    assert str(cfg) in message


def test_duplicate_pair_rejected():
    first = FixSession(
        sender_comp_id="OMS01",
        target_comp_id="BONDFOUNDRY",
        tenant_id="demo",
        portfolio_id="demo:treasury",
        fix_actor_id="engine:fix:oms01",
    )
    second = FixSession(
        sender_comp_id="OMS01",
        target_comp_id="BONDFOUNDRY",
        tenant_id="other",
        portfolio_id="other:book",
        fix_actor_id="engine:fix:oms01b",
    )
    with pytest.raises(ValueError, match="duplicate FIX session pair"):
        SessionMapping([first, second])


def test_load_sessions_rejects_duplicate_pair(tmp_path: Path):
    entry = (
        "  - sender_comp_id: OMS01\n"
        "    target_comp_id: BONDFOUNDRY\n"
        "    tenant_id: {t}\n"
        "    portfolio_id: {t}:book\n"
        "    fix_actor_id: engine:fix:{t}\n"
    )
    cfg = tmp_path / "sessions.yaml"
    cfg.write_text("sessions:\n" + entry.format(t="demo") + entry.format(t="other"))
    with pytest.raises(ValueError, match="duplicate FIX session pair"):
        load_sessions(cfg)


def test_load_sessions_empty_file(tmp_path: Path):
    cfg = tmp_path / "fix.yaml"
    cfg.write_text("")
    assert len(load_sessions(cfg)) == 0


def test_load_sessions_missing_key_names_key_and_path(tmp_path: Path):
    cfg = tmp_path / "fix.yaml"
    cfg.write_text("sessions:\n  - sender_comp_id: OMS01\n")
    with pytest.raises(ValueError, match="target_comp_id") as excinfo:
        load_sessions(cfg)
    assert str(cfg) in str(excinfo.value)
