import argparse
import sys
from pathlib import Path

from ebooklib import epub
from translator.config import load_settings
from translator.storage import connect

from .epub_tools import extract_chapters, file_sha256


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract chapters from an EPUB")
    parser.add_argument("epub", type=Path, nargs="+", help="source EPUB files in reading order")
    parser.add_argument("--expected", type=int, help="required total chapter count")
    args = parser.parse_args()
    chapters = []
    for path in args.epub:
        if not path.is_file():
            parser.error(f"EPUB not found: {path}")
        entries = extract_chapters(epub.read_epub(str(path)))
        if not entries:
            raise ValueError(f"No chapters found in {path}")
        for chapter in entries:
            chapter["id"] = len(chapters) + 1
            chapters.append(chapter)
    if args.expected is not None and len(chapters) != args.expected:
        raise ValueError(f"Expected {args.expected} chapters, extracted {len(chapters)}")
    first = args.epub[0]
    fingerprint = file_sha256(first)
    settings = load_settings(require_llm=False)
    with connect(settings) as db:
        book = db.execute("""
            INSERT INTO books (slug,title) VALUES (%s,%s)
            ON CONFLICT (slug) DO UPDATE SET slug=excluded.slug
            RETURNING id, fingerprint
        """, (settings.reader_book_id, settings.reader_book_title)).fetchone()
        if book["fingerprint"] and book["fingerprint"] != fingerprint:
            raise ValueError("Book slug belongs to another EPUB")
        existing = db.execute("""
            SELECT chapter_id AS id, source_path AS source, title, source_text AS text
            FROM chapters WHERE book_id=%s ORDER BY chapter_id
        """, (book["id"],)).fetchall()
        if len(existing) > len(chapters):
            raise ValueError("Database contains more chapters than the supplied EPUBs")
        for row, chapter in zip(existing, chapters):
            if any(row[k] != chapter[k] for k in row):
                raise ValueError(f"Database mismatch at chapter {row['id']}")
        missing = chapters[len(existing):]
        if missing:
            db.cursor().executemany("""
                INSERT INTO chapters (book_id, chapter_id, source_path, title, source_text)
                VALUES (%s,%s,%s,%s,%s)
            """, [(book["id"], c["id"], c["source"], c["title"], c["text"]) for c in missing])
        if len(args.epub) > 1:
            fingerprint = None
        db.execute("UPDATE books SET fingerprint=%s, source_epub=%s, updated_at=now() WHERE id=%s",
                   (fingerprint, str(first.resolve()) if fingerprint else None, book["id"]))

    total_words = sum(c["word_count"] for c in chapters)

    print(f"Chapters: {len(chapters)}")
    print(f"Added: {len(missing)}")
    print(f"Words: {total_words:,}")
    print(f"Estimated tokens: {int(total_words * 1.4):,}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(2)
