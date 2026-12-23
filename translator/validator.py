from __future__ import annotations

import re


MODEL_COMMENT_PATTERNS = (
    r"(?i)^here(?:'s| is) (?:the )?translation",
    r"(?i)^перевод(?: текста)?:",
    r"(?i)как (?:языковая )?модель",
    r"(?i)не могу (?:перевести|выполнить)",
)


def validate_translation(source: str, translation: str) -> list[str]:
    translation = translation.strip()
    if not translation:
        raise ValueError("LLM returned an empty translation")

    warnings: list[str] = []
    source_words = len(source.split())
    translated_words = len(translation.split())
    if source_words >= 100 and translated_words < source_words * 0.45:
        warnings.append("translation is suspiciously short")

    english_runs = re.findall(
        r"(?:\b[A-Za-z][A-Za-z’'\-]*\b[\s,;:—–-]*){12,}", translation
    )
    if english_runs:
        warnings.append("translation contains a long English fragment")

    if any(re.search(pattern, translation) for pattern in MODEL_COMMENT_PATTERNS):
        warnings.append("translation may contain a model comment")

    if translation.endswith(("…", "...")) and not source.rstrip().endswith(("…", "...")):
        warnings.append("translation may be truncated")

    return warnings
