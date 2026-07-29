from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from chartbench_factory.evaluation.static_visual_judge import StaticVisualJudgeRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run an MLLM judge for a static visual correctness request.")
    parser.add_argument("--repo-root", default=Path.cwd())
    parser.add_argument("--config", required=True, help="OpenAI-compatible MLLM config JSON path.")
    parser.add_argument("--request", required=True, help="Path to a static visual judge request JSON.")
    parser.add_argument("--out", help="Optional judge result JSON path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root)
    config_path = Path(args.config)
    request_path = Path(args.request)
    output_path = Path(args.out) if args.out else None
    if not config_path.is_absolute():
        config_path = repo_root / config_path
    if not request_path.is_absolute():
        request_path = repo_root / request_path
    if output_path and not output_path.is_absolute():
        output_path = repo_root / output_path

    runner = StaticVisualJudgeRunner(repo_root=repo_root, config_path=config_path)
    result = runner.run_request(request_path, output_path=output_path)
    print(json.dumps({"score": result["score"], "summary": result["summary"], "output": result["judge_result_path"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
