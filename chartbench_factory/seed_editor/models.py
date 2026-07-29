from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class ValidationResult:
    ok: bool
    schema_errors: list[str] = field(default_factory=list)
    consistency_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SaveResult:
    ok: bool
    saved_paths: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

