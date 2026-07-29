from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chartbench_factory.seed_editor.service import SeedEditorService


class PromptBuilder:
    def __init__(self, repo_root: str | Path):
        self.repo_root = Path(repo_root)
        self.service = SeedEditorService(repo_root=self.repo_root)
        self.template_dir = self.repo_root / "configs" / "prompt_templates"

    def build_latent_spec_prompt(self, seed_id: str) -> Path:
        self.ensure_latent_spec_ready(seed_id)
        payload = self.service.load_seed_documents(seed_id)
        latent_spec = payload["latent_spec"]
        source_type = latent_spec["source_type"]
        template_name = (
            "latent_spec_screenshot_only.md"
            if source_type == "screenshot_only"
            else "latent_spec_recoverable.md"
        )
        template = self._read_template(template_name)
        prompt_text = template.format(
            seed_id=seed_id,
            source_type=source_type,
            source_ref=latent_spec["source_ref"],
            observed_reference_image=latent_spec["evidence_bundle"]["observed_reference_image"],
            data_files=json.dumps(latent_spec["evidence_bundle"]["data_files"], ensure_ascii=False),
            visible_text=json.dumps(
                latent_spec["evidence_bundle"].get("visible_text", {}),
                ensure_ascii=False,
                indent=2,
            ),
            interaction_observations=json.dumps(
                latent_spec["evidence_bundle"]["interaction_observations"],
                ensure_ascii=False,
                indent=2,
            ),
        )
        prompt_dir = self.repo_root / "artifacts" / "seeds" / seed_id / "llm"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        prompt_path = prompt_dir / "latent_spec_prompt.md"
        prompt_path.write_text(prompt_text, encoding="utf-8")
        return prompt_path

    def save_latent_spec_response(self, seed_id: str, response_document: dict[str, Any]) -> Path:
        prompt_dir = self.repo_root / "artifacts" / "seeds" / seed_id / "llm"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        response_path = prompt_dir / "latent_spec_response.raw.json"
        response_path.write_text(
            json.dumps(response_document, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return response_path

    def build_reference_config_prompt(self, seed_id: str) -> Path:
        payload = self.service.load_seed_documents(seed_id)
        latent_spec = payload["latent_spec"]
        template = self._read_template("reference_config.md")
        prompt_text = template.format(
            seed_id=seed_id,
            observed_reference_image=latent_spec["evidence_bundle"]["observed_reference_image"],
            data_files=json.dumps(latent_spec["evidence_bundle"]["data_files"], ensure_ascii=False),
            latent_spec=json.dumps(latent_spec, ensure_ascii=False, indent=2),
        )
        prompt_dir = self.repo_root / "artifacts" / "benchmark" / "canonical" / seed_id / "llm"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        prompt_path = prompt_dir / "reference_config_prompt.md"
        prompt_path.write_text(prompt_text, encoding="utf-8")
        return prompt_path

    def ensure_latent_spec_ready(self, seed_id: str) -> None:
        issues = self.get_latent_spec_readiness_issues(seed_id)
        if issues:
            joined = "\n".join(f"- {issue}" for issue in issues)
            raise ValueError(
                f"Seed '{seed_id}' is not ready for latent_spec generation.\n{joined}"
            )

    def get_latent_spec_readiness_issues(self, seed_id: str) -> list[str]:
        payload = self.service.load_seed_documents(seed_id)
        latent_spec = payload["latent_spec"]
        evidence = latent_spec["evidence_bundle"]
        issues: list[str] = []

        source_ref = latent_spec.get("source_ref", "").strip()
        if not source_ref or "TODO" in source_ref:
            issues.append("source_ref is still empty or contains TODO placeholders.")

        observed_reference_image = evidence.get("observed_reference_image", "").strip()
        if not observed_reference_image:
            issues.append("observed_reference_image is empty.")
        elif not (self.repo_root / observed_reference_image).is_file():
            issues.append("observed_reference_image file does not exist yet.")

        data_files = evidence.get("data_files", [])
        if not data_files:
            issues.append("data_files is empty.")
        else:
            for data_file in data_files:
                if not (self.repo_root / data_file).is_file():
                    issues.append(f"data_file does not exist yet: {data_file}")

        visible_text = evidence.get("visible_text", {})
        title = str(visible_text.get("title", "")).strip()
        if "TODO" in title:
            issues.append("visible_text.title still contains TODO placeholders.")

        legend_labels = visible_text.get("legend_labels", [])
        for legend_label in legend_labels:
            if "TODO" in str(legend_label):
                issues.append("visible_text.legend_labels still contains TODO placeholders.")
                break

        interaction_observations = evidence.get("interaction_observations", [])
        if not interaction_observations:
            issues.append("interaction_observations is empty.")
        else:
            for item in interaction_observations:
                if "TODO" in str(item):
                    issues.append("interaction_observations still contains TODO placeholders.")
                    break

        return issues

    def _read_template(self, template_name: str) -> str:
        return (self.template_dir / template_name).read_text(encoding="utf-8")
