from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def _run(*arguments: str) -> dict:
    completed = subprocess.run(
        [sys.executable, "-B", *arguments],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


@pytest.mark.parametrize(
    ("config_name", "expected_model"),
    [
        ("GPT-5.4-mini.config.example.json", "gpt-5.4-mini"),
        ("Qwen3-VL-8B-Instruct.config.example.json", "Qwen/Qwen3-VL-8B-Instruct"),
    ],
)
def test_trail_validate_only_selects_released_tasks_for_any_model(
    tmp_path: Path,
    config_name: str,
    expected_model: str,
):
    output_dir = tmp_path / "trail-output"
    result = _run(
        "scripts/run_trail.py",
        "--config",
        f"models/{config_name}",
        "--start-seed",
        "1",
        "--end-seed",
        "1",
        "--max-tasks",
        "1",
        "--output-dir",
        str(output_dir),
        "--validate-only",
    )
    assert result["status"] == "validated"
    assert result["task_count"] == 1
    assert result["model_config"]["model"] == expected_model
    assert not output_dir.exists()


@pytest.mark.parametrize(
    ("method", "prompt_directory"),
    [
        ("Direct", "direct"),
        ("CoT", "cot"),
        ("SCoT", "scot"),
        ("Self-Refine", "self_refine"),
    ],
)
def test_compared_method_validate_only_maps_prompts_without_api_calls(
    tmp_path: Path,
    method: str,
    prompt_directory: str,
):
    output_dir = tmp_path / f"{prompt_directory}-output"
    result = _run(
        "scripts/run_compared_method.py",
        "--method",
        method,
        "--model-config",
        "models/Qwen3-VL-8B-Instruct.config.example.json",
        "--seed",
        "1",
        "--limit",
        "1",
        "--out",
        str(output_dir),
        "--validate-only",
    )
    assert result["status"] == "validated"
    assert result["method"] == method
    assert result["model_id"] == "Qwen/Qwen3-VL-8B-Instruct"
    assert result["task_count"] == 1
    assert result["prompt_dir"].endswith(f"compared_methods/{prompt_directory}")
    assert not output_dir.exists()
