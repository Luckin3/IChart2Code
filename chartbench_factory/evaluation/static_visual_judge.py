from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
from typing import Any
from typing import Protocol

from chartbench_factory.seeds.llm_client import (
    OpenAICompatibleLLMClient,
    load_llm_config,
)

from .prompt_templates import render_prompt_template


class StaticVisualJudgeClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


class OpenAICompatibleVisionJudgeClient:
    def __init__(self, config_path: str | Path, system_prompt_override: str | None = None):
        config = load_llm_config(config_path)
        if system_prompt_override is not None:
            config.system_prompt = system_prompt_override
        self.client = OpenAICompatibleLLMClient(config)

    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]:
        endpoint = f"{self.client.config.base_url.rstrip('/')}{self.client.config.request_path}"
        self.client.last_response_document = None
        self.client.last_raw_content = None
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for image_path in image_paths:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": _image_data_url(image_path),
                        "detail": "high",
                    },
                }
            )
        payload: dict[str, Any] = {
            "model": self.client.config.model,
            "messages": [
                {"role": "system", "content": self.client.config.system_prompt},
                {"role": "user", "content": content},
            ],
            "max_tokens": self.client.config.max_tokens,
            "temperature": self.client.config.temperature,
            "top_p": self.client.config.top_p,
            "n": self.client.config.n,
        }
        if self.client.config.stop:
            payload["stop"] = self.client.config.stop
        response_document = self.client._post_json(endpoint, payload)
        self.client.last_response_document = response_document
        content_text = self.client._extract_content(response_document)
        self.client.last_raw_content = content_text
        return self.client._parse_json_content(content_text)


class StaticVisualJudgeRunner:
    def __init__(
        self,
        *,
        repo_root: str | Path | None = None,
        config_path: str | Path | None = None,
        client: StaticVisualJudgeClient | None = None,
    ) -> None:
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()
        if client is None and config_path is None:
            raise ValueError("Either client or config_path is required.")
        self.client = client or OpenAICompatibleVisionJudgeClient(  # type: ignore[arg-type]
            config_path,
            system_prompt_override=(
                "You are a static visual correctness judge for InteractiveChartBench. "
                "Return exactly one valid JSON object with no markdown fences and no extra explanation."
            ),
        )

    def run_request(self, request_path: str | Path, output_path: str | Path | None = None) -> dict[str, Any]:
        request_path = Path(request_path)
        request_payload = json.loads(request_path.read_text(encoding="utf-8"))
        prompt = build_static_visual_judge_prompt(request_payload)
        prompt_path = request_path.with_name(request_path.name.replace("_request.json", "_prompt.txt"))
        prompt_path.write_text(prompt, encoding="utf-8")
        image_paths = _image_paths_from_request(request_payload)
        response = self.client.complete_json_with_images(prompt, image_paths)
        scored = score_static_visual_judge_result(response)
        raw_response_path = self._write_optional_raw_response(request_path)
        raw_content_path = self._write_optional_raw_content(request_path)
        result = {
            **response,
            "metric": response.get("metric") or "static_visual_correctness",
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


def build_static_visual_judge_prompt(request_payload: dict[str, Any]) -> str:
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
    return render_prompt_template(
        "static_visual_judge.txt",
        {
            "task_id": request_payload.get("task_id") or "",
            "instruction": request_payload.get("instruction", ""),
            "candidate_default_screenshot": evidence.get("candidate_default_screenshot") or "",
            "canonical_reference_screenshot": evidence.get("canonical_reference_screenshot") or "",
            "visible_text": evidence.get("visible_text", ""),
            "candidate_runtime_visual_config_summary": json.dumps(
                evidence.get("candidate_runtime_visual_config_summary") or {},
                ensure_ascii=False,
                indent=2,
            ),
            "rubric_items": "\n\n".join(item_lines),
        },
    )


def score_static_visual_judge_result(judge_result: dict[str, Any]) -> dict[str, Any]:
    scores = {"pass": 1.0, "fail": 0.0}
    summary = {"pass": 0, "fail": 0, "invalid": 0}
    values: list[float] = []
    for item in judge_result.get("item_results") or []:
        verdict = str(item.get("verdict", "")).lower()
        if verdict in scores:
            summary[verdict] += 1
            values.append(scores[verdict])
        else:
            summary["invalid"] += 1
    return {
        "score": sum(values) / len(values) if values else None,
        "summary": summary,
    }


def _image_paths_from_request(request_payload: dict[str, Any]) -> list[Path]:
    evidence = request_payload.get("evidence") or {}
    return [
        Path(evidence["candidate_default_screenshot"]),
        Path(evidence["canonical_reference_screenshot"]),
    ]


def _image_data_url(path: Path) -> str:
    mime_type = mimetypes.guess_type(path.name)[0] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)
