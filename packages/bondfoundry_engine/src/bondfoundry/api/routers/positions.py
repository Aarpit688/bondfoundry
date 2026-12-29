"""Position API router.

Every route reads only the caller's tenant and requires at least the viewer
role on the portfolio it names.
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ...auth import ActorDep, authorize_portfolio
from ...models import PortfolioRole
from ...schemas import (
    ErrorResponse,
    PaginatedResponse,
    PaginationParams,
    PositionFilter,
    PositionResponse,
    PositionSummary,
)
from ..dependencies import PositionRepositoryDep

router = APIRouter(
    prefix="/positions",
    tags=["positions"],
    responses={
        404: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
)


@router.get(
    "/",
    response_model=PaginatedResponse[PositionResponse],
    summary="List positions",
    description="Get positions with filtering options",
)
async def list_positions(
    repository: PositionRepositoryDep,
    actor: ActorDep,
    filters: PositionFilter = Depends(),
    pagination: PaginationParams = Depends(),
) -> PaginatedResponse[PositionResponse]:
    """List positions with filtering."""
    await authorize_portfolio(repository.session, actor, filters.portfolio_id, PortfolioRole.VIEWER)

    if filters.active_only:
        as_of_date = filters.as_of or await _get_latest_date(
            repository, filters.portfolio_id, tenant_id=actor.tenant_id
        )
        if as_of_date is None:
            as_of_date = date.today()
        positions = await repository.get_active_positions(
            filters.portfolio_id,
            as_of_date,
            min_quantity=float(filters.min_quantity or 0.01),
            tenant_id=actor.tenant_id,
        )
    elif filters.as_of:
        positions = await repository.get_by_portfolio_and_date(
            filters.portfolio_id, filters.as_of, limit=pagination.limit, tenant_id=actor.tenant_id
        )
    else:
        positions = await repository.get_latest_positions(
            filters.portfolio_id, up_to_date=filters.as_of, tenant_id=actor.tenant_id
        )

    # Apply ISIN filter if specified
    if filters.isin:
        positions = [p for p in positions if p.isin == filters.isin]

    # Apply minimum quantity filter
    if filters.min_quantity:
        positions = [p for p in positions if abs(p.quantity) >= filters.min_quantity]

    return PaginatedResponse(
        items=[PositionResponse.model_validate(position) for position in positions],
        total=len(positions),
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.get(
    "/{portfolio_id}/summary",
    response_model=PositionSummary,
    summary="Get portfolio position summary",
    description="Get aggregated position statistics for a portfolio",
)
async def get_position_summary(
    portfolio_id: str,
    repository: PositionRepositoryDep,
    actor: ActorDep,
    as_of: date | None = Query(default=None, description="Position date (YYYY-MM-DD)"),
) -> PositionSummary:
    """Get position summary for a portfolio."""
    await authorize_portfolio(repository.session, actor, portfolio_id, PortfolioRole.VIEWER)

    as_of_date = (
        as_of
        if as_of
        else await _get_latest_date(repository, portfolio_id, tenant_id=actor.tenant_id)
    )

    if not as_of_date:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No positions found for portfolio {portfolio_id}",
        )

    positions = await repository.get_by_portfolio_and_date(
        portfolio_id, as_of_date, tenant_id=actor.tenant_id
    )

    if not positions:
        await _require_visible_portfolio(repository, portfolio_id, tenant_id=actor.tenant_id)

    total_positions = len(positions)
    active_positions = len([p for p in positions if abs(p.quantity) > 0.01])
    long_positions = len([p for p in positions if p.quantity > 0.01])
    short_positions = len([p for p in positions if p.quantity < -0.01])

    return PositionSummary(
        portfolio_id=portfolio_id,
        as_of=as_of_date,
        total_positions=total_positions,
        active_positions=active_positions,
        long_positions=long_positions,
        short_positions=short_positions,
    )


@router.get(
    "/{portfolio_id}/{isin}",
    response_model=PositionResponse,
    summary="Get specific position",
    description="Get position for a specific portfolio and instrument",
)
async def get_position(
    portfolio_id: str,
    isin: str,
    repository: PositionRepositoryDep,
    actor: ActorDep,
    as_of: date | None = Query(default=None, description="Position date (YYYY-MM-DD)"),
) -> PositionResponse:
    """Get a specific position."""
    await authorize_portfolio(repository.session, actor, portfolio_id, PortfolioRole.VIEWER)

    as_of_date = (
        as_of
        if as_of
        else await _get_latest_date(repository, portfolio_id, tenant_id=actor.tenant_id)
    )

    if not as_of_date:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No positions found for portfolio {portfolio_id}",
        )

    position = await repository.get_by_portfolio_isin_date(
        portfolio_id, isin, as_of_date, tenant_id=actor.tenant_id
    )

    if not position:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Position not found for portfolio {portfolio_id}, instrument {isin} on {as_of_date}",
        )

    return PositionResponse.model_validate(position)


@router.get(
    "/{portfolio_id}/{isin}/history",
    response_model=list[PositionResponse],
    summary="Get position history",
    description="Get historical positions for a specific instrument in a portfolio",
)
async def get_position_history(
    portfolio_id: str,
    isin: str,
    repository: PositionRepositoryDep,
    actor: ActorDep,
    start_date: str = Query(description="Start date (YYYY-MM-DD)"),
    end_date: str = Query(description="End date (YYYY-MM-DD)"),
) -> list[PositionResponse]:
    """Get position history for an instrument."""
    await authorize_portfolio(repository.session, actor, portfolio_id, PortfolioRole.VIEWER)

    from datetime import date as date_class

    try:
        start = date_class.fromisoformat(start_date)
        end = date_class.fromisoformat(end_date)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Invalid date format: {e!s}"
        ) from e

    if start > end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Start date must be before or equal to end date",
        )

    positions = await repository.get_position_history(
        portfolio_id, isin, start, end, tenant_id=actor.tenant_id
    )

    if not positions:
        await _require_visible_portfolio(repository, portfolio_id, tenant_id=actor.tenant_id)

    return [PositionResponse.model_validate(position) for position in positions]


async def _require_visible_portfolio(
    repository: PositionRepositoryDep, portfolio_id: str, *, tenant_id: str
) -> None:
    """An empty date range is valid only if the tenant has positions on some date."""
    if not await repository.has_positions(portfolio_id, tenant_id=tenant_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No positions found for portfolio {portfolio_id}",
        )


async def _get_latest_date(
    repository: PositionRepositoryDep, portfolio_id: str, *, tenant_id: str
) -> date | None:
    """Get the latest position date for a portfolio."""
    # Simplified - in production would use a proper query
    positions = await repository.get_latest_positions(portfolio_id, tenant_id=tenant_id)
    return positions[0].as_of if positions else None
