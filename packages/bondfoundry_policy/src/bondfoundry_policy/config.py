"""PolicyConfig — static parameters resolved at startup, frozen at runtime.

Constructed once when ``config/policy.yaml`` loads; passed by reference
into every :func:`bondfoundry_policy.gate.evaluate` call.

Per-portfolio overrides honour the convention from multi-jurisdiction
buy-side desks: a JPY-base portfolio shouldn't be measured against a
USD-base sibling's materiality threshold.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path

import yaml

from bondfoundry_policy.clauses import (
    DEFAULT_CLAUSE_TEXT,
    PolicyClause,
    PolicyReason,
    default_clauses,
)
from bondfoundry_policy.tiers import (
    Tier,
    TierSource,
    tier_and_source_for_tool,
    tier_for_tool,
    validate_tool_tiers,
)


class BlackoutEffect(str, Enum):
    """How a matching blackout window changes the gate decision."""

    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


@dataclass(frozen=True)
class BlackoutWindow:
    """A time window in which new risk on matching actions is blocked or held.

    The window is ``[start, end)`` — start inclusive, end exclusive. Both
    endpoints are timezone-aware datetimes; instants compare correctly across
    offsets. ``tools`` / ``portfolios`` of ``None`` mean "every tool" /
    "every portfolio" (the YAML key was omitted or set to ``*``).
    """

    name: str
    start: datetime
    end: datetime
    effect: BlackoutEffect
    tools: frozenset[str] | None = None
    portfolios: frozenset[str] | None = None
    rule_source: str = "policy.yaml#/blackouts"

    def is_active(self, now: datetime) -> bool:
        """True while ``start <= now < end``."""
        return self.start <= now < self.end

    def matches(self, *, tool: str, portfolio_id: str | None, now: datetime) -> bool:
        """True when the window is active at ``now`` and covers this tool/portfolio."""
        if not self.is_active(now):
            return False
        if self.tools is not None and tool not in self.tools:
            return False
        if self.portfolios is None:
            return True
        return portfolio_id is not None and portfolio_id in self.portfolios


@dataclass(frozen=True)
class PolicyConfig:
    """Static policy parameters resolved at startup."""

    materiality_usd: Decimal
    require_rationale_above_usd: Decimal
    llm_blocked_tools: frozenset[str]
    portfolio_materiality_overrides: dict[str, Decimal] = field(default_factory=dict)
    portfolio_rationale_overrides: dict[str, Decimal] = field(default_factory=dict)
    portfolio_llm_blocked_tools: dict[str, frozenset[str]] = field(default_factory=dict)
    clauses: dict[PolicyReason, PolicyClause] = field(default_factory=default_clauses)
    tool_tiers: dict[str, Tier] = field(default_factory=dict)
    blackouts: tuple[BlackoutWindow, ...] = ()
    policy_sha256: str | None = None

    def register_tools(self, tools: Mapping[str, Tier | str]) -> PolicyConfig:
        """Return a new PolicyConfig with ``tools`` added to its per-config registry.

        Rejects lowering any built-in tool's tier and rejects registering the same
        config tool twice with different tiers.
        """
        validated = validate_tool_tiers(tools)
        for tool_name, tier in validated.items():
            if tool_name in self.tool_tiers and self.tool_tiers[tool_name] is not tier:
                raise ValueError(
                    f"tool {tool_name!r} is already registered in PolicyConfig as "
                    f"{self.tool_tiers[tool_name].value}; cannot re-register as {tier.value}"
                )
        return replace(self, tool_tiers={**self.tool_tiers, **validated})

    def tier_for(self, tool: str) -> Tier:
        """Return the tier for ``tool`` from this config or built-in defaults."""
        return tier_for_tool(tool, config_tiers=self.tool_tiers)

    def tier_and_source_for(self, tool: str) -> tuple[Tier, TierSource]:
        """Return ``(tier, source)`` for ``tool`` from this config or built-in defaults."""
        return tier_and_source_for_tool(tool, config_tiers=self.tool_tiers)

    def effective_materiality(self, portfolio_id: str | None) -> Decimal:
        """Per-portfolio materiality override → global default."""
        if portfolio_id is None:
            return self.materiality_usd
        return self.portfolio_materiality_overrides.get(portfolio_id, self.materiality_usd)

    def effective_rationale_threshold(self, portfolio_id: str | None) -> Decimal:
        if portfolio_id is None:
            return self.require_rationale_above_usd
        return self.portfolio_rationale_overrides.get(
            portfolio_id, self.require_rationale_above_usd
        )

    def llm_blocked_for(self, portfolio_id: str | None) -> frozenset[str]:
        if portfolio_id is None:
            return self.llm_blocked_tools
        per_pf = self.portfolio_llm_blocked_tools.get(portfolio_id, frozenset())
        return self.llm_blocked_tools | per_pf


def _tool_set(value: object, where: str) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset({value})
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return frozenset(value)
    raise ValueError(f"policy.yaml: {where} must be a tool name or a list of tool names")


_BLACKOUT_KEYS = frozenset({"name", "start", "end", "tools", "portfolios", "effect"})
_BLACKOUT_EFFECTS = tuple(effect.value for effect in BlackoutEffect)


def _blackout_selector(value: object, where: str) -> frozenset[str] | None:
    """Parse a blackout's ``tools`` / ``portfolios`` selector.

    Omitted, ``None``, ``*`` or ``[*]`` mean "all" and return ``None``. An
    explicit empty list is rejected so a typo cannot silently widen the rule,
    and ``[]`` stays distinct from an omitted key.
    """
    if value is None:
        return None
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = value
    else:
        raise ValueError(f"policy.yaml: {where} must be a name, a list of names, or '*'")
    if not items:
        raise ValueError(
            f"policy.yaml: {where} must not be an empty list; omit it or use '*' for all"
        )
    for item in items:
        if not item.strip():
            raise ValueError(f"policy.yaml: {where} entries must be non-empty strings")
    if "*" in items:
        return None
    return frozenset(items)


def _blackout_timestamp(value: object, where: str) -> datetime:
    """Parse a timezone-aware ISO-8601 timestamp; naive values are rejected."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                f"policy.yaml: {where} must be an ISO-8601 timestamp with a timezone offset"
            ) from exc
    else:
        raise ValueError(
            f"policy.yaml: {where} must be an ISO-8601 timestamp with a timezone offset"
        )
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            f"policy.yaml: {where} must include a timezone offset (naive timestamps are rejected)"
        )
    return parsed


def _parse_blackouts(section: object) -> tuple[BlackoutWindow, ...]:
    """Parse the ``blackouts:`` list of time-window entries."""
    if section is None:
        return ()
    if not isinstance(section, list):
        raise ValueError("policy.yaml: blackouts must be a list of window entries")
    windows: list[BlackoutWindow] = []
    for index, entry in enumerate(section):
        where = f"blackouts[{index}]"
        if not isinstance(entry, Mapping):
            raise ValueError(f"policy.yaml: {where} must be a mapping")
        unknown = sorted(set(entry) - _BLACKOUT_KEYS)
        if unknown:
            raise ValueError(
                f"policy.yaml: {where} has unknown key(s) {unknown}; "
                f"allowed keys: {sorted(_BLACKOUT_KEYS)}"
            )
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"policy.yaml: {where}.name must be a non-empty string")
        if "start" not in entry or "end" not in entry:
            raise ValueError(f"policy.yaml: {where} must define both start and end")
        start = _blackout_timestamp(entry["start"], f"{where}.start")
        end = _blackout_timestamp(entry["end"], f"{where}.end")
        if start >= end:
            raise ValueError(
                f"policy.yaml: {where} start must be before end "
                f"(got {start.isoformat()} >= {end.isoformat()})"
            )
        effect_raw = entry.get("effect")
        if not isinstance(effect_raw, str) or effect_raw not in _BLACKOUT_EFFECTS:
            raise ValueError(
                f"policy.yaml: {where}.effect must be one of {list(_BLACKOUT_EFFECTS)}; "
                f"got {effect_raw!r}"
            )
        windows.append(
            BlackoutWindow(
                name=name.strip(),
                start=start,
                end=end,
                effect=BlackoutEffect(effect_raw),
                tools=_blackout_selector(entry.get("tools"), f"{where}.tools"),
                portfolios=_blackout_selector(entry.get("portfolios"), f"{where}.portfolios"),
                rule_source=f"policy.yaml#/blackouts/{index}",
            )
        )
    return tuple(windows)


def load_policy_config(path: Path) -> PolicyConfig:
    """Load + parse ``config/policy.yaml``.

    Minimum-viable schema (extensible):

    ```yaml
    materiality_usd: 1000000
    require_rationale_above_usd: 250000
    llm_blocked_tools: []
    portfolios:
      acme:credit:
        materiality_usd: 250000
        llm_blocked_tools: [create_trade]
    clauses:
      MATERIALITY_OVER_THRESHOLD:
        rule_text: "Notional exceeds materiality; HITL required."
        rule_source: "policy.yaml#/clauses/MATERIALITY_OVER_THRESHOLD"
    blackouts:
      - name: FOMC 2027-01
        start: 2027-01-27T18:00:00Z
        end: 2027-01-28T20:00:00Z
        tools: [create_trade]
        portfolios: ["*"]
        effect: deny
    ```

    Missing top-level fields fall back to defaults. Missing clause text
    falls back to :data:`DEFAULT_CLAUSE_TEXT`.
    """
    raw_bytes = path.read_bytes()
    policy_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    raw = yaml.safe_load(raw_bytes.decode("utf-8")) or {}

    materiality = Decimal(str(raw.get("materiality_usd", "1000000")))
    rationale = Decimal(str(raw.get("require_rationale_above_usd", "250000")))
    blocked = _tool_set(raw.get("llm_blocked_tools"), "llm_blocked_tools")

    pf_section = raw.get("portfolios") or {}
    pf_materiality: dict[str, Decimal] = {}
    pf_rationale: dict[str, Decimal] = {}
    pf_blocked: dict[str, frozenset[str]] = {}
    for pf_id, settings in pf_section.items():
        if "materiality_usd" in settings:
            pf_materiality[pf_id] = Decimal(str(settings["materiality_usd"]))
        if "require_rationale_above_usd" in settings:
            pf_rationale[pf_id] = Decimal(str(settings["require_rationale_above_usd"]))
        if "llm_blocked_tools" in settings:
            pf_blocked[pf_id] = _tool_set(
                settings["llm_blocked_tools"],
                f"portfolios.{pf_id}.llm_blocked_tools",
            )

    clauses = default_clauses()
    for reason_name, override in (raw.get("clauses") or {}).items():
        try:
            reason = PolicyReason(reason_name)
        except ValueError as exc:
            raise ValueError(
                f"policy.yaml: unknown PolicyReason {reason_name!r}. "
                f"Valid values: {[r.value for r in PolicyReason]}"
            ) from exc
        text = override.get("rule_text") or DEFAULT_CLAUSE_TEXT[reason]
        source = override.get("rule_source") or f"policy.yaml#/clauses/{reason.value}"
        clauses[reason] = PolicyClause(reason=reason, rule_text=text, rule_source=source)

    raw_tool_tiers = raw.get("tool_tiers")
    if raw_tool_tiers is not None and not isinstance(raw_tool_tiers, Mapping):
        raise ValueError("policy.yaml: tool_tiers must be a mapping of tool_name -> tier")
    tool_tiers = validate_tool_tiers(raw_tool_tiers or {})

    blackouts = _parse_blackouts(raw.get("blackouts"))

    return PolicyConfig(
        materiality_usd=materiality,
        require_rationale_above_usd=rationale,
        llm_blocked_tools=blocked,
        portfolio_materiality_overrides=pf_materiality,
        portfolio_rationale_overrides=pf_rationale,
        portfolio_llm_blocked_tools=pf_blocked,
        clauses=clauses,
        tool_tiers=tool_tiers,
        blackouts=blackouts,
        policy_sha256=policy_sha256,
    )


__all__ = ["BlackoutEffect", "BlackoutWindow", "PolicyConfig", "load_policy_config"]
