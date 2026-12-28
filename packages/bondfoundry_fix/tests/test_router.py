"""Router tests against the real governed MCP server and agent approval endpoints.

The engine side runs in-process (see ``conftest.governed_engine``): the
router speaks MCP streamable HTTP to the real ``/mcp`` endpoint and the
real ``create_trade`` handler + policy gate decide. The approval side
runs the real agent FastAPI app. Nothing mocks the HTTP layer.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from bondfoundry_fix.fields import ParsedNewOrder
from bondfoundry_fix.order_router import OrderRouter, _fix_date_to_iso, decision_from_tool_payload
from bondfoundry_fix.session_mapping import FixSession
from mcp.server.fastmcp import FastMCP

REPO_ROOT = Path(__file__).resolve().parents[3]
ENGINE_BASE = "http://engine.test"
AGENT_BASE = "http://agent.test"


def _session(**overrides: Any) -> FixSession:
    fields: dict[str, Any] = {
        "sender_comp_id": "OMS01",
        "target_comp_id": "BONDFOUNDRY",
        "tenant_id": "demo",
        "portfolio_id": "demo:treasury",
        "fix_actor_id": "engine:fix:oms01",
    }
    fields.update(overrides)
    return FixSession(**fields)


def _order(qty: str = "1000", price: str | None = "99.5", cl_ord_id: str = "C-1") -> ParsedNewOrder:
    return ParsedNewOrder(
        cl_ord_id=cl_ord_id,
        isin="US912828N225",
        side="BUY",
        quantity=Decimal(qty),
        price=Decimal(price) if price is not None else None,
        ord_type="LIMIT",
        time_in_force=None,
        settl_date=None,
        account=None,
        transact_time="20260527-12:00:00",
    )


def _router(engine: Any, **kwargs: Any) -> OrderRouter:
    return OrderRouter(
        mcp_url=f"{ENGINE_BASE}/mcp",
        http_client_factory=engine.client_factory(),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# create_trade over MCP against the governed server
# ---------------------------------------------------------------------------


async def test_router_books_trade_through_governed_server(governed_engine) -> None:
    decision = await _router(governed_engine).route_new_order(_order(), session=_session())

    assert decision.decision == "Allow"
    assert decision.accepted is True
    assert decision.pending is False
    assert decision.booked_trade_id is not None
    # The real handler booked one trade, under the FIX session's identity.
    (trade,) = governed_engine.rows
    assert str(trade.id) == decision.booked_trade_id
    assert trade.isin == "US912828N225"
    assert trade.portfolio_id == "demo:treasury"
    assert trade.tenant_id == "demo"
    assert str(trade.trade_date) == "2026-05-27"
    assert {e.actor_id for e in governed_engine.audit} == {"engine:fix:oms01"}


async def test_router_returns_pending_above_materiality(governed_engine, agent) -> None:
    # 2,000,000 face at 99.5 is ~1.99m notional, over the 1m materiality bar.
    decision = await _approval_router(governed_engine, agent).route_new_order(
        _order(qty="2000000"), session=_session()
    )

    assert decision.decision == "RequireHumanApproval"
    assert decision.accepted is True
    assert decision.pending is True
    envelope = decision.approval_envelope
    assert envelope is not None
    assert envelope["requires_human_approval"] is True
    assert envelope["requires_two_approvers"] is False
    assert envelope["sig"].startswith("v1:")
    assert envelope["op"]["tool"] == "create_trade"
    assert envelope["policy_violation"]["reason"] == "MATERIALITY_OVER_THRESHOLD"
    # The engine names the approval in the signed envelope and on its audit row.
    assert decision.approval_id and envelope["approval_id"] == decision.approval_id
    (requested,) = governed_engine.audit
    assert requested.approval_id == decision.approval_id
    assert governed_engine.rows == []  # nothing booked

    # The order sits in the agent's approval queue under that id.
    async with agent.client_factory(governed_engine)(_FIX_HEADERS) as http:
        listed = (await http.get(f"{AGENT_BASE}/approvals")).json()["items"]
    (queued,) = listed
    assert queued["id"] == decision.approval_id
    assert queued["tool"] == "create_trade"
    assert queued["portfolio_id"] == "demo:treasury"
    assert queued["reason"] == "MATERIALITY_OVER_THRESHOLD"
    assert queued["tool_args"]["quantity"] == "2000000"


async def test_router_rejects_order_it_cannot_queue(governed_engine) -> None:
    """No approval service: the held order is rejected, not left PendingNew."""
    router = OrderRouter(
        mcp_url=f"{ENGINE_BASE}/mcp",
        approvals_url="http://127.0.0.1:1",
        http_client_factory=lambda headers: httpx.AsyncClient(
            mounts={ENGINE_BASE: httpx.ASGITransport(app=governed_engine.app)},
            headers=headers,
            timeout=10.0,
        ),
    )
    decision = await router.route_new_order(_order(qty="2000000"), session=_session())
    assert decision.accepted is False
    assert decision.pending is False
    assert "approval queue unavailable" in (decision.reject_reason or "")
    assert governed_engine.rows == []


async def test_router_rejects_policy_deny(governed_engine) -> None:
    governed_engine.roles.clear()  # FIX actor has no role on the portfolio

    decision = await _router(governed_engine).route_new_order(_order(), session=_session())

    assert decision.decision == "Deny"
    assert decision.accepted is False
    assert decision.pending is False
    assert "INSUFFICIENT_ROLE" in (decision.reject_reason or "")
    assert governed_engine.rows == []


async def test_router_rejects_unallowed_tool(governed_engine) -> None:
    decision = await _router(governed_engine).route_new_order(
        _order(), session=_session(allowed_tools=())
    )
    assert decision.accepted is False
    assert "not allowed" in (decision.reject_reason or "")
    assert governed_engine.audit == []  # never reached the server


async def test_router_rejects_market_order_without_price(governed_engine) -> None:
    decision = await _router(governed_engine).route_new_order(
        _order(price=None), session=_session()
    )
    assert decision.accepted is False
    assert "price" in (decision.reject_reason or "").lower()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("20250102", "2025-01-02"),
        ("20250102-10:00:00", "2025-01-02"),
        ("20250102-10:00:00.123", "2025-01-02"),
        ("20250102junk", None),
        ("2025010299", None),
        ("2025-01-02", None),
        ("20251301", None),
        ("", None),
    ],
)
def test_fix_date_to_iso_strict_format(raw: str, expected: str | None) -> None:
    assert _fix_date_to_iso(raw) == expected


async def test_router_rejects_invalid_settl_date(governed_engine) -> None:
    order = replace(_order(), settl_date="20251301")
    decision = await _router(governed_engine).route_new_order(order, session=_session())
    assert decision.accepted is False
    assert "SettlDate (64)" in (decision.reject_reason or "")
    assert governed_engine.rows == []
    assert governed_engine.audit == []


async def test_router_rejects_malformed_transact_time(governed_engine) -> None:
    order = replace(_order(), transact_time="20250102junk")
    decision = await _router(governed_engine).route_new_order(order, session=_session())
    assert decision.accepted is False
    assert "TransactTime (60)" in (decision.reject_reason or "")
    assert governed_engine.rows == []
    assert governed_engine.audit == []


MCP_TOKEN = "fix-router-mcp-token"


@pytest.fixture
def mcp_token(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("BONDFOUNDRY_MCP_AUTH_TOKEN", MCP_TOKEN)
    return MCP_TOKEN


async def test_router_sends_configured_token(mcp_token, governed_engine) -> None:
    """With the token set on both sides, the router authenticates and books."""
    decision = await _router(governed_engine).route_new_order(_order(), session=_session())
    assert decision.decision == "Allow"
    assert len(governed_engine.rows) == 1


@pytest.mark.parametrize("token", ["", "wrong-token"])
async def test_router_without_valid_token_is_refused(mcp_token, governed_engine, token) -> None:
    decision = await _router(governed_engine, mcp_auth_token=token).route_new_order(
        _order(), session=_session()
    )
    assert decision.accepted is False
    assert "401" in (decision.reject_reason or "")
    assert governed_engine.rows == []
    assert governed_engine.audit == []


async def test_router_rejects_unreachable_server() -> None:
    router = OrderRouter(mcp_url="http://127.0.0.1:1/mcp", timeout=10.0)
    decision = await router.route_new_order(_order(), session=_session())
    assert decision.accepted is False
    assert decision.pending is False
    assert decision.decision is None
    assert "transport" in (decision.reject_reason or "").lower()


async def test_router_rejects_wrong_endpoint(governed_engine) -> None:
    # The old router posted to /tools/call, which the server doesn't serve.
    router = OrderRouter(
        mcp_url=f"{ENGINE_BASE}/tools/call",
        http_client_factory=governed_engine.client_factory(),
    )
    decision = await router.route_new_order(_order(), session=_session())
    assert decision.accepted is False
    assert governed_engine.rows == []


async def test_router_rejects_unrecognised_result() -> None:
    """A 200 with a result of unknown shape is rejected, never treated as Allow."""
    # Same transport settings as the governed server's build_app.
    stand_in = FastMCP("not-governed", host="0.0.0.0", stateless_http=True, json_response=True)

    @stand_in.tool(name="create_trade")
    def create_trade(
        portfolio_id: str, isin: str, side: str, quantity: str, price: str, trade_date: str
    ) -> dict[str, Any]:
        return {"status": "ok"}

    app = stand_in.streamable_http_app()

    def factory(headers: dict[str, str]) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ENGINE_BASE, headers=headers
        )

    async with stand_in.session_manager.run():
        router = OrderRouter(mcp_url=f"{ENGINE_BASE}/mcp", http_client_factory=factory)
        decision = await router.route_new_order(_order(), session=_session())
    assert decision.accepted is False
    assert "unrecognised" in (decision.reject_reason or "")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"requires_human_approval": True, "requires_two_approvers": True, "sig": "v1:x"},
            "RequireDualHumanApproval",
        ),
        ({"requires_human_approval": True, "sig": "v1:x"}, "RequireHumanApproval"),
        ({"requires_human_approval": True}, None),  # unsigned envelope
        ({"id": 7, "isin": "US912828N225"}, "Allow"),
        ({}, None),
    ],
)
def test_decision_from_tool_payload(payload: dict[str, Any], expected: str | None) -> None:
    decision = decision_from_tool_payload(payload)
    assert decision.decision == expected
    assert decision.accepted is (expected is not None)


# ---------------------------------------------------------------------------
# Approval resolution against the real agent service
# ---------------------------------------------------------------------------


def _approval_router(engine: Any, agent: Any) -> OrderRouter:
    """Router whose HTTP clients reach the engine and agent apps by host."""
    return OrderRouter(
        mcp_url=f"{ENGINE_BASE}/mcp",
        approvals_url=AGENT_BASE,
        http_client_factory=agent.client_factory(engine),
    )


_FIX_HEADERS = {"X-Actor-Id": "engine:fix:oms01", "X-Tenant-Id": "demo"}

_BIG_ORDER_ARGS = {
    "portfolio_id": "demo:treasury",
    "isin": "US912828N225",
    "side": "BUY",
    "quantity": "2000000",
    "price": "99.5",
    "trade_date": "2026-05-27",
    "rationale": "FIX order C-9 from OMS01",
}


async def test_approval_resolution_books_trade(governed_engine, agent) -> None:
    governed_engine.roles[("human:alice", "demo:treasury")] = "trader"
    router = _approval_router(governed_engine, agent)

    pending = await router.route_new_order(
        _order(qty="2000000", cl_ord_id="C-9"), session=_session()
    )
    assert pending.pending is True and pending.approval_id is not None

    resolved = await router.resolve_approval(
        approval_id=pending.approval_id, approver_actor_id="human:alice", tenant_id="demo"
    )

    assert resolved.decision == "Allow"
    assert resolved.accepted is True
    assert resolved.pending is False
    (trade,) = governed_engine.rows
    assert resolved.booked_trade_id == str(trade.id)
    assert trade.quantity == Decimal("2000000")


async def test_approval_rejection_rejects_order(governed_engine, agent) -> None:
    router = _approval_router(governed_engine, agent)
    pending = await router.route_new_order(_order(qty="2000000"), session=_session())
    assert pending.approval_id is not None

    resolved = await router.resolve_approval(
        approval_id=pending.approval_id,
        approver_actor_id="human:alice",
        tenant_id="demo",
        decision="reject",
    )

    assert resolved.accepted is False
    assert resolved.reject_reason == "approval rejected"
    assert governed_engine.rows == []


async def test_dual_approval_waits_for_second_approver(governed_engine, agent) -> None:
    governed_engine.roles[("human:bob", "demo:treasury")] = "trader"
    router = _approval_router(governed_engine, agent)
    pending = await router.route_new_order(_order(qty="2000000"), session=_session())
    assert pending.approval_envelope is not None
    agent.seed(
        "apr-3", {**pending.approval_envelope, "requires_two_approvers": True}, _BIG_ORDER_ARGS
    )

    first = await router.resolve_approval(
        approval_id="apr-3", approver_actor_id="human:alice", tenant_id="demo"
    )
    assert first.pending is True and first.accepted is True
    assert governed_engine.rows == []

    second = await router.resolve_approval(
        approval_id="apr-3", approver_actor_id="human:bob", tenant_id="demo"
    )
    assert second.accepted is True and second.pending is False
    assert second.booked_trade_id is not None


async def test_unknown_approval_is_rejected(governed_engine, agent) -> None:
    router = _approval_router(governed_engine, agent)
    resolved = await router.resolve_approval(
        approval_id="does-not-exist", approver_actor_id="human:alice", tenant_id="demo"
    )
    assert resolved.accepted is False
    assert "404" in (resolved.reject_reason or "")


async def test_unreachable_approval_service_is_rejected() -> None:
    router = OrderRouter(approvals_url="http://127.0.0.1:1", timeout=10.0)
    resolved = await router.resolve_approval(
        approval_id="apr-1", approver_actor_id="human:alice", tenant_id="demo"
    )
    assert resolved.accepted is False
    assert "approval resolution failed" in (resolved.reject_reason or "")


# ---------------------------------------------------------------------------
# Approval status (what the acceptor polls) and the queue's checks
# ---------------------------------------------------------------------------


async def _status(router: OrderRouter, approval_id: str) -> Any:
    return await router.approval_status(
        approval_id=approval_id, actor_id="engine:fix:oms01", tenant_id="demo"
    )


async def test_approval_status_follows_approval(governed_engine, agent) -> None:
    governed_engine.roles[("human:alice", "demo:treasury")] = "trader"
    router = _approval_router(governed_engine, agent)
    pending = await router.route_new_order(_order(qty="2000000"), session=_session())
    assert pending.approval_id is not None

    waiting = await _status(router, pending.approval_id)
    assert waiting.pending is True and waiting.decision == "RequireHumanApproval"

    await router.resolve_approval(
        approval_id=pending.approval_id, approver_actor_id="human:alice", tenant_id="demo"
    )
    done = await _status(router, pending.approval_id)
    assert done.accepted is True and done.pending is False
    (trade,) = governed_engine.rows
    assert done.booked_trade_id == str(trade.id)


async def test_approval_status_reports_rejection(governed_engine, agent) -> None:
    router = _approval_router(governed_engine, agent)
    pending = await router.route_new_order(_order(qty="2000000"), session=_session())
    assert pending.approval_id is not None
    await router.resolve_approval(
        approval_id=pending.approval_id,
        approver_actor_id="human:alice",
        tenant_id="demo",
        decision="reject",
    )
    done = await _status(router, pending.approval_id)
    assert done.accepted is False and done.pending is False
    assert done.reject_reason == "approval rejected"


async def test_approval_status_reports_expiry(governed_engine, agent) -> None:
    router = _approval_router(governed_engine, agent)
    pending = await router.route_new_order(_order(qty="2000000"), session=_session())
    assert pending.approval_id is not None
    agent.set_state(pending.approval_id, "EXPIRED")
    done = await _status(router, pending.approval_id)
    assert done.accepted is False and done.pending is False
    assert done.reject_reason == "approval expired"


async def test_approval_status_hides_other_tenants(governed_engine, agent) -> None:
    router = _approval_router(governed_engine, agent)
    pending = await router.route_new_order(_order(qty="2000000"), session=_session())
    assert pending.approval_id is not None
    other = await router.approval_status(
        approval_id=pending.approval_id, actor_id="engine:fix:oms01", tenant_id="other"
    )
    assert other.accepted is False
    assert "not in the approval queue" in (other.reject_reason or "")


async def _register(
    engine: Any, agent: Any, envelope: dict[str, Any], tool_args: dict[str, Any]
) -> httpx.Response:
    async with agent.client_factory(engine)(_FIX_HEADERS) as http:
        return await http.post(
            f"{AGENT_BASE}/approvals", json={"envelope": envelope, "tool_args": tool_args}
        )


async def _held_envelope(engine: Any) -> dict[str, Any]:
    # The router without an agent: just the engine's answer.
    payload_router = _router(engine)
    result = await payload_router._call_tool("create_trade", _BIG_ORDER_ARGS, headers=_FIX_HEADERS)
    envelope = result.structuredContent
    assert isinstance(envelope, dict) and envelope["requires_human_approval"] is True
    return envelope


@pytest.mark.parametrize(
    ("tamper", "detail"),
    [
        (lambda env, args: ({**env, "requires_two_approvers": True}, args), "not signed"),
        (lambda env, args: ({k: v for k, v in env.items() if k != "sig"}, args), "not signed"),
        (lambda env, args: (env, {**args, "quantity": "20000000"}), "notional"),
        (lambda env, args: (env, {**args, "portfolio_id": "demo:other"}), "portfolio_id"),
    ],
)
async def test_queue_refuses_tampered_registration(governed_engine, agent, tamper, detail) -> None:
    envelope, args = tamper(await _held_envelope(governed_engine), dict(_BIG_ORDER_ARGS))
    response = await _register(governed_engine, agent, envelope, args)
    assert response.status_code == 400
    assert detail in response.json()["detail"]


async def test_queue_refuses_duplicate_registration(governed_engine, agent) -> None:
    envelope = await _held_envelope(governed_engine)
    first = await _register(governed_engine, agent, envelope, _BIG_ORDER_ARGS)
    assert first.status_code == 201
    again = await _register(governed_engine, agent, envelope, _BIG_ORDER_ARGS)
    assert again.status_code == 409
