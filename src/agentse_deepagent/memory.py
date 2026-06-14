"""OpenViking memory client — soft-dependency, per-user scoped.

The harness reaches OpenViking's REST API (`:1933`) directly with `httpx`
— the official `openviking` SDK is AGPL-3.0 and is deliberately NOT a
dependency. Every method is soft: a disabled client (no base URL) or any
HTTP/timeout error logs and returns an empty result; the agent always
answers regardless of OpenViking's state.

Per-user scoping: every call carries `X-OpenViking-Account` (the agent)
and `X-OpenViking-User` (the end-user OID); recall targets the
`viking://user/memories/` URI, which OpenViking resolves to that user's
partition.
"""
from __future__ import annotations

import os

import httpx
import structlog

log = structlog.get_logger(__name__)

_USER_MEMORIES_URI = "viking://user/memories/"
_RECALL_LIMIT = 6
_RECALL_SCORE_THRESHOLD = 0.1
_TIMEOUT_S = 10.0


class MemoryClient:
    """Talks to OpenViking. Disabled (no-op) when no base URL is set."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        account: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.enabled = bool(base_url)
        self._account = account
        self._api_key = api_key
        # An injected client (tests) wins; otherwise build one bound to
        # base_url. A disabled client never makes a request, so a missing
        # client is fine.
        self._client = http_client
        if self._client is None and self.enabled:
            self._client = httpx.AsyncClient(
                base_url=base_url, timeout=_TIMEOUT_S
            )

    def _headers(self, user_oid: str) -> dict[str, str]:
        return {
            "X-API-Key": self._api_key,
            "X-OpenViking-Account": self._account,
            "X-OpenViking-User": user_oid,
        }

    async def recall(self, query: str, user_oid: str) -> str:
        """Return a `<relevant-memories>` prompt block, or "" on miss/error."""
        if not self.enabled or not user_oid:
            return ""
        try:
            resp = await self._client.post(
                "/api/v1/search/find",
                headers=self._headers(user_oid),
                json={
                    "query": query,
                    "target_uri": _USER_MEMORIES_URI,
                    "limit": _RECALL_LIMIT,
                    "score_threshold": _RECALL_SCORE_THRESHOLD,
                },
            )
            resp.raise_for_status()
            memories = resp.json().get("result", {}).get("memories", [])
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("memory.recall_failed", error=str(exc))
            return ""
        lines = [m.get("abstract", "").strip() for m in memories]
        lines = [ln for ln in lines if ln]
        if not lines:
            return ""
        body = "\n".join(f"- {ln}" for ln in lines)
        return f"<relevant-memories>\n{body}\n</relevant-memories>"

    async def open_session(self, user_oid: str) -> str | None:
        """Create an OpenViking session; return its id, or None on error."""
        if not self.enabled or not user_oid:
            return None
        try:
            resp = await self._client.post(
                "/api/v1/sessions", headers=self._headers(user_oid), json={}
            )
            resp.raise_for_status()
            return resp.json().get("result", {}).get("session_id")
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("memory.open_session_failed", error=str(exc))
            return None

    async def add_turn(
        self, ov_session_id: str, *, role: str, content: str, user_oid: str
    ) -> None:
        """Append one turn to the OpenViking session. Soft-fails."""
        if not self.enabled or not ov_session_id:
            return
        try:
            resp = await self._client.post(
                f"/api/v1/sessions/{ov_session_id}/messages",
                headers=self._headers(user_oid),
                json={"role": role, "content": content},
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("memory.add_turn_failed", error=str(exc))

    async def commit(self, ov_session_id: str, user_oid: str) -> None:
        """Commit the session — triggers OpenViking memory extraction."""
        if not self.enabled or not ov_session_id:
            return
        try:
            resp = await self._client.post(
                f"/api/v1/sessions/{ov_session_id}/commit",
                headers=self._headers(user_oid),
                json={},
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("memory.commit_failed", error=str(exc))

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()


def build_memory_client() -> MemoryClient:
    """Build the MemoryClient from the operator-injected environment.

    `OPENVIKING_URL` unset => a disabled no-op client (memory is off for
    this agent). The operator only injects `OPENVIKING_*` when the Agent
    CRD has `spec.memory.enabled`.
    """
    return MemoryClient(
        base_url=os.environ.get("OPENVIKING_URL", ""),
        api_key=os.environ.get("OPENVIKING_API_KEY", ""),
        account=os.environ.get("AGENT_NAME", "unknown-agent"),
    )
