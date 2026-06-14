"""AgentCore /invocations request handler.

Pure handler logic, factored out of ``__main__.py`` so tests can import
it without booting the SDK or loading the on-disk deepagents.toml.
"""
from __future__ import annotations

import os
import re
import uuid
from typing import AsyncIterator

import structlog
from opentelemetry import trace as otel_trace

from .aux_chat import aux_stream
from .config import Config, PathsCfg
from .memory import MemoryClient
from .sessions import SessionStore
from .streaming import stream_agent_response
from .timing import Stopwatch
from .uploads import write_inline_files

log = structlog.get_logger(__name__)
_tracer = otel_trace.get_tracer("agentse.deepagent")


def _session_paths(paths: PathsCfg, session_id: str) -> PathsCfg:
    """Return a copy of paths where writable dirs are scoped under <home>/<session_id>.

    skills_shared and skills_agent are read-only shared mounts — kept unchanged.
    """
    base = paths.home
    sid = session_id
    return paths.model_copy(update={
        "home": f"{base}/{sid}",
        "uploads": f"{base}/{sid}/uploads",
        "outputs": f"{base}/{sid}/outputs",
        "tool_results": f"{base}/{sid}/tool_results",
        "artifact_root": f"{base}/{sid}",
        "skills_scratchpad": f"{base}/{sid}/skills-scratchpad",
    })


_SAFE_SID = re.compile(r'^[a-zA-Z0-9_\-]{1,256}$')


def resolve_session_id(payload: dict) -> str | None:
    sid = payload.get("session_id")
    if sid:
        if not _SAFE_SID.match(sid):
            log.warning("request.bad_session_id", session_id=repr(sid[:64]))
            return None
        return sid
    try:
        from bedrock_agentcore import BedrockAgentCoreContext
        return BedrockAgentCoreContext.get_session_id()
    except Exception:
        return None


async def invoke_impl(
    payload: dict, cfg: Config, store: SessionStore, memory: MemoryClient
) -> AsyncIterator[dict]:
    """Single AgentCore entrypoint body."""
    with _tracer.start_as_current_span("agentse.invoke") as span:
        request_id = uuid.uuid4().hex[:8]
        sw = Stopwatch(request_id)
        sw.mark("recv")

        prompt = payload.get("prompt") or payload.get("content") or ""
        task = payload.get("task")
        history = payload.get("history")
        model_override = payload.get("model")
        files = payload.get("files") or []
        emit_timing = bool(payload.get("emit_timing"))
        user_oid = os.environ.get("USER_OID", "")

        history_len = len(history) if history else 0
        sid_in = resolve_session_id(payload)
        effective_sid = sid_in or uuid.uuid4().hex
        session_paths = _session_paths(cfg.paths, effective_sid)
        sw.mark("session_resolved")
        log.info(
            "request.received",
            request_id=request_id,
            session_id=sid_in,
            model=model_override,
            task=task,
            history_len=history_len,
            files=len(files),
            prompt_preview=prompt[:200],
        )
        if span.is_recording():
            span.set_attribute("session.id", effective_sid)
            span.set_attribute("agent.name", os.environ.get("AGENT_NAME", ""))
            span.set_attribute("input.message_count", history_len)

        if task and task in cfg.server.aux_tasks:
            async for ev in aux_stream(cfg, prompt, task, request_id):
                yield ev
            return

        if files:
            upload_paths = write_inline_files(session_paths, files)
            if upload_paths:
                prompt += "\n\nUploaded files:\n" + "\n".join(
                    f"  - {p}" for p in upload_paths
                )

        bare_prompt = prompt
        with _tracer.start_as_current_span("agentse.memory.recall"):
            memory_block = await memory.recall(prompt, user_oid)
        if memory_block:
            prompt = f"{memory_block}\n\n{prompt}"
            log.info("memory.recalled", request_id=request_id, chars=len(memory_block))

        existed = store.has(effective_sid)
        session_cfg = cfg.model_copy(update={"paths": session_paths})
        sid, session, build_timings = store.get_or_create(
            effective_sid,
            cfg=session_cfg,
            model_override=model_override,
            history=history if not existed else None,
        )
        if build_timings is not None:
            sw.mark("agent_built")
            log.info("request.timing", detail=sw.render_cold_start(build_timings))
        if not existed and history:
            log.info(
                "session.hydrated",
                request_id=request_id,
                history_len=len(history),
            )

        if prompt.lstrip().startswith("History:"):
            log.warning(
                "request.rejected",
                request_id=request_id,
                reason="prompt starts with 'History:'",
            )
            yield {"type": "done", "session_id": sid, "content": ""}
            return

        if not store.acquire(sid, request_id):
            active = store.active_request(sid)
            log.warning(
                "request.rejected",
                request_id=request_id,
                reason="session already processing",
                session_id=sid,
                active_request=active,
            )
            yield {"type": "done", "session_id": sid, "content": ""}
            return

        pre_crash_len = len(session["messages"])
        session["messages"].append({"role": "user", "content": prompt})
        session_agent = session["agent"]
        sw.mark("prompt_appended")

        saw_first_event = False
        saw_first_token = False
        try:
            yield {"type": "status", "content": "processing"}
            final_answer = ""
            tool_calls = 0
            tool_results = 0
            try:
                async for event in stream_agent_response(
                    session_agent,
                    session["messages"],
                    session["seen_ids"],
                    session_paths,
                    request_id=request_id,
                ):
                    if not saw_first_event:
                        sw.mark("first_event")
                        saw_first_event = True
                    etype = event.get("type")
                    if etype == "answer":
                        if not saw_first_token and event.get("content"):
                            sw.mark("first_token")
                            saw_first_token = True
                        final_answer += event["content"]
                    elif etype == "tool_call":
                        if not sw.has("first_tool_call"):
                            sw.mark("first_tool_call")
                        tool_calls += 1
                    elif etype == "tool_result":
                        tool_results += 1
                    yield event
            except Exception as exc:
                msg = str(exc)
                is_tool_mismatch = (
                    "toolResult" in msg and "toolUse" in msg
                ) or (
                    "messages." in msg and "content" in msg and "tool" in msg.lower()
                )
                if is_tool_mismatch:
                    log.warning(
                        "session.dropped",
                        request_id=request_id,
                        reason="tool-use/tool-result mismatch",
                        session_id=sid,
                    )
                    store.drop(sid)
                else:
                    log.warning(
                        "agent.crashed",
                        request_id=request_id,
                        session_id=sid,
                        rollback_to=pre_crash_len,
                        error=msg[:200],
                    )
                    del session["messages"][pre_crash_len:]
                    session["seen_ids"].clear()
                yield {
                    "type": "answer",
                    "content": f"\n\n**Error:** {msg[:500]}",
                }

            sw.mark("done")
            log.info(
                "request.timing",
                detail=sw.render(
                    tool_calls=tool_calls,
                    cold_start=build_timings is not None,
                ),
            )
            if span.is_recording():
                span.set_attribute("timing.ttfb_ms", round((sw.delta("recv", "first_event") or 0) * 1000))
                span.set_attribute("timing.total_ms", round((sw.delta("recv", "done") or 0) * 1000))
            if memory.enabled and user_oid and final_answer:
                if session["ov_session_id"] is None:
                    session["ov_session_id"] = await memory.open_session(user_oid)
                ov_sid = session["ov_session_id"]
                if ov_sid:
                    await memory.add_turn(ov_sid, role="user", content=bare_prompt, user_oid=user_oid)
                    await memory.add_turn(
                        ov_sid, role="assistant", content=final_answer, user_oid=user_oid
                    )
                    session["pending_chars"] += len(bare_prompt) + len(final_answer)
                    if session["pending_chars"] >= 16000:
                        with _tracer.start_as_current_span("agentse.memory.commit"):
                            await memory.commit(ov_sid, user_oid)
                        session["pending_chars"] = 0
                        log.info("memory.committed", request_id=request_id, ov_session=ov_sid)
            if emit_timing:
                yield {
                    "type": "timing",
                    "marks": {
                        "ttfb_s": sw.delta("recv", "first_event"),
                        "first_token_s": sw.delta("recv", "first_token"),
                        "total_s": sw.delta("recv", "done"),
                        "tool_calls": tool_calls,
                        "cold_start_s": sw.delta("recv", "agent_built"),
                    },
                }
            yield {
                "type": "done",
                "session_id": sid,
                "content": final_answer,
            }
        finally:
            store.release(sid)
