"""Tests for aux-model construction and aux-task routing."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agentse_deepagent.aux_chat import aux_stream
from agentse_deepagent.model import create_aux_model
from tests.test_model import _cfg


# ── create_aux_model falls back to main fields ──────────────────────────


def test_aux_falls_back_to_main_when_aux_unset():
    cfg = _cfg()
    with patch("agentse_deepagent.model.ChatOpenAI") as m:
        create_aux_model(cfg)
        kw = m.call_args.kwargs
    # No aux_* set → all three fall back to main model settings.
    assert kw["model"] == cfg.model.model_name
    assert kw["api_key"] == cfg.model.resolved_api_key
    assert kw["base_url"] == cfg.model.api_base


def test_aux_overrides_are_picked_up():
    cfg = _cfg()
    cfg.model.aux_model_name = "bedrock/global.anthropic.claude-haiku-4-5"
    cfg.model.aux_api_base = "http://other:4001/openai/v1"
    cfg.model.aux_resolved_api_key = "sk-aux"
    with patch("agentse_deepagent.model.ChatOpenAI") as m:
        create_aux_model(cfg)
        kw = m.call_args.kwargs
    assert kw["model"] == "bedrock/global.anthropic.claude-haiku-4-5"
    assert kw["api_key"] == "sk-aux"
    assert kw["base_url"] == "http://other:4001/openai/v1"


def test_aux_partial_override_keeps_other_fallbacks():
    cfg = _cfg()
    cfg.model.aux_model_name = "bedrock/global.anthropic.claude-haiku-4-5"
    # api_base + key intentionally left empty — reuse main ones.
    with patch("agentse_deepagent.model.ChatOpenAI") as m:
        create_aux_model(cfg)
        kw = m.call_args.kwargs
    assert kw["model"] == "bedrock/global.anthropic.claude-haiku-4-5"
    assert kw["api_key"] == cfg.model.resolved_api_key
    assert kw["base_url"] == cfg.model.api_base


# ── aux_stream shape ────────────────────────────────────────────────────


def test_aux_tasks_default_allow_list():
    """The default ServerCfg includes the two OpenWebUI task names."""
    cfg = _cfg()
    assert "title_generation" in cfg.server.aux_tasks
    assert "tags_generation" in cfg.server.aux_tasks


@pytest.mark.asyncio
async def test_aux_stream_emits_answer_then_done():
    cfg = _cfg()
    cfg.model.aux_model_name = "bedrock/global.anthropic.claude-haiku-4-5"
    fake_result = MagicMock()
    fake_result.text = "Short title"
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=fake_result)

    with patch("agentse_deepagent.aux_chat.create_aux_model", return_value=fake_model):
        events = []
        async for ev in aux_stream(cfg, "make a title", "title_generation", "req-1"):
            events.append(ev)

    assert [e["type"] for e in events] == ["answer", "done"]
    assert events[0]["content"] == "Short title"
    assert events[1]["session_id"] is None
    fake_model.ainvoke.assert_awaited_once_with("make a title")


@pytest.mark.asyncio
async def test_aux_stream_wraps_exceptions():
    cfg = _cfg()
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(side_effect=RuntimeError("boom"))

    with patch("agentse_deepagent.aux_chat.create_aux_model", return_value=fake_model):
        events = []
        async for ev in aux_stream(cfg, "x", "tags_generation", "req-2"):
            events.append(ev)

    assert events[0]["type"] == "answer"
    assert "Error (aux)" in events[0]["content"]
    assert "boom" in events[0]["content"]
    assert events[1]["type"] == "done"
