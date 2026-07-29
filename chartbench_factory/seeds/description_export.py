from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from chartbench_factory.benchmark_metadata import assess_intrinsic_difficulty, display_task_id


DEFAULT_OUTPUT_PATH = Path("benchmark/descriptions/canonical_377_descriptions.jsonl")
DEFAULT_SCHEMA_PATH = Path("benchmark/descriptions/description_schema.json")
MANIFEST_PATH = Path("benchmark/canonical/canonical_377_batch_manifest.json")


def export_benchmark_descriptions(
    *,
    repo_root: Path,
    output_path: str | Path | None = None,
    schema_path: str | Path | None = None,
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    manifest_path = repo_root / MANIFEST_PATH
    manifest = _read_json(manifest_path)
    task_ids = list(manifest.get("task_ids") or [])
    if not task_ids:
        raise ValueError(f"No task_ids found in manifest: {manifest_path}")

    rows = [_build_description_row(repo_root, task_id) for task_id in task_ids]

    resolved_output = repo_root / (Path(output_path) if output_path else DEFAULT_OUTPUT_PATH)
    if Path(output_path or DEFAULT_OUTPUT_PATH).is_absolute():
        resolved_output = Path(output_path or DEFAULT_OUTPUT_PATH)
    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    resolved_output.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows) + "\n",
        encoding="utf-8",
    )

    resolved_schema = repo_root / (Path(schema_path) if schema_path else DEFAULT_SCHEMA_PATH)
    if Path(schema_path or DEFAULT_SCHEMA_PATH).is_absolute():
        resolved_schema = Path(schema_path or DEFAULT_SCHEMA_PATH)
    resolved_schema.parent.mkdir(parents=True, exist_ok=True)
    if not resolved_schema.exists():
        resolved_schema.write_text(json.dumps(_description_schema(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "task_count": len(task_ids),
        "description_count": len(rows),
        "output_path": _relpath(resolved_output, repo_root),
        "schema_path": _relpath(resolved_schema, repo_root),
    }


def _build_description_row(repo_root: Path, task_id: str) -> dict[str, Any]:
    spec_path = _derived_spec_path(repo_root, task_id)
    spec = _read_json(spec_path)
    derived_spec = spec.get("derived_spec") or {}
    visual_spec = derived_spec.get("visual_spec") or {}
    data_spec = derived_spec.get("data_spec") or {}
    interaction_spec = derived_spec.get("interaction_spec") or {}
    quality_spec = derived_spec.get("quality_spec") or {}
    assets = spec.get("derived_assets") or {}
    public_task = _public_task(repo_root, task_id)
    rubric_task = _rubric_task(repo_root, task_id)

    visible_text = visual_spec.get("visible_text") or {}
    title = str(visible_text.get("title") or "").strip()
    chart_form = str(visual_spec.get("chart_form") or "chart").strip()
    data_family = str(data_spec.get("data_family") or "unspecified").strip()
    interactions = [
        _interaction_row(item)
        for item in interaction_spec.get("interactions", [])
        if isinstance(item, dict)
    ]
    default_state = str(interaction_spec.get("default_state") or "").strip()

    row = {
        "task_id": task_id,
        "benchmark_task_id": display_task_id(task_id),
        "legacy_task_id": task_id,
        "parent_seed_id": str(spec.get("parent_seed_id") or ""),
        "chart_form": chart_form,
        "layout": str(visual_spec.get("layout") or ""),
        "data_family": data_family,
        "title": title,
        "visual_target": _visual_target(title=title, chart_form=chart_form, visual_spec=visual_spec),
        "default_state": default_state or f"Render the {chart_form} chart in its default state.",
        "interactions": interactions,
        "interaction_text": _interaction_text(interactions),
        "instruction_summary": str(spec.get("instruction_summary") or ""),
        "expected_output_type": "interactive_chart",
        "canonical_html": _asset_path(assets, "reference_candidate_html", task_id, "reference_candidate.html"),
        "canonical_png": _asset_path(assets, "reference_candidate_image", task_id, "reference_candidate.png"),
        "data_files": [str(path) for path in assets.get("data_files", [])],
        "source_spec": _relpath(spec_path, repo_root),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    row["difficulty"] = assess_intrinsic_difficulty(
        public_task=public_task, rubric_task=rubric_task, description=row
    ).to_dict()
    return row


def _public_task(repo_root: Path, task_id: str) -> dict[str, Any]:
    path = repo_root / "artifacts" / "benchmark" / "tasks" / f"{task_id.split('_d')[0]}.public.jsonl"
    return next(row for row in (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()) if row["task_id"] == task_id)


def _rubric_task(repo_root: Path, task_id: str) -> dict[str, Any]:
    path = repo_root / "artifacts" / "benchmark" / "rubrics" / f"{task_id.split('_d')[0]}.rubrics.v2.json"
    return _read_json(path)["tasks"][task_id]


def _interaction_row(item: dict[str, Any]) -> dict[str, str]:
    return {
        "type": str(item.get("type") or ""),
        "trigger": str(item.get("trigger") or ""),
        "target": str(item.get("target") or ""),
        "expected_effect": str(item.get("expected_effect") or ""),
        "importance": str(item.get("importance") or ""),
    }


def _interaction_text(interactions: list[dict[str, str]]) -> str:
    if not interactions:
        return "No explicit interaction is specified; render the chart in the canonical default state."
    parts = []
    for item in interactions:
        action = " ".join(part for part in [item["trigger"], item["target"]] if part)
        effect = item["expected_effect"] or "updates the chart state as specified."
        kind = item["type"] or "interaction"
        parts.append(f"{kind}: {action} -> {effect}")
    return "; ".join(parts)


def _visual_target(*, title: str, chart_form: str, visual_spec: dict[str, Any]) -> str:
    constraints = visual_spec.get("style_constraints") or []
    layout = str(visual_spec.get("layout") or "single_view")
    lead = f"Render a {chart_form} chart"
    if title:
        lead += f" titled '{title}'"
    lead += f" using the {layout} layout."
    if constraints:
        lead += " " + str(constraints[0])
    return lead


def _asset_path(assets: dict[str, Any], key: str, task_id: str, filename: str) -> str:
    return str(assets.get(key) or Path("artifacts") / "benchmark" / "canonical" / task_id / filename).replace("\\", "/")


def _derived_spec_path(repo_root: Path, task_id: str) -> Path:
    seed_id = task_id[:9]
    return repo_root / "artifacts" / "derived" / seed_id / task_id / "derived_task_spec.json"


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return path.as_posix()


def _description_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "task_id",
            "benchmark_task_id",
            "legacy_task_id",
            "chart_form",
            "data_family",
            "visual_target",
            "default_state",
            "interactions",
            "interaction_text",
            "canonical_html",
            "canonical_png",
            "data_files",
        ],
        "properties": {
            "task_id": {"type": "string"},
            "benchmark_task_id": {"type": "string"},
            "legacy_task_id": {"type": "string"},
            "parent_seed_id": {"type": "string"},
            "chart_form": {"type": "string"},
            "layout": {"type": "string"},
            "data_family": {"type": "string"},
            "title": {"type": "string"},
            "visual_target": {"type": "string"},
            "default_state": {"type": "string"},
            "interactions": {"type": "array", "items": {"type": "object"}},
            "interaction_text": {"type": "string"},
            "instruction_summary": {"type": "string"},
            "expected_output_type": {"type": "string"},
            "difficulty": {"type": "object"},
            "canonical_html": {"type": "string"},
            "canonical_png": {"type": "string"},
            "data_files": {"type": "array", "items": {"type": "string"}},
            "source_spec": {"type": "string"},
            "generated_at": {"type": "string"},
        },
    }
