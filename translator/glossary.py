from __future__ import annotations

import re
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
        ordered = sorted(self.terms, key=len, reverse=True)
        occupied = set()
        matches = {}
        for source in ordered:
            pattern = rf"(?<!\w){re.escape(source)}(?!\w)"
            for match in re.finditer(pattern, text, re.IGNORECASE):
                positions = range(*match.span())
                if occupied.isdisjoint(positions):
                    occupied.update(positions)
                    matches[source] = self.terms[source]
        return matches

    def add_new(self, terms: dict[str, Any]) -> int:
        if not self.enabled:
            return 0
        existing = {source.casefold() for source in self.terms}
        updated = self.terms.copy()
        for source, target in terms.items():
            source_text = str(source).strip()
            target_text = str(target).strip()
            key = source_text.casefold()
            if key in existing or key in {"local network", "third wave"} or re.fullmatch(r"level\s+\d+", key):
                continue
            if source_text and target_text:
                updated[source_text] = target_text
                existing.add(key)
        added = len(updated) - len(self.terms)
        if added:
            atomic_write_json(self.path, updated)
            self.terms = updated
        return added
