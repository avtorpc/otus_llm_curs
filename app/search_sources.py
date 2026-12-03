import hashlib
import io
import json
from collections import defaultdict
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pdfplumber
from psycopg import sql


IGNORED_IMAGE = "default.png"
BOOK_FORMAT_VERSION = "pdfplumber-text-tables-v1"
CATALOG_FIELDS = {
    "title": "Название",
    "type_of_product": "Тип изделия",
    "collection": "Коллекция",
    "type_of_wood": "Древесина",
    "construction": "Конструкция",
    "design": "Дизайн",
    "selection": "Селекция",
    "width_metric": "Ширина",
    "length_metric": "Длина",
    "type_of_serface": "Поверхность",
    "type_of_coating": "Покрытие",
    "picture": "Рисунок",
    "color": "Цвет",
    "description": "Описание",
    "keywords": "Ключевые слова",
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def point_id(kind, identifier):
    return str(uuid5(NAMESPACE_URL, f"otus-flooring/{kind}/{identifier}"))


def catalog_rows(db, table_name):
    schema, _, name = table_name.partition(".")
    if schema != "api" or not name.startswith("catalog_structure_") or "." in name:
        raise ValueError("Некорректное имя таблицы каталога")
    query = sql.SQL("""SELECT to_jsonb(c) AS node FROM {} AS c
                       WHERE active IS TRUE AND type IN ('p', 't') ORDER BY razdel_id""")
    return [result["node"] for result in db.execute(query.format(sql.Identifier(schema, name)))]


def catalog_points(rows):
    names = {row["razdel_id"]: row["razdel_name"] for row in rows if row["type"] == "p"}
    for row in rows:
        razdel_id = row["razdel_id"]
        parent = row.get("razdel_parent")
        art = row.get("art")
        parts = [row["razdel_name"]]
        if art:
            parts.append(f"Артикул: {art}")
        if parent in names:
            parts.append(f"Предложение: {names[parent]}")
        parts.extend(f"{label}: {row[field]}" for field, label in CATALOG_FIELDS.items() if row.get(field))
        text = " ".join(". ".join(parts).split())
        # A short offer name keeps the product family visible to dense search.
        embedding_input = " ".join(row["razdel_name"].split()) if row["type"] == "p" else text
        yield {"id": point_id("catalog", razdel_id), "input": embedding_input, "hash": sha256(embedding_input.encode()),
               "payload": {"razdel_id": razdel_id, "type": row["type"], "razdel_parent": parent,
                           "art": art, "name": row["razdel_name"], "text": text}}


def image_points(rows, directory):
    if not directory.is_dir():
        raise ValueError("Папка изображений prod недоступна")
    links = defaultdict(set)
    for row in rows:
        values = row.get("img_url")
        if isinstance(values, str):
            values = json.loads(values)
        if values is not None and (not isinstance(values, list) or not all(isinstance(name, str) for name in values)):
            raise ValueError(f"Некорректный список изображений для {row['razdel_id']}")
        for name in values or []:
            if name and name != IGNORED_IMAGE:
                links[name].add(row["razdel_id"])

    unique = {}
    missing = []
    for name in sorted(links):
        path = (directory / name).resolve()
        if Path(name).name != name or path.parent != directory or not path.is_file():
            missing.append(name)
            continue
        digest = sha256(path.read_bytes())
        entry = unique.setdefault(digest, {"input": path, "names": [], "links": set()})
        entry["names"].append(name)
        entry["links"].update(links[name])
    points = [{"id": point_id("image", digest), "input": item["input"], "hash": digest,
               "payload": {"image_names": item["names"], "razdel_ids": sorted(item["links"]), "sha256": digest}}
              for digest, item in unique.items()]
    return points, len(links), missing


def text_chunks(text, limit=320, overlap=6):
    words = text.split()
    start = 0
    while start < len(words):
        stop, length = start, 0
        while stop < len(words) and (stop == start or length + len(words[stop]) <= limit):
            length += len(words[stop]) + 1
            stop += 1
        yield " ".join(words[start:stop])
        if stop == len(words):
            break
        start = max(start + 1, stop - overlap) if stop - start > overlap else stop


def table_rows(table):
    rows = [[" ".join((cell or "").split()) for cell in row] for row in table.extract()]
    rows = [row for row in rows if any(row)]
    if len(rows) < 2 or max(sum(bool(cell) for cell in row) for row in rows) < 2:
        return []
    header = rows[0]
    return [" | ".join(f"{header[i]}: {cell}" if header[i] else cell
                       for i, cell in enumerate(row) if cell)
            for row in rows[1:]]


def book_points(data, filename, version):
    points = []
    table_count = 0
    with pdfplumber.open(io.BytesIO(data)) as book:
        for page in book.pages:
            tables = [(table.bbox, rows) for table in page.find_tables() if (rows := table_rows(table))]
            table_count += len(tables)

            def outside_tables(obj):
                if obj.get("object_type") != "char":
                    return True
                x = (obj["x0"] + obj["x1"]) / 2
                y = (obj["top"] + obj["bottom"]) / 2
                return not any(x0 <= x <= x1 and y0 <= y <= y1 for (x0, y0, x1, y1), _ in tables)

            text = page.filter(outside_tables).extract_text() or ""
            heading = next((line.strip()[:120] for line in text.splitlines() if sum(c.isalpha() for c in line) >= 5),
                           Path(filename).stem)
            pieces = [("text", chunk) for chunk in text_chunks(text) if any(c.isalpha() for c in chunk)]
            pieces.extend(("table", chunk) for _, rows in tables for row in rows for chunk in text_chunks(row))
            for index, (kind, chunk) in enumerate(pieces):
                source = f"{version}/{page.page_number}/{index}"
                points.append({"id": point_id("book", source), "input": chunk, "hash": sha256(chunk.encode()),
                               "payload": {"document_id": "tech_book", "version": version, "filename": filename,
                                           "page": page.page_number, "title": heading, "scope": "general",
                                           "kind": kind, "text": chunk}})
            page.close()
        return points, len(book.pages), table_count
