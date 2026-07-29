from __future__ import annotations

import csv
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


_TASK_DIR_PATTERN = re.compile(r"^seed_\d{4}_d\d+$")
_TOKEN_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_SCRIPT_SRC_PATTERN = re.compile(r"<script[^>]+src=[\"'](?P<src>[^\"']+)[\"']", re.IGNORECASE)
_LINK_HREF_PATTERN = re.compile(r"<link[^>]+href=[\"'](?P<href>[^\"']+)[\"']", re.IGNORECASE)
_IMG_SRC_PATTERN = re.compile(r"<img[^>]+src=[\"'](?P<src>[^\"']+)[\"']", re.IGNORECASE)
_RUNTIME_FETCH_PATTERN = re.compile(r"\b(fetch|XMLHttpRequest|\$\.get|\$\.getJSON)\s*\(", re.IGNORECASE)

_STOP_TOKENS = {
    "and",
    "are",
    "body",
    "canonical",
    "chart",
    "const",
    "data",
    "div",
    "document",
    "echarts",
    "false",
    "function",
    "html",
    "json",
    "let",
    "name",
    "null",
    "option",
    "rows",
    "script",
    "style",
    "table",
    "text",
    "true",
    "type",
    "value",
    "var",
}


def build_canonical_audit_report(
    repo_root: str | Path,
    *,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    canonical_root = repo_root / "artifacts" / "benchmark" / "canonical"
    manifest_path = canonical_root / "canonical_377_batch_manifest.json"
    manifest = _read_json(manifest_path)
    task_ids = [str(task_id) for task_id in manifest.get("task_ids", [])]

    tasks = [_audit_task(repo_root, task_id) for task_id in task_ids]
    unlisted_dirs = _find_unlisted_canonical_dirs(canonical_root, set(task_ids))
    summary = _summarize(tasks, unlisted_dirs)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "manifest_path": manifest_path.relative_to(repo_root).as_posix(),
        "summary": summary,
        "unlisted_canonical_dirs": unlisted_dirs,
        "tasks": tasks,
    }

    if output_path is not None:
        path = Path(output_path)
        if not path.is_absolute():
            path = repo_root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["report_path"] = path.as_posix()

    return report


def _audit_task(repo_root: Path, task_id: str) -> dict[str, Any]:
    task_root = repo_root / "artifacts" / "benchmark" / "canonical" / task_id
    issues: list[dict[str, str]] = []

    html_path = task_root / "reference_candidate.html"
    png_path = task_root / "reference_candidate.png"
    data_dir = task_root / "data"

    _require_file(html_path, "missing_reference_candidate_html", issues)
    _require_file(png_path, "missing_reference_candidate_png", issues)
    if not data_dir.is_dir():
        issues.append(_issue("error", "missing_data_dir", "Task data directory is missing."))

    data_files = _data_files(data_dir) if data_dir.is_dir() else []
    if data_dir.is_dir() and not data_files:
        issues.append(_issue("error", "missing_data_files", "Task data directory contains no CSV/XLSX data files."))

    html_text = html_path.read_text(encoding="utf-8", errors="replace") if html_path.is_file() else ""
    if html_text:
        issues.extend(_audit_html_offline_policy(html_text))
        if data_files:
            issues.extend(_audit_html_data_relevance(html_text, data_files))

    severity_rank = {"error": 2, "warning": 1}
    highest = max((severity_rank.get(issue["severity"], 0) for issue in issues), default=0)
    status = "fail" if highest == 2 else "warning" if highest == 1 else "pass"
    return {
        "task_id": task_id,
        "status": status,
        "canonical_root": task_root.relative_to(repo_root).as_posix(),
        "data_files": [path.relative_to(repo_root).as_posix() for path in data_files],
        "data_inventory": _build_data_inventory(html_text, data_files, repo_root),
        "issues": issues,
    }


def _require_file(path: Path, code: str, issues: list[dict[str, str]]) -> None:
    if not path.is_file():
        issues.append(_issue("error", code, f"Required file is missing: {path.name}."))
        return
    if path.stat().st_size == 0:
        issues.append(_issue("error", code.replace("missing_", "empty_"), f"Required file is empty: {path.name}."))


def _audit_html_offline_policy(html_text: str) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for kind, pattern in (
        ("script", _SCRIPT_SRC_PATTERN),
        ("stylesheet", _LINK_HREF_PATTERN),
        ("image", _IMG_SRC_PATTERN),
    ):
        for match in pattern.finditer(html_text):
            target = match.group("src") if "src" in match.groupdict() else match.group("href")
            if target.startswith(("http://", "https://", "//")):
                issues.append(
                    _issue(
                        "error",
                        "external_runtime_asset",
                        f"HTML references external {kind} asset: {target}",
                    )
                )

    if _RUNTIME_FETCH_PATTERN.search(html_text):
        issues.append(
            _issue(
                "warning",
                "runtime_fetch_usage",
                "HTML appears to use runtime fetch/get APIs; canonical HTML should be self-contained.",
            )
        )
    return issues


def _audit_html_data_relevance(html_text: str, data_files: list[Path]) -> list[dict[str, str]]:
    html_tokens = _extract_payload_tokens(html_text) or _tokens_from_text(_strip_inline_library_noise(html_text))
    data_tokens = set()
    for data_file in data_files:
        data_tokens.update(_tokens_from_data_file(data_file))

    if not html_tokens or not data_tokens:
        return []

    overlap = html_tokens & data_tokens
    overlap_ratio = len(overlap) / max(1, min(len(html_tokens), len(data_tokens)))
    if len(overlap) < 2 and overlap_ratio < 0.12:
        return [
            _issue(
                "warning",
                "low_html_data_token_overlap",
                "HTML payload/title and task data files have very low semantic token overlap; inspect for stale data packaging.",
            )
        ]
    return []


def _build_data_inventory(html_text: str, data_files: list[Path], repo_root: Path) -> dict[str, Any]:
    payload = _extract_payload_json(html_text)
    return {
        "payload": _summarize_payload(payload),
        "data_files": [_summarize_data_file(path, repo_root) for path in data_files],
    }


def _extract_payload_json(html_text: str) -> Any:
    match = re.search(
        r"<script[^>]+id=[\"']chartbench-payload[\"'][^>]*>(?P<payload>.*?)</script>",
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    try:
        return json.loads(match.group("payload").strip())
    except json.JSONDecodeError:
        return None


def _summarize_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {
            "title": "",
            "top_level_keys": [],
            "series_names": [],
            "labels_count": 0,
        }
    return {
        "title": str(payload.get("title") or ""),
        "top_level_keys": sorted(str(key) for key in payload.keys()),
        "series_names": _payload_series_names(payload),
        "labels_count": len(payload.get("labels") or []) if isinstance(payload.get("labels"), list) else 0,
    }


def _payload_series_names(payload: dict[str, Any]) -> list[str]:
    series = payload.get("series")
    if not isinstance(series, list):
        return []
    names: list[str] = []
    for item in series:
        if isinstance(item, dict) and item.get("name") is not None:
            names.append(str(item["name"]))
    return names


def _summarize_data_file(path: Path, repo_root: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    summary: dict[str, Any] = {
        "path": path.relative_to(repo_root).as_posix(),
        "file_type": suffix.lstrip("."),
        "headers": [],
        "row_count": 0,
    }
    if suffix == ".csv":
        headers, row_count = _csv_headers_and_count(path)
        summary["headers"] = headers
        summary["row_count"] = row_count
    elif suffix == ".xlsx":
        headers, row_count = _xlsx_headers_and_count(path)
        summary["headers"] = headers
        summary["row_count"] = row_count
        summary["read_status"] = "ok"
    elif suffix == ".xls":
        summary["read_status"] = "unsupported_legacy_xls"
    return summary


def _csv_headers_and_count(path: Path) -> tuple[list[str], int]:
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        reader = csv.reader(handle)
        headers = [str(cell) for cell in next(reader, [])]
        row_count = sum(1 for _ in reader)
    return headers, row_count


def _xlsx_headers_and_count(path: Path) -> tuple[list[str], int]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]
        rows = sheet.iter_rows(values_only=True)
        headers = [str(cell) if cell is not None else "" for cell in next(rows, [])]
        row_count = sum(1 for _ in rows)
        return headers, row_count
    finally:
        workbook.close()


def _extract_payload_tokens(html_text: str) -> set[str]:
    match = re.search(
        r"<script[^>]+id=[\"']chartbench-payload[\"'][^>]*>(?P<payload>.*?)</script>",
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return set()
    payload_text = match.group("payload").strip()
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        return _tokens_from_text(payload_text)
    return _tokens_from_json(payload)


def _tokens_from_json(value: Any) -> set[str]:
    if isinstance(value, dict):
        tokens = set()
        for key, item in value.items():
            tokens.update(_tokens_from_text(str(key)))
            tokens.update(_tokens_from_json(item))
        return tokens
    if isinstance(value, list):
        tokens = set()
        for item in value[:80]:
            tokens.update(_tokens_from_json(item))
        return tokens
    if isinstance(value, str):
        return _tokens_from_text(value)
    return set()


def _tokens_from_data_file(path: Path) -> set[str]:
    if path.suffix.lower() != ".csv":
        return _tokens_from_text(path.stem)

    tokens = _tokens_from_text(path.stem)
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        reader = csv.reader(handle)
        for row_index, row in enumerate(reader):
            # Some canonical CSVs group summary rows first and place the
            # chart-driving category labels later, so sample enough rows to
            # catch the semantic labels without reading very large files fully.
            if row_index > 200:
                break
            tokens.update(_tokens_from_text(" ".join(row)))
    return tokens


def _tokens_from_text(text: str) -> set[str]:
    return {
        token.lower()
        for token in _TOKEN_PATTERN.findall(text.replace("_", " "))
        if token.lower() not in _STOP_TOKENS
    }


def _strip_inline_library_noise(html_text: str) -> str:
    return re.sub(r"/\*.*?\*/", " ", html_text, flags=re.DOTALL)


def _data_files(data_dir: Path) -> list[Path]:
    return sorted(
        path
        for path in data_dir.iterdir()
        if path.is_file() and path.suffix.lower() in {".csv", ".xlsx", ".xls"}
    )


def _find_unlisted_canonical_dirs(canonical_root: Path, task_ids: set[str]) -> list[str]:
    if not canonical_root.is_dir():
        return []
    return sorted(
        path.name
        for path in canonical_root.iterdir()
        if path.is_dir() and _TASK_DIR_PATTERN.match(path.name) and path.name not in task_ids
    )


def _summarize(tasks: list[dict[str, Any]], unlisted_dirs: list[str]) -> dict[str, Any]:
    status_counts = Counter(task["status"] for task in tasks)
    severity_counts: Counter[str] = Counter()
    code_counts: Counter[str] = Counter()
    for task in tasks:
        for issue in task["issues"]:
            severity_counts[issue["severity"]] += 1
            code_counts[issue["code"]] += 1
    return {
        "task_count": len(tasks),
        "status_counts": dict(status_counts),
        "issue_counts_by_severity": dict(severity_counts),
        "issue_counts_by_code": dict(code_counts),
        "unlisted_canonical_dir_count": len(unlisted_dirs),
    }


def _issue(severity: str, code: str, message: str) -> dict[str, str]:
    return {
        "severity": severity,
        "code": code,
        "message": message,
    }


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
