from __future__ import annotations

import json
from pathlib import Path
from statistics import mean
from typing import Any

from .auxiliary_metrics import AuxiliaryAutomaticMetricsEvaluator
from .data_fidelity import DataFidelityEvaluator, flatten_rubric_leaves
from .executability import ExecutabilityEvaluator
from .interaction_correctness import InteractionCorrectnessEvaluator
from .static_visual import StaticVisualEvaluator


class BenchmarkEvaluator:
    RUBRIC_METRICS = (
        "data_fidelity",
        "static_visual_correctness",
        "interaction_correctness",
    )

    def __init__(
        self,
        *,
        repo_root: str | Path | None = None,
        playwright_factory=None,
        gui_agent_resolver=None,
        auxiliary_metrics_evaluator: AuxiliaryAutomaticMetricsEvaluator | None = None,
    ) -> None:
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()
        self.executability = ExecutabilityEvaluator(playwright_factory=playwright_factory)
        self.data_fidelity = DataFidelityEvaluator(repo_root=self.repo_root)
        self.static_visual = StaticVisualEvaluator(repo_root=self.repo_root)
        self.auxiliary_metrics = auxiliary_metrics_evaluator or AuxiliaryAutomaticMetricsEvaluator()
        self.interaction = InteractionCorrectnessEvaluator(
            repo_root=self.repo_root,
            playwright_factory=playwright_factory,
            gui_agent_resolver=gui_agent_resolver,
        )

    def evaluate(
        self,
        *,
        tasks_dir: str | Path,
        rubrics_dir: str | Path,
        candidates_dir: str | Path,
        evidence_dir: str | Path | None = None,
        seeds: list[str] | None = None,
        task_ids: list[str] | None = None,
        include_auxiliary_metrics: bool = True,
        metrics: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        tasks_dir = Path(tasks_dir)
        rubrics_dir = Path(rubrics_dir)
        candidates_dir = Path(candidates_dir)
        evidence_dir = Path(evidence_dir) if evidence_dir else self.repo_root / "artifacts" / "_tmp" / "evaluation_evidence"
        selected_metrics = tuple(metrics or self.RUBRIC_METRICS)
        unknown_metrics = sorted(set(selected_metrics) - set(self.RUBRIC_METRICS))
        if unknown_metrics:
            raise ValueError(f"Unsupported rubric metrics: {unknown_metrics}")
        if task_ids is not None:
            duplicate_task_ids = list(dict.fromkeys(task_id for task_id in task_ids if task_ids.count(task_id) > 1))
            if duplicate_task_ids:
                raise ValueError(f"Duplicate task IDs requested: {duplicate_task_ids}")
        task_records = _load_public_tasks(tasks_dir, seeds)
        if task_ids is not None:
            tasks_by_id = {task["task_id"]: task for task in task_records}
            missing_task_ids = [task_id for task_id in task_ids if task_id not in tasks_by_id]
            if missing_task_ids:
                raise ValueError(f"Requested task IDs not found: {missing_task_ids}")
            task_records = [tasks_by_id[task_id] for task_id in task_ids]
        rubric_cache = {seed_id: _load_rubric(rubrics_dir, seed_id) for seed_id in sorted({seed_id_from_task(task["task_id"]) for task in task_records})}

        results: list[dict[str, Any]] = []
        for task in task_records:
            task_id = task["task_id"]
            seed_id = seed_id_from_task(task_id)
            html_path = resolve_candidate_html(candidates_dir, task_id)
            rubric_task = (rubric_cache.get(seed_id, {}).get("tasks") or {}).get(task_id, {})
            viewport = task.get("viewport") or {"width": 1200, "height": 900}
            default_screenshot = evidence_dir / seed_id / f"{task_id}_default.png"
            exec_result = self.executability.evaluate(
                html_path=html_path,
                viewport=viewport,
                screenshot_path=default_screenshot,
            )
            exec_passed = bool(exec_result.get("passed"))
            data_result = (
                self.data_fidelity.evaluate(
                    task=task,
                    rubric_task=rubric_task,
                    candidate_html_path=html_path,
                    runtime_snapshot=exec_result.get("runtime") or {},
                    output_dir=evidence_dir / seed_id,
                    candidate_screenshot_path=default_screenshot,
                )
                if "data_fidelity" in selected_metrics and exec_passed
                else _hard_gate_failure(rubric_task, "data_fidelity")
                if "data_fidelity" in selected_metrics
                else {"status": "skipped_by_metric_selection", "score": None}
            )
            static_result = (
                self.static_visual.evaluate(
                    task=task,
                    rubric_task=rubric_task,
                    candidate_screenshot_path=default_screenshot,
                    runtime_snapshot={
                        **(exec_result.get("runtime") or {}),
                        "console_errors": exec_result.get("console_errors", []),
                    },
                    output_dir=evidence_dir / seed_id,
                )
                if "static_visual_correctness" in selected_metrics and exec_passed
                else _hard_gate_failure(rubric_task, "static_visual_correctness")
                if "static_visual_correctness" in selected_metrics
                else {"status": "skipped_by_metric_selection"}
            )
            interaction_result = (
                self.interaction.evaluate(
                    task=task,
                    rubric_task=rubric_task,
                    candidate_html_path=html_path,
                    output_dir=evidence_dir / seed_id,
                )
                if "interaction_correctness" in selected_metrics and exec_passed
                else _hard_gate_failure(rubric_task, "interaction_correctness")
                if "interaction_correctness" in selected_metrics
                else {"status": "skipped_by_metric_selection"}
            )
            auxiliary_result = (
                self.auxiliary_metrics.evaluate(
                    reference_screenshot_path=resolve_reference_screenshot(task, self.repo_root),
                    candidate_screenshot_path=default_screenshot,
                )
                if include_auxiliary_metrics
                else {"status": "skipped_for_rubric_validation"}
            )
            results.append(
                {
                    "task_id": task_id,
                    "seed_id": seed_id,
                    "candidate_html": str(html_path),
                    "executability_gate": exec_result,
                    "data_fidelity": data_result,
                    "static_visual_correctness": static_result,
                    "interaction_correctness": interaction_result,
                    "auxiliary_automatic_metrics": auxiliary_result,
                }
            )

        data_scores = [
            task_result["data_fidelity"]["score"]
            for task_result in results
            if task_result["data_fidelity"]["score"] is not None
        ]
        return {
            "summary": {
                "task_count": len(results),
                "metrics": list(selected_metrics),
                "executability_passed": sum(1 for result in results if result["executability_gate"]["passed"]),
                "executability_failed": sum(1 for result in results if not result["executability_gate"]["passed"]),
                "data_fidelity_auto_score_mean": mean(data_scores) if data_scores else None,
                "static_visual_needs_judge": sum(
                    1 for result in results if result["static_visual_correctness"].get("status") == "needs_judge"
                ),
                "interaction_needs_judge": sum(
                    1 for result in results if result["interaction_correctness"].get("status") == "needs_judge"
                ),
            },
            "tasks": results,
        }


def _hard_gate_failure(rubric_task: dict[str, Any], branch: str) -> dict[str, Any]:
    root = (rubric_task.get("rubric_tree") or {}).get(branch) or {}
    leaves = flatten_rubric_leaves(root)
    item_ids = [str(leaf.get("id") or f"{branch}_item_{index + 1:03d}") for index, leaf in enumerate(leaves)]
    return {
        "status": "hard_gate_failed",
        "score": 0.0,
        "item_count": len(item_ids),
        "action_count": 0,
        "judge_request_path": None,
        "evidence_manifest_path": None,
        "hard_gate_failed_item_ids": item_ids,
        "item_results": {
            item_id: {
                "status": "fail",
                "requires_judge": False,
                "action_id": None,
                "evidence": "Executability hard gate failed; downstream metric is zero.",
            }
            for item_id in item_ids
        },
    }


def _load_public_tasks(tasks_dir: Path, seeds: list[str] | None) -> list[dict[str, Any]]:
    seed_filter = set(seeds or [])
    paths = sorted(tasks_dir.glob("seed_*.public.jsonl"))
    records: list[dict[str, Any]] = []
    for path in paths:
        seed_id = path.name.removesuffix(".public.jsonl")
        if seed_filter and seed_id not in seed_filter:
            continue
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
    return records


def _load_rubric(rubrics_dir: Path, seed_id: str) -> dict[str, Any]:
    path = rubrics_dir / f"{seed_id}.rubrics.v2.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_candidate_html(candidates_dir: Path, task_id: str, filename: str = "candidate.html") -> Path:
    candidates = (
        candidates_dir / task_id / filename,
        candidates_dir / task_id / "reference_candidate.html",
        candidates_dir / task_id / "candidate.html",
        candidates_dir / task_id / "index.html",
        candidates_dir / f"{task_id}.html",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    for batch_dir in sorted(candidates_dir.glob("batch_*")):
        if not batch_dir.is_dir():
            continue
        for candidate in (
            batch_dir / task_id / filename,
            batch_dir / task_id / "reference_candidate.html",
            batch_dir / task_id / "candidate.html",
            batch_dir / task_id / "index.html",
            batch_dir / f"{task_id}.html",
        ):
            if candidate.is_file():
                return candidate
    return candidates[0]


def resolve_reference_screenshot(task: dict[str, Any], repo_root: Path) -> Path:
    raw_path = Path(str(task.get("reference_screenshot") or ""))
    if not raw_path.is_absolute():
        raw_path = repo_root / raw_path
    return raw_path


def seed_id_from_task(task_id: str) -> str:
    parts = task_id.split("_")
    return "_".join(parts[:2])
