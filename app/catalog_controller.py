import json
import os
from collections import defaultdict
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import quote, urlencode

import psycopg
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from psycopg import sql
from psycopg.rows import dict_row


router = APIRouter(prefix="/catalog", tags=["catalog"])
web = Path(__file__).with_name("web")
page = Template((web / "catalog.html").read_text(encoding="utf-8"))
chat_panel = (web / "chat.html").read_text(encoding="utf-8")
gallery_page = Template((web / "gallery.html").read_text(encoding="utf-8"))
image_dir = Path(os.environ.get("CATALOG_IMAGE_DIR", "/data/ru/prod")).resolve()
image_types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
               ".gif": "image/gif", ".avif": "image/avif"}
REQUIRED_FIELDS = ("razdel_id", "razdel_name", "razdel_parent", "type", "active")
OPTIONAL_ATTRIBUTES = {"url_name": "data-url-name", "real_tovar": "data-real-tovar"}
CATALOG_FIELDS = (*REQUIRED_FIELDS, *OPTIONAL_ATTRIBUTES)
CHILD_TYPES = {None: ("r",), "r": ("r", "p"), "p": ("t",)}


class CatalogSchemaError(Exception):
    pass


def active_catalog(db, fields, required_fields, locale):
    active = db.execute(
        """SELECT catalog_table_name, ARRAY(
               SELECT attname::text
               FROM pg_catalog.pg_attribute
               WHERE attrelid = pg_catalog.to_regclass(catalog_table_name)
                 AND attnum > 0 AND NOT attisdropped AND attname::text = ANY(%s)
           ) AS available_fields
           FROM api.value_catalog WHERE locale = %s""",
        (list(fields), locale),
    ).fetchone()
    if active is None:
        return None

    available = set(active["available_fields"])
    missing = [field for field in required_fields if field not in available]
    if missing:
        raise CatalogSchemaError(f"В активном каталоге отсутствуют поля: {', '.join(missing)}.")

    schema, _, name = active["catalog_table_name"].partition(".")
    if schema != "api" or not name.startswith("catalog_structure_") or "." in name:
        raise CatalogSchemaError("В реестре указано некорректное имя таблицы каталога.")

    selection = sql.SQL(", ").join(sql.Identifier(field) for field in fields if field in available)
    return sql.Identifier(schema, name), selection


def load_catalog_rows(db, locale: str = "ru"):
    catalog = active_catalog(db, CATALOG_FIELDS, REQUIRED_FIELDS, locale)
    if catalog is None:
        return []
    table, selected = catalog
    query = sql.SQL("""SELECT {} FROM {}
                       WHERE active IS TRUE AND type IN ('r', 'p', 't')
                       ORDER BY razdel_id""").format(selected, table)
    return db.execute(query).fetchall()


def render_tree(rows) -> str:
    children = defaultdict(list)
    for row in rows:
        children[row["razdel_parent"]].append(row)

    def render_level(parent_id, parent_type, level):
        entries = []
        for node in children[parent_id]:
            kind = node["type"]
            if kind not in CHILD_TYPES[parent_type]:
                continue
            optional = "".join(
                f' {attribute}="{escape(str(value).lower() if isinstance(value, bool) else str(value))}"'
                for field, attribute in OPTIONAL_ATTRIBUTES.items()
                if (value := node.get(field)) is not None
            )
            item_id = escape(node["razdel_id"])
            name = escape(node["razdel_name"])
            if kind == "t":
                body = f'<span>{name}</span> <code>{item_id}</code>'
            else:
                branch = render_level(node["razdel_id"], kind, level + 1)
                body = f"<details><summary>{name}</summary>{branch}</details>" if branch else f"<span>{name}</span>"
            gallery_url = escape("/catalog/gallery?" + urlencode({"node": node["razdel_id"]}))
            gallery_link = (f'<a class="gallery-link" href="{gallery_url}" aria-haspopup="dialog" '
                            f'aria-label="Открыть галерею: {name}" title="Открыть галерею">'
                            '<span class="image-icon" aria-hidden="true"></span></a>')
            entries.append(f'<li id="razdel_{item_id}" data-type="{kind}" data-id="{item_id}"{optional}>'
                           f'{body}{gallery_link}</li>')
        if not entries:
            return ""
        return f'<ul class="level-{level}">{"".join(entries)}</ul>'

    return render_level(None, None, 1)


@router.get("/", response_class=HTMLResponse)
def catalog_tree():
    status_code = 200
    try:
        with psycopg.connect(connect_timeout=3, row_factory=dict_row) as db:
            rows = load_catalog_rows(db)
        content = render_tree(rows) or '<p class="catalog-message">Каталог ещё пуст.</p>'
    except CatalogSchemaError as error:
        content = f'<p class="catalog-message" role="status">{escape(str(error))}</p>'
        status_code = 503
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn, psycopg.OperationalError):
        content = '<p class="catalog-message" role="status">Каталог временно недоступен. Обновите страницу позже.</p>'
        status_code = 503
    return HTMLResponse(page.substitute(tree=content, chat_panel=chat_panel), status_code=status_code,
                        headers={"Cache-Control": "no-store"})


def image_path(filename: str) -> Path | None:
    if not filename or Path(filename).name != filename or "\\" in filename or "\0" in filename:
        return None
    path = image_dir / filename
    if path.suffix.lower() not in image_types or not path.is_file() or path.resolve().parent != image_dir:
        return None
    return path


@router.get("/gallery", response_class=HTMLResponse)
def catalog_gallery(node: str = Query(min_length=1, max_length=255), fragment: bool = False):
    fields = ("razdel_id", "razdel_name", "active", "img_url")
    try:
        with psycopg.connect(connect_timeout=3, row_factory=dict_row) as db:
            catalog = active_catalog(db, fields, fields[:-1], "ru")
            row = None
            if catalog:
                table, selection = catalog
                query = sql.SQL("SELECT {} FROM {} WHERE razdel_id = %s AND active IS TRUE").format(selection, table)
                row = db.execute(query, (node,)).fetchone()
    except (CatalogSchemaError, psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn, psycopg.OperationalError):
        raise HTTPException(503, "Галерея временно недоступна.") from None
    if row is None:
        raise HTTPException(404, "Элемент каталога не найден.")

    names = row.get("img_url")
    if isinstance(names, str):
        try:
            names = json.loads(names)
        except ValueError:
            names = []
    if not isinstance(names, list):
        names = []
    images = list(dict.fromkeys(name for name in names if isinstance(name, str) and image_path(name)))
    if not images and image_path("default.png"):
        images = ["default.png"]
    content = []
    title = escape(row["razdel_name"])
    for index, filename in enumerate(images, start=1):
        source = "/catalog/images/" + quote(filename, safe="")
        loading = "eager" if index == 1 else "lazy"
        content.append(f'<figure><img src="{source}" loading="{loading}" decoding="async" '
                       f'alt="{title} — изображение {index}">'
                       f'<figcaption>{index} из {len(images)}</figcaption></figure>')
    body = "".join(content) or '<p class="catalog-message">Изображения для этого элемента пока недоступны.</p>'
    html = f"<h2>{title}</h2>{body}" if fragment else gallery_page.substitute(title=title, images=body)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@router.get("/images/{filename}", response_class=FileResponse, include_in_schema=False)
def catalog_image(filename: str):
    path = image_path(filename)
    if path is None:
        raise HTTPException(404, "Изображение не найдено.")
    return FileResponse(path, media_type=image_types[path.suffix.lower()], headers={"X-Content-Type-Options": "nosniff"})
