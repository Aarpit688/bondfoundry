"""OpenAI Agents SDK + BondFoundry desk MCP server.

    uv run --with openai-agents python examples/integrations/openai_agents/desk_agent.py --smoke
    OPENAI_API_KEY=... uv run --with openai-agents python examples/integrations/openai_agents/desk_agent.py

``--smoke`` needs no API key: it starts the MCP server over stdio through the
SDK's ``MCPServerStdio``, lists the tools and calls two of them directly.
Without ``--smoke`` an Agent prices a bond and checks a trade against the
policy gate, using whatever OpenAI model the SDK defaults to (override with
OPENAI_MODEL).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from agents import Agent, Runner
from agents.mcp import MCPServerStdio

# The server runs in the repo's own environment (mcp 1.x), independent of the
# framework's dependencies. Once bondfoundry-engine is on PyPI this can be
# `uvx --from bondfoundry-engine bondfoundry-mcp --mode desk`.
REPO = Path(__file__).resolve().parents[3]

SERVER = {
    "command": "uv",
    "args": ["run", "--quiet", "--directory", str(REPO), "bondfoundry-mcp", "--mode", "desk"],
}

BOND = {"coupon_pct": 4.25, "maturity_date": "2033-11-15", "isin": "US91282CJL55"}

PROMPT = (
    "As of 2025-06-02, price the UST 4.25% 15-Nov-2033 (US91282CJL55) at a flat 4.40% yield "
    "and give DV01 for 10mm face. Then check whether an LLM agent with the trader role may book "
    "a 25mm BUY at 99.25 via create_trade, quoting the rule text if not."
)


def _structured(result: object) -> dict:
    # mcp 1.x exposes `structuredContent`; mcp 2.x renamed it `structured_content`.
    return getattr(result, "structured_content", None) or getattr(result, "structuredContent", {})


async def smoke() -> None:
    async with MCPServerStdio(
        params=SERVER, name="bondfoundry-desk", cache_tools_list=True
    ) as server:
        tools = await server.list_tools()
        print(f"{len(tools)} tools:", ", ".join(t.name for t in tools))
        price = await server.call_tool(
            "price_bond", {"bond": BOND, "valuation_date": "2025-06-02", "flat_yield_pct": 4.4}
        )
        print("price_bond ->", json.dumps(_structured(price)))
        gate = await server.call_tool(
            "check_policy",
            {
                "tool": "create_trade",
                "actor_kind": "llm",
                "role": "trader",
                "notional_usd": 24812500,
            },
        )
        print("check_policy ->", _structured(gate)["decision"])


async def run_agent() -> None:
    async with MCPServerStdio(
        params=SERVER, name="bondfoundry-desk", cache_tools_list=True
    ) as server:
        agent = Agent(
            name="Fixed-income analyst",
            instructions=(
                "You support a buy-side fixed-income desk. Use the bondfoundry tools for every "
                "number; never compute prices yourself. State the valuation date and that results "
                "are model analytics, not a quote or a recommendation."
            ),
            mcp_servers=[server],
            **({"model": os.environ["OPENAI_MODEL"]} if os.environ.get("OPENAI_MODEL") else {}),
        )
        result = await Runner.run(agent, PROMPT)
        print(result.final_output)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--smoke", action="store_true", help="no LLM call; exercise the MCP wiring only"
    )
    args = ap.parse_args()
    if not args.smoke and not os.environ.get("OPENAI_API_KEY"):
        sys.exit("set OPENAI_API_KEY or pass --smoke")
    asyncio.run(smoke() if args.smoke else run_agent())
