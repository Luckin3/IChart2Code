from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Protocol

from chartbench_factory.evaluation.executability import _remote_blocking_route, _safe_wait, _safe_wait_for_load_state
from chartbench_factory.evaluation.interaction_correctness import (
    InteractionCorrectnessEvaluator,
    _screenshot,
    _snapshot_interaction_state,
)
from chartbench_factory.seeds.derived_candidate_renderer import _launch_browser, _resolve_browser_executable_path

from .evidence import EvidenceRegistry, interaction_evidence_id


class RuntimeSession(Protocol):
    def default_snapshot(self) -> dict[str, Any]: ...
    def execute(self, action: dict[str, Any], *, evidence_prefix: str) -> dict[str, Any]: ...
    def close(self) -> None: ...


class RuntimeEvidenceCollector:
    def __init__(self, *, session_factory: Callable[[], RuntimeSession]) -> None:
        self.session_factory = session_factory

    def collect(self, *, task_id: str, candidate_sha256: str,
                compiled_actions: list[dict[str, Any]]) -> dict[str, Any]:
        default_session = self.session_factory()
        try:
            default_snapshot = default_session.default_snapshot()
        finally:
            default_session.close()
        checks = []
        for session_index, compiled in enumerate(compiled_actions, start=1):
            session = self.session_factory()
            try:
                if compiled["kind"] == "single":
                    check = self._single(session, compiled, session_index)
                else:
                    check = self._sequence(session, compiled, session_index)
            finally:
                session.close()
            reset_session = self.session_factory()
            try:
                check["reset_snapshot"] = reset_session.default_snapshot()
            finally:
                reset_session.close()
            checks.append(check)
        return {"task_id": task_id, "candidate_sha256": candidate_sha256,
                "default_snapshot": default_snapshot, "checks": checks}

    @staticmethod
    def _single(session: RuntimeSession, compiled: dict[str, Any], session_index: int) -> dict[str, Any]:
        check_id = compiled["check_id"]
        result = session.execute(compiled["action"], evidence_prefix=f"interaction.{check_id}")
        return {"check_id": check_id, "kind": "single", "session_index": session_index, **result}

    @staticmethod
    def _sequence(session: RuntimeSession, compiled: dict[str, Any], session_index: int) -> dict[str, Any]:
        check_id = compiled["check_id"]
        steps = []
        stopped = False
        for index, action in enumerate(compiled["actions"], start=1):
            if stopped:
                result = {"status": "not_executed", "reason": "prior_sequence_step_failed"}
            else:
                result = session.execute(action, evidence_prefix=f"interaction.{check_id}.step.{index:02d}")
                stopped = result.get("status") != "captured"
            steps.append({"step_index": index, **result})
        return {"check_id": check_id, "kind": "sequence", "session_index": session_index, "steps": steps}


class PlaywrightRuntimeEvidenceBackend:
    def __init__(
        self,
        *,
        repo_root: str | Path,
        playwright_factory: Callable[[], Any] | None = None,
        browser_executable_path: str | Path | None = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.playwright_factory = playwright_factory or _default_playwright_factory
        self.browser_executable_path = _resolve_browser_executable_path(browser_executable_path)
        self.executor = InteractionCorrectnessEvaluator(
            repo_root=self.repo_root,
            browser_executable_path=self.browser_executable_path,
            gui_agent_resolver=None,
        )

    def collect(
        self,
        *,
        task: dict[str, Any],
        candidate_path: str | Path,
        output_dir: str | Path,
        compiled_actions: list[dict[str, Any]],
        candidate_sha256: str,
        stage: str,
    ) -> dict[str, Any]:
        if stage not in {"initial", "final"}:
            raise ValueError(f"invalid_evidence_stage: {stage}")
        candidate_path = Path(candidate_path)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        task_id = str(task["task_id"])
        viewport = task.get("viewport") or {"width": 1200, "height": 900}
        remote_requests: list[str] = []
        console_errors: list[str] = []
        page_errors: list[str] = []
        checks: list[dict[str, Any]] = []
        default_snapshot: dict[str, Any] = {}
        default_path = output_dir / f"{task_id}_default.png"
        fatal_error: str | None = None
        try:
            with self.playwright_factory() as playwright:
                browser = _launch_browser(playwright.chromium, browser_executable_path=self.browser_executable_path)
                default_page = self._new_page(
                    browser, candidate_path, viewport, remote_requests, console_errors, page_errors
                )
                default_snapshot = _snapshot_interaction_state(default_page)
                _screenshot(default_page, default_path)
                _close_page(default_page)
                for compiled in compiled_actions:
                    page = self._new_page(
                        browser, candidate_path, viewport, remote_requests, console_errors, page_errors
                    )
                    if compiled["kind"] == "single":
                        check = self._execute_single(page, task, candidate_path, output_dir, compiled)
                    else:
                        check = self._execute_sequence(page, task, candidate_path, output_dir, compiled)
                    _close_page(page)
                    error_counts_before_reset = (len(remote_requests), len(console_errors), len(page_errors))
                    reset_page = self._new_page(
                        browser, candidate_path, viewport, remote_requests, console_errors, page_errors
                    )
                    reset_path = output_dir / f"{task_id}_{compiled['check_id']}_reset.png"
                    reset_snapshot = _snapshot_interaction_state(reset_page)
                    _screenshot(reset_page, reset_path)
                    _close_page(reset_page)
                    check["reset_snapshot"] = reset_snapshot
                    check["reset_screenshot"] = str(reset_path)
                    check["reset_runtime_ok"] = (
                        error_counts_before_reset == (len(remote_requests), len(console_errors), len(page_errors))
                        and _default_state_usable(reset_snapshot)
                    )
                    check["reset_matches_default"] = (
                        check["reset_runtime_ok"]
                        and _normalized_default_state(reset_snapshot) == _normalized_default_state(default_snapshot)
                    )
                    checks.append(check)
                browser.close()
        except Exception as exc:  # pragma: no cover - real browser failures are environment-dependent.
            fatal_error = f"{type(exc).__name__}: {exc}"
            checks = _fatal_checks(compiled_actions, fatal_error)

        registry = self._build_registry(
            task_id=task_id,
            candidate_sha256=candidate_sha256,
            stage=stage,
            default_path=default_path,
            checks=checks,
            output_dir=output_dir,
            fatal_error=fatal_error,
        )
        return {
            "task_id": task_id,
            "candidate_sha256": candidate_sha256,
            "stage": stage,
            "default_snapshot": default_snapshot,
            "checks": checks,
            "remote_requests": remote_requests,
            "console_errors": console_errors,
            "page_errors": page_errors,
            "fatal_error": fatal_error,
            "evidence_registry": registry,
        }

    def _new_page(self, browser, candidate_path: Path, viewport: dict[str, int],
                  remote_requests: list[str], console_errors: list[str], page_errors: list[str]):
        page = browser.new_page(viewport=viewport)
        if hasattr(page, "on"):
            page.on("console", lambda msg: _collect_console_error(msg, console_errors))
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        if hasattr(page, "route"):
            page.route("**/*", _remote_blocking_route(remote_requests))
        page.goto(candidate_path.resolve().as_uri(), wait_until="load", timeout=15000)
        _safe_wait_for_load_state(page)
        _safe_wait(page, 350)
        return page

    def _execute_single(self, page, task: dict[str, Any], candidate_path: Path,
                        output_dir: Path, compiled: dict[str, Any]) -> dict[str, Any]:
        detail = self.executor.execute_semantic_action(
            page=page,
            task=task,
            check_id=compiled["check_id"],
            action=compiled["action"],
            candidate_html_path=candidate_path,
            output_dir=output_dir,
        )
        return {"check_id": compiled["check_id"], "kind": "single", **_normalize_action_detail(detail)}

    def _execute_sequence(self, page, task: dict[str, Any], candidate_path: Path,
                          output_dir: Path, compiled: dict[str, Any]) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        stopped = False
        for step_index, action in enumerate(compiled["actions"], start=1):
            if stopped:
                detail = {"status": "not_executed", "reason": "prior_sequence_step_failed"}
            else:
                raw = self.executor.execute_semantic_action(
                    page=page,
                    task=task,
                    check_id=compiled["check_id"],
                    action=action,
                    candidate_html_path=candidate_path,
                    output_dir=output_dir,
                    evidence_label=f"{compiled['check_id']}_step_{step_index:02d}",
                )
                detail = _normalize_action_detail(raw)
                stopped = detail["status"] != "captured"
            steps.append({"step_index": step_index, **detail})
        return {"check_id": compiled["check_id"], "kind": "sequence", "steps": steps}

    def _build_registry(self, *, task_id: str, candidate_sha256: str, stage: str,
                        default_path: Path, checks: list[dict[str, Any]], output_dir: Path,
                        fatal_error: str | None) -> dict[str, dict[str, Any]]:
        registry = EvidenceRegistry(candidate_sha256=candidate_sha256, task_id=task_id)
        render_id = f"render.{stage}.default"
        if default_path.is_file():
            registry.add(render_id, status="captured", path=default_path)
        else:
            registry.add(render_id, status="not_captured", reason=fatal_error or "default screenshot unavailable")
        for check in checks:
            check_id = check["check_id"]
            if check["kind"] == "single":
                self._add_action_records(registry, check_id, check, output_dir=output_dir)
            else:
                for step in check["steps"]:
                    self._add_action_records(
                        registry, check_id, step, output_dir=output_dir, step_index=int(step["step_index"])
                    )
            reset_id = interaction_evidence_id(check_id, "reset")
            reset_path = Path(str(check.get("reset_screenshot") or ""))
            if reset_path.is_file():
                registry.add(reset_id, status="captured", path=reset_path,
                             metadata={"matches_default": check.get("reset_matches_default"),
                                       "runtime_ok": check.get("reset_runtime_ok")})
            else:
                registry.add(reset_id, status="not_captured", reason=fatal_error or "reset screenshot unavailable")
        return registry.as_dict()

    def _add_action_records(self, registry: EvidenceRegistry, check_id: str, detail: dict[str, Any],
                            *, output_dir: Path, step_index: int | None = None) -> None:
        status = str(detail.get("status") or "not_captured")
        reason = str(detail.get("reason") or detail.get("error") or status)
        prefix = f"{check_id}_step_{step_index:02d}" if step_index is not None else check_id
        resolution = detail.get("target_resolution")
        resolution_id = interaction_evidence_id(check_id, "resolution", step_index=step_index)
        if resolution and status != "not_executed":
            resolution_path = output_dir / f"{prefix}_resolution.json"
            _write_json(resolution_path, {"target_resolution": resolution,
                                          "attempts": detail.get("resolution_attempts") or []})
            if status == "unresolved":
                registry.add(resolution_id, status="unresolved", reason=reason,
                             metadata={"artifact_path": str(resolution_path)})
            else:
                registry.add(resolution_id, status="captured", path=resolution_path)
        else:
            record_status = status if status in {"unresolved", "execution_failed", "not_executed"} else "not_captured"
            registry.add(resolution_id, status=record_status, reason=reason)
        trace_id = interaction_evidence_id(check_id, "trace", step_index=step_index)
        if "action_trace" in detail and status != "not_executed":
            trace_path = output_dir / f"{prefix}_trace.json"
            _write_json(trace_path, detail.get("action_trace") or [])
            registry.add(trace_id, status="captured", path=trace_path)
        else:
            record_status = status if status in {"unresolved", "execution_failed", "not_executed"} else "not_captured"
            registry.add(trace_id, status=record_status, reason=reason)
        for suffix, key in (("before", "before_screenshot"), ("after", "after_screenshot")):
            evidence_id = interaction_evidence_id(check_id, suffix, step_index=step_index)
            path = _resolve_evidence_path(detail.get(key), self.repo_root)
            if path and path.is_file():
                registry.add(evidence_id, status="captured", path=path)
            else:
                record_status = status if status in {"unresolved", "execution_failed", "not_executed"} else "not_captured"
                registry.add(evidence_id, status=record_status, reason=reason)


def _normalize_action_detail(detail: dict[str, Any]) -> dict[str, Any]:
    raw_status = str(detail.get("status") or "")
    status = {"performed": "captured", "failed": "execution_failed"}.get(raw_status, raw_status)
    allowed = {"captured", "unresolved", "execution_failed", "not_executed", "not_captured"}
    if status not in allowed:
        status = "not_captured"
    result = dict(detail)
    result["status"] = status
    if status != "captured" and not result.get("reason"):
        result["reason"] = str(result.get("error") or status)
    return result


def _fatal_checks(compiled_actions: list[dict[str, Any]], reason: str) -> list[dict[str, Any]]:
    checks = []
    for compiled in compiled_actions:
        if compiled["kind"] == "single":
            checks.append({"check_id": compiled["check_id"], "kind": "single",
                           "status": "execution_failed", "reason": reason})
        else:
            steps = [
                {"step_index": index, "status": "execution_failed" if index == 1 else "not_executed",
                 "reason": reason}
                for index, _action in enumerate(compiled["actions"], start=1)
            ]
            checks.append({"check_id": compiled["check_id"], "kind": "sequence", "steps": steps})
    return checks


def _normalized_default_state(snapshot: dict[str, Any]) -> dict[str, Any]:
    container = snapshot.get("container") or {}
    options = snapshot.get("chart_options") or []
    return {
        "chart_count": snapshot.get("chart_count", len(options)),
        "container": {"visible": container.get("visible"), "width": container.get("width"),
                      "height": container.get("height")},
        "legend_selected": snapshot.get("legend_selected") or _legend_selected_from_options(options),
        "data_zoom": snapshot.get("data_zoom") or _data_zoom_from_options(options),
        "controls": snapshot.get("controls") or {},
    }


def _legend_selected_from_options(options: list[Any]) -> dict[str, Any]:
    selected: dict[str, Any] = {}
    for option in options:
        if not isinstance(option, dict):
            continue
        legends = option.get("legend") or []
        legends = legends if isinstance(legends, list) else [legends]
        for legend in legends:
            if isinstance(legend, dict) and isinstance(legend.get("selected"), dict):
                selected.update(legend["selected"])
    return selected


def _data_zoom_from_options(options: list[Any]) -> list[Any]:
    result: list[Any] = []
    for option in options:
        if not isinstance(option, dict):
            continue
        zoom = option.get("dataZoom") or []
        result.extend(zoom if isinstance(zoom, list) else [zoom])
    return result


def _default_state_usable(snapshot: dict[str, Any]) -> bool:
    normalized = _normalized_default_state(snapshot)
    container = normalized["container"]
    chart_count = int(normalized["chart_count"] or 0)
    visible_chart = chart_count > 0 or int(snapshot.get("canvas_count") or 0) > 0 or int(snapshot.get("svg_count") or 0) > 0
    return bool(container.get("visible") and float(container.get("width") or 0) > 10
                and float(container.get("height") or 0) > 10 and visible_chart)


def _resolve_evidence_path(value: Any, repo_root: Path) -> Path | None:
    if not value:
        return None
    path = Path(str(value))
    return path if path.is_absolute() else repo_root / path


def _collect_console_error(message: Any, output: list[str]) -> None:
    if getattr(message, "type", None) == "error":
        output.append(str(getattr(message, "text", "")))


def _close_page(page: Any) -> None:
    close = getattr(page, "close", None)
    if callable(close):
        close()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def _default_playwright_factory():
    from playwright.sync_api import sync_playwright
    return sync_playwright()
