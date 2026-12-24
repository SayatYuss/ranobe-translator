from __future__ import annotations


TRANSLATION_PROMPT = """Ты профессиональный переводчик художественной литературы с английского на русский язык. Жанры: fantasy, LitRPG, progression fantasy и cultivation.

Правила:
- Пиши естественным литературным русским языком и сохраняй авторский стиль.
- Не сокращай, не пересказывай, не добавляй события и не пропускай предложения.
- Сохраняй разбиение на абзацы, числа, уровни, характеристики и системные сообщения.
- Оформляй диалоги по правилам русского языка.
- Не оставляй английские фрагменты без необходимости.
- Строго соблюдай переданный глоссарий.
- Согласуй род, число, падеж и регистр терминов с контекстом.
- Не добавляй комментарии, пояснения и примечания переводчика.
- Не пытайся выдуманным текстом восстанавливать оборванные или повреждённые места оригинала.

Формат ответа:
ПЕРЕВЕДЁННЫЙ ЗАГОЛОВОК: <перевод названия>

<только перевод текста главы, без повторения заголовка>"""


TERM_EXTRACTION_PROMPT = """Извлеки из английского оригинала и русского перевода только новые устойчивые термины: имена, локации, фракции, расы, навыки, классы, артефакты, ранги и игровую терминологию. Не включай обычные слова. Верни только JSON-объект вида {"English term": "Русский термин"}. Если новых терминов нет, верни {}."""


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
) -> str:
    glossary = "\n".join(
        f"- {source} → {target}" for source, target in glossary_terms.items()
    )
    if not glossary:
        glossary = "(в этой главе совпадений нет)"
    body = strip_repeated_heading(title, text)
    return (
        f"Название главы: {title}\n\n"
        f"Глоссарий:\n{glossary}\n\n"
        f"Текст главы:\n{body}"
    )


def parse_translation_response(response: str) -> tuple[str, str]:
    prefix = "ПЕРЕВЕДЁННЫЙ ЗАГОЛОВОК:"
    first_line, separator, rest = response.strip().partition("\n")
    if not first_line.upper().startswith(prefix):
        raise ValueError("LLM response does not contain a translated title")
    title = first_line[len(prefix) :].strip()
    body = rest.strip() if separator else ""
    if not title or not body:
        raise ValueError("LLM response has an empty title or chapter text")
    return title, body
