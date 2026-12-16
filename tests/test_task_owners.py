"""Each user sees and changes only their own tasks (SPEC.md 7.2 req 11-12, 19, 26): AT13, AT22, AT23.

AT22 and AT23's backup/restore check run on their own throwaway Postgres servers, so they can
hold old tasks and be dumped and restored without touching the shared test database.
"""
from __future__ import annotations

import subprocess
import uuid

import psycopg
import pytest

from tests import ad_helpers as h
from tests.conftest import run_tool, start_postgres, stop_postgres
from tests.fake_directory import TESTUSER2, ZEKE, ZEKE_PASSWORD, FakeAccount
from tests.helpers import AuthedClient, csrf_from

NOT_FOUND = "That task doesn&#39;t exist"


def rows(postgres) -> list[tuple]:
    with postgres.connect("migration") as conn:
        return conn.execute("SELECT id, owner, text, notes, done, position FROM tasks ORDER BY id").fetchall()


@pytest.fixture
def two_users(postgres):
    """zeke (A) and testuser2 (B), each with two open tasks and one done task."""
    a = AuthedClient(h.main.app, username="zeke")
    b = AuthedClient(h.main.app, username="testuser2")
    for c, who in ((a, "A"), (b, "B")):
        for n in (1, 2, 3):
            assert c.post("/tasks", data={"text": f"{who}-task-{n}", "notes": f"{who}-notes"},
                          follow_redirects=False).status_code == 303
    with postgres.connect("migration") as conn:
        ids = {t: i for i, t in conn.execute("SELECT id, text FROM tasks")}
    a.post(f"/tasks/{ids['A-task-3']}/done")
    b.post(f"/tasks/{ids['B-task-3']}/done")
    a.ids, b.ids = ids, ids
    return a, b


def b_tasks(postgres) -> list[tuple]:
    return [r for r in rows(postgres) if r[1] == TESTUSER2]


# ---------------- AT13 ----------------

def test_at13_tasks_are_stored_under_the_object_guid(postgres, two_users):
    owners = {r[2]: r[1] for r in rows(postgres)}
    assert owners["A-task-1"] == ZEKE
    assert owners["B-task-1"] == TESTUSER2


def test_at13_each_user_lists_only_their_own_tasks(two_users):
    a, b = two_users
    page_a, page_b = a.get("/").text, b.get("/").text
    assert "A-task-1" in page_a and "B-task-" not in page_a
    assert "B-task-1" in page_b and "A-task-" not in page_b


@pytest.mark.parametrize("task", ["B-task-1", "B-task-3"], ids=["open", "done"])
def test_at13_cannot_open_another_users_task_for_editing(postgres, two_users, task):
    a, _ = two_users
    other = a.get(f"/tasks/{a.ids[task]}/edit")
    missing = a.get("/tasks/999999/edit")
    assert other.status_code == missing.status_code == 404
    assert NOT_FOUND in other.text
    assert task not in other.text and "B-notes" not in other.text
    assert h.without_token(other.text) == h.without_token(missing.text)


@pytest.mark.parametrize(
    "action,data",
    [("edit", {"text": "hijacked", "notes": "hijacked"}), ("done", {}), ("not-done", {}), ("delete", {})],
)
@pytest.mark.parametrize("task", ["B-task-1", "B-task-3"], ids=["open", "done"])
def test_at13_cannot_change_another_users_task(postgres, two_users, action, data, task):
    a, _ = two_users
    before = b_tasks(postgres)
    r = a.post(f"/tasks/{a.ids[task]}/{action}", data=data, follow_redirects=False)
    missing = a.post(f"/tasks/999999/{action}", data=data, follow_redirects=False)
    assert r.status_code == missing.status_code == 404
    assert NOT_FOUND in r.text
    assert b_tasks(postgres) == before


def test_at13_guessing_every_id_changes_nothing_of_b(postgres, two_users):
    a, _ = two_users
    before = b_tasks(postgres)
    for task_id in range(1, 12):
        if task_id in {a.ids["A-task-1"], a.ids["A-task-2"], a.ids["A-task-3"]}:
            continue
        a.post(f"/tasks/{task_id}/edit", data={"text": "guess", "notes": ""})
        a.post(f"/tasks/{task_id}/done")
        a.post(f"/tasks/{task_id}/delete")
    assert b_tasks(postgres) == before


@pytest.mark.parametrize("field", ["owner", "user", "username", "user_id"])
def test_at13_owner_sent_in_the_form_is_ignored(postgres, two_users, field):
    a, _ = two_users
    a.post("/tasks", data={"text": "sneaky-add", "notes": "", field: str(TESTUSER2)})
    added = [r for r in rows(postgres) if r[2] == "sneaky-add"]
    assert len(added) == 1 and added[0][1] == ZEKE


def test_at13_owner_in_edit_form_is_ignored(postgres, two_users):
    a, _ = two_users
    a.post(f"/tasks/{a.ids['A-task-1']}/edit", data={"text": "A-edited", "notes": "", "owner": str(TESTUSER2)})
    edited = [r for r in rows(postgres) if r[2] == "A-edited"]
    assert len(edited) == 1 and edited[0][1] == ZEKE


def test_at13_owner_in_reorder_body_is_ignored(postgres, two_users):
    a, _ = two_users
    before = b_tasks(postgres)
    r = a.post("/tasks/reorder", json={"ids": [a.ids["A-task-2"], a.ids["A-task-1"]], "owner": str(TESTUSER2)})
    assert r.status_code == 204
    assert b_tasks(postgres) == before


def test_at13_reorder_with_another_users_ids_is_refused_like_a_missing_id(postgres, two_users):
    a, _ = two_users
    before = rows(postgres)
    b_ids = a.post("/tasks/reorder", json={"ids": [a.ids["B-task-2"], a.ids["B-task-1"]]})
    missing = a.post("/tasks/reorder", json={"ids": [999998, 999999]})
    mixed = a.post("/tasks/reorder", json={"ids": [a.ids["A-task-2"], a.ids["A-task-1"], a.ids["B-task-1"]]})
    assert b_ids.status_code == missing.status_code == mixed.status_code == 422
    assert b_ids.text == missing.text
    assert rows(postgres) == before


def test_at13_reorder_own_tasks_while_b_has_open_tasks_leaves_b_alone(postgres, two_users):
    a, b = two_users
    before = b_tasks(postgres)
    r = a.post("/tasks/reorder", json={"ids": [a.ids["A-task-2"], a.ids["A-task-1"]]})
    assert r.status_code == 204
    assert b_tasks(postgres) == before
    page = a.get("/").text
    assert page.index("A-task-2") < page.index("A-task-1")
    page_b = b.get("/").text
    assert page_b.index("B-task-1") < page_b.index("B-task-2")


def test_at13_positions_are_per_user(postgres):
    a = AuthedClient(h.main.app, username="zeke")
    b = AuthedClient(h.main.app, username="testuser2")
    a.post("/tasks", data={"text": "a1", "notes": ""})
    b.post("/tasks", data={"text": "b1", "notes": ""})
    a.post("/tasks", data={"text": "a2", "notes": ""})
    positions = {r[2]: r[5] for r in rows(postgres)}
    assert positions["a1"] == 1 and positions["b1"] == 1 and positions["a2"] == 2


def test_at13_renamed_user_with_same_guid_still_sees_their_tasks(postgres, fake_directory, two_users):
    old = fake_directory.accounts.pop("zeke")
    fake_directory.add(FakeAccount("zeke.renamed", ZEKE_PASSWORD, old.guid))
    c = h.client()
    r = h.try_login(c, "zeke.renamed", ZEKE_PASSWORD)
    assert r.status_code == 303
    page = c.get("/").text
    assert "A-task-1" in page and "B-task-" not in page
    assert "Logged in as <strong>zeke.renamed</strong>" in page


def test_at13_new_account_reusing_a_name_does_not_get_the_old_tasks(postgres, fake_directory, two_users):
    """A different account (new objectGUID) with the old username sees none of the old tasks."""
    fake_directory.add(FakeAccount("zeke", "new-account-pw", uuid.uuid4()))
    c = h.client()
    assert h.try_login(c, "zeke", "new-account-pw").status_code == 303
    assert "A-task-" not in c.get("/").text


def test_at13_task_text_with_html_and_sql_is_stored_per_owner_and_escaped(postgres):
    a = AuthedClient(h.main.app, username="zeke")
    b = AuthedClient(h.main.app, username="testuser2")
    evil = "<script>alert(1)</script>'); DELETE FROM tasks WHERE ('1'='1"
    a.post("/tasks", data={"text": evil, "notes": ""})
    assert "<script>alert(1)</script>" not in a.get("/").text
    assert "&lt;script&gt;" in a.get("/").text
    assert "alert(1)" not in b.get("/").text
    assert [r[1] for r in rows(postgres)] == [ZEKE]


# ---------------- AT23: what the app user may do ----------------

REFUSED_FOR_APP = {
    "update audit": "UPDATE login_audit SET reason = 'x'",
    "delete audit": "DELETE FROM login_audit",
    "truncate audit": "TRUNCATE login_audit",
    "drop audit": "DROP TABLE login_audit",
    "alter audit": "ALTER TABLE login_audit ADD COLUMN x int",
    "disable trigger": "ALTER TABLE login_audit DISABLE TRIGGER login_audit_set_time",
    "drop trigger": "DROP TRIGGER login_audit_set_time ON login_audit",
    "replace purge": "CREATE OR REPLACE FUNCTION purge_old_login_audit() RETURNS bigint LANGUAGE sql AS 'SELECT 0::bigint'",
    "drop purge": "DROP FUNCTION purge_old_login_audit()",
    "alter sessions": "ALTER TABLE sessions ADD COLUMN x int",
    "drop sessions": "DROP TABLE sessions",
    "alter attempts": "ALTER TABLE login_attempts ADD COLUMN x int",
    "drop attempts": "DROP TABLE login_attempts",
    "alter tasks": "ALTER TABLE tasks DROP COLUMN owner",
    "create table": "CREATE TABLE app_made (x int)",
    "truncate tasks": "TRUNCATE tasks",
}


def _audit_row(server) -> None:
    with server.connect("app") as conn:
        conn.execute("INSERT INTO login_audit (event, username, success) VALUES ('login', 'zeke', true)")


def assert_app_user_locked_down(server) -> None:
    _audit_row(server)
    for name, statement in REFUSED_FOR_APP.items():
        with server.connect("app") as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
    with server.connect("migration") as conn:
        assert conn.execute("SELECT count(*) FROM login_audit").fetchone()[0] >= 1


def assert_app_user_can_still_work(server) -> None:
    with server.connect("app") as conn:
        conn.execute("INSERT INTO login_audit (event, username, success) VALUES ('logout', 'zeke', true)")
        assert conn.execute("SELECT count(*) FROM login_audit").fetchone()[0] >= 1
        conn.execute("INSERT INTO sessions (id_hash, csrf_token) VALUES (%s, %s)", (b"\x01" * 32, "t" * 43))
        conn.execute("UPDATE sessions SET last_seen = now()")
        conn.execute("DELETE FROM sessions")
        conn.execute(
            "INSERT INTO login_attempts (username_hash, counts, outcome) VALUES (%s, true, 'pending')", (b"\x02" * 32,)
        )
        conn.execute("UPDATE login_attempts SET outcome = 'failure'")
        conn.execute("DELETE FROM login_attempts")
        conn.execute("SELECT purge_old_login_audit()")


@pytest.mark.parametrize("name", list(REFUSED_FOR_APP))
def test_at23_app_user_is_refused(postgres, name):
    _audit_row(postgres)
    with postgres.connect("app") as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(REFUSED_FOR_APP[name])
    assert h.count(postgres, "SELECT count(*) FROM login_audit") == 1


def test_at23_app_user_can_add_and_read_audit_entries_and_use_session_tables(postgres):
    assert_app_user_can_still_work(postgres)


def test_at23_app_user_audit_rights_are_exactly_insert_and_select(postgres):
    with postgres.connect("superuser") as conn:
        privs = {
            r[0] for r in conn.execute(
                "SELECT privilege_type FROM information_schema.role_table_grants "
                "WHERE table_name = 'login_audit' AND grantee = %s", (postgres.app_user,)
            )
        }
    assert privs == {"INSERT", "SELECT"}


def test_at23_nobody_but_the_owner_may_change_audit_entries(postgres):
    with postgres.connect("superuser") as conn:
        grants = conn.execute(
            "SELECT a.grantee, a.privilege_type FROM pg_class c, aclexplode(c.relacl) a "
            "WHERE c.oid = 'public.login_audit'::regclass AND a.grantee <> c.relowner "
            "AND a.privilege_type IN ('UPDATE', 'DELETE', 'TRUNCATE')"
        ).fetchall()
    assert grants == []


@pytest.fixture(scope="module")
def restore_server():
    server = start_postgres()
    try:
        yield server
    finally:
        stop_postgres(server.container)


def _docker_exec(server, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "exec", "-i", server.container, *args], input=stdin,
                          capture_output=True, timeout=180)


def _dump(server) -> bytes:
    r = _docker_exec(server, "pg_dump", "-U", server.migration_user, "-d", server.db_name, "-Fc")
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return r.stdout


@pytest.mark.parametrize(
    "restore_args",
    [
        # The restore command in k8s/README.md.
        ["--clean", "--if-exists", "--single-transaction", "--exit-on-error"],
        # A restore that drops the saved rights: default privileges then grant the app user
        # everything again, so only the migrate step can take UPDATE/DELETE/TRUNCATE back.
        ["--clean", "--if-exists", "--single-transaction", "--exit-on-error", "--no-privileges"],
    ],
    ids=["readme-restore", "no-privileges-restore"],
)
def test_at23_app_user_stays_locked_down_after_restore_and_migrate(restore_server, restore_args):
    server = restore_server
    _audit_row(server)
    dump = _dump(server)
    r = _docker_exec(server, "pg_restore", "-U", server.migration_user, "-d", server.db_name, *restore_args,
                     stdin=dump)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    run_tool(["alembic", "upgrade", "head"], server.env(migration=True))
    assert_app_user_locked_down(server)
    assert_app_user_can_still_work(server)
    with server.connect("superuser") as conn:
        public_exec = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_proc p, aclexplode(p.proacl) a "
            "WHERE p.proname = 'purge_old_login_audit' AND a.grantee = 0)"
        ).fetchone()[0]
    assert public_exec is False, "after restore + migrate, every role may run the audit purge again"


# ---------------- AT22: the go-live migration ----------------

@pytest.fixture(scope="module")
def old_database():
    """A database at the phase-1 schema (revision 0001) holding the 2 old, owner-less tasks."""
    server = start_postgres(setup_users=True, migrate=False)
    try:
        run_tool(["alembic", "upgrade", "0001"], server.env(migration=True))
        with server.connect("migration") as conn:
            conn.execute("INSERT INTO tasks (text, notes) VALUES ('old task 1', ''), ('old task 2', 'n')")
            assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 2
        first = run_tool(["alembic", "upgrade", "head"], server.env(migration=True), check=False)
        yield server, first
    finally:
        stop_postgres(server.container)


def _schema(server) -> list[tuple]:
    with server.connect("superuser") as conn:
        return conn.execute(
            "SELECT table_name, column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 2"
        ).fetchall()


def test_at22_migration_runs_on_a_database_holding_tasks(old_database):
    _, first = old_database
    assert first.returncode == 0, first.stderr


def test_at22_migration_leaves_zero_tasks(old_database):
    server, _ = old_database
    with server.connect("migration") as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0


def test_at22_owner_column_is_a_required_uuid(old_database):
    server, _ = old_database
    cols = {r[1]: r for r in _schema(server) if r[0] == "tasks"}
    assert cols["owner"][2] == "uuid"
    assert cols["owner"][3] == "NO"
    with server.connect("migration") as conn:
        with pytest.raises(psycopg.errors.NotNullViolation):
            conn.execute("INSERT INTO tasks (text) VALUES ('no owner')")


def test_at22_running_it_again_changes_nothing(old_database):
    server, _ = old_database
    with server.connect("migration") as conn:
        conn.execute("INSERT INTO tasks (owner, text, notes) VALUES (%s, 'kept task', '')", (ZEKE,))
        conn.execute("INSERT INTO login_audit (event, username, success) VALUES ('login', 'zeke', true)")
    schema_before = _schema(server)
    with server.connect("migration") as conn:
        data_before = conn.execute("SELECT id, owner, text FROM tasks ORDER BY id").fetchall()
        audit_before = conn.execute("SELECT count(*) FROM login_audit").fetchone()[0]
    again = run_tool(["alembic", "upgrade", "head"], server.env(migration=True), check=False)
    assert again.returncode == 0, again.stderr
    assert _schema(server) == schema_before
    with server.connect("migration") as conn:
        assert conn.execute("SELECT id, owner, text FROM tasks ORDER BY id").fetchall() == data_before
        assert conn.execute("SELECT count(*) FROM login_audit").fetchone()[0] == audit_before


def test_at22_new_tables_exist_and_are_owned_by_the_migration_user(old_database):
    server, _ = old_database
    with server.connect("superuser") as conn:
        owners = dict(conn.execute(
            "SELECT tablename, tableowner FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall())
    for table in ("tasks", "sessions", "login_attempts", "login_audit"):
        assert owners[table] == server.migration_user


def test_at22_app_user_is_locked_down_after_the_go_live_migration(old_database):
    server, _ = old_database
    assert_app_user_locked_down(server)
