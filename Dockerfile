# taskforge container image.
# Build:  docker build -t taskforge .
# Run it with Postgres through Docker Compose (compose.yaml); see README.md.
# Database settings (DB_HOST, DB_PORT, DB_NAME, DB_APP_USER, DB_APP_PASSWORD) and directory
# settings (LDAP_*, see .env.example) come from the environment when the container starts; the
# ADlab CA certificate is mounted in (certs/adlab-ca.pem), never copied in. No password, key or
# connection string goes in this file or the image.

# Stage 1 ("build"): compiles python-ldap (SPEC.md 7.2 req 23), which has no ready-made Linux
# wheel. The C compiler and the OpenLDAP/SASL development headers stay in this stage only; the
# final image never contains them (CI checks the built image).
# Pinned to an exact image: a tag can be moved, a digest can't. Same base in both stages.
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS build
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev libldap-dev libsasl2-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt .
# Every runtime library as a wheel (python-ldap compiled here, the rest downloaded).
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

# Stage 2: the image that runs. Only the run-time libraries python-ldap needs: the OpenLDAP
# client library (libldap2) and SASL (libsasl2-2, the login-method library it links to).
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

RUN apt-get update \
    && apt-get install -y --no-install-recommends libldap2 libsasl2-2 \
    && rm -rf /var/lib/apt/lists/*

# Print logs straight away; don't write .pyc files into the image.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Runtime libraries only (not the test tools in requirements-dev.txt), installed from the
# wheels made in stage 1, never downloaded again. The wheels are mounted for this one step,
# so they don't stay in the image. Copied before the code so Docker can reuse this layer when
# only code changes.
COPY requirements.txt .
RUN --mount=type=bind,from=build,source=/wheels,target=/wheels \
    pip install --no-cache-dir --no-index --find-links /wheels -r requirements.txt

COPY app ./app
# Migrations, so the separate migration step can run from this image
# (`docker compose run --rm migrate`). The app never runs them itself.
COPY alembic.ini ./
COPY migrations ./migrations

# Run as an ordinary user, not root.
RUN useradd --no-create-home --shell /usr/sbin/nologin --uid 10001 taskforge
USER taskforge

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
