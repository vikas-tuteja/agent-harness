import pytest

from agentse_deepagent.tools import REGISTRY, UnknownToolError, build_tools
from tests.test_model import _cfg  # reuse helper


def test_web_search_registered():
    assert "web_search" in REGISTRY


def test_build_tools_builds_web_search():
    cfg = _cfg(tools=[{"name": "web_search"}])
    tools = build_tools(cfg)
    assert len(tools) == 1
    assert tools[0].name == "web_search"


def test_build_tools_unknown_name_raises():
    cfg = _cfg(tools=[{"name": "not_a_real_tool"}])
    with pytest.raises(UnknownToolError, match="not_a_real_tool"):
        build_tools(cfg)


def test_build_tools_empty_list():
    cfg = _cfg(tools=[])
    assert build_tools(cfg) == []
