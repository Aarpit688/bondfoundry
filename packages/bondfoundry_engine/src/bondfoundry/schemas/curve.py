"""Curve API schemas."""

import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models.curve import CurveSource


class CurvePointResponse(BaseModel):
    """Schema for curve point response."""

    model_config = ConfigDict(from_attributes=True)

    term: Decimal = Field(description="Term in years")
    rate: Decimal = Field(description="Rate as decimal (e.g., 0.05 for 5%)")
    maturity_date: datetime.date = Field(description="Maturity date")

    @property
    def rate_percent(self) -> Decimal:
        """Rate as percentage."""
        return self.rate * 100


class CurveResponse(BaseModel):
    """Schema for yield curve response."""

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
        json_schema_extra={
            "example": {
                "id": 1,
                "date": "2024-01-15",
                "currency": "USD",
                "type": "PAR",
                "source": "mock",
                "points": [
                    {"term": 0.25, "rate": 0.0520, "maturity_date": "2024-04-15"},
                    {"term": 1.0, "rate": 0.0480, "maturity_date": "2025-01-15"},
                    {"term": 2.0, "rate": 0.0450, "maturity_date": "2026-01-15"},
                    {"term": 5.0, "rate": 0.0430, "maturity_date": "2029-01-15"},
                    {"term": 10.0, "rate": 0.0445, "maturity_date": "2034-01-15"},
                    {"term": 30.0, "rate": 0.0460, "maturity_date": "2054-01-15"},
                ],
                "created_at": "2024-01-15T09:30:00",
            }
        },
    )

    id: int = Field(description="Internal curve ID")
    date: datetime.date = Field(description="Curve date")
    currency: str = Field(description="Currency code")
    type: str = Field(description="Curve type (PAR, ZERO, SPOT, FORWARD)")
    source: str = Field(description="Data source (ecb, ust, static_csv, mock)")
    compounding: str
    interpolation: str
    day_count: str | None
    points: list[CurvePointResponse] = Field(description="Curve points")
    created_at: datetime.datetime = Field(description="Creation timestamp")


class CurveCreate(BaseModel):
    """Schema for creating a curve (used internally)."""

    curve_date: datetime.date = Field(alias="date", description="Curve date")
    currency: str = Field(min_length=3, max_length=3, description="Currency code")
    curve_type: Literal["PAR", "ZERO", "SPOT", "FORWARD"] = Field(
        default="PAR", alias="type", description="Curve type"
    )
    source: Literal["ecb", "ust", "static_csv", "mock"] = Field(description="Data source")
    points: list["CurvePointCreate"] = Field(min_length=1, description="Curve points")


class CurvePointCreate(BaseModel):
    """Schema for creating a curve point."""

    term: Decimal = Field(gt=0, description="Term in years")
    rate: Decimal = Field(description="Rate as decimal")
    maturity_date: datetime.date = Field(description="Maturity date")


class CurveFilter(BaseModel):
    """Schema for curve filtering."""

    currency: str | None = Field(
        default=None, min_length=3, max_length=3, description="Filter by currency"
    )
    date_from: datetime.date | None = Field(default=None, description="Minimum curve date")
    date_to: datetime.date | None = Field(default=None, description="Maximum curve date")
    source: CurveSource | None = Field(default=None, description="Filter by source")


class CurveIngestionRequest(BaseModel):
    """Request to ingest curve data from a provider."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "currency": "EUR",
                "date": "2024-01-15",
                "source": "ecb",
            }
        }
    )

    currency: str = Field(min_length=3, max_length=3, description="Currency code")
    request_date: datetime.date | None = Field(
        default=None, alias="date", description="Specific date (defaults to latest)"
    )
    source: Literal["ecb", "ust", "mock"] = Field(default="ecb", description="Data source to use")


class CurveIngestionResponse(BaseModel):
    """Response from curve ingestion."""

    success: bool = Field(description="Whether ingestion succeeded")
    curve_id: int | None = Field(description="ID of created/updated curve")
    message: str = Field(description="Status message")
    points_count: int = Field(default=0, description="Number of curve points")


class InterpolatedRateRequest(BaseModel):
    """Request for interpolated rate."""

    curve_id: int = Field(description="Curve ID to use")
    term: Decimal = Field(gt=0, description="Term in years to interpolate")


class InterpolatedRateResponse(BaseModel):
    """Response with interpolated rate."""

    term: Decimal = Field(description="Requested term")
    rate: Decimal = Field(description="Interpolated rate")
    rate_percent: Decimal = Field(description="Rate as percentage")
    method: str = Field(default="linear", description="Interpolation method used")
