from __future__ import annotations

from pathlib import Path
from typing import Any

from storage import atomic_write_json, read_json


DEFAULT_GLOSSARY = {
    "Zac": "Зак",
    "Zachary Atwood": "Закари Этвуд",
    "Ogras": "Ограс",
    "Dao": "Дао",
    "Dao Seed": "Семя Дао",
    "Herald": "Вестник",
    "System": "Система",
    "Multiverse": "Мультивселенная",
    "Cultivation": "Культивация",
    "Hegemon": "Гегемон",
    "Progenitor": "Прародитель",
}


class Glossary:
    def __init__(self, path: Path, enabled: bool = True):
        self.path = path
        self.enabled = enabled
        self.terms: dict[str, str] = {}
        if enabled:
            if path.exists():
                raw = read_json(path)
                self.terms = {
                    str(source): str(target)
                    for source, target in raw.items()
                    if str(source).strip() and str(target).strip()
                }
            else:
                self.terms = dict(DEFAULT_GLOSSARY)
                atomic_write_json(path, self.terms)

    def matching(self, text: str) -> dict[str, str]:
        if not self.enabled:
            return {}
        lowered = text.casefold()
        return {
            source: target
            for source, target in sorted(
                self.terms.items(), key=lambda item: len(item[0]), reverse=True
            )
            if source.casefold() in lowered
        }

    def add_new(self, terms: dict[str, Any]) -> int:
        if not self.enabled:
            return 0
        added = 0
        for source, target in terms.items():
            source_text = str(source).strip()
            target_text = str(target).strip()
            if source_text and target_text and source_text not in self.terms:
                self.terms[source_text] = target_text
                added += 1
        if added:
            atomic_write_json(self.path, self.terms)
        return added
