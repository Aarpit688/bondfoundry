"""Curve repository."""

from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import and_, desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Curve, CurvePoint
from ..models.curve import CurveSource
from .base import BaseRepository

if TYPE_CHECKING:
    from ..models.curve import CurveType


class CurveRepository(BaseRepository[Curve]):
    """Repository for curve operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, Curve)

    async def get_curve_with_points(
        self, curve_date: date, currency: str, curve_type: str = "PAR", source: str = "ecb"
    ) -> Curve | None:
        """Get curve with all points loaded."""
        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(
                and_(
                    self.model.date == curve_date,
                    self.model.currency == currency,
                    self.model.type == curve_type,
                    self.model.source == source,
                )
            )
        )
        return result.scalar_one_or_none()

    async def get_latest_curve(
        self,
        currency: str,
        curve_type: str | None = None,
        source: str | None = None,
        up_to_date: date | None = None,
    ) -> Curve | None:
        """Latest curve for ``currency``, optionally restricted to a type and/or source."""
        conditions = [self.model.currency == currency]
        if curve_type is not None:
            conditions.append(self.model.type == curve_type)
        if source is not None:
            conditions.append(self.model.source == source)

        if up_to_date:
            conditions.append(self.model.date <= up_to_date)

        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(and_(*conditions))
            .order_by(desc(self.model.date))
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_curves_by_date_range(
        self,
        start_date: date,
        end_date: date,
        currency: str | None = None,
        curve_type: str = "PAR",
        source: str = "ecb",
    ) -> list[Curve]:
        """Get curves within a date range."""
        conditions = [
            self.model.date >= start_date,
            self.model.date <= end_date,
            self.model.type == curve_type,
            self.model.source == source,
        ]

        if currency:
            conditions.append(self.model.currency == currency)

        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(and_(*conditions))
            .order_by(self.model.date, self.model.currency)
        )
        return list(result.scalars().all())

    async def create_curve_with_points(
        self,
        curve_date: date,
        currency: str,
        curve_type: str,
        source: str,
        points_data: list[dict],
        *,
        compounding: str = "annual",
        interpolation: str = "linear_zero",
        day_count: str | None = None,
    ) -> Curve:
        """Create curve with points in a single transaction."""
        # Create curve header
        curve = await self.create(
            date=curve_date,
            currency=currency,
            type=curve_type,
            source=source,
            compounding=compounding,
            interpolation=interpolation,
            day_count=day_count,
        )

        # Create points
        for point_data in points_data:
            point = CurvePoint(curve_id=curve.id, **point_data)
            self.session.add(point)

        await self.session.flush()
        await self.session.refresh(curve)

        # Load points
        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(self.model.id == curve.id)
        )
        return result.scalar_one()

    async def get_by_id(self, curve_id: int) -> Curve | None:
        """Curve (with points) by primary key.

        Curves carry no tenant column — market data is shared across
        tenants — so this lookup is intentionally unscoped.
        """
        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(self.model.id == curve_id)
        )
        return result.scalar_one_or_none()

    async def list_all(self, *, limit: int = 100, offset: int = 0) -> list[Curve]:
        """All curves (tenant-shared), newest first."""
        return await self.list_curves(limit=limit, offset=offset)

    async def list_curves(
        self,
        *,
        currency: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        source: CurveSource | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Curve]:
        """List curves with optional filters, newest first."""
        stmt = select(self.model).options(selectinload(self.model.points))
        conditions = []
        if currency is not None:
            conditions.append(self.model.currency == currency)
        if date_from is not None:
            conditions.append(self.model.date >= date_from)
        if date_to is not None:
            conditions.append(self.model.date <= date_to)
        if source is not None:
            conditions.append(self.model.source == source)
        if conditions:
            stmt = stmt.where(and_(*conditions))
        stmt = stmt.order_by(desc(self.model.date)).offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def delete_curve_with_points(self, curve_id: int) -> bool:
        """Delete curve and all its points.

        Curve metadata is tenant-shared (same as instruments), so this is
        an engine-internal mutation rather than a tenant-scoped delete.
        Caller is expected to be an admin / fastworker actor.
        """
        from sqlalchemy import delete as sa_delete

        result = await self.session.execute(sa_delete(self.model).where(self.model.id == curve_id))
        rowcount = result.rowcount  # type: ignore[attr-defined]
        return bool(rowcount and rowcount > 0)

    async def get_available_dates(
        self, currency: str, curve_type: str = "PAR", source: str = "ecb", limit: int = 100
    ) -> list[date]:
        """Get available curve dates for a currency."""
        result = await self.session.execute(
            select(self.model.date)
            .where(
                and_(
                    self.model.currency == currency,
                    self.model.type == curve_type,
                    self.model.source == source,
                )
            )
            .order_by(desc(self.model.date))
            .limit(limit)
        )
        return [row[0] for row in result.all()]

    async def get_by_currency(
        self,
        currency: str,
        limit: int = 100,
    ) -> list[Curve]:
        """Get curves by currency."""
        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(self.model.currency == currency)
            .order_by(desc(self.model.date))
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_by_date_range(
        self,
        start_date: date,
        end_date: date,
        limit: int = 100,
    ) -> list[Curve]:
        """Get curves within date range."""
        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(and_(self.model.date >= start_date, self.model.date <= end_date))
            .order_by(desc(self.model.date))
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_by_date_currency_source(
        self,
        curve_date: date,
        currency: str,
        source: "CurveSource",
    ) -> Curve | None:
        """Get curve by date, currency, and source."""
        result = await self.session.execute(
            select(self.model)
            .options(selectinload(self.model.points))
            .where(
                and_(
                    self.model.date == curve_date,
                    self.model.currency == currency,
                    self.model.source == source,
                )
            )
        )
        return result.scalar_one_or_none()

    async def create_with_points(
        self,
        date: date,
        currency: str,
        type: "CurveType",
        source: "CurveSource",
        points: list[dict],
        *,
        compounding: str = "annual",
        interpolation: str = "linear_zero",
        day_count: str | None = None,
    ) -> Curve:
        """Create curve with points - alias for create_curve_with_points."""
        return await self.create_curve_with_points(
            curve_date=date,
            currency=currency,
            curve_type=type,
            source=source,
            points_data=points,
            compounding=compounding,
            interpolation=interpolation,
            day_count=day_count,
        )


class CurvePointRepository(BaseRepository[CurvePoint]):
    """Repository for curve point operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, CurvePoint)

    async def get_by_curve_id(self, curve_id: int) -> list[CurvePoint]:
        """Get all points for a curve."""
        result = await self.session.execute(
            select(self.model).where(self.model.curve_id == curve_id).order_by(self.model.term)
        )
        return list(result.scalars().all())
