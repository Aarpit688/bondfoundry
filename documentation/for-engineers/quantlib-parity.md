---
description: QuantLib pricing backend — installation, parity tolerances, and the swap path away from the toy engines.
---

# QuantLib pricing backend

BondFoundry ships two pricing engines side-by-side:

| Backend | When to use | Performance | Coverage |
|---|---|---|---|
| `toy` (default) | CI, demos, FINOS reference implementation tour | very fast (<1ms per bond) | ACT/ACT ISDA, ACT/360, ACT/365, 30/360, 30E/360, per-currency settlement lag and holidays, single-currency |
| `quantlib` | Production deployments with regulatory or accounting use | ~5-15ms per bond | ACT/ACT (ISDA / AFB / ICMA), SIFMA / TARGET2 / JPX / BOE calendars, Brent YTM solver, KRD, callables, FRNs |

For what the default built-in engine computes for settlement, curves, accrued interest, annual yield, and risk, see [Pricing conventions](../concepts/pricing-conventions.md).

Selection is one environment variable:

```bash
export BONDFOUNDRY_PRICING_BACKEND=quantlib
uv sync --extra quantlib   # 50 MB wheel; one-time
```

When QuantLib isn't importable but the env asks for it, the engine
fails loud at startup. There is no silent fallback — adopters who opt
in want to know if the wheel didn't install in their environment.

## What the swap touches

- Day-count conventions per currency / sector (see
  `bondfoundry/pricing_quantlib/conventions.py`)
- Settlement calendars: `SIFMA`, `TARGET2`, `JPX`, `BankOfEngland`, `SIX`
- Zero / par curves built via `ql.ZeroCurve`
- Pricing via `ql.FixedRateBond` + `ql.DiscountingBondEngine`
- DV01 via curve perturbation (1bp parallel)
- KRD via per-tenor curve perturbation
- Nelson-Siegel + parallel + twist shifts (`scenarios.py`)
- FX conversion for cross-currency materiality (`fx.py`)

## Parity tolerances

The [QuantLib-SWIG fixed-rate example](https://github.com/lballabio/QuantLib-SWIG/blob/v1.42.1/Python/examples/bonds.py)
is tested in `packages/bondfoundry_engine/tests/parity/quantlib_examples/`.
Only `price_bond(..., unadjusted_accrual=True)` matches the example's
clean price, dirty price and accrued interest to 1e-6 per 100. This option
keeps contractual accrual dates and uses Modified Following payments.
The unchanged default moves the November 15 coupon boundary to November 17.
Accrued interest is 0.01656732 lower and clean price is 0.01656732 higher
per 100. Dirty price matches. Existing callers do not opt in automatically.

The standard USD engine uses T+1, so the test anchors
its curve one business day before the example's September 18, 2008 settlement.
The desk takes settlement directly. Its unadjusted payment dates, sampled
curve and four-decimal output have separate regression limits of 0.002
for clean and dirty price and 0.00005 for accrued interest, per 100 face.

| Class | Clean | DV01 | KRD | Reference coverage |
|---|---|---|---|---|
| US vanilla treasury | < 1e-6 | < 1e-4 | < 5e-4 | One fixed-rate example with `unadjusted_accrual=True` only. Default misses clean and accrued. |
| EUR sovereign | < 1e-6 | < 1e-4 | < 5e-4 | not yet parity-tested |
| GBP gilt | < 1e-6 | < 1e-4 | < 5e-4 | not yet parity-tested |
| JPY JGB | < 1e-6 | < 1e-4 | < 5e-4 | not yet parity-tested |
| Callable bond | < 1e-5 | < 5e-4 | n/a | not yet parity-tested |
| FRN | < 1e-5 | < 5e-4 | n/a | not yet parity-tested |
| Inflation-linked | < 1e-5 | < 5e-4 | n/a | not yet parity-tested |

DV01 and KRD columns are targets only. The example runs with the engine's
QuantLib extra installed and skips otherwise. Run from the repository root:

```bash
uv sync --all-packages --extra dev --extra quantlib
uv run --frozen pytest packages/bondfoundry_engine/tests/parity
```

## What's *not* in v0.3.0

The QuantLib adapters cover vanilla fixed-rate bonds and their risk
metrics. Callable / putable / FRN / inflation-linked schedule support
is scaffolded but parity-tested only against a small internal example
set. A production deployment validating against the regulator-published
reference bonds is the gate for moving those to "fully parity-tested."

## FINOS AIGF coverage

The pricing backend swap doesn't change the governance surface — the
gate, audit chain, eval batteries, and evidence pack are backend-
agnostic. The QuantLib swap demonstrates the workload is non-trivial
enough to survive contact with regulated bond math, supporting the
claim that the governance plumbing scales beyond a toy demo.
