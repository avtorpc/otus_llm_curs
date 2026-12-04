FROM python:3.12-slim AS app-base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY app/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

FROM app-base AS search-base
COPY app/search_requirements.txt ./
RUN pip install --no-cache-dir -r search_requirements.txt \
    && mkdir /model-cache \
    && chown 10001:10001 /model-cache

FROM search-base AS indexer
COPY app/ ./
USER 10001:10001

FROM search-base AS chat-backend
COPY app/chat_requirements.txt ./
RUN pip install --no-cache-dir -r chat_requirements.txt
COPY app/ ./
USER 10001:10001

FROM app-base AS backend
COPY app/ ./
USER 10001:10001
