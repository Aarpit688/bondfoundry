from pathlib import Path

import pytest
from bondfoundry_finos.cli import main
from click.testing import CliRunner


@pytest.mark.parametrize("command", ["coverage", "catalog-coverage"])
@pytest.mark.parametrize("value", ["85", "2", "-0.1", "nan", "inf", "-inf"])
def test_invalid_threshold(command: str, value: str, tmp_path: Path) -> None:
    args = [command, "--threshold", value]
    if command == "coverage":
        args.extend(["--results-dir", str(tmp_path)])
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 2
    assert "--threshold" in result.output
    assert "ratio" in result.output
    assert "0.85" in result.output
