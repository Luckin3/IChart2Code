from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from chartbench_factory.evaluation.interaction_judge import (
    InteractionJudgeRunner,
    _build_action_local_batches,
    _merge_batch_responses,
    build_interaction_judge_prompt,
    score_interaction_judge_result,
)


def test_action_local_batches_limit_actions_and_repeat_global_items() -> None:
    payload = {
        "task_id": "seed_9999_d01",
        "actions": [{"action_id": f"a{i}"} for i in range(1, 4)],
        "items": [
            {"item_id": "i1", "action_id": "a1"},
            {"item_id": "i2", "action_id": "a2"},
            {"item_id": "i3", "action_id": "a3"},
            {"item_id": "global", "action_id": None},
        ],
    }

    batches = _build_action_local_batches(payload, max_actions=2)

    assert [len(batch["actions"]) for batch in batches] == [2, 1]
    assert [item["item_id"] for item in batches[0]["items"]] == ["i1", "i2", "global"]
    assert [item["item_id"] for item in batches[1]["items"]] == ["i3", "global"]


def test_merge_batch_responses_fails_repeated_global_item_if_any_batch_fails() -> None:
    payload = {
        "task_id": "seed_9999_d01",
        "items": [
            {"item_id": "i1", "action_id": "a1"},
            {"item_id": "global", "action_id": None},
        ],
    }

    merged = _merge_batch_responses(
        payload,
        [
            {"item_results": [{"item_id": "i1", "verdict": "pass", "evidence": "ok"}, {"item_id": "global", "verdict": "pass", "evidence": "stable"}]},
            {"item_results": [{"item_id": "global", "verdict": "fail", "evidence": "shifted"}]},
        ],
    )

    by_id = {item["item_id"]: item for item in merged["item_results"]}
    assert by_id["i1"]["verdict"] == "pass"
    assert by_id["global"]["verdict"] == "fail"
    assert "batch 2: shifted" in by_id["global"]["evidence"]


def test_interaction_judge_prompt_includes_actions_items_and_protocol_sections(tmp_path: Path) -> None:
    request_path = _write_interaction_request(tmp_path)
    request_payload = json.loads(request_path.read_text(encoding="utf-8"))

    prompt = build_interaction_judge_prompt(request_payload)

    assert "[Role]" in prompt
    assert "[Task]" in prompt
    assert "[Evidence Images]" in prompt
    assert "[Judging Scope]" in prompt
    assert "[Actions]" in prompt
    assert "[Rubric Items]" in prompt
    assert "[Output Requirements]" in prompt
    assert "interaction_hover_bar_show_tooltip" in prompt
    assert "interaction_action_001" in prompt
    assert "before/after screenshots" in prompt
    assert "Canonical Verification Evidence" in prompt
    assert "verified_on_canonical" in prompt
    assert "Ordinary candidate runtime state remains supporting evidence" in prompt
    assert "a later action's before image is not a continuation" in prompt


def test_interaction_judge_runner_calls_client_once_and_scores_result(tmp_path: Path) -> None:
    request_path = _write_interaction_request(tmp_path)
    client = _FakeJudgeClient(
        {
            "task_id": "seed_9999_d01",
            "metric": "interaction_correctness",
            "item_results": [
                {
                    "item_id": "interaction_hover_bar_show_tooltip",
                    "verdict": "pass",
                    "evidence": "The after screenshot shows a tooltip.",
                },
                {
                    "item_id": "interaction_hover_bar_highlight",
                    "verdict": "fail",
                    "evidence": "The tooltip appears but highlight is subtle.",
                },
                {
                    "item_id": "interaction_no_layout_shift",
                    "verdict": "fail",
                    "evidence": "The layout shifts after hover.",
                },
            ],
        }
    )

    result = InteractionJudgeRunner(repo_root=tmp_path, client=client).run_request(request_path)

    assert client.call_count == 1
    assert result["score"] == 1 / 3
    assert result["summary"] == {"pass": 1, "fail": 2, "invalid": 0}
    assert len(client.image_paths[0]) == 2
    assert (tmp_path / result["judge_result_path"]).is_file()
    assert (tmp_path / result["judge_prompt_path"]).is_file()


def test_interaction_judge_runner_replaces_only_request_suffix(tmp_path: Path) -> None:
    request_path = _write_interaction_request(tmp_path)
    request_path = request_path.rename(tmp_path / "seed_9999_d01.interaction_judge_request.json")
    client = _FakeJudgeClient(
        {
            "task_id": "seed_9999_d01",
            "metric": "interaction_correctness",
            "item_results": [{"item_id": "interaction_hover_bar_show_tooltip", "verdict": "pass"}],
        }
    )

    result = InteractionJudgeRunner(repo_root=tmp_path, client=client).run_request(request_path)

    assert result["judge_result_path"] == "seed_9999_d01.interaction_judge_result.json"
    assert result["judge_prompt_path"] == "seed_9999_d01.interaction_judge_prompt.txt"
    assert (tmp_path / "seed_9999_d01.interaction_judge_result.json").is_file()
    assert (tmp_path / "seed_9999_d01.interaction_judge_raw_response.json").is_file()
    assert (tmp_path / "seed_9999_d01.interaction_judge_raw_content.txt").is_file()


def test_score_interaction_judge_result_maps_verdicts_to_mean() -> None:
    scored = score_interaction_judge_result(
        {
            "item_results": [
                {"item_id": "a", "verdict": "pass"},
                {"item_id": "b", "verdict": "fail"},
                {"item_id": "c", "verdict": "fail"},
            ]
        }
    )

    assert scored["score"] == 1 / 3
    assert scored["summary"] == {"pass": 1, "fail": 2, "invalid": 0}


def test_interaction_judge_script_runs_from_repo_root() -> None:
    completed = subprocess.run(
        [sys.executable, "scripts/run_interaction_judge.py", "--help"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0
    assert "No module named 'chartbench_factory'" not in completed.stderr


def _write_interaction_request(tmp_path: Path) -> Path:
    before = tmp_path / "before.png"
    after = tmp_path / "after.png"
    before.write_bytes(b"before")
    after.write_bytes(b"after")
    request_path = tmp_path / "seed_9999_d01.interaction_judge_request.json"
    request_path.write_text(
        json.dumps(
            {
                "task_id": "seed_9999_d01",
                "metric": "interaction_correctness",
                "instruction": "Create an interactive bar chart.",
                "candidate_html": str(tmp_path / "candidate.html"),
                "actions": [
                    {
                        "action_id": "interaction_action_001",
                        "trigger": "hover",
                        "target": "bar_mark",
                        "status": "performed",
                        "target_resolution": {"method": "echarts_aware", "point": {"x": 100, "y": 100}},
                        "before_screenshot": str(before),
                        "after_screenshot": str(after),
                        "before_state": {"visible_text": "before"},
                        "after_state": {"visible_text": "after tooltip"},
                        "sanity": {"state_changed": True, "screenshot_changed": True},
                    }
                ],
                "items": [
                    {
                        "item_id": "interaction_hover_bar_show_tooltip",
                        "trigger": "hover",
                        "target": "bar_mark",
                        "effect": "show_tooltip",
                        "expected": "Hovering over a bar displays a tooltip.",
                        "action_id": "interaction_action_001",
                    },
                    {
                        "item_id": "interaction_hover_bar_highlight",
                        "trigger": "hover",
                        "target": "bar_mark",
                        "effect": "highlight",
                        "expected": "Hovering over a bar highlights it.",
                        "action_id": "interaction_action_001",
                    },
                    {
                        "item_id": "interaction_no_layout_shift",
                        "trigger": "hover",
                        "target": "bar_mark",
                        "effect": "stability",
                        "expected": "Hovering does not shift the layout.",
                        "action_id": "interaction_action_001",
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
        self.last_response_document = {"choices": [{"message": {"content": json.dumps(response)}}]}
        self.last_raw_content = json.dumps(response)

    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict:
        self.call_count += 1
        self.image_paths.append(image_paths)
        return self.response
