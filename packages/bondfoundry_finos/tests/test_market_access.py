"""Tests for BondFoundry's SEC 15c3-5 / carveout market-access integration."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from bondfoundry_finos.cli import main
from bondfoundry_finos.market_access import (
    CARVEOUT_INSTALL_HINT,
    derive_facts,
    evaluate_market_access,
    merge_facts,
)
from bondfoundry_policy.config import load_policy_config
from click.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[3]
POLICY_YAML = REPO_ROOT / "config" / "policy.yaml"
FIRM_YAML = Path(__file__).resolve().parent / "fixtures" / "firm.yaml"


def test_derive_facts_from_policy_yaml_has_expected_controls_and_no_bd_keys() -> None:
    cfg = load_policy_config(POLICY_YAML)
    facts = derive_facts(cfg)

    assert facts == {
        "controls.credit_capital_thresholds": True,
        "controls.pre_order_regulatory_checks": True,
    }
    assert not any(k.startswith("bd.") for k in facts)
    assert "controls.restricted_securities_block" not in facts


def test_derive_facts_with_fix_sessions_adds_fix_controls_only() -> None:
    cfg = load_policy_config(POLICY_YAML)
    sessions = [
        {
            "sender_comp_id": "DESK",
            "target_comp_id": "BF",
            "tenant_id": "demo",
            "portfolio_id": "rates",
            "fix_actor_id": "engine:fix:DESK",
        }
    ]
    facts = derive_facts(cfg, sessions)

    assert facts == {
        "controls.credit_capital_thresholds": True,
        "controls.pre_order_regulatory_checks": True,
        "controls.erroneous_order_parameters": True,
        "controls.access_restricted_to_authorized": True,
    }
    assert not any(k.startswith("bd.") for k in facts)
    assert "controls.restricted_securities_block" not in facts


def test_derive_facts_with_none_policy_returns_empty() -> None:
    assert derive_facts(None) == {}


def test_merge_facts_lets_firm_override() -> None:
    derived = {"controls.pre_order_regulatory_checks": True}
    firm = {
        "bd.has_market_access": True,
        "controls.pre_order_regulatory_checks": False,
    }
    merged = merge_facts(derived, firm)
    assert merged["bd.has_market_access"] is True
    assert merged["controls.pre_order_regulatory_checks"] is False


def test_evaluate_market_access_without_carveout_gives_install_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "carveout", None)
    with pytest.raises(RuntimeError, match="carveout is not installed"):
        evaluate_market_access({"bd.has_market_access": True})


def test_cli_market_access_without_carveout_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(sys.modules, "carveout", None)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["market-access", "--firm-facts", str(FIRM_YAML), "--out", str(tmp_path)],
    )
    assert result.exit_code != 0
    assert CARVEOUT_INSTALL_HINT.splitlines()[0] in result.output


def test_carveout_empty_facts_are_unknown_scope_not_compliant() -> None:
    pytest.importorskip("carveout")
    record = evaluate_market_access({})

    assert record["decision_id"]
    assert record["inputs"] == {}
    assert record["scope"] == "unknown"
    assert record["rule_ids_evaluated"] == []
    assert record["verdict"] == "escalate"
    assert "bd.has_market_access" in record["scope_unknown_facts"]


def test_carveout_decision_distinguishes_missing_policy_from_policy_with_controls(
    tmp_path: Path,
) -> None:
    pytest.importorskip("carveout")
    runner = CliRunner()

    missing_policy_path = tmp_path / "does-not-exist.yaml"
    missing_dir = tmp_path / "missing-policy"
    missing_result = runner.invoke(
        main,
        ["market-access", "--firm-facts", str(FIRM_YAML), "--out", str(missing_dir)],
        env={"BONDFOUNDRY_POLICY_FILE": str(missing_policy_path)},
    )
    assert missing_result.exit_code == 0, missing_result.output

    missing_facts = yaml.safe_load(
        (missing_dir / "market-access-facts.yaml").read_text(encoding="utf-8")
    )
    assert missing_facts["bd.has_market_access"] is True
    assert not any(k.startswith("controls.") for k in missing_facts)

    missing_record = json.loads(
        (missing_dir / "market-access-decision.json").read_text(encoding="utf-8")
    )
    assert missing_record["decision_id"]
    assert missing_record["scope"] == "yes"
    assert missing_record["verdict"] == "escalate"
    missing_unknown = {
        fact for finding in missing_record["findings"] for fact in finding["unknown_facts"]
    }
    assert "controls.credit_capital_thresholds" in missing_unknown
    assert "controls.pre_order_regulatory_checks" in missing_unknown

    with_policy_dir = tmp_path / "with-policy"
    result = runner.invoke(
        main,
        [
            "market-access",
            "--firm-facts",
            str(FIRM_YAML),
            "--policy",
            str(POLICY_YAML),
            "--out",
            str(with_policy_dir),
        ],
    )
    assert result.exit_code == 0, result.output

    facts_out = with_policy_dir / "market-access-facts.yaml"
    decision_out = with_policy_dir / "market-access-decision.json"
    assert facts_out.is_file()
    assert decision_out.is_file()

    facts = yaml.safe_load(facts_out.read_text(encoding="utf-8"))
    assert facts["bd.has_market_access"] is True
    assert facts["controls.credit_capital_thresholds"] is True
    assert facts["controls.pre_order_regulatory_checks"] is True
    assert "controls.restricted_securities_block" not in facts

    record = json.loads(decision_out.read_text(encoding="utf-8"))
    assert record["decision_id"]
    assert record["scope"] == "yes"
    assert record["verdict"] == "escalate"
    with_policy_unknown = {
        fact for finding in record["findings"] for fact in finding["unknown_facts"]
    }
    assert "controls.credit_capital_thresholds" not in with_policy_unknown
    assert "controls.pre_order_regulatory_checks" not in with_policy_unknown
    assert "controls.restricted_securities_block" in with_policy_unknown


def test_evidence_pack_includes_market_access_with_policy_controls(tmp_path: Path) -> None:
    pytest.importorskip("carveout")
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "evidence-pack",
            "--period",
            "7d",
            "--out",
            str(tmp_path),
            "--firm-facts",
            str(FIRM_YAML),
        ],
        env={"BONDFOUNDRY_POLICY_FILE": str(POLICY_YAML)},
    )
    assert result.exit_code == 0, result.output

    pack_dirs = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert len(pack_dirs) == 1
    pack_dir = pack_dirs[0]
    assert (pack_dir / "policy-snapshot.yaml").is_file()
    assert (pack_dir / "market-access-facts.yaml").is_file()
    assert (pack_dir / "market-access-decision.json").is_file()

    facts = yaml.safe_load((pack_dir / "market-access-facts.yaml").read_text(encoding="utf-8"))
    assert facts["bd.has_market_access"] is True
    assert facts["controls.credit_capital_thresholds"] is True
    assert facts["controls.pre_order_regulatory_checks"] is True
    assert "controls.restricted_securities_block" not in facts

    record = json.loads((pack_dir / "market-access-decision.json").read_text(encoding="utf-8"))
    assert record["decision_id"]
    assert record["scope"] == "yes"
    assert record["verdict"] == "escalate"

    manifest = json.loads((pack_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "market-access-facts.yaml" in manifest["files"]
    assert "market-access-decision.json" in manifest["files"]


def test_evidence_pack_missing_policy_omits_controls_and_escalates(tmp_path: Path) -> None:
    pytest.importorskip("carveout")
    runner = CliRunner()
    missing_policy = tmp_path / "missing-policy.yaml"
    out_dir = tmp_path / "out"
    result = runner.invoke(
        main,
        [
            "evidence-pack",
            "--period",
            "7d",
            "--out",
            str(out_dir),
            "--firm-facts",
            str(FIRM_YAML),
        ],
        env={"BONDFOUNDRY_POLICY_FILE": str(missing_policy)},
    )
    assert result.exit_code == 0, result.output

    pack_dirs = [p for p in out_dir.iterdir() if p.is_dir()]
    assert len(pack_dirs) == 1
    pack_dir = pack_dirs[0]
    assert not (pack_dir / "policy-snapshot.yaml").exists()
    assert (pack_dir / "market-access-facts.yaml").is_file()
    assert (pack_dir / "market-access-decision.json").is_file()

    facts = yaml.safe_load((pack_dir / "market-access-facts.yaml").read_text(encoding="utf-8"))
    assert facts["bd.has_market_access"] is True
    assert not any(k.startswith("controls.") for k in facts)

    record = json.loads((pack_dir / "market-access-decision.json").read_text(encoding="utf-8"))
    assert record["decision_id"]
    assert record["scope"] == "yes"
    assert record["verdict"] == "escalate"
    unknown = {fact for finding in record["findings"] for fact in finding["unknown_facts"]}
    assert "controls.credit_capital_thresholds" in unknown
    assert "controls.pre_order_regulatory_checks" in unknown

    manifest = json.loads((pack_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "market-access-facts.yaml" in manifest["files"]
    assert "market-access-decision.json" in manifest["files"]
