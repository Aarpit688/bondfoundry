"""Replicate the fixed-rate example, with no downloaded inputs at test time."""

from datetime import date
from decimal import Decimal

import pytest


@pytest.fixture(scope="module")
def ql():
    # Skip at setup so a parity-only run still collects a test and exits cleanly.
    return pytest.importorskip("QuantLib")


def _reference(ql):
    # Inputs: https://github.com/lballabio/QuantLib-SWIG/blob/v1.42.1/Python/examples/bonds.py
    settle = ql.Date(18, 9, 2008)
    ql.Settings.instance().evaluationDate = ql.Date(15, 9, 2008)
    us = ql.UnitedStates(ql.UnitedStates.GovernmentBond)
    basis = ql.ActualActual(ql.ActualActual.Bond)
    clock = ql.ActualActual(ql.ActualActual.ISDA)

    def schedule(start, end):
        return ql.Schedule(
            start,
            end,
            ql.Period(ql.Semiannual),
            us,
            ql.Unadjusted,
            ql.Unadjusted,
            ql.DateGeneration.Backward,
            False,
        )

    instruments = [
        ql.DepositRateHelper(
            rate,
            ql.Period(months, ql.Months),
            3,
            ql.TARGET(),
            ql.ModifiedFollowing,
            True,
            ql.Actual365Fixed(),
        )
        for months, rate in [(3, 0.0096), (6, 0.0145), (12, 0.0194)]
    ]
    for start, end, coupon, quote in [
        ((15, 3, 2005), (31, 8, 2010), 0.02375, 100.390625),
        ((15, 6, 2005), (31, 8, 2011), 0.04625, 106.21875),
        ((30, 6, 2006), (31, 8, 2013), 0.03125, 100.59375),
        ((15, 11, 2002), (15, 8, 2018), 0.04, 101.6875),
        ((15, 5, 1987), (15, 5, 2038), 0.045, 102.140625),
    ]:
        issue = ql.Date(*start)
        instruments.append(
            ql.FixedRateBondHelper(
                ql.QuoteHandle(ql.SimpleQuote(quote)),
                3,
                100,
                schedule(issue, ql.Date(*end)),
                [coupon],
                basis,
                ql.Unadjusted,
                100,
                issue,
            )
        )
    curve = ql.PiecewiseFlatForward(settle, instruments, clock)
    issue = ql.Date(15, 5, 2007)
    bond = ql.FixedRateBond(
        3,
        100,
        schedule(issue, ql.Date(15, 5, 2017)),
        [0.045],
        basis,
        ql.ModifiedFollowing,
        100,
        issue,
    )
    bond.setPricingEngine(ql.DiscountingBondEngine(ql.YieldTermStructureHandle(curve)))
    assert bond.settlementDate() == settle
    expected = [bond.cleanPrice(), bond.dirtyPrice(), bond.accruedAmount()]
    dates = sorted({cf.date() for cf in bond.cashflows() if cf.date() > settle})
    return expected, settle, curve, clock, dates


def test_fixed_rate_example(ql):
    from bondfoundry.desk.analytics import BondTerms, CurveNode, MarketInput, price
    from bondfoundry.pricing_quantlib import QuantLibBondPricingEngine

    settings = ql.Settings.instance()
    previous = settings.evaluationDate
    try:
        expected, settle, curve, clock, dates = _reference(ql)
        # Engine has a fixed T+1 USD convention. Use the prior business day and
        # a zero-rate bridge to keep the reference settlement discount equal to 1.
        anchor = ql.Date(17, 9, 2008)
        points = []
        nodes = []
        for day in [settle, *dates]:
            # _add_years truncates to calendar days. Half-day offset avoids
            # losing a day to floating-point conversion at the boundary.
            tenor = Decimal(day - anchor + 0.5) / Decimal("365.25")
            rate = curve.zeroRate(day, clock, ql.Continuous).rate() if day > settle else 0
            t = clock.yearFraction(settle, day)
            points.append((tenor, Decimal(str(rate * t / clock.yearFraction(anchor, day)))))
            if day > settle:
                nodes.append(
                    CurveNode(
                        tenor_years=Decimal(str(t)),
                        rate_pct=Decimal(
                            str(curve.zeroRate(day, clock, ql.Compounded, ql.Annual).rate() * 100)
                        ),
                    )
                )
        start, end = date(2007, 5, 15), date(2017, 5, 15)
        engine = QuantLibBondPricingEngine()
        inputs = {
            "currency": "USD",
            "issue_date": start,
            "maturity_date": end,
            "coupon_rate": Decimal(".045"),
            "face_value": Decimal(100),
            "coupon_frequency": 2,
            "yield_curve_points": points,
            "as_of": anchor.to_date(),
            "zero_compounding": "continuous",
        }
        default = engine.price_bond(**inputs)
        backend = engine.price_bond(**inputs, unadjusted_accrual=True)
        # May 15 to Sep 18 is 126 days. Nov 15 was a Saturday, so the
        # default accrual period ends on Nov 17 (186 days instead of 184).
        assert float(default["accrued"]) == pytest.approx(2.25 * 126 / 186, abs=1e-6)
        assert expected[2] == pytest.approx(2.25 * 126 / 184, abs=1e-6)
        assert float(default["dirty"]) == pytest.approx(expected[1], abs=1e-6)
        desk = price(
            BondTerms(coupon_pct=Decimal("4.5"), issue_date=start, maturity_date=end),
            MarketInput(curve=nodes),
            date(2008, 9, 15),
            settlement_date=settle.to_date(),
        )
        actual = [float(backend[k]) for k in ("clean", "dirty", "accrued")]
        builtin = [float(desk[k]) for k in ("clean_price", "dirty_price", "accrued_interest")]
        # The desk discounts at contractual coupon dates, including weekends.
        # The reference pays on modified-following dates. Interpolation of the
        # sampled annual rates at those earlier dates adds a small residual.
        # Allow 0.2 bp of par for this one fixture, including desk rounding.
        # This is a regression budget, not 1e-6 parity for the built-in engine.
        assert actual == pytest.approx(expected, abs=1e-6)
        assert builtin[:2] == pytest.approx(expected[:2], abs=0.002)
        assert builtin[2] == pytest.approx(expected[2], abs=0.00005)
        assert desk["settlement_date"] == "2008-09-18"
    finally:
        settings.evaluationDate = previous


def test_opt_in_payment_roll_at_month_end(ql):
    """Unlike the example, this payment rolls into the previous business day."""
    from math import exp

    from bondfoundry.pricing_quantlib import QuantLibBondPricingEngine

    settings = ql.Settings.instance()
    previous = settings.evaluationDate
    try:
        # One remaining semiannual payment of 102.25. August 31 is a Sunday.
        # Modified Following pays on Friday August 29, not in September.
        result = QuantLibBondPricingEngine().price_bond(
            currency="USD",
            issue_date=date(2024, 8, 31),
            maturity_date=date(2025, 8, 31),
            coupon_rate=Decimal("0.045"),
            face_value=Decimal(100),
            coupon_frequency=2,
            yield_curve_points=[(Decimal(1), Decimal("0.05"))],
            as_of=date(2025, 3, 3),
            zero_compounding="continuous",
            unadjusted_accrual=True,
        )
        days = (date(2025, 8, 29) - date(2025, 3, 4)).days
        assert float(result["dirty"]) == pytest.approx(102.25 * exp(-0.05 * days / 365), abs=1e-6)
    finally:
        settings.evaluationDate = previous
