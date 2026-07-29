from __future__ import annotations

import json
from pathlib import Path

from .registry_models import SourceCandidate


class SourceRegistry:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load_candidates(self) -> list[SourceCandidate]:
        if not self.path.is_file():
            return []
        with self.path.open("r", encoding="utf-8") as handle:
            document = json.load(handle)

        raw_candidates = document.get("candidates", document)
        return [SourceCandidate.from_dict(item) for item in raw_candidates]

    def save_candidates(self, candidates: list[SourceCandidate]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as handle:
            json.dump(
                {"candidates": [candidate.to_dict() for candidate in candidates]},
                handle,
                indent=2,
            )

    def list_candidates(
        self,
        *,
        status: str | None = None,
        chart_family: str | None = None,
        source_type: str | None = None,
    ) -> list[SourceCandidate]:
        candidates = self.load_candidates()
        if status is not None:
            candidates = [candidate for candidate in candidates if candidate.status == status]
        if chart_family is not None:
            candidates = [
                candidate for candidate in candidates if candidate.chart_family == chart_family
            ]
        if source_type is not None:
            candidates = [candidate for candidate in candidates if candidate.source_type == source_type]
        return sorted(candidates, key=lambda item: (item.priority, item.candidate_id))

    def next_candidate(self, *, chart_family: str | None = None) -> SourceCandidate | None:
        candidates = self.list_candidates(status="candidate", chart_family=chart_family)
        return candidates[0] if candidates else None

    def mark_ingested(self, candidate_id: str, seed_id: str) -> SourceCandidate:
        candidates = self.load_candidates()
        for candidate in candidates:
            if candidate.candidate_id == candidate_id:
                candidate.status = "ingested"
                candidate.assigned_seed_id = seed_id
                self.save_candidates(candidates)
                return candidate
        raise KeyError(f"Candidate '{candidate_id}' not found.")

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for candidate in self.load_candidates():
            counts[candidate.status] = counts.get(candidate.status, 0) + 1
        return counts
