"""Per-request timing helper.

Records monotonic timestamps under named marks. Used by ``invoke_impl``
to print one structured log line at end of every request, plus an
optional cold-start sub-breakdown the first time a session is built.

Times are stored as monotonic seconds (``time.monotonic()``); deltas are
in seconds, rendered as milliseconds (<1s) or seconds (>=1s).
"""
from __future__ import annotations

import time
from typing import Optional


_COLD_ORDER = (
    "refresh_secrets",
    "apply_skill_env",
    "create_model",
    "build_tools",
    "load_prompt",
    "create_agent",
)


def _fmt(seconds: Optional[float]) -> str:
    """Format a delta as 'NNNms' or 'N.NNs', or '—' if None."""
    if seconds is None:
        return "—"
    if seconds < 1.0:
        return f"{int(round(seconds * 1000))}ms"
    return f"{seconds:.2f}s"


class Stopwatch:
    """Records named time deltas for a single request, in monotonic seconds."""

    def __init__(self, request_id: str) -> None:
        self.request_id = request_id
        self._marks: dict[str, float] = {}

    def mark(self, name: str) -> None:
        """Record a mark. Last write wins if called twice with the same name."""
        self._marks[name] = time.monotonic()

    def has(self, name: str) -> bool:
        return name in self._marks

    def delta(self, a: str, b: str) -> Optional[float]:
        """Return ``b - a`` in seconds, or None if either mark is missing."""
        if a not in self._marks or b not in self._marks:
            return None
        return self._marks[b] - self._marks[a]

    def render(self, *, tool_calls: int, cold_start: bool) -> str:
        """Render the end-of-request line. Format::

            [reqid] ⏱ ttfb=312ms first_token=1.84s tool_calls=2 cold_start=820ms total=4.71s
        """
        ttfb = _fmt(self.delta("recv", "first_event"))
        first_token = _fmt(self.delta("recv", "first_token"))
        total = _fmt(self.delta("recv", "done"))
        parts = [
            f"[{self.request_id}]",
            "⏱",
            f"ttfb={ttfb}",
            f"first_token={first_token}",
            f"tool_calls={tool_calls}",
        ]
        if cold_start:
            parts.append(f"cold_start={_fmt(self.delta('recv', 'agent_built'))}")
        parts.append(f"total={total}")
        return " ".join(parts)

    def render_cold_start(self, sub: dict[str, float]) -> str:
        """Render the one-time cold-start sub-breakdown line.

        ``sub`` maps build-step names to their durations in seconds. Steps
        not present in ``_COLD_ORDER`` are appended at the end in
        insertion order so unknown sub-marks still surface.
        """
        ordered = [k for k in _COLD_ORDER if k in sub]
        ordered += [k for k in sub if k not in _COLD_ORDER]
        body = " ".join(f"{k}={_fmt(sub[k])}" for k in ordered)
        return f"[{self.request_id}] ⏱ cold-start: {body}"
