from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .materializers import materialize_file


class IngestionService:
    def __init__(self, repo_root: str | Path):
        self.repo_root = Path(repo_root)

    def initialize_seed(
        self, seed_id: str, *, candidate: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        paths = self._paths(seed_id)
        paths["evidence_data_dir"].mkdir(parents=True, exist_ok=True)
        paths["seed_dir"].mkdir(parents=True, exist_ok=True)
        paths["canonical_dir"].mkdir(parents=True, exist_ok=True)

        manifest = {
            "seed_id": seed_id,
            "status": "initialized",
            "candidate": candidate or {},
            "observed_reference_image": "",
            "data_files": [],
            "notes": [],
        }
        self._write_manifest(paths["manifest_path"], manifest)
        return manifest

    def add_note(self, seed_id: str, note: str) -> dict[str, Any]:
        manifest = self.load_manifest(seed_id)
        manifest.setdefault("notes", []).append(note)
        self._write_manifest(self._paths(seed_id)["manifest_path"], manifest)
        return manifest

    def register_materials(
        self,
        seed_id: str,
        *,
        observed_image: str | Path | None = None,
        data_files: list[str | Path] | None = None,
        copy_files: bool = True,
    ) -> dict[str, Any]:
        manifest = self.load_manifest(seed_id)
        paths = self._paths(seed_id)
        if observed_image is not None:
            source = Path(observed_image)
            target = paths["evidence_dir"] / "observed.png"
            materialize_file(source, target, copy_file=copy_files)
            manifest["observed_reference_image"] = self._relative_path(target)

        normalized_data_files: list[str] = []
        for index, data_file in enumerate(data_files or [], start=1):
            source = Path(data_file)
            suffix = source.suffix or ".dat"
            target = paths["evidence_data_dir"] / f"table_{index:02d}{suffix}"
            materialize_file(source, target, copy_file=copy_files)
            normalized_data_files.append(self._relative_path(target))

        if normalized_data_files:
            manifest["data_files"] = normalized_data_files
        if manifest["observed_reference_image"] and manifest["data_files"]:
            manifest["status"] = "ingested"
        self._write_manifest(paths["manifest_path"], manifest)
        return manifest

    def load_manifest(self, seed_id: str) -> dict[str, Any]:
        manifest_path = self._paths(seed_id)["manifest_path"]
        if not manifest_path.is_file():
            return self.initialize_seed(seed_id)
        with manifest_path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def get_status(self, seed_id: str) -> dict[str, Any]:
        manifest = self.load_manifest(seed_id)
        return {
            "seed_id": seed_id,
            "manifest_path": str(self._paths(seed_id)["manifest_path"]),
            "status": manifest.get("status", "initialized"),
            "observed_reference_image": manifest.get("observed_reference_image", ""),
            "data_files": manifest.get("data_files", []),
            "notes": manifest.get("notes", []),
        }

    def _paths(self, seed_id: str) -> dict[str, Path]:
        evidence_dir = self.repo_root / "artifacts" / "evidence" / seed_id
        return {
            "evidence_dir": evidence_dir,
            "evidence_data_dir": evidence_dir / "data",
            "manifest_path": evidence_dir / "ingestion_manifest.json",
            "seed_dir": self.repo_root / "artifacts" / "seeds" / seed_id,
            "canonical_dir": self.repo_root / "artifacts" / "benchmark" / "canonical" / seed_id,
        }

    def _write_manifest(self, path: Path, manifest: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2)

    def _relative_path(self, path: Path) -> str:
        return path.relative_to(self.repo_root).as_posix()
