from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def extract_json_script(html: str, *, script_id: str) -> Any:
    pattern = re.compile(
        rf"<script[^>]*id=[\"']{re.escape(script_id)}[\"'][^>]*>(.*?)</script>",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(html)
    if match is None:
        raise ValueError(f"Could not find JSON script payload for id={script_id!r}.")
    return json.loads(match.group(1).strip())


def extract_js_assignment(html: str, *, variable_name: str) -> Any:
    pattern = re.compile(
        rf"\b(?:const|let|var)\s+{re.escape(variable_name)}\s*=\s*(.*?);",
        re.DOTALL,
    )
    match = pattern.search(html)
    if match is None:
        raise ValueError(f"Could not find JSON assignment for variable {variable_name!r}.")
    return json.loads(match.group(1).strip())


def load_echarts_source(
    repo_root: str | Path,
    *,
    relative_path: str | Path = "vendor/echarts/echarts-6.0.0.min.js",
) -> str:
    source_path = Path(repo_root) / relative_path
    if not source_path.is_file():
        raise FileNotFoundError(f"Missing ECharts source bundle: {source_path}")
    return source_path.read_text(encoding="utf-8")


def build_inline_echarts_page(
    *,
    title: str,
    body_html: str,
    payload: dict[str, Any],
    setup_js: str,
    echarts_source: str,
    css: str = "",
) -> str:
    escaped_payload = json.dumps(payload, ensure_ascii=False).replace("</script", "<\\/script")
    return f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{_escape_html_text(title)}</title>
    <style>
      {css}
    </style>
  </head>
  <body>
    {body_html}
    <script>{echarts_source}</script>
    <script id="chartbench-payload" type="application/json">{escaped_payload}</script>
    <script>
      window.__CHARTBENCH_REFERENCE_READY__ = false;
      const payload = JSON.parse(document.getElementById('chartbench-payload').textContent);
      {setup_js}
    </script>
  </body>
</html>
"""


def _escape_html_text(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
