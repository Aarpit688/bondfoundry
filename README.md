<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="documentation/assets/logo-dark.svg">
    <img src="documentation/assets/logo.svg" width="260" alt="BondFoundry" />
  </picture>
</p>

<h3 align="center">A governed AI analyst for the fixed-income desk.</h3>

<p align="center">
  Bond pricing, risk and trade tools that an AI agent can call, behind a policy gate that decides
  what it may do on its own and records every decision in a tamper-evident audit log.
</p>

<p align="center">
  <a href="https://github.com/esploro-group/bondfoundry/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/esploro-group/bondfoundry/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/esploro-group/bondfoundry"><img alt="OpenSSF Scorecard" src="https://api.scorecard.dev/projects/github.com/esploro-group/bondfoundry/badge"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-14324f.svg"></a>
  <a href="pyproject.toml"><img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-14324f.svg"></a>
  <a href="mcp/README.md"><img alt="MCP server: stdio and streamable HTTP" src="https://img.shields.io/badge/MCP-stdio%20%7C%20HTTP-b79b52.svg"></a>
  <a href="FINOS.md"><img alt="Mapped to FINOS AIGF v2.0" src="https://img.shields.io/badge/FINOS%20AIGF%20v2.0-mapped-b79b52.svg"></a>
  <a href="ROADMAP.md"><img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-b79b52.svg"></a>
</p>

BondFoundry gives an LLM agent the tools a buy-side fixed-income desk uses every day:
price a bond, measure its DV01 and key-rate risk, shock the curve, book a trade, run the
end-of-day report. Every tool call goes through one policy gate. Reads go straight
through. Writes above a portfolio's materiality threshold wait for a human. Destructive
actions need a human manager and a second approver, and an LLM is never allowed to
start them. Each decision is written, with the policy clause that caused it, to an
append-only, hash-chained audit log.

It ships as an **MCP server** (any MCP client), a **CLI** for batch risk and policy dry
runs, a **web workspace** with an approvals queue, and a set of Python packages you can
use on their own.

![Claude Code prices a bond and checks a 25mm trade through the BondFoundry MCP server. The policy gate returns RequireHumanApproval and quotes the materiality rule](documentation/assets/screenshots/claude-code-desk.png)

<sub>A real Claude Code session (`claude -p`) against `bondfoundry-mcp --mode desk`, with
tool results condensed to their key fields. The figures come from BondFoundry's DCF model
on made-up inputs.</sub>

## Quickstart

You need [`uv`](https://docs.astral.sh/uv/getting-started/installation/). No database,
Docker or API key is needed for this part. Install from a clone as below: `pip install
bondfoundry` does not work yet (see [Status](#status)).

```sh
git clone https://github.com/esploro-group/bondfoundry
cd bondfoundry
uv sync

# Price 10mm of a 4.25% 2033 bond at a flat 4.40% yield, with a parallel shift ladder
# Expected output (settle 2024-12-17): clean 99.2451, accrued 0.3757, dirty 99.6208
uv run bondfoundry-desk price --coupon 4.25 --maturity 2033-11-15 --flat-yield 4.40 \
  --notional 10000000 --valuation-date 2024-12-16 --ladder

# Ask the policy gate whether an LLM with the trader role may book a 25mm trade alone
uv run bondfoundry-desk policy --tool create_trade --actor-kind llm --role trader --notional 25000000
```

Without `--valuation-date`, the bond is valued on today's date, so pinning `2024-12-16` keeps the printed prices reproducible (`clean_price` `99.2451`, `accrued_interest` `0.3757`, `dirty_price` `99.6208`).

The `bondfoundry-desk policy` command is a **dry run**: no trade is booked and no approval is queued. At the default `materiality_usd` threshold of `$1,000,000`, `--notional 1000000` returns `Allow`, while `--notional 1000001` (or `25000000`) returns `RequireHumanApproval` citing `policy.yaml#/clauses/MATERIALITY_OVER_THRESHOLD`.

**Optional (requires Claude Code):** give Claude Code the same tools over MCP:

```sh
claude mcp add bondfoundry -- uv run --directory "$PWD" bondfoundry-mcp --mode desk
```

Then ask Claude something like *"Use bondfoundry to give me the key-rate DV01s of 10mm of
the 4.25% 2033s on a 2y 3.90 / 5y 4.00 / 10y 4.45 / 30y 4.90 curve, then check whether an
LLM may book that trade."* Claude Desktop, Cursor, VS Code, HTTP and Docker set-ups are in
[mcp/README.md](mcp/README.md).

### Use it from Claude Code or Codex

Install `bondfoundry-mcp`, add the plugin, and ask your agent to price a bond, review a
credit or check a trade idea. The plugin's three skills (bond quant analyst, credit risk
analyst, MNPI compliance reviewer) make the agent take every number from a BondFoundry tool
and ask the policy gate before any trade.

```sh
uv tool install 'git+https://github.com/esploro-group/bondfoundry#subdirectory=packages/bondfoundry_engine'

# Claude Code
claude plugin marketplace add esploro-group/bondfoundry
claude plugin install bondfoundry@bondfoundry

# OpenAI Codex CLI
codex plugin marketplace add esploro-group/bondfoundry
codex plugin add bondfoundry@bondfoundry
```

Cursor and Gemini CLI set-ups, the `~/.codex/config.toml` block and a worked session are in
[Coding agents](documentation/integrations/agent-harnesses.md).

### The full stack

The governed stack runs Postgres, the engine (REST and MCP), the agent service, the web
workspace and the background workers. It needs Docker and, for the chat, an
`ANTHROPIC_API_KEY`.

```sh
cp .env.example .env
echo "BONDFOUNDRY_SESSION_SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(32))')" >> .env
echo "BONDFOUNDRY_NOTIFICATIONS_KEY=$(openssl rand -base64 32)" >> .env
echo "ANTHROPIC_API_KEY=sk-ant-..." >> .env     # needed for chat only
make demo                                        # docker compose up --build
```

A one-shot `migrate` service applies the migrations and loads an illustrative demo book
(six bonds, USD/EUR/GBP zero curves, five trades in `demo:treasury`). Open
<http://localhost:5173>. The images are built locally; the published GHCR images are not
public yet ([#5](https://github.com/esploro-group/bondfoundry/issues/5)). Compose publishes
Postgres and the governed MCP server on all interfaces
([#8](https://github.com/esploro-group/bondfoundry/issues/8)), so run it on a machine you
trust, and stop anything else using ports 5432, 8000, 8001, 5173 or 9000 first.

![The web workspace's Advanced view: the audit feed shows two POLICY_VIOLATION rows with their rule text next to allowed tool calls, beside the list of governed MCP tools and their tiers](documentation/assets/screenshots/web-audit-and-tools.png)

<sub>The workspace against the governed MCP server with the demo book. The two red rows are
real denials: a trade above the rationale threshold sent without a rationale, and a
`delete_instrument` from a role that may not delete.</sub>

## What you get

| | What it does | Where |
|---|---|---|
| **Policy gate** | One pure function decides Allow, RequireHumanApproval, RequireDualHumanApproval or Deny from the tool's tier (T0 read to T3 destructive), the actor kind (`human`, `llm`, `engine`), the portfolio role and the notional. Every refusal cites a clause from `policy.yaml`. A session ledger adds up notional, so splitting an order does not get round the threshold. | [`bondfoundry_policy`](packages/bondfoundry_policy/) |
| **Audit log** | `audit_events` is append-only (Postgres triggers reject `UPDATE` and `DELETE`) and each tenant's rows form a SHA-256 hash chain, so an edit made directly in the database shows up on verification. | [`audit/chain.py`](packages/bondfoundry_engine/src/bondfoundry/audit/chain.py) |
| **Approvals** | Above-threshold actions return an HMAC-signed approval envelope that the agent cannot forge. T3 actions need two different humans. | [`envelope.py`](packages/bondfoundry_policy/src/bondfoundry_policy/envelope.py) |
| **Fixed-income analytics** | Clean and dirty price, YTM, accrued, DV01, modified duration, convexity, key-rate DV01, parallel / twist / butterfly scenarios, cashflow schedules, five day-count conventions. Decimal arithmetic. Optional QuantLib cross-check. | [`engines/`](packages/bondfoundry_engine/src/bondfoundry/engines/), [`desk/`](packages/bondfoundry_engine/src/bondfoundry/desk/) |
| **MCP servers** | `desk`: 16 stateless, read-only tools, 4 resources, 3 prompts. `governed`: 20 tools over the Postgres book, every call gated and audited. stdio and streamable HTTP. | [`mcp_server/`](packages/bondfoundry_engine/src/bondfoundry/mcp_server/), [mcp/README.md](mcp/README.md) |
| **Agent and workspace** | A Claude-backed analyst service that reaches the engine only over MCP, and a Vue workspace with chat, positions, the audit feed and an approvals queue. | [`bondfoundry_agent`](packages/bondfoundry_agent/), [`web/`](web/) |
| **FIX 4.4** | An acceptor that validates NewOrderSingle messages, and a desk tool that validates and builds them offline. | [`bondfoundry_fix`](packages/bondfoundry_fix/) |
| **Evaluation** | Accuracy, policy, robustness and latency batteries run against a live agent, with a report that maps passing cases to AIGF risks. | [`bondfoundry_eval`](packages/bondfoundry_eval/) |
| **FINOS AIGF v2.0 tooling** | Control mapping, coverage check, cross-framework references, an auditor evidence pack and chain verification. | [`bondfoundry_finos`](packages/bondfoundry_finos/) |

## FINOS AI Governance Framework

BondFoundry maps its controls to the
[FINOS AI Governance Framework v2.0](https://air-governance-framework.finos.org/). Every
governed tool, gate decision and audit row carries a `framework_ref` with the `AIR-*`
risks and mitigations it addresses. Every v2.0 risk and agentic mitigation has a row in
the mapping, and CI fails if one goes missing
(`bondfoundry-finos catalog-coverage --threshold 1.0`). Having a row is not the same as
having a working control. These are the controls that run on governed calls today:

| AIGF v2.0 | BondFoundry primitive |
|---|---|
| AIR-OP-6, AIR-OP-4 | Tier routing and role checks in the policy gate |
| AIR-DET-21 (Tier 3), AIR-RC-22 | Append-only, hash-chained audit log with a verifier |
| AIR-SEC-24, AIR-OP-18 | HMAC-signed approval envelopes, dual approval for T3 |
| AIR-PREV-18 | Least-privilege actors: portfolio roles and LLM-blocked tool lists |
| AIR-OP-14 | Eval batteries with AIGF coverage reporting |

Many other rows cite modules that exist and
are unit-tested but that no server calls yet: the argument-schema check and prompt
firewall (AIR-PREV-19), PII redaction, the credential scrubber, the MCP supply-chain
allowlist, rate limits, model pinning, citations, multi-agent isolation, the agent-side
least-privilege filter and the agent-state hash chain. Wiring them in is tracked in
[#2](https://github.com/esploro-group/bondfoundry/issues/2). Over HTTP the governed
server does not authenticate the caller
([#1](https://github.com/esploro-group/bondfoundry/issues/1)).

The full mapping, generated from code, is in
[`documentation/for-finos/aigf-mapping.md`](documentation/for-finos/aigf-mapping.md). Each
row has a status: wired, partial, not wired or missing.

BondFoundry is an independent project. It is not affiliated with or endorsed by FINOS,
and no mitigation has been submitted to FINOS yet. See [FINOS.md](FINOS.md).

## MCP

```sh
uv run bondfoundry-mcp --mode desk                                        # stdio
uv run bondfoundry-mcp --mode desk --transport streamable-http --port 8765  # http://127.0.0.1:8765/mcp
uv run bondfoundry-mcp --mode governed --port 8001                        # needs DATABASE_URL
```

| Desk tool | |
|---|---|
| `price_bond`, `yield_from_price`, `bond_spreads`, `bond_risk`, `bond_cashflows` | Price, yield, G/I/Z-spreads, DV01 / CS01 / duration / convexity / key-rate DV01, cashflows |
| `bootstrap_curve`, `run_scenario`, `run_shift_ladder`, `interpolate_curve` | Par yields to zeros, discount factors and forwards; curve shocks and interpolation |
| `check_policy`, `list_governed_tools` | Dry-run the policy gate; list the governed tools and their tiers |
| `aigf_lookup`, `verify_audit_chain` | Look up an `AIR-*` id; verify an exported audit chain |
| `validate_fix_order`, `build_fix_order` | FIX 4.4 NewOrderSingle checks |

The governed server's 20 tools, by tier, are in
[`documentation/reference/mcp-tools.md`](documentation/reference/mcp-tools.md). Its HTTP
transport takes the caller's identity from `X-Actor-Id` and `X-Tenant-Id` headers and does
not authenticate them, so keep it on a private network behind the agent service or an
authenticating proxy (see [SECURITY.md](SECURITY.md)). The registry entry
`io.github.esploro-group/bondfoundry` is in [`mcp/server.json`](mcp/server.json).

## Integrations

Each one has a working example and runs in CI through
[`scripts/smoke/integrations.sh`](scripts/smoke/integrations.sh), with no API keys.

| Integration | Example |
|---|---|
| Claude Code and Codex plugin (skills + MCP) | [Coding agents](documentation/integrations/agent-harnesses.md) |
| Claude Code, Claude Desktop, Cursor, VS Code | [mcp/README.md](mcp/README.md) |
| OpenAI Agents SDK | [`examples/integrations/openai_agents/desk_agent.py`](examples/integrations/openai_agents/desk_agent.py) |
| LangChain / LangGraph | [`examples/integrations/langchain/desk_tools.py`](examples/integrations/langchain/desk_tools.py) |
| Jupyter | [`examples/notebooks/desk_quickstart.ipynb`](examples/notebooks/desk_quickstart.ipynb) |
| CSV, Excel, Parquet | `bondfoundry-desk batch positions.csv --curves curves.csv --out risk.xlsx` (Excel and Parquet need `uv sync --all-extras --all-packages`) |

```sh
uv run --with openai-agents python examples/integrations/openai_agents/desk_agent.py --smoke
uv run --with langchain-mcp-adapters python examples/integrations/langchain/desk_tools.py --smoke
uv run bondfoundry-desk batch examples/desk/positions.csv --curves examples/data/demo_curves.csv \
  --valuation-date 2024-12-16 --ladder --out risk.csv
```

Market-data adapters (ECB, static CSV, Bloomberg, Refinitiv), SSO, Slack and Teams are
documented under [integrations](https://docs.esploro.group/bondfoundry/integrations/overview/).
The Bloomberg and Refinitiv adapters need your own vendor access and have not been tested
against live feeds.

## Architecture

```mermaid
flowchart LR
    subgraph clients[Clients]
        web[Web workspace<br/>Vue, :5173]
        mcpc[MCP clients<br/>Claude Code, Cursor, ...]
        oms[OMS<br/>FIX 4.4]
    end
    agent[Agent service<br/>Claude, :9000]
    subgraph engine[Engine]
        gmcp[Governed MCP<br/>:8001]
        rest[REST API<br/>:8000]
        gate{{Policy gate<br/>pure function}}
        analytics[Pricing, risk,<br/>curves]
    end
    desk[Desk MCP<br/>stateless]
    fixa[FIX acceptor<br/>:9876]
    pg[(Postgres<br/>book of record)]
    audit[(audit_events<br/>append-only, hash-chained)]
    workers[fastworker<br/>EOD, curve ingest]

    web --> agent -->|MCP over HTTP<br/>X-Actor-Id, X-Tenant-Id| gmcp
    mcpc --> desk
    mcpc -.->|HTTP| gmcp
    oms --> fixa
    gmcp --> gate --> analytics --> pg
    gate --> audit
    rest --> pg
    gmcp --> workers --> pg
    desk --> analytics
```

The agent has no Python imports from the engine; everything goes through MCP. The desk
server reuses the engine's analytics and the same policy function, without a database.

## Configuration

Settings are `BONDFOUNDRY_*` environment variables; [`.env.example`](.env.example) lists
them all. The ones you are most likely to change:

| Variable | Default | |
|---|---|---|
| `BONDFOUNDRY_ENV` | `dev` | `dev` allows the demo-actor fallback. Use `prod` anywhere real. |
| `BONDFOUNDRY_AUTH_BACKEND` | `header-trust` | `oidc` to have the agent verify tokens itself. |
| `BONDFOUNDRY_SESSION_SECRET` | none | Required. Rotating it signs everyone out. |
| `BONDFOUNDRY_POLICY_FILE` | `config/policy.yaml` | Tiers, clauses, thresholds and per-portfolio overrides. |
| `BONDFOUNDRY_MATERIALITY_USD` | `1000000` | Global T2 threshold, overridable per portfolio. |
| `BONDFOUNDRY_REQUIRE_RATIONALE_USD` | `250000` | Notional above which a human must give a rationale. |
| `DATABASE_URL` | local Postgres | `postgresql+asyncpg://...` |
| `ANTHROPIC_API_KEY` | none | Needed for the agent's chat and for evals. |

## Status

BondFoundry is alpha software. What that means today:

| Area | State |
|---|---|
| Policy gate, approval envelopes, session ledger | Works; unit-tested |
| Hash-chained audit log on Postgres | Works; tested against the append-only triggers |
| Desk MCP server, CLI, integrations | Works; tested in CI, including a real stdio session |
| Governed MCP server, agent, web workspace | Works with the demo book; chat needs an Anthropic key |
| QuantLib pricing | Optional cross-check for vanilla fixed-rate bonds |
| FIX acceptor to engine | Orders are booked through the governed `create_trade` tool over MCP, and anything the router cannot confirm is rejected. Above-materiality orders get `PendingNew`, join the agent's approval queue and get their final `ExecutionReport` once a human decides. Tested against the governed server and agent service in-process. The final report goes only to the FIX connection that sent the order. |
| Bloomberg / Refinitiv curves, Slack / Teams | Code present; not verified against live services |
| PyPI packages | `bondfoundry` and `bondfoundry-finos` 0.3.0 are on PyPI but do not install, because the packages they depend on were never uploaded ([#4](https://github.com/esploro-group/bondfoundry/issues/4)). Install from a clone with `uv sync`. |
| Container images | Build them locally (`make demo` or `docker build -f Dockerfile.mcp .`). The GHCR images are not public yet ([#5](https://github.com/esploro-group/bondfoundry/issues/5)). |
| FINOS AIGF controls | Policy gate, approvals and the audit chain run on every governed call. Several mapped modules are not wired in yet ([#2](https://github.com/esploro-group/bondfoundry/issues/2)). |

The analytics are for analysis and testing. They are not a validated pricing library and
nothing here is investment advice. See [ROADMAP.md](ROADMAP.md).

## Roadmap

Next is [0.4: a governed stack you can trust](https://github.com/esploro-group/bondfoundry/milestone/1)
(authentication, tenant scoping, wiring the mapped controls, a working install), then
[0.5: curves, spreads and limits a desk can check](https://github.com/esploro-group/bondfoundry/milestone/2)
(curve construction, spread analytics, investment guideline checks, policy replay), and
[later](https://github.com/esploro-group/bondfoundry/milestone/3) callables, FRNs, linkers and
Kubernetes. [ROADMAP.md](ROADMAP.md) has the detail and the
[board](https://github.com/orgs/esploro-group/projects/1) has every open issue. Issues labelled
[`roadmap`](https://github.com/esploro-group/bondfoundry/issues?q=is%3Aissue+is%3Aopen+label%3Aroadmap)
are larger pieces that are good to own end to end.

## Documentation

<https://docs.esploro.group/bondfoundry/>, built from [`documentation/`](documentation/)
(`uv run --group docs mkdocs serve`).

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and the checks CI runs. Report security
issues privately as described in [SECURITY.md](SECURITY.md) (hello@esploro.group), not in
a public issue. Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Further reading

[*Governed by Design*](https://github.com/esploro-group/governed-by-design) is an open book series from Esploro Group Press on building compliant AI agents in financial services. These chapters discuss the problems this project addresses:

- *Governance & Risk*, Chapter 9: [Control Framework for AI Agents](https://esploro-group.github.io/governed-by-design/governance/gov-9/)

The book's [tools page](https://esploro-group.github.io/governed-by-design/tools/) lists this project next to open-source alternatives.

<!-- contributors:start -->
## Contributors

Thank you to everyone who has contributed:

<a href="https://github.com/techkayacodes" title="techkayacodes"><img src="https://github.com/techkayacodes.png?size=96" width="48" height="48" alt="techkayacodes"></a> <a href="https://github.com/exitliqllm" title="exitliqllm"><img src="https://github.com/exitliqllm.png?size=96" width="48" height="48" alt="exitliqllm"></a> <a href="https://github.com/hunkyukang" title="hunkyukang"><img src="https://github.com/hunkyukang.png?size=96" width="48" height="48" alt="hunkyukang"></a> <a href="https://github.com/Wareeday" title="Wareeday"><img src="https://github.com/Wareeday.png?size=96" width="48" height="48" alt="Wareeday"></a> <a href="https://github.com/ShashankS1011" title="ShashankS1011"><img src="https://github.com/ShashankS1011.png?size=96" width="48" height="48" alt="ShashankS1011"></a> <a href="https://github.com/Aaryanvyas" title="Aaryanvyas"><img src="https://github.com/Aaryanvyas.png?size=96" width="48" height="48" alt="Aaryanvyas"></a> <a href="https://github.com/suirindo" title="suirindo"><img src="https://github.com/suirindo.png?size=96" width="48" height="48" alt="suirindo"></a> <a href="https://github.com/Dani-Google" title="Dani-Google"><img src="https://github.com/Dani-Google.png?size=96" width="48" height="48" alt="Dani-Google"></a> <a href="https://github.com/Disha-01-alt" title="Disha-01-alt"><img src="https://github.com/Disha-01-alt.png?size=96" width="48" height="48" alt="Disha-01-alt"></a><a href="https://github.com/kuldeep811p" title="kuldeep811p"><img src="https://github.com/kuldeep811p.png?size=96" width="48" height="48" alt="kuldeep811p"></a><a href="https://github.com/t3hj" title="t3hj"><img src="https://github.com/t3hj.png?size=96" width="48" height="48" alt="t3hj"></a><a href="https://github.com/DEMONCODEX" title="DEMONCODEX"><img src="https://github.com/DEMONCODEX.png?size=96" width="48" height="48" alt="DEMONCODEX"></a><a href="https://github.com/nosmile99" title="nosmile99"><img src="https://github.com/nosmile99.png?size=96" width="48" height="48" alt="nosmile99"></a><a href="https://github.com/DYNOSuprovo" title="DYNOSuprovo"><img src="https://github.com/DYNOSuprovo.png?size=96" width="48" height="48" alt="DYNOSuprovo"></a><a href="https://github.com/yonyonyong-web" title="yonyonyong-web"><img src="https://github.com/yonyonyong-web.png?size=96" width="48" height="48" alt="yonyonyong-web"></a><a href="https://github.com/Yurii201811" title="Yurii201811"><img src="https://github.com/Yurii201811.png?size=96" width="48" height="48" alt="Yurii201811"></a><a href="https://github.com/guestgituser67" title="guestgituser67"><img src="https://github.com/guestgituser67.png?size=96" width="48" height="48" alt="guestgituser67"></a><a href="https://github.com/shishir-katakam" title="shishir-katakam"><img src="https://github.com/shishir-katakam.png?size=96" width="48" height="48" alt="shishir-katakam"></a><a href="https://github.com/shubhansh13" title="shubhansh13"><img src="https://github.com/shubhansh13.png?size=96" width="48" height="48" alt="shubhansh13"></a><a href="https://github.com/Krshs90" title="Krshs90"><img src="https://github.com/Krshs90.png?size=96" width="48" height="48" alt="Krshs90"></a><a href="https://github.com/Kamalesh-007-coder" title="Kamalesh-007-coder"><img src="https://github.com/Kamalesh-007-coder.png?size=96" width="48" height="48" alt="Kamalesh-007-coder"></a><a href="https://github.com/Amidotcom99" title="Amidotcom99"><img src="https://github.com/Amidotcom99.png?size=96" width="48" height="48" alt="Amidotcom99"></a><a href="https://github.com/olaf6630" title="olaf6630"><img src="https://github.com/olaf6630.png?size=96" width="48" height="48" alt="olaf6630"></a><a href="https://github.com/codewithshreyasshetty" title="codewithshreyasshetty"><img src="https://github.com/codewithshreyasshetty.png?size=96" width="48" height="48" alt="codewithshreyasshetty"></a><a href="https://github.com/ds0008" title="ds0008"><img src="https://github.com/ds0008.png?size=96" width="48" height="48" alt="ds0008"></a><a href="https://github.com/dantebo3010" title="dantebo3010"><img src="https://github.com/dantebo3010.png?size=96" width="48" height="48" alt="dantebo3010"></a><a href="https://github.com/2k5shubham" title="2k5shubham"><img src="https://github.com/2k5shubham.png?size=96" width="48" height="48" alt="2k5shubham"></a><a href="https://github.com/jishnu1202" title="jishnu1202"><img src="https://github.com/jishnu1202.png?size=96" width="48" height="48" alt="jishnu1202"></a><a href="https://github.com/ayushi-wq" title="ayushi-wq"><img src="https://github.com/ayushi-wq.png?size=96" width="48" height="48" alt="ayushi-wq"></a><a href="https://github.com/Song-d-s" title="Song-d-s"><img src="https://github.com/Song-d-s.png?size=96" width="48" height="48" alt="Song-d-s"></a><a href="https://github.com/Aarpit688" title="Aarpit688"><img src="https://github.com/Aarpit688.png?size=96" width="48" height="48" alt="Aarpit688"></a><a href="https://github.com/adityakarchi2117" title="adityakarchi2117"><img src="https://github.com/adityakarchi2117.png?size=96" width="48" height="48" alt="adityakarchi2117"></a><a href="https://github.com/saisindhuja-code" title="saisindhuja-code"><img src="https://github.com/saisindhuja-code.png?size=96" width="48" height="48" alt="saisindhuja-code"></a> <a href="https://github.com/likhith4444" title="likhith4444"><img src="https://github.com/likhith4444.png?size=96" width="48" height="48" alt="likhith4444"></a><a href="https://github.com/zigma51" title="zigma51"><img src="https://github.com/zigma51.png?size=96" width="48" height="48" alt="zigma51"></a><a href="https://github.com/paridagourav-sys" title="paridagourav-sys"><img src="https://github.com/paridagourav-sys.png?size=96" width="48" height="48" alt="paridagourav-sys"></a><a href="https://github.com/JoseFernandoMunguiaZertuche" title="JoseFernandoMunguiaZertuche"><img src="https://github.com/JoseFernandoMunguiaZertuche.png?size=96" width="48" height="48" alt="JoseFernandoMunguiaZertuche"></a><a href="https://github.com/sunny-chokshi" title="sunny-chokshi"><img src="https://github.com/sunny-chokshi.png?size=96" width="48" height="48" alt="sunny-chokshi"></a><a href="https://github.com/Alexander683" title="Alexander683"><img src="https://github.com/Alexander683.png?size=96" width="48" height="48" alt="Alexander683"></a><a href="https://github.com/HaseebUllahButt" title="HaseebUllahButt"><img src="https://github.com/HaseebUllahButt.png?size=96" width="48" height="48" alt="HaseebUllahButt"></a><a href="https://github.com/humoge7502" title="humoge7502"><img src="https://github.com/humoge7502.png?size=96" width="48" height="48" alt="humoge7502"></a><a href="https://github.com/vishal-chavhan-1" title="vishal-chavhan-1"><img src="https://github.com/vishal-chavhan-1.png?size=96" width="48" height="48" alt="vishal-chavhan-1"></a><a href="https://github.com/sarthakshetty94" title="sarthakshetty94"><img src="https://github.com/sarthakshetty94.png?size=96" width="48" height="48" alt="sarthakshetty94"></a><a href="https://github.com/faizmd26" title="faizmd26"><img src="https://github.com/faizmd26.png?size=96" width="48" height="48" alt="faizmd26"></a><a href="https://github.com/b-Sakthi" title="b-Sakthi"><img src="https://github.com/b-Sakthi.png?size=96" width="48" height="48" alt="b-Sakthi"></a><a href="https://github.com/zeyadsleem" title="zeyadsleem"><img src="https://github.com/zeyadsleem.png?size=96" width="48" height="48" alt="zeyadsleem"></a><a href="https://github.com/arry043" title="arry043"><img src="https://github.com/arry043.png?size=96" width="48" height="48" alt="arry043"></a><a href="https://github.com/flaviomartil" title="flaviomartil"><img src="https://github.com/flaviomartil.png?size=96" width="48" height="48" alt="flaviomartil"></a><a href="https://github.com/Mehul-bisht-0" title="Mehul-bisht-0"><img src="https://github.com/Mehul-bisht-0.png?size=96" width="48" height="48" alt="Mehul-bisht-0"></a><a href="https://github.com/j-w-i" title="j-w-i"><img src="https://github.com/j-w-i.png?size=96" width="48" height="48" alt="j-w-i"></a><a href="https://github.com/ayishing" title="ayishing"><img src="https://github.com/ayishing.png?size=96" width="48" height="48" alt="ayishing"></a><a href="https://github.com/JayadityaVetsa" title="JayadityaVetsa"><img src="https://github.com/JayadityaVetsa.png?size=96" width="48" height="48" alt="JayadityaVetsa"></a>

Want to join them? Pick a [good first issue](https://github.com/esploro-group/bondfoundry/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22+no%3Aassignee), comment to claim it, and see [CONTRIBUTING.md](CONTRIBUTING.md).
Your merged work also counts toward **[Esploro talent](https://github.com/esploro-group/talent)**, the hub where organisations find and hire people who have shipped esploro-group projects.
<!-- contributors:end -->

## License

[MIT](LICENSE).

## Part of Esploro

BondFoundry is built by [Esploro](https://www.esploro.group), which does evidence-first
investment research and open-sources the tools it builds to do it.

| Project | What it does |
|---|---|
| [sigc](https://github.com/esploro-group/sigc) | The quant's compiler: write an alpha idea in a small signal language, then backtest it and run it in production on the same Rust runtime. |
| [closegate](https://github.com/esploro-group/closegate) | The policy chokepoint for finance AI agents: policy-as-code, segregation of duties, human-in-the-loop approval and a tamper-evident audit log. MCP server included. |
