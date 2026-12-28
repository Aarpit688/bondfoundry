"""QuantLib-backed bond pricing engine.

Same surface as ``bondfoundry.engines.BondPricingEngine`` so the factory
in ``engines/__init__.py`` can return either backend. When QuantLib
isn't importable, ``QuantLibBondPricingEngine.is_available()`` returns
False and adopters either install the optional dep or fall back to the
toy engine.
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from .conventions import convention_for_currency

logger = logging.getLogger("bondfoundry.pricing_quantlib.pricing")


def _import_quantlib() -> Any | None:
    try:
        import QuantLib as ql
    except ImportError:
        return None
    return ql


class QuantLibBondPricingEngine:
    """Vanilla fixed-rate bond pricing via QuantLib.

    Callables / FRNs / inflation-linked are subclasses; see
    ``CallableBondPricingEngine`` (not shipped in v0.3.0 — gates land
    when the production deployment provides a published reference
    bond to verify against).
    """

    @classmethod
    def is_available(cls) -> bool:
        return _import_quantlib() is not None

    def price_bond(
        self,
        *,
        currency: str,
        issue_date: date,
        maturity_date: date,
        coupon_rate: Decimal,
        face_value: Decimal,
        coupon_frequency: int,  # coupons per year (2 = semi-annual)
        yield_curve_points: list[tuple[Decimal, Decimal]],  # (term_years, rate)
        as_of: date,
        sector: str | None = None,
        zero_compounding: Literal["continuous", "annual"] = "continuous",
        unadjusted_accrual: bool = False,
    ) -> dict[str, Any]:
        """Return ``{clean, dirty, accrued, ytm}`` priced via QuantLib.

        ``unadjusted_accrual`` uses contractual coupon boundaries and
        modified-following payment dates for the QuantLib-SWIG convention.
        The default retains the existing schedule and payment conventions.

        ``zero_compounding`` describes the input zero quotes, not the coupon
        frequency or the compounding used to report yield to maturity.

        Raises ``RuntimeError`` if QuantLib isn't installed. Callers
        check ``is_available`` before dispatching to this backend.
        """
        ql = _import_quantlib()
        if ql is None:
            raise RuntimeError(
                "QuantLib is not installed; install the bondfoundry-engine[quantlib] extra"
            )

        conv = convention_for_currency(currency, sector=sector)
        ql.Settings.instance().evaluationDate = _to_ql_date(ql, as_of)

        calendar = _resolve_calendar(ql, conv.calendar.value)
        day_count = _resolve_day_count(ql, conv.day_count.value)
        settlement_days = conv.settlement_days

        # Some bonds accrue between contractual dates even when payment moves.
        accrual = ql.Unadjusted if unadjusted_accrual else ql.ModifiedFollowing
        schedule = ql.Schedule(
            _to_ql_date(ql, issue_date),
            _to_ql_date(ql, maturity_date),
            ql.Period(int(12 / coupon_frequency), ql.Months),
            calendar,
            accrual,
            accrual,
            ql.DateGeneration.Backward,
            False,
        )
        bond = ql.FixedRateBond(
            settlement_days,
            float(face_value),
            schedule,
            [float(coupon_rate)],
            day_count,
            ql.ModifiedFollowing if unadjusted_accrual else ql.Following,
        )

        # Build a piecewise-linear zero curve from the points; QuantLib's
        # ``ZeroCurve`` requires sorted dates + matching rates.
        dates = [_to_ql_date(ql, as_of)]
        rates = [float(yield_curve_points[0][1])]
        for term, rate in yield_curve_points:
            dt = ql.Date.from_date(_add_years(as_of, float(term)))
            dates.append(dt)
            rates.append(float(rate))
        curve_day_count = _resolve_day_count(ql, conv.discount_day_count.value)
        if zero_compounding == "annual":
            zero_curve = ql.ZeroCurve(
                dates, rates, curve_day_count, calendar, ql.Linear(), ql.Compounded, ql.Annual
            )
        elif zero_compounding == "continuous":
            zero_curve = ql.ZeroCurve(dates, rates, curve_day_count, calendar)
        else:
            raise ValueError(f"unsupported zero compounding: {zero_compounding!r}")
        ts_handle = ql.YieldTermStructureHandle(zero_curve)
        bond.setPricingEngine(ql.DiscountingBondEngine(ts_handle))

        clean = Decimal(str(bond.cleanPrice()))
        dirty = Decimal(str(bond.dirtyPrice()))
        accrued = Decimal(str(bond.accruedAmount()))
        # YTM compounded at the bond's own coupon frequency. QuantLib >= 1.3x
        # dropped the ``guess`` positional from this overload.
        ytm_frequency = _QL_FREQUENCY_BY_COUPONS.get(coupon_frequency, "Semiannual")
        ytm = Decimal(
            str(bond.bondYield(day_count, ql.Compounded, getattr(ql, ytm_frequency), 1e-8, 200))
        )
        return {
            "clean": clean,
            "dirty": dirty,
            "accrued": accrued,
            "ytm": ytm,
            "currency": currency,
        }


_QL_FREQUENCY_BY_COUPONS: dict[int, str] = {
    1: "Annual",
    2: "Semiannual",
    4: "Quarterly",
    12: "Monthly",
}


def _to_ql_date(ql: Any, py_date: date) -> Any:
    return ql.Date(py_date.day, py_date.month, py_date.year)


def _add_years(start: date, years: float) -> date:
    from datetime import timedelta

    return start + timedelta(days=int(years * 365.25))


def _resolve_calendar(ql: Any, tag: str) -> Any:
    if tag == "UnitedStates.GovernmentBond":
        return ql.UnitedStates(ql.UnitedStates.GovernmentBond)
    if tag == "TARGET":
        return ql.TARGET()
    if tag == "UnitedKingdom":
        return ql.UnitedKingdom()
    if tag == "Japan":
        return ql.Japan()
    if tag == "Switzerland":
        return ql.Switzerland()
    raise KeyError(f"unsupported calendar tag {tag!r}")


def _resolve_day_count(ql: Any, tag: str) -> Any:
    if tag.startswith("ActualActual"):
        if tag.endswith("ISDA"):
            return ql.ActualActual(ql.ActualActual.ISDA)
        if tag.endswith("AFB"):
            return ql.ActualActual(ql.ActualActual.AFB)
        return ql.ActualActual(ql.ActualActual.ISMA)
    if tag == "Actual360":
        return ql.Actual360()
    if tag == "Actual365Fixed":
        return ql.Actual365Fixed()
    if tag.startswith("Thirty360"):
        return ql.Thirty360(
            ql.Thirty360.BondBasis if tag.endswith("BondBasis") else ql.Thirty360.European
        )
    raise KeyError(f"unsupported day-count tag {tag!r}")


__all__ = ["QuantLibBondPricingEngine"]
