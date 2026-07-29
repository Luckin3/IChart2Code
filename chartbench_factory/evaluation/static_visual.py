from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .data_fidelity import flatten_rubric_leaves


class StaticVisualEvaluator:
    def __init__(self, repo_root: str | Path | None = None) -> None:
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()

    def evaluate(
        self,
        *,
        task: dict[str, Any],
        rubric_task: dict[str, Any],
        candidate_screenshot_path: str | Path,
        runtime_snapshot: dict[str, Any] | None,
        output_dir: str | Path,
    ) -> dict[str, Any]:
        task_id = str(task["task_id"])
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        static_root = _static_visual_root(rubric_task)
        leaves = flatten_rubric_leaves(static_root)
        candidate_screenshot = Path(candidate_screenshot_path)
        canonical_reference = self._resolve_reference_screenshot(task)
        runtime_snapshot = runtime_snapshot or {}

        items = []
        item_results: dict[str, dict[str, Any]] = {}
        for index, leaf in enumerate(leaves):
            item_id = str(leaf.get("id") or f"static_item_{index + 1:03d}")
            request_item = {
                "item_id": item_id,
                "item": leaf.get("item"),
                "aspect": leaf.get("aspect"),
                "expected": leaf.get("expected"),
                "status": "needs_judge",
            }
            items.append(request_item)
            item_results[item_id] = {
                "status": "needs_judge",
                "requires_judge": True,
                "evidence": "Static visual correctness requires screenshot-based MLLM judgment.",
            }

        request = {
            "task_id": task_id,
            "metric": "static_visual_correctness",
            "instruction": task.get("instruction", ""),
            "evidence": {
                "candidate_default_screenshot": str(candidate_screenshot),
                "canonical_reference_screenshot": str(canonical_reference),
                "viewport": task.get("viewport"),
                "container": task.get("container"),
                "visible_text": runtime_snapshot.get("visible_text", ""),
                "chart_count": runtime_snapshot.get("chart_count"),
                "console_errors": runtime_snapshot.get("console_errors", []),
                "candidate_runtime_visual_config_summary": _candidate_runtime_visual_config_summary(runtime_snapshot),
            },
            "items": items,
            "judge_output_schema": {
                "verdict": "pass|fail",
                "evidence": "Short explanation grounded in screenshots and rubric item.",
            },
        }
        request_path = output_dir / f"{task_id}.static_visual_judge_request.json"
        request_path.write_text(json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        return {
            "status": "needs_judge" if leaves else "no_rubric_items",
            "score": None,
            "item_count": len(leaves),
            "judge_request_path": _relpath(request_path, self.repo_root),
            "item_results": item_results,
        }

    def _resolve_reference_screenshot(self, task: dict[str, Any]) -> Path:
        raw_path = Path(str(task.get("reference_screenshot") or ""))
        if not raw_path.is_absolute():
            raw_path = self.repo_root / raw_path
        return raw_path


def _static_visual_root(rubric_task: dict[str, Any]) -> dict[str, Any] | None:
    tree = rubric_task.get("rubric_tree", rubric_task)
    return tree.get("static_visual_correctness") if isinstance(tree, dict) else None


def _candidate_runtime_visual_config_summary(runtime_snapshot: dict[str, Any]) -> dict[str, Any]:
    options = runtime_snapshot.get("options") or []
    if not isinstance(options, list):
        return {"chart_count": runtime_snapshot.get("chart_count", 0), "charts": []}
    charts = []
    for option in options[:3]:
        if isinstance(option, dict):
            charts.append(_compact_echarts_option(option))
    return {
        "chart_count": runtime_snapshot.get("chart_count", len(charts)),
        "charts": charts,
    }


def _compact_echarts_option(option: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": _compact_component(option.get("title"), ["text", "subtext", "left", "top"]),
        "backgroundColor": option.get("backgroundColor"),
        "color_palette": _limit_list(option.get("color"), 12),
        "legend": _compact_component(option.get("legend"), ["show", "type", "orient", "left", "right", "top", "bottom", "data"]),
        "grid": _compact_component(option.get("grid"), ["left", "right", "top", "bottom", "containLabel"]),
        "xAxis": _compact_axis(option.get("xAxis")),
        "yAxis": _compact_axis(option.get("yAxis")),
        "visualMap": _compact_component(
            option.get("visualMap"),
            ["show", "type", "min", "max", "left", "right", "top", "bottom", "orient", "calculable", "inRange", "pieces"],
        ),
        "series": [_compact_series(series) for series in _as_list(option.get("series"))[:12] if isinstance(series, dict)],
    }


def _compact_axis(value: Any) -> list[dict[str, Any]]:
    axes = []
    for axis in _as_list(value)[:4]:
        if isinstance(axis, dict):
            axes.append(_compact_component(axis, ["type", "name", "min", "max", "data", "axisLabel", "splitLine"]))
    return axes


def _compact_series(series: dict[str, Any]) -> dict[str, Any]:
    return _compact_component(
        series,
        [
            "name",
            "type",
            "coordinateSystem",
            "stack",
            "radius",
            "center",
            "symbol",
            "symbolSize",
            "smooth",
            "label",
            "itemStyle",
            "lineStyle",
            "areaStyle",
            "emphasis",
            "encode",
        ],
    )


def _compact_component(value: Any, keys: list[str]) -> Any:
    if isinstance(value, list):
        return [_compact_component(item, keys) for item in value[:4] if isinstance(item, dict)]
    if not isinstance(value, dict):
        return value
    result = {}
    for key in keys:
        if key in value:
            result[key] = _compact_value(value[key])
    return result


def _compact_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _compact_value(child) for key, child in list(value.items())[:12]}
    if isinstance(value, list):
        return [_compact_value(child) for child in value[:20]]
    if isinstance(value, str):
        return value[:200]
    try:
        json.dumps(value)
    except TypeError:
        return str(value)
    return value


def _limit_list(value: Any, limit: int) -> list[Any]:
    return value[:limit] if isinstance(value, list) else []


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)
