"""Report API schemas."""

import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReportItemResponse(BaseModel):
    """Response with report item details."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Report item ID")
    isin: str = Field(description="Instrument ISIN")
    quantity: Decimal = Field(description="Position quantity")
    clean_price: Decimal | None = Field(description="Clean price per 100")
    dirty_price: Decimal | None = Field(description="Dirty price per 100")
    accrued_interest: Decimal | None = Field(description="Accrued interest per 100")
    market_value: Decimal | None = Field(description="Total market value")
    dv01: Decimal | None = Field(description="Dollar value of 1bp (rate sensitivity)")
    duration: Decimal | None = Field(description="Modified duration")
    convexity: Decimal | None = Field(default=None, description="Convexity measure")
    spread_dv01: Decimal | None = Field(default=None, description="Spread DV01 (CS01)")


class ReportResponse(BaseModel):
    """Response with report details."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Report ID")
    portfolio_id: str = Field(description="Portfolio identifier")
    as_of: datetime.date = Field(description="Valuation date")
    type: str = Field(description="Report type (eod, scenario, intraday)")
    status: str = Field(description="Report status")
    payload: dict[str, Any] | None = Field(description="Report payload/summary")
    error_message: str | None = Field(description="Error message if failed")
    created_at: datetime.datetime = Field(description="Creation timestamp")
    items: list[ReportItemResponse] = Field(default=[], description="Report items")


class ReportSummaryResponse(BaseModel):
    """Summary response without items."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Report ID")
    portfolio_id: str = Field(description="Portfolio identifier")
    as_of: datetime.date = Field(description="Valuation date")
    type: str = Field(description="Report type")
    status: str = Field(description="Report status")
    created_at: datetime.datetime = Field(description="Creation timestamp")


class EODRequest(BaseModel):
    """Request to run EOD valuation."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "portfolio_id": "PORTFOLIO_001",
                "as_of": "2024-01-15",
                "force_recalculate": False,
            }
        }
    )

    portfolio_id: str = Field(min_length=1, max_length=50, description="Portfolio ID")
    as_of: datetime.date = Field(description="Valuation date")
    position_date: datetime.date | None = Field(
        default=None, description="Position snapshot date (defaults to as_of)"
    )
    force_recalculate: bool = Field(
        default=False, description="Force recalculation even if report exists"
    )


class EODResponse(BaseModel):
    """Response with EOD valuation results."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "report_id": 1,
                "portfolio_id": "PORTFOLIO_001",
                "as_of": "2024-01-15",
                "status": "completed",
                "total_market_value": 50234567.89,
                "total_dv01": 12345.67,
                "position_count": 15,
                "successful": 15,
                "failed": 0,
                "errors": [],
            }
        }
    )

    report_id: int = Field(description="Report ID")
    portfolio_id: str = Field(description="Portfolio identifier")
    as_of: datetime.date = Field(description="Valuation date")
    status: str = Field(description="Valuation status")
    total_market_value: Decimal = Field(description="Total portfolio market value")
    total_dv01: Decimal = Field(description="Total portfolio DV01")
    position_count: int = Field(description="Number of positions")
    successful: int = Field(description="Successfully valued positions")
    failed: int = Field(description="Failed positions")
    errors: list[str] = Field(default=[], description="Error messages")


class ScenarioAnalysisRequest(BaseModel):
    """Request to run scenario analysis."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "portfolio_id": "PORTFOLIO_001",
                "as_of": "2024-01-15",
                "shift_type": "parallel",
                "magnitude_bp": 100,
            }
        }
    )

    portfolio_id: str = Field(min_length=1, max_length=50, description="Portfolio ID")
    as_of: datetime.date = Field(description="Valuation date")
    shift_type: Literal["parallel", "twist", "butterfly", "custom"] = Field(
        default="parallel",
        description="Shift type: parallel, twist, butterfly, custom",
    )
    magnitude_bp: int = Field(description="Shift magnitude in basis points")
    position_date: datetime.date | None = Field(default=None, description="Position snapshot date")
    custom_shifts: dict[str, Decimal] | None = Field(
        default=None, description="Custom term-specific shifts (term -> bp)"
    )

    @model_validator(mode="after")
    def validate_custom_shifts(self) -> "ScenarioAnalysisRequest":
        if self.shift_type == "custom" and not self.custom_shifts:
            raise ValueError("custom shift requires non-empty custom_shifts")
        return self


class ScenarioAnalysisResponse(BaseModel):
    """Response with scenario analysis results."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "report_id": 2,
                "portfolio_id": "PORTFOLIO_001",
                "as_of": "2024-01-15",
                "scenario_name": "Parallel +100bp",
                "shift_type": "parallel",
                "magnitude_bp": 100,
                "base_value": 50234567.89,
                "scenario_value": 47856234.12,
                "total_pnl": -2378333.77,
                "pnl_percent": -4.73,
                "position_count": 15,
            }
        }
    )

    report_id: int = Field(description="Report ID")
    portfolio_id: str = Field(description="Portfolio identifier")
    as_of: datetime.date = Field(description="Valuation date")
    scenario_name: str = Field(description="Scenario name")
    shift_type: str = Field(description="Shift type applied")
    magnitude_bp: int = Field(description="Shift magnitude in bp")
    base_value: Decimal = Field(description="Base portfolio value")
    scenario_value: Decimal = Field(description="Scenario portfolio value")
    total_pnl: Decimal = Field(description="Total P&L")
    pnl_percent: Decimal = Field(description="P&L as percentage")
    position_count: int = Field(description="Number of positions")


class ShiftLadderRequest(BaseModel):
    """Request for shift ladder analysis."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "portfolio_id": "PORTFOLIO_001",
                "as_of": "2024-01-15",
                "shifts_bp": [-100, -50, -25, 25, 50, 100],
            }
        }
    )

    portfolio_id: str = Field(min_length=1, max_length=50, description="Portfolio ID")
    as_of: datetime.date = Field(description="Valuation date")
    shifts_bp: list[int] = Field(
        default=[-100, -50, -25, -10, 10, 25, 50, 100],
        description="List of shifts in basis points",
    )
    position_date: datetime.date | None = Field(default=None, description="Position snapshot date")


class ShiftLadderResultItem(BaseModel):
    """Single shift result in ladder."""

    pnl: Decimal = Field(description="P&L for this shift")
    pnl_percent: Decimal = Field(description="P&L percentage")


class ShiftLadderResponse(BaseModel):
    """Response with shift ladder results."""

    portfolio_id: str = Field(description="Portfolio identifier")
    as_of: datetime.date = Field(description="Valuation date")
    ladder: dict[int, ShiftLadderResultItem] = Field(description="Shift (bp) to P&L mapping")


class RunEODTaskRequest(BaseModel):
    """Request to trigger EOD task."""

    portfolio_ids: list[str] = Field(
        min_length=1, max_length=100, description="Portfolio IDs to run EOD for"
    )
    as_of: datetime.date = Field(description="Valuation date")
    force_recalculate: bool = Field(default=False, description="Force recalculation")


class TaskResponse(BaseModel):
    """Response for async task submission."""

    task_id: str = Field(description="Task/message ID")
    status: str = Field(description="Submission status")
    message: str = Field(description="Status message")
