"""Wire the deepagents graph from config + built pieces.

The blueprint uses only ``LocalShellBackend``. Skills come from three
roots — shared (read-only), agent-specific (read-only), and scratchpad
(read-write, for on-the-fly skills the agent authors). Scratchpad is
listed last so shared/agent skills take precedence on name collisions.
"""
from __future__ import annotations

from typing import Any

from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend
from langchain_core.tools import BaseTool

from .config import Config


def create_agent(
    cfg: Config,
    model: Any,
    tools: list[BaseTool],
    system_prompt: str,
) -> Any:
    """Build the compiled deepagents graph."""
    backend = LocalShellBackend(
        virtual_mode=cfg.agent.backend.virtual_mode,
        inherit_env=cfg.agent.backend.inherit_env,
    )
    # On the platform, skills_shared and skills_agent both resolve to the
    # single /skills mount, so deduplicate (order-preserving) to avoid handing
    # SkillsMiddleware a redundant source.
    skills_roots = list(dict.fromkeys([
        cfg.paths.skills_shared,
        cfg.paths.skills_agent,
        cfg.paths.skills_scratchpad,
    ]))
    return create_deep_agent(
        model=model,
        backend=backend,
        tools=tools,
        system_prompt=system_prompt,
        skills=skills_roots,
    )
