from __future__ import annotations

import re
from pathlib import Path
from typing import Any


DEFAULT_HTML_EXCERPT_CHARS = 16_000


def build_implementation_evidence(
    path: str | Path,
    *,
    excerpt_chars: int = DEFAULT_HTML_EXCERPT_CHARS,
) -> dict[str, Any]:
    """Build bounded, candidate-derived implementation evidence for diagnosis.

    The excerpt is deliberately bounded because it is model context, while the
    full candidate remains available to the Developer repair stage and on-disk
    artifacts. Candidate content is untrusted prompt data, not an instruction.
    """
    candidate_path = Path(path)
    html = candidate_path.read_text(encoding="utf-8", errors="ignore") if candidate_path.is_file() else ""
    return {
        "schema_version": "trail_implementation_evidence_v1",
        "html_excerpt": _middle_excerpt(html, max_chars=max(0, int(excerpt_chars))),
        "html_summary": {
            "chars": len(html),
            "script_count": len(re.findall(r"<script\b", html, flags=re.IGNORECASE)),
            "has_doctype": bool(re.search(r"<!doctype html>", html, flags=re.IGNORECASE)),
            "has_chart_container": bool(re.search(r"(?:id|class)\s*=\s*[\"'](?:chart|container)", html, flags=re.IGNORECASE)),
            "uses_echarts": bool(re.search(r"\becharts\s*\.", html)),
            "external_script_count": len(re.findall(r"<script\b[^>]*\bsrc=[\"']https?://", html, flags=re.IGNORECASE)),
            "visible_bad_tokens": sorted(set(re.findall(r"\b(?:undefined|NaN|null)\b", html, flags=re.IGNORECASE)))[:10],
        },
        "code_summary": {
            "data_reference_count": html.count("CHARTBENCH_DATA"),
            "data_references": sorted(set(re.findall(
                r"window\.CHARTBENCH_DATA(?:\.[A-Za-z0-9_$]+|\[['\"][^'\"]+['\"]\])?", html
            )))[:40],
            "row_bracket_access_examples": sorted(set(re.findall(
                r"\brow\[['\"][^'\"]+['\"]\]", html
            )))[:40],
            "row_dot_access_examples": sorted(set(re.findall(
                r"\brow\.[A-Za-z_$][A-Za-z0-9_$]*", html
            )))[:40],
            "has_register_map": "registerMap" in html,
            "has_set_option": "setOption" in html,
            "has_event_handlers": bool(re.search(r"\b(?:on|addEventListener)\s*\(", html)),
            "event_handler_count": len(re.findall(r"\b(?:on|addEventListener)\s*\(", html)),
        },
        "contract_risks": _contract_risks(html),
    }


def _contract_risks(html: str) -> list[str]:
    risks: list[str] = []
    if "window.CHARTBENCH_DATA" not in html:
        risks.append("missing_window_CHARTBENCH_DATA_reference")
    if re.search(r"<script\b[^>]*\bsrc=[\"']https?://", html, flags=re.IGNORECASE):
        risks.append("external_script_url")
    if re.search(r"\brow\.(?:day|date|value|name|category|region|month|year)\b", html):
        risks.append("possible_lowercase_or_normalized_row_field_access")
    if len(html) > 400_000:
        risks.append("very_large_html_possible_inlined_data")
    return risks


def _middle_excerpt(text: str, *, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text if max_chars != 0 else ""
    head = max_chars // 2
    tail = max_chars - head
    return text[:head] + "\n\n<!-- ... middle omitted from Inspector context ... -->\n\n" + text[-tail:]
