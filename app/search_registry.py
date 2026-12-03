from psycopg.types.json import Jsonb


def enqueue_active_catalog(db):
    db.execute("""INSERT INTO api.search_index_job (catalog_job_id, locale, catalog_table_name)
                  SELECT job_id, locale, catalog_table_name FROM api.value_catalog
                  ON CONFLICT (catalog_job_id) DO NOTHING""")


def get_search_bundle(db, locale="ru"):
    return db.execute(
        """SELECT j.catalog_job_id, j.catalog_table_name, j.text_collection, j.image_collection,
                  j.book_collection, j.summary, s.previous_job_id, s.activated_at
           FROM api.search_index_state AS s
           JOIN api.search_index_job AS j ON j.catalog_job_id = s.active_job_id
           WHERE s.locale = %s""", (locale,),
    ).fetchone()


def publish_search_bundle(db, job, summary):
    job_id = job["catalog_job_id"]
    with db.transaction():
        current = db.execute("SELECT job_id FROM api.value_catalog WHERE locale = %s FOR UPDATE",
                             (job["locale"],)).fetchone()
        if current is None or current["job_id"] != job_id:
            db.execute("""UPDATE api.search_index_job SET status = 'superseded', finished_at = now(),
                          phase = NULL WHERE catalog_job_id = %s""", (job_id,))
            return False
        db.execute(
            """INSERT INTO api.search_index_state (locale, active_job_id) VALUES (%s, %s)
               ON CONFLICT (locale) DO UPDATE SET previous_job_id = api.search_index_state.active_job_id,
                   active_job_id = EXCLUDED.active_job_id, activated_at = now()
               WHERE api.search_index_state.active_job_id <> EXCLUDED.active_job_id""",
            (job["locale"], job_id),
        )
        db.execute("""UPDATE api.search_index_job SET status = 'succeeded', phase = NULL, summary = %s,
                      finished_at = now() WHERE catalog_job_id = %s""", (Jsonb(summary), job_id))
    return True
