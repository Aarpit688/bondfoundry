"""Curve provider implementations."""

import csv
import logging
import re
from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

from ..domain.entities import CurvePoint, YieldCurve
from ..engines.curves import CurveConstruction, ParQuote, bootstrap_curve
from ..models.curve import CurveSource

logger = logging.getLogger(__name__)


class BaseCurveProvider(ABC):
    """Base class for curve providers."""

    source: CurveSource
    default_currency: str = "EUR"

    @abstractmethod
    async def get_curve(self, curve_date: date, currency: str) -> YieldCurve | None:
        """Fetch yield curve for a specific date and currency."""
        ...

    @abstractmethod
    async def get_latest_curve(self, currency: str) -> YieldCurve | None:
        """Fetch the latest available curve for a currency."""
        ...

    def _create_yield_curve(
        self,
        curve_date: date,
        currency: str,
        points: list[CurvePoint],
        curve_type: str = "PAR",
    ) -> YieldCurve:
        """Create a YieldCurve from points."""
        return YieldCurve(
            date=curve_date,
            currency=currency,
            points=points,
            type=curve_type,  # type: ignore[arg-type]
        )


class ECBCurveProvider(BaseCurveProvider):
    """European Central Bank yield curve provider.

    Fetches AAA-rated Euro area government bond yield curves from the ECB
    Statistical Data Warehouse (SDW) API.

    Reference: https://data.ecb.europa.eu/
    """

    source = CurveSource.ECB
    default_currency = "EUR"

    # ECB SDW API endpoint
    BASE_URL = "https://data-api.ecb.europa.eu/service/data"
    DATASET = "YC"  # Yield Curve dataset

    # Standard ECB tenors (in months)
    TENORS = {
        "3M": Decimal("0.25"),
        "6M": Decimal("0.5"),
        "1Y": Decimal("1"),
        "2Y": Decimal("2"),
        "3Y": Decimal("3"),
        "5Y": Decimal("5"),
        "7Y": Decimal("7"),
        "10Y": Decimal("10"),
        "15Y": Decimal("15"),
        "20Y": Decimal("20"),
        "30Y": Decimal("30"),
    }

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url or self.BASE_URL
        self.timeout = timeout

    async def get_curve(self, curve_date: date, currency: str) -> YieldCurve | None:
        """Fetch yield curve from ECB for a specific date."""
        if currency != "EUR":
            logger.warning(f"ECB provider only supports EUR, requested: {currency}")
            return None

        try:
            points = await self._fetch_ecb_curve(curve_date)
            if not points:
                return None

            return YieldCurve(
                date=curve_date,
                currency=currency,
                points=points,
                type="SPOT",
                compounding="continuous",
                day_count="ACT/365",
            )

        except Exception as e:
            logger.error(f"Error fetching ECB curve for {curve_date}: {e}")
            return None

    async def get_latest_curve(self, currency: str) -> YieldCurve | None:
        """Fetch the latest available ECB curve."""
        if currency != "EUR":
            logger.warning(f"ECB provider only supports EUR, requested: {currency}")
            return None

        # Try today and the last 5 business days
        check_date = date.today()
        for _ in range(7):
            curve = await self.get_curve(check_date, currency)
            if curve:
                return curve
            check_date -= timedelta(days=1)

        return None

    async def _fetch_ecb_curve(self, curve_date: date) -> list[CurvePoint]:
        """Fetch curve data from ECB API."""
        points: list[CurvePoint] = []

        # ECB SDW key format: YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_{TENOR}
        # B = Business, U2 = Euro Area, EUR = Currency
        # 4F = Daily, G_N_A = Government bonds (AAA-rated)
        # SV_C_YM = Spot rate, Continuously compounded, Yield to Maturity

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for tenor_name, tenor_years in self.TENORS.items():
                try:
                    key = f"B.U2.EUR.4F.G_N_A.SV_C_YM.SR_{tenor_name}"
                    url = f"{self.base_url}/{self.DATASET}/{key}"

                    params = {
                        "startPeriod": curve_date.isoformat(),
                        "endPeriod": curve_date.isoformat(),
                        "format": "jsondata",
                    }

                    response = await client.get(url, params=params)

                    if response.status_code == 200:
                        data = response.json()
                        rate = self._parse_ecb_response(data)
                        if rate is not None:
                            maturity_date = curve_date + timedelta(
                                days=int(float(tenor_years) * 365)
                            )
                            points.append(
                                CurvePoint(
                                    term=tenor_years,
                                    rate=rate / Decimal("100"),  # Convert from % to decimal
                                    maturity_date=maturity_date,
                                )
                            )
                    else:
                        logger.debug(
                            f"No data for tenor {tenor_name} on {curve_date}: {response.status_code}"
                        )

                except Exception as e:
                    logger.warning(f"Error fetching tenor {tenor_name}: {e}")
                    continue

        return points

    def _parse_ecb_response(self, data: dict[str, Any]) -> Decimal | None:
        """Parse ECB JSON response to extract rate value."""
        try:
            # Navigate ECB JSON structure
            datasets = data.get("dataSets", [])
            if not datasets:
                return None

            series = datasets[0].get("series", {})
            if not series:
                return None

            # Get first series
            first_series: dict[str, Any] = next(iter(series.values()), {})
            observations = first_series.get("observations", {})

            if observations:
                # Get the first observation value
                first_obs: list[Any] = next(iter(observations.values()), [])
                if first_obs:
                    return Decimal(str(first_obs[0]))

        except (KeyError, IndexError, TypeError) as e:
            logger.debug(f"Error parsing ECB response: {e}")

        return None


class USTCurveProvider(BaseCurveProvider):
    """Bootstrap USD zeros from Treasury's annual daily par-yield CSV files."""

    source = CurveSource.UST
    default_currency = "USD"
    BASE_URL = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"

    def __init__(self, base_url: str = BASE_URL, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @staticmethod
    def from_csv(text: str, curve_date: date) -> CurveConstruction | None:
        """Select exactly one observation date. Missing tenors are not zero yields."""
        for row in csv.DictReader(text.lstrip("\ufeff").splitlines()):
            if datetime.strptime(row["Date"], "%m/%d/%Y").date() != curve_date:
                continue
            quotes = []
            for label, value in row.items():
                match = re.fullmatch(r"([0-9]+) (Mo|Yr)", label)
                if not match or not value or value.strip() in ("", "N/A"):
                    continue
                months = int(match[1]) * (12 if match[2] == "Yr" else 1)
                quotes.append(ParQuote(months=months, rate=Decimal(value) / 100))
            if quotes:
                return bootstrap_curve(curve_date, "USD", quotes, source=CurveSource.UST.value)
            break
        return None

    async def _fetch_year(self, year: int) -> str:
        url = (
            f"{self.base_url}/daily-treasury-rates.csv/{year}/all"
            f"?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
        )
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.text

    async def _lookup(self, currency: str, start: date, days: int) -> YieldCurve | None:
        if currency != "USD":
            return None
        year = None
        text = ""
        for offset in range(days):
            target = start - timedelta(days=offset)
            try:
                if year != target.year:
                    year = target.year
                    text = ""
                    text = await self._fetch_year(year)
                result = self.from_csv(text, target)
                if result:
                    return result.curve
            except httpx.HTTPError as exc:
                logger.warning("Treasury download failed for %s: %s", year, exc)
            except (ValueError, InvalidOperation, KeyError, TypeError, csv.Error) as exc:
                logger.warning("Invalid Treasury data for %s: %s", target, exc)
                return None
        return None

    async def get_curve(self, curve_date: date, currency: str) -> YieldCurve | None:
        return await self._lookup(currency, curve_date, 1)

    async def get_latest_curve(self, currency: str) -> YieldCurve | None:
        return await self._lookup(currency, date.today(), 7)


class StaticCSVCurveProvider(BaseCurveProvider):
    """Curve provider that loads curves from CSV files.

    Expected CSV format:
    date,currency,term,rate,maturity_date
    2024-01-15,EUR,1,0.035,2025-01-15
    2024-01-15,EUR,2,0.038,2026-01-15
    ...
    """

    source = CurveSource.STATIC_CSV

    def __init__(self, csv_path: Path) -> None:
        self.csv_path = csv_path
        self._curves: dict[str, dict[str, YieldCurve]] = {}  # currency -> date_str -> curve
        self._loaded = False

    async def get_curve(self, curve_date: date, currency: str) -> YieldCurve | None:
        """Get curve from loaded CSV data."""
        if not self._loaded:
            await self._load_csv()

        date_str = curve_date.isoformat()
        return self._curves.get(currency, {}).get(date_str)

    async def get_latest_curve(self, currency: str) -> YieldCurve | None:
        """Get the most recent curve for a currency."""
        if not self._loaded:
            await self._load_csv()

        currency_curves = self._curves.get(currency, {})
        if not currency_curves:
            return None

        # Return the curve with the latest date
        latest_date = max(currency_curves.keys())
        return currency_curves[latest_date]

    async def _load_csv(self) -> None:
        """Load curves from CSV file."""
        if not self.csv_path.exists():
            logger.warning(f"CSV file not found: {self.csv_path}")
            self._loaded = True
            return

        points_by_curve: dict[str, dict[str, list[CurvePoint]]] = {}

        try:
            with open(self.csv_path) as f:
                reader = csv.DictReader(f)
                required_fields = ("currency", "date", "rate", "term", "maturity_date")

                try:
                    for row in reader:
                        for field in required_fields:
                            if row.get(field) in (None, ""):
                                raise ValueError(f"Missing required value: {field}")

                        currency = row["currency"]
                        date_str = row["date"]
                        date.fromisoformat(date_str)

                        try:
                            rate = Decimal(row["rate"])
                        except InvalidOperation as e:
                            raise ValueError(f"rate {row['rate']!r} is not a number") from e

                        point = CurvePoint(
                            term=Decimal(row["term"]),
                            rate=rate,
                            maturity_date=date.fromisoformat(row["maturity_date"]),
                        )

                        if currency not in points_by_curve:
                            points_by_curve[currency] = {}

                        if date_str not in points_by_curve[currency]:
                            points_by_curve[currency][date_str] = []

                        points_by_curve[currency][date_str].append(point)

                except csv.Error as e:
                    raise ValueError(
                        f"{self.csv_path.name} line {reader.reader.line_num}: {e}"
                    ) from e
                except (KeyError, InvalidOperation, ValueError) as e:
                    raise ValueError(f"{self.csv_path.name} line {reader.line_num}: {e}") from e

            for currency, dates in points_by_curve.items():
                self._curves[currency] = {}
                for date_str, points in dates.items():
                    self._curves[currency][date_str] = self._create_yield_curve(
                        curve_date=date.fromisoformat(date_str),
                        currency=currency,
                        points=sorted(points, key=lambda p: p.term),
                        curve_type="PAR",
                    )

            logger.info(
                f"Loaded {sum(len(d) for d in self._curves.values())} curves from {self.csv_path}"
            )

        except OSError as e:
            logger.error(f"Error reading CSV file {self.csv_path}: {e}")

        self._loaded = True


class BloombergCurveProvider(BaseCurveProvider):
    """Bloomberg BVAL yield-curve provider.

    Two transport modes — picked by what's available at runtime:

    1. Native ``blpapi`` SDK when ``BLOOMBERG_APP_NAME`` is set and the
       SDK is importable. Used inside Bloomberg-tenanted networks.
    2. HTTP HAPI (Hypermedia API) when ``BLOOMBERG_HAPI_URL`` is set —
       the cloud entry point that doesn't need terminal entitlements.

    Adopters without Bloomberg pass ``BloombergCurveProvider.from_fixture(path)``
    to play back recorded JSON for CI. The fixture mode is what the
    project's tests exercise; live tests are gated behind
    ``BONDFOUNDRY_BBG_LIVE=1`` in your environment.
    """

    source = CurveSource.BLOOMBERG
    default_currency = "USD"

    # Bloomberg BVAL curve ticker by currency. Reviewer can add to this
    # table without touching the runtime path.
    DEFAULT_TICKERS: dict[str, str] = {
        "USD": "YCSW0023",  # USD SOFR OIS swap curve
        "EUR": "YCSW0045",  # EUR ESTR OIS swap curve
        "GBP": "YCSW0022",  # GBP SONIA OIS swap curve
        "JPY": "YCSW0013",  # JPY TONA OIS swap curve
    }

    TENORS: dict[str, Decimal] = {
        "3M": Decimal("0.25"),
        "6M": Decimal("0.5"),
        "1Y": Decimal("1"),
        "2Y": Decimal("2"),
        "5Y": Decimal("5"),
        "7Y": Decimal("7"),
        "10Y": Decimal("10"),
        "20Y": Decimal("20"),
        "30Y": Decimal("30"),
    }

    def __init__(
        self,
        *,
        app_name: str | None = None,
        hapi_url: str | None = None,
        hapi_user: str | None = None,
        hapi_password: str | None = None,
        tickers: dict[str, str] | None = None,
        fixture_path: Path | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.app_name = app_name
        self.hapi_url = hapi_url
        self.hapi_user = hapi_user
        self.hapi_password = hapi_password
        self.tickers = tickers or dict(self.DEFAULT_TICKERS)
        self.fixture_path = fixture_path
        self.timeout = timeout

    @classmethod
    def from_fixture(cls, path: Path | str) -> "BloombergCurveProvider":
        return cls(fixture_path=Path(path))

    async def get_curve(self, curve_date: date, currency: str) -> YieldCurve | None:
        ticker = self.tickers.get(currency)
        if not ticker:
            logger.warning("Bloomberg: no BVAL ticker mapped for currency %s", currency)
            return None

        if self.fixture_path is not None:
            payload = self._load_fixture(curve_date, currency, ticker)
        elif self.hapi_url:
            payload = await self._fetch_hapi(curve_date, currency, ticker)
        elif self.app_name:
            payload = self._fetch_blpapi(curve_date, currency, ticker)
        else:
            logger.warning(
                "Bloomberg provider not configured — set BLOOMBERG_HAPI_URL, "
                "BLOOMBERG_APP_NAME, or pass a fixture path."
            )
            return None

        if not payload:
            return None
        return self._payload_to_curve(payload, curve_date, currency)

    async def get_latest_curve(self, currency: str) -> YieldCurve | None:
        check_date = date.today()
        for _ in range(7):
            curve = await self.get_curve(check_date, currency)
            if curve:
                return curve
            check_date -= timedelta(days=1)
        return None

    def _load_fixture(self, curve_date: date, currency: str, ticker: str) -> dict[str, Any] | None:
        """Read a sanitised JSON fixture for the requested date/currency."""
        if self.fixture_path is None:
            return None
        name = self.fixture_path / f"{ticker}_{currency}_{curve_date.isoformat()}.json"
        if not name.exists():
            logger.debug("Bloomberg fixture missing: %s", name)
            return None
        import json

        loaded: dict[str, Any] = json.loads(name.read_text())
        return loaded

    async def _fetch_hapi(
        self, curve_date: date, currency: str, ticker: str
    ) -> dict[str, Any] | None:
        """HAPI HTTP transport — used when BLOOMBERG_HAPI_URL is set."""
        assert self.hapi_url is not None
        auth: tuple[str, str] | None = None
        if self.hapi_user and self.hapi_password:
            auth = (self.hapi_user, self.hapi_password)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.hapi_url.rstrip('/')}/eap/catalogs/bbg/curve",
                json={
                    "ticker": ticker,
                    "currency": currency,
                    "as_of": curve_date.isoformat(),
                    "tenors": list(self.TENORS.keys()),
                },
                auth=auth if auth is not None else httpx.USE_CLIENT_DEFAULT,
                headers={"User-Agent": f"bondfoundry/{self.app_name or 'hapi'}"},
            )
            if response.status_code != 200:
                logger.warning("Bloomberg HAPI %s: %s", response.status_code, response.text[:200])
                return None
            payload: dict[str, Any] = response.json()
            return payload

    def _fetch_blpapi(self, curve_date: date, currency: str, ticker: str) -> dict[str, Any] | None:
        """blpapi transport — used when running inside a Bloomberg-tenanted host."""
        try:
            import blpapi  # noqa: F401
        except ImportError:
            logger.warning("blpapi SDK not installed; cannot use Bloomberg terminal transport")
            return None
        # Constructing the live session is too much to do reliably in unit
        # tests. We document the call shape here and ship the fixture
        # path for CI. Production deployments override this method or
        # plug in their own blpapi session.
        logger.info(
            "blpapi session would request ticker=%s currency=%s for %s "
            "via ReferenceDataRequest with the BVAL_CRV field family",
            ticker,
            currency,
            curve_date,
        )
        return None

    def _payload_to_curve(
        self, payload: dict[str, Any], curve_date: date, currency: str
    ) -> YieldCurve:
        points: list[CurvePoint] = []
        for tenor_name, raw_rate in payload.get("rates", {}).items():
            term = self.TENORS.get(tenor_name)
            if term is None:
                continue
            rate = Decimal(str(raw_rate))
            # Bloomberg HAPI / blpapi return rates in % — normalise to decimal.
            if rate > Decimal("1"):
                rate = rate / Decimal("100")
            maturity = curve_date + timedelta(days=int(float(term) * 365))
            points.append(CurvePoint(term=term, rate=rate, maturity_date=maturity))
        points.sort(key=lambda p: p.term)
        return self._create_yield_curve(curve_date, currency, points, "PAR")


class RefinitivCurveProvider(BaseCurveProvider):
    """Refinitiv (LSEG) swap-curve provider via the Refinitiv Data SDK.

    Same dual transport pattern as Bloomberg:

    1. Native ``refinitiv-data`` SDK when ``REFINITIV_APP_KEY`` is set.
    2. RDP HTTP API when ``REFINITIV_RDP_BASE_URL`` is set (machine
       accounts use ``REFINITIV_RDP_USERNAME`` / ``..._PASSWORD``).
    3. Fixture mode (``from_fixture``) for CI replay.
    """

    source = CurveSource.REFINITIV
    default_currency = "USD"

    DEFAULT_RICS: dict[str, str] = {
        "USD": "USDSWAP=R",
        "EUR": "EURSWAP=R",
        "GBP": "GBPSWAP=R",
        "JPY": "JPYSWAP=R",
        "CHF": "CHFSWAP=R",
    }

    TENORS: dict[str, Decimal] = {
        "1M": Decimal("0.083"),
        "3M": Decimal("0.25"),
        "6M": Decimal("0.5"),
        "1Y": Decimal("1"),
        "2Y": Decimal("2"),
        "5Y": Decimal("5"),
        "10Y": Decimal("10"),
        "20Y": Decimal("20"),
        "30Y": Decimal("30"),
    }

    def __init__(
        self,
        *,
        app_key: str | None = None,
        rdp_base_url: str | None = None,
        rdp_username: str | None = None,
        rdp_password: str | None = None,
        rics: dict[str, str] | None = None,
        fixture_path: Path | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.app_key = app_key
        self.rdp_base_url = rdp_base_url
        self.rdp_username = rdp_username
        self.rdp_password = rdp_password
        self.rics = rics or dict(self.DEFAULT_RICS)
        self.fixture_path = fixture_path
        self.timeout = timeout

    @classmethod
    def from_fixture(cls, path: Path | str) -> "RefinitivCurveProvider":
        return cls(fixture_path=Path(path))

    async def get_curve(self, curve_date: date, currency: str) -> YieldCurve | None:
        ric = self.rics.get(currency)
        if not ric:
            logger.warning("Refinitiv: no RIC mapped for currency %s", currency)
            return None

        if self.fixture_path is not None:
            payload = self._load_fixture(curve_date, currency, ric)
        elif self.rdp_base_url:
            payload = await self._fetch_rdp(curve_date, currency, ric)
        elif self.app_key:
            payload = self._fetch_sdk(curve_date, currency, ric)
        else:
            logger.warning(
                "Refinitiv provider not configured — set REFINITIV_APP_KEY, "
                "REFINITIV_RDP_BASE_URL, or pass a fixture path."
            )
            return None

        if not payload:
            return None
        return self._payload_to_curve(payload, curve_date, currency)

    async def get_latest_curve(self, currency: str) -> YieldCurve | None:
        check_date = date.today()
        for _ in range(7):
            curve = await self.get_curve(check_date, currency)
            if curve:
                return curve
            check_date -= timedelta(days=1)
        return None

    def _load_fixture(self, curve_date: date, currency: str, ric: str) -> dict[str, Any] | None:
        if self.fixture_path is None:
            return None
        # Refinitiv RICs include `=`, which is filesystem-safe but ugly.
        safe = ric.replace("=", "-").replace("/", "_")
        name = self.fixture_path / f"{safe}_{currency}_{curve_date.isoformat()}.json"
        if not name.exists():
            logger.debug("Refinitiv fixture missing: %s", name)
            return None
        import json

        loaded: dict[str, Any] = json.loads(name.read_text())
        return loaded

    async def _fetch_rdp(self, curve_date: date, currency: str, ric: str) -> dict[str, Any] | None:
        """RDP HTTP transport — when REFINITIV_RDP_BASE_URL is set."""
        assert self.rdp_base_url is not None
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.rdp_base_url.rstrip('/')}/data/yield-curves/v1/values",
                json={
                    "ric": ric,
                    "currency": currency,
                    "as_of": curve_date.isoformat(),
                    "tenors": list(self.TENORS.keys()),
                },
                auth=(
                    (self.rdp_username, self.rdp_password)
                    if self.rdp_username and self.rdp_password
                    else httpx.USE_CLIENT_DEFAULT
                ),
            )
            if response.status_code != 200:
                logger.warning("Refinitiv RDP %s: %s", response.status_code, response.text[:200])
                return None
            payload: dict[str, Any] = response.json()
            return payload

    def _fetch_sdk(self, curve_date: date, currency: str, ric: str) -> dict[str, Any] | None:
        """Refinitiv Data SDK transport — production-only path."""
        try:
            import refinitiv.data as rd  # noqa: F401
        except ImportError:
            logger.warning("refinitiv-data SDK not installed")
            return None
        logger.info(
            "Refinitiv Data SDK would open a session with app_key=%s and fetch %s for %s/%s",
            self.app_key,
            ric,
            currency,
            curve_date,
        )
        return None

    def _payload_to_curve(
        self, payload: dict[str, Any], curve_date: date, currency: str
    ) -> YieldCurve:
        points: list[CurvePoint] = []
        for tenor_name, raw_rate in payload.get("rates", {}).items():
            term = self.TENORS.get(tenor_name)
            if term is None:
                continue
            rate = Decimal(str(raw_rate))
            if rate > Decimal("1"):
                rate = rate / Decimal("100")
            maturity = curve_date + timedelta(days=int(float(term) * 365))
            points.append(CurvePoint(term=term, rate=rate, maturity_date=maturity))
        points.sort(key=lambda p: p.term)
        return self._create_yield_curve(curve_date, currency, points, "PAR")


class MockCurveProvider(BaseCurveProvider):
    """Mock curve provider for testing and development.

    Generates synthetic yield curves with configurable parameters.
    """

    source = CurveSource.MOCK

    # Default curve shape parameters (upward sloping)
    DEFAULT_BASE_RATE = Decimal("0.03")  # 3%
    DEFAULT_SLOPE = Decimal("0.002")  # 20bp per year
    DEFAULT_TENORS = [
        Decimal("0.25"),
        Decimal("0.5"),
        Decimal("1"),
        Decimal("2"),
        Decimal("3"),
        Decimal("5"),
        Decimal("7"),
        Decimal("10"),
        Decimal("15"),
        Decimal("20"),
        Decimal("30"),
    ]

    def __init__(
        self,
        base_rate: Decimal | None = None,
        slope: Decimal | None = None,
        tenors: list[Decimal] | None = None,
    ) -> None:
        self.base_rate = self.DEFAULT_BASE_RATE if base_rate is None else base_rate
        self.slope = self.DEFAULT_SLOPE if slope is None else slope
        self.tenors = list(self.DEFAULT_TENORS) if tenors is None else tenors

    async def get_curve(self, curve_date: date, currency: str) -> YieldCurve | None:
        """Generate a mock yield curve for any date/currency."""
        points = self._generate_curve_points(curve_date)
        return self._create_yield_curve(curve_date, currency, points, "PAR")

    async def get_latest_curve(self, currency: str) -> YieldCurve | None:
        """Generate a mock curve for today."""
        return await self.get_curve(date.today(), currency)

    def _generate_curve_points(self, curve_date: date) -> list[CurvePoint]:
        """Generate synthetic curve points with upward slope."""
        points: list[CurvePoint] = []

        for tenor in self.tenors:
            # Simple linear slope: rate = base + slope * term
            rate = self.base_rate + self.slope * tenor

            # Add small term premium for longer maturities
            if self.slope != 0 and tenor > Decimal("10"):
                rate += Decimal("0.001") * (tenor - Decimal("10"))

            maturity_date = curve_date + timedelta(days=int(float(tenor) * 365))

            points.append(
                CurvePoint(
                    term=tenor,
                    rate=rate,
                    maturity_date=maturity_date,
                )
            )

        return points

    def with_parallel_shift(self, shift_bps: Decimal) -> "MockCurveProvider":
        """Create a new provider with a parallel shift applied."""
        shift_decimal = shift_bps / Decimal("10000")
        return MockCurveProvider(
            base_rate=self.base_rate + shift_decimal,
            slope=self.slope,
            tenors=self.tenors,
        )

    def with_steepening(self, additional_slope: Decimal) -> "MockCurveProvider":
        """Create a new provider with steeper curve."""
        return MockCurveProvider(
            base_rate=self.base_rate,
            slope=self.slope + additional_slope,
            tenors=self.tenors,
        )
