import json
from pathlib import Path

from app.section_prompts import section_instructions, section_prompt_registry


def test_section_prompt_registry_covers_all_authored_a3_sections():
    authored = set(json.loads((Path(__file__).resolve().parents[1] / "blueprints/agents/A3/persona.json")
                              .read_text(encoding="utf-8"))["sections"])
    configured = set(section_prompt_registry()["sections"])
    assert authored <= configured
    for section in authored:
        prompt = section_prompt_registry()["sections"][section]
        assert prompt["instructions"].strip()
        assert prompt["acceptance_criteria"]


def test_section_prompt_composition_is_scoped_to_requested_sections():
    prompt = section_instructions(["rules", "database"])
    assert "### rules" in prompt
    assert "### database" in prompt
    assert "### programs" not in prompt
    assert "Acceptance criteria:" in prompt
