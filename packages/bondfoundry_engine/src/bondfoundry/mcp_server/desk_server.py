"""BondFoundry *desk* MCP server — stateless analytics + governance, no database.

Two MCP servers ship in ``bondfoundry-engine``:

``--mode governed`` (default for ``docker compose``)
    The engine boundary the BondFoundry agent drives. Postgres-backed;
    every call passes the policy gate and lands in the hash-chained
    audit log. Instruments, positions and trades come from the book.

``--mode desk`` (this module)
    A zero-setup server for Claude Desktop / Claude Code / Cursor /
    VS Code and agent frameworks. Every tool is a read-only pure function
    over its inputs: bond analytics on the engine's pricing + risk code,
    policy-gate dry runs, the FINOS AIGF v2.0 mapping, audit-chain
    verification and FIX 4.4 order validation. Nothing is booked, stored
    or sent anywhere — there is no write path to reach.

Run it with ``bondfoundry-mcp --mode desk`` (stdio) or
``bondfoundry-mcp --mode desk --transport streamable-http --port 8765``.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field, StrictInt

from .. import __version__
from ..desk import analytics, fix, governance
from ..desk.analytics import MAX_BATCH_POSITIONS, BondTerms, CurveNode, MarketInput, ParCurve

SERVER_NAME = "bondfoundry-desk"

SERVER_INSTRUCTIONS = """\
BondFoundry desk tools for buy-side fixed income. All tools are read-only and stateless.

Analytics: pass bond terms (coupon_pct in percent, maturity_date, frequency, day_count) and
`curve` nodes (tenor_years + rate_pct) or `flat_yield_pct`. For pricing, risk and scenarios,
`par_curve` (quotes of months + rate_pct) is a third alternative. Prices are per 100 face;
DV01 and scenario P&L are in bond currency on the `notional` you pass (face amount).
Always state the valuation date and that numbers come from the BondFoundry model; they are
analytics, not trading advice or a firm quote.

Governance: use check_policy before proposing a trade or a destructive action to show the
user which tier it falls in and whether it would need human approval. Quote `rule_text`
verbatim when the decision is not Allow. Use aigf_lookup for FINOS AIGF v2.0 questions.
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

ValuationDate = Annotated[date, Field(description="Valuation / trade date (YYYY-MM-DD).")]
Notional = Annotated[
    Decimal,
    Field(gt=0, description="Position face amount in bond currency (e.g. 10000000 for 10mm)."),
]
CurveArg = Annotated[
    list[CurveNode] | None,
    Field(
        description=(
            "Curve nodes as [{tenor_years, rate_pct}], e.g. "
            '[{"tenor_years":2,"rate_pct":3.9},{"tenor_years":10,"rate_pct":4.45}]. '
            "Use only one market input."
        )
    ),
]
FlatYieldArg = Annotated[
    Decimal | None, Field(description="Flat yield in percent, instead of a curve (e.g. 4.5).")
]


def _market(
    curve: list[CurveNode] | None, flat_yield_pct: Decimal | None, par_curve: ParCurve | None = None
) -> MarketInput:
    return MarketInput(curve=curve, flat_yield_pct=flat_yield_pct, par_curve=par_curve)


def build_desk_app(
    host: str = "127.0.0.1",
    port: int = 8765,
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "WARNING",
) -> FastMCP:
    """Construct the desk FastMCP app (tools, resources, prompts)."""
    mcp = FastMCP(
        name=SERVER_NAME,
        instructions=SERVER_INSTRUCTIONS,
        website_url="https://github.com/esploro-group/bondfoundry",
        host=host,
        port=port,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        log_level=log_level,
    )
    # Report the BondFoundry version in serverInfo (FastMCP defaults to the SDK's).
    mcp._mcp_server.version = __version__

    # ------------------------------------------------------------------
    # Bond analytics
    # ------------------------------------------------------------------

    @mcp.tool(
        name="bootstrap_curve",
        title="Bootstrap a discount curve",
        annotations=READ_ONLY,
        description=(
            "Compute continuous zeros, discount factors and interval forwards from "
            "semiannual par yields at month tenors. Rates are in percent."
        ),
    )
    def bootstrap_curve(
        par_curve: ParCurve,
        valuation_date: ValuationDate,
        currency: str = "USD",
        source: str = "manual",
    ) -> dict[str, Any]:
        return analytics.bootstrap_curve(par_curve, valuation_date, currency, source)

    @mcp.tool(
        name="price_bond",
        title="Price a bond",
        annotations=READ_ONLY,
        description=(
            "Clean price, dirty price, accrued interest (all per 100 face) and yield to "
            "maturity for a fixed-rate or zero-coupon bullet bond, discounted off a curve or "
            "a flat yield. QuantLib cross-checks support only zero curves or flat yields."
        ),
    )
    def price_bond(
        bond: BondTerms,
        valuation_date: ValuationDate,
        curve: CurveArg = None,
        flat_yield_pct: FlatYieldArg = None,
        par_curve: ParCurve | None = None,
        settlement_date: Annotated[
            date | None,
            Field(description="Override settlement (default: the currency's regular settlement)."),
        ] = None,
        quantlib_cross_check: Annotated[
            bool, Field(description="Also price with QuantLib (needs the quantlib extra).")
        ] = False,
    ) -> dict[str, Any]:
        return analytics.price(
            bond,
            _market(curve, flat_yield_pct, par_curve),
            valuation_date,
            settlement_date=settlement_date,
            quantlib_cross_check=quantlib_cross_check,
        )

    @mcp.tool(
        name="yield_from_price",
        title="Yield from clean price",
        annotations=READ_ONLY,
        description="Yield to maturity (percent) implied by a clean price per 100 face.",
    )
    def yield_from_price(
        bond: BondTerms,
        clean_price: Annotated[
            Decimal, Field(gt=0, description="Clean price per 100 face, e.g. 98.75.")
        ],
        valuation_date: ValuationDate,
        settlement_date: Annotated[
            date | None, Field(description="Default: the currency's regular settlement.")
        ] = None,
    ) -> dict[str, Any]:
        return analytics.yield_from_price(bond, clean_price, valuation_date, settlement_date)

    @mcp.tool(
        name="bond_spreads",
        title="Bond spreads from clean price",
        annotations=READ_ONLY,
        description=(
            "G- and Z-spread in bp over the supplied government curve or flat yield; "
            "I-spread only with swap_market. G and I use interpolated rates at maturity. "
            "Supply annual rates in percent on the bond's day count for both curves."
        ),
    )
    def bond_spreads(
        bond: BondTerms,
        clean_price: Annotated[Decimal, Field(gt=0, description="Clean price per 100 face.")],
        valuation_date: ValuationDate,
        curve: CurveArg = None,
        flat_yield_pct: FlatYieldArg = None,
        curve_name: str | None = None,
        source: str | None = None,
        curve_date: date | None = None,
        swap_market: MarketInput | None = None,
        settlement_date: Annotated[
            date | None, Field(description="Default: the currency's regular settlement.")
        ] = None,
    ) -> dict[str, Any]:
        market = MarketInput(
            curve=curve,
            flat_yield_pct=flat_yield_pct,
            curve_name=curve_name,
            source=source,
            curve_date=curve_date,
        )
        return analytics.spreads(
            bond,
            market,
            valuation_date,
            clean_price,
            swap_market=swap_market,
            settlement_date=settlement_date,
        )

    @mcp.tool(
        name="bond_risk",
        title="Bond risk (DV01, CS01, duration, convexity, KRDs)",
        annotations=READ_ONLY,
        description=(
            "Rate risk on a position by full-precision central differences: dirty market value, "
            "DV01 per 1bp parallel shift and spread_dv01 (CS01) per 1bp of discount spread "
            "in bond currency, modified duration, convexity, and "
            "optional key-rate durations (one bucket per curve node; they sum to the DV01)."
        ),
    )
    def bond_risk(
        bond: BondTerms,
        valuation_date: ValuationDate,
        curve: CurveArg = None,
        flat_yield_pct: FlatYieldArg = None,
        par_curve: ParCurve | None = None,
        notional: Notional = Decimal("1000000"),
        include_key_rate_durations: Annotated[
            bool, Field(description="Bucket DV01 by curve node (slower).")
        ] = False,
    ) -> dict[str, Any]:
        return analytics.risk(
            bond,
            _market(curve, flat_yield_pct, par_curve),
            valuation_date,
            notional=notional,
            include_key_rate_durations=include_key_rate_durations,
        )

    @mcp.tool(
        name="batch_risk",
        title="Batch pricing and risk for a list of positions",
        annotations=READ_ONLY,
        description=(
            "Price and compute rate risk (clean/dirty price, accrued interest, YTM, market value, "
            "DV01, modified duration, convexity, optional shift ladder) for a list of bond "
            f"positions (capped at {MAX_BATCH_POSITIONS} rows per call). Accepts the CLI CSV "
            "columns (isin, coupon_pct, maturity_date, issue_date, frequency, day_count, currency, "
            "face_value, notional) and exactly one of `curve`, per-currency `curves`, or "
            "`flat_yield_pct`. Returns one row per position with an `error` field for rows that "
            "fail, plus totals by currency."
        ),
    )
    def batch_risk(
        positions: Annotated[
            list[dict[str, Any]],
            Field(
                min_length=1,
                max_length=MAX_BATCH_POSITIONS,
                description=(
                    f"List of at most {MAX_BATCH_POSITIONS} position objects with columns "
                    "(isin, coupon_pct, maturity_date, issue_date, frequency, day_count, "
                    "currency, face_value, notional)."
                ),
            ),
        ],
        valuation_date: ValuationDate,
        curve: CurveArg = None,
        curves: Annotated[
            dict[str, list[CurveNode]] | None,
            Field(
                description=(
                    "Per-currency curve nodes keyed by ISO 4217 currency code, e.g. "
                    '{"USD": [{"tenor_years": 2, "rate_pct": 4.45}], "EUR": [...]}. '
                    "Provide this OR `curve` OR `flat_yield_pct`."
                )
            ),
        ] = None,
        flat_yield_pct: FlatYieldArg = None,
        include_shift_ladder: Annotated[
            bool, Field(description="Also compute ±10/25/50/100bp P&L columns per row.")
        ] = False,
    ) -> dict[str, Any]:
        return analytics.batch_risk(
            positions,
            valuation_date,
            curve=curve,
            curves=curves,
            flat_yield_pct=flat_yield_pct,
            include_shift_ladder=include_shift_ladder,
        )

    @mcp.tool(
        name="bond_cashflows",
        title="Cashflow schedule",
        annotations=READ_ONLY,
        description="Remaining coupon and principal cashflows after settlement, per face value.",
    )
    def bond_cashflows(
        bond: BondTerms,
        valuation_date: ValuationDate,
        settlement_date: Annotated[
            date | None, Field(description="Default: the currency's regular settlement.")
        ] = None,
    ) -> dict[str, Any]:
        return analytics.cashflows(bond, valuation_date, settlement_date)

    @mcp.tool(
        name="run_scenario",
        title="Curve-shock scenario P&L",
        annotations=READ_ONLY,
        description=(
            "Full-revaluation P&L of a curve shock on a position, plus the shocked curve. "
            "parallel shifts every node by shift_bp; twist pivots at 15Y (positive shift_bp "
            "lowers the short end and raises the long end); butterfly moves the 2-10Y belly "
            "against the wings."
        ),
    )
    def run_scenario(
        bond: BondTerms,
        valuation_date: ValuationDate,
        curve: CurveArg = None,
        flat_yield_pct: FlatYieldArg = None,
        par_curve: ParCurve | None = None,
        shift_type: Annotated[
            Literal["parallel", "twist", "butterfly"], Field(description="Shape of the shock.")
        ] = "parallel",
        shift_bp: Annotated[
            int, Field(ge=-1000, le=1000, description="Shock size in basis points (+ = rates up).")
        ] = 100,
        notional: Notional = Decimal("1000000"),
    ) -> dict[str, Any]:
        return analytics.scenario(
            bond,
            _market(curve, flat_yield_pct, par_curve),
            valuation_date,
            shift_type,
            shift_bp,
            notional,
        )

    @mcp.tool(
        name="run_shift_ladder",
        title="Parallel shift ladder",
        annotations=READ_ONLY,
        description="P&L across a fan of parallel shifts (default -100,-50,-25,-10,+10,+25,+50,+100 bp).",
    )
    def run_shift_ladder(
        bond: BondTerms,
        valuation_date: ValuationDate,
        curve: CurveArg = None,
        flat_yield_pct: FlatYieldArg = None,
        par_curve: ParCurve | None = None,
        shifts_bp: Annotated[
            list[StrictInt] | None,
            Field(min_length=1, description="Custom shifts in bp, e.g. [-200, -100, 100, 200]."),
        ] = None,
        notional: Notional = Decimal("1000000"),
    ) -> dict[str, Any]:
        return analytics.shift_ladder(
            bond, _market(curve, flat_yield_pct, par_curve), valuation_date, shifts_bp, notional
        )

    @mcp.tool(
        name="interpolate_curve",
        title="Interpolate a curve",
        annotations=READ_ONLY,
        description="Rate (percent) and discount factor at a tenor on a zero or par curve.",
    )
    def interpolate_curve(
        tenor_years: Annotated[Decimal, Field(gt=0, description="Tenor in years, e.g. 7.5.")],
        valuation_date: ValuationDate,
        curve: CurveArg = None,
        par_curve: ParCurve | None = None,
    ) -> dict[str, Any]:
        return analytics.interpolate(_market(curve, None, par_curve), tenor_years, valuation_date)

    # ------------------------------------------------------------------
    # Governance
    # ------------------------------------------------------------------

    @mcp.tool(
        name="check_policy",
        title="Policy gate dry run",
        annotations=READ_ONLY,
        description=(
            "Dry-run the BondFoundry policy gate: would this actor be allowed to call this tool "
            "for this notional? Returns Allow / RequireHumanApproval / RequireDualHumanApproval / "
            "Deny with the verbatim rule text, the tier, and the FINOS AIGF v2.0 references. "
            "Reads config/policy.yaml (or BONDFOUNDRY_POLICY_FILE). Records nothing."
        ),
    )
    def check_policy(
        tool: Annotated[
            str,
            Field(
                description="Governed tool name, e.g. create_trade, purge_trades (see list_governed_tools)."
            ),
        ],
        actor_kind: Annotated[
            Literal["human", "llm", "engine"],
            Field(
                description="Who is acting: a human user, an LLM agent, or an engine/FIX process."
            ),
        ],
        role: Annotated[
            Literal["viewer", "trader", "manager"] | None,
            Field(description="Actor's role on the portfolio."),
        ] = None,
        notional_usd: Annotated[
            Decimal | None, Field(ge=0, description="USD notional of the action, if any.")
        ] = None,
        portfolio_id: Annotated[
            str | None,
            Field(description="Portfolio id for per-portfolio overrides, e.g. demo:treasury."),
        ] = None,
        rationale: Annotated[
            str | None, Field(description="Recorded rationale, if the actor supplied one.")
        ] = None,
    ) -> dict[str, Any]:
        return governance.check_policy(
            tool, actor_kind, role, notional_usd, portfolio_id, rationale
        )

    @mcp.tool(
        name="list_governed_tools",
        title="Governed tool catalogue",
        annotations=READ_ONLY,
        description=(
            "Every tool the governed BondFoundry server routes through the policy gate, with its "
            "reversibility tier (T0-T3) and FINOS AIGF v2.0 controls and risks."
        ),
    )
    def list_governed_tools() -> dict[str, Any]:
        return {"tools": governance.governed_tools(), "tiers": governance.TIER_MEANING}

    @mcp.tool(
        name="aigf_lookup",
        title="FINOS AIGF v2.0 lookup",
        annotations=READ_ONLY,
        description=(
            "Look up a FINOS AI Governance Framework v2.0 id (e.g. AIR-SEC-24, AIR-DET-21) or a "
            "keyword (e.g. 'audit', 'prompt injection') in BondFoundry's control mapping: where it "
            "lives in code, which eval cases cover it, cross-framework references (NIST AI RMF, "
            "EU AI Act, ISO 42001, ...) and which tools are tagged with it."
        ),
    )
    def aigf_lookup(
        query: Annotated[str, Field(min_length=2, description="AIR-* id or keyword.")],
    ) -> dict[str, Any]:
        return governance.aigf_lookup(query)

    @mcp.tool(
        name="verify_audit_chain",
        title="Verify audit hash chain",
        annotations=READ_ONLY,
        description=(
            "Recompute the sha256 hash chain over exported audit_events rows (JSON objects with "
            "id, tenant_id, prev_hash, row_hash and the canonical fields) and report, per tenant, "
            "whether the chain is intact and the first row where it diverges."
        ),
    )
    def verify_audit_chain(
        rows: Annotated[
            list[dict[str, Any]], Field(min_length=1, description="Exported audit_events rows.")
        ],
    ) -> dict[str, Any]:
        return governance.verify_audit_chain(rows)

    # ------------------------------------------------------------------
    # FIX
    # ------------------------------------------------------------------

    @mcp.tool(
        name="validate_fix_order",
        title="Validate a FIX NewOrderSingle",
        annotations=READ_ONLY,
        description=(
            "Strictly validate a FIX 4.4 NewOrderSingle (35=D) the way the BondFoundry FIX "
            "acceptor does (unknown tags, missing tags, bad decimals and non-ISIN symbols are "
            "rejected), and show how the gateway would translate it into a governed create_trade. "
            "Accepts SOH-, '|' or '^'-delimited messages."
        ),
    )
    def validate_fix_order(
        message: Annotated[str, Field(min_length=10, description="Raw FIX message.")],
    ) -> dict[str, Any]:
        cfg, _ = governance.policy_config()
        return fix.validate_new_order(message, materiality_usd=cfg.materiality_usd)

    @mcp.tool(
        name="build_fix_order",
        title="Build a FIX NewOrderSingle",
        annotations=READ_ONLY,
        description=(
            "Build a well-formed FIX 4.4 NewOrderSingle for a bond (ISIN in tags 55/48, 22=4). "
            "Limit order when price is given, market order otherwise. Nothing is sent."
        ),
    )
    def build_fix_order(
        isin: Annotated[str, Field(min_length=12, max_length=12, description="12-char ISIN.")],
        side: Annotated[Literal["BUY", "SELL"], Field(description="Order side.")],
        quantity: Annotated[Decimal, Field(gt=0, description="Face amount (OrderQty, tag 38).")],
        price: Annotated[
            Decimal | None, Field(gt=0, description="Limit price per 100 face (tag 44).")
        ] = None,
        cl_ord_id: Annotated[str, Field(description="Client order id (tag 11).")] = "ORD-1",
        sender_comp_id: Annotated[str, Field(description="SenderCompID (tag 49).")] = "OMS01",
    ) -> dict[str, Any]:
        return fix.build_new_order(
            isin, side, quantity, price, cl_ord_id=cl_ord_id, sender_comp_id=sender_comp_id
        )

    # ------------------------------------------------------------------
    # Resources
    # ------------------------------------------------------------------

    @mcp.resource(
        "bondfoundry://desk/policy",
        name="policy",
        description="The active policy file (materiality, rationale thresholds, LLM blocklist, clause text).",
        mime_type="application/json",
    )
    def policy_resource() -> str:
        cfg, source = governance.policy_config()
        return json.dumps(
            {
                "source": source,
                "materiality_usd": str(cfg.materiality_usd),
                "require_rationale_above_usd": str(cfg.require_rationale_above_usd),
                "llm_blocked_tools": sorted(cfg.llm_blocked_tools),
                "portfolio_materiality_overrides": {
                    k: str(v) for k, v in cfg.portfolio_materiality_overrides.items()
                },
                "clauses": {k.value: v.to_payload() for k, v in cfg.clauses.items()},
            },
            indent=2,
        )

    @mcp.resource(
        "bondfoundry://desk/tools",
        name="governed-tools",
        description="Governed tool catalogue with tiers and FINOS AIGF v2.0 references.",
        mime_type="application/json",
    )
    def tools_resource() -> str:
        return json.dumps({"tools": governance.governed_tools()}, indent=2)

    @mcp.resource(
        "bondfoundry://desk/aigf-mapping",
        name="aigf-mapping",
        description="BondFoundry's FINOS AIGF v2.0 risk/mitigation → code mapping (Markdown).",
        mime_type="text/markdown",
    )
    def aigf_mapping_resource() -> str:
        from bondfoundry_finos.mapping import render_markdown

        return render_markdown()

    @mcp.resource(
        "bondfoundry://desk/model",
        name="model-notes",
        description="Pricing model assumptions behind every analytics number.",
        mime_type="text/markdown",
    )
    def model_resource() -> str:
        return analytics.__doc__ or ""

    # ------------------------------------------------------------------
    # Prompts
    # ------------------------------------------------------------------

    @mcp.prompt(
        name="price_and_risk",
        title="Price and risk a bond",
        description="Price a bond, compute DV01/duration and a ±100bp ladder, and summarise.",
    )
    def price_and_risk_prompt(
        description: str = "UST 4.25% 15-Nov-2033, semiannual ACT/ACT",
        valuation_date: str = "",
        yield_or_curve: str = "flat 4.40%",
        notional: str = "10,000,000",
    ) -> str:
        when = valuation_date or "today"
        return (
            f"Using the bondfoundry desk tools, analyse {description} for a {notional} face "
            f"position as of {when}, discounting off {yield_or_curve}.\n"
            "1. price_bond (include quantlib_cross_check if available).\n"
            "2. bond_risk with include_key_rate_durations=true.\n"
            "3. run_shift_ladder.\n"
            "Present a compact table: clean/dirty/accrued/YTM, DV01, modified duration, "
            "convexity, ladder P&L. State the model assumptions from the result's `model` field. "
            "These are analytics, not a quote or a recommendation."
        )

    @mcp.prompt(
        name="pre_trade_check",
        title="Pre-trade governance check",
        description="Check whether a proposed trade would pass the policy gate, and why.",
    )
    def pre_trade_check_prompt(
        trade: str = "BUY 25,000,000 US91282CJL55 at 99.10 for demo:treasury",
        actor: str = "llm agent",
        role: str = "trader",
    ) -> str:
        return (
            f"A {actor} with role {role} proposes: {trade}.\n"
            "Estimate the USD notional, then call check_policy for tool=create_trade. "
            "Report the decision, tier, and quote rule_text verbatim if it is not Allow. "
            "If it needs approval, say who must approve and what rationale must be recorded. "
            "Finish with the FINOS AIGF v2.0 controls in framework_ref."
        )

    @mcp.prompt(
        name="explain_control",
        title="Explain an AIGF control",
        description="Explain how BondFoundry implements a FINOS AIGF v2.0 risk or mitigation.",
    )
    def explain_control_prompt(air_id: str = "AIR-SEC-24") -> str:
        return (
            f"Call aigf_lookup for {air_id}. Explain in plain language what the risk/mitigation "
            "is, where BondFoundry implements it (file paths), which eval cases cover it, which "
            "tools are tagged with it, and the cross-framework equivalents. Do not claim FINOS "
            "endorsement; BondFoundry is an independent implementation."
        )

    return mcp


__all__ = ["SERVER_INSTRUCTIONS", "SERVER_NAME", "build_desk_app"]
