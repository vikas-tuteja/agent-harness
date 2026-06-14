"""Load the system prompt and fill its placeholders from runtime config.

``AGENTS.md`` is a template with named placeholders:

    {HOME}           — agent home directory (cfg.paths.home)
    {UPLOADS}        — user uploads (cfg.paths.uploads)
    {OUTPUTS}        — user-visible deliverables (cfg.paths.outputs)
    {TOOL_RESULTS}   — internal tool scratch (cfg.paths.tool_results)
    {PERSONA_BLOCK}  — use-case persona (cfg.agent.persona or a fallback)
    {RUNTIME_BLOCK}  — dynamic summary of skills roots and registered tools

Anything else inside `{…}` (e.g. example code like `{'command': 'ls'}`)
is left alone: we format by explicit substitution, not ``str.format``.
"""
from __future__ import annotations

import os
from pathlib import Path

import structlog

from .config import Config

log = structlog.get_logger(__name__)


def _resolve_prompt_path(cfg: Config) -> Path:
    """The operator mounts the per-agent system prompt and points
    SYSTEM_PROMPT_REF at it. When set and readable it wins; otherwise
    fall back to the image-baked default (cfg.agent.prompt_file)."""
    ref = os.environ.get("SYSTEM_PROMPT_REF", "").strip()
    if ref:
        candidate = Path(ref)
        if candidate.is_file():
            return candidate
        log.warning(
            "prompt.ref_unreadable", ref=ref, falling_back_to=cfg.agent.prompt_file
        )
    return Path(cfg.agent.prompt_file)


DEFAULT_PERSONA = (
    "You are {name}. Keep a neutral, direct, senior-engineer voice; no "
    "exclamation points, no cheerleading."
)


def _render_runtime_block(cfg: Config) -> str:
    p = cfg.paths
    skills_lines = (
        f"  - Skills (shared, ro):     {p.skills_shared}    (each subfolder has a SKILL.md)\n"
        f"  - Skills (agent, ro):      {p.skills_agent}    (use-case skills)\n"
        f"  - Skills (scratchpad, rw): {p.skills_scratchpad}    (write new skills here)"
    )

    tool_lines = "\n".join(f"  - {t.name}" for t in cfg.tools) or "  - (none)"

    return (
        "You are running inside a Linux Docker container (bash).\n"
        f"User files are mounted under {p.home}.\n"
        "\n"
        "KEY PATHS:\n"
        f"{skills_lines}\n"
        f"  - Uploads:      {p.uploads}    (read inputs from here)\n"
        f"  - Outputs:      {p.outputs}    (write user-visible deliverables here)\n"
        f"  - Tool results: {p.tool_results}    (internal scratch — never user-visible)\n"
        f"  - Working:      {p.home}    (agent home)\n"
        "\n"
        "When the user uploads a file, its absolute path appears in the\n"
        f"message as 'Uploaded files: {p.uploads}/...'. Use 'execute'\n"
        "to process it.\n"
        "\n"
        "IMPORTANT: The built-in file tools (ls, glob, read_file, etc.) may\n"
        f"not see files outside {p.home}/. To access user files and\n"
        "run scripts, use the 'execute' tool with shell commands.\n"
        "\n"
        "REGISTERED TOOLS:\n"
        f"{tool_lines}\n"
        "  - write_todos: plan and track multi-step work\n"
        "  - ls, read_file, write_file, edit_file, glob, grep: filesystem\n"
        "  - execute: run shell commands (bash)\n"
        "  - task: delegate to a sub-agent\n"
        "\n"
        "NEVER invent or hallucinate tool names."
    )


def _render_persona_block(cfg: Config) -> str:
    persona = (getattr(cfg.agent, "persona", "") or "").strip()
    if persona:
        return persona
    return DEFAULT_PERSONA.format(name=cfg.agent.name)


def load_prompt(cfg: Config) -> str:
    """Read ``AGENTS.md`` and substitute runtime placeholders."""
    template = _resolve_prompt_path(cfg).read_text(encoding="utf-8")
    substitutions = {
        "{HOME}": cfg.paths.home,
        "{UPLOADS}": cfg.paths.uploads,
        "{OUTPUTS}": cfg.paths.outputs,
        "{TOOL_RESULTS}": cfg.paths.tool_results,
        "{PERSONA_BLOCK}": _render_persona_block(cfg),
        "{RUNTIME_BLOCK}": _render_runtime_block(cfg),
    }
    for placeholder, value in substitutions.items():
        template = template.replace(placeholder, value)
    return template
