from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from .contracts import ContractError, FEEDBACK_VERSION, validate_feedback
from .prompt_templates import render_prompt


class InspectorClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


class TrajectoryInspector:
    def __init__(self, *, client: InspectorClient, model_id: str) -> None:
        self.client = client
        self.model_id = str(model_id or "").strip()
        if not self.model_id:
            raise ValueError("model_id_must_not_be_empty")
        self.last_request: dict[str, Any] | None = None
        self.last_response: dict[str, Any] | None = None
        self.validation_succeeded = False

    def inspect(
        self,
        *,
        checklist: dict[str, Any],
        evidence_registry: dict[str, Any],
        candidate_sha256: str,
        task_public: dict[str, Any],
        implementation_evidence: dict[str, Any] | None = None,
        runtime_observations: dict[str, Any] | None = None,
        data_summary: dict[str, Any] | None = None,
        code_summary: str | None = None,
    ) -> dict[str, Any]:
        image_records: list[tuple[str, Path]] = []
        reference = Path(str(task_public.get("reference_screenshot") or ""))
        if reference.is_file() and reference.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            image_records.append(("public.reference_screenshot", reference))
        image_records.extend(
            record for record in _captured_images(evidence_registry)
            if record[1] not in {path for _evidence_id, path in image_records}
        )
        images = [path for _evidence_id, path in image_records]
        compact = {key: {field: value.get(field) for field in ("status", "reason", "candidate_sha256", "metadata")
                         if value.get(field) is not None} for key, value in evidence_registry.items()}
        if implementation_evidence is None:
            # Backward-compatible fallback for older callers; new runs always
            # provide the structured TRAIL implementation-evidence bundle.
            implementation_evidence = {"legacy_code_summary": code_summary or ""}
        payload = {"task_public": task_public, "public_data_summary": _bounded_value(data_summary or {}),
                   "checklist": checklist,
                   "check_observations": _compact_runtime_observations(
                       runtime_observations or {}, checklist=checklist, evidence_registry=evidence_registry
                   ),
                   "evidence_registry": compact,
                   "image_evidence_order": [
                       {"image_index": index, "evidence_id": evidence_id}
                       for index, (evidence_id, _path) in enumerate(image_records, start=1)
                   ],
                   "implementation_evidence": implementation_evidence}
        prompt = render_prompt("trajectory_localization.txt", {"payload_json": json.dumps(payload, ensure_ascii=False)})
        self.last_request = {"model_id": self.model_id, "prompt": prompt, "image_paths": [str(path) for path in images]}
        response = self.client.complete_json_with_images(prompt, images)
        self.last_response = dict(response)
        normalized_response = _normalize_no_issue_response(response)
        try:
            validated = validate_feedback(normalized_response, checklist=checklist, evidence_registry=evidence_registry,
                                          expected_candidate_sha256=candidate_sha256)
            self.validation_succeeded = True
            return validated
        except (ContractError, TypeError, ValueError):
            pass
        return {"schema_version": FEEDBACK_VERSION, "ok": True,
                "summary": "No validated evidence-grounded feedback was produced.",
                "issues": [], "refine_instruction": ""}


def _captured_images(registry: dict[str, Any]) -> list[tuple[str, Path]]:
    images: list[tuple[str, Path]] = []
    for evidence_id in sorted(registry):
        record = registry[evidence_id]
        path = Path(str(record.get("path") or ""))
        if (record.get("status") == "captured" and path.is_file()
                and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}):
            images.append((evidence_id, path))
    return images


def _normalize_no_issue_response(response: dict[str, Any]) -> dict[str, Any]:
    """Fill the sole non-substantive field for an otherwise strict no-issue response."""
    normalized = dict(response)
    if (normalized.get("schema_version") == FEEDBACK_VERSION
            and normalized.get("ok") is True
            and normalized.get("issues") == []
            and normalized.get("refine_instruction") == ""
            and not str(normalized.get("summary") or "").strip()):
        normalized["summary"] = "No evidence-grounded repair issue was identified."
    return normalized


_STATE_FIELDS = (
    "visible_text",
    "overlay_text",
    "chart_count",
    "canvas_count",
    "svg_count",
    "container",
    "legend_selected",
    "data_zoom",
    "timelines",
    "visual_map_selections",
    "view_states",
    "hierarchy_roots",
    "graphic_text",
    "navigation_ready",
    "interaction_event",
    "interaction_events",
    "controls",
    "active_element",
    "target_geometry",
)
_ACTION_FIELDS = (
    "type",
    "x",
    "y",
    "delta_x",
    "delta_y",
    "button",
    "purpose",
    "key",
    "value",
)
_RESOLUTION_FIELDS = (
    "method",
    "confidence",
    "reason",
    "point",
    "resolved_label",
    "semantic_role_hint",
    "fallback_order",
    "alternative_points",
)


def _compact_runtime_observations(
    runtime: dict[str, Any],
    *,
    checklist: dict[str, Any],
    evidence_registry: dict[str, Any],
) -> dict[str, Any]:
    """Build the bounded, check-indexed trajectory bundle seen by the Inspector."""
    result: dict[str, Any] = {
        "default_state": _compact_state(runtime.get("default_snapshot") or {}),
        "static_checks": [],
        "interaction_checks": [],
        "runtime_anomalies": {
            key: _bounded_value(runtime.get(key))
            for key in ("remote_requests", "console_errors", "page_errors", "fatal_error")
            if runtime.get(key) not in (None, [], "")
        },
    }
    for static_check in checklist.get("static_checks") or []:
        if not isinstance(static_check, dict):
            continue
        check_id = str(static_check.get("id") or "")
        evidence_kind = str(static_check.get("evidence_kind") or "")
        evidence_id = f"static.{check_id}.{evidence_kind}"
        record = evidence_registry.get(evidence_id) or {}
        result["static_checks"].append({
            "check_id": check_id,
            "evidence_kind": evidence_kind,
            "evidence_ref": evidence_id,
            "status": record.get("status", "not_captured"),
            "reason": record.get("reason"),
            "metadata": _bounded_value(record.get("metadata") or {}),
            "observation_source": {
                "code": "implementation_evidence",
                "default_render": "default_state and registered default-render image",
                "data_binding": "public_data_summary and implementation_evidence",
            }.get(evidence_kind, evidence_kind),
        })
    for raw_check in runtime.get("checks") or []:
        if not isinstance(raw_check, dict):
            continue
        check: dict[str, Any] = {
            "check_id": str(raw_check.get("check_id") or ""),
            "kind": str(raw_check.get("kind") or "single"),
        }
        if raw_check.get("kind") == "sequence":
            check["steps"] = [
                {"step_index": step.get("step_index"), **_compact_action_observation(step)}
                for step in (raw_check.get("steps") or [])
                if isinstance(step, dict)
            ]
        else:
            check.update(_compact_action_observation(raw_check))
        reset_state = raw_check.get("reset_snapshot") or {}
        check["reset"] = {
            "state": _compact_state(reset_state),
            "runtime_ok": raw_check.get("reset_runtime_ok"),
            "matches_default": raw_check.get("reset_matches_default"),
        }
        result["interaction_checks"].append(check)
    return _bounded_value(result)


def _compact_action_observation(detail: dict[str, Any]) -> dict[str, Any]:
    before = detail.get("before_state") or {}
    after = detail.get("after_state") or {}
    resolution = detail.get("target_resolution") or {}
    trace = detail.get("action_trace") or []
    result: dict[str, Any] = {
        "status": str(detail.get("status") or "not_captured"),
        "target_resolution": {
            key: _bounded_value(resolution.get(key))
            for key in _RESOLUTION_FIELDS
            if resolution.get(key) is not None
        },
        "action_trace": [
            {
                key: _bounded_value(action.get(key))
                for key in _ACTION_FIELDS
                if action.get(key) is not None
            }
            for action in trace[:32]
            if isinstance(action, dict)
        ],
        "before_state": _compact_state(before),
        "after_state": _compact_state(after),
        "observed_state_changes": _state_changes(before, after),
    }
    for key in ("reason", "error", "sanity", "semantic_validation"):
        if detail.get(key) not in (None, {}, [], ""):
            result[key] = _bounded_value(detail.get(key))
    attempts = detail.get("resolution_attempts") or []
    if attempts:
        result["resolution_attempts"] = _bounded_value(attempts[:8])
    return result


def _compact_state(state: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(state, dict):
        return {}
    return {
        key: _bounded_value(state.get(key))
        for key in _STATE_FIELDS
        if state.get(key) is not None
    }


def _state_changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return {}
    changes: dict[str, Any] = {}
    for key in _STATE_FIELDS:
        before_value = before.get(key)
        after_value = after.get(key)
        if before_value != after_value:
            changes[key] = {
                "before": _bounded_value(before_value),
                "after": _bounded_value(after_value),
            }
    return changes


def _bounded_value(value: Any, *, depth: int = 0) -> Any:
    """Bound untrusted observation payloads without discarding their semantics."""
    if depth >= 6:
        return "<depth limit>"
    if isinstance(value, str):
        return value if len(value) <= 2_000 else value[:2_000] + "...<truncated>"
    if isinstance(value, dict):
        items = list(value.items())[:32]
        bounded = {str(key): _bounded_value(child, depth=depth + 1) for key, child in items}
        if len(value) > len(items):
            bounded["_truncated_items"] = len(value) - len(items)
        return bounded
    if isinstance(value, (list, tuple)):
        items = list(value)[:32]
        bounded = [_bounded_value(child, depth=depth + 1) for child in items]
        if len(value) > len(items):
            bounded.append({"_truncated_items": len(value) - len(items)})
        return bounded
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _bounded_value(str(value), depth=depth + 1)
