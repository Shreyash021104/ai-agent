# Loop: the agent API + web UI in one small image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    API_HOST=0.0.0.0 \
    API_PORT=8095 \
    WORKSPACE_DIR=/data/workspace

WORKDIR /srv
COPY requirements.txt .
# psycopg needs libpq; the slim image has none, so use psycopg's bundled binary
# build (same version as requirements.txt).
RUN pip install -r requirements.txt "psycopg[binary]==3.3.4"

COPY app ./app
COPY scripts ./scripts

# Run as an unprivileged user. Model-written code (run_code) runs as this user
# too, so it cannot touch anything outside /data/workspace that root owns.
RUN useradd --create-home --uid 10001 agent \
 && mkdir -p /data/workspace && chown -R agent:agent /data
USER agent

EXPOSE 8095
HEALTHCHECK --interval=5s --timeout=3s --retries=20 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8095/api/config', timeout=2)"

# Create the database schema (idempotent), then serve.
CMD ["sh", "-c", "python scripts/migrate.py && exec python -m app api"]
