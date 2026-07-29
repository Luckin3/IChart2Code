from __future__ import annotations

import json
import shutil
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class DerivedTaskContext:
    repo_root: Path
    derived_task_id: str
    parent_seed_id: str
    selected_operators: list[str]
    derived_dir: Path
    canonical_root: Path
    canonical_data_dir: Path
    candidate_html_path: Path
    candidate_png_path: Path
    verified_html_path: Path
    verified_png_path: Path
    candidate_context_path: Path
    candidate_request_path: Path
    candidate_generation_path: Path
    derived_task_spec_path: Path
    modification_plan_path: Path
    parent_latent_spec_path: Path
    parent_observed_image_path: Path
    parent_data_paths: list[Path]
    task_data_paths: list[Path]
    derived_task_spec: dict[str, Any]
    normalized_derived_task_spec: dict[str, Any]
    modification_plan: dict[str, Any]
    parent_latent_spec: dict[str, Any]
    data_replace_required: bool


def load_derived_task_context(repo_root: str | Path, derived_task_id: str) -> DerivedTaskContext:
    repo_root = Path(repo_root)
    derived_task_spec_path = _locate_derived_task_spec_path(repo_root, derived_task_id)
    derived_dir = derived_task_spec_path.parent
    derived_task_spec = _read_json(derived_task_spec_path)
    parent_seed_id = derived_task_spec["parent_seed_id"]

    modification_plan_path = derived_dir / "modification_plan.json"
    if not modification_plan_path.is_file():
        raise FileNotFoundError(f"Missing modification plan: {modification_plan_path}")
    modification_plan = _read_json(modification_plan_path)

    parent_latent_spec_path = repo_root / f"artifacts/seeds/{parent_seed_id}/latent_spec.json"
    if not parent_latent_spec_path.is_file():
        raise FileNotFoundError(f"Missing parent latent spec: {parent_latent_spec_path}")
    parent_latent_spec = _read_json(parent_latent_spec_path)

    parent_observed_image_path = repo_root / parent_latent_spec["evidence_bundle"]["observed_reference_image"]
    if not parent_observed_image_path.is_file():
        raise FileNotFoundError(f"Missing parent observed image: {parent_observed_image_path}")

    canonical_root = repo_root / "artifacts" / "benchmark" / "canonical" / derived_task_id
    canonical_data_dir = canonical_root / "data"
    canonical_data_dir.mkdir(parents=True, exist_ok=True)

    parent_data_paths = [repo_root / data_file for data_file in parent_latent_spec["evidence_bundle"]["data_files"]]
    task_data_paths: list[Path] = []
    for source_path in parent_data_paths:
        if not source_path.is_file():
            raise FileNotFoundError(f"Missing parent data file: {source_path}")
        destination_path = canonical_data_dir / source_path.name
        if not destination_path.exists():
            shutil.copy2(source_path, destination_path)
        task_data_paths.append(destination_path)

    normalized_derived_task_spec = _normalize_derived_task_spec(
        derived_task_spec=derived_task_spec,
        derived_task_id=derived_task_id,
        parent_latent_spec=parent_latent_spec,
    )

    return DerivedTaskContext(
        repo_root=repo_root,
        derived_task_id=derived_task_id,
        parent_seed_id=parent_seed_id,
        selected_operators=list(derived_task_spec.get("selected_operators", [])),
        derived_dir=derived_dir,
        canonical_root=canonical_root,
        canonical_data_dir=canonical_data_dir,
        candidate_html_path=canonical_root / "reference_candidate.html",
        candidate_png_path=canonical_root / "reference_candidate.png",
        verified_html_path=canonical_root / "reference.html",
        verified_png_path=canonical_root / "reference.png",
        candidate_context_path=canonical_root / "candidate_context.json",
        candidate_request_path=canonical_root / "candidate_request.md",
        candidate_generation_path=canonical_root / "candidate_generation.json",
        derived_task_spec_path=derived_task_spec_path,
        modification_plan_path=modification_plan_path,
        parent_latent_spec_path=parent_latent_spec_path,
        parent_observed_image_path=parent_observed_image_path,
        parent_data_paths=parent_data_paths,
        task_data_paths=task_data_paths,
        derived_task_spec=derived_task_spec,
        normalized_derived_task_spec=normalized_derived_task_spec,
        modification_plan=modification_plan,
        parent_latent_spec=parent_latent_spec,
        data_replace_required="data_replace" in derived_task_spec.get("selected_operators", []),
    )


def _locate_derived_task_spec_path(repo_root: Path, derived_task_id: str) -> Path:
    matches = sorted(
        (repo_root / "artifacts" / "derived").glob(f"seed_*/{derived_task_id}/derived_task_spec.json")
    )
    if not matches:
        raise FileNotFoundError(f"Could not find derived task spec for '{derived_task_id}'.")
    if len(matches) > 1:
        raise ValueError(f"Found multiple derived task specs for '{derived_task_id}'.")
    return matches[0]


def _normalize_derived_task_spec(
    *,
    derived_task_spec: dict[str, Any],
    derived_task_id: str,
    parent_latent_spec: dict[str, Any],
) -> dict[str, Any]:
    document = deepcopy(derived_task_spec)
    canonical_base = Path("artifacts") / "benchmark" / "canonical" / derived_task_id
    document["derived_assets"] = {
        "data_files": [
            (canonical_base / "data" / Path(path).name).as_posix()
            for path in parent_latent_spec["evidence_bundle"]["data_files"]
        ],
        "reference_candidate_html": (canonical_base / "reference_candidate.html").as_posix(),
        "reference_candidate_image": (canonical_base / "reference_candidate.png").as_posix(),
        "verified_reference_html": (canonical_base / "reference.html").as_posix(),
        "verified_reference_image": (canonical_base / "reference.png").as_posix(),
    }
    return document


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
