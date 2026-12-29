"""Unit tests for curve providers."""

import csv
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from bondfoundry.integrations.curve_providers import (
    ECBCurveProvider,
    MockCurveProvider,
    StaticCSVCurveProvider,
    USTCurveProvider,
)


class TestMockCurveProvider:
    """Test MockCurveProvider."""

    @pytest.mark.asyncio
    async def test_get_curve_returns_valid_curve(self):
        """Test that get_curve returns a valid yield curve."""
        provider = MockCurveProvider()
        curve_date = date(2024, 1, 15)

        curve = await provider.get_curve(curve_date, "EUR")

        assert curve is not None
        assert curve.date == curve_date
        assert curve.currency == "EUR"
        assert len(curve.points) > 0
        assert curve.type == "PAR"

    @pytest.mark.asyncio
    async def test_get_curve_with_custom_base_rate(self):
        """Test curve with custom base rate."""
        base_rate = Decimal("0.05")
        provider = MockCurveProvider(base_rate=base_rate)

        curve = await provider.get_curve(date(2024, 1, 15), "USD")

        assert curve is not None
        # First point should be at base rate + slope * term
        first_point = min(curve.points, key=lambda p: p.term)
        expected_rate = base_rate + provider.slope * first_point.term
        assert first_point.rate == expected_rate

    @pytest.mark.asyncio
    async def test_get_curve_upward_sloping(self):
        """Test that mock curve is upward sloping."""
        provider = MockCurveProvider()
        curve = await provider.get_curve(date(2024, 1, 15), "EUR")

        sorted_points = sorted(curve.points, key=lambda p: p.term)

        # Each subsequent point should have a higher rate
        for i in range(1, len(sorted_points)):
            assert sorted_points[i].rate >= sorted_points[i - 1].rate

    @pytest.mark.asyncio
    async def test_get_latest_curve(self):
        """Test get_latest_curve returns curve for today."""
        provider = MockCurveProvider()

        curve = await provider.get_latest_curve("GBP")

        assert curve is not None
        assert curve.date == date.today()
        assert curve.currency == "GBP"

    @pytest.mark.asyncio
    async def test_maturity_dates_calculated_correctly(self):
        """Test that maturity dates are calculated from term."""
        provider = MockCurveProvider()
        curve_date = date(2024, 1, 15)

        curve = await provider.get_curve(curve_date, "EUR")

        for point in curve.points:
            expected_maturity = curve_date + timedelta(days=int(float(point.term) * 365))
            assert point.maturity_date == expected_maturity

    def test_with_parallel_shift(self):
        """Test creating provider with parallel shift."""
        base_provider = MockCurveProvider(base_rate=Decimal("0.03"))
        shifted_provider = base_provider.with_parallel_shift(Decimal("100"))  # 100bp

        assert shifted_provider.base_rate == Decimal("0.04")  # 3% + 1%

    def test_with_steepening(self):
        """Test creating provider with steeper slope."""
        base_provider = MockCurveProvider(slope=Decimal("0.002"))
        steeper = base_provider.with_steepening(Decimal("0.001"))

        assert steeper.slope == Decimal("0.003")

    @pytest.mark.asyncio
    async def test_zero_base_rate_and_slope_are_preserved(self):
        """Zero base_rate/slope are kept instead of falling back to defaults."""
        provider = MockCurveProvider(
            base_rate=Decimal("0"),
            slope=Decimal("0"),
            tenors=[Decimal("0.25"), Decimal("1"), Decimal("5"), Decimal("10")],
        )
        assert provider.base_rate == Decimal("0")
        assert provider.slope == Decimal("0")

        curve = await provider.get_curve(date(2025, 1, 2), "USD")
        assert curve is not None
        assert all(point.rate == Decimal("0") for point in curve.points)

        shifted = MockCurveProvider().with_parallel_shift(Decimal("-300"))
        assert shifted.base_rate == Decimal("0")

        flattened = MockCurveProvider().with_steepening(-MockCurveProvider.DEFAULT_SLOPE)
        assert flattened.slope == Decimal("0")

        default_provider = MockCurveProvider()
        assert default_provider.base_rate == MockCurveProvider.DEFAULT_BASE_RATE
        assert default_provider.slope == MockCurveProvider.DEFAULT_SLOPE
        assert default_provider.tenors == MockCurveProvider.DEFAULT_TENORS
        assert default_provider.tenors is not MockCurveProvider.DEFAULT_TENORS

    @pytest.mark.asyncio
    async def test_zero_slope_curve_is_flat_at_every_tenor(self):
        provider = MockCurveProvider(base_rate=Decimal("0.03"), slope=Decimal("0"))

        curve = await provider.get_curve(date(2025, 1, 2), "USD")

        assert curve is not None
        assert [p.rate for p in curve.points] == [Decimal("0.03")] * len(curve.points)


class TestStaticCSVCurveProvider:
    """Test StaticCSVCurveProvider."""

    @pytest.fixture
    def sample_csv_content(self):
        """Sample CSV content for testing."""
        return """date,currency,term,rate,maturity_date
2024-01-15,EUR,1,0.035,2025-01-15
2024-01-15,EUR,2,0.038,2026-01-15
2024-01-15,EUR,5,0.042,2029-01-15
2024-01-15,USD,1,0.045,2025-01-15
2024-01-15,USD,2,0.048,2026-01-15
2024-01-14,EUR,1,0.034,2025-01-14
2024-01-14,EUR,2,0.037,2026-01-14"""

    @pytest.mark.asyncio
    async def test_load_csv_and_get_curve(self, sample_csv_content):
        """Test loading CSV and getting a curve."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(sample_csv_content)
            csv_path = Path(f.name)

        try:
            provider = StaticCSVCurveProvider(csv_path)

            curve = await provider.get_curve(date(2024, 1, 15), "EUR")

            assert curve is not None
            assert curve.date == date(2024, 1, 15)
            assert curve.currency == "EUR"
            assert len(curve.points) == 3

            # Check rates
            rates_by_term = {p.term: p.rate for p in curve.points}
            assert rates_by_term[Decimal("1")] == Decimal("0.035")
            assert rates_by_term[Decimal("2")] == Decimal("0.038")
            assert rates_by_term[Decimal("5")] == Decimal("0.042")
        finally:
            csv_path.unlink()

    @pytest.mark.asyncio
    async def test_get_latest_curve(self, sample_csv_content):
        """Test getting the latest curve."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(sample_csv_content)
            csv_path = Path(f.name)

        try:
            provider = StaticCSVCurveProvider(csv_path)

            curve = await provider.get_latest_curve("EUR")

            assert curve is not None
            assert curve.date == date(2024, 1, 15)  # Latest date for EUR
        finally:
            csv_path.unlink()

    @pytest.mark.asyncio
    async def test_get_curve_not_found(self, sample_csv_content):
        """Test getting curve for non-existent date."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(sample_csv_content)
            csv_path = Path(f.name)

        try:
            provider = StaticCSVCurveProvider(csv_path)

            curve = await provider.get_curve(date(2024, 1, 16), "EUR")

            assert curve is None
        finally:
            csv_path.unlink()

    @pytest.mark.asyncio
    async def test_get_curve_currency_not_found(self, sample_csv_content):
        """Test getting curve for non-existent currency."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(sample_csv_content)
            csv_path = Path(f.name)

        try:
            provider = StaticCSVCurveProvider(csv_path)

            curve = await provider.get_curve(date(2024, 1, 15), "GBP")

            assert curve is None
        finally:
            csv_path.unlink()

    @pytest.mark.asyncio
    async def test_nonexistent_csv_file(self):
        """Test handling of non-existent CSV file."""
        provider = StaticCSVCurveProvider(Path("/nonexistent/file.csv"))

        curve = await provider.get_curve(date(2024, 1, 15), "EUR")

        assert curve is None

    @pytest.mark.parametrize(
        "csv_content, expected_line, expected_problem",
        [
            (
                "date,currency,term,rate,maturity_date\n"
                "2024-01-15,EUR,1,0.035,2025-01-15\n"
                "2024-01-15,EUR,2,abc,2026-01-15\n",
                3,
                "rate 'abc' is not a number",
            ),
            (
                "date,currency,term,rate,maturity_date\n2024-01-15,EUR,1,0.035,2024-13-01\n",
                2,
                "month must be in 1..12",
            ),
            (
                "date,currency,term,rate\n2024-01-15,EUR,1,0.035\n",
                2,
                "Missing required value: maturity_date",
            ),
        ],
        ids=["invalid-rate", "invalid-date", "missing-maturity-date"],
    )
    @pytest.mark.asyncio
    async def test_invalid_csv_raises_value_error(
        self, csv_content, expected_line, expected_problem
    ):
        """Test that malformed CSV rows raise an error with file and line details."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(csv_content)
            csv_path = Path(f.name)

        try:
            provider = StaticCSVCurveProvider(csv_path)

            with pytest.raises(ValueError, match=rf"line {expected_line}\b") as exc_info:
                await provider.get_curve(date(2024, 1, 15), "EUR")

            assert csv_path.name in str(exc_info.value)
            assert expected_problem in str(exc_info.value)
        finally:
            csv_path.unlink()

    @pytest.mark.asyncio
    async def test_csv_parser_error(self, tmp_path):
        """Test that CSV parser errors include file and line details."""
        csv_path = tmp_path / "curves.csv"
        oversized_field = "x" * (csv.field_size_limit() + 1)

        csv_path.write_text(
            "date,currency,term,rate,maturity_date\n"
            "2024-01-15,EUR,1,0.035,2025-01-15\n"
            f"2024-01-15,EUR,2,{oversized_field},2026-01-15\n"
        )

        provider = StaticCSVCurveProvider(csv_path)

        with pytest.raises(ValueError, match=r"curves\.csv line 3: field larger than field limit"):
            await provider.get_curve(date(2024, 1, 15), "EUR")


class TestECBCurveProvider:
    """Test ECBCurveProvider."""

    @pytest.mark.asyncio
    async def test_only_supports_eur(self):
        """Test that ECB provider only supports EUR."""
        provider = ECBCurveProvider()

        curve = await provider.get_curve(date(2024, 1, 15), "USD")

        assert curve is None

    @pytest.mark.asyncio
    async def test_get_curve_with_mock_response(self):
        """Test getting curve with mocked HTTP response."""
        provider = ECBCurveProvider()

        # Mock the HTTP client
        mock_response = {
            "dataSets": [{"series": {"0:0:0:0:0:0:0": {"observations": {"0": [3.5]}}}}]
        }

        with patch("httpx.AsyncClient") as mock_client:
            mock_instance = AsyncMock()
            mock_client.return_value.__aenter__.return_value = mock_instance

            mock_instance.get.return_value = httpx.Response(200, json=mock_response)
            curve = await provider.get_curve(date(2024, 1, 15), "EUR")
            assert mock_instance.get.await_args_list[0].args[0].endswith("SV_C_YM.SR_3M")
            assert curve.type == "SPOT" and curve.compounding == "continuous"
            assert curve.discount_factor(Decimal(2)) == Decimal("-0.07").exp()

    def test_parse_ecb_response_valid(self):
        """Test parsing valid ECB response."""
        provider = ECBCurveProvider()

        data = {"dataSets": [{"series": {"0:0:0:0:0:0:0": {"observations": {"0": [3.5]}}}}]}

        rate = provider._parse_ecb_response(data)

        assert rate == Decimal("3.5")

    def test_parse_ecb_response_empty(self):
        """Test parsing empty ECB response."""
        provider = ECBCurveProvider()

        data = {"dataSets": []}

        rate = provider._parse_ecb_response(data)

        assert rate is None

    def test_parse_ecb_response_no_observations(self):
        """Test parsing ECB response with no observations."""
        provider = ECBCurveProvider()

        data = {"dataSets": [{"series": {"0:0:0:0:0:0:0": {"observations": {}}}}]}

        rate = provider._parse_ecb_response(data)

        assert rate is None


class TestYieldCurveInterpolation:
    """Test YieldCurve interpolation via MockCurveProvider."""

    @pytest.mark.asyncio
    async def test_interpolation_exact_match(self):
        """Test interpolation at exact tenor points."""
        provider = MockCurveProvider()
        curve = await provider.get_curve(date(2024, 1, 15), "EUR")

        # Test at exact 1Y point
        rate_1y = curve.get_rate(Decimal("1"))
        expected = provider.base_rate + provider.slope * Decimal("1")

        assert abs(rate_1y - expected) < Decimal("0.0001")

    @pytest.mark.asyncio
    async def test_interpolation_between_points(self):
        """Test linear interpolation between points."""
        provider = MockCurveProvider()
        curve = await provider.get_curve(date(2024, 1, 15), "EUR")

        # Get rates at 1Y and 2Y
        rate_1y = curve.get_rate(Decimal("1"))
        rate_2y = curve.get_rate(Decimal("2"))

        # Interpolate at 1.5Y - should be midpoint
        rate_1_5y = curve.get_rate(Decimal("1.5"))
        expected = (rate_1y + rate_2y) / 2

        assert abs(rate_1_5y - expected) < Decimal("0.0001")

    @pytest.mark.asyncio
    async def test_discount_factor(self):
        """Test discount factor calculation."""
        # Use default mock curve
        provider = MockCurveProvider()
        curve = await provider.get_curve(date(2024, 1, 15), "EUR")

        # Get the rate at 1Y
        rate_1y = curve.get_rate(Decimal("1"))

        # DF at 1Y should be 1 / (1 + rate)^1
        df = curve.discount_factor(Decimal("1"))
        expected = Decimal("1") / (Decimal("1") + rate_1y)

        assert abs(df - expected) < Decimal("0.000001")


@pytest.mark.asyncio
async def test_ust_curve_recorded_par_yields():
    # Header and 16 December observation from the Treasury 2024 daily par CSV.
    text = (Path(__file__).parents[1] / "fixtures/ust_par_2024-12-16.csv").read_text()
    provider = USTCurveProvider()
    start = date(2024, 12, 16)
    with patch.object(provider, "_fetch_year", return_value=text) as fetch:
        assert await provider.get_curve(start, "EUR") is None
        fetch.assert_not_awaited()
        curve = await provider.get_curve(start, "USD")
        fetch.assert_awaited_once_with(2024)
        assert await provider.get_curve(date(2024, 12, 15), "USD") is None
    result = provider.from_csv(text, start)
    assert result.source == "ust" and result.curve == curve
    assert curve.type == "ZERO" and curve.compounding == "continuous"
    assert len(curve.points) == 13
    assert result.quotes[0].rate == Decimal(".0443")
    assert result.quotes[-1].rate == Decimal(".0460")
    for quote in result.quotes:
        coupons = Decimal(0)
        for m in range(min(6, quote.months), quote.months + 1, 6):
            payment = date(2024 + (11 + m) // 12, (11 + m) % 12 + 1, 16)
            df = curve.discount_factor(Decimal((payment - start).days) / 365)
            coupons += df * min(6, m) / 12
        assert abs((1 - df) / coupons - quote.rate) < Decimal("1e-10")
