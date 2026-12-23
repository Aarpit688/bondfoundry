"""Per-tenant A2A router.

The router is the only thing that calls ``A2APeer.deliver``. It owns
the policy gate for A2A traffic:

  - Cross-tenant routing is denied (the engine's AgentRegistry
    already rejects, but we duplicate here so transport failures
    don't silently leak).
  - Self-send is denied (SoD: an agent cannot answer its own request).
  - Messages get an audit row before delivery.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .peer import A2AMessage, A2APeer, A2AProtocolError

logger = logging.getLogger("bondfoundry_agent.a2a.router")


@dataclass(frozen=True)
class RouterSession:
    session_id: str
    tenant_id: str


class A2ARouter:
    """In-process router; one instance per agent service replica.

    Each replica's router owns the live peer queues. Cross-replica
    fanout (when adopters run more than one agent replica in the same
    tenant) ships in a future iteration via Postgres ``LISTEN/NOTIFY``;
    until then a single-replica setup is the supported topology.
    """

    def __init__(
        self,
        *,
        audit_sink: Callable[[dict[str, Any]], int] | None = None,
    ) -> None:
        self._peers: dict[str, A2APeer] = {}
        self._sessions: dict[str, RouterSession] = {}
        self._audit_sink = audit_sink

    # ---- registry --------------------------------------------------

    def register(self, *, session_id: str, tenant_id: str, max_pending: int = 128) -> A2APeer:
        """Register a peer for ``session_id`` under ``tenant_id``.

        Raises ``A2AProtocolError`` if ``session_id`` is already registered;
        call ``unregister`` first to replace an existing session.
        """
        if session_id in self._peers:
            raise A2AProtocolError(f"session {session_id!r} is already registered")
        peer = A2APeer(session_id=session_id, max_pending=max_pending)
        self._peers[session_id] = peer
        self._sessions[session_id] = RouterSession(session_id=session_id, tenant_id=tenant_id)
        logger.info("A2A peer registered: session=%s tenant=%s", session_id, tenant_id)
        return peer

    def unregister(self, session_id: str) -> None:
        self._peers.pop(session_id, None)
        self._sessions.pop(session_id, None)

    def peers_in_tenant(self, tenant_id: str) -> Iterable[str]:
        return (sid for sid, s in self._sessions.items() if s.tenant_id == tenant_id)

    # ---- delivery --------------------------------------------------

    async def send(
        self,
        *,
        sender_session_id: str,
        recipient_session_id: str,
        content: dict[str, Any],
        request_id: str | None = None,
        role: str = "request",
    ) -> A2AMessage:
        sender = self._sessions.get(sender_session_id)
        recipient = self._sessions.get(recipient_session_id)
        if sender is None:
            raise A2AProtocolError(f"unknown sender session {sender_session_id!r}")
        if recipient is None:
            raise A2AProtocolError(f"unknown recipient session {recipient_session_id!r}")
        if sender.tenant_id != recipient.tenant_id:
            raise PermissionError(
                f"A2A cross-tenant violation: {sender.tenant_id!r} → {recipient.tenant_id!r}"
            )
        if sender_session_id == recipient_session_id:
            raise PermissionError("A2A self-send blocked: SoD requires distinct peers")

        message = A2AMessage(
            request_id=request_id or f"a2a-{uuid.uuid4().hex[:12]}",
            sender_session_id=sender_session_id,
            recipient_session_id=recipient_session_id,
            tenant_id=sender.tenant_id,
            role=role,
            content=content,
            ts=time.time(),
            audit_id=self._record_audit(sender, recipient, role, content),
        )
        peer = self._peers[recipient_session_id]
        await peer.deliver(message)
        return message

    async def reply(
        self,
        *,
        sender_session_id: str,
        in_reply_to: A2AMessage,
        content: dict[str, Any],
    ) -> A2AMessage:
        return await self.send(
            sender_session_id=sender_session_id,
            recipient_session_id=in_reply_to.sender_session_id,
            content=content,
            request_id=in_reply_to.request_id,
            role="reply",
        )

    def _record_audit(
        self,
        sender: RouterSession,
        recipient: RouterSession,
        role: str,
        content: dict[str, Any],
    ) -> int | None:
        if self._audit_sink is None:
            return None
        try:
            return self._audit_sink(
                {
                    "event_type": "MULTI_AGENT_MESSAGE",
                    "tenant_id": sender.tenant_id,
                    "sender_session_id": sender.session_id,
                    "recipient_session_id": recipient.session_id,
                    "role": role,
                    "content_summary": str(content)[:200],
                }
            )
        except Exception:
            logger.exception("A2A audit sink failed")
            return None


__all__ = ["A2ARouter", "RouterSession"]
