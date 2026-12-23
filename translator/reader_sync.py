from __future__ import annotations

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def normalize_server_url(value: str) -> str:
    url = value.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("READER_SERVER_URL must be an http:// or https:// URL")
    return url


def send_translation(
    server_url: str,
    api_token: str,
    book_id: str,
    book_title: str,
    translation: dict,
    timeout: float = 30,
    max_retries: int = 2,
) -> None:
    url = f"{normalize_server_url(server_url)}/api/translations?overwrite=true"
    if not api_token:
        raise ValueError("READER_API_TOKEN is not configured")
    body = json.dumps(
        {
            "book": {"id": book_id, "title": book_title},
            "chapter": translation,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {api_token}",
        },
    )
    for attempt in range(max_retries + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
                if int(translation["id"]) not in payload.get("saved", []):
                    raise RuntimeError("Reader server did not confirm the saved chapter")
                return
        except HTTPError as error:
            details = error.read(500).decode("utf-8", errors="replace")
            if error.code not in {429, 500, 502, 503, 504} or attempt >= max_retries:
                raise RuntimeError(
                    f"Reader server returned HTTP {error.code}: {details}"
                ) from error
        except (URLError, TimeoutError) as error:
            if attempt >= max_retries:
                reason = getattr(error, "reason", str(error))
                raise ConnectionError(f"Cannot connect to reader server: {reason}") from error
        if attempt < max_retries:
            time.sleep(2**attempt)


def send_glossary(
    server_url: str,
    api_token: str,
    book_id: str,
    book_title: str,
    glossary: dict,
    timeout: float = 30,
) -> None:
    url = f"{normalize_server_url(server_url)}/api/glossary"
    if not api_token:
        raise ValueError("READER_API_TOKEN is not configured")
    body = json.dumps(
        {
            "book": {"id": book_id, "title": book_title},
            "glossary": glossary,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {api_token}",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            if payload.get("saved") != len(glossary):
                raise RuntimeError("Reader server did not confirm the saved glossary")
    except HTTPError as error:
        details = error.read(500).decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Reader server returned HTTP {error.code}: {details}"
        ) from error
    except (URLError, TimeoutError) as error:
        reason = getattr(error, "reason", str(error))
        raise ConnectionError(f"Cannot connect to reader server: {reason}") from error
