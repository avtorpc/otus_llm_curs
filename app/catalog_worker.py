import json
import logging
import os
import time
from dataclasses import astuple, fields
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from catalog_parser import CatalogNode, CatalogParser
from search_registry import enqueue_active_catalog


log = logging.getLogger(__name__)
WORKER_LOCK = 65042638
LABELS = {"r": "Разделы", "p": "Торговые предложения", "t": "Товары"}


def append_event(connection, job_id, message):
    connection.execute(
        """UPDATE api.catalog_import_job
           SET events = events || jsonb_build_array(jsonb_build_object('time', clock_timestamp(), 'message', %s::text))
           WHERE id = %s""",
        (message, job_id),
    )


def import_catalog(connection, progress, job):
    job_id = job["id"]
    stamp = job["started_at"].strftime("%Y%m%d_%H%M%S")
    table_name = f"catalog_structure_{stamp}_{job_id}_ru"
    table = sql.Identifier("api", table_name)
    full_name = f"api.{table_name}"
    parser = CatalogParser(Path(os.environ.get("DATA_DIR", "/data/ru")))

    with connection.transaction():
        connection.execute(sql.SQL("CREATE TABLE {} (LIKE api.catalog_template INCLUDING ALL)").format(table))
        append_event(progress, job_id, f"Создана таблица {full_name}")

        groups = {}
        for kind in ("r", "p", "t"):
            groups[kind] = parser.read_tree(kind)
            append_event(progress, job_id, f"{LABELS[kind]}: разобрано {len(groups[kind])}")
        item_counts, unlinked_items = parser.validate_tree(groups)

        columns = sql.SQL(", ").join(sql.Identifier(field.name) for field in fields(CatalogNode))
        with connection.cursor() as cursor:
            with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(table, columns)) as copy:
                for group in groups.values():
                    for node in group:
                        copy.write_row(astuple(node))
        append_event(progress, job_id, "Дерево каталога и технические данные записаны")

        update_image = sql.SQL("UPDATE {} SET img_url = %s WHERE razdel_id = %s").format(table)
        with connection.cursor() as cursor:
            cursor.executemany(update_image, [(json.dumps([parser.section_image(node)], ensure_ascii=False),
                                              node.razdel_id) for node in groups["r"]])
            bindings = {}
            for kind in ("p", "t"):
                result = parser.bind_images(kind, {node.razdel_id for node in groups[kind]})
                bindings[kind] = result
                cursor.executemany(update_image, [(json.dumps(names, ensure_ascii=False), node_id)
                                                  for node_id, names in result.images.items()])
                append_event(progress, job_id, f"{LABELS[kind]}: не найдено изображений — {result.missing}, "
                             f"заглушек — {result.with_placeholder}, неизвестных кодов — {result.unknown_targets}")

        summary = {
            "active_table": full_name,
            "sections": len(groups["r"]),
            "offers": len(groups["p"]),
            "items": len(groups["t"]),
            "items_linked": sum(item_counts.values()),
            "items_unlinked": unlinked_items,
            "offer_images_missing": bindings["p"].missing,
            "item_images_missing": bindings["t"].missing,
            "offers_with_placeholder": bindings["p"].with_placeholder,
            "items_with_placeholder": bindings["t"].with_placeholder,
            "items_per_offer": [{"id": node.razdel_id, "name": node.razdel_name,
                                 "items": item_counts[node.razdel_id]} for node in groups["p"]],
        }
        connection.execute(
            """INSERT INTO api.value_catalog (locale, catalog_table_name, job_id)
               VALUES (%s, %s, %s)
               ON CONFLICT (locale) DO UPDATE SET catalog_table_name = EXCLUDED.catalog_table_name,
                   job_id = EXCLUDED.job_id, activated_at = clock_timestamp()""",
            (job["locale"], full_name, job_id),
        )
        append_event(connection, job_id, f"Рабочая таблица: {full_name}")
        connection.execute(
            """UPDATE api.catalog_import_job SET status = 'succeeded', finished_at = clock_timestamp(),
               summary = %s WHERE id = %s""", (Jsonb(summary), job_id),
        )
        enqueue_active_catalog(connection)


def run_worker(connection, progress):
    while not connection.execute("SELECT pg_try_advisory_lock(%s) AS locked", (WORKER_LOCK,)).fetchone()["locked"]:
        time.sleep(2)
    with connection.transaction():
        connection.execute(Path(__file__).with_name("catalog.sql").read_text(encoding="utf-8"))
        enqueue_active_catalog(connection)
        connection.execute(
            """UPDATE api.catalog_import_job SET status = 'queued', started_at = NULL,
               events = events || jsonb_build_array(jsonb_build_object('time', clock_timestamp(),
               'message', 'Импорт перезапущен после остановки фонового процесса')) WHERE status = 'running'"""
        )
    while True:
        job = connection.execute(
            """UPDATE api.catalog_import_job SET status = 'running',
                  started_at = clock_timestamp()
               WHERE id = (SELECT id FROM api.catalog_import_job WHERE status = 'queued' ORDER BY id LIMIT 1)
               RETURNING id, locale, started_at AT TIME ZONE 'UTC' AS started_at"""
        ).fetchone()
        if not job:
            time.sleep(1)
            continue
        try:
            import_catalog(connection, progress, job)
        except Exception as error:
            log.exception("Catalog import %s failed", job["id"])
            message = str(error) if isinstance(error, (ValueError, OSError, UnicodeError)) else "Сбой импорта. Подробности в журнале worker."
            with connection.transaction():
                append_event(connection, job["id"], message)
                connection.execute(
                    """UPDATE api.catalog_import_job SET status = 'failed', finished_at = clock_timestamp(),
                       error = %s WHERE id = %s""", (message, job["id"]),
                )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with psycopg.connect(autocommit=True, row_factory=dict_row) as db, psycopg.connect(autocommit=True) as events:
        run_worker(db, events)
