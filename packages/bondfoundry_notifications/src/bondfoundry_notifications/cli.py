"""``bondfoundry-notifications`` dispatcher daemon.

Subscribes to a Postgres ``LISTEN/NOTIFY`` channel and dispatches
matching audit events to the per-tenant channels. The engine emits
``NOTIFY bondfoundry_audit_events, <row_id>`` on every audit insert
(trigger lives in the engine migrations).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

import asyncpg
import click
from bondfoundry_authlib.secret_files import read_secret

from .channels import EncryptedChannelStore
from .events import NotificationEvent, kind_for_event
from .router import NotificationRouter

logger = logging.getLogger("bondfoundry_notifications.cli")


async def _bootstrap_channels() -> EncryptedChannelStore:
    """Build the in-memory channel store from environment-supplied config.

    A production deployment swaps this for a Postgres-backed loader
    (``notification_channels`` table) keyed by ``BONDFOUNDRY_NOTIFICATIONS_KEY``.
    The env path is documented in README and is the simplest starting point.
    """
    store = EncryptedChannelStore()
    config_json = os.environ.get("BONDFOUNDRY_NOTIFICATIONS_CONFIG")
    if not config_json:
        return store
    config = json.loads(config_json)
    from .channels import ChannelConfig, ChannelType  # local import to avoid cycle
    from .events import NotificationKind

    for entry in config.get("channels", []):
        store.upsert(
            ChannelConfig(
                tenant_id=entry["tenant_id"],
                channel_type=ChannelType(entry["channel_type"]),
                webhook_url=entry["webhook_url"],
                event_types=frozenset(NotificationKind(e) for e in entry.get("event_types", [])),
                include_payload=bool(entry.get("include_payload", False)),
            )
        )
    return store


def _jsonb_object(value: object) -> dict[str, Any]:
    """asyncpg returns JSONB as text unless a codec has already decoded it."""
    if isinstance(value, str) and value:
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


async def _build_event(record: asyncpg.Record, include_payload: bool) -> NotificationEvent | None:
    kind = kind_for_event(record["event_type"])
    if kind is None:
        return None
    return NotificationEvent(
        kind=kind,
        tenant_id=record["tenant_id"],
        portfolio_id=record["portfolio_id"],
        actor_id=record["actor_id"],
        tool=record["tool"],
        approval_id=record["approval_id"],
        notional_usd=Decimal(record["notional_usd"])
        if record["notional_usd"] is not None
        else None,
        correlation_id=record["correlation_id"] or "",
        ts=record["ts"] or datetime.utcnow(),
        summary=record["rule_text"] or record["event_type"],
        framework_ref=_jsonb_object(record["framework_ref"]),
        deep_link=_deep_link(record),
        include_payload=include_payload,
        raw_payload=_jsonb_object(record["request_payload"]),
    )


def _deep_link(record: asyncpg.Record) -> str | None:
    base = os.environ.get("BONDFOUNDRY_WORKSPACE_URL", "")
    if not base or not record["approval_id"]:
        return None
    return f"{base.rstrip('/')}/approvals/{record['approval_id']}"


async def _serve(database_url: str, include_payload: bool) -> None:
    store = await _bootstrap_channels()
    router = NotificationRouter(store)

    conn = await asyncpg.connect(database_url)
    await conn.add_listener(
        "bondfoundry_audit_events", _listener_factory(conn, router, include_payload)
    )
    logger.info("notifications dispatcher listening on bondfoundry_audit_events")
    try:
        # Idle forever; the listener fires on every NOTIFY.
        while True:
            await asyncio.sleep(3600)
    finally:
        await conn.close()
        await router.aclose()


def _listener_factory(
    conn: asyncpg.Connection, router: Any, include_payload: bool
) -> Callable[[Any, int, str, str], None]:
    async def _handle(audit_id: str) -> None:
        record = await conn.fetchrow(
            "SELECT id, ts, tenant_id, actor_id, portfolio_id, tool, event_type, "
            "notional_usd, request_payload, rule_text, correlation_id, approval_id, framework_ref "
            "FROM audit_events WHERE id = $1",
            int(audit_id),
        )
        if record is None:
            return
        event = await _build_event(record, include_payload)
        if event is None:
            return
        results = await router.dispatch(event)
        for r in results:
            if not r.ok:
                logger.warning(
                    "dispatch failed: %s -> %s (%s)",
                    event.kind.value,
                    r.channel_type.value,
                    r.error or r.status_code,
                )

    pending: set[asyncio.Task[None]] = set()

    def _sync(
        _conn: Any, _pid: int, _channel: str, payload: str
    ) -> None:  # asyncpg listener signature
        task = asyncio.create_task(_handle(payload))
        pending.add(task)
        task.add_done_callback(pending.discard)

    return _sync


@click.command()
@click.option(
    "--database-url",
    default=lambda: read_secret("DATABASE_URL") or None,
    help="Postgres URL (asyncpg-compatible, no +asyncpg suffix). Defaults to "
    "DATABASE_URL, or the file DATABASE_URL_FILE names.",
)
@click.option(
    "--include-payload/--no-include-payload",
    default=lambda: (
        os.environ.get("BONDFOUNDRY_NOTIFICATIONS_INCLUDE_PAYLOAD", "false").lower() == "true"
    ),
)
def run_dispatcher(database_url: str | None, include_payload: bool) -> None:
    """Run the LISTEN/NOTIFY dispatcher."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        from bondfoundry.observability import init_tracing
        from bondfoundry.observability.instrumentation import instrument_httpx

        init_tracing("bondfoundry-notifications")
        instrument_httpx()
    except Exception:
        pass
    if not database_url:
        raise click.ClickException("DATABASE_URL (or DATABASE_URL_FILE) required")
    url = database_url.replace("postgresql+asyncpg://", "postgresql://")
    asyncio.run(_serve(url, include_payload))


__all__ = ["run_dispatcher"]
