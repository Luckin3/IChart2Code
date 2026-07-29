from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any


LEGACY_TASK_ID_RE = re.compile(r"^seed_(\d{4})_d(\d{2})$")
DISPLAY_TASK_ID_RE = re.compile(r"^iC2C-C(\d{3})-T(\d{2})$")


def display_task_id(legacy_task_id: str) -> str:
    match = LEGACY_TASK_ID_RE.fullmatch(legacy_task_id)
    if not match:
        raise ValueError(f"Unsupported legacy task id: {legacy_task_id}")
    chart_family, task_variant = (int(value) for value in match.groups())
    return f"iC2C-C{chart_family:03d}-T{task_variant:02d}"


def legacy_task_id(task_id: str) -> str:
    if LEGACY_TASK_ID_RE.fullmatch(task_id):
        return task_id
    match = DISPLAY_TASK_ID_RE.fullmatch(task_id)
    if not match:
        raise ValueError(f"Unsupported benchmark task id: {task_id}")
    chart_family, task_variant = (int(value) for value in match.groups())
    return f"seed_{chart_family:04d}_d{task_variant:02d}"


@dataclass(frozen=True, slots=True)
class IntrinsicDifficulty:
    version: str
    label: str
    score: int
    interaction_specification: int
    target_grounding: int
    visual_specification: int
    data_transformation: int
    signals: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_STATEFUL_EFFECTS = {
    "filter", "legend_toggle", "range_pan", "range_resize", "select",
    "time_window_position_change", "time_window_size_change", "toggle_visibility",
}
_MANIPULATION_EFFECTS = {
    "brush_pan", "brush_resize", "brush_select", "drilldown", "drillup", "overview_pan",
    "pan", "reposition", "reset_state", "rotate", "timeline_play", "zoom",
}
_HARD_TARGET_TOKENS = {
    "arc", "canvas", "cell", "handle", "link", "node", "point", "region", "ribbon",
    "segment", "slice", "stage", "sunburst", "treemap", "visual_map",
}
_COMPOSITE_FORM_TOKENS = {"mixed", "multi", "stacked", "panel", "map_", "calendar", "3d"}
_COMPLEX_LAYOUT_TOKENS = {"linked", "multi", "small_multiple", "dashboard", "timeline", "hierarch"}
_TRANSFORMATION_ASPECTS = {
    "aggregation_match", "derived_summary", "five_number_summary", "height_and_color_mapping",
    "hierarchy_match", "indicator_series_mapping", "panel_metric_series_mapping",
    "quantile_mapping", "raw_observation_mapping", "region_value_mapping",
    "series_mapping", "size_mapping", "source_target_value_match", "summary_table_mapping",
}


def assess_intrinsic_difficulty(
    *,
    public_task: dict[str, Any],
    rubric_task: dict[str, Any],
    description: dict[str, Any] | None = None,
) -> IntrinsicDifficulty:
    tree = rubric_task.get("rubric_tree") or {}
    data_leaves = _leaves(tree.get("data_fidelity"))
    static_leaves = _leaves(tree.get("static_visual_correctness"))
    interaction_leaves = _leaves(tree.get("interaction_correctness"))

    actions: dict[tuple[str, str], set[str]] = {}
    for item in interaction_leaves:
        trigger, target = str(item.get("trigger") or ""), str(item.get("target") or "")
        if not trigger or trigger == "interaction":
            continue
        actions.setdefault((trigger, target), set()).add(str(item.get("effect") or ""))
    effects = {effect for values in actions.values() for effect in values if effect}
    targets = {target for _, target in actions if target}

    semantic_bonus = 10 if effects & _MANIPULATION_EFFECTS else 5 if effects & _STATEFUL_EFFECTS else 0
    interaction_score = min(40, 4 * len(actions) + min(8, 2 * max(0, len(effects) - 2)) + semantic_bonus)

    hardest_target = 9 if any(any(token in target.lower() for token in _HARD_TARGET_TOKENS) for target in targets) else 5
    target_score = min(20, min(11, 3 * len(targets)) + hardest_target)

    summary = rubric_task.get("task_summary") or {}
    chart_form = str(summary.get("chart_form") or (description or {}).get("chart_form") or "").lower()
    layout = str(summary.get("layout") or (description or {}).get("layout") or "").lower()
    visual_score = min(
        20,
        min(12, round(max(0, len(static_leaves) - 6) * 1.5))
        + (4 if any(token in chart_form for token in _COMPOSITE_FORM_TOKENS) else 0)
        + (4 if any(token in layout for token in _COMPLEX_LAYOUT_TOKENS) else 0),
    )

    transformation_count = len({str(item.get("aspect") or "") for item in data_leaves} & _TRANSFORMATION_ASPECTS)
    data_score = min(
        20,
        min(8, 2 * max(0, len(data_leaves) - 5))
        + min(9, 3 * transformation_count)
        + (3 if len(public_task.get("data_files") or []) > 1 else 0),
    )

    score = interaction_score + target_score + visual_score + data_score
    label = "easy" if score <= 39 else "medium" if score <= 64 else "hard"
    return IntrinsicDifficulty(
        version="intrinsic_v1",
        label=label,
        score=score,
        interaction_specification=interaction_score,
        target_grounding=target_score,
        visual_specification=visual_score,
        data_transformation=data_score,
        signals={
            "semantic_action_count": len(actions),
            "distinct_effect_count": len(effects),
            "distinct_target_count": len(targets),
            "data_rubric_leaf_count": len(data_leaves),
            "static_rubric_leaf_count": len(static_leaves),
            "interaction_rubric_leaf_count": len(interaction_leaves),
            "transformation_aspect_count": transformation_count,
            "data_file_count": len(public_task.get("data_files") or []),
        },
    )


def _leaves(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, list):
        return [leaf for value in node for leaf in _leaves(value)]
    if not isinstance(node, dict):
        return []
    if node.get("children") is None and node.get("id"):
        return [node]
    return [leaf for value in node.values() for leaf in _leaves(value)]
