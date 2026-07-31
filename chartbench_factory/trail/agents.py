from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from .inspector import TrajectoryInspector
from .html_output import extract_html
from .planner import ChecklistPlanner
from .repair import BoundedRepair


class AgentClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


def _validate_model_id(model_id: str) -> str:
    normalized = str(model_id or "").strip()
    if not normalized:
        raise ValueError("model_id_must_not_be_empty")
    return normalized


class DeveloperAgent:
    def __init__(self, *, client: AgentClient, model_id: str) -> None:
        self.client = client
        self.model_id = _validate_model_id(model_id)
        self.repairer = BoundedRepair(client=client, model_id=self.model_id)
        self.call_counts = {"generation": 0, "repair": 0}
        self.records: dict[str, dict[str, Any]] = {}

    def generate(self, *, prompt: str, images: list[Path], output_path: str | Path) -> Path:
        if self.call_counts["generation"]:
            raise RuntimeError("generation_budget_exhausted")
        response = self.client.complete_json_with_images(prompt, images)
        self.call_counts["generation"] += 1
        self.records["generation"] = {
            "request": {"model_id": self.model_id, "prompt": prompt,
                        "image_paths": [str(path) for path in images]},
            "response": dict(response),
            "usage": _client_usage(self.client),
        }
        html = extract_html(response)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(html, encoding="utf-8")
        return output_path

    def repair(self, *, initial_html: str, feedback: dict[str, Any], images: list[Path],
               output_path: str | Path, public_prompt: str = "") -> Path:
        if self.call_counts["repair"]:
            raise RuntimeError("repair_budget_exhausted")
        self.call_counts["repair"] += 1
        try:
            return self.repairer.run(initial_html=initial_html, feedback=feedback, images=images,
                                     output_path=output_path, public_prompt=public_prompt)
        finally:
            self.records["repair"] = {
                "request": dict(self.repairer.last_request or {}),
                "response": dict(self.repairer.last_response or {}),
                "usage": _client_usage(self.client),
            }


class InspectorAgent:
    def __init__(self, *, client: AgentClient, model_id: str) -> None:
        self.model_id = _validate_model_id(model_id)
        self.client = client
        self.planner = ChecklistPlanner(client=client, model_id=self.model_id)
        self.localizer = TrajectoryInspector(client=client, model_id=self.model_id)
        self.call_counts = {"checklist": 0, "diagnosis": 0}
        self.records: dict[str, dict[str, Any]] = {}

    def build_checklist(self, **kwargs: Any) -> dict[str, Any]:
        if self.call_counts["checklist"]:
            raise RuntimeError("checklist_budget_exhausted")
        self.call_counts["checklist"] += 1
        result = self.planner.plan(**kwargs)
        self.records["checklist"] = {
            "request": dict(self.planner.last_request or {}),
            "response": dict(self.planner.last_response or {}),
            "used_fallback": self.planner.used_fallback,
            "usage": _client_usage(self.client),
        }
        return result

    def diagnose(self, **kwargs: Any) -> dict[str, Any]:
        if self.call_counts["diagnosis"]:
            raise RuntimeError("diagnosis_budget_exhausted")
        self.call_counts["diagnosis"] += 1
        result = self.localizer.inspect(**kwargs)
        self.records["diagnosis"] = {
            "request": dict(self.localizer.last_request or {}),
            "response": dict(self.localizer.last_response or {}),
            "validation_succeeded": self.localizer.validation_succeeded,
            "usage": _client_usage(self.client),
        }
        return result


def _client_usage(client: Any) -> dict[str, Any]:
    document = getattr(client, "last_response_document", None)
    if not isinstance(document, dict):
        inner = getattr(client, "client", None)
        document = getattr(inner, "last_response_document", None)
    usage = document.get("usage") if isinstance(document, dict) else None
    return dict(usage) if isinstance(usage, dict) else {}
