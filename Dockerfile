FROM python:3.13-slim@sha256:e544a7fcbdf8555eceda66bf86cafb006c736339f76141918bcb812f3174c00a

# Corporate proxy for build-time package fetches (apt, npm, uv). CI passes
# these via `--build-arg HTTP_PROXY` etc.; they default empty so local
# builds (which have direct egress) need nothing. Set as ENV so every RUN
# below inherits them. They are cleared again in the final ENV block so the
# build-time proxy does NOT leak into the runtime container — the worker pod
# reaches Bifrost / OpenViking in-cluster and must not route via the CI proxy.
ARG HTTP_PROXY=
ARG HTTPS_PROXY=
ARG NO_PROXY=
ENV HTTP_PROXY=${HTTP_PROXY} HTTPS_PROXY=${HTTPS_PROXY} NO_PROXY=${NO_PROXY} \
    http_proxy=${HTTP_PROXY} https_proxy=${HTTPS_PROXY} no_proxy=${NO_PROXY}

# Suppress uv caching at build time — prevents the uv cache directory from
# bloating the image layers. Cache is not useful inside a container image.
ENV UV_NO_CACHE=1

# System packages for skills. --no-install-recommends keeps the install lean;
# apt lists are deleted in the same layer so they never land in the image.
# tesseract-ocr installs only the engine itself; tesseract-ocr-eng (English
# data) is pulled as its sole required dependency — no other language packs.
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    libreoffice-writer libreoffice-calc libreoffice-impress \
    poppler-utils pandoc nodejs npm tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

# Node.js packages for skills. npm cache is purged in the same layer so the
# ~/.npm directory does not end up in the image.
RUN npm install -g pptxgenjs docx react react-dom react-icons sharp \
    && npm cache clean --force

# uv
COPY --from=ghcr.io/astral-sh/uv:0.10 /uv /usr/local/bin/uv

WORKDIR /app

# Python deps — cached layer
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Extra Python libs common to skills
RUN uv pip install \
    pypdf pdfplumber reportlab pytesseract pdf2image \
    python-pptx "markitdown[pptx]" Pillow \
    openpyxl defusedxml

# Blueprint source
COPY src/ ./src/
RUN uv sync --frozen --no-dev

# Baked default config — required at boot (load_config) and for the
# fallback system prompt (prompt.py reads AGENTS.md).
COPY deepagents.toml AGENTS.md ./

RUN mkdir -p /work/uploads /work/outputs /work/tool_results \
             /work/skills-scratchpad /skills

# Non-root runtime — UID/GID 1000 matches the operator's worker
# securityContext (runAsUser/fsGroup 1000) and the /work init-container chown.
RUN groupadd -g 1000 agent && useradd -u 1000 -g 1000 -m -d /work agent \
    && chown -R 1000:1000 /work /skills /app
USER 1000

# Runtime env. DOCKER_CONTAINER signals to BedrockAgentCoreApp.run() that
# it should bind 0.0.0.0 instead of 127.0.0.1 (the SDK also auto-detects via
# /.dockerenv, but setting the env var keeps the behavior explicit). The
# proxy vars are explicitly emptied here so the build-time corporate proxy
# (set after FROM) does not persist into the running worker pod.
ENV VIRTUAL_ENV="/app/.venv" \
    PATH="/app/.venv/bin:${PATH}" \
    NODE_PATH=/usr/lib/node_modules \
    PYTHONUNBUFFERED=1 \
    DOCKER_CONTAINER=1 \
    AGENTSE_DEEPAGENT_CONFIG=/app/deepagents.toml \
    HTTP_PROXY="" HTTPS_PROXY="" NO_PROXY="" \
    http_proxy="" https_proxy="" no_proxy=""

EXPOSE 8080
# opentelemetry-instrument auto-patches LangChain/httpx for OTel spans.
# Full .venv/bin/ paths used — PATH may not be set when CMD is exec'd directly.
CMD [".venv/bin/opentelemetry-instrument", ".venv/bin/python", "-m", "agentse_deepagent"]
