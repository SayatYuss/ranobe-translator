from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent

def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


def _int(name: str, default: int, minimum: int = 0) -> int:
    value = int(os.getenv(name, str(default)))
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _float(name: str, default: float, minimum: float = 0) -> float:
    value = float(os.getenv(name, str(default)))
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


@dataclass(frozen=True)
class Settings:
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout: float
    translation_concurrency: int
    translation_max_retries: int
    translation_retry_delay: float
    translation_request_delay: float
    source_language: str
    target_language: str
    glossary_enabled: bool
    glossary_auto_update: bool
    reader_server_url: str
    reader_server_timeout: float
    reader_api_token: str
    reader_book_id: str
    reader_book_title: str
    source_dir: Path = ROOT / "output"
    translated_dir: Path = ROOT / "translated"
    glossary_path: Path = ROOT / "glossary.json"
    log_path: Path = ROOT / "logs/translation.log"


def load_settings(require_llm: bool = True, model: str | None = None) -> Settings:
    load_dotenv(ROOT / ".env")
    base_url = os.getenv("LLM_BASE_URL", "http://localhost:9655/v1").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if require_llm and not api_key:
        raise ValueError("LLM_API_KEY is not configured")

    return Settings(
        llm_base_url=base_url,
        llm_api_key=api_key or "not-required",
        llm_model=model or os.getenv("LLM_MODEL", "deepseek-chat").strip(),
        llm_timeout=_float("LLM_TIMEOUT", 600, 1),
        translation_concurrency=_int("TRANSLATION_CONCURRENCY", 1, 1),
        translation_max_retries=_int("TRANSLATION_MAX_RETRIES", 3),
        translation_retry_delay=_float("TRANSLATION_RETRY_DELAY", 15),
        translation_request_delay=_float("TRANSLATION_REQUEST_DELAY", 2),
        source_language=os.getenv("SOURCE_LANGUAGE", "en").strip(),
        target_language=os.getenv("TARGET_LANGUAGE", "ru").strip(),
        glossary_enabled=_bool("GLOSSARY_ENABLED", True),
        glossary_auto_update=_bool("GLOSSARY_AUTO_UPDATE", True),
        reader_server_url=os.getenv(
            "READER_SERVER_URL", "http://127.0.0.1:8080"
        ).strip(),
        reader_server_timeout=_float("READER_SERVER_TIMEOUT", 10, 1),
        reader_api_token=os.getenv("READER_API_TOKEN", "").strip(),
        reader_book_id=os.getenv("READER_BOOK_ID", "default").strip(),
        reader_book_title=os.getenv("READER_BOOK_TITLE", "Imported book").strip(),
    )
