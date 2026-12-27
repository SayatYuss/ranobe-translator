from __future__ import annotations

import argparse
import logging
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openai import AuthenticationError, PermissionDeniedError
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn, TimeRemainingColumn
from rich.table import Table

from config import Settings, load_settings
from glossary import Glossary
from llm import LLMClient
from prompts import (
    build_translation_prompt,
)
from storage import connect, publish, load_chapters
from validator import validate_translation


console = Console()
logger = logging.getLogger("novel_translate")


def configure_logging(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(path, encoding="utf-8")],
    )


def select_chapters(
    chapters: list[dict[str, Any]],
    chapter_id: int | None = None,
    from_id: int | None = None,
    to_id: int | None = None,
    next_count: int | None = None,
    all_chapters: bool = False,
    force: bool = False,
) -> list[dict[str, Any]]:
    by_id = {int(chapter["id"]): chapter for chapter in chapters}
    if chapter_id is not None:
        if chapter_id not in by_id:
            raise ValueError(f"Chapter ID {chapter_id} does not exist")
        selected = [by_id[chapter_id]]
    elif from_id is not None or to_id is not None:
        if from_id is None or to_id is None:
            raise ValueError("--from and --to must be used together")
        if from_id > to_id:
            raise ValueError("--from cannot be greater than --to")
        selected = [chapter for chapter in chapters if from_id <= int(chapter["id"]) <= to_id]
    elif next_count is not None:
        if next_count < 1:
            raise ValueError("--next must be greater than zero")
        selected = chapters
    elif all_chapters:
        selected = chapters
    else:
        return []

    if not force:
        selected = [
            chapter
            for chapter in selected
            if not chapter["translation"]
        ]
    if next_count is not None:
        selected = selected[:next_count]
    return selected


def status_counts(settings: Settings) -> tuple[int, int, int, int]:
    chapters = load_chapters(settings)
    translated = sum(bool(c["translation"]) for c in chapters)
    errors = sum(bool(c["error"] and not c["translation"]) for c in chapters)
    return len(chapters), translated, len(chapters) - translated, errors


def show_status(settings: Settings) -> None:
    total, translated, remaining, errors = status_counts(settings)
    percentage = translated / total * 100 if total else 0
    table = Table(title="Translation status")
    for heading in ("Total", "Translated", "Remaining", "Errors", "Progress", "Model"):
        table.add_column(heading)
    table.add_row(str(total), str(translated), str(remaining), str(errors), f"{percentage:.1f}%", settings.llm_model)
    console.print(table)


def print_terms(chapter_id: int, label: str, terms: dict[str, str]) -> None:
    lines = [f"Глава {chapter_id} · {label} ({len(terms)})"]
    lines.extend(f"  {source} → {target}" for source, target in terms.items())
    console.print("\n".join(lines), markup=False, highlight=False)


def translate_one(
    chapter: dict[str, Any], settings: Settings, glossary: Glossary, system_prompt: str,
    show_glossary: bool = False, show_prompt: bool = False,
) -> dict[str, Any]:
    started = time.monotonic()
    client = LLMClient(settings)
    matching_terms = glossary.matching(f"{chapter['title']}\n{chapter['text']}")
    prompt, expected_paragraphs = build_translation_prompt(str(chapter["title"]), str(chapter["text"]), matching_terms)
    if show_glossary:
        print_terms(chapter["id"], "В запросе на перевод", matching_terms)
    def print_exchange(text: str) -> None:
        console.print(f"Глава {chapter['id']} · {text}", markup=False, highlight=False)

    generated = client.generate(
        prompt=prompt, system=system_prompt, expected_paragraphs=expected_paragraphs,
        trace=print_exchange if show_prompt else None,
    )
    translated_title, translation, new_terms = generated.translated_title, generated.translation, generated.terms
    warnings = validate_translation(str(chapter["text"]), translation)
    result = {
        **chapter,
        "translated_title": translated_title,
        "translation": translation,
        "translation_model": client.model,
        "status": "translated",
        "warnings": warnings,
        "duration_seconds": round(time.monotonic() - started, 2),
        "retry_count": generated.retries,
        "translated_at": datetime.now(UTC).isoformat(),
    }
    if generated.usage:
        result["usage"] = generated.usage

    publish(settings, result)

    if settings.glossary_enabled and settings.glossary_auto_update:
        try:
            if not isinstance(new_terms, dict) or any(
                not source.strip() or not isinstance(target, str) or not target.strip()
                for source, target in new_terms.items()
            ):
                raise ValueError("Expected terms to be an object of non-empty strings")
            if show_glossary:
                print_terms(chapter["id"], "Получено от ИИ до фильтрации", new_terms)
            glossary.add_new(new_terms)
        except Exception as error:
            if show_glossary:
                console.print(f"Глава {chapter['id']} · Ошибка обновления глоссария: {type(error).__name__}")
            logger.warning("Glossary update failed for chapter %s: %s", chapter["id"], error, exc_info=True)
    elif show_glossary:
        console.print(f"Глава {chapter['id']} · Извлечение терминов отключено")
    return result


def save_error(chapter: dict[str, Any], settings: Settings, error: Exception) -> None:
    with connect(settings) as db:
        db.execute("""
            INSERT INTO translation_errors (book_id, chapter_id, error_type, error, translation_model)
            VALUES (%s,%s,%s,%s,%s)
        """, (chapter["book_id"], chapter["id"], type(error).__name__, str(error), settings.llm_model))


def run_translation(
    chapters: list[dict[str, Any]], settings: Settings, show_glossary: bool = False, show_prompt: bool = False
) -> int:
    if not chapters:
        console.print("[green]Nothing to translate.[/green]")
        return 0
    with connect(settings) as db:
        book = db.execute("SELECT translation_prompt FROM books WHERE id=%s", (chapters[0]["book_id"],)).fetchone()
    if not book or not book["translation_prompt"].strip():
        raise ValueError("Missing translation prompt for this book")
    update_glossary = settings.glossary_enabled and settings.glossary_auto_update
    system_prompt = book["translation_prompt"]
    glossary = Glossary(settings, chapters[0]["book_id"])
    concurrency = settings.translation_concurrency
    if update_glossary and concurrency > 1:
        concurrency = 1
        console.print("[yellow]Dynamic glossary update requires sequential translation; concurrency set to 1.[/yellow]")

    failures = 0
    durations: list[float] = []
    progress = Progress(
        TextColumn("{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"),
        TextColumn("last {task.fields[last]:.1f}s"),
        TextColumn("avg {task.fields[average]:.1f}s"),
        TextColumn("retries {task.fields[retries]}"),
        TimeRemainingColumn(), console=console,
    )
    with progress:
        task = progress.add_task(
            "Translating", total=len(chapters), last=0.0, average=0.0, retries=0
        )
        interval = settings.translation_delay_every_chapters
        delay = settings.translation_request_delay
        if concurrency == 1:
            for index, chapter in enumerate(chapters):
                progress.update(task, description=f"Chapter {chapter['id']}: {chapter['title']}")
                try:
                    result = translate_one(chapter, settings, glossary, system_prompt, show_glossary, show_prompt)
                    durations.append(float(result["duration_seconds"]))
                    progress.update(
                        task,
                        last=durations[-1],
                        average=sum(durations) / len(durations),
                        retries=int(result["retry_count"]),
                    )
                except (AuthenticationError, PermissionDeniedError):
                    raise
                except Exception as error:
                    failures += 1
                    save_error(chapter, settings, error)
                    logger.error("Chapter %s failed: %s", chapter["id"], error, exc_info=True)
                    console.print(f"[red]Chapter {chapter['id']} failed: {error}[/red]")
                progress.advance(task)
                completed = index + 1
                if delay and completed < len(chapters) and completed % interval == 0:
                    time.sleep(delay)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                offset = 0
                while offset < len(chapters):
                    size = min(concurrency, interval - offset % interval) if delay else concurrency
                    batch = chapters[offset : offset + size]
                    futures: dict[Future[dict[str, Any]], dict[str, Any]] = {
                        executor.submit(
                            translate_one, chapter, settings, glossary, system_prompt, show_glossary, show_prompt
                        ): chapter
                        for chapter in batch
                    }
                    for future in as_completed(futures):
                        chapter = futures[future]
                        progress.update(task, description=f"Completed chapter {chapter['id']}")
                        try:
                            result = future.result()
                            durations.append(float(result["duration_seconds"]))
                            progress.update(
                                task,
                                last=durations[-1],
                                average=sum(durations) / len(durations),
                                retries=int(result["retry_count"]),
                            )
                        except (AuthenticationError, PermissionDeniedError):
                            for pending in futures:
                                pending.cancel()
                            raise
                        except Exception as error:
                            failures += 1
                            save_error(chapter, settings, error)
                            logger.error("Chapter %s failed: %s", chapter["id"], error, exc_info=True)
                            console.print(f"[red]Chapter {chapter['id']} failed: {error}[/red]")
                        progress.advance(task)
                    offset += len(batch)
                    if delay and offset < len(chapters) and offset % interval == 0:
                        time.sleep(delay)

    if durations:
        console.print(f"Average chapter time: {sum(durations) / len(durations):.1f}s")
    console.print(f"Finished: {len(chapters) - failures}; failed: {failures}; model: {settings.llm_model}")
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Translate extracted EPUB chapters")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--chapter", type=int, help="translate one internal chapter ID")
    actions.add_argument("--all", action="store_true", help="translate all remaining chapters")
    actions.add_argument("--next", type=int, dest="next_count", help="translate the next N chapters")
    actions.add_argument("--status", action="store_true", help="show current progress")
    actions.add_argument("--from", type=int, dest="from_id", help="first internal chapter ID")
    parser.add_argument("--to", type=int, dest="to_id", help="last internal chapter ID")
    parser.add_argument("--force", action="store_true", help="replace successful translations")
    parser.add_argument("--model", help="override LLM_MODEL")
    parser.add_argument("--show-glossary", action="store_true", help="show terms sent to and received from the model")
    parser.add_argument("--show-prompt", action="store_true", help="print system and user prompts and raw model replies")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        settings = load_settings(require_llm=not args.status, model=args.model)
        configure_logging(settings.log_path)
        if args.status:
            show_status(settings)
            return 0
        chapters = load_chapters(settings)
        selected = select_chapters(
            chapters, chapter_id=args.chapter, from_id=args.from_id,
            to_id=args.to_id, next_count=args.next_count, all_chapters=args.all, force=args.force,
        )
        total, translated, remaining, errors = status_counts(settings)
        console.print(
            f"Total: {total}; translated: {translated}; remaining: {remaining}; "
            f"errors: {errors}; selected: {len(selected)}; model: {settings.llm_model}"
        )
        return run_translation(selected, settings, args.show_glossary, args.show_prompt)
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped. Completed chapters are saved.[/yellow]")
        return 130
    except (AuthenticationError, PermissionDeniedError) as error:
        logger.error("Authentication or authorization failed: %s", error)
        console.print(f"[red]Authentication or authorization failed: {error}[/red]")
        return 2
    except (OSError, ValueError) as error:
        console.print(f"[red]{error}[/red]")
        return 2


if __name__ == "__main__":
    sys.exit(main())
