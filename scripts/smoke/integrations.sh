#!/usr/bin/env bash
# Smoke-test every documented integration without API keys or a database.
#   bash scripts/smoke/integrations.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT

step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

step "bondfoundry-mcp entry point"
uv run bondfoundry-mcp --version

step "bondfoundry-desk price / spreads / policy / fix"
uv run bondfoundry-desk price --coupon 4.25 --maturity 2033-11-15 --flat-yield 4.40 \
  --valuation-date 2025-06-02 --notional 10000000 --json | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["price"]["ytm_pct"]=="4.4000", d'
uv run bondfoundry-desk spreads --coupon 4.25 --maturity 2033-11-15 --clean-price 98.50 \
  --curves examples/data/demo_curves.csv --valuation-date 2024-12-17 --json \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); assert (d["g_spread_bp"],d["z_spread_bp"])==("31.7684","30.4517"), d'
uv run bondfoundry-desk policy --tool create_trade --actor-kind llm --role trader --notional 25000000 --json \
  | python3 -c 'import json,sys; assert json.load(sys.stdin)["decision"]=="RequireHumanApproval"'
msg="$(uv run bondfoundry-desk fix build --isin US91282CJL55 --side BUY --quantity 5000000 --price 99.5 \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["fix"])')"
uv run bondfoundry-desk fix validate "$msg" | python3 -c 'import json,sys; assert json.load(sys.stdin)["valid"]'

step "bondfoundry-desk batch -> CSV / XLSX / Parquet"
for ext in csv xlsx parquet; do
  uv run bondfoundry-desk batch examples/desk/positions.csv --curves examples/data/demo_curves.csv \
    --valuation-date 2024-12-16 --ladder --out "$out/risk.$ext"
done
uv run python -c "import pandas as pd,sys; d=sys.argv[1]; [print(e, pd.read_parquet(d+'/risk.parquet').shape if e=='parquet' else pd.read_excel(d+'/risk.xlsx').shape if e=='xlsx' else pd.read_csv(d+'/risk.csv').shape) for e in ('csv','xlsx','parquet')]" "$out"

step "DV01 hedge example"
uv run python examples/desk/hedge_dv01.py | tee "$out/hedge_dv01.txt" \
  | grep -Eq "Net parallel DV01: -?0\.[0-9]{2} USD/bp"

step "OpenAI Agents SDK (MCPServerStdio)"
uv run --with openai-agents python examples/integrations/openai_agents/desk_agent.py --smoke

step "LangChain (langchain-mcp-adapters)"
uv run --with langchain-mcp-adapters python examples/integrations/langchain/desk_tools.py --smoke

step "Notebooks execute"
uv run --with nbconvert --with ipykernel --with matplotlib jupyter nbconvert --to notebook --execute \
  --output-dir "$out" examples/notebooks/desk_quickstart.ipynb examples/notebooks/pricing_and_risk.ipynb \
  examples/notebooks/curve_analytics.ipynb
rm -f desk_risk.xlsx examples/notebooks/desk_risk.xlsx

step "all integration smokes passed"
