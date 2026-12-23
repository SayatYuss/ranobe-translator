from __future__ import annotations

import argparse
import json
import re
import secrets
import sqlite3
import sys
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from database import (
    SESSION_DAYS,
    connect,
    create_api_token,
    create_session,
    hash_password,
    hash_token,
    initialize,
    now,
)


ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
DEFAULT_DATABASE = ROOT / "data" / "reader.db"
MAX_REQUEST_SIZE = 20 * 1024 * 1024
USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_.-]{3,32}")
BOOK_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class RequestError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status


class ReaderServer(ThreadingHTTPServer):
    database_path: Path


class ReaderHandler(BaseHTTPRequestHandler):
    server_version = "NovelTranslateReader/2.0"

    @property
    def database_path(self) -> Path:
        return self.server.database_path  # type: ignore[attr-defined]

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        try:
            if path in {"/", "/index.html"}:
                self.send_static(WEB_DIR / "index.html")
                return
            if path == "/api/me":
                user = self.require_user()
                self.send_json({"id": user["id"], "username": user["username"]})
                return

            user = self.require_user()
            if path == "/api/books":
                self.send_json(self.list_books(int(user["id"])))
                return
            match = re.fullmatch(r"/api/books/([^/]+)/chapters", path)
            if match:
                self.send_json(self.list_chapters(unquote(match.group(1))))
                return
            match = re.fullmatch(r"/api/books/([^/]+)/chapters/(\d+)", path)
            if match:
                language = self.query_parameter("language", "ru")
                self.send_json(
                    self.chapter_content(
                        unquote(match.group(1)), int(match.group(2)), language
                    )
                )
                return
            match = re.fullmatch(r"/api/books/([^/]+)/glossary", path)
            if match:
                self.send_json(self.get_glossary(unquote(match.group(1))))
                return
            match = re.fullmatch(r"/api/books/([^/]+)/progress", path)
            if match:
                self.send_json(
                    self.get_progress(int(user["id"]), unquote(match.group(1)))
                )
                return
            raise RequestError(HTTPStatus.NOT_FOUND, "Not found")
        except RequestError as error:
            self.send_json({"error": str(error)}, error.status)
        except (OSError, sqlite3.Error, ValueError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/api/register":
                self.register(self.read_json_body())
                return
            if path == "/api/login":
                self.login(self.read_json_body())
                return
            if path == "/api/logout":
                self.logout()
                return
            if path == "/api/translations":
                self.require_api_token()
                self.save_translation(self.read_json_body())
                return
            if path == "/api/glossary":
                self.require_api_token()
                self.save_glossary(self.read_json_body())
                return

            user = self.require_user()
            match = re.fullmatch(r"/api/books/([^/]+)/progress", path)
            if match:
                progress = self.save_progress(
                    int(user["id"]), unquote(match.group(1)), self.read_json_body()
                )
                self.send_json(progress)
                return
            raise RequestError(HTTPStatus.NOT_FOUND, "Not found")
        except RequestError as error:
            self.send_json({"error": str(error)}, error.status)
        except sqlite3.IntegrityError:
            self.send_json(
                {"error": "Username already exists"}, HTTPStatus.CONFLICT
            )
        except (OSError, sqlite3.Error, TypeError, ValueError, json.JSONDecodeError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    def register(self, payload: object) -> None:
        username, password = self.credentials(payload)
        salt = secrets.token_bytes(16)
        with connect(self.database_path) as database:
            cursor = database.execute(
                "INSERT INTO users (username, password_hash, salt, created_at) VALUES (?, ?, ?, ?)",
                (username, hash_password(password, salt), salt, now()),
            )
            token = create_session(database, int(cursor.lastrowid))
        self.send_session(token, {"username": username}, HTTPStatus.CREATED)

    def login(self, payload: object) -> None:
        username, password = self.credentials(payload)
        with connect(self.database_path) as database:
            user = database.execute(
                "SELECT id, username, password_hash, salt FROM users WHERE username = ?",
                (username,),
            ).fetchone()
            if user is None or not secrets.compare_digest(
                user["password_hash"], hash_password(password, user["salt"])
            ):
                raise RequestError(
                    HTTPStatus.UNAUTHORIZED, "Invalid username or password"
                )
            token = create_session(database, int(user["id"]))
        self.send_session(token, {"username": user["username"]})

    def logout(self) -> None:
        token = self.session_token()
        if token:
            with connect(self.database_path) as database:
                database.execute(
                    "DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),)
                )
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header(
            "Set-Cookie", "session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        )
        self.end_headers()

    def require_user(self) -> sqlite3.Row:
        token = self.session_token()
        if not token:
            raise RequestError(HTTPStatus.UNAUTHORIZED, "Authentication required")
        with connect(self.database_path) as database:
            database.execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
            user = database.execute(
                """
                SELECT users.id, users.username
                FROM sessions JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (hash_token(token), now()),
            ).fetchone()
        if user is None:
            raise RequestError(HTTPStatus.UNAUTHORIZED, "Session expired")
        return user

    def require_api_token(self) -> None:
        authorization = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not authorization.startswith(prefix):
            raise RequestError(HTTPStatus.UNAUTHORIZED, "API token required")
        token = authorization[len(prefix) :].strip()
        with connect(self.database_path) as database:
            found = database.execute(
                "SELECT 1 FROM api_tokens WHERE token_hash = ?", (hash_token(token),)
            ).fetchone()
        if found is None:
            raise RequestError(HTTPStatus.UNAUTHORIZED, "Invalid API token")

    def save_translation(self, payload: object) -> None:
        book, chapter = self.sync_payload(payload, "chapter")
        try:
            chapter_id = int(chapter["id"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Chapter must contain a numeric id") from error
        required = ("title", "source", "text", "translation")
        missing = [key for key in required if not str(chapter.get(key, "")).strip()]
        if missing:
            raise ValueError(f"Chapter {chapter_id} is missing: {', '.join(missing)}")
        translation = str(chapter["translation"]).strip()
        translated_title = str(chapter.get("translated_title", "")).strip()
        if not translated_title:
            first, separator, rest = translation.partition("\n\n")
            if separator and len(first.split()) <= 20:
                translated_title = first.strip()
                translation = rest.strip()
        timestamp = now()
        with connect(self.database_path) as database:
            book_id = self.upsert_book(database, book, timestamp)
            database.execute(
                """
                INSERT INTO chapters (
                    book_id, chapter_id, source_path, title, translated_title,
                    source_text, translation, json_data, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id, chapter_id) DO UPDATE SET
                    source_path = excluded.source_path,
                    title = excluded.title,
                    translated_title = excluded.translated_title,
                    source_text = excluded.source_text,
                    translation = excluded.translation,
                    json_data = excluded.json_data,
                    updated_at = excluded.updated_at
                """,
                (
                    book_id,
                    chapter_id,
                    str(chapter["source"]),
                    str(chapter["title"]),
                    translated_title or None,
                    str(chapter["text"]),
                    translation,
                    json.dumps(chapter, ensure_ascii=False),
                    timestamp,
                ),
            )
        self.send_json({"saved": [chapter_id], "book": book["id"]}, HTTPStatus.CREATED)

    def save_glossary(self, payload: object) -> None:
        book, glossary = self.sync_payload(payload, "glossary")
        if not isinstance(glossary, dict):
            raise ValueError("Glossary must be a JSON object")
        terms = {
            str(source).strip(): str(target).strip()
            for source, target in glossary.items()
            if str(source).strip() and str(target).strip()
        }
        timestamp = now()
        with connect(self.database_path) as database:
            book_id = self.upsert_book(database, book, timestamp)
            database.execute("DELETE FROM glossary WHERE book_id = ?", (book_id,))
            database.executemany(
                "INSERT INTO glossary (book_id, source, target) VALUES (?, ?, ?)",
                ((book_id, source, target) for source, target in terms.items()),
            )
        self.send_json({"saved": len(terms), "book": book["id"]})

    def list_books(self, user_id: int) -> list[dict]:
        with connect(self.database_path) as database:
            rows = database.execute(
                """
                SELECT books.slug, books.title, COUNT(chapters.chapter_id) AS chapter_count,
                       progress.chapter_id, progress.paragraph
                FROM books
                LEFT JOIN chapters ON chapters.book_id = books.id
                LEFT JOIN progress ON progress.book_id = books.id AND progress.user_id = ?
                GROUP BY books.id
                ORDER BY books.title COLLATE NOCASE
                """,
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_chapters(self, slug: str) -> list[dict]:
        with connect(self.database_path) as database:
            rows = database.execute(
                """
                SELECT chapters.chapter_id AS id, chapters.title,
                       chapters.translated_title
                FROM chapters JOIN books ON books.id = chapters.book_id
                WHERE books.slug = ? ORDER BY chapters.chapter_id
                """,
                (slug,),
            ).fetchall()
        if not rows:
            self.require_book(slug)
        return [dict(row) for row in rows]

    def chapter_content(self, slug: str, chapter_id: int, language: str) -> dict:
        if language not in {"en", "ru"}:
            raise ValueError("Language must be en or ru")
        with connect(self.database_path) as database:
            row = database.execute(
                """
                SELECT chapters.*, books.title AS book_title
                FROM chapters JOIN books ON books.id = chapters.book_id
                WHERE books.slug = ? AND chapters.chapter_id = ?
                """,
                (slug, chapter_id),
            ).fetchone()
        if row is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "Chapter not found")
        return {
            "id": chapter_id,
            "book_title": row["book_title"],
            "language": language,
            "title": (
                row["translated_title"] or row["title"]
                if language == "ru"
                else row["title"]
            ),
            "text": row["translation"] if language == "ru" else row["source_text"],
        }

    def get_glossary(self, slug: str) -> dict[str, str]:
        with connect(self.database_path) as database:
            rows = database.execute(
                """
                SELECT glossary.source, glossary.target
                FROM glossary JOIN books ON books.id = glossary.book_id
                WHERE books.slug = ? ORDER BY glossary.source COLLATE NOCASE
                """,
                (slug,),
            ).fetchall()
        return {row["source"]: row["target"] for row in rows}

    def get_progress(self, user_id: int, slug: str) -> dict:
        with connect(self.database_path) as database:
            row = database.execute(
                """
                SELECT progress.chapter_id, progress.paragraph,
                       progress.scroll, progress.language
                FROM progress JOIN books ON books.id = progress.book_id
                WHERE progress.user_id = ? AND books.slug = ?
                """,
                (user_id, slug),
            ).fetchone()
        return dict(row) if row else {}

    def save_progress(self, user_id: int, slug: str, payload: object) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Progress must be a JSON object")
        chapter_id = int(payload.get("chapter_id", 0))
        paragraph = max(int(payload.get("paragraph", 0)), 0)
        scroll = max(int(payload.get("scroll", 0)), 0)
        language = str(payload.get("language", "ru"))
        if language not in {"en", "ru"}:
            raise ValueError("Progress language must be en or ru")
        with connect(self.database_path) as database:
            book = database.execute("SELECT id FROM books WHERE slug = ?", (slug,)).fetchone()
            if book is None:
                raise RequestError(HTTPStatus.NOT_FOUND, "Book not found")
            chapter = database.execute(
                "SELECT 1 FROM chapters WHERE book_id = ? AND chapter_id = ?",
                (book["id"], chapter_id),
            ).fetchone()
            if chapter is None:
                raise ValueError("Chapter does not exist")
            database.execute(
                """
                INSERT INTO progress (
                    user_id, book_id, chapter_id, paragraph, scroll, language, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, book_id) DO UPDATE SET
                    chapter_id = excluded.chapter_id,
                    paragraph = excluded.paragraph,
                    scroll = excluded.scroll,
                    language = excluded.language,
                    updated_at = excluded.updated_at
                """,
                (user_id, book["id"], chapter_id, paragraph, scroll, language, now()),
            )
        return {
            "chapter_id": chapter_id,
            "paragraph": paragraph,
            "scroll": scroll,
            "language": language,
        }

    def upsert_book(self, database: sqlite3.Connection, book: dict, timestamp: str) -> int:
        database.execute(
            """
            INSERT INTO books (slug, title, created_at, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET title = excluded.title, updated_at = excluded.updated_at
            """,
            (book["id"], book["title"], timestamp, timestamp),
        )
        row = database.execute("SELECT id FROM books WHERE slug = ?", (book["id"],)).fetchone()
        return int(row["id"])

    def sync_payload(self, payload: object, key: str) -> tuple[dict, object]:
        if not isinstance(payload, dict) or not isinstance(payload.get("book"), dict):
            raise ValueError("Payload must contain a book object")
        book = payload["book"]
        slug = str(book.get("id", "")).strip()
        title = str(book.get("title", "")).strip()
        if not BOOK_PATTERN.fullmatch(slug):
            raise ValueError("Book id must contain 1-64 letters, digits, dots, dashes or underscores")
        if not title or len(title) > 200:
            raise ValueError("Book title must contain 1-200 characters")
        if key not in payload:
            raise ValueError(f"Payload must contain {key}")
        return {"id": slug, "title": title}, payload[key]

    def require_book(self, slug: str) -> None:
        with connect(self.database_path) as database:
            found = database.execute("SELECT 1 FROM books WHERE slug = ?", (slug,)).fetchone()
        if found is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "Book not found")

    def credentials(self, payload: object) -> tuple[str, str]:
        if not isinstance(payload, dict):
            raise ValueError("Credentials must be a JSON object")
        username = str(payload.get("username", "")).strip()
        password = str(payload.get("password", ""))
        if not USERNAME_PATTERN.fullmatch(username):
            raise ValueError("Username must be 3-32 letters, digits, dots, dashes or underscores")
        if len(password) < 8 or len(password) > 256:
            raise ValueError("Password must contain 8-256 characters")
        return username, password

    def session_token(self) -> str | None:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return cookie["session"].value if "session" in cookie else None

    def query_parameter(self, name: str, default: str) -> str:
        from urllib.parse import parse_qs

        return parse_qs(urlparse(self.path).query).get(name, [default])[0]

    def read_json_body(self) -> object:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid Content-Length") from error
        if length < 1 or length > MAX_REQUEST_SIZE:
            raise ValueError("Request body must be between 1 byte and 20 MB")
        return json.loads(self.rfile.read(length).decode("utf-8-sig"))

    def send_session(
        self, token: str, data: object, status: HTTPStatus = HTTPStatus.OK
    ) -> None:
        content = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header(
            "Set-Cookie",
            f"session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_DAYS * 86400}",
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, data: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        content = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def send_static(self, path: Path) -> None:
        content = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def main() -> int:
    parser = argparse.ArgumentParser(description="Novel Translate web reader")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument(
        "--create-api-token",
        metavar="NAME",
        help="create a translator API token and exit",
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    initialize(args.database)
    if args.create_api_token:
        token = create_api_token(args.database, args.create_api_token)
        print("API token (shown once):")
        print(token)
        return 0

    server = ReaderServer((args.host, args.port), ReaderHandler)
    server.database_path = args.database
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
