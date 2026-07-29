from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from typing import Protocol

from .interaction_correctness import _relpath
from .prompt_templates import render_prompt_template
from .static_visual_judge import OpenAICompatibleVisionJudgeClient


class DataFidelityJudgeClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


class DataFidelityJudgeRunner:
    def __init__(
        self,
        *,
        repo_root: str | Path | None = None,
        config_path: str | Path | None = None,
        client: DataFidelityJudgeClient | None = None,
    ) -> None:
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()
        if client is None and config_path is None:
            raise ValueError("Either client or config_path is required.")
        self.client = client or OpenAICompatibleVisionJudgeClient(config_path)  # type: ignore[arg-type]

    def run_request(self, request_path: str | Path, output_path: str | Path | None = None) -> dict[str, Any]:
        request_path = Path(request_path)
        request_payload = json.loads(request_path.read_text(encoding="utf-8"))
        prompt = build_data_fidelity_judge_prompt(request_payload)
        prompt_path = request_path.with_name(request_path.name.replace("_request.json", "_prompt.txt"))
        prompt_path.write_text(prompt, encoding="utf-8")
        image_paths = _image_paths_from_request(request_path, request_payload)
        try:
            response = self.client.complete_json_with_images(prompt, image_paths)
        except Exception:
            self._write_optional_raw_response(request_path)
            self._write_optional_raw_content(request_path)
            raise
        if any(str(item.get("status") or "") == "judge_all" for item in request_payload.get("items") or []):
            _validate_data_fidelity_response(request_payload, response)
        scored = score_data_fidelity_judge_result(response)
        raw_response_path = self._write_optional_raw_response(request_path)
        raw_content_path = self._write_optional_raw_content(request_path)
        result = {
            **response,
            "metric": response.get("metric") or "data_fidelity",
            "task_id": response.get("task_id") or request_payload.get("task_id"),
            "score": scored["score"],
            "summary": scored["summary"],
            "source_request_path": _relpath(request_path, self.repo_root),
            "judge_prompt_path": _relpath(prompt_path, self.repo_root),
        }
        if raw_response_path:
            result["raw_response_path"] = _relpath(raw_response_path, self.repo_root)
        if raw_content_path:
            result["raw_content_path"] = _relpath(raw_content_path, self.repo_root)
        output_path = Path(output_path) if output_path else request_path.with_name(
            request_path.name.replace("_request.json", "_result.json")
        )
        result["judge_result_path"] = _relpath(output_path, self.repo_root)
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result

    def _write_optional_raw_response(self, request_path: Path) -> Path | None:
        raw_document = getattr(self.client, "last_response_document", None)
        if raw_document is None and hasattr(self.client, "client"):
            raw_document = getattr(getattr(self.client, "client"), "last_response_document", None)
        if raw_document is None:
            return None
        raw_response_path = request_path.with_name(request_path.name.replace("_request.json", "_raw_response.json"))
        raw_response_path.write_text(json.dumps(raw_document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return raw_response_path

    def _write_optional_raw_content(self, request_path: Path) -> Path | None:
        raw_content = getattr(self.client, "last_raw_content", None)
        if raw_content is None and hasattr(self.client, "client"):
            raw_content = getattr(getattr(self.client, "client"), "last_raw_content", None)
        if not raw_content:
            return None
        raw_content_path = request_path.with_name(request_path.name.replace("_request.json", "_raw_content.txt"))
        raw_content_path.write_text(str(raw_content), encoding="utf-8")
        return raw_content_path


def build_data_fidelity_judge_prompt(request_payload: dict[str, Any]) -> str:
    items = request_payload.get("items") or []
    item_lines = []
    for index, item in enumerate(items, start=1):
        item_lines.append(
            "\n".join(
                [
                    f"{index}. item_id: {item.get('item_id')}",
                    f"   item: {item.get('item')}",
                    f"   aspect: {item.get('aspect')}",
                    f"   expected: {item.get('expected')}",
                ]
            )
        )
    evidence = request_payload.get("evidence") or {}
    image_order = []
    if evidence.get("candidate_default_screenshot"):
        image_order.append("Image 1: candidate_default_screenshot")
    if evidence.get("canonical_reference_screenshot"):
        image_order.append(f"Image {len(image_order) + 1}: canonical_reference_screenshot")
    return render_prompt_template(
        "data_fidelity_judge.txt",
        {
            "task_id": request_payload.get("task_id") or "",
            "instruction": request_payload.get("instruction", ""),
            "official_data_summary": json.dumps(request_payload.get("official_data_summary") or {}, ensure_ascii=False, indent=2),
            "canonical_rendered_data_signature": json.dumps(
                request_payload.get("canonical_rendered_data_signature") or {},
                ensure_ascii=False,
                indent=2,
            ),
            "candidate_rendered_data_signature": json.dumps(
                request_payload.get("candidate_rendered_data_signature") or {},
                ensure_ascii=False,
                indent=2,
            ),
            "sanitized_candidate_code_summary": json.dumps(
                request_payload.get("sanitized_candidate_code_summary") or {},
                ensure_ascii=False,
                indent=2,
            ),
            "image_order": "\n".join(image_order) if image_order else "No screenshots were provided for this request.",
            "rubric_items": "\n\n".join(item_lines),
        },
    )


def score_data_fidelity_judge_result(judge_result: dict[str, Any]) -> dict[str, Any]:
    summary = {"pass": 0, "fail": 0, "invalid": 0}
    values: list[float] = []
    for item in judge_result.get("item_results") or []:
        verdict = str(item.get("verdict", "")).lower()
        if verdict == "pass":
            summary["pass"] += 1
            values.append(1.0)
        elif verdict == "fail":
            summary["fail"] += 1
            values.append(0.0)
        else:
            summary["invalid"] += 1
            values.append(0.0)
    return {"score": sum(values) / len(values) if values else None, "summary": summary}


def _validate_data_fidelity_response(request_payload: dict[str, Any], response: dict[str, Any]) -> None:
    expected_ids = [str(item.get("item_id") or "") for item in request_payload.get("items") or []]
    result_items = response.get("item_results") or []
    actual_ids = [str(item.get("item_id") or "") for item in result_items if isinstance(item, dict)]
    missing_ids = sorted(set(expected_ids) - set(actual_ids))
    duplicate_ids = sorted({item_id for item_id in actual_ids if item_id and actual_ids.count(item_id) > 1})
    invalid_ids = sorted(
        str(item.get("item_id") or "") if isinstance(item, dict) else "<non-object>"
        for item in result_items
        if not isinstance(item, dict) or str(item.get("verdict") or "").lower() not in {"pass", "fail"}
    )
    if missing_ids or duplicate_ids or invalid_ids or len(actual_ids) != len(expected_ids):
        raise ValueError(
            "Incomplete Data Fidelity judge response: "
            f"expected={len(expected_ids)}, actual={len(actual_ids)}, missing={missing_ids}, "
            f"duplicates={duplicate_ids}, invalid={invalid_ids}"
        )


def _image_paths_from_request(request_path: Path, request_payload: dict[str, Any]) -> list[Path]:
    paths: list[Path] = []
    evidence = request_payload.get("evidence") or {}
    for key in ("candidate_default_screenshot", "canonical_reference_screenshot"):
        raw_path = evidence.get(key)
        if raw_path:
            paths.append(_resolve_related_path(request_path, raw_path))
    return paths


def _resolve_related_path(anchor: Path, raw_path: Any) -> Path:
    path = Path(str(raw_path))
    if path.is_absolute():
        return path
    return Path.cwd() / path if str(raw_path).replace("\\", "/").startswith(("artifacts/", "results/")) else anchor.parent / path
