"""Validation tests for pricing API endpoints."""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from bondfoundry.api.dependencies import get_curve_repository, get_instrument_repository
from bondfoundry.api.routers.pricing import router
from bondfoundry.auth.deps import get_actor
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.no_db


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = FastAPI()
    app.include_router(router)

    async def actor() -> SimpleNamespace:
        return SimpleNamespace(id="human:trader-a", tenant_id="a")

    app.dependency_overrides[get_actor] = actor
    app.dependency_overrides[get_instrument_repository] = lambda: MagicMock()
    app.dependency_overrides[get_curve_repository] = lambda: MagicMock()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def test_scenario_rejects_unsupported_shift_type(client: AsyncClient) -> None:
    body = {
        "isin": "US912828XG55",
        "as_of": "2024-01-15",
        "shift_type": "invalid",
        "magnitude_bp": 100,
    }
    response = await client.post("/pricing/scenario", json=body)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("extra", [{}, {"custom_shifts": None}, {"custom_shifts": {}}])
async def test_scenario_rejects_custom_shift_without_custom_shifts(
    client: AsyncClient, extra: dict[str, object]
) -> None:
    body = {
        "isin": "US912828XG55",
        "as_of": "2024-01-15",
        "shift_type": "custom",
        "magnitude_bp": 100,
        **extra,
    }
    response = await client.post("/pricing/scenario", json=body)
    assert response.status_code == 422, response.text
