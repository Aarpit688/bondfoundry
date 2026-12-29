"""Pricing API schemas."""

import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PricingRequest(BaseModel):
    """Request to price a bond."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "isin": "US912828XG55",
                "as_of": "2024-01-15",
                "settlement_date": "2024-01-17",
                "curve_id": 1,
            }
        }
    )

    isin: str = Field(min_length=12, max_length=12, description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    settlement_date: datetime.date | None = Field(
        default=None, description="Settlement date (defaults to the currency's regular settlement)"
    )
    curve_id: int | None = Field(
        default=None, description="Curve ID to use (defaults to latest for currency)"
    )


class PricingResponse(BaseModel):
    """Response with pricing results."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "isin": "US912828XG55",
                "as_of": "2024-01-15",
                "settlement_date": "2024-01-17",
                "clean_price": 98.7532,
                "dirty_price": 99.1234,
                "accrued_interest": 0.3702,
                "yield_to_maturity": 0.0485,
                "currency": "USD",
                "curve_date": "2024-01-15",
            }
        },
    )

    isin: str = Field(description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    settlement_date: datetime.date = Field(description="Settlement date")
    clean_price: Decimal = Field(description="Clean price per 100 face value")
    dirty_price: Decimal = Field(description="Dirty price per 100 face value")
    accrued_interest: Decimal = Field(description="Accrued interest per 100 face value")
    yield_to_maturity: Decimal | None = Field(description="Yield to maturity")
    currency: str = Field(description="Bond currency")
    curve_date: datetime.date = Field(description="Date of curve used")


class RiskRequest(BaseModel):
    """Request for risk calculations."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "isin": "US912828XG55",
                "as_of": "2024-01-15",
                "position_size": 1000000,
                "include_key_rate_durations": False,
            }
        }
    )

    isin: str = Field(min_length=12, max_length=12, description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    curve_id: int | None = Field(default=None, description="Curve ID to use")
    position_size: Decimal = Field(default=Decimal("1"), description="Position notional")
    include_key_rate_durations: bool = Field(
        default=False,
        description="Include key rate duration analysis (more expensive)",
    )


class KeyRateDurationResponse(BaseModel):
    """Key rate duration for a specific tenor."""

    tenor: Decimal = Field(description="Tenor in years")
    duration: Decimal = Field(description="Key rate duration at this tenor")
    dv01: Decimal = Field(description="Dollar value contribution from this tenor")


class RiskResponse(BaseModel):
    """Response with risk metrics."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "isin": "US912828XG55",
                "as_of": "2024-01-15",
                "dv01": 45.23,
                "duration": 4.52,
                "convexity": 23.45,
                "spread_dv01": 45.23,
                "position_size": 1000000,
                "key_rate_durations": [
                    {"tenor": 5, "duration": 2.5, "dv01": 25.0},
                    {"tenor": 10, "duration": 1.8, "dv01": 18.0},
                ],
            }
        }
    )

    isin: str = Field(description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    dv01: Decimal = Field(description="Dollar value of 1bp (rate sensitivity)")
    duration: Decimal = Field(description="Modified duration")
    convexity: Decimal | None = Field(description="Convexity")
    spread_dv01: Decimal | None = Field(default=None, description="Spread DV01 (CS01)")
    position_size: Decimal = Field(description="Position size used")
    key_rate_durations: list[KeyRateDurationResponse] | None = Field(
        default=None, description="Key rate durations by tenor bucket"
    )


class ScenarioRequest(BaseModel):
    """Request for scenario analysis."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "isin": "US912828XG55",
                "as_of": "2024-01-15",
                "shift_type": "parallel",
                "magnitude_bp": 100,
                "position_size": 1000000,
            }
        }
    )

    isin: str = Field(min_length=12, max_length=12, description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    curve_id: int | None = Field(default=None, description="Curve ID to use")
    shift_type: Literal["parallel", "twist", "butterfly", "custom"] = Field(
        default="parallel",
        description="Shift type: parallel, twist, butterfly, custom",
    )
    magnitude_bp: Decimal = Field(description="Shift magnitude in basis points")
    position_size: Decimal = Field(default=Decimal("1"), description="Position notional")
    custom_shifts: dict[str, Decimal] | None = Field(
        default=None,
        description="Custom term-specific shifts (term -> bp)",
    )

    @model_validator(mode="after")
    def validate_custom_shifts(self) -> "ScenarioRequest":
        if self.shift_type == "custom" and not self.custom_shifts:
            raise ValueError("custom shift requires non-empty custom_shifts")
        return self


class ScenarioResponse(BaseModel):
    """Response with scenario P&L."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "isin": "US912828XG55",
                "as_of": "2024-01-15",
                "shift_type": "parallel",
                "magnitude_bp": 100,
                "base_value": 987532.00,
                "scenario_value": 942345.00,
                "pnl": -45187.00,
                "pnl_percent": -4.58,
            }
        }
    )

    isin: str = Field(description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    shift_type: str = Field(description="Shift type applied")
    magnitude_bp: Decimal = Field(description="Shift magnitude in bp")
    base_value: Decimal = Field(description="Base market value")
    scenario_value: Decimal = Field(description="Scenario market value")
    pnl: Decimal = Field(description="Scenario P&L")
    pnl_percent: Decimal = Field(description="P&L as percentage of base value")


class ShiftLadderRequest(BaseModel):
    """Request for shift ladder analysis."""

    isin: str = Field(min_length=12, max_length=12, description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    curve_id: int | None = Field(default=None, description="Curve ID to use")
    shifts_bp: list[int] = Field(
        default=[-100, -50, -25, -10, 10, 25, 50, 100],
        description="List of shifts in basis points",
    )
    position_size: Decimal = Field(default=Decimal("1"), description="Position notional")


class ShiftLadderResponse(BaseModel):
    """Response with shift ladder results."""

    isin: str = Field(description="Bond ISIN")
    as_of: datetime.date = Field(description="Valuation date")
    base_price: Decimal = Field(description="Base clean price")
    results: dict[int, Decimal] = Field(description="Dictionary of shift (bp) to P&L")


class BatchPricingRequest(BaseModel):
    """Request for batch pricing."""

    isins: list[str] = Field(min_length=1, max_length=100, description="List of ISINs to price")
    as_of: datetime.date = Field(description="Valuation date")
    curve_id: int | None = Field(default=None, description="Curve ID to use")


class BatchPricingResponse(BaseModel):
    """Response with batch pricing results."""

    as_of: datetime.date = Field(description="Valuation date")
    successful: int = Field(description="Number successfully priced")
    failed: int = Field(description="Number that failed")
    results: list[PricingResponse] = Field(description="Pricing results")
    errors: list[str] = Field(description="Error messages for failed pricings")
