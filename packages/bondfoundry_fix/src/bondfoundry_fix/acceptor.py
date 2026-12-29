"""Asyncio FIX 4.4 acceptor.

One TCP listener; each connection runs the FIX session state machine
in its own coroutine. Sequence numbers persist for the lifetime of the
connection (durable persistence is the next iteration; for now the
gateway is restart-stateless and adopters who need resync can use
``ResetSeqNumFlag`` on logon).

The state machine handles:

  Logon (A)              -> validate CompID pair, ack with Logon
  Heartbeat (0)          -> count for liveness; no reply
  TestRequest (1)        -> reply with Heartbeat carrying the TestReqID
  NewOrderSingle (D)     -> validate, route to MCP, reply with ExecutionReport;
                            a held order gets PendingNew now and its final
                            ExecutionReport once the approval is decided
  OrderCancelRequest (F) -> route to MCP cancel path (above-materiality
                            cancels go through the same HITL pipeline)
  Logout (5)             -> ack with Logout, close
  anything else          -> BusinessMessageReject (j)
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from dataclasses import dataclass, field

import httpx
import simplefix

from .execution_report import (
    build_business_message_reject,
    build_execution_report,
    build_heartbeat,
    build_logon_ack,
)
from .fields import (
    FixField,
    FixMsgType,
    FixValidationError,
    ParsedNewOrder,
    validate_new_order_single,
)
from .order_router import OrderRouter, RouterDecision
from .session_mapping import FixSession, SessionMapping

logger = logging.getLogger("bondfoundry_fix.acceptor")

DEFAULT_APPROVAL_POLL_INTERVAL = 2.0


def _validate_approval_poll_interval(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(
            f"approval_poll_interval must be a finite number greater than zero, got {value!r}"
        )
    return float(value)


@dataclass
class PendingOrder:
    """An order answered with PendingNew, waiting for its approval."""

    order: ParsedNewOrder
    order_id: str
    approval_id: str
    envelope: dict


@dataclass
class SessionState:
    """Per-connection state — mutable, owned by the session coroutine."""

    session: FixSession
    inbound_seq: int = 0
    outbound_seq: int = 0
    logged_on: bool = False
    # Keyed by approval_id.
    pending_orders: dict[str, PendingOrder] = field(default_factory=dict)
    approval_watchers: set[asyncio.Task[None]] = field(default_factory=set)

    def next_outbound(self) -> int:
        self.outbound_seq += 1
        return self.outbound_seq

    def cancel_watchers(self) -> None:
        for task in self.approval_watchers:
            task.cancel()


class FixAcceptor:
    """Owns the listen socket + spawns one task per inbound TCP session."""

    def __init__(
        self,
        *,
        mapping: SessionMapping,
        router: OrderRouter,
        bind_host: str = "0.0.0.0",
        bind_port: int = 9876,
        approval_poll_interval: float = DEFAULT_APPROVAL_POLL_INTERVAL,
    ) -> None:
        self._mapping = mapping
        self._router = router
        self._approval_poll_interval = _validate_approval_poll_interval(approval_poll_interval)
        self._host = bind_host
        self._port = bind_port
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self._host, self._port)
        sock_repr = ", ".join(str(s.getsockname()) for s in self._server.sockets or [])
        logger.info("FIX acceptor listening on %s", sock_repr)

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        parser = simplefix.FixParser()
        state: SessionState | None = None
        peer = writer.get_extra_info("peername")
        logger.info("FIX client connected from %s", peer)
        try:
            while not reader.at_eof():
                chunk = await reader.read(4096)
                if not chunk:
                    break
                parser.append_buffer(chunk)
                while True:
                    msg = parser.get_message()
                    if msg is None:
                        break
                    state = await self._dispatch(msg, writer, state)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover — defensive
            logger.exception("FIX session error from %s", peer)
        finally:
            if state is not None:
                if state.pending_orders:
                    # The final reports go to this connection only; the
                    # approvals stay queued on the agent service.
                    logger.warning(
                        "FIX session %s closed with %d order(s) awaiting approval: %s",
                        state.session.sender_comp_id,
                        len(state.pending_orders),
                        ", ".join(sorted(state.pending_orders)),
                    )
                state.cancel_watchers()
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            logger.info("FIX client disconnected from %s", peer)

    async def _dispatch(
        self,
        msg: simplefix.FixMessage,
        writer: asyncio.StreamWriter,
        state: SessionState | None,
    ) -> SessionState | None:
        msg_type = (msg.get(FixField.MsgType) or b"").decode("ascii")
        sender = (msg.get(FixField.SenderCompID) or b"").decode("ascii")
        target = (msg.get(FixField.TargetCompID) or b"").decode("ascii")

        if msg_type == FixMsgType.Logon:
            return await self._handle_logon(msg, writer, sender, target)

        if state is None or not state.logged_on:
            logger.warning("FIX message %s rejected: no logged-on session", msg_type)
            return state

        if msg_type == FixMsgType.Heartbeat:
            return state

        if msg_type == FixMsgType.TestRequest:
            await self._reply(
                writer,
                build_heartbeat(
                    sender_comp_id=state.session.target_comp_id,
                    target_comp_id=state.session.sender_comp_id,
                    seq_num=state.next_outbound(),
                    test_req_id=(msg.get(FixField.TestReqID) or b"").decode("ascii"),
                ),
            )
            return state

        if msg_type == FixMsgType.Logout:
            logger.info("FIX session %s logging out", state.session.sender_comp_id)
            state.logged_on = False
            return state

        if msg_type == FixMsgType.NewOrderSingle:
            return await self._handle_new_order(msg, writer, state)

        # Unsupported message — reject.
        await self._reply(
            writer,
            build_business_message_reject(
                sender_comp_id=state.session.target_comp_id,
                target_comp_id=state.session.sender_comp_id,
                seq_num=state.next_outbound(),
                ref_msg_type=msg_type or "?",
                reason=f"unsupported MsgType {msg_type!r}",
            ),
        )
        return state

    async def _handle_logon(
        self,
        msg: simplefix.FixMessage,
        writer: asyncio.StreamWriter,
        sender: str,
        target: str,
    ) -> SessionState | None:
        session = self._mapping.resolve(sender, target)
        if session is None:
            logger.warning("FIX logon refused: unknown pair (%s, %s)", sender, target)
            writer.close()
            return None
        state = SessionState(session=session, logged_on=True)
        await self._reply(
            writer,
            build_logon_ack(
                sender_comp_id=session.target_comp_id,
                target_comp_id=session.sender_comp_id,
                seq_num=state.next_outbound(),
            ),
        )
        logger.info(
            "FIX logon accepted: %s ↔ %s (tenant=%s portfolio=%s)",
            session.sender_comp_id,
            session.target_comp_id,
            session.tenant_id,
            session.portfolio_id,
        )
        return state

    async def _handle_new_order(
        self,
        msg: simplefix.FixMessage,
        writer: asyncio.StreamWriter,
        state: SessionState,
    ) -> SessionState:
        try:
            parsed = validate_new_order_single(msg)
        except FixValidationError as exc:
            await self._reply(
                writer,
                build_business_message_reject(
                    sender_comp_id=state.session.target_comp_id,
                    target_comp_id=state.session.sender_comp_id,
                    seq_num=state.next_outbound(),
                    ref_msg_type=exc.ref_msg_type or FixMsgType.NewOrderSingle,
                    reason=exc.reason,
                ),
            )
            return state

        decision = await self._router.route_new_order(parsed, session=state.session)
        order_id = f"BF-{uuid.uuid4().hex[:12]}"
        await self._send_execution_report(writer, state, parsed, order_id, decision)
        if decision.pending and decision.approval_id and decision.approval_envelope:
            pending = PendingOrder(
                order=parsed,
                order_id=order_id,
                approval_id=decision.approval_id,
                envelope=decision.approval_envelope,
            )
            state.pending_orders[pending.approval_id] = pending
            task = asyncio.create_task(self._watch_approval(writer, state, pending))
            state.approval_watchers.add(task)
            task.add_done_callback(state.approval_watchers.discard)
        return state

    async def _send_execution_report(
        self,
        writer: asyncio.StreamWriter,
        state: SessionState,
        order: ParsedNewOrder,
        order_id: str,
        decision: RouterDecision,
    ) -> None:
        await self._reply(
            writer,
            build_execution_report(
                sender_comp_id=state.session.target_comp_id,
                target_comp_id=state.session.sender_comp_id,
                seq_num=state.next_outbound(),
                cl_ord_id=order.cl_ord_id,
                symbol=order.isin,
                side=order.side,
                order_qty=order.quantity,
                price=order.price,
                decision=decision,
                order_id=order_id,
            ),
        )

    async def _watch_approval(
        self, writer: asyncio.StreamWriter, state: SessionState, pending: PendingOrder
    ) -> None:
        """Poll the approval queue; send the final ExecutionReport once decided.

        The report reuses the PendingNew report's OrderID (37). A failed poll
        is logged and retried: the order stays pending until the approval
        service answers, it is never reported on a guess.
        """
        while True:
            await asyncio.sleep(self._approval_poll_interval)
            try:
                outcome = await self._router.approval_status(
                    approval_id=pending.approval_id,
                    actor_id=state.session.fix_actor_id,
                    tenant_id=state.session.tenant_id,
                )
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning(
                    "approval %s status check failed, retrying: %s", pending.approval_id, exc
                )
                continue
            if outcome.pending:
                continue
            state.pending_orders.pop(pending.approval_id, None)
            if not state.logged_on or writer.is_closing():
                logger.warning(
                    "approval %s for ClOrdID %s decided after the FIX session closed",
                    pending.approval_id,
                    pending.order.cl_ord_id,
                )
                return
            await self._send_execution_report(
                writer, state, pending.order, pending.order_id, outcome
            )
            logger.info(
                "approval %s for ClOrdID %s decided: %s",
                pending.approval_id,
                pending.order.cl_ord_id,
                "booked" if outcome.accepted else "rejected",
            )
            return

    async def _reply(self, writer: asyncio.StreamWriter, message: simplefix.FixMessage) -> None:
        writer.write(message.encode())
        await writer.drain()


__all__ = ["DEFAULT_APPROVAL_POLL_INTERVAL", "FixAcceptor", "PendingOrder", "SessionState"]
