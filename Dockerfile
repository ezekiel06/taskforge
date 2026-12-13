# taskforge container image.
# Build:  docker build -t taskforge .
# Run it with Postgres through Docker Compose (compose.yaml); see README.md.
# Database settings (DB_HOST, DB_PORT, DB_NAME, DB_APP_USER, DB_APP_PASSWORD) come from the
# environment when the container starts. No password, key or connection string goes in this
# file or the image.

# Pinned to an exact image: a tag can be moved, a digest can't.
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# Print logs straight away; don't write .pyc files into the image.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Runtime libraries only (not the test tools in requirements-dev.txt).
# Copied before the code so Docker can reuse this layer when only code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# Migrations, so the separate migration step can run from this image
# (`docker compose run --rm migrate`). The app never runs them itself.
COPY alembic.ini ./
COPY migrations ./migrations
# The one-time task copy for k3s (scripts/copy_tasks.py), run as one-off Jobs (k8s/jobs/).
COPY scripts ./scripts

# Run as an ordinary user, not root.
RUN useradd --no-create-home --shell /usr/sbin/nologin --uid 10001 taskforge
USER taskforge

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
