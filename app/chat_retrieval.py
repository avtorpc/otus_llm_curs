import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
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
SEARCH_STRATEGIES = ("cascade", "parallel")
CATALOG_LIMIT = 7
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


def rank_catalog(photo_matches, text_matches, references, *, prefer_text_on_ties=False):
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
    if prefer_text_on_ties:
        # A single photo can give several positions the same rank.
        text_ids = {rid for group in text_matches for rid in group}
        return sorted(scores, key=lambda rid: (scores[rid], rid in text_ids), reverse=True)
    return sorted(scores, key=scores.get, reverse=True)


def catalog_sources(db, table_name, ranked_ids, match_types=None):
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
        source = {"id": f"catalog_{len(sources) + 1}", "kind": "catalog", "title": row["razdel_name"],
                  "razdel_id": razdel_id, "art": row.get("art"), "facts": facts}
        if match_types is not None:
            source["matched_by"] = [kind for kind, ids in match_types.items() if razdel_id in ids]
        sources.append(source)
        if len(sources) == CATALOG_LIMIT:
            break
    return sources


def visual_matches(qdrant, collection, image_path):
    photos = query_points(qdrant, collection, image_embedding(image_path), 8)
    return [point["payload"]["razdel_ids"] for point in photos]


def catalog_matches(qdrant, collection, vector, photo_matches=()):
    photo_ids = list(dict.fromkeys(code for ids in photo_matches for code in ids))
    filter_ = {"must": [{"key": "razdel_id", "match": {"any": photo_ids}}]} if photo_ids else None
    hits = query_points(qdrant, collection, vector, 12, filter_)
    return [[point["payload"]["razdel_id"]] for point in hits]


def catalog_candidates(qdrant, bundle, decision, image_path, photo_only, references, strategy):
    search_text = bool(decision.query) and not photo_only
    search_catalog = search_text and "catalog" in decision.targets
    if strategy == "parallel" and image_path and search_catalog:
        with ThreadPoolExecutor(max_workers=1) as pool:
            photo_future = pool.submit(visual_matches, qdrant, bundle["image_collection"], image_path)
            vector = embedding("text", decision.query)
            global_matches = catalog_matches(qdrant, bundle["text_collection"], vector)
            photos = photo_future.result()

        visual_ids = {rid for group in photos for rid in group}
        global_ids = {rid for group in global_matches for rid in group}
        match_types = {"image": visual_ids, "catalog_text": global_ids, "history": set(references)}
        ranked = rank_catalog(photos, global_matches, references, prefer_text_on_ties=True)
        return ranked, vector, match_types

    photos = visual_matches(qdrant, bundle["image_collection"], image_path) if image_path else []
    vector = embedding("text", decision.query) if search_text else None
    text = catalog_matches(qdrant, bundle["text_collection"], vector, photos) if search_catalog else []
    return rank_catalog(photos, text, references), vector, None


def retrieve(db, decision, image_path, photo_only, references, strategy="cascade"):
    bundle = get_search_bundle(db)
    if not bundle:
        raise ChatProcessingError("Поисковый комплект Qdrant ещё не готов.")
    try:
        qdrant = Qdrant()
        ranked, vector, match_types = catalog_candidates(qdrant, bundle, decision, image_path, photo_only, references, strategy)
        sources = catalog_sources(db, bundle["catalog_table_name"], ranked, match_types)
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
