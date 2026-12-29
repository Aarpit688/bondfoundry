# bondfoundry-notifications

> Per-tenant Slack & Microsoft Teams dispatcher for governance-relevant audit events — HITL requests, policy violations, dual-approval waits, rate-limit breaches, suspected prompt injection. Encrypted webhook storage, PII-guard by default.

[![PyPI](https://img.shields.io/pypi/v/bondfoundry-notifications.svg)](https://pypi.org/project/bondfoundry-notifications/)
[![Python](https://img.shields.io/pypi/pyversions/bondfoundry-notifications.svg)](https://pypi.org/project/bondfoundry-notifications/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

**Docs**: <https://docs.esploro.group/bondfoundry/> · **Source**: <https://github.com/esploro-group/bondfoundry> · **Issues**: <https://github.com/esploro-group/bondfoundry/issues>

## What is this?

`bondfoundry-notifications` is a **webhook dispatcher** that turns governance-relevant audit events into Slack Block Kit messages or Microsoft Teams Adaptive Cards. It subscribes to Postgres `LISTEN/NOTIFY` (`bondfoundry_audit_events`), fetches each emitted audit row, looks up per-tenant routing in `notification_channels`, and fires the right webhook with the right payload.

It is shipped as a separate package because adopters with strict data-egress rules (life sciences, defence, certain banks) **cannot** route trade-adjacent events through Slack or Teams at all. Keeping the dispatcher opt-in keeps the engine package free of webhook dependencies, lets compliance approve or forbid per-tenant, and means a malicious agent that learns to call out cannot do so unless the dispatcher is intentionally deployed.

## Events emitted

| Kind | Trigger |
|---|---|
| `APPROVAL_REQUESTED` | Engine created a `pending_approvals` row. |
| `POLICY_VIOLATION` | Policy gate denied an action (configurable severity). |
| `T3_SECOND_APPROVAL` | Dual-HITL is waiting for the second manager. |
| `RATE_LIMIT_EXCEEDED` | Per-actor or per-tenant cap hit. |
| `PROMPT_INJECTION_SUSPECTED` | Prompt firewall flagged a request. |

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
pip install bondfoundry-notifications
# or
uv add bondfoundry-notifications
```

## Quickstart

```bash
export DATABASE_URL=postgresql://...
export BONDFOUNDRY_NOTIFICATIONS_KEY=$(openssl rand -base64 32)
export BONDFOUNDRY_WORKSPACE_URL=https://bondfoundry.acme.com

bondfoundry-notifications
```

Programmatically register a channel (channels are held in memory by
`EncryptedChannelStore`; `BONDFOUNDRY_NOTIFICATIONS_KEY` must be set, as in
the quickstart above):

```python
import asyncio
from datetime import datetime, timezone
from decimal import Decimal

from bondfoundry_notifications import (
    ChannelConfig,
    ChannelType,
    EncryptedChannelStore,
    NotificationEvent,
    NotificationKind,
    NotificationRouter,
)


async def main() -> None:
    store = EncryptedChannelStore()
    store.upsert(
        ChannelConfig(
            tenant_id="demo",
            channel_type=ChannelType.SLACK,
            webhook_url="https://hooks.slack.com/services/T.../B.../...",
            event_types=frozenset(
                {NotificationKind.APPROVAL_REQUESTED, NotificationKind.POLICY_VIOLATION}
            ),
        )
    )

    router = NotificationRouter(store=store)
    try:
        await router.dispatch(
            NotificationEvent(
                kind=NotificationKind.APPROVAL_REQUESTED,
                tenant_id="demo",
                portfolio_id="demo:treasury",
                actor_id="llm:sess-01J5...",
                tool="create_trade",
                approval_id="apr_01J5...",
                notional_usd=Decimal("2500000"),
                correlation_id="corr-01J5...",
                ts=datetime.now(timezone.utc),
                summary="Trade routed to HITL for approval",
                framework_ref={"risks_addressed": ["AIR-DET-21"]},
            )
        )
    finally:
        await router.aclose()


asyncio.run(main())
```

## Use cases

- **Stay informed about HITL queues** — Slack/Teams pings when an approval is waiting.
- **Tenant-scoped routing** — different desks get different channels; compliance opts each tenant in.
- **Encrypted webhook storage** — URL secrets are encrypted at rest with `BONDFOUNDRY_NOTIFICATIONS_KEY`.
- **PII guard** — `request_payload` is excluded by default (toggle with `BONDFOUNDRY_NOTIFICATIONS_INCLUDE_PAYLOAD=true`) to avoid leaking MNPI into chat history.
- **Deep links** — every message includes a link back to the approval UI under `BONDFOUNDRY_WORKSPACE_URL`.

## CLI

| Command | Purpose |
|---|---|
| `bondfoundry-notifications` | Dispatcher daemon — subscribes to Postgres NOTIFY and fires webhooks. |

## Public API

```python
from bondfoundry_notifications import (
    ChannelConfig, ChannelType, EncryptedChannelStore,
    NotificationEvent, NotificationKind, NotificationRouter,
    build_slack_block_kit, build_teams_adaptive_card,
)
```

## Configuration

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres URL (must match the engine's). |
| `BONDFOUNDRY_NOTIFICATIONS_KEY` | Symmetric key for webhook-URL encryption at rest. |
| `BONDFOUNDRY_NOTIFICATIONS_INCLUDE_PAYLOAD` | `true` to include raw request payload (off by default). |
| `BONDFOUNDRY_WORKSPACE_URL` | Public base URL for approval / audit deep links. |

## Where it fits

`bondfoundry-notifications` has no Python dependency on the engine — it listens on the engine's Postgres and emits webhooks. It is opt-in by deployment. Pair with [`bondfoundry-engine`](https://pypi.org/project/bondfoundry-engine/) or any service that emits the same `bondfoundry_audit_events` NOTIFY shape.

## Compliance

PII guarding (MAR / MNPI), encrypted credential storage, per-tenant routing controls. Maps to FINOS AIGF v2.0 detective controls (AIR-DET-21 HITL surfacing).

## Links

- Documentation: <https://docs.esploro.group/bondfoundry/>
- Source: <https://github.com/esploro-group/bondfoundry>
- Issues: <https://github.com/esploro-group/bondfoundry/issues>
- Changelog: <https://github.com/esploro-group/bondfoundry/blob/main/ROADMAP.md>

## License

MIT — see [LICENSE](./LICENSE).
