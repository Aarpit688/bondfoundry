"""Adapter that runs ``bondfoundry_policy.evaluate`` over engine state.

Every state-mutating MCP tool calls :func:`enforce` first, which:

1. Resolves the active actor + tenant from contextvars
2. Looks up the portfolio role from ``actor_portfolio_access``
3. Builds an :class:`OpContext` + :class:`ActorContext`
4. Calls :func:`bondfoundry_policy.evaluate`
5. Writes the appropriate audit row (``TOOL_INVOKE`` + ``TOOL_ALLOW``,
   ``POLICY_VIOLATION``, or ``APPROVAL_REQUESTED``)
6. Returns the decision (or raises on Deny)
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from types import TracebackType

from bondfoundry_policy import (
    ActorContext,
    Allow,
    Decision,
    Deny,
    OpContext,
    PolicyConfig,
    RequireDualHumanApproval,
    RequireHumanApproval,
    Tier,
    evaluate,
    tier_for_tool,
)
from bondfoundry_policy.catalog import framework_ref_for
from bondfoundry_policy.envelope import sign_envelope
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit.chain import insert_chained
from ..models import (
    Actor,
    ActorPortfolioAccess,
    AuditEvent,
    AuditEventType,
)
from ..policy_ledger import default_ledger
from .auth import actor_id_var, resolve_or_provision, tenant_id_var

logger = logging.getLogger("bondfoundry.mcp_server.gate")


class PolicyViolation(Exception):
    """Raised when the gate returns a Deny."""

    def __init__(self, envelope: dict):
        super().__init__(envelope.get("policy_violation", {}).get("reason", "DENY"))
        self.envelope = envelope


async def _add_chained(session: AsyncSession, event: AuditEvent) -> None:
    """Insert + chain in one helper so every audit-row write joins the chain.

    Without this wrapper, a row added via ``session.add()`` would land
    in the DB but skip the hash chain — a silent control failure.
    """
    await insert_chained(session, event)


@dataclass
class GateOutcome:
    decision: Decision
    actor: Actor
    tenant_id: str
    role: str | None
    envelope: dict | None  # set when RequireHumanApproval or RequireDualHumanApproval
    policy_sha256: str | None = None


async def _role_for(session: AsyncSession, actor_id: str, portfolio_id: str | None) -> str | None:
    if portfolio_id is None:
        return None
    row = (
        await session.execute(
            select(ActorPortfolioAccess).where(
                ActorPortfolioAccess.actor_id == actor_id,
                ActorPortfolioAccess.portfolio_id == portfolio_id,
            )
        )
    ).scalar_one_or_none()
    return row.role.value if row else None


async def enforce(
    session: AsyncSession,
    *,
    tool: str,
    config: PolicyConfig,
    portfolio_id: str | None = None,
    notional_usd: Decimal | None = None,
    rationale: str | None = None,
    request_payload: dict | None = None,
    correlation_id: str | None = None,
) -> GateOutcome:
    """Run the policy gate + write the audit row. Raise on Deny.

    The actor and tenant come from the MCP transport's contextvars. The REST
    API resolves its caller differently and calls :func:`enforce_as`.

    Every approval envelope carries a fresh ``approval_id``, also recorded on
    the ``APPROVAL_REQUESTED`` audit row, so a caller that queues the held
    action (the agent service, the FIX gateway) can use one id end to end.
    """
    return await enforce_as(
        session,
        actor_id=actor_id_var.get(),
        tenant_id=tenant_id_var.get(),
        tool=tool,
        config=config,
        portfolio_id=portfolio_id,
        notional_usd=notional_usd,
        rationale=rationale,
        request_payload=request_payload,
        correlation_id=correlation_id,
        approval_id=uuid.uuid4().hex,
    )


async def enforce_as(
    session: AsyncSession,
    *,
    actor_id: str | None,
    tenant_id: str | None,
    tool: str,
    config: PolicyConfig,
    portfolio_id: str | None = None,
    notional_usd: Decimal | None = None,
    rationale: str | None = None,
    request_payload: dict | None = None,
    correlation_id: str | None = None,
    approval_id: str | None = None,
) -> GateOutcome:
    """Run the policy gate for an explicit actor + tenant and write the audit row.

    Same decision, ledger and audit rows as :func:`enforce`. ``approval_id``,
    when given, is recorded on an ``APPROVAL_REQUESTED`` row and in the signed
    envelope so a caller without the agent service's approval queue (the REST
    API) can hand the requester a reference to the held action.
    """
    if correlation_id is None:
        try:
            from bondfoundry.observability import correlation_id_from_trace

            correlation_id = correlation_id_from_trace()
        except Exception:
            correlation_id = None
    if not actor_id or not tenant_id:
        raise PolicyViolation(
            {
                "policy_violation": {
                    "reason": "UNAUTHENTICATED",
                    "rule_text": "Caller identity not resolved by MCP transport.",
                    "rule_source": "transport",
                }
            }
        )

    actor = await resolve_or_provision(session, actor_id, tenant_id)
    role = await _role_for(session, actor_id, portfolio_id)
    tier = tier_for_tool(tool)

    op = OpContext(
        tool=tool,
        tier=tier,
        portfolio_id=portfolio_id,
        notional_usd=notional_usd,
        is_destructive=tier is Tier.T3,
    )
    actor_ctx = ActorContext(
        id=actor.id,
        kind=actor.kind.value,
        tenant_id=tenant_id,
        role_for_portfolio=role,
    )

    # The ledger may be the database-backed store, which does blocking I/O;
    # run the (otherwise pure) gate in a worker thread.
    decision = await asyncio.to_thread(
        evaluate,
        op=op,
        actor=actor_ctx,
        rationale=rationale,
        config=config,
        ledger=default_ledger(),
    )

    # --- Audit row ---------------------------------------------------
    payload = dict(request_payload or {})
    payload.setdefault("tool", tool)
    payload.setdefault("portfolio_id", portfolio_id)
    payload.setdefault("notional_usd", str(notional_usd) if notional_usd else None)

    if isinstance(decision, Allow):
        await _add_chained(
            session,
            AuditEvent(
                tenant_id=tenant_id,
                actor_id=actor.id,
                actor_kind=actor.kind.value,
                portfolio_id=portfolio_id,
                tool=tool,
                tier=tier.value,
                event_type=AuditEventType.TOOL_INVOKE,
                notional_usd=notional_usd,
                request_payload=payload,
                rationale=rationale,
                correlation_id=correlation_id,
                framework_ref=framework_ref_for(tool).to_dict(),
                policy_sha256=config.policy_sha256,
            ),
        )
        # Audit-before-act: the TOOL_INVOKE row is durable even if the
        # handler later fails or its transaction is rolled back.
        await session.commit()
        return GateOutcome(
            decision=decision,
            actor=actor,
            tenant_id=tenant_id,
            role=role,
            envelope=None,
            policy_sha256=config.policy_sha256,
        )

    if isinstance(decision, (RequireHumanApproval, RequireDualHumanApproval)):
        unsigned: dict = {
            "requires_human_approval": True,
            "requires_two_approvers": isinstance(decision, RequireDualHumanApproval),
            "policy_violation": decision.clause.to_payload(),
            "policy_sha256": config.policy_sha256,
            "op": {
                "tool": tool,
                "tier": tier.value,
                "portfolio_id": portfolio_id,
                "notional_usd": str(notional_usd) if notional_usd else None,
            },
        }
        if approval_id is not None:
            unsigned["approval_id"] = approval_id
        envelope = sign_envelope(unsigned)
        await _add_chained(
            session,
            AuditEvent(
                tenant_id=tenant_id,
                actor_id=actor.id,
                actor_kind=actor.kind.value,
                portfolio_id=portfolio_id,
                tool=tool,
                tier=tier.value,
                event_type=AuditEventType.APPROVAL_REQUESTED,
                notional_usd=notional_usd,
                request_payload=payload,
                result=envelope,
                approval_id=approval_id,
                rule_text=decision.clause.rule_text,
                rule_source=decision.clause.rule_source,
                rationale=rationale,
                correlation_id=correlation_id,
                framework_ref=framework_ref_for(tool).to_dict(),
                policy_sha256=config.policy_sha256,
            ),
        )
        await session.commit()
        return GateOutcome(
            decision=decision,
            actor=actor,
            tenant_id=tenant_id,
            role=role,
            envelope=envelope,
            policy_sha256=config.policy_sha256,
        )

    # Deny.
    assert isinstance(decision, Deny)
    envelope = {
        "policy_violation": decision.clause.to_payload(),
        "policy_sha256": config.policy_sha256,
        "op": {"tool": tool, "tier": tier.value, "portfolio_id": portfolio_id},
    }
    await _add_chained(
        session,
        AuditEvent(
            tenant_id=tenant_id,
            actor_id=actor.id,
            actor_kind=actor.kind.value,
            portfolio_id=portfolio_id,
            tool=tool,
            tier=tier.value,
            event_type=AuditEventType.POLICY_VIOLATION,
            notional_usd=notional_usd,
            request_payload=payload,
            result=envelope,
            rule_text=decision.clause.rule_text,
            rule_source=decision.clause.rule_source,
            rationale=rationale,
            correlation_id=correlation_id,
            framework_ref=framework_ref_for(tool).to_dict(),
            policy_sha256=config.policy_sha256,
        ),
    )
    # Commit before raising: the caller's session is discarded on error, and
    # a denial that leaves no audit row would be a silent control failure.
    await session.commit()
    raise PolicyViolation(envelope)


async def record_tool_allow(
    session: AsyncSession,
    *,
    outcome: GateOutcome,
    tool: str,
    portfolio_id: str | None,
    notional_usd: Decimal | None,
    result: dict | None,
    correlation_id: str | None = None,
) -> None:
    """Write the TOOL_ALLOW row after the handler succeeds."""
    await _add_chained(
        session,
        AuditEvent(
            tenant_id=outcome.tenant_id,
            actor_id=outcome.actor.id,
            actor_kind=outcome.actor.kind.value,
            portfolio_id=portfolio_id,
            tool=tool,
            tier=tier_for_tool(tool).value,
            event_type=AuditEventType.TOOL_ALLOW,
            notional_usd=notional_usd,
            request_payload={"tool": tool},
            result=result,
            correlation_id=correlation_id,
            framework_ref=framework_ref_for(tool).to_dict(),
            policy_sha256=getattr(outcome, "policy_sha256", None),
        ),
    )


async def record_tool_fail(
    session: AsyncSession,
    *,
    outcome: GateOutcome,
    tool: str,
    portfolio_id: str | None,
    notional_usd: Decimal | None,
    exception: BaseException,
    correlation_id: str | None = None,
) -> None:
    """Write the TOOL_FAIL row after the handler raised.

    Pair with ``record_tool_allow`` in a try/finally so the audit log
    has symmetric pairs — TOOL_INVOKE is never orphaned.
    """
    await _add_chained(
        session,
        AuditEvent(
            tenant_id=outcome.tenant_id,
            actor_id=outcome.actor.id,
            actor_kind=outcome.actor.kind.value,
            portfolio_id=portfolio_id,
            tool=tool,
            tier=tier_for_tool(tool).value,
            event_type=AuditEventType.TOOL_FAIL,
            notional_usd=notional_usd,
            request_payload={"tool": tool},
            result={
                "exception_type": type(exception).__name__,
                "exception_message": str(exception)[:500],
            },
            correlation_id=correlation_id,
            framework_ref=framework_ref_for(tool).to_dict(),
            policy_sha256=getattr(outcome, "policy_sha256", None),
        ),
    )


class ToolAuditScope:
    """Context manager that pairs every TOOL_INVOKE with a TOOL_ALLOW or TOOL_FAIL.

    Use in MCP tool handlers::

        async with ToolAuditScope(session, outcome=outcome, tool="...",
                                  portfolio_id=..., notional_usd=...) as scope:
            # ... do the work ...
            scope.set_result({"key": "value"})

    On normal exit, a TOOL_ALLOW row is written with the result.
    On exception, a TOOL_FAIL row is written with the exception type +
    message, and the exception re-raises so the caller still sees it.
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        outcome: GateOutcome,
        tool: str,
        portfolio_id: str | None,
        notional_usd: Decimal | None,
        correlation_id: str | None = None,
    ) -> None:
        self.session = session
        self.outcome = outcome
        self.tool = tool
        self.portfolio_id = portfolio_id
        self.notional_usd = notional_usd
        self.correlation_id = correlation_id
        self._result: dict | None = None

    def set_result(self, result: dict | None) -> None:
        self._result = result

    async def __aenter__(self) -> ToolAuditScope:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc is None:
            await record_tool_allow(
                self.session,
                outcome=self.outcome,
                tool=self.tool,
                portfolio_id=self.portfolio_id,
                notional_usd=self.notional_usd,
                result=self._result,
                correlation_id=self.correlation_id,
            )
        else:
            # Discard the handler's partial writes; TOOL_INVOKE is already
            # committed by enforce(), so only the failure row is added here.
            await self.session.rollback()
            await self.session.refresh(self.outcome.actor)
            await record_tool_fail(
                self.session,
                outcome=self.outcome,
                tool=self.tool,
                portfolio_id=self.portfolio_id,
                notional_usd=self.notional_usd,
                exception=exc,
                correlation_id=self.correlation_id,
            )
            await self.session.commit()
