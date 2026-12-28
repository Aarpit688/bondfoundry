"""End-to-end TCP round-trip through the FIX acceptor.

Spawns a real acceptor on an OS-assigned port, opens a client socket,
exercises Logon → NewOrderSingle → ExecutionReport (Filled) flow.
The router talks MCP to the governed engine server running in-process
(``conftest.governed_engine``), so no live engine or database is needed.
Held orders go to the real agent service app (``conftest.agent``): the
client gets PendingNew, a human decides on ``/approvals/{id}/resolve``,
and the acceptor sends the final ExecutionReport on the same connection.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from decimal import Decimal

import simplefix
from bondfoundry_fix.acceptor import FixAcceptor
from bondfoundry_fix.fields import (
    FixExecType,
    FixField,
    FixMsgType,
    FixOrdType,
    FixSide,
)
from bondfoundry_fix.order_router import OrderRouter
from bondfoundry_fix.session_mapping import FixSession, SessionMapping

ENGINE_BASE = "http://engine.test"  # the hosts conftest's client factories mount
AGENT_BASE = "http://agent.test"


def _logon() -> simplefix.FixMessage:
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.Logon)
    msg.append_pair(FixField.SenderCompID, "OMS01")
    msg.append_pair(FixField.TargetCompID, "BONDFOUNDRY")
    msg.append_pair(FixField.MsgSeqNum, "1")
    msg.append_pair(FixField.SendingTime, "20260527-12:00:00.000")
    msg.append_pair(FixField.EncryptMethod, "0")
    msg.append_pair(FixField.HeartBtInt, "30")
    return msg


def _new_order(qty: str = "1000", cl_ord_id: str = "C-1") -> simplefix.FixMessage:
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.NewOrderSingle)
    msg.append_pair(FixField.SenderCompID, "OMS01")
    msg.append_pair(FixField.TargetCompID, "BONDFOUNDRY")
    msg.append_pair(FixField.MsgSeqNum, "2")
    msg.append_pair(FixField.SendingTime, "20260527-12:00:01.000")
    msg.append_pair(FixField.ClOrdID, cl_ord_id)
    msg.append_pair(FixField.Symbol, "US912828N225")
    msg.append_pair(FixField.Side, FixSide.Buy)
    msg.append_pair(FixField.OrderQty, qty)
    msg.append_pair(FixField.OrdType, FixOrdType.Limit)
    msg.append_pair(FixField.Price, "99.5")
    msg.append_pair(FixField.TransactTime, "20260527-12:00:01")
    return msg


def _bad_order() -> simplefix.FixMessage:
    msg = _new_order()
    msg.append_pair(9999, "smuggled")
    return msg


@asynccontextmanager
async def _live_acceptor(engine, agent=None):
    mapping = SessionMapping(
        [
            FixSession(
                sender_comp_id="OMS01",
                target_comp_id="BONDFOUNDRY",
                tenant_id="demo",
                portfolio_id="demo:treasury",
                fix_actor_id="engine:fix:oms01",
            ),
        ]
    )
    router = OrderRouter(
        mcp_url=f"{ENGINE_BASE}/mcp",
        approvals_url=AGENT_BASE,
        http_client_factory=(
            engine.client_factory() if agent is None else agent.client_factory(engine)
        ),
    )
    acceptor = FixAcceptor(
        mapping=mapping,
        router=router,
        bind_host="127.0.0.1",
        bind_port=0,
        approval_poll_interval=0.05,
    )
    await acceptor.start()
    server = acceptor._server
    assert server is not None
    sock = server.sockets[0]
    port = sock.getsockname()[1]
    serve_task = asyncio.create_task(acceptor.serve_forever())
    try:
        yield port
    finally:
        await acceptor.stop()
        serve_task.cancel()
        try:
            await serve_task
        except (asyncio.CancelledError, RuntimeError):
            pass
        await router.aclose()


async def _read_one_message(reader: asyncio.StreamReader) -> simplefix.FixMessage:
    parser = simplefix.FixParser()
    while True:
        chunk = await asyncio.wait_for(reader.read(4096), timeout=2.0)
        if not chunk:
            raise AssertionError("acceptor closed before reply")
        parser.append_buffer(chunk)
        msg = parser.get_message()
        if msg is not None:
            return msg


async def test_logon_then_new_order_returns_filled(governed_engine):
    async with _live_acceptor(governed_engine) as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_logon().encode())
        await writer.drain()
        logon_ack = await _read_one_message(reader)
        assert logon_ack.get(FixField.MsgType).decode("ascii") == FixMsgType.Logon

        writer.write(_new_order().encode())
        await writer.drain()
        exec_report = await _read_one_message(reader)
        assert exec_report.get(FixField.MsgType).decode("ascii") == FixMsgType.ExecutionReport
        assert exec_report.get(FixField.ClOrdID).decode("ascii") == "C-1"
        text = (exec_report.get(FixField.Text) or b"").decode("ascii")
        (trade,) = governed_engine.rows
        assert f"booked trade_id={trade.id}" in text
        assert exec_report.get(FixField.ExecType).decode("ascii") == FixExecType.Filled

        writer.close()
        await writer.wait_closed()


async def test_unknown_field_yields_business_reject(governed_engine):
    async with _live_acceptor(governed_engine) as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_logon().encode())
        await writer.drain()
        await _read_one_message(reader)

        writer.write(_bad_order().encode())
        await writer.drain()
        reject = await _read_one_message(reader)
        assert reject.get(FixField.MsgType).decode("ascii") == FixMsgType.BusinessMessageReject
        assert b"9999" in (reject.get(FixField.Text) or b"")
        writer.close()
        await writer.wait_closed()


async def test_unknown_session_pair_refused(governed_engine):
    async with _live_acceptor(governed_engine) as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        msg = _logon()
        msg.append_pair(FixField.SenderCompID, "UNKNOWN")
        # simplefix doesn't dedupe; remove the original tag — easier: re-build
        bogus = simplefix.FixMessage()
        bogus.append_pair(FixField.BeginString, "FIX.4.4")
        bogus.append_pair(FixField.MsgType, FixMsgType.Logon)
        bogus.append_pair(FixField.SenderCompID, "UNKNOWN")
        bogus.append_pair(FixField.TargetCompID, "BONDFOUNDRY")
        bogus.append_pair(FixField.MsgSeqNum, "1")
        bogus.append_pair(FixField.SendingTime, "20260527-12:00:00.000")
        writer.write(bogus.encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=2.0)
        assert data == b""  # server closed without ack
        writer.close()
        await writer.wait_closed()


async def _logged_on(port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(_logon().encode())
    await writer.drain()
    await _read_one_message(reader)
    return reader, writer


def _field(msg: simplefix.FixMessage, tag: int) -> str:
    return (msg.get(tag) or b"").decode("ascii")


async def _pending_new(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> tuple[simplefix.FixMessage, str]:
    """Send an order over materiality; return its PendingNew and approval id."""
    writer.write(_new_order(qty="2000000", cl_ord_id="C-BIG").encode())
    await writer.drain()
    report = await _read_one_message(reader)
    assert _field(report, FixField.MsgType) == FixMsgType.ExecutionReport
    assert _field(report, FixField.ExecType) == FixExecType.PendingNew
    assert _field(report, FixField.OrdStatus) == FixExecType.PendingNew
    match = re.fullmatch(r"PendingNew approval_id=(\w+)", _field(report, FixField.Text))
    assert match is not None
    return report, match.group(1)


async def _resolve(engine, agent, approval_id: str, action: str) -> dict:
    headers = {"X-Actor-Id": "human:alice", "X-Tenant-Id": "demo"}
    async with agent.client_factory(engine)(headers) as http:
        response = await http.post(
            f"{AGENT_BASE}/approvals/{approval_id}/resolve",
            json={"action": action, "rationale": "desk head reviewed the FIX order"},
        )
    assert response.status_code == 200, response.text
    return response.json()


async def test_approved_order_gets_filled_report(governed_engine, agent):
    governed_engine.roles[("human:alice", "demo:treasury")] = "trader"
    async with _live_acceptor(governed_engine, agent) as port:
        reader, writer = await _logged_on(port)
        pending, approval_id = await _pending_new(reader, writer)
        assert governed_engine.rows == []

        await _resolve(governed_engine, agent, approval_id, "approve")
        final = await _read_one_message(reader)

        assert _field(final, FixField.MsgType) == FixMsgType.ExecutionReport
        assert _field(final, FixField.ExecType) == FixExecType.Filled
        assert _field(final, FixField.OrdStatus) == FixExecType.Filled
        assert _field(final, FixField.ClOrdID) == "C-BIG"
        assert _field(final, FixField.OrderID) == _field(pending, FixField.OrderID)
        assert Decimal(_field(final, FixField.CumQty)) == Decimal("2000000")
        assert (
            int(_field(final, FixField.MsgSeqNum)) == int(_field(pending, FixField.MsgSeqNum)) + 1
        )
        (trade,) = governed_engine.rows
        assert _field(final, FixField.Text) == f"booked trade_id={trade.id}"
        assert trade.quantity == Decimal("2000000")

        writer.close()
        await writer.wait_closed()


async def test_rejected_approval_gets_rejected_report(governed_engine, agent):
    async with _live_acceptor(governed_engine, agent) as port:
        reader, writer = await _logged_on(port)
        pending, approval_id = await _pending_new(reader, writer)

        await _resolve(governed_engine, agent, approval_id, "reject")
        final = await _read_one_message(reader)

        assert _field(final, FixField.ExecType) == FixExecType.Rejected
        assert _field(final, FixField.OrdStatus) == FixExecType.Rejected
        assert _field(final, FixField.OrderID) == _field(pending, FixField.OrderID)
        assert _field(final, FixField.Text) == "approval rejected"
        assert governed_engine.rows == []

        writer.close()
        await writer.wait_closed()


async def test_expired_approval_gets_rejected_report(governed_engine, agent):
    async with _live_acceptor(governed_engine, agent) as port:
        reader, writer = await _logged_on(port)
        _, approval_id = await _pending_new(reader, writer)

        agent.set_state(approval_id, "EXPIRED")
        final = await _read_one_message(reader)

        assert _field(final, FixField.ExecType) == FixExecType.Rejected
        assert _field(final, FixField.Text) == "approval expired"
        assert governed_engine.rows == []

        writer.close()
        await writer.wait_closed()


async def test_undecided_approval_sends_nothing_more(governed_engine, agent):
    async with _live_acceptor(governed_engine, agent) as port:
        reader, writer = await _logged_on(port)
        await _pending_new(reader, writer)
        # Several poll intervals pass with the approval still pending.
        try:
            data = await asyncio.wait_for(reader.read(4096), timeout=0.3)
        except TimeoutError:
            data = None
        assert data is None
        writer.close()
        await writer.wait_closed()
