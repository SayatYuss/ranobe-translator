from __future__ import annotations

import argparse
import os
import posixpath
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

from bs4 import BeautifulSoup

from ebooklib import epub
from translator.storage import load_chapters
from translator.config import load_settings

from .epub_tools import extract_chapters, file_sha256


ROOT = Path(__file__).resolve().parent.parent / "translator"


def legacy_title_and_body(data: dict) -> tuple[str, str]:
    translated_title = str(data.get("translated_title", "")).strip()
    translation = str(data.get("translation", "")).strip()
    if translated_title:
        return translated_title, translation
    first, separator, rest = translation.partition("\n\n")
    if separator and len(first.split()) <= 20:
        return first.strip(), rest.strip()
    return str(data["title"]), translation


def replace_chapter(content: bytes, data: dict) -> bytes:
    soup = BeautifulSoup(content, "xml")
    title, body_text = legacy_title_and_body(data)
    if soup.title:
        soup.title.string = title
    heading = soup.select_one(".chapter-title") or soup.find(["h1", "h2"])
    if heading:
        heading.clear()
        heading.append(title)

    container = soup.select_one(".chapter-ugc") or soup.body
    if container is None:
        raise ValueError(f"No body found in {data['source']}")
    container.clear()
    for paragraph_text in body_text.split("\n\n"):
        paragraph_text = paragraph_text.strip()
        if not paragraph_text:
            continue
        paragraph = soup.new_tag("p")
        paragraph.string = paragraph_text
        container.append(paragraph)
    return str(soup).encode("utf-8")


def update_html_toc(content: bytes, toc_path: str, titles: dict[str, str]) -> bytes:
    soup = BeautifulSoup(content, "xml")
    toc_directory = posixpath.dirname(toc_path)
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).split("#", 1)[0]
        resolved = posixpath.normpath(posixpath.join(toc_directory, href))
        title = titles.get(resolved)
        if title:
            label = anchor.select_one(".toc-chapter-title") or anchor
            label.clear()
            label.append(title)
    return str(soup).encode("utf-8")


def update_ncx(content: bytes, ncx_path: str, titles: dict[str, str]) -> bytes:
    soup = BeautifulSoup(content, "xml")
    directory = posixpath.dirname(ncx_path)
    for nav_point in soup.find_all("navPoint"):
        source = nav_point.find("content")
        label = nav_point.find("text")
        if not source or not label or not source.get("src"):
            continue
        href = str(source["src"]).split("#", 1)[0]
        resolved = posixpath.normpath(posixpath.join(directory, href))
        if resolved in titles:
            label.string = titles[resolved]
    return str(soup).encode("utf-8")


def update_opf_language(content: bytes, language: str) -> bytes:
    soup = BeautifulSoup(content, "xml")
    element = soup.find(lambda tag: tag.name and tag.name.split(":")[-1] == "language")
    if element:
        element.string = language
    return str(soup).encode("utf-8")


def epub_matches_chapter(path: Path, chapter: dict) -> bool:
    try:
        with ZipFile(path) as archive:
            content = archive.read(str(chapter["source"]))
        soup = BeautifulSoup(content, "xml")
        paragraphs = [
            paragraph.get_text(strip=False).strip()
            for paragraph in soup.find_all("p")
            if paragraph.get_text(strip=True)
        ]
        return "\n\n".join(paragraphs) == chapter["text"]
    except (KeyError, OSError):
        return False


def resolve_source_epub(explicit: Path | None, chapters: list[dict]) -> Path:
    if explicit:
        if not explicit.is_file():
            raise ValueError(f"Source EPUB not found: {explicit}")
        return explicit
    if chapters[0]["source_epub"]:
        source = Path(chapters[0]["source_epub"])
        if source.is_file():
            return source
    candidates = [path for path in ROOT.glob("*.epub") if epub_matches_chapter(path, chapters[0])]
    if len(candidates) == 1:
        return candidates[0]
    raise ValueError("Cannot determine the source EPUB; pass it with --book")


def build_epub(source: Path, destination: Path, allow_partial: bool) -> tuple[int, int]:
    chapters = load_chapters(load_settings(require_llm=False))
    if chapters[0]["fingerprint"]:
        if file_sha256(source) != chapters[0]["fingerprint"]:
            raise ValueError("Source EPUB fingerprint mismatch")
    else:
        extracted = extract_chapters(epub.read_epub(str(source)))
        if len(extracted) != len(chapters) or any(
            any(c[k] != original[k] for k in ("source", "title", "text"))
            for c, original in zip(chapters, extracted)
        ):
            raise ValueError("Source EPUB does not match database chapters")
    translations = {c["source"]: c for c in chapters if c["translation"]}
    missing = [chapter for chapter in chapters if str(chapter["source"]) not in translations]
    if missing and not allow_partial:
        raise ValueError(
            f"{len(missing)} of {len(chapters)} chapters are not translated; use --allow-partial to keep their original text"
        )
    if source.resolve() == destination.resolve():
        raise ValueError("Output path must be different from the source EPUB")

    titles = {
        source_path: legacy_title_and_body(data)[0]
        for source_path, data in translations.items()
    }
    replacements: dict[str, bytes] = {}
    with ZipFile(source) as archive:
        names = set(archive.namelist())
        for source_path, data in translations.items():
            if source_path not in names:
                raise ValueError(f"Chapter source is missing from EPUB: {source_path}")
            replacements[source_path] = replace_chapter(archive.read(source_path), data)

        for name in names:
            lower = name.lower()
            if lower.endswith((".html", ".xhtml")) and "content" in lower:
                replacements[name] = update_html_toc(archive.read(name), name, titles)
            elif lower.endswith(".ncx"):
                replacements[name] = update_ncx(archive.read(name), name, titles)
            elif lower.endswith(".opf"):
                replacements[name] = update_opf_language(
                    archive.read(name), "mul" if missing else "ru"
                )

        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        os.close(descriptor)
        Path(temporary_name).unlink()
        try:
            with ZipFile(temporary_name, "w") as output:
                for info in archive.infolist():
                    data = replacements.get(info.filename, archive.read(info.filename))
                    output.writestr(info, data)
            with ZipFile(temporary_name) as check:
                if not check.infolist() or check.infolist()[0].filename != "mimetype":
                    raise ValueError("Invalid EPUB: mimetype is not the first archive entry")
                if check.getinfo("mimetype").compress_type != ZIP_STORED:
                    raise ValueError("Invalid EPUB: mimetype is compressed")
                bad_file = check.testzip()
                if bad_file:
                    raise ValueError(f"Invalid EPUB archive entry: {bad_file}")
            Path(temporary_name).replace(destination)
        except BaseException:
            Path(temporary_name).unlink(missing_ok=True)
            raise
    return len(translations), len(missing)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a translated EPUB")
    parser.add_argument("--book", type=Path, help="source EPUB (usually inferred from database)")
    parser.add_argument("--output", type=Path, default=Path("book.ru.epub"))
    parser.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args()
    try:
        chapters = load_chapters(load_settings(require_llm=False))
        if not chapters:
            raise ValueError("No extracted chapters found in output")
        source = resolve_source_epub(args.book, chapters)
        translated, missing = build_epub(source, args.output, args.allow_partial)
        print(f"Created: {args.output}")
        print(f"Translated chapters: {translated}; original chapters retained: {missing}")
        return 0
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
