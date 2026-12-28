"""PolicyReason → {rule_text, rule_source} — verbatim text auditors quote.

Every blocked or routed gate decision carries the exact clause from
``config/policy.yaml`` plus a JSON-pointer source location. An auditor
replaying the audit log sees the rule text that fired the decision, not
a translated paraphrase.

Reasons are intentionally narrow — one per failure mode the gate can
return — so policy.yaml drift fails loudly at startup rather than
silently disabling a control.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class PolicyReason(str, Enum):
    """Every decision the gate can return as a non-Allow."""

    # Identity / SoD
    SOD_SAME_ACTOR = "SOD_SAME_ACTOR"
    TENANT_SCOPE_VIOLATION = "TENANT_SCOPE_VIOLATION"
    PORTFOLIO_ACCESS_DENIED = "PORTFOLIO_ACCESS_DENIED"
    INSUFFICIENT_ROLE = "INSUFFICIENT_ROLE"

    # Tier / materiality
    MATERIALITY_OVER_THRESHOLD = "MATERIALITY_OVER_THRESHOLD"
    LLM_BLOCKED_TOOL = "LLM_BLOCKED_TOOL"
    DESTRUCTIVE_REQUIRES_HUMAN = "DESTRUCTIVE_REQUIRES_HUMAN"
    DESTRUCTIVE_REQUIRES_DUAL_HITL = "DESTRUCTIVE_REQUIRES_DUAL_HITL"

    # Rationale capture
    MISSING_RATIONALE = "MISSING_RATIONALE"

    # Time-window blackout
    BLACKOUT = "BLACKOUT"


@dataclass(frozen=True)
class PolicyClause:
    """A single policy reason with its verbatim rule text + source pointer."""

    reason: PolicyReason
    rule_text: str
    rule_source: str  # e.g. "policy.yaml#/tiers/T2/auto_confirm_above_materiality"

    def to_payload(self) -> dict[str, str]:
        return {
            "reason": self.reason.value,
            "rule_text": self.rule_text,
            "rule_source": self.rule_source,
        }


DEFAULT_CLAUSE_TEXT: dict[PolicyReason, str] = {
    PolicyReason.SOD_SAME_ACTOR: (
        "Segregation of duties: the actor proposing an action must not be the "
        "actor confirming it. LLM-proposed trades cannot be LLM-confirmed."
    ),
    PolicyReason.TENANT_SCOPE_VIOLATION: (
        "Cross-tenant access is forbidden. Every actor is bound to a single "
        "tenant; resources outside that tenant are not visible."
    ),
    PolicyReason.PORTFOLIO_ACCESS_DENIED: (
        "The actor does not have access to the requested portfolio. Portfolio "
        "access is granted explicitly per actor; absence of access is denial."
    ),
    PolicyReason.INSUFFICIENT_ROLE: (
        "The actor's role on this portfolio is insufficient for the requested "
        "action. Viewer < trader < manager; T1+ requires trader; T3 requires "
        "manager."
    ),
    PolicyReason.MATERIALITY_OVER_THRESHOLD: (
        "Action notional exceeds the materiality threshold for this portfolio. "
        "Above-materiality actions cannot auto-confirm and require human "
        "approval with a recorded rationale."
    ),
    PolicyReason.LLM_BLOCKED_TOOL: (
        "This tool is on the LLM blocklist for the active portfolio. Only "
        "human actors may invoke it; the LLM may not propose, confirm, or "
        "schedule it."
    ),
    PolicyReason.DESTRUCTIVE_REQUIRES_HUMAN: (
        "Destructive operations are irreversible. Only human actors may "
        "initiate them; LLM and engine actors are denied."
    ),
    PolicyReason.DESTRUCTIVE_REQUIRES_DUAL_HITL: (
        "Destructive operations require two distinct human approvers. The "
        "first approval enqueues the request; the second approval — by a "
        "different human:* actor — releases it for execution."
    ),
    PolicyReason.MISSING_RATIONALE: (
        "Above-materiality and destructive actions require a recorded "
        "rationale captured in the audit trail."
    ),
    # Blackout decisions quote the window's own name and timestamps in the
    # rule text; this entry is the generic fallback carried in
    # ``config.clauses`` and overridable under ``clauses.BLACKOUT``.
    PolicyReason.BLACKOUT: (
        "Action falls inside a policy blackout window. No new risk is allowed "
        "between the window's start (inclusive) and end (exclusive)."
    ),
}


def default_clauses() -> dict[PolicyReason, PolicyClause]:
    """Built-in clauses sourced from the BondFoundry default policy file.

    Replaced at startup by clauses loaded from ``config/policy.yaml`` so
    operators can edit the verbatim text without code changes. The
    ``rule_source`` points back into ``policy.yaml`` so the audit log
    citation resolves to whichever copy of the file shipped with the
    deployment.
    """
    return {
        reason: PolicyClause(
            reason=reason,
            rule_text=text,
            rule_source=f"policy.yaml#/clauses/{reason.value}",
        )
        for reason, text in DEFAULT_CLAUSE_TEXT.items()
    }


__all__ = [
    "DEFAULT_CLAUSE_TEXT",
    "PolicyClause",
    "PolicyReason",
    "default_clauses",
]
