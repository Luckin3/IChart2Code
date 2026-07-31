from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from .contracts import ContractError, validate_checklist
from .fallback import build_fallback_checklist
from .prompt_templates import render_prompt


class PlannerClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


class ChecklistPlanner:
    def __init__(self, *, client: PlannerClient, model_id: str) -> None:
        self.client = client
        self.model_id = str(model_id or "").strip()
        if not self.model_id:
            raise ValueError("model_id_must_not_be_empty")
        self.last_request: dict[str, Any] | None = None
        self.last_response: dict[str, Any] | None = None
        self.used_fallback = False

    def plan(
        self,
        *,
        task: dict[str, Any],
        data_summary: dict[str, Any],
        code_summary: str | None = None,
    ) -> dict[str, Any]:
        task_id = str(task["task_id"])
        images = []
        reference = Path(str(task.get("reference_screenshot") or ""))
        if reference.is_file():
            images.append(reference)
        # Checklist planning is requirement-driven.  Candidate-specific
        # implementation evidence is intentionally reserved for diagnosis so
        # that missing functionality cannot hide its own checklist item.
        prompt = _prompt(task, data_summary, validation_error="")
        self.last_request = {"model_id": self.model_id, "prompt": prompt, "image_paths": [str(path) for path in images]}
        response = self.client.complete_json_with_images(prompt, images)
        self.last_response = dict(response)
        try:
            return validate_checklist(response, expected_task_id=task_id)
        except (ContractError, TypeError, ValueError):
            self.used_fallback = True
            return build_fallback_checklist(task)


def _prompt(task: dict[str, Any], data_summary: dict[str, Any], *, validation_error: str) -> str:
    payload = {"task_id": task.get("task_id"), "instruction": task.get("instruction"),
               "viewport": task.get("viewport"), "container": task.get("container"),
               "data_summary": data_summary}
    return render_prompt("checklist_planner.txt", {"payload_json": json.dumps(payload, ensure_ascii=False)})
