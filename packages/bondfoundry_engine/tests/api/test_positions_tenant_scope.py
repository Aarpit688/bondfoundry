"""Exercise tenant-scoped position queries against in-memory SQLite."""

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bondfoundry.api.dependencies import get_position_repository
from bondfoundry.api.routers.positions import router
from bondfoundry.auth.deps import get_actor
from bondfoundry.models import (
    ActorPortfolioAccess,
    Instrument,
    Portfolio,
    PortfolioRole,
    Position,
)
from bondfoundry.repositories import PositionRepository
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

pytestmark = pytest.mark.no_db
ISIN = "US912828XG55"
HISTORY = f"{ISIN}/history?start_date=2024-01-01&end_date=2024-01-31"


@pytest.fixture(params=["a", "b"])
def tenant(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
async def client(tenant: str) -> AsyncIterator[AsyncClient]:
    engine = create_engine("sqlite://")
    for model in (Instrument, Position, Portfolio, ActorPortfolioAccess):
        model.__table__.create(engine)
    with Session(engine) as session:
        for owner in ("a", "b"):
            session.add(Portfolio(id=f"fund-{owner}", tenant_id=owner, name=owner, base_ccy="USD"))
            session.add(
                ActorPortfolioAccess(
                    actor_id=f"human:{owner}",
                    portfolio_id=f"fund-{owner}",
                    role=PortfolioRole.VIEWER,
                )
            )
            session.add(
                Position(
                    tenant_id=owner,
                    portfolio_id=f"fund-{owner}",
                    isin=ISIN,
                    as_of=date(2024, 1, 15),
                    quantity=Decimal("100"),
                )
            )
        session.commit()

        # Adapt the synchronous SQLite session without requiring an async driver.
        db = AsyncMock(spec=AsyncSession)
        db.execute.side_effect = session.execute
        db.scalar.side_effect = session.scalar
        repository = PositionRepository(db)
        app = FastAPI()
        app.include_router(router)

        async def actor(request: Request) -> SimpleNamespace:
            actor_id = request.headers.get("X-Test-Actor", f"human:{tenant}")
            return SimpleNamespace(id=actor_id, tenant_id=tenant)

        async def positions() -> PositionRepository:
            return repository

        app.dependency_overrides[get_actor] = actor
        app.dependency_overrides[get_position_repository] = positions
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=f"http://test/positions/fund-{tenant}/"
        ) as http:
            yield http


@pytest.mark.parametrize("query", ["", "?as_of=2024-01-15"])
async def test_own_summary_and_detail(client: AsyncClient, tenant: str, query: str) -> None:
    summary = await client.get(f"summary{query}")
    assert summary.status_code == 200
    assert summary.json()["total_positions"] == 1
    detail = await client.get(f"{ISIN}{query}")
    assert detail.status_code == 200
    assert detail.json()["portfolio_id"] == summary.json()["portfolio_id"] == f"fund-{tenant}"
    assert detail.json()["as_of"] == "2024-01-15"


async def test_own_history(client: AsyncClient, tenant: str) -> None:
    response = await client.get(HISTORY)
    assert response.status_code == 200
    assert [row["portfolio_id"] for row in response.json()] == [f"fund-{tenant}"]


@pytest.mark.parametrize(
    "path", ["summary", "summary?as_of=2024-01-15", ISIN, f"{ISIN}?as_of=2024-01-15", HISTORY]
)
async def test_other_and_unknown_portfolios_return_404(
    client: AsyncClient, tenant: str, path: str
) -> None:
    other = "fund-b" if tenant == "a" else "fund-a"
    for portfolio in (other, "missing"):
        response = await client.get(f"http://test/positions/{portfolio}/{path}")
        assert response.status_code == 404, response.text


async def test_empty_dates_in_own_portfolio(client: AsyncClient) -> None:
    summary = await client.get("summary?as_of=2024-02-01")
    assert summary.status_code == 200
    assert summary.json()["total_positions"] == 0
    history = await client.get(f"{ISIN}/history?start_date=2024-02-01&end_date=2024-02-29")
    assert history.status_code == 200
    assert history.json() == []


@pytest.mark.parametrize("path", ["summary?as_of=2024-13-01", f"{ISIN}?as_of=15/01/2024"])
async def test_bad_as_of_returns_422(client: AsyncClient, path: str) -> None:
    response = await client.get(path)
    assert response.status_code == 422


async def test_upsert_position_isolates_same_portfolio_id_across_tenants() -> None:
    """Two tenants sharing a portfolio_id must never read or overwrite each other's position."""
    engine = create_engine("sqlite://")
    Instrument.__table__.create(engine)
    Position.__table__.create(engine)
    as_of = date(2024, 1, 15)

    with Session(engine) as session:
        db = AsyncMock(spec=AsyncSession)
        db.add = session.add
        db.execute.side_effect = session.execute
        db.scalar.side_effect = session.scalar
        db.flush.side_effect = session.flush
        db.refresh.side_effect = session.refresh
        repository = PositionRepository(db)

        pos_a = await repository.upsert_position(
            "shared-fund",
            ISIN,
            as_of,
            tenant_id="tenant-a",
            quantity=Decimal("100"),
            cost_basis=Decimal("99.50"),
        )
        pos_b = await repository.upsert_position(
            "shared-fund",
            ISIN,
            as_of,
            tenant_id="tenant-b",
            quantity=Decimal("250"),
            cost_basis=Decimal("101.25"),
        )

        assert pos_a.id != pos_b.id
        assert pos_a.tenant_id == "tenant-a"
        assert pos_b.tenant_id == "tenant-b"

        updated_a = await repository.upsert_position(
            "shared-fund",
            ISIN,
            as_of,
            tenant_id="tenant-a",
            quantity=Decimal("150"),
            cost_basis=Decimal("100.00"),
        )
        assert updated_a.id == pos_a.id
        assert updated_a.quantity == Decimal("150")

        fetched_b = await repository.get_by_portfolio_isin_date(
            "shared-fund", ISIN, as_of, tenant_id="tenant-b"
        )
        assert fetched_b is not None
        assert fetched_b.id == pos_b.id
        assert fetched_b.quantity == Decimal("250")

        with pytest.raises(TypeError):
            await repository.upsert_position("shared-fund", ISIN, as_of, quantity=Decimal("10"))  # type: ignore[call-arg]


async def test_list_is_limited_to_own_portfolio(client: AsyncClient, tenant: str) -> None:
    own = await client.get(f"http://test/positions/?portfolio_id=fund-{tenant}")
    assert own.status_code == 200
    assert [row["portfolio_id"] for row in own.json()["items"]] == [f"fund-{tenant}"]
    other = "fund-b" if tenant == "a" else "fund-a"
    for portfolio in (other, "missing"):
        response = await client.get(f"http://test/positions/?portfolio_id={portfolio}")
        assert response.status_code == 404, response.text


async def test_actor_without_a_grant_is_refused(client: AsyncClient, tenant: str) -> None:
    """Same tenant, but no role on the portfolio: every route returns 403 (#3)."""
    for path in (
        f"http://test/positions/?portfolio_id=fund-{tenant}",
        "summary",
        ISIN,
        HISTORY,
    ):
        response = await client.get(path, headers={"X-Test-Actor": f"llm:{tenant}"})
        assert response.status_code == 403, (path, response.text)
