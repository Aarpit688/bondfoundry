"""Validation tests for the FIX 4.4 strict field schema."""

from __future__ import annotations

from decimal import Decimal

import pytest
import simplefix
from bondfoundry_fix.fields import (
    FixField,
    FixMsgType,
    FixSide,
    FixValidationError,
    validate_new_order_single,
)


def _new_order(**overrides) -> simplefix.FixMessage:
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.NewOrderSingle)
    msg.append_pair(FixField.SenderCompID, overrides.get("sender", "OMS01"))
    msg.append_pair(FixField.TargetCompID, overrides.get("target", "BONDFOUNDRY"))
    msg.append_pair(FixField.MsgSeqNum, "1")
    msg.append_pair(FixField.SendingTime, "20260527-12:00:00.000")
    msg.append_pair(FixField.ClOrdID, overrides.get("cl_ord_id", "C-1"))
    msg.append_pair(FixField.Symbol, overrides.get("isin", "US912828N225"))
    msg.append_pair(FixField.Side, overrides.get("side", FixSide.Buy))
    msg.append_pair(FixField.OrderQty, overrides.get("qty", "1000"))
    msg.append_pair(FixField.OrdType, overrides.get("ord_type", "2"))  # Limit
    msg.append_pair(FixField.Price, overrides.get("price", "99.5"))
    msg.append_pair(FixField.TransactTime, overrides.get("transact_time", "20260527-12:00:00"))
    return msg


def test_validate_new_order_single_happy_path():
    parsed = validate_new_order_single(_new_order())
    assert parsed.isin == "US912828N225"
    assert parsed.side == "BUY"
    assert parsed.quantity == Decimal("1000")
    assert parsed.price == Decimal("99.5")
    assert parsed.cl_ord_id == "C-1"


def test_short_isin_rejected():
    msg = _new_order(isin="SHORT")
    with pytest.raises(FixValidationError, match="12 chars"):
        validate_new_order_single(msg)


@pytest.mark.parametrize("isin", ["US912828N225", "US0378331005"])
def test_valid_isin_accepted(isin: str):
    assert validate_new_order_single(_new_order(isin=isin)).isin == isin


@pytest.mark.parametrize(
    ("isin", "reason"),
    [
        ("US912828N226", "check digit"),
        ("us912828n225", "format"),
        ("12912828N225", "format"),
        ("            ", "format"),
    ],
)
def test_invalid_isin_rejected(isin: str, reason: str):
    msg = _new_order(isin=isin)
    with pytest.raises(FixValidationError, match=rf"not a valid ISIN \({reason}\)"):
        validate_new_order_single(msg)


def test_unknown_field_rejected():
    msg = _new_order()
    msg.append_pair(9999, "smuggled")
    with pytest.raises(FixValidationError, match="unexpected tag 9999"):
        validate_new_order_single(msg)


def test_limit_without_price_rejected():
    msg = simplefix.FixMessage()
    msg.append_pair(FixField.BeginString, "FIX.4.4")
    msg.append_pair(FixField.MsgType, FixMsgType.NewOrderSingle)
    msg.append_pair(FixField.SenderCompID, "OMS01")
    msg.append_pair(FixField.TargetCompID, "BONDFOUNDRY")
    msg.append_pair(FixField.MsgSeqNum, "1")
    msg.append_pair(FixField.SendingTime, "20260527-12:00:00.000")
    msg.append_pair(FixField.ClOrdID, "C-1")
    msg.append_pair(FixField.Symbol, "US912828N225")
    msg.append_pair(FixField.Side, FixSide.Buy)
    msg.append_pair(FixField.OrderQty, "1000")
    msg.append_pair(FixField.OrdType, "2")  # Limit, but no Price
    msg.append_pair(FixField.TransactTime, "20260527-12:00:00")
    with pytest.raises(FixValidationError, match="Price"):
        validate_new_order_single(msg)


def test_unsupported_side_rejected():
    msg = _new_order(side="9")
    with pytest.raises(FixValidationError, match="Side"):
        validate_new_order_single(msg)


def test_bad_decimal_qty_rejected():
    msg = _new_order(qty="not-a-number")
    with pytest.raises(FixValidationError, match="bad decimal"):
        validate_new_order_single(msg)


@pytest.mark.parametrize("qty", ["-1000", "0", "NaN", "Infinity", "-Infinity"])
def test_qty_must_be_positive_and_finite(qty: str):
    with pytest.raises(FixValidationError, match="must be a finite number greater than zero"):
        validate_new_order_single(_new_order(qty=qty))


@pytest.mark.parametrize("price", ["-99.5", "NaN", "Infinity"])
def test_price_must_be_finite_and_not_negative(price: str):
    with pytest.raises(FixValidationError, match="must be a finite number zero or more"):
        validate_new_order_single(_new_order(price=price))


def test_non_ascii_account_rejected():
    msg = _new_order()
    msg.append_pair(FixField.Account, b"ACC\xe9")
    with pytest.raises(FixValidationError, match="value is not ASCII") as exc_info:
        validate_new_order_single(msg)
    assert exc_info.value.ref_msg_type == FixMsgType.NewOrderSingle


def test_non_ascii_cl_ord_id_rejected():
    msg = _new_order(cl_ord_id=b"C-\xe9")
    with pytest.raises(FixValidationError, match="tag 11: value is not ASCII") as exc_info:
        validate_new_order_single(msg)
    assert exc_info.value.ref_msg_type == FixMsgType.NewOrderSingle
