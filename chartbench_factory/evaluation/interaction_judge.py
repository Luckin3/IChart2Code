from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from typing import Protocol

from .interaction_correctness import _relpath
from .prompt_templates import render_prompt_template
from .static_visual_judge import OpenAICompatibleVisionJudgeClient


class InteractionJudgeClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


class InteractionJudgeRunner:
    def __init__(
        self,
        *,
        repo_root: str | Path | None = None,
        config_path: str | Path | None = None,
        client: InteractionJudgeClient | None = None,
    ) -> None:
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()
        if client is None and config_path is None:
            raise ValueError("Either client or config_path is required.")
        self.client = client or OpenAICompatibleVisionJudgeClient(  # type: ignore[arg-type]
            config_path,
            system_prompt_override=(
                "You are an interaction correctness judge for InteractiveChartBench. "
                "Return exactly one valid JSON object with no markdown fences and no extra explanation."
            ),
        )

    def run_request(self, request_path: str | Path, output_path: str | Path | None = None) -> dict[str, Any]:
        request_path = Path(request_path)
        request_payload = json.loads(request_path.read_text(encoding="utf-8"))
        batches = _build_action_local_batches(request_payload, max_actions=2)
        responses: list[dict[str, Any]] = []
        prompts: list[str] = []
        prompt_paths: list[Path] = []
        raw_response_paths: list[Path] = []
        raw_content_paths: list[Path] = []
        for batch_index, batch_payload in enumerate(batches, start=1):
            prompt = build_interaction_judge_prompt(batch_payload)
            prompts.append(prompt)
            prompt_path = (
                _replace_request_suffix(request_path, "_prompt.txt")
                if len(batches) == 1
                else _replace_request_suffix(request_path, f"_part_{batch_index:03d}_prompt.txt")
            )
            prompt_path.parent.mkdir(parents=True, exist_ok=True)
            prompt_path.write_text(prompt, encoding="utf-8")
            prompt_paths.append(prompt_path)
            image_paths = _image_paths_from_request(request_path, batch_payload)
            responses.append(self.client.complete_json_with_images(prompt, image_paths))
            raw_response_path = self._write_optional_raw_response(
                request_path,
                batch_index=batch_index if len(batches) > 1 else None,
            )
            raw_content_path = self._write_optional_raw_content(
                request_path,
                batch_index=batch_index if len(batches) > 1 else None,
            )
            if raw_response_path:
                raw_response_paths.append(raw_response_path)
            if raw_content_path:
                raw_content_paths.append(raw_content_path)

        # A valid structured response can still omit one requested rubric
        # item. Retry only those missing items once, keeping the semantic judge
        # policy unchanged and avoiding a full-task repeat.
        missing_item_ids = _missing_response_item_ids(request_payload, responses)
        if missing_item_ids:
            repair_payload = _build_missing_item_retry_payload(
                request_payload, missing_item_ids
            )
            batch_index = len(responses) + 1
            prompt = build_interaction_judge_prompt(repair_payload)
            prompts.append(prompt)
            prompt_path = _replace_request_suffix(
                request_path, f"_part_{batch_index:03d}_prompt.txt"
            )
            prompt_path.write_text(prompt, encoding="utf-8")
            prompt_paths.append(prompt_path)
            image_paths = _image_paths_from_request(request_path, repair_payload)
            responses.append(self.client.complete_json_with_images(prompt, image_paths))
            raw_response_path = self._write_optional_raw_response(
                request_path, batch_index=batch_index
            )
            raw_content_path = self._write_optional_raw_content(
                request_path, batch_index=batch_index
            )
            if raw_response_path:
                raw_response_paths.append(raw_response_path)
            if raw_content_path:
                raw_content_paths.append(raw_content_path)

        response = _merge_batch_responses(request_payload, responses)
        scored = score_interaction_judge_result(response)
        prompt_path = _replace_request_suffix(request_path, "_prompt.txt")
        if len(prompts) > 1:
            prompt_path.write_text(
                "\n\n".join(
                    f"===== ACTION-LOCAL BATCH {index} =====\n{prompt}"
                    for index, prompt in enumerate(prompts, start=1)
                ),
                encoding="utf-8",
            )
        result = {
            **response,
            "metric": response.get("metric") or "interaction_correctness",
            "task_id": response.get("task_id") or request_payload.get("task_id"),
            "score": scored["score"],
            "summary": scored["summary"],
            "source_request_path": _relpath(request_path, self.repo_root),
            "judge_prompt_path": _relpath(prompt_path, self.repo_root),
            "judge_batch_count": len(responses),
        }
        if len(prompt_paths) > 1:
            result["judge_prompt_paths"] = [_relpath(path, self.repo_root) for path in prompt_paths]
        if raw_response_paths:
            result["raw_response_path"] = _relpath(raw_response_paths[-1], self.repo_root)
            result["raw_response_paths"] = [_relpath(path, self.repo_root) for path in raw_response_paths]
        if raw_content_paths:
            result["raw_content_path"] = _relpath(raw_content_paths[-1], self.repo_root)
            result["raw_content_paths"] = [_relpath(path, self.repo_root) for path in raw_content_paths]
        output_path = Path(output_path) if output_path else _replace_request_suffix(request_path, "_result.json")
        result["judge_result_path"] = _relpath(output_path, self.repo_root)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result

    def _write_optional_raw_response(self, request_path: Path, *, batch_index: int | None = None) -> Path | None:
        raw_document = getattr(self.client, "last_response_document", None)
        if raw_document is None and hasattr(self.client, "client"):
            raw_document = getattr(getattr(self.client, "client"), "last_response_document", None)
        if raw_document is None:
            return None
        replacement = "_raw_response.json" if batch_index is None else f"_part_{batch_index:03d}_raw_response.json"
        raw_response_path = _replace_request_suffix(request_path, replacement)
        raw_response_path.parent.mkdir(parents=True, exist_ok=True)
        raw_response_path.write_text(json.dumps(raw_document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return raw_response_path

    def _write_optional_raw_content(self, request_path: Path, *, batch_index: int | None = None) -> Path | None:
        raw_content = getattr(self.client, "last_raw_content", None)
        if raw_content is None and hasattr(self.client, "client"):
            raw_content = getattr(getattr(self.client, "client"), "last_raw_content", None)
        if not raw_content:
            return None
        replacement = "_raw_content.txt" if batch_index is None else f"_part_{batch_index:03d}_raw_content.txt"
        raw_content_path = _replace_request_suffix(request_path, replacement)
        raw_content_path.parent.mkdir(parents=True, exist_ok=True)
        raw_content_path.write_text(str(raw_content), encoding="utf-8")
        return raw_content_path


def build_interaction_judge_prompt(request_payload: dict[str, Any]) -> str:
    actions = request_payload.get("actions") or []
    items = request_payload.get("items") or []
    action_lines = []
    for index, action in enumerate(actions, start=1):
        action_lines.append(
            "\n".join(
                [
                    f"{index}. action_id: {action.get('action_id')}",
                    f"   trigger: {action.get('trigger')}",
                    f"   target: {action.get('target')}",
                    f"   status: {action.get('status')}",
                    f"   target_resolution: {json.dumps(action.get('target_resolution') or {}, ensure_ascii=False)}",
                    f"   precondition_trace: {json.dumps(action.get('precondition_trace') or [], ensure_ascii=False)}",
                    f"   action_trace: {json.dumps(action.get('action_trace') or [], ensure_ascii=False)}",
                    f"   sanity: {json.dumps(action.get('sanity') or {}, ensure_ascii=False)}",
                    f"   target_geometry_evidence: {json.dumps({'before': (action.get('before_state') or {}).get('target_geometry'), 'after': (action.get('after_state') or {}).get('target_geometry'), 'details': (action.get('sanity') or {}).get('expected_effect_details', {}).get('target_geometry')}, ensure_ascii=False)}",
                    f"   before_state: {json.dumps(action.get('before_state') or {}, ensure_ascii=False)[:1200]}",
                    f"   after_state: {json.dumps(action.get('after_state') or {}, ensure_ascii=False)[:1200]}",
                    f"   sequence_evidence: {json.dumps(action.get('sequence_evidence') or [], ensure_ascii=False)[:2400]}",
                ]
            )
        )
    item_lines = []
    for index, item in enumerate(items, start=1):
        item_lines.append(
            "\n".join(
                [
                    f"{index}. item_id: {item.get('item_id')}",
                    f"   action_id: {item.get('action_id')}",
                    f"   trigger: {item.get('trigger')}",
                    f"   target: {item.get('target')}",
                    f"   effect: {item.get('effect')}",
                    f"   expected: {item.get('expected')}",
                ]
            )
        )
    image_order = []
    image_index = 1
    for action in actions:
        for key in ("target_overlay", "before_screenshot", "after_screenshot", "difference_crop"):
            if action.get(key):
                image_order.append(f"Image {image_index}: {action.get('action_id')} {key}")
                image_index += 1
        for item in action.get("sequence_evidence") or []:
            if isinstance(item, dict) and item.get("screenshot"):
                image_order.append(
                    f"Image {image_index}: {action.get('action_id')} sequence_step_{item.get('step')}"
                )
                image_index += 1
    return render_prompt_template(
        "interaction_judge.txt",
        {
            "task_id": request_payload.get("task_id") or "",
            "instruction": request_payload.get("instruction", ""),
            "candidate_html": request_payload.get("candidate_html") or "",
            "image_order": "\n".join(image_order),
            "actions": "\n\n".join(action_lines),
            "rubric_items": "\n\n".join(item_lines),
        },
    )


def score_interaction_judge_result(judge_result: dict[str, Any]) -> dict[str, Any]:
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
    return {"score": sum(values) / len(values) if values else None, "summary": summary}


def _image_paths_from_request(request_path: Path, request_payload: dict[str, Any]) -> list[Path]:
    paths: list[Path] = []
    for action in request_payload.get("actions") or []:
        for key in ("target_overlay", "before_screenshot", "after_screenshot", "difference_crop"):
            raw_path = action.get(key)
            if raw_path:
                paths.append(_resolve_related_path(request_path, raw_path))
        for item in action.get("sequence_evidence") or []:
            if isinstance(item, dict) and item.get("screenshot"):
                paths.append(_resolve_related_path(request_path, item["screenshot"]))
    return paths


def _build_action_local_batches(
    request_payload: dict[str, Any],
    *,
    max_actions: int,
) -> list[dict[str, Any]]:
    actions = list(request_payload.get("actions") or [])
    items = list(request_payload.get("items") or [])
    if not actions:
        return [request_payload]
    known_action_ids = {str(action.get("action_id")) for action in actions}
    global_items = [
        item for item in items
        if not item.get("action_id") or str(item.get("action_id")) not in known_action_ids
    ]
    batches: list[dict[str, Any]] = []
    for offset in range(0, len(actions), max(1, max_actions)):
        chunk = actions[offset : offset + max(1, max_actions)]
        chunk_ids = {str(action.get("action_id")) for action in chunk}
        chunk_items = [
            item for item in items
            if str(item.get("action_id")) in chunk_ids
        ]
        # Global stability items are evaluated against every small batch.  The
        # merge policy fails them if any action-local batch finds instability.
        chunk_items.extend(global_items)
        batches.append(
            {
                **request_payload,
                "actions": chunk,
                "items": chunk_items,
                "judge_batch": {
                    "index": len(batches) + 1,
                    "max_actions": max_actions,
                    "global_items_repeated": [item.get("item_id") for item in global_items],
                },
            }
        )
    return batches


def _missing_response_item_ids(
    request_payload: dict[str, Any], responses: list[dict[str, Any]]
) -> set[str]:
    expected = {
        str(item.get("item_id") or "")
        for item in request_payload.get("items") or []
        if item.get("item_id")
    }
    returned = {
        str(item.get("item_id") or "")
        for response in responses
        for item in response.get("item_results") or []
        if item.get("item_id")
    }
    return expected - returned


def _build_missing_item_retry_payload(
    request_payload: dict[str, Any], missing_item_ids: set[str]
) -> dict[str, Any]:
    items = [
        item
        for item in request_payload.get("items") or []
        if str(item.get("item_id") or "") in missing_item_ids
    ]
    action_ids = {
        str(item.get("action_id") or "")
        for item in items
        if item.get("action_id")
    }
    actions = [
        action
        for action in request_payload.get("actions") or []
        if str(action.get("action_id") or "") in action_ids
    ]
    return {
        **request_payload,
        "actions": actions,
        "items": items,
        "judge_batch": {
            "kind": "missing_item_retry",
            "required_item_ids": sorted(missing_item_ids),
        },
    }


def _merge_batch_responses(
    request_payload: dict[str, Any],
    responses: list[dict[str, Any]],
) -> dict[str, Any]:
    by_item: dict[str, list[dict[str, Any]]] = {}
    for batch_index, response in enumerate(responses, start=1):
        for item in response.get("item_results") or []:
            item_id = str(item.get("item_id") or "")
            if not item_id:
                continue
            by_item.setdefault(item_id, []).append({**item, "_batch_index": batch_index})

    merged: list[dict[str, Any]] = []
    for expected in request_payload.get("items") or []:
        item_id = str(expected.get("item_id") or "")
        candidates = by_item.get(item_id) or []
        if not candidates:
            merged.append(
                {
                    "item_id": item_id,
                    "verdict": "invalid",
                    "evidence": "No action-local judge batch returned this rubric item.",
                }
            )
            continue
        fail = next(
            (item for item in candidates if str(item.get("verdict") or "").lower() == "fail"),
            None,
        )
        selected = fail or candidates[0]
        evidence_parts = []
        for item in candidates:
            evidence = str(item.get("evidence") or "").strip()
            if evidence:
                evidence_parts.append(f"batch {item['_batch_index']}: {evidence}")
        merged.append(
            {
                "item_id": item_id,
                "verdict": str(selected.get("verdict") or "invalid").lower(),
                "evidence": " | ".join(evidence_parts),
            }
        )
    return {
        "task_id": request_payload.get("task_id"),
        "metric": "interaction_correctness",
        "item_results": merged,
    }


def _resolve_related_path(anchor: Path, raw_path: Any) -> Path:
    raw_text = str(raw_path)
    path = Path(raw_text)
    if path.is_absolute():
        return path
    normalized = raw_text.replace("\\", "/")
    repo_relative_roots = ("artifacts/", "results/")
    return Path.cwd() / path if normalized.startswith(repo_relative_roots) else anchor.parent / path


def _replace_request_suffix(request_path: Path, replacement: str) -> Path:
    name = request_path.name
    suffix = "_request.json"
    if name.endswith(suffix):
        return request_path.with_name(f"{name[:-len(suffix)]}{replacement}")
    return request_path.with_name(f"{request_path.stem}{replacement}")
