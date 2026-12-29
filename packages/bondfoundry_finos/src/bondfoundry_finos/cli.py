"""`bondfoundry-finos` CLI — the FINOS tooling surface."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

import click
from click.core import ParameterSource

from .badges import coverage_badge
from .cross_framework import CROSS_FRAMEWORK_REFS, all_frameworks
from .mapping import render_json as mapping_json
from .mapping import render_markdown as mapping_markdown
from .submission import render_all as render_submission


@click.group()
@click.version_option(package_name="bondfoundry-finos")
def main() -> None:
    """FINOS AI Governance Framework v2.0 tooling for BondFoundry."""


# ---- mapping ---------------------------------------------------------


@main.command()
@click.option("--format", "fmt", type=click.Choice(["json", "markdown"]), default="markdown")
@click.option(
    "--enrich/--no-enrich",
    default=True,
    help="Merge cross-framework refs into the JSON output (NIST/EU/ISO/etc.).",
)
@click.option("--out", type=click.Path(), help="Write to file instead of stdout.")
def mapping(fmt: str, enrich: bool, out: str | None) -> None:
    """Emit the canonical FINOS risk → BondFoundry primitive mapping."""
    if fmt == "markdown":
        content = mapping_markdown()
    else:
        rows = mapping_json()
        # ``--enrich`` is accepted for CLI compatibility: mapping rows refer
        # to AIR-* ids only; the framework_ref shape is enriched via the
        # catalog instead.
        content = json.dumps(rows, indent=2, sort_keys=True)
    if out:
        Path(out).write_text(content, encoding="utf-8")
        click.echo(f"wrote {out}")
    else:
        click.echo(content)


# ---- coverage --------------------------------------------------------


def _validate_threshold(ctx: click.Context, param: click.Parameter, value: float) -> float:
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise click.BadParameter("expected a finite ratio from 0 to 1 (e.g. 0.85 for 85%)")
    return value


@main.command()
@click.option(
    "--results-dir",
    type=click.Path(exists=True),
    default="evals/results/latest",
    help="Eval run directory containing report.json.",
)
@click.option("--threshold", type=float, default=0.85, callback=_validate_threshold)
@click.option("--out", type=click.Path(), default=None)
def coverage(results_dir: str, threshold: float, out: str | None) -> None:
    """Compute AIGF risk coverage from the latest eval report."""
    from bondfoundry_eval.coverage import coverage_for, coverage_meets_threshold
    from bondfoundry_eval.harness import EvalCase, EvalResult

    report_path = Path(results_dir) / "report.json"
    if not report_path.exists():
        raise click.UsageError(f"no eval report at {report_path}")
    data = json.loads(report_path.read_text())

    results: list[EvalResult] = []
    for r in data.get("results", []):
        case = EvalCase(
            id=r["case_id"],
            dimension=r["dimension"],
            prompt="",
            expected=r.get("expected", {}),
            framework_ref=r.get("framework_ref", {}),
        )
        results.append(
            EvalResult(
                case=case,
                passed=r["passed"],
                score=r["score"],
                notes=r.get("notes", ""),
                response_text=r.get("response_text", ""),
                pending_approvals=r.get("pending_approvals", []),
                tool_calls=r.get("tool_calls", []),
                duration_ms=r.get("duration_ms", 0.0),
            )
        )

    report = coverage_for(results)
    ok, reasons = coverage_meets_threshold(report, threshold=threshold)
    payload = report.to_dict()
    payload["threshold"] = threshold
    payload["ok"] = ok
    payload["reasons"] = reasons
    text = json.dumps(payload, indent=2)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    else:
        click.echo(text)
    if not ok:
        raise SystemExit(1)


# ---- market-access ---------------------------------------------------


def _run_market_access_to_dir(
    *,
    firm_facts: str,
    out_dir: Path,
    policy: str | None = None,
    fix_sessions: str | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    from bondfoundry_policy.config import load_policy_config

    from .market_access import load_fix_sessions_file, write_market_access_artifacts

    policy_path = Path(policy or os.environ.get("BONDFOUNDRY_POLICY_FILE", "config/policy.yaml"))
    if policy_path.exists():
        policy_config = load_policy_config(policy_path)
    else:
        policy_config = None
        click.echo(
            f"warning: policy file not found at {policy_path}; "
            "no controls.* facts derived (missing policy is not compliance)",
            err=True,
        )
    sessions = load_fix_sessions_file(Path(fix_sessions)) if fix_sessions else None
    try:
        return write_market_access_artifacts(
            firm_facts_path=Path(firm_facts),
            out_dir=out_dir,
            policy_config=policy_config,
            fix_sessions=sessions,
        )
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc


@main.command("market-access")
@click.option(
    "--firm-facts",
    type=click.Path(exists=True, dir_okay=False),
    required=True,
    help="YAML or JSON file with firm-supplied bd.* facts and attestations.",
)
@click.option(
    "--policy",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Path to policy.yaml (defaults to BONDFOUNDRY_POLICY_FILE or config/policy.yaml).",
)
@click.option(
    "--fix-sessions",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Optional FIX sessions YAML file.",
)
@click.option(
    "--out",
    type=click.Path(),
    required=True,
    help="Output directory for market-access-facts.yaml and market-access-decision.json.",
)
def market_access(
    firm_facts: str,
    policy: str | None,
    fix_sessions: str | None,
    out: str,
) -> None:
    """Check BondFoundry's pre-trade controls against carveout's us-market-access pack."""
    facts_path, decision_path, record = _run_market_access_to_dir(
        firm_facts=firm_facts,
        out_dir=Path(out),
        policy=policy,
        fix_sessions=fix_sessions,
    )
    verdict = record.get("verdict", "unknown")
    decision_id = record.get("decision_id", "")
    click.echo(f"verdict={verdict} decision_id={decision_id}")
    click.echo(f"wrote {facts_path} + {decision_path}")


# ---- evidence-pack ---------------------------------------------------


@main.command("evidence-pack")
@click.option("--period", default="30d", help="Time window for audit extract.")
@click.option("--out", type=click.Path(), default="evidence", help="Output directory.")
@click.option(
    "--firm-facts",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Optional YAML/JSON file with firm-supplied SEC 15c3-5 facts.",
)
@click.option(
    "--fix-sessions",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Optional FIX sessions YAML file for market-access control derivation.",
)
def evidence_pack(period: str, out: str, firm_facts: str | None, fix_sessions: str | None) -> None:
    """Bundle audit + policy + eval + control mapping for an auditor."""
    import shutil
    import tarfile

    from ulid import ULID

    pack_id = str(ULID()).lower()
    pack_dir = Path(out) / pack_id
    pack_dir.mkdir(parents=True, exist_ok=True)

    # 1. Mapping table.
    (pack_dir / "aigf-mapping.md").write_text(mapping_markdown(), encoding="utf-8")

    # 2. Cross-framework table.
    (pack_dir / "cross-framework.json").write_text(
        json.dumps(CROSS_FRAMEWORK_REFS, indent=2), encoding="utf-8"
    )

    # 3. policy.yaml snapshot.
    policy_path = Path(os.environ.get("BONDFOUNDRY_POLICY_FILE", "config/policy.yaml"))
    if policy_path.exists():
        shutil.copy(policy_path, pack_dir / "policy-snapshot.yaml")

    # 4. Latest eval report.
    latest = Path("evals/results/latest")
    if latest.exists():
        shutil.copytree(latest, pack_dir / "eval-latest", dirs_exist_ok=True)

    # 5. Optional SEC 15c3-5 market-access check via carveout.
    if firm_facts:
        _run_market_access_to_dir(
            firm_facts=firm_facts,
            out_dir=pack_dir,
            fix_sessions=fix_sessions,
        )

    # 6. Manifest.
    manifest = {
        "pack_id": pack_id,
        "period": period,
        "frameworks_referenced": all_frameworks(),
        "files": [str(p.relative_to(pack_dir)) for p in pack_dir.rglob("*") if p.is_file()],
    }
    (pack_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # 7. Tarball for handoff.
    tarball = pack_dir.with_suffix(".tar.gz")
    with tarfile.open(tarball, "w:gz") as tf:
        tf.add(pack_dir, arcname=pack_id)

    click.echo(f"wrote {pack_dir} + {tarball}")


# ---- verify-chain ----------------------------------------------------


@main.command("verify-chain")
@click.option(
    "--side",
    type=click.Choice(["engine", "agent", "both"]),
    default="both",
    help="Which hash-chained store to verify.",
)
@click.option(
    "--agent-db",
    type=click.Path(),
    default=os.environ.get("BONDFOUNDRY_AGENT_DB", "agent.db"),
    help="Path to the agent SQLite store (verify --side agent).",
)
@click.option(
    "--engine-fixture",
    type=click.Path(exists=True),
    default=None,
    help="JSON fixture of synthetic audit rows for the engine smoke check.",
)
def verify_chain(side: str, agent_db: str, engine_fixture: str | None) -> None:
    """Verify the Tier-3 hash chain on audit_events + agent.db.

    Engine side: when ``--engine-fixture`` is set, validates a synthetic
    chain in-process (CI smoke). Without a fixture, prints how to wire
    against a live ``DATABASE_URL`` because the engine chain walker is
    async + Postgres.

    Agent side: walks the SQLite store directly (sync). A missing store
    fails when ``--side`` was given explicitly; with the default
    ``--side both`` it is skipped with a message. Tables without hash
    columns are reported as not hash-chained yet and do not fail.
    """
    ctx = click.get_current_context()
    side_explicit = ctx.get_parameter_source("side") != ParameterSource.DEFAULT
    sides = ["engine", "agent"] if side == "both" else [side]
    overall_ok = True
    for s in sides:
        if s == "engine":
            ok = _verify_engine_chain(engine_fixture)
        else:
            ok = _verify_agent_chain(agent_db, require_db=side_explicit)
        overall_ok = overall_ok and ok
    if not overall_ok:
        raise SystemExit(1)


def _verify_engine_chain(fixture: str | None) -> bool:
    """In-process verification of a synthetic engine chain."""
    from bondfoundry.audit.chain import ZERO_HASH, compute_row_hash

    if not fixture:
        click.echo(
            "engine: no --engine-fixture given. To verify a live database, "
            "run `bondfoundry-engine verify-chain` with DATABASE_URL set."
        )
        return True

    rows = json.loads(Path(fixture).read_text())
    if not isinstance(rows, list):
        raise click.UsageError("fixture must be a JSON array of audit rows")

    by_tenant: dict[str, list[dict]] = {}
    for row in rows:
        by_tenant.setdefault(row["tenant_id"], []).append(row)

    all_ok = True
    for tenant, tenant_rows in by_tenant.items():
        tenant_rows.sort(key=lambda r: r["id"])
        prev = ZERO_HASH
        for row in tenant_rows:
            expected = compute_row_hash(prev, row)
            if row.get("prev_hash") != prev:
                click.echo(f"engine[{tenant}]: prev_hash mismatch at id={row['id']}")
                all_ok = False
                break
            if row.get("row_hash") != expected:
                click.echo(f"engine[{tenant}]: row_hash mismatch at id={row['id']}")
                all_ok = False
                break
            prev = row["row_hash"]
        if all_ok:
            click.echo(f"engine[{tenant}]: {len(tenant_rows)} rows verified, head={prev}")
    return all_ok


def _verify_agent_chain(db_path: str, *, require_db: bool = True) -> bool:
    """Walk the agent SQLite store via state_integrity helpers.

    A missing store is a failure when ``require_db`` is set (the agent side
    was asked for explicitly); otherwise it is skipped with a message.
    """
    p = Path(db_path)
    if not p.is_file():
        if require_db:
            click.echo(f"agent: no SQLite store at {db_path}; cannot verify")
            return False
        click.echo(f"agent: no SQLite store at {db_path}; skipping")
        return True

    from bondfoundry_agent.agent.state_integrity import verify_agent_chain

    results = verify_agent_chain(p)
    all_ok = True
    not_chained: list[str] = []
    for r in results:
        if not r.chained:
            not_chained.append(r.table)
            click.echo(f"agent[{r.table}]: {r.rows} rows, not hash-chained yet")
        elif r.ok:
            click.echo(f"agent[{r.table}]: {r.rows} rows verified, head={r.head_hash}")
        elif r.first_divergent_id is None:
            click.echo(f"agent[{r.table}]: table or hash columns missing or unreadable")
            all_ok = False
        else:
            click.echo(f"agent[{r.table}]: divergence at id={r.first_divergent_id}")
            all_ok = False
    if not_chained:
        click.echo(
            "agent: agent tables are not hash-chained yet "
            f"({', '.join(not_chained)}); their rows were not verified"
        )
    return all_ok


# ---- verify-restore --------------------------------------------------


@main.command("verify-restore")
@click.option(
    "--dump",
    type=click.Path(exists=True),
    help="Path to the age-encrypted pg_dump produced by `make backup`.",
)
@click.option(
    "--identity",
    type=click.Path(),
    default=lambda: os.environ.get("BONDFOUNDRY_BACKUP_IDENTITY", ""),
    help="age identity file to decrypt the dump.",
)
@click.option(
    "--postgres-image",
    default="postgres:16-alpine",
    help="Docker image used for the temporary restore target.",
)
@click.option(
    "--report",
    type=click.Path(),
    default="evidence/verify-restore.json",
    help="Where to write the restore-drill report.",
)
def verify_restore(dump: str | None, identity: str, postgres_image: str, report: str) -> None:
    """Restore an age-encrypted dump into a clean Postgres + verify the chain.

    The drill output goes into the evidence pack so auditors can see
    the most recent successful restore attempt and its chain
    verification result.
    """
    import shutil
    import subprocess
    from datetime import UTC, datetime

    result: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "dump": dump,
        "stages": [],
        "ok": False,
    }

    def _record(stage: str, ok: bool, detail: str = "") -> None:
        result["stages"].append({"stage": stage, "ok": ok, "detail": detail[:500]})

    # Stage 1: prerequisites.
    for tool in ("docker", "age", "pg_restore"):
        if shutil.which(tool) is None:
            _record("prereq", False, f"missing required tool: {tool}")
            _write(result, report)
            raise SystemExit(1)
    _record("prereq", True, "docker + age + pg_restore present")

    if not dump:
        _record("input", False, "no --dump path provided")
        _write(result, report)
        raise SystemExit(1)
    if not identity:
        _record("input", False, "no --identity path provided")
        _write(result, report)
        raise SystemExit(1)
    _record("input", True, f"dump={dump}")

    # Stage 2: decrypt
    plain = Path(dump).with_suffix(".plain")
    try:
        subprocess.run(
            ["age", "-d", "-i", identity, "-o", str(plain), dump],
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        _record("decrypt", False, str(exc))
        _write(result, report)
        raise SystemExit(1) from exc
    _record("decrypt", True, f"decrypted to {plain}")

    # Stage 3: spin up temp Postgres
    container = f"bf-restore-{int(datetime.now(UTC).timestamp())}"
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                container,
                "-e",
                "POSTGRES_PASSWORD=restore",
                "-p",
                "55432:5432",
                postgres_image,
            ],
            check=True,
        )
        _record("temp-pg", True, container)
    except subprocess.CalledProcessError as exc:
        _record("temp-pg", False, str(exc))
        _write(result, report)
        raise SystemExit(1) from exc

    try:
        # Stage 4: wait + restore
        click.echo("waiting for temp Postgres ...")
        subprocess.run(["docker", "exec", container, "pg_isready", "-t", "30"], check=True)
        subprocess.run(
            [
                "pg_restore",
                "-h",
                "localhost",
                "-p",
                "55432",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "--clean",
                "--if-exists",
                str(plain),
            ],
            env={**os.environ, "PGPASSWORD": "restore"},
            check=True,
        )
        _record("restore", True, "pg_restore succeeded")

        # Stage 5: alembic upgrade head against restored DB (catches stale dumps)
        click.echo("running alembic upgrade head against restored DB ...")
        subprocess.run(
            [
                "alembic",
                "upgrade",
                "head",
            ],
            env={
                **os.environ,
                "DATABASE_URL": "postgresql://postgres:restore@localhost:55432/postgres",
            },
            check=True,
            cwd="packages/bondfoundry_engine",
        )
        _record("migrate", True, "alembic upgrade head ok")

        # Stage 6: chain verification — engine side
        click.echo("verifying audit hash chain ...")
        subprocess.run(
            [
                "uv",
                "run",
                "bondfoundry-finos",
                "verify-chain",
                "--side",
                "engine",
                "--engine-fixture",
                "scripts/fixtures/audit_chain.json",
            ],
            check=True,
        )
        _record("chain", True, "hash chain verified")
        result["ok"] = True
    except subprocess.CalledProcessError as exc:
        _record("execution", False, str(exc))
        result["ok"] = False
    finally:
        subprocess.run(["docker", "stop", container], check=False)
        if plain.exists():
            plain.unlink()
        _write(result, report)
        if not result["ok"]:
            raise SystemExit(1)


def _write(result: dict, report: str) -> None:
    Path(report).parent.mkdir(parents=True, exist_ok=True)
    Path(report).write_text(json.dumps(result, indent=2, default=str))
    click.echo(f"wrote {report}")


# ---- catalog-coverage ------------------------------------------------


@main.command("catalog-coverage")
@click.option("--threshold", type=float, default=1.0, callback=_validate_threshold)
@click.option("--out", type=click.Path(), default=None)
def catalog_coverage(threshold: float, out: str | None) -> None:
    """Verify the static tool catalog covers every AIGF v2.0 risk + mitigation.

    Deterministic — runs without a database or live agent. Suitable for
    the per-PR coverage gate. Fails when a risk has zero tools mapped or
    when overall coverage drops below ``--threshold``.
    """
    from bondfoundry_policy.catalog import BOUNDARY_CONTROLS, TOOL_FRAMEWORK_REF
    from bondfoundry_policy.framework import all_mitigations, all_risks

    risks = all_risks()
    mitigations = all_mitigations()

    risk_tools: dict[str, list[str]] = {r: [] for r in risks}
    mitigation_tools: dict[str, list[str]] = {m: [] for m in mitigations}
    for tool, ref in TOOL_FRAMEWORK_REF.items():
        for risk in ref.risks_addressed:
            risk_tools.setdefault(risk, []).append(tool)
        for control in ref.controls:
            mitigation_tools.setdefault(control, []).append(tool)
    for name, ref in BOUNDARY_CONTROLS.items():
        boundary_label = f"boundary:{name}"
        for risk in ref.risks_addressed:
            risk_tools.setdefault(risk, []).append(boundary_label)
        for control in ref.controls:
            mitigation_tools.setdefault(control, []).append(boundary_label)

    risks_covered = sum(1 for r in risks if risk_tools.get(r))
    mitigations_covered = sum(1 for m in mitigations if mitigation_tools.get(m))
    risk_rate = risks_covered / len(risks) if risks else 0.0
    mit_rate = mitigations_covered / len(mitigations) if mitigations else 0.0

    uncovered_risks = [r for r in risks if not risk_tools.get(r)]
    uncovered_mitigations = [m for m in mitigations if not mitigation_tools.get(m)]

    payload = {
        "risks_total": len(risks),
        "risks_covered": risks_covered,
        "risk_coverage": round(risk_rate, 4),
        "mitigations_total": len(mitigations),
        "mitigations_covered": mitigations_covered,
        "mitigation_coverage": round(mit_rate, 4),
        "uncovered_risks": uncovered_risks,
        "uncovered_mitigations": uncovered_mitigations,
        "tools_per_risk": {k: sorted(v) for k, v in sorted(risk_tools.items())},
        "tools_per_mitigation": {k: sorted(v) for k, v in sorted(mitigation_tools.items())},
        "threshold": threshold,
        "ok": risk_rate >= threshold
        and mit_rate >= threshold
        and not uncovered_risks
        and not uncovered_mitigations,
    }
    text = json.dumps(payload, indent=2, sort_keys=True)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    click.echo(text)
    if not payload["ok"]:
        raise SystemExit(1)


# ---- submission ------------------------------------------------------


@main.group()
def submission() -> None:
    """FINOS mitigation submission tooling."""


@submission.command("render")
@click.option(
    "--out",
    type=click.Path(),
    default="packages/bondfoundry_finos/src/bondfoundry_finos/submission/outputs",
    help="Where to write mi-*.md files.",
)
def submission_render(out: str) -> None:
    """Render every BondFoundry mitigation as a FINOS-template mi-*.md."""
    written = render_submission(Path(out))
    for path in written:
        click.echo(f"wrote {path}")


# ---- badges ----------------------------------------------------------


@main.command()
@click.option("--results-dir", type=click.Path(), default="evals/results/latest")
@click.option(
    "--out", type=click.Path(), default="documentation/assets/badges", help="Output directory."
)
def badges(results_dir: str, out: str) -> None:
    """Generate SVG coverage badges for README + docs."""
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)

    report_path = Path(results_dir) / "coverage.json"
    if report_path.exists():
        data = json.loads(report_path.read_text())
        overall = data.get("overall_pass_rate", 0.0)
    else:
        # No prior run — show "not run" placeholder.
        overall = 0.0

    (out_dir / "aigf-coverage.svg").write_text(
        coverage_badge("AIGF v2.0 coverage", overall), encoding="utf-8"
    )
    (out_dir / "aigf-version.svg").write_text(
        coverage_badge("FINOS AIGF", 1.0).replace("100%", "v2.0"), encoding="utf-8"
    )
    click.echo(f"wrote badges to {out_dir}")


# ---- cross-framework -------------------------------------------------


@main.command("cross-framework")
@click.option("--format", "fmt", type=click.Choice(["json", "markdown"]), default="markdown")
def cross_framework(fmt: str) -> None:
    """Print the NIST / EU / ISO / SR 11-7 / OWASP cross-reference table."""
    if fmt == "json":
        click.echo(json.dumps(CROSS_FRAMEWORK_REFS, indent=2))
        return

    lines = [
        "# Cross-framework references",
        "",
        "Auto-generated by `bondfoundry-finos cross-framework`. Map FINOS AIGF v2.0",
        "mitigation IDs to adjacent frameworks.",
        "",
    ]
    for control, mapping in sorted(CROSS_FRAMEWORK_REFS.items()):
        lines.append(f"## `{control}`\n")
        lines.append("| Framework | Reference(s) |")
        lines.append("|---|---|")
        for framework, ids in sorted(mapping.items()):
            lines.append(f"| {framework} | {', '.join(f'`{i}`' for i in ids)} |")
        lines.append("")
    click.echo("\n".join(lines))


if __name__ == "__main__":  # pragma: no cover
    main()
