# bondfoundry-fix

> FIX 4.4 acceptor that routes buy-side order flow through an AI-governance policy gate. Connect FlexTrade, Charles River, Bloomberg AIM, or any in-house OMS — orders submitted over FIX hit the same hash-chained audit and HITL queue as orders proposed by an AI agent.

[![PyPI](https://img.shields.io/pypi/v/bondfoundry-fix.svg)](https://pypi.org/project/bondfoundry-fix/)
[![Python](https://img.shields.io/pypi/pyversions/bondfoundry-fix.svg)](https://pypi.org/project/bondfoundry-fix/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![FINOS AIGF v2.0](https://img.shields.io/badge/FINOS-AIGF%20v2.0-blue)](https://air.finos.org/)

**Docs**: <https://docs.esploro.group/bondfoundry/> · **Source**: <https://github.com/esploro-group/bondfoundry> · **Issues**: <https://github.com/esploro-group/bondfoundry/issues>

## What is this?

`bondfoundry-fix` is a **FIX 4.4 acceptor** for the buy side. Order management systems (FlexTrade, Charles River, Bloomberg AIM, in-house systems) connect over FIX and submit `NewOrderSingle (D)`; the acceptor routes through the [`bondfoundry-engine`](https://pypi.org/project/bondfoundry-engine/) MCP server and replies with `ExecutionReport (8)`. Each FIX session maps to a BondFoundry `(tenant_id, portfolio_id, fix_actor_id)`, so OMS-originated orders hit the **same policy gate, hash-chained audit log, and HITL approval queue** as orders proposed by the Claude agent.

It is shipped as a separate package by design: adopters without FIX shouldn't pay the `simplefix` dependency cost or expose an additional port. `bondfoundry-engine` does **not** depend on `bondfoundry-fix`. The acceptor is a peer service that talks MCP back to the engine in the same shape as the AI agent — one governance gate, two upstream surfaces (humans + AI; humans + AI + OMS).

## Install

> **Not installable from PyPI yet.** The 0.3.0 release on PyPI depends on packages that
> were never uploaded, so `pip install` fails
> ([#4](https://github.com/esploro-group/bondfoundry/issues/4)). Until a working release
> is out, use a clone of the repository:
>
> ```bash
> git clone https://github.com/esploro-group/bondfoundry
> cd bondfoundry
> uv sync --all-extras --all-packages
> ```
>
> Once a release is published, these commands will work:

```bash
pip install bondfoundry-fix
# or
uv add bondfoundry-fix
```

## Quickstart

```yaml
# config/fix-sessions.yaml
sessions:
  - sender_comp_id: OMS01
    target_comp_id: BONDFOUNDRY
    tenant_id: demo
    portfolio_id: demo:treasury
    fix_actor_id: engine:fix:oms01
    allowed_tools: [create_trade]
```

```bash
BONDFOUNDRY_MCP_URL=http://localhost:8001/mcp \
BONDFOUNDRY_FIX_SESSIONS=config/fix-sessions.yaml \
bondfoundry-fix-acceptor --host 0.0.0.0 --port 9876
```

Programmatically:

```python
import simplefix
from bondfoundry_fix import validate_new_order_single, FixField

msg = simplefix.FixMessage()
msg.append_pair(FixField.BeginString, "FIX.4.4")
msg.append_pair(FixField.MsgType, "D")
msg.append_pair(FixField.ClOrdID, "OMS01-0001")
msg.append_pair(FixField.SecurityIDSource, "4")    # ISIN
msg.append_pair(FixField.SecurityID, "US912828ZT06")
msg.append_pair(FixField.Side, "1")                # buy
msg.append_pair(FixField.OrderQty, "1000000")
msg.append_pair(FixField.OrdType, "2")             # limit
msg.append_pair(FixField.Price, "98.75")

order = validate_new_order_single(msg)
print(order.isin, order.side, order.quantity, order.price)
```

## Use cases

- **Bring OMS order flow into the same governance gate as AI agents** — one audit log, one HITL queue, one policy file.
- **Mid-market FIX adoption** — `simplefix`-based, pure-Python, no QuickFIX C++ build pain.
- **Per-session tenant/portfolio scope** — orders carry the FIX session's binding from logon to fill.
- **HITL-aware `ExecutionReport`** — above-materiality orders return `PendingNew (A)` with the `approval_id` in `Text (58)` and join the agent service's approval queue; when a human approves or rejects, the acceptor sends the final `ExecutionReport` (`Filled` or `Rejected`) on the same connection.

## Messages covered

| Tag | Message | Behaviour |
|---|---|---|
| `A` | `Logon` | Session admin; binds session to YAML mapping. |
| `5` | `Logout` | Session admin. |
| `0` | `Heartbeat` | Session admin. |
| `1` | `TestRequest` | Session admin. |
| `D` | `NewOrderSingle` | Booked via `create_trade`; above-materiality returns `ExecutionReport PendingNew` with HITL flowback. |
| `F` | `OrderCancelRequest` | Policy-gated cancel. |
| `8` | `ExecutionReport` | Flowback for fills, rejections, cancellations. |
| `j` | `BusinessMessageReject` | Schema violations / unknown tags. |

## CLI

| Command | Purpose |
|---|---|
| `bondfoundry-fix-acceptor` | Run the FIX 4.4 acceptor (default `:9876`). |

## Public API

```python
from bondfoundry_fix import (
    FixField, FixSession, FixValidationError,
    OrderRouter, RouterDecision, SessionMapping,
    build_execution_report, load_sessions, validate_new_order_single,
)
```

## Configuration

| Variable | Purpose |
|---|---|
| `BONDFOUNDRY_MCP_URL` | Governed engine MCP endpoint (streamable HTTP). Default `http://localhost:8001/mcp`. |
| `BONDFOUNDRY_FIX_APPROVALS_URL` | Agent service base URL that serves `/approvals/*`: held orders are queued there and their outcome is read back from there. Default `http://localhost:9000`. |
| `BONDFOUNDRY_FIX_APPROVAL_POLL_INTERVAL` | Seconds between checks on a held order's approval. Default `2`. |
| `BONDFOUNDRY_FIX_SESSIONS` | YAML file with session → tenant/portfolio mappings. |

## Where it fits

`bondfoundry-fix` is a peer service to [`bondfoundry-agent`](https://pypi.org/project/bondfoundry-agent/). Both talk MCP into [`bondfoundry-engine`](https://pypi.org/project/bondfoundry-engine/), which enforces [`bondfoundry-policy`](https://pypi.org/project/bondfoundry-policy/). The acceptor has no Python imports from the engine — the boundary is enforced by the transport.

## Compliance

FINOS AIGF v2.0 — tenant/portfolio binding (AIR-IAM-15), MAR suspicious-order surfacing through the same gate, SEC Rule 17a-4 append-only audit, FCA SYSC 19F.2 actor-id preservation.

## Links

- Documentation: <https://docs.esploro.group/bondfoundry/>
- Source: <https://github.com/esploro-group/bondfoundry>
- Issues: <https://github.com/esploro-group/bondfoundry/issues>
- Changelog: <https://github.com/esploro-group/bondfoundry/blob/main/ROADMAP.md>

## License

MIT — see [LICENSE](./LICENSE).
