from __future__ import annotations

from pathlib import Path
from typing import Any

from .generation_support import (
    _build_runtime_data,
    inject_chartbench_data,
    inject_pinned_libraries,
)


def materialize_trail_candidate(
    *,
    task: dict[str, Any],
    raw_html: str,
    output_path: str | Path,
    repo_root: str | Path,
) -> dict[str, Any]:
    repo_root = Path(repo_root)
    output_path = Path(output_path)
    runtime_data = _build_runtime_data(task=task, repo_root=repo_root)
    materialized = inject_chartbench_data(html=raw_html, data=runtime_data)
    materialized, library_injections = inject_pinned_libraries(html=materialized, repo_root=repo_root)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(materialized, encoding="utf-8")
    return {
        "output_path": str(output_path),
        "library_injections": library_injections,
        "data_injection": {
            "file_count": len(runtime_data.get("files") or []),
            "row_counts": [
                int(table.get("row_count") or 0)
                for file_record in runtime_data.get("files") or []
                for table in file_record.get("tables") or []
            ],
            "geojson_count": len(runtime_data.get("geojson") or []),
        },
    }
