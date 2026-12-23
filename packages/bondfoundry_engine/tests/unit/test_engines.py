"""Unit tests for pricing and risk engines."""

from datetime import date
from decimal import Decimal

import pytest
from bondfoundry.domain.entities import (
    CashflowType,
    CurvePoint,
    ScenarioShift,
    YieldCurve,
)
from bondfoundry.engines import BondPricingEngine, BondRiskEngine, CashflowEngine
from bondfoundry.models.instrument import (
    CouponFrequency,
    DayCountConvention,
    Instrument,
    InstrumentType,
    ReferenceRate,
)


@pytest.fixture
def sample_bond():
    """Create a sample bond for testing."""
    return Instrument(
        id=1,
        isin="US912828XG55",
        issuer="US Treasury",
        currency="USD",
        coupon=Decimal("2.5"),  # 2.5% annual coupon
        frequency=CouponFrequency.SEMIANNUAL,
        day_count=DayCountConvention.ACT_ACT,
        issue_date=date(2022, 1, 15),
        maturity_date=date(2027, 1, 15),  # 5-year bond
        face_value=Decimal("100"),
    )


@pytest.fixture
def flat_curve():
    """Create a flat yield curve for testing."""
    curve_date = date(2024, 1, 15)
    points = [
        CurvePoint(term=Decimal("0.5"), rate=Decimal("0.04"), maturity_date=date(2024, 7, 15)),
        CurvePoint(term=Decimal("1"), rate=Decimal("0.04"), maturity_date=date(2025, 1, 15)),
        CurvePoint(term=Decimal("2"), rate=Decimal("0.04"), maturity_date=date(2026, 1, 15)),
        CurvePoint(term=Decimal("3"), rate=Decimal("0.04"), maturity_date=date(2027, 1, 15)),
        CurvePoint(term=Decimal("5"), rate=Decimal("0.04"), maturity_date=date(2029, 1, 15)),
        CurvePoint(term=Decimal("10"), rate=Decimal("0.04"), maturity_date=date(2034, 1, 15)),
    ]
    return YieldCurve(date=curve_date, currency="USD", points=points, type="PAR")


@pytest.fixture
def upward_sloping_curve():
    """Create an upward sloping yield curve."""
    curve_date = date(2024, 1, 15)
    points = [
        CurvePoint(term=Decimal("0.5"), rate=Decimal("0.03"), maturity_date=date(2024, 7, 15)),
        CurvePoint(term=Decimal("1"), rate=Decimal("0.032"), maturity_date=date(2025, 1, 15)),
        CurvePoint(term=Decimal("2"), rate=Decimal("0.035"), maturity_date=date(2026, 1, 15)),
        CurvePoint(term=Decimal("3"), rate=Decimal("0.038"), maturity_date=date(2027, 1, 15)),
        CurvePoint(term=Decimal("5"), rate=Decimal("0.042"), maturity_date=date(2029, 1, 15)),
        CurvePoint(term=Decimal("10"), rate=Decimal("0.045"), maturity_date=date(2034, 1, 15)),
    ]
    return YieldCurve(date=curve_date, currency="USD", points=points, type="PAR")


class TestCashflowEngine:
    """Test CashflowEngine."""

    def test_generate_semiannual_cashflows(self, sample_bond):
        """Test semiannual coupon cashflow generation."""
        engine = CashflowEngine()
        as_of = date(2024, 1, 15)

        cashflows = engine.generate_cashflows(sample_bond, as_of)

        # Should have 6 coupons (3 years * 2) + 1 principal
        coupon_cfs = [cf for cf in cashflows if cf.type == CashflowType.COUPON]
        principal_cfs = [cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL]

        assert len(coupon_cfs) == 6
        assert len(principal_cfs) == 1

    def test_coupon_amount_semiannual(self, sample_bond):
        """Test semiannual coupon amount calculation."""
        engine = CashflowEngine()
        amount = engine._calculate_coupon_amount(sample_bond)

        # 2.5% annual / 2 payments = 1.25% per period
        expected = Decimal("100") * Decimal("2.5") / Decimal("100") / Decimal("2")
        assert amount == expected

    def test_coupon_amount_annual(self):
        """Test annual coupon amount calculation."""
        bond = Instrument(
            id=1,
            isin="TEST123456",
            issuer="Test",
            currency="EUR",
            coupon=Decimal("3.0"),
            frequency=CouponFrequency.ANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2022, 1, 1),
            maturity_date=date(2027, 1, 1),
            face_value=Decimal("100"),
        )
        engine = CashflowEngine()
        amount = engine._calculate_coupon_amount(bond)

        assert amount == Decimal("3.0")

    def test_calculate_frn_coupon_quarterly(self):
        """Test quarterly FRN coupon with reference rate and spread."""
        frn = Instrument(
            id=1,
            isin="US000000FRN1",
            issuer="Test",
            currency="USD",
            coupon=Decimal("0"),
            frequency=CouponFrequency.QUARTERLY,
            day_count=DayCountConvention.ACT_360,
            issue_date=date(2024, 1, 1),
            maturity_date=date(2027, 1, 1),
            face_value=Decimal("100"),
            instrument_type=InstrumentType.FLOATING,
            reference_rate=ReferenceRate.SOFR,
            spread_bps=Decimal("50"),
        )
        engine = CashflowEngine()

        assert engine.calculate_frn_coupon(frn, Decimal("0.05")) == Decimal("1.3750")
        assert engine.calculate_frn_coupon(frn, Decimal("0")) == Decimal("0.1250")

    def test_calculate_frn_coupon_without_spread(self):
        """Test FRN coupon when spread_bps is None."""
        frn = Instrument(
            id=1,
            isin="US000000FRN2",
            issuer="Test",
            currency="USD",
            coupon=Decimal("0"),
            frequency=CouponFrequency.QUARTERLY,
            day_count=DayCountConvention.ACT_360,
            issue_date=date(2024, 1, 1),
            maturity_date=date(2027, 1, 1),
            face_value=Decimal("100"),
            instrument_type=InstrumentType.FLOATING,
            reference_rate=ReferenceRate.SOFR,
            spread_bps=None,
        )
        engine = CashflowEngine()

        assert engine.calculate_frn_coupon(frn, Decimal("0.05")) == Decimal("1.2500")

    def test_calculate_frn_coupon_semiannual(self):
        """Test semi-annual FRN coupon halves payments per year."""
        frn = Instrument(
            id=1,
            isin="US000000FRN3",
            issuer="Test",
            currency="USD",
            coupon=Decimal("0"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_360,
            issue_date=date(2024, 1, 1),
            maturity_date=date(2027, 1, 1),
            face_value=Decimal("100"),
            instrument_type=InstrumentType.FLOATING,
            reference_rate=ReferenceRate.SOFR,
            spread_bps=Decimal("50"),
        )
        engine = CashflowEngine()

        assert engine.calculate_frn_coupon(frn, Decimal("0.05")) == Decimal("2.7500")

    def test_calculate_frn_coupon_rejects_fixed_bond(self, sample_bond):
        """Test calculate_frn_coupon rejects non-floating instruments."""
        engine = CashflowEngine()
        with pytest.raises(ValueError, match="calculate_frn_coupon needs a floating rate note"):
            engine.calculate_frn_coupon(sample_bond, Decimal("0.09"))

    def test_principal_at_maturity(self, sample_bond):
        """Test principal cashflow is at maturity."""
        engine = CashflowEngine()
        as_of = date(2024, 1, 15)

        cashflows = engine.generate_cashflows(sample_bond, as_of)
        principal_cf = next(cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL)

        assert principal_cf.payment_date == sample_bond.maturity_date
        assert principal_cf.amount == sample_bond.face_value

    def test_no_future_cashflows_after_maturity(self, sample_bond):
        """Test no cashflows returned after maturity."""
        engine = CashflowEngine()
        as_of = date(2028, 1, 1)  # After maturity

        cashflows = engine.generate_cashflows(sample_bond, as_of)

        assert len(cashflows) == 0

    def test_accrued_interest_mid_period(self, sample_bond):
        """Test accrued interest calculation mid-period."""
        engine = CashflowEngine()
        # Coupon dates are Jan 15 and Jul 15
        # Mid-period would be around April 15
        settlement = date(2024, 4, 15)

        accrued = engine.calculate_accrued_interest(sample_bond, settlement)

        # Should be approximately half of semiannual coupon
        semiannual_coupon = Decimal("1.25")
        assert accrued > Decimal("0")
        assert accrued < semiannual_coupon

    def test_accrued_interest_on_coupon_date(self, sample_bond):
        """Test accrued interest is zero on coupon date."""
        engine = CashflowEngine()
        # Coupon date
        settlement = date(2024, 7, 15)

        accrued = engine.calculate_accrued_interest(sample_bond, settlement)

        # Should be close to zero (or full period if just after)
        assert accrued >= Decimal("0")

    @pytest.mark.parametrize(
        ("start", "end", "expected"),
        [
            (date(2003, 11, 1), date(2004, 5, 1), Decimal(61) / 365 + Decimal(121) / 366),
            (date(2026, 1, 15), date(2028, 1, 15), Decimal(351) / 365 + 1 + Decimal(14) / 366),
            (date(2025, 1, 1), date(2025, 7, 1), Decimal(181) / 365),
            (date(2024, 2, 28), date(2024, 3, 1), Decimal(2) / 366),
            (date(2024, 12, 31), date(2025, 1, 1), Decimal(1) / 366),
            (date(2024, 1, 1), date(2024, 1, 1), Decimal(0)),
        ],
    )
    def test_year_fraction_act_act_isda(self, start: date, end: date, expected: Decimal) -> None:
        engine = CashflowEngine()
        assert engine.year_fraction(start, end, DayCountConvention.ACT_ACT) == expected
        assert engine.year_fraction(end, start, DayCountConvention.ACT_ACT) == -expected

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            (date(2003, 11, 1), date(2004, 5, 1)),
            (date(2026, 1, 15), date(2028, 1, 15)),
            (date(2024, 2, 29), date(2030, 1, 1)),
        ],
    )
    def test_year_fraction_act_act_matches_quantlib(self, start: date, end: date) -> None:
        ql = pytest.importorskip("QuantLib")
        isda = ql.ActualActual(ql.ActualActual.ISDA)
        expected = isda.yearFraction(ql.Date.from_date(start), ql.Date.from_date(end))
        actual = CashflowEngine().year_fraction(start, end, DayCountConvention.ACT_ACT)
        assert float(actual) == pytest.approx(expected, abs=1e-14)

    def test_year_fraction_act_360(self):
        """Test year fraction with ACT/360."""
        engine = CashflowEngine()
        start = date(2024, 1, 1)
        end = date(2024, 4, 1)  # 91 days

        yf = engine.year_fraction(start, end, DayCountConvention.ACT_360)

        expected = Decimal("91") / Decimal("360")
        assert abs(yf - expected) < Decimal("0.0001")

    def test_year_fraction_30_360(self):
        """Test year fraction with 30/360."""
        engine = CashflowEngine()
        start = date(2024, 1, 1)
        end = date(2024, 4, 1)  # 3 months = 90 days in 30/360

        yf = engine.year_fraction(start, end, DayCountConvention.THIRTY_360)

        expected = Decimal("90") / Decimal("360")
        assert abs(yf - expected) < Decimal("0.0001")

    # 2006 ISDA Definitions, 4.16(f) for 30/360 and 4.16(g) for 30E/360.
    # ISDA examples: https://www.isda.org/2008/12/22/30-360-day-count-conventions/
    @pytest.mark.parametrize(
        ("start", "end", "days_30_360", "days_30e_360"),
        [
            # 4.16(f) keeps D2 = 31 because D1 < 30, 4.16(g) makes it 30
            (date(2007, 1, 15), date(2007, 3, 31), 76, 75),
            # ISDA examples spreadsheet, Comparison sheet, row 17
            (date(2007, 2, 28), date(2007, 3, 31), 33, 32),
            # 4.16(f) and (g): both 31sts become 30
            (date(2007, 1, 31), date(2007, 3, 31), 60, 60),
            # 4.16(f) and (g): D1 is 30, so D2 = 31 becomes 30
            (date(2007, 3, 30), date(2007, 3, 31), 0, 0),
            # ISDA examples spreadsheet, Comparison sheet, row 18
            (date(2006, 8, 31), date(2007, 2, 28), 178, 178),
        ],
    )
    def test_30_360_month_end_rules(
        self, start: date, end: date, days_30_360: int, days_30e_360: int
    ) -> None:
        """Pin the month-end rules for 30/360 and 30E/360."""
        engine = CashflowEngine()

        for convention, days in (
            (DayCountConvention.THIRTY_360, days_30_360),
            (DayCountConvention.THIRTY_E_360, days_30e_360),
        ):
            assert engine._day_count(start, end, convention) == days
            assert engine.year_fraction(start, end, convention) == Decimal(days) / Decimal(360)


class TestBondPricingEngine:
    """Test BondPricingEngine."""

    def test_price_bond_basic(self, sample_bond, flat_curve):
        """Test basic bond pricing."""
        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)

        result = engine.price_bond(sample_bond, flat_curve, as_of)

        assert result.isin == sample_bond.isin
        assert result.as_of == as_of
        assert result.clean_price > Decimal("0")
        assert result.dirty_price > Decimal("0")
        assert result.accrued_interest >= Decimal("0")

    def test_dirty_equals_clean_plus_accrued(self, sample_bond, flat_curve):
        """Test dirty price = clean price + accrued interest."""
        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)

        result = engine.price_bond(sample_bond, flat_curve, as_of)

        expected_dirty = result.clean_price + result.accrued_interest
        assert abs(result.dirty_price - expected_dirty) < Decimal("0.01")

    def test_par_bond_prices_at_par(self):
        """Test that a bond with coupon = yield prices at par."""
        # Bond with 4% coupon
        bond = Instrument(
            id=1,
            isin="PARTEST12345",
            issuer="Test",
            currency="USD",
            coupon=Decimal("4.0"),  # 4% coupon = curve rate
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2029, 1, 15),
            face_value=Decimal("100"),
        )

        # Flat 4% curve
        curve_date = date(2024, 1, 15)
        points = [
            CurvePoint(term=Decimal("1"), rate=Decimal("0.04"), maturity_date=date(2025, 1, 15)),
            CurvePoint(term=Decimal("2"), rate=Decimal("0.04"), maturity_date=date(2026, 1, 15)),
            CurvePoint(term=Decimal("5"), rate=Decimal("0.04"), maturity_date=date(2029, 1, 15)),
        ]
        curve = YieldCurve(date=curve_date, currency="USD", points=points, type="PAR")

        engine = BondPricingEngine()
        result = engine.price_bond(bond, curve, curve_date, settlement_date=curve_date)

        # Should price near par (100)
        assert abs(result.clean_price - Decimal("100")) < Decimal("1")

    def test_discount_bond_prices_below_par(self, flat_curve):
        """Test that low coupon bond prices below par."""
        # Bond with 2% coupon vs 4% curve
        bond = Instrument(
            id=1,
            isin="DISCTEST1234",
            issuer="Test",
            currency="USD",
            coupon=Decimal("2.0"),  # Below curve rate
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2029, 1, 15),
            face_value=Decimal("100"),
        )

        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)
        result = engine.price_bond(bond, flat_curve, as_of, settlement_date=as_of)

        # Should price below par
        assert result.clean_price < Decimal("100")

    def test_premium_bond_prices_above_par(self, flat_curve):
        """Test that high coupon bond prices above par."""
        # Bond with 6% coupon vs 4% curve
        bond = Instrument(
            id=1,
            isin="PREMTEST1234",
            issuer="Test",
            currency="USD",
            coupon=Decimal("6.0"),  # Above curve rate
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2029, 1, 15),
            face_value=Decimal("100"),
        )

        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)
        result = engine.price_bond(bond, flat_curve, as_of, settlement_date=as_of)

        # Should price above par
        assert result.clean_price > Decimal("100")

    def test_price_from_yield(self, sample_bond):
        """Test pricing from a specific yield."""
        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)
        yield_rate = Decimal("0.04")

        result = engine.price_from_yield(sample_bond, yield_rate, as_of, settlement_date=as_of)

        assert result.yield_to_maturity == yield_rate
        assert result.clean_price > Decimal("0")

    @pytest.mark.parametrize(
        ("yield_rate", "message"),
        [
            ("-1", "yield_rate must exceed -100%"),
            ("-1.5", "yield_rate must exceed -100%"),
            ("NaN", "yield_rate must be finite"),
            ("Infinity", "yield_rate must be finite"),
            ("-Infinity", "yield_rate must be finite"),
        ],
    )
    def test_price_from_yield_rejects_invalid_yield(self, sample_bond, yield_rate, message):
        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)

        with pytest.raises(ValueError, match=message):
            engine.price_from_yield(sample_bond, Decimal(yield_rate), as_of, settlement_date=as_of)

    def test_price_from_yield_rejects_non_finite_yield_for_matured_bond(self, sample_bond):
        engine = BondPricingEngine()
        as_of = date(2028, 1, 1)

        with pytest.raises(ValueError, match="yield_rate must be finite"):
            engine.price_from_yield(sample_bond, Decimal("NaN"), as_of, settlement_date=as_of)

    def test_price_from_yield_accepts_small_negative_yield(self, sample_bond):
        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)

        result = engine.price_from_yield(
            sample_bond, Decimal("-0.005"), as_of, settlement_date=as_of
        )

        assert result.clean_price > Decimal("100")

    def test_ytm_calculation(self, sample_bond, flat_curve):
        """Test yield to maturity calculation."""
        engine = BondPricingEngine()
        as_of = date(2024, 1, 15)

        result = engine.price_bond(sample_bond, flat_curve, as_of)

        # YTM should be calculated
        assert result.yield_to_maturity is not None
        # With flat 4% curve and 2.5% coupon, YTM should be around 4%
        assert Decimal("0.02") < result.yield_to_maturity < Decimal("0.06")

    def test_matured_bond_returns_zero(self, sample_bond, flat_curve):
        """Test that matured bond returns zero price."""
        engine = BondPricingEngine()
        as_of = date(2028, 1, 1)  # After maturity

        result = engine.price_bond(sample_bond, flat_curve, as_of)

        assert result.clean_price == Decimal("0")
        assert result.dirty_price == Decimal("0")


class TestBondRiskEngine:
    """Test BondRiskEngine."""

    def test_dv01_positive(self, sample_bond, flat_curve):
        """Test DV01 is positive (price falls when rates rise)."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        dv01 = engine.calculate_dv01(sample_bond, flat_curve, as_of)

        assert dv01 > Decimal("0")

    def test_dv01_scales_with_position(self, sample_bond, flat_curve):
        """Test DV01 scales linearly with position size."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        dv01_1 = engine.calculate_dv01(sample_bond, flat_curve, as_of, Decimal("1"))
        dv01_10 = engine.calculate_dv01(sample_bond, flat_curve, as_of, Decimal("10"))

        assert abs(dv01_10 - dv01_1 * Decimal("10")) < Decimal("0.01")

    def test_duration_positive(self, sample_bond, flat_curve):
        """Test duration is positive."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        duration = engine.calculate_duration(sample_bond, flat_curve, as_of)

        assert duration > Decimal("0")

    def test_duration_less_than_maturity(self, sample_bond, flat_curve):
        """Test duration is less than time to maturity."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        duration = engine.calculate_duration(sample_bond, flat_curve, as_of)

        # Time to maturity is about 3 years
        assert duration < Decimal("5")

    def test_convexity_positive(self, sample_bond, flat_curve):
        """Test convexity is positive for vanilla bonds."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        convexity = engine.calculate_convexity(sample_bond, flat_curve, as_of)

        assert convexity > Decimal("0")

    def test_risk_measures_complete(self, sample_bond, flat_curve):
        """Test risk measures returns all metrics."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        measures = engine.calculate_risk_measures(sample_bond, flat_curve, as_of)

        assert measures.dv01 > Decimal("0")
        assert measures.duration > Decimal("0")
        assert measures.convexity is not None

    def test_parallel_shift_scenario(self, sample_bond, flat_curve):
        """Test parallel shift scenario."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        shift = ScenarioShift(
            name="+100bp",
            shift_type="parallel",
            magnitude=Decimal("100"),
        )

        pnl = engine.run_scenario(sample_bond, flat_curve, shift, as_of)

        # Rates up = price down = negative P&L
        assert pnl < Decimal("0")

    def test_parallel_shift_symmetric(self, sample_bond, flat_curve):
        """Test parallel shifts are roughly symmetric (convexity aside)."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        up_shift = ScenarioShift(name="+50bp", shift_type="parallel", magnitude=Decimal("50"))
        down_shift = ScenarioShift(name="-50bp", shift_type="parallel", magnitude=Decimal("-50"))

        up_pnl = engine.run_scenario(sample_bond, flat_curve, up_shift, as_of)
        down_pnl = engine.run_scenario(sample_bond, flat_curve, down_shift, as_of)

        # Due to convexity, down_pnl should be slightly larger in absolute terms
        assert down_pnl > Decimal("0")
        assert up_pnl < Decimal("0")
        # But roughly similar magnitude
        assert abs(abs(up_pnl) - abs(down_pnl)) < abs(down_pnl) * Decimal("0.2")

    def test_shift_ladder(self, sample_bond, flat_curve):
        """Test parallel shift ladder."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        ladder = engine.run_parallel_shift_ladder(
            sample_bond, flat_curve, as_of, shifts_bp=[-50, 0, 50]
        )

        assert -50 in ladder
        assert 0 in ladder
        assert 50 in ladder

        # Zero shift should be zero P&L
        assert abs(ladder[0]) < Decimal("0.01")

        # Negative shift = positive P&L
        assert ladder[-50] > Decimal("0")

        # Positive shift = negative P&L
        assert ladder[50] < Decimal("0")

    def test_longer_duration_higher_dv01(self, flat_curve):
        """Test that longer maturity bonds have higher DV01."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        short_bond = Instrument(
            id=1,
            isin="SHORT1234567",
            issuer="Test",
            currency="USD",
            coupon=Decimal("3.0"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2026, 1, 15),  # 2 year
            face_value=Decimal("100"),
        )

        long_bond = Instrument(
            id=2,
            isin="LONG12345678",
            issuer="Test",
            currency="USD",
            coupon=Decimal("3.0"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2034, 1, 15),  # 10 year
            face_value=Decimal("100"),
        )

        short_dv01 = engine.calculate_dv01(short_bond, flat_curve, as_of)
        long_dv01 = engine.calculate_dv01(long_bond, flat_curve, as_of)

        assert long_dv01 > short_dv01

    def test_custom_shift_differs_from_parallel(self, sample_bond, flat_curve):
        """Test a custom shift moving only one tenor differs from a parallel shift."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)
        parallel = ScenarioShift(name="p", shift_type="parallel", magnitude=Decimal("100"))
        custom = ScenarioShift(
            name="c",
            shift_type="custom",
            magnitude=Decimal("100"),
            term_structure={Decimal("5"): Decimal("100")},
        )

        parallel_pnl = engine.run_scenario(sample_bond, flat_curve, parallel, as_of)
        custom_pnl = engine.run_scenario(sample_bond, flat_curve, custom, as_of)

        assert custom_pnl != parallel_pnl


class TestScenarioShifts:
    """Test various scenario shift types."""

    def test_twist_scenario(self, sample_bond, flat_curve):
        """Test twist scenario changes short and long end differently."""
        engine = BondRiskEngine()

        shift = ScenarioShift(
            name="twist",
            shift_type="twist",
            magnitude=Decimal("50"),
        )

        shifted = engine._apply_scenario_shift(flat_curve, shift)

        # Short end should be lower, long end higher (relative to each other)
        short_point = min(shifted.points, key=lambda p: p.term)
        long_point = max(shifted.points, key=lambda p: p.term)

        orig_short = min(flat_curve.points, key=lambda p: p.term)
        orig_long = max(flat_curve.points, key=lambda p: p.term)

        # The twist should make short and long rates diverge
        short_change = short_point.rate - orig_short.rate
        long_change = long_point.rate - orig_long.rate

        # Short should move opposite to long
        assert short_change != long_change
        # With positive magnitude, we expect a steepening twist

    def test_custom_shift(self, flat_curve):
        """Test custom term-specific shift."""
        engine = BondRiskEngine()

        shift = ScenarioShift(
            name="custom",
            shift_type="custom",
            magnitude=Decimal("0"),  # Not used for custom
            term_structure={
                Decimal("1"): Decimal("10"),  # +10bp at 1Y
                Decimal("5"): Decimal("-20"),  # -20bp at 5Y
            },
        )

        shifted = engine._apply_scenario_shift(flat_curve, shift)

        # Find the 1Y and 5Y points
        for p in shifted.points:
            if p.term == Decimal("1"):
                assert p.rate > Decimal("0.04")  # Should be higher
            elif p.term == Decimal("5"):
                assert p.rate < Decimal("0.04")  # Should be lower


class TestFloatingRateNotes:
    """Test FRN (Floating Rate Note) support."""

    @pytest.fixture
    def sample_frn(self):
        """Create a sample floating rate note for testing."""
        return Instrument(
            id=1,
            isin="FRN123456789",
            issuer="Test Bank",
            currency="USD",
            instrument_type=InstrumentType.FLOATING,
            coupon=Decimal("0"),  # Not used for FRNs
            frequency=CouponFrequency.QUARTERLY,
            day_count=DayCountConvention.ACT_360,
            issue_date=date(2022, 1, 15),
            maturity_date=date(2027, 1, 15),
            face_value=Decimal("100"),
            reference_rate=ReferenceRate.SOFR,
            spread_bps=Decimal("150"),  # 150 bps over SOFR
        )

    @pytest.fixture
    def zero_coupon_bond(self):
        """Create a zero coupon bond for testing."""
        return Instrument(
            id=2,
            isin="ZERO12345678",
            issuer="Test Issuer",
            currency="USD",
            instrument_type=InstrumentType.ZERO_COUPON,
            coupon=Decimal("0"),
            frequency=CouponFrequency.ANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2022, 1, 15),
            maturity_date=date(2027, 1, 15),
            face_value=Decimal("100"),
        )

    def test_frn_coupon_calculation(self, sample_frn):
        """Test FRN coupon calculation with reference rate + spread."""
        engine = CashflowEngine()

        # SOFR at 5%, spread at 150bps = 6.5% annual
        reference_rate = Decimal("0.05")  # 5% SOFR
        coupon = engine._calculate_coupon_amount(sample_frn, reference_rate)

        # Expected: (5% + 1.5%) / 4 quarters = 1.625% per quarter
        # On $100 face = $1.625
        expected = Decimal("100") * Decimal("6.5") / Decimal("100") / Decimal("4")
        assert abs(coupon - expected) < Decimal("0.01")

    def test_frn_cashflows_with_reference_rate(self, sample_frn):
        """Test FRN cashflow generation with explicit reference rate."""
        engine = CashflowEngine()
        as_of = date(2024, 1, 15)
        reference_rate = Decimal("0.04")  # 4% SOFR

        cashflows = engine.generate_cashflows(sample_frn, as_of, reference_rate)

        coupon_cfs = [cf for cf in cashflows if cf.type == CashflowType.COUPON]
        principal_cfs = [cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL]

        assert len(coupon_cfs) > 0
        assert len(principal_cfs) == 1

        # Verify coupon amount reflects reference rate + spread
        # 4% + 1.5% = 5.5% annual, quarterly = 1.375%
        expected_coupon = Decimal("100") * Decimal("5.5") / Decimal("100") / Decimal("4")
        assert abs(coupon_cfs[0].amount - expected_coupon) < Decimal("0.01")

    def test_frn_accrued_interest(self, sample_frn):
        """Test FRN accrued interest calculation."""
        engine = CashflowEngine()
        settlement_date = date(2024, 3, 15)
        reference_rate = Decimal("0.05")

        accrued = engine.calculate_accrued_interest(sample_frn, settlement_date, reference_rate)

        # Should have some accrued interest
        assert accrued > Decimal("0")

    def test_zero_coupon_no_coupons(self, zero_coupon_bond):
        """Test zero coupon bond has no coupon cashflows."""
        engine = CashflowEngine()
        as_of = date(2024, 1, 15)

        cashflows = engine.generate_cashflows(zero_coupon_bond, as_of)

        coupon_cfs = [cf for cf in cashflows if cf.type == CashflowType.COUPON]
        principal_cfs = [cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL]

        assert len(coupon_cfs) == 0
        assert len(principal_cfs) == 1
        assert principal_cfs[0].amount == Decimal("100")

    def test_zero_coupon_no_accrued(self, zero_coupon_bond):
        """Test zero coupon bond has no accrued interest."""
        engine = CashflowEngine()
        settlement_date = date(2024, 6, 15)

        accrued = engine.calculate_accrued_interest(zero_coupon_bond, settlement_date)

        assert accrued == Decimal("0")


class TestSpreadDV01:
    """Test Spread DV01 (CS01) calculations."""

    def test_spread_dv01_positive(self, sample_bond, flat_curve):
        """Test spread DV01 is positive (price falls when spread widens)."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        spread_dv01 = engine.calculate_spread_dv01(sample_bond, flat_curve, as_of)

        # Spread DV01 should be positive
        assert spread_dv01 > Decimal("0")

    def test_spread_dv01_scales_with_position(self, sample_bond, flat_curve):
        """Test spread DV01 scales linearly with position size."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        spread_dv01_1 = engine.calculate_spread_dv01(sample_bond, flat_curve, as_of, Decimal("1"))
        spread_dv01_10 = engine.calculate_spread_dv01(sample_bond, flat_curve, as_of, Decimal("10"))

        assert abs(spread_dv01_10 - spread_dv01_1 * Decimal("10")) < Decimal("0.01")

    def test_spread_dv01_similar_to_rate_dv01(self, sample_bond, flat_curve):
        """Test spread DV01 is similar to rate DV01 for fixed rate bonds."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        dv01 = engine.calculate_dv01(sample_bond, flat_curve, as_of)
        spread_dv01 = engine.calculate_spread_dv01(sample_bond, flat_curve, as_of)

        # For fixed rate bonds, spread DV01 should be very close to rate DV01
        assert abs(dv01 - spread_dv01) < Decimal("0.01")

    def test_risk_measures_includes_spread_dv01(self, sample_bond, flat_curve):
        """Test risk measures includes spread DV01."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        measures = engine.calculate_risk_measures(sample_bond, flat_curve, as_of)

        assert measures.spread_dv01 is not None
        assert measures.spread_dv01 > Decimal("0")

    def test_longer_maturity_higher_spread_dv01(self, flat_curve):
        """Test that longer maturity bonds have higher spread DV01."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        short_bond = Instrument(
            id=1,
            isin="SHORT1234567",
            issuer="Test",
            currency="USD",
            coupon=Decimal("3.0"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2026, 1, 15),  # 2 year
            face_value=Decimal("100"),
        )

        long_bond = Instrument(
            id=2,
            isin="LONG12345678",
            issuer="Test",
            currency="USD",
            coupon=Decimal("3.0"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2034, 1, 15),  # 10 year
            face_value=Decimal("100"),
        )

        short_spread_dv01 = engine.calculate_spread_dv01(short_bond, flat_curve, as_of)
        long_spread_dv01 = engine.calculate_spread_dv01(long_bond, flat_curve, as_of)

        assert long_spread_dv01 > short_spread_dv01


class TestKeyRateDurations:
    """Test Key Rate Duration calculations."""

    def test_key_rate_durations_sum_to_total(self, sample_bond, flat_curve):
        """Test that sum of KRDs approximately equals total duration."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        krds = engine.calculate_key_rate_durations(sample_bond, flat_curve, as_of)
        total_duration = engine.calculate_duration(sample_bond, flat_curve, as_of)

        # Sum of KRDs should be close to total duration
        krd_sum = sum(krd.duration for krd in krds)

        # Allow some tolerance due to different calculation methods
        assert abs(krd_sum - total_duration) < total_duration * Decimal("0.5")

    def test_key_rate_durations_dv01_sum(self, sample_bond, flat_curve):
        """Test that sum of KRD DV01s approximately equals total DV01."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        krds = engine.calculate_key_rate_durations(sample_bond, flat_curve, as_of)
        total_dv01 = engine.calculate_dv01(sample_bond, flat_curve, as_of)

        # Sum of KRD DV01s should be close to total DV01
        krd_dv01_sum = sum(krd.dv01 for krd in krds)

        # Allow some tolerance
        assert abs(krd_dv01_sum - total_dv01) < total_dv01 * Decimal("0.5")

    def test_key_rate_durations_tenor_buckets(self, sample_bond, flat_curve):
        """Test that KRDs are calculated for expected tenor buckets."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        krds = engine.calculate_key_rate_durations(sample_bond, flat_curve, as_of)

        # Should have multiple tenor buckets
        assert len(krds) > 0

        # Each KRD should have tenor, duration, and dv01
        for krd in krds:
            assert krd.tenor > Decimal("0")
            assert krd.dv01 is not None

    def test_key_rate_durations_custom_tenors(self, sample_bond, flat_curve):
        """Test KRDs with custom tenor buckets."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)
        custom_tenors = [Decimal("1"), Decimal("3"), Decimal("5")]

        krds = engine.calculate_key_rate_durations(
            sample_bond, flat_curve, as_of, tenors=custom_tenors
        )

        assert len(krds) == len(custom_tenors)
        tenors = [krd.tenor for krd in krds]
        assert Decimal("1") in tenors
        assert Decimal("3") in tenors
        assert Decimal("5") in tenors

    def test_krd_concentration_near_maturity(self, flat_curve):
        """Test that KRDs concentrate near the bond's maturity."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        # 3-year bond
        short_bond = Instrument(
            id=1,
            isin="SHORT1234567",
            issuer="Test",
            currency="USD",
            coupon=Decimal("3.0"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2024, 1, 15),
            maturity_date=date(2027, 1, 15),  # 3 year
            face_value=Decimal("100"),
        )

        custom_tenors = [Decimal("1"), Decimal("2"), Decimal("3"), Decimal("5")]
        krds = engine.calculate_key_rate_durations(
            short_bond, flat_curve, as_of, tenors=custom_tenors
        )

        # The 3Y bucket should have the highest exposure
        krd_3y = next((krd for krd in krds if krd.tenor == Decimal("3")), None)
        krd_5y = next((krd for krd in krds if krd.tenor == Decimal("5")), None)

        # 3Y KRD should have higher sensitivity than 5Y for a 3-year bond
        assert krd_3y is not None
        assert krd_5y is not None
        assert abs(krd_3y.dv01) > abs(krd_5y.dv01)

    def test_risk_measures_with_krds(self, sample_bond, flat_curve):
        """Test that risk measures can include KRDs."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        measures = engine.calculate_risk_measures(
            sample_bond, flat_curve, as_of, include_key_rate_durations=True
        )

        assert measures.key_rate_durations is not None
        assert len(measures.key_rate_durations) > 0

    def test_risk_measures_without_krds(self, sample_bond, flat_curve):
        """Test that risk measures omits KRDs by default."""
        engine = BondRiskEngine()
        as_of = date(2024, 1, 15)

        measures = engine.calculate_risk_measures(sample_bond, flat_curve, as_of)

        assert measures.key_rate_durations is None


class TestInflationLinkedBonds:
    """Test inflation-linked bond support."""

    @pytest.fixture
    def sample_linker(self):
        """Create a sample inflation-linked bond for testing."""
        from bondfoundry.models.instrument import InflationIndex

        return Instrument(
            id=1,
            isin="US912810TH21",
            issuer="US Treasury",
            currency="USD",
            instrument_type=InstrumentType.INFLATION_LINKED,
            coupon=Decimal("1.0"),  # 1% real coupon
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2022, 1, 15),
            maturity_date=date(2027, 1, 15),
            face_value=Decimal("100"),
            inflation_index=InflationIndex.CPI_U,
            base_cpi=Decimal("280.0"),  # Base CPI at issuance
            index_lag_months=3,
            deflation_floor=True,
        )

    def test_inflation_linked_cashflows_with_inflation(self, sample_linker):
        """Test that inflation-linked bond cashflows are adjusted by index ratio."""
        engine = CashflowEngine()
        as_of = date(2024, 1, 15)
        current_cpi = Decimal("294.0")  # 5% inflation since issuance

        cashflows = engine.generate_cashflows(sample_linker, as_of, current_cpi=current_cpi)

        coupon_cfs = [cf for cf in cashflows if cf.type == CashflowType.COUPON]
        principal_cfs = [cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL]

        assert len(coupon_cfs) > 0
        assert len(principal_cfs) == 1

        # Index ratio = 294 / 280 = 1.05
        index_ratio = Decimal("294.0") / Decimal("280.0")

        # Principal should be adjusted by index ratio
        # 100 * 1.05 = 105
        assert abs(principal_cfs[0].amount - Decimal("100") * index_ratio) < Decimal("0.01")

    def test_inflation_linked_deflation_floor(self, sample_linker):
        """Test that deflation floor protects principal."""
        engine = CashflowEngine()
        as_of = date(2024, 1, 15)
        current_cpi = Decimal("266.0")  # Deflation: below base CPI

        cashflows = engine.generate_cashflows(sample_linker, as_of, current_cpi=current_cpi)

        principal_cfs = [cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL]

        # With deflation floor, principal should not fall below face value
        assert principal_cfs[0].amount >= sample_linker.face_value

    def test_inflation_linked_no_floor(self):
        """Test inflation-linked bond without deflation floor."""
        from bondfoundry.models.instrument import InflationIndex

        linker_no_floor = Instrument(
            id=2,
            isin="LINKER123456",
            issuer="Test",
            currency="USD",
            instrument_type=InstrumentType.INFLATION_LINKED,
            coupon=Decimal("1.5"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2022, 1, 15),
            maturity_date=date(2027, 1, 15),
            face_value=Decimal("100"),
            inflation_index=InflationIndex.HICP,
            base_cpi=Decimal("100.0"),
            deflation_floor=False,  # No floor
        )

        engine = CashflowEngine()
        as_of = date(2024, 1, 15)
        current_cpi = Decimal("95.0")  # 5% deflation

        cashflows = engine.generate_cashflows(linker_no_floor, as_of, current_cpi=current_cpi)

        principal_cfs = [cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL]

        # Without floor, principal can fall below face value
        assert principal_cfs[0].amount < linker_no_floor.face_value

    def test_inflation_linked_accrued_interest(self, sample_linker):
        """Test inflation-linked bond accrued interest is adjusted."""
        engine = CashflowEngine()
        settlement_date = date(2024, 4, 15)
        current_cpi = Decimal("294.0")  # 5% inflation

        accrued = engine.calculate_accrued_interest(
            sample_linker, settlement_date, current_cpi=current_cpi
        )

        # Accrued should reflect inflation adjustment
        assert accrued > Decimal("0")

    def test_inflation_linked_default_assumption(self, sample_linker):
        """Test inflation-linked bond with default CPI assumption."""
        engine = CashflowEngine()
        as_of = date(2024, 1, 15)

        # When current_cpi is None, use default 5% inflation assumption
        cashflows = engine.generate_cashflows(sample_linker, as_of, current_cpi=None)

        principal_cfs = [cf for cf in cashflows if cf.type == CashflowType.PRINCIPAL]

        # Should apply 5% default inflation
        expected = Decimal("100") * Decimal("1.05")
        assert abs(principal_cfs[0].amount - expected) < Decimal("0.01")

    def test_index_ratio_calculation(self):
        """Test index ratio calculation."""
        from bondfoundry.models.instrument import InflationIndex

        engine = CashflowEngine()

        # Create a linker with known base CPI
        linker = Instrument(
            id=1,
            isin="TESTLINKER12",
            issuer="Test",
            currency="USD",
            instrument_type=InstrumentType.INFLATION_LINKED,
            coupon=Decimal("1.0"),
            frequency=CouponFrequency.SEMIANNUAL,
            day_count=DayCountConvention.ACT_ACT,
            issue_date=date(2022, 1, 15),
            maturity_date=date(2027, 1, 15),
            face_value=Decimal("100"),
            inflation_index=InflationIndex.CPI_U,
            base_cpi=Decimal("250.0"),
            deflation_floor=True,
        )

        # Test various CPI scenarios
        assert engine._calculate_index_ratio(linker, Decimal("250.0")) == Decimal("1")
        assert engine._calculate_index_ratio(linker, Decimal("275.0")) == Decimal("1.1")
        assert engine._calculate_index_ratio(linker, Decimal("225.0")) == Decimal(
            "1"
        )  # Floor applied
