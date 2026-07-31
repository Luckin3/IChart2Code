from __future__ import annotations

import json
from pathlib import Path


def test_released_public_subset_is_complete() -> None:
    root = Path(__file__).resolve().parents[1]
    task_files = sorted((root / "benchmark/tasks").glob("seed_*.public.jsonl"))
    assert [path.name for path in task_files] == [
        f"seed_{number:04d}.public.jsonl" for number in range(1, 26)
    ]
    tasks = [
        json.loads(line)
        for path in task_files
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(tasks) == 85
    assert len({task["task_id"] for task in tasks}) == 85
    for task in tasks:
        assert "difficulty" not in task
        resources = [task["reference_screenshot"], *task.get("data_files", [])]
        assert all(str(resource).replace("\\", "/").startswith("benchmark/") for resource in resources)
        assert all((root / resource).is_file() for resource in resources)
