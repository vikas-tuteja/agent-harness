from agentse_deepagent.prompt import load_prompt
from tests.test_model import _cfg


TEMPLATE = """\
# Agent Operating Manual

Read inputs from {UPLOADS}. Write outputs to {OUTPUTS}.
Scratch tool output in {TOOL_RESULTS}. Working in {HOME}.

## Persona

{PERSONA_BLOCK}

## Environment

{RUNTIME_BLOCK}
"""


def test_load_prompt_fills_path_placeholders(tmp_path):
    prompt_file = tmp_path / "AGENTS.md"
    prompt_file.write_text(TEMPLATE, encoding="utf-8")
    cfg = _cfg()
    cfg.agent.prompt_file = str(prompt_file)

    text = load_prompt(cfg)
    # Path placeholders are filled from cfg.paths (not hardcoded).
    assert "/work/uploads" in text
    assert "/work/outputs" in text
    assert "/work/tool_results" in text
    assert "/work" in text
    # No unresolved placeholders remain.
    for ph in (
        "{HOME}", "{UPLOADS}", "{OUTPUTS}", "{TOOL_RESULTS}",
        "{PERSONA_BLOCK}", "{RUNTIME_BLOCK}",
    ):
        assert ph not in text, f"placeholder {ph} not substituted"


def test_load_prompt_runtime_block_lists_all_three_skills_roots(tmp_path):
    from agentse_deepagent.config import ToolCfg

    prompt_file = tmp_path / "AGENTS.md"
    prompt_file.write_text(TEMPLATE, encoding="utf-8")
    cfg = _cfg()
    cfg.agent.prompt_file = str(prompt_file)
    cfg.paths.skills_shared = "/mnt/skills-shared"
    cfg.paths.skills_agent = "/mnt/skills-agent"
    cfg.paths.skills_scratchpad = "/work/skills-scratchpad"
    cfg.tools = [ToolCfg(name="web_search")]

    text = load_prompt(cfg)
    # All three roots appear in the runtime block.
    assert "/mnt/skills-shared" in text
    assert "/mnt/skills-agent" in text
    assert "/work/skills-scratchpad" in text
    # Role labels tell the agent which is read-only vs writable.
    assert "shared" in text
    assert "scratchpad" in text
    # Tool names surface.
    assert "web_search" in text
    # Blueprint uses LocalShellBackend only.
    assert "Linux Docker container" in text
    assert "sandbox" not in text.lower()


def test_load_prompt_persona_default_uses_agent_name(tmp_path):
    prompt_file = tmp_path / "AGENTS.md"
    prompt_file.write_text("Persona:\n{PERSONA_BLOCK}\n", encoding="utf-8")
    cfg = _cfg()
    cfg.agent.prompt_file = str(prompt_file)
    cfg.agent.name = "Deep Agent"
    cfg.agent.persona = ""

    text = load_prompt(cfg)
    assert "Deep Agent" in text


def test_load_prompt_persona_override(tmp_path):
    prompt_file = tmp_path / "AGENTS.md"
    prompt_file.write_text("Persona:\n{PERSONA_BLOCK}\n", encoding="utf-8")
    cfg = _cfg()
    cfg.agent.prompt_file = str(prompt_file)
    cfg.agent.persona = "You are a terse SRE. Evidence beats opinion."

    text = load_prompt(cfg)
    assert "terse SRE" in text


def test_load_prompt_does_not_touch_unknown_braces(tmp_path):
    # Any `{literal}` that isn't in the substitution map must pass through
    # untouched, so template examples with `{'command': 'ls'}` etc. survive.
    body = "Call execute({'command': 'ls'}) in {HOME}.\n"
    prompt_file = tmp_path / "AGENTS.md"
    prompt_file.write_text(body, encoding="utf-8")
    cfg = _cfg()
    cfg.agent.prompt_file = str(prompt_file)

    text = load_prompt(cfg)
    assert "{'command': 'ls'}" in text
    assert "{HOME}" not in text


def test_system_prompt_ref_overrides_baked(tmp_path, monkeypatch, minimal_cfg):
    mounted = tmp_path / "system-prompt.md"
    mounted.write_text("MOUNTED PROMPT {PERSONA_BLOCK}", encoding="utf-8")
    monkeypatch.setenv("SYSTEM_PROMPT_REF", str(mounted))
    rendered = load_prompt(minimal_cfg)
    assert rendered.startswith("MOUNTED PROMPT")


def test_system_prompt_falls_back_to_baked(monkeypatch, minimal_cfg):
    monkeypatch.delenv("SYSTEM_PROMPT_REF", raising=False)
    rendered = load_prompt(minimal_cfg)   # minimal_cfg.agent.prompt_file = ./AGENTS.md
    assert rendered  # baked AGENTS.md content rendered
    # Verify the content actually came from the baked AGENTS.md (stable heading).
    assert "autonomous agent operating in a Linux container" in rendered


def test_system_prompt_ref_unreadable_falls_back_to_baked(tmp_path, monkeypatch, minimal_cfg):
    monkeypatch.setenv("SYSTEM_PROMPT_REF", str(tmp_path / "does-not-exist.md"))
    rendered = load_prompt(minimal_cfg)
    assert rendered  # fell back to baked AGENTS.md
    # Verify the content actually came from the baked AGENTS.md (stable heading).
    assert "autonomous agent operating in a Linux container" in rendered
