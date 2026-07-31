from __future__ import annotations

import csv
import json
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any, Iterable

from chartbench_factory.evaluation.auxiliary_metrics import (
    OcrBackend,
    compute_ocr_text_similarity_metrics,
    compute_ssim,
)
from chartbench_factory.evaluation.benchmark_evaluator import resolve_candidate_html
from chartbench_factory.evaluation.executability import ExecutabilityEvaluator
from chartbench_factory.seeds.derived_candidate_renderer import (
    _launch_browser,
    _resolve_browser_executable_path,
)


DEFAULT_VIEWPORT = {"width": 1200, "height": 900}


@dataclass(frozen=True)
class AuxiliaryBatchConfig:
    repo_root: Path
    tasks_dir: Path
    canonical_root: Path
    candidate_root: Path
    out_dir: Path
    model: str
    baseline: str
    reference_implementations_root: Path | None = None
    task_ids: tuple[str, ...] | None = None
    seeds: tuple[str, ...] = ()
    limit: int | None = None
    candidate_filename: str = "candidate.html"


def run_auxiliary_batch(config: AuxiliaryBatchConfig) -> dict[str, Any]:
    started = time.time()
    config.out_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir = config.out_dir / "evidence"
    crop_dir = config.out_dir / "crops"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    crop_dir.mkdir(parents=True, exist_ok=True)

    tasks = _load_tasks(config)
    evaluator = ExecutabilityEvaluator()
    ocr_reader = OcrBackend()
    rows: list[dict[str, Any]] = []

    for index, task in enumerate(tasks, 1):
        rows.append(
            _evaluate_exec_and_ocr(
                config=config,
                task=task,
                executability=evaluator,
                ocr_reader=ocr_reader,
                evidence_dir=evidence_dir,
            )
        )
        if index % 25 == 0 or index == len(tasks):
            _write_task_scores(config.out_dir / "auxiliary_task_scores.partial.csv", rows)
            print(
                f"AUX_EXEC_PROGRESS {config.model} {config.baseline} {index}/{len(tasks)} "
                f"elapsed={time.time() - started:.1f}s",
                flush=True,
            )

    with _browser_session() as browser:
        context = browser.new_context(viewport=DEFAULT_VIEWPORT, device_scale_factor=1)
        for index, row in enumerate(rows, 1):
            if row["exec_passed"]:
                container = _compute_gated_container_ssim(
                    context=context,
                    reference_html=Path(row["reference_html"]) if row["reference_html"] else None,
                    candidate_html=Path(row["candidate_html"]),
                    task_id=str(row["task_id"]),
                    crop_dir=crop_dir,
                )
                row["gated_container_ssim"] = container["gated_container_ssim"]
                row["container_status"] = container["container_status"]
                row["container_reason"] = container["container_reason"]
                row["candidate_crop"] = _relpath(container["candidate_crop"], config.repo_root) if container["candidate_crop"] else ""
                row["reference_crop"] = _relpath(container["reference_crop"], config.repo_root) if container["reference_crop"] else ""
            if index % 25 == 0 or index == len(rows):
                _write_task_scores(config.out_dir / "auxiliary_task_scores.partial.csv", rows)
                print(
                    f"AUX_CONTAINER_PROGRESS {config.model} {config.baseline} {index}/{len(rows)} "
                    f"elapsed={time.time() - started:.1f}s",
                    flush=True,
                )
        context.close()

    csv_path = config.out_dir / "auxiliary_task_scores.csv"
    _write_task_scores(csv_path, rows)
    summary = summarize_rows(
        rows,
        model=config.model,
        baseline=config.baseline,
        csv_path=_relpath(csv_path, config.repo_root),
        elapsed_seconds=time.time() - started,
    )
    (config.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"AUX_DONE {config.model} {config.baseline} "
        f"exec={summary['executability_passed']}/{summary['task_count']} "
        f"ocrF1={summary['ocr_token_f1_mean']:.4f} "
        f"ocrEdit={summary['ocr_normalized_edit_similarity_mean']:.4f} "
        f"gatedContainerSSIM={summary['gated_container_ssim_mean']:.4f}",
        flush=True,
    )
    return summary


def summarize_rows(
    rows: list[dict[str, Any]],
    *,
    model: str,
    baseline: str,
    csv_path: str,
    elapsed_seconds: float,
) -> dict[str, Any]:
    return {
        "model": model,
        "baseline": baseline,
        "task_count": len(rows),
        "executability_passed": sum(1 for row in rows if row["exec_passed"]),
        "executability_failed": sum(1 for row in rows if not row["exec_passed"]),
        "ocr_ok": sum(1 for row in rows if row["ocr_status"] == "ok"),
        "container_ok": sum(1 for row in rows if row["container_status"] == "ok"),
        "container_viewport_fallback": sum(1 for row in rows if row["container_status"] == "viewport_fallback"),
        "ocr_token_f1_mean": _mean(rows, "ocr_token_f1"),
        "ocr_normalized_edit_similarity_mean": _mean(rows, "ocr_normalized_edit_similarity"),
        "gated_container_ssim_mean": _mean(rows, "gated_container_ssim"),
        "csv_path": csv_path,
        "elapsed_seconds": elapsed_seconds,
    }


def _evaluate_exec_and_ocr(
    *,
    config: AuxiliaryBatchConfig,
    task: dict[str, Any],
    executability: ExecutabilityEvaluator,
    ocr_reader: OcrBackend,
    evidence_dir: Path,
) -> dict[str, Any]:
    task_id = str(task["task_id"])
    candidate_html = resolve_candidate_html(config.candidate_root, task_id, filename=config.candidate_filename)
    reference_html = _canonical_html_path(
        config.reference_implementations_root or config.canonical_root,
        task_id,
    )
    reference_screenshot = config.canonical_root / task_id / "reference.png"
    exec_screenshot = evidence_dir / f"{task_id}_default.png"

    if not candidate_html.is_file():
        return _zero_row(config, task_id, "candidate_html_missing", candidate_html, reference_html, reference_screenshot)

    exec_result = executability.evaluate(
        html_path=candidate_html,
        viewport=task.get("viewport") or DEFAULT_VIEWPORT,
        screenshot_path=exec_screenshot,
    )
    if not exec_result.get("passed"):
        return _zero_row(
            config,
            task_id,
            "executability_gate_failed",
            candidate_html,
            reference_html,
            reference_screenshot,
            exec_result=exec_result,
            exec_screenshot=exec_screenshot,
        )

    ocr = _compute_ocr_metrics(reference_screenshot=reference_screenshot, candidate_screenshot=exec_screenshot, ocr_reader=ocr_reader)
    return {
        "model": config.model,
        "baseline": config.baseline,
        "task_id": task_id,
        "exec_passed": True,
        "failed_checks": "",
        "ocr_token_f1": ocr["ocr_token_f1"],
        "ocr_normalized_edit_similarity": ocr["ocr_normalized_edit_similarity"],
        "ocr_status": ocr["ocr_status"],
        "gated_container_ssim": 0.0,
        "container_status": "pending",
        "container_reason": "",
        "candidate_html": _relpath(candidate_html, config.repo_root),
        "reference_html": _relpath(reference_html, config.repo_root) if reference_html and reference_html.is_file() else "",
        "exec_screenshot": _relpath(exec_screenshot, config.repo_root) if exec_screenshot.is_file() else "",
        "reference_screenshot": _relpath(reference_screenshot, config.repo_root) if reference_screenshot.is_file() else "",
        "candidate_crop": "",
        "reference_crop": "",
        "reason": "",
    }


def _compute_ocr_metrics(*, reference_screenshot: Path, candidate_screenshot: Path, ocr_reader: OcrBackend) -> dict[str, Any]:
    if not reference_screenshot.is_file() or not candidate_screenshot.is_file():
        return {
            "ocr_token_f1": 0.0,
            "ocr_normalized_edit_similarity": 0.0,
            "ocr_status": "failed",
        }
    try:
        metrics = compute_ocr_text_similarity_metrics(reference_screenshot, candidate_screenshot, ocr_reader)
    except Exception as exc:
        return {
            "ocr_token_f1": 0.0,
            "ocr_normalized_edit_similarity": 0.0,
            "ocr_status": f"failed: {exc}",
        }
    return {
        "ocr_token_f1": float(metrics["ocr_token_f1"]["value"]),
        "ocr_normalized_edit_similarity": float(metrics["ocr_normalized_edit_similarity"]["value"]),
        "ocr_status": "ok",
    }


def _compute_gated_container_ssim(*, context, reference_html: Path | None, candidate_html: Path, task_id: str, crop_dir: Path) -> dict[str, Any]:
    if reference_html is None or not reference_html.is_file():
        return _container_result(0.0, "failed", "reference_html_missing", None, None)
    page = context.new_page()
    reference_container = crop_dir / f"{task_id}_reference_container.png"
    candidate_container = crop_dir / f"{task_id}_candidate_container.png"
    reference_viewport = crop_dir / f"{task_id}_reference_viewport.png"
    candidate_viewport = crop_dir / f"{task_id}_candidate_viewport.png"
    try:
        try:
            _capture_container(page, reference_html, reference_container)
            _capture_container(page, candidate_html, candidate_container)
            return _container_result(
                compute_ssim(reference_container, candidate_container),
                "ok",
                "",
                reference_container,
                candidate_container,
            )
        except Exception as exc:
            _capture_viewport(page, reference_html, reference_viewport)
            _capture_viewport(page, candidate_html, candidate_viewport)
            return _container_result(
                compute_ssim(reference_viewport, candidate_viewport),
                "viewport_fallback",
                f"container_capture_failed: {exc}",
                reference_viewport,
                candidate_viewport,
            )
    except Exception as exc:
        return _container_result(0.0, "failed", str(exc), None, None)
    finally:
        page.close()


def _container_result(score: float, status: str, reason: str, reference_crop: Path | None, candidate_crop: Path | None) -> dict[str, Any]:
    return {
        "gated_container_ssim": float(score),
        "container_status": status,
        "container_reason": reason,
        "reference_crop": reference_crop,
        "candidate_crop": candidate_crop,
    }


def _zero_row(
    config: AuxiliaryBatchConfig,
    task_id: str,
    reason: str,
    candidate_html: Path | None,
    reference_html: Path | None,
    reference_screenshot: Path | None,
    *,
    exec_result: dict[str, Any] | None = None,
    exec_screenshot: Path | None = None,
) -> dict[str, Any]:
    return {
        "model": config.model,
        "baseline": config.baseline,
        "task_id": task_id,
        "exec_passed": False,
        "failed_checks": ",".join(exec_result.get("failed_checks", [])) if exec_result else reason,
        "ocr_token_f1": 0.0,
        "ocr_normalized_edit_similarity": 0.0,
        "ocr_status": "failed",
        "gated_container_ssim": 0.0,
        "container_status": "failed",
        "container_reason": reason,
        "candidate_html": _relpath(candidate_html, config.repo_root) if candidate_html else "",
        "reference_html": _relpath(reference_html, config.repo_root) if reference_html and reference_html.is_file() else "",
        "exec_screenshot": _relpath(exec_screenshot, config.repo_root) if exec_screenshot and exec_screenshot.is_file() else "",
        "reference_screenshot": _relpath(reference_screenshot, config.repo_root) if reference_screenshot and reference_screenshot.is_file() else "",
        "candidate_crop": "",
        "reference_crop": "",
        "reason": reason,
    }


def _capture_container(page, html_path: Path, output_path: Path) -> None:
    page.goto(html_path.resolve().as_uri(), wait_until="networkidle", timeout=20000)
    page.wait_for_timeout(500)
    handle = page.evaluate_handle(
        """
        () => {
          const selectors = [
            '#chart', '#main', '#container', '#vis', '#visualization',
            '.chart', '.echarts', '.visualization', '[data-chart]',
            '[_echarts_instance_]', 'canvas', 'svg'
          ];
          const candidates = [];
          const add = (el, selector) => {
            if (!el || !(el instanceof Element)) return;
            const rect = el.getBoundingClientRect();
            const style = window.getComputedStyle(el);
            if (rect.width < 80 || rect.height < 80) return;
            if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity || 1) === 0) return;
            const viewportArea = window.innerWidth * window.innerHeight;
            const area = rect.width * rect.height;
            const strongChartSignal = selectors.includes(selector);
            if (!strongChartSignal && area > viewportArea * 0.98) return;
            candidates.push({ el, area });
          };
          for (const selector of selectors) document.querySelectorAll(selector).forEach((el) => add(el, selector));
          document.querySelectorAll('div, section, main').forEach((el) => {
            if (el.querySelector('canvas, svg, [_echarts_instance_]')) add(el, 'ancestor-with-chart-child');
          });
          candidates.sort((a, b) => b.area - a.area);
          return candidates.length ? candidates[0].el : null;
        }
        """
    )
    element = handle.as_element()
    if element is None:
        raise RuntimeError("no_visible_chart_container")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    element.screenshot(path=str(output_path))


def _capture_viewport(page, html_path: Path, output_path: Path) -> None:
    page.goto(html_path.resolve().as_uri(), wait_until="networkidle", timeout=20000)
    page.wait_for_timeout(500)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(output_path), full_page=False)


def _load_tasks(config: AuxiliaryBatchConfig) -> list[dict[str, Any]]:
    seed_filter = set(config.seeds)
    task_filter = set(config.task_ids or ())
    records: list[dict[str, Any]] = []
    for path in sorted(config.tasks_dir.glob("seed_*.public.jsonl")):
        seed_id = path.name.removesuffix(".public.jsonl")
        if seed_filter and seed_id not in seed_filter:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            task = json.loads(line)
            if task_filter and task.get("task_id") not in task_filter:
                continue
            records.append(task)
            if config.limit is not None and len(records) >= config.limit:
                return records
    return records


def _canonical_html_path(canonical_root: Path, task_id: str) -> Path | None:
    for filename in ("reference.html", "reference_candidate.html"):
        path = canonical_root / task_id / filename
        if path.is_file():
            return path
    return None


def _write_task_scores(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    fieldnames = [
        "model",
        "baseline",
        "task_id",
        "exec_passed",
        "failed_checks",
        "ocr_token_f1",
        "ocr_normalized_edit_similarity",
        "ocr_status",
        "gated_container_ssim",
        "container_status",
        "container_reason",
        "candidate_html",
        "reference_html",
        "exec_screenshot",
        "reference_screenshot",
        "candidate_crop",
        "reference_crop",
        "reason",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _mean(rows: list[dict[str, Any]], key: str) -> float:
    return mean(float(row[key]) for row in rows) if rows else 0.0


@contextmanager
def _browser_session():
    from playwright.sync_api import sync_playwright

    executable_path = _resolve_browser_executable_path(os.environ.get("CHARTBENCH_BROWSER_EXECUTABLE"))
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright.chromium, browser_executable_path=executable_path)
        try:
            yield browser
        finally:
            browser.close()


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)
