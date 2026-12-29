"""FIX session → BondFoundry actor mapping.

Each ``(SenderCompID, TargetCompID)`` pair is bound to one BondFoundry
``(tenant_id, portfolio_id, fix_actor_id)``. The acceptor refuses
logons for unknown CompID pairs; this is the only place where FIX
identity crosses into BondFoundry's authorisation surface.

``fix_actor_id`` follows the actor-kind prefix convention used
elsewhere in the engine (``engine:fix:<comp>``) so audit rows for
FIX-sourced trades attribute correctly.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class FixSession:
    sender_comp_id: str
    target_comp_id: str
    tenant_id: str
    portfolio_id: str
    fix_actor_id: str
    allowed_tools: tuple[str, ...] = ("create_trade",)


class SessionMapping:
    """In-memory registry keyed by ``(SenderCompID, TargetCompID)``."""

    def __init__(self, sessions: list[FixSession]) -> None:
        self._by_pair: dict[tuple[str, str], FixSession] = {}
        for s in sessions:
            pair = (s.sender_comp_id, s.target_comp_id)
            if pair in self._by_pair:
                raise ValueError(
                    f"duplicate FIX session pair ({pair[0]!r}, {pair[1]!r}); "
                    "each CompID pair must map to exactly one session"
                )
            self._by_pair[pair] = s

    def resolve(self, sender_comp_id: str, target_comp_id: str) -> FixSession | None:
        return self._by_pair.get((sender_comp_id, target_comp_id))

    def require(self, sender_comp_id: str, target_comp_id: str) -> FixSession:
        sess = self.resolve(sender_comp_id, target_comp_id)
        if sess is None:
            raise PermissionError(
                f"unknown FIX session pair ({sender_comp_id!r}, {target_comp_id!r})"
            )
        return sess

    def __len__(self) -> int:
        return len(self._by_pair)


def _parse_allowed_tools(value: object, sender_comp_id: str, path: Path) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(
            f"allowed_tools must be a list of non-empty tool names for FIX session "
            f"{sender_comp_id!r} in {path}"
        )
    allowed_tools: list[str] = []
    for tool in value:
        if not isinstance(tool, str) or not tool.strip():
            raise ValueError(
                f"allowed_tools must be a list of non-empty tool names for FIX session "
                f"{sender_comp_id!r} in {path}"
            )
        allowed_tools.append(tool)
    return tuple(allowed_tools)


def load_sessions(path: Path) -> SessionMapping:
    """Load FIX sessions from a YAML file (see README for the shape)."""
    data = yaml.safe_load(path.read_text()) or {}
    sessions: list[FixSession] = []
    for entry in data.get("sessions", []):
        try:
            sender_comp_id = str(entry["sender_comp_id"])
            sessions.append(
                FixSession(
                    sender_comp_id=sender_comp_id,
                    target_comp_id=str(entry["target_comp_id"]),
                    tenant_id=str(entry["tenant_id"]),
                    portfolio_id=str(entry["portfolio_id"]),
                    fix_actor_id=str(entry["fix_actor_id"]),
                    allowed_tools=_parse_allowed_tools(
                        entry.get("allowed_tools", ["create_trade"]),
                        sender_comp_id,
                        path,
                    ),
                )
            )
        except KeyError as exc:
            raise ValueError(
                f"session entry missing required key {exc.args[0]!r} in {path}"
            ) from exc
    return SessionMapping(sessions)


__all__ = ["FixSession", "SessionMapping", "load_sessions"]
