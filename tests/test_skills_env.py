"""Tests for [skills.env] + [skills.secrets] declaration and application."""
from __future__ import annotations

import textwrap

import pytest

from agentse_deepagent.config import ConfigError, load_config
from agentse_deepagent.secrets import refresh_secrets
from agentse_deepagent.skills_env import apply_skill_env
from tests.test_config import BASE_TOML, write_toml


def _set_bifrost_env(monkeypatch):
    monkeypatch.setenv("BIFROST_API_KEY", "sk-bf-xxx")


def _toml_with_skills(block: str) -> str:
    return BASE_TOML + textwrap.dedent(block)


def test_skills_env_literal_written_to_environ(tmp_path, monkeypatch):
    _set_bifrost_env(monkeypatch)
    monkeypatch.delenv("JIRA_PROJECT_KEY", raising=False)
    body = _toml_with_skills(
        """
        [skills.env]
        JIRA_PROJECT_KEY = "DIG"
        JIRA_BASE_URL    = "https://jira.example/"
        """
    )
    cfg = load_config(write_toml(tmp_path, body))
    # Pydantic stores the literals on the model.
    assert cfg.skills.env["JIRA_PROJECT_KEY"] == "DIG"
    assert cfg.skills.env["JIRA_BASE_URL"] == "https://jira.example/"
    # load_config already called apply_skill_env — os.environ reflects it.
    import os
    assert os.environ["JIRA_PROJECT_KEY"] == "DIG"
    assert os.environ["JIRA_BASE_URL"] == "https://jira.example/"


def test_skills_secret_env_ref_resolves_and_applies(tmp_path, monkeypatch):
    _set_bifrost_env(monkeypatch)
    monkeypatch.setenv("JIRA_PAT_SRC", "pat-from-env")
    monkeypatch.delenv("JIRA_PAT", raising=False)
    body = _toml_with_skills(
        """
        [skills.secrets]
        JIRA_PAT = "env:JIRA_PAT_SRC"
        """
    )
    cfg = load_config(write_toml(tmp_path, body))
    assert cfg.skills.secrets["JIRA_PAT"] == "pat-from-env"
    import os
    assert os.environ["JIRA_PAT"] == "pat-from-env"


def test_skills_secret_file_ref_live_rotates(tmp_path, monkeypatch):
    _set_bifrost_env(monkeypatch)
    secret_path = tmp_path / "jira_pat"
    secret_path.write_text("initial-pat\n", encoding="utf-8")
    body = _toml_with_skills(
        f"""
        [skills.secrets]
        JIRA_PAT = "file:{secret_path.as_posix()}"
        """
    )
    cfg = load_config(write_toml(tmp_path, body))
    import os
    assert os.environ["JIRA_PAT"] == "initial-pat"

    # Simulate CSI rotation — the mounted file's content changes under us.
    secret_path.write_text("rotated-pat\n", encoding="utf-8")
    fresh = refresh_secrets(cfg)
    apply_skill_env(fresh)
    assert os.environ["JIRA_PAT"] == "rotated-pat"


def test_skills_secrets_rejects_literal_value(tmp_path, monkeypatch):
    _set_bifrost_env(monkeypatch)
    body = _toml_with_skills(
        """
        [skills.secrets]
        JIRA_PAT = "hardcoded-pat-BAD"
        """
    )
    with pytest.raises(ConfigError, match=r"\[skills\.secrets\]\.JIRA_PAT"):
        load_config(write_toml(tmp_path, body))


def test_skills_env_rejects_invalid_env_name(tmp_path, monkeypatch):
    _set_bifrost_env(monkeypatch)
    body = _toml_with_skills(
        """
        [skills.env]
        "1BAD_NAME" = "value"
        """
    )
    with pytest.raises(ConfigError, match="invalid env name"):
        load_config(write_toml(tmp_path, body))


def test_skills_secret_missing_env_var_raises(tmp_path, monkeypatch):
    _set_bifrost_env(monkeypatch)
    monkeypatch.delenv("JIRA_PAT_SRC", raising=False)
    body = _toml_with_skills(
        """
        [skills.secrets]
        JIRA_PAT = "env:JIRA_PAT_SRC"
        """
    )
    with pytest.raises(ConfigError, match="JIRA_PAT_SRC"):
        load_config(write_toml(tmp_path, body))


def test_skills_defaults_empty(tmp_path, monkeypatch):
    """A toml with no [skills] tables is still valid."""
    _set_bifrost_env(monkeypatch)
    cfg = load_config(write_toml(tmp_path))
    assert cfg.skills.env == {}
    assert cfg.skills.secrets == {}
