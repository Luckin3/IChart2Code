from pathlib import Path
import pytest

from chartbench_factory.trail.repair import BoundedRepair, RepairError


class FakeClient:
    def __init__(self, response): self.response = response; self.calls = 0; self.last_prompt = ""
    def complete_json_with_images(self, prompt, image_paths): self.calls += 1; self.last_prompt = prompt; return self.response


def test_repair_makes_exactly_one_call_and_writes_complete_html(tmp_path: Path):
    client = FakeClient({"html": "<!doctype html><html><body>fixed</body></html>"})
    repair = BoundedRepair(client=client, model_id="gpt-5.4-mini")
    output = tmp_path / "candidate.repaired.html"
    repair.run(initial_html="<html><body>x</body></html>", feedback={"refine_instruction": "fix"},
               output_path=output, images=[])
    assert client.calls == 1 and "fixed" in output.read_text(encoding="utf-8")
    assert "trail_bounded_repair_prompt_v1" in client.last_prompt


def test_repair_rejects_incomplete_document(tmp_path: Path):
    repair = BoundedRepair(client=FakeClient({"html": "<div>fragment</div>"}), model_id="gpt-5.4-mini")
    with pytest.raises(RepairError, match="incomplete_html"):
        repair.run(initial_html="<html></html>", feedback={}, output_path=tmp_path / "x.html", images=[])
