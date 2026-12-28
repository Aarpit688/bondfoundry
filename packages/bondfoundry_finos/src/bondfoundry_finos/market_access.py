"""Derive SEC 15c3-5 (US market access) control facts and run carveout.

17 CFR 240.15c3-5 binds a broker-dealer with market access; BondFoundry is a
buy-side desk. The facts derived here cover only what BondFoundry's own
configuration can show. Firm-level facts (``bd.*`` and any attestations) must
come from the user and are never guessed by code.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sized
from pathlib import Path
from typing import Any

import yaml
from bondfoundry_policy.config import PolicyConfig

DEFAULT_PACK = "us-market-access"
CARVEOUT_REF = "64631c419c155d5cc32d2be7550a1406ab74299b"
CARVEOUT_INSTALL_HINT = (
    "carveout is not installed. Install the optional extra with:\n"
    f'  uv pip install "carveout @ git+https://github.com/esploro-group/carveout@{CARVEOUT_REF}"'
)


def derive_facts(
    policy_config: PolicyConfig | None,
    fix_sessions: Sized | None = None,
) -> dict[str, bool]:
    """Return only the ``controls.*`` facts backed by BondFoundry configuration.

    Every fact that BondFoundry cannot establish from its own config (all
    ``bd.*`` facts, restricted-securities lists, post-trade surveillance,
    direct/exclusive control, annual reviews, CEO certification) is left out so
    ``carveout`` answers ``escalate`` rather than guess.

    When ``policy_config`` is ``None`` (missing policy file), no ``controls.*``
    facts are derived and an empty fact set is returned. That represents
    missing evidence, not compliance — ``carveout`` returns ``escalate`` with
    unknown scope or unknown control facts rather than passing.
    """
    facts: dict[str, bool] = {}

    if policy_config is not None:
        # controls.credit_capital_thresholds ((c)(1)(i)):
        # Implemented by PolicyConfig.materiality_usd and per-portfolio
        # overrides (packages/bondfoundry_policy/src/bondfoundry_policy/config.py)
        # together with SessionAggregateLedger against split-trade evasion
        # (packages/bondfoundry_policy/src/bondfoundry_policy/thresholds.py).
        if policy_config.materiality_usd.is_finite() and policy_config.materiality_usd > 0:
            facts["controls.credit_capital_thresholds"] = True

        # controls.pre_order_regulatory_checks ((c)(2)(i)):
        # Implemented by bondfoundry_policy.gate.evaluate
        # (packages/bondfoundry_policy/src/bondfoundry_policy/gate.py), which
        # enforces tiers, roles, llm_blocked_tools, materiality/rationale
        # thresholds, and dual-HITL before state-changing tool calls execute.
        facts["controls.pre_order_regulatory_checks"] = True

    # controls.restricted_securities_block ((c)(2)(ii)) is intentionally NOT
    # derived here: PolicyConfig.llm_blocked_tools blocks tools from LLM
    # authorship, not individual restricted securities/ISINs.

    if fix_sessions is not None and len(fix_sessions) > 0:
        # controls.erroneous_order_parameters ((c)(1)(ii)):
        # Implemented by validate_new_order_single
        # (packages/bondfoundry_fix/src/bondfoundry_fix/fields.py), which
        # rejects unknown tags, non-positive/non-finite OrderQty (38), bad
        # Price (44), missing Limit price, non-12-char Symbol/ISIN (55), and
        # unsupported Side (54) / OrdType (40) before order routing.
        facts["controls.erroneous_order_parameters"] = True

        if policy_config is not None:
            # controls.access_restricted_to_authorized ((c)(2)(iii)):
            # Implemented by SessionMapping.require
            # (packages/bondfoundry_fix/src/bondfoundry_fix/session_mapping.py),
            # which rejects unknown (SenderCompID, TargetCompID) logons, and
            # bondfoundry_policy.gate.evaluate role_satisfies_tier checks
            # (packages/bondfoundry_policy/src/bondfoundry_policy/gate.py).
            # Note: over HTTP, actor headers are not authenticated yet (#1).
            facts["controls.access_restricted_to_authorized"] = True

    return facts


def load_facts_file(path: Path) -> dict[str, Any]:
    """Load a YAML or JSON facts file into a dictionary."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"facts file {path} must contain a mapping, got {type(raw).__name__}")
    return dict(raw)


def load_fix_sessions_file(path: Path) -> list[dict[str, Any]]:
    """Load the ``sessions`` list from a FIX sessions YAML file without requiring bondfoundry-fix."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        raise ValueError(
            f"FIX sessions file {path} must contain a mapping, got {type(raw).__name__}"
        )
    sessions = raw.get("sessions") or []
    if not isinstance(sessions, list):
        raise ValueError(f"FIX sessions file {path}: 'sessions' must be a list")
    return sessions


def merge_facts(
    derived: Mapping[str, Any],
    firm_facts: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge derived ``controls.*`` facts with user-supplied firm facts.

    Explicit firm-supplied values take precedence so an operator can override a
    control they have disabled or not deployed operationally.
    """
    return {**derived, **firm_facts}


def evaluate_market_access(
    facts: Mapping[str, Any],
    *,
    pack_name: str = DEFAULT_PACK,
    require_approved: bool = True,
) -> dict[str, Any]:
    """Run carveout against ``facts`` and return the decision record dictionary."""
    try:
        import carveout
    except ImportError as exc:
        raise RuntimeError(CARVEOUT_INSTALL_HINT) from exc

    pack = carveout.load_pack(pack_name)
    decision = carveout.check(pack, facts, require_approved=require_approved)
    return dict(decision.to_record())


def write_market_access_artifacts(
    *,
    firm_facts_path: Path,
    out_dir: Path,
    policy_config: PolicyConfig | None,
    fix_sessions: Sized | None = None,
    pack_name: str = DEFAULT_PACK,
) -> tuple[Path, Path, dict[str, Any]]:
    """Derive facts, merge with firm facts, run carveout, and write both artifacts."""
    derived = derive_facts(policy_config, fix_sessions)
    firm_facts = load_facts_file(firm_facts_path)
    merged = merge_facts(derived, firm_facts)

    record = evaluate_market_access(merged, pack_name=pack_name)

    out_dir.mkdir(parents=True, exist_ok=True)
    facts_path = out_dir / "market-access-facts.yaml"
    decision_path = out_dir / "market-access-decision.json"
    facts_path.write_text(yaml.safe_dump(merged, sort_keys=True), encoding="utf-8")
    decision_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return facts_path, decision_path, record


__all__ = [
    "CARVEOUT_INSTALL_HINT",
    "DEFAULT_PACK",
    "derive_facts",
    "evaluate_market_access",
    "load_facts_file",
    "load_fix_sessions_file",
    "merge_facts",
    "write_market_access_artifacts",
]
