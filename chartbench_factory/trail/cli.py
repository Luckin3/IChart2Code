from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit, urlunsplit

from .generation_support import (
    OpenAICompatibleVisionGenerationClient,
    _build_runtime_data,
    build_generation_prompt,
)
from chartbench_factory.evaluation.executability import ExecutabilityEvaluator
from chartbench_factory.seeds.llm_client import OpenAICompatibleLLMConfig, load_llm_config

from .agents import DeveloperAgent, InspectorAgent
from .materialization import materialize_trail_candidate
from .runner import DualAgentTRAILRunner
from .runtime_evidence import PlaywrightRuntimeEvidenceBackend


DEVELOPER_SYSTEM_PROMPT = (
    "You are the TRAIL Developer. Follow the role-specific user prompt and return exactly one complete "
    "self-contained offline HTML document, with no unrelated explanation."
)
INSPECTOR_SYSTEM_PROMPT = (
    "You are the TRAIL Inspector. Use only public task inputs, browser-executed trajectories, and the "
    "bounded implementation context. "
    "Return exactly one valid JSON object and never use private rubrics or official judge results."
)


def load_validated_model_config(path: str | Path) -> tuple[OpenAICompatibleLLMConfig, dict[str, Any]]:
    config = load_llm_config(path)
    if not config.model.strip():
        raise ValueError("model_id_must_not_be_empty")
    parsed = urlsplit(config.base_url)
    sanitized_origin = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    sanitized = {
        "model": config.model,
        "base_url_without_query": sanitized_origin,
        "request_path": config.request_path,
        "max_tokens": config.max_tokens,
        "temperature": config.temperature,
        "top_p": config.top_p,
        "n": config.n,
        "stop": list(config.stop),
        "timeout_s": config.timeout_s,
        "credential_fields_persisted": False,
    }
    return config, sanitized


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the TRAIL trajectory-guided dual-agent framework.")
    parser.add_argument("--config", required=True, help="OpenAI-compatible generation-model configuration JSON.")
    parser.add_argument("--output-dir", default="results/TRAIL/outputs")
    parser.add_argument("--generation-prompt-dir", default="configs/prompt_templates/trail_generation")
    parser.add_argument("--start-seed", type=int, default=1)
    parser.add_argument("--end-seed", type=int, default=100)
    parser.add_argument("--task-id", action="append", default=[])
    parser.add_argument(
        "--task-manifest",
        help="Frozen TRAIL pilot manifest; selects exactly its ordered task IDs.",
    )
    parser.add_argument("--max-tasks", type=int)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--validate-only", action="store_true", help="Validate config/tasks without API calls.")
    return parser


def main(argv: Sequence[str] | None = None, *, repo_root: str | Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(repo_root) if repo_root else Path.cwd()
    if args.task_manifest and args.task_id:
        raise ValueError("task_manifest_conflicts_with_task_id")
    config, sanitized = load_validated_model_config(_resolve(root, args.config))
    model_id = config.model.strip()
    manifest_path = _resolve(root, args.task_manifest) if args.task_manifest else None
    manifest_task_ids = _load_manifest_task_ids(manifest_path) if manifest_path else []
    selected_task_ids = manifest_task_ids or args.task_id
    tasks = load_public_tasks(root, args.start_seed, args.end_seed, task_ids=selected_task_ids)
    if manifest_task_ids:
        by_id = {str(task["task_id"]): task for task in tasks}
        tasks = [by_id[task_id] for task_id in manifest_task_ids]
    if args.max_tasks is not None:
        tasks = tasks[: max(0, args.max_tasks)]
    if not tasks:
        raise ValueError("no_public_tasks_selected")
    output_dir = _resolve(root, args.output_dir)
    if args.validate_only:
        print(json.dumps({"status": "validated", "task_count": len(tasks), "output_dir": str(output_dir),
                          "model_config": sanitized,
                          "frozen_manifest_sha256": _sha256_file(manifest_path) if manifest_path else None},
                         ensure_ascii=False))
        return 0

    direct_dir = _resolve(root, args.generation_prompt_dir)
    summaries = []
    for task in tasks:
        task_id = str(task["task_id"])
        summary_path = output_dir / task_id / "run_summary.json"
        if args.resume and summary_path.is_file():
            summaries.append(json.loads(summary_path.read_text(encoding="utf-8")))
            continue
        developer_client = OpenAICompatibleVisionGenerationClient(_resolve(root, args.config))
        inspector_client = OpenAICompatibleVisionGenerationClient(_resolve(root, args.config))
        developer_client.client.config.system_prompt = DEVELOPER_SYSTEM_PROMPT
        inspector_client.client.config.system_prompt = INSPECTOR_SYSTEM_PROMPT
        runner = DualAgentTRAILRunner(
            repo_root=root,
            developer=DeveloperAgent(client=developer_client, model_id=model_id),
            inspector=InspectorAgent(client=inspector_client, model_id=model_id),
            materializer=materialize_trail_candidate,
            executability=ExecutabilityEvaluator(),
            runtime_evidence=PlaywrightRuntimeEvidenceBackend(repo_root=root),
            model_config_sanitized=sanitized,
        )
        prompt = build_generation_prompt(task=task, baseline_dir=direct_dir, repo_root=root)
        summaries.append(runner.run_task(
            task=task,
            output_dir=output_dir,
            generation_prompt=prompt,
            data_summary=build_data_summary(task=task, repo_root=root),
        ))
    output_dir.mkdir(parents=True, exist_ok=True)
    batch_summary = {
        "schema_version": "trail_batch_summary_v1",
        "method": "TRAIL",
        "model_id": model_id,
        "task_ids": [str(task["task_id"]) for task in tasks],
        "frozen_manifest_path": str(manifest_path) if manifest_path else None,
        "frozen_manifest_sha256": _sha256_file(manifest_path) if manifest_path else None,
        "tasks": summaries,
    }
    (output_dir / "trail_batch_summary.json").write_text(
        json.dumps(batch_summary, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    return 0


def load_public_tasks(repo_root: Path, start_seed: int, end_seed: int,
                      *, task_ids: list[str] | None = None) -> list[dict[str, Any]]:
    wanted = set(task_ids or [])
    tasks: list[dict[str, Any]] = []
    for seed in range(start_seed, end_seed + 1):
        path = repo_root / "benchmark" / "tasks" / f"seed_{seed:04d}.public.jsonl"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            task = json.loads(line)
            if wanted and task.get("task_id") not in wanted:
                continue
            tasks.append(task)
    missing = wanted - {str(task.get("task_id")) for task in tasks}
    if missing:
        raise ValueError(f"unknown_task_ids: {sorted(missing)}")
    return tasks


def build_data_summary(*, task: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    runtime = _build_runtime_data(task=task, repo_root=repo_root)
    return {
        "file_count": len(runtime.get("files") or []),
        "files": [
            {
                "path": record.get("path"),
                "format": record.get("format"),
                "tables": [
                    {"name": table.get("name"), "columns": table.get("columns") or [],
                     "row_count": table.get("row_count", 0)}
                    for table in record.get("tables") or []
                ],
                "feature_count": record.get("feature_count"),
            }
            for record in runtime.get("files") or []
        ],
    }


def _resolve(root: Path, value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def _load_manifest_task_ids(path: Path) -> list[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != "trail_pilot_manifest_v1":
        raise ValueError("invalid_pilot_manifest_schema")
    task_ids = [str(row.get("task_id") or "") for row in payload.get("tasks") or []]
    if not task_ids or any(not task_id for task_id in task_ids):
        raise ValueError("empty_or_invalid_pilot_manifest")
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("duplicate_pilot_manifest_task_id")
    return task_ids


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
