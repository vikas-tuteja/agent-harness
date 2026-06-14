"""Tests for create_agent in agentse_deepagent.agent."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from tests.test_model import _cfg


def test_create_agent_deduplicates_skills_roots():
    """skills_shared and skills_agent both resolve to /skills on the platform.

    create_agent must deduplicate the list (order-preserving) before passing
    it to create_deep_agent, so SkillsMiddleware does not receive a redundant
    source.
    """
    cfg = _cfg()
    # Confirm the fixture already mirrors the platform reality.
    assert cfg.paths.skills_shared == "/skills"
    assert cfg.paths.skills_agent == "/skills"
    assert cfg.paths.skills_scratchpad == "/work/skills-scratchpad"

    dummy_model = MagicMock()
    dummy_graph = MagicMock()

    with patch("agentse_deepagent.agent.create_deep_agent", return_value=dummy_graph) as mock_cda, \
         patch("agentse_deepagent.agent.LocalShellBackend"):
        from agentse_deepagent.agent import create_agent
        result = create_agent(cfg, model=dummy_model, tools=[], system_prompt="x")

    mock_cda.assert_called_once()
    skills_arg = mock_cda.call_args.kwargs["skills"]

    # Deduplicated, order-preserving: /skills appears once, scratchpad last.
    assert skills_arg == ["/skills", "/work/skills-scratchpad"]

    # /skills must not appear twice.
    assert skills_arg.count("/skills") == 1

    assert result is dummy_graph
