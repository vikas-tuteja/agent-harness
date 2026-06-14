"""Tests for agentse_deepagent.config."""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from agentse_deepagent.config import Config, ConfigError, load_config


BASE_TOML = """
schema_version = "2"

[agent]
name        = "Deep Agent"
prompt_file = "./AGENTS.md"

[model]
api_base               = "http://host:4001/openai/v1"
api_key_ref            = "env:BIFROST_API_KEY"
model_name             = "bedrock/global.anthropic.claude-opus-4-7"
stream_chunk_timeout_s = 0

[paths]
home              = "/work"
uploads           = "/work/uploads"
outputs           = "/work/outputs"
tool_results      = "/work/tool_results"
artifact_root     = "/work"
skills_shared     = "/skills"
skills_agent      = "/skills"
skills_scratchpad = "/work/skills-scratchpad"

[server]
host = "0.0.0.0"
port = 8100

[packages.system]
extra = []
[packages.npm]
extra = []
[packages.python]
extra = []

[[tools]]
name = "web_search"
"""


def write_toml(tmp_path: Path, body: str = BASE_TOML) -> Path:
    p = tmp_path / "deepagents.toml"
    p.write_text(body, encoding="utf-8")
    return p


def test_load_config_happy_path(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "sk-bf-xxx")
    cfg = load_config(write_toml(tmp_path))

    assert isinstance(cfg, Config)
    assert cfg.agent.name == "Deep Agent"
    # BASE_TOML carries api_base as a literal — the canonical pattern,
    # since the URL is routing not a secret.
    assert cfg.model.api_base == "http://host:4001/openai/v1"
    assert cfg.model.resolved_api_key == "sk-bf-xxx"
    # No custom_headers in BASE_TOML; defaults to empty dict.
    assert cfg.model.custom_headers == {}
    assert cfg.paths.skills_shared == "/skills"
    assert cfg.paths.skills_agent == "/skills"
    assert cfg.paths.skills_scratchpad == "/work/skills-scratchpad"
    assert cfg.server.port == 8100
    assert cfg.tools[0].name == "web_search"
    # New knobs have sane defaults when the toml omits them.
    assert cfg.agent.backend.virtual_mode is False
    assert cfg.agent.backend.inherit_env is True
    assert cfg.model.temperature is None
    assert cfg.model.max_tokens is None
    assert cfg.model.top_p is None
    assert cfg.server.aux_tasks == ["title_generation", "tags_generation"]
    # No skills env/secrets declared by default.
    assert cfg.skills.env == {}
    assert cfg.skills.secrets == {}


def test_agent_backend_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "x")
    body = BASE_TOML + textwrap.dedent(
        """
        [agent.backend]
        virtual_mode = true
        inherit_env  = false
        """
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.agent.backend.virtual_mode is True
    assert cfg.agent.backend.inherit_env is False


def test_server_aux_tasks_overridable(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "x")
    body = BASE_TOML.replace(
        '[server]\nhost = "0.0.0.0"\nport = 8100',
        '[server]\nhost = "0.0.0.0"\nport = 8100\n'
        'aux_tasks = ["title_generation"]',
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.server.aux_tasks == ["title_generation"]


def test_model_sampling_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "x")
    body = BASE_TOML.replace(
        'stream_chunk_timeout_s = 0',
        'stream_chunk_timeout_s = 0\n'
        'temperature = 0.2\nmax_tokens = 1024\ntop_p = 0.95',
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.model.temperature == 0.2
    assert cfg.model.max_tokens == 1024
    assert cfg.model.top_p == 0.95


def test_missing_env_var_fails_clearly(tmp_path, monkeypatch):
    # Stub load_dotenv so it can't repopulate BIFROST_API_KEY from a
    # sibling .env file (python-dotenv walks up from the caller's frame,
    # not CWD, so chdir alone doesn't isolate us).
    monkeypatch.setattr("agentse_deepagent.config.load_dotenv", lambda *a, **k: False)
    monkeypatch.delenv("BIFROST_API_KEY", raising=False)
    with pytest.raises(ConfigError) as exc:
        load_config(write_toml(tmp_path))
    assert "BIFROST_API_KEY" in str(exc.value)


def test_missing_agent_name_fails_clearly(tmp_path, monkeypatch):
    # Stub load_dotenv so it can't repopulate AGENT_NAME from a sibling .env
    # file (mirrors the pattern used for the BIFROST_API_KEY counterpart).
    monkeypatch.setattr("agentse_deepagent.config.load_dotenv", lambda *a, **k: False)
    monkeypatch.setenv("BIFROST_BASE_URL", "http://bifrost")
    monkeypatch.setenv("BIFROST_API_KEY", "sk-x")
    monkeypatch.delenv("AGENT_NAME", raising=False)
    toml = tmp_path / "deepagents.toml"
    toml.write_text(_minimal_toml())
    with pytest.raises(ConfigError) as exc:
        load_config(toml)
    assert "AGENT_NAME" in str(exc.value)


def test_api_base_accepts_env_ref_form(tmp_path, monkeypatch):
    """A use case that wants api_base from a K8s ConfigMap or env can
    still use env:NAME — the literal in BASE_TOML is just the canonical
    convenience, not a constraint."""
    monkeypatch.setenv("BIFROST_BASE_URL", "http://from-env:4001/openai/v1")
    monkeypatch.setenv("BIFROST_API_KEY", "sk-x")
    body = BASE_TOML.replace(
        'api_base               = "http://host:4001/openai/v1"',
        'api_base               = "env:BIFROST_BASE_URL"',
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.model.api_base == "http://from-env:4001/openai/v1"


def test_schema_version_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "x")
    bad = BASE_TOML.replace('schema_version = "2"', 'schema_version = "3"')
    with pytest.raises(ConfigError, match="schema_version"):
        load_config(write_toml(tmp_path, bad))


def test_invalid_system_package_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "x")
    bad = BASE_TOML.replace(
        "[packages.system]\nextra = []",
        '[packages.system]\nextra = ["ffmpeg; rm -rf /"]',
    )
    with pytest.raises(ConfigError, match="system package"):
        load_config(write_toml(tmp_path, bad))


def test_invalid_python_requirement_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "x")
    bad = BASE_TOML.replace(
        "[packages.python]\nextra = []",
        '[packages.python]\nextra = ["not a valid req!!!"]',
    )
    with pytest.raises(ConfigError, match="python package"):
        load_config(write_toml(tmp_path, bad))


# ── Dual-source secret tests ────────────────────────────────────────────


def test_mixed_env_and_file_in_same_toml(tmp_path, monkeypatch):
    """custom_headers with a file: ref is deferred; api_base literal is not."""
    auth_file = tmp_path / "basic_auth"
    auth_file.write_text("Basic YWRtaW46eA==\n", encoding="utf-8")
    monkeypatch.setenv("BIFROST_API_KEY", "sk-bf-xxx")
    # Add a [model.custom_headers] section with a file: ref on top of BASE_TOML.
    body = BASE_TOML + textwrap.dedent(f"""
        [model.custom_headers]
        Authorization = "file:{auth_file.as_posix()}"
    """)
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.model.api_base == "http://host:4001/openai/v1"
    assert cfg.model.custom_headers["Authorization"] == "Basic YWRtaW46eA=="
    # File ref was tracked in _deferred for live reload; literal was not.
    deferred = cfg._deferred
    assert ("model", "custom_headers", "Authorization") in deferred
    assert ("model", "api_base") not in deferred


def test_model_api_key_ref_file_form(tmp_path, monkeypatch):
    key_file = tmp_path / "api_key"
    key_file.write_text("sk-from-file\n", encoding="utf-8")
    # Swap the env:ref form for a file:ref form.
    body = BASE_TOML.replace(
        'api_key_ref            = "env:BIFROST_API_KEY"',
        f'api_key_ref            = "file:{key_file.as_posix()}"',
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.model.resolved_api_key == "sk-from-file"
    # File-based api key was tracked for live reload.
    assert ("model", "resolved_api_key") in cfg._deferred


def test_model_api_key_ref_missing_raises(tmp_path, monkeypatch):
    body = BASE_TOML.replace(
        'api_key_ref            = "env:BIFROST_API_KEY"\n',
        "",
    )
    with pytest.raises(ConfigError, match=r"api_key_ref"):
        load_config(write_toml(tmp_path, body))


def test_api_key_ref_env_form(tmp_path, monkeypatch):
    """api_key_ref accepts env:NAME form."""
    monkeypatch.setenv("MY_BIFROST_KEY", "sk-via-ref")
    body = BASE_TOML.replace(
        'api_key_ref            = "env:BIFROST_API_KEY"',
        'api_key_ref            = "env:MY_BIFROST_KEY"',
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.model.resolved_api_key == "sk-via-ref"
    # env-sourced api key is NOT deferred (env vars snapshot at boot).
    assert ("model", "resolved_api_key") not in cfg._deferred


# ── Aux model fields ────────────────────────────────────────────────────


def test_aux_fields_optional(tmp_path, monkeypatch):
    """When [model] has no aux_* fields, cfg still loads cleanly."""
    monkeypatch.setenv("BIFROST_API_KEY", "sk-main")
    cfg = load_config(write_toml(tmp_path))
    assert cfg.model.aux_model_name == ""
    assert cfg.model.aux_api_base == ""
    assert cfg.model.aux_resolved_api_key == ""


def test_aux_model_name_set(tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "sk-main")
    body = BASE_TOML.replace(
        'model_name             = "bedrock/global.anthropic.claude-opus-4-7"',
        'model_name             = "bedrock/global.anthropic.claude-opus-4-7"\n'
        'aux_model_name         = "bedrock/global.anthropic.claude-haiku-4-5"',
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.model.aux_model_name == "bedrock/global.anthropic.claude-haiku-4-5"


def test_aux_api_key_ref_file_form_tracked_in_deferred(tmp_path, monkeypatch):
    """aux_api_key_ref = file:... is deferred (remapped to aux_resolved_api_key)."""
    monkeypatch.setenv("BIFROST_API_KEY", "sk-main")
    aux_key = tmp_path / "aux_key"
    aux_key.write_text("sk-aux-file\n", encoding="utf-8")
    body = BASE_TOML.replace(
        'model_name             = "bedrock/global.anthropic.claude-opus-4-7"',
        'model_name             = "bedrock/global.anthropic.claude-opus-4-7"\n'
        'aux_model_name         = "bedrock/global.anthropic.claude-haiku-4-5"\n'
        f'aux_api_key_ref        = "file:{aux_key.as_posix()}"',
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.model.aux_resolved_api_key == "sk-aux-file"
    # Remapped trail — refresh_secrets updates the resolved field, not the ref.
    assert ("model", "aux_resolved_api_key") in cfg._deferred
    assert ("model", "aux_api_key_ref") not in cfg._deferred


# ── Blueprint section removal tests ────────────────────────────────────────


def _minimal_toml() -> str:
    """Return a valid schema_version="2" TOML body with no [blueprint] section.

    Matches the platform layout of deepagents.toml after the H1 rework:
    agent.name and model.api_base use env: refs resolved from AGENT_NAME
    and BIFROST_BASE_URL; api_key_ref from BIFROST_API_KEY. No
    custom_headers section — Bifrost auth is the API key, not basic-auth.
    """
    return textwrap.dedent("""\
        schema_version = "2"

        [agent]
        name        = "env:AGENT_NAME"
        prompt_file = "./AGENTS.md"

        [model]
        api_base               = "env:BIFROST_BASE_URL"
        api_key_ref            = "env:BIFROST_API_KEY"
        model_name             = "bedrock/global.anthropic.claude-opus-4-7"
        stream_chunk_timeout_s = 0

        [paths]
        home              = "/work"
        uploads           = "/work/uploads"
        outputs           = "/work/outputs"
        tool_results      = "/work/tool_results"
        artifact_root     = "/work"
        skills_shared     = "/skills"
        skills_agent      = "/skills"
        skills_scratchpad = "/work/skills-scratchpad"

        [server]
        host = "0.0.0.0"
        port = 8080

        [packages.system]
        extra = []
        [packages.npm]
        extra = []
        [packages.python]
        extra = []

        [[tools]]
        name = "web_search"

        [skills.env]

        [skills.secrets]
    """)


def test_blueprint_section_rejected(tmp_path, monkeypatch):
    """A [blueprint] section is no longer part of the schema."""
    monkeypatch.setenv("AGENT_NAME", "test-agent")
    monkeypatch.setenv("BIFROST_BASE_URL", "http://b")
    monkeypatch.setenv("BIFROST_API_KEY", "k")
    toml = tmp_path / "deepagents.toml"
    toml.write_text(_minimal_toml() + '\n[blueprint]\nbase_image = "x"\n')
    with pytest.raises(ConfigError):
        load_config(toml)


def test_agent_name_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_NAME", "invoice-agent")
    monkeypatch.setenv("BIFROST_BASE_URL", "http://bifrost")
    monkeypatch.setenv("BIFROST_API_KEY", "secret")
    toml = tmp_path / "deepagents.toml"
    toml.write_text(_minimal_toml())   # uses env: refs for name + model
    cfg = load_config(toml)
    assert cfg.agent.name == "invoice-agent"
    assert cfg.model.api_base == "http://bifrost"
