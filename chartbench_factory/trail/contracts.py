from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Mapping

from .evidence import EVIDENCE_ID_RE, EVIDENCE_STATUSES


CHECKLIST_VERSION = "trail_checklist_v1"
FEEDBACK_VERSION = "trail_feedback_v1"
SUPPORTED_TRIGGERS = {"hover", "click", "drag", "wheel"}
EVIDENCE_KINDS = {"code", "default_render", "data_binding"}
FORBIDDEN_KEYS = {
    "rubric",
    "rubric_id",
    "rubric_item",
    "official_score",
    "judge_result",
    "private_evaluation",
}
FORBIDDEN_PATH_FRAGMENTS = (
    "benchmark/rubrics",
    "_metric_eval_",
    "judge_result",
)
CHECK_ID_RE = re.compile(
    r"^(?:internal_static|internal_interaction|fallback_static|fallback_interaction)_[A-Za-z0-9_]+$"
)
STATIC_CHECK_ID_RE = re.compile(r"^(?:internal_static|fallback_static)_[A-Za-z0-9_]+$")
INTERACTION_CHECK_ID_RE = re.compile(r"^(?:internal_interaction|fallback_interaction)_[A-Za-z0-9_]+$")
FORBIDDEN_LOCATOR_FIELDS = {"selector", "coordinates", "seriesindex", "dataindex"}


class ContractError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def validate_public_only(value: Any) -> None:
    """Fail closed when a model-bound value contains fixed private-evaluation markers."""
    _reject_leakage(value)


def validate_checklist(payload: Mapping[str, Any], *, expected_task_id: str | None = None) -> dict[str, Any]:
    data = _mapping(payload, "checklist_not_object")
    _reject_leakage(data)
    if data.get("schema_version") != CHECKLIST_VERSION:
        raise ContractError("invalid_schema_version", str(data.get("schema_version")))
    task_id = _text(data.get("task_id"), "missing_task_id")
    if expected_task_id is not None and task_id != expected_task_id:
        raise ContractError("task_id_mismatch", f"{task_id} != {expected_task_id}")
    static_checks = _list(data.get("static_checks"), "static_checks_not_list")
    interaction_checks = _list(data.get("interaction_checks"), "interaction_checks_not_list")
    normalized_static = [_validate_static(item) for item in static_checks]
    normalized_interactions = [_validate_interaction(item) for item in interaction_checks]
    ids = [item["id"] for item in normalized_static + normalized_interactions]
    if len(ids) != len(set(ids)):
        raise ContractError("duplicate_check_id")
    return {
        "schema_version": CHECKLIST_VERSION,
        "task_id": task_id,
        "static_checks": normalized_static,
        "interaction_checks": normalized_interactions,
        **({"fallback_uncompiled_requirements": deepcopy(data["fallback_uncompiled_requirements"])} if "fallback_uncompiled_requirements" in data else {}),
    }


def validate_feedback(
    payload: Mapping[str, Any],
    *,
    checklist: Mapping[str, Any],
    evidence_registry: Mapping[str, Any],
    expected_candidate_sha256: str,
) -> dict[str, Any]:
    data = _mapping(payload, "feedback_not_object")
    if not isinstance(expected_candidate_sha256, str) or not expected_candidate_sha256.strip():
        raise ContractError("missing_expected_candidate_sha256")
    _reject_leakage(data)
    if data.get("schema_version") != FEEDBACK_VERSION:
        raise ContractError("invalid_schema_version", str(data.get("schema_version")))
    if not isinstance(data.get("ok"), bool):
        raise ContractError("invalid_ok")
    checked = validate_checklist(checklist)
    checks = {item["id"]: item for item in checked["static_checks"] + checked["interaction_checks"]}
    issues = []
    issue_ids: set[str] = set()
    for raw in _list(data.get("issues"), "issues_not_list"):
        issue = _mapping(raw, "issue_not_object")
        issue_id = _text(issue.get("id"), "missing_issue_id")
        if issue_id in issue_ids:
            raise ContractError("duplicate_issue_id", issue_id)
        issue_ids.add(issue_id)
        check_id = _text(issue.get("check_id"), "missing_check_id")
        if check_id not in checks:
            raise ContractError("unknown_check_id", check_id)
        refs = [_text(ref, "invalid_evidence_ref") for ref in _list(issue.get("evidence_refs"), "evidence_refs_not_list")]
        if not refs:
            raise ContractError("missing_evidence_ref", issue_id)
        for ref in refs:
            if not EVIDENCE_ID_RE.fullmatch(ref):
                raise ContractError("invalid_evidence_ref", ref)
            if ref not in evidence_registry:
                raise ContractError("unknown_evidence_ref", ref)
            if not _owned_reference(checks[check_id], check_id, ref):
                raise ContractError("cross_check_evidence_ref", ref)
            record = _mapping(evidence_registry[ref], "invalid_evidence_record")
            status = record.get("status")
            if status not in EVIDENCE_STATUSES:
                raise ContractError("invalid_evidence_status", ref)
            if status != "captured" and not str(record.get("reason") or "").strip():
                raise ContractError("missing_evidence_reason", ref)
            if expected_candidate_sha256 is not None and record.get("candidate_sha256") != expected_candidate_sha256:
                raise ContractError("evidence_candidate_hash_mismatch", ref)
            if record.get("status") == "captured":
                path = record.get("path")
                if not isinstance(path, str) or not __import__("pathlib").Path(path).is_file():
                    raise ContractError("missing_evidence_file", ref)
        severity = issue.get("severity")
        confidence = issue.get("confidence")
        if severity not in {"high", "medium", "low"}:
            raise ContractError("invalid_severity", str(severity))
        if confidence not in {"high", "medium", "low"}:
            raise ContractError("invalid_confidence", str(confidence))
        issues.append(
            {
                "id": issue_id,
                "check_id": check_id,
                "severity": severity,
                "evidence_refs": refs,
                "diagnosis": _text(issue.get("diagnosis"), "missing_diagnosis"),
                "fix": _text(issue.get("fix"), "missing_fix"),
                "confidence": confidence,
            }
        )
    return {
        "schema_version": FEEDBACK_VERSION,
        "ok": data["ok"],
        "summary": _text(data.get("summary"), "missing_summary"),
        "issues": issues,
        "refine_instruction": str(data.get("refine_instruction") or ""),
    }


def _validate_static(raw: Any) -> dict[str, str]:
    item = _mapping(raw, "static_check_not_object")
    check_id = _check_id(item.get("id"))
    if not STATIC_CHECK_ID_RE.fullmatch(check_id):
        raise ContractError("invalid_static_check_id", check_id)
    evidence_kind = item.get("evidence_kind")
    if evidence_kind not in EVIDENCE_KINDS:
        raise ContractError("invalid_evidence_kind", str(evidence_kind))
    return {
        "id": check_id,
        "description": _text(item.get("description"), "missing_description"),
        "evidence_kind": str(evidence_kind),
    }


def _validate_interaction(raw: Any) -> dict[str, Any]:
    item = _mapping(raw, "interaction_check_not_object")
    check_id = _check_id(item.get("id"))
    if not INTERACTION_CHECK_ID_RE.fullmatch(check_id):
        raise ContractError("invalid_interaction_check_id", check_id)
    kind = item.get("kind")
    base = {"id": check_id, "kind": kind, "description": _text(item.get("description"), "missing_description")}
    if kind == "single":
        if "steps" in item:
            raise ContractError("single_has_steps", check_id)
        return {**base, **_validate_atomic(item), "expected": _text(item.get("expected"), "missing_expected")}
    if kind == "sequence":
        if any(field in item for field in ("trigger", "target", "effect")):
            raise ContractError("sequence_has_atomic_fields", check_id)
        steps = _list(item.get("steps"), "sequence_steps_not_list")
        if len(steps) < 2:
            raise ContractError("sequence_too_short", check_id)
        return {
            **base,
            "steps": [_validate_atomic(_mapping(step, "sequence_step_not_object")) for step in steps],
            "expected": _text(item.get("expected"), "missing_expected"),
        }
    raise ContractError("invalid_interaction_kind", str(kind))


def _validate_atomic(item: Mapping[str, Any]) -> dict[str, str]:
    trigger = item.get("trigger")
    if trigger not in SUPPORTED_TRIGGERS:
        raise ContractError("unsupported_trigger", str(trigger))
    return {
        "trigger": str(trigger),
        "target": _text(item.get("target"), "missing_target"),
        "effect": _text(item.get("effect"), "missing_effect"),
        "expected": _text(item.get("expected"), "missing_expected"),
    }


def _owned_reference(check: Mapping[str, Any], check_id: str, ref: str) -> bool:
    if check.get("kind") in {"single", "sequence"}:
        return ref.startswith(f"interaction.{check_id}.") or ref.startswith(("exec.", "render.", "code."))
    return ref.startswith(f"static.{check_id}.") or ref.startswith("exec.")


def _reject_leakage(value: Any, path: str = "$") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key).lower() in FORBIDDEN_LOCATOR_FIELDS:
                raise ContractError("forbidden_locator_field", f"{path}.{key}")
            if str(key).lower() in FORBIDDEN_KEYS:
                raise ContractError("forbidden_key", f"{path}.{key}")
            _reject_leakage(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_leakage(child, f"{path}[{index}]")
    elif isinstance(value, str):
        normalized = value.replace("\\", "/").lower()
        for fragment in FORBIDDEN_PATH_FRAGMENTS:
            if fragment.lower() in normalized:
                raise ContractError("forbidden_path", value)


def _check_id(value: Any) -> str:
    check_id = _text(value, "missing_check_id")
    if not CHECK_ID_RE.fullmatch(check_id):
        raise ContractError("invalid_check_id", check_id)
    return check_id


def _mapping(value: Any, code: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError(code)
    return dict(value)


def _list(value: Any, code: str) -> list[Any]:
    if not isinstance(value, list):
        raise ContractError(code)
    return value


def _text(value: Any, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(code)
    return value.strip()
