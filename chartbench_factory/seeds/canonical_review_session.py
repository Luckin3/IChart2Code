from __future__ import annotations

import html
import json
import mimetypes
from copy import deepcopy
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .benchmark_task_review_assets import load_seed_benchmark_review_assets
from .canonical_review_gallery import _iter_review_task_roots, collect_seed_gallery_records


BENCHMARK_REVIEW_FIELDS = {
    "benchmark_input_rubric_human_checked",
    "human_check_notes",
}


class SeedReviewStore:
    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = Path(repo_root)
        self.review_root = self.repo_root / "artifacts" / "benchmark" / "canonical" / "_review"
        self.review_root.mkdir(parents=True, exist_ok=True)

    def load_seed_review(self, seed_id: str) -> dict[str, Any]:
        review_path = self.review_path(seed_id)
        if not review_path.is_file():
            return self._normalize_seed_review_payload(
                seed_id,
                {
                    "seed_id": seed_id,
                    "updated_at": None,
                    "tasks": {},
                },
            )

        payload = json.loads(review_path.read_text(encoding="utf-8"))
        normalized_payload = self._normalize_seed_review_payload(seed_id, payload)
        if normalized_payload != payload:
            review_path.write_text(json.dumps(normalized_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return normalized_payload

    def _normalize_seed_review_payload(
        self,
        seed_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        tasks = payload.get("tasks", {})
        if not isinstance(tasks, dict):
            tasks = {}
        allowed_task_ids = {
            task_root.name
            for task_root in _iter_review_task_roots(self.repo_root, seed_id=seed_id)
        }
        normalized_tasks = {}
        for task_id, review in tasks.items():
            if task_id not in allowed_task_ids or not isinstance(review, dict):
                continue
            normalized_review = self._normalize_task_review(review)
            if normalized_review:
                normalized_tasks[task_id] = normalized_review
        return {
            "seed_id": seed_id,
            "updated_at": payload.get("updated_at"),
            "tasks": normalized_tasks,
        }

    def _normalize_task_review(self, review: dict[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        if "benchmark_input_rubric_human_checked" in review:
            normalized["benchmark_input_rubric_human_checked"] = bool(
                review.get("benchmark_input_rubric_human_checked")
            )
        if str(review.get("human_check_notes", "")).strip():
            normalized["human_check_notes"] = str(review.get("human_check_notes", "")).strip()
        return {
            key: value
            for key, value in normalized.items()
            if key in BENCHMARK_REVIEW_FIELDS
        }

    def review_path(self, seed_id: str) -> Path:
        return self.review_root / f"{seed_id}.review.json"

    def save_task_review(
        self,
        *,
        seed_id: str,
        task_id: str,
        review_update: dict[str, Any],
    ) -> dict[str, Any]:
        payload = self.load_seed_review(seed_id)
        tasks = payload.setdefault("tasks", {})
        existing = tasks.get(task_id, {})
        tasks[task_id] = self._normalize_task_review({**existing, **review_update})
        if not tasks[task_id]:
            tasks.pop(task_id)
        payload["seed_id"] = seed_id
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()

        review_path = self.review_path(seed_id)
        review_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload


def build_seed_review_session(
    repo_root: str | Path,
    seed_id: str,
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    store = SeedReviewStore(repo_root)
    records = collect_seed_gallery_records(repo_root, seed_id)
    benchmark_assets = load_seed_benchmark_review_assets(repo_root, seed_id)
    _attach_benchmark_review_assets(records, benchmark_assets)
    review_payload = store.load_seed_review(seed_id)
    seed_index = collect_reviewable_seed_index(repo_root)
    session_path = store.review_root / f"{seed_id}.session.html"

    session_path.write_text(
        _render_review_session_html(
            seed_id=seed_id,
            records=records,
            review_payload=review_payload,
            seed_index=seed_index,
            review_api_path=f"/api/review/{seed_id}",
            seed_href_map={row["seed_id"]: f"./{row['seed_id']}.session.html" for row in seed_index},
            enable_server_navigation=False,
        ),
        encoding="utf-8",
    )

    return {
        "seed_id": seed_id,
        "task_count": len(records),
        "session_path": session_path.relative_to(repo_root).as_posix(),
        "review_path": store.review_path(seed_id).relative_to(repo_root).as_posix(),
        "tasks": records,
    }


def collect_reviewable_seed_index(repo_root: str | Path) -> list[dict[str, Any]]:
    repo_root = Path(repo_root)
    store = SeedReviewStore(repo_root)
    seed_ids = sorted(
        {
            task_root.name.split("_d")[0]
            for task_root in _iter_review_task_roots(repo_root)
        }
    )

    rows: list[dict[str, Any]] = []
    for seed_id in seed_ids:
        records = collect_seed_gallery_records(repo_root, seed_id)
        record_task_ids = {record["task_id"] for record in records}
        review_payload = store.load_seed_review(seed_id)
        reviewed_task_count = sum(
            1
            for task_id, review in review_payload.get("tasks", {}).items()
            if task_id in record_task_ids
            and any(
                str(review.get(field, "")).strip()
                for field in (
                    "benchmark_input_rubric_human_checked",
                    "human_check_notes",
                )
            )
        )
        rows.append(
            {
                "seed_id": seed_id,
                "task_count": len(records),
                "reviewed_task_count": reviewed_task_count,
            }
        )
    return rows


def _attach_benchmark_review_assets(
    records: list[dict[str, Any]],
    benchmark_assets: dict[str, dict[str, Any]],
) -> None:
    public_tasks = benchmark_assets.get("public_tasks", {})
    rubrics = benchmark_assets.get("rubrics", {})
    for record in records:
        task_id = str(record.get("task_id", ""))
        record["public_task_input"] = public_tasks.get(task_id, {})
        record["rubric_design"] = rubrics.get(task_id, {})


def create_review_session_server(
    *,
    repo_root: str | Path,
    seed_id: str,
    host: str = "127.0.0.1",
    port: int = 8766,
) -> ThreadingHTTPServer:
    repo_root = Path(repo_root)
    store = SeedReviewStore(repo_root)
    seed_index = collect_reviewable_seed_index(repo_root)
    seed_ids = [row["seed_id"] for row in seed_index]
    if not seed_ids:
        raise FileNotFoundError("No reviewable canonical seed folders found.")
    default_seed_id = seed_id if seed_id in seed_ids else seed_ids[0]
    records_by_seed = {
        listed_seed_id: collect_seed_gallery_records(repo_root, listed_seed_id)
        for listed_seed_id in seed_ids
    }
    for listed_seed_id, records in records_by_seed.items():
        _attach_benchmark_review_assets(records, load_seed_benchmark_review_assets(repo_root, listed_seed_id))
    session_payload = build_seed_review_session(repo_root, default_seed_id)
    session_url_path = f"/review/{default_seed_id}"
    legacy_session_path = "/" + session_payload["session_path"]
    handler_class = build_review_session_handler(
        repo_root=repo_root,
        default_seed_id=default_seed_id,
        store=store,
        session_url_path=session_url_path,
        legacy_session_path=legacy_session_path,
        seed_index=seed_index,
        records_by_seed=records_by_seed,
    )
    return ThreadingHTTPServer((host, port), handler_class)


def build_review_session_handler(
    *,
    repo_root: Path,
    default_seed_id: str,
    store: SeedReviewStore,
    session_url_path: str,
    legacy_session_path: str,
    seed_index: list[dict[str, Any]],
    records_by_seed: dict[str, list[dict[str, Any]]],
) -> type[BaseHTTPRequestHandler]:
    seed_ids = [row["seed_id"] for row in seed_index]
    seed_href_map = {seed_id: f"/review/{seed_id}" for seed_id in seed_ids}

    class ReviewSessionHandler(BaseHTTPRequestHandler):
        server_version = "ChartBenchReviewSession/0.1"

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/":
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", session_url_path)
                self.end_headers()
                return

            if path == legacy_session_path:
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", session_url_path)
                self.end_headers()
                return

            if path == "/api/seed-index":
                self._send_json(HTTPStatus.OK, {"seeds": seed_index, "default_seed_id": default_seed_id})
                return

            if path.startswith("/api/review/"):
                requested_seed_id = path.removeprefix("/api/review/")
                if requested_seed_id not in records_by_seed:
                    self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Unknown seed."})
                    return
                payload = store.load_seed_review(requested_seed_id)
                self._send_json(HTTPStatus.OK, payload)
                return

            if path.startswith("/review/"):
                requested_seed_id = path.removeprefix("/review/")
                if requested_seed_id not in records_by_seed:
                    self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Unknown seed."})
                    return
                self._serve_review_page(requested_seed_id)
                return

            self._serve_repo_file(path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if not parsed.path.startswith("/api/review/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found."})
                return
            requested_seed_id = parsed.path.removeprefix("/api/review/")
            if requested_seed_id not in records_by_seed:
                self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Unknown seed."})
                return

            payload = self._read_json_body()
            if payload is None:
                return

            task_id = payload.get("task_id")
            review_update = payload.get("review_update")
            allowed_task_ids = {record["task_id"] for record in records_by_seed[requested_seed_id]}

            if not isinstance(task_id, str) or task_id not in allowed_task_ids:
                self._send_json(HTTPStatus.BAD_REQUEST, {"detail": "Unknown or missing task_id."})
                return
            if not isinstance(review_update, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"detail": "Expected review_update object."})
                return

            saved = store.save_task_review(
                seed_id=requested_seed_id,
                task_id=task_id,
                review_update=review_update,
            )
            self._send_json(HTTPStatus.OK, saved)

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            return

        def _read_json_body(self) -> dict[str, Any] | None:
            content_length = int(self.headers.get("Content-Length", "0"))
            try:
                body = self.rfile.read(content_length).decode("utf-8") if content_length else "{}"
                payload = json.loads(body)
            except json.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"detail": "Invalid JSON request body."})
                return None

            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"detail": "Expected JSON object body."})
                return None
            return payload

        def _serve_repo_file(self, request_path: str) -> None:
            relative = request_path.lstrip("/")
            if not relative:
                self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found."})
                return

            target_path = (repo_root / unquote(relative)).resolve()
            if not target_path.is_file() or repo_root.resolve() not in target_path.parents:
                self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Static file not found."})
                return

            content_type, _ = mimetypes.guess_type(target_path.name)
            data = target_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _serve_review_page(self, requested_seed_id: str) -> None:
            fresh_records = collect_seed_gallery_records(repo_root, requested_seed_id)
            _attach_benchmark_review_assets(
                fresh_records,
                load_seed_benchmark_review_assets(repo_root, requested_seed_id),
            )
            html = _render_review_session_html(
                seed_id=requested_seed_id,
                records=fresh_records,
                review_payload=store.load_seed_review(requested_seed_id),
                seed_index=seed_index,
                review_api_path=f"/api/review/{requested_seed_id}",
                seed_href_map=seed_href_map,
                enable_server_navigation=True,
            )
            data = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return ReviewSessionHandler


def _render_review_session_html(
    *,
    seed_id: str,
    records: list[dict[str, Any]],
    review_payload: dict[str, Any],
    seed_index: list[dict[str, Any]],
    review_api_path: str,
    seed_href_map: dict[str, str],
    enable_server_navigation: bool,
) -> str:
    render_records = [
        _normalize_record_for_review_page(record, enable_server_navigation=enable_server_navigation)
        for record in records
    ]
    _replace_embedded_verification_details_with_status(render_records)
    cards = "\n".join(
        _render_task_card(record)
        for record in render_records
    )
    seed_interaction_observations = next(
        (
            list(record.get("seed_interaction_observations", []))
            for record in render_records
            if record.get("seed_interaction_observations")
        ),
        [],
    )
    seed_interaction_block = _render_seed_interaction_block(seed_interaction_observations)
    task_json = json.dumps(render_records, ensure_ascii=False)
    review_json = json.dumps(review_payload, ensure_ascii=False)
    seed_index_json = json.dumps(seed_index, ensure_ascii=False)
    seed_href_map_json = json.dumps(seed_href_map, ensure_ascii=False)
    current_seed_position = next(
        (index for index, row in enumerate(seed_index) if row["seed_id"] == seed_id),
        0,
    )
    current_seed_stats = seed_index[current_seed_position] if seed_index else {
        "seed_id": seed_id,
        "task_count": len(records),
        "reviewed_task_count": 0,
    }
    prev_seed_id = seed_index[current_seed_position - 1]["seed_id"] if current_seed_position > 0 else None
    next_seed_id = (
        seed_index[current_seed_position + 1]["seed_id"]
        if current_seed_position < len(seed_index) - 1
        else None
    )
    prev_href = seed_href_map.get(prev_seed_id, "#") if prev_seed_id else "#"
    next_href = seed_href_map.get(next_seed_id, "#") if next_seed_id else "#"
    prev_disabled_attr = 'aria-disabled="true"' if not prev_seed_id else ""
    next_disabled_attr = 'aria-disabled="true"' if not next_seed_id else ""
    seed_options = "\n".join(
        f'<option value="{seed_href_map[row["seed_id"]]}" {"selected" if row["seed_id"] == seed_id else ""}>'
        f'{row["seed_id"]} ({row["task_count"]} tasks)</option>'
        for row in seed_index
    )
    initial_verification_status = (
        str(render_records[0].get("canonical_verification_status") or "")
        if render_records
        else ""
    )
    if initial_verification_status == "verified":
        initial_verification_text = "Canonical Verification: Passed"
        initial_verification_class = "verification-status pass"
    elif initial_verification_status:
        initial_verification_text = f"Canonical Verification: {initial_verification_status}"
        initial_verification_class = "verification-status fail"
    else:
        initial_verification_text = "Canonical Verification: Not Available"
        initial_verification_class = "verification-status"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{seed_id} review session</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f4f1ea;
      --panel: #fffdf8;
      --ink: #1f1d1a;
      --muted: #6d6459;
      --line: #d7cbb9;
      --accent: #0f766e;
      --accent-soft: #dff4f0;
      --shadow: 0 18px 50px rgba(72, 49, 20, 0.08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 24px;
      background: var(--bg);
      color: var(--ink);
      font: 15px/1.5 "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    .layout {{
      display: grid;
      grid-template-columns: minmax(520px, 1fr) minmax(560px, 42vw);
      gap: 20px;
      align-items: start;
    }}
    .board, .review-panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 22px;
      box-shadow: var(--shadow);
    }}
    .board {{
      padding: 22px;
    }}
    .header {{
      display: flex;
      justify-content: space-between;
      gap: 14px;
      align-items: baseline;
      margin-bottom: 18px;
    }}
    .header-main {{
      display: grid;
      gap: 4px;
    }}
    .header h1 {{
      margin: 0;
      font-size: 28px;
    }}
    .meta {{
      color: var(--muted);
      font-size: 13px;
    }}
    .seed-switcher {{
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
      justify-content: flex-end;
    }}
    .seed-switcher a,
    .seed-switcher select {{
      border: 1px solid var(--line);
      border-radius: 999px;
      background: white;
      color: var(--ink);
      text-decoration: none;
      padding: 8px 12px;
      font: inherit;
    }}
    .seed-switcher a[aria-disabled="true"] {{
      opacity: 0.5;
      pointer-events: none;
    }}
    .task-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 16px;
    }}
    .seed-context {{
      display: grid;
      gap: 10px;
      margin-bottom: 18px;
      padding: 14px 16px;
      border: 1px solid var(--line);
      border-radius: 18px;
      background: #f8f4ed;
    }}
    .seed-context h2 {{
      margin: 0;
      font-size: 16px;
    }}
    .seed-context ul {{
      margin: 0;
      padding-left: 18px;
      color: var(--ink);
    }}
    .seed-context li + li {{
      margin-top: 6px;
    }}
    .task-card {{
      padding: 16px;
      border: 1px solid var(--line);
      border-radius: 18px;
      background: white;
      cursor: pointer;
      display: grid;
      gap: 10px;
    }}
    .task-card.active {{
      border-color: var(--accent);
      box-shadow: inset 0 0 0 1px var(--accent);
      background: #fcfffe;
    }}
    .task-card h2 {{
      margin: 0;
      font-size: 18px;
    }}
    .task-id {{
      margin: 0;
      color: var(--muted);
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }}
    .preview {{
      display: grid;
      gap: 10px;
    }}
    .comparison {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
    }}
    .preview-pane {{
      min-height: 160px;
      display: grid;
      grid-template-rows: auto minmax(0, 1fr);
      border: 1px dashed var(--line);
      border-radius: 14px;
      overflow: hidden;
      background: #faf7f1;
    }}
    .preview-label {{
      padding: 8px 10px;
      font-size: 12px;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.04em;
      border-bottom: 1px dashed var(--line);
      background: rgba(255, 253, 248, 0.92);
    }}
    .preview-frame {{
      min-height: 140px;
      display: grid;
      place-items: center;
    }}
    .preview img {{
      width: 100%;
      height: 100%;
      display: block;
      object-fit: contain;
      background: white;
    }}
    .preview-empty {{
      color: var(--muted);
      padding: 18px;
      text-align: center;
    }}
    .task-actions {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
    }}
    .task-actions a {{
      color: var(--ink);
      text-decoration: none;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 6px 10px;
      font-size: 13px;
      background: #fffaf3;
    }}
    .review-panel {{
      position: sticky;
      top: 24px;
      padding: 18px;
      display: grid;
      gap: 12px;
      min-width: 0;
    }}
    .review-panel h2, .review-panel h3 {{
      margin: 0;
    }}
    .selected-task {{
      padding: 10px 12px;
      border-radius: 14px;
      background: #f8f4ed;
      border: 1px solid var(--line);
    }}
    .verification-status {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: fit-content;
      min-height: 34px;
      padding: 7px 12px;
      border-radius: 999px;
      border: 1px solid var(--line);
      background: #f8f4ed;
      color: var(--muted);
      font-size: 13px;
      font-weight: 700;
    }}
    .verification-status.pass {{
      background: #dff4f0;
      border-color: #83c5b8;
      color: #0f766e;
    }}
    .verification-status.fail {{
      background: #fee2e2;
      border-color: #fca5a5;
      color: #991b1b;
    }}
    .review-form {{
      display: grid;
      gap: 10px;
    }}
    .review-form label {{
      display: grid;
      gap: 6px;
      font-size: 13px;
      color: var(--muted);
    }}
    .check-row {{
      display: flex !important;
      grid-template-columns: none !important;
      align-items: center;
      gap: 10px;
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: 14px;
      background: #fffaf3;
      color: var(--ink) !important;
      font-weight: 700;
    }}
    .check-row input {{
      width: 18px !important;
      height: 18px;
      padding: 0 !important;
      accent-color: var(--accent);
    }}
    .review-form input,
    .review-form select,
    .review-form textarea {{
      width: 100%;
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: 12px;
      font: inherit;
      background: white;
      color: var(--ink);
    }}
    .review-form textarea {{
      min-height: 90px;
      resize: vertical;
    }}
    .actions {{
      display: flex;
      gap: 10px;
      align-items: center;
    }}
    .button {{
      border: 1px solid transparent;
      background: var(--accent);
      color: white;
      padding: 10px 14px;
      border-radius: 999px;
      font: inherit;
      cursor: pointer;
    }}
    .status-text {{
      color: var(--muted);
      font-size: 13px;
      min-height: 20px;
    }}
    .benchmark-section {{
      display: grid;
      gap: 10px;
      margin-top: 4px;
      min-width: 0;
    }}
    .benchmark-section details {{
      border: 1px solid var(--line);
      border-radius: 14px;
      background: #fffaf3;
      overflow: hidden;
      min-width: 0;
    }}
    .benchmark-section summary {{
      cursor: pointer;
      padding: 10px 12px;
      font-weight: 700;
      color: var(--ink);
    }}
    .benchmark-section pre {{
      margin: 0;
      padding: 12px;
      max-height: 340px;
      overflow-y: auto;
      overflow-x: hidden;
      border-top: 1px solid var(--line);
      background: #1f2937;
      color: #f8fafc;
      font: 12px/1.45 "Cascadia Code", Consolas, monospace;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      word-break: break-word;
    }}
    @media (max-width: 1180px) {{
      .layout {{
        grid-template-columns: 1fr;
      }}
      .review-panel {{
        position: static;
      }}
    }}
  </style>
</head>
<body>
  <main class="layout">
    <section class="board">
      <div class="header">
        <div class="header-main">
          <h1>{seed_id} review session</h1>
          <div class="meta">
            {current_seed_stats["task_count"]} task(s) in current seed |
            {current_seed_stats["reviewed_task_count"]} reviewed
          </div>
        </div>
        <div id="seed-switcher" class="seed-switcher">
          <a href="{prev_href}" {prev_disabled_attr}>Previous Seed</a>
          <select id="seed-select">
            {seed_options}
          </select>
          <a href="{next_href}" {next_disabled_attr}>Next Seed</a>
        </div>
      </div>
      {seed_interaction_block}
      <section class="task-grid">
        {cards}
      </section>
    </section>
    <aside class="review-panel">
      <h2>Task Review</h2>
      <div id="selected-task" class="selected-task">No task selected yet.</div>
      <div id="verification-status" class="{initial_verification_class}">{html.escape(initial_verification_text)}</div>
      <form id="review-form" class="review-form" data-api-path="{review_api_path}">
        <label class="check-row">
          <input type="checkbox" name="benchmark_input_rubric_human_checked" />
          Human Check Passed
        </label>
        <label>
          Human Check Notes
          <textarea name="human_check_notes" placeholder="Optional notes about the public task input or rubric design."></textarea>
        </label>
        <div class="actions">
          <button class="button" type="submit">Save Check</button>
          <span id="form-status" class="status-text"></span>
        </div>
      </form>
      <section class="benchmark-section">
        <details open>
          <summary>Public Task Input</summary>
          <pre id="task-input-json">Select a task to inspect its public input.</pre>
        </details>
        <details open>
          <summary>Evaluation Rubric</summary>
          <pre id="rubric-json">Select a task to inspect its rubric design.</pre>
        </details>
      </section>
    </aside>
    <script type="application/json" id="seed-task-data">{task_json}</script>
    <script type="application/json" id="seed-review-data">{review_json}</script>
    <script type="application/json" id="seed-index-data">{seed_index_json}</script>
    <script type="application/json" id="seed-href-map">{seed_href_map_json}</script>
    <script>
      (() => {{
        const tasks = JSON.parse(document.getElementById("seed-task-data").textContent);
        const reviewPayload = JSON.parse(document.getElementById("seed-review-data").textContent);
        const seedIndex = JSON.parse(document.getElementById("seed-index-data").textContent);
        const seedHrefMap = JSON.parse(document.getElementById("seed-href-map").textContent);
        const taskMap = Object.fromEntries(tasks.map((task) => [task.task_id, task]));
        const reviewMap = reviewPayload.tasks || {{}};
        const cards = Array.from(document.querySelectorAll(".task-card"));
        const selectedTask = document.getElementById("selected-task");
        const verificationStatus = document.getElementById("verification-status");
        const form = document.getElementById("review-form");
        const formStatus = document.getElementById("form-status");
        const seedSelect = document.getElementById("seed-select");
        const taskInputJson = document.getElementById("task-input-json");
        const rubricJson = document.getElementById("rubric-json");
        let activeTaskId = tasks.length ? tasks[0].task_id : null;

        seedSelect.addEventListener("change", () => {{
          const href = seedSelect.value;
          if (href) {{
            window.location.href = href;
          }}
        }});

        function syncForm(taskId) {{
          activeTaskId = taskId;
          cards.forEach((card) => card.classList.toggle("active", card.dataset.taskId === taskId));
          if (!taskId) {{
            selectedTask.textContent = "No task selected yet.";
            verificationStatus.textContent = "Canonical Verification: Not Available";
            verificationStatus.className = "verification-status";
            form.reset();
            taskInputJson.textContent = "Select a task to inspect its public input.";
            rubricJson.textContent = "Select a task to inspect its rubric design.";
            return;
          }}
          const task = taskMap[taskId];
          const review = reviewMap[taskId] || {{}};
          selectedTask.textContent = `${{task.task_id}} | ${{task.title}}`;
          const rubricForDisplay = {{ ...(task.rubric_design || {{}}) }};
          const verificationStatusValue = task.canonical_verification_status || "";
          if (verificationStatusValue === "verified") {{
            verificationStatus.textContent = "Canonical Verification: Passed";
            verificationStatus.className = "verification-status pass";
          }} else if (verificationStatusValue) {{
            verificationStatus.textContent = `Canonical Verification: ${{verificationStatusValue}}`;
            verificationStatus.className = "verification-status fail";
          }} else {{
            verificationStatus.textContent = "Canonical Verification: Not Available";
            verificationStatus.className = "verification-status";
          }}
          taskInputJson.textContent = JSON.stringify(task.public_task_input || {{}}, null, 2);
          rubricJson.textContent = JSON.stringify(rubricForDisplay, null, 2);
          form.elements.benchmark_input_rubric_human_checked.checked = Boolean(review.benchmark_input_rubric_human_checked);
          form.elements.human_check_notes.value = review.human_check_notes || "";
          formStatus.textContent = "";
        }}

        cards.forEach((card) => {{
          card.addEventListener("click", () => syncForm(card.dataset.taskId));
        }});

        form.addEventListener("submit", async (event) => {{
          event.preventDefault();
          if (!activeTaskId) {{
            formStatus.textContent = "Select a task first.";
            return;
          }}
          const reviewUpdate = {{
            benchmark_input_rubric_human_checked: form.elements.benchmark_input_rubric_human_checked.checked,
            human_check_notes: form.elements.human_check_notes.value,
          }};
          formStatus.textContent = "Saving...";
          try {{
            const response = await fetch(form.dataset.apiPath, {{
              method: "POST",
              headers: {{
                "Content-Type": "application/json"
              }},
              body: JSON.stringify({{
                task_id: activeTaskId,
                review_update: reviewUpdate
              }})
            }});
            if (!response.ok) {{
              throw new Error(`HTTP ${{response.status}}`);
            }}
            const saved = await response.json();
            reviewMap[activeTaskId] = saved.tasks[activeTaskId] || reviewUpdate;
            formStatus.textContent = `Saved ${{activeTaskId}}`;
          }} catch (error) {{
            formStatus.textContent = `Save failed: ${{error.message}}`;
          }}
        }});

        syncForm(activeTaskId);
      }})();
    </script>
  </main>
</body>
</html>
""" 


def _replace_embedded_verification_details_with_status(records: list[dict[str, Any]]) -> None:
    for record in records:
        rubric_design = record.get("rubric_design")
        if not isinstance(rubric_design, dict):
            record["canonical_verification_status"] = ""
            continue
        verification = rubric_design.pop("canonical_interaction_verification", None)
        if isinstance(verification, dict):
            record["canonical_verification_status"] = str(verification.get("status", "") or "")
        else:
            record["canonical_verification_status"] = ""


def _render_seed_interaction_block(seed_interaction_observations: list[str]) -> str:
    if not seed_interaction_observations:
        return ""

    items = "".join(f"<li>{html.escape(observation)}</li>" for observation in seed_interaction_observations)
    return (
        '<section class="seed-context">'
        "<h2>Parent Interaction Observations</h2>"
        f"<ul>{items}</ul>"
        "</section>"
    )


def _render_task_card(record: dict[str, Any]) -> str:
    parent_preview_html = (
        f'<img src="{record["seed_observed_png"]}" alt="{record["task_id"]} parent seed observed preview">'
        if record.get("seed_observed_png")
        else '<div class="preview-empty">No parent observed.png</div>'
    )
    derived_preview_html = (
        f'<img src="{record["preferred_png"]}" alt="{record["task_id"]} derived task preview">'
        if record.get("preferred_png")
        else '<div class="preview-empty">No PNG preview yet</div>'
    )
    actions = []
    if record.get("seed_observed_png"):
        actions.append(f'<a href="{record["seed_observed_png"]}" target="_blank">Open Parent PNG</a>')
    if record.get("preferred_html"):
        actions.append(f'<a href="{record["preferred_html"]}" target="_blank">Open HTML</a>')
    if record.get("preferred_png"):
        actions.append(f'<a href="{record["preferred_png"]}" target="_blank">Open PNG</a>')

    return (
        f'<article class="task-card" data-task-id="{record["task_id"]}">'
        f'<p class="task-id">{record["task_id"]}</p>'
        f"<h2>{record['title']}</h2>"
        '<div class="preview">'
        '<div class="comparison">'
        f'<div class="preview-pane"><div class="preview-label">Parent seed</div><div class="preview-frame">{parent_preview_html}</div></div>'
        f'<div class="preview-pane"><div class="preview-label">Derived task</div><div class="preview-frame">{derived_preview_html}</div></div>'
        "</div>"
        "</div>"
        f'<div class="task-actions">{"".join(actions)}</div>'
        f"</article>"
    )


def _normalize_record_for_review_page(
    record: dict[str, Any],
    *,
    enable_server_navigation: bool,
) -> dict[str, Any]:
    normalized = deepcopy(record)
    if not enable_server_navigation:
        return normalized

    task_id = str(record["task_id"])
    for key in (
        "preferred_png",
        "preferred_html",
        "candidate_png",
        "candidate_html",
        "verified_png",
        "verified_html",
        "seed_observed_png",
    ):
        value = record.get(key)
        if value:
            if key == "seed_observed_png":
                seed_id = str(record["task_id"]).split("_d")[0]
                normalized[key] = f"/artifacts/evidence/{seed_id}/{Path(str(value)).name}"
            else:
                normalized[key] = f"/benchmark/canonical/{task_id}/{Path(str(value)).name}"

    return normalized
