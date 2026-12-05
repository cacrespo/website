# pull official base image
FROM python:3.13 AS base

# Non-secret build arguments (runtime secrets such as DATABASE_URL and
# LOGFIRE_TOKEN must be injected at runtime, never baked into image layers)
ARG DJANGO_ALLOWED_HOSTS

# set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"
ENV DJANGO_ALLOWED_HOSTS=${DJANGO_ALLOWED_HOSTS}
ENV DJANGO_SETTINGS_MODULE=mysite.settings.base

# set work directory
WORKDIR /usr/src/app

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Install dependencies in a separate layer to leverage Docker layer caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

# Copy project source code
COPY . .
RUN uv sync --frozen

# ------------------------------
# Development Configuration
# ------------------------------
FROM base AS development
ENV DJANGO_SETTINGS_MODULE=mysite.settings.dev

RUN uv sync --frozen --all-groups

# Run the Django development server
CMD ["uv", "run", "manage.py", "runserver", "0.0.0.0:8000"]

# ------------------------------
# Production Configuration
# ------------------------------
FROM base AS production
ENV DJANGO_SETTINGS_MODULE=mysite.settings.prod
# Prevent `uv run` (e.g. via Makefile dbbackup/migrate) from trying to sync
# or write to the read-only virtual environment at runtime.
ENV UV_NO_SYNC=1

# Install pg_dump ONLY for production (django-dbbackup)
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user and ensure application & static directories are owned by it
RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /usr/src/app/staticfiles /usr/src/app/backups \
    && chown -R appuser:appuser /usr/src/app

USER appuser

# Collect static files to be served in production using an ephemeral secret key
RUN SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(50))')" python manage.py collectstatic --no-input

# Command to run Gunicorn directly from /opt/venv/bin (no runtime uv sync)
CMD ["gunicorn", "mysite.wsgi:application", "--bind", "0.0.0.0:8000"]
