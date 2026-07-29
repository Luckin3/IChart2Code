from __future__ import annotations

from pathlib import Path


PROMPT_ROOT = Path(__file__).resolve().parent / "prompts"


def render_prompt(name: str, replacements: dict[str, str]) -> str:
    template = (PROMPT_ROOT / name).read_text(encoding="utf-8")
    for key, value in replacements.items():
        template = template.replace("{{" + key + "}}", value)
    return template
