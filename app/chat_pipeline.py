import logging

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from chat_reasoning import ChatProcessingError, choose_route, compose_answer, transcribe_audio
from chat_retrieval import retrieve


log = logging.getLogger(__name__)


def previous_context(db, conversation, message_id):
    rows = db.execute(
        """SELECT m.role, left(m.text, 1200) AS text, left(u.transcript, 1200) AS transcript,
                  COALESCE(a.sources, '[]'::jsonb) AS sources
           FROM chat.messages AS m
           LEFT JOIN chat.search_runs AS a ON a.answer_message_id = m.id
           LEFT JOIN chat.search_runs AS u ON u.message_id = m.id
           WHERE m.conversation_id = %s AND m.id < %s ORDER BY m.id DESC LIMIT 8""",
        (conversation, message_id),
    ).fetchall()
    return list(reversed(rows))


def process_chat(message, upload_dir):
    message_id = message["id"]
    with psycopg.connect(autocommit=True, row_factory=dict_row) as db:
        # A retry cannot start a second Gemini call for the same saved message.
        locked = db.execute("SELECT pg_try_advisory_lock(%s::bigint) AS locked", (-message_id,)).fetchone()
        if not locked["locked"]:
            raise ChatProcessingError("Сообщение ещё обрабатывается. Повторите попытку позже.", 409)
        prior = db.execute("SELECT * FROM chat.search_runs WHERE message_id = %s", (message_id,)).fetchone()
        if prior and prior["status"] == "succeeded":
            answer = db.execute("SELECT id, role, text, created_at, search_strategy FROM chat.messages WHERE id = %s",
                                (prior["answer_message_id"],)).fetchone()
            return {**answer, "sources": prior["sources"]}

        db.execute("""INSERT INTO chat.search_runs (message_id, status) VALUES (%s, 'running')
                      ON CONFLICT (message_id) DO UPDATE SET status = 'running', error = NULL, updated_at = now()""",
                   (message_id,))
        try:
            return respond(db, message, upload_dir, prior["transcript"] if prior else None)
        except ChatProcessingError as error:
            db.execute("UPDATE chat.search_runs SET status = 'failed', error = %s, updated_at = now() WHERE message_id = %s",
                       (str(error), message_id))
            if error.__cause__:
                log.warning("Chat request %s failed: %s (%s)", message_id, str(error), type(error.__cause__).__name__)
            raise
        except Exception as error:
            log.error("Chat request %s failed (%s)", message_id, type(error).__name__)
            detail = "Не удалось обработать сообщение. Попробуйте ещё раз."
            db.execute("UPDATE chat.search_runs SET status = 'failed', error = %s, updated_at = now() WHERE message_id = %s",
                       (detail, message_id))
            raise ChatProcessingError(detail) from error


def respond(db, message, upload_dir, transcript):
    message_id = message["id"]
    conversation = db.execute("SELECT conversation_id FROM chat.messages WHERE id = %s", (message_id,)).fetchone()["conversation_id"]
    files = db.execute("SELECT kind, storage_name FROM chat.attachments WHERE message_id = %s", (message_id,)).fetchall()
    paths = {file["kind"]: path for file in files if (path := upload_dir / file["storage_name"]).is_file()}
    if "audio" in paths and not transcript:
        transcript = transcribe_audio(paths["audio"])
        db.execute("UPDATE chat.search_runs SET transcript = %s, updated_at = now() WHERE message_id = %s",
                   (transcript, message_id))

    history = previous_context(db, conversation, message_id)
    image_path = paths.get("image")
    request = {"text": message["text"], "transcript": transcript or "",
               "has_photo": image_path is not None, "has_audio": "audio" in paths}
    decision = choose_route(request, history)
    db.execute("UPDATE chat.search_runs SET route = %s, updated_at = now() WHERE message_id = %s", (decision.route, message_id))
    bundle_id = None
    sources = []
    text = decision.reply.strip()
    if decision.route == "search":
        known_ids = {source["razdel_id"] for item in history for source in item["sources"] if source.get("razdel_id")}
        references = [rid for rid in decision.reference_ids if rid in known_ids]
        photo_only = image_path is not None and not (request["text"] or request["transcript"])
        bundle_id, evidence = retrieve(db, decision, image_path, photo_only, references, message["search_strategy"])
        if photo_only and not evidence:
            text = "В текущем каталоге не нашлось похожих покрытий по этому фото."
            used = set()
        else:
            result = compose_answer(request, history, evidence)
            text = result.answer.strip()
            used = {source["id"] for source in evidence if source["id"] in result.source_ids}
            if photo_only and (not text or not used):
                matches = evidence[:3]
                text = "По фото найдены похожие покрытия.\n" + "\n".join(f"• {source['title']}" for source in matches)
                used = {source["id"] for source in matches}
            if not text:
                raise ChatProcessingError("Gemini вернул пустой ответ. Попробуйте ещё раз.", 502)
        sources = [{key: value for key, value in source.items() if key not in ("facts", "text")}
                   for source in evidence if source["id"] in used]

    with db.transaction():
        answer = db.execute("""INSERT INTO chat.messages (conversation_id, role, text, search_strategy)
                               VALUES (%s, 'assistant', %s, %s) RETURNING id, role, text, created_at, search_strategy""",
                            (conversation, text, message["search_strategy"])).fetchone()
        db.execute("""UPDATE chat.search_runs SET status = 'succeeded', answer_message_id = %s,
                      catalog_job_id = %s, sources = %s, error = NULL, updated_at = now() WHERE message_id = %s""",
                   (answer["id"], bundle_id, Jsonb(sources), message_id))
    return {**answer, "sources": sources}
