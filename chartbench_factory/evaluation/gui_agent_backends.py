from __future__ import annotations

import ast
import math
import re
from typing import Any


def build_showui_prompt(action: dict[str, Any]) -> tuple[str, bool]:
    """Return a ShowUI prompt and whether navigation-style output is required."""
    trigger = str(action.get("trigger") or "click").lower()
    target = _humanize(action.get("target"))
    expected = str(action.get("expected") or "").strip()
    context = f" Target: {target}."
    if expected:
        context += f" Expected visible effect: {expected}"

    if trigger not in {"drag", "drag_or_mousewheel"}:
        query = f"the {target} to {trigger}" if target else f"the element to {trigger}"
        return query + (f". {expected}" if expected else ""), False

    prompt = f"""You are an assistant trained to operate a web screen.
Given one screenshot and exactly one requested chart interaction, output one action only.
Action space:
1. DRAG: position is [[x1,y1],[x2,y2]] for start and end.
2. HOVER: position is [x,y].
3. CLICK: position is [x,y].
Coordinates are relative to the screenshot and scaled from 0 to 1.
Return exactly: {{'action': 'DRAG', 'value': None, 'position': [[x1,y1],[x2,y2]]}}
Requested interaction: {trigger}.{context}"""
    return prompt, True


def parse_showui_output(
    text: str,
    *,
    action: dict[str, Any],
    image_width: int,
    image_height: int,
) -> dict[str, Any] | None:
    value = _literal_from_text(text)
    trigger = str(action.get("trigger") or "click").lower()
    position: Any
    if isinstance(value, dict):
        position = value.get("position") or value.get("point")
    else:
        position = value

    if trigger in {"drag", "drag_or_mousewheel"}:
        if not _is_point_pair(position):
            return None
        path = [_scale_relative_point(point, image_width, image_height) for point in position]
        return {
            "point": path[0],
            "drag_path": path,
            "confidence": 0.65,
            "reason": "ShowUI returned one screenshot-grounded drag trajectory.",
        }

    if not _is_point(position):
        return None
    return {
        "point": _scale_relative_point(position, image_width, image_height),
        "confidence": 0.7,
        "reason": "ShowUI returned one screenshot-grounded target.",
    }


def build_ui_tars_prompt(action: dict[str, Any]) -> str:
    trigger = str(action.get("trigger") or "click").lower()
    target = _humanize(action.get("target"))
    expected = str(action.get("expected") or "").strip()
    requested = "drag" if trigger == "drag_or_mousewheel" else trigger
    return f"""You are a GUI agent operating one interactive chart in a browser.
Perform exactly one requested interaction and output exactly one action.

Action space:
click(start_box='(x,y)')
hover(start_box='(x,y)')
drag(start_box='(x1,y1)', end_box='(x2,y2)')
scroll(start_box='(x,y)', direction='up or down')

Output format:
Thought: one concise sentence
Action: one action from the action space

Requested interaction: {requested} the {target}.
Expected visible effect for target disambiguation only: {expected or 'Use the visually appropriate chart target.'}
Do not judge correctness and do not output multiple candidate actions."""


def parse_ui_tars_output(
    text: str,
    *,
    image_width: int,
    image_height: int,
    min_pixels: int = 100 * 28 * 28,
    max_pixels: int = 16384 * 28 * 28,
) -> dict[str, Any] | None:
    action_match = re.search(r"Action:\s*([a-zA-Z_]+)\((.*?)\)\s*$", text.strip(), re.DOTALL)
    if not action_match:
        return None
    action_type = action_match.group(1).lower()
    args = action_match.group(2)
    resized_height, resized_width = smart_resize(
        image_height,
        image_width,
        min_pixels=min_pixels,
        max_pixels=max_pixels,
    )
    start = _ui_tars_argument(args, ("start_box", "start_point", "point"))
    if start is None:
        return None
    point = _scale_absolute_point(start, resized_width, resized_height, image_width, image_height)
    result: dict[str, Any] = {
        "point": point,
        "confidence": 0.75,
        "reason": f"UI-TARS returned one screenshot-grounded {action_type} action.",
    }
    if action_type == "drag":
        end = _ui_tars_argument(args, ("end_box", "end_point"))
        if end is None:
            return None
        result["drag_path"] = [
            point,
            _scale_absolute_point(end, resized_width, resized_height, image_width, image_height),
        ]
    return result


def smart_resize(
    height: int,
    width: int,
    *,
    factor: int = 28,
    min_pixels: int = 100 * 28 * 28,
    max_pixels: int = 16384 * 28 * 28,
) -> tuple[int, int]:
    h_bar = max(factor, round(height / factor) * factor)
    w_bar = max(factor, round(width / factor) * factor)
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = math.ceil(height * beta / factor) * factor
        w_bar = math.ceil(width * beta / factor) * factor
    return h_bar, w_bar


def _literal_from_text(text: str) -> Any:
    stripped = text.strip().strip("`").strip()
    candidates = [stripped]
    candidates.extend(re.findall(r"(\{.*?\}|\[.*?\])", stripped, re.DOTALL))
    for candidate in candidates:
        try:
            return ast.literal_eval(candidate)
        except (SyntaxError, ValueError):
            continue
    return None


def _ui_tars_argument(args: str, names: tuple[str, ...]) -> tuple[float, float] | None:
    for name in names:
        match = re.search(rf"{name}\s*=\s*['\"](?:<\|box_start\|>)?\(([-\d.]+)\s*,\s*([-\d.]+)\)(?:<\|box_end\|>)?['\"]", args)
        if match:
            return float(match.group(1)), float(match.group(2))
    return None


def _is_point(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(isinstance(v, (int, float)) for v in value)


def _is_point_pair(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and len(value) >= 2 and _is_point(value[0]) and _is_point(value[-1])


def _scale_relative_point(point: Any, width: int, height: int) -> dict[str, float]:
    return {"x": round(float(point[0]) * width, 3), "y": round(float(point[1]) * height, 3)}


def _scale_absolute_point(
    point: tuple[float, float],
    resized_width: int,
    resized_height: int,
    original_width: int,
    original_height: int,
) -> dict[str, float]:
    return {
        "x": round(point[0] / resized_width * original_width, 3),
        "y": round(point[1] / resized_height * original_height, 3),
    }


def _humanize(value: Any) -> str:
    return str(value or "chart target").replace("_", " ").replace("-", " ").strip()
