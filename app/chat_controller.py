import hashlib
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from shutil import copyfileobj
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from psycopg.rows import dict_row
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from chat_pipeline import process_chat
from chat_reasoning import ChatProcessingError
from chat_retrieval import SEARCH_STRATEGIES


router = APIRouter(prefix="/api/chat", tags=["chat"])
COOKIE_NAME = "flooring_chat"
COOKIE_LIFETIME = 30 * 24 * 60 * 60
NO_STORE = {"Cache-Control": "private, no-store"}
MAX_UPLOAD_BYTES = 32 * 1024 * 1024
UPLOAD_DIR = Path(os.environ.get("CHAT_UPLOAD_DIR", "/upload"))
MEDIA_TYPES = {
    "image": {".avif": "image/avif", ".gif": "image/gif", ".heic": "image/heic", ".heif": "image/heif",
              ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"},
    "audio": {".aac": "audio/aac", ".flac": "audio/flac", ".m4a": "audio/mp4", ".mp3": "audio/mpeg",
              ".ogg": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav", ".webm": "audio/webm"},
}
MESSAGE_QUERY = """
    SELECT m.id, m.role, m.text, m.created_at, m.search_strategy, run.message_id AS reply_to_message_id,
           COALESCE(run.sources, '[]'::jsonb) AS sources,
           COALESCE((SELECT jsonb_agg(jsonb_build_object(
               'id', a.id, 'kind', a.kind, 'filename', a.filename, 'media_type', a.media_type,
               'size_bytes', a.size_bytes, 'url', '/api/chat/attachments/' || a.id::text) ORDER BY a.kind DESC)
             FROM chat.attachments AS a WHERE a.message_id = m.id), '[]'::jsonb) AS attachments
    FROM chat.messages AS m LEFT JOIN chat.search_runs AS run ON run.answer_message_id = m.id
    WHERE m.conversation_id = %s
"""


def initialize_chat():
    UPLOAD_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not os.access(UPLOAD_DIR, os.W_OK | os.X_OK):
        raise RuntimeError(f"Нет доступа на запись в {UPLOAD_DIR}")
    with psycopg.connect(connect_timeout=5) as db:
        db.execute("SELECT pg_advisory_xact_lock(65042640)")
        db.execute(Path(__file__).with_name("chat.sql").read_text(encoding="utf-8"))


@asynccontextmanager
async def chat_lifespan(_app):
    await run_in_threadpool(initialize_chat)
    yield


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def find_conversation(db, token):
    if token and re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        row = db.execute("SELECT id FROM chat.conversations WHERE token_digest = %s",
                         (token_digest(token),)).fetchone()
        if row:
            return row["id"]
    return None


def ensure_conversation(db, token):
    conversation = find_conversation(db, token)
    if conversation:
        return conversation, None
    token = secrets.token_urlsafe(32)
    conversation = uuid4()
    db.execute("INSERT INTO chat.conversations (id, token_digest) VALUES (%s, %s)",
               (conversation, token_digest(token)))
    return conversation, token


def set_chat_cookie(request, response, token):
    response.headers.update(NO_STORE)
    if token:
        response.set_cookie(COOKIE_NAME, token, max_age=COOKIE_LIFETIME, path="/api/chat",
                            httponly=True, samesite="strict", secure=request.url.scheme == "https")


@router.get("/history")
def history(request: Request, response: Response):
    with psycopg.connect(row_factory=dict_row) as db:
        conversation, token = ensure_conversation(db, request.cookies.get(COOKIE_NAME))
        messages = db.execute(MESSAGE_QUERY + " ORDER BY m.id", (conversation,)).fetchall()
    set_chat_cookie(request, response, token)
    return {"messages": messages}


def parse_attachments(form):
    files = []
    for kind, allowed in MEDIA_TYPES.items():
        upload = form.get(kind)
        if upload is None:
            continue
        if not isinstance(upload, UploadFile) or not upload.filename or not upload.size:
            raise HTTPException(422, "Выберите непустой файл.")
        filename = upload.filename.replace("\\", "/").rsplit("/", 1)[-1]
        filename = "".join(char for char in filename if char.isprintable())[:240]
        suffix = Path(filename).suffix.lower()
        if suffix not in allowed:
            raise HTTPException(415, "Выбранный формат вложения не поддерживается.")
        files.append((kind, upload, filename, suffix, allowed[suffix]))
    if sum(upload.size for _, upload, *_ in files) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Размер вложений превышает лимит сервера.")
    return files


def save_message(token, request_id, text, files, strategy="cascade"):
    written = []
    committing = False
    try:
        with psycopg.connect(row_factory=dict_row) as db:
            conversation, new_token = ensure_conversation(db, token)
            db.execute("SELECT id FROM chat.conversations WHERE id = %s FOR UPDATE", (conversation,))
            existing = db.execute(MESSAGE_QUERY + " AND m.request_id = %s", (conversation, request_id)).fetchone()
            if existing:
                return existing, new_token
            message_id = db.execute("""INSERT INTO chat.messages (conversation_id, request_id, role, text, search_strategy)
                                       VALUES (%s, %s, 'user', %s, %s) RETURNING id""",
                                    (conversation, request_id, text, strategy)).fetchone()["id"]
            for kind, upload, filename, suffix, media_type in files:
                attachment_id = uuid4()
                storage_name = f"{attachment_id.hex}{suffix}"
                path = UPLOAD_DIR / storage_name
                with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as target:
                    written.append(path)
                    copyfileobj(upload.file, target, 64 * 1024)
                    target.flush()
                    os.fsync(target.fileno())
                db.execute("""INSERT INTO chat.attachments
                              (id, message_id, kind, filename, storage_name, media_type, size_bytes)
                              VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                           (attachment_id, message_id, kind, filename, storage_name, media_type, upload.size))
            message = db.execute(MESSAGE_QUERY + " AND m.id = %s", (conversation, message_id)).fetchone()
            committing = True
        return message, new_token
    except Exception:
        # A dropped connection during COMMIT may be reported after the transaction was persisted.
        if not committing:
            for path in written:
                path.unlink(missing_ok=True)
        raise


@router.post("/search", status_code=201)
async def submit_message(request: Request, response: Response):
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Отправьте сообщение со страницы каталога.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "Используйте формат multipart/form-data.")
    request_id = request.headers.get("x-chat-request-id")
    try:
        request_id = UUID(request_id) if request_id else uuid4()
    except ValueError:
        raise HTTPException(422, "Некорректный идентификатор сообщения.") from None
    async with request.form(max_files=2, max_fields=2, max_part_size=32 * 1024) as form:
        keys = [key for key, _ in form.multi_items()]
        if set(keys) - {"text", "image", "audio", "search_strategy"} or len(set(keys)) != len(keys):
            raise HTTPException(422, "Укажите текст, одно фото и один аудиофайл.")
        strategy = form.get("search_strategy", "cascade")
        if strategy not in SEARCH_STRATEGIES:
            raise HTTPException(422, "Неизвестный режим поиска.")
        text = form.get("text", "")
        if not isinstance(text, str) or "\0" in text:
            raise HTTPException(422, "Некорректный текст сообщения.")
        text = text.strip()
        files = parse_attachments(form)
        if not text and not files:
            raise HTTPException(422, "Введите текст или добавьте вложение.")
        message, token = await run_in_threadpool(save_message, request.cookies.get(COOKIE_NAME), request_id, text, files, strategy)
    try:
        assistant = await run_in_threadpool(process_chat, message, UPLOAD_DIR)
    except ChatProcessingError as error:
        failure = JSONResponse({"detail": str(error)}, status_code=error.status_code)
        set_chat_cookie(request, failure, token)
        return failure
    set_chat_cookie(request, response, token)
    return {"message": message, "answer": assistant["text"], "assistant": assistant}


@router.get("/attachments/{attachment_id}", response_class=FileResponse)
def read_attachment(attachment_id: UUID, request: Request):
    with psycopg.connect(row_factory=dict_row) as db:
        conversation = find_conversation(db, request.cookies.get(COOKIE_NAME))
        file = db.execute("""SELECT a.storage_name, a.filename, a.media_type
                             FROM chat.attachments AS a JOIN chat.messages AS m ON m.id = a.message_id
                             WHERE a.id = %s AND m.conversation_id = %s""", (attachment_id, conversation)).fetchone()
    if file is None:
        raise HTTPException(404, "Вложение не найдено.")
    path = UPLOAD_DIR / file["storage_name"]
    if not path.is_file():
        raise HTTPException(404, "Вложение не найдено.")
    return FileResponse(path, media_type=file["media_type"], filename=file["filename"], content_disposition_type="inline",
                        headers={**NO_STORE, "X-Content-Type-Options": "nosniff"})
