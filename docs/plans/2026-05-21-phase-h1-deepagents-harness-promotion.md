# Phase H1 — DeepAgents Harness Promotion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Promote the working local prototype `.local_development/agentse-deepagent-base/` into the empty `agentse-deepagents-harness` GitLab repo as **the shared, operator-configurable, versioned worker-pod image** for every `harness: deepagents` agent on the AgentSE platform.

**Architecture:** One Docker image, built and tagged from this repo, pushed to ECR `agentse-deepagents`. Every agent's per-session worker pod runs this same image. Per-agent identity and config arrive at runtime via operator-injected **env vars** + the operator-mounted **`{agent}-config` ConfigMap** — never baked per-image. The image speaks the D17 AgentCore contract (`POST /invocations` + `GET /ping`, :8080). Tagging this repo cuts a new image version; agents adopt versions via the operator's `config.deepagentsImage` (H7 auto-bump).

**Tech Stack:** Python 3.13, `bedrock-agentcore` SDK (`BedrockAgentCoreApp`), `deepagents` library, `langchain-openai` → Bifrost, `pydantic` v2, `uv` for deps, `structlog` for logging, `pytest` + `pytest-asyncio`, GitLab CI → ECR.

---

## Scope Decision

**H1 = selective promotion + the config-model rework that makes the image operator-configurable.**

The user's directive: *"THIS PROTOTYPE with our modifications becomes the SHARED IMAGE — a base image for the per-pod projects, configured for the operator. Something we can update, tag, and let agent users upgrade."* A purely mechanical promotion is therefore **insufficient** — an image that loads a baked per-image `deepagents.toml` cannot serve N agents. So H1 includes the config-model rework. H1 does **not** include the deeper integration tasks, which remain separate Phase-H tasks:

| In H1 | Deferred |
|-------|----------|
| Selective copy into the repo; drop non-promotable cruft | The `/skills/<name>/<version>/` subPath loader logic → **H2** |
| `print()` → `structlog`; drop back-compat shims & vestigial code | OpenViking memory client → **H3** |
| Config rework: `[blueprint]` removed, paths re-pointed, per-agent values become operator-env refs | Bifrost operator-env wiring + SSE streaming hardening → **H4/H5** |
| Hardened `Dockerfile` (:8080, non-root); GitLab CI; repo docs | OTLP instrumentation → **H6** |
| Green `uv build` + `pytest` | Core-services cutover (port, route, retire stub) → **H8** |

The config rework is small in code terms: the prototype's existing `env:`/`file:` ref scheme (`secrets.py`) **already provides operator-configurability** — it just needs to be pointed at the operator's env contract instead of a baked TOML.

---

## Ready vs Not-Ready Assessment

A careful comparison of the prototype against the D17 contract ([`agentse-deepagents-harness-contract.md`](../agentse-deepagents-harness-contract.md)) and decision D17.

### READY — promote with little or no change

| Module | Why it's ready |
|--------|----------------|
| `__main__.py` | Already boots `BedrockAgentCoreApp`, `/invocations` + `/ping`, :8080 — exact D17 match. Only the `print()` banner changes. |
| `entrypoint.py` | Handler parses the D17 envelope (`prompt`/`history`/`task`/`model`/`files`/`emit_timing`) and emits the exact §1.2 event types (`status`/`answer`/`tool_call`/`tool_result`/`timing`/`done`). Only `print()` → `structlog`. |
| `streaming.py` | DeepAgents-event → SSE translation, including `artifact` events. Core logic ready; `ToolTracer` + `print()` lines become `structlog`. |
| `aux_chat.py` | Title/tag generation via the aux model — matches the envelope `task` field. Only `print()` → `structlog`. |
| `secrets.py` | `env:`/`file:` ref resolution + per-session live rotation. Genuinely good — this **is** the operator-configurability mechanism. No change. |
| `model.py` | `ChatOpenAI` → Bifrost (Bifrost is OpenAI-compatible — correct). No change in H1. |
| `tools.py` | Static built-in tool registry. No change. |
| `uploads.py` | Inline base64 file ingestion. No change (path value updates via config). |
| `timing.py` | Pure timing helper. No change. |
| `skills_env.py` | Copies skill env into `os.environ`. No change. |
| Harness `tests/` | `test_invocations`, `test_config`, `test_secrets`, `test_sessions`, `test_streaming`, `test_model`, `test_skills_env`, `test_aux_chat`, `test_prompt`, `test_timing`, `test_tools` — promote (some need config-rework edits). |

### NOT READY — must change in H1

| Item | Problem | H1 action |
|------|---------|-----------|
| `deepagents.toml` `[blueprint]` | `base_image`/`base_digest` encode a "base + per-use-case image" model that does not exist on the platform — there is one shared image. | Drop the section + `BlueprintCfg`. |
| `deepagents.toml` `[agent].name` | Baked per-image; a shared image serves N agents. | `name = "env:AGENT_NAME"` — resolved from operator env. |
| `deepagents.toml` `[paths]` | `/home/user/...`, `/app/skills-shared` are prototype-local. | Re-point: `/work` (per-user S3 Files subPath), `/skills` (operator skills mount). |
| `[model].api_base` env name | Prototype reads `BIFROST_API_BASE`; no agreed operator contract. | Define the harness env contract: `BIFROST_BASE_URL` + `BIFROST_API_KEY` (see "Env contract" below). |
| System prompt | `AGENTS.md` is baked; the platform's prompt is per-agent (operator-mounted `{agent}-config` ConfigMap, env `SYSTEM_PROMPT_REF`). | Baked `AGENTS.md` becomes the **fallback**; `SYSTEM_PROMPT_REF`, when set + readable, overrides. |
| Logging | Every module uses `print()`; core-services uses `structlog`. | Add `logging_config.py`; convert `__main__`, `entrypoint`, `streaming`, `aux_chat`. |
| `config.py` back-compat shims | `_resolve_env`, `_resolve_env_recursive`, `ENV_REF` — "retained for callers that imported it". A fresh repo has no such callers. | Remove (after grep-confirming tests don't use them). |
| Non-promotable cruft | `skills-shared/` (~25k lines), `skills-agent/`, `skills-scratchpad/`, `outputs/`, `uploads/`, `tool_results/`, `dist/`, `deploy/`, `openwebui/`, `scripts/`, `Dockerfile.usecase`, `docker-compose.yml`, `docs/superpowers/`, `__pycache__/`. | Do **not** copy. The `openwebui/` pipe is reference material for the H8/§3.1 pipe merge — it lives in `agentse-core-services`, not here. |
| Prototype-only tests | `test_deploy_manifests`, `test_render_dockerfile`, `test_openwebui_build/pipe/paths/tool_chip`. | Do not copy. |

### NOT in H1 (correctly absent — deferred)

- **OpenViking memory client** — the prototype has none. → H3.
- **`/skills/<name>/<version>/` subPath loader** — `agent.py` passes 3 flat roots to `create_deep_agent(skills=...)`. H1 only re-points the path *values*; the real per-skill subPath discovery is H2.
- **OTLP** — deferred to H6.
- **Bifrost virtual-key wiring** in the operator — H1 defines the env names the harness *expects*; the operator change to *emit* them is core-services work (see "Downstream Dependencies").

---

## Env Contract (harness ↔ operator)

H1 fixes the env vars the shared image consumes. Source of truth for what the operator emits today: `agentse-core-services/operator/.../builders.py::build_worker_pod_spec`.

| Env var | Source | Status |
|---------|--------|--------|
| `AGENT_NAME`, `AGENT_TEAM`, `AGENT_NAMESPACE` | operator (today) | ✅ emitted |
| `AWS_REGION`, `BUCKET`, `ROOT_PREFIX` | operator (today) | ✅ emitted |
| `SYSTEM_PROMPT_REF` | operator (today, conditional) | ✅ emitted — path to the mounted system prompt |
| `SKILLS_CONFIG_REF` | operator (today, conditional) | ✅ emitted — consumed in H2 |
| `SESSION_ID`, `USER_OID`, `CHAT_ID` | Session Manager, per spawn | ✅ SM-injected |
| `BIFROST_BASE_URL`, `BIFROST_API_KEY` | operator | ❌ **not emitted yet** — downstream dep (H4 / core-services) |
| `OPENVIKING_URL`, `OPENVIKING_API_KEY` | operator | ❌ not emitted yet — H3 |
| `AGENTSE_DEEPAGENT_CONFIG` | image default / operator override | path to `deepagents.toml` (default `/app/deepagents.toml`) |

H1's `deepagents.toml` references `BIFROST_BASE_URL` / `BIFROST_API_KEY` via `env:` refs. In-cluster they fail-fast at boot until the operator wiring lands — correct behaviour (a worker with no LLM credentials is non-functional). Local dev supplies them via `.env` (`load_dotenv()` already runs in `config.load_config`).

---

## Target Repo Structure

```
agentse-deepagents-harness/
├── README.md                    # rewritten — what the image is, how it's used
├── PROGRESS.md                   # new — per-task narrative (Phase H)
├── pyproject.toml                # promoted, edited
├── uv.lock                       # promoted, re-locked
├── Dockerfile                    # promoted, hardened
├── .gitlab-ci.yml                # new — lint + test + build + push ECR
├── .gitignore                    # new
├── .env.example                  # new — local-dev env contract
├── deepagents.toml               # promoted, reworked — baked DEFAULT (env-ref'd)
├── AGENTS.md                     # promoted — baked DEFAULT system prompt (fallback)
├── src/agentse_deepagent/
│   ├── __init__.py               # promoted
│   ├── __main__.py               # promoted, structlog
│   ├── logging_config.py         # NEW — structlog setup (mirror core-services)
│   ├── config.py                 # promoted, reworked (drop BlueprintCfg + shims)
│   ├── secrets.py                # promoted as-is
│   ├── entrypoint.py             # promoted, structlog
│   ├── sessions.py               # promoted as-is (+ store.has() tidy)
│   ├── streaming.py              # promoted, structlog
│   ├── agent.py                  # promoted as-is
│   ├── model.py                  # promoted as-is
│   ├── tools.py                  # promoted as-is
│   ├── prompt.py                 # promoted, reworked (SYSTEM_PROMPT_REF override)
│   ├── aux_chat.py               # promoted, structlog
│   ├── uploads.py                # promoted as-is
│   ├── skills_env.py             # promoted as-is
│   └── timing.py                 # promoted as-is
├── tests/
│   ├── __init__.py
│   ├── conftest.py               # NEW if needed (env fixtures)
│   ├── fixtures/prompts.yml      # promoted
│   └── test_*.py                 # 11 harness test files promoted
└── docs/plans/
    └── 2026-05-21-phase-h1-deepagents-harness-promotion.md   # this plan, copied in
```

---

## Task 1: Branch + repo skeleton

**Files:**
- Create: `agentse-deepagents-harness/.gitignore`
- Create: `agentse-deepagents-harness/PROGRESS.md`

- [ ] **Step 1: Clone fresh and branch**

```bash
cd "c:/Users/z004w4kk/OneDrive - Siemens Energy/Documentos/AgentSE/agentse-deepagents-harness"
git checkout main
git pull
git checkout -b task/h1-scaffolding
```

- [ ] **Step 2: Write `.gitignore`**

```gitignore
__pycache__/
*.py[cod]
.venv/
.env
*.egg-info/
dist/
build/
.pytest_cache/
.ruff_cache/
.mypy_cache/
# runtime scratch dirs created by the image at boot
/home/
uploads/
outputs/
tool_results/
skills-scratchpad/
```

- [ ] **Step 3: Write `PROGRESS.md`**

```markdown
# agentse-deepagents-harness — PROGRESS

Per-task narrative against `docs/agentse-completion-plan.md` Phase H.
See also `docs/agentse-deepagents-harness-contract.md`.

## Phase H

### H1 — Promote the prototype + repo scaffolding (in progress, 2026-05-21)
Promoting `.local_development/agentse-deepagent-base/` into this repo as the
shared, operator-configurable worker-pod image (D17 AgentCore contract).

#### Notes / Deviations
- (none yet)
```

- [ ] **Step 4: Commit**

```bash
git add .gitignore PROGRESS.md
git commit -m "chore: scaffold repo skeleton for the deepagents harness"
```

---

## Task 2: Promote the harness package + tests (verbatim copy)

Copy only the promotable files. Do **not** copy any cruft listed in the Ready/Not-Ready assessment.

**Files:**
- Create (copy from prototype): `src/agentse_deepagent/*.py` (15 modules), `tests/` (11 test files + `__init__.py` + `fixtures/prompts.yml`), `pyproject.toml`, `uv.lock`, `Dockerfile`, `AGENTS.md`, `deepagents.toml`

- [ ] **Step 1: Copy the `src/` package**

```powershell
$src = "c:/Users/z004w4kk/OneDrive - Siemens Energy/Documentos/AgentSE/.local_development/agentse-deepagent-base"
$dst = "c:/Users/z004w4kk/OneDrive - Siemens Energy/Documentos/AgentSE/agentse-deepagents-harness"
New-Item -ItemType Directory -Force "$dst/src"
Copy-Item -Recurse "$src/src/agentse_deepagent" "$dst/src/agentse_deepagent"
Remove-Item -Recurse -Force "$dst/src/agentse_deepagent/__pycache__"
```

- [ ] **Step 2: Copy the promotable test files only**

```powershell
New-Item -ItemType Directory -Force "$dst/tests/fixtures"
Copy-Item "$src/tests/__init__.py" "$dst/tests/"
Copy-Item "$src/tests/fixtures/prompts.yml" "$dst/tests/fixtures/"
foreach ($t in @('test_invocations','test_config','test_secrets','test_sessions',
  'test_streaming','test_model','test_skills_env','test_aux_chat','test_prompt',
  'test_timing','test_tools')) { Copy-Item "$src/tests/$t.py" "$dst/tests/" }
```

Explicitly NOT copied: `test_deploy_manifests.py`, `test_render_dockerfile.py`, `test_openwebui_build.py`, `test_openwebui_pipe.py`, `test_openwebui_paths.py`, `test_openwebui_tool_chip.py`, `test_pipe_state_machine.py`.

- [ ] **Step 3: Copy root files**

```powershell
foreach ($f in @('pyproject.toml','uv.lock','Dockerfile','AGENTS.md','deepagents.toml')) {
  Copy-Item "$src/$f" "$dst/"
}
```

- [ ] **Step 4: Copy this plan into the repo**

```powershell
New-Item -ItemType Directory -Force "$dst/docs/plans"
Copy-Item "c:/Users/z004w4kk/OneDrive - Siemens Energy/Documentos/AgentSE/docs/plans/2026-05-21-phase-h1-deepagents-harness-promotion.md" "$dst/docs/plans/"
```

- [ ] **Step 5: Verify the copied tests pass as-is (baseline checkpoint)**

```bash
cd "c:/Users/z004w4kk/OneDrive - Siemens Energy/Documentos/AgentSE/agentse-deepagents-harness"
uv sync --extra dev
uv run pytest -q
```

Expected: PASS. If any copied test fails, it depends on a not-copied module — STOP and record which in `PROGRESS.md` before continuing. (Likely candidates: a test importing `openwebui` or a `scripts/` helper — if so, that test file was mis-categorised; remove it and note it.)

- [ ] **Step 6: Commit**

```bash
git add src tests pyproject.toml uv.lock Dockerfile AGENTS.md deepagents.toml docs
git commit -m "feat: promote the deepagents harness package and tests"
```

---

## Task 3: Remove back-compat shims and vestigial code

**Files:**
- Modify: `src/agentse_deepagent/config.py`
- Modify: `src/agentse_deepagent/entrypoint.py`, `src/agentse_deepagent/sessions.py` (the `store.has()` tidy)

- [ ] **Step 1: Confirm the shims are unused**

```bash
grep -rn "_resolve_env\b\|_resolve_env_recursive\|ENV_REF" src tests
```

Expected: matches only inside `config.py` definitions themselves (no test or other-module callers). If a test references one, keep that symbol and skip its removal in Step 2.

- [ ] **Step 2: Delete the shims from `config.py`**

Remove these three definitions and the now-unused `ENV_REF` constant:
- `ENV_REF = re.compile(r"^env:(\w+)$")` and its comment
- `def _resolve_env(value: str) -> str:` (the whole function)
- `def _resolve_env_recursive(node: Any) -> Any:` (the whole function)

The `re` import stays (`SYSTEM_PKG`, `ENV_NAME` still use it).

- [ ] **Step 3: Add `SessionStore.has()` and use it in `entrypoint.py`**

In `sessions.py`, add to `SessionStore`:

```python
    def has(self, session_id: str | None) -> bool:
        """True if a session with this id is already resident."""
        return bool(session_id) and session_id in self._sessions
```

In `entrypoint.py`, replace the private-attr access:

```python
    existed = store.has(sid_in)
```

- [ ] **Step 4: Run tests**

```bash
uv run pytest -q
```

Expected: PASS. If `test_config.py` exercised `_resolve_env`, update it to call `secrets.resolve_secret` instead.

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "refactor: drop back-compat config shims and private-attr access"
```

---

## Task 4: Structured logging (`print()` → `structlog`)

**Files:**
- Create: `src/agentse_deepagent/logging_config.py`
- Modify: `src/agentse_deepagent/__main__.py`, `entrypoint.py`, `streaming.py`, `aux_chat.py`
- Modify: `pyproject.toml` (add `structlog` dependency)

- [ ] **Step 1: Add the dependency**

In `pyproject.toml` `dependencies`, add `"structlog>=24.1"`.

- [ ] **Step 2: Write `logging_config.py`**

```python
"""structlog setup for the deepagents harness.

JSON in-cluster, console for local dev (LOG_FORMAT=console). Mirrors the
shape used by agentse-core-services so platform log tooling sees a
consistent schema across the operator, Session Manager, and workers.
"""
from __future__ import annotations

import logging
import os
import sys

import structlog


def configure_logging() -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    fmt = os.environ.get("LOG_FORMAT", "json").lower()
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    renderer = (
        structlog.dev.ConsoleRenderer()
        if fmt == "console"
        else structlog.processors.JSONRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelName(level)
        ),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_log_first_use=True,
    )
```

- [ ] **Step 3: Convert `__main__.py`**

Replace `_print_boot_banner`'s `print()` calls with a single structured event, and call `configure_logging()` before `load_config()`:

```python
import structlog

from .config import Config, load_config
from .entrypoint import invoke_impl
from .logging_config import configure_logging
from .sessions import SessionStore

log = structlog.get_logger(__name__)


def _log_boot(cfg: Config) -> None:
    skill_env_names = sorted(list(cfg.skills.env) + list(cfg.skills.secrets))
    log.info(
        "harness.boot",
        agent=cfg.agent.name,
        model=cfg.model.model_name,
        bifrost=cfg.model.api_base,
        skills_shared=cfg.paths.skills_shared,
        skills_agent=cfg.paths.skills_agent,
        skills_scratchpad=cfg.paths.skills_scratchpad,
        skill_env_vars=skill_env_names,
        listen="0.0.0.0:8080",
    )


configure_logging()
_cfg: Config = load_config()
_store: SessionStore = SessionStore()
_log_boot(_cfg)
```

Delete the old `_print_boot_banner` function.

- [ ] **Step 4: Convert `entrypoint.py`, `streaming.py`, `aux_chat.py`**

Pattern — at the top of each module:

```python
import structlog

log = structlog.get_logger(__name__)
```

Then replace every `print(...)` with a structured `log` call. Examples (apply the same pattern to all `print()` sites in the three files):

`entrypoint.py` — the NEW REQUEST banner becomes:

```python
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
```

`streaming.py` — the `[tool_call]` / `[tool_result]` lines become `log.debug("tool.call", ns=ns or "(root)", name=tc["name"], args=...)` etc. The `ToolTracer` callback's `print()` lines become `log.debug(...)` events (keep them at DEBUG — they are verbose wire traces).

`aux_chat.py` — the `→ AUX` / `AUX DONE` / failure lines become `log.info("aux.start", ...)`, `log.info("aux.done", ...)`, `log.warning("aux.failed", error=...)`.

- [ ] **Step 5: Re-lock and run tests**

```bash
uv lock
uv sync --extra dev
uv run pytest -q
```

Expected: PASS. Any test asserting on captured stdout (`capsys`) for a log line must be updated to assert on `structlog`'s `capture_logs` instead — fix inline.

- [ ] **Step 6: Commit**

```bash
git add src pyproject.toml uv.lock tests
git commit -m "refactor: replace print() with structured structlog logging"
```

---

## Task 5: Config rework — drop `[blueprint]`, re-point paths

**Files:**
- Modify: `src/agentse_deepagent/config.py`
- Modify: `deepagents.toml`
- Modify: `tests/test_config.py`

- [ ] **Step 1: Write the failing test**

In `tests/test_config.py`, add:

```python
def test_blueprint_section_rejected(tmp_path, monkeypatch):
    """A [blueprint] section is no longer part of the schema."""
    monkeypatch.setenv("AGENT_NAME", "x")
    monkeypatch.setenv("BIFROST_BASE_URL", "http://b")
    monkeypatch.setenv("BIFROST_API_KEY", "k")
    toml = tmp_path / "deepagents.toml"
    toml.write_text(_minimal_toml() + '\n[blueprint]\nbase_image = "x"\n')
    with pytest.raises(ConfigError):
        load_config(toml)
```

(`_minimal_toml()` — add a helper to the test module that returns a valid schema-2 TOML body without `[blueprint]`. Reuse the reworked `deepagents.toml` as the template.)

- [ ] **Step 2: Run it — expect FAIL**

```bash
uv run pytest tests/test_config.py::test_blueprint_section_rejected -v
```

Expected: FAIL (today `[blueprint]` is accepted).

- [ ] **Step 3: Remove `BlueprintCfg` from `config.py`**

- Delete the `BlueprintCfg` class.
- Remove the `blueprint: BlueprintCfg` field from `Config`. `Config` has `model_config = ConfigDict(extra="forbid")`, so an unknown `[blueprint]` table now raises `ValidationError` → re-raised as `ConfigError`.

- [ ] **Step 4: Rework `deepagents.toml` paths + drop `[blueprint]`**

Replace the `[blueprint]` and `[paths]` sections. New `[paths]`:

```toml
# Platform paths. /work is the per-user S3 Files subPath (operator+SM
# wired); /skills is the operator skills mount (per-skill subPath — H2).
[paths]
home              = "/work"
uploads           = "/work/uploads"
outputs           = "/work/outputs"
tool_results      = "/work/tool_results"
artifact_root     = "/work"
skills_shared     = "/skills"
skills_agent      = "/skills"
skills_scratchpad = "/work/skills-scratchpad"
```

(`skills_shared` / `skills_agent` both point at `/skills` for H1 — the real per-skill subPath layout is wired in H2. `skills_scratchpad` stays writable under `/work`.)

Delete the entire `[blueprint]` section.

- [ ] **Step 5: Update the Dockerfile runtime dirs**

In `Dockerfile`, the `mkdir -p` line currently creates `/home/user/...`. Change it to create the new paths:

```dockerfile
RUN mkdir -p /work/uploads /work/outputs /work/tool_results \
             /work/skills-scratchpad /skills
```

- [ ] **Step 6: Run tests**

```bash
uv run pytest tests/test_config.py -v
```

Expected: PASS, including the new test. Update any existing `test_config.py` case that constructed a `[blueprint]` table or asserted on `cfg.blueprint`.

- [ ] **Step 7: Commit**

```bash
git add src deepagents.toml Dockerfile tests
git commit -m "feat: drop [blueprint], re-point paths to /work and /skills"
```

---

## Task 6: Config rework — per-agent values become operator-env refs

**Files:**
- Modify: `deepagents.toml`
- Create: `.env.example`
- Modify: `tests/test_config.py`

- [ ] **Step 1: Write the failing test**

```python
def test_agent_name_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_NAME", "invoice-agent")
    monkeypatch.setenv("BIFROST_BASE_URL", "http://bifrost")
    monkeypatch.setenv("BIFROST_API_KEY", "secret")
    toml = tmp_path / "deepagents.toml"
    toml.write_text(_minimal_toml())   # uses env: refs for name + model
    cfg = load_config(toml)
    assert cfg.agent.name == "invoice-agent"
    assert cfg.model.api_base == "http://bifrost"
```

- [ ] **Step 2: Run it — expect FAIL**

```bash
uv run pytest tests/test_config.py::test_agent_name_from_env -v
```

Expected: FAIL until `_minimal_toml()` + the baked TOML use `env:` refs.

- [ ] **Step 3: Rework `deepagents.toml` `[agent]` and `[model]`**

```toml
[agent]
# name comes from the operator (AGENT_NAME env). prompt_file is the
# baked fallback; SYSTEM_PROMPT_REF overrides it at runtime (see prompt.py).
name        = "env:AGENT_NAME"
prompt_file = "./AGENTS.md"
persona     = ""

[model]
api_base               = "env:BIFROST_BASE_URL"
api_key_ref            = "env:BIFROST_API_KEY"
model_name             = "bedrock/global.anthropic.claude-opus-4-7"
stream_chunk_timeout_s = 0
aux_model_name  = ""
aux_api_base    = ""
aux_api_key_ref = ""
```

Remove the `[model.custom_headers]` `Authorization = "env:BIFROST_BASIC_AUTH"` block — Bifrost auth on the platform is the API key, not basic auth. (If Bifrost basic-auth turns out to still be needed, that's an H4 decision; H1 ships the API-key path.)

- [ ] **Step 4: Write `.env.example`**

```bash
# Local-dev env contract for the deepagents harness.
# In-cluster these are injected by the operator / Session Manager.
AGENT_NAME=local-dev-agent
AGENT_TEAM=local
BIFROST_BASE_URL=https://llmproxy.example.com/openai/v1
BIFROST_API_KEY=replace-me
# Optional:
# SYSTEM_PROMPT_REF=/path/to/system-prompt.md
# LOG_FORMAT=console
```

- [ ] **Step 5: Run tests**

```bash
uv run pytest tests/test_config.py -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add deepagents.toml .env.example tests
git commit -m "feat: resolve per-agent config from operator-injected env"
```

---

## Task 7: System prompt — operator-mounted override

**Files:**
- Modify: `src/agentse_deepagent/prompt.py`
- Modify: `tests/test_prompt.py`

- [ ] **Step 1: Write the failing test**

```python
def test_system_prompt_ref_overrides_baked(tmp_path, monkeypatch, minimal_cfg):
    mounted = tmp_path / "system-prompt.md"
    mounted.write_text("MOUNTED PROMPT {PERSONA_BLOCK}", encoding="utf-8")
    monkeypatch.setenv("SYSTEM_PROMPT_REF", str(mounted))
    rendered = load_prompt(minimal_cfg)
    assert rendered.startswith("MOUNTED PROMPT")


def test_system_prompt_falls_back_to_baked(monkeypatch, minimal_cfg):
    monkeypatch.delenv("SYSTEM_PROMPT_REF", raising=False)
    rendered = load_prompt(minimal_cfg)   # minimal_cfg.agent.prompt_file = ./AGENTS.md
    assert rendered  # baked AGENTS.md content rendered
```

(`minimal_cfg` — add a fixture in `conftest.py` returning a valid `Config` with `agent.prompt_file` pointing at the repo's `AGENTS.md`.)

- [ ] **Step 2: Run — expect FAIL**

```bash
uv run pytest tests/test_prompt.py -k system_prompt -v
```

Expected: FAIL (`load_prompt` ignores `SYSTEM_PROMPT_REF`).

- [ ] **Step 3: Implement the override in `prompt.py`**

```python
import os

def _resolve_prompt_path(cfg: Config) -> Path:
    """The operator mounts the per-agent system prompt and points
    SYSTEM_PROMPT_REF at it. When set and readable it wins; otherwise
    fall back to the image-baked default (cfg.agent.prompt_file)."""
    ref = os.environ.get("SYSTEM_PROMPT_REF", "").strip()
    if ref:
        candidate = Path(ref)
        if candidate.is_file():
            return candidate
        log.warning("prompt.ref_unreadable", ref=ref, falling_back_to=cfg.agent.prompt_file)
    return Path(cfg.agent.prompt_file)
```

In `load_prompt`, replace `Path(cfg.agent.prompt_file).read_text(...)` with `_resolve_prompt_path(cfg).read_text(...)`. Add `import structlog` + `log = structlog.get_logger(__name__)` at module top.

- [ ] **Step 4: Run tests**

```bash
uv run pytest tests/test_prompt.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: let SYSTEM_PROMPT_REF override the baked system prompt"
```

---

## Task 8: Harden the Dockerfile

**Files:**
- Modify: `Dockerfile`

- [ ] **Step 1: Pin the base image by digest**

Replace `FROM python:3.13-slim` with a digest-pinned form. Resolve the current digest:

```bash
docker pull python:3.13-slim
docker inspect --format='{{index .RepoDigests 0}}' python:3.13-slim
```

Use the result: `FROM python:3.13-slim@sha256:<digest>`.

- [ ] **Step 2: Add a non-root user and run as it**

After the `mkdir -p` line, add:

```dockerfile
# Non-root runtime — UID/GID 1000 matches the operator's worker
# securityContext (runAsUser/fsGroup 1000) and the /work init-container chown.
RUN groupadd -g 1000 agent && useradd -u 1000 -g 1000 -m -d /work agent \
    && chown -R 1000:1000 /work /skills /app
USER 1000
```

- [ ] **Step 3: Confirm `EXPOSE 8080` and the CMD**

`EXPOSE 8080` is already present — keep it. `CMD ["uv", "run", "python", "-m", "agentse_deepagent"]` stays (D17 boot path).

- [ ] **Step 4: Build the image**

```bash
docker build -t agentse-deepagents:h1-local .
```

Expected: build succeeds.

- [ ] **Step 5: Smoke-test `/ping`**

```bash
docker run --rm -d --name h1smoke -p 8080:8080 \
  -e AGENT_NAME=smoke -e BIFROST_BASE_URL=http://x -e BIFROST_API_KEY=x \
  agentse-deepagents:h1-local
sleep 5
curl -sf http://localhost:8080/ping && echo " <- ping OK"
docker logs h1smoke
docker rm -f h1smoke
```

Expected: `/ping` returns 200. (`/invocations` needs a real Bifrost — exercised in H4/H8 smokes, not here.)

- [ ] **Step 6: Commit**

```bash
git add Dockerfile
git commit -m "build: harden Dockerfile — pinned base, non-root UID 1000"
```

---

## Task 9: GitLab CI

**Files:**
- Create: `.gitlab-ci.yml`

- [ ] **Step 1: Write `.gitlab-ci.yml`**

Model the structure on `agentse-core-services` (OIDC → ECR, immutable tags). Stages: `lint`, `test`, `build`.

```yaml
stages: [lint, test, build]

variables:
  ECR_REPO: agentse-deepagents
  PYTHON_IMAGE: python:3.13-slim

lint:ruff:
  stage: lint
  image: $PYTHON_IMAGE
  script:
    - pip install uv
    - uv run ruff check src tests
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == "main"

test:pytest:
  stage: test
  image: $PYTHON_IMAGE
  script:
    - pip install uv
    - uv sync --extra dev
    - uv run pytest -q --junitxml=report.xml
  artifacts:
    reports:
      junit: report.xml
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == "main"

build:image:
  stage: build
  image: docker:27
  services: [docker:27-dind]
  id_tokens:
    AWS_ID_TOKEN: { aud: https://gitlab.com }
  script:
    - # OIDC -> STS assume-role -> ECR login (mirror agentse-core-services)
    - docker build -t "$ECR_REGISTRY/$ECR_REPO:$CI_COMMIT_SHORT_SHA" .
    - docker push "$ECR_REGISTRY/$ECR_REPO:$CI_COMMIT_SHORT_SHA"
  rules:
    - if: $CI_COMMIT_BRANCH == "main"
    - if: $CI_COMMIT_TAG
```

> The exact OIDC→ECR snippet, `ECR_REGISTRY`, and the role ARN must be copied verbatim from `agentse-core-services/.gitlab-ci.yml`'s image-build job — do not invent them. The H7 auto-bump job (rewriting the operator chart's `config.deepagentsImage`) is **out of H1 scope** — it is task H7.

- [ ] **Step 2: Add `ruff` to dev deps**

In `pyproject.toml` `optional-dependencies.dev`, add `"ruff>=0.6"`. Run `uv lock && uv sync --extra dev`.

- [ ] **Step 3: Run lint locally**

```bash
uv run ruff check src tests
```

Expected: clean, or fix the reported issues (the prototype was not ruff-clean by default — resolve real findings, do not blanket-ignore).

- [ ] **Step 4: Commit**

```bash
git add .gitlab-ci.yml pyproject.toml uv.lock
git commit -m "ci: add lint, test, and ECR image build pipeline"
```

---

## Task 10: README + final verification

**Files:**
- Modify: `README.md`
- Modify: `PROGRESS.md`

- [ ] **Step 1: Rewrite `README.md`**

Replace the GitLab placeholder README with real content: what the image is (the shared D17 worker harness), the `/invocations` + `/ping` contract, how config arrives (operator env + `{agent}-config` ConfigMap), the env contract table, local-dev quickstart (`uv sync`, `.env`, `docker build`, `curl /ping`), and a link to `docs/agentse-deepagents-harness-contract.md`. Keep it under ~120 lines.

- [ ] **Step 2: Full verification sweep**

```bash
uv run ruff check src tests
uv run pytest -q
docker build -t agentse-deepagents:h1-final .
```

Expected: ruff clean, all tests pass, image builds. Record the test count + result in `PROGRESS.md`.

- [ ] **Step 3: Update `PROGRESS.md`**

Mark H1 done with the date, the test count, and any deviations encountered (e.g. a test that had to be recategorised, a ruff finding fixed).

- [ ] **Step 4: Commit**

```bash
git add README.md PROGRESS.md
git commit -m "docs: rewrite README and record H1 progress"
```

---

## Task 11: Open the MR

- [ ] **Step 1: Push the branch**

```bash
git push -u origin task/h1-scaffolding
```

- [ ] **Step 2: Open the MR**

```bash
glab mr create --title "feat: promote the deepagents harness (Phase H1)" \
  --description "Promotes the local prototype into the shared, operator-configurable worker-pod image per the Phase H re-spec. See docs/plans/2026-05-21-phase-h1-deepagents-harness-promotion.md." \
  --target-branch main --remove-source-branch
```

Commit messages and the MR description carry the change only — **no `Co-Authored-By` / AI-attribution trailer** (completion-plan Rule 6). Subagents open the MR; only a human merges it.

---

## Downstream Dependencies (not H1 — do not implement here)

These are surfaced by the H1 audit and must be tracked so later tasks pick them up:

1. **Operator must emit Bifrost env** — `build_worker_pod_spec` does not inject `BIFROST_BASE_URL` / `BIFROST_API_KEY` today. The harness expects them. → H4 (or a dedicated core-services task) adds them to the worker PodSpec env block.
2. **Operator must emit OpenViking env** — `OPENVIKING_URL` / `OPENVIKING_API_KEY`. → H3.
3. **Skills layout** — H1 points `skills_shared`/`skills_agent` at `/skills`; the real `/skills/<name>/<version>/` per-skill subPath discovery (matching design D10 / Phase S SD8-inverted) is → H2.
4. **Port + probes + route** — the operator worker `containerPort 8001→8080`, probes `/healthz→/ping`, and the SM route prefix change are core-services work → H8.
5. **H7 auto-bump** — the CI job rewriting `config.deepagentsImage` is task H7, not H1.

---

## Self-Review

**Spec coverage** — every "NOT READY — must change in H1" row maps to a task: `[blueprint]`/paths → Task 5; `[agent].name`/model env refs → Task 6; system prompt → Task 7; logging → Task 4; back-compat shims → Task 3; cruft exclusion → Task 2 (copy allow-list); Dockerfile → Task 8; CI → Task 9; docs → Tasks 1 & 10. The "READY" modules are copied verbatim in Task 2.

**Placeholder scan** — the only deliberately-deferred detail is the GitLab OIDC→ECR snippet in Task 9, which Step 1 explicitly instructs to copy verbatim from `agentse-core-services` rather than invent (inventing an IAM role ARN would be wrong). Everything else has concrete code/commands.

**Type consistency** — `SessionStore.has()` (Task 3) is referenced only in `entrypoint.py` and defined in `sessions.py`; `_resolve_prompt_path` (Task 7) is module-private to `prompt.py`; `configure_logging()` (Task 4) is defined in `logging_config.py` and called in `__main__.py`. Path values (`/work`, `/skills`) are consistent between `deepagents.toml` (Task 5) and the `Dockerfile` `mkdir` (Task 5 Step 5) and the non-root `chown` (Task 8 Step 2).

**Ordering** — Task 2 establishes a green baseline before any change. Tasks 3–7 are independent edits each gated by `pytest`. Task 8 (Docker) and 9 (CI) follow the code being stable. Task 5 must precede Task 8 (the Dockerfile `mkdir` depends on the re-pointed paths).
