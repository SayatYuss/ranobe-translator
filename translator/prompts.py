from __future__ import annotations


import json


def strip_repeated_heading(title: str, text: str) -> str:
    paragraphs = text.strip().split("\n\n")
    if not paragraphs:
        return text.strip()
    first = " ".join(paragraphs[0].split()).casefold()
    normalized_title = " ".join(title.split()).casefold()
    after_colon = normalized_title.split(":", 1)[-1].strip()
    if first in {normalized_title, after_colon} or first.endswith(after_colon):
        return "\n\n".join(paragraphs[1:]).strip()
    return text.strip()


def build_translation_prompt(
    title: str, text: str, glossary_terms: dict[str, str]
) -> tuple[str, int]:
    glossary = "\n".join(
        f"- {source} → {target}" for source, target in glossary_terms.items()
    )
    if not glossary:
        glossary = "(в этой главе совпадений нет)"
    body = strip_repeated_heading(title, text)
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    if not paragraphs:
        raise ValueError("Chapter has no text after removing the repeated heading")
    body = "\n\n".join(paragraphs)
    prompt = (
        f"Название главы: {title}\n\n"
        f"Глоссарий:\n{glossary}\n\n"
        f"Текст главы ({len(paragraphs)} абзацев):\n{body}"
    )
    return prompt, len(paragraphs)


def parse_translation_response(response: str, expected_paragraphs: int) -> tuple[str, str, object]:
    response = response.strip()
    # Preserve literal line breaks inside the translated text.
    data, end = json.JSONDecoder(strict=False).raw_decode(response)
    if not isinstance(data, dict):
        raise ValueError("LLM response must be a JSON object")
    remainder = response[end:].strip()
    if remainder:
        # Gemini sometimes returns the glossary as a separate JSON object.
        if remainder.startswith(","):
            remainder = remainder[1:].lstrip()
        terms = json.loads(remainder)
        if "terms" in data or not isinstance(terms, dict) or terms.keys() != {"terms"}:
            raise ValueError("Unexpected extra data after translation")
        data["terms"] = terms["terms"]
    title = data.get("translated_title")
    body = data.get("translation")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Missing or invalid translated_title")
    if not isinstance(body, list):
        raise ValueError("Expected translation to be an array of paragraphs")
    if len(body) != expected_paragraphs:
        raise ValueError(f"Expected {expected_paragraphs} paragraphs, received {len(body)}")
    if any(not isinstance(p, str) or not p.strip() for p in body):
        raise ValueError("Translation contains an empty or invalid paragraph")
    return title.strip(), "\n\n".join(p.strip() for p in body), data.get("terms")
