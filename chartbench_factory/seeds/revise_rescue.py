from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from copy import deepcopy
from datetime import date
from pathlib import Path
from statistics import median
from typing import Any

from openpyxl import Workbook
from openpyxl import load_workbook

from chartbench_factory.seeds.difficulty import compute_difficulty_assessment


TRANSFORM_LABELS: dict[tuple[str, str], list[dict[str, str]]] = {
    ("time_series", "style"): [
        {"name": "rolling_average", "title_mode": "prefix", "title_label": "Smoothed"},
        {"name": "rebased_index", "title_mode": "suffix", "title_label": "Indexed"},
        {"name": "trend_ratio", "title_mode": "prefix", "title_label": "Trend-Shifted"},
    ],
    ("time_series", "default"): [
        {"name": "pct_change_index", "title_mode": "suffix", "title_label": "Change Index"},
        {"name": "rebased_index", "title_mode": "suffix", "title_label": "Recent Index"},
        {"name": "rolling_average", "title_mode": "prefix", "title_label": "Averaged"},
    ],
    ("multi_series", "style"): [
        {"name": "series_index", "title_mode": "prefix", "title_label": "Indexed"},
        {"name": "series_reweight", "title_mode": "prefix", "title_label": "Reweighted"},
        {"name": "series_centered", "title_mode": "prefix", "title_label": "Centered"},
    ],
    ("multi_series", "default"): [
        {"name": "series_share", "title_mode": "suffix", "title_label": "Share View"},
        {"name": "series_reweight", "title_mode": "suffix", "title_label": "Relative Profile"},
        {"name": "series_index", "title_mode": "suffix", "title_label": "Indexed View"},
    ],
    ("categorical", "style"): [
        {"name": "rank_reweight", "title_mode": "prefix", "title_label": "Rebalanced"},
        {"name": "share_profile", "title_mode": "suffix", "title_label": "Share Profile"},
        {"name": "centered_profile", "title_mode": "prefix", "title_label": "Centered"},
    ],
    ("categorical", "default"): [
        {"name": "share_profile", "title_mode": "suffix", "title_label": "Focused Share View"},
        {"name": "rank_reweight", "title_mode": "suffix", "title_label": "Focus Profile"},
        {"name": "centered_profile", "title_mode": "suffix", "title_label": "Relative View"},
    ],
    ("matrix", "style"): [
        {"name": "rolling_intensity", "title_mode": "prefix", "title_label": "Smoothed"},
        {"name": "percentile_intensity", "title_mode": "suffix", "title_label": "Percentile Map"},
        {"name": "weekday_reweight", "title_mode": "prefix", "title_label": "Reweighted"},
    ],
    ("matrix", "default"): [
        {"name": "weekday_reweight", "title_mode": "suffix", "title_label": "Focused Intensity View"},
        {"name": "rolling_intensity", "title_mode": "suffix", "title_label": "Averaged View"},
        {"name": "percentile_intensity", "title_mode": "suffix", "title_label": "Relative Intensity View"},
    ],
    ("hierarchical", "style"): [
        {"name": "hierarchy_reweight", "title_mode": "prefix", "title_label": "Reweighted"},
        {"name": "branch_focus", "title_mode": "prefix", "title_label": "Rebalanced"},
        {"name": "hierarchy_contrast", "title_mode": "prefix", "title_label": "Contrast-Shifted"},
    ],
    ("hierarchical", "default"): [
        {"name": "branch_focus", "title_mode": "suffix", "title_label": "Focus Profile"},
        {"name": "hierarchy_reweight", "title_mode": "suffix", "title_label": "Relative View"},
        {"name": "hierarchy_contrast", "title_mode": "suffix", "title_label": "Focus View"},
    ],
    ("relational", "style"): [
        {"name": "flow_reweight", "title_mode": "prefix", "title_label": "Reweighted"},
        {"name": "core_network", "title_mode": "prefix", "title_label": "Core"},
        {"name": "pair_balance", "title_mode": "prefix", "title_label": "Rebalanced"},
    ],
    ("relational", "default"): [
        {"name": "pair_balance", "title_mode": "suffix", "title_label": "Focused View"},
        {"name": "core_network", "title_mode": "suffix", "title_label": "Core View"},
        {"name": "flow_reweight", "title_mode": "suffix", "title_label": "Relative Flow View"},
    ],
    ("geospatial", "style"): [
        {"name": "percentile_index", "title_mode": "prefix", "title_label": "Percentile"},
        {"name": "regional_reweight", "title_mode": "prefix", "title_label": "Region-Weighted"},
        {"name": "centered_map", "title_mode": "prefix", "title_label": "Centered"},
    ],
    ("geospatial", "default"): [
        {"name": "regional_reweight", "title_mode": "suffix", "title_label": "Focus View"},
        {"name": "percentile_index", "title_mode": "suffix", "title_label": "Percentile View"},
        {"name": "centered_map", "title_mode": "suffix", "title_label": "Relative View"},
    ],
    ("distribution", "style"): [
        {"name": "centered_distribution", "title_mode": "prefix", "title_label": "Centered"},
        {"name": "percentile_distribution", "title_mode": "prefix", "title_label": "Percentile"},
    ],
    ("distribution", "default"): [
        {"name": "percentile_distribution", "title_mode": "suffix", "title_label": "Relative View"},
        {"name": "centered_distribution", "title_mode": "suffix", "title_label": "Centered View"},
    ],
    ("composed", "style"): [
        {"name": "relative_gap", "title_mode": "prefix", "title_label": "Relative"},
        {"name": "centered_profile", "title_mode": "prefix", "title_label": "Centered"},
    ],
    ("composed", "default"): [
        {"name": "relative_gap", "title_mode": "suffix", "title_label": "Relative View"},
        {"name": "centered_profile", "title_mode": "suffix", "title_label": "Focused Relative View"},
    ],
}

FALLBACK_LABELS = {
    "style": {"name": "generic_reweight", "title_mode": "prefix", "title_label": "Reweighted"},
    "default": {"name": "generic_reweight", "title_mode": "suffix", "title_label": "Focused Relative View"},
}

GENERIC_BASE_TITLES = {
    "sankey": "Sankey Flow Diagram",
    "chord": "Chord Flow Matrix",
    "graph": "Network Graph",
    "treemap": "Treemap Breakdown",
    "sunburst": "Sunburst Breakdown",
    "line": "Line Series",
    "area": "Area Series",
    "stacked_area": "Stacked Area Series",
    "bar": "Bar Comparison",
    "stacked_bar": "Stacked Bar Comparison",
    "dot": "Dot Comparison",
    "heatmap": "Heatmap View",
    "map": "Map View",
    "mixed": "Mixed Comparison",
    "parallel": "Parallel Coordinates View",
    "boxplot": "Boxplot Distribution",
    "radar": "Radar Comparison",
}


def repair_revise_tasks(
    *,
    repo_root: str | Path,
    task_ids: list[str] | None = None,
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    derived_root = repo_root / "artifacts" / "derived"
    if task_ids is None:
        manifest = _load_json(derived_root / "derived_retention_manifest.json")
        task_ids = list(manifest.get("active_repair_task_ids", []))

    repaired: list[str] = []
    for task_id in task_ids:
        _repair_single_task(repo_root, task_id)
        repaired.append(task_id)

    return {
        "repaired_task_count": len(repaired),
        "repaired_task_ids": repaired,
    }


def refresh_repaired_retention(
    *,
    repo_root: str | Path,
    repaired_task_ids: list[str],
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    derived_root = repo_root / "artifacts" / "derived"
    repaired_set = set(repaired_task_ids)
    phase = "same_seed_visual_then_data_cap_reaudited_with_revise_rescue"
    generated_at = date.today().isoformat()

    manifest_path = derived_root / "derived_retention_manifest.json"
    manifest = _load_json(manifest_path)
    accepted_keep = set(manifest.get("accepted_keep_task_ids", []))
    active_repair = [task_id for task_id in manifest.get("active_repair_task_ids", []) if task_id not in repaired_set]
    accepted_keep.update(repaired_set)
    accepted_keep_list = sorted(accepted_keep)
    active_retained = sorted(set(manifest.get("active_retained_task_ids", [])) | accepted_keep)
    summary = manifest.setdefault("summary", {})
    summary["accepted_keep_count"] = len(accepted_keep_list)
    summary["active_repair_count"] = len(active_repair)
    summary["active_retained_count"] = len(active_retained)
    manifest["generated_at"] = generated_at
    manifest["source_phase"] = phase
    manifest["accepted_keep_task_ids"] = accepted_keep_list
    manifest["active_repair_task_ids"] = active_repair
    manifest["active_retained_task_ids"] = active_retained
    _write_json(manifest_path, manifest)

    actions_path = derived_root / "derived_audit_actions.json"
    actions = _load_json(actions_path)
    actions["generated_at"] = generated_at
    actions["phase"] = phase
    for seed_action in actions.get("seed_actions", []):
        revised_entries = seed_action.get("revise", [])
        moved_ids = [entry["derived_task_id"] for entry in revised_entries if entry["derived_task_id"] in repaired_set]
        if moved_ids:
            seed_action["keep"] = sorted(set(seed_action.get("keep", [])) | set(moved_ids))
            seed_action["revise"] = [entry for entry in revised_entries if entry["derived_task_id"] not in repaired_set]
            seed_action["recommended_final_task_count"] = len(seed_action.get("keep", []))
    _write_json(actions_path, actions)

    report_path = derived_root / "derived_audit_report.json"
    report = _load_json(report_path)
    report["generated_at"] = generated_at
    report["phase"] = phase
    for seed_report in report.get("seed_reports", []):
        seed_repaired = [task_id for task_id in repaired_set if task_id.startswith(seed_report["seed_id"])]
        if not seed_repaired:
            continue
        seed_report["kept_tasks"] = sorted(set(seed_report.get("kept_tasks", [])) | set(seed_repaired))
        seed_report["repair_queue"] = [task_id for task_id in seed_report.get("repair_queue", []) if task_id not in repaired_set]
        seed_report["recommended_final_task_count"] = len(seed_report["kept_tasks"])
        seed_report["seed_judgment"] = (
            f"After the revise-rescue pass, this {seed_report.get('difficulty', 'derived')} "
            f"{seed_report.get('chart_form', 'chart')} seed now keeps {len(seed_report['kept_tasks'])} tasks. "
            "The former revise branches were retained by moving them onto clearly transformed data while preserving their style or default-state role."
        )
        for task_report in seed_report.get("task_reports", []):
            if task_report.get("derived_task_id") not in repaired_set:
                continue
            task_report["action"] = "keep"
            task_report["judgment"] = (
                "This task now preserves its intended style/default-state role while using transformed, parent-distinct data, "
                "so it no longer competes for the seed's single parent-close-data slot."
            )
            task_report["action_basis"] = (
                "The branch direction stayed valid and the repaired task now moves away from parent-close data through a same-schema derived dataset."
            )
            task_report.pop("repair_direction", None)
    previous_report_counts = report.setdefault("global_summary", {}).get("action_counts", {})
    report_action_counts = {
        "keep": len(accepted_keep_list),
        "revise": len(active_repair),
        "drop": previous_report_counts.get("drop", 0),
    }
    report.setdefault("global_summary", {})["action_counts"] = report_action_counts
    _write_json(report_path, report)

    strategy_path = derived_root / "derived_repair_strategy.json"
    strategy = _load_json(strategy_path)
    strategy["generated_at"] = generated_at
    strategy["source_phase"] = phase
    strategy_summary = strategy.setdefault("summary", {})
    previous_strategy_counts = strategy_summary.get("action_counts", {})
    strategy_summary["action_counts"] = {
        "keep": len(accepted_keep_list),
        "revise": len(active_repair),
        "drop": previous_strategy_counts.get("drop", report_action_counts["drop"]),
    }
    strategy_summary["accepted_keep_count"] = len(accepted_keep_list)
    strategy_summary["repairable_count"] = len(active_repair)
    _write_json(strategy_path, strategy)

    return {
        "accepted_keep_count": len(accepted_keep_list),
        "remaining_revise_count": len(active_repair),
        "phase": phase,
    }


def _repair_single_task(repo_root: Path, task_id: str) -> None:
    seed_id = task_id[:9]
    task_dir = repo_root / "artifacts" / "derived" / seed_id / task_id
    spec_path = task_dir / "derived_task_spec.json"
    plan_path = task_dir / "modification_plan.json"
    spec = _load_json(spec_path)
    plan = _load_json(plan_path)
    latent = _load_json(repo_root / "artifacts" / "seeds" / seed_id / "latent_spec.json")

    role = _repair_role(spec)
    data_family = spec["derived_spec"]["data_spec"]["data_family"]
    transform_profile = _select_transform_profile(task_id=task_id, data_family=data_family, role=role)

    source_files = _expand_source_paths(repo_root, latent["evidence_bundle"]["data_files"])
    target_files = [repo_root / Path(path) for path in spec["derived_assets"]["data_files"]]
    target_files = _ensure_target_paths(task_id, source_files, target_files, repo_root)

    transformed_summary = _materialize_transformed_data(
        source_files=source_files,
        target_files=target_files,
        data_family=data_family,
        chart_form=spec["derived_spec"]["visual_spec"]["chart_form"],
        transform_name=transform_profile["name"],
        task_id=task_id,
    )

    base_visible_text = latent.get("evidence_bundle", {}).get("visible_text", {})
    chart_form = spec["derived_spec"]["visual_spec"]["chart_form"]
    original_title = _resolve_base_title(
        latent_title=base_visible_text.get("title", ""),
        current_title=spec["derived_spec"]["visual_spec"]["visible_text"].get("title", ""),
        chart_form=chart_form,
    )
    new_title = _build_transformed_title(
        original_title=original_title,
        transform_profile=transform_profile,
    )
    original_legend = base_visible_text.get("legend_labels") or spec["derived_spec"]["visual_spec"]["visible_text"].get("legend_labels", [])
    new_legend = _build_transformed_legend_labels(original_legend, transform_profile, new_title)

    existing_secondary_operator = [op for op in spec.get("selected_operators", []) if op != "data_replace"][0]
    spec["selected_operators"] = ["data_replace", existing_secondary_operator]
    plan["selected_operators"] = ["data_replace", existing_secondary_operator]

    spec.setdefault("operator_parameters", {})
    spec["operator_parameters"]["data_replace"] = {
        "replacement_strategy": transform_profile["name"],
        "data_family": data_family,
        "same_schema": True,
        "source_basis": "parent_seed_transformed",
        "semantic_transform_label": transform_profile["title_label"],
        "text_updates": {
            "title": new_title,
            "legend_labels": new_legend,
        },
    }

    visible_text = spec["derived_spec"]["visual_spec"]["visible_text"]
    visible_text["title"] = new_title
    visible_text["legend_labels"] = new_legend
    spec["derived_assets"]["data_files"] = [path.relative_to(repo_root).as_posix() for path in target_files]

    style_constraints = spec["derived_spec"]["visual_spec"].setdefault("style_constraints", [])
    if style_constraints:
        style_constraints[0] = (
            f"Use the transformed '{new_title}' dataset while preserving the task's existing "
            f"{'style' if role == 'style' else 'default-state'} identity."
        )
    else:
        style_constraints.append(
            f"Use the transformed '{new_title}' dataset while preserving the task's existing role."
        )
    if all("transformed data" not in constraint.lower() for constraint in style_constraints):
        style_constraints.append("Make the transformed data semantics visible in labels, legend text, and value behavior.")

    default_state = _strip_repair_suffix(spec["derived_spec"]["interaction_spec"].get("default_state", ""))
    if new_title not in default_state:
        spec["derived_spec"]["interaction_spec"]["default_state"] = (
            f"{default_state} The displayed values should come from the transformed '{new_title}' dataset."
        ).strip()

    spec["instruction_summary"] = (
        f"Rebuild the derived chart as a self-contained HTML artifact using the transformed '{new_title}' dataset, "
        f"the provided reference image, and the preserved interaction specification."
    )
    generation_notes = spec.setdefault("reference_generation", {}).setdefault("generation_notes", [])
    if not generation_notes:
        generation_notes.append("Use integer dimensions that are multiples of 100.")
    generation_notes = [note for note in generation_notes if "parent-close baseline table" not in note]
    generation_notes.insert(
        0,
        f"Use the transformed '{new_title}' data rather than the parent-close baseline table.",
    )
    spec["reference_generation"]["generation_notes"] = generation_notes

    quality = compute_difficulty_assessment(
        parent_difficulty=latent["normalized_spec"]["quality_spec"]["difficulty"],
        selected_operators=spec["selected_operators"],
        added_required_interactions=0,
        added_interaction_types=[],
    )
    spec["derived_spec"]["quality_spec"] = {
        "difficulty": quality.label,
        "difficulty_score": quality.score,
        "difficulty_assessment": {
            "label": quality.label,
            "score": quality.score,
            "seed_base": quality.seed_base,
            "operator_delta": quality.operator_delta,
            "interaction_delta": quality.interaction_delta,
            "combination_delta": quality.combination_delta,
            "rationale": quality.rationale,
        },
    }

    plan["operator_rationale"] = (
        f"Keep this task's {role.replace('_', ' ')} role, but move it away from parent-close data by applying "
        f"a same-schema '{transform_profile['name']}' transformation."
    )
    existing_changes = list(plan.get("planned_changes", []))
    existing_changes = [entry for entry in existing_changes if entry.get("operator_type") != "data_replace"]
    plan["planned_changes"] = [
        {
            "operator_type": "data_replace",
            "changes": [
                f"Replace the parent-close data with a same-schema transformed dataset using the '{transform_profile['name']}' profile.",
                f"Update visible text to '{new_title}'.",
                "Keep the chart form and interaction contract unchanged while shifting the data semantics away from the parent.",
            ],
            "forbidden_changes": [
                "Do not change the chart form.",
                "Do not remove the retained interaction contract.",
                "Do not add dashboard structure or extra panels.",
            ],
            "compatibility_notes": (
                f"The transformed data stays in the same schema and chart family while giving this {role.replace('_', ' ')} branch "
                "its own data identity."
            ),
        }
    ] + existing_changes
    plan["derivation_notes"] = (
        transformed_summary["summary_text"]
        + f" This repair preserves the task's {role.replace('_', ' ')} role."
    )

    _write_json(spec_path, spec)
    _write_json(plan_path, plan)


def _repair_role(spec: dict[str, Any]) -> str:
    selected = spec.get("selected_operators", [])
    if "style_change" in selected:
        return "style"
    return "default"


def _select_transform_profile(*, task_id: str, data_family: str, role: str) -> dict[str, str]:
    profiles = TRANSFORM_LABELS.get((data_family, role))
    if not profiles:
        return FALLBACK_LABELS[role]
    digest = hashlib.md5(task_id.encode("utf-8")).hexdigest()
    return profiles[int(digest[:8], 16) % len(profiles)]


def _ensure_target_paths(
    task_id: str,
    source_files: list[Path],
    target_files: list[Path],
    repo_root: Path,
) -> list[Path]:
    if target_files and len(target_files) == len(source_files):
        return target_files
    target_root = repo_root / "artifacts" / "benchmark" / "canonical" / task_id / "data"
    target_root.mkdir(parents=True, exist_ok=True)
    return [target_root / source_path.name for source_path in source_files]


def _expand_source_paths(repo_root: Path, data_paths: list[str]) -> list[Path]:
    expanded: list[Path] = []
    for raw_path in data_paths:
        candidate = repo_root / Path(raw_path)
        if candidate.is_dir():
            files = sorted(path for path in candidate.iterdir() if path.is_file())
            expanded.extend(files)
        else:
            expanded.append(candidate)
    return expanded


def _build_transformed_title(*, original_title: str, transform_profile: dict[str, str]) -> str:
    if transform_profile["title_mode"] == "prefix":
        return f"{transform_profile['title_label']} {original_title}".strip()
    return f"{original_title} ({transform_profile['title_label']})".strip()


def _build_transformed_legend_labels(
    original_labels: list[str],
    transform_profile: dict[str, str],
    new_title: str,
) -> list[str]:
    if not original_labels:
        return [new_title]
    if len(original_labels) == 1:
        return [new_title]
    if transform_profile["title_mode"] == "prefix":
        return [f"{transform_profile['title_label']} {label}".strip() for label in original_labels]
    return [f"{label} ({transform_profile['title_label']})".strip() for label in original_labels]


def _resolve_base_title(*, latent_title: str, current_title: str, chart_form: str) -> str:
    if latent_title and latent_title.strip():
        return latent_title.strip()
    if current_title and current_title.strip() and not re.fullmatch(r"seed_\d{4}_d\d{2}", current_title.strip()):
        return _strip_known_transform_labels(current_title.strip())
    return GENERIC_BASE_TITLES.get(chart_form, "Derived Chart View")


def _strip_known_transform_labels(title: str) -> str:
    cleaned = title
    changed = True
    while changed:
        changed = False
        before = cleaned
        for label_group in TRANSFORM_LABELS.values():
            for profile in label_group:
                label = re.escape(profile["title_label"])
                cleaned = re.sub(rf"^\s*{label}\s+", "", cleaned)
                cleaned = re.sub(rf"\s*\({label}\)\s*$", "", cleaned)
                cleaned = re.sub(rf"^\s*{label}\s*$", "", cleaned)
        changed = cleaned != before
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or "Derived Chart View"


def _strip_repair_suffix(text: str) -> str:
    return re.sub(
        r"\s*The displayed values should come from the transformed '.*?' dataset\.\s*$",
        "",
        text,
    ).strip()


def _materialize_transformed_data(
    *,
    source_files: list[Path],
    target_files: list[Path],
    data_family: str,
    chart_form: str,
    transform_name: str,
    task_id: str,
) -> dict[str, str]:
    context: dict[str, Any] = {
        "task_id": task_id,
        "transform_name": transform_name,
        "data_family": data_family,
        "chart_form": chart_form,
    }
    target_files[0].parent.mkdir(parents=True, exist_ok=True)

    if data_family == "hierarchical":
        _transform_hierarchical_files(source_files, target_files, context)
    elif data_family == "relational":
        _transform_relational_files(source_files, target_files, context)
    elif data_family == "categorical" and chart_form == "boxplot" and len(source_files) >= 2:
        _transform_boxplot_files(source_files, target_files, context)
    elif data_family == "categorical" and chart_form == "area" and len(source_files) >= 2:
        _transform_area_share_files(source_files, target_files, context)
    else:
        for source_path, target_path in zip(source_files, target_files):
            if source_path.suffix.lower() == ".xlsx":
                _transform_xlsx_file(source_path, target_path, context)
            else:
                _transform_csv_file(source_path, target_path, context)

    return {
        "summary_text": (
            f"Applied the '{transform_name}' same-schema transformation to {len(source_files)} source table(s) "
            f"for the {chart_form} task."
        )
    }


def _transform_csv_file(source_path: Path, target_path: Path, context: dict[str, Any]) -> None:
    rows = _read_csv_dicts(source_path)
    transformed_rows = _transform_rows(rows, context)
    _write_csv(target_path, transformed_rows)


def _transform_xlsx_file(source_path: Path, target_path: Path, context: dict[str, Any]) -> None:
    workbook = load_workbook(source_path, data_only=True)
    out = Workbook()
    first = True
    for sheet_name in workbook.sheetnames:
        worksheet = workbook[sheet_name]
        rows = list(worksheet.iter_rows(values_only=True))
        if not rows:
            continue
        headers = [str(value) if value is not None else "" for value in rows[0]]
        data_rows = [
            {header: row[index] for index, header in enumerate(headers)}
            for row in rows[1:]
        ]
        transformed_rows = _transform_rows(data_rows, context)
        if first:
            out_ws = out.active
            out_ws.title = sheet_name
            first = False
        else:
            out_ws = out.create_sheet(sheet_name)
        out_ws.append(headers)
        for row in transformed_rows:
            out_ws.append([row.get(header) for header in headers])
    target_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(target_path)


def _transform_rows(rows: list[dict[str, Any]], context: dict[str, Any]) -> list[dict[str, Any]]:
    if not rows:
        return rows

    transform_name = context["transform_name"]
    data_family = context["data_family"]

    if data_family == "time_series":
        return _transform_time_series_rows(rows, transform_name)
    if data_family == "multi_series":
        return _transform_multi_series_rows(rows, transform_name)
    if data_family == "matrix":
        return _transform_matrix_rows(rows, transform_name)
    return _transform_generic_numeric_rows(rows, transform_name, context["task_id"])


def _transform_time_series_rows(rows: list[dict[str, Any]], transform_name: str) -> list[dict[str, Any]]:
    value_key = _choose_value_key(rows[0], exclude={"date", "year", "month", "day"})
    if value_key is None:
        return rows
    numeric_values = [_to_float(row[value_key]) for row in rows]
    if transform_name == "rolling_average":
        transformed = _rolling_average(numeric_values, window=min(12, max(2, len(numeric_values) // 8 or 2)))
    elif transform_name == "pct_change_index":
        transformed = _pct_change_index(numeric_values)
    elif transform_name == "trend_ratio":
        transformed = _trend_ratio(numeric_values)
    else:
        transformed = _rebased_index(numeric_values)
    return _replace_numeric_column(rows, value_key, transformed)


def _transform_multi_series_rows(rows: list[dict[str, Any]], transform_name: str) -> list[dict[str, Any]]:
    key_lower = {key.lower(): key for key in rows[0]}
    value_key = _choose_value_key(rows[0], exclude={"year"})
    if value_key is None:
        return _transform_generic_numeric_rows(rows, transform_name, "multi_series")
    year_key = key_lower.get("year")
    group_key = (
        key_lower.get("entity")
        or key_lower.get("series")
        or key_lower.get("region")
        or key_lower.get("country")
        or key_lower.get("category")
    )
    if group_key is None or year_key is None:
        return _transform_generic_numeric_rows(rows, transform_name, "multi_series")

    grouped: dict[Any, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row[group_key], []).append(row)
    transformed_rows: list[dict[str, Any]] = []
    if transform_name == "series_share":
        by_year: dict[Any, float] = {}
        for row in rows:
            by_year[row[year_key]] = by_year.get(row[year_key], 0.0) + max(_to_float(row[value_key]), 0.0)
        for row in rows:
            total = by_year[row[year_key]] or 1.0
            new_row = deepcopy(row)
            new_row[value_key] = round(max(_to_float(row[value_key]), 0.0) / total * 100.0, 6)
            transformed_rows.append(new_row)
        return transformed_rows

    for index, items in enumerate(grouped.values()):
        values = [_to_float(item[value_key]) for item in items]
        if transform_name == "series_index":
            new_values = _rebased_index(values)
        elif transform_name == "series_centered":
            group_median = median(values) if values else 0.0
            new_values = [round(value - group_median, 6) for value in values]
        else:
            factor = 0.82 + ((index % 5) * 0.09)
            new_values = [round(value * factor, 6) for value in values]
        for row, new_value in zip(items, new_values):
            new_row = deepcopy(row)
            new_row[value_key] = new_value
            transformed_rows.append(new_row)
    return transformed_rows


def _transform_matrix_rows(rows: list[dict[str, Any]], transform_name: str) -> list[dict[str, Any]]:
    value_key = _choose_value_key(rows[0], exclude={"year", "month", "day"})
    if value_key is None:
        return rows
    values = [_to_float(row[value_key]) for row in rows]
    if transform_name == "rolling_intensity":
        transformed = _rolling_average(values, window=min(7, max(2, len(values) // 20 or 2)))
    elif transform_name == "percentile_intensity":
        transformed = _percentile_scale(values)
    else:
        weekday_key = next((key for key in rows[0] if key.lower() == "weekday"), None)
        if weekday_key is None:
            transformed = _trend_ratio(values)
        else:
            weekday_factor: dict[str, float] = {}
            ordered_weekdays = sorted({str(row[weekday_key]) for row in rows})
            for index, weekday in enumerate(ordered_weekdays):
                weekday_factor[weekday] = 0.75 + index * 0.05
            transformed = [
                round(_to_float(row[value_key]) * weekday_factor[str(row[weekday_key])], 6)
                for row in rows
            ]
    return _replace_numeric_column(rows, value_key, transformed)


def _transform_generic_numeric_rows(
    rows: list[dict[str, Any]],
    transform_name: str,
    salt: str,
) -> list[dict[str, Any]]:
    numeric_keys = [
        key for key in rows[0]
        if _column_is_numeric(rows, key) and key.lower() not in {"year", "month", "day", "rank", "subset_sample_index"}
    ]
    if not numeric_keys:
        return rows
    transformed_rows = [deepcopy(row) for row in rows]
    digest = int(hashlib.md5(f"{salt}:{transform_name}".encode("utf-8")).hexdigest()[:8], 16)
    for key_index, key in enumerate(numeric_keys):
        base_factor = 0.78 + ((digest + key_index) % 7) * 0.06
        values = [_to_float(row[key]) for row in transformed_rows]
        if transform_name in {"share_profile", "percentile_distribution", "percentile_index"}:
            new_values = _percentile_scale(values)
        elif transform_name in {"centered_profile", "centered_distribution", "centered_map"}:
            med = median(values) if values else 0.0
            new_values = [round(value - med, 6) for value in values]
        else:
            new_values = [
                round(value * (base_factor + (index / max(1, len(values) - 1)) * 0.22), 6)
                for index, value in enumerate(values)
            ]
        for row, new_value in zip(transformed_rows, new_values):
            row[key] = new_value
    return transformed_rows


def _transform_hierarchical_files(source_files: list[Path], target_files: list[Path], context: dict[str, Any]) -> None:
    base_rows = _read_csv_dicts(source_files[0])
    value_key = _choose_value_key(base_rows[0], exclude={"id", "parentid"})
    if value_key is None:
        _write_csv(target_files[0], base_rows)
        return

    factors = _hierarchical_factors(base_rows, context["task_id"])
    transformed_rows = _apply_hierarchical_reweight(base_rows, value_key, factors)
    _write_csv(target_files[0], transformed_rows)

    if len(source_files) < 2:
        return
    detail_rows = _read_csv_dicts(source_files[1])
    detail_transformed: list[dict[str, Any]] = []
    numeric_keys = [key for key in detail_rows[0] if _column_is_numeric(detail_rows, key)]
    id_key = "id" if "id" in detail_rows[0] else next((key for key in detail_rows[0] if key.lower().endswith("id")), None)
    for row in detail_rows:
        new_row = deepcopy(row)
        factor = factors.get(row.get(id_key, ""), 1.0) if id_key else 1.0
        for key in numeric_keys:
            new_row[key] = round(_to_float(row[key]) * factor, 6)
        detail_transformed.append(new_row)
    _write_csv(target_files[1], detail_transformed)


def _transform_relational_files(source_files: list[Path], target_files: list[Path], context: dict[str, Any]) -> None:
    first_headers = _peek_csv_headers(source_files[0]) if source_files[0].suffix.lower() == ".csv" else None
    if first_headers and {"source_id", "target_id"}.issubset(first_headers):
        _transform_graph_files(source_files, target_files)
        return

    flow_rows = _read_csv_dicts(source_files[0])
    value_key = _choose_value_key(flow_rows[0], exclude={"year", "rank"})
    if value_key is None:
        _write_csv(target_files[0], flow_rows)
        return
    source_key = next((key for key in flow_rows[0] if "donor" in key.lower() or "source" in key.lower()), None)
    target_key = next((key for key in flow_rows[0] if "recipient" in key.lower() or "target" in key.lower()), None)
    if source_key is None or target_key is None:
        generic_rows = _transform_generic_numeric_rows(flow_rows, context["transform_name"], context["task_id"])
        _write_csv(target_files[0], generic_rows)
        if len(source_files) > 1:
            for source_path, target_path in zip(source_files[1:], target_files[1:]):
                if source_path.suffix.lower() == ".xlsx":
                    _transform_xlsx_file(source_path, target_path, context)
                else:
                    _transform_csv_file(source_path, target_path, context)
        return
    source_values = sorted({str(row[source_key]) for row in flow_rows}) if source_key else []
    target_values = sorted({str(row[target_key]) for row in flow_rows}) if target_key else []
    source_factors = {value: 0.8 + index * 0.08 for index, value in enumerate(source_values)}
    target_factors = {value: 0.85 + index * 0.05 for index, value in enumerate(target_values)}
    flow_transformed: list[dict[str, Any]] = []
    for row in flow_rows:
        factor = source_factors.get(str(row[source_key]), 1.0) * target_factors.get(str(row[target_key]), 1.0)
        new_row = deepcopy(row)
        new_row[value_key] = round(_to_float(row[value_key]) * factor, 6)
        flow_transformed.append(new_row)
    _write_csv(target_files[0], flow_transformed)

    if len(source_files) < 2:
        return
    summary_rows = _read_csv_dicts(source_files[1])
    summary_numeric = [key for key in summary_rows[0] if _column_is_numeric(summary_rows, key) and key.lower() not in {"year", "rank"}]
    summary_transformed: list[dict[str, Any]] = []
    donor_region_key = next((key for key in summary_rows[0] if "donor_region" in key.lower()), None)
    recipient_region_key = next((key for key in summary_rows[0] if "recipient_region" in key.lower()), None)
    for row in summary_rows:
        factor = source_factors.get(str(row.get(donor_region_key, "")), 1.0) * target_factors.get(str(row.get(recipient_region_key, "")), 1.0)
        new_row = deepcopy(row)
        for key in summary_numeric:
            new_row[key] = round(_to_float(row[key]) * factor, 6)
        summary_transformed.append(new_row)
    _write_csv(target_files[1], summary_transformed)


def _transform_graph_files(source_files: list[Path], target_files: list[Path]) -> None:
    edge_rows = _read_csv_dicts(source_files[0])
    node_rows = _read_csv_dicts(source_files[1]) if len(source_files) > 1 else []
    degree: dict[str, int] = {}
    for row in edge_rows:
        degree[row["source_id"]] = degree.get(row["source_id"], 0) + 1
        degree[row["target_id"]] = degree.get(row["target_id"], 0) + 1
    threshold = max(2, sorted(degree.values(), reverse=True)[min(len(degree) - 1, max(0, len(degree) // 8))]) if degree else 1
    keep_nodes = {node_id for node_id, value in degree.items() if value >= threshold}
    filtered_edges = [row for row in edge_rows if row["source_id"] in keep_nodes and row["target_id"] in keep_nodes]
    if not filtered_edges:
        filtered_edges = edge_rows[: max(1, len(edge_rows) // 3)]
        keep_nodes = {row["source_id"] for row in filtered_edges} | {row["target_id"] for row in filtered_edges}
    _write_csv(target_files[0], filtered_edges)

    if node_rows:
        filtered_nodes = [row for row in node_rows if row["node_id"] in keep_nodes]
        for row in filtered_nodes:
            row["degree"] = degree.get(row["node_id"], _to_float(row.get("degree", 0)))
        _write_csv(target_files[1], filtered_nodes)


def _transform_boxplot_files(source_files: list[Path], target_files: list[Path], context: dict[str, Any]) -> None:
    summary_rows = _read_csv_dicts(source_files[0])
    detail_rows = _read_csv_dicts(source_files[1])
    group_key = "tissue_site_detail_id" if "tissue_site_detail_id" in summary_rows[0] else next(
        key for key in summary_rows[0] if key.lower().endswith("_id")
    )
    raw_value_key = _choose_value_key(detail_rows[0], exclude={"subset_sample_index"})
    factors = {row[group_key]: 0.78 + index * 0.07 for index, row in enumerate(summary_rows)}
    detail_transformed: list[dict[str, Any]] = []
    grouped_values: dict[str, list[float]] = {}
    for row in detail_rows:
        factor = factors.get(row[group_key], 1.0)
        new_row = deepcopy(row)
        value = round(_to_float(row[raw_value_key]) * factor, 6)
        new_row[raw_value_key] = value
        grouped_values.setdefault(row[group_key], []).append(value)
        if "log10_tpm_plus_1" in new_row:
            new_row["log10_tpm_plus_1"] = round(math.log10(value + 1.0), 6)
        detail_transformed.append(new_row)

    summary_transformed: list[dict[str, Any]] = []
    for row in summary_rows:
        values = sorted(grouped_values.get(row[group_key], [_to_float(row[_choose_value_key(row)])]))
        new_row = deepcopy(row)
        new_row["min_tpm"] = round(values[0], 6)
        new_row["q1_tpm"] = round(values[max(0, len(values) // 4)], 6)
        new_row["median_tpm"] = round(values[len(values) // 2], 6)
        new_row["q3_tpm"] = round(values[min(len(values) - 1, (len(values) * 3) // 4)], 6)
        new_row["max_tpm"] = round(values[-1], 6)
        new_row["mean_tpm"] = round(sum(values) / len(values), 6)
        if "median_log10_tpm_plus_1" in new_row:
            new_row["median_log10_tpm_plus_1"] = round(math.log10(new_row["median_tpm"] + 1.0), 6)
        summary_transformed.append(new_row)

    _write_csv(target_files[0], summary_transformed)
    _write_csv(target_files[1], detail_transformed)


def _transform_area_share_files(source_files: list[Path], target_files: list[Path], context: dict[str, Any]) -> None:
    data_rows, headers, sheet_name = _read_tabular_rows(source_files[0])
    numeric_keys = [key for key in headers if _column_is_numeric(data_rows, key) and key.lower() not in {"bin_year", "income_ppp_2005_usd"}]
    factors = {key: 0.74 + index * 0.08 for index, key in enumerate(numeric_keys)}
    transformed_rows: list[dict[str, Any]] = []
    for row in data_rows:
        new_row = deepcopy(row)
        for key in numeric_keys:
            new_row[key] = round(_to_float(row[key]) * factors[key], 6)
        transformed_rows.append(new_row)
    _write_tabular_rows(target_files[0], transformed_rows, headers, sheet_name=sheet_name)

    share_rows = _read_csv_dicts(source_files[1])
    share_numeric = [key for key in share_rows[0] if key.lower().endswith("share")]
    share_transformed: list[dict[str, Any]] = []
    for row in share_rows:
        new_row = deepcopy(row)
        total = 0.0
        raw: dict[str, float] = {}
        for key in share_numeric:
            base_name = key.replace(" share", " (millions)")
            factor = factors.get(base_name, 1.0)
            raw[key] = max(_to_float(row[key]) * factor, 0.0)
            total += raw[key]
        total = total or 1.0
        for key in share_numeric:
            new_row[key] = round(raw[key] / total, 6)
        share_transformed.append(new_row)
    _write_csv(target_files[1], share_transformed)


def _read_tabular_rows(path: Path) -> tuple[list[dict[str, Any]], list[str], str]:
    if path.suffix.lower() == ".xlsx":
        workbook = load_workbook(path, data_only=True)
        worksheet = workbook[workbook.sheetnames[0]]
        rows = list(worksheet.iter_rows(values_only=True))
        headers = [str(value) if value is not None else "" for value in rows[0]]
        data_rows = [{header: row[index] for index, header in enumerate(headers)} for row in rows[1:]]
        return data_rows, headers, worksheet.title
    rows = _read_csv_dicts(path)
    return rows, list(rows[0].keys()) if rows else [], ""


def _write_tabular_rows(path: Path, rows: list[dict[str, Any]], headers: list[str], *, sheet_name: str = "Sheet1") -> None:
    if path.suffix.lower() == ".xlsx":
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = sheet_name
        worksheet.append(headers)
        for row in rows:
            worksheet.append([row.get(header) for header in headers])
        path.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(path)
    else:
        _write_csv(path, rows)


def _choose_value_key(row: dict[str, Any], exclude: set[str] | None = None) -> str | None:
    exclude = exclude or set()
    candidates = [key for key, value in row.items() if key.lower() not in exclude and _is_numeric_like(value)]
    if not candidates:
        return None
    return candidates[-1]


def _replace_numeric_column(rows: list[dict[str, Any]], key: str, values: list[float]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row, value in zip(rows, values):
        new_row = deepcopy(row)
        new_row[key] = round(value, 6)
        out.append(new_row)
    return out


def _rolling_average(values: list[float], *, window: int) -> list[float]:
    out: list[float] = []
    for index in range(len(values)):
        start = max(0, index - window + 1)
        segment = values[start : index + 1]
        out.append(sum(segment) / len(segment))
    return out


def _rebased_index(values: list[float]) -> list[float]:
    baseline = next((value for value in values if abs(value) > 1e-9), 1.0)
    return [round(value / baseline * 100.0, 6) for value in values]


def _pct_change_index(values: list[float]) -> list[float]:
    out: list[float] = [100.0]
    for prev, current in zip(values, values[1:]):
        base = prev if abs(prev) > 1e-9 else 1.0
        out.append(round(((current - prev) / base) * 100.0 + 100.0, 6))
    return out


def _trend_ratio(values: list[float]) -> list[float]:
    if not values:
        return values
    midpoint = median(values)
    midpoint = midpoint if abs(midpoint) > 1e-9 else 1.0
    return [round(value / midpoint * 100.0, 6) for value in values]


def _percentile_scale(values: list[float]) -> list[float]:
    ordered = sorted(values)
    if len(ordered) == 1:
        return [100.0]
    lookup = {value: index for index, value in enumerate(ordered)}
    return [round(lookup[value] / (len(ordered) - 1) * 100.0, 6) for value in values]


def _hierarchical_factors(rows: list[dict[str, Any]], salt: str) -> dict[str, float]:
    digest = int(hashlib.md5(salt.encode("utf-8")).hexdigest()[:8], 16)
    root_parent_ids = {"NULL", "null", "", None}
    factors: dict[str, float] = {}
    top_level_index = 0
    for row in rows:
        parent = row.get("parentId") or row.get("parentid")
        if parent in root_parent_ids:
            factors[row.get("id", "")] = 1.0
            continue
        if parent and str(parent).startswith("c0"):
            factors[row.get("id", "")] = 0.72 + ((digest + top_level_index) % 5) * 0.12
            top_level_index += 1
        else:
            parent_factor = factors.get(parent, 1.0)
            factors[row.get("id", "")] = parent_factor * 0.96
    return factors


def _apply_hierarchical_reweight(rows: list[dict[str, Any]], value_key: str, factors: dict[str, float]) -> list[dict[str, Any]]:
    children: dict[str, list[str]] = {}
    row_by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        row_id = row.get("id", "")
        row_by_id[row_id] = deepcopy(row)
        parent = row.get("parentId") or row.get("parentid")
        if parent and str(parent).upper() != "NULL":
            children.setdefault(parent, []).append(row_id)

    def compute_value(row_id: str) -> float:
        row = row_by_id[row_id]
        if row_id not in children:
            return round(_to_float(row[value_key]) * factors.get(row_id, 1.0), 6)
        total = sum(compute_value(child_id) for child_id in children[row_id])
        return round(total, 6)

    for row_id, row in row_by_id.items():
        row[value_key] = compute_value(row_id)
    return [row_by_id[row.get("id", "")] for row in rows]


def _peek_csv_headers(path: Path) -> set[str]:
    rows = _read_csv_rows(path)
    if not rows:
        return set()
    return set(rows[0])


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    headers = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _read_csv_dicts(path: Path) -> list[dict[str, Any]]:
    rows = _read_csv_rows(path)
    if not rows:
        return []
    headers = rows[0]
    return [
        {header: row[index] if index < len(row) else "" for index, header in enumerate(headers)}
        for row in rows[1:]
    ]


def _read_csv_rows(path: Path) -> list[list[str]]:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                return list(csv.reader(handle))
        except UnicodeDecodeError:
            continue
    with path.open("r", encoding="latin-1", newline="") as handle:
        return list(csv.reader(handle))


def _column_is_numeric(rows: list[dict[str, Any]], key: str) -> bool:
    values = [row.get(key) for row in rows if row.get(key) not in (None, "")]
    if not values:
        return False
    return all(_is_numeric_like(value) for value in values[: min(25, len(values))])


def _is_numeric_like(value: Any) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
