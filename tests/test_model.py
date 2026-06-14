from unittest.mock import patch

from agentse_deepagent.config import Config
from agentse_deepagent.model import create_model


def _cfg(**overrides):
    data = {
        "schema_version": "2",
        "agent": {"name": "a", "prompt_file": "a.md"},
        "model": {
            "api_base": "http://host:4001/openai/v1",
            "api_key_ref": "env:BIFROST_API_KEY",
            "model_name": "bedrock/foo",
            "stream_chunk_timeout_s": 0,
            "custom_headers": {"X-Foo": "bar"},
            "resolved_api_key": "sk-test",
        },
        "paths": {
            "home": "/work",
            "uploads": "/work/uploads",
            "outputs": "/work/outputs",
            "tool_results": "/work/tool_results",
            "artifact_root": "/work",
            "skills_shared": "/skills",
            "skills_agent": "/skills",
            "skills_scratchpad": "/work/skills-scratchpad",
        },
        "server": {"host": "0.0.0.0", "port": 8100},
        "packages": {"system": {"extra": []}, "npm": {"extra": []}, "python": {"extra": []}},
        "tools": [],
        "skills": {"env": {}, "secrets": {}},
    }
    data.update(overrides)
    return Config.model_validate(data)


def test_create_model_builds_chatopenai_with_expected_kwargs(monkeypatch):
    cfg = _cfg()
    with patch("agentse_deepagent.model.ChatOpenAI") as m:
        create_model(cfg)
        m.assert_called_once()
        kwargs = m.call_args.kwargs
        assert kwargs["model"] == "bedrock/foo"
        assert kwargs["api_key"] == "sk-test"
        assert kwargs["base_url"] == "http://host:4001/openai/v1"
        assert kwargs["default_headers"] == {"X-Foo": "bar"}
        assert kwargs["stream_chunk_timeout"] is None  # 0 → None


def test_create_model_chunk_timeout_non_zero():
    cfg = _cfg()
    cfg.model.stream_chunk_timeout_s = 120
    with patch("agentse_deepagent.model.ChatOpenAI") as m:
        create_model(cfg)
        assert m.call_args.kwargs["stream_chunk_timeout"] == 120.0


def test_create_model_sampling_knobs_omitted_when_unset():
    """Unset sampling fields must NOT be passed — we want provider defaults."""
    cfg = _cfg()
    assert cfg.model.temperature is None
    assert cfg.model.max_tokens is None
    assert cfg.model.top_p is None
    with patch("agentse_deepagent.model.ChatOpenAI") as m:
        create_model(cfg)
        kwargs = m.call_args.kwargs
        assert "temperature" not in kwargs
        assert "max_tokens" not in kwargs
        assert "top_p" not in kwargs


def test_create_model_sampling_knobs_forwarded_when_set():
    cfg = _cfg()
    cfg.model.temperature = 0.3
    cfg.model.max_tokens = 2048
    cfg.model.top_p = 0.9
    with patch("agentse_deepagent.model.ChatOpenAI") as m:
        create_model(cfg)
        kwargs = m.call_args.kwargs
        assert kwargs["temperature"] == 0.3
        assert kwargs["max_tokens"] == 2048
        assert kwargs["top_p"] == 0.9


def _bedrock_cfg(**model_overrides):
    """Config with api_base empty → create_model routes to ChatBedrock."""
    cfg = _cfg()
    cfg.model.api_base = ""
    for k, v in model_overrides.items():
        setattr(cfg.model, k, v)
    return cfg


def test_bedrock_sampling_knobs_omitted_when_unset():
    """Unset knobs must not be forwarded — let langchain-aws/Bedrock default."""
    cfg = _bedrock_cfg()
    with patch("langchain_aws.ChatBedrock") as m:
        create_model(cfg)
        kwargs = m.call_args.kwargs
        assert kwargs["streaming"] is True
        assert "max_tokens" not in kwargs
        assert "temperature" not in kwargs
        assert "model_kwargs" not in kwargs


def test_bedrock_max_tokens_forwarded_as_top_level_field():
    """max_tokens must reach ChatBedrock so large tool calls don't truncate."""
    cfg = _bedrock_cfg(max_tokens=8192, temperature=0.2, top_p=0.95)
    with patch("langchain_aws.ChatBedrock") as m:
        create_model(cfg)
        kwargs = m.call_args.kwargs
        assert kwargs["max_tokens"] == 8192
        assert kwargs["temperature"] == 0.2
        # top_p is not a top-level ChatBedrock field; rides in model_kwargs
        assert kwargs["model_kwargs"] == {"top_p": 0.95}


def test_bedrock_strips_provider_prefix():
    cfg = _bedrock_cfg(model_name="bedrock/global.anthropic.claude-opus-4-7")
    with patch("langchain_aws.ChatBedrock") as m:
        create_model(cfg)
        assert m.call_args.kwargs["model_id"] == "global.anthropic.claude-opus-4-7"
