"""Build ``ExecutionReport (8)`` flowback messages.

Three outbound shapes:

  PendingNew  — order accepted, awaiting HITL resolution
  Filled      — HITL approved + trade booked
  Rejected    — HITL rejected, business validation failed, or policy Deny

The execution_id is generated at write time so that re-runs after a
process restart still produce unique IDs.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import simplefix

from .fields import FixExecType, FixField, FixMsgType, FixOrdType, FixSide
from .order_router import RouterDecision


def _ts() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H:%M:%S.%f")[:-3]


def _fix_decimal(value: Decimal) -> str:
    """Format a Decimal as plain fixed-point digits without scientific notation."""
    return format(value, "f")


def build_execution_report(
    *,
    sender_comp_id: str,
    target_comp_id: str,
    seq_num: int,
    cl_ord_id: str,
    symbol: str,
    side: str,
    order_qty: Decimal,
    price: Decimal | None,
    decision: RouterDecision,
    order_id: str | None = None,
) -> simplefix.FixMessage:
    """Render an ``ExecutionReport`` reflecting ``decision``."""
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.ExecutionReport)
    msg.append_pair(FixField.SenderCompID, sender_comp_id)
    msg.append_pair(FixField.TargetCompID, target_comp_id)
    msg.append_pair(FixField.MsgSeqNum, str(seq_num))
    msg.append_pair(FixField.SendingTime, _ts())

    msg.append_pair(FixField.OrderID, order_id or f"BF-{uuid.uuid4().hex[:12]}")
    msg.append_pair(FixField.ClOrdID, cl_ord_id)
    msg.append_pair(FixField.ExecID, f"EX-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}")
    msg.append_pair(FixField.Symbol, symbol)
    msg.append_pair(FixField.Side, FixSide.Buy if side.upper() == "BUY" else FixSide.Sell)
    msg.append_pair(FixField.OrderQty, _fix_decimal(order_qty))
    if price is not None:
        msg.append_pair(FixField.Price, _fix_decimal(price))

    if decision.pending:
        msg.append_pair(FixField.ExecType, FixExecType.PendingNew)
        msg.append_pair(FixField.OrdStatus, FixExecType.PendingNew)
        msg.append_pair(FixField.LeavesQty, _fix_decimal(order_qty))
        msg.append_pair(FixField.CumQty, "0")
        msg.append_pair(FixField.AvgPx, "0")
        approval_id = decision.approval_id or (decision.approval_envelope or {}).get("approval_id")
        if approval_id:
            msg.append_pair(FixField.Text, f"PendingNew approval_id={approval_id}")
    elif decision.accepted:
        msg.append_pair(FixField.ExecType, FixExecType.Filled)
        msg.append_pair(FixField.OrdStatus, FixExecType.Filled)
        msg.append_pair(FixField.LeavesQty, "0")
        msg.append_pair(FixField.CumQty, _fix_decimal(order_qty))
        msg.append_pair(FixField.AvgPx, _fix_decimal(Decimal("0") if price is None else price))
        if decision.booked_trade_id:
            msg.append_pair(FixField.Text, f"booked trade_id={decision.booked_trade_id}")
    else:
        msg.append_pair(FixField.ExecType, FixExecType.Rejected)
        msg.append_pair(FixField.OrdStatus, FixExecType.Rejected)
        msg.append_pair(FixField.LeavesQty, "0")
        msg.append_pair(FixField.CumQty, "0")
        msg.append_pair(FixField.AvgPx, "0")
        if decision.reject_reason:
            msg.append_pair(FixField.Text, decision.reject_reason[:200])

    return msg


def build_business_message_reject(
    *,
    sender_comp_id: str,
    target_comp_id: str,
    seq_num: int,
    ref_msg_type: str,
    reason: str,
) -> simplefix.FixMessage:
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.BusinessMessageReject)
    msg.append_pair(FixField.SenderCompID, sender_comp_id)
    msg.append_pair(FixField.TargetCompID, target_comp_id)
    msg.append_pair(FixField.MsgSeqNum, str(seq_num))
    msg.append_pair(FixField.SendingTime, _ts())
    msg.append_pair(FixField.RefMsgType, ref_msg_type)
    msg.append_pair(FixField.BusinessRejectReason, "5")  # 5 = ConditionallyRequiredFieldMissing
    msg.append_pair(FixField.Text, reason[:200])
    return msg


def build_logon_ack(
    *,
    sender_comp_id: str,
    target_comp_id: str,
    seq_num: int,
    heartbeat: int = 30,
) -> simplefix.FixMessage:
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.Logon)
    msg.append_pair(FixField.SenderCompID, sender_comp_id)
    msg.append_pair(FixField.TargetCompID, target_comp_id)
    msg.append_pair(FixField.MsgSeqNum, str(seq_num))
    msg.append_pair(FixField.SendingTime, _ts())
    msg.append_pair(FixField.EncryptMethod, "0")
    msg.append_pair(FixField.HeartBtInt, str(heartbeat))
    return msg


def build_heartbeat(
    *,
    sender_comp_id: str,
    target_comp_id: str,
    seq_num: int,
    test_req_id: str | None = None,
) -> simplefix.FixMessage:
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.Heartbeat)
    msg.append_pair(FixField.SenderCompID, sender_comp_id)
    msg.append_pair(FixField.TargetCompID, target_comp_id)
    msg.append_pair(FixField.MsgSeqNum, str(seq_num))
    msg.append_pair(FixField.SendingTime, _ts())
    if test_req_id:
        msg.append_pair(FixField.TestReqID, test_req_id)
    return msg


# Used by FixOrdType-aware callers (suppress unused-import noise in callers).
_LIMIT = FixOrdType.Limit


__all__ = [
    "build_business_message_reject",
    "build_execution_report",
    "build_heartbeat",
    "build_logon_ack",
]
