"""Versioned, section-specific A3 authoring instructions."""
import json
from functools import lru_cache

from .config import ROOT


@lru_cache(maxsize=1)
def section_prompt_registry():
    path = ROOT / "blueprints" / "agents" / "A3" / "section-prompts.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "a3-section-prompts/v1" or not isinstance(data.get("sections"), dict):
        raise ValueError("A3 section prompt registry has an unsupported schema.")
    for name, prompt in data["sections"].items():
        if not isinstance(prompt.get("instructions"), str) or not prompt["instructions"].strip():
            raise ValueError(f"A3 section prompt {name} has no instructions.")
        if not isinstance(prompt.get("acceptance_criteria"), list) or not prompt["acceptance_criteria"]:
            raise ValueError(f"A3 section prompt {name} has no acceptance criteria.")
    return data


def section_instructions(sections):
    registry = section_prompt_registry()["sections"]
    blocks = []
    for section in sections:
        if section not in registry:
            continue
        entry = registry[section]
        criteria = "\n".join(f"- {item}" for item in entry["acceptance_criteria"])
        blocks.append(f"### {section}\n{entry['instructions'].strip()}\nAcceptance criteria:\n{criteria}")
    return "Section-specific instructions and acceptance criteria:\n\n" + "\n\n".join(blocks) if blocks else ""
