# syntax=docker/dockerfile:1

# --- Stage 1: build the React/Vite frontend ---
FROM node:20-alpine AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# Production build → import.meta.env.PROD is true → API_BASE defaults to "" so
# the app talks to the same origin it's served from.
RUN npm run build

# --- Stage 2: Python backend runtime (serves the API + the built frontend) ---
FROM python:3.11-slim AS runtime
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8000

WORKDIR /app

# Install locked backend deps first for better layer caching. pyproject.toml +
# uv.lock are the single source of truth (no hand-mirrored requirements.txt).
COPY backend/pyproject.toml backend/uv.lock backend/
RUN cd backend && uv sync --frozen --no-dev --no-install-project

# Keep the repo layout: tools.py resolves demo-data/ and runbooks/ relative to
# the repo root (parents[2] of backend/app/tools.py == /app).
COPY backend/ backend/
COPY demo-data/ demo-data/
COPY runbooks/ runbooks/

# The built frontend is served by FastAPI from backend/static (see main.py).
COPY --from=frontend /frontend/dist backend/static

# Single worker: the SSE run registry is in-process, so reconnect/replay only
# works if every request hits the same process. Keep instance count at 1 too.
CMD ["sh", "-c", "cd backend && uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1"]
