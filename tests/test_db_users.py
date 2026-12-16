"""The app user can read and write task rows but can't change tables (SPEC.md 7.1, requirement 16).

Runs against its own throwaway Postgres (users created and migrations run the real way), not
the run's shared one: if a "must fail" statement ever succeeded (say DROP TABLE tasks), it
must not break every other test file.
"""
import psycopg
import pytest

from tests.conftest import start_postgres, stop_postgres
from tests.fake_directory import ZEKE

Denied = psycopg.errors.InsufficientPrivilege


@pytest.fixture(scope="module")
def server():
    s = start_postgres()
    try:
        yield s
    finally:
        stop_postgres(s.container)


@pytest.fixture
def app_conn(server):
    with server.connect("app") as conn:
        yield conn


@pytest.fixture(autouse=True)
def clean_tasks(server):
    with server.connect("migration") as conn:
        conn.execute("TRUNCATE tasks RESTART IDENTITY")
    yield


def tasks_schema(server):
    with server.connect("superuser") as conn:
        return conn.execute(
            "SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'tasks' ORDER BY ordinal_position"
        ).fetchall()


# ---------- allowed: read and write task rows ----------

def test_app_user_can_insert_select_update_delete(app_conn):
    app_conn.execute(
        "INSERT INTO tasks (owner, text, notes, position) VALUES (%s, %s, %s, %s)", (ZEKE, "first", "n", 1)
    )
    (task_id,) = app_conn.execute("SELECT id FROM tasks WHERE text = 'first'").fetchone()
    assert task_id == 1  # the ID counter works (USAGE on the sequence)
    app_conn.execute("UPDATE tasks SET done = true, text = %s WHERE id = %s", ("changed", task_id))
    assert app_conn.execute("SELECT text, done FROM tasks").fetchall() == [("changed", True)]
    app_conn.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
    assert app_conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0


def test_app_user_stores_injection_text_literally(server, app_conn):
    evil = "'); DROP TABLE tasks; --"
    html = "<script>alert(1)</script>"
    app_conn.execute("INSERT INTO tasks (owner, text, notes) VALUES (%s, %s, %s)", (ZEKE, evil, html))
    assert app_conn.execute("SELECT text, notes FROM tasks").fetchall() == [(evil, html)]
    assert len(tasks_schema(server)) == 6  # id, text, notes, done, position, owner


def test_app_user_can_read_alembic_version(app_conn):
    assert app_conn.execute("SELECT count(*) FROM alembic_version").fetchone()[0] == 1


# ---------- refused: anything that changes tables, the counter, or Alembic's record ----------

REFUSED = {
    "create table": "CREATE TABLE sneaky (id int)",
    "create table as": "CREATE TABLE sneaky AS SELECT * FROM tasks",
    "create temp table": "CREATE TEMP TABLE sneaky (id int)",
    "create view": "CREATE VIEW sneaky AS SELECT * FROM tasks",
    "create function": "CREATE FUNCTION sneaky() RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "create schema": "CREATE SCHEMA sneaky",
    "create role": "CREATE ROLE sneaky",
    "alter table add column": "ALTER TABLE tasks ADD COLUMN sneaky int",
    "alter table drop column": "ALTER TABLE tasks DROP COLUMN notes",
    "alter table rename": "ALTER TABLE tasks RENAME TO sneaky",
    "alter column type": "ALTER TABLE tasks ALTER COLUMN text TYPE varchar(5)",
    "alter owner": "ALTER TABLE tasks OWNER TO taskforge_app",
    "create index": "CREATE INDEX sneaky ON tasks (text)",
    "comment on table": "COMMENT ON TABLE tasks IS 'x'",
    "drop table": "DROP TABLE tasks",
    "drop alembic_version": "DROP TABLE alembic_version",
    "truncate tasks": "TRUNCATE tasks",
    "truncate alembic_version": "TRUNCATE alembic_version",
    "insert alembic_version": "INSERT INTO alembic_version (version_num) VALUES ('9999')",
    "update alembic_version": "UPDATE alembic_version SET version_num = '9999'",
    "delete alembic_version": "DELETE FROM alembic_version",
    "setval": "SELECT setval(pg_get_serial_sequence('tasks', 'id'), 1000)",
    "alter sequence": "ALTER SEQUENCE tasks_id_seq RESTART WITH 1000",
    "make self superuser": "ALTER ROLE taskforge_app SUPERUSER",
    "create database": "CREATE DATABASE sneaky",
}


@pytest.mark.parametrize("statement", REFUSED.values(), ids=REFUSED.keys())
def test_app_user_is_refused(server, app_conn, statement):
    schema_before = tasks_schema(server)
    with pytest.raises(Denied):
        app_conn.execute(statement)
    assert tasks_schema(server) == schema_before
    with server.connect("superuser") as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        ).fetchall()]
        assert tables == ["alembic_version", "login_attempts", "login_audit", "sessions", "tasks"]
        assert conn.execute("SELECT count(*) FROM alembic_version").fetchone()[0] == 1


def test_setval_refusal_leaves_counter_alone(app_conn):
    app_conn.execute("INSERT INTO tasks (owner, text) VALUES (%s, 'a')", (ZEKE,))
    with pytest.raises(Denied):
        app_conn.execute("SELECT setval(pg_get_serial_sequence('tasks', 'id'), 1000)")
    app_conn.execute("INSERT INTO tasks (owner, text) VALUES (%s, 'b')", (ZEKE,))
    assert [r[0] for r in app_conn.execute("SELECT id FROM tasks ORDER BY id").fetchall()] == [1, 2]


# ---------- who the app user is ----------

def test_app_user_has_no_special_powers(server):
    with server.connect("superuser") as conn:
        row = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolinherit "
            "FROM pg_roles WHERE rolname = %s",
            (server.app_user,),
        ).fetchone()
    assert row is not None
    assert row[:5] == (False, False, False, False, False)


def test_migration_user_is_not_superuser(server):
    with server.connect("superuser") as conn:
        assert conn.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = %s", (server.migration_user,)
        ).fetchone() == (False,)


def test_app_user_owns_nothing(server):
    with server.connect("superuser") as conn:
        oid = conn.execute("SELECT oid FROM pg_roles WHERE rolname = %s", (server.app_user,)).fetchone()[0]
        counts = {
            what: conn.execute(f"SELECT count(*) FROM {table} WHERE {column} = %s", (oid,)).fetchone()[0]
            for what, table, column in [
                ("tables/sequences/indexes", "pg_class", "relowner"),
                ("schemas", "pg_namespace", "nspowner"),
                ("databases", "pg_database", "datdba"),
                ("functions", "pg_proc", "proowner"),
                ("types", "pg_type", "typowner"),
            ]
        }
    assert counts == dict.fromkeys(counts, 0)


def test_app_user_privileges_on_tasks_are_exactly_rows(server):
    with server.connect("superuser") as conn:
        allowed = {
            p: conn.execute("SELECT has_table_privilege(%s, 'tasks', %s)", (server.app_user, p)).fetchone()[0]
            for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
        }
        schema_create = conn.execute(
            "SELECT has_schema_privilege(%s, 'public', 'CREATE')", (server.app_user,)
        ).fetchone()[0]
    assert allowed == {
        "SELECT": True, "INSERT": True, "UPDATE": True, "DELETE": True,
        "TRUNCATE": False, "REFERENCES": False, "TRIGGER": False,
    }
    assert schema_create is False


def test_tables_added_later_get_the_same_grants(server):
    """ALTER DEFAULT PRIVILEGES: a table the migration user makes later is usable by the app
    user for rows only."""
    with server.connect("migration") as mig:
        mig.execute("CREATE TABLE later_table (id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, v text)")
    try:
        with server.connect("app") as app:
            app.execute("INSERT INTO later_table (v) VALUES ('x')")
            assert app.execute("SELECT v FROM later_table").fetchall() == [("x",)]
            with pytest.raises(Denied):
                app.execute("TRUNCATE later_table")
            with pytest.raises(Denied):
                app.execute("DROP TABLE later_table")
    finally:
        with server.connect("migration") as mig:
            mig.execute("DROP TABLE IF EXISTS later_table")


# ---------- the built-in "postgres" database is closed to both users ----------

def connect_to(server, dbname: str, role: str) -> psycopg.Connection:
    user, password = {
        "superuser": (server.superuser, server.superuser_password),
        "migration": (server.migration_user, server.migration_password),
        "app": (server.app_user, server.app_password),
    }[role]
    return psycopg.connect(host="127.0.0.1", port=server.port, dbname=dbname, user=user, password=password)


@pytest.mark.parametrize("role", ["app", "migration"])
def test_users_cannot_connect_to_builtin_postgres_database(server, role):
    with pytest.raises(psycopg.OperationalError) as exc:
        connect_to(server, "postgres", role).close()
    assert "CONNECT privilege" in str(exc.value)
    # The password is never part of the error.
    password = server.app_password if role == "app" else server.migration_password
    assert password not in str(exc.value)


@pytest.mark.parametrize("role", ["app", "migration"])
def test_users_can_still_connect_to_their_own_database(server, role):
    with connect_to(server, server.db_name, role) as conn:
        assert conn.execute("SELECT current_database()").fetchone() == (server.db_name,)


def test_superuser_can_still_connect_to_builtin_postgres_database(server):
    with connect_to(server, "postgres", "superuser") as conn:
        assert conn.execute("SELECT current_database()").fetchone() == ("postgres",)


def test_public_has_no_privileges_on_builtin_postgres_database(server):
    with server.connect("superuser") as conn:
        rows = conn.execute(
            "SELECT has_database_privilege('public', 'postgres', 'CONNECT'), "
            "has_database_privilege('public', 'postgres', 'TEMPORARY'), "
            "has_database_privilege('public', 'postgres', 'CREATE')"
        ).fetchone()
    assert rows == (False, False, False)


# ---------- create_db_users.statements: the built-in database REVOKEs ----------

def rendered_statements(server, db_name: str) -> list[str]:
    from app.create_db_users import statements

    with server.connect("superuser") as conn:
        return [
            s.as_string(conn)
            for s in statements(conn, db_name, "mig_user", "mig pw 1", "app_user", "app pw 2")
        ]


def revoke(db_name: str) -> str:
    """The rendered REVOKE for one database; psycopg's sql.Identifier always double-quotes."""
    return 'REVOKE ALL ON DATABASE "{}" FROM PUBLIC'.format(db_name.replace('"', '""'))


def grant_connect(db_name: str) -> str:
    return 'GRANT CONNECT ON DATABASE "{}" TO "mig_user", "app_user"'.format(db_name.replace('"', '""'))


REVOKE_POSTGRES = revoke("postgres")
REVOKE_TEMPLATE1 = revoke("template1")
BUILTIN_REVOKES = (REVOKE_POSTGRES, REVOKE_TEMPLATE1)
SCHEMA_REVOKE = "REVOKE ALL ON SCHEMA public FROM PUBLIC"


def assert_builtin_revoke_in_place(rendered: list[str], db_name: str, builtin_revoke: str) -> None:
    """Exactly one revoke of the built-in database, after the app database's CONNECT grant and
    before the schema statements."""
    assert rendered.count(builtin_revoke) == 1, rendered
    own_grant = rendered.index(grant_connect(db_name))
    assert own_grant < rendered.index(builtin_revoke) < rendered.index(SCHEMA_REVOKE)


def test_builtin_databases_are_postgres_and_template1():
    from app.create_db_users import BUILT_IN_DATABASES

    # template0 is left out on purpose: it already refuses every connection (checked in
    # test_builtin_databases.py).
    assert BUILT_IN_DATABASES == ("postgres", "template1")


def test_statements_revoke_builtin_database_once(server):
    rendered = rendered_statements(server, "taskforge")
    for builtin_revoke in BUILTIN_REVOKES:
        assert_builtin_revoke_in_place(rendered, "taskforge", builtin_revoke)
    assert rendered.count(revoke("taskforge")) == 1
    # The app's own revoke comes before its grant, so the grant is never undone.
    assert rendered.index(revoke("taskforge")) < rendered.index(grant_connect("taskforge"))
    # Every database-level statement, in order: nothing more, nothing less.
    db_level = [r for r in rendered if " ON DATABASE " in r]
    assert db_level == [revoke("taskforge"), grant_connect("taskforge"), REVOKE_POSTGRES, REVOKE_TEMPLATE1]
    # Names are always quoted, never pasted in bare.
    assert not any("DATABASE postgres" in r or "DATABASE template1" in r for r in rendered)


def test_statements_skip_builtin_revoke_when_app_database_is_postgres(server):
    """If the app's own database is "postgres", the CONNECT grant for that database must not be
    undone: only the one revoke for the app's database (before its grant) remains for it, and
    template1 is still revoked."""
    rendered = rendered_statements(server, "postgres")
    assert rendered.count(REVOKE_POSTGRES) == 1
    assert rendered.index(REVOKE_POSTGRES) < rendered.index(grant_connect("postgres"))
    assert_builtin_revoke_in_place(rendered, "postgres", REVOKE_TEMPLATE1)
    db_level = [r for r in rendered if " ON DATABASE " in r]
    assert db_level == [REVOKE_POSTGRES, grant_connect("postgres"), REVOKE_TEMPLATE1]


def test_statements_skip_builtin_revoke_when_app_database_is_template1(server):
    """Same for template1: only its own revoke (before the grant) remains; postgres is still revoked."""
    rendered = rendered_statements(server, "template1")
    assert rendered.count(REVOKE_TEMPLATE1) == 1
    assert rendered.index(REVOKE_TEMPLATE1) < rendered.index(grant_connect("template1"))
    assert_builtin_revoke_in_place(rendered, "template1", REVOKE_POSTGRES)
    db_level = [r for r in rendered if " ON DATABASE " in r]
    assert db_level == [REVOKE_TEMPLATE1, grant_connect("template1"), REVOKE_POSTGRES]


LOOKALIKE_NAMES = [
    "Postgres", "POSTGRES", "postgres ", " postgres", "postgres2",
    "Template1", "TEMPLATE1", "template1 ", " template1", "template", "template0", "template10",
]


@pytest.mark.parametrize("db_name", LOOKALIKE_NAMES)
def test_statements_keep_builtin_revoke_for_names_that_only_look_like_postgres(server, db_name):
    """Only exactly "postgres" / "template1" are the built-in databases; Postgres names are
    case-sensitive once quoted, so "Postgres" is a different database."""
    rendered = rendered_statements(server, db_name)
    for builtin_revoke in BUILTIN_REVOKES:
        assert_builtin_revoke_in_place(rendered, db_name, builtin_revoke)
    assert rendered.count(revoke(db_name)) == 1


HOSTILE_NAMES = [
    'x"; DROP DATABASE postgres; --',
    'template1" FROM PUBLIC; DROP DATABASE taskforge; --',
    "postgres'; DROP DATABASE template1; --",
    '<script>alert("template1")</script>',
]


@pytest.mark.parametrize("evil", HOSTILE_NAMES)
def test_statements_quote_hostile_database_name(server, evil):
    rendered = rendered_statements(server, evil)
    assert rendered.count(revoke(evil)) == 1
    assert rendered.count(grant_connect(evil)) == 1
    assert not any(r.startswith("DROP") for r in rendered)
    for builtin_revoke in BUILTIN_REVOKES:
        assert_builtin_revoke_in_place(rendered, evil, builtin_revoke)


def test_statements_quote_hostile_name_exact_form(server):
    # The literal expected text, not built by the revoke() helper, so a helper bug can't hide one.
    rendered = rendered_statements(server, 'x"; DROP DATABASE postgres; --')
    assert 'REVOKE ALL ON DATABASE "x""; DROP DATABASE postgres; --" FROM PUBLIC' in rendered
    assert 'REVOKE ALL ON DATABASE "postgres" FROM PUBLIC' in rendered
    assert 'REVOKE ALL ON DATABASE "template1" FROM PUBLIC' in rendered


def test_statements_hold_no_plain_password(server):
    rendered = "\n".join(rendered_statements(server, "taskforge"))
    assert "mig pw 1" not in rendered
    assert "app pw 2" not in rendered
    assert rendered.count("SCRAM-SHA-256$") == 2
