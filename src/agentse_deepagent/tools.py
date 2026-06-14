"""Built-in LangChain tool registry.

Each entry maps a name (as it appears in deepagents.toml ``[[tools]]``) to
a factory that returns a ``BaseTool``. Adding a new tool means adding one
factory and one registry entry — no dynamic import, no user-supplied
code path.
"""
from __future__ import annotations

from typing import Any, Callable

from langchain_community.tools import DuckDuckGoSearchResults
from langchain_core.tools import BaseTool

from .config import Config


class UnknownToolError(ValueError):
    """Raised when deepagents.toml names a tool not in REGISTRY."""


def _make_web_search(**kwargs: Any) -> BaseTool:
    return DuckDuckGoSearchResults(
        name="web_search",
        description=(
            "Search the web for current information. Use this when "
            "you need up-to-date facts, news, or information not in "
            "your training data."
        ),
        **kwargs,
    )


REGISTRY: dict[str, Callable[..., BaseTool]] = {
    "web_search": _make_web_search,
}


def build_tools(cfg: Config) -> list[BaseTool]:
    """Instantiate every tool named in ``cfg.tools``.

    Raises ``UnknownToolError`` on the first unknown name, listing the
    available names for the developer.
    """
    out: list[BaseTool] = []
    for entry in cfg.tools:
        factory = REGISTRY.get(entry.name)
        if factory is None:
            available = ", ".join(sorted(REGISTRY))
            raise UnknownToolError(
                f"tool {entry.name!r} not registered — available: {available}"
            )
        out.append(factory(**entry.kwargs))
    return out
