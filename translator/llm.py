from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from typing import Any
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


@dataclass(frozen=True)
class GenerationResult:
    content: str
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

    def generate(self, prompt: str, system: str) -> GenerationResult:
        for attempt in range(self.settings.translation_max_retries + 1):
            try:
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    stream=False,
                )
                if not response.choices:
                    raise RuntimeError("LLM response has no choices")
                choice = response.choices[0]
                if choice.finish_reason == "length":
                    raise RuntimeError("LLM response was truncated")
                content = choice.message.content
                if not content or not content.strip():
                    raise RuntimeError("LLM returned an empty response")
                usage = None
                if response.usage is not None:
                    usage = {
                        key: value
                        for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                        if (value := getattr(response.usage, key, None)) is not None
                    }
                return GenerationResult(
                    content=content.strip(),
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

    def extract_terms(self, source: str, translation: str, system: str) -> dict[str, str]:
        result = self.generate(
            prompt=f"ОРИГИНАЛ:\n{source}\n\nПЕРЕВОД:\n{translation}",
            system=system,
        )
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", result.content.strip())
        data: Any = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError("Term extraction response is not a JSON object")
        return {str(key): str(value) for key, value in data.items()}
