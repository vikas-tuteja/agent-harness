"""Inline-file payload helper.

The /invocations envelope can carry attachments inline as base64. This
helper writes each into ``cfg.paths.uploads`` so the agent's filesystem
tools can read them, and returns the absolute paths it wrote.

Mirrors the per-file behavior of ``artifacts.save_base64`` in the
pre-AgentCore code, but takes a list and returns a list — there is no
HTTP route layer here.
"""
from __future__ import annotations

import base64
import uuid
from pathlib import Path

from .config import PathsCfg


def write_inline_files(paths: PathsCfg, files: list[dict]) -> list[str]:
    """Decode and persist each ``{"name", "content_b64"}`` to uploads dir.

    Bad entries (missing keys, undecodable base64) are skipped silently
    so a single malformed attachment doesn't fail the whole turn.
    """
    if not files:
        return []
    uploads = Path(paths.uploads)
    uploads.mkdir(parents=True, exist_ok=True)

    out: list[str] = []
    for f in files:
        if not isinstance(f, dict):
            continue
        b64 = f.get("content_b64")
        name = f.get("name") or "upload.bin"
        if not isinstance(b64, str) or not b64:
            continue
        try:
            data = base64.b64decode(b64)
        except (ValueError, TypeError):
            continue
        ext = Path(name).suffix
        unique_name = f"{uuid.uuid4().hex[:12]}{ext}"
        dest = uploads / unique_name
        dest.write_bytes(data)
        out.append(str(dest))
    return out
