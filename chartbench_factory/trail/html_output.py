from __future__ import annotations

import json
import re
from typing import Any


def extract_html(response: dict[str, Any]) -> str:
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
    fenced = re.search(
        r"```(?:html|javascript|js)?\s*(.*?)\s*```",
        stripped,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fenced:
        return _clean_html_text(fenced.group(1))
    html_start = _first_html_index(stripped)
    if html_start >= 0:
        return _clean_html_text(stripped[html_start:])
    return None


def _first_html_index(text: str) -> int:
    indices = [
        index
        for index in (text.lower().find("<!doctype"), text.lower().find("<html"))
        if index >= 0
    ]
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
        return sanitized.replace(r"\n", "\n").replace(r'\"', '"')
