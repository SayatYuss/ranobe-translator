from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return data


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def chapter_files(directory: Path) -> list[Path]:
    return sorted(
        (path for path in directory.glob("*.json") if path.stem.isdigit()),
        key=lambda path: int(path.stem),
    )


def load_chapters(directory: Path) -> list[dict[str, Any]]:
    chapters = [read_json(path) for path in chapter_files(directory)]
    return sorted(chapters, key=lambda chapter: int(chapter["id"]))


def is_translated(path: Path) -> bool:
    if not path.exists():
        return False
    data = read_json(path)
    return data.get("status") == "translated" and bool(
        str(data.get("translation", "")).strip()
    )
