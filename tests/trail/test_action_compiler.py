import pytest

from chartbench_factory.trail.action_compiler import ActionCompileError, compile_interaction_check


def test_compiles_single_semantic_action_without_locator_details():
    result = compile_interaction_check(
        {
            "id": "internal_interaction_001",
            "kind": "single",
            "description": "Click a bar to pin it.",
            "trigger": "click",
            "target": "bar mark",
            "effect": "select_pin",
            "expected": "The bar remains selected.",
        }
    )
    assert result == {
        "schema_version": "trail_action_v1",
        "check_id": "internal_interaction_001",
        "kind": "single",
        "action": {
            "trigger": "click",
            "target": "bar mark",
            "effect": "select_pin",
            "expected": "The bar remains selected.",
        },
    }
    assert "selector" not in str(result)
    assert "dataIndex" not in str(result)


def test_compiles_sequence_in_order():
    result = compile_interaction_check(
        {
            "id": "internal_interaction_002",
            "kind": "sequence",
            "description": "Drill and return.",
            "steps": [
                {"trigger": "click", "target": "parent region", "effect": "drill_down", "expected": "Child opens."},
                {"trigger": "click", "target": "back control", "effect": "drill_up", "expected": "Root returns."},
            ],
            "expected": "Root is restored.",
        }
    )
    assert [step["effect"] for step in result["actions"]] == ["drill_down", "drill_up"]


def test_rejects_unsupported_trigger():
    with pytest.raises(ActionCompileError, match="unsupported_trigger"):
        compile_interaction_check(
            {
                "id": "internal_interaction_003",
                "kind": "single",
                "description": "Select an item.",
                "trigger": "select",
                "target": "bar mark",
                "effect": "select",
                "expected": "Selected.",
            }
        )


@pytest.mark.parametrize("field", ["id", "target", "effect", "expected"])
def test_rejects_missing_semantic_fields(field):
    check = {
        "id": "internal_interaction_003", "kind": "single", "description": "Select.",
        "trigger": "click", "target": "bar mark", "effect": "select", "expected": "Selected.",
    }
    check[field] = ""
    with pytest.raises(ActionCompileError, match=f"missing_{field}"):
        compile_interaction_check(check)


def test_rejects_locator_fields_and_wrong_check_id_type():
    check = {"id": "internal_static_001", "kind": "single", "trigger": "click", "target": "bar",
             "effect": "select", "expected": "selected", "selector": "#bad"}
    with pytest.raises(ActionCompileError):
        compile_interaction_check(check)
