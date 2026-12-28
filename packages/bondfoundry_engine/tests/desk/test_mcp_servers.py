"""MCP protocol-level tests for the desk server, plus metadata checks on the governed server."""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from bondfoundry.mcp_server.desk_server import build_desk_app
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from mcp import ClientSession, StdioServerParameters

REPO_ROOT = Path(__file__).resolve().parents[4]

DESK_TOOLS = {
    "price_bond",
    "yield_from_price",
    "bond_risk",
    "batch_risk",
    "bond_spreads",
    "bond_cashflows",
    "run_scenario",
    "run_shift_ladder",
    "bootstrap_curve",
    "interpolate_curve",
    "check_policy",
    "list_governed_tools",
    "aigf_lookup",
    "verify_audit_chain",
    "validate_fix_order",
    "build_fix_order",
}

BOND = {"coupon_pct": 4.25, "maturity_date": "2033-11-15", "isin": "US91282CJL54"}


@pytest.fixture
def desk():
    return build_desk_app()._mcp_server


async def test_desk_lists_read_only_tools_with_schemas(desk) -> None:
    async with create_connected_server_and_client_session(desk) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == DESK_TOOLS
    for t in tools:
        assert t.description and len(t.description) > 40, t.name
        assert t.annotations is not None and t.annotations.readOnlyHint is True, t.name
        assert t.inputSchema["type"] == "object"
    price = next(t for t in tools if t.name == "price_bond")
    bond_schema = json.dumps(price.inputSchema)
    assert "coupon_pct" in bond_schema and "flat_yield_pct" in bond_schema


async def test_desk_bootstrap_and_price_from_par(desk) -> None:
    market = {
        "valuation_date": "2025-01-15",
        "par_curve": {"quotes": [{"months": 6, "rate_pct": 4}]},
    }
    bond = {"coupon_pct": 4, "maturity_date": "2027-01-15"}
    async with create_connected_server_and_client_session(desk) as client:
        report = await client.call_tool("bootstrap_curve", market)
        assert not report.isError and report.structuredContent
        (pillar,) = report.structuredContent["pillars"]
        interp = await client.call_tool(
            "interpolate_curve", {**market, "tenor_years": pillar["tenor_years"]}
        )
        assert not interp.isError and interp.structuredContent
        assert Decimal(interp.structuredContent["discount_factor"]) == Decimal("0.980392")
        for name in ("bond_risk", "run_scenario", "run_shift_ladder"):
            reply = await client.call_tool(name, {**market, "bond": bond})
            assert not reply.isError, (name, reply.content)
        priced = await client.call_tool("price_bond", {**market, "bond": bond})
        mixed = await client.call_tool("price_bond", {**market, "bond": bond, "flat_yield_pct": 4})
    assert abs(Decimal(pillar["discount_factor"]) * Decimal("1.02") - 1) < Decimal("1e-10")
    assert not priced.isError and priced.structuredContent
    assert "log_linear_discount" in priced.structuredContent["model"]
    assert mixed.isError


async def test_desk_shift_ladder_schema_requires_a_shift(desk) -> None:
    async with create_connected_server_and_client_session(desk) as client:
        tools = (await client.list_tools()).tools
    tool = next(t for t in tools if t.name == "run_shift_ladder")
    shifts_schema = tool.inputSchema["properties"]["shifts_bp"]
    branches = shifts_schema.get("anyOf", [shifts_schema])
    assert any(b.get("type") == "array" and b.get("minItems") == 1 for b in branches), shifts_schema


async def test_desk_shift_ladder_rejects_bool_and_float_shifts(desk) -> None:
    args = {"bond": BOND, "valuation_date": "2025-06-02", "flat_yield_pct": 4.4}
    async with create_connected_server_and_client_session(desk) as client:
        for shifts in ([True], [10.5], [25, 25]):
            reply = await client.call_tool("run_shift_ladder", {**args, "shifts_bp": shifts})
            assert reply.isError, shifts


async def test_desk_price_bond_structured_result(desk) -> None:
    async with create_connected_server_and_client_session(desk) as client:
        res = await client.call_tool(
            "price_bond",
            {"bond": BOND, "valuation_date": "2025-06-02", "flat_yield_pct": 4.4},
        )
    assert not res.isError
    out = res.structuredContent
    assert out is not None
    assert out["settlement_date"] == "2025-06-03"  # USD T+1
    assert abs(float(out["ytm_pct"]) - 4.40) < 0.01


async def test_desk_spreads_match_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], desk
) -> None:
    from bondfoundry.desk.cli import main

    swaps = tmp_path / "swaps.csv"
    swaps.write_text("currency,tenor_years,rate_pct\nUSD,1,4.5\nUSD,10,4.5\n")
    main(
        [
            "spreads",
            "--coupon",
            "4.25",
            "--maturity",
            "2033-11-15",
            "--clean-price",
            "98.50",
            "--valuation-date",
            "2024-12-16",
            "--flat-yield",
            "4",
            "--swap-curves",
            str(swaps),
            "--json",
        ]
    )
    cli = json.loads(capsys.readouterr().out)
    assert cli["swap_benchmark"]["source"] == "swaps.csv"
    assert cli["swap_benchmark"]["date"] is None
    assert Decimal(cli["g_spread_bp"]) - Decimal(cli["i_spread_bp"]) == 50
    async with create_connected_server_and_client_session(desk) as client:
        result = await client.call_tool(
            "bond_spreads",
            {
                "bond": BOND,
                "valuation_date": "2024-12-16",
                "clean_price": "98.50",
                "flat_yield_pct": 4,
                "curve_name": "USD government",
                "swap_market": {"flat_yield_pct": 4.5, "curve_name": "USD swaps"},
            },
        )
    assert not result.isError
    out = result.structuredContent
    assert out is not None
    assert out["benchmark"]["name"] == "USD government"
    assert out["swap_benchmark"]["name"] == "USD swaps"
    for key in ("g_spread_bp", "i_spread_bp", "z_spread_bp", "rate_basis"):
        assert out[key] == cli[key]


async def test_desk_batch_risk_matches_cli(capsys: pytest.CaptureFixture[str], desk) -> None:
    import csv

    from bondfoundry.desk.cli import load_curves, main

    positions_csv = REPO_ROOT / "examples/desk/positions.csv"
    curves_csv = REPO_ROOT / "examples/data/demo_curves.csv"
    valuation = "2024-12-16"

    main(
        [
            "batch",
            str(positions_csv),
            "--curves",
            str(curves_csv),
            "--valuation-date",
            valuation,
            "--json",
        ]
    )
    cli_rows = json.loads(capsys.readouterr().out)

    with positions_csv.open(newline="") as stream:
        positions = list(csv.DictReader(stream))
    loaded = load_curves(curves_csv, date_from_iso(valuation))
    curves_payload = {
        ccy: [
            {
                "tenor_years": str(n.term) if hasattr(n, "term") else str(n.tenor_years),
                "rate_pct": str(n.rate_pct),
            }
            for n in nodes
        ]
        for ccy, nodes in loaded.items()
    }

    async with create_connected_server_and_client_session(desk) as client:
        res = await client.call_tool(
            "batch_risk",
            {
                "positions": positions,
                "valuation_date": valuation,
                "curves": curves_payload,
            },
        )
    assert not res.isError
    out = res.structuredContent
    assert out is not None
    assert out["rows"] == cli_rows
    assert out["priced_count"] == len(cli_rows)
    assert out["error_count"] == 0
    assert set(out["totals_by_currency"]) == {"USD", "EUR", "GBP"}
    for ccy, agg in out["totals_by_currency"].items():
        matching = [r for r in cli_rows if r["currency"] == ccy]
        assert agg["positions"] == len(matching)
        assert Decimal(agg["market_value"]) == sum(Decimal(r["market_value"]) for r in matching)
        assert Decimal(agg["dv01"]) == sum(Decimal(r["dv01"]) for r in matching)


async def test_desk_batch_risk_row_errors_and_cap(desk) -> None:
    positions = [
        {
            "isin": "US0000000001",
            "coupon_pct": "4.25",
            "maturity_date": "2033-11-15",
            "notional": "1000000",
        },
        {
            "isin": "BADROW000002",
            "coupon_pct": "-5",
            "maturity_date": "2033-11-15",
            "notional": "1000000",
        },
    ]
    async with create_connected_server_and_client_session(desk) as client:
        res = await client.call_tool(
            "batch_risk",
            {
                "positions": positions,
                "valuation_date": "2025-06-02",
                "flat_yield_pct": 4.4,
            },
        )
        too_many = await client.call_tool(
            "batch_risk",
            {
                "positions": [positions[0]] * 501,
                "valuation_date": "2025-06-02",
                "flat_yield_pct": 4.4,
            },
        )
    assert not res.isError
    out = res.structuredContent
    assert out is not None
    assert out["priced_count"] == 1
    assert out["error_count"] == 1
    assert out["rows"][0]["error"] is None
    assert out["rows"][1]["isin"] == "BADROW000002"
    assert out["rows"][1]["error"]
    assert too_many.isError


def date_from_iso(value: str):
    from datetime import date

    return date.fromisoformat(value)


def test_spreads_cli_dated_benchmark(capsys: pytest.CaptureFixture[str]) -> None:
    from bondfoundry.desk.cli import main

    main(
        [
            "spreads",
            "--coupon",
            "4.25",
            "--maturity",
            "2033-11-15",
            "--clean-price",
            "98.50",
            "--valuation-date",
            "2024-12-17",
            "--curves",
            str(REPO_ROOT / "examples/data/demo_curves.csv"),
            "--json",
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert result["benchmark"]["date"] == "2024-12-16"
    assert result["benchmark"]["source"] == "demo_curves.csv"
    assert "i_spread_bp" not in result


async def test_desk_rejects_bad_input_as_tool_error(desk) -> None:
    async with create_connected_server_and_client_session(desk) as client:
        res = await client.call_tool(
            "price_bond",
            {
                "bond": BOND,
                "valuation_date": "2025-06-02",
                "flat_yield_pct": 4.4,
                "curve": [{"tenor_years": 1, "rate_pct": 4}],
            },
        )
    assert res.isError
    assert "exactly one" in res.content[0].text


async def test_desk_policy_and_fix_tools(desk) -> None:
    async with create_connected_server_and_client_session(desk) as client:
        pol = await client.call_tool(
            "check_policy",
            {"tool": "create_trade", "actor_kind": "llm", "role": "trader", "notional_usd": 5e7},
        )
        built = await client.call_tool(
            "build_fix_order",
            {"isin": "US91282CJL54", "side": "BUY", "quantity": 25000000, "price": 99.1},
        )
        assert built.structuredContent is not None
        checked = await client.call_tool(
            "validate_fix_order", {"message": built.structuredContent["fix"]}
        )
    assert pol.structuredContent is not None
    assert pol.structuredContent["decision"] == "RequireHumanApproval"
    assert checked.structuredContent is not None
    assert checked.structuredContent["valid"] is True


async def test_desk_resources_and_prompts(desk) -> None:
    async with create_connected_server_and_client_session(desk) as client:
        uris = {str(r.uri) for r in (await client.list_resources()).resources}
        prompts = {p.name for p in (await client.list_prompts()).prompts}
        policy = await client.read_resource("bondfoundry://desk/policy")
        prompt = await client.get_prompt("pre_trade_check", {})
    assert {
        "bondfoundry://desk/policy",
        "bondfoundry://desk/tools",
        "bondfoundry://desk/aigf-mapping",
        "bondfoundry://desk/model",
    } <= uris
    assert {"price_and_risk", "pre_trade_check", "explain_control"} <= prompts
    assert json.loads(policy.contents[0].text)["materiality_usd"]  # type: ignore[union-attr]
    assert "check_policy" in prompt.messages[0].content.text  # type: ignore[union-attr]


async def test_desk_server_over_stdio_subprocess() -> None:
    """The real console entry point speaks MCP over stdio with nothing else on stdout."""
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "BONDFOUNDRY_ACTOR_ID", "BONDFOUNDRY_TENANT_ID")
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bondfoundry.mcp_server.main", "--mode", "desk"],
        cwd=str(REPO_ROOT),
        env={**clean_env, "PYTHONUNBUFFERED": "1"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        assert init.serverInfo.name == "bondfoundry-desk"
        from bondfoundry import __version__

        assert init.serverInfo.version == __version__
        tools = await session.list_tools()
        assert {t.name for t in tools.tools} == DESK_TOOLS
        res = await session.call_tool("list_governed_tools", {})
        assert not res.isError


async def test_governed_server_tool_metadata_tracks_tiers() -> None:
    """Annotations on the governed server are derived from the policy tier registry."""
    from bondfoundry.mcp_server.server import build_app, build_http_app
    from bondfoundry_policy import TOOL_TIER, Tier

    mcp = build_app()
    tools = {t.name: t for t in mcp._tool_manager.list_tools()}
    assert {"price_bond", "create_trade", "purge_trades"} <= set(tools)
    for name, tool in tools.items():
        tier = TOOL_TIER[name]
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is (tier is Tier.T0), name
        assert tool.annotations.destructiveHint is (tier is Tier.T3), name
        assert f"Tier {tier.value}" in (tool.description or ""), name
    # The served HTTP app carries the identity middleware and a health route.
    app = build_http_app(mcp)
    assert any(getattr(r, "path", None) == "/healthz" for r in app.router.routes)
    assert app.user_middleware, "identity middleware must be on the served app"


def test_cli_rejects_unknown_mode() -> None:
    from bondfoundry.mcp_server.main import run

    with pytest.raises(SystemExit):
        run(["--mode", "nope"])


async def test_governed_bootstrap_gate_and_audit(monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, Mock

    from bondfoundry.mcp_server import gate, tools
    from bondfoundry_policy import PolicyConfig
    from mcp.server.fastmcp import FastMCP

    args = {
        "valuation_date": "2024-01-15",
        "source": "example",
        "par_curve": {"quotes": [{"months": 24, "rate_pct": "5"}, {"months": 12, "rate_pct": "3"}]},
    }
    async with create_connected_server_and_client_session(build_desk_app()._mcp_server) as client:
        expected = await client.call_tool("bootstrap_curve", args)
        assert not expected.isError

    session = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(tools, "_session_factory", lambda: factory)
    enforce = AsyncMock()
    monkeypatch.setattr(tools, "enforce", enforce)
    audit = AsyncMock()
    monkeypatch.setattr(gate, "_add_chained", audit)
    compute = Mock(wraps=tools.analytics.bootstrap_curve)
    monkeypatch.setattr(tools.analytics, "bootstrap_curve", compute)
    monkeypatch.setenv(
        "BONDFOUNDRY_SESSION_SECRET",
        "test-only-secret-0123456789abcdef0123456789abcdef",
    )
    app = FastMCP("test")
    tools.register_tools(app, Mock(spec=PolicyConfig))
    request = {**args, "portfolio_id": "demo"}
    async with create_connected_server_and_client_session(app._mcp_server) as client:
        enforce.side_effect = gate.PolicyViolation({"policy_violation": {"reason": "denied"}})
        denied = await client.call_tool("bootstrap_curve", request)
        assert denied.isError and "denied" in str(denied.content)
        enforce.side_effect = None
        envelope = {"requires_human_approval": True}
        enforce.return_value = SimpleNamespace(envelope=envelope)
        pending = await client.call_tool("bootstrap_curve", request)
        assert pending.structuredContent == envelope
        compute.assert_not_called()
        audit.assert_not_awaited()

        actor = SimpleNamespace(id="test", kind=SimpleNamespace(value="HUMAN"))
        enforce.return_value = SimpleNamespace(envelope=None, actor=actor, tenant_id="tenant")
        allowed = await client.call_tool("bootstrap_curve", request)
        assert not allowed.isError, allowed.content
        assert allowed.structuredContent == expected.structuredContent
        assert enforce.await_count == 3
        params = enforce.await_args.kwargs
        assert params["tool"] == "bootstrap_curve" and params["portfolio_id"] == "demo"
        assert params["request_payload"]["par_curve"]["quotes"] == args["par_curve"]["quotes"]
        audit.assert_awaited_once()
        event = audit.await_args.args[1]
        assert event.event_type == gate.AuditEventType.TOOL_ALLOW
        assert event.tool == "bootstrap_curve" and event.result == allowed.structuredContent
        session.commit.assert_awaited()

        compute.side_effect = ValueError("no solution")
        failed = await client.call_tool("bootstrap_curve", request)
        assert failed.isError and "no solution" in str(failed.content)
        assert audit.await_args.args[1].event_type == gate.AuditEventType.TOOL_FAIL
        session.rollback.assert_awaited_once()


async def test_governed_create_trade_llm_actor_routes_to_approval(monkeypatch) -> None:
    """With an llm: actor holding trader access, above-materiality create_trade routes to HITL."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from bondfoundry.mcp_server import auth, gate, tools
    from bondfoundry_policy import PolicyReason, SessionAggregateLedger, load_policy_config
    from mcp.server.fastmcp import FastMCP

    session = AsyncMock()
    session.add = MagicMock()
    actor = SimpleNamespace(
        id="llm:claude-code", kind=SimpleNamespace(value="llm"), tenant_id="demo"
    )
    role_row = SimpleNamespace(role=SimpleNamespace(value="trader"))
    actor_result = MagicMock()
    actor_result.scalar_one_or_none.return_value = actor
    role_result = MagicMock()
    role_result.scalar_one_or_none.return_value = role_row
    session.execute.side_effect = [actor_result, role_result]

    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(tools, "_session_factory", lambda: factory)
    audit = AsyncMock()
    monkeypatch.setattr(gate, "_add_chained", audit)
    ledger = SessionAggregateLedger()
    monkeypatch.setattr(gate, "default_ledger", lambda: ledger)

    monkeypatch.setenv(
        "BONDFOUNDRY_SESSION_SECRET",
        "test-only-secret-0123456789abcdef0123456789abcdef",
    )
    app = FastMCP("test")
    tools.register_tools(app, load_policy_config(REPO_ROOT / "config" / "policy.yaml"))
    tok_actor = auth.actor_id_var.set("llm:claude-code")
    tok_tenant = auth.tenant_id_var.set("demo")
    try:
        async with create_connected_server_and_client_session(app._mcp_server) as client:
            res = await client.call_tool(
                "create_trade",
                {
                    "portfolio_id": "demo:treasury",
                    "isin": "US912828XH49",
                    "side": "BUY",
                    "quantity": "2000000",
                    "price": "96.75",
                    "trade_date": "2025-06-02",
                    "rationale": "Duration extension above materiality",
                },
            )
    finally:
        auth.actor_id_var.reset(tok_actor)
        auth.tenant_id_var.reset(tok_tenant)

    assert not res.isError and res.structuredContent is not None
    assert res.structuredContent["requires_human_approval"] is True
    assert (
        res.structuredContent["policy_violation"]["reason"]
        == PolicyReason.MATERIALITY_OVER_THRESHOLD.value
    )
    audit.assert_awaited_once()
    event = audit.await_args.args[1]
    assert event.actor_id == "llm:claude-code"
    assert event.event_type == gate.AuditEventType.APPROVAL_REQUESTED


async def test_governed_stdio_seeded_postgres_roundtrip() -> None:
    """Seeded Postgres + llm: actor over governed stdio: list_positions and HITL create_trade."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.skip("needs DATABASE_URL pointing at Postgres")
    sync_url = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    try:
        with create_engine(sync_url, connect_args={"connect_timeout": 2}).connect() as conn:
            conn.execute(text("select 1"))
    except Exception:
        pytest.skip("Postgres is not reachable")

    from alembic import command
    from alembic.config import Config
    from bondfoundry.models import Actor, ActorKind, ActorPortfolioAccess, PortfolioRole
    from bondfoundry.scripts.seed import _seed

    engine_dir = REPO_ROOT / "packages" / "bondfoundry_engine"
    command.upgrade(Config(str(engine_dir / "alembic.ini")), "head")
    await _seed(demo_book=True)

    async_engine = create_async_engine(
        sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    try:
        async with (
            async_sessionmaker(async_engine, expire_on_commit=False)() as session,
            session.begin(),
        ):
            if await session.get(Actor, "llm:claude-code") is None:
                session.add(
                    Actor(
                        id="llm:claude-code",
                        kind=ActorKind.LLM,
                        display_name="Claude Code",
                        tenant_id="demo",
                    )
                )
                await session.flush()
            existing_access = await session.get(
                ActorPortfolioAccess, ("llm:claude-code", "demo:treasury")
            )
            if existing_access is None:
                session.add(
                    ActorPortfolioAccess(
                        actor_id="llm:claude-code",
                        portfolio_id="demo:treasury",
                        role=PortfolioRole.TRADER,
                    )
                )
    finally:
        await async_engine.dispose()

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bondfoundry.mcp_server.main", "--mode", "governed", "--transport", "stdio"],
        cwd=str(REPO_ROOT),
        env={
            "BONDFOUNDRY_SESSION_SECRET": "test-only-secret-0123456789abcdef0123456789abcdef",
            **os.environ,
            "PYTHONUNBUFFERED": "1",
            "BONDFOUNDRY_ACTOR_ID": "llm:claude-code",
            "BONDFOUNDRY_TENANT_ID": "demo",
        },
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        assert init.serverInfo.name == "bondfoundry-engine"

        def _as_items(res: object) -> list[dict[str, object]]:
            sc = getattr(res, "structuredContent", None)
            if isinstance(sc, dict) and isinstance(sc.get("result"), list):
                return list(sc["result"])
            parsed = [json.loads(c.text) for c in getattr(res, "content", [])]
            return parsed[0] if len(parsed) == 1 and isinstance(parsed[0], list) else parsed

        pos_res = await session.call_tool("list_positions", {"portfolio_id": "demo:treasury"})
        assert not pos_res.isError, pos_res.content
        positions = _as_items(pos_res)
        assert len(positions) > 0

        trade_res = await session.call_tool(
            "create_trade",
            {
                "portfolio_id": "demo:treasury",
                "isin": "US912828XH49",
                "side": "BUY",
                "quantity": "2000000",
                "price": "96.75",
                "trade_date": "2025-06-02",
                "rationale": "Plugin governed stdio smoke test",
            },
        )
        assert not trade_res.isError and trade_res.structuredContent is not None
        assert trade_res.structuredContent["requires_human_approval"] is True

        audit_res = await session.call_tool(
            "query_audit",
            {"actor_id": "llm:claude-code", "tool_name": "create_trade", "limit": 5},
        )
        assert not audit_res.isError, audit_res.content
        events = _as_items(audit_res)
        assert any(e["event_type"] == "APPROVAL_REQUESTED" for e in events), events
