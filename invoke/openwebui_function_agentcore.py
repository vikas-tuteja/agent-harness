"""OpenWebUI Pipe Function — Deep Agent on AWS Bedrock AgentCore Runtime.

Upload via Admin Panel → Functions → + → paste → Save.

Replaces the local ``http://host.docker.internal:8080/invocations`` transport
of ``openwebui_function.py`` with ``boto3.client('bedrock-agentcore').
invoke_agent_runtime(...)``. Streaming UX, tool chips, file uploads,
history forwarding, and __task__ aux signals are unchanged.

Requirements (install in your OpenWebUI image):
    pip install boto3 botocore httpx

Configure via Functions admin UI Valves:
    AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN
    AWS_REGION (default eu-central-1)
    AGENT_RUNTIME_ARN (default points at the sandbox runtime)
    MODEL_NAME (default bedrock/global.anthropic.claude-opus-4-7)

When STS tokens expire (~1-12 h), repaste fresh values into the valves.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import mimetypes
import re
import uuid
from typing import AsyncGenerator, AsyncIterator, Iterator, Optional

import boto3
from botocore.config import Config as BotoConfig
from pydantic import BaseModel

import os as _os
from contextlib import nullcontext as _nullcontext

_otel_tracer = None
_otel_init_attempted = False

try:
    from opentelemetry import propagate as _otel_propagate
    from opentelemetry.trace import StatusCode as _OtelStatusCode
    _OTEL_IMPORTS_OK = True
except ImportError:
    _otel_propagate = None
    _OtelStatusCode = None
    _OTEL_IMPORTS_OK = False


def _init_otel(region: str):
    global _otel_tracer, _otel_init_attempted
    if _otel_init_attempted:
        return _otel_tracer
    _otel_init_attempted = True
    try:
        import amazon.opentelemetry.distro  # noqa: F401
        _os.environ.setdefault("OTEL_PYTHON_DISTRO", "aws_distro")
        _os.environ.setdefault("OTEL_PYTHON_CONFIGURATOR", "aws_configurator")
        _os.environ.setdefault("OTEL_TRACES_EXPORTER", "otlp")
        _os.environ.setdefault(
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
            f"https://xray.{region}.amazonaws.com/v1/traces",
        )
        _os.environ.setdefault("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL", "http/protobuf")
        _os.environ.setdefault("OTEL_METRICS_EXPORTER", "none")
        _os.environ.setdefault("OTEL_LOGS_EXPORTER", "none")
        _os.environ.setdefault("OTEL_RESOURCE_ATTRIBUTES", "service.name=agentse-openwebui-pipe")
        _os.environ.setdefault("OTEL_TRACES_SAMPLER", "parentbased_always_on")
        from amazon.opentelemetry.distro.aws_opentelemetry_distro import AwsOpenTelemetryDistro
        from amazon.opentelemetry.distro.aws_opentelemetry_configurator import AwsOpenTelemetryConfigurator
        AwsOpenTelemetryDistro().configure()
        AwsOpenTelemetryConfigurator().configure()
        from opentelemetry import trace
        _otel_tracer = trace.get_tracer("agentse.openwebui")
    except Exception:
        _otel_tracer = None
    return _otel_tracer


# ─── Valves ───────────────────────────────────────────────────────────

class Valves(BaseModel):
    AGENT_RUNTIME_ARN: str = (
        "arn:aws:bedrock-agentcore:eu-central-1:666386476648:runtime/"
        "agentse_deepagents_sandbox-LmQTjuBET1"
    )
    AWS_REGION: str = "eu-central-1"
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_SESSION_TOKEN: str = ""
    MODEL_NAME: str = "bedrock/global.anthropic.claude-opus-4-7"
    DRAFTING_GRACE_MS: int = 750
    EMIT_TIMING_EVENTS: bool = False
    OTEL_ENABLED: bool = True


# ─── File extraction (verbatim from openwebui_function.py) ────────────

MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


def extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return str(content)


def extract_files(content) -> list[dict]:
    files: list[dict] = []
    if not isinstance(content, list):
        return files
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image_url":
            url = block.get("image_url", {}).get("url", "")
            if url.startswith("data:"):
                header, _, b64data = url.partition(",")
                mime = header.split(":")[1].split(";")[0] if ":" in header else ""
                ext = MIME_TO_EXT.get(mime, mimetypes.guess_extension(mime) or ".bin")
                files.append({"data": b64data, "filename": f"upload{ext}"})
    return files


# ─── Tool chip rendering (verbatim from openwebui_function.py) ────────

TOOL_LABELS: dict[str, str] = {
    "execute": "Running command",
    "web_search": "Searching the web",
    "write_file": "Writing file",
    "read_file": "Reading file",
    "edit_file": "Editing file",
    "glob": "Finding files",
    "grep": "Searching files",
    "ls": "Listing directory",
    "write_todos": "Planning tasks",
    "task": "Delegating to sub-agent",
}


def _serialize_args(args) -> str:
    return (
        json.dumps(args, ensure_ascii=False)
        if isinstance(args, (dict, list))
        else str(args)
    )


def render_tool_card_pending(call_id: str, name: str, args, label: str) -> str:
    args_str = _serialize_args(args)
    args_attr = html.escape(args_str, quote=True)
    args_body = html.escape(args_str, quote=False)
    return (
        f'<details type="tool_calls" done="false" id="{html.escape(call_id, quote=True)}" '
        f'name="{html.escape(name, quote=True)}" '
        f'arguments="{args_attr}" '
        f'files="" embeds="">\n'
        f'<summary>{html.escape(label)}…</summary>\n{args_body}\n</details>\n'
    )


def render_tool_card(call_id: str, name: str, args, result: str) -> str:
    args_str = _serialize_args(args)
    args_attr = html.escape(args_str, quote=True)
    body = html.escape(result or "", quote=False)
    return (
        f'<details type="tool_calls" done="true" id="{html.escape(call_id, quote=True)}" '
        f'name="{html.escape(name, quote=True)}" '
        f'arguments="{args_attr}" '
        f'files="" embeds="">\n'
        f'<summary>Tool Executed</summary>\n{body}\n</details>\n'
    )


# ─── Path rewriter (no-op, same as local-mode function) ───────────────

ARTIFACT_PREFIX = "/home/user/"


def rewrite_file_paths(text: str, browser_base_url: str, artifact_prefix: str) -> str:
    return text


# ─── Payload + session helpers ────────────────────────────────────────

def _build_payload(
    *,
    prompt: str,
    model: str,
    history: list[dict],
    files: list[dict],
    task: Optional[str],
    chat_id: Optional[str],
    emit_timing: bool,
) -> dict:
    """Construct the JSON envelope the agent's /invocations entrypoint expects.

    Mirrors the precedence rules of the local-mode pipe: ``task`` (when set)
    routes to the cheap aux model and skips the chat-scoped session, while
    a present ``chat_id`` becomes ``session_id`` for normal turns.
    """
    payload: dict = {"prompt": prompt, "model": model}
    if files:
        payload["files"] = [
            {"name": f["filename"], "content_b64": f["data"]} for f in files
        ]
    if history:
        payload["history"] = history
    if task:
        payload["task"] = task
    elif chat_id is not None:
        payload["session_id"] = chat_id
    if emit_timing:
        payload["emit_timing"] = True
    return payload


def _resolve_runtime_session_id(chat_id: Optional[str]) -> str:
    """AgentCore requires runtimeSessionId length >= 33.

    A UUID4 chat_id is 36 chars (fits). Shorter ids are deterministically
    expanded with a hash so re-using the same OpenWebUI chat reuses the
    same AgentCore session. ``None`` falls back to a fresh UUID4.
    """
    if not chat_id:
        return uuid.uuid4().hex + uuid.uuid4().hex[:1]  # 33 hex chars
    if len(chat_id) >= 33:
        return chat_id
    digest = hashlib.sha256(chat_id.encode()).hexdigest()
    return f"{chat_id}-{digest}"[:64]


# ─── SSE event stream parser ──────────────────────────────────────────

def _make_chunk_decoder():
    """Return a stateful callable that buffers bytes across calls and yields SSE events.

    Handles both ``\\n\\n`` and ``\\r\\n\\r\\n`` event separators, and
    concatenates multi-line ``data:`` payloads per RFC 8895.
    The returned callable accepts one ``bytes`` chunk and returns a ``list[dict]``
    of decoded events (possibly empty).
    """
    byte_buffer = bytearray()

    def feed(chunk: bytes) -> list[dict]:
        if chunk:
            byte_buffer.extend(chunk)
        events: list[dict] = []
        while True:
            sep_idx = -1
            sep_len = 0
            for sep in (b"\r\n\r\n", b"\n\n"):
                idx = byte_buffer.find(sep)
                if idx != -1 and (sep_idx == -1 or idx < sep_idx):
                    sep_idx = idx
                    sep_len = len(sep)
            if sep_idx == -1:
                break
            block = bytes(byte_buffer[:sep_idx])
            del byte_buffer[: sep_idx + sep_len]
            data_parts: list[bytes] = []
            for line in block.replace(b"\r\n", b"\n").split(b"\n"):
                if line.startswith(b"data:"):
                    data_parts.append(line[len(b"data:"):].lstrip(b" "))
            if not data_parts:
                continue
            payload_bytes = b"\n".join(data_parts)
            try:
                events.append(json.loads(payload_bytes))
            except json.JSONDecodeError:
                continue
        return events

    return feed


def _iter_sse_events_from_chunks(chunks: Iterator[bytes]) -> Iterator[dict]:
    """Decode boto3 EventStream byte chunks into agent SSE dicts (test entrypoint).

    Handles both ``\\n\\n`` and ``\\r\\n\\r\\n`` event separators, and
    concatenates multi-line ``data:`` payloads per RFC 8895.  Chunks may split
    arbitrarily; a persistent internal buffer is used to reassemble events.
    """
    decoder = _make_chunk_decoder()
    for chunk in chunks:
        for ev in decoder(chunk):
            yield ev


# Sentinel for ``next(it, _STREAM_END)`` inside ``asyncio.to_thread`` —
# bare StopIteration cannot propagate out of a Future on Python 3.12+.
_STREAM_END = object()


async def _stream_chat(
    client, valves: "Valves", payload: dict, runtime_session_id: str
) -> AsyncIterator[dict]:
    """Call invoke_agent_runtime and yield decoded SSE events.

    The boto3 client is sync; we run the initial call in a thread, then
    iterate the resulting EventStream chunks (also sync), wrapping each
    ``next()`` call in ``asyncio.to_thread`` so the OpenWebUI event loop
    stays responsive.  The EventStream is always closed in the ``finally``
    block, even if iteration is interrupted.
    """
    def _invoke():
        return client.invoke_agent_runtime(
            agentRuntimeArn=valves.AGENT_RUNTIME_ARN,
            runtimeSessionId=runtime_session_id,
            payload=json.dumps(payload).encode(),
        )

    response = await asyncio.to_thread(_invoke)
    stream = response["response"]
    try:
        chunks_iter = stream.iter_chunks()
        decoder = _make_chunk_decoder()

        # Sentinel pattern: bare ``next(...)`` raises ``StopIteration`` inside
        # the thread, but Python 3.12+ forbids ``StopIteration`` from leaking
        # out of a Future (RuntimeError "interacts badly with generators").
        # ``next(it, _STREAM_END)`` returns the sentinel at end-of-stream
        # instead, which we test for explicitly here.
        while True:
            chunk = await asyncio.to_thread(next, chunks_iter, _STREAM_END)
            if chunk is _STREAM_END:
                break
            for ev in decoder(chunk):
                yield ev
    finally:
        try:
            stream.close()
        except Exception:
            pass


# ─── Pipe (status pill machine + token streaming) ─────────────────────

AGENT_NAME = "Deep Agent (AgentCore)"


async def _set_pill(emitter, text: str, *, done: bool = False) -> None:
    if emitter is None:
        return
    await emitter({
        "type": "status",
        "data": {"description": text, "done": done},
    })


def _drain_buf(buf: str) -> list[str]:
    """Flush the answer buffer to line-level chunks (parity with local pipe)."""
    out: list[str] = []
    while "\n" in buf:
        text_line, buf = buf.split("\n", 1)
        if re.match(rf"^\s*ARTIFACT:\s*{re.escape(ARTIFACT_PREFIX)}", text_line):
            continue
        out.append(rewrite_file_paths(text_line, "", ARTIFACT_PREFIX) + "\n")
    if buf.strip() and not re.match(
        rf"^\s*ARTIFACT:\s*{re.escape(ARTIFACT_PREFIX)}", buf
    ):
        out.append(rewrite_file_paths(buf, "", ARTIFACT_PREFIX) + "\n")
    return out


class Pipe:
    def __init__(self) -> None:
        self.type = "pipe"
        self.name = ""
        self.valves = Valves()
        self._boto_client = None
        self._boto_client_key: tuple | None = None

    Valves = Valves

    def _get_boto_client(self):
        """Lazily build a bedrock-agentcore client; reuse if valves unchanged."""
        key = (
            self.valves.AWS_REGION,
            self.valves.AWS_ACCESS_KEY_ID,
            self.valves.AWS_SECRET_ACCESS_KEY,
            self.valves.AWS_SESSION_TOKEN,
        )
        if self._boto_client is not None and self._boto_client_key == key:
            return self._boto_client
        cfg = BotoConfig(
            read_timeout=300,
            connect_timeout=10,
            retries={"max_attempts": 1},
        )
        self._boto_client = boto3.client(
            "bedrock-agentcore",
            region_name=self.valves.AWS_REGION,
            aws_access_key_id=self.valves.AWS_ACCESS_KEY_ID or None,
            aws_secret_access_key=self.valves.AWS_SECRET_ACCESS_KEY or None,
            aws_session_token=self.valves.AWS_SESSION_TOKEN or None,
            config=cfg,
        )
        self._boto_client_key = key
        return self._boto_client

    def pipes(self) -> list:
        m = self.valves.MODEL_NAME.lower()
        if "haiku" in m:
            label = "Haiku 4.5"
        elif "opus" in m:
            label = "Opus 4.7"
        elif "sonnet" in m:
            label = "Sonnet 4.6"
        else:
            label = self.valves.MODEL_NAME.split("/")[-1]
        return [{"id": "agentse_deepagent_agentcore", "name": f"{AGENT_NAME} ({label})"}]

    async def pipe(
        self,
        body: dict,
        __event_emitter__=None,
        __chat_id__: Optional[str] = None,
        __metadata__: Optional[dict] = None,
        __task__: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        messages = body.get("messages", [])
        if not messages:
            yield "No message provided."
            return

        last_content = messages[-1]["content"]
        user_text = extract_text(last_content)
        files = extract_files(last_content)

        history: list[dict] = []
        for prior in messages[:-1]:
            role = prior.get("role")
            if role not in ("user", "assistant"):
                continue
            text = extract_text(prior.get("content"))
            if not text.strip():
                continue
            history.append({"role": role, "content": text})

        chat_id: Optional[str] = (
            __chat_id__
            or (__metadata__ or {}).get("chat_id")
            or body.get("chat_id")
            or body.get("metadata", {}).get("chat_id")
            or None
        )

        tracer = _init_otel(self.valves.AWS_REGION) if self.valves.OTEL_ENABLED else None
        span_ctx = (
            tracer.start_as_current_span("agentse.openwebui.pipe")
            if tracer
            else _nullcontext()
        )

        with span_ctx as span:
            # Lazy re-resolve OTel helpers (handles case where they were absent at
            # module load but became available after _init_otel pip-install)
            otel_propagate = _otel_propagate
            otel_status_code = _OtelStatusCode
            if tracer and not _OTEL_IMPORTS_OK:
                try:
                    from opentelemetry import propagate as otel_propagate  # noqa: F811
                    from opentelemetry.trace import StatusCode as otel_status_code  # noqa: F811
                except ImportError:
                    otel_propagate = None
                    otel_status_code = None

            if span and hasattr(span, "is_recording") and span.is_recording():
                span.set_attribute("session.id", chat_id or "")
                span.set_attribute("gen_ai.request.model", self.valves.MODEL_NAME)
                span.set_attribute("messaging.message_count", len(messages))

            trace_headers: dict = {}
            if tracer and otel_propagate:
                otel_propagate.inject(trace_headers)

            await _set_pill(__event_emitter__, "Connecting…")

            payload = _build_payload(
                prompt=user_text,
                model=self.valves.MODEL_NAME,
                history=history,
                files=files,
                task=__task__,
                chat_id=chat_id,
                emit_timing=self.valves.EMIT_TIMING_EVENTS,
            )
            runtime_session_id = _resolve_runtime_session_id(chat_id)

            pending_tools: dict[str, dict] = {}
            answer_buf = ""
            saw_first_event = False
            drafting_task: Optional[asyncio.Task] = None
            grace_ms = max(0, int(self.valves.DRAFTING_GRACE_MS))

            async def _arm_drafting() -> None:
                try:
                    await asyncio.sleep(grace_ms / 1000.0)
                    await _set_pill(__event_emitter__, "Drafting…")
                except asyncio.CancelledError:
                    pass

            def _cancel_drafting() -> None:
                nonlocal drafting_task
                if drafting_task is not None and not drafting_task.done():
                    drafting_task.cancel()
                drafting_task = None

            _hook_fn = None
            client = None
            _stream_ok = False
            try:
                client = self._get_boto_client()

                if trace_headers:
                    def _inject_traceparent(request, **kwargs):
                        for k, v in trace_headers.items():
                            request.headers[k] = v
                    _hook_fn = _inject_traceparent
                    try:
                        client.meta.events.register(
                            "before-sign.bedrock-agentcore.InvokeAgentRuntime",
                            _hook_fn,
                        )
                    except Exception:
                        _hook_fn = None

                async for event in _stream_chat(client, self.valves, payload, runtime_session_id):
                    etype = event.get("type")

                    if not saw_first_event:
                        saw_first_event = True
                        await _set_pill(__event_emitter__, "Thinking…")

                    if etype == "tool_call":
                        _cancel_drafting()
                        name = event["name"]
                        args = event["args"]
                        call_id = event.get("id") or f"call_{uuid.uuid4().hex[:12]}"
                        pending_tools[call_id] = {"name": name, "args": args}
                        label = TOOL_LABELS.get(name, name)
                        await _set_pill(__event_emitter__, f"{label}…")

                    elif etype == "tool_result":
                        content = event["content"]
                        result_name = event.get("name", "tool")
                        call_id = event.get("id") or ""
                        pending = pending_tools.pop(call_id, None) if call_id else None
                        if pending is None:
                            for k in list(pending_tools):
                                if pending_tools[k]["name"] == result_name:
                                    pending = pending_tools.pop(k)
                                    call_id = k
                                    break
                        name = pending["name"] if pending else result_name
                        args = pending["args"] if pending else {}
                        if not call_id:
                            call_id = f"call_{uuid.uuid4().hex[:12]}"
                        for chunk in _drain_buf(answer_buf):
                            yield chunk
                        answer_buf = ""
                        yield render_tool_card(call_id, name, args, result=content)
                        if not pending_tools:
                            _cancel_drafting()
                            drafting_task = asyncio.create_task(_arm_drafting())

                    elif etype == "answer":
                        content = event.get("content") or ""
                        if content:
                            _cancel_drafting()
                        answer_buf += content
                        while "\n" in answer_buf:
                            text_line, answer_buf = answer_buf.split("\n", 1)
                            if re.match(
                                rf"^\s*ARTIFACT:\s*{re.escape(ARTIFACT_PREFIX)}",
                                text_line,
                            ):
                                continue
                            yield (
                                rewrite_file_paths(text_line, "", ARTIFACT_PREFIX)
                                + "\n"
                            )

                    elif etype == "artifact":
                        for chunk in _drain_buf(answer_buf):
                            yield chunk
                        answer_buf = ""
                        yield f"\n\n[file: {event['path']}]\n\n"

                    elif etype == "timing":
                        if self.valves.EMIT_TIMING_EVENTS:
                            marks = event.get("marks", {}) or {}
                            ttfb = marks.get("ttfb_s")
                            total = marks.get("total_s")

                            def _fmt(v):
                                if v is None:
                                    return "—"
                                return f"{int(v * 1000)}ms" if v < 1 else f"{v:.2f}s"

                            await _set_pill(
                                __event_emitter__,
                                f"⏱ ttfb={_fmt(ttfb)} total={_fmt(total)}",
                            )

                    elif etype == "done":
                        _cancel_drafting()
                        for chunk in _drain_buf(answer_buf):
                            yield chunk
                        answer_buf = ""

                _stream_ok = True
            except asyncio.CancelledError:
                if span and hasattr(span, "is_recording") and span.is_recording():
                    if otel_status_code is not None:
                        span.set_status(otel_status_code.ERROR, "cancelled")
                raise
            except Exception as _exc:
                _cancel_drafting()
                if span and hasattr(span, "is_recording") and span.is_recording():
                    span.record_exception(_exc)
                    if otel_status_code is not None:
                        span.set_status(otel_status_code.ERROR, str(_exc))
                raise
            finally:
                if _hook_fn is not None and client is not None:
                    try:
                        client.meta.events.unregister(
                            "before-sign.bedrock-agentcore.InvokeAgentRuntime",
                            _hook_fn,
                        )
                    except Exception:
                        pass
                if _stream_ok and span and hasattr(span, "is_recording") and span.is_recording():
                    if otel_status_code is not None:
                        span.set_status(otel_status_code.OK)
                _cancel_drafting()
                await _set_pill(__event_emitter__, "", done=True)
