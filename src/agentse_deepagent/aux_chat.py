"""Auxiliary (Haiku-class) one-shot routing.

Used for OpenWebUI-shaped tasks that bypass the agent loop entirely:
title generation, tag generation, and similar cheap, stateless calls.

Yields plain dicts. The AgentCore SDK frames each yield as a single
``data: {json}\\n\\n`` SSE event automatically.
"""
from __future__ import annotations

from typing import AsyncIterator

import structlog

from .config import Config
from .model import create_aux_model

log = structlog.get_logger(__name__)


async def aux_stream(
    cfg: Config, content: str, task: str, request_id: str
) -> AsyncIterator[dict]:
    """Yield SSE events for an auxiliary (Haiku-class) request.

    Shape matches the main path: a single ``answer`` event followed by a
    ``done``. No session id is threaded through — aux calls are
    one-shots that bypass the agent loop.
    """
    aux_model_name = cfg.model.aux_model_name or cfg.model.model_name
    log.info(
        "aux.start",
        request_id=request_id,
        task=task,
        model=aux_model_name,
    )
    try:
        model = create_aux_model(cfg)
        result = await model.ainvoke(content)
        if hasattr(result, "text") and result.text:
            answer = result.text
        elif isinstance(result.content, str):
            answer = result.content
        else:
            answer = str(result.content)
    except Exception as exc:  # noqa: BLE001
        log.warning("aux.failed", request_id=request_id, error=str(exc))
        answer = f"**Error (aux):** {str(exc)[:300]}"

    log.info(
        "aux.done",
        request_id=request_id,
        task=task,
        answer_len=len(answer),
    )
    yield {"type": "answer", "content": answer}
    yield {"type": "done", "session_id": None, "content": answer}
