"""``python -m agentse_deepagent`` — boot the AgentCore /invocations server.

The container exposes the AWS Bedrock AgentCore Runtime contract:
  * ``POST /invocations`` — main entrypoint, body is the rich envelope
  * ``GET  /ping``        — health check (auto-served by the SDK)

The legacy FastAPI app on port 8100 (``/api/v1/chat/message``,
``/api/v1/upload*``, ``/api/v1/files/*``, ``/health``) has been removed;
the OpenWebUI pipe and any other downstream now POST a rich envelope to
``/invocations`` instead.

The handler body lives in ``entrypoint.py`` for testability. This
module composes it with the SDK app + module-level singletons.
"""
from __future__ import annotations

from typing import AsyncIterator

import structlog

from bedrock_agentcore import BedrockAgentCoreApp

from .config import Config, load_config
from .entrypoint import invoke_impl
from .logging_config import configure_logging
from .memory import MemoryClient, build_memory_client
from .sessions import SessionStore

log = structlog.get_logger(__name__)


def _log_boot(cfg: Config) -> None:
    skill_env_names = sorted(list(cfg.skills.env) + list(cfg.skills.secrets))
    log.info(
        "harness.boot",
        agent=cfg.agent.name,
        model=cfg.model.model_name,
        bifrost=cfg.model.api_base,
        skills_shared=cfg.paths.skills_shared,
        skills_agent=cfg.paths.skills_agent,
        skills_scratchpad=cfg.paths.skills_scratchpad,
        skill_env_vars=skill_env_names,
        listen="0.0.0.0:8080",
        memory_enabled=_memory.enabled,
    )


# Module-level singletons. AgentCore reuses one process across many
# invocations within the same micro-VM; ``_cfg`` and ``_store`` survive
# across requests so per-session agent instances + skill hot-reload keep
# working the same way they did under uvicorn.
configure_logging()
_cfg: Config = load_config()
_store: SessionStore = SessionStore()
_memory: MemoryClient = build_memory_client()
_log_boot(_cfg)

app = BedrockAgentCoreApp()


@app.entrypoint
async def invoke(payload: dict) -> AsyncIterator[dict]:
    """AgentCore /invocations entrypoint — thin delegator."""
    async for ev in invoke_impl(payload, _cfg, _store, _memory):
        yield ev


def main() -> None:
    """Entry point for ``python -m agentse_deepagent``.

    ``app.run()`` defaults to port 8080 and binds 0.0.0.0 inside Docker
    (the SDK auto-detects via ``/.dockerenv``). The CMD in Dockerfile
    keeps using ``python -m agentse_deepagent`` so this is the boot
    path on AgentCore Runtime as well.
    """
    app.run()


if __name__ == "__main__":
    main()
