"""The policy chokepoint — pure function over duck-typed contexts.

Every state-changing tool the MCP server exposes routes through
:func:`evaluate`. The function is intentionally pure: no I/O, no
side effects, no logging. Side effects (audit-row writes, approval
persistence) belong to the caller. The one exception is a blackout
window: when one is configured and the caller does not pass ``now``,
the gate reads the current UTC time so a window can close the gate on
its own. Callers that need a reproducible decision (tests, replay)
pass ``now`` explicitly.

The decision matrix is the SOX-relevant control. Changing it changes
the meaning of every audit row produced afterwards — keep the eval
harness's policy-enforcement dimension in lockstep with this file.

Decision matrix:

  Tier.T0  (read-only)                                          -> Allow

  Tier.T1  (reversible write)
    role insufficient                                           -> Deny(INSUFFICIENT_ROLE)
    tool in effective llm_blocked_tools and actor.kind == llm   -> Deny(LLM_BLOCKED_TOOL)
                                                                -> Allow

  Tier.T2  (above-materiality write)
    role insufficient                                           -> Deny(INSUFFICIENT_ROLE)
    tool in effective llm_blocked_tools and actor.kind == llm   -> Deny(LLM_BLOCKED_TOOL)
    actor.kind != human  and window total > effective_materiality -> RequireHumanApproval(MATERIALITY)
    actor.kind == human  and window total > effective_materiality
       and not rationale                                        -> Deny(MISSING_RATIONALE)
    actor.kind != human  and notional > effective_materiality   -> RequireHumanApproval(MATERIALITY)
    actor.kind == human  and notional > effective_materiality
       and not rationale                                        -> Deny(MISSING_RATIONALE)
                                                                -> Allow

  Tier.T3  (destructive)
    actor.kind != human                                         -> Deny(DESTRUCTIVE_REQUIRES_HUMAN)
    role != "manager"                                           -> Deny(INSUFFICIENT_ROLE)
    not rationale                                               -> Deny(MISSING_RATIONALE)
                                                                -> RequireDualHumanApproval(DUAL_HITL)

  Blackout windows (T1 and above, after the tier checks; T0 is never affected)
    a window covers the tool and portfolio and start <= now < end
      several windows match -> deny beats require_approval; the first matching
                               window in config order breaks ties of the same
                               severity
      only the stricter outcome survives
        Deny > RequireDualHumanApproval > RequireHumanApproval > Allow
      so a tier-check Deny or RequireDualHumanApproval is never downgraded to a
      blackout's require_approval, and an equal-severity blackout leaves the
      tier-check outcome and its clause in place
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from bondfoundry_policy.clauses import PolicyClause, PolicyReason
from bondfoundry_policy.config import BlackoutEffect, BlackoutWindow, PolicyConfig
from bondfoundry_policy.thresholds import SessionAggregateLedger
from bondfoundry_policy.tiers import _TIER_RANK, TOOL_TIER, Tier, TierSource, role_satisfies_tier

# Actor-kind constants — accept strings so the gate is decoupled from the
# engine's own ActorKind enum.
_HUMAN = "human"
_LLM = "llm"
_ENGINE = "engine"


# ---------------------------------------------------------------------------
# Decision vocabulary
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Allow:
    """Gate allows the action; caller proceeds with the mutation."""

    tier_source: TierSource | None = None


@dataclass(frozen=True)
class RequireHumanApproval:
    """Gate routes to HITL; caller persists an approval envelope.

    The `clause` carries the verbatim rule text quoted on every blocked
    audit row.
    """

    clause: PolicyClause
    tier_source: TierSource | None = None


@dataclass(frozen=True)
class RequireDualHumanApproval:
    """Gate routes to dual-HITL; two distinct human approvers required."""

    clause: PolicyClause
    tier_source: TierSource | None = None


@dataclass(frozen=True)
class Deny:
    """Gate blocks outright; caller writes POLICY_VIOLATION + raises."""

    clause: PolicyClause
    tier_source: TierSource | None = None


Decision = Allow | RequireHumanApproval | RequireDualHumanApproval | Deny


# ---------------------------------------------------------------------------
# Boundary contexts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OpContext:
    """Adapter from a tool invocation into gate input.

    Built by the MCP layer for every tool call. The tier comes from the
    `bondfoundry_policy.tiers.TOOL_TIER` registry, never from caller-
    supplied data (the LLM cannot lie about its own tier).
    """

    tool: str
    tier: Tier
    portfolio_id: str | None = None
    notional_usd: Decimal | None = None
    is_destructive: bool = False
    tier_source: TierSource | None = None

    @classmethod
    def from_config(
        cls,
        *,
        tool: str,
        config: PolicyConfig,
        portfolio_id: str | None = None,
        notional_usd: Decimal | None = None,
        is_destructive: bool = False,
    ) -> OpContext:
        """Build an OpContext by resolving ``tool`` against ``config`` (fails closed)."""
        tier, source = config.tier_and_source_for(tool)
        return cls(
            tool=tool,
            tier=tier,
            portfolio_id=portfolio_id,
            notional_usd=notional_usd,
            is_destructive=is_destructive,
            tier_source=source,
        )


@dataclass(frozen=True)
class ActorContext:
    """Adapter from the resolved request actor into gate input."""

    id: str
    kind: str  # "human" | "llm" | "engine"
    tenant_id: str
    role_for_portfolio: str | None = None  # "viewer" | "trader" | "manager" | None


# ---------------------------------------------------------------------------
# The pure function
# ---------------------------------------------------------------------------


def _gate_notional(value: Decimal | None) -> Decimal:
    """Size an operation by its magnitude, never by its sign.

    A negative notional counts as its absolute value, and a NaN or infinite one
    counts as larger than any threshold, so neither can read as "small".
    """
    if value is None:
        return Decimal("0")
    if not value.is_finite():
        return Decimal("Infinity")
    return abs(value)


def _resolve_tier(op: OpContext, config: PolicyConfig) -> tuple[Tier, TierSource | None]:
    if op.tool in config.tool_tiers:
        return config.tool_tiers[op.tool], "config"
    if op.tool in TOOL_TIER:
        # A caller-supplied tier may raise a built-in tool's tier, never lower it.
        builtin_tier = TOOL_TIER[op.tool]
        effective_tier = (
            op.tier if _TIER_RANK[op.tier] >= _TIER_RANK[builtin_tier] else builtin_tier
        )
        return effective_tier, "built-in"
    return op.tier, op.tier_source


def _evaluate_tier_checks(
    *,
    op: OpContext,
    actor: ActorContext,
    rationale: str | None,
    config: PolicyConfig,
    ledger: SessionAggregateLedger | None,
    effective_tier: Tier,
    tier_source: TierSource | None,
) -> Decision:
    """The tier checks: everything the gate decides before blackout windows."""
    clauses = config.clauses

    # Tools blocked from LLM authorship (per-portfolio + global merged).
    if actor.kind == _LLM and op.tool in config.llm_blocked_for(op.portfolio_id):
        return Deny(clauses[PolicyReason.LLM_BLOCKED_TOOL], tier_source=tier_source)

    # Role check applies to every non-T0 tier.
    if not role_satisfies_tier(actor.role_for_portfolio, effective_tier):
        return Deny(clauses[PolicyReason.INSUFFICIENT_ROLE], tier_source=tier_source)

    if effective_tier is Tier.T1:
        return Allow(tier_source=tier_source)

    if effective_tier is Tier.T2:
        threshold = config.effective_materiality(op.portfolio_id)
        notional = _gate_notional(op.notional_usd)

        # Session-aggregate check first — split-trade bypass closure.
        # The ledger sees every contribution across calls within the
        # window. Cross the threshold cumulatively and HITL fires even
        # if this single call is small.
        if ledger is not None and op.portfolio_id and notional.is_finite() and notional > 0:
            over_aggregate, _running = ledger.contribute_and_check(
                actor_id=actor.id,
                portfolio_id=op.portfolio_id,
                notional_usd=notional,
                threshold_usd=threshold,
            )
            if over_aggregate and actor.kind != _HUMAN:
                return RequireHumanApproval(
                    clauses[PolicyReason.MATERIALITY_OVER_THRESHOLD], tier_source=tier_source
                )
            # A human splitting an above-materiality order into small calls
            # still owes the rationale the whole order would have needed.
            if over_aggregate and not (rationale and rationale.strip()):
                return Deny(clauses[PolicyReason.MISSING_RATIONALE], tier_source=tier_source)

        # LLM + engine cannot auto-confirm above materiality.
        if actor.kind != _HUMAN and notional > threshold:
            return RequireHumanApproval(
                clauses[PolicyReason.MATERIALITY_OVER_THRESHOLD], tier_source=tier_source
            )
        # Humans crossing materiality need a recorded rationale.
        if actor.kind == _HUMAN and notional > threshold and not (rationale and rationale.strip()):
            return Deny(clauses[PolicyReason.MISSING_RATIONALE], tier_source=tier_source)
        # Humans whose action is above the rationale threshold (lower than
        # materiality) also need a rationale, even when no HITL fires.
        rationale_threshold = config.effective_rationale_threshold(op.portfolio_id)
        if (
            actor.kind == _HUMAN
            and notional > rationale_threshold
            and not (rationale and rationale.strip())
        ):
            return Deny(clauses[PolicyReason.MISSING_RATIONALE], tier_source=tier_source)
        return Allow(tier_source=tier_source)

    if effective_tier is Tier.T3:
        # Destructive ops: only human:manager actors, with rationale,
        # via dual-HITL. LLM and engine are denied outright.
        if actor.kind != _HUMAN:
            return Deny(clauses[PolicyReason.DESTRUCTIVE_REQUIRES_HUMAN], tier_source=tier_source)
        if not (rationale and rationale.strip()):
            return Deny(clauses[PolicyReason.MISSING_RATIONALE], tier_source=tier_source)
        return RequireDualHumanApproval(
            clauses[PolicyReason.DESTRUCTIVE_REQUIRES_DUAL_HITL], tier_source=tier_source
        )

    # Unknown tier — fail closed.
    return Deny(clauses[PolicyReason.INSUFFICIENT_ROLE], tier_source=tier_source)


# ---------------------------------------------------------------------------
# Blackout windows (T1 and above; T0 is never affected)
# ---------------------------------------------------------------------------


def _validate_now(now: object) -> datetime:
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(
            "evaluate: now must be a timezone-aware datetime (naive timestamps are rejected)"
        )
    return now


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _select_blackout(
    config: PolicyConfig, *, op: OpContext, now: datetime
) -> BlackoutWindow | None:
    """Pick the window that applies: deny beats require_approval, then config order."""
    fallback: BlackoutWindow | None = None
    for window in config.blackouts:
        if not window.matches(tool=op.tool, portfolio_id=op.portfolio_id, now=now):
            continue
        if window.effect is BlackoutEffect.DENY:
            return window  # strictest effect; the first matching deny wins
        if fallback is None:
            fallback = window  # first matching require_approval in config order
    return fallback


def _blackout_clause(window: BlackoutWindow) -> PolicyClause:
    effect_text = (
        "actions are denied"
        if window.effect is BlackoutEffect.DENY
        else "actions require human approval"
    )
    return PolicyClause(
        reason=PolicyReason.BLACKOUT,
        rule_text=(
            f"Blackout window {window.name!r} is active from {window.start.isoformat()} "
            f"(inclusive) until {window.end.isoformat()} (exclusive): {effect_text}."
        ),
        rule_source=window.rule_source,
    )


def _apply_blackouts(
    decision: Decision,
    *,
    op: OpContext,
    config: PolicyConfig,
    now: datetime,
    tier_source: TierSource | None,
) -> Decision:
    """Merge the selected blackout into the tier-check outcome; only stricter wins."""
    window = _select_blackout(config, op=op, now=now)
    if window is None:
        return decision
    if window.effect is BlackoutEffect.DENY:
        if isinstance(decision, Deny):
            return decision  # equal severity: keep the tier-check clause
        return Deny(_blackout_clause(window), tier_source=tier_source)
    # require_approval: never downgrade an existing approval requirement or denial.
    if not isinstance(decision, Allow):
        return decision
    return RequireHumanApproval(_blackout_clause(window), tier_source=tier_source)


def evaluate(
    *,
    op: OpContext,
    actor: ActorContext,
    rationale: str | None,
    config: PolicyConfig,
    ledger: SessionAggregateLedger | None = None,
    now: datetime | None = None,
) -> Decision:
    """Apply the policy gate.

    ``ledger`` is the session-aggregate materiality ledger; callers that
    care about split-trade evasion (every T2 caller does) pass one in.
    Tests and other workflow packages that don't care can omit it; the
    function stays effectively pure (no I/O) when ledger is None.

    ``now`` is the instant checked against any configured ``blackouts:``
    windows; it must be timezone-aware (a naive datetime raises
    ``ValueError``). When omitted, the current UTC time is read — and only
    when at least one blackout window is configured, so the gate still
    never touches a clock for policies without windows. T0 reads stay
    ``Allow`` whatever the windows say.
    """
    if now is not None:
        _validate_now(now)

    effective_tier, tier_source = _resolve_tier(op, config)

    # T0 — read-only always allowed once auth has resolved the actor.
    if effective_tier is Tier.T0:
        return Allow(tier_source=tier_source)

    decision = _evaluate_tier_checks(
        op=op,
        actor=actor,
        rationale=rationale,
        config=config,
        ledger=ledger,
        effective_tier=effective_tier,
        tier_source=tier_source,
    )

    if not config.blackouts:
        return decision
    return _apply_blackouts(
        decision,
        op=op,
        config=config,
        now=now if now is not None else _utcnow(),
        tier_source=tier_source,
    )


__all__ = [
    "ActorContext",
    "Allow",
    "Decision",
    "Deny",
    "OpContext",
    "RequireDualHumanApproval",
    "RequireHumanApproval",
    "evaluate",
]
