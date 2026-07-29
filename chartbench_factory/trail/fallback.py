from __future__ import annotations

import re
from typing import Any, Mapping

from .contracts import CHECKLIST_VERSION, validate_checklist


FALLBACK_MAPPING_VERSION = "trail_fallback_maps_v1"
FALLBACK_TOKENIZATION_VERSION = "trail_fallback_tokenization_v1"
TRIGGERS = (
    ("hover", re.compile(r"\b(?:hover|mouseover|tooltip)\b", re.I)),
    ("click", re.compile(r"\b(?:click|toggle|select|filter|highlight|pin|drill|back|button|legend)\b", re.I)),
    ("drag", re.compile(r"\b(?:drag|brush|slider|pan|range)\b", re.I)),
    ("wheel", re.compile(r"\b(?:wheel|scroll|zoom)\b", re.I)),
)
TARGETS = (
    ("legend item", re.compile(r"\blegend\b", re.I)),
    ("bar mark", re.compile(r"\bbar\b", re.I)),
    ("point mark", re.compile(r"\b(?:point|dot)\b", re.I)),
    ("line or area mark", re.compile(r"\b(?:line|area)\b", re.I)),
    ("slice or arc mark", re.compile(r"\b(?:slice|arc|pie)\b", re.I)),
    ("node or edge", re.compile(r"\b(?:node|edge|link)\b", re.I)),
    ("hierarchical region", re.compile(r"\b(?:treemap|sunburst|parent|branch)\b", re.I)),
    ("map region", re.compile(r"\b(?:map|country|province|region)\b", re.I)),
    ("slider handle", re.compile(r"\b(?:slider|handle|range)\b", re.I)),
    ("button or control", re.compile(r"\b(?:button|control|back|breadcrumb)\b", re.I)),
    ("chart area", re.compile(r"\b(?:plot|chart|canvas)\b", re.I)),
)
EFFECTS = (
    ("show_tooltip", re.compile(r"\btooltip\b", re.I)),
    ("highlight_or_dim", re.compile(r"\b(?:highlight|dim|emphasis)\b", re.I)),
    ("toggle_visibility", re.compile(r"\b(?:toggle|hide|show).*\b(?:series|legend)|\blegend.*\btoggle\b", re.I)),
    ("filter_or_update", re.compile(r"\b(?:filter|update|linked)\b", re.I)),
    ("select_pin", re.compile(r"\b(?:select|pin|focus)\b", re.I)),
    ("range_change", re.compile(r"\b(?:zoom|pan|brush|slider|range|window)\b", re.I)),
    ("drill_navigation", re.compile(r"\b(?:drill|back|breadcrumb|navigate)\b", re.I)),
    ("reset", re.compile(r"\breset|restore\b", re.I)),
)


def build_fallback_checklist(task: Mapping[str, Any]) -> dict[str, Any]:
    task_id = str(task.get("task_id") or "").strip()
    requirements = _requirements(str(task.get("instruction") or ""))
    interaction_checks: list[dict[str, Any]] = []
    uncompiled: list[str] = []
    for index, sentence in enumerate(requirements, start=1):
        trigger = _first_match(sentence, TRIGGERS)
        if trigger is None:
            uncompiled.append(sentence)
            continue
        interaction_checks.append(
            {
                "id": f"fallback_interaction_{index:03d}",
                "kind": "single",
                "description": sentence,
                "trigger": trigger,
                "target": _first_match(sentence, TARGETS) or "chart area",
                "effect": _first_match(sentence, EFFECTS) or "observable_state_change",
                "expected": sentence,
            }
        )
    payload = {
        "schema_version": CHECKLIST_VERSION,
        "task_id": task_id,
        "static_checks": [
            {"id": "fallback_static_001", "description": "The candidate satisfies the offline runtime contract.", "evidence_kind": "code"},
            {"id": "fallback_static_002", "description": "The candidate binds the provided task data.", "evidence_kind": "data_binding"},
            {"id": "fallback_static_003", "description": "The candidate produces a visible default chart render.", "evidence_kind": "default_render"},
        ],
        "interaction_checks": interaction_checks,
        "fallback_uncompiled_requirements": uncompiled,
    }
    return validate_checklist(payload, expected_task_id=task_id)


def _requirements(instruction: str) -> list[str]:
    match = re.search(
        r"Interaction requirements\s*:\s*(.*?)(?=\n\s*(?:Default state|Output requirements|Chart semantics)\s*:|\Z)",
        instruction,
        flags=re.I | re.S,
    )
    if not match:
        return []
    block = match.group(1).strip()
    parts = re.split(r"(?:\r?\n\s*[-*]\s*|\r?\n+|(?<=[.!?])\s+(?=[A-Z]))", block)
    return [re.sub(r"^[-*]\s*", "", part).strip() for part in parts if part.strip()]


def _first_match(text: str, table: tuple[tuple[str, re.Pattern[str]], ...]) -> str | None:
    for value, pattern in table:
        if pattern.search(text):
            return value
    return None
