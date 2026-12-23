"""Session-aggregate materiality ledger.

The gate's per-call materiality check is bypassable by splitting a
trade across many sub-threshold calls. ``upload_trades_csv`` was the
obvious offender — bulk-load 10 × $200K rows under a $1M materiality
and you never crossed the bar on any single check.

This ledger tracks per-actor + per-portfolio cumulative notional inside
a rolling window. The gate compares ``ledger.sum(window) + this_call``
against the effective threshold; once the running total crosses, the
gate routes to HITL regardless of any single call's size.

Implementation notes:

- ``LedgerStore`` is the storage interface. This package ships
  ``InMemoryLedgerStore`` (a dict of deques in one process), which is only
  correct when a single process serves every gated call: two API replicas,
  two uvicorn workers or a restart each start from an empty total. The
  engine's ``bondfoundry.policy_ledger.SqlLedgerStore`` keeps the entries in
  the deployment's database and is what the engine uses whenever a database
  URL is configured.
- Stores that implement ``add_and_sum`` (both shipped stores do) record the
  contribution and read the window total in one atomic step, so concurrent
  calls cannot both read a total that misses the other's contribution.
- Entries older than ``window`` are evicted on access.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class LedgerKey:
    actor_id: str
    portfolio_id: str


@dataclass
class LedgerEntry:
    ts: float  # epoch seconds
    notional_usd: Decimal


@runtime_checkable
class LedgerStore(Protocol):
    """Storage behind :class:`SessionAggregateLedger`."""

    def add(self, key: LedgerKey, notional_usd: Decimal) -> None: ...
    def window_sum(self, key: LedgerKey, window_seconds: float) -> Decimal: ...
    def clear(self, key: LedgerKey | None = None) -> None: ...


@runtime_checkable
class AtomicLedgerStore(LedgerStore, Protocol):
    """A store that can add a contribution and read the window total atomically."""

    def add_and_sum(self, key: LedgerKey, notional_usd: Decimal, window_seconds: float) -> Decimal:
        """Record ``notional_usd`` and return the window total including it.

        Concurrent calls for the same key must serialise: each sees every
        contribution that finished before it.
        """
        ...


class InMemoryLedgerStore:
    """In-process ledger for tests and explicit single-process dev mode.

    Totals are lost on restart and are not shared between processes or
    replicas; use the engine's database-backed store for anything else.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[LedgerKey, deque[LedgerEntry]] = {}

    def add(self, key: LedgerKey, notional_usd: Decimal) -> None:
        with self._lock:
            self._entries.setdefault(key, deque()).append(
                LedgerEntry(ts=time.time(), notional_usd=notional_usd)
            )

    def window_sum(self, key: LedgerKey, window_seconds: float) -> Decimal:
        with self._lock:
            return self._window_sum_locked(key, window_seconds)

    def add_and_sum(self, key: LedgerKey, notional_usd: Decimal, window_seconds: float) -> Decimal:
        with self._lock:
            self._entries.setdefault(key, deque()).append(
                LedgerEntry(ts=time.time(), notional_usd=notional_usd)
            )
            return self._window_sum_locked(key, window_seconds)

    def _window_sum_locked(self, key: LedgerKey, window_seconds: float) -> Decimal:
        cutoff = time.time() - window_seconds
        entries = self._entries.get(key)
        if not entries:
            return Decimal("0")
        # Evict expired entries from the left.
        while entries and entries[0].ts < cutoff:
            entries.popleft()
        return sum((e.notional_usd for e in entries), Decimal("0"))

    def clear(self, key: LedgerKey | None = None) -> None:
        with self._lock:
            if key is None:
                self._entries.clear()
            else:
                self._entries.pop(key, None)


def _validate_window_seconds(value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"window_seconds must be a finite number greater than zero, got {value!r}")


@dataclass
class SessionAggregateLedger:
    """Adapter the gate uses; wraps a ``LedgerStore`` with a default window.

    The window defaults to 24 hours (86400 s) — long enough that a desk
    splitting a single trade can't outrun it within a session, short
    enough that the materiality bar resets daily.

    ``window_seconds`` must be a finite number greater than zero; a zero or
    negative window would make every window sum empty and silently switch off
    split-trade aggregation. Raises ``ValueError`` on construction, or when the
    attribute is reassigned, for a bool, a non-number, NaN, infinity, zero or a
    negative value.
    """

    store: LedgerStore = field(default_factory=InMemoryLedgerStore)
    window_seconds: float = 86400.0

    def __setattr__(self, name: str, value: object) -> None:
        if name == "window_seconds":
            _validate_window_seconds(value)
        super().__setattr__(name, value)

    def contribute_and_check(
        self,
        *,
        actor_id: str,
        portfolio_id: str,
        notional_usd: Decimal,
        threshold_usd: Decimal,
    ) -> tuple[bool, Decimal]:
        """Add ``notional_usd`` to the ledger; return (over_threshold, running_total).

        The gate calls this for every T2 contribution. When the running
        total in the window crosses ``threshold_usd`` the gate routes
        to HITL — even if the single-call notional was below.

        Raises ``ValueError`` (without storing anything) when ``notional_usd``
        is negative, NaN, or infinite.
        """
        if not notional_usd.is_finite() or notional_usd < 0:
            raise ValueError(
                f"notional_usd must be a finite number zero or more, got {notional_usd!r}"
            )
        key = LedgerKey(actor_id=actor_id, portfolio_id=portfolio_id)
        if isinstance(self.store, AtomicLedgerStore):
            running = self.store.add_and_sum(key, notional_usd, self.window_seconds)
        else:
            self.store.add(key, notional_usd)
            running = self.store.window_sum(key, self.window_seconds)
        return running > threshold_usd, running

    def peek(self, *, actor_id: str, portfolio_id: str) -> Decimal:
        """Read-only: what's the current running total in the window?"""
        return self.store.window_sum(
            LedgerKey(actor_id=actor_id, portfolio_id=portfolio_id),
            self.window_seconds,
        )

    def reset(self, *, actor_id: str | None = None, portfolio_id: str | None = None) -> None:
        """Clear one actor/portfolio pair, or the whole ledger when neither is given.

        Raises ``ValueError`` when only one of ``actor_id`` and ``portfolio_id`` is
        given, rather than clearing every other actor's running total.
        """
        if (actor_id is None) != (portfolio_id is None):
            raise ValueError(
                "reset() needs both actor_id and portfolio_id to clear one pair, "
                "or neither to clear the whole ledger"
            )
        if actor_id is not None and portfolio_id is not None:
            self.store.clear(LedgerKey(actor_id=actor_id, portfolio_id=portfolio_id))
        else:
            self.store.clear()


# Module-global handle. In-memory until a host installs a shared store with
# ``set_default_ledger`` (the engine does when a database URL is configured).
_default_ledger = SessionAggregateLedger()


def default_ledger() -> SessionAggregateLedger:
    return _default_ledger


def set_default_ledger(ledger: SessionAggregateLedger) -> None:
    """Replace the module-global ledger, e.g. with one backed by a shared database."""
    global _default_ledger
    _default_ledger = ledger


__all__ = [
    "AtomicLedgerStore",
    "InMemoryLedgerStore",
    "LedgerEntry",
    "LedgerKey",
    "LedgerStore",
    "SessionAggregateLedger",
    "default_ledger",
    "set_default_ledger",
]
