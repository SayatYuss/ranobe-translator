from __future__ import annotations

import re
from typing import Any

from storage import connect


class Glossary:
    def __init__(self, settings, book_id):
        self.settings = settings
        self.book_id = book_id
        self.enabled = settings.glossary_enabled
        self.terms = {}
        if self.enabled:
            with connect(settings) as db:
                rows = db.execute("SELECT source, target FROM glossary WHERE book_id=%s", (book_id,))
                self.terms = {r["source"]: r["target"] for r in rows}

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
            with connect(self.settings) as db:
                for source in updated.keys() - self.terms.keys():
                    row = db.execute("""
                        INSERT INTO glossary (book_id, source, target) VALUES (%s,%s,%s)
                        ON CONFLICT (book_id, source) DO UPDATE SET target=glossary.target
                        RETURNING target
                    """, (self.book_id, source, updated[source])).fetchone()
                    updated[source] = row["target"]
            self.terms = updated
        return added
