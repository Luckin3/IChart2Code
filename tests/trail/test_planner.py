from pathlib import Path

from chartbench_factory.trail.planner import ChecklistPlanner


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses); self.calls = []
    def complete_json_with_images(self, prompt, image_paths):
        self.calls.append((prompt, image_paths)); return self.responses.pop(0)


def _valid():
    return {"schema_version": "trail_checklist_v1", "task_id": "t", "static_checks": [],
            "interaction_checks": [{"id": "internal_interaction_001", "kind": "single", "description": "hover",
            "trigger": "hover", "target": "bar", "effect": "tooltip", "expected": "visible"}]}


def test_planner_validates_and_attaches_reference(tmp_path: Path):
    image = tmp_path / "ref.png"; image.write_bytes(b"png")
    client = FakeClient([_valid()])
    planner = ChecklistPlanner(client=client, model_id="gpt-5.4-mini")
    result = planner.plan(task={"task_id": "t", "instruction": "chart", "reference_screenshot": str(image)},
                          data_summary={"rows": 2}, code_summary="html")
    assert result["interaction_checks"][0]["trigger"] == "hover"
    assert client.calls[0][1] == [image]
    assert "trail_checklist_prompt_v1" in client.calls[0][0]
    assert '"schema_version":"trail_checklist_v1"' in client.calls[0][0]
    assert '"static_checks"' in client.calls[0][0]
    assert '"interaction_checks"' in client.calls[0][0]
    assert '"kind":"single"' in client.calls[0][0]
    assert '"kind":"sequence"' in client.calls[0][0]
    assert "code summary" not in client.calls[0][0].lower()
    assert "independently of any candidate implementation" in client.calls[0][0]


def test_planner_does_not_retry_and_falls_back():
    client = FakeClient([{"bad": True}, {"bad": True}])
    planner = ChecklistPlanner(client=client, model_id="gpt-5.4-mini")
    result = planner.plan(task={"task_id": "t", "instruction": "Interaction requirements:\nHover a bar for tooltip."},
                          data_summary={}, code_summary="")
    assert len(client.calls) == 1
    assert result["interaction_checks"][0]["id"].startswith("fallback_interaction_")
