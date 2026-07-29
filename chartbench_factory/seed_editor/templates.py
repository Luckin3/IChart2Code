from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any


SCHEMA_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "schema" / "templates"
DEFAULT_SOURCE_REF = "TODO: replace with source URL, local file path, or manual construction note"


def build_default_seed_payload(seed_id: str) -> dict[str, dict[str, Any]]:
    latent_spec = _load_template("latent_spec.template.json")
    review = _load_template("review.template.json")

    latent_spec = _replace_seed_token(latent_spec, seed_id)
    review = _replace_seed_token(review, seed_id)

    latent_spec["seed_id"] = seed_id
    latent_spec["source_type"] = "native"
    latent_spec["source_ref"] = DEFAULT_SOURCE_REF
    latent_spec["review_status"] = "draft"
    latent_spec["confidence"] = "low"
    latent_spec["evidence_bundle"]["visible_text"]["title"] = ""
    latent_spec["evidence_bundle"]["visible_text"]["legend_labels"] = []
    latent_spec["evidence_bundle"]["interaction_observations"] = [
        "TODO: describe the key observable interaction behavior."
    ]

    review["seed_id"] = seed_id
    review["auto_review"] = {
        "render_ok": False,
        "data_files_ok": False,
        "spec_fields_ok": True,
    }
    review["human_review"] = {
        "reviewed": False,
        "reviewer": "TODO",
        "semantic_match": "borderline",
        "interaction_match": "borderline",
        "notes": "",
    }
    review["final_decision"] = {
        "approved_for_benchmark": False,
        "canonical_reference_image": f"benchmark/canonical/{seed_id}/reference.png",
        "canonical_reference_config": f"benchmark/canonical/{seed_id}/reference_config.json",
        "decision_note": "Pending review.",
    }

    return {"latent_spec": latent_spec, "review": review}


def _load_template(file_name: str) -> dict[str, Any]:
    with (SCHEMA_TEMPLATES_DIR / file_name).open("r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def _replace_seed_token(value: Any, seed_id: str) -> Any:
    if isinstance(value, dict):
        return {key: _replace_seed_token(item, seed_id) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_seed_token(item, seed_id) for item in value]
    if isinstance(value, str):
        return value.replace("seed_0001", seed_id)
    return deepcopy(value)
