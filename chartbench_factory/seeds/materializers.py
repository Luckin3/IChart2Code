from __future__ import annotations

import shutil
from pathlib import Path


def materialize_file(
    source_path: str | Path,
    destination_path: str | Path,
    *,
    copy_file: bool = True,
) -> Path:
    source = Path(source_path)
    destination = Path(destination_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if copy_file:
        shutil.copy2(source, destination)
    else:
        if source.resolve() != destination.resolve():
            destination.write_bytes(source.read_bytes())
    return destination
