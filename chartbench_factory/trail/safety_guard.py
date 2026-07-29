from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any, Mapping


def choose_final_candidate(
    *,
    initial_path: str | Path,
    repaired_path: str | Path | None,
    initial_executability: Mapping[str, Any],
    repaired_executability: Mapping[str, Any] | None,
    final_path: str | Path,
) -> dict[str, Any]:
    initial_path = Path(initial_path)
    repaired_path = Path(repaired_path) if repaired_path is not None else None
    final_path = Path(final_path)
    if not initial_path.is_file():
        raise FileNotFoundError(initial_path)

    initial_passed = bool(initial_executability.get("passed"))
    repaired_passed = bool(repaired_executability and repaired_executability.get("passed"))
    repair_available = repaired_path is not None and repaired_path.is_file() and repaired_executability is not None
    if not repair_available:
        selected_path, selected, reason = initial_path, "initial", "no_valid_repair"
    elif not repaired_passed:
        reason = "repair_executability_regression" if initial_passed else "repair_not_executable"
        selected_path, selected = initial_path, "initial"
    else:
        selected_path, selected, reason = repaired_path, "repaired", "repair_did_not_regress_executability"

    final_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(selected_path, final_path)
    selected_hash = _sha256(selected_path)
    final_hash = _sha256(final_path)
    if selected_hash != final_hash:
        raise RuntimeError("published_candidate_hash_mismatch")
    return {
        "selected": selected,
        "reason": reason,
        "initial_passed": initial_passed,
        "repaired_passed": repaired_passed if repair_available else None,
        "selected_sha256": selected_hash,
        "final_sha256": final_hash,
        "final_path": str(final_path),
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
