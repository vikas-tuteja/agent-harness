"""Unit tests for the OpenViking MemoryClient."""
from __future__ import annotations

import httpx
import pytest

from agentse_deepagent.memory import MemoryClient


def _client(handler) -> MemoryClient:
    """A MemoryClient whose transport is a MockTransport running `handler`."""
    transport = httpx.MockTransport(handler)
    return MemoryClient(
        base_url="http://openviking:1933",
        api_key="root-key",
        account="invoice-agent",
        http_client=httpx.AsyncClient(transport=transport, base_url="http://openviking:1933"),
    )


def test_disabled_when_no_base_url():
    mc = MemoryClient(base_url="", api_key="", account="x")
    assert mc.enabled is False


@pytest.mark.asyncio
async def test_recall_returns_formatted_block():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/search/find"
        assert request.headers["X-API-Key"] == "root-key"
        assert request.headers["X-OpenViking-User"] == "user-123"
        return httpx.Response(200, json={
            "result": {"memories": [
                {"abstract": "User prefers metric units.", "score": 0.8},
                {"abstract": "User is on the finance team.", "score": 0.6},
            ]}
        })

    mc = _client(handler)
    block = await mc.recall("what units?", user_oid="user-123")
    assert "metric units" in block
    assert "finance team" in block
    assert block.startswith("<relevant-memories>")


@pytest.mark.asyncio
async def test_recall_empty_on_no_memories():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {"memories": []}})

    mc = _client(handler)
    assert await mc.recall("q", user_oid="u") == ""


@pytest.mark.asyncio
async def test_recall_soft_fails_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    mc = _client(handler)
    assert await mc.recall("q", user_oid="u") == ""  # logged, not raised


@pytest.mark.asyncio
async def test_recall_soft_fails_on_timeout():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    mc = _client(handler)
    assert await mc.recall("q", user_oid="u") == ""


@pytest.mark.asyncio
async def test_open_session_returns_id():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/sessions"
        return httpx.Response(200, json={"result": {"session_id": "ov-sess-1"}})

    mc = _client(handler)
    assert await mc.open_session(user_oid="u") == "ov-sess-1"


@pytest.mark.asyncio
async def test_open_session_soft_fails():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    mc = _client(handler)
    assert await mc.open_session(user_oid="u") is None


@pytest.mark.asyncio
async def test_add_turn_and_commit_post_expected_paths():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"result": {}})

    mc = _client(handler)
    await mc.add_turn("ov-sess-1", role="user", content="hi", user_oid="u")
    await mc.commit("ov-sess-1", user_oid="u")
    assert seen == [
        "/api/v1/sessions/ov-sess-1/messages",
        "/api/v1/sessions/ov-sess-1/commit",
    ]


@pytest.mark.asyncio
async def test_disabled_client_is_noop():
    mc = MemoryClient(base_url="", api_key="", account="x")
    assert await mc.recall("q", user_oid="u") == ""
    assert await mc.open_session(user_oid="u") is None
    await mc.add_turn("s", role="user", content="c", user_oid="u")  # no raise
    await mc.commit("s", user_oid="u")  # no raise


def test_build_memory_client_from_env(monkeypatch):
    from agentse_deepagent.memory import build_memory_client

    monkeypatch.delenv("OPENVIKING_URL", raising=False)
    assert build_memory_client().enabled is False

    monkeypatch.setenv("OPENVIKING_URL", "http://openviking:1933")
    monkeypatch.setenv("OPENVIKING_API_KEY", "root-key")
    monkeypatch.setenv("AGENT_NAME", "invoice-agent")
    mc = build_memory_client()
    assert mc.enabled is True
    assert mc._account == "invoice-agent"
