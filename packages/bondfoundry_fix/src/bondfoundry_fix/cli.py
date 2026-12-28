"""``bondfoundry-fix-acceptor`` console script."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import click

from .acceptor import DEFAULT_APPROVAL_POLL_INTERVAL, FixAcceptor
from .order_router import DEFAULT_APPROVALS_URL, DEFAULT_MCP_URL, OrderRouter
from .session_mapping import load_sessions


@click.command()
@click.option(
    "--sessions",
    type=click.Path(exists=True, dir_okay=False),
    default=lambda: os.environ.get("BONDFOUNDRY_FIX_SESSIONS", "config/fix-sessions.yaml"),
    help="Path to fix-sessions.yaml.",
)
@click.option(
    "--mcp-url",
    default=lambda: os.environ.get("BONDFOUNDRY_MCP_URL", DEFAULT_MCP_URL),
    help="Governed engine MCP endpoint (streamable HTTP, ends in /mcp).",
)
@click.option(
    "--approvals-url",
    default=lambda: os.environ.get("BONDFOUNDRY_FIX_APPROVALS_URL", DEFAULT_APPROVALS_URL),
    help="Agent service base URL that serves /approvals/*.",
)
@click.option("--host", default=lambda: os.environ.get("BONDFOUNDRY_FIX_HOST", "0.0.0.0"))
@click.option(
    "--port",
    type=int,
    default=lambda: int(os.environ.get("BONDFOUNDRY_FIX_PORT", "9876")),
)
@click.option(
    "--approval-poll-interval",
    type=float,
    default=lambda: float(
        os.environ.get(
            "BONDFOUNDRY_FIX_APPROVAL_POLL_INTERVAL", str(DEFAULT_APPROVAL_POLL_INTERVAL)
        )
    ),
    help="Seconds between checks on a held order's approval.",
)
def run_acceptor(
    sessions: str,
    mcp_url: str,
    approvals_url: str,
    host: str,
    port: int,
    approval_poll_interval: float,
) -> None:
    """Run the FIX 4.4 acceptor."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        from bondfoundry.observability import init_tracing
        from bondfoundry.observability.instrumentation import instrument_httpx

        init_tracing("bondfoundry-fix-acceptor")
        instrument_httpx()
    except Exception:
        pass
    mapping = load_sessions(Path(sessions))
    if not len(mapping):
        raise click.ClickException("no FIX sessions loaded — refuse to start")
    router = OrderRouter(mcp_url=mcp_url, approvals_url=approvals_url)
    acceptor = FixAcceptor(
        mapping=mapping,
        router=router,
        bind_host=host,
        bind_port=port,
        approval_poll_interval=approval_poll_interval,
    )

    async def _serve() -> None:
        try:
            await acceptor.serve_forever()
        finally:
            await acceptor.stop()
            await router.aclose()

    asyncio.run(_serve())


__all__ = ["run_acceptor"]
