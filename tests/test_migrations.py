"""Alembic migrations (SPEC.md 7.1, requirements 10, 12 and 16).

One fresh throwaway Postgres for this module, with the two users created but no migrations
run, so the tests see a truly empty database:
- Alembic refuses to run as the superuser (and changes nothing).
- `alembic upgrade head` on the empty database creates exactly today's tasks table.
- The app works against it.
- Running the migrations again exits 0 and changes nothing.
"""
import types
import urllib.parse
import urllib.request

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.conftest import ROOT, run_tool, start_postgres, stop_postgres
from tests.fake_directory import ZEKE
from tests.startup_helpers import assert_no_password, logged_in_opener, running_app

TEXT_MAX = 200
NOTES_MAX = 2000


def head_revision() -> str:
    return ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()


def public_tables(server) -> list[str]:
    with server.connect("superuser") as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
    return [r[0] for r in rows]


def alembic_upgrade(env):
    return run_tool(["alembic", "upgrade", "head"], env, check=False)


@pytest.fixture(scope="module")
def fresh():
    server = start_postgres(setup_users=True, migrate=False)
    try:
        tables_before = public_tables(server)
        # First, try as the superuser: must be refused before anything is created.
        superuser_env = server.env() | {
            "DB_MIGRATION_USER": server.superuser,
            "DB_MIGRATION_PASSWORD": server.superuser_password,
        }
        as_superuser = alembic_upgrade(superuser_env)
        tables_after_superuser = public_tables(server)
        # Then the real first run, as the migration user.
        first = alembic_upgrade(server.env(migration=True))
        yield types.SimpleNamespace(
            server=server,
            tables_before=tables_before,
            as_superuser=as_superuser,
            tables_after_superuser=tables_after_superuser,
            first=first,
        )
    finally:
        stop_postgres(server.container)


# ---------- empty database, first run ----------

def test_database_starts_empty(fresh):
    assert fresh.tables_before == []


def test_alembic_refuses_to_run_as_superuser(fresh):
    r = fresh.as_superuser
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "refusing to run as a Postgres superuser" in out
    assert_no_password(out, fresh.server.superuser_password)
    assert fresh.tables_after_superuser == [], "the superuser run created tables"


def test_first_upgrade_succeeds(fresh):
    r = fresh.first
    assert r.returncode == 0, r.stderr[-2000:]
    assert_no_password(r.stdout + r.stderr, fresh.server.migration_password)


def test_upgrade_creates_exactly_the_expected_tables(fresh):
    assert public_tables(fresh.server) == ["alembic_version", "login_attempts", "login_audit", "sessions", "tasks"]


def test_alembic_version_is_head(fresh):
    with fresh.server.connect("migration") as conn:
        rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    assert rows == [(head_revision(),)]


def test_tasks_columns_types_defaults_and_not_null(fresh):
    with fresh.server.connect("migration") as conn:
        rows = conn.execute(
            """
            SELECT column_name, data_type, is_nullable, column_default, is_identity, identity_generation
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'tasks'
            ORDER BY ordinal_position
            """
        ).fetchall()
    assert rows == [
        ("id", "bigint", "NO", None, "YES", "BY DEFAULT"),
        ("text", "text", "NO", None, "NO", None),
        ("notes", "text", "NO", "''::text", "NO", None),
        ("done", "boolean", "NO", "false", "NO", None),
        ("position", "bigint", "NO", "0", "NO", None),
        ("owner", "uuid", "NO", None, "NO", None),  # SPEC 7.2 req 11: the owner's AD objectGUID
    ]


def test_tasks_primary_key_is_id(fresh):
    with fresh.server.connect("migration") as conn:
        rows = conn.execute(
            "SELECT contype, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'tasks'::regclass AND contype IN ('p', 'u', 'f', 'c') ORDER BY contype"
        ).fetchall()
    assert rows == [("p", "PRIMARY KEY (id)")]


def test_tables_are_owned_by_migration_user(fresh):
    with fresh.server.connect("superuser") as conn:
        rows = conn.execute(
            "SELECT c.relname, r.rolname FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'S') ORDER BY c.relname"
        ).fetchall()
    assert rows, "no tables found"
    assert {owner for _, owner in rows} == {fresh.server.migration_user}


def test_defaults_fill_in_on_insert(fresh):
    with fresh.server.connect("app") as conn:
        conn.execute("INSERT INTO tasks (owner, text) VALUES (%s, %s)", (ZEKE, "defaults check"))
        row = conn.execute("SELECT notes, done, position FROM tasks WHERE text = %s", ("defaults check",)).fetchone()
        conn.execute("DELETE FROM tasks WHERE text = %s", ("defaults check",))
    assert row == ("", False, 0)


def test_null_text_is_refused_by_the_table(fresh):
    import psycopg

    with fresh.server.connect("app") as conn:
        with pytest.raises(psycopg.errors.NotNullViolation):
            conn.execute("INSERT INTO tasks (owner, text) VALUES (%s, NULL)", (ZEKE,))


def test_app_works_against_freshly_migrated_database(fresh):
    server = fresh.server
    text = "<b>bold</b> & 'quotes' \"; DROP TABLE tasks; --"
    with running_app(server.env(app=True)) as url:
        opener, csrf = logged_in_opener(url)
        body = urllib.parse.urlencode({"text": text, "notes": "first note \U0001F680", "csrf_token": csrf}).encode()
        # urllib follows the 303 back to the main page.
        with opener.open(urllib.request.Request(f"{url}/tasks", data=body), timeout=10) as r:
            assert r.status == 200
            page = r.read().decode()
    assert "&lt;b&gt;bold&lt;/b&gt;" in page
    assert "<b>bold</b>" not in page
    with server.connect("migration") as conn:
        rows = conn.execute("SELECT text, notes, done, owner FROM tasks WHERE text = %s", (text,)).fetchall()
        assert rows == [(text, "first note \U0001F680", False, ZEKE)]
        assert "tasks" in public_tables(server)
        conn.execute("DELETE FROM tasks WHERE text = %s", (text,))


# ---------- second (and third) run changes nothing ----------

def schema_snapshot(server) -> dict:
    with server.connect("superuser") as conn:
        q = lambda sql: conn.execute(sql).fetchall()  # noqa: E731
        return {
            "tables": q("SELECT tablename, tableowner FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"),
            "columns": q(
                "SELECT table_name, column_name, ordinal_position, data_type, is_nullable, column_default, "
                "is_identity, identity_generation FROM information_schema.columns "
                "WHERE table_schema = 'public' ORDER BY 1, 3"
            ),
            "constraints": q(
                "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2"
            ),
            "indexes": q("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' ORDER BY 1"),
            "grants": q(
                "SELECT c.relname, c.relacl::text FROM pg_class c "
                "WHERE c.relnamespace = 'public'::regnamespace ORDER BY 1"
            ),
            "sequence": q("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public'"),
            "version": q("SELECT version_num FROM alembic_version"),
        }


TRICKY_ROWS = [
    ("plain task", "", False),
    ("O'Brien said \"hi\"", "notes with 'quotes'", True),
    ("'); DROP TABLE tasks; --", "1 OR 1=1", False),
    ("<script>alert(1)</script>", "<img src=x onerror=alert(1)>", True),
    ("emoji \U0001F389 日本語", "مرحبا", False),
    ("t" * TEXT_MAX, "n" * NOTES_MAX, False),
]


def test_second_upgrade_changes_nothing(fresh):
    server = fresh.server
    assert fresh.first.returncode == 0, "first upgrade failed; nothing to compare"
    with server.connect("app") as conn:
        for i, (text, notes, done) in enumerate(TRICKY_ROWS, start=1):
            conn.execute(
                "INSERT INTO tasks (owner, text, notes, done, position) VALUES (%s, %s, %s, %s, %s)",
                (ZEKE, text, notes, done, i),
            )
        rows_before = conn.execute("SELECT id, text, notes, done, position FROM tasks ORDER BY id").fetchall()
    schema_before = schema_snapshot(server)

    for _ in range(2):  # second and third run
        r = alembic_upgrade(server.env(migration=True))
        assert r.returncode == 0, r.stderr[-2000:]
        assert "Running upgrade" not in r.stdout + r.stderr, "a migration ran again"
        assert_no_password(r.stdout + r.stderr, server.migration_password)

    assert schema_snapshot(server) == schema_before
    with server.connect("app") as conn:
        rows_after = conn.execute("SELECT id, text, notes, done, position FROM tasks ORDER BY id").fetchall()
    assert rows_after == rows_before
    assert len(rows_after) == len(TRICKY_ROWS)
