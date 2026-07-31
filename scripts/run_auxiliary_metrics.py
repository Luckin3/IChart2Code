from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartbench_factory.evaluation.auxiliary_batch import AuxiliaryBatchConfig
from chartbench_factory.evaluation.auxiliary_batch import run_auxiliary_batch


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run executability-gated auxiliary automatic metrics for benchmark candidates."
    )
    parser.add_argument("--repo-root", default=ROOT)
    parser.add_argument("--model", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidates", required=True, help="Directory containing per-task candidate.html files.")
    parser.add_argument("--out", required=True)
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--canonical", default="benchmark/canonical")
    parser.add_argument(
        "--reference-implementations",
        default="benchmark/reference_implementations",
        help="Evaluation-only canonical HTML root used for container SSIM.",
    )
    parser.add_argument("--candidate-filename", default="candidate.html")
    parser.add_argument("--seed", action="append", dest="seeds")
    parser.add_argument("--task-id", action="append", dest="task_ids")
    parser.add_argument("--limit", type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    summary = run_auxiliary_batch(
        AuxiliaryBatchConfig(
            repo_root=repo_root,
            tasks_dir=_resolve(repo_root, args.tasks),
            canonical_root=_resolve(repo_root, args.canonical),
            reference_implementations_root=_resolve(repo_root, args.reference_implementations),
            candidate_root=_resolve(repo_root, args.candidates),
            out_dir=_resolve(repo_root, args.out),
            model=args.model,
            baseline=args.baseline,
            task_ids=tuple(args.task_ids) if args.task_ids else None,
            seeds=tuple(args.seeds or ()),
            limit=args.limit,
            candidate_filename=args.candidate_filename,
        )
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _resolve(repo_root: Path, raw_path: str | Path) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else repo_root / path


if __name__ == "__main__":
    raise SystemExit(main())
