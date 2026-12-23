from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from config import load_settings
from reader_sync import normalize_server_url, send_glossary, send_translation
from storage import atomic_write_json, chapter_files, read_json


def translated_files(directory: Path, chapter_id: int | None) -> list[Path]:
    if chapter_id is not None:
        path = directory / f"{chapter_id:04d}.json"
        if not path.exists():
            raise ValueError(f"Translation for chapter {chapter_id} does not exist")
        paths = [path]
    else:
        paths = chapter_files(directory)
    result = []
    for path in paths:
        data = read_json(path)
        if data.get("status") == "translated" and str(data.get("translation", "")).strip():
            result.append(path)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Synchronize translations with the web reader")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true", help="send every completed translation")
    selection.add_argument("--chapter", type=int, help="send one internal chapter ID")
    parser.add_argument("--server", help="override READER_SERVER_URL")
    parser.add_argument("--token", help="override READER_API_TOKEN")
    parser.add_argument("--book-id", help="override READER_BOOK_ID")
    parser.add_argument("--book-title", help="override READER_BOOK_TITLE")
    args = parser.parse_args()

    try:
        settings = load_settings(require_llm=False)
        server_url = normalize_server_url(args.server or settings.reader_server_url)
        api_token = args.token or settings.reader_api_token
        book_id = args.book_id or settings.reader_book_id
        book_title = args.book_title or settings.reader_book_title
        files = translated_files(settings.translated_dir, args.chapter)
        chapter_failures = 0
        for index, path in enumerate(files, start=1):
            data = read_json(path)
            chapter_id = int(data["id"])
            try:
                send_translation(
                    server_url,
                    api_token,
                    book_id,
                    book_title,
                    data,
                    timeout=settings.reader_server_timeout,
                )
                data["reader_sync_status"] = "synced"
                data["reader_synced_at"] = datetime.now(UTC).isoformat()
                data.pop("reader_sync_error", None)
                atomic_write_json(path, data)
                print(f"[{index}/{len(files)}] Chapter {chapter_id}: synchronized")
            except (ConnectionError, OSError, RuntimeError, ValueError) as error:
                chapter_failures += 1
                data["reader_sync_status"] = "error"
                data["reader_sync_error"] = str(error)
                atomic_write_json(path, data)
                print(
                    f"[{index}/{len(files)}] Chapter {chapter_id}: {error}",
                    file=sys.stderr,
                )
        glossary_failed = False
        try:
            glossary = read_json(settings.glossary_path) if settings.glossary_path.exists() else {}
            send_glossary(
                server_url,
                api_token,
                book_id,
                book_title,
                glossary,
                timeout=settings.reader_server_timeout,
            )
            print(f"Glossary: synchronized ({len(glossary)} terms)")
        except (ConnectionError, OSError, RuntimeError, ValueError) as error:
            glossary_failed = True
            print(f"Glossary: {error}", file=sys.stderr)
        print(
            f"Chapters synchronized: {len(files) - chapter_failures}; "
            f"chapter failures: {chapter_failures}; glossary: "
            f"{'failed' if glossary_failed else 'synchronized'}"
        )
        return 1 if chapter_failures or glossary_failed else 0
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
