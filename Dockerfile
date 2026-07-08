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
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

WORKDIR /app

# Install backend deps first for better layer caching.
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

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
