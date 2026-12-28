---
description: Use BondFoundry from Claude Code, Codex, Cursor and Gemini CLI - the plugin, its skills and the desk MCP server over stdio.
---

# Coding agents (Claude Code, Codex, Cursor, Gemini CLI)

Install `bondfoundry-mcp` once, add the plugin to your coding agent, and ask it to price a
bond, review a credit or check a trade idea. The plugin's skills make the agent take every
number from a BondFoundry tool, say what model and inputs the number rests on, and ask the
policy gate before any trade.

## What you get

| Harness | What you get | Setup |
|---|---|---|
| Claude Code | Desk MCP server, three skills, `/bondfoundry:doctor` | [Plugin](#claude-code) |
| OpenAI Codex CLI | Desk MCP server and the same skills | [Plugin or `config.toml`](#codex) |
| Cursor | Desk MCP server | [`.cursor/mcp.json`](#cursor) |
| Gemini CLI | Desk MCP server | [`gemini mcp add`](#gemini-cli) |

The MCP server is `bondfoundry-mcp --mode desk` over stdio: 16 read-only, stateless tools
(pricing, yield, spreads, DV01, CS01, key-rate DV01, batch book risk, scenarios, policy-gate dry
runs, FINOS AIGF lookups, audit-chain checks, FIX validation), 4 resources and 3 prompts. It needs no
database or API key and books, stores or sends nothing. The tools are listed in
[MCP clients](mcp-clients.md).

| Skill | Use it to |
|---|---|
| `bond-quant-analyst` | Price a bond, measure DV01, duration, convexity and key-rate DV01, run curve shocks, and dry-run the policy gate before a trade |
| `credit-risk-analyst` | Get G-, Z- and I-spreads and CS01, run a spread-widening scenario, total issuer exposure, and make a concern / no concern / escalate call |
| `mnpi-compliance-reviewer` | Screen a trade idea, rationale or document for material non-public information, and stop if it is suspected |

The agent picks a skill when your request matches it; you do not have to name it. Each skill
follows the same rules: governed tools first, no number that a tool did not return, the
inputs and model behind every figure, and the gate's `rule_text` quoted verbatim when it
does not allow an action. The same three roles drive the BondFoundry agent service, and its
role prompts share those rules with the skills (`make skills-sync` keeps them in step).

The plugin also includes an optional **`bondfoundry-governed`** entry (`--mode governed --transport stdio`
for the Postgres book, enforced policy gate and hash-chained audit log). It stays inactive unless
both `DATABASE_URL` and `BONDFOUNDRY_ACTOR_ID` are set, and otherwise fails fast naming what is
missing while `bondfoundry` (desk mode) keeps running. See
[Governed MCP server](#governed-mcp-server) below, or
[`mcp/README.md`](https://github.com/esploro-group/bondfoundry/blob/main/mcp/README.md#streamable-http)
for the standalone HTTP setup (note: its HTTP transport trusts `X-Actor-Id` and `X-Tenant-Id`
without a bearer token, so keep it on loopback until
[#1](https://github.com/esploro-group/bondfoundry/issues/1) is fixed).

## Install BondFoundry

The plugin runs the `bondfoundry-mcp` on your `PATH`; it does not download anything.
BondFoundry is not on PyPI or any package registry
([#4](https://github.com/esploro-group/bondfoundry/issues/4)), so install the engine
package from GitHub with [`uv`](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uv tool install 'git+https://github.com/esploro-group/bondfoundry#subdirectory=packages/bondfoundry_engine'
bondfoundry-mcp --version
```

This needs Python 3.12 or later (uv fetches one if needed) and puts `bondfoundry-mcp` and
`bondfoundry-desk` in `~/.local/bin`. To update, run `uv tool upgrade bondfoundry-engine`.

From a clone instead, which uses the locked dependency versions:

```sh
git clone https://github.com/esploro-group/bondfoundry
cd bondfoundry && uv sync
uv run bondfoundry-mcp --version
```

and point the plugin at it with
`export BONDFOUNDRY_MCP_BIN="$PWD/.venv/bin/bondfoundry-mcp"` before you start your agent.

`check_policy` reads `config/policy.yaml` from the directory the server starts in, or the
file in `BONDFOUNDRY_POLICY_FILE`. Without either it uses the built-in defaults (a
1,000,000 USD materiality threshold) and says so in `policy_source`.

If `bondfoundry-mcp` is missing, the plugin's MCP server stops with a message that says how
to install it.

## Claude Code

From your shell:

```sh
claude plugin marketplace add esploro-group/bondfoundry
claude plugin install bondfoundry@bondfoundry
```

or inside a session:

```text
/plugin marketplace add esploro-group/bondfoundry
/plugin install bondfoundry@bondfoundry
```

The marketplace is this repository (`.claude-plugin/marketplace.json`); nothing is fetched
from anywhere else. Start a new session and run `/bondfoundry:doctor` to check the setup.

| Component | Name | Use |
|---|---|---|
| MCP server | `bondfoundry` | `bondfoundry-mcp --mode desk --transport stdio` (always available) |
| MCP server (optional) | `bondfoundry-governed` | `bondfoundry-mcp --mode governed --transport stdio` (when `DATABASE_URL` and `BONDFOUNDRY_ACTOR_ID` are set) |
| Skill | `bondfoundry:bond-quant-analyst` | Price and risk, pre-trade gate check |
| Skill | `bondfoundry:credit-risk-analyst` | Spreads, CS01, widening scenarios, concentration |
| Skill | `bondfoundry:mnpi-compliance-reviewer` | MNPI screen |
| Command | `/bondfoundry:doctor` | Check `bondfoundry-mcp` and the tools; dry runs only |

To try a local checkout without installing it: `claude --plugin-dir /path/to/bondfoundry`.
To add only the MCP server, without skills:
`claude mcp add bondfoundry -- bondfoundry-mcp --mode desk`.

## Codex

### Plugin (MCP server and skills)

Codex reads the same marketplace file:

```sh
codex plugin marketplace add esploro-group/bondfoundry
codex plugin add bondfoundry@bondfoundry
```

This installs the `bondfoundry` MCP server and the three skills (listed as
`bondfoundry:bond-quant-analyst` and so on). Pick one from `/skills` or by typing `$`, or
describe the task and let Codex choose.

### MCP server only

```sh
codex mcp add bondfoundry -- bondfoundry-mcp --mode desk
```

or add this to `~/.codex/config.toml` (or `.codex/config.toml` in a trusted project):

```toml
[mcp_servers.bondfoundry]
command = "bondfoundry-mcp"
args = ["--mode", "desk", "--transport", "stdio"]
startup_timeout_sec = 20
# Optional: the policy file check_policy reads.
# env = { BONDFOUNDRY_POLICY_FILE = "/path/to/policy.yaml" }
```

To add the skills without the plugin, copy them into your user skills folder:

```sh
git clone --depth 1 https://github.com/esploro-group/bondfoundry /tmp/bondfoundry-src
mkdir -p ~/.agents/skills && cp -R /tmp/bondfoundry-src/skills/* ~/.agents/skills/
```

The `AGENTS.md` at the root of the repository is for contributors working on BondFoundry
itself, not a guide to using it.

## Cursor

`.cursor/mcp.json` in your project, or `~/.cursor/mcp.json` for every project:

```json
{
  "mcpServers": {
    "bondfoundry": {
      "type": "stdio",
      "command": "bondfoundry-mcp",
      "args": ["--mode", "desk", "--transport", "stdio"]
    }
  }
}
```

Cursor does not load the skills. The server's instructions tell the model to state the
valuation date, to call `check_policy` before proposing a trade and to quote `rule_text`;
for the rest, add the Rules section of
[`skills/bond-quant-analyst/SKILL.md`](https://github.com/esploro-group/bondfoundry/blob/main/skills/bond-quant-analyst/SKILL.md)
to your project rules.

## Gemini CLI

User scope (omit `-s user` to write the project's `.gemini/settings.json`):

```sh
gemini mcp add -s user bondfoundry bondfoundry-mcp -- --mode desk --transport stdio
```

or in `~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "bondfoundry": {
      "command": "bondfoundry-mcp",
      "args": ["--mode", "desk", "--transport", "stdio"]
    }
  }
}
```

As with Cursor, the skills are not loaded; add the Rules section to your `GEMINI.md`.

## Governed MCP server

The plugin defines a second MCP entry, `bondfoundry-governed`, for connecting directly to a
Postgres-backed BondFoundry stack over stdio (`list_positions`, `create_trade`, `query_audit`,
and the rest of the governed tool surface).

When `DATABASE_URL` and `BONDFOUNDRY_ACTOR_ID` are unset, `bondfoundry-governed` exits
immediately with a message naming the missing variable(s), while the stateless `bondfoundry`
desk server continues to work normally.

Use an **`llm:`** prefix for `BONDFOUNDRY_ACTOR_ID` (for example `llm:claude-code`) rather than
a `human:` id so the policy gate applies agent rules and routes above-materiality actions to
human approval instead of treating the agent as a human trader. `BONDFOUNDRY_TENANT_ID`
defaults to `demo` when omitted.

```sh
export DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/bondfoundry
export BONDFOUNDRY_ACTOR_ID=llm:claude-code
export BONDFOUNDRY_TENANT_ID=demo  # optional; defaults to demo
uv run alembic -c packages/bondfoundry_engine/alembic.ini upgrade head
uv run bondfoundry-seed --demo-book
```

Grant the `llm:` actor a `trader` role on `demo:treasury` in `actor_portfolio_access` if you
want it to propose trades (without a role, `list_positions` works as a read-only `T0` tool
while `create_trade` is denied for `INSUFFICIENT_ROLE`):

```sql
INSERT INTO actors (id, kind, display_name, tenant_id)
  VALUES ('llm:claude-code', 'llm', 'Claude Code', 'demo')
  ON CONFLICT (id) DO NOTHING;
INSERT INTO actor_portfolio_access (actor_id, portfolio_id, role)
  VALUES ('llm:claude-code', 'demo:treasury', 'trader')
  ON CONFLICT (actor_id, portfolio_id) DO NOTHING;
```

With that in place, restart Claude Code (or Codex) with those environment variables set:

1. Ask for `list_positions` on `demo:treasury` — returns the seeded positions (`US912828XH49`,
   `XS1234567890`, and so on).
2. Ask to call `create_trade` for `2,000,000` notional (above the default `1,000,000` USD
   materiality threshold) — returns `requires_human_approval: true` with a signed approval
   envelope instead of executing.
3. Call `query_audit` for `actor_id="llm:claude-code"` — shows an `APPROVAL_REQUESTED` row
   recorded in the hash-chained audit log.

## Worked example

A headless Claude Code run (`claude -p`, Claude Code 2.1.349) with the plugin loaded from a
checkout (`--plugin-dir`) and `bondfoundry-mcp` 0.3.0 on `PATH`, in an empty directory, so
`check_policy` used the built-in policy defaults. The bond and yield are made up.

**User:** Price 10mm of a 4.25% semiannual ACT/ACT bond maturing 2033-11-15 at a flat 4.40%
yield, valuation date 2025-06-02, give me its DV01, then check whether you, an LLM agent with
the trader role, may book a 25mm purchase on your own.

**Agent** loads the `bondfoundry:bond-quant-analyst` skill, then calls three tools:

```text
price_bond {"bond": {"coupon_pct": 4.25, "maturity_date": "2033-11-15",
             "frequency": "semiannual", "day_count": "ACT/ACT"},
            "flat_yield_pct": "4.40", "valuation_date": "2025-06-02"}
-> settlement_date 2025-06-04, clean_price 99.2654, dirty_price 99.4964,
   accrued_interest 0.2310, ytm_pct 4.4000

bond_risk {... same bond and yield ..., "notional": "10000000"}
-> market_value 9949635.60, dv01 6828.67, spread_dv01 6828.67,
   modified_duration 6.8632, convexity 58.83

check_policy {"tool": "create_trade", "actor_kind": "llm", "role": "trader",
              "notional_usd": "25000000"}
-> decision RequireHumanApproval, tier T2,
   clause.rule_source policy.yaml#/clauses/MATERIALITY_OVER_THRESHOLD,
   effective_materiality_usd 1000000
```

and answers (abridged):

```text
No, I can't book the 25mm purchase myself. The policy gate returns RequireHumanApproval
(tier T2), so a human has to approve it and record a rationale.

| Measure              | Value              | Tool       |
| DV01                 | $6,828.67 per bp   | bond_risk  |
| Market value (dirty) | $9,949,635.60      | bond_risk  |
| Clean price          | 99.2654            | price_bond |
| YTM                  | 4.4000%            | price_bond |
| Modified duration    | 6.8632             | bond_risk  |

These figures come from BondFoundry's built-in discounted cash flow model [...]. They are
analytics, not a quote or trading advice.

- Rule text: "Action notional exceeds the materiality threshold for this portfolio.
  Above-materiality actions cannot auto-confirm and require human approval with a recorded
  rationale."
- Rule source: policy.yaml#/clauses/MATERIALITY_OVER_THRESHOLD

This was only a dry run, so nothing was booked or recorded. I didn't give it a portfolio ID,
so it used the built-in default limits.
```

The same plugin in `codex exec` (Codex CLI 0.164.0) chose the `credit-risk-analyst` skill for
"give the G- and Z-spread ... at a clean price of 98.50 against a flat 4.10% government
yield ... and its CS01 on 10mm", called `bond_spreads` (41.2621 bp for both, since the
benchmark is flat) and `bond_risk` at the bond's own yield of 4.512621% (CS01 6,763.11 USD
per bp), and tabulated each figure with the tool it came from.

## Troubleshooting

| Symptom | Fix |
|---|---|
| The `bondfoundry` MCP server shows as failed | Run `bondfoundry-mcp --version` in a new shell. If it is missing, [install it](#install-bondfoundry). GUI apps may not see your shell's `PATH`: set `BONDFOUNDRY_MCP_BIN` (plugin) or use the absolute path from `which bondfoundry-mcp` as `command`. |
| `ImportError: ... requires that the Python 'greenlet' library is installed` | An install from before the `sqlalchemy[asyncio]` fix. Run `uv tool install --reinstall 'git+https://github.com/esploro-group/bondfoundry#subdirectory=packages/bondfoundry_engine'`. |
| `policy_source` is `built-in defaults` | The server found no `config/policy.yaml` in its working directory. Set `BONDFOUNDRY_POLICY_FILE` to your policy file. |
| Two `bondfoundry` servers inside a clone | The repository's root `.mcp.json` is the plugin's server, so a Claude Code session started inside a clone with the plugin installed can offer it twice. Decline the project server or disable one in `/mcp`. |
| `--quantlib` cross-check differs from the built-in price | Known for flat yields on bonds longer than a year ([#10](https://github.com/esploro-group/bondfoundry/issues/10)). |
| You want the governed tools | Set `DATABASE_URL` and `BONDFOUNDRY_ACTOR_ID=llm:<your-agent>` (see [Governed MCP server](#governed-mcp-server)) to enable `bondfoundry-governed`, or run `bondfoundry-mcp --mode governed --transport stdio` directly as in [`mcp/README.md`](https://github.com/esploro-group/bondfoundry/blob/main/mcp/README.md#streamable-http). Keep the HTTP transport on loopback until [#1](https://github.com/esploro-group/bondfoundry/issues/1) is fixed. |
