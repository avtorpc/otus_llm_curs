import logging
import os
import re
import time
from importlib.metadata import version
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from search_registry import publish_search_bundle
from search_sources import BOOK_FORMAT_VERSION, book_points, catalog_points, catalog_rows, image_points, sha256
from search_vectors import BATCH_SIZE, IMAGE_DIM, IMAGE_MODEL, TEXT_DIM, TEXT_MODEL, Embeddings, Qdrant


log = logging.getLogger(__name__)
WORKER_LOCK = 65042639
COLLECTION_FIELDS = ("text_collection", "image_collection", "book_collection")
MANAGED_COLLECTION = re.compile(r"otus_(?:catalog_(?:text|images)_[a-z]{2}_\d+|tech_book_[a-z]{2}_[0-9a-f]{24})")


def progress(db, job_id, phase, processed=None, total=None):
    db.execute("""UPDATE api.search_index_job SET phase = %s, processed = %s, total = %s
                  WHERE catalog_job_id = %s""", (phase, processed, total, job_id))


def retained_collections(db):
    rows = db.execute("""SELECT j.text_collection, j.image_collection, j.book_collection
                        FROM api.search_index_job AS j JOIN api.search_index_state AS s
                        ON j.catalog_job_id IN (s.active_job_id, s.previous_job_id)""")
    return {row[field] for row in rows for field in COLLECTION_FIELDS if row[field]}


def cleanup_collections(db, qdrant):
    protected = retained_collections(db)
    rows = db.execute("""SELECT text_collection, image_collection, book_collection
                        FROM api.search_index_job WHERE status IN ('failed', 'superseded', 'succeeded')""")
    tracked = {row[field] for row in rows for field in COLLECTION_FIELDS if row[field]}
    existing = {entry["name"] for entry in qdrant.request("GET", "/collections")["collections"]}
    for name in sorted(tracked.intersection(existing) - protected):
        if MANAGED_COLLECTION.fullmatch(name):
            qdrant.delete(name)
            log.info("Removed old search collection %s", name)


def upload_collection(db, qdrant, embeddings, job_id, name, points, kind, phase, keywords, protected):
    dimension = IMAGE_DIM if kind == "image" else TEXT_DIM
    if name in protected:
        raise ValueError(f"Попытка перезаписать действующую коллекцию {name}")
    progress(db, job_id, phase, 0, len(points))
    if qdrant.collection(name):
        qdrant.delete(name)
    qdrant.create(name, dimension, keywords)
    sample = None
    reused = 0
    model_name = IMAGE_MODEL if kind == "image" else TEXT_MODEL
    for offset in range(0, len(points), BATCH_SIZE):
        batch = points[offset:offset + BATCH_SIZE]
        vectors, cache_hits = embeddings.vectors(batch, kind)
        reused += cache_hits
        if sample is None:
            sample = vectors[0]
        qdrant.upsert(name, [{"id": p["id"], "vector": vector,
                              "payload": {**p["payload"], "embedding_model": model_name}}
                             for p, vector in zip(batch, vectors, strict=True)])
        progress(db, job_id, phase, offset + len(batch), len(points))
    qdrant.validate(name, len(points), dimension, sample)
    return reused


def build_index(db, qdrant, embeddings, job):
    job_id = job["catalog_job_id"]
    locale = job["locale"]
    if not re.fullmatch(r"[a-z]{2}", locale):
        raise ValueError("Локаль каталога должна состоять из двух строчных латинских букв")
    root = Path(os.environ.get("DATA_DIR", "/data/ru"))
    book_dir = (root / "tech_book").resolve()
    filename = os.environ.get("TECH_BOOK_FILENAME", "FINEX_Product_Book_V03.pdf")
    book = (book_dir / filename).resolve()
    if Path(filename).name != filename or book.parent != book_dir or book.suffix.lower() != ".pdf":
        raise ValueError("TECH_BOOK_FILENAME должен указывать на PDF в папке tech_book")
    progress(db, job_id, "sources")
    book_pdf = book.read_bytes()
    book_hash = sha256(book_pdf)
    book_signature = sha256(f"{book_hash}|{filename}|{BOOK_FORMAT_VERSION}|{version('pdfplumber')}|"
                            f"{TEXT_MODEL}|{embeddings.model_version}".encode())
    text_name = f"otus_catalog_text_{locale}_{job_id}"
    image_name = f"otus_catalog_images_{locale}_{job_id}"
    book_name = f"otus_tech_book_{locale}_{book_signature[:24]}"
    db.execute("""UPDATE api.search_index_job SET text_collection = %s, image_collection = %s,
                  book_collection = %s WHERE catalog_job_id = %s""", (text_name, image_name, book_name, job_id))
    rows = catalog_rows(db, job["catalog_table_name"])
    if not rows:
        raise ValueError("В каталоге нет активных предложений и товаров")
    entries = list(catalog_points(rows))
    photos, files, missing = image_points(rows, (root / "prod").resolve())
    if files and not photos:
        raise ValueError("Привязанные фотографии каталога недоступны на диске")

    protected = retained_collections(db)
    earlier_book = db.execute("""SELECT summary FROM api.search_index_job WHERE book_collection = %s
                                 AND status = 'succeeded' ORDER BY finished_at DESC LIMIT 1""",
                              (book_name,)).fetchone()
    book_reused = earlier_book is not None and qdrant.collection(book_name) is not None
    if book_reused:
        book_stats = earlier_book["summary"]
        qdrant.validate(book_name, book_stats["book_chunks"], TEXT_DIM, None)
        book_chunks, book_pages, book_tables = (book_stats[key] for key in ("book_chunks", "book_pages", "book_tables"))
        book_cache_hits = 0
    else:
        progress(db, job_id, "parse_book")
        chunks, book_pages, book_tables = book_points(book_pdf, filename, book_hash)
        if not chunks:
            raise ValueError("Из технической книги не удалось извлечь текст")
        book_chunks = len(chunks)
        book_cache_hits = upload_collection(db, qdrant, embeddings, job_id, book_name, chunks,
                                           "text", "book", ("document_id", "scope"), protected)

    text_hits = upload_collection(db, qdrant, embeddings, job_id, text_name, entries,
                                  "text", "catalog", ("razdel_id", "type", "art"), protected)
    image_hits = upload_collection(db, qdrant, embeddings, job_id, image_name, photos,
                                   "image", "images", ("razdel_ids",), protected)
    summary = {"catalog_points": len(entries), "image_points": len(photos), "image_files": files,
               "images_missing": len(missing), "missing_image_names": missing, "book_chunks": book_chunks,
               "book_pages": book_pages, "book_tables": book_tables, "book_reused": book_reused,
               "book_sha256": book_hash, "embedding_cache_hits": text_hits + image_hits + book_cache_hits,
               "text_model": TEXT_MODEL, "image_model": IMAGE_MODEL}
    progress(db, job_id, "publish")
    return publish_search_bundle(db, job, summary)


def run_worker(db):
    while not db.execute("SELECT pg_try_advisory_lock(%s) AS locked", (WORKER_LOCK,)).fetchone()["locked"]:
        time.sleep(2)
    while not db.execute("SELECT to_regclass('api.search_index_job') IS NOT NULL AS ready").fetchone()["ready"]:
        time.sleep(2)
    db.execute("""UPDATE api.search_index_job SET status = 'queued', phase = NULL WHERE status = 'running'""")
    qdrant = Qdrant()
    embeddings = Embeddings()

    while True:
        db.execute("""UPDATE api.search_index_job AS j SET status = 'superseded', finished_at = now()
                      FROM api.value_catalog AS c WHERE j.status = 'queued' AND c.locale = j.locale
                      AND c.job_id <> j.catalog_job_id""")
        job = db.execute("""UPDATE api.search_index_job SET status = 'running', started_at = now(), error = NULL
                            WHERE catalog_job_id = (SELECT catalog_job_id FROM api.search_index_job
                            WHERE status = 'queued' ORDER BY catalog_job_id LIMIT 1) RETURNING *""").fetchone()
        if job is None:
            time.sleep(2)
            continue
        job_id = job["catalog_job_id"]
        try:
            published = build_index(db, qdrant, embeddings, job)
        except Exception as error:
            log.exception("Search indexing for catalog %s failed", job_id)
            message = str(error) if isinstance(error, (OSError, ValueError)) else "Сбой индексации. Подробности в журнале indexer."
            db.execute("""UPDATE api.search_index_job SET status = 'failed', error = %s, finished_at = now()
                          WHERE catalog_job_id = %s""", (message, job_id))
            continue
        log.info("Search indexing for catalog %s finished (%s)", job_id, "published" if published else "superseded")
        try:
            cleanup_collections(db, qdrant)
        except Exception:
            log.exception("Could not clean up old search collections")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with psycopg.connect(autocommit=True, row_factory=dict_row) as connection:
        run_worker(connection)
