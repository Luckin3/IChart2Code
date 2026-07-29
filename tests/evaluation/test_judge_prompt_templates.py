from __future__ import annotations

from pathlib import Path

from chartbench_factory.evaluation import prompt_templates
from chartbench_factory.evaluation.gui_agentic_resolver import build_gui_agentic_resolver_prompt
from chartbench_factory.evaluation.interaction_judge import build_interaction_judge_prompt
from chartbench_factory.evaluation.static_visual_judge import build_static_visual_judge_prompt


def test_static_visual_judge_prompt_is_loaded_from_template_file(tmp_path: Path, monkeypatch) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "static_visual_judge.txt").write_text(
        "STATIC TEMPLATE {{task_id}} {{rubric_items}}", encoding="utf-8"
    )
    monkeypatch.setattr(prompt_templates, "PROMPT_DIR", prompts)

    prompt = build_static_visual_judge_prompt(
        {
            "task_id": "seed_9999_d01",
            "instruction": "Default state.",
            "evidence": {},
            "items": [{"item_id": "static_title", "item": "title", "aspect": "text", "expected": "visible"}],
        }
    )

    assert prompt.startswith("STATIC TEMPLATE seed_9999_d01")
    assert "static_title" in prompt


def test_interaction_judge_prompt_is_loaded_from_template_file(tmp_path: Path, monkeypatch) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "interaction_judge.txt").write_text(
        "INTERACTION TEMPLATE {{task_id}} {{image_order}} {{actions}} {{rubric_items}}",
        encoding="utf-8",
    )
    monkeypatch.setattr(prompt_templates, "PROMPT_DIR", prompts)

    prompt = build_interaction_judge_prompt(
        {
            "task_id": "seed_9999_d01",
            "instruction": "Hover a bar.",
            "candidate_html": "candidate.html",
            "actions": [
                {
                    "action_id": "interaction_action_001",
                    "trigger": "hover",
                    "target": "bar_item",
                    "before_screenshot": "before.png",
                }
            ],
            "items": [{"item_id": "interaction_hover_bar", "action_id": "interaction_action_001"}],
        }
    )

    assert prompt.startswith("INTERACTION TEMPLATE seed_9999_d01")
    assert "interaction_action_001 before_screenshot" in prompt
    assert "interaction_hover_bar" in prompt


def test_gui_agentic_resolver_prompt_is_loaded_from_template_file(tmp_path: Path, monkeypatch) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "gui_agentic_resolver.txt").write_text(
        "GUI TEMPLATE {{task_id}} {{action}} {{candidate_code_summary}}", encoding="utf-8"
    )
    monkeypatch.setattr(prompt_templates, "PROMPT_DIR", prompts)

    prompt = build_gui_agentic_resolver_prompt(
        task={"task_id": "seed_9999_d01", "instruction": "Click a node."},
        action={"action_id": "interaction_action_001", "trigger": "click", "target": "node_item"},
        candidate_html_path=tmp_path / "candidate.html",
        candidate_code_summary="<div id='chart'></div>",
    )

    assert prompt.startswith("GUI TEMPLATE seed_9999_d01")
    assert "node_item" in prompt
    assert "<div id='chart'></div>" in prompt
