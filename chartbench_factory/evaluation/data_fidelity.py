from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DataTable:
    path: Path
    columns: list[str]
    rows: list[dict[str, str]]


class DataFidelityEvaluator:
    def __init__(self, repo_root: str | Path | None = None) -> None:
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()

    def evaluate(
        self,
        *,
        task: dict[str, Any],
        rubric_task: dict[str, Any],
        candidate_html_path: str | Path,
        runtime_snapshot: dict[str, Any] | None = None,
        output_dir: str | Path | None = None,
        candidate_screenshot_path: str | Path | None = None,
        canonical_rendered_data_signature: dict[str, Any] | None = None,
        judge_all_items: bool = False,
    ) -> dict[str, Any]:
        candidate_html_path = Path(candidate_html_path)
        tables = [self._read_table(path) for path in self._resolve_data_files(task)]
        leaves = flatten_rubric_leaves(_data_fidelity_root(rubric_task))
        html_text = candidate_html_path.read_text(encoding="utf-8", errors="ignore") if candidate_html_path.is_file() else ""
        snapshot = runtime_snapshot or {}
        rendered_signature = build_rendered_data_signature(snapshot)
        code_summary = build_sanitized_candidate_code_summary(html_text)
        evidence = _CandidateEvidence.from_sources(
            runtime_snapshot=snapshot,
            rendered_signature=rendered_signature,
            code_summary=code_summary,
        )

        item_results: dict[str, dict[str, Any]] = {}
        for index, leaf in enumerate(leaves):
            item_id = leaf.get("id") or f"data_item_{index + 1:03d}"
            item_results[item_id] = self._evaluate_leaf(leaf, tables, evidence)

        total = len(item_results)
        passed = sum(1 for item in item_results.values() if item["status"] == "pass")
        failed = sum(1 for item in item_results.values() if item["status"] == "fail")
        needs_judge = sum(1 for item in item_results.values() if item["status"] == "needs_judge")
        auto_supported = passed + failed
        score = passed / total if total else None
        status = "no_rubric_items" if not total else "auto" if not needs_judge else "partial_auto"
        judge_request_path = None
        if (needs_judge or (judge_all_items and total)) and output_dir:
            judge_request_path = self._write_judge_request(
                task=task,
                tables=tables,
                leaves=leaves,
                item_results=item_results,
                rendered_signature=rendered_signature,
                code_summary=code_summary,
                output_dir=Path(output_dir),
                candidate_screenshot_path=Path(candidate_screenshot_path) if candidate_screenshot_path else None,
                canonical_rendered_data_signature=canonical_rendered_data_signature or {},
                judge_all_items=judge_all_items,
            )

        result = {
            "status": status,
            "score": score,
            "automatic_summary": {
                "total_items": total,
                "passed_items": passed,
                "failed_items": failed,
                "needs_judge_items": needs_judge,
                "auto_supported_items": auto_supported,
                "auto_supported_score": passed / auto_supported if auto_supported else None,
                "data_file_count": len(tables),
                "data_row_count": sum(len(table.rows) for table in tables),
            },
            "item_results": item_results,
            "rendered_data_signature": rendered_signature,
            "sanitized_candidate_code_summary": code_summary,
            "evidence": {
                "data_files": [
                    {"path": str(table.path), "columns": table.columns, "row_count": len(table.rows)}
                    for table in tables
                ],
                "runtime_chart_count": snapshot.get("chart_count"),
            },
        }
        if judge_request_path:
            result["judge_request_path"] = _relpath(judge_request_path, self.repo_root)
        return result

    def _write_judge_request(
        self,
        *,
        task: dict[str, Any],
        tables: list[DataTable],
        leaves: list[dict[str, Any]],
        item_results: dict[str, dict[str, Any]],
        rendered_signature: dict[str, Any],
        code_summary: dict[str, Any],
        output_dir: Path,
        candidate_screenshot_path: Path | None,
        canonical_rendered_data_signature: dict[str, Any],
        judge_all_items: bool = False,
    ) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        task_id = str(task["task_id"])
        needs_items = []
        for index, leaf in enumerate(leaves):
            item_id = str(leaf.get("id") or f"data_item_{index + 1:03d}")
            if not judge_all_items and item_results.get(item_id, {}).get("status") != "needs_judge":
                continue
            needs_items.append(
                {
                    "item_id": item_id,
                    "item": leaf.get("item"),
                    "aspect": leaf.get("aspect"),
                    "expected": leaf.get("expected"),
                    "status": "judge_all" if judge_all_items else "needs_judge",
                }
            )
        evidence: dict[str, Any] = {}
        if candidate_screenshot_path:
            evidence["candidate_default_screenshot"] = str(candidate_screenshot_path)
        reference = self._resolve_reference_screenshot(task)
        if reference:
            evidence["canonical_reference_screenshot"] = str(reference)
        request = {
            "task_id": task_id,
            "metric": "data_fidelity",
            "instruction": task.get("instruction", ""),
            "official_data_summary": _official_data_summary(tables),
            "canonical_rendered_data_signature": canonical_rendered_data_signature,
            "candidate_rendered_data_signature": rendered_signature,
            "sanitized_candidate_code_summary": code_summary,
            "evidence": evidence,
            "items": needs_items,
            "judge_output_schema": {
                "verdict": "pass|fail",
                "evidence": "Short explanation grounded in official data, rendered data signatures, sanitized code, and screenshots when provided.",
            },
        }
        request_path = output_dir / f"{task_id}.data_fidelity_judge_request.json"
        request_path.write_text(json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return request_path

    def _resolve_reference_screenshot(self, task: dict[str, Any]) -> Path | None:
        raw_path = task.get("reference_screenshot")
        if not raw_path:
            return None
        path = Path(str(raw_path))
        if not path.is_absolute():
            path = self.repo_root / path
        return path

    def _evaluate_leaf(
        self,
        leaf: dict[str, Any],
        tables: list[DataTable],
        evidence: "_CandidateEvidence",
    ) -> dict[str, Any]:
        item = str(leaf.get("item", "")).lower()
        aspect = str(leaf.get("aspect", "")).lower()
        item_id = str(leaf.get("id", "")).lower()
        expected = str(leaf.get("expected", ""))

        if "mapping" in aspect or "fabrication" in aspect:
            return _needs_judge("Visual mapping/no-fabrication claims need chart-aware or judge review.")

        if "schema" in item or "schema" in item_id or "column" in aspect or "column" in item_id:
            return self._evaluate_schema_columns(tables, expected, evidence)

        if "record" in item or "record" in item_id or "count" in aspect:
            if "first" in aspect or "last" in aspect or "first_last" in item_id:
                return self._evaluate_first_last_records(tables, evidence)
            return self._evaluate_record_count(tables, expected, evidence)

        if "time" in item or "time" in item_id or "range" in aspect:
            return self._evaluate_time_range(tables, evidence)

        if "category" in item and ("presence" in aspect or "order" in aspect):
            values = _category_order_values(tables) if "order" in aspect else _category_values(tables, expected)
            if not values:
                return _needs_judge("No concrete category values could be extracted for automatic checking.")
            if "order" in aspect:
                passed, missing = evidence.contains_in_order(values)
            else:
                passed, missing = evidence.contains_strings(values)
            return _pass_fail(passed, f"Checked category tokens: {values}", missing)

        if ("value" in item or "numeric" in item) and "presence" in aspect:
            values = _numeric_values(tables, expected)
            if not values:
                return _needs_judge("No concrete numeric values could be extracted for automatic checking.")
            passed, missing = evidence.contains_numbers(values)
            return _pass_fail(passed, f"Checked numeric values: {values}", missing)

        return _needs_judge("This data-fidelity item is not supported by the first-pass automatic checker.")

    def _evaluate_schema_columns(
        self,
        tables: list[DataTable],
        expected: str,
        evidence: "_CandidateEvidence",
    ) -> dict[str, Any]:
        columns = _dedupe([column for table in tables for column in table.columns if column])
        if not columns:
            return _needs_judge("No table columns could be extracted for automatic schema checking.")
        expected_lower = expected.lower()
        required = [column for column in columns if column.lower() in expected_lower]
        if not required:
            required = columns
        if not (evidence.code_summary.get("uses_chartbench_data") or evidence.has_rendered_data):
            return _needs_judge("Candidate usage of the official data schema is not observable automatically.")
        passed, missing = evidence.contains_strings(required, include_code=True)
        if passed or evidence.code_summary.get("uses_chartbench_data"):
            return _pass_fail(True, f"Checked official schema columns: {required}", [])
        return _needs_judge(
            f"Official schema columns {required} are not directly observable in candidate code or rendered text; "
            f"missing literal tokens {missing} do not establish incorrect data usage."
        )

    def _evaluate_record_count(
        self,
        tables: list[DataTable],
        expected: str,
        evidence: "_CandidateEvidence",
    ) -> dict[str, Any]:
        row_counts = [len(table.rows) for table in tables if table.rows]
        total_row_count = sum(row_counts)
        if total_row_count <= 0:
            return _needs_judge("No source rows could be counted automatically.")
        expected_numbers = [int(number) for number in _numbers_from_text(expected) if float(number).is_integer()]
        official_counts = _dedupe_ints([*row_counts, total_row_count])
        if expected_numbers and not any(number in official_counts for number in expected_numbers):
            return _needs_judge(
                f"Official row counts are {official_counts}, while numeric tokens {expected_numbers} in the rubric "
                "may describe dimensions, series, or chart structure rather than a literal record count."
            )
        rendered_counts = evidence.rendered_item_counts
        if not rendered_counts:
            return _needs_judge("Candidate rendered data count is not observable automatically.")
        if any(count in official_counts for count in rendered_counts):
            matched = [count for count in rendered_counts if count in official_counts]
            return _pass_fail(
                True,
                f"Official row counts are {official_counts}; candidate rendered item counts include {matched}.",
                [],
            )
        if len(rendered_counts) > 1:
            return _needs_judge(
                f"Candidate has multiple rendered series counts {rendered_counts}; automatic record-count matching is ambiguous."
            )
        return _needs_judge(
            f"Official row counts are {official_counts}; candidate rendered item counts are {rendered_counts}. "
            "Grouped, filtered, faceted, or multi-series encodings make a negative automatic verdict ambiguous."
        )

    def _evaluate_first_last_records(
        self,
        tables: list[DataTable],
        evidence: "_CandidateEvidence",
    ) -> dict[str, Any]:
        values: list[str] = []
        for table in tables:
            if not table.rows:
                continue
            for row in (table.rows[0], table.rows[-1]):
                values.extend(_record_check_values(row))
        values = _dedupe(values)
        if not values:
            return _needs_judge("No first/last record values could be extracted automatically.")
        passed, missing = evidence.contains_strings(values)
        if not passed:
            return _needs_judge(
                f"First/last record matching is ambiguous because boundary fields may be encoded, aggregated, "
                f"filtered, or not directly labeled: {missing}."
            )
        return _pass_fail(passed, f"Checked first/last record tokens: {values}", missing)

    def _evaluate_time_range(
        self,
        tables: list[DataTable],
        evidence: "_CandidateEvidence",
    ) -> dict[str, Any]:
        time_values: list[str] = []
        for table in tables:
            for row in table.rows:
                for value in row.values():
                    text = (value or "").strip()
                    if _looks_like_time_value(text):
                        time_values.append(text)
        if not time_values:
            return _needs_judge("No time-like values could be extracted from source data.")
        boundary_values = _dedupe([time_values[0], time_values[-1]])
        passed, missing = evidence.contains_time_boundaries(boundary_values)
        if not passed:
            return _needs_judge(
                f"Time boundaries {boundary_values} are not directly observable as literal tokens; "
                f"missing {missing} does not establish an incorrect temporal mapping."
            )
        return _pass_fail(passed, f"Checked time range boundary tokens: {boundary_values}", missing)

    def _resolve_data_files(self, task: dict[str, Any]) -> list[Path]:
        paths: list[Path] = []
        for raw_path in task.get("data_files") or []:
            path = Path(raw_path)
            if not path.is_absolute():
                path = self.repo_root / path
            if path.suffix.lower() in {".geojson", ".json", ".topojson"}:
                continue
            paths.append(path)
        return paths

    def _read_table(self, path: Path) -> DataTable:
        suffix = path.suffix.lower()
        if suffix in {".xlsx", ".xlsm"}:
            return self._read_xlsx(path)
        return self._read_csv(path)

    def _read_csv(self, path: Path) -> DataTable:
        last_error: Exception | None = None
        for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                with path.open("r", encoding=encoding, newline="") as handle:
                    reader = csv.DictReader(handle)
                    rows = [dict(row) for row in reader]
                    columns = list(reader.fieldnames or [])
                return DataTable(path=path, columns=columns, rows=rows)
            except UnicodeDecodeError as exc:
                last_error = exc
        if last_error:
            raise last_error
        return DataTable(path=path, columns=[], rows=[])

    def _read_xlsx(self, path: Path) -> DataTable:
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook.active
        rows_iter = sheet.iter_rows(values_only=True)
        header = next(rows_iter, None)
        columns = [str(value) if value is not None else "" for value in (header or [])]
        rows: list[dict[str, str]] = []
        for raw_row in rows_iter:
            if raw_row is None:
                continue
            row = {
                columns[index]: "" if value is None else str(value)
                for index, value in enumerate(raw_row)
                if index < len(columns) and columns[index]
            }
            if any(value != "" for value in row.values()):
                rows.append(row)
        workbook.close()
        return DataTable(path=path, columns=columns, rows=rows)


class _CandidateEvidence:
    def __init__(
        self,
        *,
        text: str,
        code_text: str,
        numbers: list[float],
        rendered_signature: dict[str, Any],
        code_summary: dict[str, Any],
    ) -> None:
        self.text = text.lower()
        self.code_text = code_text.lower()
        self.numbers = numbers
        self.rendered_signature = rendered_signature
        self.code_summary = code_summary
        self.has_rendered_data = bool(rendered_signature.get("labels") or rendered_signature.get("values"))
        self.rendered_item_counts = _rendered_item_counts(rendered_signature)
        self.rendered_item_count = max(self.rendered_item_counts) if self.rendered_item_counts else None

    @classmethod
    def from_sources(
        cls,
        *,
        runtime_snapshot: dict[str, Any],
        rendered_signature: dict[str, Any],
        code_summary: dict[str, Any],
    ) -> "_CandidateEvidence":
        visible_text = str(runtime_snapshot.get("visible_text") or "")
        signature_text = json.dumps(rendered_signature, ensure_ascii=False, default=str)
        code_text = "\n".join(
            [
                str(code_summary.get("candidate_code_excerpt") or ""),
                " ".join(str(value) for value in code_summary.get("referenced_column_names") or []),
            ]
        )
        text = "\n".join([visible_text, signature_text])
        numbers = _collect_numbers(rendered_signature.get("values") or [])
        if not numbers:
            numbers = _numbers_from_text(visible_text)
        return cls(
            text=text,
            code_text=code_text,
            numbers=numbers,
            rendered_signature=rendered_signature,
            code_summary=code_summary,
        )

    def contains_strings(self, values: list[str], *, include_code: bool = False) -> tuple[bool, list[str]]:
        haystack = self.text + ("\n" + self.code_text if include_code else "")
        missing = [value for value in values if value.lower() not in haystack]
        return not missing, missing

    def contains_in_order(self, values: list[str]) -> tuple[bool, list[str]]:
        missing: list[str] = []
        cursor = 0
        for value in values:
            found = self.text.find(value.lower(), cursor)
            if found < 0:
                missing.append(value)
            else:
                cursor = found + len(value)
        return not missing, missing

    def contains_numbers(self, values: list[float]) -> tuple[bool, list[float]]:
        missing: list[float] = []
        for expected in values:
            if not any(_numbers_close(expected, observed) for observed in self.numbers):
                missing.append(expected)
        return not missing, missing

    def contains_time_boundaries(self, values: list[str]) -> tuple[bool, list[str]]:
        missing: list[str] = []
        for expected in values:
            if expected.lower() in self.text:
                continue
            expected_epoch_ms = _date_to_epoch_ms(expected)
            if expected_epoch_ms is not None and any(_numbers_close(expected_epoch_ms, observed) for observed in self.numbers):
                continue
            missing.append(expected)
        return not missing, missing


def flatten_rubric_leaves(node: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not node:
        return []
    children = node.get("children")
    if not children:
        return [node] if node.get("id") else []
    leaves: list[dict[str, Any]] = []
    for child in children:
        leaves.extend(flatten_rubric_leaves(child))
    return leaves


def _data_fidelity_root(rubric_task: dict[str, Any]) -> dict[str, Any] | None:
    tree = rubric_task.get("rubric_tree", rubric_task)
    return tree.get("data_fidelity") if isinstance(tree, dict) else None


def _official_data_summary(tables: list[DataTable]) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for table in tables:
        files.append(
            {
                "path": str(table.path),
                "columns": table.columns,
                "row_count": len(table.rows),
                "first_rows": table.rows[:3],
                "last_rows": table.rows[-3:] if len(table.rows) > 3 else table.rows[:],
                "numeric_ranges": _numeric_ranges(table),
                "category_samples": _category_samples(table),
            }
        )
    return {"files": files}


def _numeric_ranges(table: DataTable) -> dict[str, dict[str, float]]:
    ranges: dict[str, dict[str, float]] = {}
    for column in table.columns:
        values = [float(row[column].replace(",", "")) for row in table.rows if column in row and _is_number(row[column])]
        if values:
            ranges[column] = {"min": min(values), "max": max(values)}
    return ranges


def _category_samples(table: DataTable) -> dict[str, list[str]]:
    samples: dict[str, list[str]] = {}
    for column in table.columns:
        values = [
            (row.get(column) or "").strip()
            for row in table.rows
            if (row.get(column) or "").strip() and not _is_number(row.get(column) or "")
        ]
        if values:
            samples[column] = _dedupe(values)[:20]
    return samples


def build_rendered_data_signature(runtime_snapshot: dict[str, Any]) -> dict[str, Any]:
    labels: list[str] = []
    values: list[float] = []
    series_names: list[str] = []
    legend_items: list[str] = []
    series_lengths: list[int] = []
    axis_ranges: list[str] = []
    for option in runtime_snapshot.get("options") or []:
        if not isinstance(option, dict):
            continue
        for axis_key in ("xAxis", "yAxis", "radiusAxis", "angleAxis", "calendar"):
            for axis in _as_list(option.get(axis_key)):
                if not isinstance(axis, dict):
                    continue
                labels.extend(_string_values(axis.get("data")))
                for key in ("min", "max", "start", "end"):
                    if axis.get(key) is not None:
                        axis_ranges.append(str(axis.get(key)))
        for legend in _as_list(option.get("legend")):
            if isinstance(legend, dict):
                legend_items.extend(_string_values(legend.get("data")))
        for series in _as_list(option.get("series")):
            if not isinstance(series, dict):
                continue
            if series.get("name") is not None:
                series_names.append(str(series.get("name")))
            data = series.get("data")
            if isinstance(data, list):
                series_lengths.append(len(data))
            _collect_rendered_data(data, labels, values)
        for visual_map in _as_list(option.get("visualMap")):
            if isinstance(visual_map, dict):
                values.extend(_collect_numbers([visual_map.get("min"), visual_map.get("max")]))
    return {
        "labels": _dedupe([label for label in labels if label]),
        "values": _dedupe_numbers(values),
        "series_names": _dedupe([name for name in series_names if name]),
        "legend_items": _dedupe([item for item in legend_items if item]),
        "series_lengths": series_lengths,
        "axis_ranges": _dedupe(axis_ranges),
        "visible_text": str(runtime_snapshot.get("visible_text") or "")[:2000],
    }


def build_sanitized_candidate_code_summary(html_text: str) -> dict[str, Any]:
    sanitized = _remove_chartbench_injected_data(html_text)
    return {
        "uses_chartbench_data": "CHARTBENCH_DATA" in sanitized,
        "hardcoded_data_detected": _looks_like_hardcoded_data(sanitized),
        "referenced_column_names": _referenced_column_names(sanitized),
        "candidate_code_excerpt": _compact_code_excerpt(sanitized),
    }


def _remove_chartbench_injected_data(html_text: str) -> str:
    patterns = [
        r"<script[^>]*data-chartbench-data[^>]*>.*?</script>",
        r"<script[^>]*>\s*/\*+\s*chartbench runtime data:\s*window\.CHARTBENCH_DATA\s*\*+/.*?</script>",
        r"<script[^>]*>\s*/\*+\s*chartbench pinned echarts\b.*?</script>",
        r"<script[^>]*>\s*Object\.defineProperty\s*\(\s*window\s*,\s*['\"]CHARTBENCH_DATA['\"].*?</script>",
        r"<script[^>]*>\s*window\.CHARTBENCH_DATA\s*=.*?</script>",
        r"Object\.defineProperty\s*\(\s*window\s*,\s*['\"]CHARTBENCH_DATA['\"].*?\);\s*",
        r"window\.CHARTBENCH_DATA\s*=\s*\{.*?\};",
    ]
    sanitized = html_text
    for pattern in patterns:
        sanitized = re.sub(pattern, "", sanitized, flags=re.DOTALL | re.IGNORECASE)
    return sanitized


def _looks_like_hardcoded_data(code: str) -> bool:
    return bool(re.search(r"(const|let|var)\s+\w+\s*=\s*\[[\s\S]{20,}?\]", code[:20000]))


def _referenced_column_names(code: str) -> list[str]:
    names = re.findall(r"\brow\s*\[\s*['\"]([^'\"]+)['\"]\s*\]|\brow\.([A-Za-z_][A-Za-z0-9_]*)", code)
    result: list[str] = []
    for bracket_name, dot_name in names:
        result.append(bracket_name or dot_name)
    return _dedupe(result)


def _compact_code_excerpt(code: str) -> str:
    return re.sub(r"\s+", " ", code)[:4000]


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _collect_rendered_data(value: Any, labels: list[str], values: list[float]) -> None:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, int | float):
        values.append(float(value))
    elif isinstance(value, str):
        if _is_number(value):
            values.append(float(value))
        else:
            labels.append(value)
    elif isinstance(value, dict):
        if value.get("name") is not None:
            labels.append(str(value.get("name")))
        if "value" in value:
            _collect_rendered_data(value.get("value"), labels, values)
        else:
            for child in value.values():
                _collect_rendered_data(child, labels, values)
    elif isinstance(value, list):
        for child in value:
            _collect_rendered_data(child, labels, values)


def _string_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, int | float):
        return [str(value)]
    if isinstance(value, dict):
        if value.get("name") is not None:
            return [str(value.get("name"))]
        return [str(child) for child in value.values() if child is not None and not isinstance(child, (dict, list))]
    if isinstance(value, list):
        result: list[str] = []
        for child in value:
            result.extend(_string_values(child))
        return result
    return []


def _rendered_item_counts(signature: dict[str, Any]) -> list[int]:
    series_lengths = [int(value) for value in signature.get("series_lengths") or [] if isinstance(value, int | float)]
    if series_lengths:
        return _dedupe_ints(series_lengths)
    labels = signature.get("labels") or []
    values = signature.get("values") or []
    if labels or values:
        return _dedupe_ints([len(labels), len(values)])
    return []


def _category_values(tables: list[DataTable], expected: str) -> list[str]:
    expected_lower = expected.lower()
    values: list[str] = []
    for table in tables:
        for row in table.rows:
            for value in row.values():
                value = (value or "").strip()
                if not value or _is_number(value):
                    continue
                if len(value) > 80:
                    continue
                if value.lower() in expected_lower or not expected_lower:
                    values.append(value)
    return _dedupe(values)


def _category_order_values(tables: list[DataTable]) -> list[str]:
    for table in tables:
        for column in table.columns:
            values = [(row.get(column) or "").strip() for row in table.rows]
            values = [value for value in values if value and not _is_number(value) and len(value) <= 80]
            if values:
                return _dedupe(values)
    return []


def _numeric_values(tables: list[DataTable], expected: str) -> list[float]:
    expected_numbers = _numbers_from_text(expected)
    if expected_numbers:
        return expected_numbers
    values: list[float] = []
    for table in tables:
        for row in table.rows:
            for value in row.values():
                if _is_number(value):
                    values.append(float(value))
    return _dedupe_numbers(values)


def _record_check_values(row: dict[str, str]) -> list[str]:
    values: list[str] = []
    for value in row.values():
        text = (value or "").strip()
        if text and len(text) <= 80:
            values.append(text)
    return values


def _looks_like_time_value(value: str) -> bool:
    if not value:
        return False
    return bool(
        re.match(r"^\d{4}([-/]\d{1,2}([-/]\d{1,2})?)?$", value)
        or re.match(r"^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$", value)
    )


def _date_to_epoch_ms(value: str) -> float | None:
    text = value.strip()
    candidates = [text]
    if " " in text:
        candidates.append(text.split(" ", 1)[0])
    for candidate in candidates:
        normalized = candidate.replace("/", "-")
        for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
            try:
                dt = datetime.strptime(normalized, fmt)
            except ValueError:
                continue
            return dt.replace(tzinfo=timezone.utc).timestamp() * 1000
    return None


def _collect_numbers(value: Any) -> list[float]:
    numbers: list[float] = []
    if isinstance(value, bool) or value is None:
        return numbers
    if isinstance(value, int | float):
        numbers.append(float(value))
    elif isinstance(value, str):
        if _is_number(value):
            numbers.append(float(value))
    elif isinstance(value, dict):
        for child in value.values():
            numbers.extend(_collect_numbers(child))
    elif isinstance(value, list):
        for child in value:
            numbers.extend(_collect_numbers(child))
    return numbers


def _numbers_from_text(text: str) -> list[float]:
    return [float(match.group(0).replace(",", "")) for match in re.finditer(r"-?\d+(?:,\d{3})*(?:\.\d+)?", text)]


def _is_number(value: str) -> bool:
    try:
        float(str(value).replace(",", ""))
    except ValueError:
        return False
    return True


def _numbers_close(expected: float, observed: float) -> bool:
    tolerance = max(1e-6, abs(expected) * 1e-6)
    return abs(expected - observed) <= tolerance


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


def _dedupe_numbers(values: list[float]) -> list[float]:
    result: list[float] = []
    for value in values:
        if not any(_numbers_close(value, existing) for existing in result):
            result.append(value)
    return result


def _dedupe_ints(values: list[int]) -> list[int]:
    result: list[int] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def _pass_fail(passed: bool, evidence: str, missing: list[Any]) -> dict[str, Any]:
    return {
        "status": "pass" if passed else "fail",
        "evidence": evidence,
        "missing": missing,
        "requires_judge": False,
    }


def _needs_judge(reason: str) -> dict[str, Any]:
    return {
        "status": "needs_judge",
        "evidence": reason,
        "missing": [],
        "requires_judge": True,
    }


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)
