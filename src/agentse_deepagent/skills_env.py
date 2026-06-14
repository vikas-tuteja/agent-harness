"""Apply skill-scoped env vars to the process environment.

``cfg.skills.env`` holds literals; ``cfg.skills.secrets`` holds values
resolved from ``env:NAME`` / ``file:/path`` refs. Both dicts have already
been validated by :mod:`.config` and resolved by
:func:`.secrets.resolve_recursive`, so every value is a plain string by
the time we get here.

We write them into ``os.environ`` so that ``LocalShellBackend(inherit_env=
True)`` (see :mod:`.agent`) forwards them to every shell subprocess a
skill spawns. This is called at boot (once, by ``load_config``) and
again per session (by ``_build_session_agent``) so ``file:``-refreshed
secrets flow through without a pod restart.
"""
from __future__ import annotations

import os

from .config import Config


def apply_skill_env(cfg: Config) -> list[str]:
    """Copy ``cfg.skills.{env,secrets}`` into :data:`os.environ`.

    Returns the sorted list of names that were applied, so callers
    (e.g. the startup banner) can show what's now on the surface without
    leaking values.
    """
    applied: list[str] = []
    for name, value in cfg.skills.env.items():
        os.environ[name] = value
        applied.append(name)
    for name, value in cfg.skills.secrets.items():
        os.environ[name] = value
        applied.append(name)
    return sorted(applied)
