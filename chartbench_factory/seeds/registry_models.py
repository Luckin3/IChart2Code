from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True)
class SourceCandidate:
    candidate_id: str
    source_url: str
    domain: str
    chart_family: str
    chart_form: str
    source_type: str
    expected_data_access: str
    status: str = "candidate"
    priority: int = 3
    notes: str = ""
    assigned_seed_id: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SourceCandidate":
        return cls(
            candidate_id=payload["candidate_id"],
            source_url=payload["source_url"],
            domain=payload["domain"],
            chart_family=payload["chart_family"],
            chart_form=payload["chart_form"],
            source_type=payload["source_type"],
            expected_data_access=payload["expected_data_access"],
            status=payload.get("status", "candidate"),
            priority=int(payload.get("priority", 3)),
            notes=payload.get("notes", ""),
            assigned_seed_id=payload.get("assigned_seed_id", ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
