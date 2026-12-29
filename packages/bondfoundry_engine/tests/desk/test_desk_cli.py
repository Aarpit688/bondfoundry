"""User-facing errors from bondfoundry-desk."""

import sys
from pathlib import Path

import pytest
from bondfoundry.desk import cli


def _error(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert len(captured.err.splitlines()) == 1
    assert captured.err.startswith("bondfoundry-desk: error: ")
    assert "Traceback" not in captured.err
    return captured.err


def test_fix_validate_shows_non_ascii_character(capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["fix", "validate", "8=FIX.4.4|9=5|35=D|11=ORDé|10=000|"])
    assert "'é' at position 25" in capsys.readouterr().out


def test_unknown_policy_tool(capsys: pytest.CaptureFixture[str]) -> None:
    error = _error(["policy", "--tool", "creat_trade", "--actor-kind", "llm"], capsys)
    assert "creat_trade" in error and "create_trade" in error
    assert "tiers.py" not in error


@pytest.mark.parametrize(
    ("command", "flag"),
    [
        ("price --coupon 4.25 --maturity 2033-13-15 --flat-yield 4.4", "--maturity"),
        ("price --coupon 4.25 --maturity 2033-11-15 --flat-yield abc", "--flat-yield"),
        ("price --coupon 4.25 --maturity 2033-11-15 --flat-yield 4.4 --notional abc", "--notional"),
        ("policy --tool create_trade --actor-kind llm --notional abc", "--notional"),
    ],
)
def test_bad_input(command: str, flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert flag in _error(command.split(), capsys)


def test_batch_rejects_legacy_xls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    positions = tmp_path / "positions.xls"
    positions.write_bytes(b"legacy spreadsheet")
    error = _error(["batch", str(positions), "--flat-yield", "4.4"], capsys)
    assert "positions.xls" in error
    assert "save the file as .xlsx or .csv" in error


@pytest.mark.parametrize(("suffix", "dependency"), [("xlsx", "openpyxl"), ("parquet", "pyarrow")])
def test_missing_export_dependency(
    suffix: str,
    dependency: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    positions = tmp_path / "positions.csv"
    positions.write_text("isin,currency,notional,coupon_pct,maturity_date\n", encoding="utf-8")
    out = tmp_path / f"risk.{suffix}"
    monkeypatch.setitem(sys.modules, dependency, None)
    monkeypatch.setitem(sys.modules, "fastparquet", None)
    error = _error(["batch", str(positions), "--flat-yield", "4.4", "--out", str(out)], capsys)
    assert dependency in error
    assert "uv sync --all-extras --all-packages" in error


@pytest.mark.parametrize(
    ("filename", "expected_detail"),
    [
        ("risk.xls", "'.xls'"),
        ("risk.txt", "'.txt'"),
        ("risk", "no file extension"),
    ],
)
def test_unsupported_out_extension_rejected_before_pricing(
    filename: str,
    expected_detail: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    positions = tmp_path / "positions.csv"
    positions.write_text("isin,currency,notional,coupon_pct,maturity_date\n", encoding="utf-8")
    out = tmp_path / filename

    def fail_if_called(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("run_batch should not be called for unsupported --out extension")

    monkeypatch.setattr(cli, "run_batch", fail_if_called)
    error = _error(["batch", str(positions), "--flat-yield", "4.4", "--out", str(out)], capsys)
    assert expected_detail in error
    assert ".csv, .xlsx, .parquet or .json" in error
    assert not out.exists()


def test_write_rows_rejects_unsupported_extension(tmp_path: Path) -> None:
    from datetime import date

    out = tmp_path / "risk.xls"
    with pytest.raises(ValueError, match=r"unsupported --out format '\.xls'"):
        cli.write_rows([], out, date(2024, 12, 16))
    assert not out.exists()
