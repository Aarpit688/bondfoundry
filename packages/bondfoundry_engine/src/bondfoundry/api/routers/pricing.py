"""Pricing API router."""

from decimal import Decimal

from fastapi import APIRouter, HTTPException, status

from ...auth import ActorDep
from ...domain.entities import ScenarioShift, YieldCurve
from ...engines import BondPricingEngine, BondRiskEngine, CashflowEngine
from ...engines.settlement import settlement_date as default_settlement_date
from ...schemas import ErrorResponse
from ...schemas.pricing import (
    BatchPricingRequest,
    BatchPricingResponse,
    KeyRateDurationResponse,
    PricingRequest,
    PricingResponse,
    RiskRequest,
    RiskResponse,
    ScenarioRequest,
    ScenarioResponse,
    ShiftLadderRequest,
    ShiftLadderResponse,
)
from ..dependencies import CurveRepositoryDep, InstrumentRepositoryDep

router = APIRouter(
    prefix="/pricing",
    tags=["pricing"],
    responses={
        404: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
)

# Initialize engines
cashflow_engine = CashflowEngine()
pricing_engine = BondPricingEngine(cashflow_engine)
risk_engine = BondRiskEngine(pricing_engine, cashflow_engine)


async def _get_curve_for_pricing(
    curve_repository: CurveRepositoryDep,
    instrument_currency: str,
    curve_id: int | None = None,
) -> YieldCurve:
    """Get yield curve for pricing.

    Args:
        curve_repository: Curve repository
        instrument_currency: Bond currency
        curve_id: Optional specific curve ID

    Returns:
        YieldCurve for pricing

    Raises:
        HTTPException: If no suitable curve found
    """
    if curve_id:
        db_curve = await curve_repository.get_by_id(curve_id)
        if not db_curve:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Curve with ID {curve_id} not found",
            )
    else:
        db_curve = await curve_repository.get_latest_curve(instrument_currency)
        if not db_curve:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No curve found for currency {instrument_currency}",
            )

    # Convert to domain YieldCurve
    return db_curve.to_domain()


@router.post(
    "/price",
    response_model=PricingResponse,
    summary="Price a bond",
    description="Calculate clean price, dirty price, and accrued interest for a bond",
)
async def price_bond(
    request: PricingRequest,
    instrument_repository: InstrumentRepositoryDep,
    actor: ActorDep,
    curve_repository: CurveRepositoryDep,
) -> PricingResponse:
    """Price a single bond."""
    # Get instrument
    instrument = await instrument_repository.get_by_isin(request.isin, tenant_id=actor.tenant_id)
    if not instrument:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Instrument {request.isin} not found",
        )

    # Get curve
    curve = await _get_curve_for_pricing(curve_repository, instrument.currency, request.curve_id)

    # Calculate settlement date if not provided
    settlement_date = request.settlement_date
    if not settlement_date:
        try:
            settlement_date = default_settlement_date(request.as_of, instrument.currency)
        except KeyError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{e.args[0]}; pass settlement_date explicitly",
            ) from e

    # Price the bond
    result = pricing_engine.price_bond(instrument, curve, request.as_of, settlement_date)

    return PricingResponse(
        isin=result.isin,
        as_of=result.as_of,
        settlement_date=settlement_date,
        clean_price=result.clean_price,
        dirty_price=result.dirty_price,
        accrued_interest=result.accrued_interest,
        yield_to_maturity=result.yield_to_maturity,
        currency=instrument.currency,
        curve_date=curve.date,
    )


@router.post(
    "/risk",
    response_model=RiskResponse,
    summary="Calculate risk metrics",
    description="Calculate DV01, duration, convexity, and optionally key rate durations",
)
async def calculate_risk(
    request: RiskRequest,
    instrument_repository: InstrumentRepositoryDep,
    actor: ActorDep,
    curve_repository: CurveRepositoryDep,
) -> RiskResponse:
    """Calculate risk metrics for a bond."""
    # Get instrument
    instrument = await instrument_repository.get_by_isin(request.isin, tenant_id=actor.tenant_id)
    if not instrument:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Instrument {request.isin} not found",
        )

    # Get curve
    curve = await _get_curve_for_pricing(curve_repository, instrument.currency, request.curve_id)

    # Calculate risk measures
    measures = risk_engine.calculate_risk_measures(
        instrument,
        curve,
        request.as_of,
        request.position_size,
        include_key_rate_durations=request.include_key_rate_durations,
    )

    # Convert key rate durations if present
    krd_responses = None
    if measures.key_rate_durations:
        krd_responses = [
            KeyRateDurationResponse(
                tenor=krd.tenor,
                duration=krd.duration,
                dv01=krd.dv01,
            )
            for krd in measures.key_rate_durations
        ]

    return RiskResponse(
        isin=request.isin,
        as_of=request.as_of,
        dv01=measures.dv01,
        duration=measures.duration,
        convexity=measures.convexity,
        spread_dv01=measures.spread_dv01,
        position_size=request.position_size,
        key_rate_durations=krd_responses,
    )


@router.post(
    "/scenario",
    response_model=ScenarioResponse,
    summary="Run scenario analysis",
    description="Calculate P&L for a yield curve shift scenario",
)
async def run_scenario(
    request: ScenarioRequest,
    instrument_repository: InstrumentRepositoryDep,
    actor: ActorDep,
    curve_repository: CurveRepositoryDep,
) -> ScenarioResponse:
    """Run scenario analysis on a bond."""
    # Get instrument
    instrument = await instrument_repository.get_by_isin(request.isin, tenant_id=actor.tenant_id)
    if not instrument:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Instrument {request.isin} not found",
        )

    # Get curve
    curve = await _get_curve_for_pricing(curve_repository, instrument.currency, request.curve_id)

    # Build scenario shift
    term_structure = None
    if request.custom_shifts:
        term_structure = {Decimal(k): v for k, v in request.custom_shifts.items()}

    shift = ScenarioShift(
        name=f"{request.shift_type} {request.magnitude_bp}bp",
        shift_type=request.shift_type,
        magnitude=request.magnitude_bp,
        term_structure=term_structure,
    )

    # Calculate base value
    base_result = pricing_engine.price_bond(instrument, curve, request.as_of)
    base_value = (
        base_result.dirty_price * request.position_size * instrument.face_value / Decimal("100")
    )

    # Run scenario
    pnl = risk_engine.run_scenario(instrument, curve, shift, request.as_of, request.position_size)

    scenario_value = base_value + pnl
    pnl_percent = (pnl / base_value * Decimal("100")) if base_value else Decimal("0")

    return ScenarioResponse(
        isin=request.isin,
        as_of=request.as_of,
        shift_type=request.shift_type,
        magnitude_bp=request.magnitude_bp,
        base_value=base_value.quantize(Decimal("0.01")),
        scenario_value=scenario_value.quantize(Decimal("0.01")),
        pnl=pnl,
        pnl_percent=pnl_percent.quantize(Decimal("0.0001")),
    )


@router.post(
    "/shift-ladder",
    response_model=ShiftLadderResponse,
    summary="Run shift ladder analysis",
    description="Calculate P&L for multiple parallel shift scenarios",
)
async def run_shift_ladder(
    request: ShiftLadderRequest,
    instrument_repository: InstrumentRepositoryDep,
    actor: ActorDep,
    curve_repository: CurveRepositoryDep,
) -> ShiftLadderResponse:
    """Run shift ladder analysis on a bond."""
    # Get instrument
    instrument = await instrument_repository.get_by_isin(request.isin, tenant_id=actor.tenant_id)
    if not instrument:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Instrument {request.isin} not found",
        )

    # Get curve
    curve = await _get_curve_for_pricing(curve_repository, instrument.currency, request.curve_id)

    # Get base price
    base_result = pricing_engine.price_bond(instrument, curve, request.as_of)

    # Run ladder
    ladder_results = risk_engine.run_parallel_shift_ladder(
        instrument,
        curve,
        request.as_of,
        shifts_bp=request.shifts_bp,
        position_size=request.position_size,
    )

    return ShiftLadderResponse(
        isin=request.isin,
        as_of=request.as_of,
        base_price=base_result.clean_price,
        results=ladder_results,
    )


@router.post(
    "/batch",
    response_model=BatchPricingResponse,
    summary="Batch price bonds",
    description="Price multiple bonds in a single request",
)
async def batch_price(
    request: BatchPricingRequest,
    instrument_repository: InstrumentRepositoryDep,
    actor: ActorDep,
    curve_repository: CurveRepositoryDep,
) -> BatchPricingResponse:
    """Price multiple bonds."""
    results = []
    errors = []

    for isin in request.isins:
        try:
            # Get instrument
            instrument = await instrument_repository.get_by_isin(isin, tenant_id=actor.tenant_id)
            if not instrument:
                errors.append(f"Instrument {isin} not found")
                continue

            # Get curve
            try:
                curve = await _get_curve_for_pricing(
                    curve_repository, instrument.currency, request.curve_id
                )
            except HTTPException as e:
                errors.append(f"{isin}: {e.detail}")
                continue

            # Calculate settlement date
            settlement_date = default_settlement_date(request.as_of, instrument.currency)

            # Price
            result = pricing_engine.price_bond(instrument, curve, request.as_of, settlement_date)

            results.append(
                PricingResponse(
                    isin=result.isin,
                    as_of=result.as_of,
                    settlement_date=settlement_date,
                    clean_price=result.clean_price,
                    dirty_price=result.dirty_price,
                    accrued_interest=result.accrued_interest,
                    yield_to_maturity=result.yield_to_maturity,
                    currency=instrument.currency,
                    curve_date=curve.date,
                )
            )

        except Exception as e:
            errors.append(f"{isin}: {e!s}")

    return BatchPricingResponse(
        as_of=request.as_of,
        successful=len(results),
        failed=len(errors),
        results=results,
        errors=errors,
    )
