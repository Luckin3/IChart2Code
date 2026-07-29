from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartbench_factory.evaluation.benchmark_evaluator import resolve_candidate_html
from chartbench_factory.evaluation.executability import ExecutabilityEvaluator


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run executability-only checks for benchmark candidates.")
    parser.add_argument("--repo-root", default=ROOT)
    parser.add_argument("--model", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidates", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--candidate-filename", default="candidate.html")
    parser.add_argument("--seed", action="append", dest="seeds")
    parser.add_argument("--task-id", action="append", dest="task_ids")
    parser.add_argument("--limit", type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    candidate_root = _resolve(repo_root, args.candidates)
    out_dir = _resolve(repo_root, args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir = out_dir / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    tasks = _load_tasks(
        tasks_dir=_resolve(repo_root, args.tasks),
        seeds=tuple(args.seeds or ()),
        task_ids=tuple(args.task_ids or ()),
        limit=args.limit,
    )
    evaluator = ExecutabilityEvaluator()
    started = time.time()
    rows = []
    for index, task in enumerate(tasks, 1):
        task_id = str(task["task_id"])
        candidate_html = resolve_candidate_html(candidate_root, task_id, filename=args.candidate_filename)
        screenshot_path = evidence_dir / f"{task_id}_default.png"
        if candidate_html.is_file():
            result = evaluator.evaluate(
                html_path=candidate_html,
                viewport=task.get("viewport") or {"width": 1200, "height": 900},
                screenshot_path=screenshot_path,
            )
        else:
            result = {
                "passed": False,
                "failed_checks": ["candidate_html_missing"],
                "console_errors": [],
                "page_errors": [],
                "remote_resource_references": [],
                "remote_requests": [],
                "runtime": {},
            }
        rows.append(_row(args, repo_root, task_id, candidate_html, screenshot_path, result))
        if index % 25 == 0 or index == len(tasks):
            _write_csv(out_dir / "executability_task_scores.partial.csv", rows)
            print(f"EXEC_PROGRESS {args.model} {args.baseline} {index}/{len(tasks)} elapsed={time.time() - started:.1f}s", flush=True)

    csv_path = out_dir / "executability_task_scores.csv"
    _write_csv(csv_path, rows)
    summary = {
        "model": args.model,
        "baseline": args.baseline,
        "candidate_filename": args.candidate_filename,
        "task_count": len(rows),
        "executability_passed": sum(1 for row in rows if row["exec_passed"]),
        "executability_failed": sum(1 for row in rows if not row["exec_passed"]),
        "failed_by_check": _failed_by_check(rows),
        "csv_path": _relpath(csv_path, repo_root),
        "elapsed_seconds": time.time() - started,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _row(args: argparse.Namespace, repo_root: Path, task_id: str, candidate_html: Path, screenshot_path: Path, result: dict[str, Any]) -> dict[str, Any]:
    runtime = result.get("runtime") or {}
    container = runtime.get("container") or {}
    return {
        "model": args.model,
        "baseline": args.baseline,
        "task_id": task_id,
        "exec_passed": bool(result.get("passed")),
        "failed_checks": ",".join(result.get("failed_checks") or []),
        "candidate_html": _relpath(candidate_html, repo_root),
        "screenshot_path": _relpath(screenshot_path, repo_root) if screenshot_path.is_file() else "",
        "console_errors": json.dumps(result.get("console_errors") or [], ensure_ascii=False),
        "page_errors": json.dumps(result.get("page_errors") or [], ensure_ascii=False),
        "remote_resource_references": json.dumps(result.get("remote_resource_references") or [], ensure_ascii=False),
        "remote_requests": json.dumps(result.get("remote_requests") or [], ensure_ascii=False),
        "chart_count": runtime.get("chart_count", ""),
        "canvas_count": runtime.get("canvas_count", ""),
        "svg_count": runtime.get("svg_count", ""),
        "container_visible": container.get("visible", ""),
        "container_width": container.get("width", ""),
        "container_height": container.get("height", ""),
    }


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = [
        "model",
        "baseline",
        "task_id",
        "exec_passed",
        "failed_checks",
        "candidate_html",
        "screenshot_path",
        "console_errors",
        "page_errors",
        "remote_resource_references",
        "remote_requests",
        "chart_count",
        "canvas_count",
        "svg_count",
        "container_visible",
        "container_width",
        "container_height",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _failed_by_check(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        if row["exec_passed"]:
            continue
        for check in str(row["failed_checks"]).split(","):
            if not check:
                continue
            counts[check] = counts.get(check, 0) + 1
    return counts


def _load_tasks(*, tasks_dir: Path, seeds: tuple[str, ...], task_ids: tuple[str, ...], limit: int | None) -> list[dict[str, Any]]:
    seed_filter = set(seeds)
    task_filter = set(task_ids)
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
            if limit is not None and len(records) >= limit:
                return records
    return records


def _resolve(repo_root: Path, raw_path: str | Path) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else repo_root / path


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)


if __name__ == "__main__":
    raise SystemExit(main())
