"""Tests for invoke/openwebui_function_agentcore.py."""
from __future__ import annotations

import json
import importlib.util
import pathlib
import sys

import pytest


def _load_module():
    """Load the OpenWebUI function file as a module by path.

    The file lives outside any package and contains an ``import boto3``
    at the top, so we load it once and skip every test in this module if
    boto3 isn't installed in the dev environment.
    """
    pytest.importorskip("boto3")
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    path = repo_root / "invoke" / "openwebui_function_agentcore.py"
    spec = importlib.util.spec_from_file_location(
        "openwebui_function_agentcore", path
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["openwebui_function_agentcore"] = mod
    spec.loader.exec_module(mod)
    return mod


def _sse_bytes(*objs: dict) -> list[bytes]:
    """Encode each object as a single SSE ``data:`` event (bytes chunk)."""
    return [f"data: {json.dumps(o)}\n\n".encode() for o in objs]


def test_iter_sse_yields_each_event_in_order():
    mod = _load_module()
    chunks = _sse_bytes(
        {"type": "status", "content": "processing"},
        {"type": "answer", "content": "Hello"},
        {"type": "done", "session_id": "abc", "content": "Hello"},
    )
    events = list(mod._iter_sse_events_from_chunks(iter(chunks)))
    assert [e["type"] for e in events] == ["status", "answer", "done"]
    assert events[1]["content"] == "Hello"


def test_iter_sse_handles_split_event_across_chunks():
    mod = _load_module()
    raw = b'data: {"type": "answer", "content": "Hi"}\n\n'
    chunks = [raw[:15], raw[15:]]
    events = list(mod._iter_sse_events_from_chunks(iter(chunks)))
    assert events == [{"type": "answer", "content": "Hi"}]


def test_iter_sse_skips_malformed_data_lines():
    mod = _load_module()
    chunks = [
        b'data: not-valid-json\n\n',
        b'data: {"type": "done"}\n\n',
    ]
    events = list(mod._iter_sse_events_from_chunks(iter(chunks)))
    assert events == [{"type": "done"}]


def test_build_payload_includes_prompt_and_model():
    mod = _load_module()
    payload = mod._build_payload(
        prompt="hello",
        model="bedrock/test",
        history=[],
        files=[],
        task=None,
        chat_id=None,
        emit_timing=False,
    )
    assert payload["prompt"] == "hello"
    assert payload["model"] == "bedrock/test"
    assert "files" not in payload
    assert "history" not in payload
    assert "task" not in payload


def test_build_payload_forwards_history_files_task_session():
    mod = _load_module()
    payload = mod._build_payload(
        prompt="hi",
        model="m",
        history=[{"role": "user", "content": "earlier"}],
        files=[{"filename": "a.txt", "data": "QUJD"}],
        task="title_generation",
        chat_id="chat-uuid-0123456789abcdef0123456789abc",
        emit_timing=True,
    )
    assert payload["history"] == [{"role": "user", "content": "earlier"}]
    assert payload["files"] == [
        {"name": "a.txt", "content_b64": "QUJD"}
    ]
    # task takes precedence over chat_id (matches local-mode function)
    assert payload["task"] == "title_generation"
    assert "session_id" not in payload
    assert payload["emit_timing"] is True


def test_build_payload_session_id_only_when_no_task():
    mod = _load_module()
    payload = mod._build_payload(
        prompt="hi",
        model="m",
        history=[],
        files=[],
        task=None,
        chat_id="chat-uuid-0123456789abcdef0123456789abc",
        emit_timing=False,
    )
    assert payload["session_id"] == "chat-uuid-0123456789abcdef0123456789abc"


def test_runtime_session_id_is_chat_id_when_long_enough():
    mod = _load_module()
    sid = mod._resolve_runtime_session_id("0123456789abcdef0123456789abcdef0123")
    assert sid == "0123456789abcdef0123456789abcdef0123"


def test_runtime_session_id_pads_short_chat_id():
    mod = _load_module()
    sid = mod._resolve_runtime_session_id("short")
    # Must be at least 33 chars to satisfy AgentCore's API constraint
    assert len(sid) >= 33
    # And must be deterministic for the same input
    assert sid == mod._resolve_runtime_session_id("short")


def test_runtime_session_id_when_none_generates_uuid():
    mod = _load_module()
    sid = mod._resolve_runtime_session_id(None)
    assert len(sid) >= 33


def test_iter_sse_handles_crlf_separators():
    mod = _load_module()
    chunks = [
        b'data: {"type": "answer", "content": "hi"}\r\n\r\n',
        b'data: {"type": "done"}\r\n\r\n',
    ]
    events = list(mod._iter_sse_events_from_chunks(iter(chunks)))
    assert events == [
        {"type": "answer", "content": "hi"},
        {"type": "done"},
    ]


def test_iter_sse_concatenates_multiline_data_fields():
    mod = _load_module()
    # Multi-line ``data:`` per RFC 8895: concatenate with \n then parse JSON.
    raw = b'data: {"type": "answer",\ndata: "content": "hi"}\n\n'
    events = list(mod._iter_sse_events_from_chunks(iter([raw])))
    assert events == [{"type": "answer", "content": "hi"}]
