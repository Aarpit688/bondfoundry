"""Tests for the mock-curve generation endpoint."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from bondfoundry.api.routers import curves
from fastapi import HTTPException

pytestmark = pytest.mark.no_db


@pytest.mark.parametrize(
    ("base_rate", "expected_base_rate"),
    [
        (Decimal("0"), Decimal("0")),
        (None, Decimal("0.03")),
        (Decimal("0.05"), Decimal("0.05")),
    ],
)
async def test_generate_mock_curve_preserves_requested_base_rate(
    base_rate: Decimal | None, expected_base_rate: Decimal
) -> None:
    repository = MagicMock()
    repository.create_with_points = AsyncMock(return_value=SimpleNamespace(id=42))

    response = await curves.generate_mock_curve(
        actor=MagicMock(),
        currency="USD",
        curve_date=date(2024, 1, 15),
        base_rate=base_rate,
        repository=repository,
    )

    assert response.success is True
    points = repository.create_with_points.await_args.kwargs["points"]
    shortest_point = min(points, key=lambda point: point["term"])
    assert shortest_point["rate"] == expected_base_rate + Decimal("0.002") * Decimal("0.25")


@pytest.mark.parametrize("base_rate", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
async def test_generate_mock_curve_rejects_non_finite_base_rate(base_rate: Decimal) -> None:
    repository = MagicMock()
    repository.create_with_points = AsyncMock()

    with pytest.raises(HTTPException) as raised:
        await curves.generate_mock_curve(
            actor=MagicMock(),
            currency="USD",
            curve_date=date(2024, 1, 15),
            base_rate=base_rate,
            repository=repository,
        )

    assert raised.value.status_code == 422
    assert raised.value.detail == "base_rate must be a finite number"
    repository.create_with_points.assert_not_awaited()
