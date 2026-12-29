"""Curve API router."""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ...auth import ActorDep
from ...integrations import ECBCurveProvider, MockCurveProvider, USTCurveProvider
from ...models.curve import CurveSource, CurveType
from ...schemas import (
    CurveFilter,
    CurveIngestionRequest,
    CurveIngestionResponse,
    CurvePointResponse,
    CurveResponse,
    ErrorResponse,
    InterpolatedRateResponse,
    PaginatedResponse,
    PaginationParams,
)
from ..dependencies import CurveRepositoryDep

router = APIRouter(
    prefix="/curves",
    tags=["curves"],
    responses={
        404: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
)


@router.get(
    "/",
    response_model=PaginatedResponse[CurveResponse],
    summary="List curves",
    description="Get a paginated list of yield curves with optional filtering",
)
async def list_curves(
    repository: CurveRepositoryDep,
    actor: ActorDep,
    pagination: PaginationParams = Depends(),
    filters: CurveFilter = Depends(),
) -> PaginatedResponse[CurveResponse]:
    """List curves with pagination and filtering."""
    if filters.currency:
        curves = await repository.get_by_currency(filters.currency, limit=pagination.limit)
    elif filters.date_from and filters.date_to:
        curves = await repository.get_by_date_range(
            filters.date_from, filters.date_to, limit=pagination.limit
        )
    else:
        curves = await repository.list_all(limit=pagination.limit, offset=pagination.offset)

    total = len(curves)

    # Convert to response models with points
    response_curves = []
    for curve in curves:
        points = [
            CurvePointResponse(
                term=p.term,
                rate=p.rate,
                maturity_date=p.maturity_date,
            )
            for p in curve.points
        ]
        response_curves.append(
            CurveResponse(
                id=curve.id,
                date=curve.date,
                currency=curve.currency,
                type=curve.type.value,
                source=curve.source.value,
                compounding=curve.compounding,
                day_count=curve.day_count,
                interpolation=curve.interpolation,
                points=points,
                created_at=curve.created_at,
            )
        )

    return PaginatedResponse(
        items=response_curves,
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.get(
    "/latest/{currency}",
    response_model=CurveResponse,
    summary="Get latest curve",
    description="Get the most recent curve for a currency",
)
async def get_latest_curve(
    currency: str,
    repository: CurveRepositoryDep,
    actor: ActorDep,
) -> CurveResponse:
    """Get the latest curve for a currency."""
    curve = await repository.get_latest_curve(currency)

    if not curve:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No curve found for currency {currency}",
        )

    points = [
        CurvePointResponse(
            term=p.term,
            rate=p.rate,
            maturity_date=p.maturity_date,
        )
        for p in curve.points
    ]

    return CurveResponse(
        id=curve.id,
        date=curve.date,
        currency=curve.currency,
        type=curve.type.value,
        source=curve.source.value,
        compounding=curve.compounding,
        day_count=curve.day_count,
        interpolation=curve.interpolation,
        points=points,
        created_at=curve.created_at,
    )


@router.get(
    "/{curve_id}",
    response_model=CurveResponse,
    summary="Get curve by ID",
    description="Retrieve a specific curve by its ID",
)
async def get_curve(
    curve_id: int,
    repository: CurveRepositoryDep,
    actor: ActorDep,
) -> CurveResponse:
    """Get a single curve by ID."""
    curve = await repository.get_by_id(curve_id)

    if not curve:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Curve with ID {curve_id} not found",
        )

    points = [
        CurvePointResponse(
            term=p.term,
            rate=p.rate,
            maturity_date=p.maturity_date,
        )
        for p in curve.points
    ]

    return CurveResponse(
        id=curve.id,
        date=curve.date,
        currency=curve.currency,
        type=curve.type.value,
        source=curve.source.value,
        compounding=curve.compounding,
        day_count=curve.day_count,
        interpolation=curve.interpolation,
        points=points,
        created_at=curve.created_at,
    )


@router.get(
    "/{curve_id}/rate",
    response_model=InterpolatedRateResponse,
    summary="Get interpolated rate",
    description="Get an interpolated rate for a specific term",
)
async def get_interpolated_rate(
    curve_id: int,
    actor: ActorDep,
    term: Decimal = Query(gt=0, description="Term in years"),
    repository: CurveRepositoryDep = ...,  # type: ignore[assignment]
) -> InterpolatedRateResponse:
    """Get interpolated rate for a term."""
    curve = await repository.get_by_id(curve_id)

    if not curve:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Curve with ID {curve_id} not found",
        )

    domain_curve = curve.to_domain()
    interpolated_rate = domain_curve.get_rate(term)

    return InterpolatedRateResponse(
        term=term,
        rate=interpolated_rate,
        rate_percent=interpolated_rate * 100,
        method="linear",
    )


@router.post(
    "/ingest",
    response_model=CurveIngestionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest curve from provider",
    description="Fetch and store curve data from an external provider",
)
async def ingest_curve(
    request: CurveIngestionRequest,
    repository: CurveRepositoryDep,
    actor: ActorDep,
) -> CurveIngestionResponse:
    """Ingest curve from external provider."""
    # Select provider based on source
    provider: ECBCurveProvider | MockCurveProvider | USTCurveProvider
    if request.source == "ecb":
        provider = ECBCurveProvider()
    elif request.source == "ust":
        provider = USTCurveProvider()
    elif request.source == "mock":
        provider = MockCurveProvider()
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown source: {request.source}",
        )

    # Fetch curve from provider
    try:
        if request.request_date:
            curve = await provider.get_curve(request.request_date, request.currency)
        else:
            curve = await provider.get_latest_curve(request.currency)

        if not curve:
            return CurveIngestionResponse(
                success=False,
                curve_id=None,
                message=f"No curve data available for {request.currency}",
                points_count=0,
            )

        # Check if curve already exists
        existing = await repository.get_by_date_currency_source(
            curve.date,
            curve.currency,
            CurveSource(request.source),
        )

        if existing:
            # Update existing curve
            await repository.delete_curve_with_points(existing.id)

        # Create new curve in database
        source = CurveSource(request.source)
        curve_type = CurveType(curve.type)

        db_curve = await repository.create_with_points(
            date=curve.date,
            currency=curve.currency,
            type=curve_type,
            source=source,
            compounding=curve.compounding,
            day_count=curve.day_count,
            interpolation=curve.interpolation,
            points=[
                {
                    "term": p.term,
                    "rate": p.rate,
                    "maturity_date": p.maturity_date,
                }
                for p in curve.points
            ],
        )

        return CurveIngestionResponse(
            success=True,
            curve_id=db_curve.id,
            message=f"Successfully ingested {curve.currency} curve for {curve.date}",
            points_count=len(curve.points),
        )

    except Exception as e:
        return CurveIngestionResponse(
            success=False,
            curve_id=None,
            message=f"Ingestion failed: {e!s}",
            points_count=0,
        )


@router.post(
    "/generate-mock",
    response_model=CurveIngestionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate mock curve",
    description="Generate a mock curve for testing purposes",
)
async def generate_mock_curve(
    actor: ActorDep,
    currency: str = Query(min_length=3, max_length=3, description="Currency code"),
    curve_date: date | None = Query(default=None, description="Curve date"),
    base_rate: Decimal | None = Query(default=None, description="Base rate (e.g., 0.03 for 3%)"),
    repository: CurveRepositoryDep = ...,  # type: ignore[assignment]
) -> CurveIngestionResponse:
    """Generate a mock curve for testing."""
    if base_rate is not None and not base_rate.is_finite():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="base_rate must be a finite number",
        )
    provider = MockCurveProvider(base_rate=base_rate)

    target_date = curve_date or date.today()
    curve = await provider.get_curve(target_date, currency)

    if not curve:
        return CurveIngestionResponse(
            success=False,
            curve_id=None,
            message="Failed to generate mock curve",
            points_count=0,
        )

    # Store in database
    db_curve = await repository.create_with_points(
        date=curve.date,
        currency=curve.currency,
        type=CurveType.PAR,
        source=CurveSource.MOCK,
        points=[
            {
                "term": p.term,
                "rate": p.rate,
                "maturity_date": p.maturity_date,
            }
            for p in curve.points
        ],
    )

    return CurveIngestionResponse(
        success=True,
        curve_id=db_curve.id,
        message=f"Generated mock {currency} curve for {target_date}",
        points_count=len(curve.points),
    )
