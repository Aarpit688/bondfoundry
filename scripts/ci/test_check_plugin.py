import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from check_plugin import ROOT, check_plugin


def _write_minimal_plugin(root: Path, description: str) -> None:
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin/plugin.json").write_text(
        json.dumps(
            {
                "name": "bondfoundry",
                "description": "test",
                "homepage": "https://example.invalid",
                "license": "MIT",
                "author": {"name": "test"},
            }
        ),
        encoding="utf-8",
    )
    (root / ".claude-plugin/marketplace.json").write_text(
        json.dumps(
            {
                "name": "test",
                "owner": {"name": "test"},
                "plugins": [{"name": "bondfoundry", "source": "./"}],
            }
        ),
        encoding="utf-8",
    )
    (root / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "bondfoundry": {"command": "bondfoundry-mcp", "args": ["--mode", "desk"]},
                    "bondfoundry-governed": {
                        "command": "sh",
                        "args": [
                            "-c",
                            'test -n "$DATABASE_URL" -a -n "$BONDFOUNDRY_ACTOR_ID"; '
                            "exec bondfoundry-mcp --mode governed --transport stdio",
                        ],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    for skill in ("bond-quant-analyst", "credit-risk-analyst", "mnpi-compliance-reviewer"):
        d = root / "skills" / skill
        d.mkdir(parents=True, exist_ok=True)
        desc = description if skill == "credit-risk-analyst" else '"Valid description"'
        (d / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: {desc}\n---\n\nBody\n", encoding="utf-8"
        )


class CheckPluginTests(unittest.TestCase):
    def test_rejects_unquoted_colon_in_yaml_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_minimal_plugin(root, "Bad unquoted value: contains colon")
            errors, _, _ = check_plugin(root)
            self.assertTrue(any("invalid YAML frontmatter" in err for err in errors), errors)

    def test_accepts_quoted_colon_in_yaml_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_minimal_plugin(root, '"Valid quoted value: contains colon"')
            errors, _, _ = check_plugin(root)
            self.assertEqual(errors, [])

    def test_repo_plugin_passes_and_governed_entry_requires_env_vars(self) -> None:
        errors, _, _ = check_plugin(ROOT)
        self.assertEqual(errors, [])

        mcp = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
        governed = mcp["mcpServers"]["bondfoundry-governed"]
        self.assertIn("--mode governed", " ".join(governed["args"]))

        if shutil.which("sh") is None:
            return

        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("DATABASE_URL", "BONDFOUNDRY_ACTOR_ID", "BONDFOUNDRY_TENANT_ID")
        }
        res = subprocess.run(
            [governed["command"], *governed["args"]],
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("DATABASE_URL", res.stderr)
        self.assertIn("BONDFOUNDRY_ACTOR_ID", res.stderr)

        partial = subprocess.run(
            [governed["command"], *governed["args"]],
            env={**clean_env, "DATABASE_URL": "postgresql://postgres:postgres@127.0.0.1/demo"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(partial.returncode, 0)
        self.assertNotIn("missing required environment variable(s): DATABASE_URL", partial.stderr)
        self.assertIn("BONDFOUNDRY_ACTOR_ID", partial.stderr)

    def test_rejects_missing_or_unchecked_governed_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_minimal_plugin(root, '"Valid description"')
            mcp_path = root / ".mcp.json"
            data = json.loads(mcp_path.read_text(encoding="utf-8"))
            del data["mcpServers"]["bondfoundry-governed"]
            mcp_path.write_text(json.dumps(data), encoding="utf-8")
            errors, _, _ = check_plugin(root)
            self.assertTrue(any("bondfoundry-governed" in err for err in errors), errors)

            data["mcpServers"]["bondfoundry-governed"] = {
                "command": "bondfoundry-mcp",
                "args": ["--mode", "governed", "--transport", "stdio"],
            }
            mcp_path.write_text(json.dumps(data), encoding="utf-8")
            errors, _, _ = check_plugin(root)
            self.assertTrue(any("DATABASE_URL" in err for err in errors), errors)
            self.assertTrue(any("BONDFOUNDRY_ACTOR_ID" in err for err in errors), errors)


if __name__ == "__main__":
    unittest.main()
