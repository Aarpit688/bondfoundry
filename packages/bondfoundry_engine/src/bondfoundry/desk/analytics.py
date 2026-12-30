"""Stateless fixed-income analytics for the desk toolkit.

Everything here is a pure function over explicit inputs — bond terms,
a curve (or a flat yield) and a valuation date. No database, no network,
no policy gate. The same functions back:

- the ``bondfoundry-mcp --mode desk`` MCP server (Claude, Cursor, ...)
- the ``bondfoundry-desk`` CLI (CSV / Excel / Parquet in and out)
- notebooks and framework integrations (LangChain, OpenAI Agents SDK)

Prices come from the engine's own cashflow generator and
:class:`~bondfoundry.engines.BondPricingEngine`, so they match the governed
``price_bond`` MCP tool for the same instrument and curve. Risk is computed
here by central finite differences (±1bp) on the same discounting code at
full precision, rather than on 4-decimal rounded prices.

Model notes (also surfaced in every result under ``model``):

- Legacy zero inputs use a linearly-interpolated curve with annual
  compounding, ``DF(t) = 1 / (1 + r(t)) ** t``; ``t`` uses the bond's
  day-count basis. A flat yield is a one-point curve.
- Par quotes bootstrap continuous zeros with a separate discount clock.
  Shocks move zero rates, not the original coupon quotes.
- Settlement defaults to valuation date + 2 weekdays (no holiday calendar).
  Asset swaps instead require settlement and use ACT/365 for curve times.
- Prices are per 100 face. DV01 and P&L are scaled to ``notional``
  (face amount, in bond currency). Key-rate durations bump one curve node
  at a time, so with a flat yield there is a single bucket.
- The optional QuantLib cross-check reprices with ``ql.FixedRateBond`` on
  a zero curve built from the same points (requires the ``quantlib``
  extra). Large differences usually mean convention mismatch, not a bug —
  treat it as a sanity check, not a second source of truth.
"""

from __future__ import annotations

import math
import numbers
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..domain.entities import (
    CashflowType,
    CurveDayCount,
    CurvePoint,
    Interpolation,
    PricingResult,
    ScenarioShift,
    YieldCurve,
)
from ..engines import BondPricingEngine, BondRiskEngine, CashflowEngine, curves
from ..engines.cashflow import coupon_schedule
from ..engines.risk import _BP, _REF_FACE, _central_risk, _Valuer
from ..engines.settlement import settlement_date as settlement_date_for
from ..engines.spreads import MAX_ITERATIONS, RATE_TOLERANCE, solve_spreads
from ..models.instrument import (
    CouponFrequency,
    DayCountConvention,
    Instrument,
    InstrumentType,
)

Frequency = Literal["annual", "semiannual", "quarterly", "monthly"]
DayCount = Literal["ACT/ACT", "ACT/360", "ACT/365", "30/360", "30E/360"]
ShiftType = Literal["parallel", "twist", "butterfly"]

MODEL_DESCRIPTION = (
    "bondfoundry builtin DCF: linear-interpolated curve, annual compounding, "
    "day-count year fractions, per-currency settlement lag and holiday calendar"
)

_FREQ_MONTHS = {"annual": 12, "semiannual": 6, "quarterly": 3, "monthly": 1}

_cashflow_engine = CashflowEngine()
_pricing_engine = BondPricingEngine(_cashflow_engine)
_risk_engine = BondRiskEngine(_pricing_engine, _cashflow_engine)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class BondTerms(BaseModel):
    """Static terms of a fixed-rate or zero-coupon bullet bond."""

    model_config = ConfigDict(extra="forbid")

    coupon_pct: Decimal = Field(
        ge=0,
        le=100,
        description="Annual coupon rate in percent (4.25 means 4.25%). Use 0 for a zero-coupon bond.",
    )
    maturity_date: date = Field(description="Final maturity / redemption date (YYYY-MM-DD).")
    issue_date: date | None = Field(
        default=None,
        description=(
            "Issue / accrual start date. Optional: when omitted the last regular coupon "
            "date on or before the valuation date is used, which gives the right accrued "
            "interest for a seasoned bond with a regular schedule."
        ),
    )
    frequency: Frequency = Field(default="semiannual", description="Coupon frequency.")
    day_count: DayCount = Field(default="ACT/ACT", description="Day-count convention.")
    currency: str = Field(
        default="USD", min_length=3, max_length=3, description="ISO 4217 currency code."
    )
    face_value: Decimal = Field(
        default=Decimal("100"), gt=0, description="Face value per bond (price quotes are per 100)."
    )
    isin: str | None = Field(
        default=None, description="Optional identifier echoed back in results (any 12-char ISIN)."
    )

    @model_validator(mode="after")
    def _check_dates(self) -> BondTerms:
        if self.issue_date is not None and self.issue_date >= self.maturity_date:
            raise ValueError("issue_date must be before maturity_date")
        return self


class FloatingLeg(BaseModel):
    """Simple term index, fixing at period start and paying at period end."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    index: str = Field(min_length=1)
    reset_frequency: Frequency
    payment_frequency: Frequency
    day_count: Literal["ACT/360", "ACT/365"]
    calendar: Literal["NullCalendar"]
    first_fixing_pct: Decimal = Field(description="Known fixing at settlement, in percent.")

    @model_validator(mode="after")
    def _matching_periods(self) -> FloatingLeg:
        if self.reset_frequency != self.payment_frequency:
            raise ValueError("reset and payment frequencies must match")
        return self


class CurveNode(BaseModel):
    """One point on a zero / par curve."""

    model_config = ConfigDict(extra="forbid")

    tenor_years: Decimal = Field(gt=0, description="Tenor in years (0.25 = 3M, 10 = 10Y).")
    rate_pct: Decimal = Field(description="Rate in percent (4.10 means 4.10%).")


class ParNode(BaseModel):
    """One semiannual par bond, quoted in percent like other desk rates."""

    model_config = ConfigDict(extra="forbid")
    months: int = Field(gt=0, le=1200, strict=True)
    rate_pct: Decimal = Field(
        gt=-200, allow_inf_nan=False, description="Annual par yield in percent (4 means 4%)."
    )


class ParCurve(BaseModel):
    """Par yields at distinct month tenors, in any order. Coupon dates are unadjusted."""

    model_config = ConfigDict(extra="forbid")
    quotes: list[ParNode] = Field(min_length=1)
    interpolation: Interpolation = "log_linear_discount"
    day_count: CurveDayCount = "ACT/365"

    @model_validator(mode="after")
    def _unique(self) -> ParCurve:
        if len({q.months for q in self.quotes}) != len(self.quotes):
            raise ValueError("par quotes must have distinct tenors")
        return self

    def build(self, valuation_date: date, currency: str, source: str) -> curves.CurveConstruction:
        return curves.bootstrap_curve(
            valuation_date,
            currency.upper(),
            [curves.ParQuote(months=q.months, rate=q.rate_pct / 100) for q in self.quotes],
            source=source,
            interpolation=self.interpolation,
            day_count=self.day_count,
        )


def bootstrap_curve(
    par_curve: ParCurve, valuation_date: date, currency: str = "USD", source: str = "manual"
) -> dict[str, Any]:
    """Report continuous zeros and interval-average forwards in percent, without rounding."""
    construction = par_curve.build(valuation_date, currency, source)
    curve = construction.curve
    pillars = []
    start, previous = Decimal(0), Decimal(1)
    ordered = sorted(construction.quotes, key=lambda quote: quote.months)
    for quote, point in zip(ordered, curve.points, strict=True):
        discount = curve.discount_factor(point.term)
        forward = (previous / discount).ln() / (point.term - start)
        pillars.append(
            {
                "months": quote.months,
                "maturity_date": point.maturity_date.isoformat(),
                "tenor_years": str(point.term),
                "zero_rate_pct": str(point.rate * 100),
                "discount_factor": str(discount),
                "forward_start_years": str(start),
                "forward_rate_pct": str(forward * 100),
            }
        )
        start, previous = point.term, discount
    return {
        "valuation_date": curve.date.isoformat(),
        "currency": curve.currency,
        "source": construction.source,
        "quotes": [q.model_dump(mode="json") for q in par_curve.quotes],
        "day_count": curve.day_count,
        "compounding": curve.compounding,
        "interpolation": curve.interpolation,
        "pillars": pillars,
    }


class MarketInput(BaseModel):
    """Supply a zero curve, a par curve or a flat yield (exactly one)."""

    model_config = ConfigDict(extra="forbid")

    par_curve: ParCurve | None = None
    curve_name: str | None = Field(default=None, description="Benchmark label for spread quotes.")
    source: str | None = Field(default=None, description="Curve provider or file name, if known.")
    curve_date: date | None = Field(default=None, description="Observation date, if known.")
    curve: list[CurveNode] | None = Field(
        default=None,
        description="Curve nodes, any order. Linearly interpolated, flat extrapolation.",
    )
    flat_yield_pct: Decimal | None = Field(
        default=None, description="Single flat yield in percent, used instead of a curve."
    )

    @model_validator(mode="after")
    def _one_of(self) -> MarketInput:
        if sum(x is not None for x in (self.curve, self.flat_yield_pct, self.par_curve)) != 1:
            raise ValueError("provide exactly one of `curve`, `flat_yield_pct` or `par_curve`")
        if self.curve is not None and len(self.curve) == 0:
            raise ValueError("`curve` must contain at least one node")
        if self.curve is not None:
            seen: set[Decimal] = set()
            for node in self.curve:
                if node.tenor_years in seen:
                    raise ValueError(
                        f"curve nodes must have distinct tenors ({node.tenor_years} appears twice)"
                    )
                seen.add(node.tenor_years)
        return self


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _q(value: Decimal | None, places: str = "0.0001") -> str | None:
    if value is None:
        return None
    return str(value.quantize(Decimal(places)))


def default_settlement(valuation_date: date, currency: str = "USD") -> date:
    """Regular settlement for ``currency``: its lag and holiday calendar (USD T+1, EUR T+2)."""
    return settlement_date_for(valuation_date, currency)


def _default_issue_date(terms: BondTerms, on_or_before: date) -> date:
    issue, _ = coupon_schedule(terms.maturity_date, on_or_before, _FREQ_MONTHS[terms.frequency])
    return issue


def build_instrument(terms: BondTerms, valuation_date: date) -> Instrument:
    """Transient (unsaved) engine :class:`Instrument` for ``terms``."""
    if terms.maturity_date <= valuation_date:
        raise ValueError("maturity_date must be after the valuation date")
    issue = terms.issue_date or _default_issue_date(terms, valuation_date)
    is_zero = terms.coupon_pct == 0
    return Instrument(
        isin=(terms.isin or "XXDESK000000")[:12],
        issuer="desk",
        currency=terms.currency.upper(),
        instrument_type=InstrumentType.ZERO_COUPON if is_zero else InstrumentType.FIXED,
        coupon=terms.coupon_pct,
        frequency=CouponFrequency(terms.frequency),
        day_count=DayCountConvention(terms.day_count),
        issue_date=issue,
        maturity_date=terms.maturity_date,
        face_value=terms.face_value,
        deflation_floor=True,
    )


def build_curve(market: MarketInput, valuation_date: date, currency: str = "USD") -> YieldCurve:
    """Engine :class:`YieldCurve` from desk-friendly percent inputs."""
    if market.par_curve is not None:
        return market.par_curve.build(valuation_date, currency, market.source or "manual").curve
    if market.flat_yield_pct is not None:
        nodes = [CurveNode(tenor_years=Decimal("1"), rate_pct=market.flat_yield_pct)]
    else:
        assert market.curve is not None
        nodes = market.curve
    points = [
        CurvePoint(
            term=n.tenor_years,
            rate=n.rate_pct / Decimal("100"),
            maturity_date=valuation_date + timedelta(days=int(float(n.tenor_years) * 365.25)),
        )
        for n in sorted(nodes, key=lambda n: n.tenor_years)
    ]
    return YieldCurve(date=valuation_date, currency=currency.upper(), points=points, type="ZERO")


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------


def _model(curve: YieldCurve) -> str:
    if curve.day_count is None:
        return MODEL_DESCRIPTION
    return (
        f"bondfoundry builtin DCF: bootstrapped {curve.compounding} zeros, "
        f"{curve.interpolation}, {curve.day_count} discount clock from settlement"
    )


def price(
    terms: BondTerms,
    market: MarketInput,
    valuation_date: date,
    settlement_date: date | None = None,
    quantlib_cross_check: bool = False,
) -> dict[str, Any]:
    """Clean / dirty price, accrued interest and yield to maturity (per 100 face)."""
    inst = build_instrument(terms, valuation_date)
    curve = build_curve(market, valuation_date, terms.currency)
    settle = settlement_date or default_settlement(valuation_date, terms.currency)
    res = _pricing_engine.price_bond(inst, curve, valuation_date, settlement_date=settle)
    out = _price_result(terms, valuation_date, settle, res, curve)
    if quantlib_cross_check:
        out["quantlib"] = _quantlib_price(terms, market, valuation_date)
    return out


def _price_result(
    terms: BondTerms, valuation_date: date, settle: date, res: PricingResult, curve: YieldCurve
) -> dict[str, Any]:
    return {
        "isin": terms.isin,
        "currency": terms.currency.upper(),
        "valuation_date": valuation_date.isoformat(),
        "settlement_date": settle.isoformat(),
        "clean_price": _q(res.clean_price),
        "dirty_price": _q(res.dirty_price),
        "accrued_interest": _q(res.accrued_interest),
        "ytm_pct": _q(res.yield_to_maturity * 100) if res.yield_to_maturity is not None else None,
        "model": _model(curve),
    }


def _quantlib_price(terms: BondTerms, market: MarketInput, valuation_date: date) -> dict[str, Any]:
    from ..pricing_quantlib import QuantLibBondPricingEngine

    if not QuantLibBondPricingEngine.is_available():
        return {"available": False, "note": "install the `quantlib` extra to enable"}
    if market.par_curve is not None:
        return {
            "available": True,
            "note": "QuantLib desk cross-check only supports flat or linear zero inputs",
        }
    if market.flat_yield_pct is not None:
        # QuantLib does not extrapolate, so the node must lie past the last payment,
        # which can roll a few days beyond maturity.
        years_to_maturity = Decimal((terms.maturity_date - valuation_date).days) / Decimal("365.25")
        pts = [(years_to_maturity + 1, market.flat_yield_pct / 100)]
    else:
        assert market.curve is not None
        pts = [
            (n.tenor_years, n.rate_pct / 100)
            for n in sorted(market.curve, key=lambda n: n.tenor_years)
        ]
    inst = build_instrument(terms, valuation_date)
    try:
        res = QuantLibBondPricingEngine().price_bond(
            currency=terms.currency.upper(),
            issue_date=inst.issue_date,
            maturity_date=terms.maturity_date,
            coupon_rate=terms.coupon_pct / 100,
            face_value=Decimal("100"),
            coupon_frequency=12 // _FREQ_MONTHS[terms.frequency],
            zero_compounding="annual",
            yield_curve_points=pts,
            as_of=valuation_date,
        )
    except Exception as exc:  # QuantLib raises RuntimeError on bad schedules/conventions
        return {"available": True, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "available": True,
        "clean_price": _q(Decimal(res["clean"])),
        "dirty_price": _q(Decimal(res["dirty"])),
        "accrued_interest": _q(Decimal(res["accrued"])),
        "ytm_pct": _q(Decimal(res["ytm"]) * 100),
        "model": "QuantLib FixedRateBond on a linear zero curve, market conventions by currency",
    }


def yield_from_price(
    terms: BondTerms,
    clean_price: Decimal,
    valuation_date: date,
    settlement_date: date | None = None,
) -> dict[str, Any]:
    """Yield to maturity implied by a clean price (Newton-Raphson)."""
    if not clean_price.is_finite() or clean_price <= 0:
        raise ValueError("clean_price must be finite and positive")
    inst = build_instrument(terms, valuation_date)
    settle = settlement_date or default_settlement(valuation_date, terms.currency)
    ytm = _pricing_engine._calculate_ytm(inst, clean_price, settle)
    accrued = _cashflow_engine.calculate_accrued_interest(inst, settle) / terms.face_value * 100
    return {
        "isin": terms.isin,
        "clean_price": str(clean_price),
        "dirty_price": _q(clean_price + accrued),
        "accrued_interest": _q(accrued),
        "ytm_pct": _q(ytm * 100) if ytm is not None else None,
        "settlement_date": settle.isoformat(),
        "model": MODEL_DESCRIPTION,
    }


def _benchmark(market: MarketInput, curve: YieldCurve, tenor: Decimal) -> dict[str, Any]:
    kind = "flat yield" if market.flat_yield_pct is not None else "zero curve"
    return {
        "name": market.curve_name or f"supplied {curve.currency} {kind}",
        "source": market.source,
        "date": market.curve_date.isoformat() if market.curve_date else None,
        "rate_pct": _q(curve.get_rate(tenor) * 100, "0.000001"),
    }


def spreads(
    terms: BondTerms,
    market: MarketInput,
    valuation_date: date,
    clean_price: Decimal,
    *,
    swap_market: MarketInput | None = None,
    settlement_date: date | None = None,
) -> dict[str, Any]:
    """G- and Z-spread over the supplied benchmark; I-spread only over explicit swaps."""
    if market.par_curve is not None or (swap_market and swap_market.par_curve is not None):
        raise ValueError("spread benchmarks require annual zero rates on the bond day count")
    inst = build_instrument(terms, valuation_date)
    curve = build_curve(market, valuation_date, terms.currency)
    settle = settlement_date or default_settlement(valuation_date, terms.currency)
    tenor, ytm, z = solve_spreads(_pricing_engine, inst, curve, settle, clean_price)
    result = {
        "isin": terms.isin,
        "currency": curve.currency,
        "valuation_date": valuation_date.isoformat(),
        "settlement_date": settle.isoformat(),
        "clean_price": str(clean_price),
        "ytm_pct": _q(ytm * 100, "0.000001"),
        "rate_basis": f"annual, {terms.day_count}",
        "benchmark_tenor_years": str(tenor),
        "benchmark_method": "linear interpolation at maturity, flat outside curve",
        "benchmark": _benchmark(market, curve, tenor),
        "g_spread_bp": _q((ytm - curve.get_rate(tenor)) / _BP),
        "z_spread_bp": _q(z / _BP),
        "solver": {"tolerance_bp": str(RATE_TOLERANCE / _BP), "max_iterations": MAX_ITERATIONS},
        "model": MODEL_DESCRIPTION,
    }
    if swap_market is not None:
        swaps = build_curve(swap_market, valuation_date, terms.currency)
        result["swap_benchmark"] = _benchmark(swap_market, swaps, tenor)
        result["i_spread_bp"] = _q((ytm - swaps.get_rate(tenor)) / _BP)
    return result


def asset_swap_spread(
    terms: BondTerms,
    clean_price: Decimal,
    *,
    settlement_date: date,
    swap_market: MarketInput,
    floating_leg: FloatingLeg,
) -> dict[str, Any]:
    """Par/par margin received by the holder; positive upfront is paid by the holder."""
    if not clean_price.is_finite() or clean_price <= 0:
        raise ValueError("clean_price must be finite and positive")
    if not terms.coupon_pct:
        raise ValueError("asset swaps require a fixed coupon bond")
    if swap_market.par_curve is not None:
        raise ValueError("asset swaps require annual zero rates on ACT/365")
    if not (swap_market.curve_name or "").strip():
        raise ValueError("provide a named swap curve (curve_name)")
    if terms.issue_date and terms.issue_date > settlement_date:
        raise ValueError("settlement must be on or after issue_date")
    # Normalize before the engine rounds coupons and accrued interest.
    par = Decimal(100)
    inst = build_instrument(terms.model_copy(update={"face_value": par}), settlement_date)
    if _default_issue_date(terms, inst.issue_date) != inst.issue_date:
        raise ValueError("fixed leg stubs are not supported")
    start, payments = coupon_schedule(
        terms.maturity_date, settlement_date, _FREQ_MONTHS[floating_leg.payment_frequency]
    )
    if start != settlement_date:
        raise ValueError("floating leg stubs are not supported")
    curve = build_curve(swap_market, settlement_date, terms.currency)
    if any(p.rate <= -1 for p in curve.points):
        raise ValueError("annual swap rates must exceed -100%")
    if len({p.term for p in curve.points}) != len(curve.points):
        raise ValueError("swap curve tenors must be unique")

    def tenor(end: date) -> Decimal:
        return Decimal((end - settlement_date).days) / 365

    accrued = _cashflow_engine.calculate_accrued_interest(inst, settlement_date)
    dirty = clean_price + accrued
    upfront = par - dirty
    # Both legs return par at maturity. Only the coupons and upfront remain.
    fixed_pv = sum(
        flow.amount * curve.discount_factor(tenor(flow.payment_date))
        for flow in _cashflow_engine.generate_cashflows(inst, settlement_date)
        if flow.type == CashflowType.COUPON
    )
    basis = 360 if floating_leg.day_count == "ACT/360" else 365
    index_pv = annuity = Decimal(0)
    previous_df = Decimal(1)
    for end in payments:
        df = curve.discount_factor(tenor(end))
        fraction = Decimal((end - start).days) / basis
        # Simple forward times accrual is the ratio of discount factors less one.
        interest = (
            floating_leg.first_fixing_pct / 100 * fraction
            if start == settlement_date
            else previous_df / df - 1
        )
        index_pv += par * interest * df
        annuity += par * fraction * df
        start, previous_df = end, df
    margin = (fixed_pv + upfront - index_pv) / annuity
    return {
        "isin": terms.isin,
        "currency": curve.currency,
        "settlement_date": settlement_date.isoformat(),
        "convention": "par/par",
        "clean_price": str(clean_price),
        "accrued_interest": str(accrued),
        "dirty_price": str(dirty),
        "upfront_per_100": str(upfront),
        "upfront_sign": "positive paid by holder at settlement, negative received",
        "floating_leg": floating_leg.model_dump(mode="json"),
        "asset_swap_spread_bp": _q(margin / _BP, "0.00000001"),
        "rate_basis": "annual, ACT/365",
        "swap_benchmark": _benchmark(swap_market, curve, tenor(terms.maturity_date)),
        "model": "single zero curve for projection and discounting, linear with flat extrapolation",
    }


def _shift(curve: YieldCurve, bumps: dict[int, Decimal] | Decimal) -> YieldCurve:
    pts = []
    for i, p in enumerate(curve.points):
        b = bumps if isinstance(bumps, Decimal) else bumps.get(i, Decimal("0"))
        pts.append(CurvePoint(term=p.term, rate=p.rate + b, maturity_date=p.maturity_date))
    return curve.model_copy(update={"points": pts})


def _cached_discounts(
    curve: YieldCurve, spread: Decimal = Decimal(0)
) -> Callable[[Decimal], Decimal]:
    @lru_cache(maxsize=16384)
    def discount(term: Decimal) -> Decimal:
        if curve.compounding != "annual":
            return curve.discount_factor(term, spread=spread)
        # Decimal exp(-t ln(1+r)) avoids a general fractional power on each
        # cache miss. Preserve direct integer powers and invalid-base handling.
        base = 1 + curve.get_rate(term) + spread
        if base <= 0 or term == term.to_integral_value():
            return Decimal(1) / base**term
        return (-term * base.ln()).exp()

    return discount


class BatchMarket:
    """One currency's discount factors, scoped to a single run_batch invocation."""

    def __init__(self, market: MarketInput, valuation_date: date, currency: str) -> None:
        self.valuation_date = valuation_date
        curve = build_curve(market, valuation_date, currency)
        self.curve = curve
        self.base = _cached_discounts(curve)
        self.up = _cached_discounts(curve, _BP)
        self.down = _cached_discounts(curve, -_BP)

    def price_and_risk(
        self, terms: BondTerms, notional: Decimal
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        # Quote and reference face have independently rounded coupon amounts.
        # Share the dates and discounts, not the rounded cash amounts.
        inst = build_instrument(terms, self.valuation_date)
        v = _Valuer(_pricing_engine, inst, self.valuation_date, self.curve)
        result = _pricing_engine._price_bond(
            inst, self.base, self.valuation_date, v.settle, curve=self.curve
        )
        return _price_result(
            terms, self.valuation_date, v.settle, result, self.curve
        ), _risk_result(
            terms,
            self.valuation_date,
            v.settle,
            notional,
            v.discounted_pv(self.base),
            v.discounted_pv(self.up),
            v.discounted_pv(self.down),
            None,
            self.curve,
        )


def risk(
    terms: BondTerms,
    market: MarketInput,
    valuation_date: date,
    notional: Decimal = Decimal("1000000"),
    include_key_rate_durations: bool = False,
) -> dict[str, Any]:
    """DV01, modified duration, convexity and optional key-rate durations (central differences)."""
    notional = _finite_decimal("notional", notional)
    curve = build_curve(market, valuation_date, terms.currency)
    v = _Valuer(_pricing_engine, build_instrument(terms, valuation_date), valuation_date, curve)
    pv0 = v.pv(curve)
    # Desk terms are fixed or zero coupon: a parallel shift and a discount
    # spread bump have identical PVs. Share both revaluations as in BatchMarket.
    pv_up, pv_dn = v.spread_pvs(curve)
    scale = notional / _REF_FACE
    krds = None
    if include_key_rate_durations:
        krds = []
        for i, node in enumerate(curve.points):
            up = v.pv(_shift(curve, {i: _BP}))
            dn = v.pv(_shift(curve, {i: -_BP}))
            krds.append(
                {
                    "tenor_years": str(node.term),
                    "duration": _q((dn - up) / (2 * pv0 * _BP)),
                    "dv01": _q((dn - up) / 2 * scale, "0.01"),
                }
            )
    return _risk_result(terms, valuation_date, v.settle, notional, pv0, pv_up, pv_dn, krds, curve)


def _risk_result(
    terms: BondTerms,
    valuation_date: date,
    settle: date,
    notional: Decimal,
    pv0: Decimal,
    pv_up: Decimal,
    pv_dn: Decimal,
    krds: list[dict[str, str | None]] | None,
    curve: YieldCurve,
) -> dict[str, Any]:
    scale = notional / _REF_FACE
    dv01, duration, convexity = _central_risk(pv0, pv_up, pv_dn, notional)

    return {
        "isin": terms.isin,
        "currency": terms.currency.upper(),
        "valuation_date": valuation_date.isoformat(),
        "settlement_date": settle.isoformat(),
        "notional": str(notional),
        "market_value": _q(pv0 * scale, "0.01"),
        "dv01": _q(dv01, "0.01"),
        "spread_dv01": _q((pv_dn - pv_up) / 2 * scale, "0.01"),
        "modified_duration": _q(duration),
        "convexity": _q(convexity, "0.01"),
        "key_rate_durations": krds,
        "units": (
            "market_value (dirty) and dv01 in bond currency on `notional`; dv01 per 1bp parallel; "
            "spread_dv01 per 1bp discount spread in bond currency; modified_duration in years"
        ),
        "model": _model(curve),
    }


def cashflows(
    terms: BondTerms, valuation_date: date, settlement_date: date | None = None
) -> dict[str, Any]:
    """Remaining coupon and principal cashflows per ``face_value``."""
    inst = build_instrument(terms, valuation_date)
    settle = settlement_date or default_settlement(valuation_date, terms.currency)
    flows = _cashflow_engine.generate_cashflows(inst, settle)
    return {
        "isin": terms.isin,
        "settlement_date": settle.isoformat(),
        "face_value": str(terms.face_value),
        "cashflows": [
            {"date": cf.payment_date.isoformat(), "amount": _q(cf.amount), "type": cf.type.value}
            for cf in flows
        ],
    }


def scenario(
    terms: BondTerms,
    market: MarketInput,
    valuation_date: date,
    shift_type: ShiftType = "parallel",
    shift_bp: int = 100,
    notional: Decimal = Decimal("1000000"),
) -> dict[str, Any]:
    """Full-revaluation P&L of a curve shock (parallel / twist / butterfly) on a position."""
    notional = _finite_decimal("notional", notional)
    curve = build_curve(market, valuation_date, terms.currency)
    v = _Valuer(_pricing_engine, build_instrument(terms, valuation_date), valuation_date, curve)
    shift = ScenarioShift(
        name=f"{shift_type} {shift_bp:+d}bp", shift_type=shift_type, magnitude=Decimal(shift_bp)
    )
    shocked = _risk_engine._apply_scenario_shift(curve, shift)
    pnl = (v.pv(shocked) - v.pv(curve)) * notional / _REF_FACE
    return {
        "isin": terms.isin,
        "scenario": shift.name,
        "notional": str(notional),
        "pnl": _q(pnl, "0.01"),
        "currency": terms.currency.upper(),
        "settlement_date": v.settle.isoformat(),
        "shocked_curve": [
            {"tenor_years": str(p.term), "rate_pct": _q(p.rate * 100)} for p in shocked.points
        ],
        "model": _model(curve),
    }


def shift_ladder(
    terms: BondTerms,
    market: MarketInput,
    valuation_date: date,
    shifts_bp: list[int] | None = None,
    notional: Decimal = Decimal("1000000"),
) -> dict[str, Any]:
    """Full-revaluation P&L across a fan of parallel shifts (default -100..+100bp)."""
    notional = _finite_decimal("notional", notional)
    curve = build_curve(market, valuation_date, terms.currency)
    v = _Valuer(_pricing_engine, build_instrument(terms, valuation_date), valuation_date, curve)
    pv0 = v.pv(curve)
    scale = notional / _REF_FACE
    if shifts_bp is None:
        shifts = [-100, -50, -25, -10, 10, 25, 50, 100]
    elif not shifts_bp:
        raise ValueError("shifts_bp must contain at least one shift")
    else:
        seen: set[int] = set()
        for bp in shifts_bp:
            if isinstance(bp, bool) or not isinstance(bp, numbers.Integral):
                raise ValueError(f"shifts_bp must contain distinct integers (got {bp!r})")
            if int(bp) in seen:
                raise ValueError(f"shifts_bp must contain distinct integers ({bp} appears twice)")
            seen.add(int(bp))
        shifts = [int(bp) for bp in shifts_bp]
    ladder = [
        {
            "shift_bp": bp,
            "pnl": _q((v.pv(_shift(curve, Decimal(bp) * _BP)) - pv0) * scale, "0.01"),
        }
        for bp in sorted(shifts)
    ]
    return {
        "isin": terms.isin,
        "notional": str(notional),
        "currency": terms.currency.upper(),
        "settlement_date": v.settle.isoformat(),
        "ladder": ladder,
        "model": _model(curve),
    }


def interpolate(market: MarketInput, tenor_years: Decimal, valuation_date: date) -> dict[str, Any]:
    """Linearly interpolated rate and annual-compounding discount factor at ``tenor_years``."""
    # Same rule as CurveNode.tenor_years and the MCP tool's gt=0: a negative tenor gave a
    # discount factor above 1, and NaN failed with a bare InvalidOperation.
    if not tenor_years.is_finite() or tenor_years <= 0:
        raise ValueError("tenor_years must be finite and positive")
    curve = build_curve(market, valuation_date)
    rate = curve.get_rate(tenor_years)
    return {
        **({"model": _model(curve)} if market.par_curve else {}),
        "tenor_years": str(tenor_years),
        "rate_pct": _q(rate * 100),
        "discount_factor": _q(curve.discount_factor(tenor_years), "0.000001"),
    }


MAX_BATCH_POSITIONS = 500

POSITION_COLUMNS = (
    "isin",
    "coupon_pct",
    "maturity_date",
    "issue_date",
    "frequency",
    "day_count",
    "currency",
    "face_value",
    "notional",
)


def _present(v: Any) -> bool:
    if v is None:
        return False
    try:
        return not (isinstance(v, float) and math.isnan(v))
    except TypeError:
        return True


def _finite_decimal(column: str, value: Any) -> Decimal:
    message = f"{column} must be a finite number, got {value!r}"
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(message) from exc
    if not number.is_finite():
        raise ValueError(message)
    return number


def _row_terms(row: Mapping[str, Any]) -> tuple[BondTerms, Decimal]:
    clean: dict[str, Any] = {k: row[k] for k in POSITION_COLUMNS if k in row and _present(row[k])}
    notional = _finite_decimal("notional", clean.pop("notional", "1000000"))
    for k in ("coupon_pct", "face_value"):
        if k in clean:
            clean[k] = _finite_decimal(k, clean[k])
    return BondTerms.model_validate(clean), notional


def batch_risk_rows(
    positions: Sequence[Mapping[str, Any]],
    valuation_date: date,
    curves: Mapping[str, Sequence[CurveNode]] | None = None,
    flat_yield_pct: Decimal | None = None,
    ladder: bool = False,
    curve: Sequence[CurveNode] | None = None,
) -> list[dict[str, Any]]:
    """Price and risk each position mapping against curves or a flat yield.

    Invalid rows populate ``error`` while valid rows return the full set of
    batch risk columns (plus shift-ladder P&L columns when ``ladder=True``).
    """
    curves_by_ccy = {k.upper(): list(v) for k, v in curves.items()} if curves is not None else None
    out: list[dict[str, Any]] = []
    markets: dict[str, tuple[MarketInput, BatchMarket]] = {}
    for raw in positions:
        rec: dict[str, Any] = {"isin": raw.get("isin")}
        try:
            terms, notional = _row_terms(raw)
            currency = terms.currency.upper()
            if currency not in markets:
                if flat_yield_pct is not None:
                    market = MarketInput(flat_yield_pct=flat_yield_pct)
                elif curve is not None:
                    market = MarketInput(curve=list(curve))
                else:
                    if curves_by_ccy is None:
                        raise ValueError("pass `curve`, `curves`, or `flat_yield_pct`")
                    nodes = curves_by_ccy.get(currency)
                    if not nodes:
                        raise ValueError(f"no {terms.currency} curve in the curve file")
                    market = MarketInput(curve=nodes)
                markets[currency] = market, BatchMarket(market, valuation_date, currency)
            market, batch = markets[currency]
            p, r = batch.price_and_risk(terms, notional)
            rec.update(
                currency=terms.currency,
                coupon_pct=str(terms.coupon_pct),
                maturity_date=terms.maturity_date.isoformat(),
                notional=str(notional),
                clean_price=p["clean_price"],
                dirty_price=p["dirty_price"],
                accrued_interest=p["accrued_interest"],
                ytm_pct=p["ytm_pct"],
                market_value=r["market_value"],
                dv01=r["dv01"],
                modified_duration=r["modified_duration"],
                convexity=r["convexity"],
                error=None,
            )
            if ladder:
                for leg in shift_ladder(terms, market, valuation_date, None, notional)["ladder"]:
                    rec[f"pnl_{leg['shift_bp']:+d}bp"] = leg["pnl"]
        except Exception as exc:  # report per row, keep going
            rec["error"] = f"{type(exc).__name__}: {exc}"
        out.append(rec)
    return out


def batch_risk(
    positions: Sequence[Mapping[str, Any]],
    valuation_date: date,
    curve: Sequence[CurveNode] | None = None,
    curves: Mapping[str, Sequence[CurveNode]] | None = None,
    flat_yield_pct: Decimal | None = None,
    include_shift_ladder: bool = False,
) -> dict[str, Any]:
    """Batch price, risk, per-row errors, and currency totals for up to 500 positions."""
    if not positions:
        raise ValueError("`positions` must contain at least one position")
    if len(positions) > MAX_BATCH_POSITIONS:
        raise ValueError(
            f"at most {MAX_BATCH_POSITIONS} positions are allowed per call (got {len(positions)})"
        )
    if (curve is not None) + (curves is not None) + (flat_yield_pct is not None) != 1:
        raise ValueError("provide exactly one of `curve`, `curves`, or `flat_yield_pct`")
    if curve is not None and len(curve) == 0:
        raise ValueError("`curve` must contain at least one node")
    if curves is not None and (not curves or any(len(nodes) == 0 for nodes in curves.values())):
        raise ValueError("`curves` must map currencies to non-empty node lists")

    rows = batch_risk_rows(
        positions,
        valuation_date,
        curves=curves,
        flat_yield_pct=flat_yield_pct,
        ladder=include_shift_ladder,
        curve=curve,
    )

    counts: dict[str, int] = {}
    notional_sums: dict[str, Decimal] = {}
    mv_sums: dict[str, Decimal] = {}
    dv01_sums: dict[str, Decimal] = {}
    priced = 0
    for row in rows:
        if row.get("error") is not None:
            continue
        priced += 1
        ccy = str(row["currency"]).upper()
        counts[ccy] = counts.get(ccy, 0) + 1
        notional_sums[ccy] = notional_sums.get(ccy, Decimal("0")) + Decimal(str(row["notional"]))
        mv_sums[ccy] = mv_sums.get(ccy, Decimal("0")) + Decimal(str(row["market_value"]))
        dv01_sums[ccy] = dv01_sums.get(ccy, Decimal("0")) + Decimal(str(row["dv01"]))

    totals_by_currency = {
        ccy: {
            "positions": counts[ccy],
            "notional": str(notional_sums[ccy]),
            "market_value": _q(mv_sums[ccy], "0.01"),
            "dv01": _q(dv01_sums[ccy], "0.01"),
        }
        for ccy in counts
    }

    return {
        "valuation_date": valuation_date.isoformat(),
        "priced_count": priced,
        "error_count": len(rows) - priced,
        "rows": rows,
        "totals_by_currency": totals_by_currency,
        "model": MODEL_DESCRIPTION,
    }


__all__ = [
    "MAX_BATCH_POSITIONS",
    "MODEL_DESCRIPTION",
    "POSITION_COLUMNS",
    "BondTerms",
    "CurveNode",
    "MarketInput",
    "ParCurve",
    "ParNode",
    "batch_risk",
    "batch_risk_rows",
    "bootstrap_curve",
    "build_curve",
    "build_instrument",
    "cashflows",
    "default_settlement",
    "interpolate",
    "price",
    "risk",
    "scenario",
    "shift_ladder",
    "yield_from_price",
]
