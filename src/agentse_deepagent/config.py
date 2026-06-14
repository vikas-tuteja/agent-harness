"""Load and validate deepagents.toml.

All other modules receive a validated ``Config`` instance rather than
reading environment variables directly. String values in the TOML that
match ``env:NAME`` are resolved against ``os.environ``; ``file:/path``
values are read from disk. Missing env vars / missing files are hard
failures. File refs are also recorded in ``Config._deferred`` so
``secrets.refresh_secrets`` can re-read them per session (live rotation).
"""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from packaging.requirements import InvalidRequirement, Requirement
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from .secrets import (
    LeafPath,
    SECRET_REF,
    SecretResolveError,
    resolve_recursive,
)


SUPPORTED_SCHEMA = "2"
SYSTEM_PKG = re.compile(r"^[A-Za-z0-9.+-]+$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ConfigError(RuntimeError):
    """Raised when the TOML config is malformed or references a missing secret."""


class BackendCfg(BaseModel):
    """LocalShellBackend configuration.

    ``virtual_mode=False`` (default) runs shell commands against the real
    filesystem; setting it ``True`` routes writes to the agent's virtual
    filesystem instead — safer, but skills that shell out to real tools
    break. ``inherit_env=True`` (default) forwards the container env to
    child processes; ``False`` gives children a clean env.
    """
    model_config = ConfigDict(extra="forbid")
    virtual_mode: bool = False
    inherit_env: bool = True


class AgentCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    prompt_file: str
    persona: str = ""
    backend: BackendCfg = Field(default_factory=BackendCfg)


class ModelCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_base: str
    # Required. Accepts "env:NAME" or "file:/path" — both resolved by
    # secrets.resolve_recursive before the field is read here. File
    # refs are also tracked for live rotation via refresh_secrets.
    api_key_ref: str
    model_name: str
    stream_chunk_timeout_s: float = 0
    # Optional sampling knobs — left as None so we pass nothing and
    # inherit LangChain/OpenAI defaults instead of forcing a value.
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    custom_headers: dict[str, str] = Field(default_factory=dict)
    resolved_api_key: str = ""
    # Optional auxiliary model — used for cheap, short-lived OpenWebUI
    # tasks like title_generation and tags_generation. When any of
    # these fields is empty the main model's value is reused.
    aux_model_name: str = ""
    aux_api_base: str = ""
    aux_api_key_ref: str = ""
    aux_resolved_api_key: str = ""


class PathsCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    home: str
    uploads: str
    outputs: str
    tool_results: str
    artifact_root: str
    skills_shared: str
    skills_agent: str
    skills_scratchpad: str


class ServerCfg(BaseModel):
    """HTTP server config — mostly vestigial.

    ``host`` and ``port`` are IGNORED at runtime: the AgentCore SDK
    (``BedrockAgentCoreApp.run()``) hard-codes the listen socket to
    ``0.0.0.0:8080`` inside Docker. The fields are kept so use-case
    deepagents.toml files (which import this Config class for
    validation) keep loading without a schema bump.

    ``aux_tasks`` IS load-bearing — it's the allow-list that routes
    OpenWebUI ``__task__`` signals to the cheap aux model.
    """
    model_config = ConfigDict(extra="forbid")
    host: str = "0.0.0.0"
    port: int = 8080
    # OpenWebUI task names that bypass the agent loop and go straight to
    # the aux model (title/tag generation etc). Extend per use case if
    # OpenWebUI adds new cheap task types.
    aux_tasks: list[str] = Field(
        default_factory=lambda: ["title_generation", "tags_generation"]
    )


class PackagesSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    extra: list[str] = Field(default_factory=list)


class PackagesCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system: PackagesSection = Field(default_factory=PackagesSection)
    npm: PackagesSection = Field(default_factory=PackagesSection)
    python: PackagesSection = Field(default_factory=PackagesSection)


class ToolCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    kwargs: dict[str, Any] = Field(default_factory=dict)


class SkillsCfg(BaseModel):
    """Skill-facing environment variables.

    ``env`` — literal, non-secret values copied verbatim into
    ``os.environ`` at boot. Use for URLs, project keys, feature flags.

    ``secrets`` — every value MUST use the ``env:NAME`` or ``file:/path``
    ref scheme. Literals are rejected so an author cannot accidentally
    hardcode a PAT. ``file:`` refs live-rotate per session via the same
    machinery as ``model.api_key_ref``.

    Keys in both dicts must be valid POSIX env names.
    """
    model_config = ConfigDict(extra="forbid")
    env: dict[str, str] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: str
    agent: AgentCfg
    model: ModelCfg
    paths: PathsCfg
    server: ServerCfg = Field(default_factory=ServerCfg)
    packages: PackagesCfg = Field(default_factory=PackagesCfg)
    tools: list[ToolCfg] = Field(default_factory=list)
    skills: SkillsCfg = Field(default_factory=SkillsCfg)

    # Records TOML leaves that originated from ``file:`` refs, so
    # ``secrets.refresh_secrets`` can re-read them per session.
    # Not part of the on-disk schema; populated by ``load_config``.
    _deferred: dict[LeafPath, str] = PrivateAttr(default_factory=dict)


def _validate_packages(packages: PackagesCfg) -> None:
    for name in packages.system.extra:
        if not SYSTEM_PKG.match(name):
            raise ConfigError(
                f"invalid system package name {name!r} — only [A-Za-z0-9.+-] allowed"
            )
    for req in packages.python.extra:
        try:
            Requirement(req)
        except InvalidRequirement as exc:
            raise ConfigError(f"invalid python package specifier {req!r}: {exc}") from exc


def _validate_skills_raw(raw: dict) -> None:
    """Validate the raw [skills] section BEFORE resolve_recursive rewrites
    refs into cleartext. Catches literals in [skills.secrets] and bad
    env-var names in either table while we can still see the original
    strings.
    """
    skills = raw.get("skills", {})
    if not isinstance(skills, dict):
        raise ConfigError("deepagents.toml [skills] must be a table")
    env_section = skills.get("env", {})
    secrets_section = skills.get("secrets", {})
    for section_name, section in (("env", env_section), ("secrets", secrets_section)):
        if not isinstance(section, dict):
            raise ConfigError(
                f"deepagents.toml [skills.{section_name}] must be a table"
            )
        for key in section:
            if not ENV_NAME.match(key):
                raise ConfigError(
                    f"invalid env name [skills.{section_name}].{key!r} — "
                    f"must match [A-Za-z_][A-Za-z0-9_]*"
                )
    # [skills.secrets] values must be ref form only — a literal here means
    # someone wrote a credential into the toml by mistake.
    for key, value in secrets_section.items():
        if not isinstance(value, str) or not SECRET_REF.match(value):
            raise ConfigError(
                f"[skills.secrets].{key} must be an 'env:NAME' or "
                f"'file:/path' ref — got {value!r}. Put literals in "
                f"[skills.env] instead."
            )


def _resolve_api_key(
    model_section: dict,
    deferred: dict[LeafPath, str],
) -> None:
    """Populate ``model.resolved_api_key`` from ``api_key_ref``.

    ``api_key_ref`` must be set and must use ``env:NAME`` or ``file:/path``
    form. By the time we run, ``resolve_recursive`` has already rewritten
    those forms into cleartext strings. Mutates ``model_section`` in
    place. If the ref was a file:, remap the deferred leaf from
    ``("model", "api_key_ref")`` to ``("model", "resolved_api_key")`` so
    ``refresh_secrets`` writes the refreshed value into the field that
    ``model.py`` actually reads.
    """
    ref = model_section.get("api_key_ref", "")
    if not ref:
        # No API key needed when api_base is also empty (Bedrock direct path).
        if model_section.get("api_base", ""):
            raise ConfigError(
                'deepagents.toml model.api_key_ref must be set '
                '(e.g. "env:BIFROST_API_KEY" or "file:/run/secrets/...")'
            )
        model_section["resolved_api_key"] = ""
        return
    model_section["resolved_api_key"] = ref
    ref_trail: LeafPath = ("model", "api_key_ref")
    if ref_trail in deferred:
        file_path = deferred.pop(ref_trail)
        deferred[("model", "resolved_api_key")] = file_path


def _resolve_aux_api_key(
    model_section: dict,
    deferred: dict[LeafPath, str],
) -> None:
    """Populate ``model.aux_resolved_api_key`` from ``aux_api_key_ref``
    if provided. Optional — empty aux_api_key_ref leaves the resolved
    field empty and ``create_aux_model`` falls back to the main key.
    Applies the same file-ref trail remap as the main api key.
    """
    ref = model_section.get("aux_api_key_ref", "")
    if not ref:
        return
    model_section["aux_resolved_api_key"] = ref
    ref_trail: LeafPath = ("model", "aux_api_key_ref")
    if ref_trail in deferred:
        file_path = deferred.pop(ref_trail)
        deferred[("model", "aux_resolved_api_key")] = file_path


def load_config(path: Path | str | None = None) -> Config:
    """Read ``deepagents.toml``, resolve refs, validate, return ``Config``.

    The path defaults to the value of ``AGENTSE_DEEPAGENT_CONFIG`` if set, else
    ``./deepagents.toml``.
    """
    load_dotenv()
    resolved_path = Path(
        path or os.environ.get("AGENTSE_DEEPAGENT_CONFIG", "deepagents.toml")
    )
    if not resolved_path.is_file():
        raise ConfigError(f"config file not found: {resolved_path}")

    raw = tomllib.loads(resolved_path.read_text(encoding="utf-8"))

    if raw.get("schema_version") != SUPPORTED_SCHEMA:
        raise ConfigError(
            f"unsupported schema_version {raw.get('schema_version')!r}; "
            f"this blueprint supports {SUPPORTED_SCHEMA!r}"
        )

    _validate_skills_raw(raw)

    deferred: dict[LeafPath, str] = {}
    try:
        resolved = resolve_recursive(raw, deferred=deferred)
    except SecretResolveError as exc:
        raise ConfigError(str(exc)) from exc

    # Resolve the model's API key from api_key_ref.
    model_section = resolved.setdefault("model", {})
    _resolve_api_key(model_section, deferred)
    _resolve_aux_api_key(model_section, deferred)

    try:
        cfg = Config.model_validate(resolved)
    except ValidationError as exc:
        raise ConfigError(f"invalid deepagents.toml: {exc}") from exc

    _validate_packages(cfg.packages)
    # Attach the deferred map so refresh_secrets can find it.
    object.__setattr__(cfg, "_deferred", deferred)
    # Copy skill env vars into os.environ so LocalShellBackend forwards
    # them. Import is local to avoid a circular dep at module load.
    from .skills_env import apply_skill_env
    apply_skill_env(cfg)
    return cfg
