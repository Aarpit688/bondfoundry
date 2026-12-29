"""Exercise the dispatcher with the JSONB values returned by asyncpg."""

import json
from datetime import datetime

from bondfoundry_notifications.cli import _build_event
from bondfoundry_notifications.slack import build_slack_block_kit
from bondfoundry_notifications.teams import build_teams_adaptive_card


def _row(framework_ref, request_payload):
    return {
        "event_type": "APPROVAL_REQUESTED",
        "tenant_id": "demo",
        "portfolio_id": None,
        "actor_id": "a1",
        "tool": "create_trade",
        "approval_id": None,
        "notional_usd": None,
        "correlation_id": None,
        "ts": datetime(2026, 5, 27, 12),
        "rule_text": None,
        "framework_ref": framework_ref,
        "request_payload": request_payload,
    }


async def test_jsonb_strings_render_in_slack_and_teams():
    row = _row('{"risks_addressed": ["AIR-OP-18"]}', '{"amount": 42}')
    event = await _build_event(row, include_payload=False)
    assert event is not None
    assert event.framework_ref == {"risks_addressed": ["AIR-OP-18"]}
    assert event.raw_payload == {"amount": 42}
    assert "AIR-OP-18" in json.dumps(build_slack_block_kit(event))
    assert "AIR-OP-18" in json.dumps(build_teams_adaptive_card(event))


async def test_decoded_jsonb_is_preserved():
    row = _row({"risks_addressed": ["AIR-OP-18"]}, {"amount": 42})
    event = await _build_event(row, include_payload=True)
    assert event is not None
    assert event.framework_ref == row["framework_ref"]
    assert event.raw_payload == row["request_payload"]


async def test_missing_jsonb_defaults_to_empty_dicts():
    event = await _build_event(_row(None, None), include_payload=False)
    assert event is not None
    assert event.framework_ref == {}
    assert event.raw_payload == {}
