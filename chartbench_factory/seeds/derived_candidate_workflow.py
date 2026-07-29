from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .derived_candidate_renderer import DerivedCandidateRenderer
from .derived_task_context import DerivedTaskContext, load_derived_task_context


def prepare_candidate(repo_root: str | Path, derived_task_id: str) -> dict[str, Any]:
    context = load_derived_task_context(repo_root, derived_task_id)

    normalized_spec = json.loads(json.dumps(context.normalized_derived_task_spec))
    normalized_spec["reference_generation"]["status"] = "prepared"
    _write_json(context.derived_task_spec_path, normalized_spec)

    _write_json(
        context.candidate_context_path,
        _build_candidate_context_document(context, derived_task_spec=normalized_spec),
    )
    context.candidate_request_path.write_text(_build_candidate_request_markdown(context), encoding="utf-8")

    generation_log = _load_generation_log(context)
    generation_log.update(
        _generation_log_payload(
            context,
            generation_log,
            stage="prepared",
        )
    )
    _write_json(context.candidate_generation_path, generation_log)

    return candidate_status(repo_root, derived_task_id)


def candidate_status(repo_root: str | Path, derived_task_id: str) -> dict[str, Any]:
    repo_root = Path(repo_root)
    derived_task_spec_path = _locate_derived_task_spec_path(repo_root, derived_task_id)
    derived_task_spec = _read_json(derived_task_spec_path)
    canonical_root = repo_root / "artifacts" / "benchmark" / "canonical" / derived_task_id
    generation_log_path = canonical_root / "candidate_generation.json"
    generation_log = _read_json(generation_log_path) if generation_log_path.is_file() else {}

    return {
        "derived_task_id": derived_task_id,
        "parent_seed_id": derived_task_spec["parent_seed_id"],
        "reference_generation_status": derived_task_spec["reference_generation"]["status"],
        "verification_status": derived_task_spec["verification"]["status"],
        "candidate_html_exists": (canonical_root / "reference_candidate.html").is_file(),
        "candidate_png_exists": (canonical_root / "reference_candidate.png").is_file(),
        "reference_html_exists": (canonical_root / "reference.html").is_file(),
        "reference_png_exists": (canonical_root / "reference.png").is_file(),
        "candidate_context_exists": (canonical_root / "candidate_context.json").is_file(),
        "candidate_request_exists": (canonical_root / "candidate_request.md").is_file(),
        "candidate_generation_exists": generation_log_path.is_file(),
        "data_replace_required": "data_replace" in derived_task_spec.get("selected_operators", []),
        "data_replace_completed": generation_log.get("data_replace_completed", False),
    }


def render_candidate(
    repo_root: str | Path,
    derived_task_id: str,
    *,
    renderer: DerivedCandidateRenderer | None = None,
) -> dict[str, Any]:
    context = load_derived_task_context(repo_root, derived_task_id)
    if not context.candidate_html_path.is_file():
        raise FileNotFoundError(f"Candidate HTML not found: {context.candidate_html_path}")

    renderer = renderer or DerivedCandidateRenderer()
    viewport = context.normalized_derived_task_spec["reference_generation"]["viewport"]
    renderer.render(
        html_path=context.candidate_html_path,
        png_path=context.candidate_png_path,
        viewport=viewport,
    )

    derived_task_spec = _read_json(context.derived_task_spec_path)
    derived_task_spec["derived_assets"] = context.normalized_derived_task_spec["derived_assets"]
    derived_task_spec["reference_generation"]["status"] = "candidate_rendered"
    _write_json(context.derived_task_spec_path, derived_task_spec)
    _write_json(
        context.candidate_context_path,
        _build_candidate_context_document(context, derived_task_spec=derived_task_spec),
    )

    generation_log = _load_generation_log(context)
    generation_log.update(
        _generation_log_payload(
            context,
            generation_log,
            stage="candidate_rendered",
        )
    )
    _write_json(context.candidate_generation_path, generation_log)

    return candidate_status(repo_root, derived_task_id)


def promote_candidate(
    repo_root: str | Path,
    derived_task_id: str,
    *,
    reviewer: str,
    notes: str,
) -> dict[str, Any]:
    context = load_derived_task_context(repo_root, derived_task_id)
    if not context.candidate_html_path.is_file():
        raise FileNotFoundError(f"Candidate HTML not found: {context.candidate_html_path}")
    if not context.candidate_png_path.is_file():
        raise FileNotFoundError(f"Candidate PNG not found: {context.candidate_png_path}")

    generation_log = _load_generation_log(context)
    if context.data_replace_required and not generation_log.get("data_replace_completed", False):
        raise ValueError("Cannot promote data_replace task before data_replace_completed is true.")

    shutil.copy2(context.candidate_html_path, context.verified_html_path)
    shutil.copy2(context.candidate_png_path, context.verified_png_path)

    derived_task_spec = _read_json(context.derived_task_spec_path)
    derived_task_spec["derived_assets"] = context.normalized_derived_task_spec["derived_assets"]
    derived_task_spec["reference_generation"]["status"] = "promoted"
    derived_task_spec["verification"]["human_verified"] = True
    derived_task_spec["verification"]["reviewer"] = reviewer
    derived_task_spec["verification"]["notes"] = notes
    derived_task_spec["verification"]["status"] = "approved"
    _write_json(context.derived_task_spec_path, derived_task_spec)
    _write_json(
        context.candidate_context_path,
        _build_candidate_context_document(context, derived_task_spec=derived_task_spec),
    )

    generation_log.update(
        _generation_log_payload(
            context,
            generation_log,
            stage="promoted",
            reviewer=reviewer,
            approval_notes=notes,
        )
    )
    _write_json(context.candidate_generation_path, generation_log)

    return candidate_status(repo_root, derived_task_id)


def _build_candidate_context_document(
    context: DerivedTaskContext,
    *,
    derived_task_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    derived_task_spec = derived_task_spec or context.normalized_derived_task_spec
    return {
        "derived_task_id": context.derived_task_id,
        "parent_seed_id": context.parent_seed_id,
        "selected_operators": context.selected_operators,
        "data_replace_required": context.data_replace_required,
        "input_paths": {
            "parent_latent_spec": _relative_to_repo(context.parent_latent_spec_path, context.repo_root),
            "parent_observed_image": _relative_to_repo(
                context.parent_observed_image_path, context.repo_root
            ),
            "parent_data_files": [
                _relative_to_repo(path, context.repo_root) for path in context.parent_data_paths
            ],
            "derived_task_spec": _relative_to_repo(context.derived_task_spec_path, context.repo_root),
            "modification_plan": _relative_to_repo(context.modification_plan_path, context.repo_root),
        },
        "output_paths": {
            "candidate_html": _relative_to_repo(context.candidate_html_path, context.repo_root),
            "candidate_png": _relative_to_repo(context.candidate_png_path, context.repo_root),
            "verified_html": _relative_to_repo(context.verified_html_path, context.repo_root),
            "verified_png": _relative_to_repo(context.verified_png_path, context.repo_root),
            "task_data_files": [_relative_to_repo(path, context.repo_root) for path in context.task_data_paths],
        },
        "reference_generation": derived_task_spec["reference_generation"],
        "derived_task_spec": derived_task_spec,
        "modification_plan": context.modification_plan,
    }


def _generation_log_payload(
    context: DerivedTaskContext,
    generation_log: dict[str, Any],
    *,
    stage: str,
    reviewer: str | None = None,
    approval_notes: str | None = None,
) -> dict[str, Any]:
    existing_approval = generation_log.get("approval", {})
    approval = {
        "approved": False,
        "reviewer": existing_approval.get("reviewer"),
        "notes": existing_approval.get("notes"),
        "status": existing_approval.get("status", "pending"),
    }
    if stage == "promoted":
        approval = {
            "approved": True,
            "reviewer": reviewer,
            "notes": approval_notes,
            "status": "approved",
        }

    return {
        "derived_task_id": context.derived_task_id,
        "stage": stage,
        "data_replace_required": context.data_replace_required,
        "data_replace_completed": generation_log.get("data_replace_completed", False),
        "candidate_html_written": context.candidate_html_path.is_file(),
        "candidate_png_written": context.candidate_png_path.is_file(),
        "verified_html_written": context.verified_html_path.is_file(),
        "verified_png_written": context.verified_png_path.is_file(),
        "output_files": {
            "candidate_html": _relative_to_repo(context.candidate_html_path, context.repo_root),
            "candidate_png": _relative_to_repo(context.candidate_png_path, context.repo_root),
            "verified_html": _relative_to_repo(context.verified_html_path, context.repo_root),
            "verified_png": _relative_to_repo(context.verified_png_path, context.repo_root),
            "task_data_files": [_relative_to_repo(path, context.repo_root) for path in context.task_data_paths],
        },
        "approval": approval,
        "notes": generation_log.get("notes", []),
    }


def _build_candidate_request_markdown(context: DerivedTaskContext) -> str:
    lines = [
        f"# Candidate Request: {context.derived_task_id}",
        "",
        "Prepare a fully offline, self-contained, single-file `reference_candidate.html`.",
        "",
        "## Required Inputs",
        f"- Parent latent spec: `{_relative_to_repo(context.parent_latent_spec_path, context.repo_root)}`",
        f"- Parent observed image: `{_relative_to_repo(context.parent_observed_image_path, context.repo_root)}`",
        f"- Derived task spec: `{_relative_to_repo(context.derived_task_spec_path, context.repo_root)}`",
        f"- Modification plan: `{_relative_to_repo(context.modification_plan_path, context.repo_root)}`",
    ]
    lines.extend(
        [
            f"- Parent data file: `{_relative_to_repo(path, context.repo_root)}`"
            for path in context.parent_data_paths
        ]
    )
    lines.extend(
        [
            "",
            "## Canonical Outputs",
            f"- Candidate HTML: `{_relative_to_repo(context.candidate_html_path, context.repo_root)}`",
            f"- Candidate PNG: `{_relative_to_repo(context.candidate_png_path, context.repo_root)}`",
            f"- Final HTML: `{_relative_to_repo(context.verified_html_path, context.repo_root)}`",
            f"- Final PNG: `{_relative_to_repo(context.verified_png_path, context.repo_root)}`",
            "",
            "## Non-Negotiable Rules",
            "- The HTML must be fully offline and self-contained.",
            "- The screenshot must represent the `default_state` defined in the derived task spec.",
            "- Do not add network dependencies.",
        ]
    )
    if context.data_replace_required:
        lines.extend(
            [
                "- This task requires `data_replace`.",
                "- Overwrite the canonical `data/` files in place with the replacement tables.",
                "- Preserve the parent schema by default unless the task explicitly requires otherwise.",
            ]
        )
    return "\n".join(lines) + "\n"


def _load_generation_log(context: DerivedTaskContext) -> dict[str, Any]:
    if context.candidate_generation_path.is_file():
        return _read_json(context.candidate_generation_path)
    return {}


def _locate_derived_task_spec_path(repo_root: Path, derived_task_id: str) -> Path:
    matches = sorted(
        (repo_root / "artifacts" / "derived").glob(f"seed_*/{derived_task_id}/derived_task_spec.json")
    )
    if not matches:
        raise FileNotFoundError(f"Could not find derived task spec for '{derived_task_id}'.")
    if len(matches) > 1:
        raise ValueError(f"Found multiple derived task specs for '{derived_task_id}'.")
    return matches[0]


def _relative_to_repo(path: Path, repo_root: Path) -> str:
    return path.relative_to(repo_root).as_posix()


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
