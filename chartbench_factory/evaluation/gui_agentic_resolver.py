from __future__ import annotations

import base64
import json
import math
import mimetypes
from pathlib import Path
from typing import Any
from typing import Protocol
from urllib import request

from .prompt_templates import render_prompt_template
from .static_visual_judge import OpenAICompatibleVisionJudgeClient
from chartbench_factory.seeds.llm_client import load_llm_config


class GuiAgentVisionClient(Protocol):
    def complete_json_with_images(self, prompt: str, image_paths: list[Path]) -> dict[str, Any]: ...


class ComputerUseResponsesClient(Protocol):
    def create_response(self, payload: dict[str, Any]) -> dict[str, Any]: ...


class LocalGuiAgentClient(Protocol):
    def resolve(self, payload: dict[str, Any]) -> dict[str, Any]: ...


class OpenAIGuiAgenticResolver:
    def __init__(
        self,
        *,
        config_path: str | Path | None = None,
        client: GuiAgentVisionClient | None = None,
    ) -> None:
        if client is None and config_path is None:
            raise ValueError("Either client or config_path is required.")
        self.client = client or OpenAICompatibleVisionJudgeClient(config_path)  # type: ignore[arg-type]

    def resolve(
        self,
        *,
        task: dict[str, Any],
        action: dict[str, Any],
        before_screenshot_path: str | Path,
        candidate_html_path: str | Path,
    ) -> dict[str, Any] | None:
        before_screenshot_path = Path(before_screenshot_path)
        candidate_html_path = Path(candidate_html_path)
        prompt = build_gui_agentic_resolver_prompt(
            task=task,
            action=action,
            candidate_html_path=candidate_html_path,
            candidate_code_summary=_candidate_code_summary(candidate_html_path),
        )
        response = self.client.complete_json_with_images(prompt, [before_screenshot_path])
        return _normalize_gui_agent_response(response)


class OpenAIComputerUseGuiAgenticResolver:
    def __init__(
        self,
        *,
        config_path: str | Path,
        client: ComputerUseResponsesClient | None = None,
    ) -> None:
        self.config = load_llm_config(config_path)
        self.client = client or _OpenAIResponsesClient(self.config)

    def resolve(
        self,
        *,
        task: dict[str, Any],
        action: dict[str, Any],
        before_screenshot_path: str | Path,
        candidate_html_path: str | Path,
    ) -> dict[str, Any] | None:
        before_screenshot_path = Path(before_screenshot_path)
        candidate_html_path = Path(candidate_html_path)
        prompt = build_gui_agentic_resolver_prompt(
            task=task,
            action=action,
            candidate_html_path=candidate_html_path,
            candidate_code_summary=_candidate_code_summary(candidate_html_path),
        )
        payload = self._build_payload(task=task, prompt=prompt, screenshot_path=before_screenshot_path)
        response = self.client.create_response(payload)
        return _normalize_computer_use_response(response)

    def _build_payload(self, *, task: dict[str, Any], prompt: str, screenshot_path: Path) -> dict[str, Any]:
        viewport = task.get("viewport") or {}
        width = int(viewport.get("width") or 1200)
        height = int(viewport.get("height") or 900)
        payload: dict[str, Any] = {
            "model": self.config.model,
            "tools": [
                {
                    "type": "computer_use_preview",
                    "display_width": width,
                    "display_height": height,
                    "environment": "browser",
                }
            ],
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {"type": "input_image", "image_url": _image_data_url(screenshot_path)},
                    ],
                }
            ],
            "truncation": "auto",
        }
        return payload


class LocalHttpGuiAgenticResolver:
    """Screenshot-only resolver backed by the local ShowUI/UI-TARS service."""

    def __init__(
        self,
        *,
        config_path: str | Path,
        client: LocalGuiAgentClient | None = None,
    ) -> None:
        self.config = json.loads(Path(config_path).read_text(encoding="utf-8"))
        self.client = client or _LocalGuiAgentHttpClient(self.config)

    def resolve(
        self,
        *,
        task: dict[str, Any],
        action: dict[str, Any],
        before_screenshot_path: str | Path,
        candidate_html_path: str | Path,
    ) -> dict[str, Any] | None:
        del candidate_html_path  # Local GUI models are deliberately screenshot-only.
        viewport = task.get("viewport") or {}
        payload = {
            "model": self.config.get("model"),
            "task_id": task.get("task_id"),
            "instruction": task.get("instruction", ""),
            "action": action,
            "viewport": {
                "width": int(viewport.get("width") or 1200),
                "height": int(viewport.get("height") or 900),
            },
            "image_url": _image_data_url(Path(before_screenshot_path)),
        }
        response = self.client.resolve(payload)
        resolution = response.get("resolution") if isinstance(response, dict) else None
        if not isinstance(resolution, dict):
            resolution = response
        normalized = _normalize_gui_agent_response(resolution)
        if normalized is None:
            return None
        width = int(viewport.get("width") or 1200)
        height = int(viewport.get("height") or 900)
        if not _resolution_within_viewport(normalized, width=width, height=height):
            return None
        backend = str(response.get("backend") or self.config.get("backend") or "local")
        normalized["method"] = f"gui_agentic_{backend.replace('-', '_')}"
        normalized["backend"] = backend
        normalized["model"] = str(response.get("model") or self.config.get("model") or "")
        requested_target = str(action.get("target") or "").strip().lower()
        if requested_target:
            # The GUI model is the grounding mechanism for this fallback.  Its
            # claimed target role is recorded explicitly, while the downstream
            # target-specific runtime gate still has to observe the requested
            # effect (and can reject conflicting chart-series events).
            normalized.setdefault("semantic_role_hint", requested_target)
            normalized.setdefault(
                "target_identity", f"gui_grounded_{requested_target}"
            )
        if response.get("latency_s") is not None:
            normalized["latency_s"] = float(response["latency_s"])
        if response.get("raw_output"):
            normalized["raw_output"] = str(response["raw_output"])
        return normalized


class _OpenAIResponsesClient:
    def __init__(self, config: Any):
        self.config = config
        self.last_response_document: dict[str, Any] | None = None

    def create_response(self, payload: dict[str, Any]) -> dict[str, Any]:
        endpoint = f"{self.config.base_url.rstrip('/')}{self.config.request_path}"
        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {self.config.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "InteractiveChartBench/1.0",
            },
            method="POST",
        )
        with request.urlopen(req, timeout=self.config.timeout_s) as response:
            document = json.loads(response.read().decode("utf-8"))
        self.last_response_document = document
        return document


class _LocalGuiAgentHttpClient:
    def __init__(self, config: dict[str, Any]):
        self.config = config

    def resolve(self, payload: dict[str, Any]) -> dict[str, Any]:
        endpoint = (
            f"{str(self.config.get('base_url') or 'http://127.0.0.1:8011').rstrip('/')}"
            f"{self.config.get('request_path') or '/resolve'}"
        )
        req = request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.config.get('api_key') or 'local'}",
                "Content-Type": "application/json",
                "User-Agent": "InteractiveChartBench/1.0",
            },
            method="POST",
        )
        timeout = int(self.config.get("timeout_s") or 300)
        with request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))


def build_gui_agentic_resolver_prompt(
    *,
    task: dict[str, Any],
    action: dict[str, Any],
    candidate_html_path: str | Path,
    candidate_code_summary: str,
) -> str:
    return render_prompt_template(
        "gui_agentic_resolver.txt",
        {
            "task_id": task.get("task_id") or "",
            "instruction": task.get("instruction", ""),
            "candidate_html_path": candidate_html_path,
            "action": json.dumps(action, ensure_ascii=False),
            "candidate_code_summary": candidate_code_summary,
        },
    )


def _candidate_code_summary(path: Path) -> str:
    if not path.is_file():
        return ""
    html = path.read_text(encoding="utf-8", errors="ignore")
    needles = ["setOption", "tooltip", "legend", "visualMap", "dataZoom", "series", "onclick", "mouseover"]
    snippets: list[str] = []
    for needle in needles:
        index = html.find(needle)
        if index >= 0:
            snippets.append(html[max(0, index - 300) : index + 900])
    summary = "\n---\n".join(snippets) or html[:2500]
    return summary[:6000]


def _normalize_gui_agent_response(response: dict[str, Any]) -> dict[str, Any] | None:
    point = _normalize_point(response.get("point"))
    if point is None:
        return None
    result: dict[str, Any] = {
        "method": "gui_agentic",
        "point": point,
        "confidence": float(response.get("confidence") or 0.0),
        "reason": response.get("reason") or "GUI agent returned target coordinates.",
    }
    normalized_path = _normalize_point_list(response.get("drag_path"))
    if len(normalized_path) >= 2:
        result["drag_path"] = normalized_path
    return result


def _resolution_within_viewport(
    resolution: dict[str, Any], *, width: int, height: int
) -> bool:
    """Reject GUI coordinates that cannot be executed in the captured viewport."""
    points = [resolution.get("point"), *(resolution.get("drag_path") or [])]
    for point in points:
        if not isinstance(point, dict):
            return False
        try:
            x = float(point["x"])
            y = float(point["y"])
        except (KeyError, TypeError, ValueError):
            return False
        if not math.isfinite(x) or not math.isfinite(y):
            return False
        if not (0.0 <= x < float(width) and 0.0 <= y < float(height)):
            return False
    return True


def _normalize_computer_use_response(response: dict[str, Any]) -> dict[str, Any] | None:
    computer_call = _first_computer_call(response)
    if not computer_call:
        return None
    action = computer_call.get("action") or {}
    if not isinstance(action, dict):
        return None
    action_type = str(action.get("type") or "")
    result: dict[str, Any] = {
        "method": "gui_agentic_computer_use",
        "confidence": 0.7,
        "reason": f"Computer Use proposed a {action_type or 'GUI'} action.",
        "computer_use_action": action,
    }
    if action_type == "drag":
        drag_path = _normalize_point_list(action.get("path") or action.get("drag_path"))
        if len(drag_path) < 2:
            return None
        result["point"] = drag_path[0]
        result["drag_path"] = drag_path
        return result
    point = _point_from_action(action)
    if not point:
        return None
    result["point"] = point
    return result


def _first_computer_call(response: dict[str, Any]) -> dict[str, Any] | None:
    for item in response.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "computer_call":
            return item
    return None


def _point_from_action(action: dict[str, Any]) -> dict[str, int | float] | None:
    if action.get("x") is not None and action.get("y") is not None:
        return _normalize_point({"x": action.get("x"), "y": action.get("y")})
    for key in ("coordinate", "point", "position"):
        candidate = _normalize_point(action.get(key))
        if candidate is not None:
            return candidate
    return None


def _normalize_point_list(raw_points: Any) -> list[dict[str, int | float]]:
    points: list[dict[str, int | float]] = []
    if not isinstance(raw_points, list):
        return points
    for raw_point in raw_points:
        point = _normalize_point(raw_point)
        if point is not None:
            points.append(point)
    return points


def _normalize_point(value: Any) -> dict[str, int | float] | None:
    if not isinstance(value, dict):
        return None
    try:
        x = float(value["x"])
        y = float(value["y"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return {"x": _round(x), "y": _round(y)}


def _image_data_url(path: Path) -> str:
    mime_type = mimetypes.guess_type(path.name)[0] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _round(value: Any) -> float | int:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Coordinate must be finite.")
    rounded = round(number, 3)
    return int(rounded) if rounded.is_integer() else rounded
