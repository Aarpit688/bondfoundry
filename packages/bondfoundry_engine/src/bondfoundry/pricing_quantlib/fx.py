"""Cross-currency materiality conversion.

The policy gate's materiality threshold is denominated in USD.
Non-USD trades convert through this layer before the gate sees them.
Adopters point the provider at ECB H.10, the FRB H.10 daily series, a
static CSV from treasury ops, or their own internal pricing service.

The provider returns a USD-equivalent for the given (currency, amount,
as_of). The conversion lands on the audit row's ``notional_usd``
column verbatim so an auditor can re-derive the gate decision.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Protocol


def _norm_currency(currency: str) -> str:
    return currency.strip().upper()


class FXProvider(Protocol):
    def rate(self, currency: str, as_of: date) -> Decimal:
        """USD per 1 unit of ``currency`` on ``as_of`` (or the closest prior business day)."""


@dataclass(frozen=True)
class StaticFXProvider:
    """In-process FX provider used in dev + tests."""

    rates: dict[tuple[str, date], Decimal]

    def rate(self, currency: str, as_of: date) -> Decimal:
        normalized = _norm_currency(currency)
        if normalized == "USD":
            return Decimal("1")
        # Closest prior date match.
        matches = [
            (day, rate)
            for (code, day), rate in self.rates.items()
            if _norm_currency(code) == normalized and day <= as_of
        ]
        if not matches:
            raise KeyError(f"no FX rate for {normalized} on or before {as_of}")
        return max(matches, key=lambda match: match[0])[1]


@dataclass(frozen=True)
class CSVFXProvider:
    """Load FX rates from a CSV with ``date,currency,rate_to_usd`` columns."""

    path: Path

    def _load(self) -> dict[tuple[str, date], Decimal]:
        out: dict[tuple[str, date], Decimal] = {}
        with self.path.open() as f:
            for row in csv.DictReader(f):
                out[(_norm_currency(row["currency"]), date.fromisoformat(row["date"]))] = Decimal(
                    row["rate_to_usd"]
                )
        return out

    def rate(self, currency: str, as_of: date) -> Decimal:
        normalized = _norm_currency(currency)
        if normalized == "USD":
            return Decimal("1")
        return StaticFXProvider(self._load()).rate(normalized, as_of)


class FXConverter:
    """Convert (amount, currency, as_of) → USD-equivalent."""

    def __init__(self, provider: FXProvider) -> None:
        self._provider = provider

    def convert(self, amount: Decimal, *, currency: str, as_of: date) -> Decimal:
        normalized = _norm_currency(currency)
        if normalized == "USD":
            return amount
        rate = self._provider.rate(normalized, as_of)
        return amount * rate


def convert_to_usd(
    amount: Decimal, *, currency: str, as_of: date, provider: FXProvider | None = None
) -> Decimal:
    """Convenience wrapper for one-shot conversions."""
    normalized = _norm_currency(currency)
    if normalized == "USD":
        return amount
    if provider is None:
        raise ValueError("non-USD conversion requires an FXProvider")
    return FXConverter(provider).convert(amount, currency=normalized, as_of=as_of)


__all__ = [
    "CSVFXProvider",
    "FXConverter",
    "FXProvider",
    "StaticFXProvider",
    "convert_to_usd",
]
