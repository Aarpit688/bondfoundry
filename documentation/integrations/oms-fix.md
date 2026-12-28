---
description: FIX 4.4 OMS gateway — shipped in v0.3.0 as the bondfoundry_fix package.
---

# OMS — FIX 4.4

**Status: shipped (v0.3.0).** Buy-side OMSs connect over FIX 4.4 and
submit `NewOrderSingle (D)` messages; every order routes through the
same policy gate, hash-chained audit, and HITL queue as orders
proposed by the agent.

## Architecture

```
+--------------+       FIX 4.4 over TCP        +-----------------+
|   Your OMS   |  <--------------------->      |  bondfoundry-   |
| (Charles     |   Logon / NOS / EXEC          |  fix-acceptor   |
|  River etc.) |                                |  (port 9876)    |
+--------------+                                +--------+--------+
                                                         |
                                                         | HTTP (MCP)
                                                         | create_trade
                                                         v
                                                +-----------------+
                                                | bondfoundry-mcp |
                                                | + policy gate   |
                                                | + audit chain   |
                                                +--------+--------+
                                                         |
                                                         v
                                                  Postgres audit_events
                                                  + pending_approvals
```

## Session configuration

Each `(SenderCompID, TargetCompID)` pair maps to one BondFoundry actor:

```yaml
# config/fix-sessions.yaml
sessions:
  - sender_comp_id: "OMS01"
    target_comp_id: "BONDFOUNDRY"
    tenant_id: demo
    portfolio_id: demo:treasury
    fix_actor_id: engine:fix:oms01
    allowed_tools: [create_trade]
```

The `fix_actor_id` follows the actor-kind prefix used everywhere in
the engine (`engine:fix:<comp>`) so audit rows for FIX-sourced trades
attribute correctly. Unknown CompID pairs are refused at the Logon
boundary.

## Message handling

| Inbound `MsgType` | Behaviour |
|---|---|
| `Logon (A)` | Validate CompID pair → ack with `Logon` (HeartBtInt=30) |
| `Heartbeat (0)` | No reply (counted for liveness only) |
| `TestRequest (1)` | Reply with `Heartbeat` carrying the `TestReqID` |
| `NewOrderSingle (D)` | Strict-validate → route to `create_trade` → reply with `ExecutionReport` |
| `OrderCancelRequest (F)` | Route as a policy-gated cancel (T2/T3 routing) |
| `Logout (5)` | Close the session |
| anything else | `BusinessMessageReject (j)` |

## Outbound flow

The router calls `create_trade` over MCP streamable HTTP at
`BONDFOUNDRY_MCP_URL` (default `http://localhost:8001/mcp`): an
`initialize` handshake, then a JSON-RPC `tools/call`. It sends the
session's identity in the `X-Actor-Id` and `X-Tenant-Id` headers, the
only identity the server reads. Approvals are resolved on the agent
service under `BONDFOUNDRY_FIX_APPROVALS_URL` (default
`http://localhost:9000`).

The router fails closed: if the server can't be reached, returns an HTTP
or protocol error, or answers in a shape the router doesn't recognise,
the order is rejected.

For an order under materiality, the gateway answers with one
`ExecutionReport (ExecType=F, OrdStatus=Filled)` after the engine
books the trade.

For an order above materiality:

1. The engine holds the order and returns a signed approval envelope
   carrying an `approval_id` (also recorded on the `APPROVAL_REQUESTED`
   audit row).
2. The gateway queues it on the agent service (`POST /approvals` with the
   envelope and the `create_trade` arguments). The agent service checks
   the envelope's signature and that the arguments match the notional and
   portfolio the engine gated, so the approval shows up in the same queue
   as agent-proposed approvals (`GET /approvals`). If the order cannot be
   queued, the gateway rejects it.
3. Gateway answers with `ExecutionReport (ExecType=A, OrdStatus=PendingNew)`
   and embeds the `approval_id` in `Text (58)`, for example
   `PendingNew approval_id=0f3c...`.
4. A human approves or rejects on `POST /approvals/{id}/resolve`. On
   approve the agent service reruns `create_trade` as that human (dual
   approval waits for a second, different approver).
5. The gateway polls `GET /approvals/{id}` every
   `BONDFOUNDRY_FIX_APPROVAL_POLL_INTERVAL` seconds (default 2) and sends
   the second `ExecutionReport` with the same `OrderID (37)`:
   `OrdStatus=Filled` with `booked trade_id=<id>` in `Text (58)` once the
   trade is booked, or `OrdStatus=Rejected` with `approval rejected`,
   `approval expired` or the engine's reason.

The second report goes to the FIX connection that sent the order. If
that connection closes first, the approval stays in the queue and can
still be decided, but the report is not sent again on a new connection;
the gateway logs the order's `approval_id` when the session closes.

The HITL flowback uses the same hash-chained audit trail as agent
flows; an evidence-pack covering both surfaces them under a unified
correlation_id.

## Field schema (strict)

The acceptor refuses unknown / unexpected tags so adopters can't
smuggle parameters past the policy gate. The accepted set for
`NewOrderSingle (D)`:

| Tag | Field | Required | Notes |
|---|---|---|---|
| 11 | ClOrdID | yes | Round-tripped on every ExecutionReport |
| 55 | Symbol | yes | ISIN, 12 chars |
| 48 | SecurityID | optional | duplicate of Symbol for OMS displays |
| 22 | SecurityIDSource | optional | "4" = ISIN |
| 54 | Side | yes | "1" Buy, "2" Sell |
| 38 | OrderQty | yes | decimal |
| 40 | OrdType | yes | "1" Market, "2" Limit |
| 44 | Price | conditional | required for Limit |
| 59 | TimeInForce | optional | |
| 60 | TransactTime | yes | |
| 63 | SettlType | optional | T+1 default |
| 64 | SettlDate | optional | |
| 1 | Account | optional | passed through to the trade record |

## FIX ↔ MCP audit correlation

Every FIX-sourced trade creates an audit row with:

- `actor_id = engine:fix:<SenderCompID>`
- `actor_kind = engine`
- `tool = create_trade`
- `rationale = FIX order <ClOrdID> from <SenderCompID>`
- `framework_ref.evidence_class = approval` (T2/T3) or `decision` (T1)

You can join FIX traffic to the audit chain with a single query:

```sql
SELECT audit.id, audit.actor_id, audit.tool, audit.notional_usd, audit.framework_ref
FROM audit_events audit
WHERE audit.actor_id LIKE 'engine:fix:%'
ORDER BY audit.ts DESC;
```

## Running locally

```bash
# Direct
BONDFOUNDRY_MCP_URL=http://localhost:8001/mcp \
BONDFOUNDRY_FIX_APPROVALS_URL=http://localhost:9000 \
BONDFOUNDRY_FIX_SESSIONS=config/fix-sessions.yaml \
uv run bondfoundry-fix-acceptor

# Or via docker compose
docker compose up fix-gateway
```

## Testing your OMS connection

```python
import simplefix
import socket

s = socket.create_connection(("localhost", 9876))
msg = simplefix.FixMessage()
msg.append_pair(8, "FIX.4.4")
msg.append_pair(35, "A")
msg.append_pair(49, "OMS01")
msg.append_pair(56, "BONDFOUNDRY")
msg.append_pair(34, "1")
msg.append_pair(52, "20260527-12:00:00.000")
msg.append_pair(98, "0")
msg.append_pair(108, "30")
s.sendall(msg.encode())
print(s.recv(4096))  # Logon ack
```

## FINOS AIGF coverage

FIX-sourced actions are governed by the same controls as agent-sourced
actions:

| Control | Coverage |
|---|---|
| AIR-PREV-18 (least privilege) | per-session `allowed_tools` |
| AIR-PREV-19 (tool-chain validation) | strict FIX field schema |
| AIR-DET-21 (decision audit) | audit row per FIX message |
| AIR-OP-4 (SoD) | `engine:fix:*` actor kind separated from human approvers |
| AIR-OP-6 (tier routing) | NOS hits the same T2/T3 routing |
| AIR-SEC-24 (authz bypass) | HMAC envelope on approval flowback |
