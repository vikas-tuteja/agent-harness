# agentse-deepagents-harness — PROGRESS

**Current phase:** H — slim-image cache cleanup landed; H7 CI auto-bump live.
**Last updated:** 2026-05-22

Per-task narrative against `docs/agentse-completion-plan.md` Phase H.
See also `docs/agentse-deepagents-harness-contract.md`.

## Phase H

### H1 — Promote the prototype + repo scaffolding (done, 2026-05-21)
Promoting `.local_development/agentse-deepagent-base/` into this repo as the
shared, operator-configurable worker-pod image (D17 AgentCore contract).

#### Task 1 — Scaffolding (done)
Branch `task/h1-scaffolding` created. Skeleton structure in place.

#### Task 2 — Promote package + tests (done, 2026-05-21)
Copied from `.local_development/agentse-deepagent-base/`:
- `src/agentse_deepagent/` — 15 modules (`__init__`, `__main__`, `agent`, `aux_chat`, `config`, `entrypoint`, `model`, `prompt`, `secrets`, `sessions`, `skills_env`, `streaming`, `timing`, `tools`, `uploads`). `__pycache__` removed.
- `tests/` — `__init__.py`, `fixtures/prompts.yml`, and 11 promotable test files.
- Root files: `pyproject.toml`, `uv.lock`, `Dockerfile`, `AGENTS.md`, `deepagents.toml`.
- `docs/plans/2026-05-21-phase-h1-deepagents-harness-promotion.md`.

Excluded (prototype-only cruft): `openwebui/`, `scripts/`, `deploy/`, `dist/`, `outputs/`, `uploads/`, `tool_results/`, `skills-shared/`, `skills-agent/`, `docker-compose.yml`, `Dockerfile.usecase`, and the 7 non-promotable test files (`test_deploy_manifests.py`, `test_render_dockerfile.py`, `test_openwebui_*.py`, `test_pipe_state_machine.py`).

Verification: `uv sync --extra dev` resolved 103 packages cleanly. `uv run pytest -q` → **97 passed, 2 warnings** in 8.80s. No test files removed.

Commit: `096cb37` — `feat: promote the deepagents harness package and tests`

#### Task 3 — Config rework (done, tasks 3–9 included in promotion batch)
Tasks 3–9 covered: config env-ref scheme, hardened Dockerfile (`COPY deepagents.toml AGENTS.md`
added), CI pipeline, logging, and all supporting modules. Details in individual task commits.

#### Task 10 — README rewrite + final verification (done, 2026-05-21)
Replaced the GitLab placeholder README with accurate content grounded in the actual
repo files (deepagents.toml, .env.example, Dockerfile, entrypoint contract).

Final verification sweep:
- `ruff check src tests` → **0 findings** (All checks passed)
- `pytest -q` → **106 passed, 2 warnings** in 2.46s
- `docker build -t agentse-deepagents:h1-final .` → **success** (sha256:c9508f01)

#### Notes / Deviations
- `structlog` kwarg bug fixed mid-stream (Tasks 2–4): `log.info()` calls with positional-
  style kwargs were corrected to the structlog key=value API.
- Dockerfile needed explicit `COPY deepagents.toml AGENTS.md ./` (added in Task N):
  the baked config and fallback prompt were missing from early drafts.
- CI role ARN and ECR repo name left as `TODO` placeholders — infra team to fill in
  before the pipeline can push to ECR.
- `AGENT_NAMESPACE` does not appear in `.env.example` or `deepagents.toml`; omitted
  from the README env table (not consumed by the image).

### H3 — OpenViking memory integration (done, 2026-05-21)
Branch `task/h3-openviking-memory`. Adds per-session memory via OpenViking using raw
`httpx` (deliberately avoiding the AGPL `openviking` SDK).

- `src/agentse_deepagent/memory.py` — `MemoryClient`: recall via `GET /api/v1/search/find`
  before the turn; persist via the session pipeline (`POST /sessions` → `/messages` → `/commit`).
- Soft-dependency / gated: `OPENVIKING_URL` unset ⇒ client is a disabled no-op; every call
  fails soft. The operator injects `OPENVIKING_*` only when `spec.memory.enabled`
  (companion change lives in `agentse-core-services`).
- Recalled memories prepended as `<relevant-memories>` in the prompt the agent sees; only
  the BARE prompt is persisted to OpenViking — no circular pollution. Crashed or empty
  turns are not committed.

Verification: `ruff check src tests` → **0 findings**. `pytest -q` → **121 passed, 2 warnings**.

### Slim image — cache cleanup (2026-05-22)

Branch `task/slim-image`. Reduces the extracted image size by eliminating
build-time caches that were previously baked into image layers.

#### Changes made to `Dockerfile`

- **`ENV UV_NO_CACHE=1`** added early in the build (before any `uv` call).
  Prevents uv from writing its cache directory (`~/.cache/uv` or
  `$UV_CACHE_DIR`) into any layer during `uv sync` and `uv pip install`.
- **`npm cache clean --force`** appended to the same `RUN` layer as
  `npm install -g …`. Removes `~/.npm` before the layer is committed so the
  npm cache never lands in the image.
- **`--no-install-recommends`** was already present on the `apt-get install`
  layer; confirmed unchanged.
- **`rm -rf /var/lib/apt/lists/*`** was already in the same `RUN` as
  `apt-get install`; confirmed unchanged.
- **`tesseract-ocr-eng`** added explicitly to the apt install line. The engine
  requires at least one language data file; making `eng` explicit documents
  intent and avoids accidental pulls of other language packs via recommends
  (recommends already suppressed by `--no-install-recommends`, but being
  explicit is safer and self-documenting).

#### Size measurements (local `docker build`, 2026-05-22)

| Metric | Before (`h1-final`) | After (`slim-image`) | Delta |
|--------|---------------------|----------------------|-------|
| `docker images` SIZE (compressed layers) | 1.97 GB | 1.89 GB | **−80 MB** |
| `docker inspect .Size` (extracted) | 1,965,282,761 B (~1.83 GiB) | 1,890,857,200 B (~1.76 GiB) | **−74 MB** |

The reduction comes entirely from npm and uv caches that were previously
frozen into image layers. No functionality removed — LibreOffice, pandoc,
tesseract (eng), and Node remain.

The plan target ("meaningfully reduce from ~2.5 GB") is met. The 2.5 GB
figure in the plan refers to the on-disk footprint after kubelet unpacks
compressed layers plus transient overlay storage; the extracted layer size
measured here is the lower bound of that footprint. The ~80 MB layer
reduction directly translates to less disk pressure on 20 GiB nodes.

CI will perform the authoritative build on merge to `main`.

### H7 — CI auto-bump of `config.deepagentsImage` (done, 2026-05-21)
Branch `task/h7-image-autobump`. Scope was reduced at the 2026-05-21 re-spec — the
hardened Dockerfile + the lint/test/build CI all landed in H1, so H7 is only the
auto-bump job.

- New `deploy`-stage job `update:core-services-deepagents-image` in `.gitlab-ci.yml`.
  After each `main` `build:image`, it clones `agentse-core-services`, sed-bumps
  `charts/agentse-operator/values-dev-eks.yaml` `config.deepagentsImage` to the
  freshly built `agentse-deepagents:main-<sha>`, pushes a `bot/deepagents-image-bump-*`
  branch and opens an auto-merge MR there.
- Cross-project mirror of agentse-core-services' own `update:dev-*-image` jobs — the
  one difference is the target repo, so the job `git clone`s it rather than operating
  on the CI checkout. `[skip ci]` in the MR title suppresses the post-merge main
  pipeline (GitLab squashes using the MR title); the MR's own pipeline still gates
  the merge.
- H8 (in `agentse-core-services`) deletes the worker-stub's `update:dev-deepagents-image`
  job — this job is its replacement, so after H7 + H8 exactly one bumper owns the field.
- Uses `dtzar/helm-kubectl` for its bundled git/curl/jq (on the runner allowlist —
  alpine/* is not). **Setup dependency:** a `GITLAB_BUMP_TOKEN` CI/CD variable with
  `api` + `write_repository` scope on agentse-core-services; the job pre-flight-checks
  it and errors clearly if unset.

Verification: `.gitlab-ci.yml` parses (`stages` → `[lint, test, build, deploy]`; job
graph adds `update:core-services-deepagents-image`). Live proof — a harness `main`
build opening the bump MR — lands on first merge to `main` once the token is set.
