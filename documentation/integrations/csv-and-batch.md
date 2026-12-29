---
description: Batch ingestion via CSV — trades, curves, instrument master.
---

# CSV and batch

For batch loads:

- **Trades.** `upload_trades_csv` (T2; HITL above aggregate materiality). Send rows as JSON to the MCP tool — the agent can construct the call from a description, or you POST directly via `/mcp/call`.
- **Curves.** Drop a CSV in `data/curves/<ccy>-<date>.csv` (configurable path). The `ingest_curve` tool with `source="csv"` picks it up.
- **Instruments.** Bulk insert via `bondfoundry-engine` REST `/api/v1/instruments` or seed script for initial setup.

Aggregate notional matters: the gate's materiality check uses the sum, not the per-row max, so a 1000-row batch over $10M total routes to HITL even if each row is small.

## Desk batch risk

The `bondfoundry-desk batch` command prices and calculates risk (clean/dirty price, accrued interest, YTM, market value, DV01, modified duration, convexity, and optional ±10/25/50/100bp shift ladders) for a book of fixed-rate or zero-coupon bonds directly from a local file:

```bash
uv run bondfoundry-desk batch examples/desk/positions.csv \
  --curves examples/data/demo_curves.csv \
  --valuation-date 2024-12-16 --ladder --show
```

### Installing Excel and Parquet support

CSV and JSON output work out of the box. Reading or writing `.xlsx` spreadsheets or `.parquet` files requires the engine's `export` extra (`openpyxl` and `pyarrow`). Sync workspace extras before exporting to Excel or Parquet (`--all-extras` alone does not include workspace package extras):

```bash
uv sync --all-extras --all-packages
```

To export the same run to an Excel workbook (`risk` and `about` sheets):

```bash
uv run bondfoundry-desk batch examples/desk/positions.csv \
  --curves examples/data/demo_curves.csv \
  --valuation-date 2024-12-16 --ladder --out /tmp/risk.xlsx
```

### Positions file columns

Input positions may be `.csv`, `.xlsx`, or `.parquet`. For legacy `.xls` spreadsheets, save the file as `.xlsx` or `.csv` before running the batch command.

| Column | Required | Default | Description & accepted values | Example |
|---|---|---|---|---|
| `isin` | No | — | Optional identifier echoed in output rows | `US912828XH49` |
| `coupon_pct` | **Yes** | — | Annual coupon rate in percent (`0`–`100`; use `0` for zero-coupon) | `3.125` |
| `maturity_date` | **Yes** | — | Final maturity date (`YYYY-MM-DD`, must be after the valuation date) | `2030-09-15` |
| `issue_date` | No | Last regular coupon date on or before valuation date | Accrual start date (`YYYY-MM-DD`, must be before `maturity_date`) | `2020-09-15` |
| `frequency` | No | `semiannual` | `annual`, `semiannual`, `quarterly`, `monthly` | `annual` |
| `day_count` | No | `ACT/ACT` | `ACT/ACT`, `ACT/360`, `ACT/365`, `30/360`, `30E/360` | `30E/360` |
| `currency` | No | `USD` | 3-letter ISO 4217 code (must exist in the curve file or use `--flat-yield`) | `EUR` |
| `face_value` | No | `100` | Face value per bond (`> 0`; price quotes are per 100) | `100` |
| `notional` | No | `1000000` | Position face amount used for market value, DV01, and shift-ladder P&L | `2500000` |

### Curve file layouts

Pass `--curves <path>` (mutually exclusive with `--flat-yield <pct>`). Two CSV header layouts are accepted:

1. **Desk layout (`currency,tenor_years,rate_pct`)** — `rate_pct` is in percent (`4.25` = 4.25%). `currency` is optional and defaults to `USD`:

| Column | Required | Default | Description | Example |
|---|---|---|---|---|
| `currency` | No | `USD` | 3-letter ISO 4217 currency code | `USD` |
| `tenor_years` | **Yes** | — | Curve tenor in years (`0.25` = 3M, `10` = 10Y) | `5` |
| `rate_pct` | **Yes** | — | Zero/par rate in percent | `4.25` |

2. **Engine layout (`date,currency,term,rate[,maturity_date]`)** — `rate` is a decimal (`0.0425` = 4.25%), as in [`examples/data/demo_curves.csv`](https://github.com/esploro-group/bondfoundry/blob/main/examples/data/demo_curves.csv). For each currency, the latest `date` on or before `--valuation-date` is selected (exits if no curve row exists on or before that date):

| Column | Required | Description | Example |
|---|---|---|---|
| `date` | **Yes** | Curve observation date (`YYYY-MM-DD`) | `2024-12-16` |
| `currency` | **Yes** | 3-letter ISO 4217 currency code | `EUR` |
| `term` | **Yes** | Tenor in years | `2` |
| `rate` | **Yes** | Rate as a decimal (`0.0355` = 3.55%) | `0.0355` |
| `maturity_date` | No | Optional maturity date metadata column (ignored by loader) | `2026-12-16` |

### Valuation date and per-row error handling

- **Default valuation date**: `--valuation-date` defaults to **today**. Running against historical fixtures without pinning `--valuation-date` will flag any already-matured bonds (for example, `examples/desk/positions.csv` contains 2025 and early-2026 maturities that return `ValueError: maturity_date must be after the valuation date` unless you pass `--valuation-date 2024-12-16` or earlier).
- **Per-row isolation**: An invalid or matured row never aborts the rest of the batch. Failed rows populate an `error` column (`<ExceptionType>: <message>`) while valid rows still receive full price and risk metrics.
