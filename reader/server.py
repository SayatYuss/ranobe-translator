from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from storage import atomic_write_json, is_translated, load_chapters, read_json


ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
SOURCE_DIR = ROOT / "output"
TRANSLATED_DIR = ROOT / "translated"
GLOSSARY_PATH = ROOT / "glossary.json"
PROGRESS_PATH = WEB_DIR / "progress.json"
MAX_UPLOAD_SIZE = 20 * 1024 * 1024


class ReaderHandler(BaseHTTPRequestHandler):
    server_version = "NovelTranslateReader/1.0"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/chapters":
                self.send_json(self.chapter_index())
            elif parsed.path.startswith("/api/chapters/"):
                chapter_id = self.parse_chapter_id(parsed.path)
                language = parse_qs(parsed.query).get("language", ["ru"])[0]
                self.send_json(self.chapter_content(chapter_id, language))
            elif parsed.path.startswith("/api/translations/"):
                chapter_id = self.parse_numeric_suffix(parsed.path, "/api/translations/")
                target = TRANSLATED_DIR / f"{chapter_id:04d}.json"
                if not target.exists():
                    raise ValueError(f"Translation {chapter_id} does not exist")
                self.send_json(read_json(target))
            elif parsed.path == "/api/glossary":
                self.send_json(read_json(GLOSSARY_PATH) if GLOSSARY_PATH.exists() else {})
            elif parsed.path == "/api/progress":
                self.send_json(read_json(PROGRESS_PATH) if PROGRESS_PATH.exists() else {})
            elif parsed.path in {"/", "/index.html"}:
                self.send_static(WEB_DIR / "index.html")
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except (OSError, ValueError, json.JSONDecodeError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/translations":
                overwrite = parse_qs(parsed.query).get("overwrite", ["false"])[0] == "true"
                payload = self.read_json_body()
                records = payload if isinstance(payload, list) else [payload]
                saved = [self.save_translation(record, overwrite) for record in records]
                self.send_json({"saved": saved}, HTTPStatus.CREATED)
            elif parsed.path == "/api/progress":
                progress = self.validate_progress(self.read_json_body())
                atomic_write_json(PROGRESS_PATH, progress)
                self.send_json(progress)
            elif parsed.path == "/api/glossary":
                payload = self.read_json_body()
                if not isinstance(payload, dict):
                    raise ValueError("Glossary must be a JSON object")
                glossary = {
                    str(source): str(target)
                    for source, target in payload.items()
                    if str(source).strip() and str(target).strip()
                }
                atomic_write_json(GLOSSARY_PATH, glossary)
                self.send_json({"saved": len(glossary)})
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except FileExistsError as error:
            self.send_json({"error": str(error)}, HTTPStatus.CONFLICT)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    def chapter_index(self) -> list[dict]:
        result = []
        for chapter in load_chapters(SOURCE_DIR):
            chapter_id = int(chapter["id"])
            target = TRANSLATED_DIR / f"{chapter_id:04d}.json"
            translated = is_translated(target)
            translated_title = None
            if translated:
                data = read_json(target)
                translated_title = data.get("translated_title") or self.legacy_title(data)
            result.append(
                {
                    "id": chapter_id,
                    "title": chapter["title"],
                    "translated_title": translated_title,
                    "translated": translated,
                }
            )
        return result

    def chapter_content(self, chapter_id: int, language: str) -> dict:
        source_path = SOURCE_DIR / f"{chapter_id:04d}.json"
        if not source_path.exists():
            raise ValueError(f"Chapter {chapter_id} does not exist")
        source = read_json(source_path)
        if language == "en":
            return {
                "id": chapter_id,
                "language": "en",
                "title": source["title"],
                "text": source["text"],
            }
        if language != "ru":
            raise ValueError("Language must be en or ru")
        target_path = TRANSLATED_DIR / f"{chapter_id:04d}.json"
        if not is_translated(target_path):
            raise ValueError(f"Chapter {chapter_id} has no completed translation")
        translated = read_json(target_path)
        title = translated.get("translated_title") or self.legacy_title(translated)
        text = str(translated["translation"]).strip()
        if not translated.get("translated_title"):
            first, separator, rest = text.partition("\n\n")
            if separator and first.strip() == title:
                text = rest.strip()
        return {"id": chapter_id, "language": "ru", "title": title, "text": text}

    def save_translation(self, payload: object, overwrite: bool) -> int:
        if not isinstance(payload, dict):
            raise ValueError("Each uploaded translation must be a JSON object")
        try:
            chapter_id = int(payload["id"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Translation must contain a numeric id") from error
        translation = str(payload.get("translation", "")).strip()
        if not translation:
            raise ValueError(f"Chapter {chapter_id} has an empty translation")

        source_path = SOURCE_DIR / f"{chapter_id:04d}.json"
        if source_path.exists():
            source = read_json(source_path)
        else:
            required = ("title", "source", "text")
            missing = [key for key in required if not str(payload.get(key, "")).strip()]
            if missing:
                raise ValueError(
                    f"Chapter {chapter_id} is missing source fields: {', '.join(missing)}"
                )
            source_text = str(payload["text"])
            source = {
                "id": chapter_id,
                "title": str(payload["title"]),
                "source": str(payload["source"]),
                "text": source_text,
                "word_count": int(payload.get("word_count", len(source_text.split()))),
                "paragraph_count": int(
                    payload.get("paragraph_count", len(source_text.split("\n\n")))
                ),
            }
            atomic_write_json(source_path, source)
        uploaded_source = payload.get("source")
        if uploaded_source and uploaded_source != source["source"]:
            raise ValueError(f"Chapter {chapter_id} has a mismatched source path")
        target = TRANSLATED_DIR / f"{chapter_id:04d}.json"
        if target.exists() and not overwrite:
            raise FileExistsError(
                f"Chapter {chapter_id} already exists; confirm overwrite in the reader"
            )
        result = {
            **payload,
            **source,
            "translation": translation,
            "status": "translated",
        }
        atomic_write_json(target, result)
        return chapter_id

    def validate_progress(self, payload: object) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Progress must be a JSON object")
        chapter_id = int(payload.get("chapter_id", 1))
        paragraph = max(int(payload.get("paragraph", 0)), 0)
        scroll = max(int(payload.get("scroll", 0)), 0)
        language = str(payload.get("language", "ru"))
        if language not in {"en", "ru"}:
            raise ValueError("Progress language must be en or ru")
        if not (SOURCE_DIR / f"{chapter_id:04d}.json").exists():
            raise ValueError(f"Chapter {chapter_id} does not exist")
        return {
            "chapter_id": chapter_id,
            "paragraph": paragraph,
            "scroll": scroll,
            "language": language,
        }

    def read_json_body(self) -> object:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid Content-Length") from error
        if length < 1 or length > MAX_UPLOAD_SIZE:
            raise ValueError("Request body must be between 1 byte and 20 MB")
        return json.loads(self.rfile.read(length).decode("utf-8-sig"))

    def send_json(self, data: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        content = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def send_static(self, path: Path) -> None:
        if not path.is_file() or path.parent != WEB_DIR:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        content = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    @staticmethod
    def parse_chapter_id(path: str) -> int:
        return ReaderHandler.parse_numeric_suffix(path, "/api/chapters/")

    @staticmethod
    def parse_numeric_suffix(path: str, prefix: str) -> int:
        value = path.removeprefix(prefix)
        if not value.isdigit():
            raise ValueError("Invalid chapter ID")
        return int(value)

    @staticmethod
    def legacy_title(data: dict) -> str:
        first = str(data.get("translation", "")).strip().split("\n\n", 1)[0]
        if first and len(first.split()) <= 20:
            return first
        return str(data.get("title", ""))


def main() -> int:
    parser = argparse.ArgumentParser(description="Local web reader for translated chapters")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if not SOURCE_DIR.is_dir():
        print("Error: output directory does not exist", file=sys.stderr)
        return 2

    server = ThreadingHTTPServer((args.host, args.port), ReaderHandler)
    print(f"Reader: http://{args.host}:{args.port}")
    print("Press Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
