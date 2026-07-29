from __future__ import annotations

import html
import json
import os
import re
import webbrowser
from pathlib import Path


_TASK_ID_PATTERN = re.compile(r"^(?P<seed>seed_\d{4})_d(?P<slot>\d+)$")


def build_seed_review_gallery(
    repo_root: str | Path,
    seed_id: str,
    *,
    open_in_browser: bool = False,
) -> dict[str, object]:
    repo_root = Path(repo_root)
    canonical_root = repo_root / "artifacts" / "benchmark" / "canonical"
    review_root = canonical_root / "_review"
    review_root.mkdir(parents=True, exist_ok=True)

    records = collect_seed_gallery_records(repo_root, seed_id)
    gallery_path = review_root / f"{seed_id}.html"
    gallery_path.write_text(_render_gallery_html(seed_id, gallery_path, records), encoding="utf-8")
    _write_review_index(repo_root, review_root)

    opened = False
    if open_in_browser:
        opened = webbrowser.open(gallery_path.resolve().as_uri())

    return {
        "seed_id": seed_id,
        "task_count": len(records),
        "gallery_path": gallery_path.relative_to(repo_root).as_posix(),
        "opened_in_browser": opened,
        "tasks": records,
    }


def collect_seed_gallery_records(repo_root: str | Path, seed_id: str) -> list[dict[str, object]]:
    repo_root = Path(repo_root)
    canonical_root = repo_root / "artifacts" / "benchmark" / "canonical"
    review_root = canonical_root / "_review"
    observed_png = repo_root / "artifacts" / "evidence" / seed_id / "observed.png"
    latent_spec_path = repo_root / "artifacts" / "seeds" / seed_id / "latent_spec.json"
    interaction_observations = _load_parent_interaction_observations(latent_spec_path)
    records: list[dict[str, object]] = []
    for task_root in _iter_review_task_roots(repo_root, seed_id=seed_id):
        task_id = task_root.name
        derived_task_spec_path = (
            repo_root / "artifacts" / "derived" / seed_id / task_id / "derived_task_spec.json"
        )
        title = _load_task_title(derived_task_spec_path) or task_id

        candidate_png = task_root / "reference_candidate.png"
        candidate_html = task_root / "reference_candidate.html"
        verified_png = task_root / "reference.png"
        verified_html = task_root / "reference.html"
        preferred_png = verified_png if verified_png.is_file() else candidate_png
        preferred_html = verified_html if verified_html.is_file() else candidate_html

        records.append(
            {
                "task_id": task_id,
                "title": title,
                "candidate_png_exists": candidate_png.is_file(),
                "candidate_html_exists": candidate_html.is_file(),
                "verified_png_exists": verified_png.is_file(),
                "verified_html_exists": verified_html.is_file(),
                "preferred_png": _relpath_or_none(preferred_png, base_dir=review_root),
                "preferred_html": _relpath_or_none(preferred_html, base_dir=review_root),
                "candidate_png": _relpath_or_none(candidate_png, base_dir=review_root),
                "candidate_html": _relpath_or_none(candidate_html, base_dir=review_root),
                "verified_png": _relpath_or_none(verified_png, base_dir=review_root),
                "verified_html": _relpath_or_none(verified_html, base_dir=review_root),
                "seed_observed_png_exists": observed_png.is_file(),
                "seed_observed_png": _relpath_or_none(observed_png, base_dir=review_root),
                "seed_interaction_observations": interaction_observations,
                "task_folder": _relative_href(task_root, base_dir=review_root),
            }
        )
    return records


def _load_task_title(derived_task_spec_path: Path) -> str | None:
    if not derived_task_spec_path.is_file():
        return None
    payload = json.loads(derived_task_spec_path.read_text(encoding="utf-8"))
    return (
        payload.get("task_title")
        or payload.get("chart_title")
        or payload.get("title")
        or payload.get("task_id")
    )


def _load_parent_interaction_observations(latent_spec_path: Path) -> list[str]:
    if not latent_spec_path.is_file():
        return []
    try:
        payload = json.loads(latent_spec_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    observations = payload.get("evidence_bundle", {}).get("interaction_observations", [])
    if not isinstance(observations, list):
        return []
    return [str(item).strip() for item in observations if str(item).strip()]


def _relpath_or_none(path: Path, *, base_dir: Path) -> str | None:
    if not path.is_file():
        return None
    return _relative_href(path, base_dir=base_dir)


def _relative_href(path: Path, *, base_dir: Path) -> str:
    return Path(os.path.relpath(path, start=base_dir)).as_posix()


def _task_sort_key(path: Path) -> tuple[int, str]:
    match = _TASK_ID_PATTERN.match(path.name)
    if not match:
        return (10_000, path.name)
    return (int(match.group("slot")), path.name)


def _load_canonical_manifest_task_ids(repo_root: Path) -> set[str] | None:
    manifest_path = repo_root / "artifacts" / "benchmark" / "canonical" / "canonical_377_batch_manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    task_ids = payload.get("task_ids")
    if not isinstance(task_ids, list):
        return None
    return {
        str(task_id).strip()
        for task_id in task_ids
        if str(task_id).strip()
    }


def _load_retention_keep_task_ids(repo_root: Path) -> set[str] | None:
    manifest_path = repo_root / "artifacts" / "derived" / "derived_retention_manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    seed_retention = payload.get("seed_retention")
    if not isinstance(seed_retention, list):
        return None

    task_ids: set[str] = set()
    for row in seed_retention:
        if not isinstance(row, dict):
            continue
        keep_ids = row.get("accepted_keep_task_ids")
        if not isinstance(keep_ids, list):
            continue
        task_ids.update(
            str(task_id).strip()
            for task_id in keep_ids
            if str(task_id).strip()
        )

    return task_ids or None


def _iter_review_task_roots(repo_root: Path, *, seed_id: str | None = None) -> list[Path]:
    canonical_root = repo_root / "artifacts" / "benchmark" / "canonical"
    manifest_task_ids = _load_canonical_manifest_task_ids(repo_root)
    if manifest_task_ids is not None:
        filtered_task_ids = [
            task_id
            for task_id in sorted(manifest_task_ids, key=lambda task_id: _task_sort_key(Path(task_id)))
            if seed_id is None or task_id.startswith(f"{seed_id}_d")
        ]
        return [
            canonical_root / task_id
            for task_id in filtered_task_ids
            if (canonical_root / task_id).is_dir()
        ]

    keep_task_ids = _load_retention_keep_task_ids(repo_root)
    if keep_task_ids is not None:
        filtered_task_ids = [
            task_id
            for task_id in sorted(keep_task_ids, key=lambda task_id: _task_sort_key(Path(task_id)))
            if seed_id is None or task_id.startswith(f"{seed_id}_d")
        ]
        return [
            canonical_root / task_id
            for task_id in filtered_task_ids
            if (canonical_root / task_id).is_dir()
        ]

    pattern = f"{seed_id}_d*" if seed_id else "seed_*_d*"
    return [
        task_root
        for task_root in sorted(canonical_root.glob(pattern), key=_task_sort_key)
        if task_root.is_dir()
    ]


def _render_gallery_html(seed_id: str, gallery_path: Path, records: list[dict[str, object]]) -> str:
    cards = "\n".join(_render_card(record) for record in records) or (
        "<section class=\"empty\"><p>No canonical task folders found for this seed.</p></section>"
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(seed_id)} review gallery</title>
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
      --warn: #8a4b08;
      --warn-soft: #fff1df;
      --shadow: 0 18px 50px rgba(72, 49, 20, 0.08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 32px;
      background:
        radial-gradient(circle at top left, rgba(212, 186, 145, 0.28), transparent 28%),
        linear-gradient(180deg, #faf6ef 0%, var(--bg) 100%);
      color: var(--ink);
      font: 15px/1.5 "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    main {{
      max-width: 1500px;
      margin: 0 auto;
    }}
    header {{
      margin-bottom: 24px;
      padding: 24px 28px;
      border: 1px solid var(--line);
      border-radius: 24px;
      background: rgba(255, 253, 248, 0.94);
      box-shadow: var(--shadow);
    }}
    h1 {{
      margin: 0 0 8px;
      font-size: 30px;
      line-height: 1.15;
    }}
    .meta {{
      color: var(--muted);
      display: flex;
      gap: 14px;
      flex-wrap: wrap;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
      gap: 18px;
    }}
    .card {{
      display: flex;
      flex-direction: column;
      gap: 14px;
      padding: 18px;
      border: 1px solid var(--line);
      border-radius: 22px;
      background: var(--panel);
      box-shadow: var(--shadow);
    }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      gap: 12px;
      align-items: flex-start;
    }}
    .task-id {{
      margin: 0 0 4px;
      font-size: 13px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .task-title {{
      margin: 0;
      font-size: 20px;
      line-height: 1.25;
    }}
    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      justify-content: flex-end;
    }}
    .badge {{
      padding: 5px 10px;
      border-radius: 999px;
      border: 1px solid transparent;
      font-size: 12px;
      white-space: nowrap;
    }}
    .badge.candidate {{
      background: var(--accent-soft);
      color: var(--accent);
      border-color: rgba(15, 118, 110, 0.15);
    }}
    .badge.verified {{
      background: #e9f0ff;
      color: #2454b8;
      border-color: rgba(36, 84, 184, 0.12);
    }}
    .badge.missing {{
      background: var(--warn-soft);
      color: var(--warn);
      border-color: rgba(138, 75, 8, 0.12);
    }}
    .preview {{
      display: grid;
      place-items: center;
      min-height: 260px;
      border: 1px dashed var(--line);
      border-radius: 18px;
      background:
        linear-gradient(180deg, rgba(255,255,255,0.8), rgba(244,241,234,0.7));
      overflow: hidden;
    }}
    .preview img {{
      width: 100%;
      height: auto;
      display: block;
      object-fit: contain;
      background: white;
    }}
    .preview-empty {{
      padding: 20px;
      color: var(--muted);
      text-align: center;
    }}
    .actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
    }}
    .actions a {{
      color: var(--ink);
      text-decoration: none;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 8px 12px;
      background: #fff;
    }}
    .assets {{
      display: grid;
      gap: 6px;
      color: var(--muted);
      font-size: 13px;
    }}
    .empty {{
      padding: 36px;
      border-radius: 22px;
      border: 1px dashed var(--line);
      color: var(--muted);
      background: rgba(255, 255, 255, 0.7);
    }}
  </style>
</head>
<body>
  <main>
    <header>
      <h1>{html.escape(seed_id)} review gallery</h1>
      <div class="meta">
        <span>{len(records)} task(s)</span>
        <span>Generated from {html.escape(gallery_path.parent.as_posix())}</span>
        <span>Candidate and verified assets are shown side by side via local links</span>
      </div>
    </header>
    <section class="grid">
      {cards}
    </section>
  </main>
</body>
</html>
"""


def _write_review_index(repo_root: Path, review_root: Path) -> None:
    grouped: dict[str, list[str]] = {}
    for task_root in _iter_review_task_roots(repo_root):
        match = _TASK_ID_PATTERN.match(task_root.name)
        if not match:
            continue
        grouped.setdefault(match.group("seed"), []).append(task_root.name)

    rows = []
    for seed_id in sorted(grouped):
        gallery_file = review_root / f"{seed_id}.html"
        task_count = len(grouped[seed_id])
        link_cell = (
            f'<a href="{html.escape(gallery_file.name)}">{html.escape(seed_id)}</a>'
            if gallery_file.is_file()
            else html.escape(seed_id)
        )
        rows.append(
            f"<tr><td>{link_cell}</td><td>{task_count} task(s)</td><td>{html.escape(', '.join(grouped[seed_id][:4]))}"
            f"{' ...' if task_count > 4 else ''}</td></tr>"
        )

    table = "\n".join(rows) or "<tr><td colspan=\"3\">No canonical seed folders found.</td></tr>"
    index_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>canonical review index</title>
  <style>
    body {{
      margin: 0;
      padding: 32px;
      background: #f4f1ea;
      color: #1f1d1a;
      font: 15px/1.5 "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    main {{
      max-width: 1080px;
      margin: 0 auto;
      background: rgba(255,255,255,0.88);
      border: 1px solid #d7cbb9;
      border-radius: 24px;
      padding: 24px 28px;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
    }}
    th, td {{
      text-align: left;
      padding: 12px 10px;
      border-bottom: 1px solid #e7dccb;
      vertical-align: top;
    }}
    a {{
      color: #0f766e;
      text-decoration: none;
    }}
  </style>
</head>
<body>
  <main>
    <h1>canonical review index</h1>
    <p>Open a seed gallery to review all currently generated canonical assets for that seed.</p>
    <table>
      <thead>
        <tr>
          <th>Seed</th>
          <th>Tasks</th>
          <th>Preview</th>
        </tr>
      </thead>
      <tbody>
        {table}
      </tbody>
    </table>
  </main>
</body>
</html>
"""
    (review_root / "index.html").write_text(index_html, encoding="utf-8")


def _render_card(record: dict[str, object]) -> str:
    preferred_png = record["preferred_png"]
    preferred_html = record["preferred_html"]
    badges = []
    if record["candidate_png_exists"] or record["candidate_html_exists"]:
        badges.append('<span class="badge candidate">candidate</span>')
    if record["verified_png_exists"] or record["verified_html_exists"]:
        badges.append('<span class="badge verified">verified</span>')
    if not preferred_png:
        badges.append('<span class="badge missing">no preview png</span>')

    preview_html = (
        f'<img src="{html.escape(str(preferred_png))}" alt="{html.escape(str(record["task_id"]))} preview">'
        if preferred_png
        else '<div class="preview-empty">No PNG preview yet</div>'
    )

    actions = []
    if preferred_html:
        actions.append(f'<a href="{html.escape(str(preferred_html))}" target="_blank">Open HTML</a>')
    if preferred_png:
        actions.append(f'<a href="{html.escape(str(preferred_png))}" target="_blank">Open PNG</a>')
    actions.append(f'<a href="{html.escape(str(record["task_folder"]))}" target="_blank">Open Folder</a>')

    asset_rows = []
    for label, key in (
        ("Candidate HTML", "candidate_html"),
        ("Candidate PNG", "candidate_png"),
        ("Verified HTML", "verified_html"),
        ("Verified PNG", "verified_png"),
    ):
        value = record[key]
        if value:
            asset_rows.append(
                f"<div><strong>{html.escape(label)}:</strong> {html.escape(str(value))}</div>"
            )
        else:
            asset_rows.append(
                f"<div><strong>{html.escape(label)}:</strong> missing</div>"
            )

    return f"""
<article class="card">
  <div class="card-top">
    <div>
      <p class="task-id">{html.escape(str(record["task_id"]))}</p>
      <h2 class="task-title">{html.escape(str(record["title"]))}</h2>
    </div>
    <div class="badges">{''.join(badges)}</div>
  </div>
  <div class="preview">{preview_html}</div>
  <div class="actions">{''.join(actions)}</div>
  <div class="assets">{''.join(asset_rows)}</div>
</article>
"""
