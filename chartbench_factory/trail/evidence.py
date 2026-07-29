from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


EVIDENCE_STATUSES = {"captured", "unresolved", "execution_failed", "not_executed", "not_captured"}
EVIDENCE_ID_RE = re.compile(
    r"^(?:"
    r"exec\.(?:initial|final)|"
    r"render\.(?:initial|final)\.default|"
    r"code\.initial\.summary|"
    r"static\.(?:internal_static|fallback_static)_[A-Za-z0-9_]+\.(?:code|default_render|data_binding)|"
    r"interaction\.(?:internal_interaction|fallback_interaction)_[A-Za-z0-9_]+\.(?:resolution|trace|before|after|reset)|"
    r"interaction\.(?:internal_interaction|fallback_interaction)_[A-Za-z0-9_]+\.step\.\d{2}\.(?:resolution|trace|before|after)"
    r")$"
)


class EvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    status: str
    task_id: str
    candidate_sha256: str
    reason: str | None = None
    path: str | None = None
    metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not EVIDENCE_ID_RE.fullmatch(self.evidence_id):
            raise EvidenceError(f"invalid_evidence_id: {self.evidence_id}")
        if self.status not in EVIDENCE_STATUSES:
            raise EvidenceError(f"invalid_status: {self.status}")
        if not self.task_id.strip() or not self.candidate_sha256.strip():
            raise EvidenceError("missing_evidence_association")
        if self.status != "captured" and not str(self.reason or "").strip():
            raise EvidenceError(f"missing_reason: {self.evidence_id}")
        if self.status == "captured":
            if not self.path:
                raise EvidenceError(f"missing_captured_path: {self.evidence_id}")
            if not Path(self.path).is_file():
                raise EvidenceError(f"missing_captured_file: {self.path}")

    def as_dict(self) -> dict[str, Any]:
        result = {"evidence_id": self.evidence_id, "status": self.status, "task_id": self.task_id,
                  "candidate_sha256": self.candidate_sha256}
        if self.reason is not None:
            result["reason"] = self.reason
        if self.path is not None:
            result["path"] = self.path
        if self.metadata is not None:
            result["metadata"] = dict(self.metadata)
        return result


def interaction_evidence_id(check_id: str, suffix: str, *, step_index: int | None = None) -> str:
    middle = f"interaction.{check_id}"
    evidence_id = f"{middle}.step.{step_index:02d}.{suffix}" if step_index is not None else f"{middle}.{suffix}"
    if not EVIDENCE_ID_RE.fullmatch(evidence_id):
        raise EvidenceError(f"invalid_evidence_id: {evidence_id}")
    return evidence_id


def static_evidence_id(check_id: str, evidence_kind: str) -> str:
    evidence_id = f"static.{check_id}.{evidence_kind}"
    if not EVIDENCE_ID_RE.fullmatch(evidence_id):
        raise EvidenceError(f"invalid_evidence_id: {evidence_id}")
    return evidence_id


class EvidenceRegistry:
    def __init__(self, *, candidate_sha256: str, task_id: str) -> None:
        if not candidate_sha256.strip() or not task_id.strip():
            raise EvidenceError("missing_evidence_association")
        self.candidate_sha256 = candidate_sha256
        self.task_id = task_id
        self._records: dict[str, dict[str, Any]] = {}

    def add(
        self,
        evidence_id: str,
        *,
        status: str,
        reason: str | None = None,
        path: str | Path | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not EVIDENCE_ID_RE.fullmatch(evidence_id):
            raise EvidenceError(f"invalid_evidence_id: {evidence_id}")
        if evidence_id in self._records:
            raise EvidenceError(f"duplicate_evidence_id: {evidence_id}")
        if status not in EVIDENCE_STATUSES:
            raise EvidenceError(f"invalid_status: {status}")
        if status != "captured" and not str(reason or "").strip():
            raise EvidenceError(f"missing_reason: {evidence_id}")
        normalized_path = str(path) if path is not None else None
        if status == "captured" and normalized_path is None:
            raise EvidenceError(f"missing_captured_path: {evidence_id}")
        if status == "captured" and normalized_path is not None and not Path(normalized_path).is_file():
            raise EvidenceError(f"missing_captured_file: {normalized_path}")
        record = EvidenceRecord(evidence_id, status, self.task_id, self.candidate_sha256,
                                str(reason) if reason else None, normalized_path, metadata).as_dict()
        self._records[evidence_id] = record
        return dict(record)

    def as_dict(self) -> dict[str, dict[str, Any]]:
        return {key: dict(value) for key, value in self._records.items()}
