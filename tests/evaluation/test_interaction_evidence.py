import json
from pathlib import Path

from PIL import Image

from chartbench_factory.evaluation.interaction_evidence import (
    classify_capture_status,
    write_action_evidence,
    write_task_evidence_manifest,
)


def test_action_evidence_writes_hashes_and_debug_overlay(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate.html"
    candidate.write_text("<html>candidate</html>", encoding="utf-8")
    before = tmp_path / "before.png"
    after = tmp_path / "after.png"
    Image.new("RGB", (1200, 900), "white").save(before)
    Image.new("RGB", (1200, 900), "lightgrey").save(after)
    action = {
        "action_id": "interaction_action_001",
        "trigger": "click",
        "target": "legend_item",
        "effect": "filter",
        "expected": "Toggle one series.",
        "status": "performed",
        "target_resolution": {
            "method": "gui_agentic_showui",
            "point": {"x": 300, "y": 200},
            "raw_output": "[0.25, 0.222]",
        },
        "resolution_attempts": [],
        "action_trace": [{"type": "click", "x": 300, "y": 200}],
        "before_screenshot": "before.png",
        "after_screenshot": "after.png",
        "before_state": {"legend_selected": {"A": True}},
        "after_state": {"legend_selected": {"A": False}},
        "sanity": {"state_changed": True, "screenshot_changed": True},
        "remote_requests": [],
    }

    entry = write_action_evidence(
        repo_root=tmp_path,
        output_dir=tmp_path / "evidence",
        task_id="seed_9999_d01",
        action=action,
        candidate_html_path=candidate,
        viewport={"width": 1200, "height": 900},
    )

    assert entry["capture_status"] == "captured_with_observable_change"
    assert entry["record_sha256"]
    assert (tmp_path / entry["record_path"]).is_file()
    assert (tmp_path / entry["target_overlay"]).is_file()
    assert (tmp_path / entry["difference_crop"]).is_file()
    record = json.loads((tmp_path / entry["record_path"]).read_text(encoding="utf-8"))
    assert record["target_resolution"]["raw_output"] == "[0.25, 0.222]"
    assert record["files"]["before_screenshot"]["sha256"]
    assert record["files"]["difference_crop"]["sha256"]


def test_task_manifest_records_isolation_and_capture_statuses(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate.html"
    candidate.write_text("candidate", encoding="utf-8")
    path = write_task_evidence_manifest(
        repo_root=tmp_path,
        output_dir=tmp_path / "evidence",
        task_id="seed_9999_d01",
        candidate_html_path=candidate,
        viewport={"width": 1200, "height": 900},
        action_entries=[
            {"action_id": "a1", "capture_status": "captured_with_observable_change"},
            {"action_id": "a2", "capture_status": "target_unresolved"},
        ],
        browser_isolation="fresh_browser_context_per_action",
    )

    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["isolation"]["browser"] == "fresh_browser_context_per_action"
    assert manifest["isolation"]["network"] == "http_https_websocket_and_ftp_blocked"
    assert manifest["capture_status_counts"] == {
        "captured_with_observable_change": 1,
        "target_unresolved": 1,
    }


def test_capture_status_does_not_claim_interaction_correctness() -> None:
    assert classify_capture_status(
        {"status": "performed", "sanity": {"state_changed": False, "screenshot_changed": False}}
    ) == "captured_no_observable_change"
