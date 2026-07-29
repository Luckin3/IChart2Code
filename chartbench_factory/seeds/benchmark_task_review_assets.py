from __future__ import annotations

import json
from pathlib import Path
from typing import Any


DESCRIPTION_PATH = Path("benchmark/descriptions/canonical_377_descriptions.jsonl")
PUBLIC_TASK_ROOT = Path("benchmark/tasks")
RUBRIC_ROOT = Path("benchmark/rubrics")


def build_seed_benchmark_review_assets(repo_root: str | Path, seed_id: str) -> dict[str, Any]:
    repo_root = Path(repo_root)
    descriptions = _load_descriptions(repo_root)
    seed_rows = [row for row in descriptions if str(row.get("task_id", "")).startswith(f"{seed_id}_d")]
    seed_rows.sort(key=lambda row: str(row["task_id"]))

    public_rows = [_public_task_input(repo_root, seed_id, row) for row in seed_rows]
    rubric_bundle = {
        "seed_id": seed_id,
        "task_count": len(seed_rows),
        "tasks": {
            str(row["task_id"]): _rubric_for_task(row)
            for row in seed_rows
        },
    }

    public_path = repo_root / PUBLIC_TASK_ROOT / f"{seed_id}.public.jsonl"
    rubric_path = repo_root / RUBRIC_ROOT / f"{seed_id}.rubrics.v2.json"
    public_path.parent.mkdir(parents=True, exist_ok=True)
    rubric_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in public_rows) + ("\n" if public_rows else ""),
        encoding="utf-8",
    )
    rubric_path.write_text(json.dumps(rubric_bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "seed_id": seed_id,
        "task_count": len(seed_rows),
        "public_tasks_path": public_path.relative_to(repo_root).as_posix(),
        "rubrics_path": rubric_path.relative_to(repo_root).as_posix(),
    }


def load_seed_benchmark_review_assets(repo_root: str | Path, seed_id: str) -> dict[str, dict[str, Any]]:
    repo_root = Path(repo_root)
    public_path = repo_root / PUBLIC_TASK_ROOT / f"{seed_id}.public.jsonl"
    rubric_v2_path = repo_root / RUBRIC_ROOT / f"{seed_id}.rubrics.v2.json"
    if not public_path.is_file() or not rubric_v2_path.is_file():
        build_seed_benchmark_review_assets(repo_root, seed_id)

    public_by_task: dict[str, dict[str, Any]] = {}
    if public_path.is_file():
        for line in public_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            public_by_task[str(row["task_id"])] = row

    rubric_by_task: dict[str, Any] = {}
    if rubric_v2_path.is_file():
        rubric_payload = json.loads(rubric_v2_path.read_text(encoding="utf-8"))
        tasks = rubric_payload.get("tasks", {})
        if isinstance(tasks, dict):
            rubric_by_task = {str(task_id): rubric for task_id, rubric in tasks.items() if isinstance(rubric, dict)}

    return {
        "public_tasks": public_by_task,
        "rubrics": rubric_by_task,
    }


def _load_descriptions(repo_root: Path) -> list[dict[str, Any]]:
    path = repo_root / DESCRIPTION_PATH
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _public_task_input(repo_root: Path, seed_id: str, row: dict[str, Any]) -> dict[str, Any]:
    task_id = str(row["task_id"])
    spec = _load_derived_spec(repo_root, task_id)
    reference_generation = spec.get("reference_generation") or {}
    viewport = reference_generation.get("viewport") or {"width": 1200, "height": 900}
    container = reference_generation.get("container") or {"width": 900, "height": 600}
    reference_screenshot = repo_root / "artifacts" / "benchmark" / "canonical" / task_id / "reference.png"
    if not reference_screenshot.is_file():
        reference_screenshot = repo_root / str(row.get("canonical_png", ""))

    return {
        "task_id": task_id,
        "data_files": [str(path) for path in row.get("data_files", [])],
        "reference_screenshot": _relpath(reference_screenshot, repo_root),
        "viewport": {
            "width": int(viewport.get("width", 1200)),
            "height": int(viewport.get("height", 900)),
        },
        "container": {
            "width": int(container.get("width", 900)),
            "height": int(container.get("height", 600)),
        },
        "instruction": _instruction_from_description(row),
    }


def _instruction_from_description(row: dict[str, Any]) -> str:
    interactions = row.get("interactions") or []
    interaction_lines = []
    for index, interaction in enumerate(interactions, start=1):
        trigger = str(interaction.get("trigger") or "interact with")
        target = str(interaction.get("target") or "the chart")
        expected = _normalize_interaction_expected_effect(interaction)
        interaction_type = str(interaction.get("type") or "interaction")
        interaction_lines.append(f"{index}. {interaction_type}: {trigger} {target}. Expected effect: {expected}")
    if not interaction_lines:
        interaction_lines.append("No additional interactive behavior is required beyond the default chart behavior.")

    return "\n\n".join(
        [
            "Create an executable interactive web chart using the provided data file, while matching the visual characteristics of the reference screenshot.",
            "Interaction requirements:\n" + "\n".join(interaction_lines),
            f"Default state:\n{row.get('default_state') or 'Render the chart in the default state shown by the reference screenshot, with no transient hover state active.'}",
            "Output requirements:\nReturn a self-contained HTML file with embedded JavaScript that runs offline in a browser and fits the specified viewport/container.",
        ]
    )


def _normalize_interaction_expected_effect(interaction: dict[str, Any]) -> str:
    interaction_type = str(interaction.get("type") or "").lower()
    trigger = str(interaction.get("trigger") or "").lower()
    target = str(interaction.get("target") or "").lower()
    expected = str(interaction.get("expected_effect") or "update the chart as specified.")
    if interaction_type == "tooltip" and trigger == "hover" and target in {"bar_item", "bar_mark", "bar"}:
        return "Hovering over a bar highlights the active bar/category and shows a tooltip for the hovered bar."
    if interaction_type == "tooltip" and trigger == "hover" and target in {"slice", "arc", "pie_slice"}:
        return "Hovering over a slice highlights the active slice and shows a tooltip with the hovered slice label, value, and percentage."
    return expected


def _rubric_for_task(row: dict[str, Any]) -> dict[str, Any]:
    interactions = row.get("interactions") or []
    return {
        "executability_checks": [
            {
                "id": "exec_loads_offline",
                "category": "executability",
                "question": "Does the submitted HTML load offline without runtime errors?",
                "expected_effect": "The HTML should open in a browser, avoid remote runtime dependencies, reach a ready state, and render within the specified viewport/container.",
                "evidence": ["browser_console_log", "network_log", "generated_default_screenshot"],
                "score_type": "binary",
                "severity_if_failed": "critical",
            }
        ],
        "data_fidelity_rubric": [
            {
                "id": "data_values_and_categories_match",
                "category": "data_fidelity",
                "question": "Does the chart use the categories, values, time ranges, and ordering from the provided data file?",
                "expected_effect": "Visible marks, labels, series, and any aggregation should correspond to the provided data file rather than fabricated or stale data.",
                "evidence": ["data_summary", "generated_default_screenshot", "extracted_chart_text"],
                "score_type": "ordinal_0_3",
                "severity_if_failed": "major",
            }
        ],
        "static_visual_correctness_rubric": [
            {
                "id": "static_matches_reference_visual_characteristics",
                "category": "static_visual_correctness",
                "question": "Does the default screenshot match the main visual characteristics of the reference screenshot?",
                "expected_effect": "The generated chart should preserve the reference screenshot's chart form, layout balance, mark style, label hierarchy, and default-state composition while using the provided data.",
                "evidence": ["reference_screenshot", "generated_default_screenshot"],
                "score_type": "ordinal_0_3",
                "severity_if_failed": "major",
            },
            {
                "id": "static_readable_without_overlap",
                "category": "static_visual_correctness",
                "question": "Are labels, legends, axes, annotations, and controls readable without severe overlap or clipping?",
                "expected_effect": "Important text and marks should remain visible, readable, and inside the chart container in the default screenshot.",
                "evidence": ["generated_default_screenshot"],
                "score_type": "ordinal_0_3",
                "severity_if_failed": "major",
            },
        ],
        "interaction_correctness_rubric": [
            _interaction_rubric_item(interaction, index)
            for index, interaction in enumerate(interactions, start=1)
        ],
    }


def _interaction_rubric_item(interaction: dict[str, Any], index: int) -> dict[str, Any]:
    interaction_type = str(interaction.get("type") or "interaction")
    trigger = str(interaction.get("trigger") or "interact with")
    target = str(interaction.get("target") or "chart")
    expected = str(interaction.get("expected_effect") or "The chart should update according to the task instruction.")
    return {
        "id": f"interaction_{index:02d}_{interaction_type}",
        "category": "interaction_correctness",
        "question": f"Does the {interaction_type} interaction work when the evaluator performs '{trigger}' on '{target}'?",
        "expected_effect": expected,
        "evidence": ["before_interaction_screenshot", "after_interaction_screenshot", "playwright_action_log", "console_errors"],
        "score_type": "binary",
        "severity_if_failed": "major" if interaction.get("importance") == "required" else "minor",
    }


def _load_derived_spec(repo_root: Path, task_id: str) -> dict[str, Any]:
    seed_id = task_id.split("_d")[0]
    path = repo_root / "artifacts" / "derived" / seed_id / task_id / "derived_task_spec.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return path.as_posix()
