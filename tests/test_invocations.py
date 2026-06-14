"""Tests for agentse_deepagent.entrypoint.invoke_impl.

Calls the impl function directly with a fake config and a real
SessionStore (with its agent set to a stub). Avoids booting the
BedrockAgentCoreApp HTTP server.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from langchain_core.messages import AIMessageChunk

from agentse_deepagent.entrypoint import invoke_impl, resolve_session_id
from agentse_deepagent.memory import MemoryClient
from agentse_deepagent.sessions import SessionStore
from tests.test_memory import _client as memory_mock_client
from tests.test_model import _cfg


def _disabled_memory() -> MemoryClient:
    """A disabled MemoryClient that is a no-op for all operations."""
    return MemoryClient(base_url="", api_key="", account="x")


class _ScriptedAgent:
    """Stub agent whose astream yields nothing (empty run, no crash)."""

    def __init__(self, tape=None):
        # tape is ignored — kept for call-site compatibility; always empty
        pass

    def astream(self, *args, **kwargs):
        async def gen():
            if False:  # pragma: no cover
                yield
        return gen()


class _AnswerAgent:
    """Stub agent that emits a single text token via the 'messages' stream mode."""

    def __init__(self, answer: str):
        self._answer = answer

    def astream(self, *args, **kwargs):
        answer = self._answer

        async def gen():
            chunk = AIMessageChunk(content=answer)
            # stream_agent_response unpacks (namespace, mode, data)
            # For "messages" mode, data is (msg, metadata).
            yield ((), "messages", (chunk, {}))

        return gen()


def _store_with_agent(agent):
    """Create a SessionStore + pre-seed an entry whose agent is the stub.

    Bypasses the real ``_build_session_agent`` so tests don't need the
    full LangChain/deepagents stack.
    """
    store = SessionStore()
    return store, agent


# ── session id precedence ───────────────────────────────────────────────


def test_session_id_payload_wins_over_context():
    """The OpenWebUI chat UUID in payload['session_id'] takes precedence
    over the AgentCore-injected header."""
    with patch(
        "agentse_deepagent.entrypoint.BedrockAgentCoreContext",
        create=True,
    ) as ctx_cls:
        ctx_cls.get_session_id.return_value = "agentcore-header-sid"
        sid = resolve_session_id({"session_id": "openwebui-uuid"})
    assert sid == "openwebui-uuid"


def test_session_id_falls_back_to_context_when_payload_missing():
    fake_ctx = MagicMock()
    fake_ctx.get_session_id.return_value = "agentcore-sid"
    with patch.dict(
        "sys.modules",
        {"bedrock_agentcore": MagicMock(BedrockAgentCoreContext=fake_ctx)},
    ):
        sid = resolve_session_id({})
    assert sid == "agentcore-sid"


def test_session_id_none_when_neither_present():
    fake_ctx = MagicMock()
    fake_ctx.get_session_id.return_value = None
    with patch.dict(
        "sys.modules",
        {"bedrock_agentcore": MagicMock(BedrockAgentCoreContext=fake_ctx)},
    ):
        sid = resolve_session_id({})
    assert sid is None


# ── aux-task branch ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_aux_task_routes_to_aux_stream_skipping_session():
    cfg = _cfg()
    store = SessionStore()

    fake_result = MagicMock()
    fake_result.text = "Generated Title"
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=fake_result)

    with patch("agentse_deepagent.aux_chat.create_aux_model", return_value=fake_model):
        events = []
        async for ev in invoke_impl(
            {"prompt": "make a title", "task": "title_generation"},
            cfg, store, _disabled_memory(),
        ):
            events.append(ev)

    types = [e["type"] for e in events]
    assert types == ["answer", "done"]
    assert events[0]["content"] == "Generated Title"
    assert events[1]["session_id"] is None
    # Aux must NOT touch the session store.
    assert len(store) == 0


# ── main path ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_main_path_yields_status_then_done(monkeypatch):
    """A trivial agent that emits no chunks still surrounds the run with
    status + done events."""
    cfg = _cfg()
    store = SessionStore()

    # Pre-seed the session so we don't trigger _build_session_agent.
    sid = "test-sid"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),  # empty tape → no agent events
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl({"prompt": "hi", "session_id": sid}, cfg, store, _disabled_memory()):
        events.append(ev)

    types = [e["type"] for e in events]
    assert types[0] == "status"
    assert types[-1] == "done"
    assert events[-1]["session_id"] == sid


@pytest.mark.asyncio
async def test_history_prefix_reject():
    cfg = _cfg()
    store = SessionStore()
    sid = "sid-hist"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl(
        {"prompt": "History: prior turns…", "session_id": sid},
        cfg, store, _disabled_memory(),
    ):
        events.append(ev)

    # Should bail immediately with a single 'done' carrying empty content.
    assert len(events) == 1
    assert events[0] == {"type": "done", "session_id": sid, "content": ""}


@pytest.mark.asyncio
async def test_busy_session_returns_done_with_empty_content():
    cfg = _cfg()
    store = SessionStore()
    sid = "sid-busy"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }
    # Simulate an in-flight request holding the lock.
    store.acquire(sid, "other-request")

    events = []
    async for ev in invoke_impl({"prompt": "second", "session_id": sid}, cfg, store, _disabled_memory()):
        events.append(ev)

    assert len(events) == 1
    assert events[0]["type"] == "done"
    assert events[0]["session_id"] == sid
    assert events[0]["content"] == ""


@pytest.mark.asyncio
async def test_legacy_content_field_is_accepted():
    """One-release transition: ``content`` still works alongside ``prompt``.

    Lets old callers that haven't migrated yet keep working.
    """
    cfg = _cfg()
    store = SessionStore()
    sid = "sid-legacy"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl({"content": "legacy field", "session_id": sid}, cfg, store, _disabled_memory()):
        events.append(ev)

    # First user message should have made it into the session.
    assert store._sessions[sid]["messages"][0]["content"] == "legacy field"
    # And we still got the standard status/done envelope.
    assert events[0]["type"] == "status"
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_inline_files_are_written_and_appended_to_prompt(tmp_path):
    cfg = _cfg()
    # Set the base home dir to tmp_path so that _session_paths scopes uploads
    # to tmp_path/<sid>/uploads (per-session isolation on S3 Files).
    cfg.paths.home = str(tmp_path)
    store = SessionStore()
    sid = "sid-files"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl(
        {
            "prompt": "summarize this",
            "session_id": sid,
            "files": [{"name": "note.txt", "content_b64": "aGVsbG8="}],  # "hello"
        },
        cfg, store, _disabled_memory(),
    ):
        events.append(ev)

    # File landed on disk in the session-scoped uploads dir: <home>/<sid>/uploads.
    session_uploads = tmp_path / sid / "uploads"
    uploads = list(session_uploads.iterdir())
    assert len(uploads) == 1
    assert uploads[0].suffix == ".txt"
    assert uploads[0].read_bytes() == b"hello"

    # Prompt was rewritten with an "Uploaded files:" footer pointing at
    # the new path.
    user_msg = store._sessions[sid]["messages"][0]
    assert user_msg["role"] == "user"
    assert "summarize this" in user_msg["content"]
    assert "Uploaded files:" in user_msg["content"]
    assert str(uploads[0]) in user_msg["content"]


@pytest.mark.asyncio
async def test_timing_line_logged_with_marks(monkeypatch):
    """invoke_impl must emit one 'request.timing' structured event at end of request."""
    import structlog.testing

    cfg = _cfg()
    store = SessionStore()
    sid = "sid-timing"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),  # empty tape
        "ov_session_id": None,
        "pending_chars": 0,
    }

    with structlog.testing.capture_logs() as cap:
        events = []
        async for ev in invoke_impl({"prompt": "x", "session_id": sid}, cfg, store, _disabled_memory()):
            events.append(ev)

    timing_logs = [e for e in cap if e.get("event") == "request.timing"]
    assert timing_logs, "expected at least one 'request.timing' log event"
    detail = timing_logs[-1]["detail"]
    assert "⏱" in detail
    assert "ttfb=" in detail
    assert "total=" in detail
    assert "tool_calls=" in detail


@pytest.mark.asyncio
async def test_cold_start_breakdown_logged_on_first_build(monkeypatch):
    """First build of a session emits a 'request.timing' structured log with cold-start detail."""
    import structlog.testing

    cfg = _cfg()
    store = SessionStore()

    fake_timings = {
        "refresh_secrets": 0.18,
        "apply_skill_env": 0.004,
        "create_model": 0.022,
        "build_tools": 0.008,
        "load_prompt": 0.012,
        "create_agent": 0.594,
    }

    class _ScriptedAgent2:
        def astream(self, *args, **kwargs):
            async def gen():
                if False:
                    yield None
            return gen()

    def fake_build(cfg, model_override):
        return _ScriptedAgent2(), fake_timings

    monkeypatch.setattr(
        "agentse_deepagent.sessions._build_session_agent", fake_build
    )

    with structlog.testing.capture_logs() as cap:
        events = []
        async for ev in invoke_impl(
            {"prompt": "x", "session_id": "fresh-sid"}, cfg, store, _disabled_memory(),
        ):
            events.append(ev)

    timing_logs = [e for e in cap if e.get("event") == "request.timing"]
    # The cold-start breakdown is the first timing log (emitted when agent_built)
    cold_start_logs = [e for e in timing_logs if "cold-start:" in e.get("detail", "")]
    assert cold_start_logs, "expected a 'request.timing' log containing cold-start detail"
    detail = cold_start_logs[0]["detail"]
    assert "cold-start:" in detail
    assert "create_agent=594ms" in detail
    assert "refresh_secrets=180ms" in detail


@pytest.mark.asyncio
async def test_emit_timing_event_yields_before_done():
    """When payload['emit_timing']=True, the 'timing' event must be the
    second-to-last event (immediately before 'done'). The pipe parses
    these in order — silent reorder would break it."""
    cfg = _cfg()
    store = SessionStore()
    sid = "sid-emit-timing"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl(
        {"prompt": "x", "session_id": sid, "emit_timing": True},
        cfg, store, _disabled_memory(),
    ):
        events.append(ev)

    types = [e["type"] for e in events]
    assert types[-2] == "timing"
    assert types[-1] == "done"
    assert "marks" in events[-2]


@pytest.mark.asyncio
async def test_emit_timing_off_by_default_no_timing_event():
    cfg = _cfg()
    store = SessionStore()
    sid = "sid-no-emit"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl({"prompt": "x", "session_id": sid}, cfg, store, _disabled_memory()):
        events.append(ev)

    types = [e["type"] for e in events]
    assert "timing" not in types


# ── memory integration tests ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_recall_block_prepended_to_prompt(monkeypatch):
    """When memory is enabled and USER_OID is set, the recall block is
    prepended to the prompt and the enriched prompt is what lands in
    session['messages']."""
    monkeypatch.setenv("USER_OID", "user-1")

    # Build a mock transport that handles both recall and open_session.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/search/find":
            return httpx.Response(200, json={
                "result": {"memories": [
                    {"abstract": "User prefers metric units.", "score": 0.8},
                ]}
            })
        if request.url.path == "/api/v1/sessions":
            return httpx.Response(200, json={"result": {"session_id": "ov-sess-test"}})
        # add_turn and commit endpoints
        return httpx.Response(200, json={"result": {}})

    memory = memory_mock_client(handler)

    cfg = _cfg()
    store = SessionStore()
    sid = "sid-recall"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl(
        {"prompt": "what units should I use?", "session_id": sid},
        cfg, store, memory,
    ):
        events.append(ev)

    user_msg = store._sessions[sid]["messages"][0]
    assert user_msg["role"] == "user"
    # The enriched prompt starts with the memory block.
    assert user_msg["content"].startswith("<relevant-memories>")
    assert "metric units" in user_msg["content"]
    assert "what units should I use?" in user_msg["content"]


@pytest.mark.asyncio
async def test_disabled_memory_leaves_prompt_untouched(monkeypatch):
    """When memory is disabled, the prompt recorded in the session is
    exactly the bare prompt — no memory block prepended."""
    monkeypatch.setenv("USER_OID", "user-1")

    cfg = _cfg()
    store = SessionStore()
    sid = "sid-no-memory"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    bare_prompt = "what units should I use?"
    events = []
    async for ev in invoke_impl(
        {"prompt": bare_prompt, "session_id": sid},
        cfg, store, _disabled_memory(),
    ):
        events.append(ev)

    user_msg = store._sessions[sid]["messages"][0]
    assert user_msg["content"] == bare_prompt


@pytest.mark.asyncio
async def test_persisted_user_turn_is_bare_prompt_not_enriched(monkeypatch):
    """Fix 1 regression guard: the user turn written to OpenViking must NOT
    contain the recalled <relevant-memories> block — only the bare prompt."""
    import json

    monkeypatch.setenv("USER_OID", "user-bare")

    persisted_user_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/search/find":
            return httpx.Response(200, json={
                "result": {"memories": [
                    {"abstract": "User prefers dark mode.", "score": 0.9},
                ]}
            })
        if path == "/api/v1/sessions":
            return httpx.Response(200, json={"result": {"session_id": "ov-bare-sess"}})
        # POST /api/v1/sessions/{id}/messages — capture the body
        if "/messages" in path:
            body = json.loads(request.content)
            if body.get("role") == "user":
                persisted_user_bodies.append(body)
        return httpx.Response(200, json={"result": {}})

    memory = memory_mock_client(handler)

    cfg = _cfg()
    store = SessionStore()
    sid = "sid-bare-persist"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        "agent": _AnswerAgent("dark mode it is"),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl(
        {"prompt": "what theme should I use?", "session_id": sid},
        cfg, store, memory,
    ):
        events.append(ev)

    # Exactly one user turn should have been persisted.
    assert len(persisted_user_bodies) == 1, (
        f"expected 1 persisted user turn, got {len(persisted_user_bodies)}"
    )
    persisted_content = persisted_user_bodies[0]["content"]
    # Must be the bare prompt only — no memory block.
    assert persisted_content == "what theme should I use?"
    assert "<relevant-memories>" not in persisted_content


@pytest.mark.asyncio
async def test_empty_final_answer_does_not_persist(monkeypatch):
    """Fix 2 regression guard: when the agent run produces no answer
    (empty string), no POST to /sessions/.../messages must occur."""
    monkeypatch.setenv("USER_OID", "user-crash")

    add_turn_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/search/find":
            return httpx.Response(200, json={"result": {"memories": []}})
        if path == "/api/v1/sessions":
            return httpx.Response(200, json={"result": {"session_id": "ov-crash-sess"}})
        if "/messages" in path:
            add_turn_calls.append(path)
        return httpx.Response(200, json={"result": {}})

    memory = memory_mock_client(handler)

    cfg = _cfg()
    store = SessionStore()
    sid = "sid-crash-persist"
    store._sessions[sid] = {
        "messages": [],
        "seen_ids": set(),
        # Empty tape → agent produces no answer tokens → final_answer == ""
        "agent": _ScriptedAgent([]),
        "ov_session_id": None,
        "pending_chars": 0,
    }

    events = []
    async for ev in invoke_impl(
        {"prompt": "will this crash?", "session_id": sid},
        cfg, store, memory,
    ):
        events.append(ev)

    # No add_turn calls must have been made when final_answer is empty.
    assert add_turn_calls == [], (
        f"expected no persist calls, but got: {add_turn_calls}"
    )
