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

## Valves

| Valve | Default | Notes |
|---|---|---|
| `AGENT_RUNTIME_ARN` | sandbox runtime ARN | Override for staging/prod runtimes |
| `AWS_REGION` | `eu-central-1` | |
| `AWS_ACCESS_KEY_ID` | `""` | STS access key — paste from your shell |
| `AWS_SECRET_ACCESS_KEY` | `""` | STS secret — paste from your shell |
| `AWS_SESSION_TOKEN` | `""` | STS session token — paste from your shell |
| `MODEL_NAME` | `bedrock/global.anthropic.claude-opus-4-7` | Forwarded to agent payload as `model` field |
| `DRAFTING_GRACE_MS` | `750` | Delay before "Drafting…" pill after a tool round-trip |
| `EMIT_TIMING_EVENTS` | `false` | Set true to ask the agent for ttfb/total timing pills |

## Behaviour parity with the local function

Identical streaming UX:
- Pill states: Connecting → Thinking → tool labels → Drafting → cleared
- Tool chips via `<details type="tool_calls">` markup
- `ARTIFACT:` lines suppressed; explicit `[file: …]` markers for `artifact` events
- Inline base64 file uploads via `payload['files']`
- Conversation history forwarded via `payload['history']`
- `__task__` aux signal forwarded via `payload['task']` (takes precedence over `session_id`)
- OpenWebUI `chat_id` becomes the AgentCore `runtimeSessionId` (chat_ids longer than 33 chars pass through; shorter ones are deterministically padded)

## Limitations

- STS tokens are static valves; expired tokens produce `ExpiredToken`
  errors. Repaste from your shell session.
- Boto3 streaming runs on a worker thread; this is fine for a single
  chat at a time. If many concurrent OpenWebUI users hit the function
  the thread pool may saturate — switch to an async sigv4 path then.
- Files appear in `s3://agentse-harness-storage/work/<chat-id>/uploads/...`
  thanks to the shared per-session paths logic in the agent harness; no
  special UI hookup required.
- The function's `Pipe` class caches one boto3 client per (region, key,
  secret, token) tuple. Updating valves transparently rebuilds the client.

## Verifying it works

After uploading and pasting fresh STS tokens, in a new OpenWebUI chat:
- Select model `Deep Agent (AgentCore) (Opus 4.7)` from the picker.
- Ask: "say hello and tell me your agent name".
- Expected: streaming token-by-token answer mentioning
  `agentse_deepagents_sandbox`. No 502 / timeout errors.
