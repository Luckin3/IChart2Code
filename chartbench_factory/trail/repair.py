from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from .html_output import extract_html
from .prompt_templates import render_prompt


class RepairClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


class RepairError(ValueError):
    pass


class BoundedRepair:
    def __init__(self, *, client: RepairClient, model_id: str) -> None:
        self.client = client
        self.model_id = str(model_id or "").strip()
        if not self.model_id:
            raise ValueError("model_id_must_not_be_empty")
        self.last_request: dict[str, Any] | None = None
        self.last_response: dict[str, Any] | None = None

    def run(self, *, initial_html: str, feedback: dict[str, Any], output_path: str | Path,
            images: list[Path], public_prompt: str = "") -> Path:
        prompt = render_prompt("bounded_repair.txt", {
            "public_prompt": public_prompt,
            "feedback_json": json.dumps(feedback, ensure_ascii=False),
            "initial_html": initial_html,
        })
        self.last_request = {"model_id": self.model_id, "prompt": prompt,
                             "image_paths": [str(path) for path in images]}
        response = self.client.complete_json_with_images(prompt, images)
        self.last_response = dict(response)
        try:
            html = extract_html(response)
        except Exception as exc:
            raise RepairError("invalid_repair_output") from exc
        lowered = html.lower()
        if "<html" not in lowered or "</html>" not in lowered or "<body" not in lowered:
            raise RepairError("incomplete_html")
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(html, encoding="utf-8")
        return output_path
