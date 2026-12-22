# ProcureGraph: one service. The API serves the built frontend from the same origin, so the
# sign-in cookie is first-party and no CORS setup is needed in production.

# --- 1. build the frontend ---------------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- 2. API runtime ----------------------------------------------------------
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 PORT=8000 FORWARDED_ALLOW_IPS=* FRONTEND_DIST=/srv/web
WORKDIR /srv/backend
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt
COPY backend/ ./
COPY --from=web /web/dist /srv/web
RUN useradd --create-home --uid 10001 app && chown -R app /srv
USER app
EXPOSE 8000
# Apply database migrations, then start. LangGraph creates its own checkpoint tables on startup.
# `exec` makes Python the main process, so the host's stop signal reaches it and runs can finish cleanly.
CMD ["sh", "-c", "alembic upgrade head && exec python run.py"]
