"""Desk analytics, governance and FIX helpers — pure functions, no database."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal as D

import pytest
from bondfoundry.audit.chain import ZERO_HASH, compute_row_hash
from bondfoundry.desk import analytics, fix, governance
from bondfoundry.desk.analytics import BondTerms, CurveNode, MarketInput

VD = date(2025, 6, 2)
UST = BondTerms(coupon_pct=D("4.25"), maturity_date=date(2033, 11, 15), isin="US91282CJL55")
CURVE = MarketInput(
    curve=[
        CurveNode(tenor_years=D(t), rate_pct=D(r))
        for t, r in [("0.25", "4.3"), ("2", "3.9"), ("5", "4.0"), ("10", "4.45"), ("30", "4.9")]
    ]
)


class TestPricing:
    def test_flat_yield_round_trips_to_ytm(self) -> None:
        bond = BondTerms(coupon_pct=D("4.25"), maturity_date=date(2033, 5, 15))
        p = analytics.price(bond, MarketInput(flat_yield_pct=D("4.40")), date(2024, 12, 16))
        assert p["ytm_pct"] == "4.4000"
        assert D(p["dirty_price"]) - D(p["clean_price"]) == D(p["accrued_interest"])

    def test_semiannual_par_yield_keeps_sub_basis_point_precision(self) -> None:
        bond = BondTerms(
            coupon_pct=D("5"),
            maturity_date=date(2028, 1, 15),
            issue_date=date(2026, 1, 15),
            day_count="30/360",
        )
        result = analytics.yield_from_price(
            bond, D("100"), date(2026, 1, 13), settlement_date=date(2026, 1, 15)
        )
        # Annual compounding: (1 + 0.05 / 2) ** 2 - 1 = 0.050625.
        assert result["ytm_pct"] == "5.0625"

    def test_zero_term_preserves_the_initial_yield(self) -> None:
        # Under 30/360 the last payment is still due but has no discount term.
        bond = BondTerms(
            coupon_pct=D("3.125"), maturity_date=date(2024, 12, 31), day_count="30/360"
        )
        result = analytics.yield_from_price(
            bond, D("100"), date(2024, 12, 26), settlement_date=date(2024, 12, 30)
        )
        assert result["ytm_pct"] == "3.1250"

    def test_par_bond_prices_at_par_on_coupon_date(self) -> None:
        # Annual 5% coupon discounted at a flat 5% annually-compounded yield on a coupon date.
        bond = BondTerms(
            coupon_pct=D("5"),
            maturity_date=date(2030, 6, 2),
            issue_date=date(2025, 6, 2),
            frequency="annual",
            day_count="30/360",
        )
        p = analytics.price(
            bond, MarketInput(flat_yield_pct=D("5")), VD, settlement_date=date(2025, 6, 2)
        )
        assert D(p["clean_price"]) == pytest.approx(D("100"), abs=D("0.01"))
        assert D(p["accrued_interest"]) == 0

    def test_zero_coupon_matches_closed_form(self) -> None:
        bond = BondTerms(
            coupon_pct=D("0"),
            maturity_date=date(2030, 6, 3),
            issue_date=date(2020, 6, 3),
            day_count="30/360",
        )
        p = analytics.price(bond, MarketInput(flat_yield_pct=D("4")), VD)
        expected = D(100) / (D("1.04") ** 5)  # USD T+1 settles 2025-06-03, exactly 5y 30/360
        assert D(p["clean_price"]) == pytest.approx(expected, abs=D("0.001"))

    @pytest.mark.parametrize("maturity", [date(2025, 6, 16), date(2033, 11, 15), date(2055, 5, 15)])
    def test_quantlib_cross_check_prices_a_flat_yield(self, maturity: date) -> None:
        pytest.importorskip("QuantLib")
        bond = BondTerms(
            coupon_pct=D("4.25"), maturity_date=maturity, issue_date=date(2023, 11, 15)
        )
        p = analytics.price(
            bond,
            MarketInput(flat_yield_pct=D("4.40")),
            date(2024, 12, 16),
            quantlib_cross_check=True,
        )
        assert "error" not in p["quantlib"]
        assert D(p["quantlib"]["clean_price"]) == pytest.approx(D(p["clean_price"]), abs=D("0.05"))

    def test_yield_from_price_inverts_price(self) -> None:
        p = analytics.price(UST, MarketInput(flat_yield_pct=D("4.65")), VD)
        y = analytics.yield_from_price(UST, D(p["clean_price"]), VD)
        assert D(y["ytm_pct"]) == pytest.approx(D("4.65"), abs=D("0.01"))

    @pytest.mark.parametrize("clean_price", ["0", "-10", "NaN", "Infinity", "-Infinity"])
    def test_yield_from_price_rejects_non_positive_or_non_finite_price(
        self, clean_price: str
    ) -> None:
        with pytest.raises(ValueError, match="clean_price must be finite and positive"):
            analytics.yield_from_price(UST, D(clean_price), VD)

    def test_seasoned_bond_default_issue_date_gives_accrued(self) -> None:
        cf = analytics.cashflows(UST, VD)
        assert cf["cashflows"][0]["date"] == "2025-11-15"
        assert cf["cashflows"][-1]["type"] == "principal"
        p = analytics.price(UST, CURVE, VD)
        # USD T+1 settles 2025-06-03: 19 days of a 184-day half-year coupon of 2.125
        assert D(p["accrued_interest"]) == pytest.approx(D("2.125") * 19 / 184, abs=D("0.001"))

    def test_matured_bond_rejected(self) -> None:
        with pytest.raises(ValueError, match="maturity_date"):
            analytics.price(
                BondTerms(coupon_pct=D("1"), maturity_date=date(2024, 1, 1)),
                MarketInput(flat_yield_pct=D("4")),
                VD,
            )

    def test_market_requires_exactly_one_input(self) -> None:
        with pytest.raises(ValueError):
            MarketInput()
        with pytest.raises(ValueError):
            MarketInput(flat_yield_pct=D("4"), curve=CURVE.curve)

    def test_market_rejects_duplicate_curve_tenors(self) -> None:
        with pytest.raises(ValueError, match=r"distinct tenors \(5 appears twice\)"):
            MarketInput(
                curve=[
                    CurveNode(tenor_years=D("5"), rate_pct=D("4")),
                    CurveNode(tenor_years=D("5"), rate_pct=D("6")),
                ]
            )
        with pytest.raises(ValueError, match="distinct tenors"):
            MarketInput(
                curve=[
                    CurveNode(tenor_years=D("5"), rate_pct=D("4")),
                    CurveNode(tenor_years=D("5.0"), rate_pct=D("6")),
                ]
            )

    def test_market_curve_order_does_not_change_interpolate(self) -> None:
        nodes = [
            CurveNode(tenor_years=D(t), rate_pct=D(r))
            for t, r in [("2", "3.9"), ("5", "4.0"), ("10", "4.45")]
        ]
        forward = MarketInput(curve=nodes)
        backward = MarketInput(curve=list(reversed(nodes)))
        assert analytics.interpolate(forward, D("5"), VD) == analytics.interpolate(
            backward, D("5"), VD
        )


class TestRisk:
    def test_krds_sum_to_dv01(self) -> None:
        r = analytics.risk(UST, CURVE, VD, D("10000000"), include_key_rate_durations=True)
        total = sum(D(k["dv01"]) for k in r["key_rate_durations"])
        assert total == pytest.approx(D(r["dv01"]), abs=D("0.05"))

    def test_dv01_matches_small_parallel_shift(self) -> None:
        r = analytics.risk(UST, CURVE, VD, D("10000000"))
        ladder = analytics.shift_ladder(UST, CURVE, VD, [-1, 1], D("10000000"))["ladder"]
        central = (D(ladder[0]["pnl"]) - D(ladder[1]["pnl"])) / 2
        assert D(r["dv01"]) == pytest.approx(central, abs=D("0.02"))

    def test_duration_and_convexity_are_sane_for_8y_bond(self) -> None:
        r = analytics.risk(UST, CURVE, VD)
        assert D("6") < D(r["modified_duration"]) < D("8")
        assert D(r["convexity"]) > 0

    def test_dv01_scales_linearly_with_notional(self) -> None:
        a = analytics.risk(UST, CURVE, VD, D("1000000"))
        b = analytics.risk(UST, CURVE, VD, D("5000000"))
        assert D(b["dv01"]) == pytest.approx(D(a["dv01"]) * 5, abs=D("0.05"))

    @pytest.mark.parametrize("bad", [D("NaN"), D("Infinity"), D("-Infinity")])
    def test_non_finite_notional_raises(self, bad: D) -> None:
        match = rf"notional must be a finite number, got {re.escape(repr(bad))}"
        with pytest.raises(ValueError, match=match):
            analytics.risk(UST, CURVE, VD, bad)
        with pytest.raises(ValueError, match=match):
            analytics.scenario(UST, CURVE, VD, notional=bad)
        with pytest.raises(ValueError, match=match):
            analytics.shift_ladder(UST, CURVE, VD, [10], bad)

    def test_scenario_signs(self) -> None:
        up = analytics.scenario(UST, CURVE, VD, "parallel", 50, D("1000000"))
        down = analytics.scenario(UST, CURVE, VD, "parallel", -50, D("1000000"))
        assert D(up["pnl"]) < 0 < D(down["pnl"])
        twist = analytics.scenario(UST, CURVE, VD, "twist", 50)
        assert twist["shocked_curve"][0]["rate_pct"] < "4.3"  # short end lower

    def test_interpolate(self) -> None:
        r = analytics.interpolate(CURVE, D("7.5"), VD)
        assert D(r["rate_pct"]) == pytest.approx(D("4.225"), abs=D("0.0001"))

    @pytest.mark.parametrize("tenor", ["0", "-1", "NaN", "Infinity"])
    def test_interpolate_rejects_a_tenor_that_is_not_finite_and_positive(self, tenor: str) -> None:
        with pytest.raises(ValueError, match="tenor_years must be finite and positive"):
            analytics.interpolate(CURVE, D(tenor), VD)

    def test_shift_ladder_defaults_and_rejects_empty_list(self) -> None:
        default = analytics.shift_ladder(UST, CURVE, VD)["ladder"]
        assert [row["shift_bp"] for row in default] == [-100, -50, -25, -10, 10, 25, 50, 100]
        assert [
            row["shift_bp"] for row in analytics.shift_ladder(UST, CURVE, VD, None)["ladder"]
        ] == [-100, -50, -25, -10, 10, 25, 50, 100]
        with pytest.raises(ValueError, match="shifts_bp must contain at least one shift"):
            analytics.shift_ladder(UST, CURVE, VD, [])
        assert [
            row["shift_bp"] for row in analytics.shift_ladder(UST, CURVE, VD, [25])["ladder"]
        ] == [25]

    def test_shift_ladder_rejects_bool_duplicate_and_fractional_shifts(self) -> None:
        with pytest.raises(
            ValueError, match=r"shifts_bp must contain distinct integers \(got True\)"
        ):
            analytics.shift_ladder(UST, CURVE, VD, [True])
        with pytest.raises(
            ValueError, match=r"shifts_bp must contain distinct integers \(25 appears twice\)"
        ):
            analytics.shift_ladder(UST, CURVE, VD, [25, 25])
        with pytest.raises(
            ValueError, match=r"shifts_bp must contain distinct integers \(got 10\.5\)"
        ):
            analytics.shift_ladder(UST, CURVE, VD, [10.5])

    def test_settlement_date_in_risk_scenario_and_shift_ladder_usd_t_plus_1(self) -> None:
        assert analytics.risk(UST, CURVE, VD)["settlement_date"] == "2025-06-03"
        assert analytics.scenario(UST, CURVE, VD)["settlement_date"] == "2025-06-03"
        assert analytics.shift_ladder(UST, CURVE, VD)["settlement_date"] == "2025-06-03"

    def test_settlement_date_in_risk_scenario_and_shift_ladder_eur_t_plus_2(self) -> None:
        bond = BondTerms(coupon_pct=D("3"), maturity_date=date(2033, 11, 15), currency="EUR")
        expected = analytics.default_settlement(VD, "EUR").isoformat()
        assert analytics.risk(bond, CURVE, VD)["settlement_date"] == expected
        assert analytics.scenario(bond, CURVE, VD)["settlement_date"] == expected
        assert analytics.shift_ladder(bond, CURVE, VD)["settlement_date"] == expected


class TestGovernance:
    @pytest.mark.parametrize(
        ("tool", "kind", "role", "notional", "rationale", "expected", "reason"),
        [
            ("price_bond", "llm", None, None, None, "Allow", None),
            ("create_trade", "llm", "trader", "500000", None, "Allow", None),
            (
                "create_trade",
                "llm",
                "trader",
                "25000000",
                None,
                "RequireHumanApproval",
                "MATERIALITY_OVER_THRESHOLD",
            ),
            ("create_trade", "human", "trader", "25000000", None, "Deny", "MISSING_RATIONALE"),
            ("ingest_curve", "human", "viewer", None, None, "Deny", "INSUFFICIENT_ROLE"),
            (
                "purge_trades",
                "llm",
                "manager",
                None,
                "x" * 30,
                "Deny",
                "DESTRUCTIVE_REQUIRES_HUMAN",
            ),
            (
                "purge_trades",
                "human",
                "manager",
                None,
                "quarter-end clean-up approved by COO",
                "RequireDualHumanApproval",
                "DESTRUCTIVE_REQUIRES_DUAL_HITL",
            ),
        ],
    )
    def test_decision_matrix(
        self,
        tool: str,
        kind: str,
        role: str | None,
        notional: str | None,
        rationale: str | None,
        expected: str,
        reason: str | None,
    ) -> None:
        res = governance.check_policy(
            tool,
            kind,
            role,
            D(notional) if notional else None,
            None,
            rationale,  # type: ignore[arg-type]
        )
        assert res["decision"] == expected
        assert (res["clause"] or {}).get("reason") == reason
        assert res["framework_ref"]["framework"] == "FINOS-AIGF"

    def test_check_policy_returns_policy_sha256(self, tmp_path, monkeypatch) -> None:
        p = tmp_path / "policy.yaml"
        p.write_text("materiality_usd: 500000\n", encoding="utf-8")
        governance._load.cache_clear()
        monkeypatch.setenv("BONDFOUNDRY_POLICY_FILE", str(p))
        first = governance.check_policy("create_trade", "human", "trader", D("100"))
        p.write_text("materiality_usd: 750000\n", encoding="utf-8")
        governance._load.cache_clear()
        second = governance.check_policy("create_trade", "human", "trader", D("100"))
        assert len(first["policy_sha256"]) == 64
        assert first["policy_sha256"] != second["policy_sha256"]
        governance._load.cache_clear()

    def test_unknown_tool_fails_loudly(self) -> None:
        with pytest.raises(ValueError, match="TOOL_TIER"):
            governance.check_policy("rm_rf", "human", "manager")

    def test_governed_tool_catalogue(self) -> None:
        tools = {t["tool"]: t for t in governance.governed_tools()}
        assert tools["purge_trades"]["tier"] == "T3"
        assert tools["create_trade"]["tier"] == "T2"
        assert "AIR-SEC-24" in tools["create_trade"]["aigf_risks"]

    def test_aigf_lookup_by_id_and_keyword(self) -> None:
        by_id = governance.aigf_lookup("AIR-SEC-24")
        assert by_id["mapping"] and "create_trade" in by_id["tools_tagged"]
        by_kw = governance.aigf_lookup("audit")
        assert any(r["air_id"] == "AIR-DET-21" for r in by_kw["mapping"])

    @pytest.mark.parametrize("query", ["AIR-SEC-2", "air-sec-2"])
    def test_aigf_lookup_matches_id_queries_exactly(self, query: str) -> None:
        result = governance.aigf_lookup(query)
        assert [r["air_id"] for r in result["mapping"]] == ["AIR-SEC-2"]
        assert result["ids"] == ["AIR-SEC-2"]

    def test_aigf_lookup_returns_nothing_for_an_unknown_id(self) -> None:
        result = governance.aigf_lookup("AIR-PREV-1")
        assert result["mapping"] == []
        assert result["ids"] == []
        assert result["tools_tagged"] == []

    @pytest.mark.parametrize("query", ["", "   "])
    def test_aigf_lookup_rejects_empty_query(self, query: str) -> None:
        with pytest.raises(ValueError, match="query must not be empty"):
            governance.aigf_lookup(query)

    def test_verify_audit_chain_detects_tamper(self) -> None:
        rows = []
        prev = ZERO_HASH
        for i in range(1, 4):
            row = {
                "id": i,
                "ts": f"2026-05-01T00:00:0{i}Z",
                "tenant_id": "demo",
                "actor_id": "llm:s1",
                "actor_kind": "llm",
                "tool": "price_bond",
                "tier": 0,
                "event_type": "TOOL_INVOKE",
                "notional_usd": "0",
            }
            row["prev_hash"] = prev
            row["row_hash"] = prev = compute_row_hash(prev, row)
            rows.append(row)
        assert governance.verify_audit_chain(rows)["ok"] is True
        rows[1]["notional_usd"] = "999999"
        res = governance.verify_audit_chain(rows)
        assert res["ok"] is False
        assert res["tenants"][0]["first_divergent_id"] == 2

    @staticmethod
    def _audit_rows(ids: list[object]) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        prev = ZERO_HASH
        for i in ids:
            row: dict[str, object] = {
                "id": i,
                "ts": "2026-05-01T00:00:00Z",
                "tenant_id": "demo",
                "actor_id": "llm:s1",
                "actor_kind": "llm",
                "tool": "price_bond",
                "tier": 0,
                "event_type": "TOOL_INVOKE",
                "notional_usd": "0",
            }
            row["prev_hash"] = prev
            row["row_hash"] = prev = compute_row_hash(prev, row)
            rows.append(row)
        return rows

    def test_verify_audit_chain_ten_int_rows(self) -> None:
        rows = self._audit_rows(list(range(1, 11)))
        assert governance.verify_audit_chain(rows)["ok"] is True

    def test_verify_audit_chain_rejects_string_ids(self) -> None:
        rows = self._audit_rows([str(i) for i in range(1, 11)])
        res = governance.verify_audit_chain(rows)
        assert res["ok"] is False
        assert res["tenants"][0]["field"] == "id"
        assert "id must be an integer" in res["tenants"][0]["reason"]

    def test_verify_audit_chain_rejects_missing_id(self) -> None:
        rows = self._audit_rows([1])
        del rows[0]["id"]
        res = governance.verify_audit_chain(rows)
        assert res["ok"] is False
        assert res["tenants"][0]["field"] == "id"
        assert "id must be an integer" in res["tenants"][0]["reason"]

    def test_verify_audit_chain_rejects_bool_id(self) -> None:
        rows = self._audit_rows([True])
        res = governance.verify_audit_chain(rows)
        assert res["ok"] is False
        assert res["tenants"][0]["field"] == "id"
        assert "id must be an integer" in res["tenants"][0]["reason"]


class TestFix:
    def test_build_then_validate_round_trip(self) -> None:
        built = fix.build_new_order("US91282CJL55", "BUY", D("25000000"), D("99.10"))
        res = fix.validate_new_order(built["fix"], materiality_usd=D("1000000"))
        assert res["valid"] is True
        assert res["order"]["side"] == "BUY"
        assert res["gateway_translation"]["approx_notional"] == "24775000.00"
        assert res["gateway_translation"]["above_materiality"] is True

    @staticmethod
    def _reframe(pipe_msg: str) -> str:
        """Recompute BodyLength (9) and CheckSum (10) after editing a message."""
        fields = [f for f in pipe_msg.split("|") if f]
        body = "\x01".join(f for f in fields if f.split("=")[0] not in ("8", "9", "10")) + "\x01"
        head = f"8=FIX.4.4\x019={len(body.encode())}\x01"
        checksum = sum((head + body).encode()) % 256
        return f"{head}{body}10={checksum:03d}\x01"

    def test_unknown_tag_rejected(self) -> None:
        built = fix.build_new_order("US91282CJL55", "SELL", D("1000000"), D("101"))
        tampered = self._reframe(built["fix"].replace("|59=0|", "|59=0|9999=x|"))
        res = fix.validate_new_order(tampered)
        assert res["valid"] is False
        assert "unexpected tag 9999" in res["reason"]

    def test_rejects_first_non_ascii_character(self) -> None:
        built = fix.build_new_order("US91282CJL55", "BUY", D("1000000"), D("101"))
        message = built["fix"].replace("ORD-1", "ORDéñ")

        res = fix.validate_new_order(message)

        assert res["valid"] is False
        assert res["reject"] == "BusinessMessageReject (35=j)"
        assert "ASCII" in res["reason"]
        assert f"'é' at position {message.index('é')}" in res["reason"]
        assert "codec" not in res["reason"]

    def test_bad_checksum_and_body_length_are_dropped(self) -> None:
        built = fix.build_new_order("US91282CJL55", "SELL", D("1000000"), D("101"))["fix"]
        edited = built.replace("|38=1000000|", "|38=2000000|")
        res = fix.validate_new_order(edited)
        assert res["valid"] is False and "CheckSum (10)" in res["reason"]
        res = fix.validate_new_order(built.replace("|38=1000000|", "|38=10000000|"))
        assert res["valid"] is False and "BodyLength (9)" in res["reason"]
        assert fix.validate_new_order(self._reframe(edited))["valid"] is True

    def test_garbage_is_rejected_not_raised(self) -> None:
        res = fix.validate_new_order("hello world, not fix")
        assert res["valid"] is False

    @pytest.mark.parametrize(
        ("isin", "quantity", "price", "expected_flag"),
        [
            ("US91282CJL55", D("0"), D("99.10"), "--quantity"),
            ("US91282CJL55", D("-5"), D("99.10"), "--quantity"),
            ("US91282CJL55", D("NaN"), D("99.10"), "--quantity"),
            ("US91282CJL55", D("100"), D("-1"), "--price"),
            ("US91282CJL55", D("100"), D("Infinity"), "--price"),
            ("US91282CJL56", D("100"), D("99.10"), "--isin"),
            ("BAD", D("100"), None, "--isin"),
        ],
    )
    def test_build_rejects_invalid_inputs(
        self, isin: str, quantity: D, price: D | None, expected_flag: str
    ) -> None:
        with pytest.raises(ValueError, match=expected_flag):
            fix.build_new_order(isin, "BUY", quantity, price)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("notional", "abc"),
        ("notional", "inf"),
        ("notional", "nan"),
        ("coupon_pct", "4,25"),
        ("face_value", "nan"),
    ],
)
def test_batch_risk_rows_names_the_bad_number(column: str, value: str) -> None:
    good = {"isin": "GOOD", "coupon_pct": 4, "maturity_date": "2030-01-01"}
    bad = {**good, "isin": "BAD", column: value}

    bad_row, good_row = analytics.batch_risk_rows(
        [bad, good], date(2025, 6, 2), flat_yield_pct=D("4")
    )

    assert bad_row["error"] == f"ValueError: {column} must be a finite number, got {value!r}"
    assert good_row["error"] is None
    assert good_row["market_value"] is not None
