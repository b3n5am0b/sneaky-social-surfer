# One image for both services. The api and the worker share it because both
# need Python, yt-dlp and ffmpeg -- the worker to download, the api to serve
# what the worker produced.

# -- stage 1: build the PWA ------------------------------------------------
FROM node:22-alpine AS frontend

WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# -- stage 2: the runtime --------------------------------------------------
FROM python:3.12-slim

# ffmpeg is REQUIRED, not optional: without it video tops out at the
# progressive rendition, because the higher-resolution DASH streams are
# video-only and need merging with their audio track.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/sneaky_social_surfer ./sneaky_social_surfer
COPY --from=frontend /build/dist ./static
COPY docker-entrypoint.sh /usr/local/bin/

RUN useradd --system --create-home --home-dir /home/surfer --uid 999 surfer \
 && chmod +x /usr/local/bin/docker-entrypoint.sh

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DB_PATH=/data/sneaky-social-surfer.db \
    VAULT_DIR=/data/vault \
    STATIC_DIR=/app/static

EXPOSE 8000

# The entrypoint prepares /data and then drops privileges: the vault holds live
# session cookies and nothing here needs root.
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["uvicorn", "sneaky_social_surfer.api:app", "--host", "0.0.0.0", "--port", "8000"]
