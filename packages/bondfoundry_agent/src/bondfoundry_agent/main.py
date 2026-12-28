"""FastAPI app for the BondFoundry agent service.

Endpoints:

- ``POST /sessions``                          create a chat session (allocates an ``llm:*`` actor)
- ``POST /chat``                              single-turn chat
- ``POST /chat/stream``                       SSE-stream agent turn events
- ``POST /approvals``                         queue an engine-signed envelope held for a gateway
- ``POST /approvals/{id}/resolve``            human approve/reject; replays the original tool
- ``GET  /approvals/{id}``                    one approval's state and, once approved, its result
- ``GET  /sessions/{id}/messages``            chat history
- ``GET  /sessions/{id}/traces``              per-turn latency telemetry
- ``GET  /approvals``                         pending approvals (optionally per session)
- ``GET  /tenants``, ``/portfolios``, ``/policy``  identity + scope endpoints
- ``GET  /status``, ``/audit``, ``/instruments``, ``/positions/{id}``, ``/trades/{id}``  MCP read proxies
- ``GET  /mcp/tools``, ``/mcp/resources``     introspection
- ``POST /mcp/call``, ``/mcp/read``           debug MCP shortcuts
- ``GET  /healthz``                           liveness
- ``GET  /auth/me``, ``/auth/login``, etc.    auth (delegated to bondfoundry_authlib)
"""

from __future__ import annotations

import json
import logging
import os
from decimal import Decimal, InvalidOperation
from typing import Any

import ulid
from bondfoundry_authlib import install_auth_middleware, install_auth_routes
from bondfoundry_policy import PolicyConfig, load_policy_config
from bondfoundry_policy.envelope import is_signed_approval_envelope
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from bondfoundry_agent import __version__, mcp_client
from bondfoundry_agent.agent.loop import chat_turn, chat_turn_stream
from bondfoundry_agent.agent.system_prompt import render_system_prompt
from bondfoundry_agent.config import AgentSettings, load_agent_settings
from bondfoundry_agent.store import db as agent_db
from bondfoundry_agent.store.repos import (
    ChatRepo,
    PendingApprovalRepo,
    SessionRepo,
    TraceRepo,
)

log = logging.getLogger(__name__)


# ---- Request / Response models -----------------------------------------


class CreateSessionRequest(BaseModel):
    portfolio_ids: list[str] = []  # the agent's portfolio scope for this session


class CreateSessionResponse(BaseModel):
    session_id: str
    human_actor_id: str
    llm_actor_id: str
    tenant_id: str
    portfolio_ids: list[str]
    model: str


class ChatRequest(BaseModel):
    session_id: str
    message: str


class PendingApprovalOut(BaseModel):
    approval_id: str
    tool: str
    portfolio_id: str | None
    reason: str
    envelope: dict


class ChatResponseOut(BaseModel):
    response: str
    pending_approvals: list[PendingApprovalOut]
    tool_calls: list[dict]
    duration_ms: float
    total_cost_usd: float | None


class ResolveApprovalRequest(BaseModel):
    action: str  # 'approve' | 'reject'
    rationale: str


class RegisterApprovalRequest(BaseModel):
    envelope: dict  # the signed envelope the engine returned to the caller
    tool_args: dict  # the arguments of the held call, rerun on approval


class McpCallRequest(BaseModel):
    tool: str
    args: dict
    actor_id: str | None = None
    tenant_id: str | None = None


class McpReadRequest(BaseModel):
    uri: str
    actor_id: str | None = None
    tenant_id: str | None = None


# ---- App factory ---------------------------------------------------------


def create_app(settings: AgentSettings | None = None) -> FastAPI:
    settings = settings or load_agent_settings()
    policy_cfg: PolicyConfig = load_policy_config(settings.policy_file)

    try:
        from bondfoundry.observability import init_tracing
        from bondfoundry.observability.instrumentation import (
            instrument_fastapi,
            instrument_httpx,
        )

        init_tracing("bondfoundry-agent")
        instrument_httpx()
        _OTEL_AVAILABLE = True
    except Exception:
        _OTEL_AVAILABLE = False

    app = FastAPI(title="bondfoundry-agent", version=__version__)
    if _OTEL_AVAILABLE:
        instrument_fastapi(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    install_auth_middleware(app, env=settings.environment)
    install_auth_routes(app, env=settings.environment)

    app.state.settings = settings
    app.state.policy_cfg = policy_cfg

    cx = agent_db.connect(settings.db_path)
    try:
        agent_db.apply_schema(cx)
    finally:
        cx.close()

    @app.on_event("startup")
    async def _startup_pool() -> None:
        await mcp_client.init_pool()

    @app.on_event("shutdown")
    async def _shutdown_pool() -> None:
        await mcp_client.close_pool()

    # ---- Helpers ----------------------------------------------------

    def _actor_from_request(request: Request) -> tuple[str, str]:
        actor_id = getattr(request.state, "actor_id", None)
        if not actor_id:
            raise HTTPException(status_code=401, detail="unauthenticated")
        tenant_id = request.headers.get("x-tenant-id") or os.environ.get(
            "BONDFOUNDRY_DEMO_TENANT", "demo"
        )
        return actor_id, tenant_id

    # ---- Sessions ----

    @app.post("/sessions", response_model=CreateSessionResponse)
    def create_session(body: CreateSessionRequest, request: Request) -> CreateSessionResponse:
        human_actor, tenant_id = _actor_from_request(request)
        sid = "sess-" + str(ulid.ULID()).lower()[-12:]
        llm_actor = f"llm:{sid}"
        cx = agent_db.connect(settings.db_path)
        try:
            with agent_db.tx(cx):
                SessionRepo.create(
                    cx,
                    session_id=sid,
                    human_actor_id=human_actor,
                    llm_actor_id=llm_actor,
                    tenant_id=tenant_id,
                    portfolio_ids=body.portfolio_ids,
                    model=settings.model,
                )
        finally:
            cx.close()
        return CreateSessionResponse(
            session_id=sid,
            human_actor_id=human_actor,
            llm_actor_id=llm_actor,
            tenant_id=tenant_id,
            portfolio_ids=body.portfolio_ids,
            model=settings.model,
        )

    # ---- Chat ----

    @app.post("/chat", response_model=ChatResponseOut)
    async def chat(req: ChatRequest, request: Request) -> ChatResponseOut:
        sess = _get_session_or_404(settings, req.session_id)
        prompt_portfolio = sess["portfolio_ids"][0] if sess["portfolio_ids"] else None
        prompt = render_system_prompt(policy_cfg, portfolio_id=prompt_portfolio)
        result = await chat_turn(
            settings=settings,
            session_id=sess["id"],
            llm_actor_id=sess["llm_actor_id"],
            tenant_id=sess["tenant_id"],
            user_message=req.message,
            system_prompt=prompt,
        )
        return ChatResponseOut(
            response=result.text,
            pending_approvals=[
                PendingApprovalOut(
                    approval_id=p.approval_id,
                    tool=p.tool,
                    portfolio_id=p.portfolio_id,
                    reason=p.reason,
                    envelope=p.envelope,
                )
                for p in result.pending_approvals
            ],
            tool_calls=result.tool_calls,
            duration_ms=result.duration_ms,
            total_cost_usd=result.total_cost_usd,
        )

    @app.post("/chat/stream")
    async def chat_stream(req: ChatRequest, request: Request) -> Any:
        sess = _get_session_or_404(settings, req.session_id)
        prompt_portfolio = sess["portfolio_ids"][0] if sess["portfolio_ids"] else None
        prompt = render_system_prompt(policy_cfg, portfolio_id=prompt_portfolio)

        async def _gen() -> Any:
            try:
                async for evt in chat_turn_stream(
                    settings=settings,
                    session_id=sess["id"],
                    llm_actor_id=sess["llm_actor_id"],
                    tenant_id=sess["tenant_id"],
                    user_message=req.message,
                    system_prompt=prompt,
                ):
                    yield {"data": json.dumps(evt)}
            except Exception as exc:
                yield {"data": json.dumps({"event": "error", "message": repr(exc)})}

        return EventSourceResponse(_gen())

    # ---- Approvals held for a gateway (FIX) ----

    @app.post("/approvals", response_model=None, status_code=201)
    def register_approval(body: RegisterApprovalRequest, request: Request) -> dict:
        """Queue an approval the engine held for a non-agent caller.

        The FIX gateway calls ``create_trade`` itself, so the agent loop never
        sees the envelope. The gateway posts it here and the held order joins
        the same queue as agent-proposed actions. The envelope must carry the
        engine's signature and its ``approval_id``, and the arguments to rerun
        must match what the engine evaluated.
        """
        actor_id, tenant_id = _actor_from_request(request)
        envelope = body.envelope
        if not is_signed_approval_envelope(envelope):
            raise HTTPException(status_code=400, detail="approval envelope is not signed")
        approval_id = envelope.get("approval_id")
        if not isinstance(approval_id, str) or not approval_id:
            raise HTTPException(status_code=400, detail="approval envelope has no approval_id")
        raw_op = envelope.get("op")
        op: dict = raw_op if isinstance(raw_op, dict) else {}
        tool = op.get("tool")
        if not isinstance(tool, str) or not tool:
            raise HTTPException(status_code=400, detail="approval envelope names no tool")
        portfolio_id = op.get("portfolio_id")
        if body.tool_args.get("portfolio_id") != portfolio_id:
            raise HTTPException(
                status_code=400, detail="tool_args portfolio_id does not match the envelope"
            )
        if tool == "create_trade" and not _trade_notional_matches(body.tool_args, op):
            raise HTTPException(
                status_code=400, detail="tool_args notional does not match the envelope"
            )
        reason = (envelope.get("policy_violation") or {}).get("reason", "UNKNOWN")
        session_id = f"gateway:{tenant_id}:{actor_id}"
        cx = agent_db.connect(settings.db_path)
        try:
            with agent_db.tx(cx):
                if PendingApprovalRepo.get(cx, approval_id) is not None:
                    raise HTTPException(status_code=409, detail="approval is already queued")
                sess = SessionRepo.get(cx, session_id)
                if sess is None:
                    # Approvals hang off a session; a gateway gets one per
                    # (tenant, actor), with the gateway actor in both slots.
                    SessionRepo.create(
                        cx,
                        session_id=session_id,
                        human_actor_id=actor_id,
                        llm_actor_id=actor_id,
                        tenant_id=tenant_id,
                        portfolio_ids=[portfolio_id] if portfolio_id else [],
                        model="gateway",
                    )
                PendingApprovalRepo.create(
                    cx,
                    approval_id=approval_id,
                    session_id=session_id,
                    tool=tool,
                    portfolio_id=portfolio_id,
                    reason=str(reason),
                    envelope=envelope,
                    tool_args=body.tool_args,
                    requires_two_approvers=bool(envelope.get("requires_two_approvers")),
                )
        finally:
            cx.close()
        return {"approval_id": approval_id, "state": "PENDING"}

    @app.get("/approvals/{approval_id}", response_model=None)
    def get_approval(approval_id: str, request: Request) -> dict:
        """One approval's state, so a gateway can learn how it was decided."""
        _, tenant_id = _actor_from_request(request)
        cx = agent_db.connect(settings.db_path)
        try:
            approval = PendingApprovalRepo.get(cx, approval_id)
            if approval is None:
                raise HTTPException(status_code=404, detail="approval not found")
            sess = SessionRepo.get(cx, approval["session_id"]) if approval["session_id"] else None
            if sess and sess["tenant_id"] != tenant_id:
                # Same answer as an unknown id: don't confirm another tenant's ids.
                raise HTTPException(status_code=404, detail="approval not found")
        finally:
            cx.close()
        return {
            "approval_id": approval_id,
            "state": approval["state"],
            "action": approval["resolved_action"],
            "rationale": approval["rationale"],
            "requires_two_approvers": bool(approval["requires_two_approvers"]),
            "first_approver_id": approval["first_approver_id"],
            "result": approval["result"],
        }

    # ---- Approval resolution (HITL + dual-HITL) ----

    @app.post("/approvals/{approval_id}/resolve", response_model=None)
    async def resolve_approval(
        approval_id: str, body: ResolveApprovalRequest, request: Request
    ) -> dict:
        human_actor, tenant_id = _actor_from_request(request)
        cx = agent_db.connect(settings.db_path)
        try:
            approval = PendingApprovalRepo.get(cx, approval_id)
            if approval is None:
                raise HTTPException(status_code=404, detail="approval not found")
            if approval["state"] not in ("PENDING", "AWAIT_SECOND"):
                raise HTTPException(
                    status_code=409,
                    detail=f"approval is already {approval['state'].lower()}",
                )
            if approval["session_id"]:
                sess = SessionRepo.get(cx, approval["session_id"])
                if sess and sess["tenant_id"] != tenant_id:
                    raise HTTPException(status_code=403, detail="cross-tenant approval")

            # Rejection — short-circuit, no engine call.
            if body.action == "reject":
                with agent_db.tx(cx):
                    PendingApprovalRepo.resolve(cx, approval_id, "rejected", body.rationale)
                return {"approval_id": approval_id, "state": "RESOLVED", "action": "rejected"}

            # Dual-HITL: first approval just records and parks.
            if approval["requires_two_approvers"] and approval["state"] == "PENDING":
                with agent_db.tx(cx):
                    PendingApprovalRepo.record_first_approval(
                        cx, approval_id, human_actor, body.rationale
                    )
                return {
                    "approval_id": approval_id,
                    "state": "AWAIT_SECOND",
                    "first_approver_id": human_actor,
                }

            # Dual-HITL second approver must differ.
            if approval["requires_two_approvers"] and approval["first_approver_id"] == human_actor:
                raise HTTPException(
                    status_code=403,
                    detail="dual-HITL requires a different second approver",
                )

            # Replay the original tool call against the engine MCP as the
            # human actor. The gate now sees a human-source action and
            # records APPROVAL_RESOLVED on the way through.
            tool = approval["tool"]
            args = dict(approval["tool_args"])
            args.setdefault("rationale", body.rationale)
            result = await mcp_client.call_tool(
                settings.engine_mcp_url,
                tool,
                args,
                actor_id=human_actor,
                tenant_id=tenant_id,
            )
            with agent_db.tx(cx):
                PendingApprovalRepo.resolve(
                    cx, approval_id, "approved", body.rationale, result=result
                )
                ChatRepo.append(
                    cx,
                    approval["session_id"],
                    "user",
                    {
                        "system_action": "approval_resolved",
                        "tool": tool,
                        "approval_id": approval_id,
                        "result": result,
                    },
                )
            return {"approval_id": approval_id, "state": "RESOLVED", "result": result}
        finally:
            cx.close()

    # ---- Read endpoints ----

    @app.get("/sessions/{session_id}/messages")
    def session_messages(session_id: str) -> dict:
        cx = agent_db.connect(settings.db_path)
        try:
            return {"items": ChatRepo.for_session(cx, session_id)}
        finally:
            cx.close()

    @app.get("/sessions/{session_id}/traces")
    def session_traces(session_id: str) -> dict:
        cx = agent_db.connect(settings.db_path)
        try:
            return {"items": TraceRepo.for_session(cx, session_id)}
        finally:
            cx.close()

    @app.get("/approvals")
    def list_approvals(session_id: str | None = None) -> dict:
        cx = agent_db.connect(settings.db_path)
        try:
            return {"items": PendingApprovalRepo.list_pending(cx, session_id)}
        finally:
            cx.close()

    # ---- MCP read proxies ----

    async def _read(uri: str, request: Request) -> Any:
        actor_id, tenant_id = _actor_from_request(request)
        return await mcp_client.read_resource(settings.engine_mcp_url, uri, actor_id, tenant_id)

    @app.get("/status")
    async def get_status(request: Request) -> Any:
        return await _read("bondfoundry://status", request)

    @app.get("/policy")
    async def get_policy(request: Request) -> Any:
        return await _read("bondfoundry://policy", request)

    @app.get("/portfolios")
    async def get_portfolios(request: Request) -> Any:
        return await _read("bondfoundry://portfolios", request)

    @app.get("/instruments")
    async def get_instruments(request: Request) -> Any:
        return await _read("bondfoundry://instruments", request)

    @app.get("/positions/{portfolio_id}")
    async def get_positions(portfolio_id: str, request: Request) -> Any:
        return await _read(f"bondfoundry://positions/{portfolio_id}", request)

    @app.get("/trades/{portfolio_id}")
    async def get_trades(portfolio_id: str, request: Request) -> Any:
        return await _read(f"bondfoundry://trades/{portfolio_id}", request)

    @app.get("/curves/latest/{currency}")
    async def get_latest_curve(currency: str, request: Request) -> Any:
        return await _read(f"bondfoundry://curves/latest/{currency}", request)

    @app.get("/audit")
    async def get_audit(request: Request) -> Any:
        return await _read("bondfoundry://audit", request)

    @app.get("/actors")
    async def get_actors(request: Request) -> Any:
        return await _read("bondfoundry://actors", request)

    # ---- MCP introspection / debug ----

    @app.get("/mcp/tools")
    async def mcp_tools(request: Request) -> Any:
        actor_id, tenant_id = _actor_from_request(request)
        return {"tools": await mcp_client.list_tools(settings.engine_mcp_url, actor_id, tenant_id)}

    @app.get("/mcp/resources")
    async def mcp_resources(request: Request) -> Any:
        actor_id, tenant_id = _actor_from_request(request)
        return await mcp_client.list_resources(settings.engine_mcp_url, actor_id, tenant_id)

    @app.post("/mcp/call")
    async def mcp_call(req: McpCallRequest, request: Request) -> Any:
        actor_id, tenant_id = _actor_from_request(request)
        return await mcp_client.call_tool(
            settings.engine_mcp_url,
            req.tool,
            req.args,
            actor_id=req.actor_id or actor_id,
            tenant_id=req.tenant_id or tenant_id,
        )

    @app.post("/mcp/read")
    async def mcp_read(req: McpReadRequest, request: Request) -> Any:
        actor_id, tenant_id = _actor_from_request(request)
        return await mcp_client.read_resource(
            settings.engine_mcp_url,
            req.uri,
            req.actor_id or actor_id,
            req.tenant_id or tenant_id,
        )

    # ---- Health ----

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "environment": settings.environment,
            "version": app.version,
            "mcp_pool": mcp_client.pool_stats(),
        }

    return app


def _trade_notional_matches(tool_args: dict, op: dict) -> bool:
    """True when quantity x price / 100 equals the notional the engine gated."""
    try:
        notional = Decimal(str(tool_args["quantity"])) * Decimal(str(tool_args["price"])) / 100
        gated = Decimal(str(op.get("notional_usd") or "0"))
    except (KeyError, InvalidOperation):
        return False
    return notional == gated


def _get_session_or_404(settings: AgentSettings, session_id: str) -> dict:
    cx = agent_db.connect(settings.db_path)
    try:
        sess = SessionRepo.get(cx, session_id)
    finally:
        cx.close()
    if sess is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id!r}")
    return sess


app = create_app()


def run() -> None:
    """Console-script entry point for ``bondfoundry-agent``."""
    import uvicorn

    settings = load_agent_settings()
    uvicorn.run(
        "bondfoundry_agent.main:app",
        host="0.0.0.0",
        port=settings.port,
        reload=settings.environment == "dev",
    )
