"""Build the chat model for the agent.

When ``BIFROST_BASE_URL`` is set, routes via ChatOpenAI pointed at Bifrost's
OpenAI-compatible endpoint. When it is unset (e.g. sandbox/AgentCore
deployments where Bifrost is not reachable), falls back to ChatBedrock which
calls AWS Bedrock directly via boto3 using the execution role's IAM credentials.
"""
from __future__ import annotations

import os
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI

from .config import Config


def create_model(cfg: Config) -> BaseChatModel:
    """Construct the chat model from a validated ``Config``."""
    if cfg.model.api_base:
        return _create_openai_model(cfg)
    return _create_bedrock_model(cfg)


def _create_openai_model(cfg: Config) -> ChatOpenAI:
    chunk_timeout: float | None = cfg.model.stream_chunk_timeout_s
    if chunk_timeout is not None and chunk_timeout <= 0:
        chunk_timeout = None

    os.environ["LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S"] = (
        str(cfg.model.stream_chunk_timeout_s)
    )

    sampling: dict[str, Any] = {}
    if cfg.model.temperature is not None:
        sampling["temperature"] = cfg.model.temperature
    if cfg.model.max_tokens is not None:
        sampling["max_tokens"] = cfg.model.max_tokens
    if cfg.model.top_p is not None:
        sampling["top_p"] = cfg.model.top_p

    return ChatOpenAI(
        model=cfg.model.model_name,
        api_key=cfg.model.resolved_api_key,
        base_url=cfg.model.api_base,
        default_headers=cfg.model.custom_headers or None,
        stream_chunk_timeout=chunk_timeout,
        use_responses_api=True,
        **sampling,
    )


def _create_bedrock_model(cfg: Config) -> BaseChatModel:
    """Direct AWS Bedrock via boto3 — used when BIFROST_BASE_URL is unset."""
    from langchain_aws import ChatBedrock

    # Strip the "bedrock/" provider prefix that LiteLLM/Bifrost use;
    # ChatBedrock expects the bare model/inference-profile ID.
    model_id = cfg.model.model_name
    if model_id.startswith("bedrock/"):
        model_id = model_id[len("bedrock/"):]

    kwargs: dict[str, Any] = {"streaming": True}
    if cfg.model.temperature is not None:
        kwargs["temperature"] = cfg.model.temperature
    if cfg.model.max_tokens is not None:
        # ChatBedrock accepts max_tokens as a top-level field. Without it,
        # langchain-aws defaults Anthropic models to 1024 output tokens —
        # large tool calls (e.g. write_file with a big `content`) get
        # truncated mid-JSON, surfacing as "content: Field required".
        kwargs["max_tokens"] = cfg.model.max_tokens
    if cfg.model.top_p is not None:
        # top_p is not a top-level ChatBedrock field; it rides in model_kwargs.
        kwargs["model_kwargs"] = {"top_p": cfg.model.top_p}

    return ChatBedrock(model_id=model_id, **kwargs)


def create_aux_model(cfg: Config) -> BaseChatModel:
    """Build a model for auxiliary tasks (title/tag generation).

    Falls back to the main model's settings when aux-specific ones are empty.
    """
    chunk_timeout: float | None = cfg.model.stream_chunk_timeout_s
    if chunk_timeout is not None and chunk_timeout <= 0:
        chunk_timeout = None

    api_base = cfg.model.aux_api_base or cfg.model.api_base
    if not api_base:
        # No Bifrost — use Bedrock for aux too
        from langchain_aws import ChatBedrock
        model_id = cfg.model.aux_model_name or cfg.model.model_name
        if model_id.startswith("bedrock/"):
            model_id = model_id[len("bedrock/"):]
        return ChatBedrock(model_id=model_id, streaming=True)

    return ChatOpenAI(
        model=cfg.model.aux_model_name or cfg.model.model_name,
        api_key=cfg.model.aux_resolved_api_key or cfg.model.resolved_api_key,
        base_url=api_base,
        default_headers=cfg.model.custom_headers or None,
        stream_chunk_timeout=chunk_timeout,
        use_responses_api=True,
    )
