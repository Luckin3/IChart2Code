from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from chartbench_factory.evaluation.data_fidelity_judge import (
    DataFidelityJudgeRunner,
    build_data_fidelity_judge_prompt,
    score_data_fidelity_judge_result,
)


def test_data_fidelity_judge_prompt_uses_binary_verdict_protocol(tmp_path: Path) -> None:
    request_path = _write_request(tmp_path)
    request_payload = json.loads(request_path.read_text(encoding="utf-8"))

    prompt = build_data_fidelity_judge_prompt(request_payload)

    assert "[Role]" in prompt
    assert "[Task]" in prompt
    assert "[Judging Scope]" in prompt
    assert "[Official Data Summary]" in prompt
    assert "[Canonical Rendered Data Signature]" in prompt
    assert "[Candidate Rendered Data Signature]" in prompt
    assert "[Sanitized Candidate Code Summary]" in prompt
    assert "pass|fail" in prompt
    assert "Do not use benchmark-injected raw data as evidence" in prompt
    assert "If screenshots contradict rendered data signatures" in prompt
    assert "candidate_default_screenshot is the primary visual evidence" in prompt
    assert "Do not cite the canonical_reference_screenshot" in prompt
    assert "visible marks" in prompt
    assert "partial" not in prompt.lower()


def test_data_fidelity_judge_runner_scores_pass_fail_only(tmp_path: Path) -> None:
    request_path = _write_request(tmp_path)
    client = _FakeJudgeClient(
        {
            "task_id": "seed_9999_d01",
            "metric": "data_fidelity",
            "item_results": [
                {
                    "item_id": "data_visual_mapping",
                    "verdict": "pass",
                    "evidence": "Candidate bar order follows the canonical rendered data.",
                },
                {
                    "item_id": "data_no_fabrication",
                    "verdict": "partial",
                    "evidence": "This verdict should be invalid for data fidelity.",
                },
                {
                    "item_id": "data_aggregation",
                    "verdict": "fail",
                    "evidence": "Candidate adds a category absent from official data.",
                },
            ],
        }
    )

    result = DataFidelityJudgeRunner(repo_root=tmp_path, client=client).run_request(request_path)

    assert client.call_count == 1
    assert result["score"] == 1 / 3
    assert result["summary"] == {"pass": 1, "fail": 1, "invalid": 1}
    assert (tmp_path / result["judge_result_path"]).is_file()
    assert (tmp_path / result["judge_prompt_path"]).is_file()


def test_data_fidelity_judge_script_runs_from_repo_root() -> None:
    completed = subprocess.run(
        [sys.executable, "scripts/run_data_fidelity_judge.py", "--help"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0
    assert "No module named 'chartbench_factory'" not in completed.stderr


def _write_request(tmp_path: Path) -> Path:
    candidate = tmp_path / "candidate.png"
    reference = tmp_path / "reference.png"
    candidate.write_bytes(b"candidate")
    reference.write_bytes(b"reference")
    request_path = tmp_path / "seed_9999_d01.data_fidelity_judge_request.json"
    request_path.write_text(
        json.dumps(
            {
                "task_id": "seed_9999_d01",
                "metric": "data_fidelity",
                "instruction": "Create a chart from the provided data.",
                "official_data_summary": {
                    "files": [
                        {
                            "path": "table_01.csv",
                            "columns": ["Category", "Value"],
                            "row_count": 2,
                            "first_rows": [{"Category": "A", "Value": "10"}],
                            "last_rows": [{"Category": "B", "Value": "20"}],
                        }
                    ]
                },
                "canonical_rendered_data_signature": {
                    "labels": ["A", "B"],
                    "values": [10, 20],
                },
                "candidate_rendered_data_signature": {
                    "labels": ["A", "C"],
                    "values": [10, 30],
                },
                "sanitized_candidate_code_summary": {
                    "uses_chartbench_data": True,
                    "hardcoded_data_detected": True,
                    "suspicious_extra_labels": ["C"],
                },
                "evidence": {
                    "candidate_default_screenshot": str(candidate),
                    "canonical_reference_screenshot": str(reference),
                },
                "items": [
                    {
                        "item_id": "data_visual_mapping",
                        "item": "value",
                        "aspect": "mapping",
                        "expected": "Bars map official values.",
                    },
                    {
                        "item_id": "data_no_fabrication",
                        "item": "data",
                        "aspect": "fabrication",
                        "expected": "No extra categories are invented.",
                    },
                    {
                        "item_id": "data_aggregation",
                        "item": "data",
                        "aspect": "aggregation",
                        "expected": "Aggregation matches official data.",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return request_path


class _FakeJudgeClient:
    def __init__(self, response: dict):
        self.response = response
        self.call_count = 0
        self.image_paths: list[list[Path]] = []

    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict:
        self.call_count += 1
        self.prompt = prompt
        self.image_paths.append(image_paths)
        return self.response
