"""Reports are scoped to the caller's tenant and portfolio role (#3).

Runs the reports router against in-memory SQLite with two tenants, each
owning one portfolio and one completed EOD report.
"""

from collections.abc import AsyncIterator
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bondfoundry.api.routers.reports import router
from bondfoundry.auth.deps import get_actor
from bondfoundry.database import get_db_session
from bondfoundry.models import (
    ActorPortfolioAccess,
    Instrument,
    Portfolio,
    PortfolioRole,
    Position,
    Report,
    ReportItem,
)
from bondfoundry.models.report import ReportStatus, ReportType
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

pytestmark = pytest.mark.no_db
AS_OF = date(2024, 1, 15)
TRADER = "human:trader-a"
VIEWER = "human:viewer-a"
WRITES = [
    ("eod", {}),
    ("scenario", {"shift_type": "parallel", "magnitude_bp": 100}),
    ("shift-ladder", {"shifts_bp": [-25, 25]}),
]


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite://")
    for model in (Instrument, Position, Portfolio, ActorPortfolioAccess, Report, ReportItem):
        model.__table__.create(engine)
    session = Session(engine)
    for owner in ("a", "b"):
        session.add(Portfolio(id=f"fund-{owner}", tenant_id=owner, name=owner, base_ccy="USD"))
        session.add(
            Report(
                tenant_id=owner,
                portfolio_id=f"fund-{owner}",
                as_of=AS_OF,
                type=ReportType.EOD,
                status=ReportStatus.COMPLETED,
                payload={"owner": owner},
            )
        )
    session.add(
        ActorPortfolioAccess(actor_id=TRADER, portfolio_id="fund-a", role=PortfolioRole.TRADER)
    )
    session.add(
        ActorPortfolioAccess(actor_id=VIEWER, portfolio_id="fund-a", role=PortfolioRole.VIEWER)
    )
    session.add(
        ActorPortfolioAccess(actor_id="human:b", portfolio_id="fund-b", role=PortfolioRole.MANAGER)
    )
    session.commit()
    return session


def _report_id(db: Session, tenant: str) -> int:
    return db.scalars(select(Report.id).where(Report.tenant_id == tenant)).one()


@pytest.fixture
async def client(db: Session) -> AsyncIterator[AsyncClient]:
    # Adapt the synchronous SQLite session without requiring an async driver.
    session = AsyncMock(spec=AsyncSession)
    session.add = db.add
    for name in ("execute", "scalar", "flush", "refresh", "commit", "delete"):
        getattr(session, name).side_effect = getattr(db, name)

    app = FastAPI()
    app.include_router(router)

    async def actor(request: Request) -> SimpleNamespace:
        # Every caller is in tenant "a"; the header picks the actor's grant.
        return SimpleNamespace(id=request.headers.get("X-Test-Actor", TRADER), tenant_id="a")

    async def db_session() -> AsyncSession:
        return session

    app.dependency_overrides[get_actor] = actor
    app.dependency_overrides[get_db_session] = db_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def test_get_report_by_id_is_tenant_scoped(client: AsyncClient, db: Session) -> None:
    own = await client.get(f"/reports/{_report_id(db, 'a')}")
    assert own.status_code == 200
    assert own.json()["portfolio_id"] == "fund-a"
    other = await client.get(f"/reports/{_report_id(db, 'b')}")
    assert other.status_code == 404


@pytest.mark.parametrize("query", ["", "?report_status=completed"])
async def test_list_reports_returns_only_own_tenant(client: AsyncClient, query: str) -> None:
    response = await client.get(f"/reports/{query}")
    assert response.status_code == 200
    assert [r["portfolio_id"] for r in response.json()] == ["fund-a"]


async def test_list_reports_by_portfolio_checks_tenant(client: AsyncClient) -> None:
    own = await client.get(f"/reports/?portfolio_id=fund-a&as_of={AS_OF}")
    assert own.status_code == 200
    assert [r["portfolio_id"] for r in own.json()] == ["fund-a"]
    for portfolio in ("fund-b", "missing"):
        response = await client.get(f"/reports/?portfolio_id={portfolio}&as_of={AS_OF}")
        assert response.status_code == 404, response.text


async def test_latest_report_checks_tenant(client: AsyncClient) -> None:
    own = await client.get("/reports/portfolio/fund-a/latest")
    assert own.status_code == 200
    assert own.json()["payload"] == {"owner": "a"}
    other = await client.get("/reports/portfolio/fund-b/latest")
    assert other.status_code == 404


async def test_reads_need_a_role_on_the_portfolio(client: AsyncClient) -> None:
    headers = {"X-Test-Actor": "llm:no-grant"}
    for path in (
        f"/reports/?portfolio_id=fund-a&as_of={AS_OF}",
        "/reports/portfolio/fund-a/latest",
    ):
        response = await client.get(path, headers=headers)
        assert response.status_code == 403, (path, response.text)
    viewer = await client.get("/reports/portfolio/fund-a/latest", headers={"X-Test-Actor": VIEWER})
    assert viewer.status_code == 200


@pytest.mark.parametrize(("path", "extra"), WRITES)
async def test_runs_on_another_tenants_portfolio_return_404(
    client: AsyncClient, db: Session, path: str, extra: dict[str, object]
) -> None:
    body = {"portfolio_id": "fund-b", "as_of": str(AS_OF), **extra}
    response = await client.post(f"/reports/{path}", json=body)
    assert response.status_code == 404, response.text
    assert len(db.scalars(select(Report.id).where(Report.tenant_id == "b")).all()) == 1


@pytest.mark.parametrize(("path", "extra"), WRITES)
async def test_runs_need_trader_role(
    client: AsyncClient, path: str, extra: dict[str, object]
) -> None:
    body = {"portfolio_id": "fund-a", "as_of": str(AS_OF), **extra}
    for actor in (VIEWER, "llm:no-grant"):
        response = await client.post(f"/reports/{path}", json=body, headers={"X-Test-Actor": actor})
        assert response.status_code == 403, (actor, response.text)


async def test_eod_run_writes_report_in_callers_tenant(client: AsyncClient, db: Session) -> None:
    body = {"portfolio_id": "fund-a", "as_of": "2024-01-16"}
    response = await client.post("/reports/eod", json=body)
    assert response.status_code == 201, response.text
    report = db.get(Report, response.json()["report_id"])
    assert report is not None
    assert (report.tenant_id, report.portfolio_id) == ("a", "fund-a")


async def test_delete_route_is_gone(client: AsyncClient, db: Session) -> None:
    """Reports are not deleted over REST: the route bypassed the policy gate and audit log."""
    for tenant in ("a", "b"):
        response = await client.delete(f"/reports/{_report_id(db, tenant)}")
        assert response.status_code == 405
    assert len(db.scalars(select(Report.id)).all()) == 2


async def test_scenario_rejects_unsupported_shift_type(client: AsyncClient) -> None:
    body = {
        "portfolio_id": "fund-a",
        "as_of": str(AS_OF),
        "shift_type": "invalid",
        "magnitude_bp": 100,
    }
    response = await client.post("/reports/scenario", json=body)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("extra", [{}, {"custom_shifts": None}, {"custom_shifts": {}}])
async def test_scenario_rejects_custom_shift_without_custom_shifts(
    client: AsyncClient, extra: dict[str, object]
) -> None:
    body = {
        "portfolio_id": "fund-a",
        "as_of": str(AS_OF),
        "shift_type": "custom",
        "magnitude_bp": 100,
        **extra,
    }
    response = await client.post("/reports/scenario", json=body)
    assert response.status_code == 422, response.text
