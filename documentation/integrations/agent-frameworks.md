---
description: Use BondFoundry from the OpenAI Agents SDK, LangChain, Jupyter and spreadsheets.
---

# Agent frameworks, notebooks and exports

Each integration below has a runnable example in the repository and is exercised by
`bash scripts/smoke/integrations.sh`, which needs no API keys or database and runs in CI.

| Integration | Example | Smoke check |
|---|---|---|
| OpenAI Agents SDK (`MCPServerStdio`) | [`examples/integrations/openai_agents/desk_agent.py`](https://github.com/esploro-group/bondfoundry/blob/main/examples/integrations/openai_agents/desk_agent.py) | `--smoke` lists the tools and calls two |
| LangChain / LangGraph (`langchain-mcp-adapters`) | [`examples/integrations/langchain/desk_tools.py`](https://github.com/esploro-group/bondfoundry/blob/main/examples/integrations/langchain/desk_tools.py) | `--smoke` invokes the tools as LangChain `BaseTool`s |
| Jupyter | [`examples/notebooks/desk_quickstart.ipynb`](https://github.com/esploro-group/bondfoundry/blob/main/examples/notebooks/desk_quickstart.ipynb) | executed with `nbconvert` |
| CSV, Excel, Parquet | `bondfoundry-desk batch` | CSV / XLSX / Parquet round trip |

## OpenAI Agents SDK

```sh
uv run --with openai-agents python examples/integrations/openai_agents/desk_agent.py --smoke
OPENAI_API_KEY=... uv run --with openai-agents \
  python examples/integrations/openai_agents/desk_agent.py
```

## LangChain / LangGraph

```sh
uv run --with langchain-mcp-adapters python examples/integrations/langchain/desk_tools.py --smoke
ANTHROPIC_API_KEY=... uv run --with langchain-mcp-adapters --with langgraph \
  --with langchain-anthropic python examples/integrations/langchain/desk_tools.py
```

Both examples start `bondfoundry-mcp --mode desk` over stdio in the repository's own
environment, so the framework's dependencies never mix with the server's.

## Batch risk to a spreadsheet

`bondfoundry-desk batch` prices and risks a positions file and writes the result in the
format given by the output extension. Excel and Parquet need the engine's `export` extra, which
`uv sync --all-extras --all-packages` installs (`--all-extras` alone does not).

```sh
uv run bondfoundry-desk batch examples/desk/positions.csv \
  --curves examples/data/demo_curves.csv --valuation-date 2024-12-16 \
  --ladder --out risk.xlsx
```

The positions file has the columns `isin, coupon_pct, maturity_date, issue_date,
frequency, day_count, currency, face_value, notional`. Curves are either
`currency,tenor_years,rate_pct` or the engine layout `date,currency,term,rate`.

![bondfoundry-desk price with a parallel shift ladder](../assets/screenshots/cli-price-risk.png)

## DV01 hedge example

[`examples/desk/hedge_dv01.py`](https://github.com/esploro-group/bondfoundry/blob/main/examples/desk/hedge_dv01.py) sizes a DV01-neutral hedge for a bond position and prints the key-rate DV01 left over after the hedge.

## Policy gate from the command line

```sh
uv run bondfoundry-desk policy --tool create_trade --actor-kind llm --role trader --notional 25000000
```

The output gives the decision, the tier, the rule text with its source in `policy.yaml`,
and the FINOS AIGF controls and risks mapped to the tool.

![bondfoundry-desk policy dry runs](../assets/screenshots/cli-policy-gate.png)

## FIX 4.4

```sh
uv run bondfoundry-desk fix build --isin US91282CJL55 --side BUY --quantity 5000000 --price 99.5
uv run bondfoundry-desk fix validate '8=FIX.4.4|35=D|...'
```

`fix validate` accepts SOH, `|` or `^` delimiters and shows the notional the gateway
would pass to the policy gate. If the message contains non-ASCII characters, the rejection
names the first one and gives its position, counting from zero in the original input.
See [OMS: FIX](oms-fix.md) for the acceptor itself.
