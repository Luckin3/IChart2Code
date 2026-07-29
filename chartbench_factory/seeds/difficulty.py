from __future__ import annotations

from dataclasses import dataclass


PARENT_DIFFICULTY_BASE = {
    "easy": 20,
    "medium": 45,
    "hard": 70,
}

OPERATOR_WEIGHTS = {
    "data_replace": 4,
    "style_change": 4,
    "light_layout_change": 6,
    "default_state_change": 6,
    "interaction_addition": 8,
    "interaction_remove": 7,
}

INTERACTION_TYPE_ALIASES = {
    "brush_select": "brush",
}

INTERACTION_TYPE_WEIGHTS = {
    "tooltip": 4,
    "highlight": 6,
    "legend_toggle": 6,
    "select": 8,
    "filter": 8,
    "reset_view": 8,
    "zoom": 10,
    "brush": 10,
    "drilldown": 12,
}


@dataclass(slots=True)
class DifficultyAssessment:
    label: str
    score: int
    seed_base: int
    operator_delta: int
    interaction_delta: int
    combination_delta: int
    rationale: str


def normalize_interaction_type(interaction_type: str) -> str:
    return INTERACTION_TYPE_ALIASES.get(interaction_type, interaction_type)


def compute_difficulty_assessment(
    *,
    parent_difficulty: str,
    selected_operators: list[str],
    added_required_interactions: int = 0,
    added_interaction_types: list[str] | None = None,
) -> DifficultyAssessment:
    if parent_difficulty not in PARENT_DIFFICULTY_BASE:
        allowed = ", ".join(sorted(PARENT_DIFFICULTY_BASE))
        raise ValueError(
            f"Unknown parent difficulty '{parent_difficulty}'. Expected one of: {allowed}."
        )

    unknown_operators = [
        operator for operator in selected_operators if operator not in OPERATOR_WEIGHTS
    ]
    if unknown_operators:
        raise ValueError(f"Unknown operator(s): {', '.join(sorted(unknown_operators))}.")

    added_interaction_types = added_interaction_types or []
    normalized_interaction_types = [
        normalize_interaction_type(interaction_type)
        for interaction_type in added_interaction_types
    ]
    unknown_interactions = [
        interaction_type
        for interaction_type in normalized_interaction_types
        if interaction_type not in INTERACTION_TYPE_WEIGHTS
    ]
    if unknown_interactions:
        raise ValueError(
            f"Unknown interaction type(s): {', '.join(sorted(unknown_interactions))}."
        )

    seed_base = PARENT_DIFFICULTY_BASE[parent_difficulty]
    operator_delta = sum(OPERATOR_WEIGHTS[operator] for operator in selected_operators)
    interaction_delta = (added_required_interactions * 8) + sum(
        INTERACTION_TYPE_WEIGHTS[interaction_type]
        for interaction_type in normalized_interaction_types
    )
    combination_delta = max(0, len(selected_operators) - 1) * 4
    score = seed_base + operator_delta + interaction_delta + combination_delta

    if score <= 34:
        label = "easy"
    elif score <= 64:
        label = "medium"
    else:
        label = "hard"

    rationale = (
        f"seed_base={seed_base} ({parent_difficulty}); "
        f"operators={selected_operators} (+{operator_delta}); "
        f"added_required_interactions={added_required_interactions} "
        f"and added_interaction_types={added_interaction_types} (+{interaction_delta}); "
        f"combination_delta=+{combination_delta}; final_score={score} -> {label}"
    )
    return DifficultyAssessment(
        label=label,
        score=score,
        seed_base=seed_base,
        operator_delta=operator_delta,
        interaction_delta=interaction_delta,
        combination_delta=combination_delta,
        rationale=rationale,
    )
