import argparse
import hashlib
import sys
from pathlib import Path
from urllib.parse import unquote

from ebooklib import epub
from bs4 import BeautifulSoup

from storage import atomic_write_json, chapter_files, read_json

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"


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


def verify_existing_output(chapters, fingerprint: str) -> None:
    manifest_path = OUTPUT_DIR / "book.json"
    if manifest_path.exists():
        manifest = read_json(manifest_path)
        if manifest.get("fingerprint") != fingerprint:
            raise ValueError(
                "output contains chapters from another EPUB; move the existing output and translated directories first"
            )
        return

    existing = chapter_files(OUTPUT_DIR)
    if not existing:
        return
    if len(existing) != len(chapters):
        raise ValueError(
            "output cannot be safely associated with this EPUB; move the existing output and translated directories first"
        )
    for path, chapter in zip(existing, chapters, strict=True):
        current = read_json(path)
        if any(current.get(key) != chapter.get(key) for key in ("id", "source", "title", "text")):
            raise ValueError(
                "output cannot be safely associated with this EPUB; move the existing output and translated directories first"
            )
def verify_existing_translations(chapters) -> None:
    translated_dir = ROOT / "translated"
    by_id = {int(chapter["id"]): chapter for chapter in chapters}
    for path in chapter_files(translated_dir):
        translated = read_json(path)
        chapter = by_id.get(int(translated.get("id", -1)))
        if chapter is None or any(
            translated.get(key) != chapter.get(key) for key in ("source", "title", "text")
        ):
            raise ValueError(
                "translated contains results from another EPUB; move the existing output and translated directories first"
            )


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
    OUTPUT_DIR.mkdir(exist_ok=True)
    verify_existing_output(chapters, fingerprint)
    verify_existing_translations(chapters)

    for chapter in chapters:
        filename = f"{chapter['id']:04d}.json"
        atomic_write_json(OUTPUT_DIR / filename, chapter)

    atomic_write_json(
        OUTPUT_DIR / "book.json",
        {
            "source_epub": str(args.epub.resolve()),
            "fingerprint": fingerprint,
            "chapter_count": len(chapters),
        },
    )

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
