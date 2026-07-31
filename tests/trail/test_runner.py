from __future__ import annotations

import json
from pathlib import Path

import pytest

from chartbench_factory.trail.agents import DeveloperAgent, InspectorAgent
from chartbench_factory.trail.runner import DualAgentTRAILRunner, _process_diagnostics


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.last_response_document = None

    def complete_json_with_images(self, prompt, image_paths):
        self.calls.append((prompt, image_paths))
        self.last_response_document = {"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeExecutability:
    def __init__(self, passes=None):
        self.passes = list(passes or [True] * 10)
        self.calls = []

    def evaluate(self, *, html_path, viewport, screenshot_path):
        self.calls.append(Path(html_path))
        screenshot_path = Path(screenshot_path)
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        screenshot_path.write_bytes(b"x" * 2048)
        passed = self.passes.pop(0)
        return {"passed": passed, "checks": {"html_loads": {"passed": passed}}, "failed_checks": [] if passed else ["html_loads"]}


class FakeRuntime:
    def __init__(self):
        self.calls = []

    def collect(self, *, task, candidate_path, output_dir, compiled_actions, candidate_sha256, stage):
        self.calls.append((stage, Path(candidate_path), compiled_actions))
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        image = output_dir / "interaction_after.png"
        image.write_bytes(b"png")
        return {
            "task_id": task["task_id"],
            "candidate_sha256": candidate_sha256,
            "stage": stage,
            "checks": [],
            "evidence_registry": {
                "interaction.internal_interaction_001.after": {
                    "evidence_id": "interaction.internal_interaction_001.after",
                    "status": "captured",
                    "task_id": task["task_id"],
                    "candidate_sha256": candidate_sha256,
                    "path": str(image),
                }
            },
        }


def _task(reference: Path):
    return {"task_id": "seed_0001_d01", "instruction": "Hover a bar for a tooltip.",
            "reference_screenshot": str(reference), "viewport": {"width": 800, "height": 600},
            "container": {"width": 800, "height": 600}, "data_files": []}


def _checklist():
    return {"schema_version": "trail_checklist_v1", "task_id": "seed_0001_d01", "static_checks": [],
            "interaction_checks": [{"id": "internal_interaction_001", "kind": "single", "description": "hover",
                "trigger": "hover", "target": "bar mark", "effect": "show_tooltip", "expected": "visible"}]}


def _feedback(actionable=True):
    if not actionable:
        return {"schema_version": "trail_feedback_v1", "ok": True, "summary": "ok", "issues": [], "refine_instruction": ""}
    return {"schema_version": "trail_feedback_v1", "ok": False, "summary": "missing", "issues": [{
        "id": "issue_001", "check_id": "internal_interaction_001", "severity": "high",
        "evidence_refs": ["interaction.internal_interaction_001.after"], "diagnosis": "missing",
        "fix": "bind tooltip", "confidence": "high"}], "refine_instruction": "fix tooltip"}


def _materialize(*, task, raw_html, output_path, repo_root):
    output_path = Path(output_path)
    output_path.write_text(raw_html, encoding="utf-8")
    return {"library_injections": [], "data_injection": {"file_count": 0}}


def test_dual_agent_runner_executes_at_most_one_repair_and_four_calls(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"},
        _checklist(),
        _feedback(True),
        {"html": "<!doctype html><html><body>repaired</body></html>"},
    ])
    runner = DualAgentTRAILRunner(
        repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize,
        executability=FakeExecutability(),
        runtime_evidence=FakeRuntime(),
        model_config_sanitized={"model": "gpt-5.4-mini", "temperature": 0.1},
    )
    summary = runner.run_task(task=_task(reference), output_dir=tmp_path / "out",
                              generation_prompt="generate chart", data_summary={"rows": 0})
    task_dir = tmp_path / "out" / "seed_0001_d01"
    assert len(client.calls) == 4
    assert all(path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} for path in client.calls[3][1])
    assert "generate chart" in client.calls[3][0]
    assert summary["architecture"] == "dual_agent"
    assert summary["agents"] == ["developer", "inspector"]
    assert summary["repair_iterations"] == 1
    assert '"public_data_summary": {"rows": 0}' in client.calls[2][0]
    assert '"check_observations"' in client.calls[2][0]
    assert summary["model_call_count"] == 4
    assert summary["selection"]["selected"] == "repaired"
    assert "repaired" in (task_dir / "candidate.html").read_text(encoding="utf-8")
    for name in ("task.public.json", "direct_prompt.txt", "model_config.sanitized.json",
                 "model_response.initial.json", "checklist.request.json", "checklist.response.json",
                 "checklist.validated.json", "initial_evidence.json", "inspector.request.json", "inspector.response.json",
                 "inspector_feedback.validated.json", "model_response.repaired.json", "candidate.repaired.html",
                 "final_evidence.json", "run_summary.json"):
        assert (task_dir / name).is_file(), name
    assert json.loads((task_dir / "run_summary.json").read_text(encoding="utf-8"))["model_call_count"] == 4
    assert json.loads((task_dir / "model_config.sanitized.json").read_text(encoding="utf-8"))["temperature"] == 0.1
    assert (task_dir / "candidate.initial.sha256").read_text(encoding="utf-8").strip() == summary["initial_candidate_sha256"]
    assert (task_dir / "candidate.sha256").read_text(encoding="utf-8").strip() == summary["candidate_sha256"]
    assert summary["prompt_sha256"]
    assert set(summary["prompt_hashes"]) == {"generation", "checklist", "diagnosis", "repair"}
    assert summary["elapsed_seconds"] >= 0
    assert summary["token_usage"] == {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60}
    assert summary["checklist_source"] == "model"
    assert summary["inspector_feedback_validated"] is True
    assert summary["process_diagnostics"]["checklist_validation_succeeded"] is True
    assert summary["process_diagnostics"]["compiled_checks"] == 1
    assert summary["process_diagnostics"]["inspector_issue_count"] == 1
    assert summary["process_diagnostics"]["validated_inspector_issue_count"] == 1
    assert summary["process_diagnostics"]["required_evidence_records"] > 0
    assert summary["process_diagnostics"]["available_evidence_records"] > 0


def test_dual_agent_runner_skips_repair_when_diagnosis_is_ok(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"},
        _checklist(),
        _feedback(False),
    ])
    runner = DualAgentTRAILRunner(repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize, executability=FakeExecutability(), runtime_evidence=FakeRuntime())
    summary = runner.run_task(task=_task(reference), output_dir=tmp_path / "out",
                              generation_prompt="generate", data_summary={})
    assert len(client.calls) == 3
    assert summary["repair_iterations"] == 0
    assert summary["selection"]["selected"] == "initial"
    assert set(summary["prompt_hashes"]) == {"generation", "checklist", "diagnosis"}
    assert not (tmp_path / "out" / "seed_0001_d01" / "candidate.repaired.html").exists()


def test_dual_agent_runner_records_non_gpt_model_id(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    model_id = "Qwen/Qwen3-VL-8B-Instruct"
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"},
        _checklist(),
        _feedback(False),
    ])
    runner = DualAgentTRAILRunner(
        repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id=model_id),
        inspector=InspectorAgent(client=client, model_id=model_id),
        materializer=_materialize,
        executability=FakeExecutability(),
        runtime_evidence=FakeRuntime(),
        model_config_sanitized={"model": model_id},
    )
    summary = runner.run_task(
        task=_task(reference),
        output_dir=tmp_path / "out",
        generation_prompt="generate",
        data_summary={},
    )
    assert summary["model_id"] == model_id
    assert summary["model_config_sanitized"]["model_id"] == model_id


def test_dual_agent_runner_keeps_initial_when_repair_output_is_invalid(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"}, _checklist(), _feedback(True),
        {"html": "<div>fragment</div>"},
    ])
    runner = DualAgentTRAILRunner(repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize, executability=FakeExecutability(), runtime_evidence=FakeRuntime())
    summary = runner.run_task(task=_task(reference), output_dir=tmp_path / "out",
                              generation_prompt="generate", data_summary={})
    assert summary["repair_iterations"] == 1
    assert summary["repair_status"] == "failed"
    assert summary["selection"]["selected"] == "initial"
    assert "initial" in (tmp_path / "out" / "seed_0001_d01" / "candidate.html").read_text(encoding="utf-8")


def test_runner_completes_exec_code_and_static_evidence_records(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    checklist = _checklist()
    checklist["static_checks"] = [{"id": "internal_static_001", "description": "uses data", "evidence_kind": "code"}]
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"}, checklist, _feedback(False),
    ])
    runner = DualAgentTRAILRunner(repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize, executability=FakeExecutability(), runtime_evidence=FakeRuntime())
    runner.run_task(task=_task(reference), output_dir=tmp_path / "out", generation_prompt="generate", data_summary={})
    task_dir = tmp_path / "out" / "seed_0001_d01"
    initial = json.loads((task_dir / "initial_evidence.json").read_text(encoding="utf-8"))
    registry = initial["evidence_registry"]
    expected_hash = initial["candidate_sha256"]
    for evidence_id in ("exec.initial", "render.initial.default", "code.initial.summary",
                        "static.internal_static_001.code"):
        assert registry[evidence_id]["candidate_sha256"] == expected_hash
        assert Path(registry[evidence_id]["path"]).is_file()


def test_runner_keeps_initial_when_repair_api_call_fails(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"}, _checklist(), _feedback(True),
        RuntimeError("provider unavailable"),
    ])
    runner = DualAgentTRAILRunner(repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize, executability=FakeExecutability(), runtime_evidence=FakeRuntime())
    summary = runner.run_task(task=_task(reference), output_dir=tmp_path / "out",
                              generation_prompt="generate", data_summary={})
    assert summary["repair_status"] == "failed"
    assert "provider unavailable" in summary["repair_error"]
    assert summary["selection"]["selected"] == "initial"


def test_runner_resolves_relative_public_reference_for_both_agents(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    task = _task(reference); task["reference_screenshot"] = "reference.png"
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"}, _checklist(), _feedback(False),
    ])
    runner = DualAgentTRAILRunner(repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize, executability=FakeExecutability(), runtime_evidence=FakeRuntime())
    runner.run_task(task=task, output_dir=tmp_path / "out", generation_prompt="generate", data_summary={})
    assert client.calls[0][1] == [reference]
    assert client.calls[1][1] == [reference]
    assert client.calls[2][1][0] == reference


def test_runner_rejects_private_task_fields_before_any_model_call(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    task = _task(reference); task["rubric"] = {"private": True}
    client = FakeClient([])
    runner = DualAgentTRAILRunner(repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize, executability=FakeExecutability(), runtime_evidence=FakeRuntime())
    with pytest.raises(Exception, match="forbidden_key"):
        runner.run_task(task=task, output_dir=tmp_path / "out", generation_prompt="generate", data_summary={})
    assert client.calls == []


def test_process_diagnostics_does_not_count_unexecuted_step_as_resolved():
    diagnostics = _process_diagnostics({"checks": [{"kind": "sequence", "steps": [
        {"status": "captured", "target_resolution": {"method": "echarts_aware"}},
        {"status": "unresolved", "target_resolution": {"method": "unresolved"}},
        {"status": "not_executed"},
    ]}]})
    assert diagnostics["planned_actions"] == 3
    assert diagnostics["resolved_actions"] == 1
    assert diagnostics["executed_actions"] == 1


def test_runner_uses_local_fallbacks_without_extra_model_calls(tmp_path: Path):
    reference = tmp_path / "reference.png"; reference.write_bytes(b"png")
    task = _task(reference)
    task["instruction"] = "Interaction requirements:\nHover a bar for a tooltip."
    client = FakeClient([
        {"html": "<!doctype html><html><body>initial</body></html>"}, {"bad": True}, {"bad": True},
    ])
    runner = DualAgentTRAILRunner(repo_root=tmp_path,
        developer=DeveloperAgent(client=client, model_id="gpt-5.4-mini"),
        inspector=InspectorAgent(client=client, model_id="gpt-5.4-mini"),
        materializer=_materialize, executability=FakeExecutability(), runtime_evidence=FakeRuntime())
    summary = runner.run_task(task=task, output_dir=tmp_path / "out", generation_prompt="generate", data_summary={})
    assert len(client.calls) == 3
    assert summary["checklist_source"] == "deterministic_fallback"
    assert summary["inspector_feedback_validated"] is False
    assert summary["repair_iterations"] == 0
