import psycopg
from psycopg.rows import dict_row


def connect(settings):
    return psycopg.connect(settings.database_url, row_factory=dict_row)


def load_chapters(settings):
    with connect(settings) as db:
        rows = db.execute("""
            SELECT c.book_id, c.chapter_id AS id, c.title, c.source_path AS source,
                   c.source_text AS text, t.translation, t.translated_title,
                   EXISTS (SELECT 1 FROM translation_errors e
                           WHERE e.book_id=c.book_id AND e.chapter_id=c.chapter_id) AS error,
                   b.source_epub, b.fingerprint
            FROM books b JOIN chapters c ON c.book_id=b.id
            LEFT JOIN translations t ON t.book_id=c.book_id AND t.chapter_id=c.chapter_id AND t.published
            WHERE b.slug=%s ORDER BY c.chapter_id
        """, (settings.reader_book_id,)).fetchall()
    if not rows:
        raise ValueError(f"No chapters for {settings.reader_book_id}")
    return rows


def publish(settings, result):
    key = (result["book_id"], result["id"])
    usage = result.get("usage") or {}
    with connect(settings) as db:
        original = db.execute("""
            SELECT source_text, title, source_path FROM chapters
            WHERE book_id=%s AND chapter_id=%s FOR UPDATE
        """, key).fetchone()
        if not original or tuple(original.values()) != (result["text"], result["title"], result["source"]):
            raise ValueError("Chapter changed during translation")
        db.execute("""
            UPDATE translations SET published=false WHERE book_id=%s AND chapter_id=%s AND published
        """, key)
        db.execute("""
            INSERT INTO translations (book_id, chapter_id, translated_title, translation, published,
                translation_model, translated_at, warnings, duration_seconds, retry_count,
                prompt_tokens, completion_tokens, total_tokens)
            VALUES (%s,%s,%s,%s,true,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (*key, result["translated_title"], result["translation"], result["translation_model"],
              result["translated_at"], result["warnings"], result["duration_seconds"], result["retry_count"],
              usage.get("prompt_tokens"), usage.get("completion_tokens"), usage.get("total_tokens")))
