from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chartbench_factory.schema import validate_document
from chartbench_factory.seed_editor.service import SeedEditorService


@dataclass(slots=True)
class DraftImportResult:
    latent_spec_path: str
    warnings: list[str] = field(default_factory=list)


class DraftWriter:
    def __init__(self, repo_root: str | Path):
        self.repo_root = Path(repo_root)
        self.service = SeedEditorService(repo_root=self.repo_root)

    def import_latent_spec_response(
        self, seed_id: str, response_path: str | Path
    ) -> DraftImportResult:
        payload = self.service.load_seed_documents(seed_id)
        latent_spec = payload["latent_spec"]
        response_document = self._read_json(response_path)
        candidate_latent_spec = response_document.get("latent_spec", response_document)

        merged = self._deep_merge(latent_spec, candidate_latent_spec)
        merged["seed_id"] = seed_id
        if latent_spec.get("review_status") == "approved":
            merged["review_status"] = "approved"

        validate_document(merged, "latent_spec")
        latent_spec_path = self.repo_root / "artifacts" / "seeds" / seed_id / "latent_spec.json"
        latent_spec_path.parent.mkdir(parents=True, exist_ok=True)
        latent_spec_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")

        warnings: list[str] = []
        if not merged["evidence_bundle"].get("visible_text", {}).get("title"):
            warnings.append("visible_text.title is empty; review whether the chart title was missed.")
        if merged.get("confidence") == "low":
            warnings.append("confidence remains low after import; review uncertain fields carefully.")

        return DraftImportResult(
            latent_spec_path=str(latent_spec_path),
            warnings=warnings,
        )

    def _read_json(self, path: str | Path) -> dict[str, Any]:
        with Path(path).open("r", encoding="utf-8") as handle:
            document = json.load(handle)
        if not isinstance(document, dict):
            raise ValueError("Expected a JSON object for draft import.")
        return document

    def _deep_merge(self, base: Any, override: Any) -> Any:
        if isinstance(base, dict) and isinstance(override, dict):
            merged = dict(base)
            for key, value in override.items():
                merged[key] = self._deep_merge(merged[key], value) if key in merged else value
            return merged
        return override
