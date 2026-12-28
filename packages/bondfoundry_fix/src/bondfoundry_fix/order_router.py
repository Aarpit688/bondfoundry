"""Translate validated ``NewOrderSingle`` messages into MCP ``create_trade`` calls.

The router is the FIX equivalent of the agent loop. It books orders by
calling the governed engine's ``create_trade`` tool over MCP streamable
HTTP (the server's ``/mcp`` endpoint, JSON-RPC ``initialize`` then
``tools/call``), with the FIX session's identity in the two headers the
server reads: ``X-Actor-Id`` and ``X-Tenant-Id``. When
``BONDFOUNDRY_MCP_AUTH_TOKEN`` is set, the MCP call also carries
``Authorization: Bearer <token>`` (the approvals call to the agent does not).

``create_trade`` answers in one of three shapes, which map to a
:class:`RouterDecision`:

- the booked trade row (``{"id": ..., "isin": ..., ...}``) -> Allow, booked;
- a signed approval envelope (``{"requires_human_approval": true, ...}``)
  -> RequireHumanApproval / RequireDualHumanApproval, pending;
- a tool error carrying the policy reason -> Deny, rejected.

Anything else (transport failure, HTTP error, protocol error, a result
of unknown shape) rejects the order. The router never reports an order
as accepted unless the server said so in a shape it recognises.

A pending order is queued on the agent service (``POST /approvals``,
with the signed envelope and the ``create_trade`` arguments), the same
queue agent-proposed approvals sit in, under the ``approval_id`` the
engine put in the envelope. If it cannot be queued the order is
rejected: nobody could ever approve it.

Approval resolution goes to the agent service's
``POST /approvals/{id}/resolve`` endpoint, which owns the approval queue
and replays the original tool call as the approving human.
``GET /approvals/{id}`` reports how an approval was decided, which the
acceptor polls to send the order's final ``ExecutionReport``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import anyio
import httpx
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent

from mcp import ClientSession

from .fields import ParsedNewOrder
from .session_mapping import FixSession

DEFAULT_MCP_URL = "http://localhost:8001/mcp"
DEFAULT_APPROVALS_URL = "http://localhost:9000"

HttpClientFactory = Callable[[dict[str, str]], httpx.AsyncClient]

_APPROVAL_DECISIONS = {
    False: "RequireHumanApproval",
    True: "RequireDualHumanApproval",
}


@dataclass(frozen=True)
class RouterDecision:
    """Outcome of routing a single NewOrderSingle through the MCP gate."""

    accepted: bool
    pending: bool
    booked_trade_id: str | None = None
    approval_envelope: dict[str, Any] | None = None
    reject_reason: str | None = None
    raw_response: dict[str, Any] = field(default_factory=dict)
    # Allow / RequireHumanApproval / RequireDualHumanApproval / Deny, or
    # None when the server was not reached or its answer was not understood.
    decision: str | None = None
    # The agent-queue id of a pending order (also in the signed envelope).
    approval_id: str | None = None


def _reject(reason: str, *, decision: str | None = None, raw: Any = None) -> RouterDecision:
    return RouterDecision(
        accepted=False,
        pending=False,
        reject_reason=reason,
        raw_response=raw if isinstance(raw, dict) else {},
        decision=decision,
    )


_FIX_DATE_RE = re.compile(r"(\d{8})(?:-\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?)?")


def _fix_date_to_iso(value: str | None) -> str | None:
    """``YYYYMMDD[-HH:MM:SS[.sss]]`` (FIX UTCTimestamp / LocalMktDate) -> ``YYYY-MM-DD``."""
    if not value:
        return None
    match = _FIX_DATE_RE.fullmatch(value)
    if match is None:
        return None
    ymd = match.group(1)
    try:
        return date(int(ymd[0:4]), int(ymd[4:6]), int(ymd[6:8])).isoformat()
    except ValueError:
        return None


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(_error_text(e) for e in exc.exceptions)
    return str(exc) or type(exc).__name__


def _result_payload(result: CallToolResult) -> dict[str, Any] | None:
    """The dict a governed tool returned, from structured content or JSON text."""
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    for item in result.content:
        if isinstance(item, TextContent):
            try:
                decoded = json.loads(item.text)
            except ValueError:
                return None
            return decoded if isinstance(decoded, dict) else None
    return None


def _result_text(result: CallToolResult) -> str:
    return "\n".join(c.text for c in result.content if isinstance(c, TextContent))


def decision_from_tool_payload(payload: dict[str, Any]) -> RouterDecision:
    """Map a ``create_trade`` result dict to a :class:`RouterDecision`.

    Recognises only the two success shapes the governed tool returns; any
    other dict is rejected.
    """
    if payload.get("requires_human_approval") is True:
        if not isinstance(payload.get("sig"), str):
            return _reject("approval envelope is not signed", raw=payload)
        dual = payload.get("requires_two_approvers") is True
        approval_id = payload.get("approval_id")
        return RouterDecision(
            accepted=True,
            pending=True,
            approval_envelope=payload,
            raw_response=payload,
            decision=_APPROVAL_DECISIONS[dual],
            approval_id=approval_id if isinstance(approval_id, str) and approval_id else None,
        )
    trade_id = payload.get("id")
    if trade_id is not None and not isinstance(trade_id, bool):
        return RouterDecision(
            accepted=True,
            pending=False,
            booked_trade_id=str(trade_id),
            raw_response=payload,
            decision="Allow",
        )
    return _reject("unrecognised create_trade result", raw=payload)


class OrderRouter:
    """Books FIX orders through the governed ``create_trade`` MCP tool.

    ``mcp_url`` is the governed engine's streamable HTTP endpoint (ends in
    ``/mcp``). ``approvals_url`` is the agent service base URL that serves
    ``/approvals/*``. ``http_client_factory`` builds the HTTP client for
    each call from the identity headers; tests inject one backed by an
    in-process ASGI app.
    """

    def __init__(
        self,
        *,
        mcp_url: str = DEFAULT_MCP_URL,
        approvals_url: str = DEFAULT_APPROVALS_URL,
        timeout: float = 30.0,
        http_client_factory: HttpClientFactory | None = None,
        envelope_secret: str | None = None,
        mcp_auth_token: str | None = None,
    ) -> None:
        self._mcp_url = mcp_url.rstrip("/")
        self._approvals_url = approvals_url.rstrip("/")
        self._timeout = timeout
        self._client_factory = http_client_factory or self._default_client
        self._envelope_secret = envelope_secret
        if mcp_auth_token is None:
            mcp_auth_token = os.environ.get("BONDFOUNDRY_MCP_AUTH_TOKEN", "")
        self._mcp_auth_token = mcp_auth_token.strip() or None

    def _default_client(self, headers: dict[str, str]) -> httpx.AsyncClient:
        return httpx.AsyncClient(headers=headers, timeout=self._timeout)

    async def aclose(self) -> None:
        """Kept for callers that close the router; clients are per call."""

    async def _call_tool(
        self, name: str, arguments: dict[str, Any], *, headers: dict[str, str]
    ) -> CallToolResult:
        if self._mcp_auth_token:
            # Only the engine MCP call carries the engine's bearer token.
            headers = {**headers, "Authorization": f"Bearer {self._mcp_auth_token}"}
        with anyio.fail_after(self._timeout):
            async with (
                self._client_factory(headers) as http,
                streamable_http_client(self._mcp_url, http_client=http) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                return await session.call_tool(name, arguments)

    async def route_new_order(
        self,
        order: ParsedNewOrder,
        *,
        session: FixSession,
        rationale: str | None = None,
        citations: list[str] | None = None,
    ) -> RouterDecision:
        """Submit the order as a ``create_trade`` MCP call.

        ``citations`` is accepted for compatibility; ``create_trade`` has
        no citations argument, so it is not sent.
        """
        if "create_trade" not in session.allowed_tools:
            return _reject(
                f"FIX session {session.sender_comp_id} is not allowed to call create_trade"
            )
        if order.price is None:
            return _reject("create_trade needs a price; market orders without Price (44)")
        trade_date = _fix_date_to_iso(order.transact_time)
        if trade_date is None:
            return _reject(f"TransactTime (60) {order.transact_time!r} is not a FIX timestamp")
        settle_date: str | None = None
        if order.settl_date is not None:
            settle_date = _fix_date_to_iso(order.settl_date)
            if settle_date is None:
                return _reject(f"SettlDate (64) {order.settl_date!r} is not a FIX date")
        args: dict[str, Any] = {
            "portfolio_id": session.portfolio_id,
            "isin": order.isin,
            "side": order.side,
            "quantity": str(order.quantity),
            "price": str(order.price),
            "trade_date": trade_date,
            "rationale": rationale or f"FIX order {order.cl_ord_id} from {session.sender_comp_id}",
        }
        if settle_date is not None:
            args["settle_date"] = settle_date
        headers = {"X-Actor-Id": session.fix_actor_id, "X-Tenant-Id": session.tenant_id}

        try:
            result = await self._call_tool("create_trade", args, headers=headers)
        except Exception as exc:  # transport, HTTP status, JSON-RPC or timeout
            return _reject(f"MCP transport error: {_error_text(exc)}"[:500])

        if result.isError:
            # The gate's Deny comes back as a tool error with the policy reason.
            return _reject(
                _result_text(result) or "create_trade failed",
                decision="Deny",
                raw=result.model_dump(mode="json"),
            )
        payload = _result_payload(result)
        if payload is None:
            return _reject("unrecognised create_trade result", raw=result.model_dump(mode="json"))
        decision = decision_from_tool_payload(payload)
        if decision.pending:
            return await self._queue_approval(decision, args, headers=headers)
        return decision

    async def _queue_approval(
        self, decision: RouterDecision, args: dict[str, Any], *, headers: dict[str, str]
    ) -> RouterDecision:
        """Put a held order in the agent service's approval queue.

        Fails closed: an order that is not in the queue can never be
        approved, so it is rejected rather than left PendingNew forever.
        """
        envelope = decision.approval_envelope or {}
        if decision.approval_id is None:
            return _reject("approval envelope has no approval_id", raw=envelope)
        try:
            async with self._client_factory(headers) as http:
                response = await http.post(
                    f"{self._approvals_url}/approvals",
                    json={"envelope": envelope, "tool_args": args},
                )
        except httpx.HTTPError as exc:
            return _reject(f"approval queue unavailable: {_error_text(exc)}"[:500], raw=envelope)
        if response.status_code != 201:
            return _reject(
                f"approval queue refused the order: HTTP {response.status_code}: "
                f"{response.text[:200]}",
                raw=envelope,
            )
        return decision

    async def approval_status(
        self, *, approval_id: str, actor_id: str, tenant_id: str
    ) -> RouterDecision:
        """How the agent service has decided ``approval_id`` so far.

        Returns a pending decision while the approval waits for a human (or
        a second human), and the final outcome once it is resolved or has
        expired. Raises :class:`httpx.HTTPError` (or ``ValueError`` on a
        non-JSON body) when the agent service can't be asked, so a caller
        polling it can try again.
        """
        headers = {"X-Actor-Id": actor_id, "X-Tenant-Id": tenant_id}
        async with self._client_factory(headers) as http:
            response = await http.get(f"{self._approvals_url}/approvals/{approval_id}")
        if response.status_code == 404:
            return _reject("approval is not in the approval queue")
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("approval status is not a JSON object")
        state = body.get("state")
        if state in ("PENDING", "AWAIT_SECOND"):
            dual = body.get("requires_two_approvers") is True
            return RouterDecision(
                accepted=True,
                pending=True,
                raw_response=body,
                decision=_APPROVAL_DECISIONS[dual],
                approval_id=approval_id,
            )
        if state == "EXPIRED":
            return _reject("approval expired", decision="Deny", raw=body)
        if state == "RESOLVED" and body.get("action") == "rejected":
            return _reject("approval rejected", decision="Deny", raw=body)
        return _outcome_of_rerun(body)

    async def resolve_approval(
        self,
        *,
        approval_id: str,
        approver_actor_id: str,
        tenant_id: str,
        decision: str = "approve",
        rationale: str = "Resolved through the FIX approval flow-back",
    ) -> RouterDecision:
        """Approve or reject a pending approval on the agent service.

        Calls ``POST {approvals_url}/approvals/{approval_id}/resolve``. On
        approve the agent service replays the original tool call as the
        approving human and returns its result. The agent service only
        knows approvals in its own queue; an unknown id is a 404 and the
        order is rejected.
        """
        if decision not in ("approve", "reject"):
            return _reject(f"unknown approval decision {decision!r}")
        headers = {"X-Actor-Id": approver_actor_id, "X-Tenant-Id": tenant_id}
        try:
            async with self._client_factory(headers) as http:
                response = await http.post(
                    f"{self._approvals_url}/approvals/{approval_id}/resolve",
                    json={"action": decision, "rationale": rationale},
                )
            body = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError) as exc:
            return _reject(f"approval resolution failed: {_error_text(exc)}")
        if not isinstance(body, dict):
            return _reject(
                f"approval resolution failed: HTTP {response.status_code}: {response.text[:200]}"
            )

        state = body.get("state")
        if state == "AWAIT_SECOND":
            return RouterDecision(
                accepted=True,
                pending=True,
                raw_response=body,
                decision="RequireDualHumanApproval",
            )
        if state == "RESOLVED" and body.get("action") == "rejected":
            return _reject("approval rejected", decision="Deny", raw=body)
        return _outcome_of_rerun(body)


def _outcome_of_rerun(body: dict[str, Any]) -> RouterDecision:
    """Map the result of an approved approval's ``create_trade`` rerun."""
    result = body.get("result")
    if body.get("state") == "RESOLVED" and isinstance(result, dict):
        outcome = decision_from_tool_payload(result)
        if outcome.accepted and not outcome.pending:
            return RouterDecision(
                accepted=True,
                pending=False,
                booked_trade_id=outcome.booked_trade_id,
                raw_response=body,
                decision="Allow",
            )
        text = result.get("text")
        reason = text if isinstance(text, str) else "approved rerun did not book the trade"
        return _reject(reason, raw=body)
    return _reject("unrecognised approval resolution response", raw=body)


__all__ = ["DEFAULT_APPROVALS_URL", "DEFAULT_MCP_URL", "OrderRouter", "RouterDecision"]
