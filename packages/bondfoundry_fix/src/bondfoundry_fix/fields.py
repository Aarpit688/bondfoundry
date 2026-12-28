"""FIX 4.4 field constants + strict validation for the subset we accept.

Unknown / unexpected fields make us answer with ``BusinessMessageReject (j)``
rather than silently translate the order; downstream policy gates rely
on the request shape being exactly what we expected. This file is the
schema layer for FIX, analogous to ``mcp_server/schema.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import simplefix


class FixField:
    """FIX 4.4 numeric field tags we care about."""

    BeginString = 8
    BodyLength = 9
    MsgType = 35
    SenderCompID = 49
    TargetCompID = 56
    MsgSeqNum = 34
    SendingTime = 52
    CheckSum = 10

    # Logon / admin
    EncryptMethod = 98
    HeartBtInt = 108
    TestReqID = 112

    # NewOrderSingle
    ClOrdID = 11
    Account = 1
    Symbol = 55  # we use ISIN in tag 48 + IDSource=4, but Symbol stays mandatory
    SecurityID = 48
    SecurityIDSource = 22
    Side = 54
    OrderQty = 38
    OrdType = 40
    Price = 44
    TimeInForce = 59
    TransactTime = 60
    SettlType = 63
    SettlDate = 64

    # ExecutionReport
    OrderID = 37
    ExecID = 17
    ExecType = 150
    OrdStatus = 39
    LeavesQty = 151
    CumQty = 14
    AvgPx = 6

    # OrderCancelRequest
    OrigClOrdID = 41

    # Reject / business message reject
    BusinessRejectReason = 380
    Text = 58
    RefMsgType = 372


class FixMsgType:
    Heartbeat = "0"
    TestRequest = "1"
    Logon = "A"
    Logout = "5"
    NewOrderSingle = "D"
    OrderCancelRequest = "F"
    ExecutionReport = "8"
    BusinessMessageReject = "j"


class FixSide:
    Buy = "1"
    Sell = "2"


class FixOrdType:
    Market = "1"
    Limit = "2"


class FixExecType:
    New = "0"
    PendingNew = "A"
    PartialFill = "F"
    Filled = "F"
    Canceled = "4"
    Rejected = "8"


_REQUIRED_NEW_ORDER_FIELDS = (
    FixField.ClOrdID,
    FixField.Symbol,
    FixField.Side,
    FixField.OrderQty,
    FixField.OrdType,
    FixField.TransactTime,
)

_OPTIONAL_NEW_ORDER_FIELDS = (
    FixField.Account,
    FixField.SecurityID,
    FixField.SecurityIDSource,
    FixField.Price,
    FixField.TimeInForce,
    FixField.SettlType,
    FixField.SettlDate,
)


class FixValidationError(Exception):
    """Raised when a parsed FIX message fails strict validation."""

    def __init__(self, reason: str, *, ref_msg_type: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.ref_msg_type = ref_msg_type


@dataclass(frozen=True)
class ParsedNewOrder:
    cl_ord_id: str
    isin: str
    side: str  # "BUY" | "SELL"
    quantity: Decimal
    price: Decimal | None
    ord_type: str
    time_in_force: str | None
    settl_date: str | None
    account: str | None
    transact_time: str


def _decode(value: Any, *, tag: int | None = None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            return value.decode("ascii")
        except UnicodeDecodeError as exc:
            reason = (
                f"tag {tag}: value is not ASCII" if tag is not None else "field value is not ASCII"
            )
            raise FixValidationError(reason, ref_msg_type=FixMsgType.NewOrderSingle) from exc
    return str(value)


def _require(msg: simplefix.FixMessage, tag: int) -> str:
    val = msg.get(tag)
    if val is None or _decode(val, tag=tag) == "":
        raise FixValidationError(
            f"missing required tag {tag}",
            ref_msg_type=_decode(msg.get(FixField.MsgType), tag=FixField.MsgType),
        )
    return _decode(val, tag=tag)


def _decimal(value: str, *, tag: int) -> Decimal:
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise FixValidationError(f"tag {tag}: bad decimal {value!r}") from exc


def _amount(value: str, *, tag: int, allow_zero: bool) -> Decimal:
    """A finite, non-negative decimal (positive unless ``allow_zero``)."""
    amount = _decimal(value, tag=tag)
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero):
        bound = "zero or more" if allow_zero else "greater than zero"
        raise FixValidationError(f"tag {tag}: must be a finite number {bound}, got {value!r}")
    return amount


_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


def _is_valid_isin(value: str) -> bool:
    """Return True when ``value`` has the ISO 6166 shape and a valid check digit."""
    if not _ISIN_RE.match(value):
        return False
    digits = "".join(str(ord(char) - 55) if char.isalpha() else char for char in value)
    total = 0
    for position, char in enumerate(reversed(digits)):
        digit = int(char)
        if position % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def validate_new_order_single(msg: simplefix.FixMessage) -> ParsedNewOrder:
    """Strict validation of ``NewOrderSingle (D)``.

    The acceptor calls this *before* asking the order router to translate.
    Bad messages get a ``BusinessMessageReject (j)`` instead of touching
    the MCP layer.
    """
    if _decode(msg.get(FixField.MsgType)) != FixMsgType.NewOrderSingle:
        raise FixValidationError(
            "not a NewOrderSingle", ref_msg_type=_decode(msg.get(FixField.MsgType))
        )

    for tag in _REQUIRED_NEW_ORDER_FIELDS:
        _require(msg, tag)

    # Catch unknown fields — every byte present must be in our known set.
    allowed = (
        set(_REQUIRED_NEW_ORDER_FIELDS)
        | set(_OPTIONAL_NEW_ORDER_FIELDS)
        | {
            FixField.BeginString,
            FixField.BodyLength,
            FixField.MsgType,
            FixField.SenderCompID,
            FixField.TargetCompID,
            FixField.MsgSeqNum,
            FixField.SendingTime,
            FixField.CheckSum,
        }
    )
    for pair in msg.pairs:
        tag, _ = pair
        if int(tag) not in allowed:
            raise FixValidationError(
                f"unexpected tag {int(tag)} in NewOrderSingle",
                ref_msg_type=FixMsgType.NewOrderSingle,
            )

    side_raw = _require(msg, FixField.Side)
    if side_raw not in (FixSide.Buy, FixSide.Sell):
        raise FixValidationError(f"unsupported Side {side_raw!r}")

    ord_type_raw = _require(msg, FixField.OrdType)
    if ord_type_raw not in (FixOrdType.Market, FixOrdType.Limit):
        raise FixValidationError(f"unsupported OrdType {ord_type_raw!r}")

    price_raw = msg.get(FixField.Price)
    price = (
        _amount(_decode(price_raw, tag=FixField.Price), tag=FixField.Price, allow_zero=True)
        if price_raw is not None
        else None
    )
    if ord_type_raw == FixOrdType.Limit and price is None:
        raise FixValidationError("Limit order missing Price (44)")

    # Symbol holds the ISIN for fixed income (we standardise on tag 48 + tag 22 too,
    # but tag 55 must still carry the ISIN for OMS round-trip displays).
    isin = _require(msg, FixField.Symbol)
    if len(isin) != 12:
        raise FixValidationError(f"Symbol/ISIN must be 12 chars; got {isin!r}")
    if not _is_valid_isin(isin):
        reason = "check digit" if _ISIN_RE.match(isin) else "format"
        raise FixValidationError(f"Symbol {isin!r} is not a valid ISIN ({reason})")

    return ParsedNewOrder(
        cl_ord_id=_require(msg, FixField.ClOrdID),
        isin=isin,
        side="BUY" if side_raw == FixSide.Buy else "SELL",
        quantity=_amount(_require(msg, FixField.OrderQty), tag=FixField.OrderQty, allow_zero=False),
        price=price,
        ord_type="MARKET" if ord_type_raw == FixOrdType.Market else "LIMIT",
        time_in_force=_decode(msg.get(FixField.TimeInForce), tag=FixField.TimeInForce) or None,
        settl_date=_decode(msg.get(FixField.SettlDate), tag=FixField.SettlDate) or None,
        account=_decode(msg.get(FixField.Account), tag=FixField.Account) or None,
        transact_time=_require(msg, FixField.TransactTime),
    )


__all__ = [
    "FixExecType",
    "FixField",
    "FixMsgType",
    "FixOrdType",
    "FixSide",
    "FixValidationError",
    "ParsedNewOrder",
    "validate_new_order_single",
]
