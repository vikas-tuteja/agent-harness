from unittest.mock import MagicMock, patch

from langchain_core.messages import AIMessage, HumanMessage

from agentse_deepagent.sessions import (
    SessionStore,
    _build_session_agent,
    _seed_messages,
)


def test_new_session_gets_fresh_id():
    store = SessionStore()
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AGENT1", {})):
        sid1, s1, _ = store.get_or_create(None, cfg=None, model_override=None)
        sid2, s2, _ = store.get_or_create(None, cfg=None, model_override=None)
    assert sid1 != sid2
    assert s1 is not s2
    # New sessions get UUID-shaped string ids (uuid4 hex is 32 lowercase hex chars).
    assert isinstance(sid1, str)
    assert len(sid1) == 32
    assert isinstance(sid2, str)


def test_caller_supplied_uuid_used_verbatim():
    """OpenWebUI passes chat_id from the URL; it should be reused as-is."""
    store = SessionStore()
    supplied = "94bcb6d2-20c0-4c51-b3ce-4525723aba89"
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("A", {})):
        sid, _, _ = store.get_or_create(supplied, cfg=None, model_override=None)
    assert sid == supplied


def test_existing_session_resumed():
    store = SessionStore()
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AG", {})):
        sid, s, _ = store.get_or_create(None, cfg=None, model_override=None)
        s["messages"].append("hello")
    sid2, s2, _ = store.get_or_create(sid, cfg=None, model_override=None)
    assert sid2 == sid
    assert s2["messages"] == ["hello"]


def test_concurrency_guard_blocks_second_request():
    store = SessionStore()
    sid = "94bcb6d2-20c0-4c51-b3ce-4525723aba89"
    assert store.acquire(sid, "req-A") is True
    assert store.acquire(sid, "req-B") is False
    assert store.active_request(sid) == "req-A"
    store.release(sid)
    assert store.acquire(sid, "req-C") is True


def test_has_none_returns_false():
    store = SessionStore()
    assert store.has(None) is False


def test_has_unknown_id_returns_false():
    store = SessionStore()
    assert store.has("no-such-session-id") is False


def test_has_resident_session_returns_true():
    store = SessionStore()
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AG", {})):
        sid, _, _ = store.get_or_create(None, cfg=None, model_override=None)
    assert store.has(sid) is True


def test_drop_removes_session():
    store = SessionStore()
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AG", {})):
        sid, s, _ = store.get_or_create(None, cfg=None, model_override=None)
        s["messages"].append("hello")
    store.drop(sid)
    # Caller-supplied id is reused verbatim, so a dropped id that returns in
    # a later request produces a FRESH (empty) session with the same id.
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AG", {})):
        sid2, s2, _ = store.get_or_create(sid, cfg=None, model_override=None)
    assert sid2 == sid
    assert s2["messages"] == []  # not carried over from the dropped session


def test_session_build_triggers_refresh_secrets():
    """_build_session_agent must call refresh_secrets so each new session
    picks up rotated file-based secrets."""
    fake_cfg = MagicMock(name="cfg")
    fake_refreshed = MagicMock(name="refreshed_cfg")
    fake_cfg.model_copy.return_value = fake_cfg  # not used (no model_override)

    with patch(
        "agentse_deepagent.sessions.refresh_secrets", return_value=fake_refreshed
    ) as spy, patch(
        "agentse_deepagent.sessions.create_model", return_value="M"
    ), patch(
        "agentse_deepagent.sessions.build_tools", return_value=[]
    ), patch(
        "agentse_deepagent.sessions.load_prompt", return_value="P"
    ), patch(
        "agentse_deepagent.sessions.create_agent", return_value="AGENT"
    ) as build_agent:
        agent, _ = _build_session_agent(fake_cfg, model_override=None)

    spy.assert_called_once_with(fake_cfg)
    # create_agent must receive the refreshed cfg, not the original.
    assert build_agent.call_args.args[0] is fake_refreshed
    assert agent == "AGENT"


# ── History hydration ────────────────────────────────────────────────


def test_history_seeds_new_session():
    store = SessionStore()
    history = [
        {"role": "user", "content": "Pick a number 1-100"},
        {"role": "assistant", "content": "Got it."},
        {"role": "user", "content": "Hint?"},
        {"role": "assistant", "content": "Even."},
    ]
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AG", {})):
        sid, s, _ = store.get_or_create(
            "chat-uuid-1", cfg=None, model_override=None, history=history
        )
    assert sid == "chat-uuid-1"
    msgs = s["messages"]
    assert len(msgs) == 4
    assert isinstance(msgs[0], HumanMessage) and msgs[0].content == "Pick a number 1-100"
    assert isinstance(msgs[1], AIMessage) and msgs[1].content == "Got it."
    assert isinstance(msgs[2], HumanMessage)
    assert isinstance(msgs[3], AIMessage)


def test_history_ignored_on_cache_hit():
    """Once a session is in the store, history must not overwrite it."""
    store = SessionStore()
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AG", {})):
        sid, s, _ = store.get_or_create(
            "chat-uuid-2", cfg=None, model_override=None,
            history=[{"role": "user", "content": "first"}],
        )
    s["messages"].append("LIVE-DATA")  # simulate the live agent state
    # Second call with different history must NOT touch the existing list.
    sid2, s2, _ = store.get_or_create(
        "chat-uuid-2", cfg=None, model_override=None,
        history=[{"role": "user", "content": "DIFFERENT"}],
    )
    assert sid2 == "chat-uuid-2"
    assert s2 is s
    assert "LIVE-DATA" in s2["messages"]
    # Original seed survived, new history was ignored.
    assert any(
        getattr(m, "content", None) == "first" for m in s2["messages"]
    )
    assert not any(
        getattr(m, "content", None) == "DIFFERENT" for m in s2["messages"]
    )


def test_history_none_or_empty_no_op():
    store = SessionStore()
    with patch("agentse_deepagent.sessions._build_session_agent", return_value=("AG", {})):
        _, s_none, _ = store.get_or_create(
            "c-none", cfg=None, model_override=None, history=None
        )
        _, s_empty, _ = store.get_or_create(
            "c-empty", cfg=None, model_override=None, history=[]
        )
    assert s_none["messages"] == []
    assert s_empty["messages"] == []


def test_seed_messages_skips_unknown_roles():
    seeded = _seed_messages([
        {"role": "system", "content": "ignore me"},
        {"role": "tool", "content": "also skip"},
        {"role": "user", "content": "keep me"},
    ])
    assert len(seeded) == 1
    assert isinstance(seeded[0], HumanMessage)
    assert seeded[0].content == "keep me"


def test_seed_messages_skips_empty_content():
    seeded = _seed_messages([
        {"role": "user", "content": ""},
        {"role": "user", "content": "   "},
        {"role": "assistant", "content": "ok"},
    ])
    assert len(seeded) == 1
    assert isinstance(seeded[0], AIMessage)


def test_build_session_agent_returns_timings():
    """_build_session_agent must return (agent, build_timings) where
    build_timings has one positive duration per build step."""
    fake_cfg = MagicMock(name="cfg")

    with patch(
        "agentse_deepagent.sessions.refresh_secrets", return_value=fake_cfg
    ), patch(
        "agentse_deepagent.sessions.apply_skill_env"
    ), patch(
        "agentse_deepagent.sessions.create_model", return_value="M"
    ), patch(
        "agentse_deepagent.sessions.build_tools", return_value=[]
    ), patch(
        "agentse_deepagent.sessions.load_prompt", return_value="P"
    ), patch(
        "agentse_deepagent.sessions.create_agent", return_value="AGENT"
    ):
        agent, timings = _build_session_agent(fake_cfg, model_override=None)

    assert agent == "AGENT"
    assert isinstance(timings, dict)
    expected_keys = {
        "refresh_secrets",
        "apply_skill_env",
        "create_model",
        "build_tools",
        "load_prompt",
        "create_agent",
    }
    assert set(timings.keys()) == expected_keys
    for k, v in timings.items():
        assert v >= 0.0, f"timing for {k} must be non-negative, got {v}"


def test_get_or_create_returns_build_timings_on_cold_start():
    """First call for a new sid returns the build_timings dict; subsequent
    calls for the same sid return None (no cold start)."""
    store = SessionStore()
    fake_timings = {
        "refresh_secrets": 0.18,
        "apply_skill_env": 0.004,
        "create_model": 0.022,
        "build_tools": 0.008,
        "load_prompt": 0.012,
        "create_agent": 0.594,
    }
    with patch(
        "agentse_deepagent.sessions._build_session_agent",
        return_value=("AG", fake_timings),
    ):
        sid, s, build_timings = store.get_or_create(
            "chat-cold", cfg=MagicMock(), model_override=None,
        )
    assert build_timings == fake_timings

    # Second call for same sid: no rebuild, no timings.
    sid2, s2, build_timings2 = store.get_or_create(
        "chat-cold", cfg=MagicMock(), model_override=None,
    )
    assert build_timings2 is None
    assert s2 is s
