import argparse
import hashlib
import sys
from pathlib import Path
from urllib.parse import unquote

from ebooklib import epub
from bs4 import BeautifulSoup

from config import load_settings
from storage import connect


def flatten_toc(items):
    for item in items:
        if isinstance(item, tuple):
            section, children = item
            yield section
            yield from flatten_toc(children)
        else:
            yield item


def extract_chapters(book):
    chapters = []
    processed = set()

    for entry in flatten_toc(book.toc):
        title = entry.title.strip()
        href = getattr(entry, "href", None)

        if not href:
            continue

        if not title.lower().startswith("chapter"):
            continue

        path = unquote(href.split("#")[0])

        if path in processed:
            continue

        item = book.get_item_with_href(path)

        if item is None:
            print(f"Not found: {path}")
            continue

        soup = BeautifulSoup(item.get_content(), "xml")
        body = soup.body or soup

        for tag in body.find_all(["script", "style"]):
            tag.decompose()

        paragraphs = [
            p.get_text(strip=False).strip()
            for p in body.find_all("p")
            if p.get_text(strip=True)
        ]

        if not paragraphs:
            print(f"No paragraphs: {title}")
            continue

        text = "\n\n".join(paragraphs)

        chapters.append({
            "id": len(chapters) + 1,
            "title": title,
            "source": path,
            "text": text,
            "word_count": len(text.split()),
            "paragraph_count": len(paragraphs)
        })

        processed.add(path)

    return chapters


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract chapters from an EPUB")
    parser.add_argument("epub", type=Path, help="path to the source EPUB")
    args = parser.parse_args()
    if not args.epub.is_file():
        parser.error(f"EPUB not found: {args.epub}")

    book = epub.read_epub(str(args.epub))
    chapters = extract_chapters(book)
    if not chapters:
        raise ValueError("No chapter entries were found in the EPUB table of contents")
    fingerprint = file_sha256(args.epub)
    settings = load_settings(require_llm=False)
    with connect(settings) as db:
        book = db.execute("""
            INSERT INTO books (slug,title) VALUES (%s,%s)
            ON CONFLICT (slug) DO UPDATE SET title=excluded.title
            RETURNING id, fingerprint
        """, (settings.reader_book_id, settings.reader_book_title)).fetchone()
        if book["fingerprint"] and book["fingerprint"] != fingerprint:
            raise ValueError("Book slug belongs to another EPUB")
        existing = db.execute("""
            SELECT chapter_id AS id, source_path AS source, title, source_text AS text
            FROM chapters WHERE book_id=%s ORDER BY chapter_id
        """, (book["id"],)).fetchall()
        if existing:
            if len(existing) != len(chapters) or any(
                any(row[k] != chapter[k] for k in row)
                for row, chapter in zip(existing, chapters)
            ):
                raise ValueError("Book slug belongs to different chapters")
        else:
            db.cursor().executemany("""
                INSERT INTO chapters (book_id, chapter_id, source_path, title, source_text)
                VALUES (%s,%s,%s,%s,%s)
            """, [(book["id"], c["id"], c["source"], c["title"], c["text"]) for c in chapters])
        db.execute("UPDATE books SET fingerprint=%s, source_epub=%s, updated_at=now() WHERE id=%s",
                   (fingerprint, str(args.epub.resolve()), book["id"]))

    total_words = sum(c["word_count"] for c in chapters)

    print(f"Chapters: {len(chapters)}")
    print(f"Words: {total_words:,}")
    print(f"Estimated tokens: {int(total_words * 1.4):,}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(2)
