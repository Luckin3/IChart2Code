from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chartbench_factory.schema import SchemaValidationError, validate_document

from .models import SaveResult, ValidationResult
from .templates import build_default_seed_payload


class SeedEditorValidationError(ValueError):
    def __init__(self, result: ValidationResult):
        super().__init__("Seed editor payload validation failed.")
        self.result = result


class SeedEditorService:
    def __init__(self, repo_root: str | Path):
        self.repo_root = Path(repo_root)

    def load_seed_documents(self, seed_id: str) -> dict[str, dict[str, Any]]:
        paths = self._seed_paths(seed_id)
        if paths["latent_spec_path"].is_file() and paths["review_path"].is_file():
            payload = {
                "latent_spec": self._read_json(paths["latent_spec_path"]),
                "review": self._read_json(paths["review_path"]),
            }
        else:
            payload = build_default_seed_payload(seed_id)
        payload["artifact_status"] = self.get_artifact_status(seed_id)
        return payload

    def validate_payload(self, payload: dict[str, dict[str, Any]]) -> ValidationResult:
        schema_errors: list[str] = []
        consistency_errors: list[str] = []
        warnings: list[str] = []

        latent_spec = payload.get("latent_spec", {})
        review = payload.get("review", {})

        for schema_name, document in (("latent_spec", latent_spec), ("review", review)):
            try:
                validate_document(document, schema_name)
            except SchemaValidationError as exc:
                schema_errors.append(str(exc))

        seed_id = latent_spec.get("seed_id")
        review_seed_id = review.get("seed_id")
        if seed_id and review_seed_id and seed_id != review_seed_id:
            consistency_errors.append("latent_spec.seed_id must match review.seed_id.")

        if seed_id:
            observed_image = (
                latent_spec.get("evidence_bundle", {}).get("observed_reference_image", "")
            )
            canonical_image = (
                review.get("final_decision", {}).get("canonical_reference_image", "")
            )
            canonical_config = (
                review.get("final_decision", {}).get("canonical_reference_config", "")
            )
            if observed_image and seed_id not in observed_image:
                consistency_errors.append(
                    "evidence_bundle.observed_reference_image should include the current seed_id."
                )
            if canonical_image and seed_id not in canonical_image:
                consistency_errors.append(
                    "final_decision.canonical_reference_image should include the current seed_id."
                )
            if canonical_config and seed_id not in canonical_config:
                consistency_errors.append(
                    "final_decision.canonical_reference_config should include the current seed_id."
                )

        if not latent_spec.get("evidence_bundle", {}).get("data_files"):
            consistency_errors.append("evidence_bundle.data_files must contain at least one path.")
        interactions = (
            latent_spec.get("normalized_spec", {})
            .get("interaction_spec", {})
            .get("interactions", [])
        )
        if not interactions:
            consistency_errors.append(
                "normalized_spec.interaction_spec.interactions must contain at least one interaction."
            )

        auto_review = review.get("auto_review", {})
        human_review = review.get("human_review", {})
        final_decision = review.get("final_decision", {})
        if latent_spec.get("confidence") == "low":
            warnings.append("confidence is low; review the seed carefully before approval.")
        if auto_review.get("render_ok") is False:
            warnings.append("render_ok is false; canonical rendering has not been verified yet.")
        if human_review.get("reviewed") is False:
            warnings.append("reviewed is false; this seed is still a draft.")
        if final_decision.get("approved_for_benchmark") is False:
            warnings.append("approved_for_benchmark is false; this seed is not yet ready for release.")
        if final_decision.get("approved_for_benchmark"):
            artifact_status = self.get_artifact_status(str(seed_id))
            if not artifact_status["canonical_reference_image_exists"]:
                consistency_errors.append(
                    "Approved seeds must have an existing canonical reference image."
                )
            if not artifact_status["canonical_reference_config_exists"]:
                consistency_errors.append(
                    "Approved seeds must have an existing canonical reference config."
                )
            if auto_review.get("render_ok") is not True:
                consistency_errors.append("Approved seeds must set auto_review.render_ok to true.")
            if auto_review.get("data_files_ok") is not True:
                consistency_errors.append("Approved seeds must set auto_review.data_files_ok to true.")
            if human_review.get("reviewed") is not True:
                consistency_errors.append("Approved seeds must set human_review.reviewed to true.")

        ok = not schema_errors and not consistency_errors
        return ValidationResult(
            ok=ok,
            schema_errors=schema_errors,
            consistency_errors=consistency_errors,
            warnings=warnings,
        )

    def save_payload(self, payload: dict[str, dict[str, Any]]) -> SaveResult:
        result = self.validate_payload(payload)
        if not result.ok:
            raise SeedEditorValidationError(result)

        seed_id = payload["latent_spec"]["seed_id"]
        paths = self._seed_paths(seed_id)
        paths["evidence_data_dir"].mkdir(parents=True, exist_ok=True)
        paths["seed_dir"].mkdir(parents=True, exist_ok=True)
        paths["canonical_dir"].mkdir(parents=True, exist_ok=True)

        self._write_json(paths["latent_spec_path"], payload["latent_spec"])
        self._write_json(paths["review_path"], payload["review"])

        return SaveResult(
            ok=True,
            saved_paths=[
                str(paths["latent_spec_path"]),
                str(paths["review_path"]),
            ],
            warnings=result.warnings,
        )

    def get_artifact_status(self, seed_id: str) -> dict[str, bool]:
        paths = self._seed_paths(seed_id)
        return {
            "observed_reference_image_exists": (paths["evidence_dir"] / "observed.png").is_file(),
            "canonical_reference_image_exists": (paths["canonical_dir"] / "reference.png").is_file(),
            "canonical_reference_config_exists": (
                paths["canonical_dir"] / "reference_config.json"
            ).is_file(),
        }

    def _seed_paths(self, seed_id: str) -> dict[str, Path]:
        evidence_dir = self.repo_root / "artifacts" / "evidence" / seed_id
        seed_dir = self.repo_root / "artifacts" / "seeds" / seed_id
        canonical_dir = self.repo_root / "artifacts" / "benchmark" / "canonical" / seed_id
        return {
            "evidence_dir": evidence_dir,
            "evidence_data_dir": evidence_dir / "data",
            "seed_dir": seed_dir,
            "canonical_dir": canonical_dir,
            "latent_spec_path": seed_dir / "latent_spec.json",
            "review_path": seed_dir / "review.json",
        }

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        with path.open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)

    @staticmethod
    def _write_json(path: Path, document: dict[str, Any]) -> None:
        with path.open("w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2)
