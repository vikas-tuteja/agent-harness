"""Tests for _session_paths helper in entrypoint.py."""
from agentse_deepagent.config import PathsCfg


def _make_paths(base: str = "/mnt/work") -> PathsCfg:
    return PathsCfg(
        home=base,
        uploads=f"{base}/uploads",
        outputs=f"{base}/outputs",
        tool_results=f"{base}/tool_results",
        artifact_root=base,
        skills_shared="/skills",
        skills_agent="/skills",
        skills_scratchpad=f"{base}/skills-scratchpad",
    )


def test_session_paths_scopes_home():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.home == "/mnt/work/abc-123"


def test_session_paths_scopes_uploads():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.uploads == "/mnt/work/abc-123/uploads"


def test_session_paths_scopes_outputs():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.outputs == "/mnt/work/abc-123/outputs"


def test_session_paths_scopes_tool_results():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.tool_results == "/mnt/work/abc-123/tool_results"


def test_session_paths_scopes_artifact_root():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.artifact_root == "/mnt/work/abc-123"


def test_session_paths_scopes_scratchpad():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.skills_scratchpad == "/mnt/work/abc-123/skills-scratchpad"


def test_session_paths_does_not_scope_shared_skills():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.skills_shared == "/skills"
    assert sp.skills_agent == "/skills"


def test_session_paths_returns_new_instance():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp is not paths
    assert paths.home == "/mnt/work"
