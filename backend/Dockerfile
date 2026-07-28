# syntax=docker/dockerfile:1

FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Build tooling for psycopg and PyMuPDF wheels that lack a slim-compatible binary.
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential libpq-dev curl \
 && rm -rf /var/lib/apt/lists/*

# Dependency layer first so application edits do not invalidate the install cache.
COPY pyproject.toml ./
RUN pip install --upgrade pip \
 && pip install ".[api,db,llm,documents,export,storage]" \
 && pip uninstall -y automotive-truth-engine

COPY app ./app
COPY scripts ./scripts
COPY alembic.ini ./
COPY alembic ./alembic

# Run as a non-root user: this container ingests untrusted marketing content.
RUN useradd --create-home --uid 10001 ate \
 && chown -R ate:ate /app
USER ate

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
