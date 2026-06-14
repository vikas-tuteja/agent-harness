"""Tests for the Stopwatch helper used by the entrypoint timing line."""
from __future__ import annotations

import time

from agentse_deepagent.timing import Stopwatch


def test_marks_record_in_order():
    sw = Stopwatch("req-1")
    sw.mark("recv")
    time.sleep(0.001)
    sw.mark("done")
    assert sw.delta("recv", "done") > 0


def test_delta_missing_marks_returns_none():
    sw = Stopwatch("req-2")
    sw.mark("recv")
    assert sw.delta("recv", "first_token") is None
    assert sw.delta("nope", "done") is None


def test_render_basic_line_includes_request_id_and_total():
    sw = Stopwatch("abc12345")
    sw.mark("recv")
    sw.mark("first_event")
    sw.mark("first_token")
    sw.mark("done")
    out = sw.render(tool_calls=2, cold_start=False)
    assert "[abc12345]" in out
    assert "⏱" in out
    assert "ttfb=" in out
    assert "first_token=" in out
    assert "tool_calls=2" in out
    assert "total=" in out
    # cold_start omitted when False
    assert "cold_start=" not in out


def test_render_includes_cold_start_when_set():
    sw = Stopwatch("abc12345")
    sw.mark("recv")
    sw.mark("agent_built")
    sw.mark("first_event")
    sw.mark("first_token")
    sw.mark("done")
    out = sw.render(tool_calls=0, cold_start=True)
    assert "cold_start=" in out


def test_render_missing_marks_emits_dash():
    sw = Stopwatch("abc12345")
    sw.mark("recv")
    sw.mark("done")  # no first_event / first_token
    out = sw.render(tool_calls=0, cold_start=False)
    assert "ttfb=—" in out
    assert "first_token=—" in out


def test_render_cold_start_breakdown_orders_keys():
    sw = Stopwatch("abc12345")
    sub = {
        "refresh_secrets": 0.180,
        "apply_skill_env": 0.004,
        "create_model": 0.022,
        "build_tools": 0.008,
        "load_prompt": 0.012,
        "create_agent": 0.594,
    }
    out = sw.render_cold_start(sub)
    assert "[abc12345]" in out
    assert "cold-start:" in out
    assert "refresh_secrets=180ms" in out
    assert "create_agent=594ms" in out
    # Ordering: refresh_secrets first, create_agent last
    assert out.index("refresh_secrets") < out.index("create_agent")


def test_fmt_boundary_thresholds():
    """_fmt rendering boundaries: None→—, <1s→ms, ≥1s→Ns."""
    from agentse_deepagent.timing import _fmt
    assert _fmt(None) == "—"
    assert _fmt(0.0) == "0ms"
    assert _fmt(0.001) == "1ms"
    assert _fmt(0.9994) == "999ms"
    assert _fmt(0.9995) == "1000ms"   # rounding stays in ms branch (< 1.0)
    assert _fmt(1.0) == "1.00s"
    assert _fmt(2.5) == "2.50s"
