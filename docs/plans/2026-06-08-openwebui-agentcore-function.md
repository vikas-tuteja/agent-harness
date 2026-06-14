# OpenWebUI Function for AgentCore Runtime

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a new self-contained OpenWebUI Pipe function that invokes the deployed AgentCore Runtime via boto3 + sigv4, behaving identically to the existing local-mode function (`invoke/openwebui_function.py`).

**Architecture:** Single new file `invoke/openwebui_function_agentcore.py`. Replaces the local `httpx → host.docker.internal:8080/invocations` transport with `boto3.client("bedrock-agentcore").invoke_agent_runtime(...)`. SSE event parsing, pill state machine, tool chips, file inlining, history forwarding, and `__task__` aux signals are copied verbatim from the existing function. AWS credentials come from OpenWebUI Functions Valves (user pastes refreshed STS tokens). Session ID is the OpenWebUI `chat_id`. Existing local function file is NOT modified.

**Tech Stack:** Python 3.10+, boto3, OpenWebUI Functions API (Pipe class), AWS Bedrock AgentCore Runtime data-plane API.

**Reference context:**
- Existing function lives at `invoke/openwebui_function.py` (read but do not modify)
- Working CLI invoker: `invoke/invoke_agent.py` (already uses boto3 + SSE chunk parsing — copy patterns from here)
- Runtime ARN: `arn:aws:bedrock-agentcore:eu-central-1:666386476648:runtime/agentse_deepagents_sandbox-LmQTjuBET1`
- Region: `eu-central-1`
- Agent emits SSE event types: `status`, `answer`, `tool_call`, `tool_result`, `artifact`, `timing`, `done`
- OpenWebUI API key for testing: `sk-22ff7f45483a46cd9a8c8312139fd5f1` (user-provided; only needed for end-to-end smoke test against an OpenWebUI install)

---

## File Map

| Action | Path | Responsibility |
|---|---|---|
| Create | `invoke/openwebui_function_agentcore.py` | Standalone OpenWebUI Pipe function targeting AgentCore Runtime |
| Create | `tests/test_openwebui_function_agentcore.py` | Unit tests for SSE parser + payload shaping |

The new file is intentionally a single flat module (no build step, no inlined sub-files) so a user can paste it directly into OpenWebUI's Functions admin UI.

---

### Task 1: Write failing tests for the SSE chunk parser

The new function needs to convert boto3's `EventStream` chunked-bytes responses into the same dict events the existing function consumes. Tests pin that contract.

**Files:**
- Create: `tests/test_openwebui_function_agentcore.py`

- [ ] **Step 1: Create the test file**

Write to `tests/test_openwebui_function_agentcore.py`:

```python
"""Tests for invoke/openwebui_function_agentcore.py."""
from __future__ import annotations

import json
import importlib.util
import pathlib
import sys

import pytest


def _load_module():
    """Load the OpenWebUI function file as a module by path.

    The file lives outside any package and contains an ``import boto3``
    at the top, so we load it once and skip every test in this module if
    boto3 isn't installed in the dev environment.
    """
    pytest.importorskip("boto3")
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    path = repo_root / "invoke" / "openwebui_function_agentcore.py"
    spec = importlib.util.spec_from_file_location(
        "openwebui_function_agentcore", path
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["openwebui_function_agentcore"] = mod
    spec.loader.exec_module(mod)
    return mod


def _sse_bytes(*objs: dict) -> list[bytes]:
    """Encode each object as a single SSE ``data:`` event (bytes chunk)."""
    return [f"data: {json.dumps(o)}\n\n".encode() for o in objs]


def test_iter_sse_yields_each_event_in_order():
    mod = _load_module()
    chunks = _sse_bytes(
        {"type": "status", "content": "processing"},
        {"type": "answer", "content": "Hello"},
        {"type": "done", "session_id": "abc", "content": "Hello"},
    )
    events = list(mod._iter_sse_events_from_chunks(iter(chunks)))
    assert [e["type"] for e in events] == ["status", "answer", "done"]
    assert events[1]["content"] == "Hello"


def test_iter_sse_handles_split_event_across_chunks():
    mod = _load_module()
    raw = b'data: {"type": "answer", "content": "Hi"}\n\n'
    chunks = [raw[:15], raw[15:]]
    events = list(mod._iter_sse_events_from_chunks(iter(chunks)))
    assert events == [{"type": "answer", "content": "Hi"}]


def test_iter_sse_skips_malformed_data_lines():
    mod = _load_module()
    chunks = [
        b'data: not-valid-json\n\n',
        b'data: {"type": "done"}\n\n',
    ]
    events = list(mod._iter_sse_events_from_chunks(iter(chunks)))
    assert events == [{"type": "done"}]


def test_build_payload_includes_prompt_and_model():
    mod = _load_module()
    payload = mod._build_payload(
        prompt="hello",
        model="bedrock/test",
        history=[],
        files=[],
        task=None,
        chat_id=None,
        emit_timing=False,
    )
    assert payload["prompt"] == "hello"
    assert payload["model"] == "bedrock/test"
    assert "files" not in payload
    assert "history" not in payload
    assert "task" not in payload


def test_build_payload_forwards_history_files_task_session():
    mod = _load_module()
    payload = mod._build_payload(
        prompt="hi",
        model="m",
        history=[{"role": "user", "content": "earlier"}],
        files=[{"filename": "a.txt", "data": "QUJD"}],
        task="title_generation",
        chat_id="chat-uuid-0123456789abcdef0123456789abc",
        emit_timing=True,
    )
    assert payload["history"] == [{"role": "user", "content": "earlier"}]
    assert payload["files"] == [
        {"name": "a.txt", "content_b64": "QUJD"}
    ]
    # task takes precedence over chat_id (matches local-mode function)
    assert payload["task"] == "title_generation"
    assert "session_id" not in payload
    assert payload["emit_timing"] is True


def test_build_payload_session_id_only_when_no_task():
    mod = _load_module()
    payload = mod._build_payload(
        prompt="hi",
        model="m",
        history=[],
        files=[],
        task=None,
        chat_id="chat-uuid-0123456789abcdef0123456789abc",
        emit_timing=False,
    )
    assert payload["session_id"] == "chat-uuid-0123456789abcdef0123456789abc"


def test_runtime_session_id_is_chat_id_when_long_enough():
    mod = _load_module()
    sid = mod._resolve_runtime_session_id("0123456789abcdef0123456789abcdef0123")
    assert sid == "0123456789abcdef0123456789abcdef0123"


def test_runtime_session_id_pads_short_chat_id():
    mod = _load_module()
    sid = mod._resolve_runtime_session_id("short")
    # Must be at least 33 chars to satisfy AgentCore's API constraint
    assert len(sid) >= 33
    # And must be deterministic for the same input
    assert sid == mod._resolve_runtime_session_id("short")


def test_runtime_session_id_when_none_generates_uuid():
    mod = _load_module()
    sid = mod._resolve_runtime_session_id(None)
    assert len(sid) >= 33
```

- [ ] **Step 2: Run to confirm failure**

```bash
uv run pytest tests/test_openwebui_function_agentcore.py -v
```

Expected: all tests FAIL or are SKIPPED with "module not found" (file doesn't exist yet).

---

### Task 2: Implement the new function

**Files:**
- Create: `invoke/openwebui_function_agentcore.py`

- [ ] **Step 1: Write the file**

Create `invoke/openwebui_function_agentcore.py` with the full content below.

```python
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

def _iter_sse_events_from_chunks(chunks: Iterator[bytes]) -> Iterator[dict]:
    """Decode boto3 EventStream byte chunks into agent SSE dicts.

    The runtime emits ``data: {json}\\n\\n`` per event; chunks may split
    arbitrarily, so we buffer until we see the blank-line terminator.
    """
    buf = b""
    for chunk in chunks:
        if not chunk:
            continue
        buf += chunk
        while b"\n\n" in buf:
            block, buf = buf.split(b"\n\n", 1)
            for line in block.splitlines():
                if line.startswith(b"data:"):
                    payload = line[len(b"data:"):].strip()
                    if not payload:
                        continue
                    try:
                        yield json.loads(payload)
                    except json.JSONDecodeError:
                        continue


async def _stream_chat(
    valves: "Valves", payload: dict, runtime_session_id: str
) -> AsyncIterator[dict]:
    """Call invoke_agent_runtime and yield decoded SSE events.

    The boto3 client is sync; we run the initial call in a thread, then
    iterate the resulting EventStream chunks (also sync), wrapping in
    ``asyncio.to_thread`` so the OpenWebUI event loop stays responsive.
    """
    def _make_client():
        cfg = BotoConfig(
            read_timeout=300,
            connect_timeout=10,
            retries={"max_attempts": 1},
        )
        return boto3.client(
            "bedrock-agentcore",
            region_name=valves.AWS_REGION,
            aws_access_key_id=valves.AWS_ACCESS_KEY_ID or None,
            aws_secret_access_key=valves.AWS_SECRET_ACCESS_KEY or None,
            aws_session_token=valves.AWS_SESSION_TOKEN or None,
            config=cfg,
        )

    def _invoke(client):
        return client.invoke_agent_runtime(
            agentRuntimeArn=valves.AGENT_RUNTIME_ARN,
            runtimeSessionId=runtime_session_id,
            payload=json.dumps(payload).encode(),
        )

    client = await asyncio.to_thread(_make_client)
    response = await asyncio.to_thread(_invoke, client)
    stream = response["response"]

    # iter_chunks yields raw bytes from the streaming HTTP response; we
    # pull each chunk in a worker thread so the event loop is never
    # blocked on socket reads.
    chunks_iter = stream.iter_chunks()
    parser_buffer: list[dict] = []

    def _drain_one() -> bool:
        """Pull one byte chunk and feed it to the SSE decoder.

        Returns False on stream end. Adds 0..N decoded events to
        ``parser_buffer``.
        """
        try:
            chunk = next(chunks_iter)
        except StopIteration:
            return False
        for ev in _iter_sse_events_from_chunks(iter([chunk])):
            parser_buffer.append(ev)
        return True

    while True:
        # Drain anything already buffered before reaching for the next chunk.
        while parser_buffer:
            yield parser_buffer.pop(0)
        more = await asyncio.to_thread(_drain_one)
        if not more and not parser_buffer:
            break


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

    Valves = Valves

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

        try:
            async for event in _stream_chat(self.valves, payload, runtime_session_id):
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
                    if event.get("content"):
                        _cancel_drafting()
                    answer_buf += event["content"]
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
        finally:
            _cancel_drafting()
            await _set_pill(__event_emitter__, "", done=True)
```

- [ ] **Step 2: Run the unit tests**

```bash
uv run pytest tests/test_openwebui_function_agentcore.py -v
```

Expected: all 9 tests PASS. If `boto3` isn't installed in the dev env, all tests will be SKIPPED — that's acceptable; the smoke test in Task 4 covers runtime behavior.

If a test fails:
- Fix the function, do NOT loosen the test
- Re-run

- [ ] **Step 3: Confirm no regressions in the existing suite**

```bash
uv run pytest -v
```

Expected: pre-existing pass count unchanged. The new file is isolated from package code, so nothing should regress.

- [ ] **Step 4: Commit**

```bash
git add invoke/openwebui_function_agentcore.py tests/test_openwebui_function_agentcore.py
git commit -m "feat(openwebui): pipe function for AgentCore Runtime via boto3"
```

---

### Task 3: Smoke test the new function locally with boto3

Before uploading to OpenWebUI, prove the function's transport layer works against the live runtime by driving it from a small harness script.

**Files:** none (one-off script run in shell)

- [ ] **Step 1: Run end-to-end against the deployed runtime**

```bash
source scripts/00-config.sh   # (Git Bash) or:  PowerShell users skip — defaults from invoke_agent.py apply
python -c "
import asyncio, importlib.util, sys, pathlib
spec = importlib.util.spec_from_file_location(
    'fn', pathlib.Path('invoke/openwebui_function_agentcore.py'),
)
fn = importlib.util.module_from_spec(spec); spec.loader.exec_module(fn)

import os, boto3
sess = boto3.Session(profile_name='agentcore-sandbox', region_name='eu-central-1')
creds = sess.get_credentials().get_frozen_credentials()

pipe = fn.Pipe()
pipe.valves.AWS_ACCESS_KEY_ID = creds.access_key
pipe.valves.AWS_SECRET_ACCESS_KEY = creds.secret_key
pipe.valves.AWS_SESSION_TOKEN = creds.token or ''

async def main():
    body = {
        'messages': [{'role': 'user', 'content': 'say hello and tell me your agent name'}],
    }
    out = []
    async for chunk in pipe.pipe(body, __chat_id__='smoke-test-' + 'x' * 30):
        out.append(chunk)
    text = ''.join(out)
    print('--- streamed output ---')
    print(text)
    assert 'agentse_deepagents_sandbox' in text or 'Deep Agent' in text or 'agent' in text.lower(), text

asyncio.run(main())
"
```

Expected: prints streamed answer chunks; the agent should self-identify as `agentse_deepagents_sandbox`. No exceptions.

- [ ] **Step 2: Fix any runtime errors**

Likely failure modes and what to do:
- `ExpiredToken`: refresh STS credentials in the shell, re-run.
- `NoCredentialsError`: AWS_PROFILE/region not set; rerun the smoke step from a shell that has credentials available.
- `ValidationException` on session id: hash padding broken — re-check `_resolve_runtime_session_id`.
- `EndpointConnectionError`: VPC/runtime config drift; out of scope for this task.

---

### Task 4: Upload to OpenWebUI and verify in the UI

**Files:** none (operator action)

- [ ] **Step 1: Ensure boto3 is available in OpenWebUI**

In the OpenWebUI container's environment, install:
```
pip install boto3 botocore
```
Or set `PIP_PACKAGES=boto3 botocore` if your OpenWebUI image supports it. Restart OpenWebUI.

- [ ] **Step 2: Upload the function**

In OpenWebUI's Admin Panel:
1. Functions → `+` (new).
2. Paste the entire content of `invoke/openwebui_function_agentcore.py`.
3. Save. The new model `Deep Agent (AgentCore) (Opus 4.7)` should appear in the model selector.

- [ ] **Step 3: Configure valves**

Edit the function's Valves and paste current STS credentials:
```
AWS_ACCESS_KEY_ID      = <fresh STS access key>
AWS_SECRET_ACCESS_KEY  = <fresh STS secret>
AWS_SESSION_TOKEN      = <fresh STS session token>
AWS_REGION             = eu-central-1
AGENT_RUNTIME_ARN      = arn:aws:bedrock-agentcore:eu-central-1:666386476648:runtime/agentse_deepagents_sandbox-LmQTjuBET1
```
Leave `MODEL_NAME` and `DRAFTING_GRACE_MS` at their defaults.

- [ ] **Step 4: Smoke chat**

Start a new chat → select `Deep Agent (AgentCore) (Opus 4.7)` → ask:
> say hello and tell me your agent name

Expected:
- Status pill: `Connecting…` → `Thinking…` → cleared
- Response streams token by token
- Final text contains `agentse_deepagents_sandbox`
- Page network tab: requests stay inside OpenWebUI; no `host.docker.internal:8080` calls

- [ ] **Step 5: File-upload smoke**

Same chat, send a small attachment (drag-drop a `.png` into the message). Ask:
> what's in this file?

Expected:
- Tool chip(s) appear (e.g. `Reading file…`)
- Agent describes the image content
- `s3://agentse-harness-storage/work/<chat-id>/uploads/upload.png` exists in S3 (verify via `aws s3 ls`)

- [ ] **Step 6: History continuity**

Send a second message in the same chat:
> what did I just upload?

Expected: agent recalls the previous file from chat history (proves `history` is being forwarded).

---

### Task 5: Document the new function

**Files:**
- Modify: `invoke/openwebui_function_agentcore.py` (header docstring already includes usage, no extra doc needed if file is self-describing)
- Create: `invoke/README-AGENTCORE.md`

- [ ] **Step 1: Write a short README**

Create `invoke/README-AGENTCORE.md`:

```markdown
# OpenWebUI → AgentCore Runtime

`openwebui_function_agentcore.py` is a self-contained OpenWebUI Pipe
function that calls the deployed AgentCore Runtime
(`agentse_deepagents_sandbox-LmQTjuBET1`) via boto3 / sigv4 instead of
the local `http://host.docker.internal:8080/invocations` endpoint used
by `openwebui_function.py`.

## When to use which

| Function | Targets | Auth | Use when |
|---|---|---|---|
| `openwebui_function.py` | local Docker container at `host.docker.internal:8080` | none | iterating on the agent on your laptop |
| `openwebui_function_agentcore.py` | deployed AgentCore Runtime in eu-central-1 | AWS sigv4 (STS valves) | demoing or sharing the cloud-hosted agent |

Both files coexist; pick one when uploading to OpenWebUI Admin → Functions.

## Setup

1. `pip install boto3 botocore` inside the OpenWebUI container.
2. Admin Panel → Functions → `+` → paste the file contents → Save.
3. Open the new function's Valves and paste fresh STS credentials
   (sandbox tokens last 1–12 h; repaste when expired).
4. Default `AGENT_RUNTIME_ARN` points at the sandbox runtime; override
   per environment.

## Limitations

- STS tokens are static valves; expired tokens produce
  `ExpiredToken` errors. Repaste from your shell session.
- Boto3 streaming runs on a worker thread; this is fine for a single
  chat at a time. If many concurrent OpenWebUI users hit the function
  the thread pool may saturate — switch to an async sigv4 path then.
- Files appear in
  `s3://agentse-harness-storage/work/<chat-id>/uploads/...` thanks to the
  shared per-session paths logic in the agent harness; no special UI
  hookup required.
```

- [ ] **Step 2: Commit**

```bash
git add invoke/README-AGENTCORE.md
git commit -m "docs: how to use openwebui_function_agentcore.py"
```

---

## Self-Review

**Spec coverage:**
| Requirement | Task |
|---|---|
| New OpenWebUI function (don't modify existing) | Task 2 |
| Routes to AgentCore (not local) | Task 2 (`_stream_chat` via boto3) |
| Behaves identically: streaming UX, tool chips, file uploads, history, __task__ aux | Task 2 (verbatim copies + `_build_payload` precedence rules) |
| boto3 inside the function | Task 2 |
| Static valves for STS credentials | Task 2 (Valves class) |
| Use chat_id as session id | Task 2 (`_resolve_runtime_session_id`) |
| Tested standalone before OpenWebUI upload | Task 3 |
| Verified in real OpenWebUI install | Task 4 |

**Placeholder scan:** No "TBD"/"implement later" text. Every task contains the actual code/commands.

**Type consistency:** `_build_payload` and `_stream_chat` signatures match between Tasks 1, 2; tests in Task 1 reference exactly the symbol names used in Task 2 (`_iter_sse_events_from_chunks`, `_build_payload`, `_resolve_runtime_session_id`).

**Out-of-scope:**
- Auto-refreshing STS via AssumeRole (deferred)
- Async sigv4 (deferred — boto3-in-thread is good enough for sandbox)
- Multi-tenant valve isolation across users
