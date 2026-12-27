from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

from config import Settings
from prompts import parse_translation_response


TRANSLATION_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "chapter_translation",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "translated_title": {"type": "string"},
                "translation": {"type": "array", "items": {"type": "string"}},
                "terms": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["translated_title", "translation", "terms"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class GenerationResult:
    translated_title: str
    translation: str
    terms: object
    finish_reason: str | None
    usage: dict[str, int] | None
    retries: int


class LLMClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model = settings.llm_model
        self.client = OpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            default_headers={"x-agent-session": uuid4().hex},
            timeout=settings.llm_timeout,
            max_retries=0,
        )

    def generate(
        self, prompt: str, system: str, expected_paragraphs: int, trace: Callable[[str], None] | None = None
    ) -> GenerationResult:
        for attempt in range(self.settings.translation_max_retries + 1):
            try:
                if trace:
                    trace(f"Запрос {attempt + 1}\n[system]\n{system}\n\n[user]\n{prompt}")
                response = self.client.chat.completions.create(
                    model=self.model,
                    response_format=TRANSLATION_RESPONSE_FORMAT,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    stream=False,
                )
                if not response.choices:
                    raise RuntimeError("LLM response has no choices")
                choice = response.choices[0]
                if trace and choice.message.content is not None:
                    trace(f"Ответ {attempt + 1}\n[assistant]\n{choice.message.content}")
                if choice.finish_reason == "length":
                    raise RuntimeError("LLM response was truncated")
                content = choice.message.content
                if not content or not content.strip():
                    raise RuntimeError("LLM returned an empty response")
                try:
                    title, translation, terms = parse_translation_response(content, expected_paragraphs)
                except ValueError:
                    if attempt >= self.settings.translation_max_retries:
                        raise
                    time.sleep(self._retry_delay(attempt, None))
                    continue
                usage = None
                if response.usage is not None:
                    usage = {
                        key: value
                        for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                        if (value := getattr(response.usage, key, None)) is not None
                    }
                return GenerationResult(
                    translated_title=title,
                    translation=translation,
                    terms=terms,
                    finish_reason=choice.finish_reason,
                    usage=usage,
                    retries=attempt,
                )
            except (AuthenticationError, PermissionDeniedError):
                raise
            except (RateLimitError, APITimeoutError, APIConnectionError, APIStatusError) as error:
                if (
                    isinstance(error, APIStatusError)
                    and error.status_code < 500
                    and not isinstance(error, RateLimitError)
                ):
                    raise
                if attempt >= self.settings.translation_max_retries:
                    raise
                time.sleep(self._retry_delay(attempt, error))
            except RuntimeError:
                if attempt >= self.settings.translation_max_retries:
                    raise
                time.sleep(self._retry_delay(attempt, None))
        raise AssertionError("unreachable")

    def _retry_delay(self, attempt: int, error: Exception | None) -> float:
        if isinstance(error, APIStatusError):
            retry_after = error.response.headers.get("retry-after")
            if retry_after:
                try:
                    return max(float(retry_after), 0)
                except ValueError:
                    pass
        base = self.settings.translation_retry_delay * (2**attempt)
        return base + random.uniform(0, min(base * 0.1, 2))
