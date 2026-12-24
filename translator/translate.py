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
    TERM_EXTRACTION_PROMPT,
    TRANSLATION_PROMPT,
    build_translation_prompt,
    parse_translation_response,
)
from reader_sync import send_glossary, send_translation
from storage import atomic_write_json, is_translated, load_chapters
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
    translated_dir: Path,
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
            if not is_translated(translated_dir / f"{int(chapter['id']):04d}.json")
        ]
    if next_count is not None:
        selected = selected[:next_count]
    return selected


def status_counts(settings: Settings) -> tuple[int, int, int, int]:
    chapters = load_chapters(settings.source_dir)
    translated = errors = 0
    for chapter in chapters:
        target = settings.translated_dir / f"{int(chapter['id']):04d}.json"
        if is_translated(target):
            translated += 1
        elif target.exists():
            errors += 1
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
    chapter: dict[str, Any], settings: Settings, glossary: Glossary, show_glossary: bool = False
) -> dict[str, Any]:
    started = time.monotonic()
    client = LLMClient(settings)
    matching_terms = glossary.matching(f"{chapter['title']}\n{chapter['text']}")
    prompt = build_translation_prompt(str(chapter["title"]), str(chapter["text"]), matching_terms)
    if show_glossary:
        print_terms(chapter["id"], "В запросе на перевод", matching_terms)
    generated = client.generate(prompt=prompt, system=TRANSLATION_PROMPT)
    translated_title, translation = parse_translation_response(generated.content)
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

    target = settings.translated_dir / f"{int(chapter['id']):04d}.json"
    atomic_write_json(target, result)

    try:
        send_translation(
            settings.reader_server_url,
            settings.reader_api_token,
            settings.reader_book_id,
            settings.reader_book_title,
            result,
            timeout=settings.reader_server_timeout,
            max_retries=0,
        )
        result["reader_sync_status"] = "synced"
        result["reader_synced_at"] = datetime.now(UTC).isoformat()
    except (ConnectionError, OSError, RuntimeError, ValueError) as error:
        result["reader_sync_status"] = "error"
        result["reader_sync_error"] = str(error)
        logger.warning(
            "Reader synchronization failed for chapter %s: %s",
            chapter["id"],
            error,
        )
    atomic_write_json(target, result)

    if settings.glossary_enabled and settings.glossary_auto_update:
        try:
            new_terms = client.extract_terms(str(chapter["text"]), translation, TERM_EXTRACTION_PROMPT)
            if show_glossary:
                print_terms(chapter["id"], "Получено от ИИ до фильтрации", new_terms)
            glossary.add_new(new_terms)
        except Exception as error:
            if show_glossary:
                console.print(f"Глава {chapter['id']} · Ошибка обновления глоссария: {type(error).__name__}")
            logger.warning("Term extraction failed for chapter %s: %s", chapter["id"], error, exc_info=True)
    elif show_glossary:
        console.print(f"Глава {chapter['id']} · Извлечение терминов отключено")
    if settings.glossary_enabled:
        try:
            send_glossary(
                settings.reader_server_url,
                settings.reader_api_token,
                settings.reader_book_id,
                settings.reader_book_title,
                glossary.terms,
                timeout=settings.reader_server_timeout,
            )
            result["reader_glossary_sync_status"] = "synced"
        except (ConnectionError, OSError, RuntimeError, ValueError) as error:
            result["reader_glossary_sync_status"] = "error"
            result["reader_glossary_sync_error"] = str(error)
            logger.warning("Reader glossary synchronization failed: %s", error)
        atomic_write_json(target, result)
    return result


def save_error(chapter: dict[str, Any], settings: Settings, error: Exception) -> None:
    target = settings.translated_dir / f"{int(chapter['id']):04d}.json"
    error_data = {
        **chapter,
        "status": "error",
        "error_type": type(error).__name__,
        "error": str(error),
        "failed_at": datetime.now(UTC).isoformat(),
        "translation_model": settings.llm_model,
    }
    if is_translated(target):
        target = target.with_suffix(".error.json")
    atomic_write_json(target, error_data)


def run_translation(chapters: list[dict[str, Any]], settings: Settings, show_glossary: bool = False) -> int:
    if not chapters:
        console.print("[green]Nothing to translate.[/green]")
        return 0
    glossary = Glossary(settings.glossary_path, settings.glossary_enabled)
    concurrency = settings.translation_concurrency
    if settings.glossary_enabled and settings.glossary_auto_update and concurrency > 1:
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
        if concurrency == 1:
            for index, chapter in enumerate(chapters):
                progress.update(task, description=f"Chapter {chapter['id']}: {chapter['title']}")
                try:
                    result = translate_one(chapter, settings, glossary, show_glossary)
                    durations.append(float(result["duration_seconds"]))
                    if result.get("reader_sync_status") == "error":
                        console.print(
                            f"[yellow]Chapter {chapter['id']} was saved locally but reader sync failed: "
                            f"{result['reader_sync_error']}[/yellow]"
                        )
                    if result.get("reader_glossary_sync_status") == "error":
                        console.print(
                            f"[yellow]Glossary was not synchronized: "
                            f"{result['reader_glossary_sync_error']}[/yellow]"
                        )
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
                if index < len(chapters) - 1 and settings.translation_request_delay:
                    time.sleep(settings.translation_request_delay)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                for offset in range(0, len(chapters), concurrency):
                    batch = chapters[offset : offset + concurrency]
                    futures: dict[Future[dict[str, Any]], dict[str, Any]] = {
                        executor.submit(translate_one, chapter, settings, glossary, show_glossary): chapter
                        for chapter in batch
                    }
                    for future in as_completed(futures):
                        chapter = futures[future]
                        progress.update(task, description=f"Completed chapter {chapter['id']}")
                        try:
                            result = future.result()
                            durations.append(float(result["duration_seconds"]))
                            if result.get("reader_sync_status") == "error":
                                console.print(
                                    f"[yellow]Chapter {chapter['id']} was saved locally but reader sync failed: "
                                    f"{result['reader_sync_error']}[/yellow]"
                                )
                            if result.get("reader_glossary_sync_status") == "error":
                                console.print(
                                    f"[yellow]Glossary was not synchronized: "
                                    f"{result['reader_glossary_sync_error']}[/yellow]"
                                )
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
                    if offset + concurrency < len(chapters) and settings.translation_request_delay:
                        time.sleep(settings.translation_request_delay)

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
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        settings = load_settings(require_llm=not args.status, model=args.model)
        configure_logging(settings.log_path)
        if args.status:
            show_status(settings)
            return 0
        chapters = load_chapters(settings.source_dir)
        selected = select_chapters(
            chapters, settings.translated_dir, chapter_id=args.chapter, from_id=args.from_id,
            to_id=args.to_id, next_count=args.next_count, all_chapters=args.all, force=args.force,
        )
        total, translated, remaining, errors = status_counts(settings)
        console.print(
            f"Total: {total}; translated: {translated}; remaining: {remaining}; "
            f"errors: {errors}; selected: {len(selected)}; model: {settings.llm_model}"
        )
        return run_translation(selected, settings, args.show_glossary)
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
