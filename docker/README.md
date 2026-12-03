# Локальная контейнеризация

В `docker/.env` задайте `CATALOG_ADMIN_USER` (по умолчанию `admin`) и `CATALOG_ADMIN_PASSWORD`. При первом запуске используйте `docker/.env.example` как шаблон. Для импорта каталога ключ Gemini не нужен. При подключении Gemini добавьте `GEMINI_API_KEY` в тот же файл, который игнорируется Git.

Запуск из корня проекта:

```sh
docker compose -f docker/compose.yaml config --quiet
docker compose -f docker/compose.yaml up -d --build --wait
docker compose -f docker/compose.yaml ps
curl --fail http://127.0.0.1:8080/healthz
curl --fail http://127.0.0.1:8080/api/healthz
```

Откройте `http://127.0.0.1:8080/admin/`, войдите и нажмите «Загрузить каталог». Фоновый процесс читает `data/ru/catalog_csv/` и `data/ru/prod/` из рабочей копии. Для новых наборов данных замените файлы в этих папках до запуска импорта. Обновление рабочей версии отслеживается в `api.value_catalog`.

При занятом порте можно запустить Compose с `HTTP_PORT=8081` перед командой `docker compose`. PostgreSQL и Qdrant доступны по именам `postgres` и `qdrant` во внутренней сети `storage`. Именованные тома сохраняются после `docker compose -f docker/compose.yaml down`. Исходные данные доступны фоновому процессу по пути `/data/ru` в режиме чтения.

Для pgAdmin на Mac укажите `127.0.0.1:5433`, базу и пользователя `flooring`. Пароль задаётся при инициализации PostgreSQL через `POSTGRES_PASSWORD`, значение по умолчанию для локального стенда — `flooring_dev`. Внешний порт можно изменить через `POSTGRES_PORT`. Контейнеры продолжают обращаться к PostgreSQL по адресу `postgres:5432`.

`/healthz` проверяет NGINX, а `/api/healthz` проверяет FastAPI и доступность таблицы заданий в PostgreSQL.
