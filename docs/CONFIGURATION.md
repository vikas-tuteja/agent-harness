# Configuration

The full configuration surface of the deepagents harness: the
environment variables it reads, the `deepagents.toml` schema, and the
secret-ref scheme that ties the two together.

For how config flows through the process see
[`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## Two layers

Configuration is a two-layer merge resolved once at boot:

1. **Baked defaults** — `/app/deepagents.toml` and `/app/AGENTS.md`,
   copied into the image at build time. Every per-agent field in the
   TOML is a `env:NAME` / `file:/path` ref, not a literal.
2. **Runtime injection** — the operator sets environment variables and
   mounts the agent's `{agent}-config` ConfigMap. `deepagents.toml`'s
   `env:` refs resolve those env vars; `SYSTEM_PROMPT_REF` overrides the
   baked prompt.

`config.load_config()` reads the TOML named by `AGENTSE_DEEPAGENT_CONFIG`
(default `/app/deepagents.toml`), resolves every ref, validates against
the Pydantic `Config` model, and copies skill env vars into
`os.environ`. A missing required ref or an unreadable `file:` ref is a
**hard failure** — the pod fails to start.

## The secret-ref scheme

Any string value in `deepagents.toml` may use one of three forms,
resolved by `secrets.py`:

| Form | Resolved as | Rotation |
|---|---|---|
| `env:NAME` | `os.environ["NAME"]` at load time. Errors hard if unset. | Pod restart. |
| `file:/abs/path` | File contents, trailing whitespace stripped. Read at boot **and** re-read per session. | Live — picked up on the next new conversation (CSI Secrets Store pattern). |
| anything else | Taken as a literal value. | n/a |

`file:` refs are recorded in `Config._deferred`; `refresh_secrets`
re-reads them at each session cold-build so a rotated K8s Secret flows
through without a pod restart. An empty secret file is an error.

## Environment variables

### Consumed by the harness

| Variable | Required | Read by | Description |
|---|---|---|---|
| `AGENT_NAME` | **yes** | `deepagents.toml` `env:` ref (`agent.name`); also `memory.build_memory_client` | Agent identifier. Also used as the OpenViking `X-OpenViking-Account`. |
| `BIFROST_BASE_URL` | **yes** | `deepagents.toml` `env:` ref (`model.api_base`) | Bifrost (LLM-proxy) base URL, e.g. `https://.../openai/v1`. |
| `BIFROST_API_KEY` | **yes** | `deepagents.toml` `env:` ref (`model.api_key_ref`) | Bifrost API key. |
| `AGENTSE_DEEPAGENT_CONFIG` | no | `config.load_config` | Config file path. Default `/app/deepagents.toml` (set as `ENV` in the Dockerfile). |
| `SYSTEM_PROMPT_REF` | no | `prompt.py` | Path to a mounted system-prompt file. When set and readable it overrides the baked `AGENTS.md`; unreadable ⇒ logged warning + fallback. |
| `USER_OID` | no | `entrypoint.py` | End-user OID. Required (non-empty) for OpenViking recall and persist to fire. |
| `OPENVIKING_URL` | no | `memory.build_memory_client` | OpenViking base URL. **Unset ⇒ memory is a disabled no-op.** |
| `OPENVIKING_API_KEY` | no | `memory.build_memory_client` | OpenViking API key, sent as the `X-API-Key` header. |
| `LOG_LEVEL` | no | `logging_config.py` | structlog level. Default `INFO`. |
| `LOG_FORMAT` | no | `logging_config.py` | `json` (default, in-cluster) or `console` (local dev). |
| `DEEPAGENT_DEBUG_WIRE` | no | `streaming.py` (`ToolTracer`) | `1` dumps the wire-format message list for debugging LLM 400s. |
| `DOCKER_CONTAINER` | no | `BedrockAgentCoreApp` SDK | Set to `1` in the Dockerfile so the SDK binds `0.0.0.0` (it also auto-detects via `/.dockerenv`). |

`LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S` is **set** (not read) by
`model.py` from `model.stream_chunk_timeout_s`.

### Injected by the operator — not consumed by the harness

The operator may inject these into the pod environment; the harness
code does not read them. They are listed so platform engineers know
they are available.

| Variable | Notes |
|---|---|
| `AGENT_TEAM` | Team label for routing / metrics. Present in `.env.example`; not read by harness code. |
| `AGENT_NAMESPACE` | Kubernetes namespace. Not in `.env.example`; not read by harness code. |
| `SKILLS_CONFIG_REF` | Path to a mounted skills config file. Reserved. |

### Skill-secret env vars

Skills run as shell subprocesses under `LocalShellBackend`. Because
`[agent.backend] inherit_env = true`, the subprocess inherits the
worker pod's full environment. The operator can therefore inject any
skill-secret env var into the pod (e.g. `GITHUB_TOKEN`, `JIRA_API_KEY`)
and the skill sees it **with no harness change** — this is the C13
mechanism.

For env vars the *use-case TOML* declares, the harness also copies
`[skills.env]` and `[skills.secrets]` into `os.environ` at boot and at
each session build (`skills_env.apply_skill_env`). See
[the `[skills]` section](#skills--skillsenv--skillssecrets) below.

## `deepagents.toml` schema

`schema_version` must be `"2"`. The repo ships a base `deepagents.toml`
with empty skill tables; use-case repos provide their own. Sections:

### `[agent]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `name` | string | — | Required. Base TOML uses `env:AGENT_NAME`. |
| `prompt_file` | string | — | Required. Baked fallback prompt path (`./AGENTS.md`). `SYSTEM_PROMPT_REF` overrides at runtime. |
| `persona` | string | `""` | Use-case persona; fills `{PERSONA_BLOCK}` in the prompt. Empty ⇒ a neutral default persona. |

### `[agent.backend]` — `LocalShellBackend`

| Key | Type | Default | Notes |
|---|---|---|---|
| `virtual_mode` | bool | `false` | `true` routes filesystem writes to the agent's virtual FS; breaks skills that shell out to real tools. |
| `inherit_env` | bool | `true` | `true` forwards the container env to skill subprocesses (the C13 skill-secret mechanism). `false` gives children a clean env. |

### `[model]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `api_base` | string | — | Required. Bifrost base URL. Base TOML: `env:BIFROST_BASE_URL`. |
| `api_key_ref` | string | — | Required. Must be an `env:` / `file:` ref (resolved into `resolved_api_key`). Base TOML: `env:BIFROST_API_KEY`. |
| `model_name` | string | — | Required. Bifrost model selector, e.g. `bedrock/global.anthropic.claude-opus-4-7`. Overridable per request via the `model` envelope field. |
| `stream_chunk_timeout_s` | float | `0` | Inter-chunk stream timeout. `0` (or less) disables it. |
| `temperature` / `max_tokens` / `top_p` | optional | unset | Sampling knobs. Omitted ⇒ provider defaults; only passed when explicitly set. |
| `custom_headers` | table | `{}` | Extra HTTP headers on every LLM call. |
| `aux_model_name` / `aux_api_base` / `aux_api_key_ref` | string | `""` | Optional cheap aux model for `title_generation` / `tags_generation`. Each empty field falls back to its main-model equivalent. |

`resolved_api_key` / `aux_resolved_api_key` are populated by the loader
from the `*_ref` fields — do not set them by hand.

### `[paths]`

All eight keys are required strings. The base TOML values:

| Key | Base value | Notes |
|---|---|---|
| `home` | `/work` | Agent home; the per-user S3 Files subPath. |
| `uploads` | `/work/uploads` | Inline uploads land here (read inputs). |
| `outputs` | `/work/outputs` | User-visible deliverables. |
| `tool_results` | `/work/tool_results` | Internal tool scratch — never user-visible. |
| `artifact_root` | `/work` | Root for `ARTIFACT:` markers — scoped by the `artifact` event regex. |
| `skills_shared` | `/skills` | Shared skills mount (read-only). |
| `skills_agent` | `/skills` | Agent-specific skills (read-only). On-platform this is the same `/skills` mount, so `agent.py` deduplicates the roots. |
| `skills_scratchpad` | `/work/skills-scratchpad` | Read-write; skills the agent authors on the fly. Listed last so shared/agent skills win name collisions. |

### `[server]`

| Key | Default | Notes |
|---|---|---|
| `host` / `port` | `0.0.0.0` / `8080` | **Ignored at runtime** — `BedrockAgentCoreApp` hard-codes the listen socket. Kept for schema compatibility. |
| `aux_tasks` | `["title_generation", "tags_generation"]` | Load-bearing — the allow-list of `task` values routed to the aux model. |

### `[packages.system]` / `[packages.npm]` / `[packages.python]`

Each has an `extra` list (default `[]`). System package names are
validated against `[A-Za-z0-9.+-]`; Python entries must be valid PEP 508
requirement specifiers. These declare extra packages a use-case image
needs; the base image's lists are empty.

### `[[tools]]`

An array of tables, each `{ name, kwargs }`. `name` must be a key in
`tools.REGISTRY` (currently only `web_search`) — an unknown name raises
`UnknownToolError` at session build. The base TOML registers
`web_search`.

### `[skills.env]` / `[skills.secrets]`

Skill-facing environment variables, copied into `os.environ` at boot
and per session so `LocalShellBackend(inherit_env=true)` forwards them
to skill subprocesses.

- **`[skills.env]`** — literal, non-secret values (URLs, project keys,
  feature flags).
- **`[skills.secrets]`** — every value **must** use an `env:NAME` or
  `file:/path` ref. A literal here is rejected at load time so an author
  cannot accidentally hardcode a credential. `file:` refs live-rotate
  per session.

Keys in both tables must be valid POSIX env names
(`[A-Za-z_][A-Za-z0-9_]*`). The base TOML leaves both tables empty;
each use-case TOML fills in what its skills need.

## OpenViking memory configuration

Memory is a soft dependency, gated on `OPENVIKING_URL`:

- **Unset** — `MemoryClient` is a disabled no-op; recall returns `""`,
  persist does nothing. The agent is unaffected.
- **Set** — recall runs before each turn; turns are buffered into an
  OpenViking session and committed once `pending_chars >= 16000`.

The operator injects `OPENVIKING_URL` / `OPENVIKING_API_KEY` only when
the `Agent` CRD carries `spec.memory.enabled` (companion logic in
`agentse-core-services`). Recall and persist additionally require a
non-empty `USER_OID`.

Tunables are constants in `memory.py` (not configurable via TOML/env):
recall limit `6`, score threshold `0.1`, HTTP timeout `10s`, commit
threshold `16000` chars (the last lives in `entrypoint.py`).

## Local development

`.env.example` is the local-dev contract. Copy it to `.env` and fill in
the Bifrost values; `config.load_config` calls `load_dotenv()` so `.env`
is picked up automatically:

```dotenv
AGENT_NAME=local-dev-agent
AGENT_TEAM=local
BIFROST_BASE_URL=https://llmproxy.example.com/openai/v1
BIFROST_API_KEY=replace-me
# Optional:
# SYSTEM_PROMPT_REF=/path/to/system-prompt.md
# LOG_FORMAT=console
```
