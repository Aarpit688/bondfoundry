"""Check the Claude Code / Codex plugin files.

    python3 scripts/ci/check_plugin.py

Checks that `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` and `.mcp.json`
parse and agree, that every skill has a SKILL.md whose YAML frontmatter loads cleanly with
`yaml.safe_load`, whose `name` matches its folder and which has a `description`, and that
every command has a valid YAML frontmatter description. `claude plugin validate .` is the
full check; this one runs in CI without the claude CLI.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_SKILLS = {"bond-quant-analyst", "credit-risk-analyst", "mnpi-compliance-reviewer"}
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n(.*)", re.S)


def _load_json(root: Path, rel: str, errors: list[str]) -> dict[str, Any]:
    try:
        data = json.loads((root / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        errors.append(f"{rel}: {exc}")
        return {}
    return data if isinstance(data, dict) else {}


def _frontmatter(root: Path, rel: str, errors: list[str]) -> tuple[dict[str, Any], str]:
    text = (root / rel).read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        errors.append(f"{rel}: no YAML frontmatter")
        return {}, ""
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        errors.append(f"{rel}: invalid YAML frontmatter: {exc}")
        return {}, match.group(2)
    if not isinstance(parsed, dict):
        errors.append(f"{rel}: YAML frontmatter must be a mapping")
        return {}, match.group(2)
    return parsed, match.group(2)


def check_plugin(root: Path = ROOT) -> tuple[list[str], str | None, int]:
    errors: list[str] = []
    plugin = _load_json(root, ".claude-plugin/plugin.json", errors)
    market = _load_json(root, ".claude-plugin/marketplace.json", errors)
    mcp = _load_json(root, ".mcp.json", errors)

    name = plugin.get("name")
    if name != "bondfoundry":
        errors.append(f"plugin.json: name is {name!r}, expected 'bondfoundry'")
    for field in ("description", "homepage", "license", "author"):
        if not plugin.get(field):
            errors.append(f"plugin.json: missing {field}")
    for field in ("name", "owner", "plugins"):
        if field not in market:
            errors.append(f"marketplace.json: missing {field}")
    entries = [p for p in market.get("plugins", []) if p.get("name") == name]
    if len(entries) != 1:
        errors.append(f"marketplace.json: expected one entry named {name!r}")
    elif entries[0].get("source") not in ("./", "."):
        errors.append('marketplace.json: the plugin source should be the repository root, "./"')

    servers = mcp.get("mcpServers", {})
    server = servers.get("bondfoundry")
    if not server:
        errors.append(".mcp.json: no mcpServers.bondfoundry entry")
    else:
        command = " ".join([server.get("command", ""), *server.get("args", [])])
        if "bondfoundry-mcp" not in command or "--mode desk" not in command:
            errors.append(".mcp.json: the server does not run `bondfoundry-mcp --mode desk`")

    governed = servers.get("bondfoundry-governed")
    if not governed:
        errors.append(".mcp.json: no mcpServers.bondfoundry-governed entry")
    else:
        gov_cmd = " ".join([governed.get("command", ""), *governed.get("args", [])])
        if (
            "bondfoundry-mcp" not in gov_cmd
            or "--mode governed" not in gov_cmd
            or "--transport stdio" not in gov_cmd
        ):
            errors.append(
                ".mcp.json: bondfoundry-governed does not run "
                "`bondfoundry-mcp --mode governed --transport stdio`"
            )
        for env_var in ("DATABASE_URL", "BONDFOUNDRY_ACTOR_ID"):
            if env_var not in gov_cmd:
                errors.append(
                    f".mcp.json: bondfoundry-governed must check {env_var} before starting"
                )

    skills_dir = root / "skills"
    found = {p.name for p in skills_dir.iterdir() if p.is_dir()} if skills_dir.is_dir() else set()
    for missing in sorted(EXPECTED_SKILLS - found):
        errors.append(f"skills/{missing}/SKILL.md is missing")
    for skill in sorted(found):
        rel = f"skills/{skill}/SKILL.md"
        if not (root / rel).is_file():
            errors.append(f"{rel} is missing")
            continue
        fields, body = _frontmatter(root, rel, errors)
        if not fields and errors and "invalid YAML frontmatter" in errors[-1]:
            continue
        if fields.get("name") != skill:
            errors.append(f"{rel}: name {fields.get('name')!r} does not match its folder")
        if not fields.get("description"):
            errors.append(f"{rel}: no description")
        if len(body.splitlines()) > 150:
            errors.append(f"{rel}: over 150 lines; link to the docs instead of copying them")

    commands_dir = root / "commands"
    for cmd in sorted(commands_dir.glob("*.md")) if commands_dir.is_dir() else []:
        fields, _ = _frontmatter(root, f"commands/{cmd.name}", errors)
        if fields and not fields.get("description"):
            errors.append(f"commands/{cmd.name}: no description")

    return errors, name if isinstance(name, str) else None, len(found)


def main(root: Path = ROOT) -> int:
    errors, name, count = check_plugin(root)
    if errors:
        print("\n".join("FAIL " + e for e in errors))
        return 1
    print(f"ok   plugin {name}: {count} skills, manifests and .mcp.json parse")
    return 0


if __name__ == "__main__":
    sys.exit(main())
