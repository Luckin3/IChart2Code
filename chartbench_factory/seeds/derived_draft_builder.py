from __future__ import annotations

import json
from dataclasses import asdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chartbench_factory.seed_editor.service import SeedEditorService
from chartbench_factory.seeds.difficulty import DifficultyAssessment
from chartbench_factory.seeds.difficulty import compute_difficulty_assessment


@dataclass(slots=True)
class DraftDefinition:
    selected_operators: list[str]
    operator_parameters: dict[str, Any]
    instruction_suffix: str
    modification_entries: list[dict[str, Any]]
    derived_interactions: list[dict[str, Any]]
    added_required_interactions: int = 0
    added_interaction_types: list[str] | None = None


@dataclass(slots=True)
class DerivedDraftBuildResult:
    seed_id: str
    derived_task_ids: list[str]
    output_root: str


class DerivedDraftBuilder:
    def __init__(self, repo_root: str | Path):
        self.repo_root = Path(repo_root)
        self.service = SeedEditorService(repo_root=self.repo_root)
        template_dir = self.repo_root / "src" / "chartbench_factory" / "schema" / "templates"
        fallback_template_dir = Path(__file__).resolve().parents[1] / "schema" / "templates"
        self.modification_template_path = self._select_template_path(
            template_dir / "modification_plan.template.json",
            fallback_template_dir / "modification_plan.template.json",
        )
        self.derived_spec_template_path = self._select_template_path(
            template_dir / "derived_task_spec.template.json",
            fallback_template_dir / "derived_task_spec.template.json",
        )

    def generate_for_seed(
        self,
        seed_id: str,
        *,
        min_drafts: int = 4,
        max_drafts: int = 6,
    ) -> DerivedDraftBuildResult:
        if min_drafts < 1:
            raise ValueError("min_drafts must be at least 1.")
        if max_drafts < min_drafts:
            raise ValueError("max_drafts must be greater than or equal to min_drafts.")

        payload = self.service.load_seed_documents(seed_id)
        latent_spec = payload["latent_spec"]
        if not latent_spec["task_derivation_spec"]["rebuild_template"]["enabled"]:
            raise ValueError(f"Seed '{seed_id}' does not have rebuild derivation enabled.")

        draft_definitions = self._build_draft_definitions(latent_spec)
        if len(draft_definitions) < min_drafts:
            raise ValueError(
                f"Seed '{seed_id}' only supports {len(draft_definitions)} draft patterns, "
                f"which is below min_drafts={min_drafts}."
            )
        draft_definitions = draft_definitions[:max_drafts]

        derived_root = self.repo_root / "artifacts" / "derived" / seed_id
        derived_root.mkdir(parents=True, exist_ok=True)

        derived_task_ids: list[str] = []
        for index, draft in enumerate(draft_definitions, start=1):
            derived_task_id = f"{seed_id}_d{index:02d}"
            derived_dir = derived_root / derived_task_id
            (derived_dir / "data").mkdir(parents=True, exist_ok=True)

            difficulty = compute_difficulty_assessment(
                parent_difficulty=latent_spec["normalized_spec"]["quality_spec"]["difficulty"],
                selected_operators=draft.selected_operators,
                added_required_interactions=draft.added_required_interactions,
                added_interaction_types=draft.added_interaction_types,
            )

            modification_plan = self._build_modification_plan_document(
                latent_spec=latent_spec,
                derived_task_id=derived_task_id,
                draft=draft,
            )
            derived_task_spec = self._build_derived_task_spec_document(
                latent_spec=latent_spec,
                derived_task_id=derived_task_id,
                draft=draft,
                difficulty=difficulty,
            )

            self._write_json(derived_dir / "modification_plan.json", modification_plan)
            self._write_json(derived_dir / "derived_task_spec.json", derived_task_spec)
            derived_task_ids.append(derived_task_id)

        return DerivedDraftBuildResult(
            seed_id=seed_id,
            derived_task_ids=derived_task_ids,
            output_root=str(derived_root),
        )

    def _build_draft_definitions(self, latent_spec: dict[str, Any]) -> list[DraftDefinition]:
        interactions = latent_spec["normalized_spec"]["interaction_spec"]["interactions"]
        chart_form = latent_spec["normalized_spec"]["visual_spec"]["chart_form"]
        visible_text = latent_spec.get("evidence_bundle", {}).get("visible_text", {})
        title = visible_text.get("title", "")
        legend_labels = visible_text.get("legend_labels", [])

        definitions: list[DraftDefinition] = [
            self._style_change_draft(interactions),
            self._data_replace_draft(latent_spec),
            self._data_plus_style_draft(latent_spec),
        ]

        if self._supports_interaction_addition(chart_form, interactions):
            definitions.append(self._interaction_addition_draft(interactions, chart_form))
        elif self._supports_light_layout_change(title, legend_labels):
            definitions.append(self._light_layout_change_draft(interactions))

        if self._supports_default_state_change(latent_spec):
            definitions.append(self._style_plus_default_state_draft(interactions, chart_form))
        if self._supports_light_layout_change(title, legend_labels):
            definitions.append(self._light_layout_change_draft(interactions))
        if self._supports_interaction_remove(interactions):
            definitions.append(self._interaction_remove_draft(interactions))

        deduped: list[DraftDefinition] = []
        seen: set[tuple[str, ...]] = set()
        for definition in definitions:
            key = tuple(definition.selected_operators)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(definition)
        return deduped

    def _style_change_draft(self, interactions: list[dict[str, Any]]) -> DraftDefinition:
        return DraftDefinition(
            selected_operators=["style_change"],
            operator_parameters={
                "style_change": {
                    "palette_variant": "derived_palette_01",
                    "background_variant": "light_neutral",
                    "gridline_variant": "thin_low_contrast",
                    "tooltip_variant": "compact_card",
                }
            },
            instruction_suffix="Match the derived visual style while preserving the seed data semantics.",
            modification_entries=[
                {
                    "operator_type": "style_change",
                    "changes": [
                        "Apply a derived palette and background treatment.",
                        "Adjust the gridline and tooltip styles.",
                    ],
                    "forbidden_changes": [
                        "Do not change the underlying data values.",
                        "Do not change the chart form.",
                        "Do not change the required interaction set.",
                    ],
                    "compatibility_notes": "Pure style changes are the safest first draft pattern.",
                }
            ],
            derived_interactions=self._clone_interactions(interactions),
        )

    def _data_replace_draft(self, latent_spec: dict[str, Any]) -> DraftDefinition:
        interactions = latent_spec["normalized_spec"]["interaction_spec"]["interactions"]
        data_family = latent_spec["normalized_spec"]["data_spec"]["data_family"]
        return DraftDefinition(
            selected_operators=["data_replace"],
            operator_parameters={
                "data_replace": {
                    "replacement_strategy": "same_schema_same_chart_family",
                    "data_family": data_family,
                    "text_update_policy": "Update data-semantic text fields when the replacement data changes the meaning of the chart.",
                }
            },
            instruction_suffix="Use the derived replacement data while preserving the seed chart structure and interaction logic.",
            modification_entries=[
                {
                    "operator_type": "data_replace",
                    "changes": [
                        "Replace the source data with a same-schema derived table.",
                        "Update data-semantic text fields if needed.",
                    ],
                    "forbidden_changes": [
                        "Do not change the chart form.",
                        "Do not add new interactions.",
                        "Do not introduce extra layout components.",
                    ],
                    "compatibility_notes": "Same-schema replacement keeps the derived rebuild task evaluable.",
                }
            ],
            derived_interactions=self._clone_interactions(interactions),
        )

    def _data_plus_style_draft(self, latent_spec: dict[str, Any]) -> DraftDefinition:
        interactions = latent_spec["normalized_spec"]["interaction_spec"]["interactions"]
        data_family = latent_spec["normalized_spec"]["data_spec"]["data_family"]
        return DraftDefinition(
            selected_operators=["data_replace", "style_change"],
            operator_parameters={
                "data_replace": {
                    "replacement_strategy": "same_schema_same_chart_family",
                    "data_family": data_family,
                    "text_update_policy": "Update data-semantic text fields when the replacement data changes the meaning of the chart.",
                },
                "style_change": {
                    "palette_variant": "derived_palette_02",
                    "background_variant": "high_contrast",
                    "gridline_variant": "medium_emphasis",
                    "tooltip_variant": "high_contrast_card",
                },
            },
            instruction_suffix="Use the derived replacement data and the derived visual style while preserving the core chart structure.",
            modification_entries=[
                {
                    "operator_type": "data_replace",
                    "changes": [
                        "Replace the source data with a same-schema derived table.",
                        "Update data-semantic text fields if needed.",
                    ],
                    "forbidden_changes": [
                        "Do not change the chart form.",
                        "Do not change the required interaction set.",
                    ],
                    "compatibility_notes": "Pairing data replacement with style change creates a visibly richer but still stable draft.",
                },
                {
                    "operator_type": "style_change",
                    "changes": [
                        "Apply a second derived style variant that is visually distinct from the parent seed.",
                    ],
                    "forbidden_changes": [
                        "Do not add layout elements or controls.",
                    ],
                    "compatibility_notes": "The style change should remain screenshot-friendly and not obscure chart content.",
                },
            ],
            derived_interactions=self._clone_interactions(interactions),
        )

    def _interaction_addition_draft(
        self,
        interactions: list[dict[str, Any]],
        chart_form: str,
    ) -> DraftDefinition:
        interaction_type, trigger, target, effect = self._recommended_added_interaction(chart_form, interactions)
        derived_interactions = self._clone_interactions(interactions)
        derived_interactions.append(
            {
                "interaction_id": f"int_{len(derived_interactions) + 1:02d}",
                "type": interaction_type,
                "trigger": trigger,
                "target": target,
                "expected_effect": effect,
                "importance": "required",
            }
        )
        return DraftDefinition(
            selected_operators=["interaction_addition"],
            operator_parameters={
                "interaction_addition": {
                    "new_interaction_type": interaction_type,
                    "trigger": trigger,
                    "target": target,
                    "effect_policy": "screenshot_visible_feedback",
                }
            },
            instruction_suffix="Preserve the seed interactions and add the derived required interaction.",
            modification_entries=[
                {
                    "operator_type": "interaction_addition",
                    "changes": [
                        f"Add one required {interaction_type} interaction on {target}.",
                        "Ensure the added interaction produces screenshot-visible feedback.",
                    ],
                    "forbidden_changes": [
                        "Do not change the underlying data values.",
                        "Do not change the chart form.",
                        "Do not introduce multi-view behavior.",
                    ],
                    "compatibility_notes": "The added interaction should remain easy to execute in a browser-grounded evaluation.",
                }
            ],
            derived_interactions=derived_interactions,
            added_required_interactions=1,
            added_interaction_types=[interaction_type],
        )

    def _style_plus_default_state_draft(
        self,
        interactions: list[dict[str, Any]],
        chart_form: str,
    ) -> DraftDefinition:
        style_profile = self._default_state_style_profile(chart_form)
        return DraftDefinition(
            selected_operators=["style_change", "default_state_change"],
            operator_parameters={
                "style_change": style_profile["operator_parameters"],
                "default_state_change": {
                    "default_state_strategy": self._default_state_strategy(chart_form),
                }
            },
            instruction_suffix=(
                "Match both the derived visual style and the derived default state before any interaction is applied."
            ),
            modification_entries=[
                {
                    "operator_type": "style_change",
                    "changes": style_profile["changes"],
                    "forbidden_changes": [
                        "Do not change the underlying data values.",
                        "Do not change the chart form.",
                        "Do not introduce dashboard chrome or detached UI panels.",
                    ],
                    "compatibility_notes": style_profile["compatibility_notes"],
                },
                {
                    "operator_type": "default_state_change",
                    "changes": [
                        "Adjust the initial chart state while preserving the interaction set.",
                        "Use the default state as a companion emphasis layer rather than the sole branch identity.",
                    ],
                    "forbidden_changes": [
                        "Do not change the chart form.",
                        "Do not introduce a new interaction type.",
                        "Do not rely on a trivial opening-state tweak as the only visible difference from the parent.",
                    ],
                    "compatibility_notes": (
                        "Default-state changes are only retained when paired with a visibly distinct style branch."
                    ),
                }
            ],
            derived_interactions=self._clone_interactions(interactions),
        )

    def _light_layout_change_draft(self, interactions: list[dict[str, Any]]) -> DraftDefinition:
        return DraftDefinition(
            selected_operators=["light_layout_change"],
            operator_parameters={
                "light_layout_change": {
                    "layout_variant": "reposition_existing_metadata_only",
                }
            },
            instruction_suffix="Match the derived light layout while preserving the chart structure and interactions.",
            modification_entries=[
                {
                    "operator_type": "light_layout_change",
                    "changes": [
                        "Slightly reposition existing title, legend, or controls.",
                    ],
                    "forbidden_changes": [
                        "Do not introduce additional panels or dashboard structure.",
                        "Do not change the chart form or data.",
                    ],
                    "compatibility_notes": "Only use light layout changes when the parent seed exposes movable layout anchors.",
                }
            ],
            derived_interactions=self._clone_interactions(interactions),
        )

    def _interaction_remove_draft(self, interactions: list[dict[str, Any]]) -> DraftDefinition:
        remaining_interactions = self._clone_interactions(interactions[:-1])
        removed_interaction = interactions[-1]
        return DraftDefinition(
            selected_operators=["interaction_remove"],
            operator_parameters={
                "interaction_remove": {
                    "removed_interaction_type": removed_interaction["type"],
                    "removed_interaction_id": removed_interaction["interaction_id"],
                }
            },
            instruction_suffix="Preserve the simplified interaction set and do not implement the removed interaction.",
            modification_entries=[
                {
                    "operator_type": "interaction_remove",
                    "changes": [
                        f"Remove the required interaction '{removed_interaction['interaction_id']}' from the derived task.",
                    ],
                    "forbidden_changes": [
                        "Do not remove all interactions.",
                        "Do not change the chart form.",
                    ],
                    "compatibility_notes": "Interaction removal is only used when the parent seed already has multiple required interactions.",
                }
            ],
            derived_interactions=remaining_interactions,
        )

    def _build_modification_plan_document(
        self,
        *,
        latent_spec: dict[str, Any],
        derived_task_id: str,
        draft: DraftDefinition,
    ) -> dict[str, Any]:
        document = self._load_template(self.modification_template_path)
        document["derived_task_id"] = derived_task_id
        document["parent_seed_id"] = latent_spec["seed_id"]
        document["status"] = "draft"
        document["selected_operators"] = draft.selected_operators
        document["operator_rationale"] = self._build_operator_rationale(draft.selected_operators)
        document["planned_changes"] = draft.modification_entries
        document["derivation_notes"] = "Auto-generated draft. Human refinement is expected before reference generation."
        document["approval"] = {
            "reviewed": False,
            "reviewer": "TODO",
            "decision": "pending",
            "notes": "TODO",
        }
        return document

    def _build_derived_task_spec_document(
        self,
        *,
        latent_spec: dict[str, Any],
        derived_task_id: str,
        draft: DraftDefinition,
        difficulty: DifficultyAssessment,
    ) -> dict[str, Any]:
        document = self._load_template(self.derived_spec_template_path)
        seed_id = latent_spec["seed_id"]
        data_files = latent_spec["evidence_bundle"]["data_files"]
        canonical_base = Path("artifacts") / "benchmark" / "canonical" / derived_task_id
        derived_data_files = [
            (canonical_base / "data" / Path(data_file).name).as_posix()
            for data_file in data_files
        ]

        document["derived_task_id"] = derived_task_id
        document["parent_seed_id"] = seed_id
        document["derivation_status"] = "draft"
        document["selected_operators"] = draft.selected_operators
        document["operator_parameters"] = draft.operator_parameters
        document["source_snapshot"] = {
            "latent_spec_path": f"artifacts/seeds/{seed_id}/latent_spec.json",
            "evidence_root": f"artifacts/evidence/{seed_id}",
            "canonical_root": f"benchmark/canonical/{seed_id}",
        }
        document["derived_assets"] = {
            "data_files": derived_data_files,
            "reference_candidate_html": (canonical_base / "reference_candidate.html").as_posix(),
            "reference_candidate_image": (canonical_base / "reference_candidate.png").as_posix(),
            "verified_reference_html": (canonical_base / "reference.html").as_posix(),
            "verified_reference_image": (canonical_base / "reference.png").as_posix(),
        }
        document["derived_spec"] = {
            "data_spec": json.loads(json.dumps(latent_spec["normalized_spec"]["data_spec"])),
            "visual_spec": {
                "chart_form": latent_spec["normalized_spec"]["visual_spec"]["chart_form"],
                "layout": latent_spec["normalized_spec"]["visual_spec"]["layout"],
                "visible_text": json.loads(
                    json.dumps(
                        latent_spec.get("evidence_bundle", {}).get(
                            "visible_text",
                            {"title": "", "legend_labels": []},
                        )
                    )
                ),
                "style_constraints": self._build_style_constraints(draft.selected_operators),
                "layout_constraints": self._build_layout_constraints(draft.selected_operators),
            },
            "interaction_spec": {
                "default_state": self._build_default_state_text(draft.selected_operators),
                "interactions": draft.derived_interactions,
            },
            "quality_spec": {
                "difficulty": difficulty.label,
                "difficulty_score": difficulty.score,
                "difficulty_assessment": asdict(difficulty),
            },
        }
        document["instruction_summary"] = (
            "Rebuild the derived chart as a self-contained HTML artifact using the provided reference image, "
            f"data tables, and interaction specification. {draft.instruction_suffix}"
        )
        document["reference_generation"]["status"] = "pending"
        document["verification"] = {
            "human_verified": False,
            "reviewer": "TODO",
            "notes": "TODO",
            "status": "pending",
        }
        document["export"] = {
            "public_task_id": "",
            "public_task_path": "",
            "private_eval_bundle_path": "",
            "export_status": "pending",
        }
        return document

    def _build_operator_rationale(self, selected_operators: list[str]) -> str:
        if selected_operators == ["style_change"]:
            return "Create a low-risk visual-only derived rebuild task from the parent seed."
        if selected_operators == ["data_replace"]:
            return "Create a same-structure data-replacement draft while preserving the parent interaction logic."
        if selected_operators == ["data_replace", "style_change"]:
            return "Create a richer two-operator draft that changes both visible content and presentation without changing the chart family."
        if selected_operators == ["interaction_addition"]:
            return "Create an interaction-expansion draft that remains browser-evaluable."
        if selected_operators == ["style_change", "default_state_change"]:
            return (
                "Create a draft that combines a visible style identity with a meaningful default opening state, "
                "rather than using the opening state as a standalone branch."
            )
        if selected_operators == ["light_layout_change"]:
            return "Create a draft with only a light layout variation around existing metadata anchors."
        if selected_operators == ["interaction_remove"]:
            return "Create a simplified interaction draft from a more complex parent seed."
        return "Create a controlled derived rebuild task from the parent seed."

    def _build_style_constraints(self, selected_operators: list[str]) -> list[str]:
        constraints = [
            "Keep the chart within the same single-view reconstruction family as the parent seed."
        ]
        if "style_change" in selected_operators:
            constraints.append("Apply the specified derived visual style changes.")
        else:
            constraints.append("Preserve the parent seed's baseline visual style unless a minimal adjustment is required.")
        return constraints

    def _build_layout_constraints(self, selected_operators: list[str]) -> list[str]:
        constraints = [
            "Do not introduce additional panels, dashboards, or multi-view layouts."
        ]
        if "light_layout_change" in selected_operators:
            constraints.append("Only reposition existing title, legend, or controls if they are already present.")
        else:
            constraints.append("Preserve the parent seed's single-view layout structure.")
        return constraints

    def _build_default_state_text(self, selected_operators: list[str]) -> str:
        if "default_state_change" in selected_operators:
            return "Render the chart in the derived default state before any interaction is applied."
        return "Render the chart with no interaction applied."

    def _recommended_added_interaction(
        self,
        chart_form: str,
        interactions: list[dict[str, Any]],
    ) -> tuple[str, str, str, str]:
        existing_types = {interaction["type"] for interaction in interactions}
        if chart_form in {"bar", "stacked_bar", "line", "area", "stacked_area", "boxplot", "dot"}:
            if "select" not in existing_types:
                target = "bar_item" if "bar" in chart_form or chart_form == "boxplot" else "series_item"
                return (
                    "select",
                    "click",
                    target,
                    "Clicking an item selects it, makes the selected item visually emphasized, and relatively de-emphasizes the non-selected items.",
                )
            return (
                "highlight",
                "hover",
                "series_item",
                "Hovering over an item increases its visual emphasis without changing the layout.",
            )
        if chart_form in {"sunburst", "treemap"} and "drilldown" not in existing_types:
            return (
                "drilldown",
                "click",
                "hierarchy_item",
                "Clicking an item navigates into the selected hierarchy level and updates the visible chart state.",
            )
        if "highlight" not in existing_types:
            return (
                "highlight",
                "hover",
                "chart_item",
                "Hovering over an item increases its visual emphasis without changing the layout.",
            )
        return (
            "select",
            "click",
            "chart_item",
            "Clicking an item selects it and makes the selected item visually emphasized.",
        )

    def _default_state_strategy(self, chart_form: str) -> str:
        if chart_form in {"line", "area", "stacked_area"}:
            return "narrow_initial_time_window"
        if chart_form in {"sunburst", "treemap"}:
            return "preexpanded_hierarchy_level"
        if chart_form in {"heatmap", "parallel"}:
            return "preset_sort_or_filter_state"
        return "derived_initial_focus_state"

    def _supports_interaction_addition(
        self,
        chart_form: str,
        interactions: list[dict[str, Any]],
    ) -> bool:
        if chart_form == "map":
            return False
        if len(interactions) >= 3:
            return False
        return True

    def _supports_default_state_change(self, latent_spec: dict[str, Any]) -> bool:
        chart_form = latent_spec["normalized_spec"]["visual_spec"]["chart_form"]
        data_family = latent_spec["normalized_spec"]["data_spec"]["data_family"]
        interactions = latent_spec["normalized_spec"]["interaction_spec"]["interactions"]
        return (
            chart_form in {"line", "area", "stacked_area", "sunburst", "treemap", "heatmap", "parallel"}
            or data_family == "time_series"
            or len(interactions) >= 2
        )

    def _default_state_style_profile(self, chart_form: str) -> dict[str, Any]:
        if chart_form == "heatmap":
            return {
                "operator_parameters": {
                    "palette_variant": "contrast_matrix_teal_amber",
                    "cell_border_variant": "thin_white_separators",
                    "axis_label_variant": "compact_strong_headers",
                },
                "changes": [
                    "Apply a higher-contrast heatmap palette that separates strong and weak cells at a glance.",
                    "Use thin white cell separators and stronger header labels so the reordered opening view reads clearly.",
                    "Keep the chart as a chart-first heatmap rather than adding decorative layout chrome.",
                ],
                "compatibility_notes": (
                    "The style layer should make the reordered matrix more legible without changing the underlying values or interactions."
                ),
            }
        if chart_form in {"line", "area", "stacked_area"}:
            return {
                "operator_parameters": {
                    "palette_variant": "focus_window_contrast",
                    "marker_variant": "endpoints_or_focus_markers",
                    "gridline_variant": "subtle_y_guides",
                },
                "changes": [
                    "Apply a more contrast-led palette so the opening state reads as a deliberate new branch rather than the parent with a different window.",
                    "Use visible markers or endpoint emphasis to support the focused opening state.",
                    "Simplify guides to a chart-first analytical treatment with subtle horizontal references.",
                ],
                "compatibility_notes": (
                    "Sequential charts need a visible mark-and-guide identity so the default-state variant does not collapse into a pure windowing tweak."
                ),
            }
        if chart_form in {"bar", "stacked_bar", "dot", "radar", "pie", "funnel"}:
            return {
                "operator_parameters": {
                    "palette_variant": "bold_category_contrast",
                    "outline_variant": "crisp_mark_edges",
                    "label_variant": "compact_direct_labels",
                },
                "changes": [
                    "Apply a visibly distinct category palette with stronger mark edges or separators.",
                    "Use compact direct labels or clearer label contrast where it improves screenshot readability.",
                    "Keep the output chart-centric and avoid title or legend overlap.",
                ],
                "compatibility_notes": (
                    "Categorical charts need a visible mark-body shift so the opening-state branch stays distinct even before interaction."
                ),
            }
        if chart_form in {"mixed", "boxplot", "chord", "graph", "sankey", "treemap"}:
            return {
                "operator_parameters": {
                    "palette_variant": "structural_focus_contrast",
                    "stroke_variant": "foreground_outline_emphasis",
                    "label_variant": "reserved_space_labels",
                },
                "changes": [
                    "Apply a stronger foreground-background contrast so the default opening view has its own visual identity.",
                    "Use outline, separator, or connector emphasis that matches the chart form without adding extra panels.",
                    "Reserve label space carefully so the new style remains readable and non-occluding.",
                ],
                "compatibility_notes": (
                    "More complex chart forms still need a visible style branch when default state is used as an auxiliary difference."
                ),
            }
        return {
            "operator_parameters": {
                "palette_variant": "derived_palette_03",
                "background_variant": "light_structured",
                "gridline_variant": "medium_emphasis",
            },
            "changes": [
                "Apply a visibly distinct palette and foreground-background contrast.",
                "Use a cleaner guide treatment that supports the opening state without adding clutter.",
                "Keep the branch chart-first and screenshot-readable.",
            ],
            "compatibility_notes": (
                "Default-state branches must still carry a visible style identity even when no chart-form-specific profile is available."
            ),
        }

    def _supports_light_layout_change(self, title: str, legend_labels: list[str]) -> bool:
        return bool(title or legend_labels)

    def _supports_interaction_remove(self, interactions: list[dict[str, Any]]) -> bool:
        required_count = sum(1 for interaction in interactions if interaction.get("importance") == "required")
        return required_count >= 2

    @staticmethod
    def _clone_interactions(interactions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return json.loads(json.dumps(interactions))

    @staticmethod
    def _select_template_path(primary: Path, fallback: Path) -> Path:
        return primary if primary.is_file() else fallback

    @staticmethod
    def _load_template(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _write_json(path: Path, document: dict[str, Any]) -> None:
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
