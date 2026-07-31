from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit, urlunsplit


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chartbench_factory.seeds.llm_client import load_llm_config  # noqa: E402
from chartbench_factory.trail.generation_support import (  # noqa: E402
    BaselineCandidateGenerator,
    OpenAICompatibleVisionGenerationClient,
)


METHOD_DIRECTORIES = {
    "Direct": "direct",
    "CoT": "cot",
    "SCoT": "scot",
    "Self-Refine": "self_refine",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate candidate HTML with Direct, CoT, SCoT, or Self-Refine."
    )
    parser.add_argument("--method", required=True, choices=tuple(METHOD_DIRECTORIES))
    parser.add_argument(
        "--model-config",
        required=True,
        help="OpenAI-compatible generation-model configuration JSON.",
    )
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--out", help="Output directory; defaults to results/<method>/outputs.")
    parser.add_argument(
        "--seed",
        action="append",
        dest="seeds",
        help="Limit to a seed, e.g. 1 or seed_0001; repeat to select multiple seeds.",
    )
    parser.add_argument("--task-id", action="append", dest="task_ids")
    parser.add_argument("--limit", type=int, help="Maximum number of selected tasks.")
    parser.add_argument("--validate-only", action="store_true", help="Validate inputs without API calls.")
    return parser


def main(argv: Sequence[str] | None = None, *, repo_root: str | Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(repo_root) if repo_root else ROOT
    if args.limit is not None and args.limit < 1:
        raise ValueError("limit_must_be_positive")

    method_dir = root / "configs" / "prompt_templates" / "compared_methods" / METHOD_DIRECTORIES[args.method]
    _validate_prompt_dir(method=args.method, prompt_dir=method_dir)
    config_path = _resolve(root, args.model_config)
    config = load_llm_config(config_path)
    model_id = config.model.strip()
    if not model_id:
        raise ValueError("model_id_must_not_be_empty")

    tasks_dir = _resolve(root, args.tasks)
    tasks = load_public_tasks(
        tasks_dir=tasks_dir,
        seeds=args.seeds,
        task_ids=args.task_ids,
        limit=args.limit,
    )
    if not tasks:
        raise ValueError("no_public_tasks_selected")
    output_dir = _resolve(root, args.out or f"results/{args.method}/outputs")
    sanitized_config = _sanitized_config(config)

    if args.validate_only:
        print(json.dumps({
            "status": "validated",
            "method": args.method,
            "model_id": model_id,
            "task_count": len(tasks),
            "prompt_dir": _display_path(method_dir, root),
            "output_dir": _display_path(output_dir, root),
            "model_config": sanitized_config,
        }, ensure_ascii=False))
        return 0

    client = OpenAICompatibleVisionGenerationClient(config_path)
    generator = BaselineCandidateGenerator(repo_root=root, baseline_dir=method_dir, client=client)
    results = [generator.run_task(task=task, output_dir=output_dir) for task in tasks]
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "compared_method_generation_manifest_v1",
        "method": args.method,
        "model_id": model_id,
        "model_config_sanitized": sanitized_config,
        "prompt_dir": _display_path(method_dir, root),
        "task_count": len(results),
        "task_ids": [str(task["task_id"]) for task in tasks],
        "results": results,
    }
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": "completed",
        "method": args.method,
        "model_id": model_id,
        "task_count": len(results),
        "manifest": _display_path(manifest_path, root),
    }, ensure_ascii=False))
    return 0


def load_public_tasks(
    *,
    tasks_dir: Path,
    seeds: list[str] | None,
    task_ids: list[str] | None,
    limit: int | None,
) -> list[dict[str, Any]]:
    if not tasks_dir.is_dir():
        raise ValueError(f"tasks_directory_not_found: {tasks_dir}")
    seed_filter = {_normalize_seed(seed) for seed in seeds or []}
    task_filter = set(task_ids or [])
    records: list[dict[str, Any]] = []
    for path in sorted(tasks_dir.glob("seed_*.public.jsonl")):
        seed_id = path.name.removesuffix(".public.jsonl")
        if seed_filter and seed_id not in seed_filter:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            task = json.loads(line)
            if task_filter and task.get("task_id") not in task_filter:
                continue
            records.append(task)
    missing = task_filter - {str(task.get("task_id")) for task in records}
    if missing:
        raise ValueError(f"unknown_task_ids: {sorted(missing)}")
    return records[:limit] if limit is not None else records


def _normalize_seed(value: str) -> str:
    raw = str(value).strip()
    if raw.lower().startswith("seed_"):
        raw = raw[5:]
    if not raw.isdigit():
        raise ValueError(f"invalid_seed: {value!r}")
    return f"seed_{int(raw):04d}"


def _validate_prompt_dir(*, method: str, prompt_dir: Path) -> None:
    expected = (
        {"generate_prompt.txt", "critique_prompt.txt", "refine_prompt.txt"}
        if method == "Self-Refine"
        else {"prompt.txt"}
    )
    actual = {path.name for path in prompt_dir.glob("*.txt")} if prompt_dir.is_dir() else set()
    if actual != expected:
        raise ValueError(f"invalid_prompt_directory_for_{method}: expected={sorted(expected)}, found={sorted(actual)}")


def _sanitized_config(config: Any) -> dict[str, Any]:
    parsed = urlsplit(config.base_url)
    return {
        "model": config.model,
        "base_url_without_query": urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "")),
        "request_path": config.request_path,
        "max_tokens": config.max_tokens,
        "temperature": config.temperature,
        "top_p": config.top_p,
        "n": config.n,
        "stop": list(config.stop),
        "timeout_s": config.timeout_s,
        "credential_fields_persisted": False,
    }


def _resolve(root: Path, value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def _display_path(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


if __name__ == "__main__":
    raise SystemExit(main(repo_root=ROOT))
