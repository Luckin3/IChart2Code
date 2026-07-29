from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "interaction_evidence_v1"


def write_action_evidence(
    *,
    repo_root: Path,
    output_dir: Path,
    task_id: str,
    action: dict[str, Any],
    candidate_html_path: Path,
    viewport: dict[str, Any],
) -> dict[str, Any]:
    action_id = str(action.get("action_id") or "interaction_action")
    overlay_path = output_dir / f"{task_id}_{action_id}_target_overlay.png"
    _draw_target_overlay(
        source_path=_resolve_path(repo_root, action.get("before_screenshot")),
        output_path=overlay_path,
        resolution=action.get("target_resolution") or {},
        viewport=viewport,
    )
    difference_crop_path = output_dir / f"{task_id}_{action_id}_difference_crop.png"
    _draw_difference_crop(
        before_path=_resolve_path(repo_root, action.get("before_screenshot")),
        after_path=_resolve_path(repo_root, action.get("after_screenshot")),
        output_path=difference_crop_path,
        resolution=action.get("target_resolution") or {},
        viewport=viewport,
    )
    action_record_path = output_dir / f"{task_id}_{action_id}_evidence.json"
    files = {
        key: _file_record(repo_root, action.get(key))
        for key in ("before_screenshot", "after_screenshot", "reset_screenshot")
        if action.get(key)
    }
    if overlay_path.is_file():
        files["target_overlay"] = _file_record(repo_root, overlay_path)
    if difference_crop_path.is_file():
        files["difference_crop"] = _file_record(repo_root, difference_crop_path)
    sequence_evidence = action.get("sequence_evidence") or []
    for item in sequence_evidence:
        if not isinstance(item, dict) or not item.get("screenshot"):
            continue
        key = f"sequence_step_{int(item.get('step') or 0):03d}"
        files[key] = _file_record(repo_root, item.get("screenshot"))

    record = {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "task_id": task_id,
        "action_id": action_id,
        "semantic_action": {
            "trigger": action.get("trigger"),
            "target": action.get("target"),
            "effect": action.get("effect"),
            "expected": action.get("expected"),
        },
        "capture_status": classify_capture_status(action),
        "candidate": {
            "path": _relpath(candidate_html_path, repo_root),
            "sha256": sha256_file(candidate_html_path),
        },
        "viewport": viewport,
        "target_resolution": action.get("target_resolution"),
        "resolution_attempts": action.get("resolution_attempts") or [],
        "action_attempts": action.get("action_attempts") or [],
        "precondition_trace": action.get("precondition_trace") or [],
        "action_trace": action.get("action_trace") or [],
        "sequence_evidence": sequence_evidence,
        "sanity": action.get("sanity") or {},
        "semantic_validation": {
            "expected_effect_observed": (action.get("sanity") or {}).get("expected_effect_observed"),
            "signals": (action.get("sanity") or {}).get("expected_effect_signals") or [],
            "details": (action.get("sanity") or {}).get("expected_effect_details") or {},
        },
        "runtime": {
            "before_state": action.get("before_state") or {},
            "after_state": action.get("after_state") or {},
            "reset_state": action.get("reset_state"),
        },
        "remote_requests": action.get("remote_requests") or [],
        "files": files,
    }
    _write_json(action_record_path, record)
    return {
        "action_id": action_id,
        "capture_status": record["capture_status"],
        "record_path": _relpath(action_record_path, repo_root),
        "record_sha256": sha256_file(action_record_path),
        "target_overlay": _relpath(overlay_path, repo_root) if overlay_path.is_file() else None,
        "difference_crop": _relpath(difference_crop_path, repo_root) if difference_crop_path.is_file() else None,
        "sequence_evidence": sequence_evidence,
        "files": files,
    }


def write_task_evidence_manifest(
    *,
    repo_root: Path,
    output_dir: Path,
    task_id: str,
    candidate_html_path: Path,
    viewport: dict[str, Any],
    action_entries: list[dict[str, Any]],
    browser_isolation: str,
) -> Path:
    manifest_path = output_dir / f"{task_id}.interaction_evidence_manifest.json"
    status_counts: dict[str, int] = {}
    for entry in action_entries:
        status = str(entry.get("capture_status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "task_id": task_id,
        "candidate": {
            "path": _relpath(candidate_html_path, repo_root),
            "sha256": sha256_file(candidate_html_path),
        },
        "viewport": viewport,
        "isolation": {
            "browser": browser_isolation,
            "network": "http_https_websocket_and_ftp_blocked",
            "container": _running_in_container(),
        },
        "action_count": len(action_entries),
        "capture_status_counts": status_counts,
        "actions": action_entries,
    }
    _write_json(manifest_path, manifest)
    return manifest_path


def classify_capture_status(action: dict[str, Any]) -> str:
    status = str(action.get("status") or "")
    if status == "unresolved":
        return "target_unresolved"
    if status == "failed" or action.get("error"):
        return "execution_failed"
    sanity = action.get("sanity") or {}
    if not sanity.get("state_changed") and not sanity.get("screenshot_changed"):
        return "captured_no_observable_change"
    return "captured_with_observable_change"


def sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _draw_target_overlay(
    *,
    source_path: Path | None,
    output_path: Path,
    resolution: dict[str, Any],
    viewport: dict[str, Any],
) -> None:
    if source_path is None or not source_path.is_file():
        return
    point = resolution.get("point")
    if not isinstance(point, dict) or point.get("x") is None or point.get("y") is None:
        return
    from PIL import Image, ImageDraw

    try:
        source_image = Image.open(source_path).convert("RGB")
    except Exception:
        # A debug overlay is optional evidence and must never invalidate the
        # original screenshots or the executable action record.
        return
    with source_image as image:
        width = float(viewport.get("width") or image.width)
        height = float(viewport.get("height") or image.height)
        scale_x = image.width / width if width else 1.0
        scale_y = image.height / height if height else 1.0

        def scaled(raw: dict[str, Any]) -> tuple[float, float]:
            return float(raw["x"]) * scale_x, float(raw["y"]) * scale_y

        draw = ImageDraw.Draw(image)
        drag_path = resolution.get("drag_path") or []
        valid_path = [scaled(item) for item in drag_path if isinstance(item, dict) and item.get("x") is not None and item.get("y") is not None]
        if len(valid_path) >= 2:
            draw.line(valid_path, fill=(255, 64, 64), width=4)
            for x, y in valid_path:
                draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=(255, 64, 64), outline=(255, 255, 255), width=2)
        else:
            x, y = scaled(point)
            draw.ellipse((x - 9, y - 9, x + 9, y + 9), outline=(255, 64, 64), width=4)
            draw.line((x - 14, y, x + 14, y), fill=(255, 64, 64), width=2)
            draw.line((x, y - 14, x, y + 14), fill=(255, 64, 64), width=2)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(output_path)


def _draw_difference_crop(
    *,
    before_path: Path | None,
    after_path: Path | None,
    output_path: Path,
    resolution: dict[str, Any],
    viewport: dict[str, Any],
) -> None:
    """Write a compact before/after/difference panel for the changed region."""
    if before_path is None or after_path is None or not before_path.is_file() or not after_path.is_file():
        return
    from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageOps

    try:
        before = Image.open(before_path).convert("RGB")
        after = Image.open(after_path).convert("RGB")
    except Exception:
        return
    with before, after:
        if before.size != after.size:
            return
        difference = ImageChops.difference(before, after)
        bbox = difference.getbbox()
        if bbox is None:
            point = resolution.get("point") or {}
            width = float(viewport.get("width") or before.width)
            height = float(viewport.get("height") or before.height)
            x = float(point.get("x") or width / 2) * before.width / max(width, 1)
            y = float(point.get("y") or height / 2) * before.height / max(height, 1)
            bbox = (int(x - 180), int(y - 130), int(x + 180), int(y + 130))
        left, top, right, bottom = bbox
        pad = 24
        left = max(0, left - pad)
        top = max(0, top - pad)
        right = min(before.width, right + pad)
        bottom = min(before.height, bottom + pad)
        if right <= left or bottom <= top:
            return

        crops = [before.crop((left, top, right, bottom)), after.crop((left, top, right, bottom))]
        diff_crop = difference.crop((left, top, right, bottom)).convert("L")
        diff_crop = ImageEnhance.Contrast(ImageOps.autocontrast(diff_crop)).enhance(2.0)
        diff_rgb = Image.new("RGB", diff_crop.size, "white")
        diff_rgb.paste((255, 45, 45), mask=diff_crop)
        crops.append(diff_rgb)

        target_width, target_height = 360, 260
        rendered = []
        for crop in crops:
            preview = crop.copy()
            preview.thumbnail((target_width, target_height), Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", (target_width, target_height), "white")
            canvas.paste(preview, ((target_width - preview.width) // 2, (target_height - preview.height) // 2))
            rendered.append(canvas)
        header = 28
        panel = Image.new("RGB", (target_width * 3, target_height + header), "white")
        draw = ImageDraw.Draw(panel)
        for index, (label, preview) in enumerate(zip(("BEFORE", "AFTER", "PIXEL DIFF"), rendered)):
            x = index * target_width
            panel.paste(preview, (x, header))
            draw.text((x + 10, 7), label, fill=(31, 41, 55))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        panel.save(output_path)


def _file_record(repo_root: Path, value: Any) -> dict[str, Any] | None:
    path = value if isinstance(value, Path) else _resolve_path(repo_root, value)
    if path is None or not path.is_file():
        return None
    return {
        "path": _relpath(path, repo_root),
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
    }


def _resolve_path(repo_root: Path, value: Any) -> Path | None:
    if value is None:
        return None
    path = Path(str(value))
    return path if path.is_absolute() else repo_root / path


def _relpath(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Resolver backends may return native ``datetime``/``Path`` objects in
    # runtime traces (for example, UI-TARS request metadata).  Evidence is a
    # persistence boundary, so normalize these values here instead of letting
    # one non-JSON value abort an otherwise valid benchmark run.
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default) + "\n", encoding="utf-8")


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _running_in_container() -> bool:
    return os.environ.get("CHARTBENCH_CONTAINERIZED", "").strip().lower() in {"1", "true", "yes"} or Path(
        "/.dockerenv"
    ).exists()
