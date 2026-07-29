from __future__ import annotations

import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any


BASELINE_NAME = "keep377_pre_style_boldness_repair"
MANIFEST_FILENAME = "canonical_377_batch_manifest.json"


def build_canonical_batch_manifest(repo_root: str | Path) -> dict[str, Any]:
    repo_root = Path(repo_root)
    retention_manifest = _load_current_retention_manifest(repo_root)
    style_reaudit = _load_style_reaudit(repo_root)

    keep_ids = sorted(set(retention_manifest.get("accepted_keep_task_ids", [])))
    restored_ids = _select_restored_style_task_ids(style_reaudit)
    excluded_drop_ids = sorted(set(retention_manifest.get("pruned_task_ids", [])))

    task_ids = sorted((set(keep_ids) | set(restored_ids)) - set(excluded_drop_ids))
    task_audit_states = {
        task_id: ("keep" if task_id in keep_ids else "revive_for_canonical")
        for task_id in task_ids
    }

    manifest_path = _canonical_batch_manifest_path(repo_root)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    tasks = [
        _task_record(repo_root, task_id, audit_state=task_audit_states[task_id])
        for task_id in task_ids
    ]
    payload = {
        "generated_at": date.today().isoformat(),
        "source_phase": retention_manifest.get("source_phase"),
        "baseline_name": BASELINE_NAME,
        "manifest_path": manifest_path.relative_to(repo_root).as_posix(),
        "task_count": len(task_ids),
        "task_ids": task_ids,
        "restored_from_style_revise_task_ids": sorted(
            set(restored_ids) - set(excluded_drop_ids)
        ),
        "excluded_drop_task_ids": excluded_drop_ids,
        "tasks": tasks,
    }
    _write_json(manifest_path, payload)
    return payload


def canonical_batch_status(
    repo_root: str | Path,
    *,
    status: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    manifest_path = _canonical_batch_manifest_path(repo_root)
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Canonical batch manifest not found: {manifest_path}. Run canonical-batch-build first."
        )

    manifest = _read_json(manifest_path)
    tasks = [
        _task_record(repo_root, entry["derived_task_id"], audit_state=entry["audit_state"])
        for entry in manifest.get("tasks", [])
    ]
    summary = _build_summary(tasks)

    filtered_tasks = tasks
    if status:
        filtered_tasks = [task for task in filtered_tasks if task["promotion_status"] == status]
    if limit is not None:
        filtered_tasks = filtered_tasks[:limit]

    return {
        "baseline_name": manifest["baseline_name"],
        "manifest_path": manifest["manifest_path"],
        "summary": summary,
        "tasks": filtered_tasks,
    }


def _load_current_retention_manifest(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "artifacts" / "derived" / "derived_retention_manifest.json"
    return _read_json(path)


def _load_style_reaudit(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "artifacts" / "derived" / "style_change_reaudit_manual.json"
    return _read_json(path)


def _select_restored_style_task_ids(style_reaudit: dict[str, Any]) -> list[str]:
    return sorted(
        entry["task_id"]
        for entry in style_reaudit.get("decisions", [])
        if entry.get("action") == "revise"
    )


def _canonical_batch_manifest_path(repo_root: Path) -> Path:
    return repo_root / "artifacts" / "benchmark" / "canonical" / MANIFEST_FILENAME


def _task_record(repo_root: Path, derived_task_id: str, *, audit_state: str) -> dict[str, Any]:
    canonical_root = repo_root / "artifacts" / "benchmark" / "canonical" / derived_task_id
    candidate_html_status = _derive_candidate_html_status(canonical_root)
    candidate_png_status = _derive_candidate_png_status(canonical_root)
    promotion_status = _derive_promotion_status(canonical_root)
    return {
        "derived_task_id": derived_task_id,
        "audit_state": audit_state,
        "canonical_target_state": "ready" if promotion_status == "promoted" else "pending",
        "candidate_html_status": candidate_html_status,
        "candidate_png_status": candidate_png_status,
        "promotion_status": promotion_status,
        "notes": "",
    }


def _derive_candidate_html_status(canonical_root: Path) -> str:
    return "written" if (canonical_root / "reference_candidate.html").is_file() else "pending"


def _derive_candidate_png_status(canonical_root: Path) -> str:
    return "written" if (canonical_root / "reference_candidate.png").is_file() else "pending"


def _derive_promotion_status(canonical_root: Path) -> str:
    if (canonical_root / "reference.html").is_file() and (canonical_root / "reference.png").is_file():
        return "promoted"
    return "pending"


def _build_summary(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "task_count": len(tasks),
        "audit_state_counts": dict(Counter(task["audit_state"] for task in tasks)),
        "candidate_html_status_counts": dict(Counter(task["candidate_html_status"] for task in tasks)),
        "candidate_png_status_counts": dict(Counter(task["candidate_png_status"] for task in tasks)),
        "promotion_status_counts": dict(Counter(task["promotion_status"] for task in tasks)),
    }


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
