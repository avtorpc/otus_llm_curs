from html import escape
from pathlib import Path
from string import Template
from typing import Annotated
from urllib.parse import parse_qs

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row

from admin_auth import SESSION_COOKIE, SESSION_LIFETIME, authenticate, configured_password, has_session, new_session, verify_credentials
from catalog_controller import router as catalog_router
from chat_controller import chat_lifespan, router as chat_router
from search_registry import get_search_bundle


app = FastAPI(lifespan=chat_lifespan)
web = Path(__file__).with_name("web")
app.mount("/admin/assets", StaticFiles(directory=web / "assets"), name="admin-assets")
app.mount("/catalog/assets", StaticFiles(directory=web / "catalog_assets"), name="catalog-assets")
app.mount("/chat/assets", StaticFiles(directory=web / "chat_assets"), name="chat-assets")
app.include_router(catalog_router)
app.include_router(chat_router)
login_template = Template((web / "login.html").read_text(encoding="utf-8"))


def login_page(error: str = "", status_code: int = 200):
    message = f'<p id="error" role="alert">{escape(error)}</p>' if error else ""
    return HTMLResponse(login_template.substitute(error=message), status_code=status_code,
                        headers={"Cache-Control": "no-store"})


@app.get("/api/healthz")
def health():
    with psycopg.connect(connect_timeout=3) as db:
        if db.execute("SELECT to_regclass('api.catalog_import_job') IS NOT NULL").fetchone()[0]:
            return {"status": "ready"}
    raise HTTPException(503, "Хранилище импорта ещё не инициализировано")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/admin/")


@app.get("/chat/", include_in_schema=False)
def chat_page():
    return RedirectResponse("/catalog/?chat=open")


@app.get("/admin/", include_in_schema=False)
def admin_page(request: Request):
    if not configured_password():
        return login_page("Задайте CATALOG_ADMIN_PASSWORD в docker/.env", 503)
    if not has_session(request):
        return login_page()
    return FileResponse(web / "index.html", headers={"Cache-Control": "no-store"})


@app.post("/admin/login", include_in_schema=False)
async def admin_login(request: Request):
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        return login_page("Откройте форму входа на странице админки.", 403)
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
        return login_page("Используйте форму входа в админку.", 400)
    body = await request.body()
    if len(body) > 4096:
        return login_page("Слишком длинный логин или пароль.", 400)
    try:
        fields = parse_qs(body.decode(), max_num_fields=4)
    except ValueError:
        return login_page("Не удалось прочитать данные формы.", 400)
    password = fields.get("password", [""])[0]
    if not verify_credentials(fields.get("username", [""])[0], password):
        return login_page("Неверный логин или пароль.", 401)
    response = RedirectResponse("/admin/", status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(SESSION_COOKIE, new_session(password), max_age=SESSION_LIFETIME,
                        httponly=True, samesite="strict", secure=request.url.scheme == "https")
    return response


@app.get("/api/admin/catalog/imports/latest", dependencies=[Depends(authenticate)])
def latest_import():
    with psycopg.connect(row_factory=dict_row) as db:
        result = db.execute("SELECT * FROM api.catalog_import_job WHERE locale = 'ru' ORDER BY id DESC LIMIT 1").fetchone()
        active = db.execute("SELECT catalog_table_name, job_id FROM api.value_catalog WHERE locale = 'ru'").fetchone()
        index_job = db.execute("SELECT * FROM api.search_index_job WHERE catalog_job_id = %s",
                               (active["job_id"],)).fetchone() if active else None
        search_bundle = get_search_bundle(db)
    return {"job": result, "active_table": active["catalog_table_name"] if active else None,
            "index_job": index_job, "search_bundle": search_bundle}


@app.post("/api/admin/catalog/search/retry", status_code=202, dependencies=[Depends(authenticate)])
def retry_search_index(x_catalog_action: Annotated[str | None, Header()] = None):
    if x_catalog_action != "retry-index":
        raise HTTPException(403, "Запустите повторную индексацию из админки")
    with psycopg.connect(row_factory=dict_row) as db:
        job = db.execute("""UPDATE api.search_index_job AS j SET status = 'queued', error = NULL,
                            phase = NULL, processed = NULL, total = NULL, finished_at = NULL
                            FROM api.value_catalog AS c WHERE c.locale = 'ru' AND c.job_id = j.catalog_job_id
                              AND j.status = 'failed' RETURNING j.catalog_job_id""").fetchone()
    if not job:
        raise HTTPException(409, "Нет завершившейся ошибкой индексации для перезапуска")
    return job


@app.post("/api/admin/catalog/search/rollback", dependencies=[Depends(authenticate)])
def rollback_search_index(x_catalog_action: Annotated[str | None, Header()] = None):
    if x_catalog_action != "rollback-index":
        raise HTTPException(403, "Переключите поисковый комплект из админки")
    with psycopg.connect(row_factory=dict_row) as db:
        state = db.execute("""UPDATE api.search_index_state AS s SET active_job_id = previous_job_id,
                              previous_job_id = active_job_id, activated_at = clock_timestamp()
                              WHERE s.locale = 'ru' AND previous_job_id IS NOT NULL AND NOT EXISTS (
                                  SELECT FROM api.search_index_job AS j WHERE j.locale = s.locale
                                  AND j.status IN ('queued', 'running')) RETURNING active_job_id""").fetchone()
    if not state:
        raise HTTPException(409, "Предыдущий комплект отсутствует или ещё идёт индексация")
    return state


@app.post("/api/admin/catalog/imports", status_code=202, dependencies=[Depends(authenticate)])
def start_import(x_catalog_action: Annotated[str | None, Header()] = None):
    if x_catalog_action != "import":
        raise HTTPException(403, "Запустите импорт из админки")
    with psycopg.connect(row_factory=dict_row) as db:
        job = db.execute(
            """INSERT INTO api.catalog_import_job DEFAULT VALUES ON CONFLICT DO NOTHING
               RETURNING id, status"""
        ).fetchone()
    if job is None:
        raise HTTPException(409, "Импорт уже выполняется")
    return job
