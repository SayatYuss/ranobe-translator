import hashlib
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup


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
