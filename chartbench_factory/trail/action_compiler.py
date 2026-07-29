from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .contracts import SUPPORTED_TRIGGERS


ACTION_VERSION = "trail_action_v1"


class ActionCompileError(ValueError):
    pass


def compile_interaction_check(check: Mapping[str, Any]) -> dict[str, Any]:
    if _has_locator(check):
        raise ActionCompileError("forbidden_locator_field")
    check_id = str(check.get("id") or "")
    if not check_id.strip():
        raise ActionCompileError("missing_id")
    if not check_id.startswith(("internal_interaction_", "fallback_interaction_")):
        raise ActionCompileError("invalid_interaction_check_id")
    kind = check.get("kind")
    if kind == "single":
        return {
            "schema_version": ACTION_VERSION,
            "check_id": check_id,
            "kind": "single",
            "action": _atomic(check),
        }
    if kind == "sequence":
        steps = check.get("steps")
        if not isinstance(steps, list) or len(steps) < 2:
            raise ActionCompileError("invalid_sequence")
        return {
            "schema_version": ACTION_VERSION,
            "check_id": check_id,
            "kind": "sequence",
            "actions": [_atomic(step) for step in steps],
            "expected": str(check.get("expected") or ""),
        }
    raise ActionCompileError("invalid_kind")


def _has_locator(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(str(key).lower() in {"selector", "coordinates", "seriesindex", "dataindex"} or _has_locator(child)
                   for key, child in value.items())
    if isinstance(value, list):
        return any(_has_locator(child) for child in value)
    return False


def _atomic(raw: Mapping[str, Any]) -> dict[str, str]:
    trigger = raw.get("trigger")
    if trigger not in SUPPORTED_TRIGGERS:
        raise ActionCompileError(f"unsupported_trigger: {trigger}")
    for field in ("target", "effect", "expected"):
        if not str(raw.get(field) or "").strip():
            raise ActionCompileError(f"missing_{field}")
    return deepcopy(
        {
            "trigger": str(trigger),
            "target": str(raw.get("target") or ""),
            "effect": str(raw.get("effect") or ""),
            "expected": str(raw.get("expected") or ""),
        }
    )
