"""Session store + concurrency guard.

A session is keyed by a string id — typically the OpenWebUI chat UUID
from the browser URL (e.g. ``94bcb6d2-20c0-4c51-b3ce-4525723aba89``)
— and owns its own agent instance so skills are re-read from disk for
each new conversation (hot-reload behavior). If a caller omits the id (ephemeral one-off
requests) a fresh UUID is generated.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from langchain_core.messages import AIMessage, HumanMessage

from .agent import create_agent
from .config import Config
from .model import create_model
from .prompt import load_prompt
from .secrets import refresh_secrets
from .skills_env import apply_skill_env
from .tools import build_tools


@dataclass
class Session:
    messages: list = field(default_factory=list)
    seen_ids: set = field(default_factory=set)
    agent: Any = None
    ov_session_id: str | None = None       # OpenViking session, lazily opened
    pending_chars: int = 0                  # chars since last OpenViking commit


def _seed_messages(history: Optional[list[dict]]) -> list:
    """Convert OpenWebUI-shaped history into LangChain message objects.

    Used to hydrate a fresh session after a container restart. Drops
    entries with unknown roles or empty content — the resulting list
    is what ``stream_agent_response`` will feed the graph on the next
    turn.
    """
    if not history:
        return []
    out: list = []
    for entry in history:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        content = entry.get("content", "")
        if not isinstance(content, str) or not content.strip():
            continue
        if role == "user":
            out.append(HumanMessage(content=content))
        elif role == "assistant":
            out.append(AIMessage(content=content))
        # silently skip system/tool/etc. — not useful as plain prose
    return out


def _build_session_agent(
    cfg: Config, model_override: Optional[str]
) -> tuple[Any, dict[str, float]]:
    """Build a fresh compiled agent for a new session.

    Returns ``(agent, build_timings)``. ``build_timings`` is a dict whose
    keys mirror the cold-start sub-marks the entrypoint logs.

    File-backed secrets are re-read before the agent is constructed, so a
    rotated K8s Secret (mounted via the CSI Secrets Store driver) is
    picked up on each new conversation without a pod restart. Env-backed
    secrets keep their boot-time snapshot.
    """
    timings: dict[str, float] = {}

    t0 = time.monotonic()
    cfg = refresh_secrets(cfg)
    timings["refresh_secrets"] = time.monotonic() - t0

    t0 = time.monotonic()
    apply_skill_env(cfg)
    timings["apply_skill_env"] = time.monotonic() - t0

    if model_override:
        cfg = cfg.model_copy(deep=True)
        cfg.model.model_name = model_override

    t0 = time.monotonic()
    model = create_model(cfg)
    timings["create_model"] = time.monotonic() - t0

    t0 = time.monotonic()
    tools = build_tools(cfg)
    timings["build_tools"] = time.monotonic() - t0

    t0 = time.monotonic()
    prompt = load_prompt(cfg)
    timings["load_prompt"] = time.monotonic() - t0

    t0 = time.monotonic()
    agent = create_agent(cfg, model, tools, prompt)
    timings["create_agent"] = time.monotonic() - t0

    return agent, timings


class SessionStore:
    """In-memory session store keyed by string session ids."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict] = {}
        self._processing: dict[str, str] = {}

    def get_or_create(
        self,
        session_id: Optional[str],
        *,
        cfg: Optional[Config],
        model_override: Optional[str],
        history: Optional[list[dict]] = None,
    ) -> tuple[str, dict, Optional[dict[str, float]]]:
        """Return ``(sid, session, build_timings)``.

        ``build_timings`` is non-None only on the cold-start path (a brand
        new session for which ``_build_session_agent`` was just called).
        """
        if session_id is not None and session_id in self._sessions:
            return session_id, self._sessions[session_id], None
        sid = session_id if session_id else uuid.uuid4().hex
        if cfg is not None:
            agent, build_timings = _build_session_agent(cfg, model_override)
        else:
            # cfg=None: test/ephemeral session; agent stays None — callers
            # must not feed this session to stream_agent_response.
            agent, build_timings = None, None
        self._sessions[sid] = {
            "messages": _seed_messages(history),
            "seen_ids": set(),
            "agent": agent,
            "ov_session_id": None,
            "pending_chars": 0,
        }
        return sid, self._sessions[sid], build_timings

    def has(self, session_id: str | None) -> bool:
        """True if a session with this id is already resident."""
        return bool(session_id) and session_id in self._sessions

    def drop(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
        self._processing.pop(session_id, None)

    def acquire(self, session_id: str, request_id: str) -> bool:
        if session_id in self._processing:
            return False
        self._processing[session_id] = request_id
        return True

    def release(self, session_id: str) -> None:
        self._processing.pop(session_id, None)

    def active_request(self, session_id: str) -> Optional[str]:
        return self._processing.get(session_id)

    def __len__(self) -> int:
        return len(self._sessions)
