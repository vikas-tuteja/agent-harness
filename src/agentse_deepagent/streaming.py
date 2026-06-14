"""SSE streaming helpers.

Three stream modes are multiplexed:
  - "messages": token-by-token LLM output (answer chunks)
  - "updates":  per-node state deltas — used to emit SSE events
  - "values":   full graph state after each step — used as the
                authoritative source for session messages at the end

See the ``stream_agent_response`` docstring for why we prefer the final
values snapshot over hand-maintained update deltas.
"""
from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

import structlog
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from opentelemetry import trace as otel_trace

from .config import PathsCfg

log = structlog.get_logger(__name__)


def build_artifact_regex(artifact_root: str) -> re.Pattern[str]:
    """Regex that matches ``ARTIFACT: <artifact_root>/...`` markers."""
    escaped = re.escape(artifact_root.rstrip("/"))
    return re.compile(rf"ARTIFACT:\s*({escaped}/[^\s`\"\'>\]]+)")


def extract_messages(state_update: Any) -> list:
    """Extract messages from a state update, handling the Overwrite wrapper."""
    if not isinstance(state_update, dict):
        return []
    raw = state_update.get("messages")
    if raw is None:
        return []
    if hasattr(raw, "value"):
        return raw.value if isinstance(raw.value, list) else []
    return raw if isinstance(raw, list) else []


class ToolTracer(BaseCallbackHandler):
    """Trace tool start/end and LLM message history at the callback level.

    Emits structured trace logs for tool start/end and LLM message history.
    Honors DEEPAGENT_DEBUG_WIRE=1 to dump the merged +
    wire-format message list for Anthropic 400 debugging.
    """

    def __init__(self, request_id: str):
        self.request_id = request_id
        self.call_count = 0
        self.llm_count = 0

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self.llm_count += 1
        for i, msg_list in enumerate(messages):
            log.debug(
                "llm.trace_call",
                request_id=self.request_id,
                llm_count=self.llm_count,
                prompt_index=i,
                message_count=len(msg_list),
            )
            for j, m in enumerate(msg_list):
                content = m.content
                if isinstance(content, list):
                    blocks = []
                    for b in content:
                        if isinstance(b, dict):
                            bt = b.get("type", "?")
                            if bt == "tool_use":
                                blocks.append(
                                    f"tool_use(name={b.get('name','?')},id={b.get('id','?')[:10]})"
                                )
                            elif bt == "tool_result":
                                blocks.append(
                                    f"tool_result(id={b.get('tool_use_id','?')[:10]})"
                                )
                            else:
                                blocks.append(bt)
                        else:
                            blocks.append(type(b).__name__)
                    desc = f"[{', '.join(blocks)}]"
                else:
                    desc = f"str({str(content)[:80]!r})"
                tc_info = None
                if hasattr(m, "tool_calls") and m.tool_calls:
                    tc_info = [(tc['name'], tc['id'][:10]) for tc in m.tool_calls]
                tc_id = None
                if hasattr(m, "tool_call_id") and m.tool_call_id:
                    tc_id = m.tool_call_id[:12]
                log.debug(
                    "llm.trace_message",
                    request_id=self.request_id,
                    msg_index=j,
                    msg_type=type(m).__name__,
                    desc=desc,
                    tool_calls=tc_info,
                    tool_call_id=tc_id,
                )

    def on_tool_start(self, serialized, input_str, *, run_id, **kwargs):
        span = otel_trace.get_current_span()
        if span.is_recording():
            span.add_event("tool.start", {
                "tool.name": serialized.get("name", "?"),
                "tool.run_id": str(run_id)[:8],
            })
        self.call_count += 1
        name = serialized.get("name", "?")
        log.debug(
            "tool.trace_start",
            request_id=self.request_id,
            call_count=self.call_count,
            name=name,
            run_id=str(run_id)[:8],
            tool_input=str(input_str)[:300],
        )

    def on_tool_end(self, output, *, run_id, **kwargs):
        span = otel_trace.get_current_span()
        if span.is_recording():
            span.add_event("tool.end", {
                "tool.run_id": str(run_id)[:8],
            })
        log.debug(
            "tool.trace_end",
            request_id=self.request_id,
            call_count=self.call_count,
            run_id=str(run_id)[:8],
            output=str(output)[:300],
        )

    def on_tool_error(self, error, *, run_id, **kwargs):
        span = otel_trace.get_current_span()
        if span.is_recording():
            span.add_event("tool.error", {
                "tool.run_id": str(run_id)[:8],
                "error": str(error)[:200],
            })
        log.debug(
            "tool.trace_error",
            request_id=self.request_id,
            call_count=self.call_count,
            run_id=str(run_id)[:8],
            error=str(error),
        )


async def stream_agent_response(
    agent: Any,
    messages: list,
    seen_ids: set,
    paths: PathsCfg,
    request_id: str = "",
) -> AsyncIterator[dict]:
    """Yield SSE event dicts for a single agent run.

    Each yielded dict is framed as one ``data: {json}\\n\\n`` SSE event by
    the AgentCore SDK at the /invocations boundary. The final ``values``
    snapshot of the root graph is used to replace the session's
    ``messages`` list in place — that's the authoritative view where
    tool_use / tool_result pairs are guaranteed balanced.
    """
    tracer = ToolTracer(request_id)
    artifact_rx = build_artifact_regex(paths.artifact_root)

    final_state_messages: list | None = None

    async for ns, mode, data in agent.astream(
        {"messages": messages},
        config={"callbacks": [tracer]},
        stream_mode=["messages", "updates", "values"],
        subgraphs=True,
    ):
        if mode == "messages":
            msg, metadata = data
            if (
                isinstance(msg, AIMessageChunk)
                and not getattr(msg, "tool_call_chunks", None)
            ):
                text = msg.text if hasattr(msg, "text") else msg.content
                if text:
                    yield {"type": "answer", "content": text}

        elif mode == "values":
            if not ns and isinstance(data, dict):
                candidate = extract_messages(data)
                if candidate:
                    final_state_messages = candidate

        elif mode == "updates":
            for node_name, state_update in data.items():
                msg_list = extract_messages(state_update)
                for msg in msg_list:
                    msg_id = getattr(msg, "id", None)
                    if msg_id and msg_id in seen_ids:
                        continue
                    if msg_id:
                        seen_ids.add(msg_id)

                    if isinstance(msg, AIMessage) and msg.tool_calls:
                        for tc in msg.tool_calls:
                            log.debug(
                                "tool.call",
                                namespace=ns or "(root)",
                                name=tc["name"],
                                args=json.dumps(tc["args"], ensure_ascii=False)[:200],
                            )
                            yield {
                                "type": "tool_call",
                                "name": tc["name"],
                                "args": tc["args"],
                                "id": tc.get("id", ""),
                            }

                    elif isinstance(msg, ToolMessage):
                        content = str(msg.content)
                        log.debug(
                            "tool.result",
                            namespace=ns or "(root)",
                            name=msg.name,
                            result_preview=content[:200],
                        )
                        if len(content) > 500:
                            content = content[:500] + "..."
                        yield {
                            "type": "tool_result",
                            "name": msg.name,
                            "content": content,
                            "id": getattr(msg, "tool_call_id", "") or "",
                        }

                    elif isinstance(msg, (AIMessage, AIMessageChunk)) and msg.content:
                        if not getattr(msg, "tool_calls", None):
                            text = (
                                msg.text if hasattr(msg, "text")
                                else (msg.content if isinstance(msg.content, str) else str(msg.content))
                            )
                            for artifact_path in artifact_rx.findall(text):
                                yield {
                                    "type": "artifact",
                                    "path": artifact_path,
                                    "filename": artifact_path.rsplit("/", 1)[-1],
                                }

    if final_state_messages is not None:
        messages[:] = final_state_messages
