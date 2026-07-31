from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable, Protocol

from .action_compiler import compile_interaction_check
from .agents import DeveloperAgent, InspectorAgent
from .contracts import validate_public_only
from .evidence import EvidenceRecord, static_evidence_id
from .implementation_evidence import build_implementation_evidence
from .repair import RepairError
from .safety_guard import choose_final_candidate


class ExecutabilityBackend(Protocol):
    def evaluate(self, *, html_path: str | Path, viewport: dict[str, int],
                 screenshot_path: str | Path) -> dict[str, Any]: ...


class RuntimeEvidenceBackend(Protocol):
    def collect(self, *, task: dict[str, Any], candidate_path: str | Path, output_dir: str | Path,
                compiled_actions: list[dict[str, Any]], candidate_sha256: str,
                stage: str) -> dict[str, Any]: ...


Materializer = Callable[..., dict[str, Any]]


class DualAgentTRAILRunner:
    def __init__(
        self,
        *,
        repo_root: str | Path,
        developer: DeveloperAgent,
        inspector: InspectorAgent,
        materializer: Materializer,
        executability: ExecutabilityBackend,
        runtime_evidence: RuntimeEvidenceBackend,
        model_config_sanitized: dict[str, Any] | None = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        if developer.model_id != inspector.model_id:
            raise ValueError("developer_and_inspector_model_ids_must_match")
        self.developer = developer
        self.inspector = inspector
        self.model_id = developer.model_id
        self.materializer = materializer
        self.executability = executability
        self.runtime_evidence = runtime_evidence
        self.model_config_sanitized = dict(model_config_sanitized or {})

    def run_task(
        self,
        *,
        task: dict[str, Any],
        output_dir: str | Path,
        generation_prompt: str,
        data_summary: dict[str, Any],
    ) -> dict[str, Any]:
        started = time.perf_counter()
        validate_public_only(task)
        validate_public_only(generation_prompt)
        validate_public_only(data_summary)
        task_id = str(task["task_id"])
        task_dir = Path(output_dir) / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        _write_json(task_dir / "task.public.json", task)
        (task_dir / "direct_prompt.txt").write_text(generation_prompt, encoding="utf-8")
        model_snapshot = _sanitize_model_snapshot({
            **self.model_config_sanitized,
            "model_id": self.model_id,
            "logical_agents": ["developer", "inspector"],
            "maximum_core_model_calls": 4,
            "maximum_repair_iterations": 1,
        })
        _write_json(task_dir / "model_config.sanitized.json", model_snapshot)

        agent_task = _task_with_resolved_reference(task, self.repo_root)
        reference_images = _existing_images([agent_task.get("reference_screenshot")])
        initial_raw = self.developer.generate(
            prompt=generation_prompt,
            images=reference_images,
            output_path=task_dir / "candidate.initial.raw.html",
        )
        _write_agent_record(task_dir, "generation", self.developer.records["generation"],
                            response_name="model_response.initial.json")
        initial_candidate = task_dir / "candidate.initial.html"
        initial_materialization = self.materializer(
            task=task,
            raw_html=initial_raw.read_text(encoding="utf-8"),
            output_path=initial_candidate,
            repo_root=self.repo_root,
        )
        initial_hash = _sha256(initial_candidate)
        (task_dir / "candidate.initial.sha256").write_text(initial_hash + "\n", encoding="utf-8")
        initial_screenshot = task_dir / "evidence" / "initial" / "default.png"
        initial_exec = self._evaluate(initial_candidate, task, initial_screenshot)
        implementation_evidence = build_implementation_evidence(initial_candidate)

        checklist = self.inspector.build_checklist(
            task=agent_task,
            data_summary=data_summary,
        )
        _write_json(task_dir / "checklist.request.json", self.inspector.records["checklist"]["request"])
        _write_json(task_dir / "checklist.response.json", self.inspector.records["checklist"]["response"])
        _write_json(task_dir / "checklist.validated.json", checklist)
        compiled = [compile_interaction_check(check) for check in checklist["interaction_checks"]]
        initial_evidence = self.runtime_evidence.collect(
            task=task,
            candidate_path=initial_candidate,
            output_dir=task_dir / "evidence" / "initial",
            compiled_actions=compiled,
            candidate_sha256=initial_hash,
            stage="initial",
        )
        initial_evidence["executability"] = initial_exec
        _complete_task_registry(
            evidence=initial_evidence,
            checklist=checklist,
            candidate_path=initial_candidate,
            screenshot_path=initial_screenshot,
            exec_result=initial_exec,
            data_summary=data_summary,
            task_id=task_id,
            candidate_sha256=initial_hash,
            stage="initial",
            artifact_dir=task_dir / "evidence" / "initial",
        )
        _write_json(task_dir / "initial_evidence.json", initial_evidence)

        registry = initial_evidence.get("evidence_registry") or {}
        feedback = self.inspector.diagnose(
            checklist=checklist,
            evidence_registry=registry,
            candidate_sha256=initial_hash,
            task_public=agent_task,
            implementation_evidence=implementation_evidence,
            runtime_observations=initial_evidence,
            data_summary=data_summary,
        )
        _write_json(task_dir / "inspector.request.json", self.inspector.records["diagnosis"]["request"])
        _write_json(task_dir / "inspector.response.json", self.inspector.records["diagnosis"]["response"])
        _write_json(task_dir / "inspector_feedback.validated.json", feedback)

        repaired_candidate: Path | None = None
        repaired_exec: dict[str, Any] | None = None
        repaired_materialization: dict[str, Any] | None = None
        repair_iterations = 0
        repair_status = "not_attempted"
        repair_error: str | None = None
        if _has_actionable_feedback(feedback):
            repair_images = _existing_images([agent_task.get("reference_screenshot"), *_registry_paths(registry)])
            repair_iterations = 1
            try:
                repaired_raw = self.developer.repair(
                    initial_html=initial_raw.read_text(encoding="utf-8"),
                    feedback=feedback,
                    images=repair_images,
                    output_path=task_dir / "candidate.repaired.raw.html",
                    public_prompt=generation_prompt,
                )
                repaired_candidate = task_dir / "candidate.repaired.html"
                repaired_materialization = self.materializer(
                    task=task,
                    raw_html=repaired_raw.read_text(encoding="utf-8"),
                    output_path=repaired_candidate,
                    repo_root=self.repo_root,
                )
                repaired_exec = self._evaluate(
                    repaired_candidate, task, task_dir / "evidence" / "repaired" / "default.png"
                )
                (task_dir / "candidate.repaired.sha256").write_text(
                    _sha256(repaired_candidate) + "\n", encoding="utf-8"
                )
                repair_status = "completed"
            except Exception as exc:
                repaired_candidate = None
                repaired_exec = None
                repair_status = "failed"
                repair_error = f"{type(exc).__name__}: {exc}"
            finally:
                repair_record = self.developer.records.get("repair")
                if repair_record:
                    _write_agent_record(task_dir, "repair", repair_record,
                                        response_name="model_response.repaired.json")

        final_candidate = task_dir / "candidate.html"
        selection = choose_final_candidate(
            initial_path=initial_candidate,
            repaired_path=repaired_candidate,
            initial_executability=initial_exec,
            repaired_executability=repaired_exec,
            final_path=final_candidate,
        )
        final_hash = _sha256(final_candidate)
        (task_dir / "candidate.sha256").write_text(final_hash + "\n", encoding="utf-8")
        final_screenshot = task_dir / "evidence" / "final" / "default.png"
        final_exec = self._evaluate(final_candidate, task, final_screenshot)
        final_evidence = self.runtime_evidence.collect(
            task=task,
            candidate_path=final_candidate,
            output_dir=task_dir / "evidence" / "final",
            compiled_actions=compiled,
            candidate_sha256=final_hash,
            stage="final",
        )
        final_evidence["executability"] = final_exec
        _complete_task_registry(
            evidence=final_evidence,
            checklist=checklist,
            candidate_path=final_candidate,
            screenshot_path=final_screenshot,
            exec_result=final_exec,
            data_summary=data_summary,
            task_id=task_id,
            candidate_sha256=final_hash,
            stage="final",
            artifact_dir=task_dir / "evidence" / "final",
        )
        _write_json(task_dir / "final_evidence.json", final_evidence)

        call_counts = {
            "developer": dict(self.developer.call_counts),
            "inspector": dict(self.inspector.call_counts),
        }
        model_call_count = sum(sum(role.values()) for role in call_counts.values())
        if model_call_count > 4:
            raise RuntimeError("dual_agent_call_budget_exceeded")
        prompt_hashes = _prompt_hashes(self.developer.records, self.inspector.records)
        summary = {
            "schema_version": "trail_run_summary_v1",
            "task_id": task_id,
            "method": "TRAIL",
            "architecture": "dual_agent",
            "agents": ["developer", "inspector"],
            "model_id": self.model_id,
            "model_config_sanitized": model_snapshot,
            "call_counts": call_counts,
            "model_call_count": model_call_count,
            "token_usage": _aggregate_usage(self.developer.records, self.inspector.records),
            "checklist_source": (
                "deterministic_fallback"
                if self.inspector.records["checklist"].get("used_fallback")
                else "model"
            ),
            "inspector_feedback_validated": bool(
                self.inspector.records["diagnosis"].get("validation_succeeded")
            ),
            "repair_iterations": repair_iterations,
            "repair_status": repair_status,
            "repair_error": repair_error,
            "selection": selection,
            "candidate_sha256": final_hash,
            "initial_candidate_sha256": initial_hash,
            "prompt_sha256": _sha256_bytes(generation_prompt.encode("utf-8")),
            "prompt_hashes": prompt_hashes,
            "schema_versions": {
                "checklist": checklist.get("schema_version"),
                "feedback": feedback.get("schema_version"),
                "action": "trail_action_v1",
            },
            "elapsed_seconds": round(time.perf_counter() - started, 6),
            "process_diagnostics": _process_diagnostics(
                initial_evidence,
                checklist=checklist,
                checklist_validation_succeeded=not bool(
                    self.inspector.records["checklist"].get("used_fallback")
                ),
                feedback=feedback,
                inspector_feedback_validated=bool(
                    self.inspector.records["diagnosis"].get("validation_succeeded")
                ),
            ),
            "initial_executability": initial_exec,
            "final_executability": final_exec,
            "initial_materialization": initial_materialization,
            "repaired_materialization": repaired_materialization,
            "artifact_paths": {
                "candidate": str(final_candidate),
                "initial_evidence": str(task_dir / "initial_evidence.json"),
                "final_evidence": str(task_dir / "final_evidence.json"),
            },
        }
        _write_json(task_dir / "run_summary.json", summary)
        return summary

    def _evaluate(self, path: Path, task: dict[str, Any], screenshot: Path) -> dict[str, Any]:
        return self.executability.evaluate(
            html_path=path,
            viewport=task.get("viewport") or {"width": 1200, "height": 900},
            screenshot_path=screenshot,
        )


def _has_actionable_feedback(feedback: dict[str, Any]) -> bool:
    return feedback.get("ok") is False and bool(feedback.get("issues")) and bool(
        str(feedback.get("refine_instruction") or "").strip()
    )


def _existing_images(values: list[Any]) -> list[Path]:
    result = []
    for value in values:
        path = Path(str(value or ""))
        if (path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
                and path not in result):
            result.append(path)
    return result


def _task_with_resolved_reference(task: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    resolved = dict(task)
    raw = str(task.get("reference_screenshot") or "")
    if raw:
        path = Path(raw)
        resolved["reference_screenshot"] = str(path if path.is_absolute() else repo_root / path)
    return resolved


def _registry_paths(registry: dict[str, Any]) -> list[str]:
    return [str(registry[key].get("path") or "") for key in sorted(registry)]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _prompt_hashes(
    developer_records: dict[str, dict[str, Any]],
    inspector_records: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """Return per-call prompt hashes without persisting model-bound prompt text."""
    records = {
        "generation": developer_records.get("generation"),
        "checklist": inspector_records.get("checklist"),
        "diagnosis": inspector_records.get("diagnosis"),
        "repair": developer_records.get("repair"),
    }
    hashes: dict[str, str] = {}
    for role, record in records.items():
        if not isinstance(record, dict):
            continue
        request = record.get("request")
        prompt = request.get("prompt") if isinstance(request, dict) else None
        if isinstance(prompt, str):
            hashes[role] = _sha256_bytes(prompt.encode("utf-8"))
    return hashes


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def _write_agent_record(task_dir: Path, role: str, record: dict[str, Any], *, response_name: str) -> None:
    _write_json(task_dir / f"{role}.request.json", record.get("request") or {})
    _write_json(task_dir / response_name, record.get("response") or {})


def _sanitize_model_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    forbidden = {"api_key", "authorization", "token", "password", "secret"}
    return {key: value for key, value in payload.items()
            if str(key).lower() not in forbidden and "credential" not in str(key).lower()}


def _process_diagnostics(
    evidence: dict[str, Any],
    *,
    checklist: dict[str, Any] | None = None,
    checklist_validation_succeeded: bool | None = None,
    feedback: dict[str, Any] | None = None,
    inspector_feedback_validated: bool | None = None,
) -> dict[str, Any]:
    checks = evidence.get("checks") or []
    steps = []
    for check in checks:
        if check.get("kind") == "sequence":
            steps.extend(check.get("steps") or [])
        else:
            steps.append(check)
    resolved = [
        step for step in steps
        if isinstance(step.get("target_resolution"), dict)
        and step["target_resolution"].get("method") not in {None, "unresolved"}
    ]
    executed = [step for step in steps if step.get("status") == "captured"]
    registry = evidence.get("evidence_registry") or {}
    diagnostics = {
        "planned_actions": len(steps),
        "resolved_actions": len(resolved),
        "executed_actions": len(executed),
        "resolution_rate": len(resolved) / len(steps) if steps else None,
        "execution_rate": len(executed) / len(steps) if steps else None,
        "required_evidence_records": len(registry),
        "available_evidence_records": sum(
            1 for record in registry.values() if record.get("status") == "captured"
        ),
        "evidence_coverage_rate": (
            sum(1 for record in registry.values() if record.get("status") == "captured") / len(registry)
            if registry else None
        ),
    }
    if checklist is not None:
        diagnostics["checklist_validation_succeeded"] = bool(checklist_validation_succeeded)
        diagnostics["planned_checks"] = len(checklist.get("static_checks") or []) + len(
            checklist.get("interaction_checks") or []
        )
        diagnostics["compiled_checks"] = len(checklist.get("interaction_checks") or [])
    if feedback is not None:
        issue_count = len(feedback.get("issues") or [])
        diagnostics["inspector_issue_count"] = issue_count
        diagnostics["validated_inspector_issue_count"] = issue_count if inspector_feedback_validated else 0
        diagnostics["inspector_issue_validation_rate"] = (
            diagnostics["validated_inspector_issue_count"] / issue_count if issue_count else None
        )
    return diagnostics


def _aggregate_usage(*record_groups: dict[str, dict[str, Any]]) -> dict[str, int | float]:
    totals: dict[str, int | float] = {}
    for group in record_groups:
        for record in group.values():
            usage = record.get("usage") or {}
            if not isinstance(usage, dict):
                continue
            for key, value in usage.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    totals[key] = totals.get(key, 0) + value
    return totals


def _complete_task_registry(
    *,
    evidence: dict[str, Any],
    checklist: dict[str, Any],
    candidate_path: Path,
    screenshot_path: Path,
    exec_result: dict[str, Any],
    data_summary: dict[str, Any],
    task_id: str,
    candidate_sha256: str,
    stage: str,
    artifact_dir: Path,
) -> None:
    registry = dict(evidence.get("evidence_registry") or {})
    for evidence_id, record in registry.items():
        if record.get("candidate_sha256") != candidate_sha256:
            raise RuntimeError(f"runtime_evidence_candidate_hash_mismatch: {evidence_id}")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    exec_path = artifact_dir / "executability.json"
    code_path = artifact_dir / "implementation_evidence.json"
    data_path = artifact_dir / "data_summary.json"
    _write_json(exec_path, exec_result)
    _write_json(code_path, {
        "candidate_path": str(candidate_path),
        "implementation_evidence": build_implementation_evidence(candidate_path),
    })
    _write_json(data_path, data_summary)
    _add_captured_record(registry, f"exec.{stage}", task_id, candidate_sha256, exec_path)
    render_id = f"render.{stage}.default"
    if render_id not in registry:
        if screenshot_path.is_file():
            _add_captured_record(registry, render_id, task_id, candidate_sha256, screenshot_path)
        else:
            registry[render_id] = EvidenceRecord(
                evidence_id=render_id, status="not_captured", task_id=task_id,
                candidate_sha256=candidate_sha256, reason="executability screenshot unavailable",
            ).as_dict()
    _add_captured_record(registry, "code.initial.summary", task_id, candidate_sha256, code_path,
                         metadata={"candidate_stage": stage})
    source_paths = {"code": code_path, "default_render": screenshot_path, "data_binding": data_path}
    for check in checklist.get("static_checks") or []:
        evidence_kind = str(check["evidence_kind"])
        evidence_id = static_evidence_id(str(check["id"]), evidence_kind)
        source_path = source_paths[evidence_kind]
        if source_path.is_file():
            _add_captured_record(registry, evidence_id, task_id, candidate_sha256, source_path,
                                 metadata={"candidate_stage": stage, "evidence_kind": evidence_kind})
        else:
            registry[evidence_id] = EvidenceRecord(
                evidence_id=evidence_id, status="not_captured", task_id=task_id,
                candidate_sha256=candidate_sha256, reason=f"{evidence_kind} artifact unavailable",
            ).as_dict()
    evidence["evidence_registry"] = registry


def _add_captured_record(registry: dict[str, Any], evidence_id: str, task_id: str,
                         candidate_sha256: str, path: Path,
                         metadata: dict[str, Any] | None = None) -> None:
    if evidence_id in registry:
        return
    registry[evidence_id] = EvidenceRecord(
        evidence_id=evidence_id,
        status="captured",
        task_id=task_id,
        candidate_sha256=candidate_sha256,
        path=str(path),
        metadata=metadata,
    ).as_dict()
