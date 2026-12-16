"""Test setup: every pytest run starts its own throwaway Postgres in Docker (SPEC.md 7.1 req 19).

Docker must be running. The container listens on 127.0.0.1 only, on a random free port, keeps
its data in memory (tmpfs), and is removed when the run ends. It never uses the Compose
database or any other shared one.

Setup is the real procedure: the two database users are created with the same command used
everywhere else (python -m app.create_db_users), then Alembic runs the migrations as the
migration user. The app under test connects as the app user.

Passwords are random for every run. In CI they are generated (and hidden from the logs) by the
workflow and passed in as TEST_POSTGRES_PASSWORD, TEST_DB_MIGRATION_PASSWORD and
TEST_DB_APP_PASSWORD; locally they are generated here. They are never printed.
"""
import os
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
# Directory settings for every test (SPEC 7.2 req 22). The CA file is the real ADlab CA's public
# certificate; no test ever connects to a real domain controller (tests/fake_directory.py).
CA_CERT_FILE = ROOT / "certs" / "adlab-ca.pem"
DIRECTORY_ENV = {
    "LDAP_URL": "ldaps://WIN-CKNEPAOE9L0.ADlab.local",
    "LDAP_DOMAIN": "ADlab.local",
    "LDAP_NETBIOS_DOMAIN": "ADLAB",
    "LDAP_SEARCH_BASE": "DC=ADlab,DC=local",
    "LDAP_GROUP_DN": "CN=taskforge-users,CN=Users,DC=ADlab,DC=local",
    "LDAP_CA_CERT_FILE": str(CA_CERT_FILE),
}
# Same image, pinned to the same digest, as compose.yaml and the CI workflow (a test checks this).
POSTGRES_IMAGE = "postgres:19@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e"
STARTUP_TIMEOUT_S = 90


@dataclass
class PostgresServer:
    """One throwaway Postgres container and the logins for it."""

    container: str
    port: int
    db_name: str
    superuser_password: str = field(repr=False)
    migration_password: str = field(repr=False)
    app_password: str = field(repr=False)
    superuser: str = "postgres"
    migration_user: str = "taskforge_migrator"
    app_user: str = "taskforge_app"

    def env(self, *, superuser: bool = False, migration: bool = False, app: bool = False) -> dict:
        """Environment variables for a command, holding only the logins asked for."""
        env = {"DB_HOST": "127.0.0.1", "DB_PORT": str(self.port), "DB_NAME": self.db_name}
        if superuser:
            env |= {"POSTGRES_USER": self.superuser, "POSTGRES_PASSWORD": self.superuser_password}
        if migration or superuser:
            env |= {"DB_MIGRATION_USER": self.migration_user, "DB_MIGRATION_PASSWORD": self.migration_password}
        if app or superuser:
            env |= {"DB_APP_USER": self.app_user, "DB_APP_PASSWORD": self.app_password}
        return env

    def connect(self, role: str) -> psycopg.Connection:
        """A direct connection as "superuser", "migration" or "app"."""
        user, password = {
            "superuser": (self.superuser, self.superuser_password),
            "migration": (self.migration_user, self.migration_password),
            "app": (self.app_user, self.app_password),
        }[role]
        return psycopg.connect(
            host="127.0.0.1", port=self.port, dbname=self.db_name, user=user, password=password, autocommit=True
        )


def clean_env() -> dict:
    """This process's environment without any database settings, as a base for subprocesses.
    The (non-secret) directory settings are always included."""
    prefixes = ("DB_", "POSTGRES_", "TEST_POSTGRES_", "TEST_DB_", "LDAP_")
    return {k: v for k, v in os.environ.items() if not k.startswith(prefixes)} | DIRECTORY_ENV


def run_tool(args: list[str], env: dict, check: bool = True) -> subprocess.CompletedProcess:
    """Run a project command (python -m ..., alembic ...) from the project folder."""
    result = subprocess.run(
        [sys.executable, "-m", *args], cwd=ROOT, env=clean_env() | env, capture_output=True, text=True, timeout=120
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    return result


def start_postgres(setup_users: bool = True, migrate: bool = True, use_ci_passwords: bool = False) -> PostgresServer:
    """Start a fresh throwaway Postgres; optionally create the users and run the migrations."""
    def password(ci_var: str) -> str:
        return (use_ci_passwords and os.environ.get(ci_var)) or secrets.token_urlsafe(24)

    name = f"taskforge-test-pg-{secrets.token_hex(4)}"
    server_password = password("TEST_POSTGRES_PASSWORD")
    # The password reaches docker through its environment, not its command line.
    docker_env = {**os.environ, "POSTGRES_PASSWORD": server_password}
    try:
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", name,
             "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=taskforge_test",
             "--tmpfs", "/var/lib/postgresql", "-p", "127.0.0.1::5432", POSTGRES_IMAGE],
            env=docker_env, check=True, capture_output=True, timeout=300,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        raise RuntimeError(
            "Could not start the throwaway Postgres. Docker must be running to run pytest "
            f"(SPEC.md 7.1 req 19). Docker said: {detail.decode(errors='replace').strip() or exc}"
        ) from None
    try:
        out = subprocess.run(["docker", "port", name, "5432/tcp"], check=True, capture_output=True, text=True)
        port = int(out.stdout.split("\n")[0].rsplit(":", 1)[1])
        server = PostgresServer(
            container=name, port=port, db_name="taskforge_test",
            superuser_password=server_password,
            migration_password=password("TEST_DB_MIGRATION_PASSWORD"),
            app_password=password("TEST_DB_APP_PASSWORD"),
        )
        _wait_until_ready(server)
        if setup_users:
            run_tool(["app.create_db_users"], server.env(superuser=True))
        if migrate:
            run_tool(["alembic", "upgrade", "head"], server.env(migration=True))
        return server
    except BaseException:
        stop_postgres(name)
        raise


def _wait_until_ready(server: PostgresServer) -> None:
    # The image starts a temporary server (no network) for first-time setup, then restarts,
    # so ask over the network (-h 127.0.0.1) inside the container. Needs no password.
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    check = ["docker", "exec", server.container, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"]
    while subprocess.run(check, capture_output=True, timeout=30).returncode != 0:
        if time.monotonic() > deadline:
            raise RuntimeError(f"throwaway Postgres was not ready within {STARTUP_TIMEOUT_S}s")
        time.sleep(0.5)


def stop_postgres(container: str) -> None:
    subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=120)


@pytest.fixture(scope="session")
def postgres():
    """The run's shared throwaway Postgres, with both users and the migrations in place.
    While it runs, this process's DB_* settings point the app at it as the app user."""
    server = start_postgres(use_ci_passwords=True)
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(("DB_", "POSTGRES_"))}
    os.environ.update(server.env(app=True))
    try:
        yield server
    finally:
        from app import db

        db.dispose_engine()
        for k in server.env(app=True):
            os.environ.pop(k, None)
        os.environ.update(saved)
        stop_postgres(server.container)


@pytest.fixture(scope="session", autouse=True)
def directory_env():
    """The directory settings, for the in-process app and every subprocess."""
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("LDAP_")}
    os.environ.update(DIRECTORY_ENV)
    yield
    for k in DIRECTORY_ENV:
        os.environ.pop(k, None)
    os.environ.update(saved)


@pytest.fixture(autouse=True)
def fake_directory(monkeypatch):
    """Every in-process app talks to a fresh fake AD (tests/fake_directory.py), never a real one."""
    from app import main
    from app.directory import Directory
    from tests.fake_directory import FakeDirectory

    fake = FakeDirectory()
    monkeypatch.setattr(main, "make_directory", lambda settings: Directory(settings, connect=fake.connect))
    if hasattr(main.app.state, "directory"):
        del main.app.state.directory
    yield fake
    if hasattr(main.app.state, "directory"):
        del main.app.state.directory


@pytest.fixture(autouse=True)
def empty_tasks(postgres):
    """Every test starts with no tasks, sessions, login tries or audit entries, and ids counting
    from 1 again (done as the table owner)."""
    with postgres.connect("migration") as conn:
        conn.execute("TRUNCATE tasks, sessions, login_attempts, login_audit RESTART IDENTITY")
    yield
