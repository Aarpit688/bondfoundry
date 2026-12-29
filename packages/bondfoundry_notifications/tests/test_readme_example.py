"""The README channel-registration example must run against the current API (#312)."""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

README = Path(__file__).resolve().parent.parent / "README.md"


def _readme_example() -> str:
    blocks = re.findall(r"```python\n(.*?)```", README.read_text(encoding="utf-8"), re.DOTALL)
    matching = [block for block in blocks if "EncryptedChannelStore(" in block]
    assert len(matching) == 1, "expected exactly one README example using EncryptedChannelStore"
    return matching[0]


def test_readme_example_dispatches_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "BONDFOUNDRY_NOTIFICATIONS_KEY",
        base64.urlsafe_b64encode(b"0" * 32).decode("ascii"),
    )
    monkeypatch.delenv("BONDFOUNDRY_NOTIFICATIONS_KEY_FILE", raising=False)
    # The example builds a default httpx client; keep ambient proxy settings
    # out of a test that never touches the network.
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.delenv(name, raising=False)

    calls: list[str] = []

    async def fake_post(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        calls.append(url)
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    exec(compile(_readme_example(), str(README), "exec"), {})

    assert len(calls) == 1
    assert calls[0].startswith("https://hooks.slack.com/")
