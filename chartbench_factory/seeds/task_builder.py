from __future__ import annotations

import json
import shutil
from dataclasses import asdict
from dataclasses import dataclass
from pathlib import Path

from chartbench_factory.schema import validate_document
from chartbench_factory.seed_editor.service import SeedEditorService


@dataclass(slots=True)
class TaskExportResult:
    task_id: str
    task_path: str


class TaskBuilder:
    def __init__(self, repo_root: str | Path):
        self.repo_root = Path(repo_root)
        self.service = SeedEditorService(repo_root=self.repo_root)
        self.template_path = self.repo_root / "src" / "chartbench_factory" / "schema" / "templates" / "task.template.json"
        self.default_template_path = (
            Path(__file__).resolve().parents[1] / "schema" / "templates" / "task.template.json"
        )

    def export_rebuild_task(self, seed_id: str, *, task_id: str | None = None) -> TaskExportResult:
        payload = self.service.load_seed_documents(seed_id)
        latent_spec = payload["latent_spec"]
        review = payload["review"]
        if not review["final_decision"].get("approved_for_benchmark"):
            raise ValueError(f"Seed '{seed_id}' is not approved for benchmark export.")

        task_id = task_id or seed_id.replace("seed_", "chart_")
        task_dir = self.repo_root / "artifacts" / "tasks" / "rebuild" / task_id
        tables_dir = task_dir / "tables"
        tables_dir.mkdir(parents=True, exist_ok=True)

        canonical_image = self.repo_root / review["final_decision"]["canonical_reference_image"]
        if not canonical_image.is_file():
            raise FileNotFoundError(f"Canonical reference image not found: {canonical_image}")
        shutil.copy2(canonical_image, task_dir / "reference.png")

        copied_data_files: list[dict[str, object]] = []
        for data_file in latent_spec["evidence_bundle"]["data_files"]:
            source_path = self.repo_root / data_file
            destination_path = tables_dir / source_path.name
            shutil.copy2(source_path, destination_path)
            copied_data_files.append(
                {
                    "file_path": f"tables/{destination_path.name}",
                    "file_type": destination_path.suffix.removeprefix("."),
                }
            )

        task_document = self._load_template()
        task_document["task_id"] = task_id
        task_document["task_type"] = "rebuild"
        task_document["difficulty"] = latent_spec["normalized_spec"]["quality_spec"]["difficulty"]
        task_document["input"]["reference_image"] = "reference.png"
        task_document["input"]["data_files"] = copied_data_files
        task_document["input"]["instruction"] = self._build_instruction(latent_spec)
        task_document["meta"]["data_family"] = latent_spec["normalized_spec"]["data_spec"]["data_family"]
        task_document["meta"]["chart_form"] = latent_spec["normalized_spec"]["visual_spec"]["chart_form"]
        task_document["meta"]["language"] = "en"
        validate_document(task_document, "task")

        task_path = task_dir / "task.json"
        task_path.write_text(json.dumps(task_document, ensure_ascii=False, indent=2), encoding="utf-8")
        return TaskExportResult(task_id=task_id, task_path=str(task_path))

    def export_approved(self, *, limit: int | None = None) -> list[TaskExportResult]:
        seed_root = self.repo_root / "artifacts" / "seeds"
        results: list[TaskExportResult] = []
        for seed_dir in sorted(seed_root.glob("seed_*")):
            if limit is not None and len(results) >= limit:
                break
            review_path = seed_dir / "review.json"
            if not review_path.is_file():
                continue
            review = json.loads(review_path.read_text(encoding="utf-8"))
            if review.get("final_decision", {}).get("approved_for_benchmark"):
                results.append(self.export_rebuild_task(seed_dir.name))
        return results

    def status_report(self) -> dict[str, int]:
        seed_root = self.repo_root / "artifacts" / "seeds"
        counts: dict[str, int] = {}
        for seed_dir in sorted(seed_root.glob("seed_*")):
            latent_spec_path = seed_dir / "latent_spec.json"
            if not latent_spec_path.is_file():
                continue
            latent_spec = json.loads(latent_spec_path.read_text(encoding="utf-8"))
            status = latent_spec.get("review_status", "draft")
            counts[status] = counts.get(status, 0) + 1
        return counts

    def _load_template(self) -> dict:
        template_path = self.template_path if self.template_path.is_file() else self.default_template_path
        return json.loads(template_path.read_text(encoding="utf-8"))

    def _build_instruction(self, latent_spec: dict) -> str:
        title = latent_spec["evidence_bundle"].get("visible_text", {}).get("title")
        interactions = latent_spec["normalized_spec"]["interaction_spec"]["interactions"]
        interaction_text = "; ".join(
            interaction["expected_effect"]
            for interaction in interactions
            if interaction["importance"] == "required"
        )
        prefix = (
            f"Please reproduce the chart titled '{title}' as closely as possible"
            if title
            else "Please reproduce the chart as closely as possible"
        )
        return (
            f"{prefix} using the provided data and reference image. "
            f"Match the chart type, layout, and key visual structure. "
            f"Implement the required interactions so that they {interaction_text}."
        )
