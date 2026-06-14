# Skill Runtime Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix two failures observed in live agent chat: skill scripts crash with `ModuleNotFoundError: requests` because the venv is not on PATH, and Jira skill fails silently because `JIRA_BASE_URL`/`JIRA_PAT`/`JIRA_PROJECT_KEY` are never injected into the container.

**Architecture:** The venv fix is a one-line `ENV PATH=` change in the Dockerfile — `requests` 2.33.1 is already a transitive dep in `uv.lock`, just unreachable from bare `python`. The credentials fix adds the three Jira vars to `.env` (git-ignored) and injects them via `--environment-variables` in `04-deploy-agentcore.sh`; they flow through to skill subprocesses via `LocalShellBackend(inherit_env=True)` without any `deepagents.toml` change.

**Tech Stack:** Dockerfile `ENV`, Bash (`scripts/04-deploy-agentcore.sh`), `.env` file pattern already in use for `BIFROST_*`

---

## Context

From the chat export (`chat-export-1781116991144.json`), two blockers prevented the Jira skill from working:

**Blocker 1 — `ModuleNotFoundError: requests`:**
```
File "/mnt/skills/se-jira/scripts/jira_client.py", line 11, in <module>
    import requests
ModuleNotFoundError: No module named 'requests'
```
The agent then tried `pip install requests` which timed out (container is in VPC mode — no PyPI access). Root cause: `Dockerfile` never adds `/app/.venv/bin` to `PATH`, so the bare `python` command in skill scripts resolves to system Python (`/usr/local/bin/python`). The venv at `/app/.venv` already contains `requests==2.33.1` (visible in `uv.lock:1828`). Fix: one `ENV PATH` line.

**Blocker 2 — Missing Jira credentials:**
```
env | grep -i jira  →  (no output)
```
`JIRA_BASE_URL`, `JIRA_PAT`, `JIRA_PROJECT_KEY` are not in the container environment. The `deepagents.toml` `[skills.env]` / `[skills.secrets]` sections are empty. Fix: put values in `.env`, read in `04-deploy-agentcore.sh`, pass as `--environment-variables`. They flow to skill scripts via `inherit_env=True` (see `src/agentse_deepagent/agent.py` and `skills_env.py`).

---

## Files

| Action | File | Change |
|--------|------|--------|
| **Modify** | `Dockerfile` | Add `ENV PATH="/app/.venv/bin:${PATH}"` after the venv is built |
| **Modify** | `scripts/04-deploy-agentcore.sh` | Inject `JIRA_BASE_URL`, `JIRA_PROJECT_KEY`, `JIRA_PAT` when set |
| **Modify** | `.env` *(git-ignored, you create it if missing)* | Add Jira credentials |

---

## Pre-requisites

Before running Task 2, you need three values:

| Variable | Where to get it |
|----------|-----------------|
| `JIRA_BASE_URL` | The base URL of the SE Jira instance, e.g. `https://jira.siemens-energy.com` |
| `JIRA_PROJECT_KEY` | The Jira project key the skill should default to, e.g. `EDAA` |
| `JIRA_PAT` | A Personal Access Token with read/write on the target project. Generate in Jira → Profile → Personal Access Tokens |

---

## Task 1: Add venv to PATH in Dockerfile

**Files:**
- Modify: `Dockerfile` (add one `ENV` line after `uv sync`)

- [ ] **Step 1: Open `Dockerfile` and locate the ENV block**

The current `ENV` block (around line 70) looks like:
```dockerfile
ENV NODE_PATH=/usr/lib/node_modules \
    PYTHONUNBUFFERED=1 \
    DOCKER_CONTAINER=1 \
    AGENTSE_DEEPAGENT_CONFIG=/app/deepagents.toml \
    HTTP_PROXY="" HTTPS_PROXY="" NO_PROXY="" \
    http_proxy="" https_proxy="" no_proxy=""
```

- [ ] **Step 2: Add PATH to the ENV block**

Replace the ENV block with:
```dockerfile
ENV NODE_PATH=/usr/lib/node_modules \
    PYTHONUNBUFFERED=1 \
    DOCKER_CONTAINER=1 \
    AGENTSE_DEEPAGENT_CONFIG=/app/deepagents.toml \
    HTTP_PROXY="" HTTPS_PROXY="" NO_PROXY="" \
    http_proxy="" https_proxy="" no_proxy="" \
    PATH="/app/.venv/bin:${PATH}"
```

This makes `python`, `pip`, and any venv-installed CLI tools available without explicit path prefix. Skill scripts calling `python foo.py` will now use `/app/.venv/bin/python` which has all locked dependencies.

- [ ] **Step 3: Verify the change is correct**

```bash
grep -n "PATH" Dockerfile
```
Expected output contains:
```
    PATH="/app/.venv/bin:${PATH}"
```

- [ ] **Step 4: Commit**

```bash
git add Dockerfile
git commit -m "fix(docker): add venv to PATH so skill scripts use the locked python"
```

---

## Task 2: Wire Jira credentials into container environment

**Files:**
- Modify: `.env` (root of repo, git-ignored)
- Modify: `scripts/04-deploy-agentcore.sh` (lines 22–28)

- [ ] **Step 1: Check `.env` exists and is git-ignored**

```bash
cat .gitignore | grep "\.env"
```
Expected: `.env` appears in `.gitignore`. If the file doesn't exist yet, create it:
```bash
touch .env
```

- [ ] **Step 2: Add Jira credentials to `.env`**

Append to `.env` (replace placeholder values with your real credentials):
```bash
# Jira skill credentials
JIRA_BASE_URL=https://jira.siemens-energy.com
JIRA_PROJECT_KEY=EDAA
JIRA_PAT=<your-personal-access-token>
```

Do NOT commit `.env`. It is git-ignored for this reason.

- [ ] **Step 3: Update `scripts/04-deploy-agentcore.sh` to inject Jira vars**

Current block (lines 22–28):
```bash
ENV_JSON=$(AGENT_NAME="$AGENT_NAME" python -c "
import json, os
print(json.dumps({
  'AGENT_NAME':       os.environ['AGENT_NAME'],
  'LOG_FORMAT':       'json',
  'DOCKER_CONTAINER': '1',
}))")
```

Replace with:
```bash
ENV_JSON=$(AGENT_NAME="$AGENT_NAME" \
  JIRA_BASE_URL="${JIRA_BASE_URL:-}" \
  JIRA_PROJECT_KEY="${JIRA_PROJECT_KEY:-}" \
  JIRA_PAT="${JIRA_PAT:-}" \
  python -c "
import json, os
env = {
  'AGENT_NAME':       os.environ['AGENT_NAME'],
  'LOG_FORMAT':       'json',
  'DOCKER_CONTAINER': '1',
}
for key in ('JIRA_BASE_URL', 'JIRA_PROJECT_KEY', 'JIRA_PAT'):
    v = os.environ.get(key, '')
    if v:
        env[key] = v
print(json.dumps(env))
")
```

The `${VAR:-}` pattern prevents `set -u` errors when the var is absent. The `if v:` guard means if `.env` is missing those keys, deploy still works (just without Jira support).

- [ ] **Step 4: Verify the env block looks right**

```bash
grep -A20 "ENV_JSON=" scripts/04-deploy-agentcore.sh
```
Expected: `for key in ('JIRA_BASE_URL', ...)` appears in the python snippet.

- [ ] **Step 5: Commit the deploy script change**

```bash
git add scripts/04-deploy-agentcore.sh
git commit -m "feat(deploy): inject Jira skill credentials as container env vars"
```

---

## Task 3: Rebuild image, redeploy, verify

**Files:** none — build and deploy only

- [ ] **Step 1: Source config and confirm credentials are loaded**

```bash
source scripts/00-config.sh
echo "JIRA_BASE_URL=${JIRA_BASE_URL}"
echo "JIRA_PROJECT_KEY=${JIRA_PROJECT_KEY}"
echo "JIRA_PAT set: $([[ -n \"${JIRA_PAT}\" ]] && echo YES || echo NO)"
```
Expected:
```
JIRA_BASE_URL=https://jira.siemens-energy.com
JIRA_PROJECT_KEY=EDAA
JIRA_PAT set: YES
```

- [ ] **Step 2: Rebuild and push multi-arch image**

```bash
bash scripts/03-build-push.sh
```
Expected: `Pushed: 666386476648.dkr.ecr.eu-central-1.amazonaws.com/agentse-deepagents:sandbox-local`

- [ ] **Step 3: Redeploy AgentCore runtime**

```bash
bash scripts/04-deploy-agentcore.sh
```
Expected: `==> Runtime READY`

- [ ] **Step 4: Smoke-test PATH fix — verify python resolves to venv**

Use `invoke/invoke_agent.py` to ask:
```bash
python invoke/invoke_agent.py "run this command: python -c 'import requests; print(requests.__version__)'"
```
Expected response contains `2.33.1` (or similar).

- [ ] **Step 5: Smoke-test Jira credentials — verify env vars are present**

```bash
python invoke/invoke_agent.py "run: env | grep JIRA"
```
Expected response contains:
```
JIRA_BASE_URL=https://jira.siemens-energy.com
JIRA_PROJECT_KEY=EDAA
JIRA_PAT=<redacted — just check it's non-empty>
```

- [ ] **Step 6: Full end-to-end Jira test**

```bash
python invoke/invoke_agent.py "list all Jira issues assigned to Amit Vaidya"
```
Expected: agent reads `/mnt/skills/se-jira/SKILL.md`, runs `read_issues.py`, returns issue list without errors.

---

## Verification Summary

| Check | Command | Pass condition |
|-------|---------|----------------|
| Venv on PATH | `python invoke/invoke_agent.py "python -c 'import requests; print(requests.__version__)'"` | Version printed, no ModuleNotFoundError |
| Jira creds in env | `python invoke/invoke_agent.py "env \| grep JIRA_BASE_URL"` | URL printed |
| Jira skill runs | `python invoke/invoke_agent.py "list Jira issues assigned to Amit Vaidya"` | Issue list returned |
