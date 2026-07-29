from __future__ import annotations

import json
import csv
import re
from io import StringIO
from pathlib import Path
from typing import Any
from typing import Protocol

from chartbench_factory.evaluation.static_visual_judge import _image_data_url
from chartbench_factory.seeds.llm_client import OpenAICompatibleLLMClient, load_llm_config


class VisionModelClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


PINNED_LIBRARY_BUNDLES = {
    "echarts": {
        "version": "6.0.0",
        "path": Path("vendor") / "echarts" / "echarts-6.0.0.min.js",
        "pinned_marker": "chartbench pinned echarts ",
        "placeholder_pattern": re.compile(
            r"<script\b(?=[^>]*\bdata-chartbench-lib=[\"']echarts[\"'])[^>]*>\s*</script>",
            flags=re.IGNORECASE,
        ),
        "external_script_pattern": re.compile(
            r"<script\b(?=[^>]*\bsrc=[\"'](?=[^\"']*echarts)(?![^\"']*echarts-gl)[^\"']*[\"'])[^>]*>\s*</script>",
            flags=re.IGNORECASE,
        ),
        "usage_pattern": re.compile(r"\becharts\s*\.|\becharts\s*\[|\bwindow\s*\.\s*echarts\b", flags=re.IGNORECASE),
    },
    "echarts-gl": {
        "version": "2.0.9",
        "path": Path("vendor") / "echarts" / "echarts-gl-2.0.9.min.js",
        "pinned_marker": "chartbench pinned echarts-gl ",
        "placeholder_pattern": re.compile(
            r"<script\b(?=[^>]*\bdata-chartbench-lib=[\"']echarts-gl[\"'])[^>]*>\s*</script>",
            flags=re.IGNORECASE,
        ),
        "external_script_pattern": re.compile(
            r"<script\b(?=[^>]*\bsrc=[\"'][^\"']*echarts-gl[^\"']*[\"'])[^>]*>\s*</script>",
            flags=re.IGNORECASE,
        ),
        "usage_pattern": re.compile(
            r"\b(?:bar3D|line3D|scatter3D|surface|map3D|lines3D|graphGL|"
            r"grid3D|geo3D|globe|xAxis3D|yAxis3D|zAxis3D)\b",
            flags=re.IGNORECASE,
        ),
    },
}


class OpenAICompatibleVisionGenerationClient:
    def __init__(self, config_path: str | Path):
        self.client = OpenAICompatibleLLMClient(load_llm_config(config_path))
        self.last_response_document: dict[str, Any] | None = None
        self.last_raw_content = ""

    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]:
        endpoint = f"{self.client.config.base_url.rstrip('/')}{self.client.config.request_path}"
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for image_path in image_paths:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": _image_data_url(image_path), "detail": "high"},
                }
            )
        payload: dict[str, Any] = {
            "model": self.client.config.model,
            "messages": [
                {"role": "system", "content": self.client.config.system_prompt},
                {"role": "user", "content": content},
            ],
            "max_tokens": self.client.config.max_tokens,
            "temperature": self.client.config.temperature,
            "top_p": self.client.config.top_p,
            "n": self.client.config.n,
        }
        if self.client.config.stop:
            payload["stop"] = self.client.config.stop
        response_document = self.client._post_json(endpoint, payload)
        self.last_response_document = response_document
        self.client.last_response_document = response_document
        raw_content = self.client._extract_content(response_document)
        self.last_raw_content = raw_content
        self.client.last_raw_content = raw_content
        try:
            parsed = self.client._parse_json_content(raw_content)
            parsed["raw_content"] = raw_content
            return parsed
        except json.JSONDecodeError:
            return {"raw_content": raw_content}


def build_generation_prompt(*, task: dict[str, Any], baseline_dir: str | Path, repo_root: str | Path) -> str:
    baseline_dir = Path(baseline_dir)
    repo_root = Path(repo_root)
    template = _read_baseline_template(baseline_dir, "prompt.txt")
    values = {
        "task_id": task.get("task_id") or "",
        "instruction": task.get("instruction") or "",
        "data_files": _format_data_files(task.get("data_files") or []),
        "data_bundle": _build_data_bundle(task=task, repo_root=repo_root),
        "reference_screenshot": task.get("reference_screenshot") or "",
        "viewport": json.dumps(task.get("viewport") or {}, ensure_ascii=False),
        "container": json.dumps(task.get("container") or {}, ensure_ascii=False),
    }
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", str(value))
    return template


class BaselineCandidateGenerator:
    def __init__(
        self,
        *,
        repo_root: str | Path,
        baseline_dir: str | Path,
        client: VisionModelClient,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.baseline_dir = Path(baseline_dir)
        self.client = client

    def run_task(self, *, task: dict[str, Any], output_dir: str | Path) -> dict[str, Any]:
        task_id = str(task["task_id"])
        task_dir = Path(output_dir) / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        reference_screenshot = _resolve_input_path(self.repo_root, task.get("reference_screenshot"))
        if self._is_self_refine_baseline():
            return self._run_self_refine(task=task, output_dir=output_dir, reference_screenshot=reference_screenshot)
        prompt = build_generation_prompt(task=task, baseline_dir=self.baseline_dir, repo_root=self.repo_root)
        response = self.client.complete_json_with_images(prompt, [reference_screenshot])
        raw_response_path = task_dir / "model_response.json"
        raw_response_path.write_text(json.dumps(response, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result = materialize_candidate_from_response(
            task=task,
            response=response,
            repo_root=self.repo_root,
            output_dir=output_dir,
        )
        result["raw_response_path"] = _relpath(raw_response_path, self.repo_root)
        return result

    def _is_self_refine_baseline(self) -> bool:
        return all((self.baseline_dir / name).is_file() for name in ("generate_prompt.txt", "critique_prompt.txt", "refine_prompt.txt"))

    def _run_self_refine(
        self,
        *,
        task: dict[str, Any],
        output_dir: str | Path,
        reference_screenshot: Path,
    ) -> dict[str, Any]:
        task_id = str(task["task_id"])
        task_dir = Path(output_dir) / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        generate_prompt = self._render_self_refine_prompt("generate_prompt.txt", task, initial_html="", self_critique="")
        initial_response = self.client.complete_json_with_images(generate_prompt, [reference_screenshot])
        initial_raw_response_path = task_dir / "model_response.initial.json"
        initial_raw_response_path.write_text(json.dumps(initial_response, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        initial_html = _extract_html(initial_response)
        raw_initial_html_path = task_dir / "candidate.initial.raw.html"
        raw_initial_html_path.write_text(initial_html, encoding="utf-8")
        initial_html_path = task_dir / "candidate.initial.html"
        initial_html_path.write_text(
            inject_pinned_libraries(
                html=inject_chartbench_data(html=initial_html, data=_build_runtime_data(task=task, repo_root=self.repo_root)),
                repo_root=self.repo_root,
            )[0],
            encoding="utf-8",
        )

        critique_prompt = self._render_self_refine_prompt(
            "critique_prompt.txt",
            task,
            initial_html=initial_html,
            self_critique="",
        )
        critique_response = self.client.complete_json_with_images(critique_prompt, [reference_screenshot])
        critique_raw_response_path = task_dir / "self_critique.json"
        critique_raw_response_path.write_text(json.dumps(critique_response, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self_critique = critique_response.get("text") or critique_response.get("critique") or critique_response.get("analysis") or critique_response.get("raw_content") or ""
        critique_text_path = task_dir / "self_critique.txt"
        critique_text_path.write_text(str(self_critique), encoding="utf-8")

        refine_prompt = self._render_self_refine_prompt(
            "refine_prompt.txt",
            task,
            initial_html=initial_html,
            self_critique=str(self_critique),
        )
        final_response = self.client.complete_json_with_images(refine_prompt, [reference_screenshot])
        final_raw_response_path = task_dir / "model_response.final.json"
        final_raw_response_path.write_text(json.dumps(final_response, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        result = materialize_candidate_from_response(
            task=task,
            response=final_response,
            repo_root=self.repo_root,
            output_dir=output_dir,
        )
        result["raw_response_path"] = _relpath(final_raw_response_path, self.repo_root)
        result["initial_raw_response_path"] = _relpath(initial_raw_response_path, self.repo_root)
        result["critique_raw_response_path"] = _relpath(critique_raw_response_path, self.repo_root)
        result["raw_initial_candidate_html"] = _relpath(raw_initial_html_path, self.repo_root)
        result["initial_candidate_html"] = _relpath(initial_html_path, self.repo_root)
        result["self_critique_path"] = _relpath(critique_text_path, self.repo_root)
        return result

    def _render_self_refine_prompt(
        self,
        template_name: str,
        task: dict[str, Any],
        *,
        initial_html: str,
        self_critique: str,
    ) -> str:
        template = _read_baseline_template(self.baseline_dir, template_name)
        values = {
            "task_id": task.get("task_id") or "",
            "instruction": task.get("instruction") or "",
            "data_files": _format_data_files(task.get("data_files") or []),
            "data_bundle": _build_data_bundle(task=task, repo_root=self.repo_root),
            "reference_screenshot": task.get("reference_screenshot") or "",
            "viewport": json.dumps(task.get("viewport") or {}, ensure_ascii=False),
            "container": json.dumps(task.get("container") or {}, ensure_ascii=False),
            "initial_html": initial_html,
            "self_critique": self_critique,
        }
        for key, value in values.items():
            template = template.replace("{{" + key + "}}", str(value))
        return template


def materialize_candidate_from_response(
    *,
    task: dict[str, Any],
    response: dict[str, Any],
    repo_root: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    task_id = str(task["task_id"])
    task_dir = Path(output_dir) / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    html = _extract_html(response)
    runtime_data = _build_runtime_data(task=task, repo_root=repo_root)
    html = inject_chartbench_data(html=html, data=runtime_data)
    html, library_injections = inject_pinned_libraries(html=html, repo_root=repo_root)
    candidate_html_path = task_dir / "candidate.html"
    candidate_html_path.write_text(html, encoding="utf-8")
    return {
        "task_id": task_id,
        "candidate_html": _relpath(candidate_html_path, repo_root),
        "library_injections": library_injections,
        "data_injection": {
            "file_count": len(runtime_data["files"]),
            "row_counts": [
                table["row_count"]
                for file_record in runtime_data["files"]
                for table in file_record.get("tables", [])
            ],
            "geojson_count": len(runtime_data.get("geojson", [])),
        },
    }


PREVIEW_ROWS_PER_TABLE = 8


def _build_data_bundle(*, task: dict[str, Any], repo_root: Path) -> str:
    runtime_data = _build_runtime_data(task=task, repo_root=repo_root)
    chunks: list[str] = []
    chunks.append(
        "[Data Access Contract]\n"
        "The complete official dataset is injected into the final offline HTML at runtime as "
        "`window.CHARTBENCH_DATA`. Use this object as the source of truth for chart values.\n"
        "The tables below are schema and preview rows only. Do not treat preview rows as the full dataset."
    )
    for file_record in runtime_data["files"]:
        preview = _preview_runtime_file(file_record)
        chunks.append("[Data File Schema And Preview]\n" + json.dumps(preview, ensure_ascii=False, indent=2))
    return "\n\n".join(chunks)


def _preview_runtime_file(file_record: dict[str, Any]) -> dict[str, Any]:
    if "tables" in file_record:
        return {
            "path": file_record["path"],
            "format": file_record["format"],
            "tables": [
                {
                    "name": table["name"],
                    "columns": table["columns"],
                    "row_count": table["row_count"],
                    "preview_rows": table["rows"][:PREVIEW_ROWS_PER_TABLE],
                }
                for table in file_record["tables"]
            ],
        }
    if "text" in file_record:
        text = str(file_record.get("text") or "")
        return {
            "path": file_record["path"],
            "format": file_record["format"],
            "char_count": len(text),
            "content_preview": text[:4000],
        }
    return {
        "path": file_record["path"],
        "format": file_record["format"],
        "feature_count": file_record.get("feature_count", 0),
        "property_keys": file_record.get("property_keys", []),
        "preview_features": file_record.get("preview_features", []),
    }


def _format_data_files(data_files: list[Any]) -> str:
    return json.dumps(data_files, ensure_ascii=False, indent=2)


def _read_baseline_template(baseline_dir: Path, filename: str) -> str:
    return (baseline_dir / filename).read_text(encoding="utf-8")


def _extract_html(response: dict[str, Any]) -> str:
    for key in ("html", "candidate_html", "code"):
        value = response.get(key)
        if isinstance(value, str) and value.strip():
            return _clean_html_text(value)
    for key in ("raw_content", "text", "content"):
        value = response.get(key)
        if isinstance(value, str) and value.strip():
            html = _extract_html_from_text(value)
            if html:
                return html
    raise ValueError("Model response must contain HTML in 'html', 'candidate_html', or raw text content.")


def inject_pinned_libraries(*, html: str, repo_root: str | Path) -> tuple[str, list[dict[str, str]]]:
    repo_root = Path(repo_root)
    injections: list[dict[str, str]] = []
    for name, spec in PINNED_LIBRARY_BUNDLES.items():
        mode = ""
        if spec["external_script_pattern"].search(html):
            replacement = _library_script_tag(name=name, spec=spec, repo_root=repo_root)
            html = spec["external_script_pattern"].sub(lambda _match: replacement, html, count=1)
            mode = "replace_external_script"
        elif spec["placeholder_pattern"].search(html):
            replacement = _library_script_tag(name=name, spec=spec, repo_root=repo_root)
            html = spec["placeholder_pattern"].sub(lambda _match: replacement, html, count=1)
            mode = "placeholder"
        elif _needs_auto_injection(html=html, spec=spec):
            replacement = _library_script_tag(name=name, spec=spec, repo_root=repo_root)
            html = _insert_library_before_business_script(html=html, replacement=replacement)
            mode = "auto_detect"
        if mode:
            injections.append(
                {
                    "name": name,
                    "version": str(spec["version"]),
                    "path": Path(spec["path"]).as_posix(),
                    "injection_mode": mode,
                }
            )
    return html, injections


def inject_chartbench_data(*, html: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=_json_default)
    script = (
        "<script>\n"
        "/* chartbench runtime data: window.CHARTBENCH_DATA */\n"
        "Object.defineProperty(window, \"CHARTBENCH_DATA\", "
        f"{{ value: {payload}, writable: false, configurable: false }});\n"
        "/* chartbench runtime data row aliases */\n"
        "(function(data){\n"
        "  function attachRows(value){\n"
        "    if (Array.isArray(value) && !Object.prototype.hasOwnProperty.call(value, \"rows\")) {\n"
        "      Object.defineProperty(value, \"rows\", { value: value, enumerable: false });\n"
        "    }\n"
        "  }\n"
        "  Object.keys(data || {}).forEach(function(key){ attachRows(data[key]); });\n"
        "  Object.keys((data && data.tablesByName) || {}).forEach(function(key){ attachRows(data.tablesByName[key]); });\n"
        "})(window.CHARTBENCH_DATA);\n"
        "</script>"
    )
    script_match = re.search(r"<script\b", html, flags=re.IGNORECASE)
    if script_match:
        return html[: script_match.start()] + script + "\n" + html[script_match.start() :]
    body_match = re.search(r"<body\b[^>]*>", html, flags=re.IGNORECASE)
    if body_match:
        return html[: body_match.end()] + "\n" + script + "\n" + html[body_match.end() :]
    head_close = html.lower().find("</head>")
    if head_close >= 0:
        return html[:head_close] + script + "\n" + html[head_close:]
    return script + "\n" + html


def _library_script_tag(*, name: str, spec: dict[str, Any], repo_root: Path) -> str:
    bundle_path = repo_root / spec["path"]
    bundle = bundle_path.read_text(encoding="utf-8")
    return f"<script>\n/* chartbench pinned {name} {spec['version']} */\n{bundle}\n</script>"


def _needs_auto_injection(*, html: str, spec: dict[str, Any]) -> bool:
    if str(spec.get("pinned_marker") or "") in html:
        return False
    return bool(spec["usage_pattern"].search(html))


def _insert_library_before_business_script(*, html: str, replacement: str) -> str:
    last_pinned = list(re.finditer(r"<script>\s*/\* chartbench pinned [^*]+ \*/.*?</script>", html, flags=re.IGNORECASE | re.DOTALL))
    if last_pinned:
        insert_at = last_pinned[-1].end()
        return html[:insert_at] + "\n" + replacement + html[insert_at:]
    match = re.search(r"<script\b", html, flags=re.IGNORECASE)
    if match:
        return html[: match.start()] + replacement + "\n" + html[match.start() :]
    for closing_tag in ("</head>", "</body>", "</html>"):
        index = html.lower().find(closing_tag)
        if index >= 0:
            return html[:index] + replacement + "\n" + html[index:]
    return html + "\n" + replacement


def _extract_html_from_text(text: str) -> str | None:
    stripped = text.strip()
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            for key in ("html", "candidate_html", "code"):
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    return _clean_html_text(value)
    except json.JSONDecodeError:
        pass
    jsonish_html = _extract_jsonish_html_field(stripped)
    if jsonish_html:
        return jsonish_html
    fenced = re.search(r"```(?:html|javascript|js)?\s*(.*?)\s*```", stripped, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        return _clean_html_text(fenced.group(1))
    html_start = _first_html_index(stripped)
    if html_start >= 0:
        return _clean_html_text(stripped[html_start:])
    return None


def _first_html_index(text: str) -> int:
    indices = [index for index in (text.lower().find("<!doctype"), text.lower().find("<html")) if index >= 0]
    return min(indices) if indices else -1


def _clean_html_text(text: str) -> str:
    return text.strip().removeprefix("```html").removeprefix("```").removesuffix("```").strip()


def _extract_jsonish_html_field(text: str) -> str | None:
    for key in ("html", "candidate_html", "code"):
        match = re.search(rf'"{re.escape(key)}"\s*:\s*"', text)
        if not match:
            continue
        encoded = _scan_jsonish_string(text, match.end())
        if encoded is None:
            continue
        decoded = _decode_jsonish_string(encoded)
        if decoded.strip():
            return _clean_html_text(decoded)
    return None


def _scan_jsonish_string(text: str, start: int) -> str | None:
    chars: list[str] = []
    escaped = False
    for char in text[start:]:
        if escaped:
            chars.append("\\" + char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            return "".join(chars)
        else:
            chars.append(char)
    return None


def _decode_jsonish_string(encoded: str) -> str:
    sanitized = re.sub(r'\\(?!["\\/bfnrtu])', "", encoded)
    try:
        return json.loads(f'"{sanitized}"')
    except json.JSONDecodeError:
        return sanitized.replace(r"\n", "\n").replace(r"\"", '"')


def _build_runtime_data(*, task: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for raw_file in task.get("data_files") or []:
        raw_path = raw_file.get("path") if isinstance(raw_file, dict) else raw_file
        if not raw_path:
            continue
        path = _resolve_input_path(repo_root, raw_path)
        files.append(_read_data_file_for_runtime(path=path, raw_path=str(raw_path)))
    runtime_data: dict[str, Any] = {"version": 1, "files": files}
    _add_runtime_raw_row_aliases(runtime_data)
    _add_runtime_geojson_aliases(runtime_data)
    _add_runtime_text_aliases(runtime_data)
    return runtime_data


def _add_runtime_raw_row_aliases(runtime_data: dict[str, Any]) -> None:
    tables_by_name: dict[str, list[dict[str, Any]]] = {}
    tables_by_file_stem: dict[str, list[dict[str, Any]]] = {}
    all_tables: list[list[dict[str, Any]]] = []
    for file_record in runtime_data.get("files", []):
        if "tables" not in file_record:
            continue
        file_stem = Path(str(file_record.get("path") or "")).stem
        file_tables = file_record.get("tables") or []
        for table in file_tables:
            rows = table.get("rows") or []
            table_name = str(table.get("name") or "")
            all_tables.append(rows)
            if table_name:
                tables_by_name.setdefault(table_name, rows)
            if file_stem:
                tables_by_file_stem.setdefault(file_stem, rows)

    if tables_by_name:
        runtime_data["tablesByName"] = tables_by_name
    for alias, rows in tables_by_name.items():
        if _is_safe_runtime_alias(alias, runtime_data):
            runtime_data[alias] = rows
    for alias, rows in tables_by_file_stem.items():
        if _is_safe_runtime_alias(alias, runtime_data):
            runtime_data[alias] = rows
    if len(all_tables) == 1:
        runtime_data["data"] = all_tables[0]
        runtime_data["rows"] = all_tables[0]


def _is_safe_runtime_alias(alias: str, runtime_data: dict[str, Any]) -> bool:
    return bool(re.match(r"^[A-Za-z_$][\w$]*$", alias)) and alias not in runtime_data


def _add_runtime_geojson_aliases(runtime_data: dict[str, Any]) -> None:
    geojson_records: list[dict[str, Any]] = []
    geojson_by_name: dict[str, dict[str, Any]] = {}
    for file_record in runtime_data.get("files", []):
        geojson = file_record.get("geojson")
        if not isinstance(geojson, dict):
            continue
        geojson_records.append(geojson)
        stem = Path(str(file_record.get("path") or "")).stem
        if not stem:
            continue
        geojson_by_name.setdefault(stem, geojson)
        alias = f"{stem}_geojson"
        if _is_safe_runtime_alias(alias, runtime_data):
            runtime_data[alias] = geojson

    if geojson_records:
        runtime_data["geojson"] = geojson_records
        runtime_data["geojsonByName"] = geojson_by_name
        if len(geojson_records) == 1 and _is_safe_runtime_alias("map_geojson", runtime_data):
            runtime_data["map_geojson"] = geojson_records[0]


def _add_runtime_text_aliases(runtime_data: dict[str, Any]) -> None:
    text_by_name: dict[str, str] = {}
    for file_record in runtime_data.get("files", []):
        text = file_record.get("text")
        if not isinstance(text, str):
            continue
        stem = Path(str(file_record.get("path") or "")).stem
        if not stem:
            continue
        text_by_name.setdefault(stem, text)
        if _is_safe_runtime_alias(stem, runtime_data):
            runtime_data[stem] = text

    if text_by_name:
        runtime_data["textByName"] = text_by_name
        if len(text_by_name) == 1 and _is_safe_runtime_alias("text", runtime_data):
            runtime_data["text"] = next(iter(text_by_name.values()))


def _read_data_file_for_runtime(*, path: Path, raw_path: str) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        tables = _read_excel_tables(path)
        file_format = "xlsx"
    elif suffix in {".geojson", ".json"}:
        return _read_geojson_file(path=path, raw_path=raw_path)
    elif suffix == ".txt":
        return _read_text_file(path=path, raw_path=raw_path)
    else:
        tables = [_read_csv_table(path)]
        file_format = suffix.lstrip(".") or "text"
    return {"path": raw_path, "format": file_format, "tables": tables}


def _read_geojson_file(*, path: Path, raw_path: str) -> dict[str, Any]:
    geojson = json.loads(path.read_text(encoding="utf-8"))
    features = geojson.get("features") if isinstance(geojson, dict) else []
    features = features if isinstance(features, list) else []
    property_keys: list[str] = []
    preview_features: list[dict[str, Any]] = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        properties = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        for key in properties:
            key = str(key)
            if key not in property_keys:
                property_keys.append(key)
        if len(preview_features) < PREVIEW_ROWS_PER_TABLE:
            geometry = feature.get("geometry") if isinstance(feature.get("geometry"), dict) else {}
            preview_features.append(
                {
                    "type": feature.get("type", "Feature"),
                    "properties": properties,
                    "geometry_type": geometry.get("type"),
                }
            )
    return {
        "path": raw_path,
        "format": "geojson",
        "geojson": geojson,
        "feature_count": len(features),
        "property_keys": property_keys,
        "preview_features": preview_features,
    }


def _read_text_file(*, path: Path, raw_path: str) -> dict[str, Any]:
    return {
        "path": raw_path,
        "format": "text",
        "text": path.read_text(encoding="utf-8", errors="replace").strip(),
    }


def _read_excel_tables(path: Path) -> list[dict[str, Any]]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    tables: list[dict[str, Any]] = []
    for worksheet in workbook.worksheets:
        sheet_rows = [list(row) for row in worksheet.iter_rows(values_only=True)]
        if not sheet_rows:
            tables.append({"name": worksheet.title, "columns": [], "row_count": 0, "rows": []})
            continue
        columns = [_normalize_column_name(value, index) for index, value in enumerate(sheet_rows[0])]
        rows = [_row_to_record(columns, row) for row in sheet_rows[1:]]
        tables.append({"name": worksheet.title, "columns": columns, "row_count": len(rows), "rows": rows})
    return tables


def _read_csv_table(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8-sig", errors="ignore")
    reader = csv.DictReader(StringIO(text))
    columns = list(reader.fieldnames or [])
    rows = [
        {key: _coerce_csv_value(value) for key, value in row.items() if key is not None}
        for row in reader
    ]
    return {"name": path.stem, "columns": columns, "row_count": len(rows), "rows": rows}


def _row_to_record(columns: list[str], row: list[Any]) -> dict[str, Any]:
    return {column: _json_ready_value(row[index] if index < len(row) else None) for index, column in enumerate(columns)}


def _normalize_column_name(value: Any, index: int) -> str:
    if value is None or str(value).strip() == "":
        return f"column_{index + 1}"
    return str(value)


def _coerce_csv_value(value: str | None) -> Any:
    if value is None:
        return None
    text = value.strip()
    if text == "":
        return ""
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() else number


def _json_ready_value(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _json_default(value: Any) -> Any:
    return _json_ready_value(value)


def _resolve_input_path(repo_root: Path, raw_path: Any) -> Path:
    path = Path(str(raw_path or ""))
    return path if path.is_absolute() else repo_root / path


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)
