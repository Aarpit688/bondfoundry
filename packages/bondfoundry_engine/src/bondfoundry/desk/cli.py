"""``bondfoundry-desk`` — desk analytics from the terminal, CSV / Excel / Parquet in and out.

Examples::

    bondfoundry-desk price --coupon 4.25 --maturity 2033-11-15 --flat-yield 4.40 \\
        --valuation-date 2025-06-02 --notional 10000000

    bondfoundry-desk batch examples/desk/positions.csv \\
        --curves examples/data/demo_curves.csv --valuation-date 2024-12-16 \\
        --out risk.xlsx          # or .csv / .parquet / .json

    bondfoundry-desk policy --tool create_trade --actor-kind llm --role trader --notional 25000000

    bondfoundry-desk fix validate '8=FIX.4.4|9=...|35=D|...|10=123|'
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches
from pathlib import Path
from typing import Any

from bondfoundry_policy import TOOL_TIER

from . import analytics, fix, governance
from .analytics import (
    POSITION_COLUMNS as _POSITION_COLUMNS,
)
from .analytics import (
    BondTerms,
    CurveNode,
    MarketInput,
    batch_risk_rows,
)

# ---------------------------------------------------------------------------
# Curves
# ---------------------------------------------------------------------------


def load_curves(path: Path, valuation_date: date) -> dict[str, list[CurveNode]]:
    """Read a curve CSV into ``{currency: nodes}``.

    Two layouts are accepted:

    - ``currency,tenor_years,rate_pct`` (desk layout, rates in percent)
    - ``date,currency,term,rate[,maturity_date]`` (the engine's curve upload
      layout, rates as decimals); the latest date on or before the valuation
      date is used per currency.
    """
    return {ccy: nodes for ccy, (nodes, _) in _dated_curves(path, valuation_date).items()}


def _dated_curves(
    path: Path, valuation_date: date
) -> dict[str, tuple[list[CurveNode], date | None]]:
    import pandas as pd

    dated = False
    df = pd.read_csv(path)
    cols = set(df.columns)
    if {"tenor_years", "rate_pct"} <= cols:
        if "currency" not in cols:
            df["currency"] = "USD"
        df = df.rename(columns={"tenor_years": "t", "rate_pct": "r"})
    elif {"date", "currency", "term", "rate"} <= cols:
        dated = True
        df["date"] = pd.to_datetime(df["date"]).dt.date
        df = df[df["date"] <= valuation_date]
        if df.empty:
            raise SystemExit(f"{path}: no curve dated on or before {valuation_date}")
        latest = df.groupby("currency")["date"].transform("max")
        df = df[df["date"] == latest].copy()
        df["t"] = df["term"]
        df["r"] = df["rate"].astype(float) * 100
    else:
        raise SystemExit(
            f"{path}: expected columns currency,tenor_years,rate_pct or date,currency,term,rate"
        )
    curves: dict[str, tuple[list[CurveNode], date | None]] = {}
    for ccy, grp in df.groupby("currency"):
        nodes = [
            CurveNode(tenor_years=Decimal(str(t)), rate_pct=Decimal(str(round(float(r), 6))))
            for t, r in zip(grp["t"], grp["r"], strict=True)
        ]
        curves[str(ccy).upper()] = nodes, grp["date"].iloc[0] if dated else None
    return curves


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------


def run_batch(
    positions: Path,
    valuation_date: date,
    curves: dict[str, list[CurveNode]] | None,
    flat_yield_pct: Decimal | None,
    ladder: bool = False,
) -> list[dict[str, Any]]:
    """Price + risk every row of a positions CSV/XLSX/Parquet. Errors are reported per row."""
    import pandas as pd

    suffix = positions.suffix.lower()
    if suffix == ".xls":
        raise ValueError(
            f"{positions}: the old .xls format is not supported; save the file as .xlsx or .csv"
        )
    if suffix == ".xlsx":
        df = pd.read_excel(positions, dtype={"isin": str})
    elif suffix == ".parquet":
        df = pd.read_parquet(positions)
    else:
        df = pd.read_csv(positions, dtype={"isin": str})
    return batch_risk_rows(
        df.to_dict(orient="records"),
        valuation_date,
        curves=curves,
        flat_yield_pct=flat_yield_pct,
        ladder=ladder,
    )


_SUPPORTED_OUT_FORMATS = (".csv", ".xlsx", ".parquet", ".json")


def _validate_out_path(out: Path) -> str:
    suffix = out.suffix.lower()
    if suffix in _SUPPORTED_OUT_FORMATS:
        return suffix
    detail = (
        f"unsupported --out format {suffix!r}" if suffix else "--out path has no file extension"
    )
    raise ValueError(f"{out}: {detail}; use .csv, .xlsx, .parquet or .json")


def write_rows(rows: list[dict[str, Any]], out: Path, valuation_date: date) -> None:
    """Write rows as CSV / XLSX / Parquet / JSON (by extension). Numbers are written as numbers."""
    suffix = _validate_out_path(out)
    import pandas as pd

    df = pd.DataFrame(rows)
    numeric = [c for c in df.columns if c not in ("isin", "currency", "maturity_date", "error")]
    for c in numeric:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    if suffix == ".xlsx":
        meta = pd.DataFrame(
            {
                "key": ["valuation_date", "model", "generated_by"],
                "value": [
                    valuation_date.isoformat(),
                    analytics.MODEL_DESCRIPTION,
                    "bondfoundry-desk",
                ],
            }
        )
        with pd.ExcelWriter(out, engine="openpyxl") as xw:
            df.to_excel(xw, sheet_name="risk", index=False)
            meta.to_excel(xw, sheet_name="about", index=False)
    elif suffix == ".parquet":
        df.to_parquet(out, index=False)
    elif suffix == ".json":
        out.write_text(json.dumps(rows, indent=2))
    else:
        df.to_csv(out, index=False)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _print_table(title: str, rows: list[dict[str, Any]], columns: list[str]) -> None:
    from rich.console import Console
    from rich.table import Table

    t = Table(title=title, header_style="bold", title_justify="left", min_width=len(title) + 4)
    for c in columns:
        t.add_column(
            c, justify="left" if c in ("isin", "currency", "maturity_date", "error") else "right"
        )
    for r in rows:
        t.add_row(*["" if r.get(c) is None else str(r.get(c)) for c in columns])
    Console().print(t)


def _print_kv(title: str, data: dict[str, Any]) -> None:
    from rich.console import Console
    from rich.table import Table

    t = Table(title=title, show_header=False, title_justify="left", min_width=len(title) + 4)
    t.add_column("field", style="bold")
    t.add_column("value", overflow="fold")
    for k, v in data.items():
        if isinstance(v, dict | list):
            v = json.dumps(v)
        t.add_row(k, "" if v is None else str(v))
    Console().print(t)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _decimal(value: str, flag: str) -> Decimal:
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"{flag} must be a number, got {value!r}") from exc


def _date(value: str, flag: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{flag} must be a valid date (YYYY-MM-DD), got {value!r}") from exc


def _market_from_args(args: argparse.Namespace, valuation_date: date, currency: str) -> MarketInput:
    if args.flat_yield is not None:
        return MarketInput(flat_yield_pct=_decimal(args.flat_yield, "--flat-yield"))
    if args.curves is None:
        raise SystemExit("pass --flat-yield or --curves")
    return _file_market(Path(args.curves), valuation_date, currency)


def _file_market(path: Path, valuation_date: date, currency: str) -> MarketInput:
    entry = _dated_curves(path, valuation_date).get(currency.upper())
    if entry is None:
        raise SystemExit(f"no {currency} curve in {path}")
    nodes, observed = entry
    return MarketInput(curve=nodes, source=path.name, curve_date=observed)


def _single_bond(args: argparse.Namespace) -> tuple[BondTerms, MarketInput, date]:
    vd = _date(args.valuation_date, "--valuation-date") if args.valuation_date else date.today()
    terms = BondTerms(
        coupon_pct=_decimal(args.coupon, "--coupon"),
        maturity_date=_date(args.maturity, "--maturity"),
        issue_date=_date(args.issue, "--issue") if args.issue else None,
        frequency=args.frequency,
        day_count=args.day_count,
        currency=args.currency,
        isin=args.isin,
    )
    market = _market_from_args(args, vd, terms.currency)
    return terms, market, vd


def cmd_spreads(args: argparse.Namespace) -> None:
    terms, market, vd = _single_bond(args)
    swaps = _file_market(args.swap_curves, vd, terms.currency) if args.swap_curves else None
    clean = _decimal(args.clean_price, "--clean-price")
    result = analytics.spreads(terms, market, vd, clean, swap_market=swaps)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        _print_kv("Bond spreads (bp)", result)


def cmd_price(args: argparse.Namespace) -> None:
    terms, market, vd = _single_bond(args)
    notional = _decimal(args.notional, "--notional")
    p = analytics.price(terms, market, vd, quantlib_cross_check=args.quantlib)
    r = analytics.risk(terms, market, vd, notional, include_key_rate_durations=args.krd)
    result = {"price": p, "risk": r}
    if args.ladder:
        result["ladder"] = analytics.shift_ladder(terms, market, vd, None, notional)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    label = args.isin or f"{args.coupon}% {args.maturity}"
    _print_kv(
        f"{label}  ·  valuation {vd.isoformat()}  ·  settle {p['settlement_date']}",
        {
            "clean_price": p["clean_price"],
            "dirty_price": p["dirty_price"],
            "accrued_interest": p["accrued_interest"],
            "ytm_pct": p["ytm_pct"],
            f"market_value ({terms.currency})": r["market_value"],
            f"dv01 ({terms.currency}/bp)": r["dv01"],
            f"spread_dv01 ({terms.currency}/bp)": r["spread_dv01"],
            "modified_duration": r["modified_duration"],
            "convexity": r["convexity"],
            **({"quantlib": p["quantlib"]} if args.quantlib else {}),
        },
    )
    if r["key_rate_durations"]:
        _print_table("Key-rate DV01", r["key_rate_durations"], ["tenor_years", "duration", "dv01"])
    if args.ladder:
        _print_table(
            f"Parallel shift ladder on {notional:,} {terms.currency}",
            result["ladder"]["ladder"],
            ["shift_bp", "pnl"],
        )


def cmd_batch(args: argparse.Namespace) -> None:
    out = Path(args.out) if args.out else None
    if out is not None:
        _validate_out_path(out)
    vd = _date(args.valuation_date, "--valuation-date") if args.valuation_date else date.today()
    curves = load_curves(Path(args.curves), vd) if args.curves else None
    fy = _decimal(args.flat_yield, "--flat-yield") if args.flat_yield is not None else None
    if curves is None and fy is None:
        raise SystemExit("pass --curves or --flat-yield")
    rows = run_batch(Path(args.positions), vd, curves, fy, ladder=args.ladder)
    if out is not None:
        write_rows(rows, out, vd)
        ok = sum(1 for r in rows if not r.get("error"))
        print(f"wrote {args.out}: {ok}/{len(rows)} rows priced", file=sys.stderr)
    if args.json:
        print(json.dumps(rows, indent=2))
    elif not args.out or args.show:
        cols = [
            "isin",
            "currency",
            "notional",
            "clean_price",
            "ytm_pct",
            "market_value",
            "dv01",
            "modified_duration",
            "convexity",
        ]
        if any(r.get("error") for r in rows):
            cols.append("error")
        _print_table(f"Positions priced as of {vd.isoformat()}", rows, cols)


def cmd_policy(args: argparse.Namespace) -> None:
    if args.tool not in TOOL_TIER:
        matches = get_close_matches(args.tool, TOOL_TIER, n=1)
        hint = (
            f"did you mean {matches[0]!r}?"
            if matches
            else f"choose from {', '.join(sorted(TOOL_TIER))}"
        )
        raise ValueError(f"unknown --tool {args.tool!r}; {hint}")
    res = governance.check_policy(
        args.tool,
        args.actor_kind,
        args.role,
        _decimal(args.notional, "--notional") if args.notional is not None else None,
        args.portfolio,
        args.rationale,
    )
    if args.json:
        print(json.dumps(res, indent=2))
        return
    clause = res["clause"] or {}
    _print_kv(
        f"Policy gate dry run: {args.actor_kind} ({args.role or 'no role'}) -> {args.tool}",
        {
            "decision": res["decision"],
            "tier": f"{res['tier']} - {res['tier_meaning']}",
            "reason": clause.get("reason"),
            "rule_text": clause.get("rule_text"),
            "rule_source": clause.get("rule_source"),
            "materiality_usd": res["effective_materiality_usd"],
            "aigf_controls": ", ".join(res["framework_ref"]["controls"]),
            "aigf_risks": ", ".join(res["framework_ref"]["risks_addressed"]),
            "policy_source": res["policy_source"],
        },
    )


def cmd_fix(args: argparse.Namespace) -> None:
    if args.fix_cmd == "validate":
        cfg, _ = governance.policy_config()
        res = fix.validate_new_order(args.message, materiality_usd=cfg.materiality_usd)
    else:
        res = fix.build_new_order(
            args.isin,
            args.side,
            _decimal(args.quantity, "--quantity"),
            _decimal(args.price, "--price") if args.price is not None else None,
            cl_ord_id=args.cl_ord_id,
        )
    print(json.dumps(res, indent=2, ensure_ascii=False))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="bondfoundry-desk",
        description="BondFoundry desk analytics: price, spreads, risk, batch export, policy dry-runs, FIX.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def market_flags(sp: argparse.ArgumentParser) -> None:
        g = sp.add_mutually_exclusive_group()
        g.add_argument("--flat-yield", help="Flat yield in percent, e.g. 4.4")
        g.add_argument(
            "--curves", help="Curve CSV (currency,tenor_years,rate_pct or engine layout)"
        )
        sp.add_argument("--valuation-date", help="YYYY-MM-DD (default: today)")

    def bond_flags(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--coupon", required=True, help="Coupon in percent, e.g. 4.25")
        sp.add_argument("--maturity", required=True, help="YYYY-MM-DD")
        sp.add_argument("--issue", help="Issue / accrual start date (optional)")
        sp.add_argument(
            "--frequency",
            default="semiannual",
            choices=["annual", "semiannual", "quarterly", "monthly"],
        )
        sp.add_argument(
            "--day-count",
            default="ACT/ACT",
            choices=["ACT/ACT", "ACT/360", "ACT/365", "30/360", "30E/360"],
        )
        sp.add_argument("--currency", default="USD")
        sp.add_argument("--isin")
        sp.add_argument("--json", action="store_true")
        market_flags(sp)

    sp = sub.add_parser("price", help="Price + risk one bond")
    bond_flags(sp)
    sp.add_argument("--notional", default="1000000", help="Face amount for DV01 / P&L")
    sp.add_argument("--krd", action="store_true", help="Key-rate durations")
    sp.add_argument("--ladder", action="store_true", help="±10/25/50/100bp parallel ladder")
    sp.add_argument("--quantlib", action="store_true", help="QuantLib cross-check")
    sp.set_defaults(func=cmd_price)

    ss = sub.add_parser("spreads", help="G- and Z-spread in bp, plus I-spread with swaps")
    bond_flags(ss)
    ss.add_argument("--clean-price", required=True, help="Clean price per 100 face")
    ss.add_argument(
        "--swap-curves", type=Path, help="Swap curve CSV in the same layout as --curves"
    )
    ss.set_defaults(func=cmd_spreads)

    sb = sub.add_parser("batch", help="Price + risk a positions file; export CSV/XLSX/Parquet/JSON")
    sb.add_argument("positions", help="CSV / XLSX / Parquet with " + ",".join(_POSITION_COLUMNS))
    sb.add_argument("--out", help="Output path; format from extension (.csv .xlsx .parquet .json)")
    sb.add_argument("--ladder", action="store_true", help="Add ±10/25/50/100bp P&L columns")
    sb.add_argument("--show", action="store_true", help="Also print the table when --out is set")
    sb.add_argument("--json", action="store_true")
    market_flags(sb)
    sb.set_defaults(func=cmd_batch)

    spol = sub.add_parser("policy", help="Dry-run the policy gate")
    spol.add_argument("--tool", required=True)
    spol.add_argument("--actor-kind", required=True, choices=["human", "llm", "engine"])
    spol.add_argument("--role", choices=["viewer", "trader", "manager"])
    spol.add_argument("--notional", help="USD notional")
    spol.add_argument("--portfolio")
    spol.add_argument("--rationale")
    spol.add_argument("--json", action="store_true")
    spol.set_defaults(func=cmd_policy)

    sf = sub.add_parser("fix", help="Build or validate a FIX 4.4 NewOrderSingle")
    fsub = sf.add_subparsers(dest="fix_cmd", required=True)
    fv = fsub.add_parser("validate")
    fv.add_argument("message", help="FIX message, SOH or '|' delimited")
    fb = fsub.add_parser("build")
    fb.add_argument("--isin", required=True)
    fb.add_argument("--side", required=True, choices=["BUY", "SELL"])
    fb.add_argument("--quantity", required=True)
    fb.add_argument("--price")
    fb.add_argument("--cl-ord-id", default="ORD-1")
    sf.set_defaults(func=cmd_fix)
    return p


def main(argv: Sequence[str] | None = None) -> None:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except ValueError as exc:
        message = " ".join(str(exc).splitlines())
    except InvalidOperation:
        message = "invalid decimal value; check the numeric inputs"
    except ImportError as exc:
        # pandas can report missing Parquet engines in a single multiline ImportError.
        if "openpyxl" in str(exc):
            message = "Excel support requires openpyxl"
        elif "pyarrow" in str(exc):
            message = "Parquet support requires pyarrow"
        else:
            raise
        message += "; run uv sync --all-extras --all-packages"
    else:
        return
    parser.exit(2, f"{parser.prog}: error: {message}\n")


if __name__ == "__main__":
    main()
