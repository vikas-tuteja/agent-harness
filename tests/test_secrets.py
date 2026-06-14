"""Tests for agentse_deepagent.secrets (dual-source resolver + refresh)."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from agentse_deepagent.secrets import (
    SecretResolveError,
    is_file_ref,
    refresh_secrets,
    resolve_recursive,
    resolve_secret,
)
from tests.test_model import _cfg


# ── Resolver unit tests ────────────────────────────────────────────────


def test_resolve_env_literal_passthrough():
    assert resolve_secret("http://example.com") == "http://example.com"
    assert resolve_secret("bedrock/foo") == "bedrock/foo"
    assert resolve_secret("") == ""


def test_resolve_env_ref(monkeypatch):
    monkeypatch.setenv("FOO", "bar")
    assert resolve_secret("env:FOO") == "bar"


def test_resolve_env_missing_raises(monkeypatch):
    monkeypatch.delenv("MISSING_XYZ", raising=False)
    with pytest.raises(SecretResolveError, match="MISSING_XYZ"):
        resolve_secret("env:MISSING_XYZ")


def test_resolve_env_malformed_name_raises():
    with pytest.raises(SecretResolveError, match="malformed env var name"):
        resolve_secret("env:has space")


def test_resolve_file_happy(tmp_path):
    p = tmp_path / "sec"
    p.write_text("sk-xxx\n", encoding="utf-8")
    assert resolve_secret(f"file:{p}") == "sk-xxx"


def test_resolve_file_missing_raises(tmp_path):
    missing = tmp_path / "nope"
    with pytest.raises(SecretResolveError, match=r"not readable"):
        resolve_secret(f"file:{missing}")


def test_resolve_file_empty_raises(tmp_path):
    empty = tmp_path / "empty"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(SecretResolveError, match="is empty"):
        resolve_secret(f"file:{empty}")
    ws = tmp_path / "ws"
    ws.write_text("  \n\t\n", encoding="utf-8")
    with pytest.raises(SecretResolveError, match="is empty"):
        resolve_secret(f"file:{ws}")


def test_resolve_file_preserves_internal_whitespace(tmp_path):
    p = tmp_path / "multi"
    p.write_text("line1\nline2\n", encoding="utf-8")
    assert resolve_secret(f"file:{p}") == "line1\nline2"


def test_resolve_file_unicode(tmp_path):
    p = tmp_path / "u"
    p.write_text("δοκιμή\n", encoding="utf-8")
    assert resolve_secret(f"file:{p}") == "δοκιμή"


def test_resolve_file_permission_error_wrapped(tmp_path):
    p = tmp_path / "pex"
    p.write_text("x", encoding="utf-8")
    with patch(
        "agentse_deepagent.secrets.Path.read_text",
        side_effect=PermissionError("denied"),
    ):
        with pytest.raises(SecretResolveError, match=r"not readable.*denied"):
            resolve_secret(f"file:{p}")


def test_is_file_ref():
    assert is_file_ref("file:/x/y") is True
    assert is_file_ref("env:FOO") is False
    assert is_file_ref("http://x") is False
    assert is_file_ref(123) is False


# ── resolve_recursive with deferred tracking ────────────────────────────


def test_resolve_recursive_tracks_nested_file_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("E", "e_val")
    f = tmp_path / "auth"
    f.write_text("Basic xxx\n", encoding="utf-8")
    tree = {
        "model": {
            "api_base": "env:E",
            "custom_headers": {"Authorization": f"file:{f}"},
        },
    }
    deferred: dict = {}
    out = resolve_recursive(tree, deferred=deferred)
    assert out["model"]["api_base"] == "e_val"
    assert out["model"]["custom_headers"]["Authorization"] == "Basic xxx"
    # The file-ref path was recorded for live reload; the env ref was not.
    assert ("model", "custom_headers", "Authorization") in deferred
    assert ("model", "api_base") not in deferred
    assert str(f) == deferred[("model", "custom_headers", "Authorization")]


# ── refresh_secrets ─────────────────────────────────────────────────────


def test_refresh_secrets_noop_for_env_only():
    cfg = _cfg()
    fresh = refresh_secrets(cfg)
    assert fresh is not cfg  # deep copy
    assert fresh.model.resolved_api_key == cfg.model.resolved_api_key


def test_refresh_secrets_rereads_file(tmp_path):
    cfg = _cfg()
    # Simulate a boot-time resolved config whose api key came from a file.
    secret_path = tmp_path / "bifrost_api_key"
    secret_path.write_text("old-key\n", encoding="utf-8")
    cfg.model.resolved_api_key = "old-key"
    object.__setattr__(
        cfg,
        "_deferred",
        {("model", "resolved_api_key"): str(secret_path)},
    )

    # Rotate on disk.
    secret_path.write_text("new-key\n", encoding="utf-8")
    fresh = refresh_secrets(cfg)

    assert fresh.model.resolved_api_key == "new-key"
    # Original unchanged.
    assert cfg.model.resolved_api_key == "old-key"
    # Deferred carried forward so repeated refresh still works.
    secret_path.write_text("newer-key\n", encoding="utf-8")
    fresher = refresh_secrets(fresh)
    assert fresher.model.resolved_api_key == "newer-key"


def test_refresh_secrets_errors_if_file_removed(tmp_path):
    cfg = _cfg()
    p = tmp_path / "gone"
    p.write_text("x", encoding="utf-8")
    object.__setattr__(cfg, "_deferred", {("model", "resolved_api_key"): str(p)})
    p.unlink()
    with pytest.raises(SecretResolveError, match="not readable"):
        refresh_secrets(cfg)


def test_refresh_secrets_writes_into_nested_dict(tmp_path):
    cfg = _cfg()
    p = tmp_path / "auth"
    p.write_text("Basic one\n", encoding="utf-8")
    cfg.model.custom_headers = {"Authorization": "Basic one"}
    object.__setattr__(
        cfg,
        "_deferred",
        {("model", "custom_headers", "Authorization"): str(p)},
    )
    p.write_text("Basic two\n", encoding="utf-8")
    fresh = refresh_secrets(cfg)
    assert fresh.model.custom_headers["Authorization"] == "Basic two"
    assert cfg.model.custom_headers["Authorization"] == "Basic one"
