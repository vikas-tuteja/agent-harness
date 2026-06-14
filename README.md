# agentse-deepagents-harness

Shared, operator-configurable worker-pod image for every
`harness: deepagents` agent on the AgentSE platform.

One image is built, tagged, and promoted per release. Per-agent
configuration is injected at runtime via environment variables and a
mounted ConfigMap — no per-agent image rebuilds.

---

## What it is

This repo produces the **D17 AgentCore-contract worker-pod image**: a
Python service built on the `bedrock-agentcore` SDK that exposes the
AWS Bedrock AgentCore Runtime HTTP interface. The AgentSE operator
deploys it as a `Deployment` for every agent whose `Agent` CRD carries
`harness: deepagents`.

The image bakes:

- `src/agentse_deepagent/` — the harness package (config loading, the
  AgentCore entrypoint, session management, the deepagents graph,
  streaming, tools, skill env, uploads, OpenViking memory, timing).
- `deepagents.toml` — the default config; all per-agent fields use
  `env:NAME` / `file:/path` refs resolved at boot.
- `AGENTS.md` — the fallback system prompt (overridable at runtime via
  `SYSTEM_PROMPT_REF`).

The agent loop itself is the [`deepagents`](https://pypi.org/project/deepagents/)
graph. LLM calls route through **Bifrost** (the platform LLM proxy)
over its OpenAI-compatible `/openai/v1` endpoint — see
[`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).

## HTTP contract

The container listens on **port 8080**, bound to `0.0.0.0` by the
`BedrockAgentCoreApp` SDK inside Docker. There is **no** OpenAI
`/v1/chat/completions` surface — the harness speaks the AgentCore
contract only.

| Endpoint | Method | Description |
|---|---|---|
| `/invocations` | POST | Main entrypoint. JSON body in, SSE stream out. |
| `/ping` | GET | Health check. Auto-served by the SDK; consumed directly by the kubelet liveness/readiness probe. |

### `/invocations` request envelope (JSON)

| Field | Type | Notes |
|---|---|---|
| `prompt` | string | User message (also accepted as `content`). |
| `session_id` | string | Optional. Omit to start a new session; the SDK's `BedrockAgentCoreContext` session id is used as a fallback. |
| `history` | list | Optional prior turns (`{role, content}`) for cold hydration of a fresh session. |
| `files` | list | Optional inline file uploads (`{name, content_b64}`). |
| `model` | string | Optional per-request model override. |
| `task` | string | Optional aux task (`title_generation`, `tags_generation`) — bypasses the agent loop. |
| `emit_timing` | bool | Optional. Include a `timing` event in the stream. |

The response stream emits newline-delimited JSON events with a `type`
field: `status`, `answer`, `tool_call`, `tool_result`, `artifact`,
`timing`, `done`.

Full contract + consumer map: platform doc
`agentse-deepagents-harness-contract.md` (cross-repo, not in this repo).
A request-flow walkthrough lives in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## How configuration arrives

Config is a two-layer merge:

1. **Baked defaults** (`/app/deepagents.toml` + `/app/AGENTS.md`) — copied
   into the image at build time. Per-agent fields use `env:NAME` /
   `file:/path` refs.
2. **Runtime injection** — the operator sets the env vars listed below,
   mounts the agent's `{agent}-config` ConfigMap, and points
   `AGENTSE_DEEPAGENT_CONFIG` (default `/app/deepagents.toml`) at it.
   `SYSTEM_PROMPT_REF` overrides the baked `AGENTS.md`.

The full env-var / config surface is documented in
[`docs/CONFIGURATION.md`](docs/CONFIGURATION.md). The essentials:

| Variable | Required | Description |
|---|---|---|
| `AGENT_NAME` | **yes** | Agent identifier; `env:` ref for `agent.name`. |
| `BIFROST_BASE_URL` | **yes** | LLM-proxy base URL; `env:` ref for `model.api_base`. |
| `BIFROST_API_KEY` | **yes** | LLM-proxy API key; `env:` ref for `model.api_key_ref`. |
| `OPENVIKING_URL` | no | OpenViking base URL. Unset ⇒ memory is a disabled no-op. |
| `OPENVIKING_API_KEY` | no | OpenViking API key (sent as `X-API-Key`). |
| `USER_OID` | no | End-user OID; required for memory recall/persist to fire. |
| `SYSTEM_PROMPT_REF` | no | Path to a mounted system-prompt file; overrides `AGENTS.md`. |
| `LOG_LEVEL` / `LOG_FORMAT` | no | `INFO` / `json` by default; `LOG_FORMAT=console` for local dev. |
| `AGENTSE_DEEPAGENT_CONFIG` | no | Config file path (default `/app/deepagents.toml`). |

The three required vars are resolved as `env:` refs inside
`deepagents.toml`; if any is unset the config loader raises and the pod
fails to start. `OPENVIKING_*` is a soft dependency — the operator
injects it only when the `Agent` CRD has `spec.memory.enabled`.

## Local development

**Prerequisites:** Python 3.13+, `uv`.

```bash
# 1. Install dependencies
uv sync --extra dev

# 2. Configure env
cp .env.example .env
# Edit .env — fill in BIFROST_BASE_URL and BIFROST_API_KEY

# 3. Run tests
uv run pytest -q

# 4. Lint
uv run ruff check src tests

# 5. Build the image
docker build -t agentse-deepagents:dev .

# 6. Run locally
docker run --rm -p 8080:8080 \
  --env-file .env \
  agentse-deepagents:dev

# 7. Smoke test
curl http://localhost:8080/ping
```

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — module map, the
  AgentCore HTTP contract, the entrypoint event stream, and how a
  request flows through the harness.
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — the full env-var /
  `deepagents.toml` config surface, including Bifrost, OpenViking, and
  skill-secret env vars.
- **Platform contract + consumer map:**
  `agentse-deepagents-harness-contract.md` — cross-repo platform doc,
  not in this repo.
- **Phase H1 promotion plan:**
  [`docs/plans/2026-05-21-phase-h1-deepagents-harness-promotion.md`](docs/plans/2026-05-21-phase-h1-deepagents-harness-promotion.md)
- **Live progress log:** [`PROGRESS.md`](PROGRESS.md)
- **Agent operating manual / baked system prompt:** [`AGENTS.md`](AGENTS.md)
