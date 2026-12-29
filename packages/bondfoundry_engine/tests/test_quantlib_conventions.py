"""Convention table tests + scenarios + FX (no QuantLib wheel required)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from bondfoundry.pricing_quantlib import (
    DayCount,
    FXConverter,
    SettlementCalendar,
    convention_for_currency,
    convert_to_usd,
    day_count_for,
    nelson_siegel_shift,
    parallel_shift,
    settlement_days_for,
    twist_shift,
)
from bondfoundry.pricing_quantlib.adapters import selected_backend
from bondfoundry.pricing_quantlib.fx import CSVFXProvider, StaticFXProvider

# ---- conventions -----------------------------------------------------


def test_usd_treasury_convention():
    conv = convention_for_currency("USD")
    # 31 CFR Part 356, Appendix B, I: use actual days in the half-year coupon period.
    assert conv.day_count is DayCount.ACT_ACT_ICMA
    assert conv.calendar is SettlementCalendar.SIFMA
    assert conv.settlement_days == 1


def test_eur_sovereign_convention():
    conv = convention_for_currency("EUR")
    assert conv.day_count is DayCount.ACT_ACT_ICMA
    assert conv.settlement_days == 2


@pytest.mark.parametrize("sector", ["CORP", "MUNI"])
def test_usd_sector_override(sector: str) -> None:
    conv = convention_for_currency("USD", sector=sector)
    assert conv.day_count is DayCount.THIRTY_360_BOND
    assert conv.settlement_days == 1


@pytest.mark.parametrize(("currency", "sector"), [("USD", "corp"), ("usd", "CORP")])
def test_convention_lookup_ignores_case(currency: str, sector: str) -> None:
    conv = convention_for_currency(currency, sector=sector)
    assert conv.day_count is DayCount.THIRTY_360_BOND
    assert conv.settlement_days == 1


def test_unknown_currency_raises():
    with pytest.raises(KeyError, match="convention"):
        convention_for_currency("ZZZ")


def test_day_count_and_settlement_helpers():
    assert day_count_for("JPY") is DayCount.ACT_ACT_ISDA
    assert settlement_days_for("GBP") == 1


# ---- scenarios -------------------------------------------------------


def test_parallel_shift_adds_to_every_tenor():
    points = [(Decimal("1"), Decimal("0.04")), (Decimal("10"), Decimal("0.045"))]
    shifted = parallel_shift(points, Decimal("100"))
    assert shifted[0][1] == Decimal("0.05")
    assert shifted[1][1] == Decimal("0.055")


def test_twist_shift_steepener():
    points = [(Decimal("1"), Decimal("0.04")), (Decimal("10"), Decimal("0.045"))]
    shifted = twist_shift(
        points, pivot_year=Decimal("5"), short_bps=Decimal("-25"), long_bps=Decimal("25")
    )
    assert shifted[0][1] < Decimal("0.04")
    assert shifted[1][1] > Decimal("0.045")


def test_nelson_siegel_shift_has_three_components():
    points = [(Decimal("2"), Decimal("0.04")), (Decimal("10"), Decimal("0.045"))]
    shifted = nelson_siegel_shift(
        points,
        level_bps=Decimal("50"),
        slope_bps=Decimal("25"),
        curvature_bps=Decimal("10"),
    )
    assert len(shifted) == 2
    # The shift moves each tenor by a positive but tenor-dependent amount.
    assert shifted[0][1] > points[0][1]
    assert shifted[1][1] > points[1][1]


# ---- FX --------------------------------------------------------------


def test_static_fx_provider_picks_closest_prior_date():
    provider = StaticFXProvider(
        {
            ("EUR", date(2026, 5, 1)): Decimal("1.07"),
            ("EUR", date(2026, 5, 15)): Decimal("1.08"),
        }
    )
    assert provider.rate("EUR", date(2026, 5, 20)) == Decimal("1.08")
    assert provider.rate("EUR", date(2026, 5, 14)) == Decimal("1.07")


def test_static_fx_provider_usd_passthrough():
    provider = StaticFXProvider({})
    assert provider.rate("USD", date(2026, 5, 27)) == Decimal("1")


def test_fx_converter_round_trip():
    provider = StaticFXProvider({("JPY", date(2026, 5, 27)): Decimal("0.0064")})
    converter = FXConverter(provider)
    usd = converter.convert(Decimal("1000000"), currency="JPY", as_of=date(2026, 5, 27))
    assert usd == Decimal("6400")


def test_convert_to_usd_helper_requires_provider_for_non_usd():
    with pytest.raises(ValueError, match="FXProvider"):
        convert_to_usd(Decimal("100"), currency="JPY", as_of=date(2026, 5, 27))


def test_csv_fx_provider_loads_round_trip(tmp_path: Path):
    csv_path = tmp_path / "fx.csv"
    csv_path.write_text("date,currency,rate_to_usd\n2026-05-27,EUR,1.08\n2026-05-27,GBP,1.27\n")
    provider = CSVFXProvider(csv_path)
    assert provider.rate("EUR", date(2026, 5, 27)) == Decimal("1.08")
    assert provider.rate("GBP", date(2026, 5, 27)) == Decimal("1.27")
    assert provider.rate("USD", date(2026, 5, 27)) == Decimal("1")


def test_static_fx_provider_matches_currency_codes_case_insensitively():
    day = date(2026, 5, 27)
    uppercase = StaticFXProvider({("EUR", day): Decimal("1.08")})
    lowercase = StaticFXProvider({("eur", day): Decimal("1.08")})

    assert uppercase.rate("eur", day) == Decimal("1.08")
    assert uppercase.rate(" eur ", day) == Decimal("1.08")
    assert lowercase.rate("EUR", day) == Decimal("1.08")
    assert uppercase.rate("usd", day) == Decimal("1")
    assert lowercase.rate("USD", day) == Decimal("1")


def test_csv_fx_provider_matches_currency_codes_case_insensitively(tmp_path: Path):
    csv_path = tmp_path / "fx.csv"
    csv_path.write_text("date,currency,rate_to_usd\n2026-05-27,eur,1.08\n")
    provider = CSVFXProvider(csv_path)

    assert provider.rate("EUR", date(2026, 5, 27)) == Decimal("1.08")
    assert provider.rate("eur", date(2026, 5, 27)) == Decimal("1.08")
    assert provider.rate("usd", date(2026, 5, 27)) == Decimal("1")


def test_fx_converter_and_convert_to_usd_normalize_currency_codes():
    day = date(2026, 5, 27)
    provider = StaticFXProvider({("jpy", day): Decimal("0.0064")})
    converter = FXConverter(provider)
    amount = Decimal("1000")

    assert converter.convert(amount, currency="jpy", as_of=day) == Decimal("6.4")
    assert converter.convert(amount, currency=" UsD ", as_of=day) == amount
    assert convert_to_usd(amount, currency="usd", as_of=day) == amount
    assert convert_to_usd(amount, currency=" jpy ", as_of=day, provider=provider) == Decimal("6.4")


def test_fx_providers_keep_missing_currency_key_errors(tmp_path: Path):
    day = date(2026, 5, 27)
    csv_path = tmp_path / "fx.csv"
    csv_path.write_text("date,currency,rate_to_usd\n2026-05-27,EUR,1.08\n")

    with pytest.raises(KeyError, match="no FX rate for ZZZ"):
        StaticFXProvider({("EUR", day): Decimal("1.08")}).rate("zzz", day)
    with pytest.raises(KeyError, match="no FX rate for ZZZ"):
        CSVFXProvider(csv_path).rate("zzz", day)


# ---- backend selector ------------------------------------------------


def test_default_backend_is_toy(monkeypatch):
    monkeypatch.delenv("BONDFOUNDRY_PRICING_BACKEND", raising=False)
    assert selected_backend() == "toy"


def test_unknown_backend_raises(monkeypatch):
    monkeypatch.setenv("BONDFOUNDRY_PRICING_BACKEND", "bogus")
    with pytest.raises(ValueError):
        selected_backend()
