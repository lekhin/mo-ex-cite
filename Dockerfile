# syntax=docker/dockerfile:1
# mo-ex-cite: один контейнер — API + собранный фронт + планировщик.
#   docker compose up -d        (SQLite в ./data, настройки в .env)

# --- фронт: Vite/React -> статика frontend/dist ---
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- бэкенд: FastAPI + uvicorn + APScheduler ---
FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DB_PATH=/app/data/invest.db
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/ backend/
COPY --from=web /web/dist frontend/dist
# каталог БД: хост маунтит ./data на /app/data (SQLite на volume)
RUN mkdir -p /app/data
EXPOSE 8000
VOLUME ["/app/data"]
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1
# миграции идемпотентны (alembic version_stamp уже в БД — no-op)
CMD ["sh", "-c", "cd /app/backend && alembic upgrade head && python -m app serve"]
