from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessageChunk

from agentse_deepagent.streaming import (
    build_artifact_regex,
    extract_messages,
    stream_agent_response,
)


def test_extract_messages_from_plain_list():
    assert extract_messages({"messages": [{"x": 1}]}) == [{"x": 1}]


def test_extract_messages_from_overwrite_wrapper():
    class W:
        def __init__(self, v): self.value = v
    assert extract_messages({"messages": W([1, 2])}) == [1, 2]


def test_extract_messages_none():
    assert extract_messages({}) == []
    assert extract_messages({"messages": None}) == []
    assert extract_messages("not a dict") == []


def test_artifact_regex_configurable():
    rx = build_artifact_regex("/home/user")
    assert rx.findall("ARTIFACT: /home/user/output/foo.html") == [
        "/home/user/output/foo.html"
    ]
    rx2 = build_artifact_regex("/mnt/user")
    assert rx2.findall("ARTIFACT: /mnt/user/out/x.html") == ["/mnt/user/out/x.html"]
    assert rx2.findall("ARTIFACT: /home/user/out/x.html") == []


# ── dict-yield contract ─────────────────────────────────────────────────


class _FakeAgent:
    """Minimal agent stub: drive astream with a scripted event tape."""

    def __init__(self, tape):
        self._tape = tape

    def astream(self, *args, **kwargs):
        async def gen():
            for item in self._tape:
                yield item
        return gen()


def _paths():
    return SimpleNamespace(artifact_root="/home/user")


@pytest.mark.asyncio
async def test_answer_event_is_dict_not_json_string():
    """The 'messages' stream-mode emits AIMessageChunk → answer event.

    The dict shape is what AgentCore's BedrockAgentCoreApp wraps into a
    single ``data: {json}\\n\\n`` frame. Yielding pre-serialized JSON
    strings would double-encode.
    """
    chunk = AIMessageChunk(content="hello")
    # tool_call_chunks must be falsy for the answer branch to fire.
    chunk.tool_call_chunks = None
    tape = [
        ((), "messages", (chunk, {})),
    ]
    agent = _FakeAgent(tape)

    events = []
    async for ev in stream_agent_response(
        agent, messages=[], seen_ids=set(), paths=_paths(), request_id="t",
    ):
        events.append(ev)

    assert events == [{"type": "answer", "content": "hello"}]
    # Must be a dict, not a JSON string.
    assert isinstance(events[0], dict)


@pytest.mark.asyncio
async def test_artifact_event_has_no_url_field():
    """The artifact event must not carry a /api/v1/files URL — that route
    is gone under AgentCore. Path + filename only.
    """
    # An AIMessage in 'updates' mode whose content contains the marker.
    from langchain_core.messages import AIMessage
    msg = AIMessage(content="ARTIFACT: /home/user/outputs/report.html")
    msg.id = "msg-1"
    msg.tool_calls = []  # not a tool-call message
    tape = [
        ((), "updates", {"node": {"messages": [msg]}}),
    ]
    agent = _FakeAgent(tape)

    events = []
    async for ev in stream_agent_response(
        agent, messages=[], seen_ids=set(), paths=_paths(), request_id="t",
    ):
        events.append(ev)

    artifact_evs = [e for e in events if e["type"] == "artifact"]
    assert len(artifact_evs) == 1
    a = artifact_evs[0]
    assert a["path"] == "/home/user/outputs/report.html"
    assert a["filename"] == "report.html"
    assert "url" not in a, "artifact event must NOT carry a url field under AgentCore"
