"""The approval queue keeps the engine's approval id and upgrades old databases."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from bondfoundry_agent.agent.loop import _persist_pending_approval
from bondfoundry_agent.store import db as agent_db
from bondfoundry_agent.store.repos import PendingApprovalRepo, SessionRepo

ENVELOPE = {
    "requires_human_approval": True,
    "requires_two_approvers": False,
    "approval_id": "0f3c9d2e7a1b4c5d8e9f0a1b2c3d4e5f",
    "policy_violation": {"reason": "MATERIALITY_OVER_THRESHOLD"},
    "op": {"tool": "create_trade", "portfolio_id": "demo:treasury"},
    "sig": "v1:test",
}


def _db(tmp_path: Path) -> sqlite3.Connection:
    cx = agent_db.connect(tmp_path / "agent.db")
    agent_db.apply_schema(cx)
    SessionRepo.create(cx, "sess-1", "human:alice", "llm:sess-1", "demo", [], "test")
    return cx


def test_agent_queue_reuses_engine_approval_id(tmp_path: Path) -> None:
    cx = _db(tmp_path)
    first = _persist_pending_approval(cx, "sess-1", "create_trade", {}, ENVELOPE)
    assert first.approval_id == ENVELOPE["approval_id"]
    # The same envelope surfaced twice still gets a row, under a fresh id.
    second = _persist_pending_approval(cx, "sess-1", "create_trade", {}, ENVELOPE)
    assert second.approval_id != first.approval_id
    assert PendingApprovalRepo.get(cx, second.approval_id) is not None


def test_resolve_keeps_replayed_result(tmp_path: Path) -> None:
    cx = _db(tmp_path)
    approval = _persist_pending_approval(cx, "sess-1", "create_trade", {}, ENVELOPE)
    PendingApprovalRepo.resolve(cx, approval.approval_id, "approved", "ok", result={"id": 7})
    row = PendingApprovalRepo.get(cx, approval.approval_id)
    assert row is not None
    assert row["state"] == "RESOLVED"
    assert row["result"] == {"id": 7}


def test_apply_schema_adds_result_column_to_old_database(tmp_path: Path) -> None:
    cx = agent_db.connect(tmp_path / "agent.db")
    old_schema = agent_db.SCHEMA_FILE.read_text(encoding="utf-8").replace(
        "resolved_at              TEXT,\n  result_json              TEXT", "resolved_at TEXT"
    )
    assert "result_json" not in old_schema.split("pending_approvals", 1)[1]
    cx.executescript(old_schema)
    agent_db.apply_schema(cx)
    agent_db.apply_schema(cx)  # idempotent
    columns = {row["name"] for row in cx.execute("PRAGMA table_info(pending_approvals)")}
    assert "result_json" in columns
