"""SessionAggregateLedger tests — split-trade bypass closure."""

from __future__ import annotations

import time
from decimal import Decimal

import pytest
from bondfoundry_policy.thresholds import (
    InMemoryLedgerStore,
    LedgerKey,
    SessionAggregateLedger,
)


def test_single_call_under_threshold_does_not_trip() -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    over, total = ledger.contribute_and_check(
        actor_id="llm:s1",
        portfolio_id="acme:treasury",
        notional_usd=Decimal("100000"),
        threshold_usd=Decimal("1000000"),
    )
    assert over is False
    assert total == Decimal("100000")


def test_cumulative_above_threshold_trips_even_when_each_call_is_below() -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    threshold = Decimal("1000000")
    # 6 × $200K = $1.2M — running total crosses on call 6.
    results = []
    for _ in range(6):
        over, total = ledger.contribute_and_check(
            actor_id="llm:s1",
            portfolio_id="acme:treasury",
            notional_usd=Decimal("200000"),
            threshold_usd=threshold,
        )
        results.append((over, total))
    assert results[0] == (False, Decimal("200000"))
    assert results[4] == (False, Decimal("1000000"))  # exactly at threshold, not over
    assert results[5][0] is True
    assert results[5][1] == Decimal("1200000")


def test_different_actors_have_independent_ledgers() -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    threshold = Decimal("1000000")
    ledger.contribute_and_check(
        actor_id="llm:s1",
        portfolio_id="p",
        notional_usd=Decimal("900000"),
        threshold_usd=threshold,
    )
    over, total = ledger.contribute_and_check(
        actor_id="llm:s2",
        portfolio_id="p",
        notional_usd=Decimal("100000"),
        threshold_usd=threshold,
    )
    assert over is False
    assert total == Decimal("100000")


def test_different_portfolios_have_independent_ledgers() -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    threshold = Decimal("500000")
    ledger.contribute_and_check(
        actor_id="llm:s1",
        portfolio_id="p1",
        notional_usd=Decimal("400000"),
        threshold_usd=threshold,
    )
    over, total = ledger.contribute_and_check(
        actor_id="llm:s1",
        portfolio_id="p2",
        notional_usd=Decimal("400000"),
        threshold_usd=threshold,
    )
    assert over is False
    assert total == Decimal("400000")


def test_window_eviction_lets_old_contributions_age_out() -> None:
    store = InMemoryLedgerStore()
    key = LedgerKey(actor_id="llm:s1", portfolio_id="p")
    store.add(key, Decimal("1000000"))
    # Pretend the entry is 2 seconds old.
    store._entries[key][0].ts = time.time() - 2
    ledger = SessionAggregateLedger(store=store, window_seconds=1)
    total = ledger.peek(actor_id="llm:s1", portfolio_id="p")
    assert total == Decimal("0")


def test_peek_does_not_contribute() -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    ledger.contribute_and_check(
        actor_id="llm:s1",
        portfolio_id="p",
        notional_usd=Decimal("100"),
        threshold_usd=Decimal("1000"),
    )
    assert ledger.peek(actor_id="llm:s1", portfolio_id="p") == Decimal("100")
    assert ledger.peek(actor_id="llm:s1", portfolio_id="p") == Decimal("100")


def test_reset_clears_per_key() -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    ledger.contribute_and_check(
        actor_id="llm:s1",
        portfolio_id="p",
        notional_usd=Decimal("1"),
        threshold_usd=Decimal("1000"),
    )
    ledger.contribute_and_check(
        actor_id="llm:s2",
        portfolio_id="p",
        notional_usd=Decimal("1"),
        threshold_usd=Decimal("1000"),
    )
    ledger.reset(actor_id="llm:s1", portfolio_id="p")
    assert ledger.peek(actor_id="llm:s1", portfolio_id="p") == Decimal("0")
    assert ledger.peek(actor_id="llm:s2", portfolio_id="p") == Decimal("1")


def _alice_and_bob() -> SessionAggregateLedger:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    for actor_id, portfolio_id in (("alice", "p1"), ("bob", "p2")):
        ledger.contribute_and_check(
            actor_id=actor_id,
            portfolio_id=portfolio_id,
            notional_usd=Decimal("900000"),
            threshold_usd=Decimal("1000000"),
        )
    return ledger


def test_reset_with_only_actor_raises_and_keeps_other_totals() -> None:
    ledger = _alice_and_bob()
    with pytest.raises(ValueError, match="both actor_id and portfolio_id"):
        ledger.reset(actor_id="alice")
    assert ledger.peek(actor_id="alice", portfolio_id="p1") == Decimal("900000")
    assert ledger.peek(actor_id="bob", portfolio_id="p2") == Decimal("900000")


def test_reset_with_only_portfolio_raises_and_keeps_other_totals() -> None:
    ledger = _alice_and_bob()
    with pytest.raises(ValueError, match="both actor_id and portfolio_id"):
        ledger.reset(portfolio_id="p1")
    assert ledger.peek(actor_id="alice", portfolio_id="p1") == Decimal("900000")
    assert ledger.peek(actor_id="bob", portfolio_id="p2") == Decimal("900000")


def test_reset_with_actor_and_portfolio_clears_only_that_pair() -> None:
    ledger = _alice_and_bob()
    ledger.reset(actor_id="alice", portfolio_id="p1")
    assert ledger.peek(actor_id="alice", portfolio_id="p1") == Decimal("0")
    assert ledger.peek(actor_id="bob", portfolio_id="p2") == Decimal("900000")


def test_reset_without_arguments_clears_everyone() -> None:
    ledger = _alice_and_bob()
    ledger.reset()
    assert ledger.peek(actor_id="alice", portfolio_id="p1") == Decimal("0")
    assert ledger.peek(actor_id="bob", portfolio_id="p2") == Decimal("0")


def test_in_memory_add_and_sum_is_atomic_under_threads() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from bondfoundry_policy.thresholds import AtomicLedgerStore

    store = InMemoryLedgerStore()
    assert isinstance(store, AtomicLedgerStore)
    key = LedgerKey(actor_id="llm:s1", portfolio_id="p")
    with ThreadPoolExecutor(max_workers=8) as pool:
        totals = list(pool.map(lambda _: store.add_and_sum(key, Decimal("1"), 60), range(200)))
    assert sorted(totals) == [Decimal(n) for n in range(1, 201)]


def test_set_default_ledger_replaces_the_module_ledger() -> None:
    from bondfoundry_policy import thresholds

    original = thresholds.default_ledger()
    replacement = SessionAggregateLedger(store=InMemoryLedgerStore())
    try:
        thresholds.set_default_ledger(replacement)
        assert thresholds.default_ledger() is replacement
    finally:
        thresholds.set_default_ledger(original)


@pytest.mark.parametrize(
    "bad_notional",
    [
        Decimal("-900000"),
        Decimal("-0.01"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ],
)
def test_contribute_and_check_rejects_negative_and_non_finite_notionals(
    bad_notional: Decimal,
) -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    threshold = Decimal("1000000")
    ledger.contribute_and_check(
        actor_id="a",
        portfolio_id="p",
        notional_usd=Decimal("900000"),
        threshold_usd=threshold,
    )
    with pytest.raises(ValueError, match="finite number zero or more"):
        ledger.contribute_and_check(
            actor_id="a",
            portfolio_id="p",
            notional_usd=bad_notional,
            threshold_usd=threshold,
        )
    assert ledger.peek(actor_id="a", portfolio_id="p") == Decimal("900000")


@pytest.mark.parametrize(
    "window",
    [0, 0.0, -1, -60.5, True, False, "60", None, Decimal("60"), float("nan"), float("inf")],
)
def test_invalid_window_seconds_is_rejected(window: object) -> None:
    with pytest.raises(ValueError, match="window_seconds"):
        SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=window)  # type: ignore[arg-type]


def test_reassigning_window_seconds_to_zero_is_rejected() -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=60)
    with pytest.raises(ValueError, match="window_seconds"):
        ledger.window_seconds = 0
    assert ledger.window_seconds == 60


@pytest.mark.parametrize("window", [1, 60, 0.5, 86400.0])
def test_valid_window_seconds_keeps_aggregating(window: float) -> None:
    ledger = SessionAggregateLedger(store=InMemoryLedgerStore(), window_seconds=window)
    assert ledger.window_seconds == window
    ledger.contribute_and_check(
        actor_id="alice",
        portfolio_id="p1",
        notional_usd=Decimal("600000"),
        threshold_usd=Decimal("1000000"),
    )
    over, running = ledger.contribute_and_check(
        actor_id="alice",
        portfolio_id="p1",
        notional_usd=Decimal("600000"),
        threshold_usd=Decimal("1000000"),
    )
    assert over is True
    assert running == Decimal("1200000")
