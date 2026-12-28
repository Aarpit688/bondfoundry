"""Time-window blackout clause: loader validation and gate behaviour.

The maintainer's agreed semantics:

- tier checks run first and the blackout is merged on top; only the stricter
  outcome survives (Deny > RequireDualHumanApproval > RequireHumanApproval > Allow)
- several matching windows: ``deny`` beats ``require_approval``; the first
  matching window in config order breaks ties of the same severity
- T0 is unchanged (never blocked)
- omitted or wildcard (``*`` / ``[*]``) means all; ``[]``, unknown effects,
  naive timestamps (including ``now``) and ``start >= end`` are rejected
- the window is ``[start, end)``
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import bondfoundry_policy.gate as gate
import pytest
from bondfoundry_policy import (
    ActorContext,
    Allow,
    BlackoutEffect,
    BlackoutWindow,
    Deny,
    OpContext,
    PolicyConfig,
    PolicyReason,
    RequireDualHumanApproval,
    RequireHumanApproval,
    Tier,
    evaluate,
    load_policy_config,
)
from bondfoundry_policy.clauses import default_clauses
from hypothesis import given
from hypothesis import strategies as st

KST = timezone(timedelta(hours=9))
FOMC_START = datetime(2027, 1, 27, 18, 0, tzinfo=UTC)
FOMC_END = datetime(2027, 1, 28, 20, 0, tzinfo=UTC)
INSIDE = datetime(2027, 1, 28, 6, 0, tzinfo=UTC)
MICRO = timedelta(microseconds=1)
TIMED = timedelta(minutes=30)


def cfg(blackouts: tuple[BlackoutWindow, ...] = ()) -> PolicyConfig:
    return PolicyConfig(
        materiality_usd=Decimal("1000000"),
        require_rationale_above_usd=Decimal("250000"),
        llm_blocked_tools=frozenset(),
        clauses=default_clauses(),
        blackouts=blackouts,
    )


def window(
    *,
    name: str = "FOMC 2027-01",
    start: datetime = FOMC_START,
    end: datetime = FOMC_END,
    effect: BlackoutEffect = BlackoutEffect.DENY,
    tools: frozenset[str] | None = None,
    portfolios: frozenset[str] | None = None,
    rule_source: str = "policy.yaml#/blackouts/0",
) -> BlackoutWindow:
    return BlackoutWindow(
        name=name,
        start=start,
        end=end,
        effect=effect,
        tools=tools,
        portfolios=portfolios,
        rule_source=rule_source,
    )


def actor(kind: str = "human", role: str | None = "trader") -> ActorContext:
    return ActorContext(id=f"{kind}:demo", kind=kind, tenant_id="demo", role_for_portfolio=role)


def op(
    tool: str,
    tier: Tier,
    notional: str | None = None,
    portfolio: str | None = "demo:treasury",
) -> OpContext:
    return OpContext(
        tool=tool,
        tier=tier,
        portfolio_id=portfolio,
        notional_usd=Decimal(notional) if notional else None,
        is_destructive=tier is Tier.T3,
    )


def yaml_cfg(tmp_path: Path, body: str) -> PolicyConfig:
    f = tmp_path / "policy.yaml"
    f.write_text(body, encoding="utf-8")
    return load_policy_config(f)


# ---------------------------------------------------------------------------
# Loader: valid windows
# ---------------------------------------------------------------------------


def test_load_blackouts_parses_every_field(tmp_path: Path) -> None:
    config = yaml_cfg(
        tmp_path,
        """
        blackouts:
          - name: FOMC 2027-01
            start: 2027-01-27T18:00:00Z
            end: 2027-01-28T20:00:00Z
            tools: [create_trade]
            portfolios: ["*"]
            effect: deny
          - name: Month-end close
            start: 2027-02-27T00:00:00+09:00
            end: 2027-03-01T00:00:00+09:00
            tools: ingest_curve
            portfolios: [demo:credit, demo:rates]
            effect: require_approval
        """,
    )
    assert len(config.blackouts) == 2
    first, second = config.blackouts

    assert first.name == "FOMC 2027-01"
    assert first.start == FOMC_START
    assert first.end == FOMC_END
    assert first.start.tzinfo is not None
    assert first.effect is BlackoutEffect.DENY
    assert first.tools == frozenset({"create_trade"})
    assert first.portfolios is None  # ["*"] means all
    assert first.rule_source == "policy.yaml#/blackouts/0"

    assert second.name == "Month-end close"
    assert second.start == datetime(2027, 2, 26, 15, 0, tzinfo=UTC)
    assert second.start.utcoffset() == timedelta(hours=9)
    assert second.effect is BlackoutEffect.REQUIRE_APPROVAL
    assert second.tools == frozenset({"ingest_curve"})  # single string accepted
    assert second.portfolios == frozenset({"demo:credit", "demo:rates"})
    assert second.rule_source == "policy.yaml#/blackouts/1"


def test_blackouts_absent_means_no_windows(tmp_path: Path) -> None:
    assert yaml_cfg(tmp_path, "materiality_usd: 1000000\n").blackouts == ()


def test_blackouts_empty_list_is_valid_and_means_no_windows(tmp_path: Path) -> None:
    assert yaml_cfg(tmp_path, "blackouts: []\n").blackouts == ()


@pytest.mark.parametrize("selector_lines", ["", 'tools: "*"\n', 'tools: ["*"]\n'])
def test_omitted_or_wildcard_tools_mean_all(tmp_path: Path, selector_lines: str) -> None:
    config = yaml_cfg(
        tmp_path,
        f"""
        blackouts:
          - name: Window
            start: 2027-01-27T18:00:00Z
            end: 2027-01-28T20:00:00Z
            {selector_lines}
            effect: deny
        """,
    )
    assert config.blackouts[0].tools is None
    assert config.blackouts[0].portfolios is None


@pytest.mark.parametrize("selector", ['"*"', '["*"]'])
def test_omitted_or_wildcard_portfolios_mean_all(tmp_path: Path, selector: str) -> None:
    config = yaml_cfg(
        tmp_path,
        f"""
        blackouts:
          - name: Window
            start: 2027-01-27T18:00:00Z
            end: 2027-01-28T20:00:00Z
            portfolios: {selector}
            effect: deny
        """,
    )
    assert config.blackouts[0].portfolios is None


def test_quoted_and_unquoted_timestamps_both_parse(tmp_path: Path) -> None:
    config = yaml_cfg(
        tmp_path,
        """
        blackouts:
          - name: Quoted
            start: "2027-01-27T18:00:00Z"
            end: "2027-01-28T20:00:00Z"
            effect: deny
          - name: Unquoted
            start: 2027-01-27T18:00:00Z
            end: 2027-01-28T20:00:00Z
            effect: deny
        """,
    )
    assert config.blackouts[0].start == config.blackouts[1].start == FOMC_START
    assert config.blackouts[0].end == config.blackouts[1].end == FOMC_END


# ---------------------------------------------------------------------------
# Loader: rejected configuration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("blackouts: {}\n", "must be a list"),
        ("blackouts: [42]\n", "must be a mapping"),
        (
            """
            blackouts:
              - start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                effect: deny
            """,
            "name must be a non-empty string",
        ),
        (
            """
            blackouts:
              - name: "  "
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                effect: deny
            """,
            "name must be a non-empty string",
        ),
        (
            """
            blackouts:
              - name: Window
                end: 2027-01-28T20:00:00Z
                effect: deny
            """,
            "must define both start and end",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                effect: deny
            """,
            "must define both start and end",
        ),
        # Naive timestamps — unquoted (YAML datetime) and quoted (string).
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00
                end: 2027-01-28T20:00:00Z
                effect: deny
            """,
            "timezone offset",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: "2027-01-28T20:00:00"
                effect: deny
            """,
            "timezone offset",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27
                end: 2027-01-28T20:00:00Z
                effect: deny
            """,
            "timezone offset",
        ),
        (
            """
            blackouts:
              - name: Window
                start: not-a-timestamp
                end: 2027-01-28T20:00:00Z
                effect: deny
            """,
            "ISO-8601 timestamp",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-28T20:00:00Z
                end: 2027-01-27T18:00:00Z
                effect: deny
            """,
            "start must be before end",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-27T18:00:00Z
                effect: deny
            """,
            "start must be before end",
        ),
        # Same instant in different offsets counts as start == end.
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T03:00:00+09:00
                effect: deny
            """,
            "start must be before end",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                effect: block
            """,
            "effect must be one of",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
            """,
            "effect must be one of",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                effect: 1
            """,
            "effect must be one of",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                tools: []
                effect: deny
            """,
            "must not be an empty list",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                portfolios: []
                effect: deny
            """,
            "must not be an empty list",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                tools: [create_trade, 7]
                effect: deny
            """,
            "must be a name, a list of names, or",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                tools: [""]
                effect: deny
            """,
            "non-empty strings",
        ),
        (
            """
            blackouts:
              - name: Window
                start: 2027-01-27T18:00:00Z
                end: 2027-01-28T20:00:00Z
                tool: create_trade
                effect: deny
            """,
            "unknown key",
        ),
    ],
)
def test_invalid_blackouts_rejected(tmp_path: Path, body: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        yaml_cfg(tmp_path, body)


# ---------------------------------------------------------------------------
# Gate: T0 is never blocked
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["human", "llm", "engine"])
@pytest.mark.parametrize("role", [None, "viewer", "trader", "manager"])
def test_t0_is_never_blocked_by_a_deny_window(kind: str, role: str | None) -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("price_bond", Tier.T0),
        actor=actor(kind=kind, role=role),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Allow)


# ---------------------------------------------------------------------------
# Gate: tier-check precedence
# ---------------------------------------------------------------------------


def test_t1_inside_deny_window_is_denied_with_window_name() -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert decision.clause.reason is PolicyReason.BLACKOUT
    assert "FOMC 2027-01" in decision.clause.rule_text
    assert decision.clause.rule_source == "policy.yaml#/blackouts/0"
    assert decision.tier_source == "built-in"


def test_t1_outside_window_is_unchanged() -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=config,
        now=FOMC_END,
    )
    assert isinstance(decision, Allow)


@pytest.mark.parametrize(
    ("now", "expect"),
    [
        (FOMC_START - MICRO, Allow),
        (FOMC_START, Deny),
        (FOMC_END - MICRO, Deny),
        (FOMC_END, Allow),
        (FOMC_END + MICRO, Allow),
    ],
)
def test_window_is_start_inclusive_end_exclusive(now: datetime, expect: type) -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=config,
        now=now,
    )
    assert isinstance(decision, expect)


def test_boundaries_compare_across_timezones() -> None:
    # Window declared in KST: 2027-01-28 03:00 KST == 2027-01-27 18:00 UTC.
    kst_window = window(
        start=datetime(2027, 1, 28, 3, 0, tzinfo=KST),
        end=datetime(2027, 1, 29, 5, 0, tzinfo=KST),
    )
    config = cfg((kst_window,))
    actor_ctx = actor()
    at_start_utc = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor_ctx,
        rationale=None,
        config=config,
        now=datetime(2027, 1, 27, 18, 0, tzinfo=UTC),
    )
    just_before_start_utc = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor_ctx,
        rationale=None,
        config=config,
        now=datetime(2027, 1, 27, 17, 59, 59, tzinfo=UTC),
    )
    at_end_utc = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor_ctx,
        rationale=None,
        config=config,
        now=datetime(2027, 1, 28, 20, 0, tzinfo=UTC),
    )
    assert isinstance(at_start_utc, Deny)
    assert isinstance(just_before_start_utc, Allow)
    assert isinstance(at_end_utc, Allow)

    # And the other way round: UTC window evaluated with a KST `now`.
    utc_config = cfg((window(),))
    at_start_kst = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor_ctx,
        rationale=None,
        config=utc_config,
        now=datetime(2027, 1, 28, 3, 0, tzinfo=KST),
    )
    just_before_start_kst = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor_ctx,
        rationale=None,
        config=utc_config,
        now=datetime(2027, 1, 28, 2, 59, 59, tzinfo=KST),
    )
    assert isinstance(at_start_kst, Deny)
    assert isinstance(just_before_start_kst, Allow)


def test_t2_allow_becomes_require_human_approval_in_hold_window() -> None:
    config = cfg((window(effect=BlackoutEffect.REQUIRE_APPROVAL),))
    # Below materiality + rationale present: the tier check alone would Allow.
    decision = evaluate(
        op=op("create_trade", Tier.T2, notional="500000"),
        actor=actor(),
        rationale="Quarterly rebalance per IC memo 2026-Q2.",
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, RequireHumanApproval)
    assert decision.clause.reason is PolicyReason.BLACKOUT
    assert "FOMC 2027-01" in decision.clause.rule_text


def test_t2_allow_becomes_deny_in_deny_window() -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("create_trade", Tier.T2, notional="500000"),
        actor=actor("llm", "trader"),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert decision.clause.reason is PolicyReason.BLACKOUT


def test_t2_materiality_hitl_keeps_its_own_clause_when_blackout_is_also_approval() -> None:
    config = cfg((window(effect=BlackoutEffect.REQUIRE_APPROVAL),))
    decision = evaluate(
        op=op("create_trade", Tier.T2, notional="5000000"),
        actor=actor("llm", "trader"),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, RequireHumanApproval)
    assert decision.clause.reason is PolicyReason.MATERIALITY_OVER_THRESHOLD


def test_t2_materiality_hitl_escalates_to_deny_in_deny_window() -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("create_trade", Tier.T2, notional="5000000"),
        actor=actor("llm", "trader"),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert decision.clause.reason is PolicyReason.BLACKOUT


def test_t3_dual_approval_is_not_downgraded_by_a_hold_window() -> None:
    config = cfg((window(effect=BlackoutEffect.REQUIRE_APPROVAL),))
    decision = evaluate(
        op=op("delete_instrument", Tier.T3),
        actor=actor("human", "manager"),
        rationale="Decommission stale ISIN per ops ticket #1234.",
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, RequireDualHumanApproval)
    assert decision.clause.reason is PolicyReason.DESTRUCTIVE_REQUIRES_DUAL_HITL


def test_t3_dual_approval_escalates_to_deny_in_deny_window() -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("delete_instrument", Tier.T3),
        actor=actor("human", "manager"),
        rationale="Decommission stale ISIN per ops ticket #1234.",
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert decision.clause.reason is PolicyReason.BLACKOUT


@pytest.mark.parametrize(
    ("tool", "tier", "kind", "role", "rationale", "expected"),
    [
        ("ingest_curve", Tier.T1, "human", "viewer", None, PolicyReason.INSUFFICIENT_ROLE),
        (
            "create_trade",
            Tier.T2,
            "human",
            "trader",
            None,
            PolicyReason.MISSING_RATIONALE,
        ),
        (
            "delete_instrument",
            Tier.T3,
            "llm",
            "manager",
            "agent reasoning",
            PolicyReason.DESTRUCTIVE_REQUIRES_HUMAN,
        ),
    ],
)
def test_existing_deny_keeps_its_clause_in_a_deny_window(
    tool: str,
    tier: Tier,
    kind: str,
    role: str,
    rationale: str | None,
    expected: PolicyReason,
) -> None:
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op(tool, tier, notional="5000000"),
        actor=actor(kind, role),
        rationale=rationale,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert decision.clause.reason is expected


def test_llm_blocked_tool_deny_is_not_replaced_by_a_hold_window() -> None:
    config = PolicyConfig(
        materiality_usd=Decimal("1000000"),
        require_rationale_above_usd=Decimal("250000"),
        llm_blocked_tools=frozenset({"ingest_curve"}),
        clauses=default_clauses(),
        blackouts=(window(effect=BlackoutEffect.REQUIRE_APPROVAL),),
    )
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor("llm", "trader"),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert decision.clause.reason is PolicyReason.LLM_BLOCKED_TOOL


# ---------------------------------------------------------------------------
# Gate: overlapping windows
# ---------------------------------------------------------------------------


def test_deny_beats_require_approval_regardless_of_config_order() -> None:
    hold = window(name="Hold", effect=BlackoutEffect.REQUIRE_APPROVAL, rule_source="#/0")
    deny = window(name="Deny", effect=BlackoutEffect.DENY, rule_source="#/1")
    config = cfg((hold, deny))
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert "Deny" in decision.clause.rule_text
    assert decision.clause.rule_source == "#/1"

    reversed_config = cfg((deny, hold))
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=reversed_config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert "Deny" in decision.clause.rule_text
    assert decision.clause.rule_source == "#/1"


def test_same_severity_tie_goes_to_first_matching_window_in_config_order() -> None:
    first = window(name="First", effect=BlackoutEffect.REQUIRE_APPROVAL, rule_source="#/0")
    second = window(name="Second", effect=BlackoutEffect.REQUIRE_APPROVAL, rule_source="#/1")
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=cfg((first, second)),
        now=INSIDE,
    )
    assert isinstance(decision, RequireHumanApproval)
    assert "First" in decision.clause.rule_text
    assert decision.clause.rule_source == "#/0"

    first_deny = window(name="FirstDeny", effect=BlackoutEffect.DENY, rule_source="#/0")
    second_deny = window(name="SecondDeny", effect=BlackoutEffect.DENY, rule_source="#/1")
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=cfg((first_deny, second_deny)),
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    assert "FirstDeny" in decision.clause.rule_text
    assert decision.clause.rule_source == "#/0"


# ---------------------------------------------------------------------------
# Gate: window scoping
# ---------------------------------------------------------------------------


def test_window_scoped_to_tools() -> None:
    config = cfg((window(tools=frozenset({"create_trade"})),))
    # A T1 tool not listed in the window is unaffected.
    unaffected = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(unaffected, Allow)
    # The listed tool is blocked.
    blocked = evaluate(
        op=op("create_trade", Tier.T2, notional="500000"),
        actor=actor("llm", "trader"),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(blocked, Deny)
    assert blocked.clause.reason is PolicyReason.BLACKOUT


def test_window_scoped_to_portfolios() -> None:
    config = cfg((window(portfolios=frozenset({"demo:credit"})),))
    other = evaluate(
        op=op("ingest_curve", Tier.T1, portfolio="demo:treasury"),
        actor=actor(),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(other, Allow)
    listed = evaluate(
        op=op("ingest_curve", Tier.T1, portfolio="demo:credit"),
        actor=actor(),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(listed, Deny)
    # A portfolio-less op does not match a portfolio-scoped window.
    no_portfolio = evaluate(
        op=op("ingest_curve", Tier.T1, portfolio=None),
        actor=actor(),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(no_portfolio, Allow)


def test_wildcard_portfolios_window_matches_portfolio_less_ops() -> None:
    config = cfg((window(portfolios=None),))
    decision = evaluate(
        op=op("ingest_curve", Tier.T1, portfolio=None),
        actor=actor(),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)


# ---------------------------------------------------------------------------
# Gate: `now` handling
# ---------------------------------------------------------------------------


def test_naive_now_is_rejected_with_blackouts() -> None:
    config = cfg((window(),))
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate(
            op=op("ingest_curve", Tier.T1),
            actor=actor(),
            rationale=None,
            config=config,
            now=datetime(2027, 1, 28, 6, 0),
        )


def test_naive_now_is_rejected_without_blackouts() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate(
            op=op("ingest_curve", Tier.T1),
            actor=actor(),
            rationale=None,
            config=cfg(),
            now=datetime(2027, 1, 28, 6, 0),
        )


def test_naive_now_is_rejected_for_t0_too() -> None:
    config = cfg((window(),))
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate(
            op=op("price_bond", Tier.T0),
            actor=actor(),
            rationale=None,
            config=config,
            now=datetime(2027, 1, 28, 6, 0),
        )


def test_non_datetime_now_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate(
            op=op("ingest_curve", Tier.T1),
            actor=actor(),
            rationale=None,
            config=cfg((window(),)),
            now="2027-01-28T06:00:00Z",  # type: ignore[arg-type]
        )


def test_now_defaults_to_current_utc_when_window_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "_utcnow", lambda: INSIDE)
    config = cfg((window(effect=BlackoutEffect.DENY),))
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=config,
    )
    assert isinstance(decision, Deny)
    assert decision.clause.reason is PolicyReason.BLACKOUT

    monkeypatch.setattr(gate, "_utcnow", lambda: FOMC_END)
    outside = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=config,
    )
    assert isinstance(outside, Allow)


def test_clock_is_not_read_without_blackouts(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> datetime:
        raise AssertionError("clock read without blackouts")

    monkeypatch.setattr(gate, "_utcnow", _boom)
    decision = evaluate(
        op=op("ingest_curve", Tier.T1),
        actor=actor(),
        rationale=None,
        config=cfg(),
    )
    assert isinstance(decision, Allow)


# ---------------------------------------------------------------------------
# Clause payload + loaded-policy end to end
# ---------------------------------------------------------------------------


def test_blackout_clause_payload(tmp_path: Path) -> None:
    config = yaml_cfg(
        tmp_path,
        """
        blackouts:
          - name: FOMC 2027-01
            start: 2027-01-27T18:00:00Z
            end: 2027-01-28T20:00:00Z
            tools: [create_trade]
            portfolios: ["*"]
            effect: deny
        """,
    )
    decision = evaluate(
        op=op("create_trade", Tier.T2, notional="500000"),
        actor=actor("llm", "trader"),
        rationale=None,
        config=config,
        now=INSIDE,
    )
    assert isinstance(decision, Deny)
    payload = decision.clause.to_payload()
    assert payload["reason"] == "BLACKOUT"
    assert "FOMC 2027-01" in payload["rule_text"]
    assert payload["rule_source"] == "policy.yaml#/blackouts/0"


# ---------------------------------------------------------------------------
# Properties
# ---------------------------------------------------------------------------

_ANY_TIME = st.datetimes(min_value=datetime(2027, 1, 1), max_value=datetime(2027, 12, 31)).map(
    lambda d: d.replace(tzinfo=UTC)
)


@st.composite
def _any_op(draw: st.DrawFn) -> tuple[OpContext, ActorContext, str | None]:
    tool, tier = draw(
        st.sampled_from(
            [
                ("price_bond", Tier.T0),
                ("ingest_curve", Tier.T1),
                ("create_trade", Tier.T2),
                ("delete_instrument", Tier.T3),
            ]
        )
    )
    kind = draw(st.sampled_from(["human", "llm", "engine"]))
    role = draw(st.sampled_from([None, "viewer", "trader", "manager"]))
    notional = draw(st.sampled_from([None, "100000", "500000", "5000000"]))
    rationale = draw(st.sampled_from([None, "reason"]))
    return (
        op(tool, tier, notional=notional),
        actor(kind, role),
        rationale,
    )


def _rank(decision: object) -> int:
    if isinstance(decision, Deny):
        return 3
    if isinstance(decision, RequireDualHumanApproval):
        return 2
    if isinstance(decision, RequireHumanApproval):
        return 1
    return 0


@given(_any_op(), _ANY_TIME)
def test_blackout_never_weakens_a_tier_check_decision(
    op_actor_rationale: tuple[OpContext, ActorContext, str | None], now: datetime
) -> None:
    op_ctx, actor_ctx, rationale = op_actor_rationale
    plain = evaluate(op=op_ctx, actor=actor_ctx, rationale=rationale, config=cfg(), now=now)
    for effect in (BlackoutEffect.DENY, BlackoutEffect.REQUIRE_APPROVAL):
        windows = (window(effect=effect, start=now - TIMED, end=now + TIMED),)
        with_window = evaluate(
            op=op_ctx,
            actor=actor_ctx,
            rationale=rationale,
            config=cfg(windows),
            now=now,
        )
        assert _rank(with_window) >= _rank(plain)


@given(_any_op(), _ANY_TIME)
def test_deny_window_blocks_every_non_t0_action(
    op_actor_rationale: tuple[OpContext, ActorContext, str | None], now: datetime
) -> None:
    op_ctx, actor_ctx, rationale = op_actor_rationale
    windows = (window(effect=BlackoutEffect.DENY, start=now - TIMED, end=now + TIMED),)
    decision = evaluate(
        op=op_ctx,
        actor=actor_ctx,
        rationale=rationale,
        config=cfg(windows),
        now=now,
    )
    if op_ctx.tool == "price_bond":
        assert isinstance(decision, Allow)
    else:
        assert isinstance(decision, Deny)


@given(_any_op(), _ANY_TIME)
def test_t0_stays_allow_under_any_window(
    op_actor_rationale: tuple[OpContext, ActorContext, str | None], now: datetime
) -> None:
    op_ctx, actor_ctx, rationale = op_actor_rationale
    if op_ctx.tool != "price_bond":
        return
    for effect in (BlackoutEffect.DENY, BlackoutEffect.REQUIRE_APPROVAL):
        windows = (window(effect=effect, start=now - TIMED, end=now + TIMED),)
        decision = evaluate(
            op=op_ctx,
            actor=actor_ctx,
            rationale=rationale,
            config=cfg(windows),
            now=now,
        )
        assert isinstance(decision, Allow)
