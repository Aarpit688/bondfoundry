# bondfoundry-agent

> Claude-backed AI Bond Quant Analyst that drives a fixed-income engine over the Model Context Protocol — with a hard policy boundary, no shared imports, and human-in-the-loop approvals for above-materiality trades.

[![PyPI](https://img.shields.io/pypi/v/bondfoundry-agent.svg)](https://pypi.org/project/bondfoundry-agent/)
[![Python](https://img.shields.io/pypi/pyversions/bondfoundry-agent.svg)](https://pypi.org/project/bondfoundry-agent/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![FINOS AIGF v2.0](https://img.shields.io/badge/FINOS-AIGF%20v2.0-blue)](https://air.finos.org/)

**Docs**: <https://docs.esploro.group/bondfoundry/> · **Source**: <https://github.com/esploro-group/bondfoundry> · **Issues**: <https://github.com/esploro-group/bondfoundry/issues>

## What is this?

`bondfoundry-agent` is a self-hosted Claude-backed AI agent for a fixed-income trading desk. It runs as a FastAPI service on `:9000` and drives [`bondfoundry-engine`](https://pypi.org/project/bondfoundry-engine/) exclusively through MCP (Model Context Protocol) HTTP — **there are no shared Python imports between the agent and the engine**. The boundary is enforced by the transport: every request from the agent carries an `X-Actor-Id` header that the engine treats as the source of truth for identity, so an LLM cannot impersonate a human or escape its tenant/portfolio scope.

The agent is built on the [Claude Agent SDK](https://github.com/anthropics/claude-agent-sdk-python). Per-session orchestration state — chat history, tool traces, pending HITL approvals — lives in a separate SQLite `agent.db` so the engine's SOX-relevant book of record stays clean. Above-materiality trades (T2/T3) surface as approval envelopes that humans resolve through a separate REST endpoint with a `human:*` actor id; an LLM cannot self-confirm.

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
pip install bondfoundry-agent
# or
uv add bondfoundry-agent
```

## Quickstart

```bash
export ANTHROPIC_API_KEY=sk-...
export BONDFOUNDRY_ENGINE_MCP_URL=http://localhost:8001/mcp
export BONDFOUNDRY_AUTH_BACKEND=header-trust
export BONDFOUNDRY_ENV=dev

bondfoundry-agent             # FastAPI on :9000
```

Drive a chat session:

```bash
SID=$(curl -s -X POST http://localhost:9000/sessions \
   -H 'x-actor-id: human:alice' -H 'x-tenant-id: demo' | jq -r .session_id)

curl -X POST http://localhost:9000/chat \
   -H 'x-actor-id: human:alice' -H 'x-tenant-id: demo' \
   -H 'content-type: application/json' \
   -d "{\"session_id\":\"$SID\", \"message\":\"Price the 10y UST as of yesterday\"}"
```

Stream tool calls and approvals over SSE:

```bash
curl -N http://localhost:9000/chat/stream?session_id=$SID
```

## Use cases

- **Conversational quant assistant** — price bonds, pull DV01/KRD, run scenarios, summarise portfolio risk, all gated by policy.
- **Above-materiality HITL** — agent proposes; humans approve via signed envelopes. Segregation of duties enforced at the actor-id level.
- **Auditable agent traces** — every tool call recorded with verbatim policy clauses, replayable months later via the audit chain.
- **Tenant-isolated multi-tenancy** — `X-Tenant-Id` and `X-Portfolio-Id` headers bind every request; LLMs cannot cross tenants.

## Endpoints

| Endpoint | Purpose |
|---|---|
| `POST /sessions` | Create chat session (allocates `llm:<sess>` actor scoped to the authenticated human). |
| `POST /chat` | Single-turn chat completion through the Claude Agent SDK loop. |
| `POST /chat/stream` | Server-Sent Events stream of model text + tool calls + approval envelopes. |
| `POST /approvals/{id}/resolve` | Humans approve/reject pending HITL envelopes. |
| `POST /approvals` | Queue an engine-signed envelope held for a gateway (the FIX acceptor). |
| `GET /approvals/{id}` | One approval's state and, once approved, the booked result. |
| `GET /auth/*` | Identity introspection and OIDC flows. |
| `GET /tenants`, `GET /portfolios` | Read proxies into the engine. |
| `GET /policy`, `GET /audit` | Policy + audit chain introspection. |
| `GET /mcp/*` | MCP tool registry (proxy). |
| `GET /eval/*` | Eval-harness integration ([`bondfoundry-eval`](https://pypi.org/project/bondfoundry-eval/)). |

## CLI

| Command | Purpose |
|---|---|
| `bondfoundry-agent` | Run the FastAPI agent service on `:9000`. |

## Configuration

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key. |
| `BONDFOUNDRY_ENGINE_MCP_URL` | URL of the engine MCP server (default `http://localhost:8001/mcp`). |
| `BONDFOUNDRY_AGENT_DB` | SQLite path for per-session state (default `agent.db`). |
| `BONDFOUNDRY_AUTH_BACKEND` | `header-trust` or `oidc` ([`bondfoundry-authlib`](https://pypi.org/project/bondfoundry-authlib/)). |
| `BONDFOUNDRY_SESSION_SECRET` | Signed-cookie secret. |
| `BONDFOUNDRY_DEFAULT_MODEL` | Claude model id (default `claude-opus-4-7`). |

## Where it fits

`bondfoundry-agent` depends on [`bondfoundry-policy`](https://pypi.org/project/bondfoundry-policy/) and [`bondfoundry-authlib`](https://pypi.org/project/bondfoundry-authlib/) but **never** imports from [`bondfoundry-engine`](https://pypi.org/project/bondfoundry-engine/). All access is MCP-HTTP. Pair with [`bondfoundry-eval`](https://pypi.org/project/bondfoundry-eval/) for continuous accuracy/policy/robustness/latency testing.

## Compliance

FINOS AIGF v2.0 — identity binding (AIR-IAM-15), LLM tool restriction (AIR-OP-6), HITL surfacing (AIR-DET-21 Tier 3), prompt-injection firewall (AIR-DET-17). Adjacent frameworks: NIST AI RMF, EU AI Act, OWASP LLM Top-10 (2025), SR 11-7.

## Links

- Documentation: <https://docs.esploro.group/bondfoundry/>
- Source: <https://github.com/esploro-group/bondfoundry>
- Issues: <https://github.com/esploro-group/bondfoundry/issues>
- Changelog: <https://github.com/esploro-group/bondfoundry/blob/main/ROADMAP.md>

## License

MIT — see [LICENSE](./LICENSE).
