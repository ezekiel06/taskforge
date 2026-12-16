"""Neither database user may connect to Postgres's built-in databases "postgres" and "template1"
(SPEC.md section 9, "v2 phase 1 hardening, built-in databases"), and everything the users and
the superuser need still works.

Runs against its own throwaway Postgres (users created by `python -m app.create_db_users` and
migrations run the real way), so the CREATE DATABASE and REVOKE tests here never touch the
run's shared server.
"""
import re
import secrets
import subprocess
from pathlib import Path

import psycopg
from psycopg import sql
import pytest

from tests.conftest import run_tool, start_postgres, stop_postgres

ROOT = Path(__file__).resolve().parent.parent
ROLES = ["app", "migration"]

# The one-time command for databases created before 2026-12-13 (k8s/README.md step 17 and
# README.md), minus the part that reaches the container (kubectl exec / docker compose exec).
README_REVOKE_ARGS = [
    "-v", "ON_ERROR_STOP=1",
    "-c", "REVOKE ALL ON DATABASE postgres FROM PUBLIC",
    "-c", "REVOKE ALL ON DATABASE template1 FROM PUBLIC",
]
README_REVOKE_TAIL = (
    '-v ON_ERROR_STOP=1 -c "REVOKE ALL ON DATABASE postgres FROM PUBLIC" '
    '-c "REVOKE ALL ON DATABASE template1 FROM PUBLIC"'
)


@pytest.fixture(scope="module")
def server():
    s = start_postgres()
    try:
        yield s
    finally:
        stop_postgres(s.container)


def login(server, role: str) -> tuple[str, str]:
    return {
        "superuser": (server.superuser, server.superuser_password),
        "migration": (server.migration_user, server.migration_password),
        "app": (server.app_user, server.app_password),
    }[role]


def connect_to(server, dbname: str, role: str) -> psycopg.Connection:
    user, password = login(server, role)
    return psycopg.connect(
        host="127.0.0.1", port=server.port, dbname=dbname, user=user, password=password, autocommit=True
    )


def docker_exec(server, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    """Run a command inside the throwaway Postgres container (its local socket uses trust auth)."""
    return subprocess.run(
        ["docker", "exec", "-i", server.container, *args],
        input=stdin, capture_output=True, timeout=120,
    )


def assert_users_still_work(server) -> None:
    """Both users reach their own database; the app user reads and writes tasks."""
    for role in ROLES:
        with connect_to(server, server.db_name, role) as conn:
            assert conn.execute("SELECT current_database()").fetchone() == (server.db_name,)
    marker = f"still-works-{secrets.token_hex(4)}"
    with connect_to(server, server.db_name, "app") as conn:
        conn.execute(
            "INSERT INTO tasks (owner, text, notes) VALUES (%s, %s, %s)",
            ("5f0c2a7e-1d3b-4c8a-9e2f-0a1b2c3d4e5f", marker, "n"),
        )
        (task_id,) = conn.execute("SELECT id FROM tasks WHERE text = %s", (marker,)).fetchone()
        conn.execute("UPDATE tasks SET done = true WHERE id = %s", (task_id,))
        assert conn.execute("SELECT done FROM tasks WHERE id = %s", (task_id,)).fetchone() == (True,)
        conn.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
        assert conn.execute("SELECT count(*) FROM tasks WHERE text = %s", (marker,)).fetchone() == (0,)


def assert_refused_builtin(server, dbname: str, role: str) -> None:
    with pytest.raises(psycopg.OperationalError) as exc:
        connect_to(server, dbname, role).close()
    message = str(exc.value)
    assert "CONNECT privilege" in message
    assert login(server, role)[1] not in message  # the password is never part of the error


# ---------- the users are refused the built-in databases ----------

@pytest.mark.parametrize("dbname", ["template1", "postgres"])
@pytest.mark.parametrize("role", ROLES)
def test_users_cannot_connect_to_builtin_database(server, role, dbname):
    assert_refused_builtin(server, dbname, role)


@pytest.mark.parametrize("role", ["app", "migration"])
def test_readme_check_command_is_refused_over_local_socket(server, role):
    """The README's check (psql as the user, inside the container: trust auth, no password)
    is still refused, because CONNECT is checked after login."""
    user = login(server, role)[0]
    r = docker_exec(server, "psql", "-U", user, "-d", "template1", "-c", "SELECT 1")
    assert r.returncode != 0
    assert "User does not have CONNECT privilege." in r.stderr.decode(errors="replace")


@pytest.mark.parametrize("dbname", ["template1", "postgres", "TEMPLATE1", "template1; --", "template1' OR '1'='1"])
@pytest.mark.parametrize("role", ROLES)
def test_users_get_no_way_in_through_odd_database_names(server, role, dbname):
    """Look-alike and injection-style names never reach a built-in database: either refused for
    CONNECT or "does not exist"."""
    with pytest.raises(psycopg.OperationalError) as exc:
        connect_to(server, dbname, role).close()
    message = str(exc.value)
    assert "CONNECT privilege" in message or "does not exist" in message
    assert login(server, role)[1] not in message


@pytest.mark.parametrize("dbname", ["template1", "postgres"])
def test_superuser_can_still_connect_to_builtin_database(server, dbname):
    with connect_to(server, dbname, "superuser") as conn:
        assert conn.execute("SELECT current_database()").fetchone() == (dbname,)


@pytest.mark.parametrize("dbname", ["template1", "postgres"])
def test_public_has_no_privileges_on_builtin_database(server, dbname):
    with server.connect("superuser") as conn:
        row = conn.execute(
            "SELECT has_database_privilege('public', %s, 'CONNECT'), "
            "has_database_privilege('public', %s, 'TEMPORARY'), "
            "has_database_privilege('public', %s, 'CREATE')",
            (dbname, dbname, dbname),
        ).fetchone()
    assert row == (False, False, False)


@pytest.mark.parametrize("dbname", ["template1", "postgres"])
@pytest.mark.parametrize("role", ROLES)
def test_users_have_no_privileges_on_builtin_database(server, role, dbname):
    user = login(server, role)[0]
    with server.connect("superuser") as conn:
        row = conn.execute(
            "SELECT has_database_privilege(%s, %s, 'CONNECT'), "
            "has_database_privilege(%s, %s, 'TEMPORARY'), "
            "has_database_privilege(%s, %s, 'CREATE')",
            (user, dbname) * 3,
        ).fetchone()
    assert row == (False, False, False)


# ---------- template0 still refuses everyone ----------

@pytest.mark.parametrize("role", ["superuser", "app", "migration"])
def test_template0_refuses_everyone(server, role):
    with pytest.raises(psycopg.OperationalError) as exc:
        connect_to(server, "template0", role).close()
    message = str(exc.value)
    assert "template0" in message and "not currently accepting connections" in message
    assert login(server, role)[1] not in message
    with server.connect("superuser") as conn:
        assert conn.execute(
            "SELECT datallowconn FROM pg_database WHERE datname = 'template0'"
        ).fetchone() == (False,)


# ---------- the superuser can still make databases ----------

def test_superuser_can_create_database_from_template1_after_revoke(server):
    name = f"made_after_revoke_{secrets.token_hex(4)}"
    with server.connect("superuser") as conn:
        # Precondition: the revoke really is in place.
        assert conn.execute("SELECT has_database_privilege('public', 'template1', 'CONNECT')").fetchone() == (False,)
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template1").format(sql.Identifier(name)))
    try:
        with connect_to(server, name, "superuser") as conn:
            assert conn.execute("SELECT current_database()").fetchone() == (name,)
            conn.execute("CREATE TABLE t (id int PRIMARY KEY, v text)")
            conn.execute("INSERT INTO t VALUES (1, %s)", ("<b>'); DROP TABLE t; --",))
            assert conn.execute("SELECT v FROM t").fetchall() == [("<b>'); DROP TABLE t; --",)]
    finally:
        with server.connect("superuser") as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
    # Making a database changes nothing for the built-in ones.
    assert_refused_builtin(server, "template1", "app")


# ---------- the users can still do their jobs ----------

def test_alembic_upgrade_runs_twice_after_revoke(server):
    for _ in range(2):
        r = run_tool(["alembic", "upgrade", "head"], server.env(migration=True), check=False)
        assert r.returncode == 0, r.stderr[-2000:]
        assert server.migration_password not in r.stdout + r.stderr
    assert_users_still_work(server)


def test_app_user_reads_and_writes_tasks_after_revoke(server):
    assert_users_still_work(server)


def test_pg_dump_as_migration_user_works(server):
    r = docker_exec(server, "pg_dump", "-U", server.migration_user, "-d", server.db_name, "-Fc")
    assert r.returncode == 0, r.stderr.decode(errors="replace")[-2000:]
    assert len(r.stdout) > 0
    assert r.stdout.startswith(b"PGDMP")  # pg_dump's custom-format header
    # The dump really holds the tasks table.
    listing = docker_exec(server, "pg_restore", "-l", stdin=r.stdout)
    assert listing.returncode == 0, listing.stderr.decode(errors="replace")[-2000:]
    assert re.search(r"TABLE public tasks ", listing.stdout.decode(errors="replace"))


# ---------- the README's one-time revoke for older databases ----------

def test_readme_revoke_command_is_safe_to_run_twice(server):
    for _ in range(2):
        r = docker_exec(server, "psql", "-U", "postgres", "-d", server.db_name, *README_REVOKE_ARGS)
        assert r.returncode == 0, r.stderr.decode(errors="replace")[-2000:]
        assert r.stdout.decode().split() == ["REVOKE", "REVOKE"]
    assert_users_still_work(server)
    for role in ROLES:
        for dbname in ("template1", "postgres"):
            assert_refused_builtin(server, dbname, role)
    r = run_tool(["alembic", "upgrade", "head"], server.env(migration=True), check=False)
    assert r.returncode == 0, r.stderr[-2000:]


def test_readme_revoke_command_fixes_a_database_made_before_the_change(server):
    """Simulate an older database: give PUBLIC back its default access, check the users get in,
    then run the README command and check they are refused again."""
    with server.connect("superuser") as conn:
        conn.execute("GRANT CONNECT, TEMPORARY ON DATABASE template1 TO PUBLIC")
        conn.execute("GRANT CONNECT, TEMPORARY ON DATABASE postgres TO PUBLIC")
    try:
        with connect_to(server, "template1", "app") as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
    finally:
        r = docker_exec(server, "psql", "-U", "postgres", "-d", server.db_name, *README_REVOKE_ARGS)
    assert r.returncode == 0, r.stderr.decode(errors="replace")[-2000:]
    for role in ROLES:
        for dbname in ("template1", "postgres"):
            assert_refused_builtin(server, dbname, role)
    assert_users_still_work(server)


# ---------- the documented commands ----------

def test_k8s_readme_has_the_revoke_command():
    text = (ROOT / "k8s" / "README.md").read_text(encoding="utf-8")
    assert f"kubectl exec deploy/taskforge-db -- psql -U postgres -d taskforge {README_REVOKE_TAIL}" in text


def test_root_readme_has_the_complete_local_revoke_command():
    """README.md's "Local database created before 2026-12-13" step must give the full command
    (the Compose database is "taskforge", compose.yaml), not a placeholder."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"docker compose exec db psql -U postgres -d taskforge {README_REVOKE_TAIL}" in text
    commands = [line.strip() for line in text.splitlines() if line.startswith("    docker compose exec db")]
    for command in commands:
        assert not re.search(r"\{[A-Z_]+\}", command), f"unfilled placeholder in README.md: {command}"
