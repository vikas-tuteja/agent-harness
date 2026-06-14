"""Dual-source secret resolution for deepagents.toml.

Scheme prefixes in TOML string values:

  env:NAME        → looked up from ``os.environ[NAME]`` at load time.
                    Errors hard if unset. Snapshot at boot — env vars
                    don't change at runtime.
  env?:NAME       → same as env:NAME but returns "" if not set (optional).
  file:/abs/path  → contents of the file, with trailing whitespace
                    stripped. Read at boot (fail-fast on a bad mount)
                    AND recorded as a "deferred" leaf so future sessions
                    can re-read, giving live rotation for K8s Secrets
                    mounted via the CSI Secrets Store driver.

Every leaf is still a plain ``str`` in the Pydantic Config. The live-reload
contract is implemented in ``refresh_secrets``: given a loaded Config whose
``_deferred`` map was populated at boot, return a deep-copied Config with
those specific leaves re-read from disk. Env-only configs are a no-op
(no deferred entries).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any


SECRET_REF = re.compile(r"^(env\??|file):(.+)$")
ENV_NAME = re.compile(r"^\w+$")


class SecretResolveError(RuntimeError):
    """Internal error raised during resolution.

    ``config.load_config`` re-raises this as ``ConfigError`` with the same
    message so callers see a consistent exception type.
    """


# A leaf path is a tuple of keys/indices (e.g. ("model", "custom_headers",
# "Authorization")) pinpointing where in the toml a ``file:`` ref lived.
LeafPath = tuple[str | int, ...]


def _read_file_secret(raw_path: str) -> str:
    path = Path(raw_path)
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SecretResolveError(
            f"secret file {raw_path!r} not readable: {exc}"
        ) from exc
    except (PermissionError, OSError) as exc:
        raise SecretResolveError(
            f"secret file {raw_path!r} not readable: {exc}"
        ) from exc
    stripped = content.rstrip("\r\n\t ")
    if not stripped:
        raise SecretResolveError(f"secret file {raw_path!r} is empty")
    return stripped


def resolve_secret(value: str) -> str:
    """Resolve a single string.

    If ``value`` matches ``env:NAME`` or ``file:/path``, return the resolved
    value. Otherwise return ``value`` unchanged.
    """
    m = SECRET_REF.match(value)
    if not m:
        return value
    scheme = m.group(1)
    payload = m.group(2).strip()

    optional = scheme == "env?"
    if scheme in ("env", "env?"):
        if not ENV_NAME.match(payload):
            raise SecretResolveError(
                f"malformed env var name in {value!r}: "
                f"{payload!r} must match [A-Za-z0-9_]+"
            )
        if payload not in os.environ:
            if optional:
                return ""
            raise SecretResolveError(
                f"deepagents.toml references env var {payload!r} which is not set"
            )
        return os.environ[payload]

    # scheme == "file"
    return _read_file_secret(payload)


def is_file_ref(value: Any) -> bool:
    """Return True if ``value`` is a ``file:`` scheme reference string."""
    if not isinstance(value, str):
        return False
    m = SECRET_REF.match(value)
    return m is not None and m.group(1) == "file"


def _file_ref_path(value: str) -> str:
    """Return the path portion of a ``file:`` ref. Caller ensured the match."""
    m = SECRET_REF.match(value)
    assert m is not None and m.group(1) == "file"
    return m.group(2).strip()


def resolve_recursive(
    node: Any,
    *,
    trail: LeafPath = (),
    deferred: dict[LeafPath, str] | None = None,
) -> Any:
    """Walk ``node``, resolve every string leaf, record file-ref paths.

    ``deferred`` is mutated in place: for every string that matched the
    ``file:`` scheme, an entry ``trail → original_path`` is added so
    ``refresh_secrets`` can re-read it later.
    """
    if deferred is None:
        deferred = {}

    if isinstance(node, str):
        if is_file_ref(node):
            deferred[trail] = _file_ref_path(node)
        return resolve_secret(node)

    if isinstance(node, dict):
        return {
            k: resolve_recursive(v, trail=trail + (k,), deferred=deferred)
            for k, v in node.items()
        }

    if isinstance(node, list):
        return [
            resolve_recursive(v, trail=trail + (i,), deferred=deferred)
            for i, v in enumerate(node)
        ]

    return node


def refresh_secrets(cfg):
    """Return a deep-copied ``Config`` with file-ref leaves re-read.

    Used at session-build time so each new conversation picks up the
    current value of any ``file:`` secret. Env-only configs return a
    cheap copy with the same values.

    The original ``cfg`` is never mutated.
    """
    fresh = cfg.model_copy(deep=True)
    deferred: dict[LeafPath, str] = getattr(cfg, "_deferred", {}) or {}
    for trail, raw_path in deferred.items():
        new_value = _read_file_secret(raw_path)
        _write_at_path(fresh, trail, new_value)
    # Carry the deferred map forward so repeated refreshes still work.
    object.__setattr__(fresh, "_deferred", dict(deferred))
    return fresh


def _write_at_path(cfg, trail: LeafPath, value: str) -> None:
    """Walk into ``cfg`` following ``trail`` and overwrite the final leaf."""
    if not trail:
        raise SecretResolveError("empty trail — nothing to overwrite")
    *prefix, last = trail
    cursor: Any = cfg
    for key in prefix:
        if isinstance(cursor, dict):
            cursor = cursor[key]
        elif isinstance(cursor, list):
            cursor = cursor[key]
        else:
            cursor = getattr(cursor, key)
    if isinstance(cursor, dict):
        cursor[last] = value
    elif isinstance(cursor, list):
        cursor[last] = value  # type: ignore[index]
    else:
        setattr(cursor, last, value)
