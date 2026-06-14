"""Shared pytest fixtures for the agentse-deepagents-harness test suite."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_model import _cfg

# Repo root is one level above this file (tests/ -> repo root).
_REPO_ROOT = Path(__file__).parent.parent


@pytest.fixture()
def minimal_cfg():
    """A valid Config whose agent.prompt_file points at the repo's AGENTS.md.

    Uses an absolute path so the test is CWD-independent.
    """
    agents_md = _REPO_ROOT / "AGENTS.md"
    cfg = _cfg()
    cfg.agent.prompt_file = str(agents_md)
    return cfg
