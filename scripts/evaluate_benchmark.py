from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartbench_factory.evaluation.benchmark_evaluator import BenchmarkEvaluator
from chartbench_factory.evaluation.gui_agentic_resolver import (
    LocalHttpGuiAgenticResolver,
    OpenAIComputerUseGuiAgenticResolver,
    OpenAIGuiAgenticResolver,
)

RUBRIC_METRICS = (
    "data_fidelity",
    "static_visual_correctness",
    "interaction_correctness",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate benchmark candidates for executability, data fidelity, and static visual judge requests."
    )
    parser.add_argument("--repo-root", default=Path.cwd())
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--rubrics", default="benchmark/rubrics")
    parser.add_argument("--candidates", required=True, help="Directory containing per-task candidate.html files.")
    parser.add_argument("--evidence-dir", default="artifacts/_tmp/evaluation_evidence")
    task_selection = parser.add_mutually_exclusive_group()
    task_selection.add_argument("--seed", action="append", dest="seeds", help="Limit evaluation to a seed id, e.g. seed_0100.")
    task_selection.add_argument("--task-manifest", help="Limit evaluation to the ordered task IDs in a JSON manifest.")
    parser.add_argument(
        "--gui-agent-config",
        help=(
            "GUI Agent config for the formal DOM -> ECharts/ZRender -> GUI "
            "Agent -> unresolved policy; minimal geometry is disabled."
        ),
    )
    parser.add_argument(
        "--gui-agent-provider",
        choices=["vision-json", "computer-use", "local-http"],
        default="vision-json",
        help="GUI Agentic resolver backend to use with --gui-agent-config.",
    )
    parser.add_argument("--out", help="Optional JSON output path.")
    parser.add_argument("--print-full", action="store_true", help="Print the full report even when --out is provided.")
    parser.add_argument(
        "--skip-auxiliary-metrics",
        action="store_true",
        help="Skip LPIPS/SSIM/OCR metrics when only rubric validation evidence is required.",
    )
    parser.add_argument(
        "--metrics",
        nargs="+",
        choices=RUBRIC_METRICS,
        default=list(RUBRIC_METRICS),
        help="Rubric metrics to run. Use --metrics interaction_correctness for canonical GUI calibration.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root)
    task_ids = None
    if args.task_manifest:
        manifest_path = Path(args.task_manifest)
        if not manifest_path.is_absolute():
            manifest_path = repo_root / manifest_path
        if manifest_path.suffix.lower() == ".jsonl":
            rows = [
                json.loads(line)
                for line in manifest_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            task_ids = list(
                dict.fromkeys(
                    str(row.get("task_id") or row.get("derived_task_id") or "")
                    for row in rows
                    if row.get("task_id") or row.get("derived_task_id")
                )
            )
        else:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("task_ids"):
                task_ids = manifest["task_ids"]
            elif "tasks" in manifest:
                task_ids = [task.get("task_id") or task["derived_task_id"] for task in manifest["tasks"]]
            else:
                raise ValueError(f"Task manifest has neither task_ids nor tasks: {manifest_path}")
    gui_agent_resolver = None
    if args.gui_agent_config:
        config_path = Path(args.gui_agent_config)
        if not config_path.is_absolute():
            config_path = repo_root / config_path
        if args.gui_agent_provider == "computer-use":
            gui_agent_resolver = OpenAIComputerUseGuiAgenticResolver(config_path=config_path)
        elif args.gui_agent_provider == "local-http":
            gui_agent_resolver = LocalHttpGuiAgenticResolver(config_path=config_path)
        else:
            gui_agent_resolver = OpenAIGuiAgenticResolver(config_path=config_path)
    evaluator = BenchmarkEvaluator(repo_root=repo_root, gui_agent_resolver=gui_agent_resolver)
    result = evaluator.evaluate(
        tasks_dir=repo_root / args.tasks,
        rubrics_dir=repo_root / args.rubrics,
        candidates_dir=repo_root / args.candidates,
        evidence_dir=repo_root / args.evidence_dir,
        seeds=args.seeds,
        task_ids=task_ids,
        include_auxiliary_metrics=not args.skip_auxiliary_metrics,
        metrics=args.metrics,
    )
    text = json.dumps(result, ensure_ascii=False, indent=2, default=_json_default)
    out_path = None
    if args.out:
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = repo_root / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    if args.out and not args.print_full:
        print(json.dumps({"summary": result["summary"], "output": str(out_path)}, ensure_ascii=False, indent=2, default=_json_default))
    else:
        print(text)
    return 0


def _json_default(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
