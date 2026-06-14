# Architecture

How the deepagents harness is put together: the module map, the AWS
Bedrock AgentCore HTTP contract it serves, the entrypoint event stream,
and the path a single request takes through the process.

For the env-var / config surface see
[`CONFIGURATION.md`](CONFIGURATION.md). For the cross-repo platform
contract see `agentse-deepagents-harness-contract.md` (not in this
repo).

---

## What this process is

One Python process per worker pod. It is **not** an OpenAI-style chat
server — it implements the **AWS Bedrock AgentCore Runtime HTTP
contract**:

| Endpoint | Method | Served by | Purpose |
|---|---|---|---|
| `POST /invocations` | POST | `@app.entrypoint` in `__main__.py` | Main entrypoint. JSON envelope in, SSE event stream out. |
| `GET /ping` | GET | `BedrockAgentCoreApp` SDK (automatic) | Health check. Consumed directly by the kubelet liveness/readiness probe. |

The container listens on **`0.0.0.0:8080`**. The port and bind address
are fixed by `BedrockAgentCoreApp.run()` — the `[server]` `host`/`port`
fields in `deepagents.toml` are vestigial and ignored at runtime (kept
only so use-case TOMLs that import the `Config` class still validate).

The SDK frames every dict the entrypoint yields as one
`data: {json}\n\n` SSE event. There is no hand-rolled HTTP or SSE
layer in this repo.

## Module map — `src/agentse_deepagent/`

| Module | Responsibility |
|---|---|
| `__init__.py` | Package marker; `__version__`. |
| `__main__.py` | Boot path (`python -m agentse_deepagent`). Builds module-level singletons (`_cfg`, `_store`, `_memory`), constructs `BedrockAgentCoreApp`, registers the `@app.entrypoint`, logs the boot banner. |
| `entrypoint.py` | `invoke_impl` — the pure `/invocations` handler body, factored out of `__main__.py` so tests import it without booting the SDK. |
| `config.py` | Loads and validates `deepagents.toml` into a Pydantic `Config`. Resolves `env:` / `file:` refs, validates the `[skills]` section, applies skill env vars at boot. |
| `secrets.py` | Dual-source secret resolution (`env:NAME`, `file:/path`). `resolve_recursive` walks the TOML; `refresh_secrets` re-reads `file:` leaves per session for live rotation. |
| `skills_env.py` | Copies `cfg.skills.{env,secrets}` into `os.environ` so `LocalShellBackend(inherit_env=True)` forwards them to skill subprocesses. |
| `model.py` | Builds the `ChatOpenAI` client pointed at Bifrost's OpenAI-compatible endpoint (`create_model`) plus a cheap aux model (`create_aux_model`). |
| `prompt.py` | Loads the system prompt (`SYSTEM_PROMPT_REF` or baked `AGENTS.md`) and substitutes `{HOME}`, `{PERSONA_BLOCK}`, `{RUNTIME_BLOCK}`, etc. |
| `tools.py` | Built-in LangChain tool registry. Currently `web_search` (DuckDuckGo). `build_tools` instantiates every tool named in `[[tools]]`. |
| `agent.py` | `create_agent` — wires the `deepagents` graph from model, tools, prompt, the `LocalShellBackend`, and the deduplicated skills roots. |
| `sessions.py` | `SessionStore` — in-memory session map keyed by string id; per-session agent instance + concurrency guard. `_build_session_agent` is the cold-start build. |
| `memory.py` | `MemoryClient` — OpenViking REST client (recall / session pipeline). Soft dependency; a disabled no-op when `OPENVIKING_URL` is unset. |
| `streaming.py` | `stream_agent_response` — drives `agent.astream`, multiplexes the `messages`/`updates`/`values` stream modes into SSE event dicts. `ToolTracer` callback for debug logging. |
| `aux_chat.py` | `aux_stream` — one-shot Haiku-class routing for OpenWebUI `title_generation` / `tags_generation` tasks; bypasses the agent loop. |
| `uploads.py` | `write_inline_files` — decodes base64 inline attachments into the uploads directory. |
| `timing.py` | `Stopwatch` — per-request monotonic marks; renders the end-of-request timing log line and the cold-start sub-breakdown. |
| `logging_config.py` | `configure_logging` — structlog setup. JSON in-cluster, console for local dev (`LOG_FORMAT=console`). |

### Module relationships

```mermaid
graph TD
    main["__main__.py<br/>BedrockAgentCoreApp + singletons"]
    entry["entrypoint.py<br/>invoke_impl"]
    cfg["config.py"]
    secrets["secrets.py"]
    skillsenv["skills_env.py"]
    sessions["sessions.py"]
    agent["agent.py"]
    model["model.py"]
    tools["tools.py"]
    prompt["prompt.py"]
    memory["memory.py"]
    streaming["streaming.py"]
    aux["aux_chat.py"]
    uploads["uploads.py"]
    timing["timing.py"]

    main --> cfg
    main --> sessions
    main --> memory
    main --> entry
    cfg --> secrets
    cfg --> skillsenv
    entry --> sessions
    entry --> streaming
    entry --> aux
    entry --> uploads
    entry --> timing
    entry --> memory
    sessions --> agent
    sessions --> model
    sessions --> tools
    sessions --> prompt
    sessions --> secrets
    sessions --> skillsenv
    agent -->|deepagents graph| streaming
    aux --> model
```

## Boot sequence

`__main__.py` runs once per process (the AgentCore micro-VM reuses one
process across many invocations):

1. `configure_logging()` — structlog.
2. `_cfg = load_config()` — reads `deepagents.toml`, resolves refs,
   validates, copies skill env vars into `os.environ`. **Fails fast**
   if a required `env:` ref is unset or a `file:` ref is unreadable.
3. `_store = SessionStore()` — empty session map.
4. `_memory = build_memory_client()` — reads `OPENVIKING_*` from the
   environment; disabled no-op if `OPENVIKING_URL` is unset.
5. `_log_boot(_cfg)` — one `harness.boot` log line.
6. `app = BedrockAgentCoreApp()`; the `@app.entrypoint`-decorated
   `invoke` delegates to `invoke_impl`.
7. `app.run()` binds `0.0.0.0:8080` and serves `/invocations` + `/ping`.

`_cfg`, `_store`, and `_memory` are module-level singletons that
survive across requests, so per-session agent instances and skill
hot-reload behave the same way they did under the legacy uvicorn
server.

## Request flow — `POST /invocations`

`invoke_impl(payload, cfg, store, memory)` is an async generator. One
turn:

```mermaid
sequenceDiagram
    participant C as Caller (OpenWebUI pipe / SM)
    participant E as invoke_impl
    participant M as MemoryClient (OpenViking)
    participant S as SessionStore
    participant A as deepagents graph
    participant B as Bifrost (LLM proxy)

    C->>E: POST /invocations {prompt, session_id, history, files, ...}
    E->>E: parse envelope, resolve session id
    alt task in aux_tasks
        E->>B: aux_stream — one-shot aux model
        E-->>C: answer, done
    else normal turn
        opt files present
            E->>E: write_inline_files → append paths to prompt
        end
        E->>M: recall(prompt, USER_OID)
        M-->>E: <relevant-memories> block (or "")
        E->>E: prompt = memory_block + bare_prompt
        E->>S: get_or_create(session_id) — cold-build agent if new
        E->>S: acquire(sid) — concurrency guard
        E->>A: stream_agent_response(agent, messages, ...)
        loop streamed events
            A->>B: LLM calls via ChatOpenAI
            A-->>E: answer / tool_call / tool_result / artifact
            E-->>C: SSE event
        end
        opt memory enabled & turn succeeded
            E->>M: add_turn(user=bare_prompt), add_turn(assistant)
            E->>M: commit() once pending_chars >= 16000
        end
        E-->>C: timing (if emit_timing), done {session_id, content}
    end
```

Step detail:

1. **Parse the envelope.** `prompt` (or `content`), `task`, `history`,
   `model`, `files`, `emit_timing` are pulled from the payload.
   `USER_OID` is read from the environment.
2. **Resolve the session id.** `payload.session_id` wins; otherwise the
   SDK's `BedrockAgentCoreContext` session id is used; otherwise a fresh
   UUID is generated for the cold-build path.
3. **Aux short-circuit.** If `task` is in `cfg.server.aux_tasks`
   (`title_generation`, `tags_generation`), `aux_stream` handles it on
   the cheap aux model and the generator returns — no session, no agent
   loop.
4. **Inline uploads.** Any `files` are base64-decoded into
   `cfg.paths.uploads`; their absolute paths are appended to the prompt
   text so the agent's shell tools can read them.
5. **Memory recall.** `bare_prompt` is snapshotted *before* recall.
   `memory.recall` does a `POST /api/v1/search/find` against OpenViking;
   any hits are prepended as a `<relevant-memories>` block. Only
   `bare_prompt` (never the memory-augmented prompt) is later persisted
   — this avoids circular pollution.
6. **Session resolution.** `store.get_or_create` returns the resident
   session or cold-builds one (`_build_session_agent`: refresh
   `file:` secrets → re-apply skill env → build model, tools, prompt,
   agent). A fresh session can be hydrated from `history`.
7. **Guards.** A prompt starting with `History:` is rejected. The
   concurrency guard (`store.acquire`) rejects a second concurrent
   request on the same session.
8. **Stream the turn.** The user message is appended to the session;
   `stream_agent_response` drives `agent.astream` and yields
   `answer` / `tool_call` / `tool_result` / `artifact` events. The
   authoritative `values` snapshot replaces `session["messages"]` so
   `tool_use`/`tool_result` pairs stay balanced.
9. **Crash handling.** A tool-use/tool-result mismatch drops the
   session entirely; any other exception rolls `session["messages"]`
   back to `pre_crash_len` and clears `seen_ids`. Either way an
   `answer` event with the error text is emitted — the turn is *not*
   committed to memory.
10. **Memory persist.** On a successful turn with a non-empty answer
    and a `USER_OID`, the bare prompt and the answer are appended to the
    OpenViking session (lazily opened); a `commit` fires once
    `pending_chars >= 16000` (commit triggers OpenViking memory
    extraction).
11. **Finish.** A `timing` event is emitted if `emit_timing` was set,
    then a terminal `done` event carrying `session_id` and the full
    `content`. `store.release` runs in a `finally`.

## The entrypoint event stream

Every event is a JSON dict with a `type` field, framed as one SSE
`data:` line by the SDK:

| `type` | Fields | Emitted when |
|---|---|---|
| `status` | `content` | Once, at turn start (`"processing"`). |
| `answer` | `content` | Per LLM output token chunk; also once on a crash with the error text. |
| `tool_call` | `name`, `args`, `id` | The agent invokes a tool. |
| `tool_result` | `name`, `content`, `id` | A tool returns (content truncated to 500 chars). |
| `artifact` | `path`, `filename` | An `ARTIFACT: <artifact_root>/...` marker appears in agent output. |
| `timing` | `marks` | Only if `emit_timing` was set in the request. |
| `done` | `session_id`, `content` | Terminal event — the full final answer. |

Aux-task responses (`aux_stream`) emit only a single `answer` followed
by `done` (with `session_id: null`).

## Sessions, concurrency, and hot-reload

`SessionStore` is an in-memory map; one process owns it. A `Session`
holds the LangChain `messages` list, a `seen_ids` set (event
de-duplication), the per-session `agent`, and the OpenViking session
bookkeeping (`ov_session_id`, `pending_chars`).

- **Per-session agent.** Each new session cold-builds its own
  `deepagents` graph, so skills are re-read from disk per conversation
  — hot-reload without a pod restart.
- **Live secret rotation.** `_build_session_agent` calls
  `refresh_secrets`, which re-reads `file:` refs from disk. A rotated
  K8s Secret (CSI Secrets Store driver) is picked up on the next new
  conversation. `env:` secrets keep their boot-time snapshot.
- **Concurrency guard.** `acquire` / `release` ensure one in-flight
  request per session; a second concurrent request gets an immediate
  empty `done`.

## LLM wire path — Bifrost

All LLM traffic goes through **Bifrost**, the platform LLM proxy.
`model.py` builds a `langchain_openai.ChatOpenAI` pointed at
`cfg.model.api_base` (the `BIFROST_BASE_URL` env ref, e.g.
`https://.../openai/v1`) with `use_responses_api=True` (Bifrost's
OpenAI Responses API path). The OpenAI-compatible route is used
deliberately — it sidesteps an Anthropic-path bug that would strip
assistant `tool_use` blocks in multi-tool turns. The `bedrock/...`
prefix in `model_name` is Bifrost's model selector, not a direct
Bedrock call.

## OpenViking memory

`memory.py`'s `MemoryClient` talks to OpenViking's REST API directly
with `httpx` (the official `openviking` SDK is AGPL-3.0 and is
deliberately not a dependency). It is a **soft dependency**: with no
`OPENVIKING_URL` the client is a disabled no-op, and every method
fails soft (logs and returns an empty result) on any HTTP/timeout
error — the agent always answers regardless of OpenViking's state.

- **Recall** — `POST /api/v1/search/find` against the
  `viking://user/memories/` URI before the turn.
- **Persist** — the session pipeline: `POST /api/v1/sessions` →
  `/messages` (per turn) → `/commit` (once buffered chars cross the
  threshold). Commit triggers OpenViking's memory extraction.
- **Scoping** — every call carries `X-OpenViking-Account` (the agent)
  and `X-OpenViking-User` (the end-user `USER_OID`).
- Only the **bare prompt** is persisted; crashed or empty turns are
  never committed.
