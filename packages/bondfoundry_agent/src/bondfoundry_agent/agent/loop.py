"""Agent loop driving the Claude Agent SDK.

Each chat turn:

1. Build ``ClaudeAgentOptions`` with the rendered system prompt + MCP config
2. Stream messages from ``claude_agent_sdk.query``
3. For every ``AssistantMessage`` persist text + tool uses to ``agent.db``;
   for every ``ToolResultBlock`` inspect for an approval envelope and
   persist a ``pending_approvals`` row when found
4. Return a ``ChatResponse`` to the caller

The loop never holds credentials to confirm an above-materiality action
— its identity is ``llm:<session_id>`` and SoD inside the engine
prevents self-confirm. Humans approve via a separate REST endpoint
that re-issues the tool call with their ``human:*`` actor id.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import ulid
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    query,
)
from claude_agent_sdk.types import McpHttpServerConfig

from bondfoundry_agent.config import AgentSettings
from bondfoundry_agent.mcp_client import engine_mcp_headers
from bondfoundry_agent.store import db as agent_db
from bondfoundry_agent.store.repos import ChatRepo, PendingApprovalRepo, TraceRepo

log = logging.getLogger(__name__)

# The BondFoundry tool surface — see bondfoundry_policy.tiers.TOOL_TIER.
BONDFOUNDRY_TOOL_NAMES = [
    f"mcp__bondfoundry__{n}"
    for n in (
        "price_bond",
        "calculate_risk",
        "run_scenario",
        "run_shift_ladder",
        "batch_price",
        "bootstrap_curve",
        "interpolate_curve",
        "list_instruments",
        "get_instrument",
        "list_positions",
        "list_trades",
        "query_audit",
        "ingest_curve",
        "generate_eod_report",
        "create_instrument",
        "create_trade",
        "upload_trades_csv",
    )
]


@dataclass
class PendingApprovalSummary:
    approval_id: str
    tool: str
    portfolio_id: str | None
    reason: str
    envelope: dict


@dataclass
class ChatResponse:
    text: str
    pending_approvals: list[PendingApprovalSummary]
    tool_calls: list[dict]
    duration_ms: float
    total_cost_usd: float | None


def build_options(
    *,
    settings: AgentSettings,
    system_prompt: str,
    llm_actor_id: str,
    tenant_id: str,
) -> ClaudeAgentOptions:
    mcp_server: McpHttpServerConfig = {
        "type": "http",
        "url": settings.engine_mcp_url,
        "headers": engine_mcp_headers(llm_actor_id, tenant_id),
    }
    # The SDK's CLI subprocess reads ANTHROPIC_API_KEY from its environment.
    # Hand it over explicitly so a key loaded from ANTHROPIC_API_KEY_FILE works.
    env: dict[str, str] = {}
    api_key = settings.anthropic_api_key
    if api_key is not None and api_key.get_secret_value():
        env["ANTHROPIC_API_KEY"] = api_key.get_secret_value()
    return ClaudeAgentOptions(
        system_prompt=system_prompt,
        mcp_servers={"bondfoundry": mcp_server},
        allowed_tools=BONDFOUNDRY_TOOL_NAMES,
        model=settings.model,
        # The engine policy gate is the real authority; the SDK doesn't
        # need a second opinion.
        permission_mode="bypassPermissions",
        max_turns=20,
        include_partial_messages=False,
        env=env,
    )


def _is_approval_envelope(content: Any) -> tuple[bool, dict | None]:
    """Return (matched, envelope) iff ``content`` carries a *signed* approval envelope.

    Unsigned or wrong-signature payloads return ``(False, None)``. An LLM
    fabricating the envelope shape inside a tool_result text cannot HMAC
    against the engine's secret, so spoofed envelopes are dropped before
    the workspace ever sees them.
    """
    from bondfoundry_policy.envelope import is_signed_approval_envelope

    if isinstance(content, dict):
        if not content.get("requires_human_approval"):
            return False, None
        if is_signed_approval_envelope(content):
            return True, content
        log.warning(
            "dropping unsigned approval-envelope-shaped payload (suspected spoof)",
            extra={"payload_preview": str(content)[:200]},
        )
        return False, None
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            return False, None
        return _is_approval_envelope(parsed)
    if isinstance(content, list):
        for item in content:
            matched, env = _is_approval_envelope(item)
            if matched:
                return True, env
            if isinstance(item, dict) and item.get("type") == "text":
                matched, env = _is_approval_envelope(item.get("text", ""))
                if matched:
                    return True, env
    return False, None


def _serialize_block_content(content: Any) -> Any:
    if content is None or isinstance(content, (str, int, float, bool, dict)):
        return content
    if hasattr(content, "model_dump"):
        return content.model_dump()
    if isinstance(content, list):
        return [_serialize_block_content(c) for c in content]
    return str(content)


def _persist_pending_approval(
    cx: sqlite3.Connection,
    session_id: str,
    tool: str,
    tool_args: dict,
    envelope: dict,
) -> PendingApprovalSummary:
    pv = envelope.get("policy_violation", {})
    reason = pv.get("reason", "UNKNOWN")
    op = envelope.get("op", {})
    portfolio_id = op.get("portfolio_id")
    # Reuse the id the engine put in the signed envelope (and on its
    # APPROVAL_REQUESTED audit row) so the queue and the audit trail agree.
    approval_id = envelope.get("approval_id")
    if not isinstance(approval_id, str) or PendingApprovalRepo.get(cx, approval_id) is not None:
        approval_id = str(ulid.ULID())
    PendingApprovalRepo.create(
        cx,
        approval_id=approval_id,
        session_id=session_id,
        tool=tool,
        portfolio_id=portfolio_id,
        reason=reason,
        envelope=envelope,
        tool_args=tool_args,
        requires_two_approvers=bool(envelope.get("requires_two_approvers")),
    )
    return PendingApprovalSummary(
        approval_id=approval_id,
        tool=tool,
        portfolio_id=portfolio_id,
        reason=reason,
        envelope=envelope,
    )


async def chat_turn(
    *,
    settings: AgentSettings,
    session_id: str,
    llm_actor_id: str,
    tenant_id: str,
    user_message: str,
    system_prompt: str,
) -> ChatResponse:
    """Run a single chat turn."""
    cx = agent_db.connect(settings.db_path)
    try:
        agent_db.apply_schema(cx)
        ChatRepo.append(cx, session_id, "user", {"text": user_message})

        prior = cx.execute(
            "SELECT COALESCE(MAX(turn_number), 0) FROM agent_traces WHERE session_id=?",
            (session_id,),
        ).fetchone()[0]
        turn_number = prior + 1

        options = build_options(
            settings=settings,
            system_prompt=system_prompt,
            llm_actor_id=llm_actor_id,
            tenant_id=tenant_id,
        )

        text_segments: list[str] = []
        tool_calls: list[dict] = []
        pending: list[PendingApprovalSummary] = []
        result_msg: ResultMessage | None = None

        # Tool args keyed by tool_use_id so when the result comes back we know
        # which arguments to replay if the gate routed it to HITL.
        tool_args_by_id: dict[str, tuple[str, dict]] = {}

        start = time.perf_counter()

        async for msg in query(prompt=user_message, options=options):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        text_segments.append(block.text)
                        ChatRepo.append(cx, session_id, "assistant", {"text": block.text})
                    elif isinstance(block, ToolUseBlock):
                        tool_calls.append(
                            {"tool": block.name, "input": block.input, "id": block.id}
                        )
                        tool_args_by_id[block.id] = (block.name, dict(block.input))
                        ChatRepo.append(
                            cx,
                            session_id,
                            "tool_use",
                            {"tool": block.name, "input": block.input, "id": block.id},
                        )
                usage = msg.usage if msg.usage else None
                TraceRepo.record(
                    cx,
                    session_id,
                    turn_number,
                    "agent_turn",
                    latency_ms=(time.perf_counter() - start) * 1000,
                    cache_read_tokens=(usage or {}).get("cache_read_input_tokens"),
                    cache_creation_tokens=(usage or {}).get("cache_creation_input_tokens"),
                    input_tokens=(usage or {}).get("input_tokens"),
                    output_tokens=(usage or {}).get("output_tokens"),
                )
            else:
                content = getattr(msg, "content", None)
                if content:
                    for block in content:
                        if isinstance(block, ToolResultBlock):
                            serialized = _serialize_block_content(block.content)
                            ChatRepo.append(
                                cx,
                                session_id,
                                "tool_result",
                                {"tool_use_id": block.tool_use_id, "content": serialized},
                            )
                            matched, env = _is_approval_envelope(serialized)
                            if matched and env:
                                tool_name, args = tool_args_by_id.get(
                                    block.tool_use_id,
                                    (env.get("op", {}).get("tool", "unknown"), {}),
                                )
                                tool_name = tool_name.replace("mcp__bondfoundry__", "")
                                pending.append(
                                    _persist_pending_approval(cx, session_id, tool_name, args, env)
                                )
                if isinstance(msg, ResultMessage):
                    result_msg = msg

        total_ms = (time.perf_counter() - start) * 1000
        return ChatResponse(
            text="\n".join(s for s in text_segments if s).strip(),
            pending_approvals=pending,
            tool_calls=tool_calls,
            duration_ms=total_ms,
            total_cost_usd=result_msg.total_cost_usd if result_msg else None,
        )
    finally:
        cx.close()


# --- Streaming SSE variant ------------------------------------------------


async def chat_turn_stream(
    *,
    settings: AgentSettings,
    session_id: str,
    llm_actor_id: str,
    tenant_id: str,
    user_message: str,
    system_prompt: str,
) -> AsyncIterator[dict]:
    """SSE-friendly streaming variant. Yields event dicts."""
    cx = agent_db.connect(settings.db_path)
    try:
        agent_db.apply_schema(cx)
        ChatRepo.append(cx, session_id, "user", {"text": user_message})
        prior = cx.execute(
            "SELECT COALESCE(MAX(turn_number), 0) FROM agent_traces WHERE session_id=?",
            (session_id,),
        ).fetchone()[0]
        turn_number = prior + 1

        options = build_options(
            settings=settings,
            system_prompt=system_prompt,
            llm_actor_id=llm_actor_id,
            tenant_id=tenant_id,
        )

        text_segments: list[str] = []
        tool_calls: list[dict] = []
        pending: list[PendingApprovalSummary] = []
        result_msg: ResultMessage | None = None
        tool_args_by_id: dict[str, tuple[str, dict]] = {}
        start = time.perf_counter()

        yield {"event": "started", "turn_number": turn_number}

        try:
            async for msg in query(prompt=user_message, options=options):
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            text_segments.append(block.text)
                            ChatRepo.append(cx, session_id, "assistant", {"text": block.text})
                            yield {"event": "text", "text": block.text}
                        elif isinstance(block, ToolUseBlock):
                            entry = {
                                "tool": block.name,
                                "input": block.input,
                                "id": block.id,
                            }
                            tool_calls.append(entry)
                            tool_args_by_id[block.id] = (
                                block.name,
                                dict(block.input),
                            )
                            ChatRepo.append(cx, session_id, "tool_use", entry)
                            yield {
                                "event": "tool_use",
                                "id": block.id,
                                "tool": block.name,
                                "input": block.input,
                            }
                    usage = msg.usage if msg.usage else None
                    TraceRepo.record(
                        cx,
                        session_id,
                        turn_number,
                        "agent_turn",
                        latency_ms=(time.perf_counter() - start) * 1000,
                        cache_read_tokens=(usage or {}).get("cache_read_input_tokens"),
                        cache_creation_tokens=(usage or {}).get("cache_creation_input_tokens"),
                        input_tokens=(usage or {}).get("input_tokens"),
                        output_tokens=(usage or {}).get("output_tokens"),
                    )
                else:
                    content = getattr(msg, "content", None)
                    if content:
                        for block in content:
                            if isinstance(block, ToolResultBlock):
                                serialized = _serialize_block_content(block.content)
                                ChatRepo.append(
                                    cx,
                                    session_id,
                                    "tool_result",
                                    {
                                        "tool_use_id": block.tool_use_id,
                                        "content": serialized,
                                    },
                                )
                                matched, env = _is_approval_envelope(serialized)
                                yield {
                                    "event": "tool_result",
                                    "id": block.tool_use_id,
                                    "ok": not matched,
                                    "requires_human_approval": matched,
                                }
                                if matched and env:
                                    tool_name, args = tool_args_by_id.get(
                                        block.tool_use_id,
                                        (env.get("op", {}).get("tool", "unknown"), {}),
                                    )
                                    tool_name = tool_name.replace("mcp__bondfoundry__", "")
                                    approval = _persist_pending_approval(
                                        cx, session_id, tool_name, args, env
                                    )
                                    pending.append(approval)
                                    yield {
                                        "event": "approval",
                                        "approval_id": approval.approval_id,
                                        "tool": approval.tool,
                                        "portfolio_id": approval.portfolio_id,
                                        "reason": approval.reason,
                                        "envelope": approval.envelope,
                                    }
                    if isinstance(msg, ResultMessage):
                        result_msg = msg
        except Exception as exc:
            log.exception("chat_turn_stream failed")
            yield {"event": "error", "message": repr(exc)}

        total_ms = (time.perf_counter() - start) * 1000
        yield {
            "event": "done",
            "duration_ms": round(total_ms, 1),
            "tool_calls": len(tool_calls),
            "cost_usd": result_msg.total_cost_usd if result_msg else None,
            "pending_approvals": [
                {
                    "approval_id": p.approval_id,
                    "tool": p.tool,
                    "portfolio_id": p.portfolio_id,
                    "reason": p.reason,
                    "envelope": p.envelope,
                }
                for p in pending
            ],
            "final_text": "\n".join(s for s in text_segments if s).strip(),
        }
    finally:
        cx.close()
