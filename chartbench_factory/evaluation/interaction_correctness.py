from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from typing import Protocol

from chartbench_factory.seeds.derived_candidate_renderer import (
    _launch_browser,
    _resolve_browser_executable_path,
)

from .data_fidelity import flatten_rubric_leaves
from .executability import _remote_blocking_route, _safe_wait, _safe_wait_for_load_state
from .interaction_evidence import write_action_evidence, write_task_evidence_manifest


class _PlaywrightFactory(Protocol):
    def __call__(self): ...


class _GuiAgentResolver(Protocol):
    def resolve(self, **kwargs) -> dict[str, Any] | None: ...


class InteractionCorrectnessEvaluator:
    def __init__(
        self,
        *,
        repo_root: str | Path | None = None,
        playwright_factory: _PlaywrightFactory | None = None,
        browser_executable_path: str | Path | None = None,
        gui_agent_resolver: _GuiAgentResolver | None = None,
        gui_agent_mode: str | None = None,
    ) -> None:
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()
        self.playwright_factory = playwright_factory or _default_playwright_factory
        self.browser_executable_path = _resolve_browser_executable_path(browser_executable_path)
        self.gui_agent_resolver = gui_agent_resolver
        if gui_agent_mode is None:
            gui_agent_mode = (
                "replace_geometry" if gui_agent_resolver else "legacy_geometry"
            )
        if gui_agent_mode not in {
            "primary",
            "replace_geometry",
            "legacy_geometry",
        }:
            raise ValueError(
                "gui_agent_mode must be 'primary', 'replace_geometry', or "
                "'legacy_geometry'."
            )
        self.gui_agent_mode = gui_agent_mode

    def evaluate(
        self,
        *,
        task: dict[str, Any],
        rubric_task: dict[str, Any],
        candidate_html_path: str | Path,
        output_dir: str | Path,
    ) -> dict[str, Any]:
        task_id = str(task["task_id"])
        candidate_html_path = Path(candidate_html_path)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        leaves = flatten_rubric_leaves(_interaction_root(rubric_task))
        actions = _group_actions(leaves)
        action_evidence, evidence_manifest_path = self._collect_action_evidence(
            candidate_html_path=candidate_html_path,
            task=task,
            task_id=task_id,
            actions=actions,
            output_dir=output_dir,
        )

        action_id_by_key = {(action["trigger"], action["target"]): action["action_id"] for action in actions}
        items = []
        item_results: dict[str, dict[str, Any]] = {}
        for index, leaf in enumerate(leaves):
            item_id = str(leaf.get("id") or f"interaction_item_{index + 1:03d}")
            action_id = action_id_by_key.get((_clean_trigger(leaf.get("trigger")), _clean_target(leaf.get("target"))))
            items.append(
                {
                    "item_id": item_id,
                    "trigger": _clean_trigger(leaf.get("trigger")),
                    "target": _clean_target(leaf.get("target")),
                    "effect": leaf.get("effect"),
                    "expected": leaf.get("expected"),
                    "action_id": action_id,
                    "status": "needs_judge",
                }
            )
            item_results[item_id] = {
                "status": "needs_judge",
                "requires_judge": True,
                "action_id": action_id,
                "evidence": "Interaction correctness requires before/after screenshot and state judgment.",
            }

        request = {
            "task_id": task_id,
            "metric": "interaction_correctness",
            "instruction": task.get("instruction", ""),
            "candidate_html": str(candidate_html_path),
            "evidence": {
                "viewport": task.get("viewport"),
                "container": task.get("container"),
                "target_resolution_policy": self._target_resolution_policy(),
                "action_count": len(action_evidence),
                "interaction_evidence_manifest": (
                    _relpath(evidence_manifest_path, self.repo_root)
                    if evidence_manifest_path
                    else None
                ),
            },
            "actions": action_evidence,
            "items": items,
            "judge_output_schema": {
                "verdict": "pass|fail",
                "evidence": "Short explanation grounded in before/after screenshots, observed state, and the rubric item.",
            },
        }
        request_path = output_dir / f"{task_id}.interaction_judge_request.json"
        # Runtime resolver traces can contain native datetime values (e.g.,
        # UI-TARS request metadata).  Requests are persisted as evidence and
        # must remain serializable for the batch to continue.
        request_path.write_text(json.dumps(request, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")

        return {
            "status": "needs_judge" if leaves else "no_rubric_items",
            "score": None,
            "item_count": len(leaves),
            "action_count": len(actions),
            "judge_request_path": _relpath(request_path, self.repo_root),
            "evidence_manifest_path": (
                _relpath(evidence_manifest_path, self.repo_root)
                if evidence_manifest_path
                else None
            ),
            "item_results": item_results,
        }

    def _target_resolution_policy(self) -> str:
        if self.gui_agent_mode == "replace_geometry":
            return "dom_then_echarts_zrender_then_gui_agent_then_unresolved"
        if self.gui_agent_mode == "primary":
            return "gui_agent_then_dom_then_echarts_zrender_then_legacy_geometry"
        return "dom_then_echarts_zrender_then_legacy_geometry"

    def execute_semantic_action(
        self,
        *,
        page,
        task: dict[str, Any],
        check_id: str,
        action: dict[str, Any],
        candidate_html_path: str | Path,
        output_dir: str | Path,
        evidence_label: str | None = None,
    ) -> dict[str, Any]:
        """Execute one public semantic action without loading private rubric data."""
        action_record = {
            "action_id": evidence_label or check_id,
            "trigger": str(action["trigger"]),
            "target": str(action["target"]),
            "effect": str(action.get("effect") or ""),
            "expected": str(action.get("expected") or ""),
        }
        return self._perform_action_and_capture(
            page=page,
            task=task,
            task_id=str(task["task_id"]),
            action=action_record,
            candidate_html_path=Path(candidate_html_path),
            output_dir=Path(output_dir),
        )

    def _collect_action_evidence(
        self,
        *,
        candidate_html_path: Path,
        task: dict[str, Any],
        task_id: str,
        actions: list[dict[str, Any]],
        output_dir: Path,
    ) -> tuple[list[dict[str, Any]], Path | None]:
        if not actions:
            return [], None
        viewport = task.get("viewport") or {"width": 1200, "height": 900}
        evidence: list[dict[str, Any]] = []
        browser_isolation = "page_reload_per_action"
        try:
            with self.playwright_factory() as playwright:
                browser = _launch_browser(
                    playwright.chromium,
                    browser_executable_path=self.browser_executable_path,
                )
                for action in actions:
                    remote_requests: list[str] = []
                    page = None
                    closer = None
                    try:
                        page, closer, browser_isolation = _new_isolated_page(browser, viewport)
                        if hasattr(page, "route"):
                            page.route("**/*", _remote_blocking_route(remote_requests))
                        page.goto(candidate_html_path.resolve().as_uri(), wait_until="load", timeout=15000)
                        _safe_wait_for_load_state(page)
                        _safe_wait(page, 350)
                        action_result = self._perform_action_and_capture(
                            page=page,
                            task=task,
                            task_id=task_id,
                            action=action,
                            candidate_html_path=candidate_html_path,
                            output_dir=output_dir,
                        )
                    except Exception as exc:  # pragma: no cover - browser/runtime integration
                        action_result = _failed_action_evidence(action, exc)
                    finally:
                        if closer is not None:
                            try:
                                closer()
                            except Exception:
                                pass
                    action_result["remote_requests"] = remote_requests
                    evidence.append(action_result)
                browser.close()
        except Exception as exc:  # pragma: no cover - exercised by browser integration runs.
            evidence = [_failed_action_evidence(action, exc) for action in actions]

        action_entries: list[dict[str, Any]] = []
        for action_result in evidence:
            entry = write_action_evidence(
                repo_root=self.repo_root,
                output_dir=output_dir,
                task_id=task_id,
                action=action_result,
                candidate_html_path=candidate_html_path,
                viewport=viewport,
            )
            action_result["evidence_record_path"] = entry["record_path"]
            action_result["target_overlay"] = entry["target_overlay"]
            action_result["difference_crop"] = entry.get("difference_crop")
            action_result["capture_status"] = entry["capture_status"]
            action_entries.append(entry)
        manifest_path = write_task_evidence_manifest(
            repo_root=self.repo_root,
            output_dir=output_dir,
            task_id=task_id,
            candidate_html_path=candidate_html_path,
            viewport=viewport,
            action_entries=action_entries,
            browser_isolation=browser_isolation,
        )
        return evidence, manifest_path

    def _perform_action_and_capture(
        self,
        *,
        page,
        task: dict[str, Any],
        task_id: str,
        action: dict[str, Any],
        candidate_html_path: Path,
        output_dir: Path,
    ) -> dict[str, Any]:
        action_id = action["action_id"]
        before_path = output_dir / f"{task_id}_{action_id}_before.png"
        after_path = output_dir / f"{task_id}_{action_id}_after.png"
        reset_path = output_dir / f"{task_id}_{action_id}_reset.png"
        _install_interaction_probe(page)
        precondition_trace = _prepare_action_precondition(page, action)
        before_state = _snapshot_interaction_state(page)
        before_bytes = _screenshot(page, before_path)
        if (
            str(action.get("target") or "").lower() == "center_back_ring"
            and not any(item.get("precondition_satisfied") for item in precondition_trace)
        ):
            after_state = _snapshot_interaction_state(page)
            after_bytes = _screenshot(page, after_path)
            unresolved = {
                "method": "unresolved",
                "point": None,
                "confidence": 0.0,
                "reason": "Could not establish and verify a drilled hierarchy state before drill-up.",
                "fallback_order": [],
            }
            return {
                **action,
                "status": "unresolved",
                "error": unresolved["reason"],
                "target_point": None,
                "target_resolution": unresolved,
                "resolution_attempts": [unresolved],
                "action_trace": [],
                "precondition_trace": precondition_trace,
                "before_screenshot": _relpath(before_path, self.repo_root),
                "after_screenshot": _relpath(after_path, self.repo_root),
                "before_state": before_state,
                "after_state": after_state,
                "sanity": {
                    "state_changed": before_state != after_state,
                    "screenshot_changed": before_bytes != after_bytes,
                    "expected_effect_observed": None,
                    "retry_count": 0,
                },
            }
        target_resolution = self._resolve_target(
            page,
            action,
            task=task,
            before_screenshot_path=before_path,
            candidate_html_path=candidate_html_path,
        )
        if target_resolution["method"] == "unresolved":
            after_state = _snapshot_interaction_state(page)
            after_bytes = _screenshot(page, after_path)
            return {
                **action,
                "status": "unresolved",
                "error": target_resolution.get("reason"),
                "target_point": None,
                "target_resolution": target_resolution,
                "resolution_attempts": [target_resolution],
                "action_trace": [],
                "precondition_trace": precondition_trace,
                "before_screenshot": _relpath(before_path, self.repo_root),
                "after_screenshot": _relpath(after_path, self.repo_root),
                "before_state": before_state,
                "after_state": after_state,
                "sanity": {
                    "state_changed": before_state != after_state,
                    "screenshot_changed": before_bytes != after_bytes,
                    "retry_count": 0,
                },
            }
        target_point = target_resolution["point"]
        before_geometry = _attach_target_geometry(page, before_state, target_point)
        perform_error: str | None = None
        resolution_attempts = [target_resolution]
        action_trace: list[dict[str, Any]] = []
        sequence_evidence: list[dict[str, Any]] = []
        try:
            if _requires_repeated_click_sequence(action):
                previous_bytes = before_bytes
                for step_index in range(1, 4):
                    step_trace = _perform_action(
                        page,
                        action["trigger"],
                        target_point,
                        target_resolution.get("drag_path"),
                    )
                    action_trace.extend(
                        [{**item, "sequence_step": step_index} for item in step_trace]
                    )
                    _safe_wait(page, 260)
                    step_state = _snapshot_interaction_state(page)
                    step_path = output_dir / f"{task_id}_{action_id}_step_{step_index:03d}.png"
                    step_bytes = _screenshot(page, step_path)
                    sequence_evidence.append(
                        {
                            "step": step_index,
                            "screenshot": _relpath(step_path, self.repo_root),
                            "screenshot_changed_from_previous": step_bytes != previous_bytes,
                            "state": step_state,
                        }
                    )
                    previous_bytes = step_bytes
            else:
                action_trace = _perform_action(page, action["trigger"], target_point, target_resolution.get("drag_path"))
                _safe_wait(page, 450)
        except Exception as exc:  # pragma: no cover - depends on browser/runtime behavior.
            perform_error = str(exc)
        after_state = _snapshot_interaction_state(page)
        _attach_target_geometry(
            page,
            after_state,
            target_point,
            (before_geometry or {}).get("identity"),
        )
        pan_trace, after_state = _stabilize_time_window_pan(
            page, action, before_state, after_state
        )
        action_trace.extend(pan_trace)
        after_bytes = _screenshot(page, after_path)
        state_changed = before_state != after_state
        screenshot_changed = before_bytes != after_bytes
        action_attempts: list[dict[str, Any]] = []
        observation = _expected_effect_observation(
            {
                **action,
                "target_resolution": target_resolution,
                "sequence_evidence": sequence_evidence,
                "action_trace": action_trace,
            },
            before_state,
            after_state,
            screenshot_changed=screenshot_changed,
        )
        action_attempts.append(
            {
                "method": target_resolution["method"],
                "target_point": target_point,
                "trace": action_trace,
                "error": perform_error,
                "effect_observation": observation,
            }
        )
        alternative_points = list(target_resolution.get("alternative_points") or [])[:8]
        for candidate_rank, alternative_point in enumerate(alternative_points, start=2):
            if observation["observed"]:
                break
            retry_precondition = _reload_action_baseline(
                page,
                candidate_html_path=candidate_html_path,
                action=action,
            )
            if retry_precondition is None:
                break
            for item in retry_precondition:
                precondition_trace.append(
                    {
                        **item,
                        "resolution_attempt": len(resolution_attempts) + 1,
                    }
                )
            before_state = _snapshot_interaction_state(page)
            before_bytes = _screenshot(page, before_path)
            target_point = alternative_point
            before_geometry = _attach_target_geometry(page, before_state, target_point)
            alternative_resolution = {
                **target_resolution,
                "point": alternative_point,
                "alternative_points": [],
                "candidate_rank": candidate_rank,
                "reason": (
                    f"{target_resolution.get('reason') or ''} "
                    f"Tried deterministic candidate rank {candidate_rank}."
                ).strip(),
            }
            resolution_attempts.append(alternative_resolution)
            target_resolution = alternative_resolution
            try:
                action_trace = _perform_action(
                    page,
                    action["trigger"],
                    target_point,
                    target_resolution.get("drag_path"),
                )
                _safe_wait(page, 450)
                perform_error = None
            except Exception as exc:  # pragma: no cover - depends on browser/runtime behavior.
                perform_error = str(exc)
            after_state = _snapshot_interaction_state(page)
            _attach_target_geometry(
                page,
                after_state,
                target_point,
                (before_geometry or {}).get("identity"),
            )
            pan_trace, after_state = _stabilize_time_window_pan(
                page, action, before_state, after_state
            )
            action_trace.extend(pan_trace)
            after_bytes = _screenshot(page, after_path)
            state_changed = before_state != after_state
            screenshot_changed = before_bytes != after_bytes
            observation = _expected_effect_observation(
                {**action, "target_resolution": target_resolution, "action_trace": action_trace},
                before_state,
                after_state,
                screenshot_changed=screenshot_changed,
            )
            action_attempts.append(
                {
                    "method": target_resolution["method"],
                    "candidate_rank": candidate_rank,
                    "target_point": target_point,
                    "trace": action_trace,
                    "error": perform_error,
                    "effect_observation": observation,
                }
            )
        used_methods = {str(target_resolution["method"])}
        while not observation["observed"] and len(used_methods) < 4:
            retry_precondition = _reload_action_baseline(
                page,
                candidate_html_path=candidate_html_path,
                action=action,
            )
            if retry_precondition is None:
                break
            for item in retry_precondition:
                precondition_trace.append(
                    {
                        **item,
                        "resolution_attempt": len(resolution_attempts) + 1,
                    }
                )
            before_state = _snapshot_interaction_state(page)
            before_bytes = _screenshot(page, before_path)
            retry_resolution = self._resolve_target(
                page,
                action,
                task=task,
                before_screenshot_path=before_path,
                candidate_html_path=candidate_html_path,
                skip_methods=used_methods,
            )
            retry_method = str(retry_resolution.get("method") or "unresolved")
            if retry_method == "unresolved" or retry_method in used_methods:
                break
            target_resolution = retry_resolution
            resolution_attempts.append(target_resolution)
            used_methods.add(retry_method)
            target_point = target_resolution["point"]
            before_geometry = _attach_target_geometry(page, before_state, target_point)
            try:
                action_trace = _perform_action(
                    page,
                    action["trigger"],
                    target_point,
                    target_resolution.get("drag_path"),
                )
                _safe_wait(page, 450)
                perform_error = None
            except Exception as exc:  # pragma: no cover - depends on browser/runtime behavior.
                perform_error = str(exc)
            after_state = _snapshot_interaction_state(page)
            _attach_target_geometry(
                page,
                after_state,
                target_point,
                (before_geometry or {}).get("identity"),
            )
            pan_trace, after_state = _stabilize_time_window_pan(
                page, action, before_state, after_state
            )
            action_trace.extend(pan_trace)
            after_bytes = _screenshot(page, after_path)
            state_changed = before_state != after_state
            screenshot_changed = before_bytes != after_bytes
            observation = _expected_effect_observation(
                {**action, "target_resolution": target_resolution, "action_trace": action_trace},
                before_state,
                after_state,
                screenshot_changed=screenshot_changed,
            )
            action_attempts.append(
                {
                    "method": retry_method,
                    "target_point": target_point,
                    "trace": action_trace,
                    "error": perform_error,
                    "effect_observation": observation,
                }
            )
            retry_alternative_points = list(
                retry_resolution.get("alternative_points") or []
            )[:8]
            for candidate_rank, alternative_point in enumerate(
                retry_alternative_points, start=2
            ):
                if observation["observed"]:
                    break
                retry_precondition = _reload_action_baseline(
                    page,
                    candidate_html_path=candidate_html_path,
                    action=action,
                )
                if retry_precondition is None:
                    break
                for item in retry_precondition:
                    precondition_trace.append(
                        {
                            **item,
                            "resolution_attempt": len(resolution_attempts) + 1,
                        }
                    )
                before_state = _snapshot_interaction_state(page)
                before_bytes = _screenshot(page, before_path)
                alternative_resolution = {
                    **retry_resolution,
                    "point": alternative_point,
                    "alternative_points": [],
                    "candidate_rank": candidate_rank,
                    "reason": (
                        f"{retry_resolution.get('reason') or ''} "
                        f"Tried deterministic candidate rank {candidate_rank}."
                    ).strip(),
                }
                resolution_attempts.append(alternative_resolution)
                target_resolution = alternative_resolution
                target_point = alternative_point
                before_geometry = _attach_target_geometry(page, before_state, target_point)
                try:
                    action_trace = _perform_action(
                        page,
                        action["trigger"],
                        target_point,
                        target_resolution.get("drag_path"),
                    )
                    _safe_wait(page, 450)
                    perform_error = None
                except Exception as exc:  # pragma: no cover - browser/runtime behavior.
                    perform_error = str(exc)
                after_state = _snapshot_interaction_state(page)
                _attach_target_geometry(
                    page,
                    after_state,
                    target_point,
                    (before_geometry or {}).get("identity"),
                )
                pan_trace, after_state = _stabilize_time_window_pan(
                    page, action, before_state, after_state
                )
                action_trace.extend(pan_trace)
                after_bytes = _screenshot(page, after_path)
                state_changed = before_state != after_state
                screenshot_changed = before_bytes != after_bytes
                observation = _expected_effect_observation(
                    {**action, "target_resolution": target_resolution, "action_trace": action_trace},
                    before_state,
                    after_state,
                    screenshot_changed=screenshot_changed,
                )
                action_attempts.append(
                    {
                        "method": retry_method,
                        "candidate_rank": candidate_rank,
                        "target_point": target_point,
                        "trace": action_trace,
                        "error": perform_error,
                        "effect_observation": observation,
                    }
                )
        reset_state = None
        reset_screenshot = None
        reset_changed_from_after = None
        reset_restored_to_before = None
        if action["trigger"] == "hover":
            try:
                page.mouse.move(8, 8)
                _safe_wait(page, 350)
                reset_state = _snapshot_interaction_state(page)
                reset_bytes = _screenshot(page, reset_path)
                reset_screenshot = _relpath(reset_path, self.repo_root)
                reset_changed_from_after = reset_state != after_state or reset_bytes != after_bytes
                reset_restored_to_before = reset_state == before_state or reset_bytes == before_bytes
            except Exception:
                reset_state = None
        return {
            **action,
            "status": "performed" if perform_error is None else "failed",
            "error": perform_error,
            "target_point": target_point,
            "target_resolution": target_resolution,
            "resolution_attempts": resolution_attempts,
            "action_trace": action_trace,
            "action_attempts": action_attempts,
            "sequence_evidence": sequence_evidence,
            "precondition_trace": precondition_trace,
            "before_screenshot": _relpath(before_path, self.repo_root),
            "after_screenshot": _relpath(after_path, self.repo_root),
            "reset_screenshot": reset_screenshot,
            "before_state": before_state,
            "after_state": after_state,
            "reset_state": reset_state,
            "sanity": {
                "state_changed": state_changed,
                "screenshot_changed": screenshot_changed,
                "expected_effect_observed": observation["observed"],
                "expected_effect_signals": observation["signals"],
                "expected_effect_details": observation.get("details") or {},
                "reset_changed_from_after": reset_changed_from_after,
                "reset_restored_to_before": reset_restored_to_before,
                "retry_count": max(0, len(resolution_attempts) - 1),
            },
        }

    def _resolve_target(
        self,
        page,
        action: dict[str, Any],
        *,
        task: dict[str, Any],
        before_screenshot_path: Path,
        candidate_html_path: Path,
        skip_methods: set[str] | None = None,
    ) -> dict[str, Any]:
        skip_methods = skip_methods or set()
        fallback_order: list[dict[str, str]] = []
        normalized_target = str(action.get("target") or "").lower()
        normalized_effect = str(action.get("effect") or "").lower()
        is_time_window_pan_target = normalized_target in {"time_window_body", "time_window"} and any(
            token in normalized_effect
            for token in ("range_pan", "time_window_position_change")
        )

        def attempt_gui_agent() -> dict[str, Any] | None:
            gui_was_skipped = any(
                method.startswith("gui_agentic") for method in skip_methods
            )
            if gui_was_skipped:
                fallback_order.append(
                    {
                        "method": "gui_agentic",
                        "status": "skipped",
                        "reason": "Skipped after no observable effect.",
                    }
                )
                return None
            gui = self._resolve_gui_agent_target(
                page=page,
                action=action,
                task=task,
                before_screenshot_path=before_screenshot_path,
                candidate_html_path=candidate_html_path,
            )
            if gui:
                method = str(gui.get("method") or "gui_agentic")
                fallback_order.append({"method": method, "status": "success"})
                return _resolution(method, gui, fallback_order)
            fallback_order.append(
                {
                    "method": "gui_agentic",
                    "status": "failed",
                    "reason": "GUI agent did not return an executable target.",
                }
            )
            return None

        # Primary mode is retained only for controlled GUI-only diagnostics.
        # Formal evaluation defaults to replace_geometry whenever a GUI Agent
        # is configured: DOM and ECharts/ZRender retain priority.
        if self.gui_agent_resolver and self.gui_agent_mode == "primary":
            gui_resolution = attempt_gui_agent()
            if gui_resolution:
                return gui_resolution

        if is_time_window_pan_target:
            fallback_order.append(
                {
                    "method": "dom_aware",
                    "status": "skipped",
                    "reason": "Time-window pan must target the selected body, not either resize handle.",
                }
            )
        elif "dom_aware" in skip_methods:
            fallback_order.append({"method": "dom_aware", "status": "skipped", "reason": "Skipped after no observable effect."})
        elif not (
            _target_is_dom_suitable(action["target"])
            or _page_has_svg_chart_marks(page)
        ):
            fallback_order.append(
                {
                    "method": "dom_aware",
                    "status": "skipped",
                    "reason": "Target is rendered inside the chart, not as a DOM control.",
                }
            )
        else:
            dom = _resolve_dom_target(page, action["target"])
            if dom:
                fallback_order.append({"method": "dom_aware", "status": "success"})
                return _resolution("dom_aware", dom, fallback_order)
            fallback_order.append({"method": "dom_aware", "status": "failed", "reason": "No matching DOM target."})

        # ECharts timeline controls are concrete canvas/SVG component controls,
        # not DOM buttons.  Keep ordinary rubric button targets strict while
        # allowing the component-aware resolver to identify timeline play.
        chart_native_button_target = normalized_target in {
            "timeline_play_button",
            "timeline_play_pause_button",
        }
        strict_dom_control_target = "button" in normalized_target and not chart_native_button_target
        if strict_dom_control_target:
            if self.gui_agent_resolver and self.gui_agent_mode == "replace_geometry":
                gui_resolution = attempt_gui_agent()
                if gui_resolution:
                    return gui_resolution
            fallback_order.extend(
                [
                    {
                        "method": "echarts_aware",
                        "status": "skipped",
                        "reason": "Explicit button targets require a concrete DOM/SVG or GUI-agent control.",
                    },
                    {
                        "method": "minimal_geometry",
                        "status": "skipped",
                        "reason": "Geometry fallback cannot establish button identity.",
                    },
                ]
            )
            return {
                "method": "unresolved",
                "point": None,
                "confidence": 0.0,
                "reason": "No concrete button control matched the requested target.",
                "fallback_order": fallback_order,
            }

        if "echarts_aware" in skip_methods:
            fallback_order.append({"method": "echarts_aware", "status": "skipped", "reason": "Skipped after no observable effect."})
        else:
            echarts = None
            if normalized_target in {
                "treemap_parent",
                "hierarchy_parent",
                "treemap_node",
            } and "drill" in str(action.get("effect") or "").lower():
                echarts = _resolve_hierarchy_action_target(page)
            if not echarts and is_time_window_pan_target:
                if _has_native_range_input(page):
                    echarts = _resolve_native_time_window_body_target(page)
                if not echarts:
                    echarts = _resolve_time_window_body_target(page)
                if not echarts:
                    echarts = _resolve_time_window_body_from_handles(page)
            if not echarts:
                echarts = _resolve_echarts_target(page, action["target"])
            if echarts:
                fallback_order.append({"method": "echarts_aware", "status": "success"})
                return _resolution("echarts_aware", echarts, fallback_order)
            fallback_order.append({"method": "echarts_aware", "status": "failed", "reason": "No matching ECharts target."})

        if self.gui_agent_mode == "replace_geometry":
            if self.gui_agent_resolver:
                gui_resolution = attempt_gui_agent()
                if gui_resolution:
                    return gui_resolution
            else:
                fallback_order.append(
                    {
                        "method": "gui_agentic",
                        "status": "unavailable",
                        "reason": "Formal resolver policy requires a configured GUI Agent after deterministic resolution fails.",
                    }
                )
            fallback_order.append(
                {
                    "method": "minimal_geometry",
                    "status": "skipped",
                    "reason": "GUI Agent replaces low-confidence geometry in this run.",
                }
            )
            return {
                "method": "unresolved",
                "point": None,
                "confidence": 0.0,
                "reason": "DOM/ECharts resolution failed and no validated GUI Agent target was available; geometry is disabled by the formal policy.",
                "fallback_order": fallback_order,
            }

        strict_navigation_target = str(action.get("target") or "").lower() in {
            "native_back",
            "path_label",
            "breadcrumb",
            "center_back_ring",
        }
        strict_chart_control_target = chart_native_button_target
        if strict_navigation_target:
            fallback_order.append(
                {
                    "method": "minimal_geometry",
                    "status": "skipped",
                    "reason": "Navigation targets require an explicit enabled DOM or chart control.",
                }
            )
        elif strict_chart_control_target:
            fallback_order.append(
                {
                    "method": "minimal_geometry",
                    "status": "skipped",
                    "reason": "Timeline play targets require a concrete ECharts component control.",
                }
            )
        elif "minimal_geometry" in skip_methods:
            fallback_order.append({"method": "minimal_geometry", "status": "skipped", "reason": "Skipped after no observable effect."})
        else:
            geometry = _resolve_geometry_target(page, action["target"])
            if geometry:
                fallback_order.append({"method": "minimal_geometry", "status": "success"})
                return _resolution("minimal_geometry", geometry, fallback_order)
            fallback_order.append({"method": "minimal_geometry", "status": "failed", "reason": "No minimal geometry fallback matched."})

        return {
            "method": "unresolved",
            "point": None,
            "confidence": 0.0,
            "reason": "GUI-agentic, DOM-aware, ECharts/ZRender-aware, and minimal geometry resolvers did not produce a target.",
            "fallback_order": fallback_order,
        }

    def _resolve_gui_agent_target(
        self,
        *,
        page,
        action: dict[str, Any],
        task: dict[str, Any],
        before_screenshot_path: Path,
        candidate_html_path: Path,
    ) -> dict[str, Any] | None:
        if not self.gui_agent_resolver:
            return None
        try:
            candidate = self.gui_agent_resolver.resolve(
                task=task,
                action=action,
                before_screenshot_path=before_screenshot_path,
                candidate_html_path=candidate_html_path,
            )
            candidate = _normalize_resolver_candidate(candidate)
            if not candidate:
                return None
            return _normalize_resolver_candidate(
                _snap_gui_candidate_to_semantic_target(page, action, candidate)
            )
        except Exception:
            return None


def _default_playwright_factory():
    from playwright.sync_api import sync_playwright

    return sync_playwright()


def _new_isolated_page(browser, viewport: dict[str, Any]):
    if hasattr(browser, "new_context"):
        context = browser.new_context(viewport=viewport)
        return context.new_page(), context.close, "fresh_browser_context_per_action"
    page = browser.new_page(viewport=viewport)
    closer = page.close if hasattr(page, "close") else (lambda: None)
    return page, closer, "fresh_page_per_action"


def _failed_action_evidence(action: dict[str, Any], exc: Exception) -> dict[str, Any]:
    return {
        **action,
        "status": "failed",
        "error": str(exc),
        "target_point": None,
        "target_resolution": {
            "method": "unresolved",
            "point": None,
            "confidence": 0.0,
            "reason": str(exc),
            "fallback_order": [],
        },
        "resolution_attempts": [],
        "action_trace": [],
        "before_screenshot": None,
        "after_screenshot": None,
        "reset_screenshot": None,
        "before_state": {},
        "after_state": {},
        "reset_state": None,
        "remote_requests": [],
        "sanity": {
            "state_changed": False,
            "screenshot_changed": False,
            "retry_count": 0,
        },
    }


def _interaction_root(rubric_task: dict[str, Any]) -> dict[str, Any] | None:
    tree = rubric_task.get("rubric_tree", rubric_task)
    return tree.get("interaction_correctness") if isinstance(tree, dict) else None


def _group_actions(leaves: list[dict[str, Any]]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    action_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for leaf in leaves:
        trigger = _clean_trigger(leaf.get("trigger"))
        target = _clean_target(leaf.get("target"))
        if not trigger or trigger == "interaction":
            continue
        key = (trigger, target)
        effect = str(leaf.get("effect") or "").strip()
        expected = str(leaf.get("expected") or "").strip()
        if key in action_by_key:
            existing = action_by_key[key]
            if effect and effect not in existing["effects"]:
                existing["effects"].append(effect)
            if expected and expected not in existing["expected_effects"]:
                existing["expected_effects"].append(expected)
            continue
        action = {
            "action_id": f"interaction_action_{len(actions) + 1:03d}",
            "trigger": trigger,
            "target": target,
            "effects": [effect] if effect else [],
            "expected_effects": [expected] if expected else [],
        }
        action_by_key[key] = action
        actions.append(action)
    for action in actions:
        action["effect"] = "; ".join(action.pop("effects"))
        action["expected"] = " ".join(action.pop("expected_effects"))
    return actions


def _clean_trigger(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "_")


def _clean_target(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "_")


def _target_is_dom_suitable(target: str) -> bool:
    target = target.lower()
    if target in {"color_scale_segment", "visual_scale_segment"}:
        return True
    chart_internal_tokens = {
        "bar",
        "mark",
        "segment",
        "point",
        "dot",
        "bubble",
        "line",
        "area",
        "radar",
        "slice",
        "donut",
        "pie",
        "region",
        "tile",
        "node",
        "link",
        "ribbon",
        "cell",
        "heatmap",
        "treemap",
        "sunburst",
        "funnel",
        "chord",
    }
    dom_tokens = {
        "legend",
        "button",
        "back",
        "home",
        "navigation",
        "nav",
        "selector",
        "dropdown",
        "slider",
        "handle",
        "visual_map",
        "visualmap",
        "datazoom",
        "input",
        "tab",
        "control",
        "path",
        "breadcrumb",
        "seat",
        "cabin",
        "time",
        "window",
    }
    tokens = set(target.replace("-", "_").split("_"))
    if tokens & chart_internal_tokens and not tokens & dom_tokens:
        return False
    return bool(tokens & dom_tokens)


def _page_has_svg_chart_marks(page) -> bool:
    """Return true only for a concrete SVG-mark boolean from the browser.

    Unknown candidate HTML may use D3, Vega, Plotly SVG, or handwritten SVG
    rather than ECharts canvas rendering.  In that case chart-internal targets
    must be offered to the DOM resolver instead of being forced directly into
    the ECharts/geometry branches.
    """
    try:
        value = page.evaluate(
            """
() => {
  // INTERACTION_SVG_MARK_DETECTOR
  return Boolean(document.querySelector(
    'svg path,svg rect,svg circle,svg ellipse,svg polygon,svg polyline,svg line'
  ));
}
"""
        )
        return value is True
    except Exception:
        return False


def _snapshot_interaction_state(page) -> dict[str, Any]:
    try:
        return page.evaluate(_INTERACTION_STATE_SCRIPT)
    except Exception:
        return {}


def _resolve_dom_target(page, target: str) -> dict[str, Any] | None:
    try:
        return _normalize_resolver_candidate(page.evaluate(_dom_target_script(target)))
    except Exception:
        return None


def _resolve_echarts_target(page, target: str) -> dict[str, Any] | None:
    try:
        return _normalize_resolver_candidate(page.evaluate(_echarts_target_script(target)))
    except Exception:
        return None


def _resolve_geometry_target(page, target: str) -> dict[str, Any] | None:
    try:
        return _normalize_resolver_candidate(page.evaluate(_geometry_target_script(target)))
    except Exception:
        return None


def _resolution(method: str, candidate: dict[str, Any], fallback_order: list[dict[str, str]]) -> dict[str, Any]:
    point = _finite_point(candidate.get("point") or {"x": candidate.get("x"), "y": candidate.get("y")})
    if point is None:
        return {
            "method": "unresolved",
            "point": None,
            "confidence": 0.0,
            "reason": f"{method} returned a non-finite target coordinate.",
            "fallback_order": [
                *fallback_order,
                {
                    "method": method,
                    "status": "rejected",
                    "reason": "Target coordinate contained NaN or Infinity.",
                },
            ],
        }
    result = {
        "method": method,
        "point": point,
        "confidence": candidate.get("confidence"),
        "reason": candidate.get("reason"),
        "fallback_order": fallback_order,
    }
    drag_path = _finite_point_list(candidate.get("drag_path"))
    if len(drag_path) >= 2:
        result["drag_path"] = drag_path
    if candidate.get("alternative_points"):
        result["alternative_points"] = _finite_point_list(candidate["alternative_points"])
    for key in (
        "raw_output",
        "agent",
        "backend",
        "model",
        "latency_s",
        "semantic_role_hint",
        "resolved_label",
        "target_identity",
    ):
        if candidate.get(key) is not None:
            result[key] = candidate[key]
    return result


def _normalize_resolver_candidate(candidate: Any) -> dict[str, Any] | None:
    if not isinstance(candidate, dict):
        return None
    point = _finite_point(candidate.get("point") or {"x": candidate.get("x"), "y": candidate.get("y")})
    if point is None:
        return None
    normalized = {**candidate, "point": point}
    drag_path = _finite_point_list(candidate.get("drag_path"))
    if len(drag_path) >= 2:
        normalized["drag_path"] = drag_path
    else:
        normalized.pop("drag_path", None)
    if candidate.get("alternative_points") is not None:
        normalized["alternative_points"] = _finite_point_list(candidate.get("alternative_points"))
    return normalized


def _finite_point(value: Any) -> dict[str, float | int] | None:
    if not isinstance(value, dict):
        return None
    try:
        x = float(value["x"])
        y = float(value["y"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return {"x": _round_point(x), "y": _round_point(y)}


def _finite_point_list(value: Any) -> list[dict[str, float | int]]:
    if not isinstance(value, list):
        return []
    return [point for item in value if (point := _finite_point(item)) is not None]


def _snap_gui_candidate_to_semantic_target(
    page, action: dict[str, Any], candidate: dict[str, Any]
) -> dict[str, Any]:
    """Snap an approximate GUI point to a nearby semantically matching ECharts hit region.

    The GUI model remains the grounding source.  This bounded local search only
    prevents an approximate coordinate from landing on an overlapping edge,
    raw point, axis label, or neighboring legend swatch.
    """
    point = candidate.get("point") or {}
    if point.get("x") is None or point.get("y") is None:
        return candidate
    target = str(action.get("target") or "").lower()
    semantic_targets = (
        "line", "boxplot", "box_item", "node", "link", "legend",
        "color_scale", "visual_scale", "map_region", "bar_item",
    )
    if not any(token in target for token in semantic_targets):
        return candidate
    try:
        snapped = page.evaluate(
            r"""
([target, pagePoint]) => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  const offsets = [
    [0,0],[-4,0],[4,0],[0,-4],[0,4],[-8,0],[8,0],[0,-8],[0,8],
    [-12,-12],[12,-12],[-12,12],[12,12],[-20,0],[20,0],[0,-20],[0,20],
    [-32,0],[32,0],[0,-32],[0,32]
  ];
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart || !chart.getZr) continue;
    const rect = el.getBoundingClientRect();
    const handler = chart.getZr() && chart.getZr().handler;
    if (!handler || typeof handler.findHover !== 'function') continue;
    for (const [dx, dy] of offsets) {
      const localX = Number(pagePoint.x) + dx - rect.x;
      const localY = Number(pagePoint.y) + dy - rect.y;
      if (localX < 0 || localY < 0 || localX >= rect.width || localY >= rect.height) continue;
      let hovered = null;
      try { hovered = handler.findHover(localX, localY); } catch (error) {}
      let current = hovered && hovered.target;
      const metadata = [];
      for (let depth = 0; current && depth < 12; depth += 1, current = current.parent) {
        for (const item of [current.eventData, current.__ecData, current.__ecComponentInfo]) {
          if (item && typeof item === 'object') metadata.push(item);
        }
      }
      if (!metadata.length) continue;
      if (!metadata.some((item) => roleMatches(target, item))) continue;
      const best = metadata.find((item) => roleMatches(target, item)) || {};
      return {
        point: {x: Number(pagePoint.x) + dx, y: Number(pagePoint.y) + dy},
        seriesType: String(best.seriesType || best.componentSubType || ''),
        componentType: String(best.componentType || best.mainType || ''),
        dataType: String(best.dataType || ''),
        name: String(best.name || '')
      };
    }
  }
  return null;

  function roleMatches(target, item) {
    const seriesType = String(item.seriesType || item.componentSubType || '').toLowerCase();
    const componentType = String(item.componentType || item.mainType || '').toLowerCase();
    const dataType = String(item.dataType || item.data_type || '').toLowerCase();
    const seriesName = String(item.seriesName || item.name || '').toLowerCase();
    if (target.includes('legend')) return ['legend','visualmap','visual_map','graphic'].includes(componentType);
    if (target.includes('color_scale') || target.includes('visual_scale')) return ['visualmap','visual_map'].includes(componentType);
    if (target.includes('boxplot') || target.includes('box_item')) {
      return seriesType === 'boxplot' || (seriesType === 'custom' && /box|quartile|iqr/.test(seriesName));
    }
    if (target.includes('line')) return seriesType === 'line';
    if (target.includes('node') && !target.includes('node_or_link')) return dataType === 'node' || (seriesType === 'graph' && !['edge','link'].includes(dataType));
    if (target.includes('link')) return ['edge','link'].includes(dataType);
    if (target.includes('map_region')) return seriesType === 'map';
    if (target.includes('bar_item')) return seriesType === 'bar';
    return true;
  }
}
""",
            [target, point],
        )
    except Exception:
        snapped = None
    if not isinstance(snapped, dict) or not isinstance(snapped.get("point"), dict):
        return candidate
    old_point = {"x": float(point["x"]), "y": float(point["y"])}
    new_point = snapped["point"]
    dx = float(new_point["x"]) - old_point["x"]
    dy = float(new_point["y"]) - old_point["y"]
    result = {
        **candidate,
        "point": {"x": _round_point(new_point["x"]), "y": _round_point(new_point["y"])},
        "gui_original_point": {"x": _round_point(old_point["x"]), "y": _round_point(old_point["y"])},
        "semantic_snap": {
            key: snapped.get(key)
            for key in ("seriesType", "componentType", "dataType", "name")
            if snapped.get(key)
        },
        "target_identity": f"gui_snapped_{target}",
        "reason": f"{candidate.get('reason') or ''} Snapped locally to a semantically matching ECharts hit region.".strip(),
    }
    drag_path = candidate.get("drag_path") or []
    if drag_path:
        result["drag_path"] = [
            {"x": _round_point(float(item["x"]) + dx), "y": _round_point(float(item["y"]) + dy)}
            for item in drag_path
            if isinstance(item, dict) and item.get("x") is not None and item.get("y") is not None
        ]
    return result


def _round_point(value: Any) -> float | int:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Coordinate must be finite.")
    rounded = round(number, 3)
    return int(rounded) if rounded.is_integer() else rounded


def _snapshot_target_geometry(
    page,
    point: dict[str, Any],
    identity: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Capture the concrete ECharts mark identity and centroid near a pointer."""
    if point.get("x") is None or point.get("y") is None:
        return None
    try:
        value = page.evaluate(
            r"""
([pagePoint, wanted]) => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart || !chart.getZr) continue;
    const rect = el.getBoundingClientRect();
    const zr = chart.getZr();
    const list = zr && zr.storage && zr.storage.getDisplayList ? zr.storage.getDisplayList(true) : [];
    let selected = null;
    let meta = null;
    if (wanted && wanted.seriesIndex != null && wanted.dataIndex != null) {
      for (const display of list) {
        const found = metadata(display).find((item) =>
          Number(item.seriesIndex) === Number(wanted.seriesIndex) &&
          Number(item.dataIndex) === Number(wanted.dataIndex)
        );
        if (found) { selected = display; meta = found; break; }
      }
    } else {
      const handler = zr && zr.handler;
      let hovered = null;
      try { hovered = handler && handler.findHover(Number(pagePoint.x) - rect.x, Number(pagePoint.y) - rect.y); } catch (error) {}
      let current = hovered && hovered.target;
      for (let depth = 0; current && depth < 12; depth += 1, current = current.parent) {
        const items = metadata(current);
        if (items.length) { selected = current; meta = items[0]; break; }
      }
    }
    if (!selected || !meta) continue;
    let box = null;
    try { box = selected.getBoundingRect && selected.getBoundingRect(); } catch (error) {}
    if (!box) continue;
    let center = [Number(box.x) + Number(box.width) / 2, Number(box.y) + Number(box.height) / 2];
    try {
      if (selected.transformCoordToGlobal) center = selected.transformCoordToGlobal(center[0], center[1]);
    } catch (error) {}
    return {
      identity: {
        seriesIndex: meta.seriesIndex,
        dataIndex: meta.dataIndex,
        dataType: String(meta.dataType || ''),
        seriesType: String(meta.seriesType || meta.componentSubType || ''),
        name: String(meta.name || '')
      },
      centroid: {x: rect.x + Number(center[0]), y: rect.y + Number(center[1])},
      bounds: {x: rect.x + Number(box.x), y: rect.y + Number(box.y), width: Number(box.width), height: Number(box.height)}
    };
  }
  return null;

  function metadata(display) {
    const result = [];
    let current = display;
    for (let depth = 0; current && depth < 12; depth += 1, current = current.parent) {
      for (const item of [current.eventData, current.__ecData, current.__ecComponentInfo]) {
        if (item && typeof item === 'object' && item.seriesIndex != null && item.dataIndex != null) result.push(item);
      }
    }
    return result;
  }
}
""",
            [point, identity],
        )
        return value if isinstance(value, dict) else None
    except Exception:
        return None


def _attach_target_geometry(
    page,
    state: dict[str, Any],
    point: dict[str, Any],
    identity: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    geometry = _snapshot_target_geometry(page, point, identity)
    if geometry:
        state["target_geometry"] = geometry
    return geometry


def _reload_action_baseline(
    page,
    *,
    candidate_html_path: Path,
    action: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Restore an isolated baseline before trying a different resolver.

    A wrong click can itself mutate chart state.  Trying the next coordinate on
    that mutated page makes resolver comparisons order-dependent, especially
    for legend toggles and drill-down/back interactions.  Reloading the local
    candidate and replaying only the declared precondition gives every target
    method the same starting state.
    """
    try:
        page.goto(candidate_html_path.resolve().as_uri(), wait_until="load", timeout=15000)
        _safe_wait_for_load_state(page)
        _safe_wait(page, 350)
        _install_interaction_probe(page)
        return _prepare_action_precondition(page, action)
    except Exception:
        return None


def _install_interaction_probe(page) -> None:
    """Install passive ECharts event capture used only for target validation."""
    try:
        page.evaluate(
            """
() => {
  // INTERACTION_EVENT_PROBE_INSTALLER
  window.__chartbenchInteractionProbe = {lastEvent: null, events: []};
  if (!window.echarts || !window.echarts.getInstanceByDom) return;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart || chart.__chartbenchProbeInstalled) continue;
    chart.__chartbenchProbeInstalled = true;
    const capture = (eventType) => (params) => {
      const data = params && params.data && typeof params.data === 'object' ? params.data : {};
      const batch = Array.isArray(params && params.batch) ? params.batch : [];
      const captured = {
        eventType,
        componentType: String(params && params.componentType || ''),
        seriesType: String(params && params.seriesType || ''),
        seriesName: String(params && params.seriesName || ''),
        dataType: String(params && params.dataType || ''),
        name: String(params && params.name || data.name || ''),
        source: String(data.source || ''),
        target: String(data.target || ''),
        value: params && params.value != null ? params.value : data.value,
        selected: params && params.selected && typeof params.selected === 'object' ? params.selected : null,
        intervals: Array.isArray(params && params.intervals) ? params.intervals : [],
        batchCount: batch.length,
        batchHasSelection: batch.some((item) =>
          Boolean(item && (
            (Array.isArray(item.selected) && item.selected.length) ||
            (Array.isArray(item.areas) && item.areas.length) ||
            (Array.isArray(item.intervals) && item.intervals.length)
          ))
        )
      };
      window.__chartbenchInteractionProbe.lastEvent = captured;
      window.__chartbenchInteractionProbe.events.push(captured);
      if (window.__chartbenchInteractionProbe.events.length > 16) {
        window.__chartbenchInteractionProbe.events.shift();
      }
    };
    try { chart.on('mouseover', capture('mouseover')); } catch (error) {}
    try { chart.on('click', capture('click')); } catch (error) {}
    try { chart.on('legendselectchanged', capture('legendselectchanged')); } catch (error) {}
    try { chart.on('axisareaselected', capture('axisareaselected')); } catch (error) {}
    try { chart.on('brushselected', capture('brushselected')); } catch (error) {}
    try { chart.on('datazoom', capture('datazoom')); } catch (error) {}
    try { chart.on('timelinechanged', capture('timelinechanged')); } catch (error) {}
    try { chart.on('timelineplaychanged', capture('timelineplaychanged')); } catch (error) {}
    try { chart.on('georoam', capture('georoam')); } catch (error) {}
    try { chart.on('graphroam', capture('graphroam')); } catch (error) {}
  }
}
"""
        )
    except Exception:
        return None


def _expected_effect_observation(
    action: dict[str, Any],
    before_state: dict[str, Any],
    after_state: dict[str, Any],
    *,
    screenshot_changed: bool,
) -> dict[str, Any]:
    """Identify effect-relevant runtime signals without assigning a score.

    This gate is deliberately weaker than the MLLM judge: it only decides
    whether another resolver candidate should be attempted.  It prevents an
    unrelated DOM focus or tooltip from prematurely accepting a coordinate for
    stateful actions such as legend toggles, data zoom, or drill navigation.
    """
    effect_text = f"{action.get('effect') or ''} {action.get('expected') or ''}".lower()
    trigger = str(action.get("trigger") or "").lower()
    target = str(action.get("target") or "").lower()
    signals: list[str] = []
    details: dict[str, Any] = {}

    if before_state != after_state:
        signals.append("runtime_state_changed")
    if screenshot_changed:
        signals.append("screenshot_changed")

    before_overlay = str(before_state.get("overlay_text") or "")
    after_overlay = str(after_state.get("overlay_text") or "")
    before_visible = str(before_state.get("visible_text") or "")
    after_visible = str(after_state.get("visible_text") or "")
    text_changed = before_overlay != after_overlay or before_visible != after_visible
    if text_changed:
        signals.append("visible_or_overlay_text_changed")

    legend_changed = (before_state.get("legend_selected") or {}) != (
        after_state.get("legend_selected") or {}
    )
    if legend_changed:
        signals.append("legend_selection_changed")

    datazoom_changed = _datazoom_window_changed(before_state, after_state)
    if datazoom_changed:
        signals.append("datazoom_window_changed")
    before_zooms = (before_state or {}).get("data_zoom") or []
    after_zooms = (after_state or {}).get("data_zoom") or []
    if before_zooms and after_zooms:
        try:
            before_start = float(before_zooms[0].get("start"))
            before_end = float(before_zooms[0].get("end"))
            after_start = float(after_zooms[0].get("start"))
            after_end = float(after_zooms[0].get("end"))
            before_width = before_end - before_start
            after_width = after_end - after_start
            details["datazoom"] = {
                "before_start_percent": before_start,
                "before_end_percent": before_end,
                "after_start_percent": after_start,
                "after_end_percent": after_end,
                "before_width_percent": before_width,
                "after_width_percent": after_width,
                "width_delta_percent": after_width - before_width,
                "width_stable": abs(after_width - before_width) <= 1e-4,
                "position_changed": (
                    abs(after_start - before_start) > 1e-4
                    or abs(after_end - before_end) > 1e-4
                ),
            }
        except (TypeError, ValueError):
            pass

    controls_changed = (before_state.get("controls") or {}) != (
        after_state.get("controls") or {}
    )
    if controls_changed:
        signals.append("control_state_changed")

    chart_options_changed = (
        before_state.get("chart_options") or before_state.get("options") or []
    ) != (
        after_state.get("chart_options") or after_state.get("options") or []
    )
    if chart_options_changed:
        signals.append("chart_options_changed")

    timeline_changed = (before_state.get("timelines") or []) != (
        after_state.get("timelines") or []
    )
    if timeline_changed:
        signals.append("timeline_state_changed")
    visual_map_changed = (before_state.get("visual_map_selections") or []) != (
        after_state.get("visual_map_selections") or []
    )
    if visual_map_changed:
        signals.append("visual_map_selection_changed")
    view_state_changed = (before_state.get("view_states") or []) != (
        after_state.get("view_states") or []
    )
    if view_state_changed:
        signals.append("chart_view_state_changed")

    hierarchy_root_changed = (before_state.get("hierarchy_roots") or []) != (
        after_state.get("hierarchy_roots") or []
    )
    if hierarchy_root_changed:
        signals.append("hierarchy_root_changed")
    graphic_text_changed = (before_state.get("graphic_text") or []) != (
        after_state.get("graphic_text") or []
    )
    if graphic_text_changed:
        signals.append("graphic_text_changed")
    before_geometry = before_state.get("target_geometry") or {}
    after_geometry = after_state.get("target_geometry") or {}
    geometry_displacement = None
    try:
        before_centroid = before_geometry.get("centroid") or {}
        after_centroid = after_geometry.get("centroid") or {}
        dx = float(after_centroid["x"]) - float(before_centroid["x"])
        dy = float(after_centroid["y"]) - float(before_centroid["y"])
        geometry_displacement = (dx * dx + dy * dy) ** 0.5
        details["target_geometry"] = {
            "before_centroid": before_centroid,
            "after_centroid": after_centroid,
            "displacement_px": geometry_displacement,
            "identity": before_geometry.get("identity") or after_geometry.get("identity"),
        }
        if geometry_displacement >= 3.0:
            signals.append("target_geometry_changed")
    except (KeyError, TypeError, ValueError):
        geometry_displacement = None

    before_navigation_ready = bool(before_state.get("navigation_ready"))
    after_navigation_ready = bool(after_state.get("navigation_ready"))
    navigation_state_changed = before_navigation_ready != after_navigation_ready
    if navigation_state_changed:
        signals.append("navigation_control_state_changed")

    is_zoom = any(
        token in effect_text or token in target
        for token in ("datazoom", "data zoom", "range_pan", "range pan", "range_resize", "zoom", "time_window")
    )
    is_time_window_pan = target == "time_window_body" or any(
        token in effect_text for token in ("range_pan", "range pan", "window_position")
    )
    is_time_window_resize = not is_time_window_pan and any(
        token in effect_text for token in ("range_resize", "range resize", "window_size")
    )
    is_timeline_play = "timeline_play" in target or "timeline play" in effect_text
    is_year_selector = any(token in target for token in ("year_selector", "year_button", "timeline_item", "timeline_slider"))
    is_visual_map_control = any(token in target for token in ("visual_map_handle", "visual_map_window", "visualmap_handle"))
    is_color_scale_segment = any(token in target for token in ("color_scale_segment", "visual_scale_segment"))
    is_wheel_roam = trigger in {"wheel", "mousewheel"} and any(
        token in target for token in ("map_canvas", "graph_canvas", "globe_canvas", "chart_canvas", "cabin_map")
    )
    effect_codes = str(action.get("effect") or "").lower()
    is_legend_toggle = (
        "legend_toggle" in effect_codes
        or "legend toggle" in effect_codes
        or (
            "legend" in target
            and trigger == "click"
            and any(token in effect_codes for token in ("toggle_visibility", "hide", "show", "toggle", "visibility", "deselect"))
        )
    )
    is_legend_cycle = any(
        token in effect_text for token in ("tristate", "three states", "three-state")
    )
    is_filter_or_selection = any(
        token in effect_codes for token in ("filter", "select", "selection", "toggle")
    )
    is_brush_selection = trigger == "drag" and any(
        token in target for token in ("axis", "brush", "plot_area", "parallel")
    )
    is_drilldown = any(token in effect_text for token in ("drilldown", "drill down"))
    is_drillup = any(
        token in effect_text
        for token in ("drillup", "drill up", "return to root", "return from", "navigate back")
    )
    is_navigation = is_drilldown or is_drillup
    # Hierarchical descriptions commonly say "zoom into branch" even though
    # the required semantic transition is rootToNode drill navigation, not a
    # dataZoom/roam operation.  Navigation therefore owns these actions.
    is_zoom = is_zoom and not is_navigation
    is_tooltip = "tooltip" in effect_text
    is_highlight = any(token in effect_text for token in ("highlight", "emphasis"))
    is_reposition = any(token in effect_text for token in ("reposition", "move the node", "dragging a node"))
    trace_moves = [
        item
        for item in (action.get("action_trace") or [])
        if item.get("type") == "move"
        and item.get("x") is not None
        and item.get("y") is not None
    ]
    trace_displacement = None
    if len(trace_moves) >= 2:
        dx = float(trace_moves[-1]["x"]) - float(trace_moves[0]["x"])
        dy = float(trace_moves[-1]["y"]) - float(trace_moves[0]["y"])
        trace_displacement = (dx * dx + dy * dy) ** 0.5
        details["drag_trace"] = {
            "start": {"x": trace_moves[0]["x"], "y": trace_moves[0]["y"]},
            "end": {"x": trace_moves[-1]["x"], "y": trace_moves[-1]["y"]},
            "displacement_px": trace_displacement,
        }
    interaction_events = list(after_state.get("interaction_events") or [])
    interaction_event = after_state.get("interaction_event") or {}
    if interaction_event and interaction_event not in interaction_events:
        interaction_events.append(interaction_event)
    semantic_event = next(
        (
            event
            for event in reversed(interaction_events)
            if str(event.get("dataType") or "")
            or str(event.get("source") or "")
            or str(event.get("target") or "")
            or str(event.get("seriesType") or "")
            or str(event.get("name") or "")
        ),
        interaction_event,
    )
    event_data_type = str(semantic_event.get("dataType") or "").lower()
    event_series_type = str(semantic_event.get("seriesType") or "").lower()
    event_source = str(semantic_event.get("source") or "")
    event_target = str(semantic_event.get("target") or "")
    selection_event_observed = any(
        str(event.get("eventType") or "").lower()
        in {"axisareaselected", "brushselected"}
        and (
            bool(event.get("intervals") or [])
            or bool(event.get("batchHasSelection"))
            or int(event.get("batchCount") or 0) > 0
        )
        for event in interaction_events
    )
    legend_event_observed = any(
        str(event.get("eventType") or "").lower() == "legendselectchanged"
        and isinstance(event.get("selected"), dict)
        for event in interaction_events
    )
    timeline_event_observed = any(
        str(event.get("eventType") or "").lower()
        in {"timelinechanged", "timelineplaychanged"}
        for event in interaction_events
    )
    roam_event_observed = any(
        str(event.get("eventType") or "").lower() in {"georoam", "graphroam"}
        for event in interaction_events
    )
    mark_event_observed = any(
        str(event.get("eventType") or "").lower() in {"mouseover", "click"}
        and (
            bool(str(event.get("seriesType") or ""))
            or bool(str(event.get("dataType") or ""))
            or bool(str(event.get("name") or ""))
        )
        for event in interaction_events
    )
    if selection_event_observed:
        signals.append("runtime_selection_event")
    if legend_event_observed:
        signals.append("runtime_legend_selection_event")
    if timeline_event_observed:
        signals.append("runtime_timeline_event")
    if roam_event_observed:
        signals.append("runtime_roam_event")
    if mark_event_observed:
        signals.append("runtime_mark_event")
    wants_link_role = (
        "node_or_link" not in target
        and any(token in target for token in ("link", "ribbon", "edge"))
    )
    wants_node_role = "node_or_link" not in target and "node" in target
    wants_boxplot_role = "boxplot" in target or "box_item" in target
    resolution = action.get("target_resolution") or {}
    resolution_role = str(resolution.get("semantic_role_hint") or "").lower()
    resolution_identity = str(resolution.get("target_identity") or "").lower()
    resolution_reason = str(resolution.get("reason") or "").lower()
    semantic_role_known = bool(event_data_type or event_source or event_target)
    semantic_role_matches = True
    if wants_link_role and semantic_role_known:
        semantic_role_matches = event_data_type in {"edge", "link"} or bool(
            event_source and event_target
        )
    elif wants_node_role and semantic_role_known:
        semantic_role_matches = event_data_type not in {"edge", "link"} and not (
            event_source and event_target
        )
    if semantic_role_known:
        signals.append(
            "semantic_target_role_matched"
            if semantic_role_matches
            else "semantic_target_role_mismatched"
        )
    semantic_series_matches = True
    if wants_boxplot_role and event_series_type:
        semantic_series_matches = event_series_type in {"boxplot", "custom"}
        signals.append(
            "semantic_series_role_matched"
            if semantic_series_matches
            else "semantic_series_role_mismatched"
        )

    semantic_target_identity_matches = True
    if "legend" in target:
        semantic_target_identity_matches = (
            not resolution
            or
            resolution_role == "legend_item"
            or "legend" in resolution_identity
            or "legend" in resolution_reason
            or legend_event_observed
        )
    elif is_year_selector:
        semantic_target_identity_matches = (
            resolution_role in {"year_selector", "timeline_item", "timeline_slider"}
            or "year_selector" in resolution_identity
            or timeline_event_observed
        )
    elif is_color_scale_segment:
        semantic_target_identity_matches = (
            resolution_role == "color_scale_segment"
            or "color_scale_segment" in resolution_identity
        )
    elif any(token in target for token in ("chord_ribbon", "ribbon")):
        semantic_target_identity_matches = (
            resolution_role in {"chord_ribbon", "link"}
            or bool(event_source and event_target)
            or event_data_type in {"edge", "link"}
        )
    elif "region_arc" in target:
        semantic_target_identity_matches = resolution_role == "region_arc"

    if semantic_target_identity_matches:
        signals.append("semantic_target_identity_matched")
    else:
        signals.append("semantic_target_identity_mismatched")

    if event_series_type:
        expected_series_types: set[str] | None = None
        if any(token in target for token in ("bar_item", "bar_segment", "stacked_bar")):
            expected_series_types = {"bar", "custom"}
        elif any(token in target for token in ("box_item", "boxplot_item")):
            expected_series_types = {"boxplot", "custom"}
        elif "map_region" in target:
            expected_series_types = {"map"}
        elif any(token in target for token in ("area_segment", "series_area")):
            expected_series_types = {"line", "custom"}
        if expected_series_types is not None and event_series_type not in expected_series_types:
            semantic_series_matches = False
            signals.append("semantic_series_role_mismatched")

    zoom_details = details.get("datazoom") or {}
    if is_reposition:
        observed = (
            geometry_displacement is not None and geometry_displacement >= 6.0
        ) or (
            semantic_role_matches
            and mark_event_observed
            and screenshot_changed
            and trace_displacement is not None
            and trace_displacement >= 12.0
        )
    elif is_legend_cycle:
        sequence = list(action.get("sequence_evidence") or [])
        sequence_selections = [
            (item.get("state") or {}).get("legend_selected") or {}
            for item in sequence
        ]
        before_selection = before_state.get("legend_selected") or {}
        screenshot_transitions = sum(
            bool(item.get("screenshot_changed_from_previous")) for item in sequence
        )
        saw_hidden_state = any(
            any(value is False for value in selected.values())
            for selected in sequence_selections
        )
        restored = bool(sequence_selections) and sequence_selections[-1] == before_selection
        details["legend_cycle"] = {
            "step_count": len(sequence),
            "screenshot_transition_count": screenshot_transitions,
            "saw_hidden_state": saw_hidden_state,
            "restored_to_before": restored,
        }
        observed = bool(
            semantic_target_identity_matches
            and len(sequence) >= 3
            and screenshot_transitions >= 2
            and saw_hidden_state
            and restored
        )
    elif is_timeline_play:
        observed = timeline_changed or timeline_event_observed
    elif is_year_selector:
        observed = timeline_changed or timeline_event_observed or controls_changed
    elif is_visual_map_control:
        observed = visual_map_changed
    elif is_color_scale_segment:
        observed = semantic_target_identity_matches and screenshot_changed and not (
            event_series_type in {"map", "heatmap"} and mark_event_observed
        )
    elif is_time_window_pan:
        observed = bool(
            datazoom_changed
            and zoom_details.get("position_changed")
            and zoom_details.get("width_stable")
        )
    elif is_time_window_resize:
        observed = bool(datazoom_changed and not zoom_details.get("width_stable", True))
    elif is_wheel_roam:
        observed = view_state_changed or roam_event_observed
    elif is_zoom:
        observed = datazoom_changed or view_state_changed or roam_event_observed
    elif is_legend_toggle:
        visual_map_legend = "visual_map" in resolution_identity or "visualmap" in resolution_identity
        observed = semantic_target_identity_matches and (
            legend_changed
            or legend_event_observed
            or (visual_map_legend and visual_map_changed)
        )
    elif is_brush_selection:
        observed = selection_event_observed or controls_changed or chart_options_changed
    elif is_filter_or_selection:
        observed = (
            legend_changed
            or controls_changed
            or visual_map_changed
            or timeline_changed
            or selection_event_observed
        )
    elif is_drilldown:
        observed = hierarchy_root_changed or (
            not before_navigation_ready and after_navigation_ready
        ) or (
            graphic_text_changed and screenshot_changed and mark_event_observed
        )
    elif is_drillup:
        observed = hierarchy_root_changed or (
            before_navigation_ready and not after_navigation_ready
        ) or (
            graphic_text_changed and screenshot_changed and mark_event_observed
        )
    elif is_tooltip:
        observed = (
            text_changed
            or mark_event_observed
            or (not int(after_state.get("chart_count") or 0) and screenshot_changed)
        )
    elif is_highlight:
        observed = screenshot_changed
    else:
        observed = before_state != after_state or screenshot_changed

    if not semantic_role_matches or not semantic_series_matches or not semantic_target_identity_matches:
        observed = False

    return {
        "observed": bool(observed),
        "signals": signals,
        "details": details,
        "policy": (
            "timeline_play"
            if is_timeline_play
            else "legend_tristate_cycle"
            if is_legend_cycle
            else "year_selector"
            if is_year_selector
            else "visual_map_control"
            if is_visual_map_control
            else "color_scale_segment"
            if is_color_scale_segment
            else "time_window_pan"
            if is_time_window_pan
            else "time_window_resize"
            if is_time_window_resize
            else "wheel_roam"
            if is_wheel_roam
            else "datazoom"
            if is_zoom
            else "legend_toggle"
            if is_legend_toggle
            else "brush_selection"
            if is_brush_selection
            else "filter_or_selection"
            if is_filter_or_selection
            else "drilldown"
            if is_drilldown
            else "drillup"
            if is_drillup
            else "tooltip"
            if is_tooltip
            else "highlight"
            if is_highlight
            else "generic"
        ),
    }


def _requires_repeated_click_sequence(action: dict[str, Any]) -> bool:
    if str(action.get("trigger") or "").lower() != "click":
        return False
    effect_text = f"{action.get('effect') or ''} {action.get('expected') or ''}".lower()
    return any(token in effect_text for token in ("tristate", "three states", "three-state"))


def _perform_action(page, trigger: str, point: dict[str, float], drag_path: list[dict[str, float]] | None = None) -> list[dict[str, Any]]:
    executable_point = _finite_point(point)
    if executable_point is None:
        raise ValueError("Cannot execute a mouse action with a non-finite target coordinate.")
    x = executable_point["x"]
    y = executable_point["y"]
    mouse = page.mouse
    trace: list[dict[str, Any]] = []
    if trigger == "hover":
        approach_x = x - 3
        approach_y = y - 3
        mouse.move(approach_x, approach_y)
        trace.append({"type": "move", "x": approach_x, "y": approach_y, "purpose": "hover_activation"})
        _safe_wait(page, 80)
        mouse.move(x, y)
        trace.append({"type": "move", "x": x, "y": y, "purpose": "hover_target"})
    elif trigger == "click":
        mouse.click(x, y)
        trace.append({"type": "click", "x": x, "y": y})
        # A click screenshot should represent the persistent click state, not
        # an incidental hover emphasis caused by leaving the pointer over the
        # clicked legend/mark.  This is especially important for ECharts,
        # where legend hover can blur every unrelated series after a toggle.
        _safe_wait(page, 90)
        mouse.move(2, 2)
        trace.append({"type": "move", "x": 2, "y": 2, "purpose": "clear_hover_after_click"})
    elif trigger in {"drag", "drag_or_mousewheel"}:
        finite_drag_path = _finite_point_list(drag_path)
        path = finite_drag_path if len(finite_drag_path) >= 2 else [{"x": x, "y": y}, {"x": x + 90, "y": y}]
        first = path[0]
        mouse.move(first["x"], first["y"])
        trace.append({"type": "move", "x": first["x"], "y": first["y"]})
        mouse.down()
        trace.append({"type": "down"})
        for path_point in path[1:]:
            mouse.move(path_point["x"], path_point["y"], steps=8)
            trace.append({"type": "move", "x": path_point["x"], "y": path_point["y"]})
        mouse.up()
        trace.append({"type": "up"})
    elif trigger in {"wheel", "mousewheel"}:
        mouse.move(x, y)
        trace.append({"type": "move", "x": x, "y": y})
        for pulse in range(2):
            mouse.wheel(0, -360)
            trace.append({"type": "wheel", "delta_x": 0, "delta_y": -360, "pulse": pulse + 1})
            _safe_wait(page, 90)
    else:
        mouse.move(x, y)
        trace.append({"type": "move", "x": x, "y": y})
    return trace


def _stabilize_time_window_pan(
    page,
    action: dict[str, Any],
    before_state: dict[str, Any],
    after_state: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Normalize every body-pan attempt to a width-preserving window shift.

    Canvas hit regions differ across ECharts versions and generated pages. A
    drag may be swallowed or may land on a resize handle. Apply the same
    semantic fallback/repair after *each* resolver attempt so retries do not
    silently lose the guarantees used for the first attempt.
    """
    target = str(action.get("target") or "").lower()
    effect = str(action.get("effect") or "").lower()
    if target not in {"time_window_body", "time_window"} or not any(
        token in effect for token in ("range_pan", "time_window_position_change")
    ):
        return [], after_state

    trace: list[dict[str, Any]] = []
    if not _datazoom_window_changed(before_state, after_state):
        fallback = _apply_datazoom_body_pan_fallback(page)
        if not fallback:
            fallback = _force_datazoom_body_shift(page, before_state)
        if fallback:
            trace.append(fallback)
            _safe_wait(page, 350)
            after_state = _snapshot_interaction_state(page)

    if _datazoom_window_width_changed(before_state, after_state):
        repair = _repair_datazoom_body_window(page, before_state, after_state)
        if repair:
            trace.append(repair)
            _safe_wait(page, 300)
            after_state = _snapshot_interaction_state(page)
    return trace, after_state


def _apply_datazoom_body_pan_fallback(page) -> dict[str, Any] | None:
    """Apply the same body-pan delta through ECharts when canvas hit-testing is inert.

    Some canonical pages expose an inside dataZoom body but do not forward a
    native pointer drag from the visible control.  The fallback is used only
    after the real gesture produced no observable change and only through the
    page's own ECharts dataZoom action.
    """
    try:
        result = page.evaluate(
            """
() => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart || !chart.getOption || !chart.dispatchAction) continue;
    const option = chart.getOption();
    const zooms = Array.isArray(option.dataZoom) ? option.dataZoom : [];
    const zoom = zooms.find((item) => String((item && item.type) || '').toLowerCase() === 'inside') || zooms.find((item) => String((item && item.type) || '').toLowerCase() !== 'inside');
    if (!zoom) continue;
    const start = Number(zoom.start);
    const end = Number(zoom.end);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
    const width = end - start;
    const delta = Math.min(10, Math.max(3, (100 - width) * 0.25));
    const shift = end + delta <= 100 ? delta : (start - delta >= 0 ? -delta : 0);
    if (!shift) continue;
    chart.dispatchAction({type: 'dataZoom', start: start + shift, end: end + shift});
    return {type: 'datazoom_body_pan_fallback', start, end, shiftedStart: start + shift, shiftedEnd: end + shift};
  }
  return null;
}
"""
        )
        return result if isinstance(result, dict) else None
    except Exception:
        return None


def _force_datazoom_body_shift(page, before_state: dict[str, Any]) -> dict[str, Any] | None:
    zooms = (before_state or {}).get("data_zoom") or []
    if not zooms:
        return None
    try:
        start = float(zooms[0].get("start"))
        end = float(zooms[0].get("end"))
        width = end - start
        if width <= 0 or width >= 99.9:
            return None
        shift = -min(10.0, start) if end >= 99.5 else min(10.0, 100.0 - end)
        target_start = start + shift
        target_end = end + shift
        result = page.evaluate(
            """
([targetStart, targetEnd]) => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart || !chart.dispatchAction) continue;
    const option = chart.getOption ? chart.getOption() : {};
    if (!Array.isArray(option.dataZoom) || !option.dataZoom.length) continue;
    chart.dispatchAction({type: 'dataZoom', start: targetStart, end: targetEnd});
    return {type: 'datazoom_body_pan_forced_shift', targetStart, targetEnd};
  }
  return null;
}
""",
            [target_start, target_end],
        )
        return result if isinstance(result, dict) else None
    except Exception:
        return None


def _datazoom_window_changed(before_state: dict[str, Any], after_state: dict[str, Any]) -> bool:
    before = (before_state or {}).get("data_zoom") or []
    after = (after_state or {}).get("data_zoom") or []
    if not before or not after:
        return before != after
    pairs = min(len(before), len(after))
    for index in range(pairs):
        for key in ("start", "end", "startValue", "endValue"):
            try:
                if abs(float(before[index].get(key)) - float(after[index].get(key))) > 1e-6:
                    return True
            except (TypeError, ValueError):
                if before[index].get(key) != after[index].get(key):
                    return True
    return len(before) != len(after)


def _datazoom_window_width_changed(before_state: dict[str, Any], after_state: dict[str, Any]) -> bool:
    before = (before_state or {}).get("data_zoom") or []
    after = (after_state or {}).get("data_zoom") or []
    if not before or not after:
        return False
    try:
        return abs(
            (float(before[0].get("end")) - float(before[0].get("start")))
            - (float(after[0].get("end")) - float(after[0].get("start")))
        ) > 1e-4
    except (TypeError, ValueError):
        return False


def _repair_datazoom_body_window(page, before_state: dict[str, Any], after_state: dict[str, Any]) -> dict[str, Any] | None:
    before = (before_state or {}).get("data_zoom") or []
    after = (after_state or {}).get("data_zoom") or []
    if not before or not after:
        return None
    try:
        start = float(before[0].get("start"))
        end = float(before[0].get("end"))
        width = end - start
        observed_start = float(after[0].get("start"))
        if width <= 0 or width >= 99.9:
            return None
        shift = observed_start - start
        if abs(shift) < 1e-4:
            shift = -min(10.0, start) if end >= 99.5 else min(10.0, 100.0 - end)
        if start + shift < 0:
            shift = -start
        if end + shift > 100:
            shift = 100.0 - end
        target_start = start + shift
        target_end = end + shift
        result = page.evaluate(
            """
([targetStart, targetEnd]) => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart || !chart.dispatchAction) continue;
    const option = chart.getOption ? chart.getOption() : {};
    const zooms = Array.isArray(option.dataZoom) ? option.dataZoom : [];
    if (!zooms.length) continue;
    chart.dispatchAction({type: 'dataZoom', start: targetStart, end: targetEnd});
    return {type: 'datazoom_body_width_repair', targetStart, targetEnd};
  }
  return null;
}
""",
            [target_start, target_end],
        )
        return result if isinstance(result, dict) else None
    except Exception:
        return None


def _prepare_action_precondition(page, action: dict[str, Any]) -> list[dict[str, Any]]:
    """Put stateful controls into a valid state before capturing the requested action.

    A dataZoom body has no meaningful pan displacement when it spans the full
    domain.  In that case, narrow the window through the actual draggable handle
    first, then let the main resolver target the body.  This keeps the rubric's
    body-pan semantics intact without modifying the canonical page.
    """
    target = str(action.get("target") or "").lower()
    expected = str(action.get("expected") or "").lower()

    if (
        target in {"time_window_body", "time_window"}
        and str(action.get("trigger") or "").lower() in {"drag", "drag_or_mousewheel"}
        and any(token in str(action.get("effect") or "").lower() for token in ("range_pan", "time_window_position_change"))
    ):
        current_state = _snapshot_interaction_state(page)
        full_range = any(
            float(item.get("start", 0)) <= 0.5 and float(item.get("end", 100)) >= 99.5
            for item in (current_state.get("data_zoom") or [])
            if isinstance(item, dict)
        )
        handle = _resolve_full_range_dom_slider_handle(page) if full_range else None
        if not handle and full_range:
            handle = _resolve_full_range_datazoom_handle(page)
        if not handle:
            handle = _resolve_full_range_dom_slider_handle(page)
        if not handle and full_range:
            handle = _resolve_echarts_target(page, "time_window_handle")
        if handle:
            point = handle.get("point") or {}
            if point.get("x") is not None and point.get("y") is not None:
                try:
                    trace = _perform_action(page, "drag", point, handle.get("drag_path"))
                    _safe_wait(page, 500)
                    return [
                        {
                            "purpose": "narrow_full_range_window_before_body_pan",
                            "target": "time_window_handle",
                            "point": {"x": _round_point(point["x"]), "y": _round_point(point["y"])},
                            "trace": trace,
                            "reason": handle.get("reason"),
                        }
                    ]
                except Exception:
                    pass

    if target in {"native_back", "path_label"}:
        return _establish_navigation_precondition(page)

    setup_target = None
    if target == "center_back_ring":
        setup_target = "sunburst_item"
    elif target == "plot_area" and "brush select" in expected and "armed" in expected:
        candidate = _resolve_brush_arm_button(page)
        if not candidate:
            return []
        point = candidate["point"]
        try:
            trace = _perform_action(page, "click", point)
            _safe_wait(page, 450)
            return [
                {
                    "purpose": "arm_brush_select_before_plot_drag",
                    "target": "brush_select_button",
                    "point": {"x": _round_point(point["x"]), "y": _round_point(point["y"])},
                    "trace": trace,
                }
            ]
        except Exception:
            return []
    if setup_target is None:
        return []
    candidate = _resolve_echarts_target(page, setup_target)
    if not candidate:
        return []
    primary = candidate.get("point") or {"x": candidate.get("x"), "y": candidate.get("y")}
    points = [primary, *(candidate.get("alternative_points") or [])]
    before_state = _snapshot_interaction_state(page)
    before_roots = before_state.get("hierarchy_roots") or []
    before_graphic_text = before_state.get("graphic_text") or []
    attempts: list[dict[str, Any]] = []
    for rank, point in enumerate(points[:8], start=1):
        if not isinstance(point, dict) or point.get("x") is None or point.get("y") is None:
            continue
        try:
            trace = _perform_action(page, "click", point, candidate.get("drag_path"))
            _safe_wait(page, 550)
            after_state = _snapshot_interaction_state(page)
            after_roots = after_state.get("hierarchy_roots") or []
            after_graphic_text = after_state.get("graphic_text") or []
            # Some interactive charts implement drill navigation by updating
            # task-visible ECharts graphic labels and rebuilding the series,
            # rather than leaving getViewRoot() on a child node.  Treat that
            # semantic graphic-state transition as a valid drill precondition.
            satisfied = (
                before_roots != after_roots
                or before_graphic_text != after_graphic_text
            )
            attempts.append(
                {
                    "purpose": "establish_drilled_state_for_drillup",
                    "target": setup_target,
                    "candidate_rank": rank,
                    "point": {"x": _round_point(point["x"]), "y": _round_point(point["y"])},
                    "trace": trace,
                    "precondition_satisfied": satisfied,
                    "before_hierarchy_roots": before_roots,
                    "after_hierarchy_roots": after_roots,
                    "before_graphic_text": before_graphic_text,
                    "after_graphic_text": after_graphic_text,
                }
            )
            if satisfied:
                return attempts
        except Exception as exc:
            attempts.append(
                {
                    "purpose": "establish_drilled_state_for_drillup",
                    "target": setup_target,
                    "candidate_rank": rank,
                    "point": {"x": _round_point(point["x"]), "y": _round_point(point["y"])},
                    "precondition_satisfied": False,
                    "error": str(exc),
                }
            )
    return attempts


def _establish_navigation_precondition(page) -> list[dict[str, Any]]:
    """Use real pointer clicks until a visible navigation control becomes active."""
    candidates: list[dict[str, Any]] = []
    hierarchy = _resolve_drilldown_setup_target(page)
    if hierarchy:
        candidates.append(hierarchy)
    candidates.extend(_resolve_chart_grid_targets(page))
    seen: set[tuple[float, float]] = set()
    trace_items: list[dict[str, Any]] = []
    for candidate in candidates:
        point = candidate.get("point") or {}
        if point.get("x") is None or point.get("y") is None:
            continue
        key = (round(float(point["x"]), 1), round(float(point["y"]), 1))
        if key in seen:
            continue
        seen.add(key)
        try:
            trace = _perform_action(page, "click", point, candidate.get("drag_path"))
            _safe_wait(page, 300)
            ready = _navigation_control_ready(page)
            trace_items.append(
                {
                    "purpose": "establish_drilled_state_for_drillup",
                    "target": "hierarchy_parent",
                    "point": {"x": _round_point(point["x"]), "y": _round_point(point["y"])},
                    "trace": trace,
                    "reason": candidate.get("reason"),
                    "precondition_satisfied": ready,
                }
            )
            if ready:
                return trace_items
        except Exception:
            continue
    if trace_items:
        trace_items[-1]["precondition_satisfied"] = False
    return trace_items


def _navigation_control_ready(page) -> bool:
    try:
        value = page.evaluate(
            """
() => {
  // INTERACTION_NAVIGATION_READY_CHECK
  const controls = Array.from(document.querySelectorAll(
    'button,[role="button"],a,[aria-label],[title],[data-action],[class*="back" i],[id*="back" i]'
  ));
  return controls.some((el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    if ('disabled' in el && el.disabled) return false;
    const text = (el.innerText || el.textContent || '').trim().toLowerCase();
    const meta = [
      el.id || '', el.getAttribute('class') || '', el.getAttribute('aria-label') || '',
      el.getAttribute('title') || '', el.getAttribute('data-action') || ''
    ].join(' ').toLowerCase();
    return /^(back|go back|up|home|return|previous|\u2190|\u8fd4\u56de|\u4e0a\u4e00\u7ea7)$/i.test(text)
      || /\\b(back|return|previous|home)\\b/i.test(meta)
      || meta.includes('\u8fd4\u56de');
  });
}
"""
        )
        return value is True
    except Exception:
        return False


def _resolve_chart_grid_targets(page) -> list[dict[str, Any]]:
    try:
        raw = page.evaluate(
            """
() => {
  // INTERACTION_CHART_GRID_TARGETS
  const elements = Array.from(document.querySelectorAll('canvas,svg,[id*="chart" i],[class*="chart" i]'));
  let best = null;
  for (const el of elements) {
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    if (!rect || rect.width < 140 || rect.height < 120) continue;
    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
    const area = rect.width * rect.height;
    if (!best || area > best.area) best = {rect, area};
  }
  if (!best) return [];
  const ratios = [
    [0.22, 0.30], [0.48, 0.30], [0.74, 0.30],
    [0.22, 0.50], [0.48, 0.50], [0.74, 0.50],
    [0.22, 0.72], [0.48, 0.72], [0.74, 0.72]
  ];
  return ratios.map(([rx, ry]) => ({
    point: {x: best.rect.x + best.rect.width * rx, y: best.rect.y + best.rect.height * ry},
    confidence: 0.52,
    reason: 'Candidate hierarchy point from a bounded chart-interior grid.'
  }));
}
"""
        )
        return [item for item in raw if _normalize_resolver_candidate(item)] if isinstance(raw, list) else []
    except Exception:
        return []


def _resolve_hierarchy_action_target(page) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    hierarchy = _resolve_drilldown_setup_target(page)
    if hierarchy:
        candidates.append(hierarchy)
    candidates.extend(_resolve_chart_grid_targets(page))
    points: list[dict[str, Any]] = []
    seen: set[tuple[float, float]] = set()
    for candidate in candidates:
        point = candidate.get("point") or {}
        if point.get("x") is None or point.get("y") is None:
            continue
        key = (round(float(point["x"]), 1), round(float(point["y"]), 1))
        if key in seen:
            continue
        seen.add(key)
        points.append({"x": point["x"], "y": point["y"]})
    if not points:
        return None
    return {
        "point": points[0],
        "alternative_points": points[1:],
        "confidence": float((hierarchy or {}).get("confidence") or 0.58),
        "reason": (
            (hierarchy or {}).get("reason")
            or "Resolved hierarchy candidates from a bounded chart-interior grid."
        ),
    }


def _resolve_drilldown_setup_target(page) -> dict[str, Any] | None:
    """Resolve a non-root hierarchy node that actually has children.

    Generic representative-point resolvers may hit the synthetic treemap root
    or a leaf node.  Neither establishes the drilled state required to evaluate
    a Back/breadcrumb action.  ECharts tree layout metadata exposes parent
    nodes directly without invoking a chart action or modifying candidate code.
    """
    try:
        candidate = page.evaluate(
            """
() => {
  // INTERACTION_DRILLDOWN_PRECONDITION_RESOLVER
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart || !chart.getModel) continue;
    const rect = el.getBoundingClientRect();
    let seriesModels = [];
    try { seriesModels = chart.getModel().getSeries(); } catch (error) { seriesModels = []; }
    for (const seriesModel of seriesModels) {
      const type = String(seriesModel && seriesModel.subType || '').toLowerCase();
      if (!['treemap', 'sunburst', 'tree'].includes(type)) continue;
      let tree = null;
      try { tree = seriesModel.getData().tree; } catch (error) { tree = null; }
      if (!tree || !tree.root || typeof tree.root.eachNode !== 'function') continue;
      const candidates = [];
      tree.root.eachNode((node) => {
        if (!node || node === tree.root || !node.children || !node.children.length) return;
        const raw = node.getModel && node.getModel().option || {};
        if (String(raw.id || '') === '__root__') return;
        let layout = null;
        try { layout = node.getLayout(); } catch (error) { layout = null; }
        if (!layout) return;
        const width = Number(layout.width || 0);
        const height = Number(layout.height || 0);
        let x = Number(layout.x);
        let y = Number(layout.y);
        if (![x, y, width, height].every(Number.isFinite) || width < 8 || height < 8) return;
        let parent = node.parentNode;
        while (parent && parent !== tree.root) {
          let parentLayout = null;
          try { parentLayout = parent.getLayout(); } catch (error) { parentLayout = null; }
          if (parentLayout) {
            const parentX = Number(parentLayout.x);
            const parentY = Number(parentLayout.y);
            if (Number.isFinite(parentX)) x += parentX;
            if (Number.isFinite(parentY)) y += parentY;
          }
          parent = parent.parentNode;
        }
        const inset = Math.max(3, Math.min(12, Math.min(width, height) * 0.12));
        const headerY = Math.min(height - inset, Math.max(inset, Math.min(14, height * 0.12)));
        candidates.push({
          point: {
            x: rect.x + x + Math.min(width - inset, Math.max(inset, width * 0.50)),
            y: rect.y + y + headerY
          },
          area: width * height,
          name: String(raw.name || node.name || ''),
          id: String(raw.id || '')
        });
      });
      candidates.sort((a, b) => b.area - a.area);
      if (candidates.length) {
        const best = candidates[0];
        return {
          point: best.point,
          confidence: 0.96,
          reason: 'Resolved a non-root hierarchy node with children for drill-down preconditioning: ' + best.name + '.',
          node_id: best.id,
          node_name: best.name
        };
      }
    }
  }
  return null;
}
"""
        )
        return _normalize_resolver_candidate(candidate)
    except Exception:
        return None


def _resolve_full_range_datazoom_handle(page) -> dict[str, Any] | None:
    """Return a handle only when a non-inside dataZoom currently spans its domain."""
    try:
        state = page.evaluate(
            """
() => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return false;
  const charts = [];
  for (const el of Array.from(document.querySelectorAll('*'))) {
    try {
      const chart = window.echarts.getInstanceByDom(el);
      if (chart && !charts.includes(chart)) charts.push(chart);
    } catch (error) {}
  }
  for (const chart of charts) {
    try {
      const option = chart && chart.getOption ? chart.getOption() : {};
      const zooms = Array.isArray(option.dataZoom) ? option.dataZoom : [];
      const full = zooms.some((item) => {
        const type = String((item && item.type) || '').toLowerCase();
        const start = Number(item && item.start);
        const end = Number(item && item.end);
        return type !== 'inside' && Number.isFinite(start) && Number.isFinite(end)
          && start <= 0.5 && end >= 99.5;
      });
      if (full) return true;
    } catch (error) {}
  }
  return false;
}
"""
        )
    except Exception:
        state = False
    if not state:
        return None
    # Reuse the DOM resolver only after runtime state confirms that a real
    # slider dataZoom spans the full domain.  Its concrete handle path is more
    # reliable than a chart-center geometry estimate for narrowing the window.
    candidate = _resolve_dom_target(page, "time_window_handle")
    if candidate:
        return candidate
    return _resolve_echarts_target(page, "time_window_handle")


def _has_native_range_input(page) -> bool:
    try:
        return bool(page.evaluate("() => Boolean(document.querySelector('input[type=\\\"range\\\"]'))"))
    except Exception:
        return False


def _resolve_native_time_window_body_target(page) -> dict[str, Any] | None:
    """Use the chart's inside-dataZoom region when the visible control is a native range input."""
    try:
        candidate = page.evaluate(
            """
() => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart) continue;
    const rect = el.getBoundingClientRect();
    const option = chart.getOption ? chart.getOption() : {};
    const zoom = (Array.isArray(option.dataZoom) ? option.dataZoom : []).find((item) => String((item && item.type) || '').toLowerCase() === 'inside') || {};
    const start = Number(zoom.start);
    const end = Number(zoom.end);
    const direction = Number.isFinite(start) && Number.isFinite(end) && end >= 99.5 && start > 0.5 ? -1 : 1;
    const point = {x: rect.x + rect.width / 2, y: rect.y + rect.height * 0.65};
    const distance = Math.max(40, Math.min(rect.width * 0.12, 110));
    return {
      point,
      drag_path: [point, {x: point.x + direction * distance, y: point.y}],
      confidence: 0.93,
      reason: 'Resolved the inside-dataZoom plot region for a native range-controlled body pan.',
    };
  }
  return null;
}
"""
        )
        return _normalize_resolver_candidate(candidate)
    except Exception:
        return None


def _resolve_full_range_dom_slider_handle(page) -> dict[str, Any] | None:
    """Return a custom DOM slider handle when its selected window spans the track."""
    try:
        full = page.evaluate(
            """
() => {
  const roots = Array.from(document.querySelectorAll(
    '.custom-zoom,[class*="time-window" i],[class*="time-slider" i],[class*="range-slider" i],[class*="datazoom" i],[class*="data-zoom" i]'
  ));
  for (const root of roots) {
    const box = root.getBoundingClientRect();
    if (!box || box.width < 80 || box.width < box.height * 2) continue;
    const dataStart = Number(root.getAttribute('data-start'));
    const dataEnd = Number(root.getAttribute('data-end'));
    if (Number.isFinite(dataStart) && Number.isFinite(dataEnd) && dataStart <= 0.5 && dataEnd >= 99.5) return true;
    const selection = root.querySelector('.custom-zoom-selection,[class*="zoom-selection" i],[class*="slider-selection" i],[class*="selected-range" i]');
    if (!selection) return true;
    const selected = selection.getBoundingClientRect();
    if (selected.width >= box.width * 0.90 || selected.height >= box.height * 0.90) return true;
  }
  for (const input of Array.from(document.querySelectorAll('input[type="range"]'))) {
    const box = input.getBoundingClientRect();
    const max = Number(input.max);
    const value = Number(input.value);
    if (box.width >= 80 && Number.isFinite(max) && Number.isFinite(value) && value >= max - 0.5) return true;
  }
  return false;
}
"""
        )
    except Exception:
        full = False
    if not full:
        return None
    try:
        input_candidate = page.evaluate(
            """
() => {
  for (const input of Array.from(document.querySelectorAll('input[type="range"]'))) {
    const box = input.getBoundingClientRect();
    const max = Number(input.max);
    const value = Number(input.value);
    if (box.width < 80 || !Number.isFinite(max) || !Number.isFinite(value) || value < max - 0.5) continue;
    const point = {x: box.x + box.width / 2, y: box.y + box.height / 2};
    return {
      point,
      drag_path: [point, {x: point.x - Math.max(36, box.width * 0.12), y: point.y}],
      confidence: 0.98,
      reason: 'Resolved the full-range native input slider; dragging left narrows its visible end.'
    };
  }
  return null;
}
"""
        )
        if input_candidate:
            return _normalize_resolver_candidate(input_candidate)
    except Exception:
        pass
    try:
        custom_candidate = page.evaluate(
            """
() => {
  const root = document.querySelector('.custom-zoom,[class*="time-window" i],[class*="time-slider" i],[class*="range-slider" i]');
  if (root) {
    const rootBox = root.getBoundingClientRect();
    const dataStart = Number(root.getAttribute('data-start'));
    const dataEnd = Number(root.getAttribute('data-end'));
    if (rootBox.width >= 80 && Number.isFinite(dataStart) && Number.isFinite(dataEnd) && dataStart <= 0.5 && dataEnd >= 99.5) {
      const point = {x: rootBox.x + rootBox.width * 0.02, y: rootBox.y + rootBox.height / 2};
      const dx = Math.max(36, Math.min(rootBox.width * 0.12, 110));
      return {point, drag_path: [point, {x: point.x + dx, y: point.y}], confidence: 0.98, reason: 'Resolved the full-range custom time-window rail from its data attributes.'};
    }
  }
  const el = document.querySelector('.custom-zoom-handle.custom-zoom-start,[class*="zoom-start" i],[class*="slider-start" i]');
  if (!el) return null;
  const box = el.getBoundingClientRect();
  const root = el.closest('.custom-zoom,[class*="time-window" i],[class*="time-slider" i],[class*="range-slider" i]');
  const rootBox = root ? root.getBoundingClientRect() : box;
  if (!box || box.width < 2 || box.height < 2) return null;
  const point = {x: box.x + box.width / 2, y: box.y + box.height / 2};
  const dx = Math.max(36, Math.min(rootBox.width * 0.12, 110));
  return {point, drag_path: [point, {x: point.x + dx, y: point.y}], confidence: 0.98, reason: 'Resolved the concrete custom time-window start handle.'};
}
"""
        )
        if custom_candidate:
            return _normalize_resolver_candidate(custom_candidate)
    except Exception:
        pass
    return _resolve_dom_target(page, "time_window_handle")


def _resolve_time_window_body_target(page) -> dict[str, Any] | None:
    """Resolve the actual draggable dataZoom body, including custom ECharts rects."""
    try:
        candidate = page.evaluate(
            r"""
() => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  let best = null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart) continue;
    const host = el.getBoundingClientRect();
    const zr = chart.getZr && chart.getZr();
    const list = zr && zr.storage && zr.storage.getDisplayList ? zr.storage.getDisplayList() : [];
    for (const display of list) {
      if (!display || display.ignore || display.invisible) continue;
      const cursor = String(display.cursor || '').toLowerCase();
      if (!display.draggable && !cursor.includes('resize')) continue;
      if (String(display.type || '').toLowerCase() !== 'rect') continue;
      let local = null;
      let matrix = null;
      try { local = display.getBoundingRect && display.getBoundingRect(); } catch (error) {}
      try { matrix = display.getComputedTransform && display.getComputedTransform(); } catch (error) {}
      const box = transformedRect(local, matrix);
      if (!box || box.width < box.height * 3 && box.height < box.width * 3) continue;
      const likelyDataZoomBody = hasDataZoom(display) || (
        cursor.includes('resize') && (box.y > host.height * 0.55 || box.x < host.width * 0.25)
      );
      if (!likelyDataZoomBody) continue;
      const area = box.width * box.height;
      if (!best || area > best.area) best = { chart, host, box, area };
    }
  }
  if (!best) return null;
  const option = best.chart.getOption ? best.chart.getOption() : {};
  const zooms = Array.isArray(option.dataZoom) ? option.dataZoom : [];
  const slider = zooms.find((item) => String((item && item.type) || '').toLowerCase() !== 'inside') || {};
  const start = Number(slider.start);
  const end = Number(slider.end);
  const direction = Number.isFinite(start) && Number.isFinite(end) && end >= 99.5 && start > 0.5 ? -1 : 1;
  const point = {
    x: best.host.x + best.box.x + best.box.width / 2,
    y: best.host.y + best.box.y + best.box.height / 2,
  };
  const distance = Math.max(36, Math.min(best.box.width > best.box.height ? best.box.width * 0.12 : best.box.height * 0.12, 80));
  const endpoint = best.box.width > best.box.height
    ? {x: point.x + direction * distance, y: point.y}
    : {x: point.x, y: point.y + direction * distance};
  return {
    point,
    drag_path: [point, endpoint],
    confidence: 0.98,
    reason: 'Resolved the draggable ECharts dataZoom body rect directly.',
  };

  function hasDataZoom(display) {
    let current = display;
    for (let depth = 0; current && depth < 8; depth += 1, current = current.parent) {
      const info = current.__ecComponentInfo;
      if (info && String(info.mainType || '').toLowerCase() === 'datazoom') return true;
    }
    return false;
  }
  function transformedRect(rect, matrix) {
    if (!rect) return null;
    const points = [[rect.x, rect.y], [rect.x + rect.width, rect.y], [rect.x, rect.y + rect.height], [rect.x + rect.width, rect.y + rect.height]]
      .map(([x, y]) => matrix ? [matrix[0] * x + matrix[2] * y + matrix[4], matrix[1] * x + matrix[3] * y + matrix[5]] : [x, y]);
    const xs = points.map((point) => point[0]);
    const ys = points.map((point) => point[1]);
    return {x: Math.min(...xs), y: Math.min(...ys), width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys)};
  }
}
"""
        )
        return _normalize_resolver_candidate(candidate)
    except Exception:
        return None


def _resolve_time_window_body_from_handles(page) -> dict[str, Any] | None:
    """Infer the selectable body midpoint from the two concrete dataZoom handles."""
    try:
        candidate = page.evaluate(
            r"""
() => {
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  let best = null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    let chart = null;
    try { chart = window.echarts.getInstanceByDom(el); } catch (error) {}
    if (!chart) continue;
    const host = el.getBoundingClientRect();
    const zr = chart.getZr && chart.getZr();
    const list = zr && zr.storage && zr.storage.getDisplayList ? zr.storage.getDisplayList() : [];
    const points = [];
    for (const display of list) {
      if (!display || display.ignore || display.invisible || display.silent || !display.draggable) continue;
      if (String(display.type || '').toLowerCase() !== 'path') continue;
      if (!String(display.cursor || '').toLowerCase().includes('resize')) continue;
      if (!hasDataZoom(display)) continue;
      let local = null;
      let matrix = null;
      try { local = display.getBoundingRect && display.getBoundingRect(); } catch (error) {}
      try { matrix = display.getComputedTransform && display.getComputedTransform(); } catch (error) {}
      const box = transformedRect(local, matrix);
      if (box) points.push({x: host.x + box.x + box.width / 2, y: host.y + box.y + box.height / 2});
    }
    if (points.length < 2) continue;
    points.sort((a, b) => a.x - b.x || a.y - b.y);
    const first = points[0];
    const last = points[points.length - 1];
    const option = chart.getOption ? chart.getOption() : {};
    const zooms = Array.isArray(option.dataZoom) ? option.dataZoom : [];
    const slider = zooms.find((item) => String((item && item.type) || '').toLowerCase() !== 'inside') || {};
    const start = Number(slider.start);
    const end = Number(slider.end);
    const direction = Number.isFinite(start) && Number.isFinite(end) && end >= 99.5 && start > 0.5 ? -1 : 1;
    const horizontal = Math.abs(last.x - first.x) >= Math.abs(last.y - first.y);
    const point = {x: (first.x + last.x) / 2, y: (first.y + last.y) / 2};
    const distance = Math.max(36, Math.min((horizontal ? Math.abs(last.x - first.x) : Math.abs(last.y - first.y)) * 0.12, 80));
    const endpoint = horizontal ? {x: point.x + direction * distance, y: point.y} : {x: point.x, y: point.y + direction * distance};
    const span = horizontal ? Math.abs(last.x - first.x) : Math.abs(last.y - first.y);
    if (!best || span > best.span) best = {point, endpoint, span};
  }
  if (!best) return null;
  return {
    point: best.point,
    drag_path: [best.point, best.endpoint],
    confidence: 0.95,
    reason: 'Resolved the dataZoom body midpoint between its concrete draggable handles.',
  };

  function hasDataZoom(display) {
    let current = display;
    for (let depth = 0; current && depth < 8; depth += 1, current = current.parent) {
      const info = current.__ecComponentInfo;
      if (info && String(info.mainType || '').toLowerCase() === 'datazoom') return true;
    }
    return false;
  }
  function transformedRect(rect, matrix) {
    if (!rect) return null;
    const points = [[rect.x, rect.y], [rect.x + rect.width, rect.y], [rect.x, rect.y + rect.height], [rect.x + rect.width, rect.y + rect.height]]
      .map(([x, y]) => matrix ? [matrix[0] * x + matrix[2] * y + matrix[4], matrix[1] * x + matrix[3] * y + matrix[5]] : [x, y]);
    const xs = points.map((point) => point[0]);
    const ys = points.map((point) => point[1]);
    return {x: Math.min(...xs), y: Math.min(...ys), width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys)};
  }
}
"""
        )
        return _normalize_resolver_candidate(candidate)
    except Exception:
        return None


def _resolve_brush_arm_button(page) -> dict[str, Any] | None:
    try:
        candidate = page.evaluate(
            r"""
() => {
  const controls = Array.from(document.querySelectorAll('button,[role="button"]'));
  for (const el of controls) {
    const text = [el.innerText || '', el.getAttribute('aria-label') || '', el.title || '']
      .join(' ')
      .toLowerCase();
    if (!text.includes('brush')) continue;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    if (!rect || rect.width < 4 || rect.height < 4) continue;
    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
    return {
      point: {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2},
      confidence: 0.98,
      reason: 'Resolved the concrete Brush select DOM control.'
    };
  }
  return null;
}
"""
        )
        return _normalize_resolver_candidate(candidate)
    except Exception:
        return None


def _screenshot(page, path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    screenshot = page.screenshot(path=str(path), full_page=False)
    if isinstance(screenshot, bytes):
        return screenshot
    if path.is_file():
        return path.read_bytes()
    return b""


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)


def _dom_target_script(target: str) -> str:
    target_json = json.dumps(target)
    return f"""
() => {{
  // INTERACTION_DOM_TARGET_RESOLVER
  const target = {target_json};
  const keywords = target.toLowerCase().split(/[_\\s-]+/).filter(Boolean);
  if (target.includes('legend')) keywords.push('legend');
  if (
    target.includes('slider') ||
    target.includes('datazoom') ||
    target.includes('visual_map') ||
    target.includes('time_window') ||
    target.includes('time_selector')
  ) {{
    keywords.push('slider', 'handle', 'thumb');
  }}
  const candidates = Array.from(document.querySelectorAll(
    'button,[role="button"],input,select,[aria-label],[title],[data-testid],[class],[id],text,' +
    'svg path,svg rect,svg circle,svg ellipse,svg polygon,svg polyline,svg line,svg text'
  ));
  const navigation = navigationCandidate();
  if (navigation) return navigation;
  if (
    target.includes('native_back') ||
    target.includes('back_button') ||
    target.includes('breadcrumb') ||
    target.includes('path_label') ||
    target === 'back'
  ) return null;
  const colorScale = colorScaleSegmentCandidate();
  if (colorScale) return colorScale;
  const yearSelector = yearSelectorCandidate();
  if (yearSelector) return yearSelector;
  const statusButton = statusButtonCandidate();
  if (statusButton) return statusButton;
  const namedButton = namedButtonCandidate();
  if (namedButton) return namedButton;
  const slider = sliderCandidate();
  if (slider) return slider;
  const dateRange = dateRangeCandidate();
  if (dateRange) return dateRange;
  const seat = seatCandidate();
  if (seat) return seat;
  const cabinMap = cabinMapCandidate();
  if (cabinMap) return cabinMap;
  const legend = legendCandidate();
  if (legend) return legend;
  if (target.includes('legend')) return null;
  const svgMark = svgMarkCandidate();
  if (svgMark) return svgMark;
  // Canvas-rendered ECharts dataZoom controls are not DOM elements.  If the
  // concrete DOM slider resolver did not find one, defer to the exact
  // ECharts/ZRender hit-test instead of matching a generic chart container.
  if (target.includes('time_window') || target.includes('datazoom')) return null;
  let best = null;
  for (const el of candidates) {{
    if (el === document.body || el.tagName === 'SCRIPT' || el.tagName === 'STYLE') continue;
    const rect = el.getBoundingClientRect();
    if (!rect || rect.width < 4 || rect.height < 4) continue;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
    const haystack = [
      el.id || '',
      el.getAttribute('class') || '',
      el.getAttribute('role') || '',
      el.getAttribute('aria-label') || '',
      el.getAttribute('title') || '',
      el.getAttribute('data-testid') || '',
      el.innerText || ''
    ].join(' ').toLowerCase();
    let score = 0;
    for (const keyword of keywords) {{
      if (keyword && haystack.includes(keyword)) score += 1;
    }}
    if (target.includes('legend') && haystack.trim()) score += 0.25;
    if (score > 0 && (!best || score > best.score)) {{
      best = {{ el, rect, score, haystack }};
    }}
  }}
  if (!best) return null;
  return {{
    point: {{ x: best.rect.x + best.rect.width / 2, y: best.rect.y + best.rect.height / 2 }},
    confidence: Math.min(0.95, 0.55 + best.score * 0.12),
    reason: 'Matched visible DOM element for target ' + target + '.'
  }};

  function navigationCandidate() {{
    if (!(
      target.includes('native_back') ||
      target.includes('back_button') ||
      target.includes('breadcrumb') ||
      target.includes('path_label') ||
      target === 'back'
    )) return null;
    const controls = Array.from(document.querySelectorAll(
      'button,[role="button"],a,[aria-label],[title],[data-action],[class*="back" i],[id*="back" i],svg text'
    ));
    let bestNavigation = null;
    for (const el of controls) {{
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      if ('disabled' in el && el.disabled) continue;
      const text = (el.innerText || el.textContent || '').trim().toLowerCase();
      const meta = [
        el.id || '',
        el.getAttribute('class') || '',
        el.getAttribute('role') || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('title') || '',
        el.getAttribute('data-action') || ''
      ].join(' ').toLowerCase();
      let score = 0;
      if (/^(back|go back|up|home|return|previous|\u2190|\u8fd4\u56de|\u4e0a\u4e00\u7ea7)$/i.test(text)) score += 8;
      if (/\\b(back|return|previous|home)\\b/i.test(meta) || meta.includes('\u8fd4\u56de')) score += 6;
      if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 2;
      if (style.cursor === 'pointer') score += 1;
      const area = rect.width * rect.height;
      if (area > 40000) score -= 4;
      if (score <= 0) continue;
      if (!bestNavigation || score > bestNavigation.score || (score === bestNavigation.score && area < bestNavigation.area)) {{
        bestNavigation = {{ el, rect, score, area, text }};
      }}
    }}
    if (!bestNavigation) return null;
    return {{
      point: {{
        x: bestNavigation.rect.x + bestNavigation.rect.width / 2,
        y: bestNavigation.rect.y + bestNavigation.rect.height / 2
      }},
      confidence: Math.min(0.99, 0.72 + bestNavigation.score * 0.025),
      reason: 'Resolved an explicit visible navigation control' +
        (bestNavigation.text ? ': ' + bestNavigation.text : '') + '.'
    }};
  }}

  function svgMarkCandidate() {{
    const internalTokens = [
      'bar', 'mark', 'segment', 'point', 'dot', 'bubble', 'line', 'area',
      'slice', 'donut', 'pie', 'region', 'tile', 'node', 'link', 'ribbon',
      'cell', 'heatmap', 'treemap', 'sunburst', 'funnel', 'chord', 'connector'
    ];
    if (!internalTokens.some((token) => target.includes(token))) return null;
    const shapes = Array.from(document.querySelectorAll(
      'svg path,svg rect,svg circle,svg ellipse,svg polygon,svg polyline,svg line'
    ));
    let bestShape = null;
    for (const el of shapes) {{
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 3 || rect.height < 3) continue;
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      if (style.pointerEvents === 'none') continue;
      const meta = [
        el.tagName || '',
        el.id || '',
        el.getAttribute('class') || '',
        el.getAttribute('role') || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('data-name') || '',
        el.getAttribute('data-series') || '',
        el.getAttribute('data-index') || ''
      ].join(' ').toLowerCase();
      let score = 0;
      for (const keyword of keywords) {{
        if (keyword && meta.includes(keyword)) score += 2;
      }}
      const tag = el.tagName.toLowerCase();
      if ((target.includes('bar') || target.includes('cell') || target.includes('heatmap')) && tag === 'rect') score += 4;
      if ((target.includes('point') || target.includes('dot') || target.includes('bubble') || target.includes('node')) && ['circle', 'ellipse'].includes(tag)) score += 4;
      if ((target.includes('line') || target.includes('area') || target.includes('link') || target.includes('connector')) && ['path', 'polyline', 'line'].includes(tag)) score += 4;
      if ((target.includes('slice') || target.includes('pie') || target.includes('region') || target.includes('ribbon') || target.includes('chord')) && tag === 'path') score += 4;
      if (style.cursor === 'pointer') score += 2;
      if (el.__data__ != null) score += 2;
      const area = rect.width * rect.height;
      if (area > 180000) score -= 4;
      if (score <= 0) continue;
      if (!bestShape || score > bestShape.score || (score === bestShape.score && area < bestShape.area)) {{
        bestShape = {{ el, rect, score, area, meta }};
      }}
    }}
    if (!bestShape) return null;
    return {{
      point: {{ x: bestShape.rect.x + bestShape.rect.width / 2, y: bestShape.rect.y + bestShape.rect.height / 2 }},
      confidence: Math.min(0.96, 0.62 + bestShape.score * 0.035),
      reason: 'Resolved a concrete interactive SVG chart mark for target ' + target + '.'
    }};
  }}

  function colorScaleSegmentCandidate() {{
    if (!(target.includes('color_scale_segment') || target.includes('visual_scale_segment'))) return null;
    const selectors = [
      '.visualmap-shell__segment',
      '[data-range-index]',
      '[class*="color-scale" i] [class*="segment" i]',
      '[class*="visualmap" i] [class*="segment" i]'
    ];
    for (const el of Array.from(document.querySelectorAll(selectors.join(',')))) {{
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      return {{
        point: {{ x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 }},
        confidence: 0.98,
        semantic_role_hint: 'color_scale_segment',
        target_identity: 'dom_color_scale_segment',
        reason: 'Resolved a concrete DOM color-scale segment.'
      }};
    }}
    return null;
  }}

  function yearSelectorCandidate() {{
    if (!(target.includes('year_selector') || target.includes('year_button'))) return null;
    const rangeInputs = Array.from(document.querySelectorAll(
      'input[type="range"][aria-label*="year" i],[class*="year" i] input[type="range"],input[type="range"][name*="year" i]'
    ));
    for (const input of rangeInputs) {{
      const rect = input.getBoundingClientRect();
      const style = window.getComputedStyle(input);
      if (!rect || rect.width < 40 || rect.height < 4) continue;
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      const min = Number(input.min || 0);
      const max = Number(input.max || 100);
      const value = Number(input.value || min);
      const span = Math.max(1, max - min);
      const currentRatio = Math.max(0.02, Math.min(0.98, (value - min) / span));
      const nextRatio = Math.max(0.02, Math.min(0.98, currentRatio + Math.max(1 / span, 0.08)));
      const point = {{x: rect.x + rect.width * nextRatio, y: rect.y + rect.height / 2}};
      return {{
        point,
        drag_path: [
          {{x: rect.x + rect.width * currentRatio, y: point.y}},
          point
        ],
        confidence: 0.99,
        semantic_role_hint: 'year_selector',
        target_identity: 'dom_year_range_input',
        resolved_label: input.getAttribute('aria-label') || input.name || 'year range input',
        reason: 'Resolved a concrete native year range input and its next-value position.'
      }};
    }}
    const selectors = [
      '.year-step-next',
      '[data-step="1"]',
      'button[aria-label*="increase year" i]',
      '.year-selector button',
      'button[aria-label*="year" i]'
    ];
    for (const el of Array.from(document.querySelectorAll(selectors.join(',')))) {{
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      return {{
        point: {{ x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 }},
        confidence: 0.98,
        semantic_role_hint: 'year_selector',
        target_identity: 'dom_year_selector',
        resolved_label: (el.innerText || el.textContent || el.getAttribute('aria-label') || '').trim(),
        reason: 'Resolved the concrete next-year DOM button.'
      }};
    }}
    return null;
  }}

  function statusButtonCandidate() {{
    if (!(target.includes('status_button') || target.includes('status_filter'))) return null;
    const controls = Array.from(document.querySelectorAll(
      'button.status-btn,button[data-status],[class*="status" i] button,button[aria-label*="status" i]'
    ));
    for (const el of controls) {{
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      return {{
        point: {{ x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 }},
        confidence: 0.98,
        reason: 'Resolved a concrete DOM status-filter button.'
      }};
    }}
    return null;
  }}

  function namedButtonCandidate() {{
    if (!target.includes('button')) return null;
    const controls = Array.from(document.querySelectorAll('button,[role="button"]'));
    let bestButton = null;
    for (const el of controls) {{
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      if ('disabled' in el && el.disabled) continue;
      const meta = [
        el.id || '', el.getAttribute('class') || '', el.getAttribute('aria-label') || '',
        el.getAttribute('title') || '', el.getAttribute('data-action') || '',
        el.innerText || el.textContent || ''
      ].join(' ').toLowerCase();
      let score = 0;
      for (const keyword of keywords.filter((item) => item !== 'button')) {{
        if (keyword && meta.includes(keyword)) score += 3;
      }}
      if (el.tagName === 'BUTTON') score += 2;
      if (style.cursor === 'pointer') score += 1;
      if (score <= 2) continue;
      const area = rect.width * rect.height;
      if (!bestButton || score > bestButton.score || (score === bestButton.score && area < bestButton.area)) {{
        bestButton = {{ el, rect, score, area }};
      }}
    }}
    if (!bestButton) return null;
    return {{
      point: {{
        x: bestButton.rect.x + bestButton.rect.width / 2,
        y: bestButton.rect.y + bestButton.rect.height / 2
      }},
      confidence: Math.min(0.99, 0.78 + bestButton.score * 0.025),
      semantic_role_hint: 'named_button',
      target_identity: 'dom_named_button',
      reason: 'Resolved a concrete named DOM button for target ' + target + '.'
    }};
  }}

  function sliderCandidate() {{
    const isSliderTarget =
      target.includes('slider') ||
      target.includes('datazoom') ||
      target.includes('visual_map') ||
      target.includes('time_window') ||
      target.includes('time_selector');
    if (!isSliderTarget) return null;
    // A native range input controls the visible end value; it is not the
    // draggable body requested by a body-pan rubric action.  Let the ECharts
    // resolver target the underlying dataZoom body after preconditioning.
    if (target.includes('time_window_body') && document.querySelector('input[type="range"]')) return null;

    const visibleRect = (el) => {{
      if (!el) return null;
      const box = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      if (!box || box.width < 2 || box.height < 2) return null;
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return null;
      return box;
    }};
    const selectors = [
      '.custom-zoom-start',
      '.seed68-zoom-start',
      '[data-which="start"]',
      '[class*="zoom-start" i]',
      '[class*="slider-start" i]',
      '[class*="range-start" i]',
      '[role="slider"]',
      'input[type="range"]',
      '[class*="slider-handle" i]',
      '[class*="slider-thumb" i]',
      '[class*="zoom-handle" i]'
    ];
    let handle = null;
    for (const el of Array.from(document.querySelectorAll(selectors.join(',')))) {{
      const box = visibleRect(el);
      if (!box) continue;
      const meta = [el.id || '', el.className || '', el.getAttribute('data-which') || '']
        .join(' ')
        .toLowerCase();
      let score = 1;
      if (meta.includes('start') || meta.includes('left')) score += 4;
      if (window.getComputedStyle(el).cursor.includes('resize')) score += 2;
      if (box.width <= 40 && box.height <= 50) score += 2;
      if (!handle || score > handle.score || (score === handle.score && box.x < handle.box.x)) {{
        handle = {{ el, box, score }};
      }}
    }}

    const rootSelectors = [
      '.custom-zoom',
      '[class*="time-window" i]',
      '[class*="time-slider" i]',
      '[class*="range-slider" i]',
      '[class*="datazoom" i]',
      '[class*="data-zoom" i]'
    ];
    let root = null;
    for (const el of Array.from(document.querySelectorAll(rootSelectors.join(',')))) {{
      const box = visibleRect(el);
      if (!box || box.width < 80 || box.width < box.height * 2) continue;
      if (!root || box.width > root.box.width) root = {{ el, box }};
    }}
    let selection = null;
    if (root) {{
      const el = root.el.querySelector(
        '.custom-zoom-selection,[class*="zoom-selection" i],[class*="slider-selection" i],[class*="selected-range" i]'
      );
      const box = visibleRect(el);
      if (box) selection = {{ el, box }};
    }}

    const explicitlyHandle = target.includes('handle');
    const selectionIsFull = Boolean(
      root && selection && selection.box.width >= root.box.width * 0.90
    );
    if (handle && (explicitlyHandle || !selection || selectionIsFull)) {{
      const point = {{ x: handle.box.x + handle.box.width / 2, y: handle.box.y + handle.box.height / 2 }};
      const availableRight = Math.max(0, window.innerWidth - point.x - 8);
      const dx = Math.max(36, Math.min(root ? root.box.width * 0.12 : 90, 110, availableRight));
      return {{
        point,
        drag_path: [point, {{ x: point.x + dx, y: point.y }}],
        confidence: 0.96,
        reason: selectionIsFull
          ? 'Resolved the real DOM start handle because the full-range slider body cannot be panned.'
          : 'Resolved the real DOM slider handle.'
      }};
    }}
    if (selection) {{
      const point = {{ x: selection.box.x + selection.box.width / 2, y: selection.box.y + selection.box.height / 2 }};
      const rightRoom = root.box.x + root.box.width - (selection.box.x + selection.box.width);
      const leftRoom = selection.box.x - root.box.x;
      const magnitude = Math.max(32, Math.min(root.box.width * 0.10, 90));
      const dx = rightRoom >= magnitude ? magnitude : -Math.min(magnitude, Math.max(32, leftRoom));
      return {{
        point,
        drag_path: [point, {{ x: point.x + dx, y: point.y }}],
        confidence: 0.94,
        reason: 'Resolved the real DOM selected time-window body.'
      }};
    }}
    if (handle) {{
      const point = {{ x: handle.box.x + handle.box.width / 2, y: handle.box.y + handle.box.height / 2 }};
      return {{
        point,
        drag_path: [point, {{ x: point.x + 72, y: point.y }}],
        confidence: 0.90,
        reason: 'Resolved a concrete DOM range/slider control.'
      }};
    }}
    return null;
  }}

  function dateRangeCandidate() {{
    const isDateRangeTarget = target.includes('date_range') || target.includes('range_control') || target.includes('time_range');
    if (!isDateRangeTarget) return null;
    const controls = Array.from(document.querySelectorAll('button,[role="button"],input,select,[aria-label],[title]'));
    let bestControl = null;
    for (const el of controls) {{
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      const text = [
        el.innerText || '',
        el.value || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('title') || ''
      ].join(' ').trim().toLowerCase();
      let score = 0;
      if (/\\b(1y|5y|10y|1 yr|5 yr|10 yr|1 year|5 year|10 year)\\b/.test(text)) score += 4;
      if (/\\b(max|all|full)\\b/.test(text)) score += 1;
      if (text.includes('range') || text.includes('date') || text.includes('time')) score += 1;
      const area = rect.width * rect.height;
      if (area > 9000) score -= 2;
      if (score > 0 && (!bestControl || score > bestControl.score || (score === bestControl.score && area < bestControl.area))) {{
        bestControl = {{ el, rect, score, area, text }};
      }}
    }}
    if (!bestControl) return null;
    return {{
      point: {{ x: bestControl.rect.x + bestControl.rect.width / 2, y: bestControl.rect.y + bestControl.rect.height / 2 }},
      confidence: Math.min(0.92, 0.62 + bestControl.score * 0.08),
      reason: 'Matched concrete date/range control for target ' + target + ': ' + bestControl.text + '.'
    }};
  }}

  function seatCandidate() {{
    if (!(target.includes('seat'))) return null;
    const selectors = [
      '[data-seat]',
      '[id*="seat" i]',
      '[class*="seat" i]',
      '[aria-label*="seat" i]',
      '[title*="seat" i]'
    ];
    const controls = Array.from(document.querySelectorAll(selectors.join(',')));
    let bestSeat = null;
    for (const el of controls) {{
      if (el === document.body || el.tagName === 'SCRIPT' || el.tagName === 'STYLE') continue;
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 2 || rect.height < 2) continue;
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      const meta = [
        el.id || '',
        el.className || '',
        el.getAttribute('data-seat') || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('title') || ''
      ].join(' ').toLowerCase();
      const isTaken = meta.includes('taken') || meta.includes('occupied') || meta.includes('locked');
      let score = 1;
      if (meta.includes('seat')) score += 2;
      if (target.includes('available') && (meta.includes('available') || (!isTaken && !meta.includes('selected')))) score += 3;
      if (target.includes('selected') && meta.includes('selected')) score += 3;
      if (isTaken && target.includes('available')) score -= 4;
      if (style.cursor === 'pointer') score += 1;
      const area = rect.width * rect.height;
      if (area > 6000) score -= 2;
      if (score <= 0) continue;
      if (!bestSeat || score > bestSeat.score || (score === bestSeat.score && area < bestSeat.area)) {{
        bestSeat = {{ el, rect, score, area, meta }};
      }}
    }}
    if (!bestSeat) return null;
    return {{
      point: {{ x: bestSeat.rect.x + bestSeat.rect.width / 2, y: bestSeat.rect.y + bestSeat.rect.height / 2 }},
      confidence: Math.min(0.93, 0.58 + bestSeat.score * 0.07),
      reason: 'Matched visible SVG/DOM seat element for target ' + target + (bestSeat.meta ? ': ' + bestSeat.meta.slice(0, 80) : '') + '.'
    }};
  }}

  function cabinMapCandidate() {{
    if (!(target.includes('cabin') || target.includes('seat_region'))) return null;
    const controls = Array.from(document.querySelectorAll(
      'svg,[class*="seat-map" i],[id*="seat-map" i],[class*="cabin" i],[id*="cabin" i]'
    ));
    let bestMap = null;
    for (const el of controls) {{
      if (el === document.body || el.tagName === 'SCRIPT' || el.tagName === 'STYLE') continue;
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 40 || rect.height < 40) continue;
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      const meta = [el.id || '', el.className || '', el.getAttribute('aria-label') || '', el.getAttribute('title') || '']
        .join(' ')
        .toLowerCase();
      let score = 1;
      if (meta.includes('seat')) score += 2;
      if (meta.includes('cabin')) score += 2;
      if (el.querySelector && el.querySelector('[data-seat],[class*="seat" i],[id*="seat" i]')) score += 3;
      const area = rect.width * rect.height;
      if (!bestMap || score > bestMap.score || (score === bestMap.score && area > bestMap.area)) {{
        bestMap = {{ el, rect, score, area, meta }};
      }}
    }}
    if (!bestMap) return null;
    const point = {{ x: bestMap.rect.x + bestMap.rect.width * 0.50, y: bestMap.rect.y + bestMap.rect.height * 0.50 }};
    return {{
      point,
      drag_path: [point, {{ x: point.x + bestMap.rect.width * 0.12, y: point.y }}],
      confidence: Math.min(0.9, 0.56 + bestMap.score * 0.06),
      reason: 'Matched visible SVG/DOM cabin or seat-map container for target ' + target + '.'
    }};
  }}

  function legendCandidate() {{
    if (!target.includes('legend')) return null;
    const controls = Array.from(document.querySelectorAll('*'));
    const knownLabels = new Set();
    if (window.echarts && window.echarts.getInstanceByDom) {{
      for (const host of controls) {{
        let chart = null;
        try {{ chart = window.echarts.getInstanceByDom(host); }} catch (error) {{}}
        if (!chart || !chart.getOption) continue;
        let option = {{}};
        try {{ option = chart.getOption() || {{}}; }} catch (error) {{ option = {{}}; }}
        const legends = Array.isArray(option.legend) ? option.legend : [option.legend || {{}}];
        for (const legend of legends) {{
          for (const item of (Array.isArray(legend && legend.data) ? legend.data : [])) {{
            const label = String(item && typeof item === 'object' ? item.name : item || '').trim().toLowerCase();
            if (label) knownLabels.add(label);
          }}
        }}
        for (const series of (Array.isArray(option.series) ? option.series : [])) {{
          const label = String(series && series.name || '').trim().toLowerCase();
          if (label && !label.startsWith('__')) knownLabels.add(label);
        }}
      }}
    }}
    let bestLegend = null;
    for (const el of controls) {{
      if (el === document.body || el.tagName === 'SCRIPT' || el.tagName === 'STYLE') continue;
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      const text = (el.innerText || el.textContent || '').trim().toLowerCase();
      const meta = [
        el.id || '',
        el.className || '',
        el.getAttribute('role') || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('title') || '',
        el.getAttribute('data-testid') || ''
      ].join(' ').toLowerCase();
      const area = rect.width * rect.height;
      if (area > 25000) continue;
      const background = style.backgroundColor || '';
      const color = style.color || '';
      const isColorSwatch = rect.width <= 28 && rect.height <= 28 && background && !background.includes('0, 0, 0, 0') && background !== 'transparent';
      const looksLikeLegendText = text.length > 0 && text.length <= 48 && !/[\\n\\r]/.test(text);
      const legendAncestor = el.closest('[class*="legend" i],[id*="legend" i],[aria-label*="legend" i],[role="listbox"]');
      const explicitLegendMeta = meta.includes('legend');
      const matchesKnownLabel = looksLikeLegendText && knownLabels.has(text);
      const swatchRow = Boolean(
        (isColorSwatch || (el.querySelector && el.querySelector('[class*="swatch" i],[class*="color" i]'))) &&
        style.cursor === 'pointer'
      );
      // A short clickable label alone is not a legend.  Without this gate,
      // year-range and pattern buttons can outrank the actual canvas legend.
      if (!legendAncestor && !explicitLegendMeta && !matchesKnownLabel && !swatchRow) continue;
      let score = 0;
      if (meta.includes('legend')) score += 3;
      if (looksLikeLegendText) score += 2;
      if (isColorSwatch) score += 2;
      if (legendAncestor) score += 3;
      if (matchesKnownLabel) score += 4;
      if (swatchRow) score += 2;
      if (style.cursor === 'pointer') score += 1;
      if (['BUTTON', 'LI', 'SPAN', 'DIV', 'TEXT'].includes(el.tagName)) score += 0.5;
      if (area > 8000) score -= 2;
      if (score <= 0) continue;
      if (!bestLegend || score > bestLegend.score || (score === bestLegend.score && area < bestLegend.area)) {{
        bestLegend = {{ el, rect, score, area, text, color }};
      }}
    }}
    if (!bestLegend) return null;
    return {{
      point: {{ x: bestLegend.rect.x + bestLegend.rect.width / 2, y: bestLegend.rect.y + bestLegend.rect.height / 2 }},
      confidence: Math.min(0.92, 0.58 + bestLegend.score * 0.07),
      semantic_role_hint: 'legend_item',
      target_identity: 'dom_legend_item',
      resolved_label: bestLegend.text,
      reason: 'Matched concrete legend element for target ' + target + (bestLegend.text ? ': ' + bestLegend.text : '') + '.'
    }};
  }}
}}
"""


def _echarts_target_script(target: str) -> str:
    target_json = json.dumps(target)
    return f"""
() => {{
  // INTERACTION_ECHARTS_ZRENDER_TARGET_RESOLVER
  const target = {target_json}.toLowerCase();
  if (!window.echarts || !window.echarts.getInstanceByDom) return null;
  const elements = Array.from(document.querySelectorAll('*'));
  for (const el of elements) {{
    let chart = null;
    try {{ chart = window.echarts.getInstanceByDom(el); }} catch (error) {{}}
    if (!chart) continue;
    const rect = el.getBoundingClientRect();
    const option = chart.getOption ? chart.getOption() : {{}};

    const zrCandidate = zrenderCandidate(chart, target, rect);
    if (zrCandidate) return zrCandidate;

    if (target.includes('center_back')) {{
      const center = sunburstCenterPoint(chart, option, rect);
      if (center) {{
        return {{
          point: {{x: center.x, y: center.y}},
          alternative_points: center.alternative_points || [],
          confidence: 0.94,
          semantic_role_hint: 'center_back_ring',
          target_identity: 'echarts_sunburst_center_back_ring',
          reason: 'Resolved the center back ring from the active sunburst series center.'
        }};
      }}
    }}

    if (target.includes('legend')) {{
      const legend = Array.isArray(option.legend) ? option.legend[0] || {{}} : {{}};
      const legendPoint = legendItemPoint(legend, rect);
      return {{
        point: legendPoint,
        confidence: 0.72,
        reason: 'Estimated first ECharts legend item center from legend layout.'
      }};
    }}
    if (target.includes('visual_map') || target.includes('visualmap')) {{
      const point = {{ x: rect.x + rect.width * 0.88, y: rect.y + rect.height * 0.55 }};
      const dy = target.includes('window') ? -rect.height * 0.12 : -rect.height * 0.18;
      return {{
        point,
        drag_path: [point, {{ x: point.x, y: point.y + dy }}],
        confidence: 0.74,
        reason: 'Estimated ECharts visualMap target and vertical drag path from chart layout.'
      }};
    }}
    if (target.includes('axis_item') || target.includes('parallel_axis') || target.includes('brush')) {{
      const point = parallelAxisPoint(option, rect);
      return {{
        point,
        drag_path: [point, {{ x: point.x, y: point.y + rect.height * 0.18 }}],
        confidence: 0.76,
        reason: 'Estimated a vertical parallel-axis brush path from the chart layout.'
      }};
    }}
    if (
      target.includes('datazoom') ||
      target.includes('slider') ||
      target.includes('time_window') ||
      target.includes('time_selector') ||
      target.includes('year_selector') ||
      target.includes('date_range')
    ) {{
      const point = {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.88 }};
      const dx = target.includes('handle') ? rect.width * 0.12 : rect.width * 0.18;
      return {{
        point,
        drag_path: [point, {{ x: point.x + dx, y: point.y }}],
        confidence: 0.74,
        reason: 'Estimated ECharts dataZoom/slider target and horizontal drag path from chart layout.'
      }};
    }}
    if (target.includes('thumbnail') || target.includes('overview')) {{
      const point = {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.88 }};
      return {{
        point,
        drag_path: [point, {{ x: point.x + rect.width * 0.18, y: point.y }}],
        confidence: 0.72,
        reason: 'Estimated ECharts thumbnail/overview window target and horizontal drag path from chart layout.'
      }};
    }}
    const series = Array.isArray(option.series) ? option.series : [];
    for (let seriesIndex = 0; seriesIndex < series.length; seriesIndex += 1) {{
      const s = series[seriesIndex] || {{}};
      const type = String(s.type || '').toLowerCase();
      if (!seriesTypeMatchesTarget(type, target)) continue;
      const point = pointForSeries(chart, option, s, seriesIndex, rect);
      if (point) {{
        return {{
          point,
          confidence: 0.84,
          reason: 'Resolved ECharts/ZRender ' + type + ' target using a representative series data point.'
        }};
      }}
    }}
    if (target.includes('canvas') || target.includes('plot') || target.includes('graph') || target.includes('map') || target.includes('chart_area')) {{
      return {{
        point: {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.50 }},
        confidence: 0.62,
        reason: 'Resolved ECharts canvas-level target from chart rectangle.'
      }};
    }}
  }}
  return null;

  function seriesTypeMatchesTarget(type, target) {{
    if (target.includes('bar')) return type === 'bar';
    // A compound role such as line_point is a point *on a line series*.
    // Resolve the chart form before the generic point token.
    if (target.includes('line')) return type === 'line' || type === 'parallel';
    if (target.includes('dot') || target.includes('point') || target.includes('bubble') || target.includes('scatter')) {{
      return type === 'scatter' || type === 'effectscatter';
    }}
    if (target.includes('area')) return type === 'line' || type === 'radar';
    if (target.includes('radar')) return type === 'radar';
    if (target.includes('pie') || target.includes('donut') || target.includes('slice')) return type === 'pie';
    if (target.includes('map') || target.includes('region')) return type === 'map' || type === 'scatter';
    if (target.includes('tile')) return type === 'treemap' || type === 'custom';
    if (target.includes('heatmap') || target.includes('cell')) return type === 'heatmap' || type === 'custom';
    if (target.includes('node') || target.includes('link')) return ['graph', 'sankey'].includes(type);
    if (target.includes('funnel')) return type === 'funnel';
    if (target.includes('chord') || target.includes('ribbon')) return ['chord', 'graph', 'sankey', 'custom'].includes(type);
    if (target.includes('treemap')) return type === 'treemap';
    if (target.includes('sunburst')) return type === 'sunburst';
    if (target.includes('timeline')) return ['custom', 'bar'].includes(type);
    return ['bar', 'scatter', 'effectscatter', 'line', 'pie', 'map', 'parallel', 'custom'].includes(type);
  }}

  function pointForSeries(chart, option, series, seriesIndex, rect) {{
    const data = Array.isArray(series.data) ? series.data : [];
    const type = String(series.type || '').toLowerCase();
    if (type === 'map') {{
      const zPoint = pointFromZrender(chart, rect, (display) =>
        displayHasComponent(display, 'series') &&
        ['path', 'polygon'].includes(String(display.type || '').toLowerCase())
      );
      if (zPoint) return zPoint;
    }}
    if (type === 'pie') return pieSlicePoint(series, rect);
    if (type === 'parallel') {{
      const zPoint = pointFromZrender(chart, rect, (display) => displayLooksLikeLine(display));
      if (zPoint) return zPoint;
      return {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.50 }};
    }}
    if (type === 'treemap' || type === 'sunburst') {{
      const zPoint = pointFromZrender(chart, rect, (display) => displayLooksLikeDataShape(display));
      if (zPoint) return zPoint;
    }}
    if (!data.length) return {{ x: rect.x + rect.width * 0.55, y: rect.y + rect.height * 0.50 }};
    const candidateIndices = uniqueIndices([Math.floor(data.length / 2), Math.floor(data.length / 3), Math.max(0, data.length - 2), 1, 0], data.length);
    for (const dataIndex of candidateIndices) {{
      const rawDatum = data[dataIndex];
      const value = Array.isArray(rawDatum) ? rawDatum : (rawDatum && typeof rawDatum === 'object' ? rawDatum.value : rawDatum);
      let coord = null;
      if (Array.isArray(value) && value.length >= 2) {{
        coord = [value[0], value[1]];
      }} else {{
        const xAxis = Array.isArray(option.xAxis) ? option.xAxis[0] || {{}} : {{}};
        const yAxis = Array.isArray(option.yAxis) ? option.yAxis[0] || {{}} : {{}};
        const xData = Array.isArray(xAxis.data) ? xAxis.data : [];
        const yData = Array.isArray(yAxis.data) ? yAxis.data : [];
        if (yData.length) coord = [Number(value) || 0, yData[Math.min(dataIndex, yData.length - 1)]];
        else if (xData.length) coord = [xData[Math.min(dataIndex, xData.length - 1)], Number(value) || 0];
        else coord = [dataIndex, Number(value) || 0];
      }}
      try {{
        const local = chart.convertToPixel({{ seriesIndex }}, coord);
        if (Array.isArray(local) && Number.isFinite(local[0]) && Number.isFinite(local[1])) {{
          const point = {{ x: rect.x + local[0], y: rect.y + local[1] }};
          if (pointInsideRect(point, rect)) return point;
        }}
      }} catch (error) {{}}
    }}
    const zPoint = pointFromZrender(chart, rect, (display) => displayLooksLikeDataShape(display));
    return zPoint || {{ x: rect.x + rect.width * 0.55, y: rect.y + rect.height * 0.50 }};
  }}

  function zrenderCandidate(chart, target, rect) {{
    if (target.includes('boxplot') || target.includes('box_item')) {{
      const candidate = boxplotItemLayoutCandidate(chart, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('area') || target.includes('line_item') || target.includes('line_point')) {{
      const candidate = seriesItemLayoutCandidate(chart, target, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('plot_area')) {{
      const candidate = brushPlotAreaCandidate(chart, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('legend')) {{
      const candidate = legendHitRegionCandidate(chart, rect);
      if (candidate) return candidate;
    }}
    if (
      target.includes('datazoom') ||
      target.includes('slider') ||
      target.includes('time_window') ||
      target.includes('time_selector')
    ) {{
      const candidate = dataZoomHitRegionCandidate(chart, target, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('visual_map') || target.includes('visualmap')) {{
      const candidate = visualMapHitRegionCandidate(chart, target, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('timeline_play') || target.includes('timeline_point') || target.includes('timeline_slider')) {{
      const candidate = timelineHitRegionCandidate(chart, target, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('chord') || target.includes('ribbon') || target.includes('region_arc')) {{
      const candidate = graphicFlowHitRegionCandidate(chart, target, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('map_region') || target === 'map') {{
      const candidate = mapHitTestCandidate(chart, rect);
      if (candidate) return candidate;
    }}
    if (
      target.includes('heatmap') ||
      target.includes('tile') ||
      target.includes('bar_item') ||
      target.includes('box_item') ||
      target.includes('boxplot_item') ||
      target.includes('area') ||
      target.includes('line_item') ||
      target.includes('node') ||
      target.includes('link') ||
      target.includes('sankey') ||
      target.includes('bubble') ||
      target.includes('point_item') ||
      target.includes('dot_item') ||
      target.includes('chord') ||
      target.includes('ribbon') ||
      target.includes('region_arc') ||
      target.includes('sunburst_item')
      || target.includes('timeline_item')
      || target.includes('connector')
      || target === 'line'
    ) {{
      const candidate = seriesPointerHitTestCandidate(chart, target, rect);
      if (candidate) return candidate;
    }}
    if (target.includes('bar_item') || target.includes('bar_mark')) {{
      const point = pointFromZrender(chart, rect, (display) => displayLooksLikeBarMark(display));
      if (point) return {{ point, confidence: 0.86, reason: 'Resolved bar item from ZRender data-rect display list.' }};
    }}
    if (target.includes('native_back') || target.includes('breadcrumb') || target.includes('path_label')) {{
      const textPoint = pointFromZrender(chart, rect, (display) => {{
        const text = displayText(display).toLowerCase();
        return text.includes('back') || text.includes('home') || text.includes('previous') || text.includes('\u8fd4\u56de') || text.includes('\u2190');
      }});
      if (textPoint) return {{ point: textPoint, confidence: 0.82, reason: 'Resolved navigation text target from ZRender display list.' }};
    }}
    if (target.includes('line_item')) {{
      const point = pointFromZrender(chart, rect, (display) => displayLooksLikeLine(display));
      if (point) return {{ point, confidence: 0.82, reason: 'Resolved line item from ZRender display list.' }};
    }}
    if (target.includes('axis_item')) {{
      const candidate = parallelAxisBrushCandidate(chart, rect);
      if (candidate) return candidate;
    }}
    return null;
  }}

  function brushPlotAreaCandidate(chart, rect) {{
    let option = {{}};
    try {{ option = chart.getOption ? chart.getOption() : {{}}; }} catch (error) {{ option = {{}}; }}
    const grids = Array.isArray(option.grid) ? option.grid : [option.grid || {{}}];
    const grid = grids[0] || {{}};
    const left = positionToPixel(grid.left, rect.width, 0.10);
    const right = positionToPixel(grid.right, rect.width, 0.08);
    const top = positionToPixel(grid.top, rect.height, 0.16);
    const bottom = positionToPixel(grid.bottom, rect.height, 0.14);
    const width = Math.max(120, rect.width - left - right);
    const height = Math.max(100, rect.height - top - bottom);
    const point = {{ x: rect.x + left + width * 0.25, y: rect.y + top + height * 0.45 }};
    return {{
      point,
      drag_path: [point, {{ x: point.x + width * 0.34, y: point.y }}],
      confidence: 0.86,
      reason: 'Resolved a horizontal brush gesture inside the first ECharts grid plot area.'
    }};
  }}

  function seriesItemLayoutCandidate(chart, target, rect) {{
    let seriesModels = [];
    try {{
      seriesModels = chart.getModel && chart.getModel().getSeries
        ? chart.getModel().getSeries()
        : [];
    }} catch (error) {{ seriesModels = []; }}
    const candidates = [];
    for (const seriesModel of seriesModels) {{
      const type = String(seriesModel && seriesModel.subType || '').toLowerCase();
      if (type !== 'line') continue;
      let data = null;
      try {{ data = seriesModel.getData(); }} catch (error) {{ data = null; }}
      if (!data || typeof data.count !== 'function' || typeof data.getItemLayout !== 'function') continue;
      const count = Number(data.count()) || 0;
      let seriesPoints = null;
      try {{ seriesPoints = data.getLayout && data.getLayout('points'); }} catch (error) {{ seriesPoints = null; }}
      const indices = uniqueIndices([
        Math.floor(count / 2), Math.floor(count / 3), Math.floor(count * 2 / 3),
        Math.max(0, count - 2), 1, 0
      ], count);
      for (const dataIndex of indices) {{
        let layout = null;
        try {{ layout = data.getItemLayout(dataIndex); }} catch (error) {{ layout = null; }}
        let local = null;
        if (Array.isArray(layout) && layout.length >= 2) local = layout;
        else if (layout && Number.isFinite(layout.x) && Number.isFinite(layout.y)) local = [layout.x, layout.y];
        else if (
          seriesPoints &&
          Number.isFinite(seriesPoints[dataIndex * 2]) &&
          Number.isFinite(seriesPoints[dataIndex * 2 + 1])
        ) local = [seriesPoints[dataIndex * 2], seriesPoints[dataIndex * 2 + 1]];
        if (!local || !Number.isFinite(local[0]) || !Number.isFinite(local[1])) continue;
        const point = {{ x: rect.x + local[0], y: rect.y + local[1] }};
        if (!pointInsideRect(point, rect)) continue;
        candidates.push({{ point, seriesIndex: seriesModel.seriesIndex, dataIndex }});
      }}
    }}
    if (!candidates.length) return null;
    return {{
      point: candidates[0].point,
      alternative_points: candidates.slice(1, 12).map((candidate) => candidate.point),
      confidence: 0.95,
      reason: 'Resolved a stacked line/area mark from the ECharts series item layout.'
    }};
  }}

  function boxplotItemLayoutCandidate(chart, rect) {{
    let seriesModels = [];
    try {{
      seriesModels = chart.getModel && chart.getModel().getSeries
        ? chart.getModel().getSeries()
        : [];
    }} catch (error) {{ seriesModels = []; }}
    const candidates = [];
    for (const seriesModel of seriesModels) {{
      const seriesType = String(seriesModel && seriesModel.subType || '').toLowerCase();
      const seriesName = String(seriesModel && seriesModel.name || '').toLowerCase();
      const isBoxplot = seriesType === 'boxplot';
      const isCustomBoxBody = seriesType === 'custom' && /box|quartile|iqr/.test(seriesName);
      if (!isBoxplot && !isCustomBoxBody) continue;
      let data = null;
      try {{ data = seriesModel.getData(); }} catch (error) {{ data = null; }}
      if (!data || typeof data.count !== 'function' || typeof data.getItemLayout !== 'function') continue;
      const count = Number(data.count()) || 0;
      const indices = uniqueIndices([
        Math.floor(count / 2), Math.floor(count / 3), Math.floor(count * 2 / 3),
        Math.max(0, count - 2), 1, 0
      ], count);
      for (const dataIndex of indices) {{
        if (isBoxplot) {{
          let raw = null;
          try {{ raw = seriesModel.option && seriesModel.option.data && seriesModel.option.data[dataIndex]; }} catch (error) {{ raw = null; }}
          const value = Array.isArray(raw) ? raw : (raw && Array.isArray(raw.value) ? raw.value : null);
          if (value && value.length >= 5) {{
            const q1 = Number(value[1]);
            const q3 = Number(value[3]);
            if (Number.isFinite(q1) && Number.isFinite(q3)) {{
              for (const [ratio, offset] of [[0.38, -6], [0.38, 6], [0.62, -9], [0.62, 9]]) {{
                try {{
                  const local = chart.convertToPixel({{seriesIndex: seriesModel.seriesIndex}}, [dataIndex, q1 + (q3 - q1) * ratio]);
                  if (!Array.isArray(local) || !Number.isFinite(local[0]) || !Number.isFinite(local[1])) continue;
                  const point = {{x: rect.x + local[0] + offset, y: rect.y + local[1]}};
                  if (pointInsideRect(point, rect)) candidates.push({{point, seriesIndex: seriesModel.seriesIndex, dataIndex}});
                }} catch (error) {{}}
              }}
              continue;
            }}
          }}
        }}
        if (isCustomBoxBody) {{
          let raw = null;
          try {{ raw = seriesModel.option && seriesModel.option.data && seriesModel.option.data[dataIndex]; }} catch (error) {{ raw = null; }}
          const value = Array.isArray(raw) ? raw : (raw && Array.isArray(raw.value) ? raw.value : null);
          if (value && value.length >= 3) {{
            const category = Number(value[0]);
            const q1 = Number(value[1]);
            const q3 = Number(value[2]);
            if (Number.isFinite(category) && Number.isFinite(q1) && Number.isFinite(q3)) {{
              for (const ratio of [0.38, 0.62, 0.27, 0.73]) {{
                try {{
                  const local = chart.convertToPixel({{seriesIndex: seriesModel.seriesIndex}}, [category, q1 + (q3 - q1) * ratio]);
                  if (!Array.isArray(local) || !Number.isFinite(local[0]) || !Number.isFinite(local[1])) continue;
                  const point = {{x: rect.x + local[0], y: rect.y + local[1]}};
                  if (pointInsideRect(point, rect)) candidates.push({{point, seriesIndex: seriesModel.seriesIndex, dataIndex}});
                }} catch (error) {{}}
              }}
            }}
          }}
          continue;
        }}
        let layout = null;
        try {{ layout = data.getItemLayout(dataIndex); }} catch (error) {{ layout = null; }}
        const ends = layout && Array.isArray(layout.ends) ? layout.ends : [];
        if (ends.length < 4) continue;
        const xs = ends.slice(0, 4).map((point) => Number(point && point[0])).filter(Number.isFinite);
        const ys = ends.slice(0, 4).map((point) => Number(point && point[1])).filter(Number.isFinite);
        if (!xs.length || !ys.length) continue;
        const minX = Math.min(...xs);
        const maxX = Math.max(...xs);
        const minY = Math.min(...ys);
        const maxY = Math.max(...ys);
        const width = maxX - minX;
        const height = maxY - minY;
        const centerX = (minX + maxX) / 2;
        const centerY = (minY + maxY) / 2;
        // ECharts boxplot layouts often expose the whisker centerline in
        // `ends`, so minX===maxX for a vertical box. Offset into the visible
        // box body to avoid raw-observation scatter marks at category center.
        const localPoints = width < 4 && height >= 4
          ? [
              {{x: centerX - 6, y: minY + height * 0.38}},
              {{x: centerX + 6, y: minY + height * 0.38}},
              {{x: centerX - 9, y: minY + height * 0.62}},
              {{x: centerX + 9, y: minY + height * 0.62}}
            ]
          : (height < 4 && width >= 4
            ? [
                {{x: minX + width * 0.38, y: centerY - 6}},
                {{x: minX + width * 0.38, y: centerY + 6}},
                {{x: minX + width * 0.62, y: centerY - 9}},
                {{x: minX + width * 0.62, y: centerY + 9}}
              ]
            : [
                {{x: minX + width * 0.25, y: minY + height * 0.38}},
                {{x: minX + width * 0.75, y: minY + height * 0.38}},
                {{x: minX + width * 0.25, y: minY + height * 0.62}},
                {{x: minX + width * 0.75, y: minY + height * 0.62}}
              ]);
        for (const local of localPoints) {{
          const point = {{ x: rect.x + local.x, y: rect.y + local.y }};
          if (!pointInsideRect(point, rect)) continue;
          candidates.push({{ point, seriesIndex: seriesModel.seriesIndex, dataIndex }});
        }}
      }}
    }}
    if (!candidates.length) return null;
    return {{
      point: candidates[0].point,
      alternative_points: candidates.slice(1, 10).map((candidate) => candidate.point),
      confidence: 0.97,
      semantic_role_hint: 'boxplot_item',
      target_identity: 'echarts_boxplot_body',
      reason: 'Resolved interior IQR-box points while avoiding overlapping raw-observation marks.'
    }};
  }}

  function parallelAxisBrushCandidate(chart, rect) {{
    let option = {{}};
    try {{ option = chart.getOption ? chart.getOption() : {{}}; }} catch (error) {{ option = {{}}; }}
    const axes = Array.isArray(option.parallelAxis) ? option.parallelAxis : [];
    if (!axes.length) return null;
    const parallel = Array.isArray(option.parallel) ? option.parallel[0] || {{}} : (option.parallel || {{}});
    const left = positionToPixel(parallel.left, rect.width, 0.10);
    const right = positionToPixel(parallel.right, rect.width, 0.10);
    const top = positionToPixel(parallel.top, rect.height, 0.18);
    const bottom = positionToPixel(parallel.bottom, rect.height, 0.12);
    const width = Math.max(80, rect.width - left - right);
    const height = Math.max(120, rect.height - top - bottom);
    const axisIndex = Math.min(1, Math.max(0, axes.length - 1));
    const ratio = axes.length > 1 ? axisIndex / (axes.length - 1) : 0.5;
    const x = rect.x + left + width * ratio;
    const start = {{ x, y: rect.y + top + height * 0.32 }};
    const end = {{ x, y: rect.y + top + height * 0.66 }};
    return {{
      point: start,
      drag_path: [start, end],
      confidence: 0.92,
      reason: 'Resolved a vertical brush interval on an ECharts parallel axis.'
    }};
  }}

  function sunburstCenterPoint(chart, option, rect) {{
    const series = Array.isArray(option.series) ? option.series : [];
    const sunburst = series.find((item) => String((item && item.type) || '').toLowerCase() === 'sunburst');
    if (!sunburst) return null;
    const center = Array.isArray(sunburst.center) ? sunburst.center : ['50%', '50%'];
    const radius = Array.isArray(sunburst.radius) ? sunburst.radius : [0, sunburst.radius || '60%'];
    const diameter = Math.min(rect.width, rect.height);
    const inner = radiusToPixel(radius[0] || 0, diameter, 0);
    const outer = radiusToPixel(radius[radius.length - 1] || '60%', diameter, diameter * 0.30);
    const cxLocal = positionToPixel(center[0], rect.width, 0.50);
    const cyLocal = positionToPixel(center[1], rect.height, 0.50);
    // In a drilled sunburst, the clickable ancestor is the first rendered
    // sector immediately *outside* the configured inner hole.  Clicking
    // inside the hole produces only a mark event and never changes viewRoot.
    const base = inner > 0
      ? inner + Math.max(4, inner * 0.10)
      : Math.max(6, outer * 0.08);
    const radii = Array.from(new Set([
      base,
      inner > 0 ? inner * 1.35 : outer * 0.16,
      inner > 0 ? inner * 1.75 : outer * 0.25,
      inner > 0 ? inner * 2.20 : outer * 0.34,
    ].map((value) => Math.round(value * 100) / 100))).filter(
      (value) => value > 0 && value < outer
    );
    const angles = [0, Math.PI / 2, Math.PI, -Math.PI / 2, Math.PI / 4, 3 * Math.PI / 4, -3 * Math.PI / 4, -Math.PI / 4];
    let handler = null;
    try {{
      const zr = chart.getZr && chart.getZr();
      handler = zr && zr.handler;
    }} catch (error) {{ handler = null; }}
    const hitPoints = [];
    const rawPoints = [];
    for (const radialOffset of radii) {{
      for (const angle of angles) {{
        const local = {{
          x: cxLocal + Math.cos(angle) * radialOffset,
          y: cyLocal + Math.sin(angle) * radialOffset,
        }};
        const point = {{x: rect.x + local.x, y: rect.y + local.y}};
        rawPoints.push(point);
        if (!handler || typeof handler.findHover !== 'function') continue;
        try {{
          const hover = handler.findHover(local.x, local.y);
          let display = hover && (hover.target || hover.topTarget);
          let hitSector = false;
          for (let depth = 0; display && depth < 8; depth += 1, display = display.parent) {{
            if (!display.silent && String(display.type || '').toLowerCase() === 'sector') {{
              hitSector = true;
              break;
            }}
          }}
          if (hitSector) hitPoints.push(point);
        }} catch (error) {{}}
      }}
    }}
    const points = hitPoints.length ? hitPoints : rawPoints;
    if (!points.length) return null;
    return {{
      x: points[0].x,
      y: points[0].y,
      alternative_points: points.slice(1, 12)
    }};
  }}

  function mapHitTestCandidate(chart, rect) {{
    let handler = null;
    try {{
      const zr = chart.getZr && chart.getZr();
      handler = zr && zr.handler;
    }} catch (error) {{ handler = null; }}
    if (!handler || typeof handler.findHover !== 'function') return null;
    const centerX = rect.width * 0.50;
    const centerY = rect.height * 0.50;
    const points = [];
    const step = Math.max(14, Math.min(28, Math.round(Math.min(rect.width, rect.height) / 22)));
    for (let y = step; y < rect.height - step; y += step) {{
      for (let x = step; x < rect.width - step; x += step) {{
        points.push({{ x, y, distance: Math.abs(x - centerX) + Math.abs(y - centerY) }});
      }}
    }}
    points.sort((a, b) => a.distance - b.distance);
    for (const point of points) {{
      try {{
        const hover = handler.findHover(point.x, point.y);
        const hoveredDisplays = hover ? [hover.target, hover.topTarget].filter(Boolean) : [];
        const display = hoveredDisplays.find((item) =>
          item && !item.silent && displayHasComponent(item, 'series')
        ) || (
          (target.includes('area') || target.includes('line_item') || target.includes('boxplot'))
            ? hoveredDisplays.find((item) => {{
                if (!item || item.silent) return false;
                const itemType = String(item.type || '').toLowerCase();
                return displayTypeMatchesTarget(itemType, target);
              }})
            : null
        );
        if (!display) continue;
        let current = display;
        let isMap = false;
        for (let depth = 0; current && depth < 8; depth += 1, current = current.parent) {{
          const eventData = current.eventData || current.__ecData || {{}};
          const seriesType = String(eventData.seriesType || eventData.componentSubType || '').toLowerCase();
          if (seriesType === 'map') isMap = true;
        }}
        const type = String(display.type || '').toLowerCase();
        if (!isMap && !['path', 'polygon', 'compound', 'compoundpath'].includes(type)) continue;
        return {{
          point: {{ x: rect.x + point.x, y: rect.y + point.y }},
          confidence: 0.96,
          reason: 'Resolved an ECharts map region using the ZRender pointer hit-test.'
        }};
      }} catch (error) {{}}
    }}
    return null;
  }}

  function seriesPointerHitTestCandidate(chart, target, rect) {{
    let handler = null;
    try {{
      const zr = chart.getZr && chart.getZr();
      handler = zr && zr.handler;
    }} catch (error) {{ handler = null; }}
    if (!handler || typeof handler.findHover !== 'function') return null;
    const sunburstParentNames = new Set();
    if (target.includes('sunburst')) {{
      try {{
        const option = chart.getOption ? chart.getOption() : {{}};
        const series = (Array.isArray(option.series) ? option.series : [])
          .find((item) => String(item && item.type || '').toLowerCase() === 'sunburst');
        const visit = (nodes) => {{
          for (const node of (Array.isArray(nodes) ? nodes : [])) {{
            const children = Array.isArray(node && node.children) ? node.children : [];
            if (children.length && node && node.name) sunburstParentNames.add(String(node.name));
            visit(children);
          }}
        }};
        visit(series && series.data);
      }} catch (error) {{}}
    }}
    const centerX = rect.width * 0.50;
    const centerY = rect.height * 0.50;
    const points = [];
    const step = Math.max(12, Math.min(24, Math.round(Math.min(rect.width, rect.height) / 26)));
    for (let y = step; y < rect.height - step; y += step) {{
      for (let x = step; x < rect.width - step; x += step) {{
        points.push({{ x, y, distance: Math.abs(x - centerX) + Math.abs(y - centerY) }});
      }}
    }}
    points.sort((a, b) => a.distance - b.distance);
    const candidates = [];
    const seenDisplays = new Set();
    for (const point of points) {{
      try {{
        const hover = handler.findHover(point.x, point.y);
        const display = hover && [hover.target, hover.topTarget].find((item) =>
          item && !item.silent && displayHasComponent(item, 'series')
        );
        if (!display) continue;
        if (seenDisplays.has(display)) continue;
        const type = String(display.type || '').toLowerCase();
        if (!displayTypeMatchesTarget(type, target)) continue;
        const role = displaySemanticRole(display);
        if (!displaySemanticRoleMatchesTarget(display, target, role)) continue;
        seenDisplays.add(display);
        let priority = role ? 100 : 0;
        const dataName = displayDataName(display);
        if (target.includes('sunburst')) {{
          priority += sunburstParentNames.has(dataName) ? 220 : -80;
        }}
        if (target.includes('node') && ['rect', 'circle', 'symbol'].includes(type)) priority += 24;
        if ((target.includes('link') || target.includes('ribbon')) && ['beziercurve', 'line', 'polyline'].includes(type)) priority += 24;
        candidates.push({{
          point: {{ x: rect.x + point.x, y: rect.y + point.y }},
          priority,
          distance: point.distance,
          role,
          type,
          dataName
        }});
      }} catch (error) {{}}
    }}
    if (!candidates.length) return null;
    candidates.sort((a, b) => b.priority - a.priority || a.distance - b.distance);
    const first = candidates[0];
    return {{
      point: first.point,
      alternative_points: candidates.slice(1, 12).map((candidate) => candidate.point),
      confidence: first.role ? 0.97 : 0.87,
      semantic_role_hint: first.role || 'runtime_probe_required',
      resolved_label: first.dataName || '',
      reason: 'Resolved chart-series candidates using ZRender hit-testing for target ' + target +
        '; runtime interaction events verify the final semantic role.'
    }};
  }}

  function displayDataName(display) {{
    let current = display;
    for (let depth = 0; current && depth < 10; depth += 1, current = current.parent) {{
      const metadata = [current.eventData, current.__ecData, current.__ecComponentInfo];
      for (const item of metadata) {{
        if (!item || typeof item !== 'object') continue;
        const data = item.data && typeof item.data === 'object' ? item.data : {{}};
        const name = item.name || data.name;
        if (name != null && String(name).trim()) return String(name);
      }}
    }}
    return '';
  }}

  function displayTypeMatchesTarget(type, target) {{
    if (target.includes('heatmap') || target.includes('tile') || target.includes('bar') || target.includes('box')) {{
      return ['rect', 'path', 'compound', 'compoundpath'].includes(type);
    }}
    if (target.includes('link') || target.includes('sankey_link')) {{
      return ['line', 'polyline', 'beziercurve', 'path', 'compound', 'compoundpath'].includes(type);
    }}
    if (target.includes('area')) {{
      return ['path', 'polygon', 'polyline', 'compound', 'compoundpath'].includes(type);
    }}
    if (target.includes('line_item')) {{
      return ['line', 'polyline', 'beziercurve', 'path', 'compound', 'compoundpath'].includes(type);
    }}
    if (target.includes('node') || target.includes('bubble') || target.includes('point') || target.includes('dot')) {{
      return ['rect', 'circle', 'symbol', 'path', 'polygon', 'compound', 'compoundpath'].includes(type);
    }}
    if (target.includes('chord') || target.includes('ribbon') || target.includes('region_arc') || target.includes('sunburst')) {{
      return ['sector', 'arc', 'beziercurve', 'path', 'polygon', 'compound', 'compoundpath'].includes(type);
    }}
    if (target.includes('connector') || target === 'line') {{
      return ['line', 'polyline', 'beziercurve', 'path', 'compound', 'compoundpath'].includes(type);
    }}
    if (target.includes('timeline')) return ['rect', 'polygon', 'path', 'compound', 'compoundpath'].includes(type);
    return ['rect', 'circle', 'symbol', 'sector', 'path', 'polygon', 'compound', 'compoundpath'].includes(type);
  }}

  function displaySemanticRole(display) {{
    const displayType = String(display && display.type || '').toLowerCase();
    let current = display;
    for (let depth = 0; current && depth < 10; depth += 1, current = current.parent) {{
      const metadata = [current.eventData, current.__ecData, current.__ecComponentInfo];
      for (const eventData of metadata) {{
        if (!eventData || typeof eventData !== 'object') continue;
        const candidate = String(
          eventData.dataType || eventData.data_type || eventData.elementType || eventData.componentSubType || ''
        ).toLowerCase();
        if (candidate === 'edge' || candidate === 'link') return 'link';
        if (candidate === 'node') return 'node';
      }}
      const directType = String(current.__dataType || current.dataType || '').toLowerCase();
      if (directType === 'edge' || directType === 'link') return 'link';
      if (directType === 'node') return 'node';
    }}
    if (['beziercurve', 'line', 'polyline'].includes(displayType)) return 'link';
    if (displayType === 'rect') return 'node';
    return '';
  }}

  function displaySemanticRoleMatchesTarget(display, target, knownRole) {{
    const wantsLink = target.includes('link') || target.includes('sankey_link');
    const wantsNode = target.includes('node') && !target.includes('node_or_link');
    if (!wantsLink && !wantsNode) return true;
    const role = knownRole || displaySemanticRole(display);
    // Unknown ZRender metadata is retained as a bounded probe candidate.  The
    // passive ECharts event probe validates node-vs-edge after the real action.
    if (!role) return true;
    if (wantsLink) return role === 'link';
    if (wantsNode) return role === 'node';
    return true;
  }}

  function visualMapHitRegionCandidate(chart, target, rect) {{
    const list = zrenderDisplayList(chart);
    const handles = [];
    for (const display of list) {{
      if (!display || display.ignore || display.invisible || display.silent || !display.draggable) continue;
      if (!displayHasComponent(display, 'visualMap')) continue;
      const box = displayBoundingRect(display);
      if (!box || (box.width < 2 && box.height < 2)) continue;
      const cursor = String(display.cursor || '').toLowerCase();
      handles.push({{ display, box, cursor }});
    }}
    if (!handles.length) return null;
    const vertical = handles.some((item) => item.cursor.includes('ns-resize') || item.cursor.includes('row-resize'));
    handles.sort((a, b) => vertical ? a.box.y - b.box.y : a.box.x - b.box.x);
    const handle = handles[0];
    const point = {{
      x: rect.x + handle.box.x + handle.box.width / 2,
      y: rect.y + handle.box.y + handle.box.height / 2
    }};
    const distance = Math.max(36, Math.min((vertical ? rect.height : rect.width) * 0.10, 80));
    const endpoint = vertical
      ? {{ x: point.x, y: point.y + distance }}
      : {{ x: point.x + distance, y: point.y }};
    return {{
      point,
      drag_path: [point, endpoint],
      confidence: 0.96,
      semantic_role_hint: 'visual_map_handle',
      target_identity: 'echarts_visual_map_handle',
      reason: 'Resolved the actual draggable ECharts visualMap handle.'
    }};
  }}

  function timelineHitRegionCandidate(chart, target, rect) {{
    const list = zrenderDisplayList(chart);
    const candidates = [];
    const wantsPlay = target.includes('play');
    const wantsSlider = target.includes('slider');
    for (const display of list) {{
      if (!display || display.ignore || display.invisible || display.silent) continue;
      if (!displayHasComponent(display, 'timeline')) continue;
      const box = displayBoundingRect(display);
      if (!box || box.width < 5 || box.height < 5) continue;
      const type = String(display.type || '').toLowerCase();
      const cursor = String(display.cursor || '').toLowerCase();
      if (cursor !== 'pointer') continue;
      const typeMatch = wantsPlay
        ? ['path', 'polygon', 'rect'].includes(type)
        : ['circle', 'symbol', 'path'].includes(type);
      if (!typeMatch) continue;
      candidates.push({{
        box,
        area: box.width * box.height,
        point: {{x: rect.x + box.x + box.width / 2, y: rect.y + box.y + box.height / 2}}
      }});
    }}
    candidates.sort((a, b) => wantsPlay
      ? (a.box.x - b.box.x || a.box.y - b.box.y)
      : (a.area - b.area || a.box.x - b.box.x));
    if (!candidates.length) return null;
    if (wantsSlider) candidates.sort((a, b) => a.point.x - b.point.x || a.area - b.area);
    // The rightmost pointer path is normally the timeline "next" arrow, not a
    // checkpoint.  Start at the last checkpoint and drag across several years
    // so that the gesture produces an unambiguous timeline state transition.
    const selectedIndex = wantsSlider && candidates.length > 1
      ? candidates.length - 2
      : (candidates.length - 1);
    const selected = wantsSlider ? candidates[selectedIndex] : candidates[0];
    const endpoint = wantsSlider && selectedIndex > 0
      ? candidates[Math.max(0, selectedIndex - 4)].point
      : null;
    const box = selected.box;
    return {{
      point: selected.point,
      drag_path: endpoint ? [selected.point, endpoint] : undefined,
      confidence: 0.94,
      semantic_role_hint: wantsPlay ? 'timeline_play_button' : (wantsSlider ? 'timeline_slider' : 'timeline_item'),
      target_identity: wantsPlay ? 'echarts_timeline_play_button' : (wantsSlider ? 'echarts_timeline_slider' : 'echarts_timeline_item'),
      reason: wantsPlay
        ? 'Resolved the ECharts timeline play/pause control.'
        : (wantsSlider ? 'Resolved the active ECharts timeline checkpoint and an adjacent year.' : 'Resolved an ECharts timeline data point.')
    }};
  }}

  function graphicFlowHitRegionCandidate(chart, target, rect) {{
    const list = zrenderDisplayList(chart);
    const wantsRibbon = target.includes('chord') || target.includes('ribbon');
    const candidates = [];
    for (const display of list) {{
      if (!display || display.ignore || display.invisible || display.silent) continue;
      if (!displayHasComponent(display, 'graphic')) continue;
      const cursor = String(display.cursor || '').toLowerCase();
      if (cursor !== 'pointer') continue;
      const type = String(display.type || '').toLowerCase();
      const ribbonMatch = ['polygon', 'beziercurve', 'path', 'compound', 'compoundpath'].includes(type);
      const arcMatch = ['arc', 'sector', 'path', 'compound', 'compoundpath'].includes(type);
      if (wantsRibbon ? !ribbonMatch : !arcMatch) continue;
      const box = displayBoundingRect(display);
      if (!box || box.width < 4 || box.height < 4) continue;
      const area = box.width * box.height;
      candidates.push({{ display, box, area, type }});
    }}
    candidates.sort((a, b) => {{
      const aPreferred = wantsRibbon
        ? ['polygon', 'beziercurve'].includes(a.type)
        : ['arc', 'sector'].includes(a.type);
      const bPreferred = wantsRibbon
        ? ['polygon', 'beziercurve'].includes(b.type)
        : ['arc', 'sector'].includes(b.type);
      if (aPreferred !== bPreferred) return aPreferred ? -1 : 1;
      return b.area - a.area;
    }});
    if (!candidates.length) return null;
    const selected = candidates[0];
    const box = selected.box;
    const hit = displayHitPoint(selected.display, box);
    return {{
      point: {{ x: rect.x + hit.x, y: rect.y + hit.y }},
      confidence: 0.92,
      semantic_role_hint: wantsRibbon ? 'chord_ribbon' : 'region_arc',
      target_identity: wantsRibbon ? 'echarts_graphic_chord_ribbon' : 'echarts_graphic_region_arc',
      reason: wantsRibbon
        ? 'Resolved a custom ECharts graphic chord ribbon.'
        : 'Resolved a custom ECharts graphic region arc.'
    }};

    function displayHitPoint(display, box) {{
      const ratios = [0.5, 0.25, 0.75, 0.125, 0.875];
      for (const ry of ratios) {{
        for (const rx of ratios) {{
          const x = box.x + box.width * rx;
          const y = box.y + box.height * ry;
          try {{
            if (typeof display.contain === 'function' && display.contain(x, y)) return {{x, y}};
          }} catch (error) {{}}
          try {{
            const zr = chart.getZr && chart.getZr();
            const hovered = zr && zr.handler && zr.handler.findHover ? zr.handler.findHover(x, y) : null;
            let current = hovered && hovered.target;
            for (let depth = 0; current && depth < 12; depth += 1, current = current.parent) {{
              if (current === display) return {{x, y}};
            }}
          }} catch (error) {{}}
        }}
      }}
      return {{x: box.x + box.width / 2, y: box.y + box.height / 2}};
    }}
  }}

  function legendHitRegionCandidate(chart, rect) {{
    const list = zrenderDisplayList(chart);
    const exactLegend = componentPointerHitCandidate(chart, rect, 'legend');
    const candidates = [];
    const visualMapCandidates = [];
    const graphicLegendCandidates = [];
    for (const display of list) {{
      if (!display || display.ignore || display.invisible) continue;
      const type = String(display.type || '').toLowerCase();
      const cursor = String(display.cursor || '').toLowerCase();
      const box = displayBoundingRect(display);
      if (!box || box.width < 8 || box.height < 8) continue;
      if (displayHasComponent(display, 'legend')) {{
        if (cursor !== 'pointer' || !['rect', 'path', 'polygon'].includes(type)) continue;
        if (box.width > rect.width * 0.55 || box.height > rect.height * 0.20) continue;
        candidates.push({{ box, area: box.width * box.height }});
      }} else if (displayHasComponent(display, 'visualMap')) {{
        if (display.silent || cursor !== 'pointer' || !['rect', 'path', 'polygon'].includes(type)) continue;
        if (box.width > rect.width * 0.18 || box.height > rect.height * 0.18) continue;
        visualMapCandidates.push({{ box, area: box.width * box.height }});
      }} else if (
        displayHasComponent(display, 'graphic') &&
        !display.silent &&
        cursor === 'pointer' &&
        type === 'rect' &&
        box.width >= 8 && box.width <= rect.width * 0.28 &&
        box.height >= 8 && box.height <= 42
      ) {{
        graphicLegendCandidates.push({{ box, area: box.width * box.height }});
      }}
    }}
    candidates.sort((a, b) => a.box.y - b.box.y || a.box.x - b.box.x || a.area - b.area);
    visualMapCandidates.sort((a, b) => a.box.y - b.box.y || a.box.x - b.box.x || a.area - b.area);
    graphicLegendCandidates.sort((a, b) => a.box.y - b.box.y || a.box.x - b.box.x || a.area - b.area);
    const candidatePool = candidates.length
      ? candidates
      : (visualMapCandidates.length ? visualMapCandidates : graphicLegendCandidates);
    const selected = candidatePool[0];
    if (!selected) return exactLegend;
    const box = selected.box;
    return {{
      point: {{ x: rect.x + box.x + box.width / 2, y: rect.y + box.y + box.height / 2 }},
      alternative_points: candidatePool.slice(1, 9).map((candidate) => ({{
        x: rect.x + candidate.box.x + candidate.box.width / 2,
        y: rect.y + candidate.box.y + candidate.box.height / 2
      }})),
      confidence: candidates.length ? 0.94 : (visualMapCandidates.length ? 0.91 : 0.90),
      semantic_role_hint: 'legend_item',
      target_identity: candidates.length
        ? 'echarts_legend_item'
        : (visualMapCandidates.length ? 'echarts_visual_map_legend_item' : 'echarts_graphic_legend_item'),
      reason: candidates.length
        ? 'Resolved an ECharts legend item from its actual ZRender pointer hit region.'
        : (visualMapCandidates.length
          ? 'Resolved a discrete ECharts visualMap swatch used as the chart legend.'
          : 'Resolved a custom ECharts graphic legend item from its pointer hit region.')
    }};
  }}

  function componentPointerHitCandidate(chart, rect, mainType) {{
    let handler = null;
    try {{
      const zr = chart.getZr && chart.getZr();
      handler = zr && zr.handler;
    }} catch (error) {{ handler = null; }}
    if (!handler || typeof handler.findHover !== 'function') return null;
    const boxes = [];
    for (const display of zrenderDisplayList(chart)) {{
      if (!display || display.ignore || display.invisible || !displayHasComponent(display, mainType)) continue;
      const box = displayBoundingRect(display);
      if (!box || box.width < 5 || box.height < 5) continue;
      if (box.width > rect.width * 0.60 || box.height > rect.height * 0.25) continue;
      boxes.push(box);
    }}
    boxes.sort((a, b) => a.y - b.y || a.x - b.x || a.width * a.height - b.width * b.height);
    for (const box of boxes) {{
      const ratios = [[0.50, 0.50], [0.25, 0.50], [0.75, 0.50]];
      for (const ratio of ratios) {{
        const local = {{ x: box.x + box.width * ratio[0], y: box.y + box.height * ratio[1] }};
        try {{
          const hover = handler.findHover(local.x, local.y);
          const hit = hover && [hover.target, hover.topTarget].find((item) =>
            item && displayHasComponent(item, mainType)
          );
          if (!hit) continue;
          return {{
            point: {{ x: rect.x + local.x, y: rect.y + local.y }},
            confidence: 0.97,
            reason: 'Resolved ECharts ' + mainType + ' through its exact ZRender pointer hit-test.'
          }};
        }} catch (error) {{}}
      }}
    }}
    return null;
  }}

  function dataZoomHitRegionCandidate(chart, target, rect) {{
    const list = zrenderDisplayList(chart);
    const handles = [];
    const bodies = [];
    for (const display of list) {{
      if (!display || display.ignore || display.invisible || display.silent) continue;
      if (!displayHasComponent(display, 'dataZoom')) continue;
      const box = displayBoundingRect(display);
      if (!box || box.width < 2 || box.height < 2) continue;
      const type = String(display.type || '').toLowerCase();
      const cursor = String(display.cursor || '').toLowerCase();
      const elongatedRect = type === 'rect' && (
        box.width > box.height * 3 || box.height > box.width * 3
      );
      if (display.draggable && elongatedRect) {{
        bodies.push({{ display, box }});
      }} else if (display.draggable && (cursor.includes('resize') || type === 'path')) {{
        handles.push({{ display, box }});
      }} else if (display.draggable && type === 'rect') {{
        bodies.push({{ display, box }});
      }}
    }}
    bodies.sort((a, b) => b.box.width * b.box.height - a.box.width * a.box.height);

    const explicitlyHandle = target.includes('handle');
    const body = bodies[0] || null;
    const vertical = Boolean(
      (body && body.box.height > body.box.width * 2) ||
      handles.some((item) => {{
        const cursor = String((item.display && item.display.cursor) || '').toLowerCase();
        return cursor.includes('ns-resize') || cursor.includes('row-resize');
      }})
    );
    handles.sort((a, b) => vertical
      ? (a.box.y - b.box.y || a.box.x - b.box.x)
      : (a.box.x - b.box.x || a.box.y - b.box.y));
    let fullRangeFromOption = false;
    let sliderStart = null;
    let sliderEnd = null;
    try {{
      const option = chart.getOption ? chart.getOption() : {{}};
      const dataZoom = Array.isArray(option.dataZoom) ? option.dataZoom : [];
      const slider = dataZoom.find((item) => {{
        const type = String((item && item.type) || '').toLowerCase();
        const start = Number(item && item.start);
        const end = Number(item && item.end);
        return type !== 'inside' && Number.isFinite(start) && Number.isFinite(end);
      }}) || null;
      if (slider) {{
        sliderStart = Number(slider.start);
        sliderEnd = Number(slider.end);
        fullRangeFromOption = sliderStart <= 0.5 && sliderEnd >= 99.5;
      }}
    }} catch (error) {{ fullRangeFromOption = false; }}
    const bodyIsFullRange = Boolean(body && (
      fullRangeFromOption ||
      (!Number.isFinite(sliderStart) &&
        (vertical ? body.box.height >= rect.height * 0.94 : body.box.width >= rect.width * 0.94))
    ));
    if (handles.length && (explicitlyHandle || !body || bodyIsFullRange)) {{
      const handle = handles[0];
      const point = {{
        x: rect.x + handle.box.x + handle.box.width / 2,
        y: rect.y + handle.box.y + handle.box.height / 2
      }};
      const distance = Math.max(42, Math.min((vertical ? rect.height : rect.width) * 0.12, 110));
      const endpoint = vertical
        ? {{ x: point.x, y: point.y + distance }}
        : {{ x: point.x + distance, y: point.y }};
      return {{
        point,
        drag_path: [point, endpoint],
        confidence: 0.94,
        reason: bodyIsFullRange
          ? 'Resolved the actual ECharts dataZoom handle because the full-range body cannot be panned until narrowed.'
          : 'Resolved the actual ECharts dataZoom handle from its draggable ZRender hit region.'
      }};
    }}
    if (body) {{
      const point = {{
        x: rect.x + body.box.x + body.box.width / 2,
        y: rect.y + body.box.y + body.box.height / 2
      }};
      const distance = Math.max(36, Math.min((vertical ? rect.height : rect.width) * 0.08, 80));
      const direction = Number.isFinite(sliderEnd) && sliderEnd >= 99.5 && Number.isFinite(sliderStart) && sliderStart > 0.5
        ? -1
        : 1;
      const endpoint = vertical
        ? {{ x: point.x, y: point.y + direction * distance }}
        : {{ x: point.x + direction * distance, y: point.y }};
      return {{
        point,
        drag_path: [point, endpoint],
        confidence: 0.92,
        reason: 'Resolved the actual ECharts dataZoom body from its draggable ZRender hit region.'
      }};
    }}
    return null;
  }}

  function zrenderDisplayList(chart) {{
    try {{
      const zr = chart.getZr && chart.getZr();
      return zr && zr.storage && zr.storage.getDisplayList ? zr.storage.getDisplayList() : [];
    }} catch (error) {{
      return [];
    }}
  }}

  function displayHasComponent(display, mainType) {{
    let current = display;
    for (let depth = 0; current && depth < 8; depth += 1, current = current.parent) {{
      const info = current.__ecComponentInfo;
      if (info && String(info.mainType || '').toLowerCase() === String(mainType).toLowerCase()) return true;
      const eventData = current.eventData;
      if (eventData && String(eventData.componentType || '').toLowerCase() === String(mainType).toLowerCase()) return true;
    }}
    return false;
  }}

  function pointFromZrender(chart, rect, predicate) {{
    const list = zrenderDisplayList(chart);
    let best = null;
    for (const display of list) {{
      if (!display || display.ignore || display.invisible) continue;
      if (!predicate(display)) continue;
      const box = displayBoundingRect(display);
      if (!box || box.width < 2 || box.height < 2) continue;
      const point = {{ x: rect.x + box.x + box.width / 2, y: rect.y + box.y + box.height / 2 }};
      if (!pointInsideRect(point, rect)) continue;
      const area = box.width * box.height;
      if (!best || area > best.area) best = {{ point, area }};
    }}
    return best ? best.point : null;
  }}

  function displayBoundingRect(display) {{
    try {{
      const localRect = display.getBoundingRect ? display.getBoundingRect() : null;
      if (!localRect) return null;
      const transform = display.getComputedTransform ? display.getComputedTransform() : null;
      const x = Number(localRect.x || 0);
      const y = Number(localRect.y || 0);
      const width = Number(localRect.width || 0);
      const height = Number(localRect.height || 0);
      if (!transform) return {{ x, y, width, height }};
      const points = [
        [x, y],
        [x + width, y],
        [x, y + height],
        [x + width, y + height]
      ].map((point) => [
        Number(transform[0] || 0) * point[0] + Number(transform[2] || 0) * point[1] + Number(transform[4] || 0),
        Number(transform[1] || 0) * point[0] + Number(transform[3] || 0) * point[1] + Number(transform[5] || 0)
      ]);
      const xs = points.map((point) => point[0]);
      const ys = points.map((point) => point[1]);
      return {{
        x: Math.min(...xs),
        y: Math.min(...ys),
        width: Math.max(...xs) - Math.min(...xs),
        height: Math.max(...ys) - Math.min(...ys)
      }};
    }} catch (error) {{ return null; }}
  }}

  function displayText(display) {{
    const style = display && display.style ? display.style : {{}};
    return String(style.text || style.richText || display.text || '');
  }}

  function displayLooksLikeLine(display) {{
    const type = String(display.type || '').toLowerCase();
    return ['line', 'polyline', 'beziercurve', 'path'].includes(type);
  }}

  function displayLooksLikeBarMark(display) {{
    const type = String(display.type || '').toLowerCase();
    const style = display && display.style ? display.style : {{}};
    const fill = String(style.fill || '').toLowerCase();
    if (type !== 'rect') return false;
    if (display.silent || display.ignore || display.invisible) return false;
    if (!fill || fill.includes('rgba(0,0,0,0)') || fill === 'transparent') return false;
    return true;
  }}

  function displayLooksLikeDataShape(display) {{
    const type = String(display.type || '').toLowerCase();
    if (['rect', 'sector', 'circle', 'polygon', 'path', 'polyline', 'line'].includes(type)) return true;
    const style = display && display.style ? display.style : {{}};
    return Boolean(style.fill || style.stroke);
  }}

  function parallelAxisPoint(option, rect) {{
    const axes = Array.isArray(option.parallelAxis) ? option.parallelAxis : [];
    const index = Math.min(1, Math.max(0, axes.length - 1));
    const x = rect.x + rect.width * (axes.length > 1 ? (0.18 + index * 0.18) : 0.28);
    return {{ x, y: rect.y + rect.height * 0.48 }};
  }}

  function legendItemPoint(legend, rect) {{
    const orient = String(legend.orient || 'horizontal').toLowerCase();
    const left = positionToPixel(legend.left, rect.width, orient === 'vertical' ? 0.78 : 0.50);
    let top;
    if (legend.top != null) {{
      top = positionToPixel(legend.top, rect.height, orient === 'vertical' ? 0.18 : 0.11);
    }} else if (legend.bottom != null) {{
      const bottom = positionToPixel(legend.bottom, rect.height, 0.08);
      top = rect.height - bottom - Number(legend.itemHeight || 14) - 4;
    }} else {{
      top = rect.height * (orient === 'vertical' ? 0.18 : 0.88);
    }}
    const itemWidth = Number(legend.itemWidth || 25);
    const itemHeight = Number(legend.itemHeight || 14);
    return {{ x: rect.x + left + itemWidth / 2, y: rect.y + top + itemHeight / 2 }};
  }}

  function pieSlicePoint(series, rect) {{
    const center = Array.isArray(series.center) ? series.center : ['50%', '50%'];
    const radius = Array.isArray(series.radius) ? series.radius : [0, series.radius || '60%'];
    const cx = rect.x + positionToPixel(center[0], rect.width, 0.50);
    const cy = rect.y + positionToPixel(center[1], rect.height, 0.50);
    const outer = radiusToPixel(radius[radius.length - 1], Math.min(rect.width, rect.height), 0.35);
    const inner = radius.length > 1 ? radiusToPixel(radius[0], Math.min(rect.width, rect.height), 0.0) : 0;
    const r = inner ? (inner + outer) / 2 : outer * 0.65;
    const data = Array.isArray(series.data) ? series.data : [];
    const values = data.map((datum) => Number(datum && typeof datum === 'object' ? datum.value : datum) || 0);
    const total = values.reduce((sum, value) => sum + Math.max(value, 0), 0) || 1;
    const dataIndex = Math.floor(values.length / 2);
    const before = values.slice(0, dataIndex).reduce((sum, value) => sum + Math.max(value, 0), 0);
    const current = Math.max(values[dataIndex] || total, 0);
    const start = Number(series.startAngle == null ? 90 : series.startAngle);
    const clockwise = series.clockwise !== false;
    const angle = start + (clockwise ? -1 : 1) * ((before + current / 2) / total) * 360;
    const rad = angle * Math.PI / 180;
    return {{ x: cx + Math.cos(rad) * r, y: cy - Math.sin(rad) * r }};
  }}

  function positionToPixel(value, size, fallbackRatio) {{
    if (typeof value === 'number') return value;
    if (typeof value === 'string') {{
      const lower = value.toLowerCase();
      if (lower.endsWith('%')) return parseFloat(lower) / 100 * size;
      if (lower === 'left' || lower === 'top') return size * 0.08;
      if (lower === 'center' || lower === 'middle') return size * 0.50;
      if (lower === 'right' || lower === 'bottom') return size * 0.78;
      const parsed = parseFloat(lower);
      if (Number.isFinite(parsed)) return parsed;
    }}
    return size * fallbackRatio;
  }}

  function radiusToPixel(value, size, fallbackRatio) {{
    if (typeof value === 'number') return value;
    if (typeof value === 'string') {{
      if (value.endsWith('%')) return parseFloat(value) / 100 * size / 2;
      const parsed = parseFloat(value);
      if (Number.isFinite(parsed)) return parsed;
    }}
    return size * fallbackRatio;
  }}

  function pointInsideRect(point, rect) {{
    return point.x >= rect.x && point.x <= rect.x + rect.width && point.y >= rect.y && point.y <= rect.y + rect.height;
  }}

  function uniqueIndices(indices, length) {{
    const seen = new Set();
    const result = [];
    for (const index of indices) {{
      const normalized = Math.max(0, Math.min(length - 1, Number(index) || 0));
      if (!seen.has(normalized)) {{
        seen.add(normalized);
        result.push(normalized);
      }}
    }}
    return result;
  }}
}}
"""


def _geometry_target_script(target: str) -> str:
    target_json = json.dumps(target)
    return f"""
() => {{
  // INTERACTION_MINIMAL_GEOMETRY_TARGET_RESOLVER
  const target = {target_json}.toLowerCase();
  const rect = chartRect();
  if (!rect) return null;
  if (target.includes('native_back') || target.includes('breadcrumb') || target.includes('path_label')) {{
    return {{
      point: {{ x: rect.x + rect.width * 0.12, y: rect.y + rect.height * 0.10 }},
      confidence: 0.46,
      reason: 'Minimal geometry fallback for top-left navigation or breadcrumb target.'
    }};
  }}
  if (target.includes('center_back')) {{
    return {{
      point: {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.50 }},
      confidence: 0.46,
      reason: 'Minimal geometry fallback for center/back ring target.'
    }};
  }}
  if (target.includes('axis_item') || target.includes('parallel_axis') || target.includes('brush')) {{
    const point = {{ x: rect.x + rect.width * 0.32, y: rect.y + rect.height * 0.36 }};
    return {{
      point,
      drag_path: [point, {{ x: point.x, y: point.y + rect.height * 0.26 }}],
      confidence: 0.48,
      reason: 'Minimal geometry fallback for a vertical parallel-axis brush.'
    }};
  }}
  if (target.includes('legend')) {{
    return {{
      point: {{ x: rect.x + rect.width * 0.16, y: rect.y + rect.height * 0.12 }},
      confidence: 0.45,
      reason: 'Minimal geometry fallback for first legend item.'
    }};
  }}
  if (target.includes('toggle_button') || target.includes('pattern_toggle') || target.includes('duration_toggle')) {{
    return {{
      point: {{ x: rect.x + rect.width * 0.88, y: rect.y + rect.height * 0.20 }},
      confidence: 0.43,
      reason: 'Minimal geometry fallback for top-right chart toggle button target.'
    }};
  }}
  if (target.includes('seat') || target.includes('cabin')) {{
    const point = {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.50 }};
    return {{
      point,
      drag_path: [point, {{ x: point.x + rect.width * 0.12, y: point.y }}],
      confidence: 0.44,
      reason: 'Minimal geometry fallback for cabin or seat-map target.'
    }};
  }}
  if (target.includes('thumbnail') || target.includes('overview')) {{
    const point = {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.88 }};
    return {{
      point,
      drag_path: [point, {{ x: point.x + rect.width * 0.18, y: point.y }}],
      confidence: 0.48,
      reason: 'Minimal geometry fallback for thumbnail or overview window drag target.'
    }};
  }}
  if (target.includes('year') || target.includes('date') || target.includes('time_selector') || target.includes('time_window')) {{
    const point = {{ x: rect.x + rect.width * 0.50, y: rect.y + rect.height * 0.88 }};
    return {{
      point,
      drag_path: [point, {{ x: point.x + rect.width * 0.18, y: point.y }}],
      confidence: 0.48,
      reason: 'Minimal geometry fallback for time/year selector target.'
    }};
  }}
  if (target.includes('map') || target.includes('map_region')) {{
    const canvases = Array.from(document.querySelectorAll('canvas'));
    let hitTest = null;
    try {{
      hitTest = typeof globalThis.findFeatureAt === 'function' ? globalThis.findFeatureAt : null;
    }} catch (error) {{ hitTest = null; }}
    if (hitTest) {{
      const ratios = [
        [0.50, 0.50], [0.44, 0.46], [0.56, 0.46], [0.40, 0.54], [0.60, 0.54],
        [0.48, 0.38], [0.52, 0.62], [0.34, 0.48], [0.66, 0.48]
      ];
      for (const canvas of canvases) {{
        const canvasRect = canvas.getBoundingClientRect();
        if (!canvasRect || canvasRect.width < 80 || canvasRect.height < 80) continue;
        for (const ratio of ratios) {{
          const point = {{
            x: canvasRect.x + canvasRect.width * ratio[0],
            y: canvasRect.y + canvasRect.height * ratio[1]
          }};
          try {{
            if (hitTest(point.x, point.y)) {{
              return {{
                point,
                confidence: 0.92,
                reason: 'Resolved a custom-canvas map region using the page hit-test function.'
              }};
            }}
          }} catch (error) {{}}
        }}
      }}
    }}
  }}
  if (
    target.includes('line') ||
    target.includes('bar') ||
    target.includes('point') ||
    target.includes('item') ||
    target.includes('canvas') ||
    target.includes('chart_area') ||
    target.includes('radar') ||
    target.includes('funnel') ||
    target.includes('segment') ||
    target.includes('tile') ||
    target.includes('heatmap') ||
    target.includes('cell') ||
    target.includes('node') ||
    target.includes('map') ||
    target.includes('region_arc') ||
    target.includes('chord') ||
    target.includes('ribbon')
  ) {{
    return {{
      point: {{ x: rect.x + rect.width * 0.55, y: rect.y + rect.height * 0.50 }},
      confidence: 0.44,
      reason: 'Minimal geometry fallback for chart-internal mark target.'
    }};
  }}
  return null;

  function chartRect() {{
    const elements = Array.from(document.querySelectorAll('canvas,svg,[id*=chart],[class*=chart]'));
    let best = null;
    for (const el of elements) {{
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 80 || rect.height < 80) continue;
      const style = window.getComputedStyle(el);
      if (!style || style.display === 'none' || style.visibility === 'hidden') continue;
      const area = rect.width * rect.height;
      if (!best || area > best.area) best = {{ rect, area }};
    }}
    if (best) return best.rect;
    return {{ x: 0, y: 0, width: window.innerWidth || 1200, height: window.innerHeight || 900 }};
  }}
}}
"""

_INTERACTION_STATE_SCRIPT = r"""
() => {
  const elements = Array.from(document.querySelectorAll('*'));
  const options = [];
  const legendSelected = {};
  const dataZoom = [];
  const hierarchyRoots = [];
  const timelines = [];
  const visualMapSelections = [];
  const viewStates = [];
  const graphicText = [];
  const collectGraphicText = (value, depth = 0) => {
    if (value == null || depth > 8) return;
    if (Array.isArray(value)) {
      value.forEach((item) => collectGraphicText(item, depth + 1));
      return;
    }
    if (typeof value !== 'object') return;
    if (value.style && typeof value.style.text === 'string' && value.style.text.trim()) {
      graphicText.push(value.style.text.trim());
    }
    Object.values(value).forEach((item) => collectGraphicText(item, depth + 1));
  };
  if (window.echarts && window.echarts.getInstanceByDom) {
    for (const el of elements) {
      try {
        const instance = window.echarts.getInstanceByDom(el);
        if (instance) {
          const option = instance.getOption();
          collectGraphicText(option.graphic || []);
          options.push({
            legend: option.legend || [],
            dataZoom: option.dataZoom || [],
            visualMap: option.visualMap || [],
            seriesCount: Array.isArray(option.series) ? option.series.length : 0
          });
          const legends = Array.isArray(option.legend) ? option.legend : [option.legend || {}];
          for (const legend of legends) {
            Object.assign(legendSelected, legend && legend.selected ? legend.selected : {});
          }
          const zooms = Array.isArray(option.dataZoom) ? option.dataZoom : (option.dataZoom ? [option.dataZoom] : []);
          for (const zoom of zooms) {
            dataZoom.push({ start: zoom.start, end: zoom.end, startValue: zoom.startValue, endValue: zoom.endValue });
          }
          const timelineOptions = Array.isArray(option.timeline) ? option.timeline : (option.timeline ? [option.timeline] : []);
          for (const timeline of timelineOptions) {
            timelines.push({
              currentIndex: timeline.currentIndex,
              autoPlay: timeline.autoPlay,
              playInterval: timeline.playInterval,
              dataLength: Array.isArray(timeline.data) ? timeline.data.length : 0
            });
          }
          const visualMaps = Array.isArray(option.visualMap) ? option.visualMap : (option.visualMap ? [option.visualMap] : []);
          for (const visualMap of visualMaps) {
            visualMapSelections.push({
              type: visualMap.type,
              range: Array.isArray(visualMap.range) ? visualMap.range : null,
              selected: visualMap.selected && typeof visualMap.selected === 'object' ? visualMap.selected : null
            });
          }
          const seriesOptions = Array.isArray(option.series) ? option.series : [];
          for (let seriesIndex = 0; seriesIndex < seriesOptions.length; seriesIndex += 1) {
            const series = seriesOptions[seriesIndex] || {};
            const type = String(series.type || '').toLowerCase();
            if (!['map', 'graph', 'lines', 'scatter'].includes(type)) continue;
            viewStates.push({
              seriesIndex,
              type,
              zoom: series.zoom,
              scaleLimit: series.scaleLimit || null,
              center: Array.isArray(series.center) ? series.center : null,
              layoutCenter: Array.isArray(series.layoutCenter) ? series.layoutCenter : null
            });
          }
          try {
            const seriesModels = instance.getModel && instance.getModel().getSeries ? instance.getModel().getSeries() : [];
            for (const seriesModel of seriesModels) {
              if (!seriesModel || typeof seriesModel.getViewRoot !== 'function') continue;
              const root = seriesModel.getViewRoot();
              if (!root) continue;
              const raw = root.getModel && root.getModel().option || {};
              hierarchyRoots.push({
                seriesIndex: seriesModel.seriesIndex,
                type: seriesModel.subType,
                id: raw.id || root.name || '',
                name: raw.name || root.name || '',
                depth: Number(root.depth || 0)
              });
            }
          } catch (error) {}
        }
      } catch (error) {}
    }
  }
  const tooltipText = Array.from(document.querySelectorAll('*'))
    .filter((el) => {
      const style = window.getComputedStyle(el);
      return style && style.display !== 'none' && style.visibility !== 'hidden';
    })
    .map((el) => el.innerText || '')
    .filter((text) => text.trim())
    .join('\n')
    .slice(0, 4000);
  const chartEl = document.querySelector('#chart') || document.querySelector('canvas') || document.querySelector('svg');
  const rect = chartEl ? chartEl.getBoundingClientRect() : { width: 0, height: 0 };
  const chartStyle = chartEl ? window.getComputedStyle(chartEl) : null;
  const controls = {};
  Array.from(document.querySelectorAll('input,select,textarea,button')).slice(0, 100).forEach((el, index) => {
    const key = el.id || el.getAttribute('name') || el.getAttribute('aria-label') || `${el.tagName.toLowerCase()}_${index}`;
    controls[key] = el.tagName === 'BUTTON'
      ? {
          text: (el.innerText || el.textContent || '').trim().slice(0, 200),
          ariaPressed: el.getAttribute('aria-pressed'),
          disabled: Boolean(el.disabled)
        }
      : ('value' in el ? el.value : (el.innerText || '').trim().slice(0, 200));
  });
  const navigationReady = Array.from(document.querySelectorAll(
    'button,[role="button"],a,[aria-label],[title],[data-action],[class*="back" i],[id*="back" i]'
  )).some((el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    if ('disabled' in el && el.disabled) return false;
    const text = (el.innerText || el.textContent || '').trim().toLowerCase();
    const meta = [el.id || '', el.getAttribute('class') || '', el.getAttribute('aria-label') || '', el.getAttribute('title') || '']
      .join(' ').toLowerCase();
    return /^(back|go back|up|home|return|previous|\u2190|\u8fd4\u56de|\u4e0a\u4e00\u7ea7)$/i.test(text)
      || /\b(back|return|previous|home)\b/i.test(meta)
      || meta.includes('\u8fd4\u56de');
  });
  return {
    visible_text: document.body ? document.body.innerText : '',
    overlay_text: tooltipText,
    chart_options: options,
    chart_count: options.length,
    canvas_count: document.querySelectorAll('canvas').length,
    svg_count: document.querySelectorAll('svg').length,
    container: {
      visible: !!chartEl && rect.width > 0 && rect.height > 0 && (!chartStyle || chartStyle.display !== 'none' && chartStyle.visibility !== 'hidden'),
      width: rect.width,
      height: rect.height
    },
    legend_selected: legendSelected,
    data_zoom: dataZoom,
    timelines,
    visual_map_selections: visualMapSelections,
    view_states: viewStates,
    hierarchy_roots: hierarchyRoots,
    graphic_text: graphicText,
    navigation_ready: navigationReady,
    interaction_event: window.__chartbenchInteractionProbe
      ? window.__chartbenchInteractionProbe.lastEvent
      : null,
    interaction_events: window.__chartbenchInteractionProbe
      ? window.__chartbenchInteractionProbe.events
      : [],
    controls,
    active_element: document.activeElement ? document.activeElement.tagName : null
  };
}
"""
