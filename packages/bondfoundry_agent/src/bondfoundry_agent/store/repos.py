"""agent.db repositories — sessions, chat, traces, pending approvals."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


class SessionRepo:
    @staticmethod
    def create(
        cx: sqlite3.Connection,
        session_id: str,
        human_actor_id: str,
        llm_actor_id: str,
        tenant_id: str,
        portfolio_ids: list[str],
        model: str,
    ) -> None:
        cx.execute(
            """
            INSERT INTO sessions(id, human_actor_id, llm_actor_id, tenant_id,
                                 portfolio_ids, model)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                human_actor_id,
                llm_actor_id,
                tenant_id,
                json.dumps(portfolio_ids),
                model,
            ),
        )

    @staticmethod
    def get(cx: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
        row = cx.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["portfolio_ids"] = json.loads(d["portfolio_ids"])
        return d

    @staticmethod
    def list_all(cx: sqlite3.Connection) -> list[dict[str, Any]]:
        return [
            {**dict(r), "portfolio_ids": json.loads(r["portfolio_ids"])}
            for r in cx.execute("SELECT * FROM sessions ORDER BY created_at DESC").fetchall()
        ]


class ChatRepo:
    @staticmethod
    def append(
        cx: sqlite3.Connection,
        session_id: str,
        role: str,
        content: dict | list | str,
    ) -> int:
        cur = cx.execute(
            "INSERT INTO chat_messages(session_id, role, content_json) VALUES (?, ?, ?)",
            (session_id, role, json.dumps(content)),
        )
        return cur.lastrowid  # type: ignore[return-value]

    @staticmethod
    def for_session(cx: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
        rows = cx.execute(
            "SELECT * FROM chat_messages WHERE session_id=? ORDER BY id",
            (session_id,),
        ).fetchall()
        return [{**dict(r), "content": json.loads(r["content_json"])} for r in rows]


class TraceRepo:
    @staticmethod
    def record(
        cx: sqlite3.Connection,
        session_id: str,
        turn_number: int,
        kind: str,
        latency_ms: float,
        tool_name: str | None = None,
        cache_read_tokens: int | None = None,
        cache_creation_tokens: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> int:
        cur = cx.execute(
            """
            INSERT INTO agent_traces(
                session_id, turn_number, kind, tool_name, latency_ms,
                cache_read_tokens, cache_creation_tokens, input_tokens, output_tokens
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                turn_number,
                kind,
                tool_name,
                latency_ms,
                cache_read_tokens,
                cache_creation_tokens,
                input_tokens,
                output_tokens,
            ),
        )
        return cur.lastrowid  # type: ignore[return-value]

    @staticmethod
    def for_session(cx: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in cx.execute(
                "SELECT * FROM agent_traces WHERE session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
        ]

    @staticmethod
    def latency_summary(cx: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = cx.execute(
            """
            SELECT kind, tool_name,
                   COUNT(*) as n,
                   AVG(latency_ms) as mean,
                   MIN(latency_ms) as min,
                   MAX(latency_ms) as max
            FROM agent_traces
            GROUP BY kind, tool_name
            ORDER BY kind, tool_name
            """
        ).fetchall()
        return [dict(r) for r in rows]


class PendingApprovalRepo:
    @staticmethod
    def create(
        cx: sqlite3.Connection,
        approval_id: str,
        session_id: str,
        tool: str,
        portfolio_id: str | None,
        reason: str,
        envelope: dict,
        tool_args: dict,
        requires_two_approvers: bool = False,
    ) -> None:
        cx.execute(
            """
            INSERT INTO pending_approvals(
                id, session_id, tool, portfolio_id, reason, envelope_json,
                tool_args_json, requires_two_approvers
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                approval_id,
                session_id,
                tool,
                portfolio_id,
                reason,
                json.dumps(envelope),
                json.dumps(tool_args),
                1 if requires_two_approvers else 0,
            ),
        )

    @staticmethod
    def get(cx: sqlite3.Connection, approval_id: str) -> dict[str, Any] | None:
        row = cx.execute("SELECT * FROM pending_approvals WHERE id=?", (approval_id,)).fetchone()
        if not row:
            return None
        result_json = row["result_json"]  # added by db.apply_schema on older databases
        return {
            **dict(row),
            "envelope": json.loads(row["envelope_json"]),
            "tool_args": json.loads(row["tool_args_json"]),
            "result": json.loads(result_json) if result_json else None,
        }

    @staticmethod
    def list_pending(cx: sqlite3.Connection, session_id: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT * FROM pending_approvals WHERE state IN ('PENDING','AWAIT_SECOND')"
            + (" AND session_id=?" if session_id else "")
            + " ORDER BY created_at DESC"
        )
        params = (session_id,) if session_id else ()
        rows = cx.execute(sql, params).fetchall()
        return [
            {
                **dict(r),
                "envelope": json.loads(r["envelope_json"]),
                "tool_args": json.loads(r["tool_args_json"]),
            }
            for r in rows
        ]

    @staticmethod
    def record_first_approval(
        cx: sqlite3.Connection,
        approval_id: str,
        approver_id: str,
        rationale: str,
    ) -> None:
        cx.execute(
            """
            UPDATE pending_approvals
            SET state='AWAIT_SECOND',
                first_approver_id=?,
                first_approval_rationale=?,
                first_approval_at=datetime('now')
            WHERE id=?
            """,
            (approver_id, rationale, approval_id),
        )

    @staticmethod
    def resolve(
        cx: sqlite3.Connection,
        approval_id: str,
        action: str,  # 'approved' | 'rejected'
        rationale: str,
        result: dict | None = None,
    ) -> None:
        cx.execute(
            """
            UPDATE pending_approvals
            SET state='RESOLVED', resolved_action=?, rationale=?,
                resolved_at=datetime('now'), result_json=?
            WHERE id=?
            """,
            (
                action,
                rationale,
                json.dumps(result) if result is not None else None,
                approval_id,
            ),
        )
