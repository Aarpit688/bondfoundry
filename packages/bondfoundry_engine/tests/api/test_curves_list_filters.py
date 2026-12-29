"""Regression tests for curve list filter handling."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bondfoundry.api.dependencies import get_curve_repository
from bondfoundry.api.routers.curves import router
from bondfoundry.auth.deps import get_actor
from bondfoundry.models.curve import CurveSource
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.no_db


@pytest.fixture
async def app_and_repo() -> tuple[FastAPI, AsyncMock]:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    repository = AsyncMock()
    repository.list_curves.return_value = []

    async def actor() -> SimpleNamespace:
        return SimpleNamespace(id="human:test", tenant_id="test")

    app.dependency_overrides[get_actor] = actor
    app.dependency_overrides[get_curve_repository] = lambda: repository
    return app, repository


@pytest.fixture
async def client(app_and_repo: tuple[FastAPI, AsyncMock]) -> AsyncClient:
    app, _ = app_and_repo
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def test_list_curves_passes_source_filter(
    app_and_repo: tuple[FastAPI, AsyncMock], client: AsyncClient
) -> None:
    _, repository = app_and_repo
    response = await client.get("/api/v1/curves/?source=ecb")

    assert response.status_code == 200, response.text
    repository.list_curves.assert_awaited_once_with(
        currency=None,
        date_from=None,
        date_to=None,
        source=CurveSource.ECB,
        limit=100,
        offset=0,
    )


async def test_list_curves_passes_date_from_alone(
    app_and_repo: tuple[FastAPI, AsyncMock], client: AsyncClient
) -> None:
    _, repository = app_and_repo
    response = await client.get("/api/v1/curves/?date_from=2024-01-01")

    assert response.status_code == 200, response.text
    repository.list_curves.assert_awaited_once_with(
        currency=None,
        date_from=date(2024, 1, 1),
        date_to=None,
        source=None,
        limit=100,
        offset=0,
    )


async def test_list_curves_passes_date_to_alone(
    app_and_repo: tuple[FastAPI, AsyncMock], client: AsyncClient
) -> None:
    _, repository = app_and_repo
    response = await client.get("/api/v1/curves/?date_to=2024-12-31")

    assert response.status_code == 200, response.text
    repository.list_curves.assert_awaited_once_with(
        currency=None,
        date_from=None,
        date_to=date(2024, 12, 31),
        source=None,
        limit=100,
        offset=0,
    )


async def test_list_curves_passes_currency_with_date_range(
    app_and_repo: tuple[FastAPI, AsyncMock], client: AsyncClient
) -> None:
    _, repository = app_and_repo
    response = await client.get(
        "/api/v1/curves/?currency=USD&date_from=2024-01-01&date_to=2024-01-31"
    )

    assert response.status_code == 200, response.text
    repository.list_curves.assert_awaited_once_with(
        currency="USD",
        date_from=date(2024, 1, 1),
        date_to=date(2024, 1, 31),
        source=None,
        limit=100,
        offset=0,
    )


async def test_list_curves_applies_offset_with_currency(
    app_and_repo: tuple[FastAPI, AsyncMock], client: AsyncClient
) -> None:
    _, repository = app_and_repo
    response = await client.get("/api/v1/curves/?currency=USD&limit=10&offset=20")

    assert response.status_code == 200, response.text
    repository.list_curves.assert_awaited_once_with(
        currency="USD",
        date_from=None,
        date_to=None,
        source=None,
        limit=10,
        offset=20,
    )


async def test_list_curves_rejects_unknown_source(client: AsyncClient) -> None:
    response = await client.get("/api/v1/curves/?source=nope")

    assert response.status_code == 422
