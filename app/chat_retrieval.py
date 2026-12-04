import os
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from threading import Lock

from fastembed import ImageEmbedding, TextEmbedding
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from psycopg import sql

from chat_reasoning import ChatProcessingError
from search_registry import get_search_bundle
from search_vectors import IMAGE_MODEL, TEXT_MODEL, Qdrant


register_heif_opener()
embedding_lock = Lock()
CATALOG_FIELDS = ("razdel_id", "razdel_name", "razdel_parent", "type", "art", "price", "type_of_product",
                  "collection", "type_of_wood", "construction", "design", "selection", "width_metric",
                  "length_metric", "type_of_serface", "type_of_coating", "picture", "color", "description")


@lru_cache(maxsize=2)
def encoder(kind):
    cache = str(Path(os.environ.get("EMBEDDING_CACHE_DIR", "/model-cache")) / "models")
    if kind == "text":
        return TextEmbedding(TEXT_MODEL, cache_dir=cache, threads=2)
    return ImageEmbedding(IMAGE_MODEL, cache_dir=cache, threads=2)


def embedding(kind, value):
    with embedding_lock:
        return next(encoder(kind).embed([value], batch_size=1)).tolist()


def image_embedding(path):
    try:
        with Image.open(path) as image:
            rgb = ImageOps.exif_transpose(image).convert("RGB")
    except (OSError, Image.DecompressionBombError) as error:
        raise ChatProcessingError("Не удалось прочитать изображение. Попробуйте загрузить JPG или PNG.", 422) from error
    return embedding("image", rgb)


def query_points(qdrant, name, vector, limit, filter_=None):
    query = {"query": vector, "limit": limit, "with_payload": True}
    if filter_:
        query["filter"] = filter_
    return qdrant.request("POST", f"/collections/{name}/points/query", query)["points"]


def rank_catalog(photo_matches, text_matches, references):
    scores = defaultdict(float)
    for groups in (photo_matches, text_matches):
        visited = set()
        for rank, ids in enumerate(groups, start=1):
            for razdel_id in ids:
                if razdel_id and razdel_id not in visited:
                    visited.add(razdel_id)
                    scores[razdel_id] += 1 / (60 + rank)
    for razdel_id in references:
        scores[razdel_id] += 1
    return sorted(scores, key=scores.get, reverse=True)


def catalog_sources(db, table_name, ranked_ids):
    if not ranked_ids:
        return []
    schema, _, name = table_name.partition(".")
    if schema != "api" or not name.startswith("catalog_structure_") or "." in name:
        raise ChatProcessingError("Версия каталога для поиска недоступна.")
    query = sql.SQL("""SELECT to_jsonb(c) AS node FROM {} AS c
                       WHERE active IS TRUE AND type IN ('p', 't') AND razdel_id = ANY(%s)""")
    rows = db.execute(query.format(sql.Identifier(schema, name)), (ranked_ids[:25],)).fetchall()
    by_id = {row["node"]["razdel_id"]: row["node"] for row in rows}
    sources = []
    for razdel_id in ranked_ids:
        if razdel_id not in by_id:
            continue
        row = by_id[razdel_id]
        facts = {key: row[key] for key in CATALOG_FIELDS if row.get(key) is not None}
        if facts.get("description"):
            facts["description"] = facts["description"][:600]
        sources.append({"id": f"catalog_{len(sources) + 1}", "kind": "catalog", "title": row["razdel_name"],
                        "razdel_id": razdel_id, "art": row.get("art"), "facts": facts})
        if len(sources) == 7:
            break
    return sources


def retrieve(db, decision, image_path, photo_only, references):
    bundle = get_search_bundle(db)
    if not bundle:
        raise ChatProcessingError("Поисковый комплект Qdrant ещё не готов.")
    try:
        qdrant = Qdrant()
        photo_matches, text_matches = [], []
        if image_path:
            photos = query_points(qdrant, bundle["image_collection"], image_embedding(image_path), 8)
            photo_matches = [point["payload"]["razdel_ids"] for point in photos]
        vector = embedding("text", decision.query) if decision.query and not photo_only else None
        if vector is not None and "catalog" in decision.targets:
            photo_ids = list(dict.fromkeys(code for ids in photo_matches for code in ids))
            filter_ = {"must": [{"key": "razdel_id", "match": {"any": photo_ids}}]} if photo_ids else None
            hits = query_points(qdrant, bundle["text_collection"], vector, 12, filter_)
            text_matches = [[point["payload"]["razdel_id"]] for point in hits]

        ranked = rank_catalog(photo_matches, text_matches, references)
        sources = catalog_sources(db, bundle["catalog_table_name"], ranked)
        if vector is not None and "book" in decision.targets:
            fragments = query_points(qdrant, bundle["book_collection"], vector, 6)
            for number, result in enumerate(fragments, 1):
                payload = result["payload"]
                sources.append({"id": f"book_{number}", "kind": "book", "title": payload["title"],
                                "filename": payload["filename"], "page": payload["page"],
                                "scope": payload.get("scope", "general"), "text": payload["text"]})
    except (OSError, ValueError, KeyError) as error:
        raise ChatProcessingError("Не удалось выполнить поиск по каталогу. Попробуйте ещё раз.", 502) from error
    return bundle["catalog_job_id"], sources
